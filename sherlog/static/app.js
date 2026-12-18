import { get, post, upload } from "/api.js";

const state = {
  incidents: new Map(),
  selectedId: null,
  detail: null,
  status: null,
  config: null,
  userPickedAt: 0,
  banner: null,
  dialogTab: "sample",
  dialogError: "",
  triggering: null,
  copiedUntil: 0,
  expandedSteps: new Set(),
  expandedEvidence: new Set(),
  streamSeen: false,
  busy: false,
};

const $ = (selector) => document.querySelector(selector);

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "testid") node.dataset.testid = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "on" && value) {
      for (const [type, handler] of Object.entries(value)) node.addEventListener(type, handler);
    } else node.setAttribute(key, value);
  }
  for (const child of children) if (child != null) node.append(child);
  return node;
}

function ago(iso) {
  if (!iso) return "";
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return `${Math.floor(seconds)}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

function setPill(testid, dataState, text, label) {
  const pill = $(`[data-testid="${testid}"]`);
  pill.dataset.state = dataState;
  pill.querySelector(".pill-text").textContent = text;
  pill.setAttribute("aria-label", label);
}

function renderPills() {
  const health = state.status;
  const llm = health?.llm;
  if (!llm) setPill("pill-llm", "off", "LLM", "LLM off");
  else if (!llm.configured) setPill("pill-llm", "problem", "LLM", "LLM is not configured");
  else if (llm.reachable) setPill("pill-llm", "ok", "LLM", `LLM ok, ${llm.model || "model ready"}`);
  else setPill("pill-llm", "problem", "LLM", "LLM unreachable");

  const watch = health?.watch;
  if (watch?.active) setPill("pill-watch", "ok", `Watching ${watch.file || "log"}`, "Live watch is on");
  else setPill("pill-watch", "off", "Watching", "Live watch is off");

  const demo = health?.demo_service;
  if (!demo) setPill("pill-demo", "off", "Demo service", "Demo service unknown");
  else if (demo.reachable) setPill("pill-demo", "ok", "Demo service", "Demo service reachable");
  else setPill("pill-demo", "problem", "Demo service", "Demo service unreachable");

  const voiceOn = Boolean(state.config?.mazed?.enabled);
  setPill("pill-voice", voiceOn ? "ok" : "off", "Voice", voiceOn ? "Voice on" : "Voice off");
}

function renderBreaks() {
  const host = $("#breaks");
  host.replaceChildren();
  for (const scenario of state.config?.scenarios || []) {
    const running = state.triggering === scenario.id;
    host.append(
      el("button", {
        type: "button",
        class: "break",
        testid: `break-${scenario.id}`,
        text: running ? "…" : scenario.button_label,
        disabled: running ? "" : null,
        on: { click: () => trigger(scenario.id) },
      }),
    );
  }
}

function renderBanner() {
  const slot = $("#banner-slot");
  slot.replaceChildren();
  const unconfigured = state.status?.llm && state.status.llm.configured === false;
  const text = unconfigured
    ? "LLM is not configured. Set LLM_API_KEY and LLM_MODEL in .env and restart."
    : state.banner;
  if (!text) return;
  slot.append(el("p", { class: "banner", testid: "banner", text, role: "status" }));
}

function renderIncidents() {
  const column = $('[data-testid="col-incidents"]');
  const rows = [...state.incidents.values()].map((incident) => {
    const meta = [
      el("span", { text: ago(incident.last_seen) }),
      incident.occurrences >= 2 ? el("span", { text: `×${incident.occurrences}` }) : null,
      el("span", { testid: "incident-origin", text: incident.origin || "" }),
    ];
    return el(
      "button",
      {
        type: "button",
        class: `incident fade-in${incident.id === state.selectedId ? " selected" : ""}`,
        testid: "incident",
        "data-id": incident.id,
        "data-status": incident.status,
        on: { click: () => selectIncident(incident.id, true) },
      },
      [
        el("span", { class: "incident-title" }, [
          el("span", {
            class: `status-dot ${incident.status}${incident.status === "analyzing" ? " pulse" : ""}`,
            "aria-label": incident.status,
          }),
          el("span", { text: incident.title || "Untitled" }),
        ]),
        el("span", { class: "incident-meta" }, meta),
      ],
    );
  });
  column.replaceChildren(
    el("h2", { class: "col-title", text: "Incidents" }),
    ...(rows.length
      ? rows
      : [el("p", { class: "empty", text: "No incidents yet. Break something or start a new analysis." })]),
  );
}

function renderSteps() {
  const column = $('[data-testid="col-investigation"]');
  const incident = state.detail;
  if (!incident) {
    column.replaceChildren(
      el("h2", { class: "col-title", text: "Investigation" }),
      el("p", { class: "empty", text: "Pick an incident to see how Sherlog investigates." }),
    );
    return;
  }
  if (incident.status === "queued") {
    column.replaceChildren(
      el("h2", { class: "col-title", text: "Investigation" }),
      el("p", { class: "empty", text: "Queued…" }),
    );
    return;
  }
  const steps = (incident.steps || []).map((step) => {
    const open = state.expandedSteps.has(step.index);
    const running = step.status === "running";
    return el(
      "button",
      {
        type: "button",
        class: `step fade-in${step.status === "error" ? " error" : ""}`,
        testid: "step",
        "data-status": step.status,
        on: {
          click: () => {
            if (open) state.expandedSteps.delete(step.index);
            else state.expandedSteps.add(step.index);
            renderSteps();
          },
        },
      },
      [
        el("span", { class: "step-head" }, [
          running ? el("span", { class: "status-dot running pulse", "aria-label": "running" }) : null,
          el("span", { class: "step-index", text: String(step.index) }),
          el("span", { class: "step-tool", text: step.tool }),
          el("span", { class: "step-args", text: step.args_summary || "" }),
        ]),
        el("span", { class: "step-foot" }, [
          el("span", { class: "step-result", text: step.result_summary || "" }),
          el("span", { text: step.duration_ms != null ? `${step.duration_ms} ms` : "" }),
        ]),
        open ? el("pre", { class: "preview", text: step.result_preview || "" }) : null,
      ],
    );
  });
  column.replaceChildren(el("h2", { class: "col-title", text: "Investigation" }), ...steps);
}

function diffLines(diff) {
  return diff.split("\n").map((line) => {
    let kind = "context";
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) kind = "head";
    else if (line.startsWith("+")) kind = "add";
    else if (line.startsWith("-")) kind = "del";
    return el("div", { class: `diff-line ${kind}`, text: line || " " });
  });
}

function fillReport(column, nodes) {
  const voice = document.getElementById("voice-widget");
  column.replaceChildren(...nodes);
  if (voice) column.append(voice);
  mountVoice();
}

function renderReport() {
  const column = $('[data-testid="col-report"]');
  const incident = state.detail;
  const rerun = el("button", {
    type: "button",
    testid: "rerun",
    text: "Re-run",
    disabled: incident ? null : "",
    on: { click: () => rerunIncident() },
  });
  const title = el("h2", { class: "col-title", text: "Report" }, [rerun]);
  if (!incident) {
    fillReport(column, [title, el("p", { class: "empty", text: "The report appears here when the investigation is done." })]);
    return;
  }
  if (incident.status === "failed") {
    fillReport(column, [
      title,
      el("p", { class: "empty", text: `Analysis failed: ${incident.error || "unknown error"}` }),
    ]);
    return;
  }
  const report = incident.report;
  if (!report) {
    fillReport(column, [title, el("p", { class: "empty", text: "The report appears here when the investigation is done." })]);
    return;
  }
  const parts = [title, el("div", { testid: "report" })];
  const body = parts[1];
  body.append(el("p", { class: "summary", testid: "report-summary", text: report.summary || "" }));
  const confidence = el("p", {}, [
    el("span", {
      class: `badge ${report.confidence || "low"}`,
      testid: "report-confidence",
      text: (report.confidence || "low").toUpperCase(),
    }),
    el("span", { text: report.confidence_reason || "" }),
  ]);
  if (report.incomplete) confidence.append(el("span", { class: "tag", text: " incomplete – step limit reached" }));
  body.append(confidence);
  if (report.no_failure_found) {
    body.append(el("p", { text: "No failure found in this log." }));
  } else {
    body.append(el("h3", { class: "section-label", text: "Symptom" }));
    body.append(el("p", { text: report.symptom || "" }));
    const cause = report.root_cause || {};
    const where = [cause.file, cause.line].filter((part) => part != null).join(":");
    body.append(el("h3", { class: "section-label", text: "Root cause" }));
    body.append(
      el("p", {
        testid: "report-root-cause",
        text: [cause.category, where].filter(Boolean).join(" · ") + (cause.description ? ` — ${cause.description}` : ""),
      }),
    );
    body.append(el("h3", { class: "section-label", text: "Evidence" }));
    for (const [index, item] of (report.evidence || []).entries()) {
      const open = state.expandedEvidence.has(index);
      body.append(
        el(
          "button",
          {
            type: "button",
            class: "evidence",
            testid: "evidence",
            on: {
              click: () => {
                if (open) state.expandedEvidence.delete(index);
                else state.expandedEvidence.add(index);
                renderReport();
              },
            },
          },
          [
            el("span", { text: `${item.file} ${item.start_line}–${item.end_line}` }),
            el("span", { class: "note", text: ` ${item.why || ""}` }),
            open ? el("pre", { class: "quote", text: item.quote || "" }) : null,
          ],
        ),
      );
    }
  }
  body.append(el("h3", { class: "section-label", text: "Proposed fix" }));
  const diff = report.fix?.diff;
  if (diff) {
    const copied = Date.now() < state.copiedUntil;
    body.append(
      el("div", { class: "actions" }, [
        el("button", { type: "button", testid: "copy-diff", text: copied ? "Copied" : "Copy", on: { click: () => copyDiff(diff) } }),
        el("a", { testid: "download-patch", href: `/api/incidents/${incident.id}/patch`, text: "Download .patch" }),
      ]),
    );
    body.append(el("div", { class: "diff", testid: "diff" }, diffLines(diff)));
  } else {
    const notes = (report.fix?.notes || []).join(" ");
    body.append(el("p", { class: "note", testid: "diff", text: notes || "No code change proposed" }));
  }
  if (report.open_questions?.length) {
    body.append(el("h3", { class: "section-label", text: "Open questions" }));
    for (const question of report.open_questions) body.append(el("p", { text: question }));
  }
  for (const turn of incident.conversation || []) {
    body.append(
      el("div", { class: "turn", testid: "turn" }, [
        el("p", {}, [el("b", { text: "You" }), el("span", { text: ` ${turn.question}` })]),
        el("p", {}, [el("b", { text: "Sherlog" }), el("span", { text: ` ${turn.answer}` })]),
      ]),
    );
  }
  const input = el("input", {
    testid: "ask-input",
    type: "text",
    placeholder: "Ask a follow-up…",
    "aria-label": "Ask a follow-up",
  });
  body.append(
    el("form", { class: "ask", on: { submit: (event) => ask(event, input) } }, [
      input,
      el("button", { type: "submit", testid: "ask-send", text: "Ask" }),
    ]),
  );
  fillReport(column, parts);
}

function render() {
  renderPills();
  renderBreaks();
  renderBanner();
  renderIncidents();
  renderSteps();
  renderReport();
  renderDialog();
}

function renderDialog() {
  for (const name of ["sample", "paste", "upload"]) {
    const tab = $(`[data-testid="tab-${name}"]`);
    const panel = $(`[data-panel="${name}"]`);
    const selected = state.dialogTab === name;
    tab.setAttribute("aria-selected", selected ? "true" : "false");
    panel.hidden = !selected;
  }
  const error = $('[data-testid="dialog-error"]');
  error.textContent = state.dialogError;
  error.hidden = !state.dialogError;
  const select = $('[data-testid="sample-select"]');
  const current = select.value;
  select.replaceChildren(
    ...(state.config?.scenarios || []).map((scenario) => el("option", { value: scenario.id, text: scenario.title })),
  );
  if ([...select.options].some((option) => option.value === current)) select.value = current;
}

function showBanner(text) {
  state.banner = text;
  renderBanner();
  clearTimeout(showBanner.timer);
  showBanner.timer = setTimeout(() => {
    state.banner = null;
    renderBanner();
  }, 6000);
}

async function refreshIncidents() {
  const list = await get("/api/incidents");
  state.incidents = new Map(list.map((incident) => [incident.id, incident]));
  renderIncidents();
}

async function selectIncident(id, byUser) {
  if (byUser) state.userPickedAt = Date.now();
  state.selectedId = id;
  state.expandedSteps = new Set();
  state.expandedEvidence = new Set();
  state.detail = await get(`/api/incidents/${id}`);
  render();
}

function rememberCreated(summary) {
  const next = new Map([[summary.id, summary]]);
  for (const [id, incident] of state.incidents) if (id !== summary.id) next.set(id, incident);
  state.incidents = next;
  const recentPick = Date.now() - state.userPickedAt < 10000;
  if (!recentPick) selectIncident(summary.id, false);
  else renderIncidents();
}

async function trigger(id) {
  state.triggering = id;
  renderBreaks();
  try {
    const result = await post(`/api/demo/trigger/${id}`);
    if (result.mode === "replay") showBanner("Demo service is not running – replaying a recorded log instead.");
  } catch (error) {
    showBanner(error.detail || error.message);
  } finally {
    state.triggering = null;
    renderBreaks();
  }
}

async function rerunIncident() {
  if (!state.selectedId) return;
  await post(`/api/incidents/${state.selectedId}/analyze`);
  state.detail = { ...state.detail, status: "queued", steps: [], report: null, error: null };
  render();
}

async function ask(event, input) {
  event.preventDefault();
  const question = input.value.trim();
  if (!question || !state.selectedId) return;
  const result = await post(`/api/incidents/${state.selectedId}/ask`, { question });
  state.detail.conversation = [...(state.detail.conversation || []), result.turn || { question, answer: result.answer }];
  input.value = "";
  renderReport();
}

async function copyDiff(diff) {
  try {
    await navigator.clipboard.writeText(diff);
  } catch {
    const field = document.createElement("textarea");
    field.value = diff;
    field.setAttribute("aria-hidden", "true");
    field.style.position = "fixed";
    field.style.left = "-9999px";
    document.body.append(field);
    field.select();
    document.execCommand("copy");
    field.remove();
  }
  state.copiedUntil = Date.now() + 2000;
  renderReport();
  setTimeout(() => {
    if (Date.now() >= state.copiedUntil) renderReport();
  }, 2000);
}

function dialogErrorFor(error) {
  if (error.status === 413) return "That file is larger than 5 MB.";
  if (error.status === 415) return "That does not look like a text log.";
  return error.detail || error.message;
}

async function analyze(event) {
  event.preventDefault();
  state.dialogError = "";
  state.busy = true;
  renderDialog();
  try {
    let created;
    if (state.dialogTab === "sample") {
      created = await post("/api/incidents", { source: "sample", scenario_id: $('[data-testid="sample-select"]').value });
    } else if (state.dialogTab === "paste") {
      created = await post("/api/incidents", { source: "paste", text: $('[data-testid="paste-text"]').value });
    } else {
      const file = $('[data-testid="upload-file"]').files[0];
      const limit = state.config?.limits?.upload_bytes || 5 * 1024 * 1024;
      if (file && file.size > limit) throw Object.assign(new Error("That file is larger than 5 MB."), { status: 413 });
      const form = new FormData();
      form.set("source", "upload");
      if (file) form.set("file", file);
      created = await upload("/api/incidents", form);
    }
    $("#new-dialog").close();
    if (created?.id) await selectIncident(created.id, false);
  } catch (error) {
    state.dialogError = dialogErrorFor(error);
    renderDialog();
  } finally {
    state.busy = false;
  }
}

function mountVoice() {
  const host = document.getElementById("voice-widget");
  const embed = state.config?.mazed?.embed_html;
  if (!host || !state.config?.mazed?.enabled || !embed) return;
  try {
    const template = document.createElement("template");
    template.innerHTML = embed;
    const fragment = document.importNode(template.content, true);
    for (const script of [...fragment.querySelectorAll("script")]) {
      const copy = document.createElement("script");
      for (const attr of script.attributes) copy.setAttribute(attr.name, attr.value);
      copy.textContent = script.textContent;
      copy.onerror = () => {};
      script.replaceWith(copy);
    }
    host.replaceChildren(fragment);
  } catch {
    host.replaceChildren();
  }
}

function onStream(name, raw) {
  const data = JSON.parse(raw);
  if (name === "incident.created") rememberCreated(data);
  if (name === "incident.updated") {
    if (state.incidents.has(data.id)) state.incidents.set(data.id, { ...state.incidents.get(data.id), ...data });
    else rememberCreated(data);
    if (state.detail?.id === data.id) state.detail = { ...state.detail, ...data };
    renderIncidents();
    renderSteps();
  }
  if (name === "analysis.step" && state.detail?.id === data.incident_id) {
    const steps = [...(state.detail.steps || [])];
    const index = steps.findIndex((step) => step.index === data.step.index);
    if (index >= 0) steps[index] = data.step;
    else steps.push(data.step);
    steps.sort((a, b) => a.index - b.index);
    state.detail.steps = steps;
    if (state.detail.status === "queued") state.detail.status = "analyzing";
    renderSteps();
  }
  if ((name === "analysis.completed" || name === "analysis.failed") && data.incident_id === state.selectedId) {
    selectIncident(data.incident_id, false);
  }
  if (name === "status") {
    state.status = data;
    renderPills();
    renderBanner();
  }
}

function connectStream() {
  const stream = new EventSource("/api/stream");
  stream.onopen = () => {
    if (state.streamSeen) refreshIncidents().catch(() => {});
    state.streamSeen = true;
  };
  stream.onerror = () => {};
  for (const name of ["incident.created", "incident.updated", "analysis.step", "analysis.completed", "analysis.failed", "status"]) {
    stream.addEventListener(name, (event) => onStream(name, event.data));
  }
}

function bind() {
  $('[data-testid="new-analysis"]').addEventListener("click", () => {
    state.dialogError = "";
    renderDialog();
    $("#new-dialog").showModal();
  });
  $("#dialog-close").addEventListener("click", () => $("#new-dialog").close());
  for (const name of ["sample", "paste", "upload"]) {
    $(`[data-testid="tab-${name}"]`).addEventListener("click", () => {
      state.dialogTab = name;
      renderDialog();
    });
  }
  $("#analyze-form").addEventListener("submit", analyze);
  $('[data-testid="reset"]').addEventListener("click", () => post("/api/demo/reset").catch(() => {}));
}

async function init() {
  bind();
  connectStream();
  try {
    const [config, health, incidents] = await Promise.all([get("/api/config"), get("/api/health"), get("/api/incidents")]);
    state.config = config;
    state.status = health;
    state.incidents = new Map(incidents.map((incident) => [incident.id, incident]));
  } catch {
    /* API is not up yet; the shell still renders. */
  }
  render();
  setInterval(renderIncidents, 15000);
}

init();
