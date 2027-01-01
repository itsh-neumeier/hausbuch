# 🏠 Hausbuch

Selbst gehostete Hausverwaltung für ein Mehrparteienhaus – mit zwei Oberflächen:

- **Hausbuch** (Verwalter): monatliche **Nebenkostenabrechnung** je Partei – Strom inkl. PV/Batterie mit Messwerten
  aus **Home Assistant**, **Victron** (Modbus/VRM) und Shelly, **Fixkosten** (Grundpreis, IPTV …), **Umlagen**
  (Warmwasser, Trinkwasser …), automatischer Import der **aWATTar**-Rechnung, Versand per E-Mail/WhatsApp, PDF je Partei,
  **Mitteilungen** mit Prioritäten, **Abfallkalender**, Benutzer- und Rechteverwaltung.
- **Mein Zuhause** (Mieter): eigene Abrechnungen, Hinweise der Hausverwaltung (z. B. geplante Wasserabschaltung),
  nächste Abfuhrtermine und Push-Benachrichtigungen – im Browser oder als installierte App.

Beide lassen sich als eigene App (PWA) installieren – mit eigenem Namen und eigener Startseite.

## Ablauf pro Monat

1. Rechnung des Stromanbieters (aWATTar) kommt per E-Mail → das Tool prüft das Postfach per IMAP
   (nur lesend) und liest das PDF aus: Zeitraum, Bezug kWh, Arbeitspreis netto (alle Cent/kWh-Positionen),
   Fixkosten netto (Grundpreis, Grundentgelt), Ø Börsenpreis (Position „Stromverbrauch (HOURLY)“), MwSt.
   Alternativ PDF oder `.eml` im Webinterface hochladen oder Werte manuell erfassen.
2. Plausibilitätsprüfung: Summe der Positionen = Rechnungssumme, Ø Arbeitspreis = ausgewiesener Arbeitspreis.
   Je nach Einstellung „Nach dem Import“: **erst prüfen** (Entwurf, Standard), **automatisch, wenn keine
   Hinweise** oder **immer automatisch ohne Validierung** abschließen und per E-Mail versenden.
3. Verbrauchswerte werden aus Home Assistant geladen (Langzeitstatistik, auch Monate rückwirkend).
4. Prüfen, ggf. Werte korrigieren → **Abschließen** → PDFs je Partei bzw. alle als ZIP.
5. Versand per E-Mail an alle Parteien mit hinterlegter Adresse – automatisch beim Abschließen
   (Einstellung) oder per Knopf, mit Versandstatus je Partei.

## Berechnung

**Energiemix des Hauses** (je Abrechnungszeitraum, aus Victron + Stromzähler):

| Quelle | Menge | Preis je kWh |
|---|---|---|
| Netzstrom direkt | Netzbezug − Netz→Batterie | Ø Arbeitspreis lt. Rechnung **brutto** |
| PV-Strom direkt | Gesamtverbrauch − Netz direkt − Batterie-Entladung | Ø Börsenpreis netto + PV-Bereitstellungssatz |
| Batteriestrom aus PV | Entladung × (1 − Netzladeanteil) | Ø Börsenpreis netto + PV-Bereitstellungssatz + Batterieverschleißsatz |
| Batteriestrom aus Netz (Graustrom, dyn. ESS) | Entladung × Netzladeanteil | Ø Börsenpreis netto + Batterieverschleißsatz |

Netzladeanteil = Batterie aus Netz geladen ÷ Batterie geladen gesamt. Alles außer Netzstrom ohne MwSt.

**Je Partei**: Verbrauch (Summe der Shelly-Zähler) × Mix-Anteile × Preis. Der Eigentümer bekommt den
Restverbrauch (Gesamt − andere Parteien − Strom-Umlagen).

| Weitere Positionen | Verteilung |
|---|---|
| Fixkosten Anbieter (Grundpreis, Messstelle) | brutto ÷ Anzahl Parteien (centgenau) |
| Weitere Fixkosten (z. B. IPTV) | Betrag ÷ ausgewählte Parteien |
| Warmwasserbereitung | kWh des Shelly (HA) × Hausstrom-Mix, verteilt nach festen Prozenten; wird vom Restverbrauch des Eigentümers abgezogen |
| Trinkwasser | m³ des Wasserzählers (HA-Adapter) × (Wasser- + Abwasserpreis je m³ aus den Einstellungen), verteilt nach festen Prozenten |
| Sonstige Umlagen | fester Betrag; Verteilung auch nach Verbrauch je Partei (HA-Entität) oder gleichmäßig |


### Rechnungslauf: Leistungen ohne Stromrechnung

Abrechnungen → **Rechnungslauf ohne Stromrechnung** rechnet Fixkosten und feste Umlagen ab, ohne dass eine
Stromrechnung hochgeladen oder erfasst wird. Das geht für jedes Gebäude.
- **Vorauszahlung oder Abrechnung:** Die Art bestimmt den Titel, z. B. „Vorauszahlung Leistungen 01/2027“. Er steht in
  PDF, Mail, Verwendungszweck und Portal. Vorgeschlagen wird bei der Vorauszahlung der laufende Monat (ab dem 16. der
  nächste), bei der Abrechnung der Vormonat.
- **Rechnung an:** eine oder mehrere Parteien; keine Auswahl = alle. Der Anteil an geteilten Kosten ändert sich dadurch
  nicht, Sonderpositionen gelten dann nur für die gewählten Parteien.
- **Leistungen je Partei:** Je Position und Partei ein Haken. Verbrauchsabhängige Umlagen (Strom, Wasser) sind nicht dabei.
- **Sonderpositionen:** freie Zeilen wie eine einmalige Bereitstellungsgebühr oder eine Gutschrift (Minusbetrag), je
  Partei, gleichmäßig oder nach m². Sie lassen sich auch in jeder Nebenkostenabrechnung im Entwurf ergänzen und
  bilden keine Rücklage.
- **Vorlage je Gebäude:** Der Lauf belegt den nächsten Monat vor. Bei neuen Sonderpositionen fragt die App, ob sie in
  die Vorlage sollen oder einmalig bleiben. Die monatliche Automatik eines Leistungs-Gebäudes nutzt die Vorlage ebenfalls.
- **Nichts doppelt:** Was im Monat schon berechnet ist, ist nicht angehakt und verlinkt. Eine Nebenkostenabrechnung mit
  Beginn im selben Monat lässt die im Rechnungslauf berechneten Positionen aus und weist darauf hin.

### Leistungsabrechnung ohne Strom (z. B. IPTV, Internet & Telefon)

Ein Standort, an dem nur wiederkehrende Leistungen abgerechnet werden, wird als eigenes Gebäude angelegt
(Immobilie → Gebäude) mit der **Art „Nur Leistungen ohne Strom“**.
- **Eigene Bezeichnungen:** Der Titel (z. B. „Rechnung Internet & IPTV“) steht als Überschrift in PDF und Mail. Der
  Kurzname (z. B. „IPTV & Internet“) erscheint im Abrechnungstitel „IPTV & Internet 12/2026“, im Verwendungszweck und
  im PDF-Dateinamen. Optional gibt es eigenen Mail-Betreff und Mail-Text je Gebäude (Platzhalter u. a. {titel}, {bezeichnung}).
