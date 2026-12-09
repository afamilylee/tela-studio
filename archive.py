"""Tela admin console: archive, studio control, LoRA sets, prompt library."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from loras import LORAS
from studio_settings import (
    load_lora_visibility,
    load_prompt_inbox,
    load_prompt_library,
    save_lora_visibility,
    save_prompt_inbox,
    save_prompt_library,
)

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
JOBS_DIR = DATA / "jobs"
STATE_PATH = DATA / "jobs.json"
ARCHIVE_PATH = DATA / "archive-path.txt"
STATIC = ROOT / "static" / "archive"
STUDIO_SCRIPT = ROOT / "server.py"
STUDIO_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
STUDIO_PORT = 8780
PORT = 8781
ID_RE = re.compile(r"^[0-9a-f]{12}$")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}

app = FastAPI(title="Tela Admin")


class ArchiveRequest(BaseModel):
    directory: str = ""
    ids: list[str] = Field(default_factory=list)


class LoraVisibilityRequest(BaseModel):
    active_set: str
    sets: dict


class PromptKeepRequest(BaseModel):
    job_id: str
    title: str = ""
    note: str = ""


class PromptDeleteRequest(BaseModel):
    job_id: str


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def studio_open() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", STUDIO_PORT), 0.4):
            return True
    except OSError:
        return False


def studio_pids() -> list[int]:
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -like '*server.py*' -and $_.CommandLine -notlike '*archive.py*' } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    pids = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def studio_env() -> dict:
    """Match the desktop launcher PATH so tela doctor finds ffmpeg, ffprobe, and tela."""
    env = os.environ.copy()
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                (
                    "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + "
                    "[Environment]::GetEnvironmentVariable('Path','User')"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode == 0:
            merged = (result.stdout or "").strip()
            if merged:
                env["PATH"] = merged
    except (OSError, subprocess.TimeoutExpired):
        pass
    return env


def stop_studio() -> dict:
    pids = studio_pids()
    stopped = []
    for pid in pids:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=30,
            check=False,
        )
        stopped.append(pid)
    return {"stopped": stopped, "studio_open": studio_open()}


def start_studio() -> dict:
    if studio_open():
        return {"started": False, "studio_open": True, "detail": "Studio is already running."}
    if not STUDIO_PYTHON.is_file():
        raise HTTPException(status_code=500, detail="The studio virtualenv is missing.")
    if not STUDIO_SCRIPT.is_file():
        raise HTTPException(status_code=500, detail="server.py is missing.")
    subprocess.Popen(
        [str(STUDIO_PYTHON), str(STUDIO_SCRIPT)],
        cwd=str(ROOT),
        env=studio_env(),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"started": True, "studio_open": studio_open()}


def read_jobs(state_path: Path) -> list[dict]:
    if not state_path.exists():
        return []
    try:
        saved = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="jobs.json could not be read.") from exc
    if not isinstance(saved, list):
        raise HTTPException(status_code=500, detail="jobs.json is not a list.")
    return saved


def write_jobs(state_path: Path, jobs: list[dict]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
    os.replace(temporary, state_path)


def remembered_directory() -> str:
    try:
        return ARCHIVE_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def remember_directory(directory: str) -> None:
    ARCHIVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ARCHIVE_PATH.write_text(directory, encoding="utf-8")


def clean_directory(raw: str) -> Path:
    text = raw.strip().strip('"').strip("'")
    if not text:
        raise HTTPException(status_code=400, detail="Enter the archive folder.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=400, detail="Use a full path, such as E:\\Tela archive.")
    try:
        resolved = path.resolve(strict=False)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"That folder cannot be used. {exc}") from exc
    if resolved.parent == resolved:
        raise HTTPException(status_code=400, detail="Choose a folder on the drive, not the drive itself.")
    root = ROOT.resolve()
    jobs = JOBS_DIR.resolve()
    if resolved == root or root in resolved.parents or resolved == jobs or jobs in resolved.parents or resolved in jobs.parents:
        raise HTTPException(status_code=400, detail="Choose a folder outside the Tela Studio project.")
    return resolved


def folder_size(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    total = 0
    for entry in folder.iterdir():
        if entry.is_file():
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def thumb_file(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    for name in ("poster.jpg", "output.png", "output.jpg", "output.webp"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    images = [entry for entry in folder.iterdir() if entry.is_file() and entry.suffix.lower() in IMAGE_SUFFIXES]
    images.sort(key=lambda entry: entry.name)
    return images[0] if images else None


def public_job(job: dict) -> dict:
    job_id = str(job.get("id", ""))
    folder = JOBS_DIR / job_id
    return {
        "id": job_id,
        "status": job.get("status") or "",
        "mode": job.get("mode") or "",
        "frames": job.get("frames"),
        "created_at": job.get("created_at") or "",
        "bytes": folder_size(folder),
        "thumb": thumb_file(folder) is not None,
        "present": folder.is_dir(),
    }


def backup_jobs(state_path: Path, dest: Path) -> str | None:
    if not state_path.is_file():
        return None
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    target = dest / f"jobs-{stamp}.json"
    if target.exists():
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")
        target = dest / f"jobs-{stamp}.json"
    shutil.copyfile(state_path, target)
    return target.name


def archive_selected(jobs_dir: Path, state_path: Path, dest: Path, ids: list[str]) -> dict:
    chosen = []
    seen = set()
    for job_id in ids:
        if job_id in seen:
            continue
        seen.add(job_id)
        if not ID_RE.fullmatch(job_id):
            raise HTTPException(status_code=400, detail="A selected job id is not valid.")
        chosen.append(job_id)
    if not chosen:
        raise HTTPException(status_code=400, detail="Select at least one job.")

    jobs = read_jobs(state_path)
    by_id = {str(job.get("id")): job for job in jobs}
    moved: list[str] = []
    dropped: list[str] = []
    errors: list[dict] = []
    try:
        dest.mkdir(parents=True, exist_ok=True)
        backup = backup_jobs(state_path, dest)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"The archive folder could not be prepared. {exc}") from exc

    for job_id in chosen:
        job = by_id.get(job_id)
        if job is None:
            errors.append({"id": job_id, "error": "That job is not in jobs.json."})
            continue
        folder = jobs_dir / job_id
        if not folder.is_dir():
            dropped.append(job_id)
            continue
        target = dest / job_id
        if target.exists():
            errors.append({"id": job_id, "error": "A folder with this name is already in the archive."})
            continue
        try:
            (folder / "job.json").write_text(json.dumps(job, indent=2), encoding="utf-8")
            shutil.move(str(folder), str(target))
        except OSError as exc:
            if target.is_dir() and not folder.exists():
                moved.append(job_id)
            else:
                errors.append({"id": job_id, "error": str(exc)})
            continue
        moved.append(job_id)

    finished = set(moved) | set(dropped)
    if finished:
        try:
            write_jobs(state_path, [job for job in jobs if str(job.get("id")) not in finished])
        except OSError as exc:
            errors.append({"id": "", "error": f"Folders were moved, but jobs.json could not be updated. {exc}"})
    return {"moved": moved, "dropped": dropped, "errors": errors, "backup": backup}


def catalog_for_admin() -> list[dict]:
    items = []
    for spec in LORAS:
        path = Path.home() / ".tela" / "models" / "loras" / spec["file"]
        items.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "modes": list(spec["modes"]),
                "installed": path.is_file() and path.stat().st_size >= 1_000_000,
            }
        )
    return items


@app.get("/api/status")
def status() -> dict:
    return {
        "studio_open": studio_open(),
        "directory": remembered_directory(),
        "studio_pids": studio_pids(),
    }


@app.post("/api/studio/stop")
def studio_stop() -> dict:
    return stop_studio()


@app.post("/api/studio/start")
def studio_start() -> dict:
    return start_studio()


@app.get("/api/loras")
def loras_catalog() -> dict:
    return {"catalog": catalog_for_admin(), "visibility": load_lora_visibility()}


@app.put("/api/loras/visibility")
def loras_visibility(body: LoraVisibilityRequest) -> dict:
    try:
        saved = save_lora_visibility(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return saved


@app.get("/api/prompts/inbox")
def prompt_inbox() -> dict:
    return {"inbox": load_prompt_inbox(), "library": load_prompt_library()}


@app.post("/api/prompts/keep")
def prompt_keep(body: PromptKeepRequest) -> dict:
    if not ID_RE.fullmatch(body.job_id):
        raise HTTPException(status_code=400, detail="Job id is not valid.")
    inbox = load_prompt_inbox()
    entry = next((item for item in inbox if item.get("job_id") == body.job_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="That job is not in the inbox.")
    library = load_prompt_library()
    if any(item.get("job_id") == body.job_id for item in library):
        raise HTTPException(status_code=400, detail="That job is already in the library.")
    kept = {
        **entry,
        "id": uuid.uuid4().hex[:12],
        "title": body.title.strip() or f"{entry.get('mode', 'job')} · {body.job_id[:6]}",
        "note": body.note.strip(),
        "kept_at": now(),
    }
    library.insert(0, kept)
    inbox = [item for item in inbox if item.get("job_id") != body.job_id]
    save_prompt_library(library)
    save_prompt_inbox(inbox)
    return kept


@app.post("/api/prompts/delete")
def prompt_delete(body: PromptDeleteRequest) -> dict:
    if not ID_RE.fullmatch(body.job_id):
        raise HTTPException(status_code=400, detail="Job id is not valid.")
    inbox = [item for item in load_prompt_inbox() if item.get("job_id") != body.job_id]
    library = [item for item in load_prompt_library() if item.get("job_id") != body.job_id]
    save_prompt_inbox(inbox)
    save_prompt_library(library)
    return {"deleted": body.job_id}


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    return [public_job(job) for job in reversed(read_jobs(STATE_PATH))]


@app.get("/api/jobs/{job_id}/thumb")
def job_thumb(job_id: str) -> FileResponse:
    if not ID_RE.fullmatch(job_id):
        raise HTTPException(status_code=404, detail="Thumbnail is missing.")
    image = thumb_file(JOBS_DIR / job_id)
    if image is None:
        raise HTTPException(status_code=404, detail="Thumbnail is missing.")
    return FileResponse(image)


@app.post("/api/archive")
def archive(body: ArchiveRequest) -> dict:
    if studio_open():
        raise HTTPException(
            status_code=409,
            detail="Close Tela Studio first. While it is open it will put these jobs back.",
        )
    dest = clean_directory(body.directory)
    result = archive_selected(JOBS_DIR, STATE_PATH, dest, body.ids)
    remember_directory(str(dest))
    if studio_open():
        result["warning"] = (
            "Tela Studio opened during the move. Quit it, then start it again "
            "so it does not restore the archived jobs."
        )
    else:
        result["warning"] = None
    return result


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/archive.css")
def css() -> FileResponse:
    return FileResponse(STATIC / "archive.css", headers={"Cache-Control": "no-cache"})


@app.get("/archive.js")
def script() -> FileResponse:
    return FileResponse(STATIC / "archive.js", headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    import uvicorn

    print(f"Tela Admin (this computer only): http://127.0.0.1:{PORT}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT)