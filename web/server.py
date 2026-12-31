"""FastAPI web server for ClipDock — Interactive Social Media Downloader."""

from __future__ import annotations

import asyncio
import shutil
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from engine import MediaEngine
from models import (
    BASE_DIR,
    BatchDownloadRequest,
    DOWNLOADS_DIR,
    DownloadRequest,
    InspectRequest,
    ProbeFileRequest,
    THUMBS_DIR,
)
from utils import STUDIO_SAMPLES, detect_platform, ensure_studio_sample, validate_url

engine = MediaEngine(max_concurrent=3)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    engine.attach_loop(asyncio.get_running_loop())
    yield


app = FastAPI(title="ClipDock Media Studio", version="3.2.7", lifespan=lifespan)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend bundle not found.")
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 28">'
        '<rect x="2" y="4" width="24" height="20" rx="5" fill="#1A1917"/>'
        '<circle cx="9.5" cy="14" r="3.4" fill="none" stroke="#F5F3EE" stroke-width="1.8"/>'
        '<circle cx="18.5" cy="14" r="3.4" fill="none" stroke="#F5F3EE" stroke-width="1.8"/>'
        '<circle cx="9.5" cy="14" r="1.4" fill="#EC4A1F"/>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


def _find_local_apk() -> Path:
    candidates = [
        BASE_DIR.parent / "android" / "ClipDock_v3.2.7.apk",
        BASE_DIR.parent / "clipdock-android" / "ClipDock_v3.2.7.apk",
        BASE_DIR.parent / "android" / "ClipDock-v3.2.7.apk",
        BASE_DIR.parent / "clipdock-android" / "ClipDock-v3.2.7.apk",
    ]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


@app.get("/api/health")
async def health() -> dict[str, Any]:
    apk_path = _find_local_apk()
    return {
        "status": "ok",
        "app_version": "3.2.7",
        "version_code": 13,
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "aria2c_available": shutil.which("aria2c") is not None,
        "warm_worker_ready": True,
        "telethon_available": engine.telegram.is_telethon_available(),
        "telethon_error": getattr(engine.telegram, "telethon_error", None),
        "apk_available": apk_path.exists(),
        "active_jobs": sum(1 for j in engine.list_jobs() if j.status.value in ("queued", "inspecting", "downloading", "processing")),
        "library_count": len(engine.list_library()),
        "storage_bytes": engine.storage_usage_bytes(),
    }


@app.get("/api/diagnostics")
async def diagnostics_summary() -> dict[str, Any]:
    from telegram_client import telegram_crypto_backend

    return {
        "app_version": "3.2.7",
        "version_code": 13,
        "yt_dlp_version": yt_dlp.version.__version__,
        "warm_worker_ready": True,
        "ejs_daemon": True,
        "telegram_crypto": telegram_crypto_backend(),
        "telethon_available": engine.telegram.is_telethon_available(),
        "total_events": 0,
        "failure_count": 0,
        "platform_stats": {},
        "detected_issues": [],
        "events": [],
    }


@app.get("/api/diagnostics/report")
async def diagnostics_report() -> Response:
    from telegram_client import telegram_crypto_backend

    txt = (
        "=== CLIPDOCK DIAGNOSTICS REPORT ===\n"
        f"App: v3.2.7 (Web Studio) | yt-dlp {yt_dlp.version.__version__} | TG Crypto: {telegram_crypto_backend()}\n"
        "Detailed per-transfer mobile timings are captured automatically in the Android APK.\n"
        "=== END REPORT ===\n"
    )
    return Response(content=txt, media_type="text/plain; charset=utf-8")


@app.post("/api/diagnostics/export")
async def diagnostics_export() -> dict[str, Any]:
    rep = (await diagnostics_report()).body.decode("utf-8")
    return {"filename": "ClipDock_Diagnostics.txt", "exported_to_downloads": False, "report": rep}


@app.post("/api/diagnostics/clear")
async def diagnostics_clear() -> dict[str, Any]:
    return {"cleared": True}


@app.get("/api/download-apk")
async def download_apk() -> FileResponse:
    apk_path = _find_local_apk()
    if not apk_path.exists():
        raise HTTPException(status_code=404, detail="Android APK not built yet.")
    return FileResponse(
        path=str(apk_path),
        filename="ClipDock_v3.2.7.apk",
        media_type="application/vnd.android.package-archive",
    )


