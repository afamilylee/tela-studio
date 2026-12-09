const form = document.querySelector("#form");
const promptEl = document.querySelector("#prompt");
const sizeEl = document.querySelector("#size");
const seedEl = document.querySelector("#seed");
const uploadsEl = document.querySelector("#uploads");
const formError = document.querySelector("#form-error");
const submitBtn = document.querySelector("#submit");
const ledeEl = document.querySelector("#lede");
const healthEl = document.querySelector("#health");
const queueEl = document.querySelector("#queue");
const frameEmpty = document.querySelector("#empty");
const preview = document.querySelector("#preview");
const previewVideo = document.querySelector("#preview-video");
const stageStatus = document.querySelector("#stage-status");
const caption = document.querySelector("#caption");
const strip = document.querySelector("#strip");
const modeButtons = [...document.querySelectorAll(".mode")];
const promptPickBtn = document.querySelector("#prompt-pick");
const promptDialog = document.querySelector("#prompt-dialog");
const promptClose = document.querySelector("#prompt-close");
const promptSearch = document.querySelector("#prompt-search");
const promptResults = document.querySelector("#prompt-results");
const promptSetNote = document.querySelector("#prompt-set-note");

const STILL_SIZES = [
  ["1024x1024", "1024 × 1024"],
  ["768x768", "768 × 768"],
  ["832x1216", "832 × 1216"],
  ["1216x832", "1216 × 832"],
];
const VIDEO_SIZES = [
  ["384x672", "384 × 672 phone"],
  ["416x736", "416 × 736 phone"],
  ["640x384", "640 × 384"],
  ["736x416", "736 × 416"],
  ["768x768", "768 × 768"],
];

const MODES = {
  still: {
    lede: "Image checkpoint. One render uses the GPU at a time.",
    placeholder: "A quiet portrait in late afternoon light.",
    submit: "Generate still",
    sizes: STILL_SIZES,
    fields: [],
  },
  reference: {
    lede: "Image checkpoint plus one picture of the subject.",
    placeholder: "The subject from the reference, standing in a sunlit kitchen.",
    submit: "Generate still",
    sizes: STILL_SIZES,
    fields: [{ name: "ref", label: "Reference image", accept: "image/png,image/jpeg,image/webp" }],
  },
  compose: {
    lede: "Image checkpoint. The reference is Picture 1. Each character is the next picture, in the order shown. Up to 15 characters.",
    placeholder: "The person from <Picture 2> in the pose of <Picture 1>.",
    submit: "Generate still",
    sizes: STILL_SIZES,
    fields: [{ name: "ref", label: "Reference image", accept: "image/png,image/jpeg,image/webp" }],
    characters: true,
  },
  video: {
    lede: "FL2VA checkpoint. Add an opening frame, a closing frame, or neither. Clips run about 3, 5, 10, or 15 seconds.",
    placeholder: "A handheld shot of a red cup on a wooden table as the curtain moves.",
    submit: "Generate video",
    sizes: VIDEO_SIZES,
    fields: [
      { name: "first_frame", label: "Opening frame", accept: "image/png,image/jpeg,image/webp" },
      { name: "last_frame", label: "Closing frame", accept: "image/png,image/jpeg,image/webp" },
    ],
    timing: true,
  },
  swap: {
    lede: "Pika Flex is always applied. Swap covers the guide face before rendering, and the character image supplies the face. Match the guide keeps a phone clip tall. Keep each section heading on its own line.",
    placeholder: "Replace the person in the guide with the character from the reference, matching the motion.",
    submit: "Generate swap",
    sizes: [["guide", "Match the guide"], ...VIDEO_SIZES],
    fields: [
      { name: "ref", label: "Character image", accept: "image/png,image/jpeg,image/webp" },
      { name: "guide", label: "Motion guide", accept: "video/mp4,video/webm,video/quicktime" },
    ],
    timing: true,
  },
};

let mode = "still";
let installedLoras = [];
let jobs = [];
let selectedId = null;
let shownMedia = "";

