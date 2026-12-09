"""Local studio in front of tela. One render process at a time."""

from __future__ import annotations

import asyncio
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
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from loras import LORAS
from studio_settings import (
    add_prompt_inbox_candidate,
    enabled_lora_ids,
    load_lora_visibility,
    search_prompt_library,
)

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
JOBS_DIR = DATA / "jobs"
STATE_PATH = DATA / "jobs.json"
STATIC = ROOT / "static"

STILL_SIZES = ("1024x1024", "768x768", "832x1216", "1216x832")
VIDEO_SIZES = ("384x672", "416x736", "640x384", "736x416", "768x768")
SWAP_FRAME_PIXELS = 640 * 384
FRAMES = (73, 124, 243, 362)
LORA_DIR = Path.home() / ".tela" / "models" / "loras"
IMAGE_CHECKPOINT = "minimax-h3-image-int4.safetensors"
FL2VA_CHECKPOINT = "minimax-h3-fl2va-int4.safetensors"
REF2VA_CHECKPOINT = "minimax-h3-ref2va-int4.safetensors"
SWAP_LORA_FILE = "pika_h3_flex_ref2va_v1_bf16.safetensors"
SWAP_LORA_KNOTS = "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0"
MAX_QUEUED = 8
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_CHARACTER_IMAGES = 15
MAX_LORAS = 3
MAX_VIDEO_BYTES = 200 * 1024 * 1024
VRAM_BUDGET = os.environ.get("TELA_VRAM_BUDGET", "6gb")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv"}

jobs: dict[str, dict] = {}
lock = threading.Lock()
pending: list[str] = []
current: str | None = None
active_render: subprocess.Popen | None = None
wake = threading.Event()
doctor_lock = threading.Lock()
doctor_cache: dict = {"at": 0.0, "body": None}
DOCTOR_TTL_S = 20


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def snap32(value: float) -> int:
    return max(32, int(round(value / 32.0)) * 32)


