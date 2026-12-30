"""Zahlungsaufträge per FinTS mit Empfängerprüfung (Verification of Payee, FinTS-Spezifikation VOP 1.02, Kap. E.8.1).

python-fints kennt nur das Prüfergebnis einer Einzelüberweisung. Bei Sammelaufträgen liefert die Bank das Ergebnis als
Statusbericht (pain.002), oft erst auf Nachfrage, und verlangt den Auftrag danach ein zweites Mal zusammen mit der
Bestätigung (Rückmeldung 3945). Ohne diesen Schritt wird nichts ausgeführt."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from fints.client import FinTS3PinTanClient, NeedRetryResponse, NeedTANResponse, NeedVOPResponse
from fints.segments.auth import HIVPP1, HKVPA1, HKVPP1, PSRD1
from fints.segments.dialog import HIRMG2, HIRMS2

MATCH = "RCVC"
OPEN = {"3040", "3090", "3093", "3945"}  # Prüfung läuft noch bzw. Freigabe steht aus
WORST = ("RVNM", "RVMC", "RVNA", "PDNG", MATCH)  # schlechtestes Ergebnis zuerst


class PaymentNotReleased(RuntimeError):
    """Die Bank hat den Auftrag nicht angenommen. ``certain``: eindeutig abgelehnt, also sicher nicht gebucht."""

    def __init__(self, text: str, certain: bool = True):
        super().__init__(text)
        self.certain = certain


class PendingCheck(NeedRetryResponse):
    """Bank prüft die Empfänger noch: Ergebnis mit ``send_tan`` (Statusabfrage) erneut anfordern."""

    decoupled, pending_check, vop_result = True, True, None
    challenge = challenge_html = "Die Bank prüft gerade die Empfängernamen."
    challenge_matrix = challenge_hhduc = None

    def __init__(self, order):
        self.order = order

    def get_data(self) -> bytes:
        raise NotImplementedError


def _all(response) -> list:
    return [r for t in (HIRMG2, HIRMS2) for seg in response.find_segments(t) for r in seg.responses]


def _texts(responses) -> str:
    return "; ".join(dict.fromkeys(f"{r.code} {r.text}" for r in responses))


def _own(response) -> set:
    """Rückmeldungen zu den Aufträgen selbst (ohne die zur Nachricht)."""
    return {str(r.code) for seg in response.find_segments(HIRMS2) for r in seg.responses}


def _not_released(responses, own) -> PaymentNotReleased:
    codes = {str(r.code) for r in responses}
    certain = bool(codes & OPEN or any(c.startswith("9") for c in codes)) and not own & {"0010", "0020"}
    return PaymentNotReleased(("Die Bank hat den Auftrag nicht zur Freigabe angenommen, er wurde nicht ausgeführt: " if certain else
                               "Die Bank hat den Auftrag nicht eindeutig bestätigt, bitte im Online-Banking prüfen: ")
                              + _texts(responses)[:400], certain)


def _refuse_errors(response) -> None:
    bad = [r for r in _all(response) if str(r.code).startswith("9")]
    if bad:
        raise PaymentNotReleased("Bank hat den Auftrag abgelehnt: " + _texts(bad)[:400], not _own(response) & {"0010", "0020"})


def read_report(data: bytes) -> tuple[list[str], list[str], list[str], str]:
    """pain.002 → (Prüfergebnisse, bei der Bank hinterlegte abweichende Namen, Gründe, Hinweistext der Bank).

    Die Bank liefert alles in ``AddtlInf``: den Hinweistext in Stücken zu je rund 100 Zeichen mit vorangestelltem
    Ergebnis („RVNA …“), sonst bei Teilübereinstimmung den hinterlegten Namen, bei den übrigen den Grund."""
    root = ET.fromstring(data)
    name = lambda el: el.tag.rsplit("}", 1)[-1]  # noqa: E731
    found = lambda *tags: [(el.text or "").strip() for el in root.iter() if name(el) in tags and (el.text or "").strip()]  # noqa: E731
    states = found("TxSts") or found("PmtInfSts") or found("GrpSts")
    names, reasons, pieces = [], [], {}
    for block in root.iter():
        if name(block) not in ("OrgnlGrpInfAndSts", "OrgnlPmtInfAndSts", "TxInfAndSts"):
            continue
        state = next(((el.text or "").strip() for el in block if name(el) in ("TxSts", "PmtInfSts", "GrpSts")), "")
        for info in (x for el in block if name(el) == "StsRsnInf" for x in el.iter() if name(x) == "AddtlInf"):
            text = info.text or ""
            if m := re.match(r"\s*(RCVC|RVMC|RVNM|RVNA|PDNG) ?", text):
                pieces.setdefault(m[1], [])
                if text[m.end():] not in pieces[m[1]]:
                    pieces[m[1]].append(text[m.end():])
            elif text.strip():
                (names if state == "RVMC" else reasons).append(text.strip())
    notice = " ".join(" ".join("".join(v).split()) for v in pieces.values())
    return states, list(dict.fromkeys(names)), list(dict.fromkeys(reasons)), notice


class PayClient(FinTS3PinTanClient):
    def _send_pay_with_possible_retry(self, dialog, command_seg, resume_func):
        standard = self._find_vop_format_for_segment(command_seg)
        if not standard or not self._need_twostep_tan_for_segment(command_seg):
            return self._checked(super()._send_pay_with_possible_retry(dialog, command_seg, resume_func), command_seg)
        vpp = HKVPP1(supported_reports=PSRD1(psrd=[standard]))
        tan_seg = self._get_tan_segment(command_seg, "4")
        with dialog:
            response = dialog.send(vpp, command_seg, tan_seg)
        _refuse_errors(response)
        order = SimpleNamespace(command_seg=command_seg, resume=resume_func, standard=standard, response=response,
                                tan=[r.code for r in response.responses(tan_seg)], reports=[], single=None, vop_id=None,
                                notice="", hitan=response.find_segment_first("HITAN"), polling_id=None, touchdown=None)
        return self._check_result(order, response, vpp)

    def _check_result(self, order, response, vpp):
        """Prüfergebnis sammeln; vollständig ist es erst mit der VOP-ID bzw. ohne weiteren Aufsetzpunkt."""
        order.touchdown = next((r.parameters[0] for r in response.responses(vpp, "3040") if r.parameters), None)
        hivpp = response.find_segment_first(HIVPP1)
        if hivpp is not None:
            order.polling_id = hivpp.polling_id or order.polling_id
            order.vop_id = hivpp.vop_id or order.vop_id
            order.notice = hivpp.manual_authorization_notice or order.notice
            if hivpp.payment_status_report:
                order.reports.append(bytes(hivpp.payment_status_report))
            single = hivpp.vop_single_result
            if single is not None and single.result:
                order.single = single
        if order.touchdown and not order.vop_id:
            return PendingCheck(order)
        return self._decide(order)

    def _poll_check(self, pending: PendingCheck):
        order = pending.order
        vpp = HKVPP1(supported_reports=PSRD1(psrd=[order.standard]), aufsetzpunkt=order.touchdown)
        if order.polling_id:
            vpp.polling_id = order.polling_id
        with self._get_dialog() as dialog:
            response = dialog.send(vpp)
        _refuse_errors(response)
        return self._check_result(order, response, vpp)

    def _decide(self, order):
        codes = [r.code for r in _all(order.response)]
        states, names, reason = [], [], ""
        if order.single is not None:
            states, reason = [str(order.single.result)], str(order.single.na_reason or "")
            names = [str(order.single.close_match_name)] if order.single.close_match_name else []
        for data in order.reports:
            try:
                st, nm, why, notice = read_report(data)
            except ET.ParseError:
                st, nm, why, notice = [""], [], [], ""
            states, names = states + st, names + nm
            reason = reason or ", ".join(why)[:300]
            order.notice = order.notice or notice
        match = bool(states) and all(x == MATCH for x in states)
        worst = MATCH if match else next((x for x in WORST if x in states and x != MATCH), "RVNA")

        if "3945" not in order.tan and any(c in ("0030", "3955") for c in order.tan) and (
                match or not states or "3091" in codes):
            # Freigabe läuft schon; Bestätigung (HKVPA) nur mitschicken, wenn die Bank nicht darauf verzichtet
            vop = SimpleNamespace(vop_id=order.vop_id, vop_single_result=SimpleNamespace(
                result=MATCH if order.vop_id and "3091" not in codes else "MATCH", close_match_name="", na_reason=""))
            return self._need_tan(order.command_seg, order.hitan, order.resume, "3955" in order.tan, vop)
        if "3945" not in order.tan and "3076" in codes and "3091" in codes:  # ohne Freigabe ausgeführt (Bagatelle)
            return self._checked(order.resume(order.command_seg, order.response), order.command_seg, order.response)
        if not order.vop_id:
            raise _not_released(_all(order.response), _own(order.response))
        ask = NeedVOPResponse(SimpleNamespace(vop_id=order.vop_id, vop_single_result=SimpleNamespace(
            result=worst, close_match_name=", ".join(dict.fromkeys(names))[:300], na_reason=reason)), order.command_seg, order.resume)
        ask.notice, ask.count = order.notice, len(states)
        return self.approve_vop_response(ask) if match else ask

    def _need_tan(self, command_seg, hitan, resume, decoupled, vop):
        return NeedTANResponse(command_seg, hitan, resume, self.is_challenge_structured(), decoupled, vop)

    def approve_vop_response(self, challenge: NeedVOPResponse):
        """Auftrag zusammen mit der Bestätigung der Empfängerprüfung erneut einreichen."""
        seg = challenge.command_seg
        tan_seg = self._get_tan_segment(seg, "4")
        with self._get_dialog() as dialog:
            response = dialog.send(HKVPA1(vop_id=challenge.vop_result.vop_id), seg, tan_seg)
        _refuse_errors(response)
        codes = [r.code for r in response.responses(tan_seg)]
        resume = challenge.resume_method
        if any(c in ("0030", "3955") for c in codes):
            state = challenge.vop_result.vop_single_result.result
            vop = SimpleNamespace(vop_id=None, vop_single_result=SimpleNamespace(
                result="MATCH" if state == MATCH else state, close_match_name="", na_reason=""))
            return self._need_tan(seg, response.find_segment_first("HITAN"), resume, "3955" in codes, vop)
        return self._checked(getattr(self, resume)(seg, response), seg, response)

    def send_tan(self, challenge, tan: str):
        if isinstance(challenge, PendingCheck):
            return self._poll_check(challenge)
        return super().send_tan(challenge, tan)

    @staticmethod
    def _checked(result, command_seg, response=None):
        """Ohne Freigabe nur als eingereicht werten, wenn die Bank den Auftrag selbst bestätigt."""
        if isinstance(result, NeedRetryResponse):
            return result
        codes = {r.code for r in result.responses}
        own = {r.code for r in response.responses(command_seg)} if response is not None else codes
        if codes & OPEN or not own & {"0010", "0020"}:
            raise _not_released(result.responses, own)
        return result