function elapsed(iso) {
  if (!iso) return "";
  const seconds = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function statusLabel(job) {
  if (job.status === "queued") return "Queued";
  if (job.status === "running") return `Rendering ${elapsed(job.started_at)}`;
  if (job.status === "cancelled") return "Cancelled";
  if (job.status === "done") return job.kind === "video" ? `${job.frames}f` : job.size;
  return "Failed";
}

function fileField(field) {
  const label = document.createElement("label");
  const title = document.createElement("span");
  title.textContent = field.label;
  const input = document.createElement("input");
  input.type = "file";
  input.name = field.name;
  input.accept = field.accept;
  label.append(title, input);
  return label;
}

function applyMode(next) {
  const previousMode = mode;
  mode = next;
  const spec = MODES[mode];
  for (const button of modeButtons) {
    const on = button.dataset.mode === mode;
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-selected", on ? "true" : "false");
  }
  ledeEl.textContent = spec.lede;
  promptEl.placeholder = spec.placeholder;
  submitBtn.textContent = spec.submit;
  const previous = sizeEl.value;
  sizeEl.replaceChildren();
  for (const [value, label] of spec.sizes) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    sizeEl.appendChild(option);
  }
  if (next === "swap" && previousMode !== "swap") sizeEl.value = "guide";
  else if (spec.sizes.some(([value]) => value === previous)) sizeEl.value = previous;

  uploadsEl.replaceChildren();
  if (spec.fields.length) {
    const grid = document.createElement("div");
    grid.className = spec.fields.length > 1 ? "row" : "";
    for (const field of spec.fields) grid.appendChild(fileField(field));
    uploadsEl.appendChild(grid);
  }
  if (spec.timing) {
    const row = document.createElement("div");
    row.className = "row";
    row.innerHTML = `
      <label><span>Length</span>
        <select name="frames">
          <option value="73">73 frames · about 3 s</option>
          <option value="124">124 frames · about 5 s</option>
          <option value="243">243 frames · about 10 s</option>
          <option value="362">362 frames · about 15 s</option>
        </select>
      </label>
      <label><span>Audio</span>
        <select name="audio">
          <option value="generate">Generate</option>
          <option value="none">Silent</option>
        </select>
      </label>`;
    uploadsEl.appendChild(row);
  }
  if (spec.characters) ensureCharacters();
  ensureLora();
}

function ensureCharacters() {
  const block = document.createElement("div");
  block.className = "characters";
  const list = document.createElement("div");
  list.className = "character-list";
  const add = document.createElement("button");
  add.type = "button";
  add.className = "add";
  add.textContent = "Add character";
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.textContent = "The reference image is Picture 1. Character rows are Picture 2, Picture 3, and so on, from top to bottom. Use those names in the prompt.";
  block.append(list, add, hint);
  uploadsEl.appendChild(block);

  const rows = () => [...list.querySelectorAll(".character-row")];
  const redraw = () => {
    const items = rows();
    items.forEach((row, index) => {
      row.querySelector("span").textContent = `Character · Picture ${index + 2}`;
      row.querySelector("button").hidden = items.length === 1;
    });
    add.disabled = items.length >= 15;
  };
  const addRow = () => {
    if (rows().length >= 15) return;
    const row = document.createElement("div");
    row.className = "character-row";
    const label = document.createElement("label");
    const title = document.createElement("span");
    const input = document.createElement("input");
    input.type = "file";
    input.name = "characters";
    input.accept = "image/png,image/jpeg,image/webp";
    label.append(title, input);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      row.remove();
      redraw();
    });
    row.append(label, remove);
    list.append(row);
    redraw();
  };
  add.addEventListener("click", addRow);
  addRow();
}

function lorasForMode() {
  return installedLoras.filter((item) => item.modes.includes(mode));
}

