// Sherlog case file. Foreign text (logs, source, model output) is set only through textContent.

import { get, post, upload } from "./api.js";

const TEXT = {
  noIncidents: "No incidents yet. Break something or start a new analysis.",
  noSelection: "Pick an incident to see how Sherlog investigates.",
  queued: "Queued…",
  noReport: "The report appears here when the investigation is done.",
  failed: (error) => `Analysis failed: ${error}`,
  noFailure: "No failure found in this log.",
  incomplete: "incomplete – step limit reached",
  llmMissing: "LLM is not configured. Set LLM_API_KEY and LLM_MODEL in .env and restart.",
  replay: "Demo service is not running – replaying a recorded log instead.",
  copied: "Copied",
  tooLarge: "That file is larger than 5 MB.",
  notText: "That does not look like a text log.",
  noDiff: "No code change proposed",
};

const COPIED_MS = 2000;
const CLOCK_MS = 10000;
const USER_PICK_MS = 10000;
const REPLAY_BANNER_MS = 6000;

const state = {
  incidents: new Map(),
  selectedId: null,
  detail: null,
  status: null,
  config: null,
};

const ui = {
  open: new Set(),
  seen: new Set(),
  copiedUntil: 0,
};

let detailRequest = 0;
let pendingSteps = [];
let userPickedAt = 0;
let replayUntil = 0;
let asking = false;
let incomingCall = null;
let callRoom = null;
let highlightedPatchId = null;

// Loaded only after a join token. A 404, or any error after that, falls back to speechSynthesis.
const LIVEKIT_ESM = "https://cdn.jsdelivr.net/npm/livekit-client@2/dist/livekit-client.esm.mjs";

const $ = (id) => document.getElementById(id);

function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  const { class: className, testid, text, data, on, ...attributes } = options;
  if (className) node.className = className;
  if (testid) node.dataset.testid = testid;
  if (text !== undefined && text !== null) node.textContent = String(text);
  for (const [key, value] of Object.entries(data ?? {})) node.dataset[key] = value;
  for (const [event, handler] of Object.entries(on ?? {})) node.addEventListener(event, handler);
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== undefined && value !== null && value !== false) {
      node.setAttribute(name, value === true ? "" : value);
    }
  }
  node.append(...[children].flat().filter(Boolean));
  return node;
}

