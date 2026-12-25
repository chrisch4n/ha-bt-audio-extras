# BT Audio Extras

Zusatzfunktionen für den Bluetooth Audio Manager. Die App läuft neben ihm und braucht nur Zugriff auf das Audiosystem von Home Assistant. Mit dem Manager und seinen MPD-Playern spricht sie über das interne Netz.

## Gap-Monitor

Er misst eine Zeit lang jede verbundene Box und zeigt, wo Aussetzer entstehen. Die Musik läuft dabei weiter.

1. Auf der Seite der App **Benutzeroberfläche öffnen** wählen. Mit **In Seitenleiste anzeigen** steht sie links als **BT Extras**.
2. Dauer wählen und **Messung starten**.
3. Warten, bis ein Aussetzer zu hören war, oder bis die Messung endet.

| Ergebnis | Wo der Fehler vermutlich liegt |
|---|---|
| Stille | Vor Bluetooth: Sender, Internet oder MPD. Eine Pause des Senders selbst zählt ab 30 ms mit. |
| Stockung auf mehreren Boxen gleichzeitig | Auf dem gemeinsamen Weg: Stick, USB oder Rechner |
| Stockung auf einer Box allein | Funkstrecke zu dieser Box oder die Box selbst |
| Nichts, obwohl ein Aussetzer zu hören war | In der Box oder auf der Funkstrecke, ohne dass sich etwas gestaut hat |

Boxen, die erst während der Messung dazukommen, werden nicht gemessen. Fällt eine gemessene Box aus, geht es bei ihr weiter, sobald sie zurück ist.

## Stille-Wächter

Manchmal spielt eine Box laut MPD und Home Assistant weiter, gibt aber nur Stille aus. Der Wächter nimmt alle 15 Sekunden eine Sekunde von jeder spielenden Box auf. Ist sie zweimal nacheinander still, hebt er eine Stummschaltung in PulseAudio auf und öffnet den Stream neu. Danach wartet er mindestens 2 Minuten, bevor er bei derselben Box wieder eingreift.

Er greift nicht ein, wenn eine Box pausiert oder gestoppt ist oder ihre Lautstärke auf 0 steht. Er braucht den Bluetooth Audio Manager und eine Box mit eingeschaltetem MPD-Player ohne Passwort.

| Zustand auf der Seite | Bedeutung |
|---|---|
| Aktiv | Der Wächter überwacht die Boxen. |
| Bereitschaft | Der Bluetooth Audio Manager überwacht das selbst. Es greift immer nur einer von beiden ein. |
| Wartet | Der Bluetooth Audio Manager antwortet nicht. |

## Einstellungen

| Einstellung | Bedeutung |
|---|---|
| Protokollstufe | Wie ausführlich die App protokolliert |
| Hostname des Bluetooth Audio Managers | Leer lassen, dann sucht die App ihn selbst. Ohne ihn erscheinen die Boxen mit ihrer Adresse, und der Stille-Wächter wartet. |
| Gap-Monitor, Stille-Wächter | Schalten die Funktion ein oder aus |

## Schnittstelle

Für Automationen, erreichbar für Home Assistant unter `http://<Hostname der App>:8099`. Den Hostnamen zeigt die Info-Seite der App.

| Aufruf | Wirkung |
|---|---|
| `POST /api/diagnostics/gap-monitor` mit `{"minutes": 10}` | startet eine Messung (0,5 bis 60 Minuten) und ersetzt eine laufende |
| `GET /api/diagnostics/gap-monitor` | Ergebnis der laufenden oder letzten Messung, 404 vor der ersten |
| `DELETE /api/diagnostics/gap-monitor` | beendet die Messung |
| `GET /api/diagnostics/silence-watch` | Zustand des Stille-Wächters. `silent_speakers` nennt die Boxen, die gerade still sind (Felder `address`, `sink`, `since`, `seconds`, `reopened_at`). |
| `GET /api/info` | Version, eingeschaltete Funktionen und verbundene Boxen |

Ohne verbundene Box oder ohne PulseAudio antwortet der Start mit 409 und einer Meldung im Feld `error`.