function ensureLora() {
  const choices = lorasForMode();
  const existing = uploadsEl.querySelector(".lora");
  if (!choices.length && mode !== "swap") {
    existing?.remove();
    return;
  }
  if (existing) {
    existing.redraw();
    return;
  }
  const block = document.createElement("div");
  block.className = "lora";
  const list = document.createElement("div");
  list.className = "lora-list";
  const add = document.createElement("button");
  add.type = "button";
  add.className = "add";
  add.textContent = "Add LoRA";
  if (mode === "swap") {
    const fixed = document.createElement("p");
    fixed.className = "hint fixed-lora";
    fixed.textContent = "Pika Flex is always applied at strength 1, on the 6-step schedule. The rows below are extra.";
    block.append(fixed);
  }
  block.append(list, add);
  uploadsEl.appendChild(block);

  const rows = () => [...list.querySelectorAll(".lora-row")];
  const redraw = () => {
    const items = rows();
    const seen = new Set();
    const resolved = items.map((row) => {
      const value = row.querySelector("select").value;
      if (!value || value === "none" || seen.has(value)) return "none";
      seen.add(value);
      return value;
    });
    items.forEach((row, index) => {
      const select = row.querySelector("select");
      const current = resolved[index];
      select.replaceChildren();
      const none = document.createElement("option");
      none.value = "none";
      none.textContent = "None";
      select.appendChild(none);
      for (const item of lorasForMode()) {
        const option = document.createElement("option");
        option.value = item.id;
        option.textContent = item.label;
        option.disabled = resolved.some((value, other) => other !== index && value === item.id);
        select.appendChild(option);
      }
      select.value = current;
      const spec = lorasForMode().find((item) => item.id === select.value);
      const hint = row.querySelector(".hint");
      const strength = row.querySelector('input[name="lora_strength"]');
      hint.hidden = !spec;
      hint.textContent = spec ? spec.hint : "";
      strength.disabled = !spec;
      const extra = mode === "swap";
      row.querySelector(".lora-title").textContent = items.length > 1
        ? `${extra ? "Extra LoRA" : "LoRA"} ${index + 1}`
        : (extra ? "Extra LoRA" : "LoRA");
      row.querySelector(".remove").hidden = items.length === 1;
    });
    const fixed = block.querySelector(".fixed-lora");
    if (fixed) {
      const replacing = resolved.some((value) => lorasForMode().find((item) => item.id === value)?.steps);
      fixed.textContent = replacing
        ? "Pika Flex is left off for this render. The extra LoRA brings its own step count."
        : "Pika Flex is always applied at strength 1, on the 6-step schedule. The rows below are extra.";
    }
    add.disabled = items.length >= 3;
    add.hidden = lorasForMode().length < 2;
  };
  const addRow = () => {
    if (rows().length >= 3) return;
    const row = document.createElement("div");
    row.className = "lora-row";
    const controls = document.createElement("div");
    controls.className = "row";
    const label = document.createElement("label");
    const title = document.createElement("span");
    title.className = "lora-title";
    title.textContent = "LoRA";
    const select = document.createElement("select");
    select.name = "lora";
    label.append(title, select);
    const strengthLabel = document.createElement("label");
    const strengthTitle = document.createElement("span");
    strengthTitle.textContent = "Strength";
    const strength = document.createElement("input");
    strength.name = "lora_strength";
    strength.type = "number";
    strength.min = "0.05";
    strength.max = "2";
    strength.step = "0.05";
    strength.value = "0.7";
    strengthLabel.append(strengthTitle, strength);
    controls.append(label, strengthLabel);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      row.remove();
      redraw();
    });
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.hidden = true;
    row.append(controls, remove, hint);
    select.addEventListener("change", () => {
      const spec = lorasForMode().find((item) => item.id === select.value);
      if (spec) strength.value = String(spec.strength);
      redraw();
    });
    list.append(row);
    redraw();
  };
  block.redraw = redraw;
  add.addEventListener("click", addRow);
  if (choices.length) addRow();
  else add.hidden = true;
}

