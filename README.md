# BT Audio Extras

Eine Home-Assistant-App mit Zusatzfunktionen für den [Bluetooth Audio Manager](https://github.com/scyto/ha-bluetooth-audio-manager) von scyto. Sie läuft als eigene App daneben und ändert an ihm nichts. Beide bekommen ihre Updates unabhängig voneinander.

Die Funktionen stammen aus dem Fork [chrisch4n/ha-bluetooth-audio-manager](https://github.com/chrisch4n/ha-bluetooth-audio-manager/tree/chrischan) und sind hierher ausgegliedert, damit sie nicht bei jeder neuen Version des Managers neu zusammengeführt werden müssen.

**Stand:** im Test.

| Funktion | Wofür |
|---|---|
| Gap-Monitor | misst auf Knopfdruck, wo Aussetzer entstehen |
| Stille-Wächter | öffnet den Stream einer Box neu, die laut MPD spielt, aber nur Stille ausgibt |
| Stream-Helfer | hält Radiosender am Laufen, wenn der Server trennt, nicht erreichbar ist oder keine Daten mehr schickt, und setzt sie nach einem Neustart oder Verbindungsabriss fort |

Bedienung und Einstellungen stehen in der [Dokumentation](bt_audio_extras/DOCS.md), die Neuerungen in der [Änderungsliste](bt_audio_extras/CHANGELOG.md).

## Entwicklung

Tests brauchen Python 3.12 oder neuer, aber weder PulseAudio noch Bluetooth:

```sh
pip install aiohttp pyyaml
PYTHONPATH=bt_audio_extras/src python -m unittest discover -s tests -t .
```

`tests/container.sh IMAGE` startet zusätzlich das gebaute Image mit seinem AppArmor-Profil, misst eine nachgebildete Box und lässt den Stream-Helfer mit einem echten MPD arbeiten (`tests/radio.py`). Auf GitHub läuft beides bei jedem Push.

Jede Funktion ist ein Modul unter `bt_audio_extras/src/bt_audio_extras/modules/` und lässt sich einzeln abschalten. Wie ein neues dazukommt, steht dort in `__init__.py`.
