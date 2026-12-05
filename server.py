"""Local studio in front of tela. One render process at a time."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
JOBS_DIR = DATA / "jobs"
STATE_PATH = DATA / "jobs.json"
STATIC = ROOT / "static"

STILL_SIZES = ("1024x1024", "768x768", "832x1216", "1216x832")
VIDEO_SIZES = ("640x384", "736x416", "768x768")
FRAMES = (73, 124)
IMAGE_CHECKPOINT = "minimax-h3-image-int4.safetensors"
FL2VA_CHECKPOINT = "minimax-h3-fl2va-int4.safetensors"
REF2VA_CHECKPOINT = "minimax-h3-ref2va-int4.safetensors"
MAX_QUEUED = 8
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024
VRAM_BUDGET = os.environ.get("TELA_VRAM_BUDGET", "6gb")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv"}

jobs: dict[str, dict] = {}
lock = threading.Lock()
pending: list[str] = []
current: str | None = None
wake = threading.Event()
doctor_lock = threading.Lock()
doctor_cache: dict = {"at": 0.0, "body": None}
DOCTOR_TTL_S = 20


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def tela_bin() -> str:
    found = shutil.which("tela")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "tela.exe"
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError("tela.exe is not on PATH")


def load_state() -> None:
    if not STATE_PATH.exists():
        return
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    for job in saved:
        if job.get("status") in {"queued", "running"}:
            job["status"] = "error"
            job["error"] = "Interrupted when the studio restarted."
            job["finished_at"] = job.get("finished_at") or now()
        jobs[job["id"]] = job


def save_state() -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(list(jobs.values()), indent=2), encoding="utf-8")


def is_video(job: dict) -> bool:
    return str(job.get("output_path", "")).lower().endswith(".mp4")


def safe_file(path: Path) -> Path:
    resolved = path.resolve()
    if JOBS_DIR.resolve() not in resolved.parents or not resolved.exists():
        raise HTTPException(status_code=404, detail="File is missing.")
    return resolved


def public_job(job: dict) -> dict:
    out = dict(job)
    media = None
    poster = None
    if job.get("status") == "done":
        media = f"/api/jobs/{job['id']}/media"
        if is_video(job) and job.get("poster_path") and Path(job["poster_path"]).exists():
            poster = f"/api/jobs/{job['id']}/poster"
        elif not is_video(job):
            poster = media
    out["media_url"] = media
    out["poster_url"] = poster
    out["image_url"] = media if not is_video(job) else poster
    out["kind"] = "video" if is_video(job) else "image"
    for key in ("output_path", "log_path", "poster_path", "ref_path", "guide_path", "first_path", "last_path"):
        out.pop(key, None)
    return out


def doctor() -> dict:
    with doctor_lock:
        cached = doctor_cache["body"]
        if cached is not None and time.monotonic() - doctor_cache["at"] < DOCTOR_TTL_S:
            return cached
        body = read_doctor()
        doctor_cache["at"] = time.monotonic()
        doctor_cache["body"] = body
        return body


def read_doctor() -> dict:
    try:
        binary = tela_bin()
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        result = subprocess.run(
            [binary, "doctor", "--json"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "tela doctor timed out"}
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "tela doctor failed").strip()
        return {"ok": False, "error": detail[-800:]}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "error": "tela doctor did not return JSON"}


def build_command(job: dict) -> list[str]:
    command = [
        tela_bin(),
        "render",
        "--vram-budget",
        VRAM_BUDGET,
        "--checkpoint",
        job["checkpoint"],
        "--quant",
        "dit=w4a8",
        "--lora",
        "none",
        "--spark",
        "on",
        "--preview",
        "off",
        "--size",
        job["size"],
        "--seed",
        str(job["seed"]),
        "--prompt",
        job["prompt"],
        "-o",
        job["output_path"],
    ]
    if job["mode"] in {"still", "reference"}:
        command.extend(["--image-vae", "auto"])
    else:
        command.extend(
            [
                "--quant",
                "vae-video-dec=int8",
                "--frames",
                str(job["frames"]),
                "--audio",
                job["audio"],
            ]
        )
    if job.get("ref_path"):
        command.extend(["--ref", job["ref_path"]])
    if job.get("guide_path"):
        command.extend(["--ref", job["guide_path"]])
    if job.get("first_path"):
        command.extend(["--first-frame", job["first_path"]])
    if job.get("last_path"):
        command.extend(["--last-frame", job["last_path"]])
    return command


def write_poster(video: Path, poster: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    result = subprocess.run(
        [ffmpeg, "-y", "-i", str(video), "-frames:v", "1", str(poster)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    return result.returncode == 0 and poster.exists()


def run_job(job_id: str) -> None:
    with lock:
        job = jobs[job_id]
        job["status"] = "running"
        job["started_at"] = now()
        save_state()
        output = Path(job["output_path"])
        log_path = Path(job["log_path"])
        poster = Path(job["poster_path"]) if job.get("poster_path") else None
        command = build_command(job)

    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["TELA_VRAM_BUDGET"] = VRAM_BUDGET
    env["TELA_OVERWRITE"] = "1"
    env["NO_COLOR"] = "1"
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        log = ((result.stdout or "") + (result.stderr or "")).strip()
        log_path.write_text(log, encoding="utf-8")
        tail = log[-1500:]
        ok = result.returncode == 0 and output.exists()
        if ok and poster is not None:
            write_poster(output, poster)
        with lock:
            job = jobs[job_id]
            job["finished_at"] = now()
            job["returncode"] = result.returncode
            job["log_tail"] = tail
            if ok:
                job["status"] = "done"
                job["error"] = None
            else:
                job["status"] = "error"
                job["error"] = tail.splitlines()[-1] if tail else "tela render failed"
            save_state()
    except Exception as exc:
        with lock:
            job = jobs[job_id]
            job["status"] = "error"
            job["error"] = str(exc)
            job["finished_at"] = now()
            save_state()


def worker() -> None:
    global current
    while True:
        wake.wait()
        while True:
            with lock:
                if not pending:
                    current = None
                    wake.clear()
                    if pending:
                        continue
                    break
                job_id = pending.pop(0)
                current = job_id
            run_job(job_id)


async def save_upload(upload: UploadFile | None, dest: Path, suffixes: set[str], limit: int) -> str | None:
    if upload is None or not upload.filename:
        return None
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in suffixes:
        raise HTTPException(status_code=400, detail=f"{upload.filename} is not a supported file.")
    data = await upload.read(limit + 1)
    if not data:
        return None
    if len(data) > limit:
        raise HTTPException(status_code=400, detail=f"{upload.filename} is too large.")
    target = dest.with_suffix(suffix)
    target.write_bytes(data)
    return str(target)


def enqueue(job: dict) -> dict:
    with lock:
        active = 1 if current else 0
        if len(pending) + active >= MAX_QUEUED:
            raise HTTPException(status_code=429, detail="The queue is full.")
        jobs[job["id"]] = job
        pending.append(job["id"])
        save_state()
        payload = public_job(job)
    wake.set()
    return payload


@asynccontextmanager
async def lifespan(_app: FastAPI):
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    load_state()
    threading.Thread(target=worker, daemon=True).start()
    yield


app = FastAPI(title="Tela Studio", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict:
    with lock:
        queued = len(pending)
        active = current
    return {
        "doctor": doctor(),
        "worker": "rendering" if active else "idle",
        "queued": queued,
        "vram_budget": VRAM_BUDGET,
    }


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    with lock:
        ordered = sorted(jobs.values(), key=lambda item: item["created_at"], reverse=True)
        return [public_job(job) for job in ordered]


@app.post("/api/jobs")
async def create_job(
    prompt: str = Form(""),
    mode: str = Form("still"),
    size: str = Form("1024x1024"),
    seed: int = Form(-1),
    frames: int = Form(73),
    audio: str = Form("generate"),
    ref: UploadFile | None = File(None),
    guide: UploadFile | None = File(None),
    first_frame: UploadFile | None = File(None),
    last_frame: UploadFile | None = File(None),
) -> dict:
    prompt = " ".join(prompt.split())
    if mode not in {"still", "reference", "video", "swap"}:
        raise HTTPException(status_code=400, detail="Unknown mode.")
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt is empty.")
    if seed < -1 or seed > 2_147_483_647:
        raise HTTPException(status_code=400, detail="Seed is out of range.")
    video = mode in {"video", "swap"}
    if video:
        if size not in VIDEO_SIZES:
            raise HTTPException(status_code=400, detail="Size is not available for video.")
        if frames not in FRAMES:
            raise HTTPException(status_code=400, detail="Frame count is not available.")
        if audio not in {"generate", "none", "forced"}:
            raise HTTPException(status_code=400, detail="Audio mode is not available.")
    elif size not in STILL_SIZES:
        raise HTTPException(status_code=400, detail="Size is not available.")

    job_id = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=True, exist_ok=True)
    ref_path = await save_upload(ref, folder / "ref", IMAGE_SUFFIXES, MAX_IMAGE_BYTES)
    guide_path = await save_upload(guide, folder / "guide", VIDEO_SUFFIXES, MAX_VIDEO_BYTES)
    first_path = await save_upload(first_frame, folder / "first", IMAGE_SUFFIXES, MAX_IMAGE_BYTES)
    last_path = await save_upload(last_frame, folder / "last", IMAGE_SUFFIXES, MAX_IMAGE_BYTES)

    if mode == "reference" and not ref_path:
        raise HTTPException(status_code=400, detail="Add a reference image.")
    if mode == "swap" and not ref_path:
        raise HTTPException(status_code=400, detail="Add a character image.")
    if mode != "video":
        first_path = None
        last_path = None
    if mode != "swap":
        guide_path = None
    if mode not in {"reference", "swap"}:
        ref_path = None

    if mode == "swap" and guide_path:
        audio = "forced"
    elif not video:
        audio = "none"
        frames = 1

    checkpoint = {
        "still": IMAGE_CHECKPOINT,
        "reference": IMAGE_CHECKPOINT,
        "video": FL2VA_CHECKPOINT,
        "swap": REF2VA_CHECKPOINT,
    }[mode]
    ext = "mp4" if video else "png"
    job = {
        "id": job_id,
        "mode": mode,
        "status": "queued",
        "prompt": prompt,
        "size": size,
        "seed": seed,
        "frames": frames,
        "audio": audio,
        "checkpoint": checkpoint,
        "created_at": now(),
        "started_at": None,
        "finished_at": None,
        "output_path": str(folder / f"output.{ext}"),
        "poster_path": str(folder / "poster.jpg") if video else None,
        "log_path": str(folder / "tela.log"),
        "ref_path": ref_path,
        "guide_path": guide_path,
        "first_path": first_path,
        "last_path": last_path,
        "error": None,
        "returncode": None,
        "log_tail": "",
    }
    return enqueue(job)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    with lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        return public_job(job)


@app.get("/api/jobs/{job_id}/media")
def job_media(job_id: str) -> FileResponse:
    with lock:
        job = jobs.get(job_id)
        if not job or job.get("status") != "done":
            raise HTTPException(status_code=404, detail="Result is not ready.")
        path = safe_file(Path(job["output_path"]))
    media_type = "video/mp4" if path.suffix.lower() == ".mp4" else "image/png"
    return FileResponse(path, media_type=media_type)


@app.get("/api/jobs/{job_id}/image")
def job_image(job_id: str) -> FileResponse:
    return job_media(job_id)


@app.get("/api/jobs/{job_id}/poster")
def job_poster(job_id: str) -> FileResponse:
    with lock:
        job = jobs.get(job_id)
        if not job or job.get("status") != "done" or not job.get("poster_path"):
            raise HTTPException(status_code=404, detail="Poster is not ready.")
        path = safe_file(Path(job["poster_path"]))
    return FileResponse(path, media_type="image/jpeg")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8780)