@app.post("/api/prewarm")
async def prewarm_media(payload: InspectRequest) -> dict[str, Any]:
    try:
        return await engine.prewarm_url(payload.url)
    except ValueError:
        return {"warmed": False}


@app.post("/api/probe-file")
async def probe_file(payload: ProbeFileRequest) -> dict[str, Any]:
    try:
        return await engine.probe_direct_file(
            payload.url,
            referer=payload.referer,
            user_agent=payload.user_agent,
            cookie=payload.cookie,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"File probe failed: {str(exc)[:180]}")


@app.get("/api/telegram/status")
async def telegram_status() -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, engine.telegram.get_status)


@app.post("/api/telegram/send-code")
async def telegram_send_code(payload: dict[str, Any]) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(
            None,
            engine.telegram.send_code,
            int(payload.get("api_id") or 0),
            str(payload.get("api_hash") or ""),
            str(payload.get("phone") or ""),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:220])


@app.post("/api/telegram/verify-code")
async def telegram_verify_code(payload: dict[str, Any]) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, engine.telegram.verify_code, str(payload.get("code") or ""))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:220])


@app.post("/api/telegram/verify-2fa")
async def telegram_verify_2fa(payload: dict[str, Any]) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, engine.telegram.verify_2fa, str(payload.get("password") or ""))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:220])


@app.post("/api/telegram/qr-start")
async def telegram_qr_start(payload: dict[str, Any]) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(
            None, engine.telegram.qr_login_start,
            int(payload.get("api_id") or 0), str(payload.get("api_hash") or ""))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:220])


@app.post("/api/telegram/qr-wait")
async def telegram_qr_wait() -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, engine.telegram.qr_login_wait)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:220])


@app.post("/api/telegram/logout")
async def telegram_logout() -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, engine.telegram.logout)


@app.get("/api/app-update/config")
async def app_update_config() -> dict[str, Any]:
    return {"current_version": "3.2.7", "version_code": 13, "github_repo": "Faisalshah199/ClipDock", "can_install_apks": False}


@app.get("/api/app-update/check")
async def app_update_check() -> dict[str, Any]:
    return {
        "status": "up_to_date",
        "current_version": "3.2.7",
        "latest_version": "3.2.7",
        "github_repo": "Faisalshah199/ClipDock",
        "update_available": False,
        "message": "In-app APK updates run directly inside the Android app.",
    }


@app.get("/api/app-update/progress")
async def app_update_progress() -> dict[str, Any]:
    return {"active": False, "downloaded_bytes": 0, "total_bytes": 0, "percent": 0.0, "stage": "Idle"}


@app.post("/api/app-update/cancel")
async def app_update_cancel() -> dict[str, Any]:
    return {"cancelled": True}


@app.get("/api/samples")
async def list_samples() -> list[dict[str, Any]]:
    items = []
    for sample_url, meta in STUDIO_SAMPLES.items():
        # Ensure thumbnail exists asynchronously on demand or return path
        _, thumb = await asyncio.get_running_loop().run_in_executor(None, ensure_studio_sample, sample_url)
        items.append(
            {
                "url": sample_url,
                "id": meta["id"],
                "title": meta["title"],
                "uploader": meta["uploader"],
                "duration": meta["duration"],
                "thumbnail": f"/api/thumbs/{thumb.name}",
            }
        )
    return items


@app.post("/api/inspect")
async def inspect_media(payload: InspectRequest) -> dict[str, Any]:
    try:
        meta = await engine.inspect_url(payload.url)
        return meta.model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unexpected inspection error: {str(exc)[:180]}")


@app.post("/api/download")
async def enqueue_download(payload: DownloadRequest) -> dict[str, Any]:
    try:
        job = await engine.enqueue(payload)
        return job.model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/download/batch")
async def enqueue_batch(payload: BatchDownloadRequest) -> dict[str, Any]:
    jobs = []
    errors = []
    for raw_url in payload.urls:
        cleaned = raw_url.strip()
        if not cleaned:
            continue
        try:
            platform, _ = detect_platform(cleaned)
            req = DownloadRequest(
                url=cleaned,
                mode=payload.mode,
                quality=payload.quality,
                container=payload.container,
                audio_bitrate=payload.audio_bitrate,
                embed_metadata=payload.embed_metadata,
                embed_thumbnail=payload.embed_thumbnail,
                platform_hint=platform,
            )
            job = await engine.enqueue(req)
            jobs.append(job.model_dump())
        except ValueError as exc:
            errors.append({"url": cleaned, "error": str(exc)})
    return {"jobs": jobs, "errors": errors}


