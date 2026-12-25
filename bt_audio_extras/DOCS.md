# BT Audio Extras

Zusatzfunktionen für den Bluetooth Audio Manager. Die App läuft neben ihm und braucht nur Zugriff auf das Audiosystem von Home Assistant.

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

## Einstellungen

| Einstellung | Bedeutung |
|---|---|
| Protokollstufe | Wie ausführlich die App protokolliert |
| Hostname des Bluetooth Audio Managers | Leer lassen, dann sucht die App ihn selbst. Sie liest dort nur die Namen der Boxen. Ohne ihn erscheinen die Boxen mit ihrer Adresse. |
| Gap-Monitor | Schaltet die Funktion ein oder aus |

## Schnittstelle

Für Automationen, erreichbar für Home Assistant unter `http://<Hostname der App>:8099`. Den Hostnamen zeigt die Info-Seite der App.

| Aufruf | Wirkung |
|---|---|
| `POST /api/diagnostics/gap-monitor` mit `{"minutes": 10}` | startet eine Messung (0,5 bis 60 Minuten) und ersetzt eine laufende |
| `GET /api/diagnostics/gap-monitor` | Ergebnis der laufenden oder letzten Messung, 404 vor der ersten |
| `DELETE /api/diagnostics/gap-monitor` | beendet die Messung |
| `GET /api/info` | Version, eingeschaltete Funktionen und verbundene Boxen |

Ohne verbundene Box oder ohne PulseAudio antwortet der Start mit 409 und einer Meldung im Feld `error`.