- **Positionen:** Fixkosten & Umlagen dieses Gebäudes, z. B. IPTV-Bereitstellung 10 € und Internet & Telefon
  29,90 €, für die gewählte Partei. Keine Stromrechnung, keine Zählerwerte; Strom-Abschnitte entfallen in Maske und PDF.
- **Monatlich automatisch:** Am eingestellten Tag wird die Abrechnung für den laufenden Monat (im Voraus) oder den
  Vormonat angelegt, je Monat einmal. Optional wird sie gleich abgeschlossen und per E-Mail/WhatsApp versendet; es
  kommt eine Push-Nachricht an die Verwalter.

### Fixkosten & Umlagen je Gebäude, Vorschau nach Parteien

Jede Fixkosten- und Umlage-Position gehört zu einem Gebäude. Bestehende Positionen werden beim Update dem ersten
Gebäude zugeordnet. Eine Abrechnung nimmt nur die Positionen ihres Gebäudes, und Verwalter sehen nur ihre Gebäude.
Die **Vorschau nach Parteien** auf der Seite Fixkosten & Umlagen zeigt, was mit den aktuellen Einstellungen je Partei
herauskommt. Grundlage sind die Verbrauchswerte und Beträge der letzten Abrechnung; gespeichert wird nichts. Auf der
Bearbeiten-Seite einer Position zeigt die Vorschau nur diese Position.

### Umlage nach Wohnfläche (m²)

Bei jeder Partei lässt sich die **Wohnfläche (m²)** hinterlegen. Es gibt zwei Wege, Kosten danach zu verteilen:
- **Umlagen:** Verteilschlüssel „Nach Wohnfläche (m²)“. Per Haken wählst du die beteiligten Parteien; ohne Haken
  sind alle Parteien mit Fläche beteiligt.
- **Fixkosten:** Aufteilung „nach Wohnfläche (m²)“ statt gleichmäßig.

Der Anteil ist m² der Partei geteilt durch die Summe der beteiligten Flächen. Die Beträge werden centgenau aufgeteilt;
der Rundungsrest geht an die größten Anteile. Auf der Abrechnung steht z. B.
„80,00 m² von 200,00 m² (40,0 %) von 49,33 €“.
## Installation (Docker)

```bash
git clone https://github.com/itsh-neumeier/hausbuch.git
cd hausbuch
cp .env.example .env      # HA_TOKEN, APP_PASSWORD, SMTP_* und IMAP_* eintragen
docker compose up -d --build
```

- **Mein Zuhause** (Mieter): `http://<host>:8000/`
- **Hausbuch** (Verwalter): `http://<host>:8000/admin`

Daten (SQLite) liegen in `./data`. Fertige Images baut GitHub Actions nach `ghcr.io/itsh-neumeier/hausbuch`.

### Portainer

Fertiger Stack in [`portainer/docker-compose.yml`](portainer/docker-compose.yml), nutzt das Image
`ghcr.io/itsh-neumeier/hausbuch` (amd64 + arm64).

1. Portainer → **Stacks → Add stack**, Name `hausbuch`.
2. **Repository**: `https://github.com/itsh-neumeier/hausbuch` (privat: GitHub-Benutzer und ein Token mit Lesezugriff auf
   *Contents* hinterlegen, in Komodo unter *Settings → Providers → Git Accounts*),
   Reference leer lassen (= Standard-Branch), Compose path `portainer/docker-compose.yml`
   – *oder* **Web editor** und den Dateiinhalt einfügen.
3. **Environment variables**: einzeln eintragen oder per *Load variables from .env file* die Vorlage
   [`portainer/stack.env.example`](portainer/stack.env.example) laden und ausfüllen
   (`HA_URL`, `HA_TOKEN`, `APP_PASSWORD`, `SMTP_*`, `IMAP_*` …). Die Compose-Datei setzt sie per
   `${VARIABLE}` ein – eine `stack.env`-Datei wird nicht benötigt.
4. **Deploy the stack** → `http://<host>:8000/` (Mein Zuhause) bzw. `/admin` (Hausbuch), Port über `APP_PORT`.

Daten (SQLite + Original-Rechnungen) liegen im Volume `stromabrechnung-data` – der Name bleibt aus
Kompatibilitätsgründen, damit bestehende Installationen ihre Daten behalten. Updates: Stack → **Pull and redeploy**.

**Umstellung von „immoverwaltung“ bzw. „abrechnung_nebenkosten“:** Das Image erscheint bis auf Weiteres unter allen drei
Namen; Standard der `portainer/docker-compose.yml` ist `ghcr.io/itsh-neumeier/hausbuch`. Dienst, Container und Volume
behalten ihre bisherigen Namen, Daten und Reverse-Proxy-Ziele bleiben also unverändert.
Frühere Adressen (`/billings/…`, `/settings`, `/portal` …) werden automatisch auf `/admin/…` bzw. `/` umgeleitet.

### Container-Image (GHCR)

GitHub Actions testet bei jedem Push und baut danach das Image für `linux/amd64` und `linux/arm64`:

| Tag | Wann |
|---|---|
| `latest` | Push auf den Standard-Branch |
| `<branch>` | jeder Branch, z. B. `claude-stromabrechnung-hausparteien-qif4vp` |
| `sha-<commit>` | jeder Build, für feste Versionen |
| `1.2.3` | Git-Tag `v1.2.3` |

Manuell starten: *Actions → CI → Run workflow*. Sollte Portainer das Image nicht ziehen dürfen, unter
*GitHub → Profil → Packages → hausbuch → Package settings* die Sichtbarkeit auf **Public** stellen
(oder in Portainer die Registry `ghcr.io` mit einem Token mit `read:packages` hinterlegen).

### Home-Assistant-Token

HA → Profil → Sicherheit → *Langlebige Zugriffstoken* → erstellen → in `.env` als `HA_TOKEN`.
Der Token wird nur aus der Umgebung gelesen, nie in der Datenbank oder im Repo gespeichert.

### Anforderungen an die Entitäten

Das Tool liest ausschließlich die **Langzeitstatistik** von Home Assistant (bleibt dauerhaft erhalten,
auch Monate rückwirkend). Zwei Arten von Sensoren funktionieren:

| Sensor | Voraussetzung | Berechnung |
|---|---|---|
| **Zähler** (kWh, Wh, m³) | `state_class: total_increasing` oder `total` | Differenz im Zeitraum – Lücken unkritisch, der Zähler läuft im Gerät weiter |
| **Leistung** (W, kW) | `state_class: measurement` | Σ stündlicher Mittelwert (kW) × 1 h = kWh; negative Stundenmittel (Rückspeisung) zählen als 0 |