@app.get("/api/jobs")
async def get_jobs() -> list[dict[str, Any]]:
    return [j.model_dump() for j in engine.list_jobs()]


@app.post("/api/jobs/{job_id}/pause")
async def pause_job(job_id: str) -> dict[str, Any]:
    ok = engine.pause_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job cannot be paused.")
    return {"paused": True, "job_id": job_id}


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: str) -> dict[str, Any]:
    ok = engine.resume_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job cannot be resumed.")
    return {"resumed": True, "job_id": job_id}


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    ok = engine.cancel_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found or already finished.")
    return {"cancelled": True, "job_id": job_id}


@app.post("/api/jobs/{job_id}/retry")
async def retry_job(job_id: str) -> dict[str, Any]:
    job = await engine.retry_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Original job request not found.")
    return job.model_dump()


@app.delete("/api/jobs/{job_id}")
async def remove_job(job_id: str) -> dict[str, Any]:
    ok = engine.remove_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found.")
    return {"removed": True, "job_id": job_id}


@app.get("/api/events")
async def sse_events() -> StreamingResponse:
    return StreamingResponse(
        engine.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/library")
@app.get("/api/vault")
async def get_library() -> dict[str, Any]:
    return {
        "items": [item.model_dump() for item in engine.list_library()],
        "storage_bytes": engine.storage_usage_bytes(),
    }


@app.get("/api/library/{item_id}/stream")
async def stream_library_item(item_id: str) -> FileResponse:
    item = engine.get_library_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Media item not found.")
    file_path = (DOWNLOADS_DIR / item.filename).resolve()
    if DOWNLOADS_DIR.resolve() not in file_path.parents or not file_path.exists():
        raise HTTPException(status_code=404, detail="Media file missing on disk.")
    return FileResponse(path=str(file_path))


@app.get("/api/library/{item_id}/download")
async def download_library_item(item_id: str) -> FileResponse:
    item = engine.get_library_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Media item not found.")
    file_path = (DOWNLOADS_DIR / item.filename).resolve()
    if DOWNLOADS_DIR.resolve() not in file_path.parents or not file_path.exists():
        raise HTTPException(status_code=404, detail="Media file missing on disk.")
    return FileResponse(path=str(file_path), filename=item.filename)


@app.delete("/api/library/{item_id}")
async def delete_library_item(item_id: str) -> dict[str, Any]:
    ok = engine.delete_library_item(item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Media item not found.")
    return {"deleted": True, "id": item_id}


@app.get("/api/thumbs/{thumb_name}")
async def serve_thumb(thumb_name: str) -> FileResponse:
    safe_name = Path(thumb_name).name
    thumb_path = (THUMBS_DIR / safe_name).resolve()
    if THUMBS_DIR.resolve() not in thumb_path.parents or not thumb_path.exists():
        raise HTTPException(status_code=404, detail="Thumbnail not found.")
    return FileResponse(path=str(thumb_path), media_type="image/jpeg")


@app.get("/api/proxy-thumbnail")
async def proxy_thumbnail(url: str = Query(..., min_length=8), filename: str = Query(default="thumbnail.jpg")) -> Response:
    """Safely fetch and serve a remote thumbnail for direct browser saving."""
    if url.startswith("/api/thumbs/"):
        safe_name = Path(url).name
        thumb_path = (THUMBS_DIR / safe_name).resolve()
        if THUMBS_DIR.resolve() in thumb_path.parents and thumb_path.exists():
            return FileResponse(path=str(thumb_path), filename=Path(filename).name)
        raise HTTPException(status_code=404, detail="Thumbnail not found.")

    try:
        validated = validate_url(url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def _fetch() -> tuple[bytes, str]:
        req = urllib.request.Request(validated, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            content_type = resp.headers.get("Content-Type", "image/jpeg")
            if not content_type.startswith("image/"):
                raise ValueError("URL did not return an image.")
            return resp.read(8 * 1024 * 1024), content_type

    try:
        data, ctype = await asyncio.get_running_loop().run_in_executor(None, _fetch)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not fetch thumbnail: {str(exc)[:140]}")

    safe_dl = Path(filename).name or "thumbnail.jpg"
    return Response(
        content=data,
        media_type=ctype,
        headers={"Content-Disposition": f'attachment; filename="{safe_dl}"'},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=False)
