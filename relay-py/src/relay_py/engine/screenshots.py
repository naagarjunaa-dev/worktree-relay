from __future__ import annotations

import asyncio
import base64
import shutil
import subprocess
import uuid
from pathlib import Path

from relay_py.db.repository import RelayRepository, ScreenshotRecord
from relay_py.engine.worktree import compute_snapshot_sha

MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024  # 10 MiB


class ScreenshotError(ValueError):
    """Raised when screenshot validation, upload, or capture fails."""


def detect_image_mime(data: bytes) -> tuple[str, str]:
    """Validates image magic bytes and returns (mime_type, file_extension)."""
    if len(data) < 12:
        raise ScreenshotError("Screenshot payload is empty or truncated")
    if len(data) > MAX_SCREENSHOT_BYTES:
        raise ScreenshotError("Screenshot exceeds 10 MiB limit")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise ScreenshotError("Unsupported image format; expected PNG, JPEG, or WebP")


def decode_base64_image(raw_b64: str) -> bytes:
    """Decodes raw base64 or data-URI string into validated image bytes."""
    payload = raw_b64.strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    try:
        return base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise ScreenshotError(f"Invalid base64 image payload: {exc}") from exc


async def save_job_screenshot(
    *,
    repo: RelayRepository,
    job_id: str,
    screenshots_dir: Path,
    phase: str,
    label: str,
    image_bytes: bytes,
    viewport: str = "1280x800",
    source: str = "upload",
) -> ScreenshotRecord:
    if phase not in {"before", "after"}:
        raise ScreenshotError(f"Invalid screenshot phase: {phase!r} (must be before|after)")
    mime_type, ext = detect_image_mime(image_bytes)
    job = await repo.get_job(job_id)
    wt_path = Path(job.worktree_path)
    snapshot_sha = (
        await asyncio.to_thread(compute_snapshot_sha, wt_path)
        if wt_path.is_dir()
        else job.base_commit
    )

    scid = f"shot_{uuid.uuid4().hex[:12]}"
    target_dir = screenshots_dir / job_id
    target_dir.mkdir(parents=True, exist_ok=True)
    out_file = target_dir / f"{scid}.{ext}"
    out_file.write_bytes(image_bytes)

    record = await repo.record_screenshot(
        job_id=job_id,
        phase=phase,
        label=label.strip() or f"{phase.capitalize()} UI",
        snapshot_sha=snapshot_sha,
        viewport=viewport.strip() or "1280x800",
        source=source,
        mime_type=mime_type,
        file_path=str(out_file),
        screenshot_id=scid,
    )
    await repo.append_event(
        job_id=job_id,
        event_type="screenshot.captured",
        payload={
            "screenshot_id": record.screenshot_id,
            "phase": phase,
            "label": record.label,
            "snapshot_sha": snapshot_sha,
            "source": source,
        },
    )
    return record


def _find_headless_browser() -> str | None:
    for candidate in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _run_headless_capture(url: str, out_path: Path, width: int, height: int) -> None:
    browser = _find_headless_browser()
    if browser is None:
        raise ScreenshotError(
            "No headless Chromium/Chrome binary found on PATH; upload a screenshot image instead."
        )
    proc = subprocess.run(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            f"--window-size={width},{height}",
            f"--screenshot={out_path}",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0 or not out_path.is_file():
        detail = (proc.stderr or proc.stdout or "capture failed").strip()
        raise ScreenshotError(f"Headless capture failed: {detail[:240]}")


async def capture_url_screenshot(
    *,
    repo: RelayRepository,
    job_id: str,
    screenshots_dir: Path,
    url: str,
    phase: str,
    label: str = "",
    viewport: str = "1280x800",
) -> ScreenshotRecord:
    clean_url = url.strip()
    if not clean_url.startswith(("http://", "https://")):
        raise ScreenshotError("Capture URL must start with http:// or https://")
    try:
        w_str, h_str = viewport.lower().split("x", 1)
        width = max(320, min(2560, int(w_str)))
        height = max(320, min(2560, int(h_str)))
    except ValueError:
        width, height = 1280, 800
        viewport = "1280x800"

    temp_file = screenshots_dir / job_id / f"_cap_{uuid.uuid4().hex[:8]}.png"
    temp_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(_run_headless_capture, clean_url, temp_file, width, height)
        image_bytes = temp_file.read_bytes()
    finally:
        if temp_file.exists():
            temp_file.unlink()

    return await save_job_screenshot(
        repo=repo,
        job_id=job_id,
        screenshots_dir=screenshots_dir,
        phase=phase,
        label=label or f"{phase.capitalize()} ({clean_url})",
        image_bytes=image_bytes,
        viewport=viewport,
        source="chromium",
    )