Bei Leistungssensoren zeigt die Abrechnung, für wie viel Prozent der Stunden HA Daten hatte, und warnt
unter 98 % (z. B. HA war aus) – fehlende Stunden würden sonst Verbrauch unterschlagen. Für den
Netzbezug und alles, was rechtlich sauber sein soll, sind Zähler vorzuziehen; für Shellys ohne
Energiezähler oder rückwirkende Auswertungen sind Leistungswerte praktisch. Energie wird in kWh,
Leistung in kW, Volumen in m³ abgefragt (HA rechnet um).

## Einrichtung im Webinterface

Jedes Zählerfeld lässt sich als **1 Entität (gesamt)** oder **3 Phasen (L1/L2/L3)** hinterlegen
(z. B. Shelly 3EM je Phase) – die Phasen werden addiert. Alle Entitätsfelder haben einen Knopf **„Aus HA wählen“**: Er lädt die Sensoren live über die
HA-API (Suche, Filter Energie/Wasser, nur mit Langzeitstatistik, aktueller Zählerstand).

1. **Einstellungen**: Entitäten für Netzbezug, Gesamtverbrauch, Batterie entladen/geladen,
   Batterie aus Netz geladen (dyn. ESS), optional PV-Direktverbrauch; PV-Bereitstellungs- und
   Batterieverschleißsatz; Objektanschrift und Gebäude-ID; Absender/IBAN; E-Mail-Vorlage.
2. **Parteien**: Wohneinheit (Name), Wohneinheiten-ID, E-Mail, WhatsApp-Nummer und Versandweg, Shelly-Entitäten; eine Partei als
   *Eigentümer* markieren (bekommt den Restverbrauch).
3. **Fixkosten & Umlagen**: „IPTV-Bereitstellung“ (Betrag, Parteien), „Trinkwasser“ (Menge × Preis,
   Wasserzähler-Entität, €/m³, Prozente) und „Warmwasserbereitung“ (Strom, Shelly-Entität, Prozente).

### WhatsApp-Versand (direkt über die Cloud API oder über n8n)

**Direkt:** offizielle WhatsApp Business Cloud API von Meta, ohne Zusatzdienst. `WA_TOKEN` (dauerhaftes Token eines
Systembenutzers), `WA_PHONE_NUMBER_ID` und `WA_APP_SECRET` in `.env` / Portainer setzen, im Menü **WhatsApp**
„direkt“ wählen. Versand je Partei: PDF hochladen → genehmigte Vorlage (Utility, Kopfzeile *Dokument*, Text mit
{{1}} Name, {{2}} Zeitraum, {{3}} Betrag) senden. Zustellstatus (gesendet → zugestellt → gelesen / Fehler) über den
Meta-Webhook `https://<APP_BASE_URL>/api/whatsapp/webhook` (Prüf-Token steht auf der Seite, Signatur wird mit
`WA_APP_SECRET` geprüft; braucht öffentliches HTTPS – ohne Webhook bleibt der Status „gesendet“).

**Über n8n:** Menü **WhatsApp**: Die App schickt je Partei einen Webhook an n8n (Text, Nummer, PDF als Base64 und
signierter Download-Link, 7 Tage gültig); der n8n-Flow stellt das PDF per WhatsApp zu und meldet das Ergebnis
zurück (💬 *zugestellt* in der Abrechnung). Zwei fertige Flows zum Kopieren bzw. Herunterladen:

- **Evolution API** (selbst gehostet, kostenlos, keine Vorlagen – inoffiziell, Sperrrisiko für die Nummer)
- **WhatsApp Business Cloud API** (Meta, offiziell – braucht eine genehmigte Vorlage mit Dokument-Kopfzeile)

Einrichtung: Flow kopieren → in n8n einfügen (Strg+V) → Knoten *Konfiguration* ausfüllen → aktivieren →
Production-URL des Webhooks und die App-URL (wie n8n die App erreicht) eintragen → „Test senden“.
Bei den Parteien WhatsApp-Nummer und Versandweg (E-Mail / WhatsApp / beides) wählen. Der Versand läuft über
dieselben Knöpfe wie die E-Mail bzw. automatisch beim Abschließen. Die Endpunkte `/api/n8n/…` und `/api/whatsapp/webhook` sind ohne
Basic-Auth erreichbar, aber durch Token, Signatur bzw. signierte Links geschützt.

### Login, Benutzer und Mieterportal

- **Erster Start:** Ist `APP_USER`/`APP_PASSWORD` gesetzt, wird daraus der erste **Super-Admin** angelegt; sonst ist die App
  offen und zeigt einen Hinweis mit Link zur Einrichtung (`/setup`). Danach ist für alle Seiten eine Anmeldung nötig.
- **Rollen** (Menü „Benutzer“): **Super-Admin** (alle Gebäude, Einstellungen, Benutzer, WhatsApp, Postfach),
  **Verwalter** (nur die ihm zugewiesenen Gebäude: Abrechnungen, Parteien, Mitteilungen) und **Mieter** (an eine Partei
  gebunden). Bestehende Verwalter werden beim Update automatisch zu Super-Admins, damit nichts verloren geht. Neue Benutzer ohne Passwort
  bekommen eine **Einladung** per E-Mail (Link 7 Tage gültig).
- **Mieterportal:** je Partei freigeben; Mieter sehen unter „Mein Zuhause“ (Startseite) nur die **abgeschlossenen und
  veröffentlichten** Abrechnungen ihrer Partei (Ansicht + PDF). Veröffentlichen automatisch beim Abschließen
  (abschaltbar) oder je Abrechnung per Knopf. Verwalter können über „Ansicht als Mieter“ prüfen, was sichtbar ist.
- **Gebäude / Multi-Site** (Menü „Gebäude“): jedes Gebäude hat eine Gebäude-ID, Anschrift und Abrechnungstitel;
  Parteien und Abrechnungen (Rechnungen) sind einem Gebäude zugeordnet. Der Super-Admin weist jedem Gebäude die
  zuständigen Verwalter zu. Ein **Foto des Standorts** lässt sich hochladen und im Editor zuschneiden (verschieben,
  zoomen); es erscheint als rundes Avatar in der Übersicht „Mein Zuhause“. Bei nur einem Gebäude werden die Angaben
  aus den Einstellungen („Objekt“) automatisch übernommen.
- **Passwort vergessen:** Link per E-Mail über den eingerichteten Mailversand (SMTP), 1 Stunde gültig, nur einmal nutzbar.
- Sicherheit: Passwörter PBKDF2-SHA256 (600 000 Runden), signierte HttpOnly-Cookies (SameSite=Lax, „dauerhaft angemeldet
  bleiben“ – 400 Tage, bei jeder Nutzung automatisch verlängert), Sperre nach 5 Fehlversuchen, Passwortänderung meldet andere Sitzungen ab. Optional `APP_SECRET_KEY` als
  fester Cookie-Schlüssel (sonst automatisch erzeugt und in der Datenbank gespeichert).