function fill(container, ...nodes) {
  const focused = container.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  container.replaceChildren(...nodes.filter(Boolean));
  if (focused) container.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function enterClass(key) {
  if (ui.seen.has(key)) return "";
  ui.seen.add(key);
  return "enter";
}

function relativeTime(iso) {
  const seconds = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

const LOG_LEVEL = /\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*\s+(ERROR|FATAL|WARN)\b/;

function logClass(line) {
  const level = LOG_LEVEL.exec(line)?.[1];
  if (!level) return "";
  return level === "WARN" ? "log-warn" : "log-error";
}

function monoBlock(lines, attributes = {}) {
  return el("div", { ...attributes, class: "block" }, el("div", { class: "block-inner" }, lines));
}

function setPill(id, pillState, label) {
  const pill = $(id);
  pill.dataset.state = pillState;
  if (label !== undefined) pill.textContent = label;
  const name = pill.textContent;
  pill.setAttribute("aria-label", `${name}: ${pillState}`);
  pill.title = pill.getAttribute("aria-label");
}

function renderStatus() {
  const status = state.status;
  if (!status) return;
  setPill("pill-llm", status.llm.configured && status.llm.reachable ? "ok" : "problem");
  const file = status.watch.file ? ` ${status.watch.file}` : "";
  setPill("pill-watch", status.watch.active ? "ok" : "off", `Watching${file}`);
  setPill("pill-demo", status.demo_service.reachable ? "ok" : "problem");
  setPill("pill-voice", status.voice.enabled ? "ok" : "off");
  syncBreakIt();
  const banner = $("banner");
  if (Date.now() < replayUntil) {
    banner.textContent = TEXT.replay;
    banner.hidden = false;
    return;
  }
  banner.textContent = status.llm.configured ? "" : TEXT.llmMissing;
  banner.hidden = status.llm.configured;
}

function syncBreakIt() {
  const scenarios = state.config?.scenarios ?? [];
  $("break-it").hidden = !(state.status?.watch.active && scenarios.length > 0);
}

function showReplayBanner() {
  replayUntil = Date.now() + REPLAY_BANNER_MS;
  renderStatus();
  window.setTimeout(renderStatus, REPLAY_BANNER_MS);
}

function renderBreakButtons() {
  const scenarios = state.config?.scenarios ?? [];
  $("break-buttons").replaceChildren(
    ...scenarios.map((scenario) =>
      el("button", {
        type: "button",
        class: "btn break",
        testid: `break-${scenario.id}`,
        text: scenario.button_label,
        on: { click: () => triggerScenario(scenario) },
      }),
    ),
  );
}

async function triggerScenario(scenario) {
  const button = document.querySelector(`[data-testid="break-${CSS.escape(scenario.id)}"]`);
  if (!button || button.disabled) return;
  button.disabled = true;
  button.textContent = "…";
  try {
    const result = await post(`/api/demo/trigger/${encodeURIComponent(scenario.id)}`);
    if (result?.mode === "replay") showReplayBanner();
  } catch (error) {
    console.warn(error.detail ?? error);
  } finally {
    button.disabled = false;
    button.textContent = scenario.button_label;
  }
}

async function resetFleet() {
  const button = $("reset");
  if (button.disabled) return;
  button.disabled = true;
  try {
    await post("/api/demo/reset");
  } catch (error) {
    console.warn(error.detail ?? error);
  } finally {
    button.disabled = false;
  }
}

function incidentRow(incident) {
  const selected = incident.id === state.selectedId;
  return el(
    "li",
    { class: enterClass(`incident:${incident.id}`) },
    el(
      "button",
      {
        type: "button",
        class: "incident",
        testid: "incident",
        data: { id: incident.id, status: incident.status, key: `incident:${incident.id}` },
        "aria-current": selected ? "true" : null,
        on: { click: () => selectIncident(incident.id) },
      },
      [
        el("span", {
          class: `dot ${incident.status}`,
          role: "img",
          "aria-label": incident.status,
          title: incident.status,
        }),
        el("span", { class: "incident-title", text: incident.title, title: incident.title }),
        el("span", { class: "incident-meta" }, [
          el("span", { text: relativeTime(incident.last_seen), data: { since: incident.last_seen } }),
          incident.occurrences >= 2 && el("span", { text: `×${incident.occurrences}` }),
          el("span", { class: `tag${incident.origin === "replay" ? " replay" : ""}`, testid: "incident-origin", text: incident.origin }),
        ]),
      ],
    ),
  );
}

function renderList() {
  const incidents = [...state.incidents.values()].sort((a, b) => Date.parse(b.last_seen) - Date.parse(a.last_seen));
  fill(
    $("incident-list"),
    incidents.length
      ? el("ul", { class: "rows" }, incidents.map(incidentRow))
      : el("p", { class: "empty", text: TEXT.noIncidents }),
  );
}

function stepRow(step) {
  const key = `step:${state.detail.id}:${step.index}`;
  const expanded = ui.open.has(key);
  const duration = step.duration_ms == null ? "" : `${step.duration_ms} ms`;
  return el("li", { class: `step ${enterClass(key)}`, testid: "step", data: { status: step.status } }, [
    el(
      "button",
      {
        type: "button",
        class: "step-head",
        data: { key },
        "aria-expanded": String(expanded),
        on: {
          click: () => {
            if (!ui.open.delete(key)) ui.open.add(key);
            renderInvestigation();
          },
        },
      },
      [
        el("span", { class: "step-number" }, [
          el("span", { text: step.index }),
          step.status === "running" && el("span", { class: "dot running", role: "img", "aria-label": "running" }),
        ]),
        el("span", { class: "step-call mono" }, [
          el("span", { class: "step-tool", text: step.tool }),
          el("span", { class: "step-args", text: step.args_summary }),
        ]),
        el("span", { class: "step-result", text: step.result_summary }),
        el("span", { class: "step-duration", text: duration }),
      ],
    ),
    expanded &&
      monoBlock(
        (step.result_preview || "").split("\n").map((line) => el("span", { class: `line ${logClass(line)}`, text: line })),
      ),
  ]);
}

function renderInvestigation() {
  const container = $("investigation");
  const incident = state.detail;
  if (!incident) {
    const summary = state.incidents.get(state.selectedId);
    if (summary?.status === "queued") {
      fill(container, el("p", { class: "empty", text: TEXT.queued }));
      return;
    }
    fill(container, !state.selectedId && el("p", { class: "empty", text: TEXT.noSelection }));
    return;
  }
  const steps = incident.steps.length ? el("ol", { class: "rows" }, incident.steps.map(stepRow)) : null;
  let waiting = null;
  if (incident.status === "queued") {
    waiting = el("p", { class: "empty", text: TEXT.queued });
  } else if (incident.status === "analyzing" && !incident.steps.some((step) => step.status === "running")) {
    waiting = el("div", { class: "waiting" }, el("span", { class: "dot running", role: "img", "aria-label": "analyzing" }));
  }
  fill(container, steps, waiting);
}

function section(title, children, attributes = {}) {
  return el("div", { ...attributes, class: `report-section ${attributes.class ?? ""}`.trim() }, [
    el("h3", { class: "section-title", text: title }),
    ...[children].flat(),
  ]);
}

function evidenceRow(item, number) {
  const key = `evidence:${state.detail.id}:${number}`;
  const lines = (item.quote || "").split("\n").map((line, offset) =>
    el("span", { class: `line ${logClass(line)}` }, [
      el("span", { class: "line-number", text: item.start_line + offset }),
      el("span", { text: line }),
    ]),
  );
  return el(
    "details",
    {
      class: "evidence",
      testid: "evidence",
      open: ui.open.has(key),
      on: {
        toggle: (event) => {
          if (event.target.open) ui.open.add(key);
          else ui.open.delete(key);
        },
      },
    },
    [
      el("summary", { data: { key } }, [
        el("span", { class: "evidence-where mono", text: `${item.file} ${item.start_line}–${item.end_line}` }),
        el("span", { class: "evidence-why", text: item.why }),
      ]),
      monoBlock(lines),
    ],
  );
}

function diffLines(diff) {
  let oldLeft = 0;
  let newLeft = 0;
  return diff
    .replace(/\n$/, "")
    .split("\n")
    .map((line) => {
      let kind = "meta";
      const hunk = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(line);
      if (hunk) {
        oldLeft = Number(hunk[1] ?? 1);
        newLeft = Number(hunk[2] ?? 1);
      } else if ((oldLeft > 0 || newLeft > 0) && !line.startsWith("\\")) {
        if (line.startsWith("+")) {
          kind = "add";
          newLeft -= 1;
        } else if (line.startsWith("-")) {
          kind = "del";
          oldLeft -= 1;
        } else {
          kind = "ctx";
          oldLeft -= 1;
          newLeft -= 1;
        }
      }
      return el("div", { class: `line diff-line ${kind}`, text: line });
    });
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    // Headless Firefox often rejects the async clipboard. A hidden field still works.
  }
  const area = el("textarea", { "aria-hidden": "true", style: "position:fixed;opacity:0" });
  area.value = text;
  document.body.append(area);
  area.select();
  try {
    document.execCommand("copy");
  } finally {
    area.remove();
  }
}

function copyButton(diff) {
  return el("button", {
    type: "button",
    class: "btn",
    testid: "copy-diff",
    data: { key: "copy" },
    text: Date.now() < ui.copiedUntil ? TEXT.copied : "Copy",
    on: {
      click: async () => {
        await copyText(diff);
        ui.copiedUntil = Date.now() + COPIED_MS;
        renderReport();
        setTimeout(renderReport, COPIED_MS + 20);
      },
    },
  });
}

function patchLink(incident) {
  const highlighted = highlightedPatchId === incident.id;
  return el("a", {
    class: highlighted ? "btn highlighted" : "btn",
    testid: "download-patch",
    data: { key: "download", ...(highlighted ? { highlighted: "true" } : {}) },
    href: `/api/incidents/${encodeURIComponent(incident.id)}/patch`,
    download: `sherlog-${incident.id}.patch`,
    text: "Download .patch",
    ...(highlighted ? { "aria-label": "Download .patch, highlighted by Sherlog" } : {}),
  });
}

function fixSection(incident) {
  const fix = incident.report.fix;
  const notes = (fix?.notes ?? []).map((note) => el("p", { class: "fix-note", text: note }));
  const explanation = fix?.explanation && el("p", { text: fix.explanation });
  if (!fix?.diff) {
    const hint = notes.length ? notes : [el("p", { class: "muted", text: TEXT.noDiff })];
    return section("Proposed fix", [explanation, ...hint].filter(Boolean));
  }
  return el("div", { class: "report-section" }, [
    el("div", { class: "fix-head" }, [
      el("h3", { class: "section-title", text: "Proposed fix" }),
      el("div", { class: "fix-actions" }, [
        copyButton(fix.diff),
        patchLink(incident),
      ]),
    ]),
    explanation,
    monoBlock(diffLines(fix.diff), { testid: "diff" }),
    ...notes,
  ].filter(Boolean));
}

function rerunButton(incident) {
  return el("button", {
    type: "button",
    class: "btn",
    testid: "rerun",
    data: { key: "rerun" },
    text: "Re-run",
    on: {
      click: async (event) => {
        event.currentTarget.disabled = true;
        try {
          await post(`/api/incidents/${encodeURIComponent(incident.id)}/analyze`);
        } catch (error) {
          console.warn(error.detail);
        }
        if (state.selectedId === incident.id) await loadDetail();
      },
    },
  });
}

function reportView(incident) {
  const report = incident.report;
  const root = report.root_cause;
  const where = root.file ? `${root.file}${root.line ? `:${root.line}` : ""}` : "";
  return el(
    "article",
    { class: `report ${enterClass(`report:${incident.id}:${report.created_at}`)}`, testid: "report" },
    [
      el("div", { class: "report-head" }, [
        el("div", { class: "report-top" }, [
          el("p", { class: "report-summary", testid: "report-summary", text: report.summary }),
          rerunButton(incident),
        ]),
        el("div", { class: "confidence" }, [
          el("span", { text: "Confidence" }),
          el("span", { class: `badge ${report.confidence}`, testid: "report-confidence", text: report.confidence.toUpperCase() }),
          report.incomplete && el("span", { class: "badge incomplete", text: TEXT.incomplete }),
          el("span", { text: report.confidence_reason }),
        ]),
        report.no_failure_found && el("p", { class: "notice", text: TEXT.noFailure }),
      ]),
      section("Symptom", el("p", { text: report.symptom })),
      section(
        "Root cause",
        [
          el("p", { class: "mono muted", text: where ? `${root.category} · ${where}` : root.category }),
          el("p", { text: root.description }),
        ],
        { class: "root-cause", testid: "report-root-cause" },
      ),
      report.evidence.length > 0 && section("Evidence", report.evidence.map(evidenceRow)),
      fixSection(incident),
      report.open_questions.length > 0 &&
        section(
          "Open questions",
          el(
            "ul",
            { class: "questions" },
            report.open_questions.map((question) => el("li", { text: question })),
          ),
        ),
    ],
  );
}

function renderReport() {
  const incident = state.detail;
  let view;
  if (incident?.status === "failed") {
    view = el("div", { class: "failure" }, [
      el("p", { text: TEXT.failed(incident.error ?? "unknown error") }),
      rerunButton(incident),
    ]);
  } else if (incident?.report) {
    view = reportView(incident);
  } else {
    view = el("p", { class: "empty", text: TEXT.noReport });
  }
  fill($("report-view"), view);
  renderConversation();
  syncAsk();
}

function syncAsk() {
  const form = $("ask-form");
  form.hidden = !state.detail?.report;
  $("ask-input").disabled = asking;
  form.querySelector("[data-testid='ask-send']").disabled = asking;
}

function rememberTurn(incidentId, turn) {
  if (!turn || state.detail?.id !== incidentId) return;
  const turns = state.detail.conversation ?? [];
  const known = turns.some((item) => item.at === turn.at && item.question === turn.question);
  if (!known) state.detail.conversation = [...turns, turn];
  renderConversation();
}

async function submitAsk(event) {
  event.preventDefault();
  const incident = state.detail;
  if (!incident?.report || asking) return;
  const input = $("ask-input");
  const question = input.value.trim();
  if (!question) return;
  const incidentId = incident.id;
  asking = true;
  input.value = "";
  syncAsk();
  try {
    const body = await post(`/api/incidents/${encodeURIComponent(incidentId)}/ask`, { question });
    rememberTurn(incidentId, body?.turn);
  } catch (error) {
    console.warn(error.detail ?? error);
    if (state.detail?.id === incidentId && !input.value) input.value = question;
  } finally {
    asking = false;
    syncAsk();
  }
}

function renderConversation() {
  const turns = state.detail?.conversation ?? [];
  fill(
    $("conversation"),
    turns.length > 0 &&
      el(
        "div",
        { class: "turns" },
        turns.map((turn) =>
          el("div", { class: "turn", testid: "turn" }, [
            el("p", {}, [el("strong", { text: "You" }), el("span", { text: turn.question })]),
            el("p", {}, [el("strong", { text: "Sherlog" }), el("span", { text: turn.answer })]),
          ]),
        ),
      ),
  );
}

function render() {
  renderList();
  renderInvestigation();
  renderReport();
}

function upsertStep(incident, step) {
  const previous = incident.steps.find((item) => item.index === step.index);
  if (previous && previous.status !== "running" && step.status === "running") return;
  incident.steps = [...incident.steps.filter((item) => item.index !== step.index), step].sort((a, b) => a.index - b.index);
}

async function loadDetail() {
  const id = state.selectedId;
  if (!id) return;
  const ticket = ++detailRequest;
  pendingSteps = [];
  let incident;
  try {
    incident = await get(`/api/incidents/${encodeURIComponent(id)}`);
  } catch (error) {
    console.warn(error.detail);
    return;
  }
  if (ticket !== detailRequest) return;
  for (const step of pendingSteps) upsertStep(incident, step);
  pendingSteps = [];
  state.detail = incident;
  const summary = state.incidents.get(id);
  if (summary) summary.status = incident.status;
  render();
  if (highlightedPatchId === incident.id) {
    document.querySelector('[data-testid="download-patch"]')?.scrollIntoView({ block: "nearest" });
  }
}

function selectIncident(id, { user = true } = {}) {
  if (user) userPickedAt = Date.now();
  if (state.selectedId !== id) {
    state.selectedId = id;
    state.detail = null;
    ui.copiedUntil = 0;
    $("ask-input").value = "";
    render();
  }
  return loadDetail();
}

async function loadIncidents() {
  const incidents = await get("/api/incidents");
  state.incidents = new Map(incidents.map((incident) => [incident.id, incident]));
  renderList();
}

function onCreated(summary) {
  state.incidents.set(summary.id, summary);
  renderList();
  const pinned = userPickedAt > 0 && Date.now() - userPickedAt < USER_PICK_MS && state.selectedId !== summary.id;
  if (!pinned) selectIncident(summary.id, { user: false });
}

function onSummary(summary) {
  state.incidents.set(summary.id, summary);
  renderList();
  if (summary.id !== state.selectedId) return;
  const detail = state.detail;
  if (detail && detail.status !== summary.status && (summary.status === "queued" || summary.status === "analyzing")) {
    Object.assign(detail, { status: summary.status, steps: [], report: null, error: null });
    ui.open.clear();
    renderInvestigation();
    renderReport();
  }
  loadDetail();
}

function onStep({ incident_id: id, step }) {
  if (id !== state.selectedId) return;
  pendingSteps.push(step);
  if (!state.detail) return;
  upsertStep(state.detail, step);
  const column = $("investigation").parentElement;
  const atEnd = column.scrollHeight - column.scrollTop - column.clientHeight < 80;
  renderInvestigation();
  if (atEnd) column.scrollTop = column.scrollHeight;
}

function onFinished({ incident_id: id }) {
  if (id === state.selectedId) loadDetail();
}

function readSummary(payload) {
  const text = typeof payload?.spoken_summary === "string" ? payload.spoken_summary.trim() : "";
  if (!text || !window.speechSynthesis) return;
  try {
    const Utterance = window.SpeechSynthesisUtterance;
    const utterance = Utterance ? new Utterance(text) : { text };
    window.speechSynthesis.speak(utterance);
  } catch (error) {
    console.warn(error);
  }
}

function stopSpeaking() {
  try {
    window.speechSynthesis?.cancel?.();
  } catch (error) {
    console.warn(error);
  }
}

function playAgentAudio(track) {
  const element = track.attach();
  element.autoplay = true;
  element.dataset.testid = "agent-audio";
  $("call-audio").append(element);
  const playing = element.play?.();
  if (playing && typeof playing.catch === "function") playing.catch((error) => console.warn(error));
}

async function leaveRoom() {
  const room = callRoom;
  callRoom = null;
  $("call-live").hidden = true;
  const audio = $("call-audio");
  for (const element of [...audio.children]) element.remove();
  if (!room) return;
  try {
    await room.disconnect();
  } catch (error) {
    console.warn(error);
  }
}

async function joinCall(info) {
  if (!info?.token || !info?.url) throw new Error("LiveKit token is incomplete");
  await leaveRoom();
  let room = null;
  try {
    const livekit = await import(LIVEKIT_ESM);
    const Room = livekit.Room;
    const RoomEvent = livekit.RoomEvent;
    const Track = livekit.Track;
    if (!Room || !RoomEvent || !Track) throw new Error("livekit-client did not load");
    room = new Room();
    room.on(RoomEvent.TrackSubscribed, (track, _publication, participant) => {
      if (track.kind !== Track.Kind.Audio || participant?.isLocal) return;
      playAgentAudio(track);
    });
    room.on(RoomEvent.TrackUnsubscribed, (track) => {
      for (const element of track.detach()) element.remove();
    });
    await room.connect(info.url, info.token);
    await room.localParticipant.setMicrophoneEnabled(true);
    callRoom = room;
    $("call-live").hidden = false;
  } catch (error) {
    callRoom = null;
    $("call-live").hidden = true;
    try {
      await room?.disconnect();
    } catch (disconnectError) {
      console.warn(disconnectError);
    }
    throw error;
  }
}

async function acceptCall() {
  const payload = incomingCall;
  incomingCall = null;
  $("call-banner").hidden = true;
  const incidentId = payload?.incident_id;
  if (!incidentId) {
    readSummary(payload);
    return;
  }
  try {
    const info = await get(`/api/voice/token?incident_id=${encodeURIComponent(incidentId)}`);
    await joinCall(info);
  } catch (error) {
    console.warn(error?.detail ?? error);
    await leaveRoom();
    readSummary(payload);
  }
}

function declineCall() {
  incomingCall = null;
  $("call-banner").hidden = true;
  stopSpeaking();
}

async function shareScreen() {
  if (!callRoom) return;
  try {
    await callRoom.localParticipant.setScreenShareEnabled(true);
  } catch (error) {
    console.warn(error);
  }
}

function onIncomingCall(payload) {
  incomingCall = payload;
  $("call-banner").hidden = false;
}

function onVoicePatch(payload) {
  const id = payload?.incident_id;
  if (!id) return;
  highlightedPatchId = id;
  if (state.selectedId !== id || !state.detail?.report) {
    selectIncident(id, { user: false });
    return;
  }
  renderReport();
}

function setUpCall() {
  $("call-accept").addEventListener("click", () => {
    acceptCall().catch((error) => console.warn(error));
  });
  $("call-decline").addEventListener("click", declineCall);
  $("share-screen").addEventListener("click", () => {
    shareScreen().catch((error) => console.warn(error));
  });
  $("hang-up").addEventListener("click", () => {
    stopSpeaking();
    leaveRoom().catch((error) => console.warn(error));
  });
}

function connect() {
  const source = new EventSource("/api/stream");
  const listen = (name, handler) => source.addEventListener(name, (event) => handler(JSON.parse(event.data)));
  listen("incident.created", onCreated);
  listen("incident.updated", onSummary);
  listen("analysis.step", onStep);
  listen("analysis.completed", onFinished);
  listen("analysis.failed", onFinished);
  listen("call.incoming", onIncomingCall);
  listen("voice.patch", onVoicePatch);
  listen("status", (status) => {
    state.status = status;
    renderStatus();
  });
  let lost = false;
  source.addEventListener("error", () => {
    lost = true;
  });
  source.addEventListener("open", () => {
    if (!lost) return;
    lost = false;
    loadIncidents().catch((error) => console.warn(error.detail));
    loadDetail();
  });
}

const dialog = $("new-dialog");
let activeTab = "sample";

function showDialogError(message) {
  $("dialog-error").textContent = message;
}

function showTab(name) {
  activeTab = name;
  for (const tab of dialog.querySelectorAll("[role=tab]")) {
    const selected = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(selected));
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  }
  showDialogError("");
}

