const LENGTH = { 73: "~3s", 124: "~5s", 243: "~10s", 362: "~15s" };
const MODE = { still: "Still", reference: "Reference", compose: "Compose", video: "Video", swap: "Swap" };

const directoryInput = document.querySelector("#directory");
const allBox = document.querySelector("#all");
const summary = document.querySelector("#summary");
const go = document.querySelector("#go");
const message = document.querySelector("#message");
const grid = document.querySelector("#grid");
const statusLine = document.querySelector("#status");
const studioStart = document.querySelector("#studio-start");
const studioStop = document.querySelector("#studio-stop");
const studioMessage = document.querySelector("#studio-message");
const loraActiveSet = document.querySelector("#lora-active-set");
const loraSetsEl = document.querySelector("#lora-sets");
const loraSave = document.querySelector("#lora-save");
const loraMessage = document.querySelector("#lora-message");
const inboxEl = document.querySelector("#inbox");
const libraryEl = document.querySelector("#library");
const inboxEmpty = document.querySelector("#inbox-empty");
const libraryEmpty = document.querySelector("#library-empty");
const promptMessage = document.querySelector("#prompt-message");
const tabs = [...document.querySelectorAll(".tab")];
const panels = [...document.querySelectorAll(".panel")];

let jobs = [];
let studioOpen = false;
let busy = false;
let catalog = [];
let visibility = { active_set: "all", sets: {} };

function formatBytes(size) {
  if (!size) return "0 MB";
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
  if (size < 1024 ** 3) return `${(size / 1024 / 1024).toFixed(1)} MB`;
  return `${(size / 1024 ** 3).toFixed(2)} GB`;
}