- **Zwei-Faktor-Anmeldung (TOTP):** Unter „Mein Konto → Zwei-Faktor-Anmeldung“ mit einer Authenticator-App einrichten
  (QR-Code, 6-stellige Codes, 10 Wiederherstellungscodes). Für Verwalter und Super-Admins ist das **Pflicht**
  (Benutzer → Sicherheit, abschaltbar): Ohne eingerichtete 2FA führt jede Verwalterseite zur Einrichtung. Mit 2FA ist
  Basic-Auth für Skripte gesperrt; dafür API-Schlüssel nutzen. Der Super-Admin kann die 2FA eines Benutzers zurücksetzen.
  Notfall (eigenes Handy weg, keine Codes): `APP_2FA_RESET=<benutzername>` setzen, Container neu starten, danach die
  Variable wieder leeren.
- **Finanzen mit Fingerabdruck:** Bietet das Gerät Fingerabdruck oder Gesichtserkennung (WebAuthn, nur über HTTPS), lässt
  sich der Finanzbereich damit sperren: Hinweis in der Finanzübersicht oder „Mein Konto“. Die Anmeldung bleibt bestehen,
  Finanzen, Rücklagen, Benutzer und API-Schlüssel öffnen sich erst nach dem Scan: bei jedem neuen Öffnen der App,
  nach 2 Minuten im Hintergrund und nach 10 Minuten ohne Nutzung. Gilt je Gerät und Domain. Ausweg ohne Scan: Code aus der Authenticator-App. Gespeichert wird nur der
  öffentliche Schlüssel. Der Proxy muss den `Host` durchreichen.

### Eigene Domain für die Verwaltung

Mieter und Verwalter können getrennte Adressen bekommen. Beide zeigen auf denselben Container (Port 8000):

```
APP_BASE_URL=https://zuhause.example.de        # Mieter
ADMIN_BASE_URL=https://verwaltung.example.de   # Verwaltung
```

- DNS-Eintrag und Reverse-Proxy (mit TLS-Zertifikat) für die zweite Domain anlegen. Der Proxy muss den `Host`-Header
  durchreichen (nginx: `proxy_set_header Host $host;`).
- Auf der Mieter-Domain ist der Verwalterbereich gesperrt: `/admin…` leitet zur Verwaltungs-Domain weiter, eine
  Verwalter-Anmeldung gilt dort nicht. Umgekehrt melden sich Mieter nur auf ihrer Domain an.
- Links in Mails führen jeweils auf die passende Domain. Webhooks (`/api/v1`, `/api/n8n`, `/api/whatsapp`) laufen auf beiden.
- Aufrufe über IP-Adresse oder andere Hostnamen bleiben ohne Trennung (Notzugang im eigenen Netz).
- Verwalter melden sich nach der Umstellung einmal neu an, installieren die App neu und aktivieren dort Push.
- Ohne `ADMIN_BASE_URL` bleibt alles auf einer Adresse.

### Darstellung

- **Hell / Dunkel:** im Menü „🌓 Automatisch → ☀️ Hell → 🌙 Dunkel“ umschalten; gilt für das jeweilige Gerät (Cookie),
  „Automatisch“ folgt der Systemeinstellung.
- **Farbe der oberen Leiste:** unter „Benutzer → Mieterportal“ je App (Mieter / Verwalter) wählbar – färbt die
  Statusleiste der installierten App und den Streifen oben auf der Seite.

### Push-Benachrichtigungen (PWA)

Unter „Mein Konto“, im Mieterportal und auf der Seite „📲 App“: **„Auf diesem Gerät aktivieren“**. Mieter werden
benachrichtigt, sobald eine Abrechnung ihrer Partei veröffentlicht wird (je Abrechnung nur einmal), Verwalter bei einer
neu eingegangenen Stromrechnung – mit Inhalt (Betrag, Zeitraum, kWh, Hinweise). Unter „Benutzer → Benachrichtigungen
(global)“ legt der Verwalter fest, welche Ereignisse melden: neue Abrechnung (Mieter), Rechnungseingang, Versand,
Fehler (Versand, Postfach, WhatsApp) und optional WhatsApp zugestellt/gelesen. Ein Tipp öffnet die Abrechnung. Web Push nach RFC 8291/8292
(Ende-zu-Ende verschlüsselt, VAPID-Schlüssel erzeugt die App selbst – kein Firebase-Konto nötig, optional fester
Schlüssel über `VAPID_PRIVATE_KEY`). Voraussetzung: HTTPS; auf dem iPhone nur in der installierten App (iOS 16.4+).

### Mitteilungen & Hinweise (Broadcast / Unicast)

Menü **Mitteilungen**: Nachricht an **alle Parteien** oder **ausgewählte Parteien** – per Push, optional zusätzlich per
E-Mail. Farbige Kategorien: ℹ️ Information, 📅 Termin, 🔧 Wartung / geplante Arbeiten, ⛔ Abschaltung, ✅ Erledigt.
**Geplante Ereignisse** (Beginn/Ende) stehen im Mieterportal oben, bis sie vorbei sind (oder bis „Anzeigen bis“);
📌 angeheftete Hinweise bleiben dauerhaft bis zum Archivieren. Optional **Erinnerung am Vortag** per Push.
Mitteilungen ohne Datum erscheinen im Verlauf. **Priorität** je Mitteilung: ⚪ Niedrig (still), 🔵 Normal, 🟠 Hoch (sofortige
Zustellung, bleibt stehen), 🔴 Dringend (zusätzlich Vibration, ganz oben mit rotem Rahmen, Betreff „[Dringend]“).
Vorbei, aber noch nicht archiviert: im Portal grau unter **„✓ Abgeschlossen“** (Termin durchgestrichen, 14 Tage lang),
danach im Verlauf mit Kennzeichnung – so kann ein vergangener Hinweis nicht mit einem aktuellen verwechselt werden.
Systemmeldungen: Fehler = hoch, Versand/Zustellung = niedrig, Rechnungseingang mit Hinweisen = hoch.

### Rücklagen (zeitversetzte Zahlungen, SEPA-Datei)

Für Kosten, die monatlich abgerechnet, aber erst später bezahlt werden (Wassergeld, IPTV, Kaminkehrer):

1. Unter **Fixkosten & Umlagen** bei der Position „Rücklage bilden“ anhaken, optional den Zweck (z. B. `WASSERGELD`).
2. Unter **Rücklagen → Konten** Hauptkonto und Rücklagenkonto (Inhaber, IBAN, optional BIC) speichern. Der Inhaber muss
   so geschrieben sein wie bei der Bank, weil die Bank beim Hochladen Name und IBAN abgleicht.
3. Nach dem Abschließen einer Abrechnung erscheinen die offenen Beträge **je Partei und Position**, z. B. mit dem
   Verwendungszweck `RUECKLAGE AUS NEBENKOSTENABRECHNUNG 09/2026 MIETER FAMILIE ZWEIG GID: 134 WE-1 WASSERGELD 30,34 EUR`.
   „SEPA-Datei erzeugen“ liefert eine Sammelüberweisung (pain.001.001.09, wahlweise .03) als eine logische Datei mit
   Ausführungsdatum; der Dateiname enthält nur erlaubte Zeichen. Hochladen im Online-Banking unter „Datei-Übergabe“.
4. Nach der Ausführung **„✓ Ausgeführt“ bestätigen**. Erst dann zählt der Betrag im **virtuellen Rücklagenkonto**
   (Stand gesamt und je Position). Eine abgelehnte Datei „Verwerfen“: Die Posten sind dann wieder offen.