def video_dimensions(path: Path) -> tuple[int, int]:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    try:
        stream = json.loads(probe.stdout or "{}").get("streams", [{}])[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
    except (json.JSONDecodeError, ValueError, IndexError):
        return 0, 0
    rotation = 0
    tags = stream.get("tags") or {}
    if str(tags.get("rotate") or "").lstrip("-").isdigit():
        rotation = int(tags["rotate"])
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            rotation = int(side["rotation"])
    if abs(rotation) % 180 == 90:
        width, height = height, width
    return width, height


def frame_like_guide(path: Path) -> str:
    width, height = video_dimensions(path)
    if width < 32 or height < 32:
        return "384x672"
    aspect = width / height
    fitted_height = (SWAP_FRAME_PIXELS / aspect) ** 0.5
    fitted_width = fitted_height * aspect
    return f"{snap32(fitted_width)}x{snap32(fitted_height)}"


def video_rate(path: Path) -> float:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=avg_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    try:
        rate = json.loads(probe.stdout or "{}").get("streams", [{}])[0].get("avg_frame_rate") or "0/1"
        num, den = str(rate).split("/")
        value = float(num) / float(den)
    except (json.JSONDecodeError, ValueError, ZeroDivisionError, IndexError):
        return 30.0
    if value < 1 or value > 120:
        return 30.0
    return value


def video_has_audio(path: Path) -> bool:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return bool((probe.stdout or "").strip())


def cover_guide_faces(source: Path, dest: Path) -> None:
    """Hide the guide face so the character image is the only face the swap can use."""
    import cv2
    import numpy as np

    model = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    if not model.is_file():
        raise RuntimeError("face detector model is missing")
    width, height = video_dimensions(source)
    if width < 32 or height < 32:
        raise RuntimeError("the guide has no readable picture")
    fps = video_rate(source)
    frame_bytes = width * height * 3
    detector = cv2.FaceDetectorYN.create(str(model), "", (width, height), 0.5, 0.3, 20)
    detector.setInputSize((width, height))

    def paint_rects(faces) -> list[tuple[int, int, int, int]]:
        if faces is None:
            return []
        rects = []
        for face in faces:
            x, y, w, h = (int(face[0]), int(face[1]), int(face[2]), int(face[3]))
            box_w = min(width, max(w, int(w * 2.1)))
            box_h = min(int(height * 0.62), max(h, int(h * 2.3)))
            x0 = int(min(max(0, x + w / 2 - box_w / 2), width - box_w))
            y0 = int(min(max(0, y - int(h * 0.85)), height - box_h))
            rects.append((x0, y0, x0 + box_w, y0 + box_h))
        return rects

    def frames():
        decode = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-i", str(source), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert decode.stdout is not None
        try:
            while True:
                raw = decode.stdout.read(frame_bytes)
                if len(raw) < frame_bytes:
                    break
                yield np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3))
        finally:
            decode.stdout.close()
            code = decode.wait(timeout=60)
        if code != 0:
            raise RuntimeError("could not read the guide")

    boxes: list[list[tuple[int, int, int, int]]] = []
    for frame in frames():
        count, faces = detector.detect(frame)
        boxes.append(paint_rects(faces if count else None))
    if not boxes:
        raise RuntimeError("the guide has no frames")
    known = [index for index, rects in enumerate(boxes) if rects]
    if known:
        for index, rects in enumerate(boxes):
            if not rects:
                nearest = min(known, key=lambda item: abs(item - index))
                boxes[index] = boxes[nearest]
    else:
        fallback = (int(width * 0.08), int(height * 0.02), int(width * 0.92), int(height * 0.72))
        boxes = [[fallback] for _ in boxes]

    encode_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{width}x{height}",
        "-r",
        f"{fps:.5f}",
        "-i",
        "pipe:0",
    ]
    if video_has_audio(source):
        encode_cmd.extend(["-i", str(source), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac"])
    else:
        encode_cmd.extend(["-map", "0:v:0"])
    encode_cmd.extend(["-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-shortest", str(dest)])
    encode = subprocess.Popen(encode_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert encode.stdin is not None
    assert encode.stderr is not None
    errors: list[bytes] = []

    def drain() -> None:
        errors.append(encode.stderr.read())

    drain_thread = threading.Thread(target=drain, daemon=True)
    drain_thread.start()
    try:
        for frame, rects in zip(frames(), boxes):
            covered = frame.copy()
            for x0, y0, x1, y1 in rects:
                covered[y0:y1, x0:x1] = (168, 168, 168)
            encode.stdin.write(covered.tobytes())
        encode.stdin.close()
        code = encode.wait(timeout=180)
        drain_thread.join(timeout=30)
    except Exception:
        encode.kill()
        raise
    if code != 0 or not dest.is_file():
        err = b"".join(errors).decode("utf-8", "replace").strip()
        raise RuntimeError(err or "could not write the covered guide")


def clean_prompt(prompt: str) -> str:
    text = prompt.replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(lines).strip()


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
    for key in ("output_path", "log_path", "poster_path", "ref_path", "guide_path", "first_path", "last_path", "character_paths"):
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
    ]
    if not (job["mode"] == "swap" and job.get("size") == "guide"):
        command.extend(["--size", job["size"]])
    command.extend([
        "--seed",
        str(job["seed"]),
        "--prompt",
        job["prompt"],
        "-o",
        job["output_path"],
    ])
    if job["mode"] in {"still", "reference", "compose"}:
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
        ref = job["ref_path"]
        if job["mode"] == "swap":
            ref = f"{ref}:0.92mp"
        command.extend(["--ref", ref])
    for path in job.get("character_paths") or []:
        command.extend(["--ref", path])
    if job.get("guide_path"):
        command.extend(["--ref", job["guide_path"]])
    if job.get("first_path"):
        command.extend(["--first-frame", job["first_path"]])
    if job.get("last_path"):
        command.extend(["--last-frame", job["last_path"]])
    loras = job.get("loras")
    if not loras and job.get("lora_file"):
        loras = [
            {
                "file": job["lora_file"],
                "strength": job.get("lora_strength") or 1,
                "steps": job.get("lora_steps"),
            }
        ]
    steps = next((item.get("steps") for item in (loras or []) if item.get("steps")), None)
    if job["mode"] == "swap" and not steps:
        command.extend(["--lora", f"{SWAP_LORA_FILE}:1:branch"])
    for item in loras or []:
        command.extend(["--lora", f"{item['file']}:{item['strength']:g}:branch"])
    if steps:
        command.extend(["--sampler", "euler", "--steps", str(steps)])
    elif job["mode"] == "swap":
        command.extend(["--sampler", "lcm", "--cfg", "1", "--knots", SWAP_LORA_KNOTS])
    return command


def installed_loras() -> list[dict]:
    allowed = enabled_lora_ids()
    available = []
    for spec in LORAS:
        if spec["id"] not in allowed:
            continue
        path = LORA_DIR / spec["file"]
        if not path.is_file() or path.stat().st_size < 1_000_000:
            continue
        available.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "modes": list(spec["modes"]),
                "strength": spec["strength"],
                "hint": spec["hint"],
                "steps": spec.get("steps"),
            }
        )
    return available


