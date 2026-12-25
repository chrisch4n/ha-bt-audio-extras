"use strict";
// Speaker names come from Bluetooth, so they only ever go into textContent.

const $ = (id) => document.getElementById(id);
const GAP = "api/diagnostics/gap-monitor";
const names = new Map(); // sink -> name
let timer = 0;

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.error || `Fehler ${response.status}`), { status: response.status });
  }
  return data;
}

function row(cells, name, numeric) {
  const tr = document.createElement("tr");
  cells.forEach((text, i) => {
    const td = document.createElement("td");
    td.textContent = text;
    if (i === name) td.className = "name";
    if (numeric.includes(i)) td.className = "num";
    tr.append(td);
  });
  return tr;
}

const nameOf = (sink) =>
  names.get(sink) || sink.replace(/^bluez_sink\.|\.a2dp_sink$/g, "").replaceAll("_", ":");
const times = (n) => (n === 1 ? "einmal" : `${n}-mal`);
const clock = (seconds) => {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};

// "Küche (2-mal), Bad (einmal)", empty when no speaker has any
const list = (counts) => counts.filter(([, n]) => n)
  .map(([sink, n]) => `${nameOf(sink)} (${times(n)})`).join(", ");

function findings(status) {
  const counts = Object.entries(status.events_per_sink);
  const shared = status.stall_clusters.filter((c) => c.sinks.length > 1).length;
  const alone = list(counts.map(([sink]) =>
    [sink, status.stall_clusters.filter((c) => c.sinks.length === 1 && c.sinks[0] === sink).length]));
  const silent = list(counts.map(([sink, c]) => [sink, c.silence]));
  const out = [];
  if (shared) out.push(`Mehrere Boxen stockten gleichzeitig (${times(shared)}). Das spricht für den gemeinsamen Weg: Stick, USB oder Rechner.`);
  if (alone) out.push(`Allein gestockt: ${alone}. Das spricht für die Funkstrecke oder die Box.`);
  if (silent) out.push(`Stille schon vor Bluetooth: ${silent}. Das spricht für Sender, Internet oder MPD. Auch eine Pause des Senders selbst zählt mit.`);
  for (const [sink, n] of Object.entries(status.restarts)) {
    out.push(`${nameOf(sink)}: Die Box war zeitweise weg (${n} ${n === 1 ? "Versuch" : "Versuche"}, die Aufnahme fortzusetzen). Ihre Werte sind für diese Zeit unsicher.`);
  }
  if (!out.length && !status.running) out.push("Keine Auffälligkeiten. War trotzdem ein Aussetzer zu hören, lag er in der Box selbst oder auf der Funkstrecke.");
  return out;
}

