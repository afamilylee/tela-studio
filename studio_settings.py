"""Shared settings files for the studio and admin console."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from loras import LORAS

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LORA_VISIBILITY_PATH = DATA / "lora-visibility.json"
PROMPT_INBOX_PATH = DATA / "prompt-inbox.json"
PROMPT_LIBRARY_PATH = DATA / "prompt-library.json"


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, body: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(body, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def all_lora_ids() -> list[str]:
    return [spec["id"] for spec in LORAS]


def default_lora_visibility() -> dict:
    ids = all_lora_ids()
    safe = [item for item in ids if item not in {"unlocked-v3", "irrumatio", "fingering", "missionary", "hmpussy-v2", "hmbreasts-v2"}]
    return {
        "active_set": "all",
        "sets": {
            "all": {"label": "All", "enabled": ids},
            "home": {"label": "Home", "enabled": list(ids)},
            "kids": {"label": "Kids", "enabled": safe},
        },
    }


def load_lora_visibility() -> dict:
    raw = _read_json(LORA_VISIBILITY_PATH, None)
    if not isinstance(raw, dict) or "sets" not in raw:
        body = default_lora_visibility()
        _write_json(LORA_VISIBILITY_PATH, body)
        return body
    sets = raw.get("sets") or {}
    for spec in LORAS:
        for key, entry in sets.items():
            if key == "kids" or not isinstance(entry, dict):
                continue
            enabled = entry.setdefault("enabled", [])
            if spec["id"] not in enabled:
                enabled.append(spec["id"])
    active = raw.get("active_set") or "all"
    if active not in sets:
        active = "all"
        raw["active_set"] = active
    return raw


def save_lora_visibility(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("visibility must be an object")
    sets = body.get("sets")
    if not isinstance(sets, dict) or not sets:
        raise ValueError("sets is required")
    active = str(body.get("active_set") or "all")
    if active not in sets:
        raise ValueError("active_set must match a set key")
    for key, entry in sets.items():
        if not isinstance(entry, dict):
            raise ValueError(f"set {key} is invalid")
        entry["label"] = str(entry.get("label") or key)
        enabled = entry.get("enabled")
        if not isinstance(enabled, list):
            raise ValueError(f"set {key} needs an enabled list")
        entry["enabled"] = [item for item in enabled if isinstance(item, str)]
    cleaned = {"active_set": active, "sets": sets}
    _write_json(LORA_VISIBILITY_PATH, cleaned)
    return cleaned


def enabled_lora_ids() -> set[str]:
    visibility = load_lora_visibility()
    active = visibility.get("active_set") or "all"
    entry = (visibility.get("sets") or {}).get(active) or {}
    enabled = entry.get("enabled") or all_lora_ids()
    return set(enabled)


def load_prompt_inbox() -> list[dict]:
    raw = _read_json(PROMPT_INBOX_PATH, [])
    return raw if isinstance(raw, list) else []


def load_prompt_library() -> list[dict]:
    raw = _read_json(PROMPT_LIBRARY_PATH, [])
    return raw if isinstance(raw, list) else []


def save_prompt_inbox(items: list[dict]) -> None:
    _write_json(PROMPT_INBOX_PATH, items)


def save_prompt_library(items: list[dict]) -> None:
    _write_json(PROMPT_LIBRARY_PATH, items)


def job_prompt_snapshot(job: dict) -> dict:
    loras = job.get("loras") or []
    if not loras and job.get("lora_file"):
        loras = [
            {
                "file": job["lora_file"],
                "strength": job.get("lora_strength") or 1,
            }
        ]
    lora_meta = []
    for item in loras:
        spec = next((row for row in LORAS if row["file"] == item.get("file")), None)
        lora_meta.append(
            {
                "id": spec["id"] if spec else item.get("file", ""),
                "file": item.get("file", ""),
                "strength": item.get("strength", 1),
            }
        )
    return {
        "job_id": job.get("id", ""),
        "finished_at": job.get("finished_at") or "",
        "mode": job.get("mode") or "",
        "prompt": job.get("prompt") or "",
        "size": job.get("size") or "",
        "frames": job.get("frames"),
        "seed": job.get("seed"),
        "loras": lora_meta,
    }


def add_prompt_inbox_candidate(job: dict) -> None:
    if job.get("status") != "done":
        return
    snapshot = job_prompt_snapshot(job)
    job_id = snapshot["job_id"]
    if not job_id:
        return
    inbox = load_prompt_inbox()
    library = load_prompt_library()
    if any(item.get("job_id") == job_id for item in inbox):
        return
    if any(item.get("job_id") == job_id for item in library):
        return
    inbox.insert(0, snapshot)
    save_prompt_inbox(inbox)


def lora_ids_compatible(loras: list[dict], allowed: set[str]) -> bool:
    if not loras:
        return True
    for item in loras:
        lora_id = item.get("id") or ""
        if lora_id and lora_id not in allowed:
            return False
    return True


def search_prompt_library(query: str = "", mode: str = "") -> list[dict]:
    allowed = enabled_lora_ids()
    text = query.strip().lower()
    results = []
    for item in load_prompt_library():
        if mode and item.get("mode") != mode:
            continue
        if not lora_ids_compatible(item.get("loras") or [], allowed):
            continue
        haystack = " ".join(
            [
                item.get("title") or "",
                item.get("note") or "",
                item.get("prompt") or "",
                item.get("mode") or "",
                item.get("job_id") or "",
            ]
        ).lower()
        if text and text not in haystack:
            continue
        results.append(item)
    return results