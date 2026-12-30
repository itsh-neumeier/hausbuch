"""Sammelauftrag mit Empfängerprüfung: Ablauf nach FinTS-Spezifikation VOP 1.02 (E.8.1) gegen eine simulierte Bank."""

import pytest
from fints.client import NeedTANResponse, NeedVOPResponse, TransactionResponse
from fints.formals import KTI1, Amount1, Response
from fints.message import FinTSInstituteMessage
from fints.segments.auth import EVPE, HIVPP1, HKTAN7, HITAN7
from fints.segments.dialog import HIRMS2
from fints.segments.transfer import HKCCM1

from app.fints_pay import PayClient, PaymentNotReleased, PendingCheck, read_report

REPORT = """<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.002.001.10"><CstmrPmtStsRpt><OrgnlGrpInfAndSts>
<GrpSts>{g}</GrpSts></OrgnlGrpInfAndSts><OrgnlPmtInfAndSts>{tx}</OrgnlPmtInfAndSts></CstmrPmtStsRpt></Document>"""


def report(*states, name=""):
    info = f"<StsRsnInf><AddtlInf>{name}</AddtlInf></StsRsnInf>" if name else ""
    return REPORT.format(g=states[0], tx="".join(f"<TxInfAndSts><TxSts>{x}</TxSts>{info}</TxInfAndSts>" for x in states)).encode()


class Dialog:
    """Bank-Attrappe: je Nachricht ein Skript {Segmenttyp: [Codes]} plus Datensegmente."""

    def __init__(self, script):
        self.script, self.sent = list(script), []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def send(self, *segs):
        self.sent.append([x.header.type for x in segs])
        self.last = segs
        codes, data = self.script.pop(0)
        out = FinTSInstituteMessage()
        for i, seg in enumerate(segs, 3):
            seg.header.number = i
            if seg.header.type in codes:
                r = HIRMS2(responses=[Response(code=c, reference_element="", text=f"Text {c}",
                                               parameters=["AP1"] if c == "3040" else []) for c in codes[seg.header.type]])
                out += r
                r.header.reference = i
        for d in data:
            out += d
        return out


def client(script):
    c = PayClient.__new__(PayClient)
    c.dialog = Dialog(script)
    c._get_dialog = lambda *a, **k: c.dialog
    c._find_vop_format_for_segment = lambda seg: "sepade.pain.002.001.10.xsd"
    c._need_twostep_tan_for_segment = lambda seg: True
    c._get_tan_segment = lambda seg, p, t=None: HKTAN7(tan_process=p)
    c.is_challenge_structured = lambda: False
    return c


def submit(c):
    seg = HKCCM1(account=KTI1(iban="DE89370400440532013000"), sum_amount=Amount1(amount=5, currency="EUR"),
                 sepa_descriptor="x", sepa_pain_message=b"<x/>")
    return c._send_pay_with_possible_retry(c.dialog, seg, c._continue_sepa_transfer)


def tan():
    return HITAN7(tan_process="4", task_reference="R1", challenge="Bitte freigeben")


def done(c):
    return c.dialog.sent


def test_batch_is_checked_polled_resubmitted_and_released():
    c = client([
        ({"HKVPP": ["3040", "3093"], "HKTAN": ["3945"]}, [HIVPP1(polling_id=b"P1", wait_for_seconds=2)]),
        ({"HKVPP": ["3040", "3093"]}, [HIVPP1(polling_id=b"P1")]),
        ({"HKVPP": ["0020", "3094"]}, [HIVPP1(vop_id=b"V1", payment_status_report=report("RCVC", "RCVC"))]),
        ({"HKCCM": ["0010"], "HKTAN": ["3955"]}, [tan()]),
        ({"HKTAN": ["0020"]}, [tan()]),
    ])
    r = submit(c)
    assert isinstance(r, PendingCheck) and r.decoupled
    r = c.send_tan(r, "")
    assert isinstance(r, PendingCheck) and c.dialog.last[0].aufsetzpunkt == "AP1" and c.dialog.last[0].polling_id == b"P1"
    r = c.send_tan(r, "")  # alles passt → gleich erneut eingereicht, jetzt mit Bestätigung
    assert isinstance(r, NeedTANResponse) and r.decoupled and r.vop_result.vop_single_result.result == "MATCH"
    assert done(c)[-1] == ["HKVPA", "HKCCM", "HKTAN"] and c.dialog.last[0].vop_id == b"V1"
    r = c.send_tan(r, "")
    assert isinstance(r, TransactionResponse) and done(c) == [
        ["HKVPP", "HKCCM", "HKTAN"], ["HKVPP"], ["HKVPP"], ["HKVPA", "HKCCM", "HKTAN"], ["HKTAN"]]