5. **Rechnung fällig:** Position und Betrag wählen (der aktuelle Stand ist vorbelegt). Erzeugt wird eine
   SEPA-Gutschrift vom Rücklagenkonto aufs Hauptkonto, die nach der Ausführung ebenfalls bestätigt wird.

Weitere Optionen: Rücklagen erst ab einem Abrechnungsmonat, Anteil des Eigentümers ein- oder ausschließen
(Verwendungszweck „EIGENTUEMER …“), Anfangsbestand buchen.

**Feste Rücklagen außerhalb der Abrechnung** (z. B. Grundsteuer, Wohngebäudeversicherung): Jahresbetrag und Rhythmus
eintragen (monatlich, vierteljährlich, halbjährlich, jährlich). Der Anteil erscheint ab dem Startmonat bei den offenen
Zuführungen, z. B. `RUECKLAGE GRUNDSTEUER 11/2026 GID: 134 41,50 EUR`, und kommt mit in dieselbe SEPA-Datei.

**Rücklagen-Töpfe für Immobilie und Privates:** Ein Topf läuft entweder als **Dauerauftrag** der Bank (die App
ordnet die Umsätze per Stichwort zu) oder als **SEPA-Datei** aus der App. „Daueraufträge erkennen“ legt aus den
regelmäßigen Gutschriften im Kontoauszug die Töpfe an. Je Topf zeigt die Übersicht Soll (Jahresbetrag / 12),
den aktuellen Dauerauftrag, das Ist der letzten 12 Monate, die Ausgaben und den Stand; weicht der Dauerauftrag vom
Soll ab, steht ein Hinweis dabei. Die **Kontostände** von Haupt- und Rücklagenkonto kommen aus dem CAMT-Auszug;
„frei / nicht zugeordnet“ ist der Kontostand minus die Summe der Töpfe. Töpfe aus Abrechnungen
(Fixkosten/Umlagen mit Rücklage) stehen direkt unter „Immobilie“, mit dem Betrag der letzten Abrechnung und „Bearbeiten“.

**Monatlicher Sammelauftrag statt Daueraufträgen:** „Umstellen“ stellt alle Dauerauftrags-Töpfe ab einem Monat
auf SEPA-Dateien um. Danach entstehen jeden Monat zwei Sammelaufträge:
1. **Rücklagen (Zuführungen)**, vom Hauptkonto aufs Rücklagenkonto.
   Beispiel: `RUECKLAGE GRUNDSTEUER 12/2026 GID: 134 49,33 EUR`.
2. **Gutschriften**, vom Rücklagenkonto aufs Hauptkonto, für Rechnungen, die vom Hauptkonto bezahlt wurden.
   Beispiel: `GUTSCHRIFT RUECKLAGE GRUNDSTEUER GID: 134 RECHNUNG GEMEINDE MUSTERSTADT 16.11.2026 147,99 EUR`.
   Je Topf (bzw. Fixkosten-/Umlage-Position) legt „Rechnung kommt von“ fest, welche Abbuchungen des Hauptkontos dazu
   gehören. Komma bedeutet „oder“, `&` bedeutet „und“, z. B. `GEMEINDE MUSTERSTADT & zweck:GRUNDSTEUER`.
   - Frühere Auszahlungen aus dem Topf (±21 Tage) werden angerechnet. Rechnungen gelten dann als
     „vermutlich erstattet“ bzw. „teilweise erstattet“.
   - Einzelne Rechnungen lassen sich als „erstattet“ oder „nicht erstatten“ markieren.

Töpfe mit dem Weg **„Manuell (geschützt)“** (z. B. Urlaub) bekommen keine Sammelaufträge, keine Gutschriften und werden
beim Umstellen nicht verändert; dort zählen nur Buchungen, die man selbst zuordnet.

Jeder Verwendungszweck enthält den Zweck des Topfs (z. B. `GRUNDSTEUER`). So ordnet der Kontoabgleich
die Umsätze wieder dem richtigen Topf zu. Alte Schreibweisen trägt man unter „Stichworte“ ein.

**Kontoabgleich:** Im Online-Banking die Umsätze von Haupt- und Rücklagenkonto exportieren, als
**XML (CAMT V8 – gebuchte Umsätze)**, auch als ZIP; CSV geht ebenfalls. Unter „Rücklagen → Kontoabgleich“ hochladen.
- Das Konto wird an der IBAN erkannt. Vom Hauptkonto werden nur Umsätze mit Bezug zum Rücklagenkonto übernommen.
- Bereits eingelesene Umsätze werden beim erneuten Import nicht doppelt angelegt.
- Zu jedem Umsatz schlägt die App die passende Überweisung vor. ★ heißt gleiche End-to-End- bzw. Sammler-Referenz.
  Du bestätigst den Vorschlag oder wählst eine andere Buchung; eindeutige Treffer lassen sich gesammelt bestätigen.
- Sind alle Überweisungen einer SEPA-Datei gefunden, gilt sie automatisch als ausgeführt.
- Ein eingereichter Auftrag steht als **unterwegs** neben dem Topf und zählt erst, wenn die Buchung im Auszug des
  Rücklagenkontos steht. Buchungen mit eindeutiger Referenz ordnet die App beim Abruf selbst zu.
- Fehlt die Buchung drei Bankarbeitstage nach der Ausführung, warnt die App (Rücklagen, „Zu erledigen“, Kassenprüfung
  und einmal per Push). Erst im Online-Banking prüfen, dann „Ist angekommen“ oder „Wurde nicht ausgeführt“ wählen.
  Ohne Kontoauszug des Rücklagenkontos zählt wie bisher die bestätigte Ausführung.
- „Noch nicht im Kontoauszug gefunden“ zeigt, was noch offen ist.
- Fremde Umsätze (z. B. Zinsen oder frühere Gutschriften) lassen sich einer Position zubuchen oder ausblenden.

### Selbstkredit aus den Rücklagen

Unter Rücklagen → 💳 Selbstkredit kurzfristig Geld aus den freien Rücklagen aufs Hauptkonto leihen.
- **Rückzahlung:** in Monatsraten ab dem Folgemonat, Laufzeit frei wählbar, automatisch im monatlichen Sammelauftrag
  (Topf „Selbstkredit · …“, das Minus ist der offene Betrag). Nach der letzten Rate gilt er als getilgt.
- **Nur wenn tragbar:** Der Betrag muss frei sein (Freies Vermögen und nicht zugeordnetes Geld, abzüglich laufender
  Selbstkredite). Die Rate muss zusammen mit laufenden Raten in den durchschnittlichen Monatsüberschuss des
  Hauptkontos der letzten 3 Monate passen.
- **Über 4 Monate** erscheint ein Hinweis mit Rate und Enddatum, der eigens bestätigt werden muss. Laufende Selbstkredite
  werden beim Leihen angezeigt; ausgezahltes Kreditgeld zählt nicht als Überschuss.