function formatWhen(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function setLine(el, text, kind) {
  el.textContent = text || "";
  el.className = kind === "bad" ? "is-bad" : kind === "ok" ? "is-ok" : "";
}

function selectedIds() {
  return [...grid.querySelectorAll(".card input:checked")].map((box) => box.value);
}

function refreshControls() {
  const selected = selectedIds();
  const boxes = [...grid.querySelectorAll(".card input")];
  allBox.checked = boxes.length > 0 && selected.length === boxes.length;
  allBox.indeterminate = selected.length > 0 && selected.length < boxes.length;
  const bytes = selected.reduce((total, id) => {
    const job = jobs.find((item) => item.id === id);
    return total + (job ? job.bytes : 0);
  }, 0);
  summary.textContent = selected.length
    ? `${selected.length} selected · ${formatBytes(bytes)}`
    : "Nothing selected";
  go.disabled = busy || studioOpen || selected.length === 0 || !directoryInput.value.trim();
  boxes.forEach((box) => box.closest(".card").classList.toggle("is-on", box.checked));
  studioStart.disabled = studioOpen;
  studioStop.disabled = !studioOpen;
}

function renderJobs() {
  grid.replaceChildren();
  if (!jobs.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No jobs in the studio.";
    grid.append(empty);
    refreshControls();
    return;
  }
  for (const job of jobs) {
    const card = document.createElement("label");
    card.className = "card";
    const thumb = document.createElement("div");
    thumb.className = "thumb";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = job.id;
    box.addEventListener("click", (event) => event.stopPropagation());
    thumb.append(box);
    if (job.thumb) {
      const image = document.createElement("img");
      image.alt = "";
      image.loading = "lazy";
      image.src = `/api/jobs/${job.id}/thumb`;
      image.addEventListener("error", () => {
        image.remove();
        const missing = document.createElement("span");
        missing.textContent = "No picture";
        thumb.append(missing);
      });
      thumb.append(image);
    } else {
      const missing = document.createElement("span");
      missing.textContent = job.present ? "No picture" : "Files already gone";
      thumb.append(missing);
    }
    const meta = document.createElement("div");
    meta.className = "meta";
    const title = document.createElement("strong");
    const length = LENGTH[job.frames] || "";
    const mode = MODE[job.mode] || job.mode || "Job";
    title.textContent = length ? `${mode} · ${length}` : mode;
    const when = document.createElement("span");
    when.textContent = formatWhen(job.created_at);
    const size = document.createElement("span");
    size.textContent = job.present ? formatBytes(job.bytes) : "Files already gone";
    if (job.status && job.status !== "done") {
      size.className = "error";
      size.textContent = `${job.status} · ${size.textContent}`;
    }
    meta.append(title, when, size);
    card.append(thumb, meta);
    grid.append(card);
  }
  refreshControls();
}

function renderLoraSets() {
  loraActiveSet.replaceChildren();
  const keys = Object.keys(visibility.sets || {});
  for (const key of keys) {
    const option = document.createElement("option");
    option.value = key;
    option.textContent = visibility.sets[key].label || key;
    loraActiveSet.appendChild(option);
  }
  loraActiveSet.value = visibility.active_set || keys[0] || "all";

  loraSetsEl.replaceChildren();
  for (const key of keys) {
    const block = document.createElement("div");
    block.className = "lora-set";
    block.dataset.set = key;
    const heading = document.createElement("h3");
    heading.textContent = visibility.sets[key].label || key;
    block.appendChild(heading);
    const list = document.createElement("div");
    list.className = "lora-checks";
    const enabled = new Set(visibility.sets[key].enabled || []);
    for (const item of catalog) {
      const label = document.createElement("label");
      label.className = "check";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = item.id;
      box.checked = enabled.has(item.id);
      box.disabled = !item.installed;
      const text = document.createElement("span");
      text.textContent = item.label + (item.installed ? "" : " (not installed)");
      label.append(box, text);
      list.appendChild(label);
    }
    block.appendChild(list);
    loraSetsEl.appendChild(block);
  }
}

function collectVisibility() {
  const sets = {};
  for (const block of loraSetsEl.querySelectorAll(".lora-set")) {
    const key = block.dataset.set;
    const enabled = [...block.querySelectorAll("input:checked")].map((box) => box.value);
    sets[key] = {
      label: visibility.sets[key]?.label || key,
      enabled,
    };
  }
  return { active_set: loraActiveSet.value, sets };
}

function promptCard(entry, kind) {
  const card = document.createElement("article");
  card.className = "prompt-card";
  const head = document.createElement("div");
  head.className = "prompt-head";
  const title = document.createElement("strong");
  const mode = MODE[entry.mode] || entry.mode || "Job";
  title.textContent = entry.title || `${mode} · ${entry.job_id?.slice(0, 6) || ""}`;
  const meta = document.createElement("span");
  const loras = (entry.loras || []).map((item) => item.id || item.file).filter(Boolean).join(", ") || "none";
  meta.textContent = `${mode} · ${entry.size || ""} · seed ${entry.seed ?? "?"} · LoRAs: ${loras}`;
  head.append(title, meta);
  const body = document.createElement("pre");
  body.textContent = entry.prompt || "";
  card.append(head, body);
  if (entry.note) {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = entry.note;
    card.append(note);
  }
  const actions = document.createElement("div");
  actions.className = "prompt-actions";
  if (kind === "inbox") {
    const titleInput = document.createElement("input");
    titleInput.type = "text";
    titleInput.placeholder = "Title";
    titleInput.value = `${mode} · ${entry.job_id?.slice(0, 6) || ""}`;
    const noteInput = document.createElement("input");
    noteInput.type = "text";
    noteInput.placeholder = "Note (optional)";
    const keep = document.createElement("button");
    keep.type = "button";
    keep.textContent = "Keep";
    keep.addEventListener("click", () => keepPrompt(entry.job_id, titleInput.value, noteInput.value));
    actions.append(titleInput, noteInput, keep);
  }
  const del = document.createElement("button");
  del.type = "button";
  del.className = "danger";
  del.textContent = kind === "inbox" ? "Delete" : "Remove";
  del.addEventListener("click", () => deletePrompt(entry.job_id));
  actions.append(del);
  card.append(actions);
  return card;
}

function renderPrompts(inbox, library) {
  inboxEl.replaceChildren();
  libraryEl.replaceChildren();
  inboxEmpty.hidden = inbox.length > 0;
  libraryEmpty.hidden = library.length > 0;
  for (const entry of inbox) inboxEl.appendChild(promptCard(entry, "inbox"));
  for (const entry of library) libraryEl.appendChild(promptCard(entry, "library"));
}

async function loadStatus() {
  const response = await fetch("/api/status");
  const body = await response.json();
  studioOpen = Boolean(body.studio_open);
  if (!directoryInput.value && body.directory) directoryInput.value = body.directory;
  const active = visibility.active_set || "all";
  statusLine.textContent = studioOpen
    ? `Studio running on 8780 · active LoRA set: ${active}`
    : `Studio stopped · ${jobs.length} job${jobs.length === 1 ? "" : "s"}`;
  statusLine.classList.toggle("is-bad", false);
  refreshControls();
}

async function loadJobs() {
  const response = await fetch("/api/jobs");
  if (!response.ok) throw new Error("The job list could not be loaded.");
  jobs = await response.json();
  renderJobs();
}

async function loadLoras() {
  const response = await fetch("/api/loras");
  if (!response.ok) throw new Error("LoRA settings could not be loaded.");
  const body = await response.json();
  catalog = body.catalog || [];
  visibility = body.visibility || visibility;
  renderLoraSets();
}

async function loadPrompts() {
  const response = await fetch("/api/prompts/inbox");
  if (!response.ok) throw new Error("Prompt inbox could not be loaded.");
  const body = await response.json();
  renderPrompts(body.inbox || [], body.library || []);
}

async function keepPrompt(jobId, title, note) {
  setLine(promptMessage, "Saving…");
  try {
    const response = await fetch("/api/prompts/keep", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jobId, title, note }),
    });
    const body = await response.json();
    if (!response.ok) {
      setLine(promptMessage, body.detail || "Could not keep prompt.", "bad");
      return;
    }
    setLine(promptMessage, "Prompt saved to the library.", "ok");
    await loadPrompts();
  } catch (error) {
    setLine(promptMessage, error.message || "Could not keep prompt.", "bad");
  }
}