def resolve_lora(mode: str, lora_id: str, strength: float) -> tuple[str | None, float | None, int | None]:
    if not lora_id or lora_id == "none":
        return None, None, None
    spec = next((item for item in LORAS if item["id"] == lora_id), None)
    if spec is None:
        raise HTTPException(status_code=400, detail="Unknown LoRA.")
    if lora_id not in enabled_lora_ids():
        raise HTTPException(status_code=400, detail="That LoRA is hidden for the active set.")
    if mode not in spec["modes"]:
        raise HTTPException(status_code=400, detail="That LoRA is not for this mode.")
    path = LORA_DIR / spec["file"]
    if not path.is_file():
        raise HTTPException(status_code=400, detail="That LoRA is not installed.")
    value = spec["strength"] if strength <= 0 else strength
    if value > 2:
        raise HTTPException(status_code=400, detail="LoRA strength is out of range.")
    return spec["file"], value, spec.get("steps")


def resolve_loras(mode: str, ids: list[str], strengths: list[float]) -> list[dict]:
    chosen = []
    seen = set()
    for index, lora_id in enumerate(ids):
        lora_id = (lora_id or "").strip()
        if not lora_id or lora_id == "none":
            continue
        if lora_id in seen:
            raise HTTPException(status_code=400, detail="Choose each LoRA once.")
        seen.add(lora_id)
        strength = strengths[index] if index < len(strengths) else 0
        file_name, value, steps = resolve_lora(mode, lora_id, strength)
        if file_name:
            chosen.append({"file": file_name, "strength": value, "steps": steps})
    if len(chosen) > MAX_LORAS:
        raise HTTPException(status_code=400, detail="Use at most 3 LoRAs.")
    return chosen


def kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
        capture_output=True,
        timeout=30,
        check=False,
    )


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
        if job.get("status") == "cancelled":
            return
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
    global active_render
    proc = None
    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        with lock:
            active_render = proc
        stdout, stderr = proc.communicate()
        log = ((stdout or "") + (stderr or "")).strip()
        log_path.write_text(log, encoding="utf-8")
        tail = log[-1500:]
        ok = proc.returncode == 0 and output.exists()
        if ok and poster is not None:
            write_poster(output, poster)
        with lock:
            job = jobs[job_id]
            if job.get("status") == "cancelled":
                job["finished_at"] = job.get("finished_at") or now()
                save_state()
            else:
                job["finished_at"] = now()
                job["returncode"] = proc.returncode
                job["log_tail"] = tail
                if ok:
                    job["status"] = "done"
                    job["error"] = None
                    add_prompt_inbox_candidate(dict(job))
                else:
                    job["status"] = "error"
                    lines = [line.strip() for line in tail.splitlines() if line.strip()]
                    oom = next((line for line in reversed(lines) if "out of memory" in line.lower()), None)
                    job["error"] = oom or (lines[-1] if lines else "tela render failed")
                save_state()
    except Exception as exc:
        with lock:
            job = jobs[job_id]
            if job.get("status") == "cancelled":
                job["finished_at"] = job.get("finished_at") or now()
                save_state()
                return
            job["status"] = "error"
            job["error"] = str(exc)
            job["finished_at"] = now()
            save_state()
    finally:
        with lock:
            if proc is not None and active_render is proc:
                active_render = None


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
                status = jobs.get(job_id, {}).get("status")
            if status == "cancelled":
                with lock:
                    if current == job_id:
                        current = None
                continue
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
    lora: Annotated[list[str], Form()] = [],
    lora_strength: Annotated[list[float], Form()] = [],
    ref: UploadFile | None = File(None),
    guide: UploadFile | None = File(None),
    first_frame: UploadFile | None = File(None),
    last_frame: UploadFile | None = File(None),
    characters: Annotated[list[UploadFile], File()] = [],
) -> dict:
    prompt = clean_prompt(prompt)
    if mode not in {"still", "reference", "compose", "video", "swap"}:
        raise HTTPException(status_code=400, detail="Unknown mode.")
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt is empty.")
    if seed < -1 or seed > 2_147_483_647:
        raise HTTPException(status_code=400, detail="Seed is out of range.")
    video = mode in {"video", "swap"}
    if video:
        allowed = VIDEO_SIZES if mode != "swap" else VIDEO_SIZES + ("guide",)
        if size not in allowed:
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
    character_paths = []
    if mode == "compose":
        supplied = [item for item in characters if item is not None and item.filename]
        if len(supplied) > MAX_CHARACTER_IMAGES:
            raise HTTPException(status_code=400, detail="Use at most 15 character images.")
        for index, upload in enumerate(supplied, start=1):
            path = await save_upload(upload, folder / f"character-{index:02d}", IMAGE_SUFFIXES, MAX_IMAGE_BYTES)
            if path:
                character_paths.append(path)

    if mode == "reference" and not ref_path:
        raise HTTPException(status_code=400, detail="Add a reference image.")
    if mode == "compose" and not ref_path:
        raise HTTPException(status_code=400, detail="Add a reference image.")
    if mode == "compose" and not character_paths:
        raise HTTPException(status_code=400, detail="Add a character image.")
    if mode == "swap" and not ref_path:
        raise HTTPException(status_code=400, detail="Add a character image.")
    if mode == "swap" and size == "guide" and not guide_path:
        raise HTTPException(status_code=400, detail="Add a motion guide, or pick a frame size.")
    if mode == "swap" and size == "guide":
        size = frame_like_guide(Path(guide_path))
    if mode != "video":
        first_path = None
        last_path = None
    if mode != "swap":
        guide_path = None
    if mode not in {"reference", "compose", "swap"}:
        ref_path = None
    if mode != "compose":
        character_paths = []

    if mode == "swap" and guide_path:
        covered = str(Path(guide_path).with_name("guide_covered.mp4"))
        try:
            await asyncio.to_thread(cover_guide_faces, Path(guide_path), Path(covered))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not prepare the motion guide ({exc}).") from exc
        guide_path = covered
        note = (
            "The original face and hair in <Video 1> are hidden under a flat gray patch. "
            "That patch is not part of the target video and must not appear. "
            "The face and hair come only from <Picture 1>."
        )
        if note not in prompt:
            prompt = f"{prompt}\n{note}"
        audio = "forced"
    elif not video:
        audio = "none"
        frames = 1

    loras = resolve_loras(mode, lora, lora_strength)
    if mode == "swap" and not (LORA_DIR / SWAP_LORA_FILE).is_file():
        raise HTTPException(status_code=400, detail="Pika Flex is not installed, so Swap cannot run.")

    checkpoint = {
        "still": IMAGE_CHECKPOINT,
        "reference": IMAGE_CHECKPOINT,
        "compose": IMAGE_CHECKPOINT,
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
        "loras": loras,
        "checkpoint": checkpoint,
        "created_at": now(),
        "started_at": None,
        "finished_at": None,
        "output_path": str(folder / f"output.{ext}"),
        "poster_path": str(folder / "poster.jpg") if video else None,
        "log_path": str(folder / "tela.log"),
        "ref_path": ref_path,
        "character_paths": character_paths,
        "guide_path": guide_path,
        "first_path": first_path,
        "last_path": last_path,
        "error": None,
        "returncode": None,
        "log_tail": "",
    }
    return enqueue(job)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    proc = None
    with lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.get("status") not in {"queued", "running"}:
            raise HTTPException(status_code=400, detail="Only queued or running jobs can be cancelled.")
        job["status"] = "cancelled"
        job["error"] = "Cancelled."
        job["finished_at"] = now()
        if job_id in pending:
            pending.remove(job_id)
        if current == job_id:
            proc = active_render
        payload = public_job(job)
        save_state()
    if proc is not None:
        kill_process_tree(proc)
    return payload