- **Auszahlung:** per FinTS (Umbuchung vom Sparkonto) nach Bestätigung „AUSFÜHREN“ und pushTAN, sonst als
  Datei bzw. Überweisungsvorlage.

### Finanzen (Online-Banking, nur Super-Admin)

Aufbau wie im Online-Banking, am Desktop mit Reitern, am Handy mit fester Leiste unten:

- **Übersicht:** Guthaben, Kredite, alle Konten nach Art, „Zu erledigen“ (offene TAN-Freigaben, Aufträge, Gutschriften,
  Kontoabgleich, Umsätze ohne Kategorie …), Budgets, Rücklagen, nächste Zahlungen und letzte Umsätze.
- **Umsätze:** alle Konten zusammen oder einzeln, nach Tagen gruppiert. Suche nach Name, Zweck, IBAN oder Betrag, Filter nach
  Zeitraum/Monat, Eingang/Ausgang und Kategorie, Export als CSV. Ein Klick auf den Umsatz zeigt Von/An mit IBAN und
  ändert die Kategorie. Eigene Umbuchungen erscheinen in „Alle Konten“ nur einmal.
- **Zahlungen:** Überweisung (mit bisherigen Empfängern), Umbuchung zwischen eigenen Konten, vorbereitete Aufträge der App.
- **Rücklagen:** Töpfe, Zuführen, Gutschriften, Abgleich, Buchungen, Selbstkredit, Konten & Monatslauf.
- **Monat** (Monatsübersicht): Einnahmen, Ausgaben, Rücklagen und was übrig ist; je Kategorie Limit, Vergleich zum
  Vormonat und aufklappbar alle Empfänger, dazu größte Einzelausgaben und Verlauf über 6 Monate. Umbuchungen auf eigene
  Konten zählen nicht als Ausgabe. Grundlage ist das Hauptkonto.
- **Bemerkungen:** Zu jedem Umsatz lässt sich ein eigener Text speichern (Zeile öffnen → „Bemerkung“). Er steht direkt in der
  Umsatzliste, in Suche und CSV; bei Umbuchungen gilt er für beide Seiten. „Umsätze → Bemerkungen“ zeigt alle auf einer Seite.
- **Lastschriften:** Mandate werden an Gläubiger-ID und Mandatsreferenz erkannt. „Umsätze → Lastschriften“ listet sie; ein eigener
  Name (z. B. wem das Kundenkonto gehört) steht dann bei jeder Abbuchung, in Suche und Monatsübersicht. Optional mit fester Kategorie.
  Bei Kartenzahlungen wird die Kartenfolgenummer im Verwendungszweck erkannt; so lässt sich eintragen, wer welche Karte nutzt.
  Die Umsatzliste zeigt dafür ein Kartensymbol und lässt sich auf Kartenzahlungen oder eine Karte eingrenzen.
- **Rolle „Online-Banking“** (Benutzer anlegen, z. B. für den Partner): Umsätze, Überweisungen, Umbuchungen, vorbereitete
  Aufträge, Budget, Limits, Gegenrechnen und Rücklagen (nur ansehen). Immobilie, Bankzugang, Einstellungen, Benutzer und
  Kassenprüfung sind gesperrt; Zwei-Faktor-Anmeldung ist immer Pflicht. Die TAN kommt auf das Gerät, das zum
  hinterlegten Bankzugang gehört.
- **PayPal, Klarna & Co.:** Maßgeblich ist der Händler aus dem Verwendungszweck („Ihr Einkauf bei Spotify AB“), erst danach
  der Zahlungsdienst. „Künftig immer“ merkt sich deshalb den Händler, nicht PayPal.
- **Gegenrechnen** (Umsatz aufklappen → Gegenrechnen): Zahlt jemand eine Auslage zurück, lässt sich der Eingang auf eine
  oder mehrere Ausgaben verteilen, auch in Teilbeträgen; ebenso umgekehrt von der Ausgabe aus. Auch eine
  Umbuchung vom eigenen Konto (Rücklage, Selbstkredit) kann eine Ausgabe decken. Der verrechnete Betrag
  zählt nicht in Limits, Budget und Monatsübersicht. Kontostand und Umsätze bleiben, wie sie sind.
- **Budget** und **Prüfung** (Kassenprüfung).
- **Finanzmonat:** von Gehalt zu Gehalt, Gehaltstag in den Einstellungen (Standard 25). Kommt das Gehalt wegen
  Wochenende oder Feiertag bis zu 5 Tage früher, beginnt der Monat mit dem Eingang; ein zweites Gehalt danach beginnt
  keinen neuen. Der 25.12. bis 24.01. heißt „Januar“. Umstellbar auf Kalendermonat.
- **Limits festlegen** (Budget → Limits festlegen): alle Kategorien in einer Liste mit Durchschnitt und Vorschlag, daneben
  die Rechnung, ob die Limits zu den Einnahmen passen. Limits für Fixkosten warnen nur bei Überschreitung.
- **Einstellungen:** Bankzugang & Konten, Kategorien, Planung & Kontoauszug.

#### Budget und Spielraum

Wie viel kann bis Monatsende – oder bis zum nächsten Gehalt – noch ausgegeben werden, ohne ins Minus zu gehen?
Grundlage ist der Kontoauszug des Hauptkontos (CAMT/CSV). Derselbe Upload füllt auch den Rücklagen-Abgleich.
- **Spielraum:** der tiefste voraussichtliche Kontostand bis Periodenende minus Puffer. Er ergibt sich aus Kontostand
  plus erwarteten Eingängen minus erwarteten Fixkosten, tagesgenau gerechnet. Angezeigt werden auch der Betrag
  pro Tag und „frei nach Budgets“.
- **Firmensymbole** (Einstellungen → Firmensymbole): bekannte Firmen erkennt die App selbst und lädt das Symbol einmal von der
  Website der Firma in die eigene Datenbank. Auf Wunsch findet die KI per Websuche die Website neuer Firmen, dafür gehen nur
  die Namen der Empfänger raus (auch Privatpersonen, aber keine Bewohner, Praxen und Kanzleien). Alternativ Website eintragen oder Bild hochladen.
- **KI-Zugänge** (Einstellungen → KI-Zugänge): mehrere Schlüssel für OpenAI und Google Gemini, je Zugang wählbar für Finanzprüfung,
  Kategorien und Firmensymbole. Fällt einer aus, übernimmt der nächste. Der Token-Verbrauch wird je Zugang und Zweck protokolliert.
- **Konten ausschließen** (Einstellungen → Bankzugang & Konten): „nicht ins Guthaben rechnen“ nimmt ein Konto aus Guthaben und Netto; es steht in der Übersicht eingeklappt.
- **Monatsübersicht:** Im laufenden Monat stehen geplante Einnahmen mit Datum in der Liste, die Kacheln nennen die noch geplanten Beträge.
- **Jeden Monat erwarten:** Regelmäßige Zahlungen erkennt die Vorschau selbst (3 der letzten 4 Monate). Fehlt eine, lässt sie sich am Umsatz markieren.
- **Ladeanzeige:** Balken und Hinweis bei Seitenwechsel und Absenden (nicht bei Downloads). Firmensymbole werden ohne Neuladen gespeichert.
- **Dispo-Rahmen** (Einstellungen → Planung): zählt nie als verfügbares Geld. Er stuft die Warnungen ab (Puffer angegriffen, Konto
  rutscht in den Dispo, Dispo reicht nicht) samt Push. Die Budget-Seite zeigt je Monat den tiefsten Stand und die Tage im Minus.