async function deletePrompt(jobId) {
  if (!window.confirm("Remove this prompt from the inbox or library?")) return;
  setLine(promptMessage, "Removing…");
  try {
    const response = await fetch("/api/prompts/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jobId }),
    });
    if (!response.ok) {
      const body = await response.json();
      setLine(promptMessage, body.detail || "Could not delete.", "bad");
      return;
    }
    setLine(promptMessage, "Removed.", "ok");
    await loadPrompts();
  } catch (error) {
    setLine(promptMessage, error.message || "Could not delete.", "bad");
  }
}

function showPanel(name) {
  for (const tab of tabs) tab.classList.toggle("is-on", tab.dataset.panel === name);
  for (const panel of panels) {
    const on = panel.id === `panel-${name}`;
    panel.classList.toggle("is-on", on);
    panel.hidden = !on;
  }
  if (name === "loras") loadLoras().catch((error) => setLine(loraMessage, error.message, "bad"));
  if (name === "prompts") loadPrompts().catch((error) => setLine(promptMessage, error.message, "bad"));
}

for (const tab of tabs) {
  tab.addEventListener("click", () => showPanel(tab.dataset.panel));
}

directoryInput.addEventListener("input", refreshControls);
allBox.addEventListener("click", (event) => event.stopPropagation());
allBox.addEventListener("change", () => {
  grid.querySelectorAll(".card input").forEach((box) => {
    box.checked = allBox.checked;
  });
  refreshControls();
});
grid.addEventListener("change", refreshControls);

go.addEventListener("click", async () => {
  const ids = selectedIds();
  const directory = directoryInput.value.trim();
  if (!ids.length || !directory || studioOpen) return;
  const label = ids.length === 1 ? "1 job" : `${ids.length} jobs`;
  if (!window.confirm(`Move ${label} to ${directory}? They will be removed from Tela Studio.`)) return;
  busy = true;
  refreshControls();
  setLine(message, "Archiving…");
  try {
    const response = await fetch("/api/archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ directory, ids }),
    });
    const body = await response.json();
    if (!response.ok) {
      setLine(message, typeof body.detail === "string" ? body.detail : "Archive failed.", "bad");
      return;
    }
    const parts = [];
    if (body.backup) parts.push(`Saved ${body.backup}`);
    if (body.moved?.length) parts.push(`Moved ${body.moved.length}`);
    if (body.dropped?.length) parts.push(`removed ${body.dropped.length} already-missing listings`);
    if (body.errors?.length) parts.push(`${body.errors.length} failed`);
    setLine(message, parts.join(". ") + (body.warning ? `. ${body.warning}` : "."), body.errors?.length ? "bad" : "ok");
    await loadJobs();
    await loadStatus();
  } catch (error) {
    setLine(message, error.message || "Archive failed.", "bad");
  } finally {
    busy = false;
    refreshControls();
  }
});

studioStart.addEventListener("click", async () => {
  setLine(studioMessage, "Starting studio…");
  try {
    const response = await fetch("/api/studio/start", { method: "POST" });
    const body = await response.json();
    if (!response.ok) {
      setLine(studioMessage, body.detail || "Start failed.", "bad");
      return;
    }
    setLine(studioMessage, body.started ? "Studio started." : body.detail || "Studio is already running.", "ok");
    await loadStatus();
  } catch (error) {
    setLine(studioMessage, error.message || "Start failed.", "bad");
  }
});

studioStop.addEventListener("click", async () => {
  if (!window.confirm("Stop Tela Studio? Queued renders will stay in jobs.json, but the GPU will be released.")) return;
  setLine(studioMessage, "Stopping studio…");
  try {
    const response = await fetch("/api/studio/stop", { method: "POST" });
    const body = await response.json();
    setLine(studioMessage, body.stopped?.length ? `Stopped studio (PIDs: ${body.stopped.join(", ")}).` : "Studio is not running.", "ok");
    await loadStatus();
  } catch (error) {
    setLine(studioMessage, error.message || "Stop failed.", "bad");
  }
});

loraSave.addEventListener("click", async () => {
  setLine(loraMessage, "Saving…");
  try {
    const payload = collectVisibility();
    const response = await fetch("/api/loras/visibility", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await response.json();
    if (!response.ok) {
      setLine(loraMessage, body.detail || "Save failed.", "bad");
      return;
    }
    visibility = body;
    setLine(loraMessage, `Saved. Studio is using the ${body.active_set} set.`, "ok");
    renderLoraSets();
    await loadStatus();
  } catch (error) {
    setLine(loraMessage, error.message || "Save failed.", "bad");
  }
});

Promise.all([loadJobs(), loadLoras(), loadPrompts()])
  .then(() => loadStatus())
  .catch((error) => {
    statusLine.textContent = "Could not load admin data.";
    statusLine.classList.add("is-bad");
    setLine(message, error.message, "bad");
  });

setInterval(() => {
  loadStatus().catch(() => {});
}, 3000);