def test_mismatch_asks_and_direct_release_works():
    c = client([({"HKVPP": ["3090"], "HKTAN": ["3945"]}, [HIVPP1(vop_id=b"V", manual_authorization_notice="Achtung",
                                                                  payment_status_report=report("RCVC", "RVMC", name="Max M"))]),
                ({"HKTAN": ["3955"]}, [tan()])])
    r = submit(c)
    assert isinstance(r, NeedVOPResponse) and len(done(c)) == 1  # nichts ohne Zustimmung
    assert (r.vop_result.vop_single_result.result, r.vop_result.vop_single_result.close_match_name, r.notice) == ("RVMC", "Max M", "Achtung")
    assert isinstance(c.approve_vop_response(r), NeedTANResponse) and done(c)[-1][0] == "HKVPA"

    # Einzelüberweisung: Name passt, Freigabe läuft sofort (3091 = Bestätigung nicht nötig)
    single = HIVPP1(vop_id=b"V", vop_single_result=EVPE(result="RCVC"))
    for extra, last in ((["3091"], ["HKTAN"]), ([], ["HKVPA", "HKTAN"])):
        c = client([({"HKVPP": ["0025", *extra], "HKTAN": ["3955"]}, [single, tan()]), ({"HKTAN": ["0020"]}, [tan()])])
        r = submit(c)
        assert isinstance(r, NeedTANResponse) and isinstance(c.send_tan(r, ""), TransactionResponse) and done(c)[-1] == last


@pytest.mark.parametrize("codes", [
    {"HKVPP": ["3090"], "HKTAN": ["3945"]},  # genau dieser Fall galt bisher als „eingereicht“
    {"HKVPP": ["0020"], "HKCCM": ["9210"]}, {"HKVPP": ["0020"]}])
def test_never_reports_success_without_release(codes):
    with pytest.raises(PaymentNotReleased):
        submit(client([(codes, [HIVPP1()])]))


def test_execution_without_tan_and_report_reader():
    c = client([({"HKVPP": ["3091"], "HKCCM": ["0020"], "HKTAN": ["3076"]}, [HIVPP1()])])
    assert isinstance(submit(c), TransactionResponse)
    assert read_report(report("RCVC", "RVNM", name="Erika")) == (["RCVC", "RVNM"], [], ["Erika"], "")


def test_bank_notice_in_pieces_is_not_shown_as_name():
    """Sparkonto als Empfänger: Hinweistext kommt zerlegt mit vorangestelltem Ergebnis, dazu der Grund."""
    infos = "".join(f"<AddtlInf>{x}</AddtlInf>" for x in ("RVNA Wenn Sie zustimmen, kann der Überweisungsbetra",
                                                          "RVNA g auf ein anderes Konto gehen", "RVNA ."))
    tx = "<TxInfAndSts><TxSts>RVNA</TxSts><StsRsnInf><AddtlInf>Empfängerkonto ist kein Zahlungsverkehrskonto</AddtlInf></StsRsnInf></TxInfAndSts>"
    data = REPORT.format(g=f"RVNA</GrpSts><StsRsnInf>{infos}</StsRsnInf><GrpSts>RVNA", tx=tx * 7).encode()
    c = client([({"HKVPP": ["3090"], "HKTAN": ["3945"]}, [HIVPP1(vop_id=b"V", payment_status_report=data)])])
    r = submit(c)
    one = r.vop_result.vop_single_result
    assert (one.result, one.close_match_name, one.na_reason) == ("RVNA", "", "Empfängerkonto ist kein Zahlungsverkehrskonto")
    assert r.notice == "Wenn Sie zustimmen, kann der Überweisungsbetrag auf ein anderes Konto gehen."