- Regelmäßige Zahlungen, die keine sind (z. B. einzelne Ausgleiche), lassen sich in der Vorschau ausblenden.
- **Budgets je Kategorie** (Lebensmittel, Drogerie, Tanken …) mit Fortschrittsbalken. Als Vorschlag dient der
  Durchschnitt der letzten 3 Monate.
- **Wiederkehrende Einnahmen und Fixkosten** (Gehalt, Kredit, Versicherungen, Daueraufträge) werden erkannt:
  mindestens 3 der letzten 4 Monate mit ähnlichem Betrag. Noch nicht gebuchte fließen in die Vorschau ein.
- **Kategorien mit Regeln** (Empfängername, `zweck:…`, `iban:…`, `*` als Platzhalter). Umsätze lassen sich per Klick
  zuordnen; „als Regel merken“ übernimmt den Empfänger für künftige Umsätze.

### Bankzugang per FinTS (nur Super-Admin)

Direkte Verbindung zur Bank (FinTS 3.0, PIN/TAN, z. B. Sparkasse mit S-pushTAN), unter Finanzen → Bankzugang (FinTS).
- **Voraussetzung:** eine FinTS-Produktregistrierung der Deutschen Kreditwirtschaft. Sie wird in der App eingetragen
  oder per `FINTS_PRODUCT_ID` gesetzt und gehört nicht ins Repository. Neue Registrierungen spielen die Banken erst
  nach einigen Tagen ein.
- **Bankzugang:** BLZ, FinTS-Adresse, Anmeldename, PIN. Die PIN wird optional verschlüsselt gespeichert; das ist nötig
  für den täglichen automatischen Abruf. Schlüssel: `APP_ENCRYPTION_KEY`, sonst die Datei `.secret.key` im Datenordner.
- **Konten abrufen:** zeigt alle Konten mit Art/Produkt, Rolle in der App (Hauptkonto, Rücklagenkonto, Finanzplanung)
  und den laut Bank erlaubten Geschäftsvorfällen, z. B. ob vom Sparkonto überwiesen werden darf.
- **Umsätze & Salden abrufen:** camt-Umsätze wie beim Datei-Import für Finanzplanung und Rücklagen-Abgleich,
  ohne Dubletten zu bereits hochgeladenen Auszügen. Automatisch zu einstellbaren Uhrzeiten (Standard 7, 13 und 19 Uhr)
  und per „🔄 Jetzt aktualisieren“ auf Finanzen, Rücklagen und Bankzugang. Etwa alle 90 Tage verlangt die Bank
  eine pushTAN-Freigabe; die Seite fragt den Status selbst ab.
- **Vorgemerkte Umsätze** werden mit abgerufen, als „vorgemerkt“ markiert und in Budgets und Spielraum
  berücksichtigt. Sobald die Bank sie bucht, wird die Vormerkung ersetzt, ohne Dublette; Kategorie und Zuordnung
  bleiben. Stornierte Vormerkungen verschwinden beim nächsten Abruf.
- **Nach jedem Auftrag** werden die beteiligten Konten im selben Bankdialog gleich neu abgerufen (keine weitere TAN).
- **Sofort einreichen** (Rücklagen → Konten, je Gebäude): Neue Aufträge (Sammelauftrag, Gutschriften) gehen direkt
  an die Bank. Der Monatslauf bereitet den Auftrag am Versandtag vor und bucht ihn am Ausführungstag ab 6 Uhr selbst.
  Verlangt die Bank eine TAN, wartet er bis zu 4 Minuten und meldet sich sonst per Push. Die Mail kommt ohne XML-Anhang.
- **Buchungspaket:** Aufträge zwischen eigenen Konten desselben Zugangs bleiben in der App ein Auftrag, gehen aber Posten
  für Posten als Umbuchung an die Bank (oder als Einzelüberweisung, wenn sie keine Umbuchung erlaubt). Umbuchungen bucht
  die Bank sofort. Der Stand wird je Posten gesichert: Ein abgelehnter Posten bleibt offen, erneutes Einreichen schickt nur
  die offenen. Bricht die Verbindung mitten in einem Posten ab, gilt er als „unklar“ und wird erst wieder gesendet, wenn du
  im Online-Banking geprüft und „Wurde nicht gebucht“ gewählt hast. Für eine Ausführung in der Zukunft braucht die App die
  gespeicherte PIN, denn Umbuchungen gibt es nicht als Terminauftrag.
- **Aufträge einreichen:** offene SEPA-Aufträge der App (Sammelauftrag Rücklagen, Gutschriften, Überweisung vom
  Sparkonto mit Kennung) mit TAN freigeben. An fremde Konten geht eine Zukunfts-Ausführung als Termin(sammel)überweisung, oder du wählst
  „sofort ausführen“. Danach gilt der Auftrag als eingereicht und zählt in den Töpfen, sobald das Geld gebucht ist. Erlaubt die Bank keine
  Sammelüberweisung, werden die Überweisungen einzeln eingereicht.
- **Empfängerprüfung bei Sammelaufträgen:** Die Bank prüft erst alle Empfängernamen, danach reicht die App den Auftrag
  mit der Bestätigung erneut ein und die TAN-Freigabe kommt. Weicht ein Name ab, fragt die App vorher nach. Als
  eingereicht gilt ein Auftrag nur nach der Freigabe oder wenn die Bank die Ausführung ausdrücklich bestätigt.
- **Kontonamen:** Jedes Konto bekommt einen frei wählbaren Namen (z. B. „Hauptkonto“, „Tagesgeld“). Der Name
  erscheint überall unter Finanzen, auch als Gegenseite bei Überträgen zwischen eigenen Konten.
- **Umsätze je Konto** (Finanzen → Konto wählen): alle abgerufenen Umsätze jedes Kontos, auch Tagesgeld- und
  Sparkonten, mit „von → an“, Name und IBAN beider Seiten, vorgemerkt/gebucht, Suche und Zeitraum. Ältere Umsätze
  lädt „Umsätze & Salden abrufen“ mit Startdatum.
- **Übertrag / Überweisung:** zwischen den eigenen Konten (z. B. Giro → Aktivsparen) oder an ein anderes Konto.
- **Empfängerprüfung (VoP):** Bei Abweichung des Empfängernamens zeigt die App das Ergebnis der Bank; ausgeführt wird
  nur nach ausdrücklicher Bestätigung.

### Kassenprüfung mit KI (nur Super-Admin)

Unter Finanzen → Kassenprüfung (KI) prüft die App Rücklagen, Kontoabgleich, Konto/Spielraum und Budgets.
- **Regelprüfung in der App:** Topf im Minus, Töpfe vs. Kontostand, zu wenig angesparte Töpfe, nicht zugeordnete
  Umsätze, unbestätigte Aufträge, offene Gutschriften, überschrittene Budgets, drohendes Minus.
