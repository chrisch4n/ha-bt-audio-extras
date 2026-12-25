#!/bin/bash
# Starts the built image the way the Supervisor does: with its AppArmor profile,
# the options in /data and PulseAudio's socket in /run/audio. Then it measures
# a made-up speaker. Needs docker, AppArmor, pulseaudio and jq.
# Usage: tests/container.sh IMAGE
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
chmod 755 "$tmp"
mkdir "$tmp/audio" "$tmp/data"
echo '{"log_level": "info", "gap_monitor": true, "silence_watch": true, "stream_helper": true}' > "$tmp/data/options.json"
printf 'default-server = unix:/run/audio/pulse.sock\nautospawn = no\n' > "$tmp/client.conf"

pulseaudio -n --daemonize=yes --exit-idle-time=-1 --log-level=error \
  -L "module-native-protocol-unix socket=$tmp/audio/pulse.sock auth-anonymous=1" \
  -L "module-null-sink sink_name=bluez_sink.AA_BB_CC_00_00_01.a2dp_sink"
# An idle null sink renders in blocks of two seconds, so play something
pacat --server="unix:$tmp/audio/pulse.sock" --latency-msec=100 < /dev/urandom &
player=$!
sudo apparmor_parser -r bt_audio_extras/apparmor.txt

started=$(date +%s)
app=$(docker run -d --security-opt apparmor=bt_audio_extras \
  -v "$tmp/audio:/run/audio" -v "$tmp/client.conf:/etc/pulse/client.conf:ro" -v "$tmp/data:/data" "$1")
finish() {
  kill "$player" || true
  echo "--- App log"; docker logs "$app" 2>&1 | tail -40
  echo "--- Denied by AppArmor"
  sudo dmesg | grep 'apparmor="DENIED"' | grep bt_audio_extras \
    | grep -oE '(operation|name|comm|family|requested_mask)="[^"]*"|capability=[0-9]+' | paste -sd' ' \
    | sed 's/ operation=/\noperation=/g' | sort | uniq -c || echo none
  docker rm -f "$app" > /dev/null
}
trap finish EXIT

for _ in $(seq 30); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$app")" = healthy ] && break
  sleep 1
done
echo "healthy after $(($(date +%s) - started)) s"
url="http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$app"):8099/api"
curl -sSf "$url/info" | tee /dev/stderr | jq -e '.pulseaudio and (.speakers | length == 1)' > /dev/null
curl -sSf -X POST -H 'Content-Type: application/json' -d '{"minutes": 1}' "$url/diagnostics/gap-monitor" > /dev/null
sleep 5
curl -sSf -X DELETE "$url/diagnostics/gap-monitor" | tee /dev/stderr \
  | jq -e '(.running | not) and (.seconds_recorded | all(. > 3)) and .errors == {}' > /dev/null
for module in silence-watch stream-helper; do
  curl -sSf "$url/diagnostics/$module" | tee /dev/stderr | jq -e '.state == "no_manager"' > /dev/null
done
started=$(date +%s)
docker stop -t 20 "$app" > /dev/null
echo "stopped after $(($(date +%s) - started)) s"
[ "$(docker inspect -f '{{.State.ExitCode}}' "$app")" != 137 ]
echo "OK"
