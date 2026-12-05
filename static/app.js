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

const STILL_SIZES = [
  ["1024x1024", "1024 × 1024"],
  ["768x768", "768 × 768"],
  ["832x1216", "832 × 1216"],
  ["1216x832", "1216 × 832"],
];
const VIDEO_SIZES = [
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
  video: {
    lede: "FL2VA checkpoint. Add an opening frame, a closing frame, or neither. Clips are about 3 or 5 seconds.",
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
    lede: "Ref2VA checkpoint. A character image and an optional motion guide, which also supplies the audio. No LoRA is loaded.",
    placeholder: "Replace the person in the guide with the character from the reference, matching the motion.",
    submit: "Generate swap",
    sizes: VIDEO_SIZES,
    fields: [
      { name: "ref", label: "Character image", accept: "image/png,image/jpeg,image/webp" },
      { name: "guide", label: "Motion guide", accept: "video/mp4,video/webm,video/quicktime" },
    ],
    timing: true,
  },
};

let mode = "still";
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
  if (spec.sizes.some(([value]) => value === previous)) sizeEl.value = previous;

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
  const cap = body.vram_budget ? ` · cap ${body.vram_budget}` : "";
  healthEl.innerHTML = `<strong>${gpu.name || "GPU"}</strong> · ${free} / ${total} GB free${cap} · ${worker}${waiting}`;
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
  else stageStatus.textContent = selected.error || "Render failed.";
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
  if ((mode === "reference" || mode === "swap") && !inputFile("ref")) {
    showFormError(mode === "swap" ? "Add a character image." : "Add a reference image.");
    return;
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
  for (const field of MODES[mode].fields) {
    const file = inputFile(field.name);
    if (file) body.set(field.name, file);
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

applyMode("still");
refreshHealth();
refreshJobs();
setInterval(refreshHealth, 20000);
setInterval(() => {
  const active = jobs.some((job) => job.status === "queued" || job.status === "running");
  if (active || document.visibilityState === "visible") refreshJobs();
  else render();
}, 1000);