- **Bewertung durch die KI** (optional, OpenAI oder Gemini, siehe KI-Zugänge,
  Standard `gpt-5-mini`): Die KI bewertet, ergänzt Auffälligkeiten (Ausreißer, Doppelzahlungen, neue Empfänger,
  Preissteigerungen) und schlägt Maßnahmen vor. Die Antwort kommt als festes JSON-Schema zurück.
- **Pseudonymisiert:** keine IBAN, Namen, Verwendungszwecke, Gebäude- oder Topfnamen. Töpfe, Empfänger, Konten und
  Gebäude werden zu Zufallskennungen (neu je Prüfung), Topfnamen nur als allgemeine Art (z. B. „Versicherung“).
  Beträge werden mit einem geheimen Faktor verzerrt, Zeitangaben sind relativ. Vor dem Versand prüft die App die
  Anfrage auf echte Namen und IBANs und sendet im Zweifel nicht. Die Antwort wird lokal wieder den echten Töpfen
  und Euro-Beträgen zugeordnet.
- **Kostenloser OpenAI-Zugang:** „Speichern & testen“ unter KI-Zugänge probiert das eingetragene Modell mit einer Mini-Anfrage
  aus. Ist es für den Zugang nicht freigegeben oder ist das Kontingent erschöpft, stellt die App automatisch ein
  günstiges Modell ein, das funktioniert (mini vor nano). Fehler wie „Kontingent aufgebraucht“ oder „zu viele
  Anfragen“ werden verständlich angezeigt. Eine Prüfung ist genau eine Anfrage.
- **Vorschläge direkt umsetzen:** Töpfe im Minus per Knopf aus „Freies Vermögen“ auffüllen (nur in der App) oder
  per FinTS vom Hauptkonto (Betrag änderbar); eine Differenz zwischen Kontostand und Töpfen einem Topf zuweisen.
- **Bestätigung „AUSFÜHREN“:** Vor jedem Bankauftrag (Einreichen, Übertrag, Auffüllen, sofortiges Einreichen neuer
  Aufträge) erscheint ein Popup. Erst nach Eingabe von AUSFÜHREN wird eingereicht; das wird auch serverseitig geprüft.
- **Vorschau „Was geht raus?“** zeigt die genaue Anfrage. Berichte werden gespeichert, Befunde lassen sich abhaken.
  Optional prüft die App einmal im Monat automatisch, mit Push-Nachricht.

### Lernende Kategorisierung (Finanzen → Einstellungen → Kategorien)

- **Lernmodell:** lernt aus allen kategorisierten Umsätzen (Empfänger, Wörter im Verwendungszweck, IBAN, Richtung,
  Betragsgröße) und zeigt bei offenen Umsätzen einen Vorschlag mit Wahrscheinlichkeit (💡). Sichere Vorschläge
  (ab 90 %) lassen sich gesammelt übernehmen.
- **Lernspeicher:** Übernommene Zuordnungen Empfänger → Kategorie gelten danach automatisch für alle, auch künftigen,
  Umsätze dieses Empfängers. Regeln der Kategorien haben Vorrang. Einträge lassen sich wieder „vergessen“.
- **KI-Kategorisierung:** nur für Empfänger, die das Modell nicht sicher kennt. Es gehen nur Händler- und
  Firmennamen (ohne Nummern) und die Kategorienamen raus; keine Beträge, Daten, IBANs oder Verwendungszwecke.
  Empfänger, die wie Personen aussehen, werden nicht gesendet. Vorschau „Was geht raus?“, Übernahme per Haken.

### Webhook-API (n8n, Home Assistant)

Menü **API** (nur Super-Admin): API-Schlüssel anlegen (optional auf Gebäude beschränkt, optional ohne Recht auf
Verwalter-Benachrichtigungen). Der Schlüssel wird nur einmal angezeigt, gespeichert ist nur sein SHA-256-Hash.

```bash
curl -X POST https://<host>/api/v1/notify -H 'X-Api-Key: imv_…' -H 'Content-Type: application/json' \
  -d '{"title": "Wasser wird abgestellt", "body": "Morgen 9–12 Uhr", "priority": "high", "category": "abschaltung"}'
```

- `audience`: `tenants` (Standard), `admins` oder `all`; `parties`: IDs, Wohnungsnummern oder Namen (leer = alle
  Parteien → Broadcast); `building`: Gebäude-ID oder -Code.
- `persist` (Standard `true`) zeigt die Nachricht zusätzlich als Mitteilung in „Mein Zuhause“, `false` = nur Push;
  `mail: true` zusätzlich per E-Mail. Außerdem `priority`, `category`, `pinned`, `event_start`/`event_end`, `remind`.
- `GET /api/v1/ping` prüft den Schlüssel, `GET /api/v1/parties` liefert die erlaubten Gebäude und Parteien.
- **Lesezugang zur Prüfung:** Ein Lese-Schlüssel (7, 30 oder 90 Tage gültig) erlaubt nur `GET /api/v1/check` über die
  Verwaltungs-Domain: Töpfe, Rücklagen-Buchungen, offene Zuführungen, erkannte Rechnungen und die Einstellungen dazu.
  IBANs gekürzt, Personennamen ersetzt, keine PIN oder Passwörter. „Ansehen, was gelesen wird“ zeigt genau diese Daten.
- Fertige Beispiele zum Kopieren (curl, Home-Assistant-`rest_command` mit Automation, n8n-Flow) stehen auf der Seite.
  Höchstens 60 Aufrufe pro Minute und Schlüssel.

### Abfallkalender (ICS)

Menü **Abfall**: Link zur ICS-Datei des Entsorgers eintragen (z. B. abfalltermine-bamberg.de → „ICS“) oder Datei
hochladen. Enthält der Link `year=2026`, lädt die App automatisch aktuelles **und** nächstes Jahr (täglich aktualisiert).
Die Müllarten werden aus dem Kalender erkannt und farbig dargestellt; ausgewählt wird, für welche erinnert wird.
Benachrichtigung an alle Mieter (optional auch Verwalter): **am Vortag ab** einer Uhrzeit (Standard 18:00) und **am
Abholtag ab** einer Uhrzeit (Standard 06:00, bis 12 Uhr) – je Termin genau einmal. Im Mieterportal stehen die
nächsten Abholungen.

## Entwicklung

```bash
pip install -r requirements-dev.txt
pytest -q
uvicorn app.main:app --reload
```

Struktur: `app/billing.py` (reine Berechnung), `app/ha.py` (HA REST/WebSocket),
`app/service.py` (DB ↔ Berechnung), `app/main.py` (Web), `app/templates/` (UI + Rechnungsvorlage).

Offene Punkte / Entscheidungen: siehe [`docs/KONZEPT.md`](docs/KONZEPT.md).
Victron-Entitäten (hass-victron) und der eigene Victron-Logger (Modbus TCP, ohne HA): siehe [`docs/VICTRON.md`](docs/VICTRON.md).