function show(status) {
  const now = Date.now() / 1000;
  $("result").hidden = false;
  $("progress").textContent = status.running
    ? `Messung läuft, noch ${clock(status.ends_at - now)} Minuten.`
    : `Letzte Messung: ${new Date(status.started_at * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" })} Uhr.`;
  $("start").textContent = status.running ? "Neu starten" : "Messung starten";
  $("stop").hidden = !status.running;
  $("speakers").replaceChildren(...Object.entries(status.events_per_sink).map(([sink, c]) =>
    row([nameOf(sink), c.stall, c.silence, clock(status.seconds_recorded[sink])], 0, [1, 2, 3])));
  $("findings").replaceChildren(...findings(status).map((text) => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
  $("details").hidden = !status.events.length;
  $("events").replaceChildren(...[...status.events].sort((a, b) => b.ts - a.ts).slice(0, 200).map((e) =>
    row([e.at, nameOf(e.sink), e.kind === "stall" ? "Stockung" : "Stille", `${e.duration_ms} ms`], 1, [3])));
}

function fail(error) {
  $("message").textContent = error ? error.message : "";
  $("message").hidden = !error;
}

async function refresh() {
  clearTimeout(timer);
  let running = false;
  try {
    const status = await api(GAP);
    running = status.running;
    show(status);
    fail(null);
  } catch (error) {
    if (error.status !== 404) {
      fail(error);
      running = true; // try again
    }
  }
  if (running) timer = setTimeout(refresh, 2000);
}

async function act(button, options) {
  button.disabled = true;
  try {
    await loadInfo();
    show(await api(GAP, options));
    fail(null);
    timer = setTimeout(refresh, 2000);
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

// -- Silence watch and stream helper

const WATCH = "api/diagnostics/silence-watch";
const HELPER = "api/diagnostics/stream-helper";
const PLAYBACK = { play: "spielt", pause: "pausiert", stop: "gestoppt" };

function moduleState(status) {
  if (status.state === "active") return status.speakers.length ? "Aktiv." : "Aktiv, aber keine Box hat einen eigenen MPD-Player.";
  if (status.state === "standby") return "Bereitschaft: Der Bluetooth Audio Manager macht das zurzeit selbst. Fällt es dort weg, übernimmt diese App von allein.";
  if (status.state === "no_manager") return "Wartet: Der Bluetooth Audio Manager antwortet nicht.";
  return "Startet …";
}

const EVENTS = {
  silent: (e) => `still seit etwa ${e.seconds} s`,
  reopened: (e) => `Stream nach etwa ${e.seconds} s Stille neu geöffnet`,
  sound_back: (e) => `wieder Ton nach etwa ${e.seconds} s Stille`,
  stalled: (e) => `seit etwa ${e.seconds} s keine Daten, Stream neu geöffnet`,
  error: (e) => `mit Fehler gestoppt, wird neu versucht (${e.error})`,
  recovered: (e) => `spielt wieder, nach ${e.attempts === 1 ? "einem Versuch" : `${e.attempts} Versuchen`}`,
  resumed: (e) => `Sender fortgesetzt, Unterbrechung etwa ${e.seconds} s`,
  ends_too_often: (e) => `Server hat ${e.ends}-mal in einer Minute getrennt, Wiederholen für 10 Minuten aus`,
};

function showEvents(id, events) {
  $(`${id}-details`).hidden = !events.length;
  $(`${id}-events`).replaceChildren(...[...events].reverse().map((e) => {
    const at = new Date(e.ts * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "medium" });
    const li = document.createElement("li");
    li.textContent = `${at}, ${e.name}: ${EVENTS[e.kind](e)}`;
    return li;
  }));
}

function showWatch(status) {
  $("watch-state").textContent = moduleState(status);
  $("watch-table").hidden = !status.speakers.length;
  const silent = new Set(status.silent_speakers.map((s) => s.address));
  $("watch-speakers").replaceChildren(...status.speakers.map((s) => row([
    s.name,
    silent.has(s.address) ? "still" : PLAYBACK[s.playback] || "kein Player",
    s.peak === null ? "–" : s.peak.toLocaleString("de-DE"),
  ], 0, [2])));
  showEvents("watch", status.events);
}

function showHelper(status) {
  $("helper-state").textContent = moduleState(status);
  $("helper-table").hidden = !status.speakers.length;
  $("helper-speakers").replaceChildren(...status.speakers.map((s) => row([
    s.name, PLAYBACK[s.playback] || "kein Player", s.live ? "ja" : "–",
  ], 0, [])));
  showEvents("helper", status.events);
}

async function keepShowing(path, show, state) {
  try {
    show(await api(path));
  } catch (error) {
    $(state).textContent = error.message;
  }
  setTimeout(keepShowing, 5000, path, show, state);
}

async function loadInfo() {
  const info = await api("api/info");
  info.speakers.forEach((s) => names.set(s.sink, s.name));
  const boxes = info.speakers.length === 1 ? "1 Box verbunden" : `${info.speakers.length} Boxen verbunden`;
  $("connection").textContent = !info.pulseaudio
    ? "PulseAudio antwortet nicht."
    : info.manager
      ? `${boxes} · Bluetooth Audio Manager ${info.manager.version || ""}`.trim()
      : `${boxes} · Bluetooth Audio Manager nicht gefunden, Boxen erscheinen mit ihrer Adresse`;
  $("gap-monitor").hidden = !info.modules.includes("gap_monitor");
  $("silence-watch").hidden = !info.modules.includes("silence_watch");
  $("stream-helper").hidden = !info.modules.includes("stream_helper");
  $("no-modules").hidden = info.modules.length > 0;
  return info;
}

$("gap-form").addEventListener("submit", (event) => {
  event.preventDefault();
  clearTimeout(timer);
  act($("start"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ minutes: Number($("minutes").value) }),
  });
});
$("stop").addEventListener("click", () => {
  clearTimeout(timer);
  act($("stop"), { method: "DELETE" });
});

loadInfo()
  .then((info) => {
    if (info.modules.includes("gap_monitor")) refresh();
    if (info.modules.includes("silence_watch")) keepShowing(WATCH, showWatch, "watch-state");
    if (info.modules.includes("stream_helper")) keepShowing(HELPER, showHelper, "helper-state");
  })
  .catch((error) => { $("connection").textContent = `Die App antwortet nicht: ${error.message}`; });