@app.get("/api/prompt-library")
def prompt_library(
    q: str = Query("", max_length=200),
    mode: str = Query("", max_length=32),
) -> dict:
    visibility = load_lora_visibility()
    active_set = visibility.get("active_set") or "all"
    label = ((visibility.get("sets") or {}).get(active_set) or {}).get("label") or active_set
    return {
        "active_set": active_set,
        "lora_set": {"id": active_set, "label": label},
        "prompts": search_prompt_library(q, mode),
    }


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


HOME_NETWORKS = ROOT / "home-networks.txt"
SHARE = {"enabled": False, "url": None, "network": None}
PORT = 8780


def home_network_names() -> set[str]:
    if not HOME_NETWORKS.exists():
        return set()
    names = set()
    for line in HOME_NETWORKS.read_text(encoding="utf-8").splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            names.add(name)
    return names


def connected_network_names() -> set[str]:
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-NetConnectionProfile).Name",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def lan_ipv4() -> str | None:
    import socket

    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        address = probe.getsockname()[0]
        probe.close()
    except OSError:
        return None
    if address.startswith("127."):
        return None
    return address


def listen_host() -> str:
    override = os.environ.get("TELA_HOST", "").strip()
    if override:
        shared = override not in {"127.0.0.1", "localhost"}
        SHARE["enabled"] = shared
        SHARE["network"] = "TELA_HOST" if shared else None
        if shared:
            address = lan_ipv4()
            SHARE["url"] = f"http://{address}:{PORT}" if address else None
        return override

    home = home_network_names()
    connected = connected_network_names()
    matched = sorted(home & connected)
    if not matched:
        SHARE["enabled"] = False
        SHARE["url"] = None
        SHARE["network"] = None
        return "127.0.0.1"

    address = lan_ipv4()
    SHARE["enabled"] = True
    SHARE["network"] = matched[0]
    SHARE["url"] = f"http://{address}:{PORT}" if address else None
    return "0.0.0.0"


def watch_home() -> None:
    """Stop sharing if the laptop leaves the home network while the studio is open."""
    if os.environ.get("TELA_HOST", "").strip():
        return
    away_checks = 0
    told_to_restart = False
    while True:
        time.sleep(20)
        on_home = bool(home_network_names() & connected_network_names())
        if SHARE["enabled"] and not on_home:
            away_checks += 1
            if away_checks < 2:
                continue
            with lock:
                proc = active_render
            if proc is not None and proc.poll() is None:
                proc.terminate()
            print(
                "Left the home network. Closing so other devices can no longer reach the studio.",
                flush=True,
            )
            os._exit(0)
        away_checks = 0
        if not SHARE["enabled"] and on_home and not told_to_restart:
            print("Home network is connected. Quit and open Tela Studio again to share it.", flush=True)
            told_to_restart = True
        if not on_home:
            told_to_restart = False


@app.get("/api/health")
def health() -> dict:
    with lock:
        queued = len(pending)
        active = current
    visibility = load_lora_visibility()
    active_set = visibility.get("active_set") or "all"
    label = ((visibility.get("sets") or {}).get(active_set) or {}).get("label") or active_set
    return {
        "doctor": doctor(),
        "worker": "rendering" if active else "idle",
        "queued": queued,
        "vram_budget": VRAM_BUDGET,
        "share": SHARE,
        "loras": installed_loras(),
        "lora_set": {"id": active_set, "label": label},
    }


if __name__ == "__main__":
    import uvicorn

    host = listen_host()
    if SHARE["enabled"] and SHARE["url"]:
        print(f"Home network {SHARE['network']}: other devices can use {SHARE['url']}", flush=True)
    else:
        print("Not on a listed home network. This laptop only: http://127.0.0.1:8780", flush=True)
    threading.Thread(target=watch_home, name="home-network", daemon=True).start()
    uvicorn.run(app, host=host, port=PORT)
