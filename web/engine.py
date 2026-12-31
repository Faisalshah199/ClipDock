"""Core media inspection, download worker pool, ffmpeg processing, and SSE event hub."""

from __future__ import annotations

import asyncio
import copy
import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

import yt_dlp

from models import (
    BASE_DIR,
    ChapterInfo,
    DOWNLOADS_DIR,
    DownloadRequest,
    FormatOption,
    HISTORY_FILE,
    JobState,
    JobStatus,
    LibraryItem,
    MediaMetadata,
    MediaMode,
    SubtitleInfo,
    THUMBS_DIR,
)
from telegram_client import TelegramSessionManager, is_telegram_url
from utils import (
    DIRECT_FILE_EXTS,
    STUDIO_SAMPLES,
    detect_platform,
    ensure_studio_sample,
    format_speed,
    looks_like_direct_file_url,
    render_filename_template,
    sanitize_filename,
    validate_url,
)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
INFO_CACHE_TTL_SEC = 480.0
CD_FILENAME_STAR = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)")
CD_FILENAME_PLAIN = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?')
ARIA2_PCT_RE = re.compile(r"\((\d+(?:\.\d+)?)%\)")
ARIA2_SPEED_RE = re.compile(r"DL:([0-9.]+)\s*(KiB|MiB|GiB|KB|MB|GB|B)")
ARIA2_SIZE_RE = re.compile(r"([0-9.]+)(KiB|MiB|GiB|B)/([0-9.]+)(KiB|MiB|GiB|B)")

TIKTOK_FALLBACK_ARGS = [
    {"tiktok": {"api_hostname": ["api22-normal-c-alisg.tiktokv.com"], "app_info": ["trill/35.1.3/350103/1180"]}},
    {"tiktok": {"api_hostname": ["api22-normal-c-useast2a.tiktokv.com"]}},
    {"tiktok": {"api_hostname": ["api19-normal-c-useast1a.tiktokv.com"]}},
]

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class CancelledError(Exception):
    """Raised inside progress hook when user cancels a job."""


class PausedError(Exception):
    """Raised when user pauses a resumable direct file job."""


def _detect_js_runtimes() -> dict[str, dict[str, str]]:
    """Configure available JS runtimes (Node, Bun, Deno) so yt-dlp-ejs solves YouTube challenges."""
    runtimes: dict[str, dict[str, str]] = {}
    for name in ("node", "bun", "deno"):
        path = shutil.which(name)
        if path:
            runtimes[name] = {"path": path}
    return runtimes


try:
    from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP as _EJSBaseJCP
    _EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE = True
except Exception:
    pass


def _base_ydl_opts(extra_extractor_args: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    ex_args: dict[str, Any] = {"youtube": {"player_client": ["visionos"], "skip": ["hls", "translated_subs"]}}
    if extra_extractor_args:
        ex_args.update(extra_extractor_args)
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "check_formats": False,
        "updatetime": False,
        "buffersize": 16384,
        "socket_timeout": 18,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_args": ex_args,
    }
    yt_clients = (ex_args.get("youtube") or {}).get("player_client") or []
    if not (len(yt_clients) == 1 and yt_clients[0] == "visionos"):
        js_runtimes = _detect_js_runtimes()
        if js_runtimes:
            opts["js_runtimes"] = js_runtimes
    return opts


def _run_ffmpeg(cmd: list[str]) -> None:
    """Execute ffmpeg and raise a concise error with stderr details on failure."""
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        err_lines = [line.strip() for line in (res.stderr or "").splitlines() if line.strip()]
        tail = err_lines[-1] if err_lines else f"exit code {res.returncode}"
        raise RuntimeError(f"ffmpeg processing failed: {tail[:200]}")


