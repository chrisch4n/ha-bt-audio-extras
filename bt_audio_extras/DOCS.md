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

## Stream-Helfer

Er achtet auf den MPD-Player jeder Box und hält Radiosender am Laufen.

| Was passiert | Was der Stream-Helfer tut |
|---|---|
| Der Server trennt die Verbindung | Er lässt MPD den Sender wiederholen, die Musik läuft sofort weiter. |
| Der Sender oder das Internet ist weg | Er startet nach 5, 10 und 20 Sekunden neu, danach jede Minute, bis wieder Musik läuft. |
| Die Verbindung steht, aber es kommen keine Daten mehr | Er öffnet den Stream nach etwa 3 bis 5 Sekunden neu. |
| Der Manager startet neu, oder die Box war kurz weg | Er startet den zuletzt gehörten Radiosender wieder, wenn die Unterbrechung höchstens 30 Minuten dauerte. |
| Das Audiosystem von Home Assistant startet neu | Er versucht es alle 3 Sekunden, später seltener, bis wieder Musik läuft. |
| Der Server trennt mehr als 5-mal in einer Minute | Er lässt das Wiederholen für 10 Minuten aus, um den Server zu schonen. |

Als Radiosender gilt, was 30 Sekunden ohne bekannte Länge gespielt hat und allein in der Warteschlange steht. Durchsagen und Musikdateien wiederholt er nicht. Was du anhältst oder stoppst, bleibt so, auch nach einem Neustart. Fortgesetzt werden nur Radiosender. Schaltest du das Wiederholen selbst ein oder aus, lässt er es dabei.

Er braucht den Bluetooth Audio Manager und eine Box mit eingeschaltetem MPD-Player ohne Passwort. Den laufenden Sender merkt er sich in der Datei `/data/stations.json` der App. Der Fork `chrisch4n/ha-bluetooth-audio-manager` hat diese Funktionen bis Version 2.1.0-cc.42 selbst, bis dahin steht der Stream-Helfer in Bereitschaft.

## Einstellungen

| Einstellung | Bedeutung |
|---|---|
| Protokollstufe | Wie ausführlich die App protokolliert |
| Hostname des Bluetooth Audio Managers | Leer lassen, dann sucht die App ihn selbst. Ohne ihn erscheinen die Boxen mit ihrer Adresse, und Stille-Wächter und Stream-Helfer warten. |
| Gap-Monitor, Stille-Wächter, Stream-Helfer | Schalten die Funktion ein oder aus |

## Schnittstelle

Für Automationen, erreichbar für Home Assistant unter `http://<Hostname der App>:8099`. Den Hostnamen zeigt die Info-Seite der App.

| Aufruf | Wirkung |
|---|---|
| `POST /api/diagnostics/gap-monitor` mit `{"minutes": 10}` | startet eine Messung (0,5 bis 60 Minuten) und ersetzt eine laufende |
| `GET /api/diagnostics/gap-monitor` | Ergebnis der laufenden oder letzten Messung, 404 vor der ersten |
| `DELETE /api/diagnostics/gap-monitor` | beendet die Messung |
| `GET /api/diagnostics/silence-watch` | Zustand des Stille-Wächters. `silent_speakers` nennt die Boxen, die gerade still sind (Felder `address`, `sink`, `since`, `seconds`, `reopened_at`). |
| `GET /api/diagnostics/stream-helper` | Zustand des Stream-Helfers, die Boxen und die letzten Ereignisse. `live` heißt: Ein Radiosender läuft und wird wiederholt. |
| `GET /api/info` | Version, eingeschaltete Funktionen und verbundene Boxen |

Ohne verbundene Box oder ohne PulseAudio antwortet der Start mit 409 und einer Meldung im Feld `error`.