function inputFile(name) {
  return uploadsEl.querySelector(`input[name="${name}"]`)?.files?.[0] || null;
}

async function readError(response) {
  try {
    const body = await response.json();
    if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg).join(" ");
    return body.detail || body.error || response.statusText;
  } catch {
    return response.statusText;
  }
}

function showFormError(message) {
  formError.hidden = !message;
  formError.textContent = message || "";
}

function renderHealth(body) {
  const doctor = body.doctor || {};
  if (!doctor.ok) {
    healthEl.className = "health is-bad";
    healthEl.textContent = doctor.error || "tela doctor failed";
    return;
  }
  const gpu = doctor.gpu || {};
  const free = ((gpu.vram_free_mb || 0) / 1024).toFixed(1);
  const total = ((gpu.vram_total_mb || 0) / 1024).toFixed(1);
  const worker = body.worker === "rendering" ? "Rendering" : "Idle";
  const waiting = body.queued ? ` · ${body.queued} waiting` : "";
  healthEl.className = "health";
  installedLoras = Array.isArray(body.loras) ? body.loras : [];
  ensureLora();
  const cap = body.vram_budget ? ` · cap ${body.vram_budget}` : "";
  const share = body.share && body.share.url ? ` · ${body.share.url}` : "";
  healthEl.innerHTML = `<strong>${gpu.name || "GPU"}</strong> · ${free} / ${total} GB free${cap}${share} · ${worker}${waiting}`;
}

function hideStage(keepVideo) {
  preview.hidden = true;
  frameEmpty.hidden = true;
  stageStatus.hidden = true;
  caption.hidden = true;
  if (!keepVideo) {
    previewVideo.pause();
    previewVideo.hidden = true;
  }
}

function render() {
  queueEl.replaceChildren();
  for (const job of jobs) {
    const item = document.createElement("li");
    if (job.id === selectedId) item.className = "is-selected";
    item.innerHTML = `<span class="dot ${job.status}"></span><span class="prompt"></span><span class="meta"></span>`;
    item.querySelector(".prompt").textContent = job.prompt;
    item.querySelector(".meta").textContent = statusLabel(job);
    if (job.status === "queued" || job.status === "running") {
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "cancel";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", (event) => {
        event.stopPropagation();
        cancelJob(job.id);
      });
      item.appendChild(cancel);
    }
    item.addEventListener("click", () => {
      selectedId = job.id;
      render();
    });
    queueEl.appendChild(item);
  }

  strip.hidden = jobs.length === 0;
  strip.replaceChildren();
  for (const job of jobs) {
    const button = document.createElement("button");
    button.type = "button";
    button.title = job.prompt;
    if (job.id === selectedId) button.className = "is-selected";
    if (job.poster_url || (job.kind !== "video" && job.media_url)) {
      const img = document.createElement("img");
      img.src = job.poster_url || job.media_url;
      img.alt = "";
      button.appendChild(img);
    } else {
      const mark = document.createElement("span");
      mark.className = "pending";
      mark.textContent = job.status === "error" ? "Fail" : job.kind === "video" ? "MP4" : "…";
      button.appendChild(mark);
    }
    button.addEventListener("click", () => {
      selectedId = job.id;
      render();
    });
    strip.appendChild(button);
  }

  const selected = jobs.find((job) => job.id === selectedId) || null;
  const sameVideo = Boolean(
    selected && selected.status === "done" && selected.kind === "video" && selected.media_url && shownMedia === selected.media_url
  );
  hideStage(sameVideo);
  if (!selected) {
    frameEmpty.hidden = false;
    frameEmpty.textContent = "A result will show up here.";
    shownMedia = "";
    return;
  }
  caption.hidden = false;
  const seed = selected.seed === -1 ? "random" : selected.seed;
  const length = selected.kind === "video" ? ` · ${selected.frames} frames` : "";
  caption.textContent = `${selected.mode} · ${selected.size}${length} · seed ${seed} · ${selected.prompt}`;
  if (selected.status === "done" && selected.media_url) {
    if (selected.kind === "video") {
      previewVideo.hidden = false;
      if (selected.poster_url) previewVideo.poster = selected.poster_url;
      if (shownMedia !== selected.media_url) {
        shownMedia = selected.media_url;
        previewVideo.src = selected.media_url;
      }
      return;
    }
    preview.hidden = false;
    preview.alt = selected.prompt;
    stageStatus.textContent = "";
    if (shownMedia !== selected.media_url) {
      shownMedia = selected.media_url;
      preview.src = selected.media_url;
    }
    return;
  }
  shownMedia = "";
  stageStatus.hidden = false;
  if (selected.status === "queued") stageStatus.textContent = "Waiting for the GPU.";
  else if (selected.status === "running") stageStatus.textContent = `Rendering · ${elapsed(selected.started_at)}`;
  else if (selected.status === "cancelled") stageStatus.textContent = "Cancelled.";
  else stageStatus.textContent = selected.error || "Render failed.";
}

