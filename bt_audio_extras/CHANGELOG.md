# Änderungen

## 0.2.0

- Neu: **Stille-Wächter**. Spielt eine Box laut MPD, gibt aber nur Stille aus, öffnet er ihren Stream nach etwa 15 bis 30 Sekunden neu. Eine Stummschaltung in PulseAudio hebt er dabei auf.
- Solange der Bluetooth Audio Manager selbst auf Stille achtet (Fork `chrisch4n/ha-bluetooth-audio-manager`), hält sich der Wächter zurück. Fällt das dort weg, übernimmt er von allein.

## 0.1.1

- Behoben: Die App startete unter Home Assistant nicht. Das aktuelle Basis-Image erwartet die Startdefinition an einem neuen Ort, und dem AppArmor-Profil fehlten einige Rechte.

## 0.1.0

Erste Fassung, noch im Test.

- Neu: **Gap-Monitor**. Er misst auf Wunsch einige Minuten lang, wo Aussetzer entstehen: vor Bluetooth, auf dem gemeinsamen Weg über Stick und USB oder an einer einzelnen Box.
- Messwerte und Schnittstelle entsprechen dem Fork `chrisch4n/ha-bluetooth-audio-manager`, aus dem er stammt. Drei Fehler von dort sind behoben:
  - Verschwand eine Box während der Messung, wurde danach bis zum Ende eine andere Box aufgezeichnet. Jetzt beginnt die Aufnahme neu, sobald die Box zurück ist.
  - Eine Stockung kurz vor dem Ende der Messung ging verloren.
  - Das vorzeitige Beenden und ein Neustart der Messung dauerten 5 Sekunden.