class MediaEngine:
    """Manages media inspection, direct file manager, Telegram MTProto, SSE hub, and local vault."""

    def __init__(self, max_concurrent: int = 3) -> None:
        self.max_concurrent = max_concurrent
        self._executor = ThreadPoolExecutor(max_workers=max(6, max_concurrent + 3))
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._jobs: dict[str, JobState] = {}
        self._job_requests: dict[str, DownloadRequest] = {}
        self._cancel_flags: dict[str, bool] = {}
        self._pause_flags: dict[str, bool] = {}
        self._active_procs: dict[str, subprocess.Popen] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._library: list[LibraryItem] = []
        self._info_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._in_flight_lock = threading.Lock()
        self._in_flight: dict[str, threading.Event] = {}
        self._tg_lock = threading.Lock()
        self.telegram = TelegramSessionManager(BASE_DIR / ".telegram_session")
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._load_library()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # ------------------------------------------------------------------
    # SSE Pub/Sub
    # ------------------------------------------------------------------
    async def subscribe(self) -> AsyncGenerator[str, None]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        try:
            snapshot = {
                "type": "snapshot",
                "jobs": [j.model_dump() for j in self.list_jobs()],
                "library": [item.model_dump() for item in self.list_library()],
                "storage_bytes": self.storage_usage_bytes(),
            }
            yield f"data: {json.dumps(snapshot)}\n\n"

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self._subscribers.discard(queue)

    def _broadcast(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue] = []
        for q in self._subscribers:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def _broadcast_threadsafe(self, event: dict[str, Any]) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._broadcast, event)

    def _emit_job(self, job: JobState) -> None:
        self._broadcast_threadsafe({"type": "job_update", "job": job.model_dump()})

    def _emit_library(self) -> None:
        self._broadcast_threadsafe(
            {
                "type": "library_update",
                "library": [item.model_dump() for item in self.list_library()],
                "storage_bytes": self.storage_usage_bytes(),
            }
        )

    # ------------------------------------------------------------------
    # Persistent Library Index
    # ------------------------------------------------------------------
    def _load_library(self) -> None:
        if not HISTORY_FILE.exists():
            self._library = []
            return
        try:
            raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            valid: list[LibraryItem] = []
            for entry in raw:
                item = LibraryItem(**entry)
                if (DOWNLOADS_DIR / item.filename).exists():
                    valid.append(item)
            self._library = sorted(valid, key=lambda x: x.created_at, reverse=True)
        except Exception:
            self._library = []

    def _save_library(self) -> None:
        try:
            HISTORY_FILE.write_text(
                json.dumps([item.model_dump() for item in self._library], indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def list_library(self) -> list[LibraryItem]:
        existing = [item for item in self._library if (DOWNLOADS_DIR / item.filename).exists()]
        if len(existing) != len(self._library):
            self._library = existing
            self._save_library()
        return self._library

    def get_library_item(self, item_id: str) -> Optional[LibraryItem]:
        for item in self._library:
            if item.id == item_id:
                if (DOWNLOADS_DIR / item.filename).exists():
                    return item
        return None

    def delete_library_item(self, item_id: str) -> bool:
        target = self.get_library_item(item_id)
        if not target:
            return False
        file_path = DOWNLOADS_DIR / target.filename
        try:
            if file_path.exists():
                file_path.unlink()
        except Exception:
            pass
        if target.thumbnail_url and target.thumbnail_url.startswith("/api/thumbs/"):
            thumb_name = target.thumbnail_url.split("/")[-1]
            thumb_file = THUMBS_DIR / thumb_name
            if thumb_file.exists() and not thumb_name.startswith("sample_"):
                try:
                    thumb_file.unlink()
                except Exception:
                    pass
        self._library = [i for i in self._library if i.id != item_id]
        self._save_library()
        self._emit_library()
        return True

    def storage_usage_bytes(self) -> int:
        total = 0
        for item in self._library:
            p = DOWNLOADS_DIR / item.filename
            if p.exists():
                total += p.stat().st_size
        return total

    # ------------------------------------------------------------------
    # Pre-warm, Direct File Probe & Media Inspection
    # ------------------------------------------------------------------
    async def prewarm_url(self, raw_url: str) -> dict[str, Any]:
        url = validate_url(raw_url)
        if url in STUDIO_SAMPLES or looks_like_direct_file_url(url):
            return {"warmed": True, "direct_file": True}
        loop = asyncio.get_running_loop()
        loop.run_in_executor(self._executor, self._prewarm_sync, url)
        return {"warmed": True, "queued": True}

    def _prewarm_sync(self, url: str) -> None:
        try:
            if is_telegram_url(url):
                with self._tg_lock:
                    self.telegram.inspect_link(url)
                return
            self._extract_info_cached(url)
        except Exception:
            pass

    async def probe_direct_file(
        self,
        raw_url: str,
        referer: Optional[str] = None,
        user_agent: Optional[str] = None,
        cookie: Optional[str] = None,
    ) -> dict[str, Any]:
        url = validate_url(raw_url)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._probe_direct_file_sync, url, referer, user_agent, cookie
        )

    @staticmethod
    def _normalize_direct_file_url(url_str: str) -> str:
        """Convert common cloud share page links into direct download endpoints."""
        m = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]{10,})", url_str)
        if m:
            return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
        m2 = re.search(r"drive\.google\.com/(?:open|uc)\?[^#]*\bid=([a-zA-Z0-9_-]{10,})", url_str)
        if m2 and "drive.usercontent.google.com" not in url_str:
            return f"https://drive.usercontent.google.com/download?id={m2.group(1)}&export=download&confirm=t"
        if "dropbox.com/" in url_str.lower():
            if "dl=0" in url_str:
                return url_str.replace("dl=0", "dl=1")
            if "dl=1" not in url_str:
                sep = "&" if "?" in url_str else "?"
                return f"{url_str}{sep}dl=1"
        return url_str

    @staticmethod
    def _is_signed_or_single_use_url(url_str: str) -> bool:
        low = url_str.lower()
        return any(
            k in low
            for k in (
                "x-amz-signature", "signature=", "sig=", "token=", "expires=",
                "auth=", "hdnea=", "st=", "se=", "sp=", "drive.usercontent.google.com",
            )
        )

    def _probe_direct_file_sync(
        self,
        url: str,
        referer: Optional[str] = None,
        user_agent: Optional[str] = None,
        cookie: Optional[str] = None,
    ) -> dict[str, Any]:
        if url.lower().startswith("tg://"):
            raise ValueError("Telegram links use the built-in Telegram downloader.")
        url = self._normalize_direct_file_url(url)
        headers = {"User-Agent": user_agent or BROWSER_HEADERS["User-Agent"]}
        if referer and referer.lower() != "null":
            headers["Referer"] = referer
        if cookie and cookie.lower() != "null":
            headers["Cookie"] = cookie

        current_url = url
        resp = None
        last_exc: Optional[Exception] = None
        for method in ("HEAD", "GET"):
            req_headers = dict(headers)
            if method == "GET":
                req_headers["Range"] = "bytes=0-0"
            try:
                req = urllib.request.Request(current_url, headers=req_headers, method=method)
                resp = urllib.request.urlopen(req, timeout=14)
                current_url = resp.geturl()
                validate_url(current_url)
                break
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if method == "HEAD" and exc.code in (400, 401, 403, 405, 410, 501):
                    continue
                if method == "GET":
                    if exc.code in (401, 403):
                        raise ValueError(f"Server rejected access (HTTP {exc.code}) — link may need a Referer/Cookie header or fresh download link.")
                    if exc.code == 410:
                        raise ValueError("Download link expired (HTTP 410 Gone) — copy a fresh download link from the source site.")
                    raise ValueError(f"File server returned HTTP {exc.code}.")
            except Exception as exc:
                last_exc = exc
                if method == "GET":
                    raise ValueError(f"Could not probe file URL: {str(exc)[:180]}")

        if resp is None:
            raise ValueError(f"Could not probe file URL: {str(last_exc)[:180]}")
        try:
            ctype = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip().lower()
            cdisp = resp.headers.get("Content-Disposition") or ""
            aranges = (resp.headers.get("Accept-Ranges") or "").lower()
            crange = resp.headers.get("Content-Range") or ""
            total: Optional[int] = None
            clen = resp.headers.get("Content-Length")
            if clen and clen.isdigit():
                total = int(clen)
            if "/" in crange:
                tail = crange.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    total = int(tail)
            resumable = ("bytes" in aranges) or bool(crange) or (getattr(resp, "status", 200) == 206)
            filename = self._extract_filename(cdisp, current_url, ctype)
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
            is_html = ("text/html" in ctype) or ("application/xhtml" in ctype)
            is_direct = (not is_html) or ("attachment" in cdisp.lower()) or (ext in DIRECT_FILE_EXTS)
            return {
                "url": current_url,
                "filename": filename,
                "ext": ext,
                "content_type": ctype,
                "filesize": total,
                "resumable": resumable,
                "is_direct_file": is_direct,
                "status_code": getattr(resp, "status", 200),
            }
        finally:
            try:
                resp.close()
            except Exception:
                pass

    @staticmethod
    def _extract_filename(content_disp: str, url_str: str, content_type: str) -> str:
        m_star = CD_FILENAME_STAR.search(content_disp)
        if m_star:
            raw = urllib.parse.unquote(m_star.group(1).strip().strip('"'))
            if raw:
                return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(raw).name)[:120]
        m_plain = CD_FILENAME_PLAIN.search(content_disp)
        if m_plain:
            raw = m_plain.group(1).strip()
            if raw:
                return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(raw).name)[:120]
        seg = urllib.parse.unquote(Path(urllib.parse.urlparse(url_str).path).name)
        if seg and "." in seg:
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", seg)[:120]
        guessed = mimetypes.guess_extension(content_type) or ".bin"
        ext = "jpg" if guessed == ".jpe" else guessed.lstrip(".")
        host = (urllib.parse.urlparse(url_str).hostname or "download").removeprefix("www.").split(".")[0]
        return f"{sanitize_filename(host)}_file.{ext}"

    def _extract_info_cached(self, url: str) -> dict[str, Any]:
        now = time.time()
        wait_ev: Optional[threading.Event] = None
        with self._in_flight_lock:
            hit = self._info_cache.get(url)
            if hit and (now - hit[0]) <= INFO_CACHE_TTL_SEC:
                return hit[1]
            wait_ev = self._in_flight.get(url)
            if wait_ev is None:
                self._in_flight[url] = threading.Event()

        if wait_ev is not None:
            wait_ev.wait(timeout=25.0)
            with self._in_flight_lock:
                hit = self._info_cache.get(url)
                if hit and (time.time() - hit[0]) <= INFO_CACHE_TTL_SEC:
                    return hit[1]
                if url not in self._in_flight:
                    self._in_flight[url] = threading.Event()

        try:
            attempts: list[Optional[dict[str, Any]]] = [None]
            if "tiktok.com" in url.lower():
                attempts.extend(TIKTOK_FALLBACK_ARGS)
            last_exc: Optional[Exception] = None
            info = None
            for ex_args in attempts:
                ydl_opts = {**_base_ydl_opts(ex_args), "skip_download": True, "extract_flat": False}
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        info = ydl.extract_info(url, download=False)
                    if info:
                        break
                except Exception as exc:
                    last_exc = exc
                    low = str(exc).lower()
                    if any(k in low for k in ("drm", "private", "sign in", "login")):
                        break
            if not info:
                if last_exc:
                    raise last_exc
                raise ValueError("No media information returned for this URL.")
            if info.get("_type") == "playlist" and info.get("entries"):
                entries = [e for e in info["entries"] if e]
                if entries:
                    info = entries[0]
            with self._in_flight_lock:
                self._info_cache[url] = (time.time(), info)
                if len(self._info_cache) > 36:
                    oldest_key = min(self._info_cache, key=lambda k: self._info_cache[k][0])
                    self._info_cache.pop(oldest_key, None)
            return info
        finally:
            with self._in_flight_lock:
                ev = self._in_flight.pop(url, None)
                if ev is not None:
                    ev.set()

    async def inspect_url(self, raw_url: str) -> MediaMetadata:
        url = validate_url(raw_url)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._inspect_sync, url)

    def _inspect_sync(self, url: str) -> MediaMetadata:
        if url in STUDIO_SAMPLES:
            return self._inspect_sample(url)

        platform, platform_label = detect_platform(url)

        if platform == "file" or looks_like_direct_file_url(url):
            probe = self._probe_direct_file_sync(url)
            fname = probe["filename"]
            ext = probe["ext"]
            fsize = probe.get("filesize")
            return MediaMetadata(
                url=probe["url"],
                id=uuid.uuid4().hex[:10],
                title=fname,
                uploader=urllib.parse.urlparse(probe["url"]).hostname or "Direct Server",
                platform="file",
                platform_label="Direct File",
                duration=0.0,
                is_direct_file=True,
                filename=fname,
                ext=ext,
                filesize=fsize,
                resumable=bool(probe.get("resumable")),
                quality_presets=[{
                    "quality": "best",
                    "label": f"Original File ({ext.upper()})",
                    "height": None,
                    "fps": None,
                    "vcodec": "file",
                    "filesize": fsize,
                }],
            )

        if is_telegram_url(url) or platform == "telegram":
            with self._tg_lock:
                tg = self.telegram.inspect_link(url)
            return MediaMetadata(
                url=tg["url"],
                id=tg["id"],
                title=tg["title"],
                uploader=tg["uploader"],
                platform="telegram",
                platform_label=tg["platform_label"],
                duration=float(tg.get("duration") or 0.0),
                thumbnail=tg.get("thumbnail"),
                description=f"Telegram {tg.get('media_kind', 'file')} · {tg.get('filename', '')}",
                is_audio_only=bool(tg.get("is_audio_only")),
                is_direct_file=bool(tg.get("is_direct_file")),
                filename=tg.get("filename"),
                ext=tg.get("ext"),
                filesize=tg.get("filesize"),
                quality_presets=[{
                    "quality": "best",
                    "label": f"Original ({str(tg.get('ext') or 'FILE').upper()})",
                    "height": tg.get("height"),
                    "fps": None,
                    "vcodec": tg.get("media_kind", "file"),
                    "filesize": tg.get("filesize"),
                }],
            )

        try:
            info = self._extract_info_cached(url)
        except yt_dlp.utils.DownloadError as exc:
            msg = ANSI_RE.sub("", str(exc))
            lower = msg.lower()
            if "drm" in lower:
                raise ValueError("This media is DRM-protected. ClipDock only downloads publicly accessible, non-DRM media.")
            if any(k in lower for k in ("sign in", "logged-in", "login required", "private", "members-only", "cookies")):
                raise ValueError("This link requires account sign-in or is private. Only publicly accessible links are supported.")
            if "unsupported url" in lower or "no video formats" in lower:
                raise ValueError("No downloadable public media was found at this URL.")
            cleaned_msg = msg.replace("ERROR:", "").strip()
            raise ValueError(f"Could not inspect link: {cleaned_msg[:220]}")
        except Exception as exc:
            raise ValueError(f"Inspection failed: {ANSI_RE.sub('', str(exc))[:200]}")

        if info.get("has_drm"):
            raise ValueError("This media is DRM-protected and cannot be downloaded.")

        raw_formats = info.get("formats") or []
        formats: list[FormatOption] = []
        best_by_height: dict[int, dict[str, Any]] = {}
        best_audio_size = 0

        for f in raw_formats:
            vcodec = f.get("vcodec") or "none"
            acodec = f.get("acodec") or "none"
            ext = str(f.get("ext", "mp4")).lower()
            # Skip storyboards / mhtml image grids
            if ext in ("mhtml", "jpg", "jpeg", "png", "webp") or str(f.get("format_note") or "").lower() == "storyboard":
                continue

            has_video = vcodec != "none" or (f.get("height") is not None and acodec == "none")
            has_audio = acodec != "none" or (not has_video and ext in ("mp3", "m4a", "opus", "ogg", "wav", "flac", "aac", "webm"))
            height = f.get("height")
            width = f.get("width")
            fps = f.get("fps")
            filesize = f.get("filesize") or f.get("filesize_approx")
            tbr = f.get("tbr") or f.get("abr")
            if not filesize and tbr and info.get("duration"):
                filesize = int((float(tbr) * 1000 / 8) * float(info["duration"]))

            if not has_video and has_audio and filesize:
                best_audio_size = max(best_audio_size, int(filesize))

            if has_video or has_audio:
                res_label = f"{height}p" if height else ("Audio" if has_audio else (f.get("resolution") or "Stream"))
                formats.append(
                    FormatOption(
                        format_id=str(f.get("format_id", "")),
                        ext=ext,
                        resolution=res_label,
                        height=height,
                        width=width,
                        fps=fps,
                        vcodec=None if vcodec == "none" else vcodec.split(".")[0],
                        acodec=None if acodec == "none" else acodec.split(".")[0],
                        filesize=filesize,
                        tbr=tbr,
                        note=f.get("format_note"),
                        has_video=has_video,
                        has_audio=has_audio,
                    )
                )

            if has_video and height:
                bucket = self._snap_height(int(height))
                prev = best_by_height.get(bucket)
                score = (int(fps or 30), float(tbr or 0), int(filesize or 0))
                if not prev or score > prev["score"]:
                    est_total = (int(filesize) if filesize else 0) + (0 if has_audio else best_audio_size)
                    best_by_height[bucket] = {
                        "quality": str(bucket),
                        "label": self._height_label(bucket),
                        "height": int(height),
                        "fps": int(round(fps)) if fps else None,
                        "vcodec": vcodec.split(".")[0] if vcodec != "none" else "auto",
                        "filesize": est_total or None,
                        "score": score,
                    }

        has_any_video = any(f.has_video for f in formats) or bool(best_by_height)
        is_audio_only = (not has_any_video) and (
            any(f.has_audio for f in formats) or platform in ("soundcloud", "bandcamp")
        )

        presets = [
            {k: v for k, v in item.items() if k != "score"}
            for _, item in sorted(best_by_height.items(), key=lambda kv: kv[0], reverse=True)
        ]
        if not presets:
            presets = [
                {
                    "quality": "best",
                    "label": "Best Audio" if is_audio_only else "Best Available",
                    "height": None,
                    "fps": None,
                    "vcodec": "audio" if is_audio_only else "auto",
                    "filesize": best_audio_size or info.get("filesize") or info.get("filesize_approx"),
                }
            ]

        chapters: list[ChapterInfo] = []
        for ch in info.get("chapters") or []:
            if ch.get("start_time") is not None and ch.get("end_time") is not None:
                chapters.append(
                    ChapterInfo(
                        title=str(ch.get("title") or "Chapter"),
                        start_time=float(ch["start_time"]),
                        end_time=float(ch["end_time"]),
                    )
                )

        subtitles: list[SubtitleInfo] = []
        seen_langs: set[str] = set()
        for lang, tracks in (info.get("subtitles") or {}).items():
            if lang not in seen_langs and tracks:
                seen_langs.add(lang)
                name = tracks[0].get("name") or lang.upper()
                subtitles.append(SubtitleInfo(lang=lang, name=str(name), auto=False))
        for lang, tracks in (info.get("automatic_captions") or {}).items():
            if lang not in seen_langs and lang in ("en", "es", "fr", "de", "ja", "ko", "ar", "ur", "hi", "pt", "zh-Hans") and tracks:
                seen_langs.add(lang)
                name = tracks[0].get("name") or lang.upper()
                subtitles.append(SubtitleInfo(lang=lang, name=f"{name} (Auto)", auto=True))

        extractor_label = info.get("extractor_key") or platform_label
        if platform == "generic" and extractor_label and extractor_label.lower() != "generic":
            platform_label = str(extractor_label)

        return MediaMetadata(
            url=url,
            id=str(info.get("id") or uuid.uuid4().hex[:10]),
            title=str(info.get("title") or "Untitled Media"),
            uploader=str(info.get("uploader") or info.get("channel") or "Unknown Creator"),
            platform=platform,
            platform_label=platform_label,
            duration=float(info.get("duration") or 0.0),
            thumbnail=info.get("thumbnail"),
            upload_date=info.get("upload_date"),
            view_count=info.get("view_count"),
            like_count=info.get("like_count"),
            description=(info.get("description") or "")[:400] or None,
            is_live=bool(info.get("is_live")),
            is_audio_only=is_audio_only,
            is_sample=False,
            formats=formats[:40],
            quality_presets=presets,
            chapters=chapters,
            subtitles=subtitles[:20],
        )

    def _inspect_sample(self, sample_url: str) -> MediaMetadata:
        meta = STUDIO_SAMPLES[sample_url]
        video_path, thumb_path = ensure_studio_sample(sample_url)
        base_size = video_path.stat().st_size
        presets = [
            {"quality": "1080", "label": "1080p HD", "height": 1080, "fps": 24, "vcodec": "h264", "filesize": int(base_size * 1.45)},
            {"quality": "720", "label": "720p HD", "height": 720, "fps": 24, "vcodec": "h264", "filesize": base_size},
            {"quality": "480", "label": "480p SD", "height": 480, "fps": 24, "vcodec": "h264", "filesize": int(base_size * 0.52)},
            {"quality": "360", "label": "360p Compact", "height": 360, "fps": 24, "vcodec": "h264", "filesize": int(base_size * 0.30)},
        ]
        return MediaMetadata(
            url=sample_url,
            id=meta["id"],
            title=meta["title"],
            uploader=meta["uploader"],
            platform="sample",
            platform_label="Studio Sample",
            duration=float(meta["duration"]),
            thumbnail=f"/api/thumbs/{thumb_path.name}",
            upload_date=meta["upload_date"],
            view_count=meta["view_count"],
            like_count=meta["like_count"],
            description=meta["description"],
            is_live=False,
            is_audio_only=False,
            is_sample=True,
            formats=[],
            quality_presets=presets,
            chapters=[ChapterInfo(**c) for c in meta["chapters"]],
            subtitles=[],
        )

    @staticmethod
    def _snap_height(h: int) -> int:
        for standard in (2160, 1440, 1080, 720, 480, 360, 240):
            if h >= standard - 40:
                return standard
        return h

    @staticmethod
    def _height_label(h: int) -> str:
        labels = {
            2160: "4K Ultra HD",
            1440: "1440p QHD",
            1080: "1080p Full HD",
            720: "720p HD",
            480: "480p SD",
            360: "360p Compact",
            240: "240p Lite",
        }
        return labels.get(h, f"{h}p")

    # ------------------------------------------------------------------
    # Download Queue Management
    # ------------------------------------------------------------------
    def list_jobs(self) -> list[JobState]:
        return sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)

    async def enqueue(self, req: DownloadRequest) -> JobState:
        url = validate_url(req.url)
        req.url = url
        platform, platform_label = detect_platform(url)
        auto_file = req.mode == MediaMode.FILE or (platform == "file" and req.mode == MediaMode.VIDEO)
        if auto_file:
            req = req.model_copy(update={"mode": MediaMode.FILE})
            platform = "file"
            platform_label = "Direct File"
        elif req.platform_hint:
            platform = req.platform_hint

        job_id = uuid.uuid4().hex[:12]
        raw_hint = (req.custom_filename or req.title_hint or "").strip()
        if raw_hint.lower() in ("null", "undefined"):
            raw_hint = ""
        if raw_hint and not raw_hint.startswith(("http://", "https://")):
            title = raw_hint
        elif url in STUDIO_SAMPLES:
            title = STUDIO_SAMPLES[url]["title"]
        elif req.mode == MediaMode.FILE:
            title = self._extract_filename("", url, "application/octet-stream")
        else:
            title = f"{platform_label} Media"
        trim_range = None
        if req.mode != MediaMode.FILE and (req.trim_start is not None or req.trim_end is not None):
            s = float(req.trim_start or 0.0)
            e = float(req.trim_end or (req.duration_hint or 0.0))
            if e > s:
                trim_range = [round(s, 2), round(e, 2)]

        job = JobState(
            job_id=job_id,
            url=url,
            title=title,
            platform=platform,
            platform_label=platform_label,
            thumbnail=req.thumbnail_hint,
            mode=req.mode,
            quality="original" if req.mode == MediaMode.FILE else req.quality,
            container=self._resolve_output_ext(req),
            status=JobStatus.QUEUED,
            progress=0.0,
            stage_label="Queued",
            created_at=time.time(),
            duration=req.duration_hint,
            trim_range=trim_range,
            resumable=(req.mode == MediaMode.FILE),
        )
        self._jobs[job_id] = job
        self._job_requests[job_id] = req
        self._cancel_flags[job_id] = False
        self._pause_flags[job_id] = False
        self._emit_job(job)

        asyncio.create_task(self._run_job(job_id))
        return job

    def pause_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.mode != MediaMode.FILE:
            return False
        if job.status not in (JobStatus.QUEUED, JobStatus.INSPECTING, JobStatus.DOWNLOADING):
            return False
        self._pause_flags[job_id] = True
        proc = self._active_procs.pop(job_id, None)
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass
        job.status = JobStatus.PAUSED
        job.stage_label = "Paused — click Resume"
        job.speed_bps = None
        job.speed_text = ""
        job.eta_seconds = None
        self._emit_job(job)
        return True

    def resume_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.mode != MediaMode.FILE or job.status != JobStatus.PAUSED:
            return False
        self._pause_flags[job_id] = False
        self._cancel_flags[job_id] = False
        job.status = JobStatus.QUEUED
        job.stage_label = "Resuming transfer…"
        self._emit_job(job)
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._run_job(job_id), self._loop)
        return True

    def cancel_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job:
            return False
        if job.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            return False
        self._cancel_flags[job_id] = True
        self._pause_flags[job_id] = False
        proc = self._active_procs.pop(job_id, None)
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass
        shutil.rmtree(DOWNLOADS_DIR / f".work_{job_id}", ignore_errors=True)
        if job.status in (JobStatus.QUEUED, JobStatus.PAUSED):
            job.status = JobStatus.CANCELLED
            job.stage_label = "Cancelled"
            self._emit_job(job)
        return True

    async def retry_job(self, job_id: str) -> Optional[JobState]:
        req = self._job_requests.get(job_id)
        if not req:
            return None
        return await self.enqueue(req.model_copy())

    def remove_job(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job:
            return False
        if job.status in (JobStatus.DOWNLOADING, JobStatus.PROCESSING, JobStatus.INSPECTING, JobStatus.PAUSED):
            self.cancel_job(job_id)
        self._jobs.pop(job_id, None)
        self._job_requests.pop(job_id, None)
        shutil.rmtree(DOWNLOADS_DIR / f".work_{job_id}", ignore_errors=True)
        self._broadcast_threadsafe({"type": "job_removed", "job_id": job_id})
        return True

    async def _run_job(self, job_id: str) -> None:
        async with self._semaphore:
            job = self._jobs.get(job_id)
            req = self._job_requests.get(job_id)
            if not job or not req:
                return
            if self._cancel_flags.get(job_id):
                job.status = JobStatus.CANCELLED
                job.stage_label = "Cancelled"
                self._emit_job(job)
                return
            if self._pause_flags.get(job_id):
                return

            loop = asyncio.get_running_loop()
            try:
                if req.url in STUDIO_SAMPLES:
                    await loop.run_in_executor(self._executor, self._process_sample_job, job, req)
                elif req.mode == MediaMode.FILE:
                    await loop.run_in_executor(self._executor, self._process_direct_file_job, job, req)
                elif is_telegram_url(req.url) or job.platform == "telegram":
                    await loop.run_in_executor(self._executor, self._process_telegram_job, job, req)
                else:
                    await loop.run_in_executor(self._executor, self._process_remote_job, job, req)
            except PausedError:
                job.status = JobStatus.PAUSED
                job.stage_label = "Paused — click Resume"
                job.speed_bps = None
                job.speed_text = ""
                job.eta_seconds = None
                self._emit_job(job)
            except CancelledError:
                job.status = JobStatus.CANCELLED
                job.stage_label = "Cancelled"
                job.speed_bps = None
                job.speed_text = ""
                job.eta_seconds = None
                self._emit_job(job)
            except Exception as exc:
                job.status = JobStatus.FAILED
                job.stage_label = "Failed"
                job.error = ANSI_RE.sub("", str(exc))[:260]
                job.speed_bps = None
                job.speed_text = ""
                job.eta_seconds = None
                self._emit_job(job)

    # ------------------------------------------------------------------
    # Direct File Download Manager (16x aria2c + Resumable Streaming)
    # ------------------------------------------------------------------
    @staticmethod
    def _unit_to_bytes(val: float, unit: str) -> int:
        mult = {"GiB": 1024**3, "GB": 1024**3, "MiB": 1024**2, "MB": 1024**2, "KiB": 1024, "KB": 1024}.get(unit, 1)
        return int(val * mult)

    def _process_direct_file_job(self, job: JobState, req: DownloadRequest) -> None:
        work_dir = DOWNLOADS_DIR / f".work_{job.job_id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        keep_for_resume = False
        try:
            job.status = JobStatus.INSPECTING
            job.stage_label = "Connecting"
            self._emit_job(job)

            normalized_url = self._normalize_direct_file_url(req.url)
            is_signed = self._is_signed_or_single_use_url(normalized_url)
            clean_custom = (req.custom_filename or "").strip()
            if clean_custom.lower() in ("null", "undefined"):
                clean_custom = ""
            clean_ref = (req.referer or "").strip()
            if clean_ref.lower() in ("null", "undefined"):
                clean_ref = ""
            clean_cookie = (req.cookie or "").strip()
            if clean_cookie.lower() in ("null", "undefined"):
                clean_cookie = ""

            if is_signed:
                probe = {"url": normalized_url, "filename": clean_custom or self._extract_filename("", normalized_url, "application/octet-stream"), "filesize": None, "resumable": False}
            else:
                try:
                    probe = self._probe_direct_file_sync(normalized_url, clean_ref or None, req.user_agent, clean_cookie or None)
                except Exception:
                    probe = {"url": normalized_url, "filename": clean_custom or self._extract_filename("", normalized_url, "application/octet-stream"), "filesize": None, "resumable": False}

            target_url = probe["url"]
            resolved_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(clean_custom or probe["filename"]).name)[:120] or "download.bin"
            ext = resolved_name.rsplit(".", 1)[-1].lower() if "." in resolved_name else "bin"
            job.title = resolved_name
            job.container = ext
            if probe.get("filesize"):
                job.total_bytes = int(probe["filesize"])
            self._emit_job(job)

            part_name = f"payload.{ext}"
            part_file = work_dir / part_name
            last_emit = [0.0]
            downloaded_ok = False

            aria2 = shutil.which("aria2c")
            use_aria2 = bool(aria2) and not is_signed and not self._is_signed_or_single_use_url(target_url)
            if use_aria2 and aria2:
                cmd = [
                    aria2, "--no-conf", "--dir", str(work_dir), "--out", part_name,
                    "--continue=true", "--allow-overwrite=true", "--auto-file-renaming=false",
                    "--file-allocation=none", "--summary-interval=1", "--console-log-level=notice",
                    "--download-result=hide", "-x", "16", "-s", "16", "-j", "16", "-k", "1M",
                    "--max-tries=5", "--retry-wait=2",
                    f"--user-agent={req.user_agent or BROWSER_HEADERS['User-Agent']}",
                ]
                if clean_ref:
                    cmd.append(f"--referer={clean_ref}")
                if clean_cookie:
                    cmd.extend(["--header", f"Cookie: {clean_cookie}"])
                cmd.extend(["--", target_url])

                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self._active_procs[job.job_id] = proc
                assert proc.stdout is not None
                for line in proc.stdout:
                    if self._pause_flags.get(job.job_id):
                        proc.terminate()
                        keep_for_resume = True
                        raise PausedError()
                    if self._cancel_flags.get(job.job_id):
                        proc.terminate()
                        raise CancelledError()
                    now = time.time()
                    pm = ARIA2_PCT_RE.search(line)
                    sm = ARIA2_SPEED_RE.search(line)
                    zm = ARIA2_SIZE_RE.search(line)
                    if pm or sm or zm:
                        if pm:
                            job.progress = round(float(pm.group(1)), 1)
                        if zm:
                            job.downloaded_bytes = self._unit_to_bytes(float(zm.group(1)), zm.group(2))
                            t_b = self._unit_to_bytes(float(zm.group(3)), zm.group(4))
                            if t_b > 0:
                                job.total_bytes = t_b
                        if sm:
                            bps = float(self._unit_to_bytes(float(sm.group(1)), sm.group(2)))
                            job.speed_bps = bps
                            job.speed_text = f"{sm.group(1)} {sm.group(2)}/s"
                            if now - last_emit[0] >= 0.3:
                                job.speed_history = (job.speed_history + [round(bps / 1_000_000, 2)])[-24:]
                        job.status = JobStatus.DOWNLOADING
                        job.stage_label = "Turbo File Manager (16×)"
                        if now - last_emit[0] >= 0.25:
                            last_emit[0] = now
                            self._emit_job(job)
                rc = proc.wait()
                self._active_procs.pop(job.job_id, None)
                if self._pause_flags.get(job.job_id):
                    keep_for_resume = True
                    raise PausedError()
                if self._cancel_flags.get(job.job_id):
                    raise CancelledError()
                downloaded_ok = (rc == 0 and part_file.exists() and part_file.stat().st_size > 0)

            if not downloaded_ok:
                existing = part_file.stat().st_size if part_file.exists() else 0
                headers = {"User-Agent": req.user_agent or BROWSER_HEADERS["User-Agent"]}
                if clean_ref:
                    headers["Referer"] = clean_ref
                if clean_cookie:
                    headers["Cookie"] = clean_cookie
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"
                u_req = urllib.request.Request(target_url, headers=headers)
                t0 = time.monotonic()
                try:
                    resp = urllib.request.urlopen(u_req, timeout=30)
                except urllib.error.HTTPError as exc:
                    if exc.code in (401, 403):
                        raise RuntimeError(f"Server rejected download (HTTP {exc.code}) — link may need a Referer/Cookie header or fresh download link.")
                    if exc.code == 410:
                        raise RuntimeError("Download link expired (HTTP 410 Gone) — copy a fresh download link from the website.")
                    raise RuntimeError(f"File server returned HTTP {exc.code}.")
                with resp:
                    status_code = getattr(resp, "status", 200)
                    cdisp = resp.headers.get("Content-Disposition") or ""
                    ctype = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip().lower()
                    if not clean_custom and cdisp:
                        better = self._extract_filename(cdisp, resp.geturl(), ctype)
                        if better and "." in better:
                            resolved_name = better
                            ext = resolved_name.rsplit(".", 1)[-1].lower()
                            job.title = resolved_name
                            job.container = ext
                    append = (status_code == 206 and existing > 0)
                    offset = existing if append else 0
                    clen = resp.headers.get("Content-Length")
                    total = (offset + int(clen)) if (clen and clen.isdigit()) else (job.total_bytes or 0)
                    done = offset
                    with open(part_file, "ab" if append else "wb") as out:
                        while True:
                            if self._pause_flags.get(job.job_id):
                                keep_for_resume = True
                                raise PausedError()
                            if self._cancel_flags.get(job.job_id):
                                raise CancelledError()
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            out.write(chunk)
                            done += len(chunk)
                            now = time.time()
                            if now - last_emit[0] >= 0.25:
                                last_emit[0] = now
                                bps = (done - offset) / max(0.05, time.monotonic() - t0)
                                job.status = JobStatus.DOWNLOADING
                                job.stage_label = "Downloading file"
                                job.downloaded_bytes = done
                                if total > 0:
                                    job.total_bytes = total
                                    job.progress = round(min(99.5, (done / total) * 100.0), 1)
                                job.speed_bps = bps
                                job.speed_text = format_speed(bps)
                                job.speed_history = (job.speed_history + [round(bps / 1_000_000, 2)])[-24:]
                                job.eta_seconds = int((total - done) / bps) if (total > done and bps > 0) else None
                                self._emit_job(job)

            if not part_file.exists() or part_file.stat().st_size == 0:
                raise RuntimeError("Downloaded file was empty.")

            stem = resolved_name.rsplit(".", 1)[0] if "." in resolved_name else resolved_name
            out_name = self._unique_filename(stem, ext)
            out_path = DOWNLOADS_DIR / out_name
            shutil.move(str(part_file), str(out_path))
            local_thumb = None
            if ext in ("mp4", "mkv", "webm", "mov", "avi", "jpg", "jpeg", "png", "webp"):
                local_thumb = self._cache_thumbnail(job.job_id, None, out_path)
            self._finalize_job(job, req, out_path, local_thumb=local_thumb)
        finally:
            self._active_procs.pop(job.job_id, None)
            if not keep_for_resume:
                shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Telegram Public Embed + MTProto Job Processor
    # ------------------------------------------------------------------
    def _process_telegram_job(self, job: JobState, req: DownloadRequest) -> None:
        work_dir = DOWNLOADS_DIR / f".work_{job.job_id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            job.status = JobStatus.INSPECTING
            job.stage_label = "Connecting to Telegram"
            self._emit_job(job)
            last_emit = [0.0]

            def _tg_prog(pct: float, bps: float, done: int, total: int, eta: Optional[int]) -> None:
                now = time.time()
                if now - last_emit[0] >= 0.22 or pct >= 99.0:
                    last_emit[0] = now
                    job.status = JobStatus.DOWNLOADING
                    job.stage_label = "Downloading from Telegram"
                    job.progress = round(min(92.0, pct * 0.92), 1)
                    job.downloaded_bytes = done
                    job.total_bytes = total
                    job.speed_bps = bps
                    job.speed_text = format_speed(bps)
                    job.eta_seconds = eta
                    job.speed_history = (job.speed_history + [round(bps / 1_000_000, 2)])[-24:]
                    self._emit_job(job)

            with self._tg_lock:
                meta = self.telegram.download_link(
                    req.url,
                    work_dir,
                    on_progress=_tg_prog,
                    is_cancelled=lambda: bool(self._cancel_flags.get(job.job_id)),
                )
            if self._cancel_flags.get(job.job_id):
                raise CancelledError()

            src_file = Path(meta["downloaded_path"])
            job.title = str(meta.get("title") or job.title)
            job.platform_label = str(meta.get("platform_label") or "Telegram")
            ext = (meta.get("ext") or src_file.suffix.lstrip(".") or "bin").lower()

            is_direct_asset = bool(meta.get("is_direct_file")) or ext not in ("mp4", "mkv", "webm", "mov", "mp3", "m4a", "flac", "opus", "wav", "ogg")
            if is_direct_asset:
                orig = meta.get("filename") or f"{job.title}.{ext}"
                stem = orig.rsplit(".", 1)[0] if "." in orig else orig
                out_name = self._unique_filename(stem, ext)
                out_path = DOWNLOADS_DIR / out_name
                shutil.move(str(src_file), str(out_path))
                eff_req = req.model_copy(update={"mode": MediaMode.FILE, "container": ext})
                job.mode = MediaMode.FILE
                job.container = ext
                self._finalize_job(job, eff_req, out_path, local_thumb=None)
                return

            local_thumb = self._cache_thumbnail(job.job_id, meta.get("thumbnail"), src_file)
            out_ext = self._resolve_output_ext(req)
            out_name = self._unique_filename(job.title, out_ext)
            out_path = DOWNLOADS_DIR / out_name
            if req.mode == MediaMode.VIDEO and src_file.suffix.lstrip(".").lower() == out_ext and not req.normalize_audio and req.trim_start is None and req.trim_end is None:
                shutil.move(str(src_file), str(out_path))
            else:
                self._transcode_with_ffmpeg(
                    src_file, out_path, req, title=job.title, uploader=str(meta.get("uploader") or "Telegram"),
                    thumb_path=(THUMBS_DIR / local_thumb.split("/")[-1]) if local_thumb else None,
                )
            self._finalize_job(job, req, out_path, local_thumb=local_thumb)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Studio Sample Job Processor (Real ffmpeg Transcode/Trim/GIF/Audio)
    # ------------------------------------------------------------------
    def _process_sample_job(self, job: JobState, req: DownloadRequest) -> None:
        meta = STUDIO_SAMPLES[req.url]
        job.status = JobStatus.INSPECTING
        job.stage_label = "Preparing studio master"
        job.title = meta["title"]
        job.platform = "sample"
        job.platform_label = "Studio Sample"
        self._emit_job(job)

        src_video, src_thumb = ensure_studio_sample(req.url)
        job.thumbnail = f"/api/thumbs/{src_thumb.name}"
        job.duration = float(meta["duration"])
        self._emit_job(job)

        job.status = JobStatus.DOWNLOADING
        job.stage_label = "Fetching studio stream"
        src_size = src_video.stat().st_size
        job.total_bytes = src_size
        steps = 6
        for i in range(1, steps + 1):
            if self._cancel_flags.get(job.job_id):
                raise CancelledError()
            time.sleep(0.12)
            frac = i / steps
            job.progress = round(frac * 55.0, 1)
            job.downloaded_bytes = int(src_size * frac)
            sim_speed = 6_800_000 + ((i * 913_000) % 2_400_000)
            job.speed_bps = float(sim_speed)
            job.speed_text = format_speed(sim_speed)
            job.speed_history = (job.speed_history + [round(sim_speed / 1_000_000, 2)])[-24:]
            job.eta_seconds = max(0, int((steps - i) * 0.25))
            self._emit_job(job)

        job.status = JobStatus.PROCESSING
        job.stage_label = self._processing_label(req)
        job.progress = 68.0
        self._emit_job(job)

        stem = render_filename_template(
            req.filename_template,
            title=meta["title"],
            uploader=meta["uploader"],
            resolution=f"{req.quality}p" if req.quality.isdigit() else req.quality,
            upload_date=meta["upload_date"],
        )
        out_ext = self._resolve_output_ext(req)
        out_name = self._unique_filename(stem, out_ext)
        out_path = DOWNLOADS_DIR / out_name

        self._transcode_with_ffmpeg(
            src_video,
            out_path,
            req,
            title=meta["title"],
            uploader=meta["uploader"],
            thumb_path=src_thumb,
        )
        if self._cancel_flags.get(job.job_id):
            if out_path.exists():
                out_path.unlink(missing_ok=True)
            raise CancelledError()

        self._finalize_job(job, req, out_path, local_thumb=f"/api/thumbs/{src_thumb.name}")

    # ------------------------------------------------------------------
    # Remote yt-dlp Job Processor
    # ------------------------------------------------------------------
    def _process_remote_job(self, job: JobState, req: DownloadRequest) -> None:
        job.status = JobStatus.INSPECTING
        job.stage_label = "Resolving streams"
        self._emit_job(job)

        if self._cancel_flags.get(job.job_id):
            raise CancelledError()

        work_dir = DOWNLOADS_DIR / f".work_{job.job_id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        last_emit = [0.0]

        def progress_hook(d: dict[str, Any]) -> None:
            if self._cancel_flags.get(job.job_id):
                raise CancelledError()
            status = d.get("status")
            now = time.time()
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                speed = d.get("speed")
                eta = d.get("eta")
                pct = (downloaded / total * 100.0) if total else job.progress
                scaled_pct = min(85.0, pct * 0.85)
                job.status = JobStatus.DOWNLOADING
                job.stage_label = "Downloading stream"
                job.progress = round(scaled_pct, 1)
                job.downloaded_bytes = int(downloaded)
                job.total_bytes = int(total) if total else None
                job.speed_bps = float(speed) if speed else None
                job.speed_text = format_speed(speed)
                job.eta_seconds = int(eta) if eta is not None else None
                if speed and (now - last_emit[0] >= 0.35):
                    job.speed_history = (job.speed_history + [round(float(speed) / 1_000_000, 2)])[-24:]
                if now - last_emit[0] >= 0.25:
                    last_emit[0] = now
                    self._emit_job(job)
            elif status == "finished":
                job.status = JobStatus.PROCESSING
                job.stage_label = self._processing_label(req)
                job.progress = 88.0
                job.speed_bps = None
                job.speed_text = ""
                job.eta_seconds = 0
                self._emit_job(job)

        ydl_opts: dict[str, Any] = {
            **_base_ydl_opts(),
            "outtmpl": str(work_dir / "source.%(ext)s"),
            "progress_hooks": [progress_hook],
            "socket_timeout": 20,
            "concurrent_fragment_downloads": 8,
            "http_chunk_size": 10 * 1024 * 1024,
            "merge_output_format": "mp4" if req.mode in (MediaMode.VIDEO, MediaMode.GIF) else None,
        }

        # Format selection by mode, container & quality
        q_filter = f"[height<={req.quality}]" if req.quality.isdigit() else ""
        if req.mode == MediaMode.AUDIO:
            ydl_opts["format"] = "bestaudio/best"
        elif req.mode == MediaMode.VIDEO_ONLY:
            pref_ext = "webm" if req.container == "webm" else "mp4"
            ydl_opts["format"] = f"bestvideo{q_filter}[ext={pref_ext}]/bestvideo{q_filter}/best{q_filter}/bestvideo/best"
        elif req.mode == MediaMode.GIF:
            ydl_opts["format"] = "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/bestvideo+bestaudio/best"
        else:
            if req.container == "webm":
                ydl_opts["format"] = (
                    f"bestvideo{q_filter}[ext=webm]+bestaudio[ext=webm]/"
                    f"bestvideo{q_filter}+bestaudio/best{q_filter}/bestvideo+bestaudio/best"
                )
                ydl_opts["merge_output_format"] = None
            elif req.quality.isdigit():
                ydl_opts["format"] = (
                    f"bestvideo{q_filter}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                    f"bestvideo{q_filter}[ext=mp4]+bestaudio[ext=m4a]/"
                    f"bestvideo{q_filter}+bestaudio/best{q_filter}/bestvideo+bestaudio/best"
                )
            elif req.quality and req.quality != "best":
                ydl_opts["format"] = f"{req.quality}+bestaudio/{req.quality}/bestvideo+bestaudio/best"
            else:
                ydl_opts["format"] = "bestvideo+bestaudio/best"

        has_trim = (req.trim_start is not None and req.trim_start > 0) or (req.trim_end is not None and req.trim_end > 0)
        applied_remote_trim = False
        if (
            has_trim
            and req.trim_end is not None
            and req.trim_end > (req.trim_start or 0.0)
            and (req.duration_hint or 0.0) > 180.0
        ):
            s = float(req.trim_start or 0.0)
            e = float(req.trim_end)
            ydl_opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [(s, e)])
            ydl_opts["force_keyframes_at_cuts"] = True
            applied_remote_trim = True

        if req.subtitle_lang and req.mode == MediaMode.VIDEO:
            ydl_opts["writesubtitles"] = True
            ydl_opts["writeautomaticsub"] = True
            ydl_opts["subtitleslangs"] = [req.subtitle_lang]
            ydl_opts["subtitlesformat"] = "srt/vtt/best"

        if shutil.which("aria2c") and not applied_remote_trim and job.platform not in ("youtube", "dailymotion", "tiktok", "instagram", "facebook", "telegram"):
            ydl_opts["external_downloader"] = {"default": "aria2c"}
            ydl_opts["external_downloader_args"] = {
                "aria2c": ["-x", "16", "-s", "16", "-j", "16", "-k", "1M", "--file-allocation=none", "--max-tries=3", "--retry-wait=1"]
            }

        ydl_opts = {k: v for k, v in ydl_opts.items() if v is not None}

        cached_entry = self._info_cache.get(req.url)
        cached_info: Optional[dict[str, Any]] = None
        if (
            cached_entry
            and (time.time() - cached_entry[0]) <= INFO_CACHE_TTL_SEC
            and not req.subtitle_lang
            and not applied_remote_trim
        ):
            cached_info = cached_entry[1]
            job.stage_label = "Starting turbo stream"
            if cached_info.get("title") and (not job.title or job.title.startswith(("http://", "https://"))):
                job.title = str(cached_info["title"])
            if cached_info.get("thumbnail") and not job.thumbnail:
                job.thumbnail = cached_info["thumbnail"]
            self._emit_job(job)

        try:
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    if cached_info is not None:
                        info = ydl.process_ie_result(copy.deepcopy(cached_info), download=True)
                    else:
                        info = ydl.extract_info(req.url, download=True)
            except Exception as first_err:
                if isinstance(first_err, CancelledError):
                    raise
                self._info_cache.pop(req.url, None)
                for leftover in work_dir.iterdir():
                    leftover.unlink(missing_ok=True)
                applied_remote_trim = False
                ydl_opts.pop("download_ranges", None)
                ydl_opts.pop("force_keyframes_at_cuts", None)
                ydl_opts.pop("external_downloader", None)
                ydl_opts.pop("external_downloader_args", None)
                q_w = f"[width<={req.quality}]" if req.quality.isdigit() else ""
                ydl_opts["format"] = (
                    "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best"
                    if req.mode == MediaMode.AUDIO
                    else f"best{q_filter}[ext=mp4]/best{q_w}[ext=mp4]/bestvideo{q_filter}+bestaudio/bestvideo{q_w}+bestaudio/bestvideo+bestaudio/best"
                )
                retry_extra: list[Optional[dict[str, Any]]] = list(TIKTOK_FALLBACK_ARGS) if "tiktok.com" in req.url.lower() else []
                retry_extra.append(None)
                info = None
                last_err: Exception = first_err
                for ex_args in retry_extra:
                    for leftover in work_dir.iterdir():
                        leftover.unlink(missing_ok=True)
                    r_opts = dict(ydl_opts)
                    if ex_args:
                        r_opts["extractor_args"] = {**r_opts.get("extractor_args", {}), **ex_args}
                    try:
                        with yt_dlp.YoutubeDL(r_opts) as ydl:
                            info = ydl.extract_info(req.url, download=True)
                        if info:
                            break
                    except Exception as rerr:
                        last_err = rerr
                if not info:
                    raise last_err

            if info and info.get("_type") == "playlist" and info.get("entries"):
                info = info["entries"][0]
            if not info:
                raise ValueError("Download produced no output.")
            if req.url not in self._info_cache:
                self._info_cache[req.url] = (time.time(), info)

            title = str(info.get("title") or job.title or "media")
            uploader = str(info.get("uploader") or info.get("channel") or "")
            upload_date = str(info.get("upload_date") or "")
            job.title = title
            job.duration = float(info.get("duration") or job.duration or 0.0)
            if info.get("thumbnail"):
                job.thumbnail = info["thumbnail"]
            self._emit_job(job)

            candidates = [
                p for p in work_dir.iterdir()
                if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".srt", ".vtt", ".jpg", ".webp", ".png", ".json")
            ]
            if not candidates:
                raise ValueError("Could not locate downloaded media stream.")
            src_file = max(candidates, key=lambda p: p.stat().st_size)

            sub_candidates = [p for p in work_dir.iterdir() if p.suffix.lower() in (".srt", ".vtt")]
            sub_file = sub_candidates[0] if sub_candidates else None

            local_thumb = self._cache_thumbnail(job.job_id, job.thumbnail, src_file)

            has_vid, _has_aud, _ = self._probe_streams(src_file)
            # If user requested Video mode on an audio-only source (e.g. SoundCloud), gracefully save as MP3 audio
            effective_req = req
            if req.mode == MediaMode.VIDEO and not has_vid:
                effective_req = req.model_copy(update={"mode": MediaMode.AUDIO, "container": "mp3"})
                job.mode = MediaMode.AUDIO
                job.container = "mp3"

            stem = render_filename_template(
                effective_req.filename_template,
                title=title,
                uploader=uploader,
                resolution=f"{effective_req.quality}p" if effective_req.quality.isdigit() else effective_req.quality,
                upload_date=upload_date,
            )
            out_ext = self._resolve_output_ext(effective_req)
            out_name = self._unique_filename(stem, out_ext)
            out_path = DOWNLOADS_DIR / out_name

            job.status = JobStatus.PROCESSING
            job.stage_label = self._processing_label(effective_req)
            job.progress = 91.0
            self._emit_job(job)

            needs_local_trim = has_trim and not applied_remote_trim
            needs_post = (
                effective_req.mode in (MediaMode.AUDIO, MediaMode.VIDEO_ONLY, MediaMode.GIF)
                or effective_req.normalize_audio
                or sub_file is not None
                or needs_local_trim
                or src_file.suffix.lstrip(".").lower() != out_ext.lower()
            )
            if needs_post:
                self._transcode_with_ffmpeg(
                    src_file,
                    out_path,
                    effective_req,
                    title=title,
                    uploader=uploader,
                    skip_trim=applied_remote_trim,
                    subtitle_path=sub_file,
                    thumb_path=(THUMBS_DIR / local_thumb.split("/")[-1]) if local_thumb else None,
                )
            else:
                shutil.move(str(src_file), str(out_path))

            self._finalize_job(job, effective_req, out_path, local_thumb=local_thumb)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # ffmpeg Post-Processing (Trim, Audio Extraction, Mute, Two-Pass GIF)
    # ------------------------------------------------------------------
    def _transcode_with_ffmpeg(
        self,
        src: Path,
        dst: Path,
        req: DownloadRequest,
        title: str = "",
        uploader: str = "",
        skip_trim: bool = False,
        subtitle_path: Optional[Path] = None,
        thumb_path: Optional[Path] = None,
    ) -> None:
        has_video, has_audio, _ = self._probe_streams(src)

        trim_args: list[str] = []
        if not skip_trim:
            start = req.trim_start
            end = req.trim_end
            if start is not None and start > 0:
                trim_args.extend(["-ss", f"{start:.3f}"])
            if end is not None and end > (start or 0.0):
                dur = end - (start or 0.0)
                trim_args.extend(["-t", f"{dur:.3f}"])

        meta_args: list[str] = []
        if req.embed_metadata:
            if title:
                meta_args.extend(["-metadata", f"title={title}"])
            if uploader:
                meta_args.extend(["-metadata", f"artist={uploader}"])

        # ---- GIF Mode ----
        if req.mode == MediaMode.GIF:
            if not has_video:
                raise ValueError("Cannot render a GIF from an audio-only source. Switch to Audio mode.")
            gif_trim = list(trim_args)
            if "-t" not in gif_trim:
                gif_trim.extend(["-t", "12"])
            else:
                # Cap GIF duration at 20 seconds so exports stay fast and responsive
                idx = gif_trim.index("-t") + 1
                try:
                    if float(gif_trim[idx]) > 20.0:
                        gif_trim[idx] = "20.000"
                except Exception:
                    pass
            palette = dst.with_suffix(".palette.png")
            vf_base = f"fps={req.gif_fps},scale={req.gif_width}:-1:flags=lanczos"
            try:
                _run_ffmpeg(
                    ["ffmpeg", "-y", *gif_trim, "-i", str(src), "-vf", f"{vf_base},palettegen=stats_mode=diff", str(palette)]
                )
                _run_ffmpeg(
                    [
                        "ffmpeg",
                        "-y",
                        *gif_trim,
                        "-i",
                        str(src),
                        "-i",
                        str(palette),
                        "-lavfi",
                        f"{vf_base} [x]; [x][1:v] paletteuse=dither=sierra2_4a",
                        str(dst),
                    ]
                )
            finally:
                palette.unlink(missing_ok=True)
            return

        # ---- Audio Only Mode ----
        if req.mode == MediaMode.AUDIO:
            if not has_audio:
                raise ValueError("This video has no audio track to extract.")
            ext = dst.suffix.lstrip(".").lower()
            af_args = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if req.normalize_audio else []
            codec_map = {
                "mp3": ["-c:a", "libmp3lame", "-b:a", f"{req.audio_bitrate}k"],
                "m4a": ["-c:a", "aac", "-b:a", f"{req.audio_bitrate}k"],
                "opus": ["-c:a", "libopus", "-b:a", f"{req.audio_bitrate}k"],
                "flac": ["-c:a", "flac"],
                "wav": ["-c:a", "pcm_s16le"],
            }
            codec_args = codec_map.get(ext, ["-c:a", "libmp3lame", "-b:a", "192k"])
            embed_cover = req.embed_thumbnail and thumb_path and thumb_path.exists() and ext in ("mp3", "m4a")
            if embed_cover:
                cmd_cover = ["ffmpeg", "-y", *trim_args, "-i", str(src), "-i", str(thumb_path), "-map", "0:a", "-map", "1:v"]
                if ext == "mp3":
                    cmd_cover.extend(["-c:v", "mjpeg", "-id3v2_version", "3"])
                else:
                    cmd_cover.extend(["-c:v", "mjpeg", "-disposition:v:0", "attached_pic"])
                cmd_cover.extend([*af_args, *codec_args, *meta_args, str(dst)])
                try:
                    _run_ffmpeg(cmd_cover)
                    return
                except Exception:
                    # Fallback cleanly without cover art if cover stream fails
                    dst.unlink(missing_ok=True)

            cmd = ["ffmpeg", "-y", *trim_args, "-i", str(src), "-vn", *af_args, *codec_args, *meta_args, str(dst)]
            _run_ffmpeg(cmd)
            return

        # ---- Video Only (Mute) Mode ----
        if req.mode == MediaMode.VIDEO_ONLY:
            if not has_video:
                raise ValueError("This source has no video stream. Switch to Audio mode.")
            vf_args = self._scale_filter_for_sample(req)
            if dst.suffix.lower() == ".webm":
                v_args = ["-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1"]
            else:
                v_args = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p"]
            cmd = ["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), "-an", *vf_args, *v_args, *meta_args]
            if dst.suffix.lower() == ".mp4":
                cmd.extend(["-movflags", "+faststart"])
            cmd.append(str(dst))
            _run_ffmpeg(cmd)
            return

        # ---- Standard Video + Audio Mode ----
        vf_args = self._scale_filter_for_sample(req) if has_video else []
        af_args = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if (req.normalize_audio and has_audio) else []

        ext_low = dst.suffix.lower()
        if ext_low == ".webm":
            v_args = ["-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1"] if has_video else []
            a_args = ["-c:a", "libopus", "-b:a", "128k"] if has_audio else ["-an"]
            sub_codec = "webvtt"
        else:
            v_args = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p"] if has_video else []
            a_args = ["-c:a", "aac", "-b:a", "192k"] if has_audio else ["-an"]
            sub_codec = "mov_text" if ext_low == ".mp4" else "srt"

        def _build_video_cmd(with_subs: bool) -> list[str]:
            cmd = ["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src)]
            sub_map: list[str] = []
            if with_subs and subtitle_path and subtitle_path.exists():
                cmd.extend(["-i", str(subtitle_path)])
                sub_map = ["-map", "0:v:0", "-map", "0:a?", "-map", "1:s", "-c:s", sub_codec]
            cmd.extend([*sub_map, *vf_args, *af_args, *v_args, *a_args, *meta_args])
            if ext_low == ".mp4":
                cmd.extend(["-movflags", "+faststart"])
            cmd.append(str(dst))
            return cmd

        if subtitle_path and subtitle_path.exists():
            try:
                _run_ffmpeg(_build_video_cmd(with_subs=True))
                return
            except Exception:
                dst.unlink(missing_ok=True)
        _run_ffmpeg(_build_video_cmd(with_subs=False))

    @staticmethod
    def _scale_filter_for_sample(req: DownloadRequest) -> list[str]:
        if req.url in STUDIO_SAMPLES and req.quality.isdigit():
            h = int(req.quality)
            if h != 720:
                return ["-vf", f"scale=-2:{h}"]
        return []

    def _finalize_job(
        self,
        job: JobState,
        req: DownloadRequest,
        out_path: Path,
        local_thumb: Optional[str],
    ) -> None:
        size = out_path.stat().st_size
        ext = out_path.suffix.lstrip(".").lower()
        is_playable_ext = ext in ("mp4", "mkv", "webm", "mov", "avi", "mp3", "m4a", "flac", "wav", "ogg", "opus", "gif")
        if req.mode == MediaMode.FILE or not is_playable_ext:
            probed_dur = None
            media_type = "file"
        else:
            _, _, probed_dur = self._probe_streams(out_path)
            media_type = "gif" if ext == "gif" else ("audio" if req.mode == MediaMode.AUDIO else "video")
        duration = probed_dur or job.duration

        job.status = JobStatus.COMPLETED
        job.progress = 100.0
        job.stage_label = "Ready in Vault"
        job.completed_at = time.time()
        job.filename = out_path.name
        job.filesize = size
        job.duration = duration
        job.speed_bps = None
        job.speed_text = ""
        job.eta_seconds = 0
        if local_thumb:
            job.thumbnail = local_thumb
        self._emit_job(job)

        item = LibraryItem(
            id=job.job_id,
            title=job.title,
            filename=out_path.name,
            media_type=media_type,  # type: ignore[arg-type]
            ext=ext,
            filesize=size,
            duration=duration,
            platform=job.platform,
            platform_label=job.platform_label,
            source_url=job.url,
            thumbnail_url=local_thumb or job.thumbnail,
            created_at=job.completed_at,
            quality=f"{req.quality}p" if req.quality.isdigit() else req.quality.upper(),
            trim_range=job.trim_range,
        )
        self._library.insert(0, item)
        self._save_library()
        self._emit_library()

    def _cache_thumbnail(self, job_id: str, thumb_url: Optional[str], media_file: Path) -> Optional[str]:
        target = THUMBS_DIR / f"{job_id}.jpg"
        if thumb_url and thumb_url.startswith(("http://", "https://")):
            try:
                validate_url(thumb_url)
                req = urllib.request.Request(thumb_url, headers=BROWSER_HEADERS)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    raw = resp.read(5 * 1024 * 1024)
                tmp = THUMBS_DIR / f"{job_id}.raw"
                tmp.write_bytes(raw)
                try:
                    _run_ffmpeg(
                        ["ffmpeg", "-y", "-i", str(tmp), "-vf", "scale=640:-2", "-frames:v", "1", "-update", "1", "-q:v", "3", str(target)]
                    )
                finally:
                    tmp.unlink(missing_ok=True)
                if target.exists():
                    return f"/api/thumbs/{target.name}"
            except Exception:
                pass

        try:
            _run_ffmpeg(
                ["ffmpeg", "-y", "-ss", "1", "-i", str(media_file), "-frames:v", "1", "-update", "1", "-vf", "scale=640:-2", "-q:v", "3", str(target)]
            )
            if target.exists():
                return f"/api/thumbs/{target.name}"
        except Exception:
            pass
        return None

    @staticmethod
    def _probe_streams(path: Path) -> tuple[bool, bool, Optional[float]]:
        """Return (has_video, has_audio, duration_seconds) using ffprobe."""
        try:
            res = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type:format=duration",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                types = {s.get("codec_type") for s in data.get("streams") or []}
                dur_raw = (data.get("format") or {}).get("duration")
                dur = round(float(dur_raw), 2) if dur_raw is not None else None
                return ("video" in types, "audio" in types, dur)
        except Exception:
            pass
        return (True, True, None)

    @staticmethod
    def _resolve_output_ext(req: DownloadRequest) -> str:
        if req.mode == MediaMode.FILE:
            fn = req.custom_filename or req.title_hint or ""
            ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
            return ext if (1 <= len(ext) <= 6 and ext.isalnum()) else "file"
        if req.mode == MediaMode.GIF:
            return "gif"
        if req.mode == MediaMode.AUDIO:
            return req.container if req.container in ("mp3", "m4a", "flac", "wav", "opus") else "mp3"
        return req.container if req.container in ("mp4", "mkv", "webm") else "mp4"

    @staticmethod
    def _processing_label(req: DownloadRequest) -> str:
        if req.mode == MediaMode.FILE:
            return "Saving file"
        if req.mode == MediaMode.GIF:
            return "Rendering palette-dithered GIF"
        if req.mode == MediaMode.AUDIO:
            return f"Encoding {req.container.upper()} audio"
        if req.mode == MediaMode.VIDEO_ONLY:
            return "Stripping audio track"
        if req.trim_start is not None or req.trim_end is not None:
            return "Trimming & muxing clip"
        return "Muxing streams"

    @staticmethod
    def _unique_filename(stem: str, ext: str) -> str:
        safe_stem = sanitize_filename(stem)
        candidate = f"{safe_stem}.{ext}"
        counter = 2
        while (DOWNLOADS_DIR / candidate).exists():
            candidate = f"{safe_stem} ({counter}).{ext}"
            counter += 1
        return candidate