async function cancelJob(jobId) {
  if (!window.confirm("Cancel this render?")) return;
  try {
    const response = await fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
    if (!response.ok) {
      showFormError(await readError(response));
      return;
    }
    await refreshJobs();
  } catch {
    showFormError("Could not cancel the job.");
  }
}

function applyPromptEntry(entry) {
  promptEl.value = entry.prompt || "";
  if (entry.mode && MODES[entry.mode]) applyMode(entry.mode);
  if (entry.size && [...sizeEl.options].some((option) => option.value === entry.size)) {
    sizeEl.value = entry.size;
  }
  if (entry.seed !== undefined && entry.seed !== null) {
    seedEl.value = entry.seed === -1 ? "" : String(entry.seed);
  }
  const frames = uploadsEl.querySelector('select[name="frames"]');
  if (frames && entry.frames) frames.value = String(entry.frames);
  const loras = entry.loras || [];
  const block = uploadsEl.querySelector(".lora");
  if (block && loras.length) {
    const add = block.querySelector(".add");
    const list = block.querySelector(".lora-list");
    while (list.querySelectorAll(".lora-row").length < loras.length && !add.disabled) add.click();
    const rows = [...list.querySelectorAll(".lora-row")];
    loras.forEach((item, index) => {
      const row = rows[index];
      if (!row) return;
      const select = row.querySelector("select");
      const strength = row.querySelector('input[name="lora_strength"]');
      if (select && [...select.options].some((option) => option.value === item.id)) {
        select.value = item.id;
        select.dispatchEvent(new Event("change"));
      }
      if (strength && item.strength) strength.value = String(item.strength);
    });
    block.redraw?.();
  }
  promptDialog.close();
}

function renderPromptResults(items) {
  promptResults.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "No saved prompts match this mode and LoRA set.";
    promptResults.append(empty);
    return;
  }
  for (const entry of items) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "prompt-result";
    const loras = (entry.loras || []).map((item) => item.id).filter(Boolean).join(", ") || "none";
    button.innerHTML = `<strong>${entry.title || entry.mode}</strong><span>${entry.mode} · ${entry.size || ""} · seed ${entry.seed ?? "?"} · LoRAs: ${loras}</span><p></p>`;
    button.querySelector("p").textContent = entry.prompt || "";
    button.addEventListener("click", () => applyPromptEntry(entry));
    promptResults.append(button);
  }
}

async function loadPromptLibrary() {
  const params = new URLSearchParams({ mode, q: promptSearch.value.trim() });
  const response = await fetch(`/api/prompt-library?${params}`);
  if (!response.ok) return;
  const body = await response.json();
  const label = body.lora_set?.label || body.active_set || "active set";
  promptSetNote.textContent = `Showing prompts compatible with the ${label} LoRA set.`;
  renderPromptResults(body.prompts || []);
}

async function refreshHealth() {
  try {
    const response = await fetch("/api/health");
    renderHealth(await response.json());
  } catch {
    healthEl.className = "health is-bad";
    healthEl.textContent = "Studio is not responding.";
  }
}