function createIncident() {
  if (activeTab === "sample") {
    return post("/api/incidents", { source: "sample", scenario_id: $("sample-select").value });
  }
  if (activeTab === "paste") {
    return post("/api/incidents", { source: "paste", text: $("paste-text").value });
  }
  const file = $("upload-file").files[0];
  if (!file) return Promise.reject({ detail: "Choose a log file first." });
  const limit = state.config?.limits.upload_bytes;
  if (limit && file.size > limit) return Promise.reject({ status: 413 });
  const form = new FormData();
  form.append("source", "upload");
  form.append("file", file);
  return upload("/api/incidents", form);
}

async function submitDialog(event) {
  event.preventDefault();
  const button = $("analyze");
  if (button.disabled) return;
  button.disabled = true;
  showDialogError("");
  try {
    const { id } = await createIncident();
    dialog.close();
    $("new-form").reset();
    showTab("sample");
    await loadIncidents();
    await selectIncident(id);
  } catch (error) {
    if (error.status === 413) showDialogError(TEXT.tooLarge);
    else if (error.status === 415) showDialogError(TEXT.notText);
    else showDialogError(error.detail ?? String(error));
  } finally {
    button.disabled = false;
  }
}

function setUpDialog() {
  $("new-analysis").addEventListener("click", () => {
    showDialogError("");
    dialog.showModal();
  });
  $("dialog-close").addEventListener("click", () => dialog.close());
  for (const tab of dialog.querySelectorAll("[role=tab]")) {
    tab.addEventListener("click", () => showTab(tab.dataset.tab));
  }
  $("new-form").addEventListener("submit", submitDialog);
  $("ask-form").addEventListener("submit", submitAsk);
  $("reset").addEventListener("click", () => {
    resetFleet();
  });
}

async function loadConfig() {
  state.config = await get("/api/config");
  $("sample-select").replaceChildren(
    ...state.config.scenarios.map((scenario) => el("option", { value: scenario.id, text: scenario.title })),
  );
  renderBreakButtons();
  syncBreakIt();
}

setUpDialog();
setUpCall();
render();
connect();
loadConfig().catch((error) => console.warn(error.detail));
loadIncidents().catch((error) => console.warn(error.detail));
setInterval(() => {
  for (const node of document.querySelectorAll("[data-since]")) node.textContent = relativeTime(node.dataset.since);
}, CLOCK_MS);