async function refreshJobs() {
  const response = await fetch("/api/jobs");
  if (!response.ok) return;
  jobs = await response.json();
  if (selectedId && !jobs.some((job) => job.id === selectedId)) selectedId = null;
  if (!selectedId && jobs.length) selectedId = jobs[0].id;
  render();
}

for (const button of modeButtons) {
  button.addEventListener("click", () => {
    applyMode(button.dataset.mode);
    showFormError("");
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  showFormError("");
  const prompt = promptEl.value.trim();
  if (!prompt) {
    showFormError("Write a prompt first.");
    return;
  }
  if ((mode === "reference" || mode === "compose" || mode === "swap") && !inputFile("ref")) {
    showFormError(mode === "swap" ? "Add a character image." : "Add a reference image.");
    return;
  }
  const characterInputs = [...uploadsEl.querySelectorAll('input[name="characters"]')];
  if (mode === "compose") {
    const filled = characterInputs.map((input) => input.files[0] || null);
    if (!filled.some(Boolean)) {
      showFormError("Add a character image.");
      return;
    }
    const gap = filled.findIndex((file, index) => !file && filled.slice(index + 1).some(Boolean));
    if (gap !== -1) {
      showFormError("Fill the character rows from the top, with no empty row in between.");
      return;
    }
  }
  const seedRaw = seedEl.value.trim();
  const seed = seedRaw === "" ? -1 : Number(seedRaw);
  if (!Number.isInteger(seed) || seed < -1) {
    showFormError("Seed must be a whole number, or empty for random.");
    return;
  }
  const body = new FormData();
  body.set("mode", mode);
  body.set("prompt", prompt);
  body.set("size", sizeEl.value);
  body.set("seed", String(seed));
  const frames = uploadsEl.querySelector('select[name="frames"]');
  const audio = uploadsEl.querySelector('select[name="audio"]');
  if (frames) body.set("frames", frames.value);
  if (audio) body.set("audio", audio.value);
  const chosenLoras = [];
  for (const select of uploadsEl.querySelectorAll('select[name="lora"]')) {
    if (!select.value || select.value === "none") continue;
    const strength = select.closest(".lora-row").querySelector('input[name="lora_strength"]');
    chosenLoras.push({ id: select.value, strength: strength.value });
  }
  if (new Set(chosenLoras.map((item) => item.id)).size !== chosenLoras.length) {
    showFormError("Choose each LoRA once.");
    return;
  }
  for (const item of chosenLoras) {
    body.append("lora", item.id);
    body.append("lora_strength", item.strength);
  }
  for (const field of MODES[mode].fields) {
    const file = inputFile(field.name);
    if (file) body.set(field.name, file);
  }
  if (mode === "compose") {
    for (const input of characterInputs) {
      if (input.files[0]) body.append("characters", input.files[0]);
    }
  }
  submitBtn.disabled = true;
  try {
    const response = await fetch("/api/jobs", { method: "POST", body });
    if (!response.ok) {
      showFormError(await readError(response));
      return;
    }
    const job = await response.json();
    selectedId = job.id;
    await refreshJobs();
  } catch {
    showFormError("Could not reach the studio.");
  } finally {
    submitBtn.disabled = false;
  }
});

promptEl.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") form.requestSubmit();
});

promptPickBtn.addEventListener("click", async () => {
  promptSearch.value = "";
  promptDialog.showModal();
  await loadPromptLibrary();
});

promptClose.addEventListener("click", () => promptDialog.close());
promptSearch.addEventListener("input", () => {
  loadPromptLibrary().catch(() => {});
});

applyMode("still");
refreshHealth();
refreshJobs();
setInterval(refreshHealth, 20000);
setInterval(() => {
  const active = jobs.some((job) => job.status === "queued" || job.status === "running");
  if (active || document.visibilityState === "visible") refreshJobs();
  else render();
}, 1000);
