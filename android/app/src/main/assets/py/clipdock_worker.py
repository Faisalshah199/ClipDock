"""Persistent warm Python 3.12 JSON-RPC worker for ClipDock Android v3.0.

Eliminates per-download Python & yt-dlp cold-boot latency (0.00s startup after initial warm boot),
deduplicates speculative pre-warm / inspect / download extractions in RAM, handles TikTok multi-host
retries & portrait resolution matching, and powers official Telegram MTProto (Telethon) downloads.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

# Fast IPv4-first Happy Eyeballs connect: eliminates 12-20s dead-IPv6 stalls on mobile/Wi-Fi
# routers while still succeeding on IPv6-only (NAT64) carriers.
_ORIG_CREATE_CONNECTION = socket.create_connection


def _happy_eyeballs_create_connection(
    address: tuple[str, int],
    timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,
    source_address: Any = None,
    **kwargs: Any,
) -> socket.socket:
    if source_address is not None:
        return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, **kwargs)
    host, port = address
    eff_timeout = socket.getdefaulttimeout() if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except OSError:
        return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, **kwargs)
    v4 = [i for i in infos if i[0] == socket.AF_INET]
    v6 = [i for i in infos if i[0] == socket.AF_INET6]
    if not v4 or not v6:
        # Single-stack host or IPv6-only NAT64 network: let original path run directly
        return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, **kwargs)
    ordered = []
    for idx in range(max(len(v4), len(v6))):
        if idx < len(v4):
            ordered.append(v4[idx])
        if idx < len(v6):
            ordered.append(v6[idx])
    first_budget = min(2.5, float(eff_timeout)) if (eff_timeout is not None and float(eff_timeout) > 0) else 2.5
    last_err: Optional[OSError] = None
    for idx, (af, socktype, proto, _, sa) in enumerate(ordered[:4]):
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(af, socktype, proto)
            step_t = first_budget if idx < 2 else eff_timeout
            if step_t is not None:
                sock.settimeout(step_t)
            sock.connect(sa)
            if eff_timeout is not None:
                sock.settimeout(eff_timeout)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
    if last_err is not None:
        raise last_err
    return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, **kwargs)


socket.create_connection = _happy_eyeballs_create_connection  # type: ignore[assignment]

# Reserve raw stdout exclusively for JSON-RPC events so yt-dlp/Telethon/libs can never corrupt framing
_PROTO_OUT = sys.stdout
sys.stdout = sys.stderr

# Wire bundled zipapps (yt-dlp + pure-Python Telethon) and sibling modules before importing
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

YTDLP_PATH = os.environ.get("CLIPDOCK_YTDLP_PATH", "")
if YTDLP_PATH and YTDLP_PATH not in sys.path:
    sys.path.insert(0, YTDLP_PATH)

TELETHON_ZIP = os.environ.get("CLIPDOCK_TELETHON_ZIP", "")
if TELETHON_ZIP and os.path.exists(TELETHON_ZIP) and TELETHON_ZIP not in sys.path:
    sys.path.insert(0, TELETHON_ZIP)

import yt_dlp  # noqa: E402
from telegram_client import (  # noqa: E402
    TelegramSessionManager,
    is_telegram_url,
    telethon_import_error,
)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
INFO_CACHE_TTL = 480.0

CACHE_DIR = os.environ.get("CLIPDOCK_CACHE_DIR", "")
QJS_PATH = os.environ.get("CLIPDOCK_QJS_PATH", "")
NODE_PATH = os.environ.get("CLIPDOCK_NODE_PATH", "") or (shutil.which("node") or "")
TG_STATE_DIR = Path(os.environ.get("CLIPDOCK_TG_DIR", "/tmp/clipdock_tg"))
ARIA2C_BIN = os.environ.get("CLIPDOCK_ARIA2C_PATH", "")
FFMPEG_PATH = os.environ.get("CLIPDOCK_FFMPEG_PATH", "")
CA_CERT = os.environ.get("SSL_CERT_FILE", "")

_OUT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_TG_LOCK = threading.Lock()

_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_IN_FLIGHT: dict[str, threading.Event] = {}
_CANCEL_FLAGS: dict[str, bool] = {}

_EXECUTOR = ThreadPoolExecutor(max_workers=6)
_TG_MANAGER = TelegramSessionManager(TG_STATE_DIR)

# Regional + backup TikTok mobile API hostnames (including Asia/Singapore cluster for South Asia)
TIKTOK_FALLBACK_ARGS = [
    {"tiktok": {"api_hostname": ["api22-normal-c-alisg.tiktokv.com"], "app_info": ["trill/35.1.3/350103/1180"]}},
    {"tiktok": {"api_hostname": ["api22-normal-c-useast2a.tiktokv.com"]}},
    {"tiktok": {"api_hostname": ["api19-normal-c-useast1a.tiktokv.com"]}},
]


class JobCancelled(Exception):
    pass


def emit(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with _OUT_LOCK:
        _PROTO_OUT.write(line + "\n")
        _PROTO_OUT.flush()


def format_speed(bps: Optional[float]) -> str:
    if not bps or bps <= 0:
        return ""
    if bps >= 1024 * 1024 * 1024:
        return f"{bps / (1024 * 1024 * 1024):.2f} GiB/s"
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MiB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KiB/s"
    return f"{int(bps)} B/s"


def _enable_ejs_preprocessed_cache() -> None:
    """Enable yt-dlp's preprocessed YouTube player cache with self-healing fallback + 2-file rotation."""
    try:
        from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP
        EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE = True

        # Self-healing wrapper: if QuickJS ever fails on a cached preprocessed player,
        # purge that cache entry, disable preprocessed cache for this session, and retry raw cleanly.
        if not getattr(EJSBaseJCP, "_clipdock_safe_wrapped", False):
            orig_solve = EJSBaseJCP._real_bulk_solve

            def _safe_bulk_solve(self, /, requests):
                req_list = list(requests)
                try:
                    results = list(orig_solve(self, req_list))
                    if self._ENABLE_PREPROCESSED_PLAYER_CACHE and any(getattr(r, "error", None) for r in results):
                        raise RuntimeError("Cached preprocessed player produced challenge error")
                    yield from results
                except Exception:
                    if not self._ENABLE_PREPROCESSED_PLAYER_CACHE:
                        raise
                    try:
                        for req in req_list:
                            self.ie.cache.store(self._CACHE_SECTION, f"player:{req.input.player_url}", None)
                    except Exception:
                        pass
                    EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE = False
                    yield from orig_solve(self, req_list)

            EJSBaseJCP._real_bulk_solve = _safe_bulk_solve  # type: ignore[method-assign]
            EJSBaseJCP._clipdock_safe_wrapped = True  # type: ignore[attr-defined]
    except Exception:
        pass
    if CACHE_DIR:
        try:
            cs_dir = Path(CACHE_DIR) / "challenge-solver"
            if cs_dir.is_dir():
                player_files = sorted(
                    (p for p in cs_dir.iterdir() if p.is_file() and "player" in p.name),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for stale in player_files[2:]:
                    stale.unlink(missing_ok=True)
        except Exception:
            pass


_enable_ejs_preprocessed_cache()

# Fallback YouTube clients ONLY if yt-dlp's proven default (tv_samsung, visionos) hits bot/format error
YOUTUBE_FALLBACK_ARGS: list[dict[str, Any]] = [
    {"youtube": {"player_client": ["tv_samsung", "web_embedded"], "skip": ["hls", "translated_subs"]}},
    {"youtube": {"player_client": ["android_vr", "tv"], "skip": ["hls", "translated_subs"]}},
]


def _is_youtube_url(url: str, platform: str = "") -> bool:
    u = (url or "").lower()
    return platform == "youtube" or "youtube.com" in u or "youtu.be" in u


def _js_runtimes() -> dict[str, dict[str, str]]:
    rts: dict[str, dict[str, str]] = {}
    if QJS_PATH and os.path.exists(QJS_PATH):
        rts["quickjs"] = {"path": QJS_PATH}
    if NODE_PATH and os.path.exists(NODE_PATH):
        rts["node"] = {"path": NODE_PATH}
    return rts


def _base_ydl_opts(
    platform: str = "generic",
    extra_extractor_args: Optional[dict[str, Any]] = None,
    force_ipv4: bool = False,
) -> dict[str, Any]:
    # Proven v3.2.2 default: never force visionos-only (triggers YouTube bot check on mobile NAT IPs).
    ex_args: dict[str, Any] = {
        "youtube": {"skip": ["hls", "translated_subs"]},
    }
    if extra_extractor_args:
        for k, v in extra_extractor_args.items():
            ex_args[k] = v

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "continuedl": True,
        "check_formats": False,
        "updatetime": False,
        "buffersize": 65536,
        "socket_timeout": 15,
        "retries": 10,
        "fragment_retries": 10,
        "extractor_retries": 5,
        "file_access_retries": 3,
        "retry_sleep_functions": {
            "http": lambda n: min(1.0 + n * 1.2, 6.0),
            "fragment": lambda n: min(1.0 + n * 1.2, 6.0),
            "extractor": lambda n: min(1.0 + n * 1.0, 5.0),
        },
        "concurrent_fragment_downloads": 8,
        "extractor_args": ex_args,
    }
    if force_ipv4:
        opts["source_address"] = "0.0.0.0"
    if FFMPEG_PATH and os.path.exists(FFMPEG_PATH):
        opts["ffmpeg_location"] = FFMPEG_PATH
    if CACHE_DIR:
        opts["cachedir"] = CACHE_DIR
    rts = _js_runtimes()
    if rts:
        opts["js_runtimes"] = rts
    return opts


def _is_tiktok_url(url: str, platform: str = "") -> bool:
    return platform == "tiktok" or "tiktok.com" in (url or "").lower()


def _has_usable_formats(info: Optional[dict[str, Any]]) -> bool:
    if not info:
        return False
    fmts = info.get("formats") or []
    if not fmts:
        return bool(info.get("url"))
    for f in fmts:
        ext = (f.get("ext") or "").lower()
        if ext in ("mhtml", "jpg", "jpeg", "png", "webp"):
            continue
        if (f.get("format_note") or "").lower() == "storyboard":
            continue
        # None means unknown codec (e.g. Facebook progressive sd/hd MP4) -> valid!
        if f.get("vcodec") != "none" or f.get("acodec") != "none":
            return True
    return False


def _extract_info_cached(url: str, platform: str = "generic", force_refresh: bool = False) -> dict[str, Any]:
    """Deduplicated, cached info extraction shared across prewarm, inspect, and download."""
    now = time.time()
    wait_ev: Optional[threading.Event] = None
    with _CACHE_LOCK:
        if not force_refresh:
            hit = _INFO_CACHE.get(url)
            if hit and (now - hit[0]) <= INFO_CACHE_TTL:
                return hit[1]
            wait_ev = _IN_FLIGHT.get(url)
            if wait_ev is None:
                _IN_FLIGHT[url] = threading.Event()

    if wait_ev is not None:
        wait_ev.wait(timeout=28.0)
        with _CACHE_LOCK:
            hit = _INFO_CACHE.get(url)
            if hit and (time.time() - hit[0]) <= INFO_CACHE_TTL:
                return hit[1]
        # Previous prewarm failed or expired; fall through and extract directly
        with _CACHE_LOCK:
            if url not in _IN_FLIGHT:
                _IN_FLIGHT[url] = threading.Event()

    try:
        info = _extract_info_live(url, platform)
        with _CACHE_LOCK:
            _INFO_CACHE[url] = (time.time(), info)
            if len(_INFO_CACHE) > 40:
                oldest = min(_INFO_CACHE, key=lambda k: _INFO_CACHE[k][0])
                _INFO_CACHE.pop(oldest, None)
        return info
    finally:
        with _CACHE_LOCK:
            ev = _IN_FLIGHT.pop(url, None)
            if ev is not None:
                ev.set()


def _extract_info_live(url: str, platform: str = "generic") -> dict[str, Any]:
    attempts: list[Optional[dict[str, Any]]] = [None]
    if _is_youtube_url(url, platform):
        attempts.extend(YOUTUBE_FALLBACK_ARGS)
    elif _is_tiktok_url(url, platform):
        attempts.extend(TIKTOK_FALLBACK_ARGS)

    last_err: Optional[Exception] = None
    # DNS failures (Errno 7) get bounded backoff retries, second attempt forced IPv4.
    dns_rounds = [(False, 0.0), (True, 1.0)]
    for ex_args in attempts:
        for round_idx, (force_v4, backoff) in enumerate(dns_rounds):
            if backoff:
                time.sleep(backoff)
            opts = {**_base_ydl_opts(platform, ex_args, force_ipv4=force_v4), "skip_download": True, "socket_timeout": 10, "extractor_retries": 2, "retries": 2}
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                if info and info.get("_type") == "playlist" and info.get("entries"):
                    entries = [e for e in info["entries"] if e]
                    if entries:
                        info = entries[0]
                if info and _has_usable_formats(info):
                    return info
                break
            except Exception as exc:
                last_err = exc
                low = str(exc).lower()
                if any(k in low for k in ("drm", "private account", "private post")):
                    break
                if not _is_dns_error(str(exc)):
                    break
                # else loop to next DNS round
            else:
                break

    if last_err is not None:
        raise last_err
    raise ValueError("No downloadable media metadata was returned for this URL.")


def _snap_height(h: int) -> int:
    for std in (2160, 1440, 1080, 720, 480, 360, 240):
        if h >= std - 40:
            return std
    return h


def _height_label(h: int) -> str:
    return {
        2160: "4K Ultra HD",
        1440: "1440p QHD",
        1080: "1080p Full HD",
        720: "720p HD",
        480: "480p SD",
        360: "360p Compact",
        240: "240p Lite",
    }.get(h, f"{h}p")


def _build_inspect_response(url: str, platform: str, platform_label: str, info: dict[str, Any]) -> dict[str, Any]:
    if info.get("has_drm"):
        raise ValueError("This media is DRM-protected and cannot be downloaded.")

    duration = float(info.get("duration") or 0.0)
    raw_formats = info.get("formats") or []
    best_by_height: dict[int, dict[str, Any]] = {}
    best_audio_size = 0
    has_any_video = False
    has_any_audio = False

    for f in raw_formats:
        ext = str(f.get("ext") or "mp4").lower()
        if ext in ("mhtml", "jpg", "jpeg", "png", "webp") or str(f.get("format_note") or "").lower() == "storyboard":
            continue
        vcodec = str(f.get("vcodec") or "none")
        acodec = str(f.get("acodec") or "none")
        height = int(f.get("height") or 0)
        width = int(f.get("width") or 0)
        # For vertical portrait videos (e.g. 720x1280 TikTok/Reels/Shorts), use shortest side as resolution tier!
        eff_res = min(width, height) if (width > 0 and height > width) else height
        fps = float(f.get("fps") or 0.0)
        has_vid = vcodec != "none" or (height > 0 and acodec == "none")
        has_aud = acodec != "none" or (not has_vid and ext in ("mp3", "m4a", "opus", "ogg", "wav", "flac", "aac"))

        fsize = int(f.get("filesize") or f.get("filesize_approx") or 0)
        tbr = float(f.get("tbr") or f.get("abr") or 0.0)
        if fsize <= 0 and tbr > 0 and duration > 0:
            fsize = int((tbr * 1000.0 / 8.0) * duration)

        if has_vid:
            has_any_video = True
        if has_aud:
            has_any_audio = True
        if not has_vid and has_aud and fsize > best_audio_size:
            best_audio_size = fsize

        if has_vid and eff_res > 0:
            bucket = _snap_height(eff_res)
            score = (fps if fps > 0 else 30.0) * 1_000_000.0 + tbr * 1000.0 + (fsize / 1024.0)
            prev = best_by_height.get(bucket)
            if not prev or score > prev["score"]:
                est_total = (fsize + (0 if has_aud else best_audio_size)) if fsize > 0 else None
                best_by_height[bucket] = {
                    "quality": str(bucket),
                    "label": _height_label(bucket),
                    "height": eff_res,
                    "fps": int(round(fps)) if fps > 0 else None,
                    "vcodec": vcodec.split(".")[0] if vcodec != "none" else "auto",
                    "filesize": est_total,
                    "score": score,
                }

    is_audio_only = (not has_any_video) and (has_any_audio or platform in ("soundcloud", "bandcamp"))
    presets = [
        {k: v for k, v in item.items() if k != "score"}
        for _, item in sorted(best_by_height.items(), key=lambda kv: kv[0], reverse=True)
    ]
    if not presets:
        presets = [{
            "quality": "best",
            "label": "Best Audio" if is_audio_only else "Best Available",
            "height": None,
            "fps": None,
            "vcodec": "audio" if is_audio_only else "auto",
            "filesize": best_audio_size or None,
        }]

    chapters = []
    for i, c in enumerate(info.get("chapters") or []):
        if c.get("start_time") is not None and c.get("end_time") is not None:
            chapters.append({
                "title": str(c.get("title") or f"Chapter {i + 1}"),
                "start_time": float(c["start_time"]),
                "end_time": float(c["end_time"]),
            })

    subs = []
    seen = set()
    for lang, tracks in (info.get("subtitles") or {}).items():
        if len(subs) >= 15:
            break
        if tracks and lang not in seen:
            seen.add(lang)
            name = tracks[0].get("name") or lang.upper()
            subs.append({"lang": lang, "name": str(name), "auto": False})
    for lang in ("en", "es", "fr", "de", "ja", "ko", "ar", "ur", "hi", "pt"):
        tracks = (info.get("automatic_captions") or {}).get(lang)
        if tracks and lang not in seen:
            seen.add(lang)
            name = tracks[0].get("name") or lang.upper()
            subs.append({"lang": lang, "name": f"{name} (Auto)", "auto": True})

    ex_key = str(info.get("extractor_key") or "")
    final_label = ex_key if (platform == "generic" and ex_key and ex_key.lower() != "generic") else platform_label

    return {
        "url": url,
        "id": str(info.get("id") or uuid.uuid4().hex[:10]),
        "title": str(info.get("title") or "Untitled Media"),
        "uploader": str(info.get("uploader") or info.get("channel") or "Unknown Creator"),
        "platform": platform,
        "platform_label": final_label,
        "duration": duration,
        "thumbnail": info.get("thumbnail") or None,
        "upload_date": info.get("upload_date") or None,
        "view_count": info.get("view_count"),
        "like_count": info.get("like_count"),
        "description": (info.get("description") or "")[:400] or None,
        "is_live": bool(info.get("is_live", False)),
        "is_audio_only": is_audio_only,
        "is_sample": False,
        "formats": [],
        "quality_presets": presets,
        "chapters": chapters,
        "subtitles": subs,
    }


def _build_format_selector(mode: str, container: str, quality: str, fallback: bool) -> str:
    """Portrait-aware, container-safe format selector (handles both 1280x720 and 720x1280 vertical clips!)."""
    q_int = int(quality) if quality.isdigit() else 0
    if q_int > 0:
        # Match EITHER landscape height<=Q OR vertical portrait width<=Q
        vf_h = f"[height<={q_int}]"
        vf_w = f"[width<={q_int}]"
    else:
        vf_h = ""
        vf_w = ""

    if mode == "audio":
        return "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best" if fallback else "bestaudio/best"

    if mode == "video_only":
        if fallback:
            return "bestvideo/best"
        pref = "webm" if container == "webm" else "mp4"
        if q_int > 0:
            return (
                f"bestvideo{vf_h}[ext={pref}]/bestvideo{vf_w}[ext={pref}]/"
                f"bestvideo{vf_h}/bestvideo{vf_w}/best{vf_h}/best{vf_w}/bestvideo/best"
            )
        return f"bestvideo[ext={pref}]/bestvideo/best"

    if mode == "gif":
        if fallback:
            return "best[height<=720]/best[width<=720]/bestvideo+bestaudio/best"
        return (
            "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[width<=720][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[height<=720]+bestaudio/best[height<=720]/best[width<=720]/bestvideo+bestaudio/best"
        )

    # mode == "video"
    if fallback:
        if q_int > 0:
            return f"best{vf_h}[ext=mp4]/best{vf_w}[ext=mp4]/bestvideo{vf_h}+bestaudio/bestvideo{vf_w}+bestaudio/bestvideo+bestaudio/best"
        return "best[ext=mp4]/bestvideo+bestaudio/best"

    if container == "webm":
        if q_int > 0:
            return (
                f"bestvideo{vf_h}[ext=webm]+bestaudio[ext=webm]/"
                f"bestvideo{vf_w}[ext=webm]+bestaudio[ext=webm]/"
                f"bestvideo{vf_h}+bestaudio/bestvideo{vf_w}+bestaudio/best{vf_h}/best{vf_w}/bestvideo+bestaudio/best"
            )
        return "bestvideo[ext=webm]+bestaudio[ext=webm]/bestvideo+bestaudio/best"

    if container == "mp4":
        if q_int > 0:
            return (
                f"bestvideo{vf_h}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo{vf_w}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo{vf_h}[ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo{vf_w}[ext=mp4]+bestaudio[ext=m4a]/"
                f"best{vf_h}[ext=mp4]/best{vf_w}[ext=mp4]/"
                f"bestvideo{vf_h}+bestaudio/bestvideo{vf_w}+bestaudio/bestvideo+bestaudio/best"
            )
        return "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/bestvideo+bestaudio/best"

    if q_int > 0:
        return f"bestvideo{vf_h}+bestaudio/bestvideo{vf_w}+bestaudio/best{vf_h}/best{vf_w}/bestvideo+bestaudio/best"
    return "bestvideo+bestaudio/best"


def _is_dns_error(raw: str) -> bool:
    low = (raw or "").lower()
    return any(k in low for k in (
        "errno 7", "no address associated", "name or service not known",
        "temporary failure in name resolution", "nodename nor servname",
        "getaddrinfo failed",
    ))


def _friendly_error(raw: str) -> str:
    clean = ANSI_RE.sub("", raw or "Request failed")
    low = clean.lower()
    if _is_dns_error(clean):
        return ("Network/DNS problem: this phone could not resolve the site address. "
                "Check internet, VPN and Private DNS settings, then tap Retry.")
    if "403" in low:
        return "Site refused the download (403). Link may be expired or login-only. Copy a fresh public link and retry."
    if "404" in low:
        return "Link not found (404). It may be deleted or copied incomplete. Check the link and retry."
    if "requested format" in low or "format is not available" in low:
        return "Chosen quality is not available for this link. Retry with Best or a lower quality."
    if any(k in low for k in ("timed out", "timeout", "connection reset", "errno 103", "errno 104", "broken pipe")):
        return "Network connection dropped or timed out. Check internet/VPN, then tap Retry."
    if "drm" in low:
        return "This media is DRM-protected. ClipDock only downloads publicly accessible, non-DRM media."
    if any(k in low for k in ("not a bot", "confirm you're not a bot", "confirm you are not a bot")):
        return "YouTube asked for bot verification on this network/IP. Switch Wi-Fi/Mobile Data or toggle VPN, then tap Retry."
    if any(k in low for k in ("sign in", "logged-in", "login required", "private account", "private post", "cookies")):
        return "This link requires sign-in or is private. Only publicly accessible links (or your signed-in Telegram chats) are supported."
    if any(k in low for k in ("no space left", "errno 28", "enospc", "disk full")):
        return "Not enough free storage on this phone to save the download. Free up space and retry."
    if any(k in low for k in ("ffmpeg", "mux", "postprocessing", "merger", "moov atom")):
        return "Could not merge video and audio streams on device. Retry or choose another format."
    if any(k in low for k in ("410", "expired", "url has expired", "signature expired")):
        return "Download link expired. Copy a fresh link and tap Retry."
    if "unsupported url" in low or "no video formats" in low:
        return "No downloadable public media was found at this URL."
    return clean.replace("ERROR:", "").strip()[:220]


def _handle_prewarm(req: dict[str, Any]) -> None:
    req_id = req["req_id"]
    url = req["url"]
    platform = req.get("platform", "generic")
    try:
        if is_telegram_url(url):
            with _TG_LOCK:
                meta = _TG_MANAGER.inspect_link(url)
            emit({"req_id": req_id, "type": "done", "result": {"warmed": True, "title": meta.get("title", "")}})
            return
        info = _extract_info_cached(url, platform, force_refresh=False)
        emit({"req_id": req_id, "type": "done", "result": {"warmed": True, "title": str(info.get("title") or "")}})
    except Exception as exc:
        emit({"req_id": req_id, "type": "done", "result": {"warmed": False, "reason": str(exc)[:120]}})


def _handle_inspect(req: dict[str, Any]) -> None:
    req_id = req["req_id"]
    url = req["url"]
    platform = req.get("platform", "generic")
    platform_label = req.get("platform_label", "Web Media")
    try:
        if is_telegram_url(url):
            with _TG_LOCK:
                tg_meta = _TG_MANAGER.inspect_link(url)
            res = {
                "url": tg_meta["url"],
                "id": tg_meta["id"],
                "title": tg_meta["title"],
                "uploader": tg_meta["uploader"],
                "platform": "telegram",
                "platform_label": tg_meta["platform_label"],
                "duration": float(tg_meta.get("duration") or 0.0),
                "thumbnail": tg_meta.get("thumbnail"),
                "upload_date": None,
                "view_count": None,
                "like_count": None,
                "description": f"Telegram {tg_meta.get('media_kind', 'file')} · {tg_meta.get('filename', '')}",
                "is_live": False,
                "is_audio_only": bool(tg_meta.get("is_audio_only")),
                "is_direct_file": bool(tg_meta.get("is_direct_file")),
                "is_sample": False,
                "formats": [],
                "quality_presets": [{
                    "quality": "best",
                    "label": f"Original ({str(tg_meta.get('ext') or 'FILE').upper()})",
                    "height": tg_meta.get("height"),
                    "fps": None,
                    "vcodec": tg_meta.get("media_kind", "file"),
                    "filesize": tg_meta.get("filesize"),
                }],
                "chapters": [],
                "subtitles": [],
                "filename": tg_meta.get("filename"),
                "ext": tg_meta.get("ext"),
            }
            emit({"req_id": req_id, "type": "done", "result": res})
            return

        info = _extract_info_cached(url, platform, force_refresh=False)
        res = _build_inspect_response(url, platform, platform_label, info)
        emit({"req_id": req_id, "type": "done", "result": res})
    except Exception as exc:
        emit({"req_id": req_id, "type": "error", "error": _friendly_error(str(exc))})


def _handle_download(req: dict[str, Any]) -> None:
    req_id = req["req_id"]
    job_id = req["job_id"]
    url = req["url"]
    work_dir = Path(req["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    mode = req.get("mode", "video")
    quality = str(req.get("quality", "best"))
    container = req.get("container", "mp4")
    sub_lang = req.get("sub_lang") or None
    trim_start = req.get("trim_start")
    trim_end = req.get("trim_end")
    platform = req.get("platform", "generic")
    use_aria2c = bool(req.get("use_aria2c", False))
    _CANCEL_FLAGS[job_id] = False

    try:
        # ---- Telegram Path (Public Embed OR Private/Large MTProto) ----
        if is_telegram_url(url) or platform == "telegram":
            emit({"req_id": req_id, "type": "progress", "progress": 2.0, "stage_label": "Connecting to Telegram"})

            def _tg_prog(pct: float, bps: float, done: int, total: int, eta: Optional[int]) -> None:
                emit({
                    "req_id": req_id,
                    "type": "progress",
                    "progress": round(min(99.0, pct), 1),
                    "speed_bps": bps,
                    "speed_text": format_speed(bps),
                    "downloaded_bytes": done,
                    "total_bytes": total,
                    "eta_seconds": eta,
                    "stage_label": "Downloading from Telegram",
                })

            with _TG_LOCK:
                tg_meta = _TG_MANAGER.download_link(
                    url,
                    work_dir,
                    on_progress=_tg_prog,
                    is_cancelled=lambda: _CANCEL_FLAGS.get(job_id, False),
                )
            if _CANCEL_FLAGS.get(job_id):
                raise JobCancelled()
            emit({
                "req_id": req_id,
                "type": "done",
                "result": {
                    "src_path": tg_meta["downloaded_path"],
                    "title": tg_meta.get("title") or "Telegram Media",
                    "uploader": tg_meta.get("uploader") or "Telegram",
                    "thumbnail": tg_meta.get("thumbnail") or "",
                    "duration": float(tg_meta.get("duration") or 0.0),
                    "filename": tg_meta.get("filename") or "",
                    "ext": tg_meta.get("ext") or "",
                    "is_direct_file": bool(tg_meta.get("is_direct_file")),
                    "media_kind": tg_meta.get("media_kind", "file"),
                },
            })
            return

        # ---- Standard / Social Media Path via Warm yt-dlp ----
        emit({"req_id": req_id, "type": "progress", "progress": 1.0, "stage_label": "Connecting to server…"})
        last_emit = [0.0]
        meta_emitted = [False]

        def emit_meta_once(meta_obj: Optional[dict[str, Any]]) -> None:
            if meta_emitted[0] or not meta_obj:
                return
            t = str(meta_obj.get("title") or "").strip()
            th = str(meta_obj.get("thumbnail") or "").strip()
            up = str(meta_obj.get("uploader") or meta_obj.get("channel") or "").strip()
            dur = float(meta_obj.get("duration") or 0.0)
            est_size = meta_obj.get("filesize") or meta_obj.get("filesize_approx") or 0
            if t or th:
                meta_emitted[0] = True
                emit({
                    "req_id": req_id,
                    "type": "meta",
                    "title": t,
                    "uploader": up,
                    "thumbnail": th,
                    "duration": dur,
                    "total_bytes": int(est_size) if est_size else None,
                })

        def progress_hook(d: dict[str, Any]) -> None:
            if _CANCEL_FLAGS.get(job_id):
                raise JobCancelled()
            if not meta_emitted[0]:
                emit_meta_once(d.get("info_dict"))
            st = d.get("status")
            now = time.monotonic()
            if st == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total else 0.0
                bps = d.get("speed") or 0.0
                eta = d.get("eta")
                if now - last_emit[0] >= 0.22 or pct >= 99.5:
                    last_emit[0] = now
                    emit({
                        "req_id": req_id,
                        "type": "progress",
                        "progress": round(min(99.5, pct), 1),
                        "speed_bps": float(bps) if bps else None,
                        "speed_text": format_speed(bps),
                        "downloaded_bytes": int(downloaded),
                        "total_bytes": int(total) if total else None,
                        "eta_seconds": int(eta) if eta is not None else None,
                        "stage_label": "Downloading stream",
                    })
            elif st == "finished":
                emit({
                    "req_id": req_id,
                    "type": "progress",
                    "progress": 99.5,
                    "speed_text": "",
                    "eta_seconds": 0,
                    "stage_label": "Merging streams",
                })

        def build_opts(
            fallback: bool,
            remote_trim: bool,
            allow_aria2c: bool,
            extra_ex_args: Optional[dict[str, Any]] = None,
            force_ipv4: bool = False,
        ) -> dict[str, Any]:
            opts = _base_ydl_opts(platform, extra_ex_args, force_ipv4=force_ipv4)
            opts["outtmpl"] = str(work_dir / "source.%(ext)s")
            opts["progress_hooks"] = [progress_hook]
            opts["format"] = _build_format_selector(mode, container, quality, fallback)

            if mode == "video" and container == "mp4":
                opts["merge_output_format"] = "mp4"
            elif mode == "video" and container == "mkv":
                opts["merge_output_format"] = "mkv"
            elif mode == "gif":
                opts["merge_output_format"] = "mkv"

            if sub_lang and mode == "video":
                opts["writesubtitles"] = True
                opts["writeautomaticsub"] = True
                opts["subtitleslangs"] = [sub_lang]
                opts["subtitlesformat"] = "srt/vtt/best"

            if remote_trim and trim_end is not None and float(trim_end) > float(trim_start or 0.0):
                opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [(float(trim_start or 0.0), float(trim_end))])
                opts["force_keyframes_at_cuts"] = True

            # Only route direct non-session CDNs to aria2c (never YouTube, Dailymotion, TikTok, Instagram, Facebook!)
            no_aria_platforms = ("youtube", "dailymotion", "tiktok", "instagram", "facebook")
            if (
                allow_aria2c
                and not fallback
                and not remote_trim
                and ARIA2C_BIN
                and os.path.exists(ARIA2C_BIN)
                and platform not in no_aria_platforms
                and not _is_tiktok_url(url, platform)
            ):
                args = ["-x", "16", "-s", "16", "-j", "16", "-k", "1M", "--file-allocation=none", "--continue=true", "--max-tries=5", "--retry-wait=2"]
                dns_servers = os.environ.get("CLIPDOCK_DNS_SERVERS", "").strip()
                if dns_servers:
                    # Android active-network DNS (respects VPN/Private DNS), no hardcoded public DNS.
                    args.append(f"--async-dns-server={dns_servers}")
                if CA_CERT and os.path.exists(CA_CERT):
                    args.insert(0, f"--ca-certificate={CA_CERT}")
                opts["external_downloader"] = {"default": ARIA2C_BIN}
                opts["external_downloader_args"] = {"aria2c": args}
            return opts

        has_remote_trim = bool(
            trim_end is not None and float(trim_end) > float(trim_start or 0.0) and float(req.get("duration_hint") or 0.0) > 120.0
        )

        # Reuse prewarmed/inspected info_dict in RAM -> near-instant start!
        cached_info: Optional[dict[str, Any]] = None
        if not sub_lang and not has_remote_trim:
            ev = None
            with _CACHE_LOCK:
                hit = _INFO_CACHE.get(url)
                if hit and (time.time() - hit[0]) <= INFO_CACHE_TTL:
                    cached_info = hit[1]
                else:
                    ev = _IN_FLIGHT.get(url)
            if cached_info is None and ev is not None:
                # Wait long enough for an in-flight QuickJS paste-prewarm to finish instead of running QuickJS twice
                ev.wait(timeout=28.0)
                with _CACHE_LOCK:
                    hit = _INFO_CACHE.get(url)
                    if hit and (time.time() - hit[0]) <= INFO_CACHE_TTL:
                        cached_info = hit[1]

        if cached_info is not None:
            emit_meta_once(cached_info)

        info: Optional[dict[str, Any]] = None
        applied_remote_trim = has_remote_trim
        primary_opts = build_opts(fallback=False, remote_trim=applied_remote_trim, allow_aria2c=use_aria2c, force_ipv4=False)

        def _is_transient_net_err(exc: Exception) -> bool:
            low = str(exc).lower()
            return any(k in low for k in (
                "errno 7", "no address associated", "temporary failure",
                "timed out", "timeout", "connection reset", "errno 103",
                "errno 104", "broken pipe", "ssl", "handshake", "transporterror",
            ))

        try:
            with yt_dlp.YoutubeDL(primary_opts) as ydl:
                if cached_info is not None:
                    info = ydl.process_ie_result(copy.deepcopy(cached_info), download=True)
                else:
                    info = ydl.extract_info(url, download=True)
        except Exception as first_err:
            if isinstance(first_err, JobCancelled) or _CANCEL_FLAGS.get(job_id):
                raise JobCancelled()
            with _CACHE_LOCK:
                _INFO_CACHE.pop(url, None)

            transient_first = _is_transient_net_err(first_err)
            if not transient_first:
                for leftover in work_dir.iterdir():
                    try:
                        leftover.unlink()
                    except Exception:
                        pass
            applied_remote_trim = False

            # Retry chain: preserve .part files on transient network blips; rotate YouTube fallback clients / IPv4 / TikTok hosts
            retry_configs: list[tuple[Optional[dict[str, Any]], bool, bool]] = []
            if transient_first:
                # 1st retry: keep exact format selector & .part file on IPv4 after brief backoff
                retry_configs.append((None, True, False))
            if _is_youtube_url(url, platform):
                for yt_fb in YOUTUBE_FALLBACK_ARGS:
                    retry_configs.append((yt_fb, False, False))
                    retry_configs.append((yt_fb, True, True))
            if _is_tiktok_url(url, platform):
                for tk in TIKTOK_FALLBACK_ARGS:
                    retry_configs.append((tk, False, True))
                    retry_configs.append((tk, True, True))
            retry_configs.append((None, True, True))
            retry_configs.append((None, False, True))

            last_retry_err: Exception = first_err
            for extra_ex, use_v4, use_fallback_fmt in retry_configs:
                if _CANCEL_FLAGS.get(job_id):
                    raise JobCancelled()
                if use_fallback_fmt:
                    # Refresh metadata/signed URL (fresh extract below) but keep
                    # .part/.ytdl so resume continues instead of restarting at zero.
                    for leftover in work_dir.iterdir():
                        if leftover.suffix in (".part", ".ytdl") or leftover.name.endswith(".part"):
                            continue
                        try:
                            leftover.unlink()
                        except Exception:
                            pass
                else:
                    time.sleep(2.0)
                retry_opts = build_opts(
                    fallback=use_fallback_fmt,
                    remote_trim=False,
                    allow_aria2c=False,
                    extra_ex_args=extra_ex,
                    force_ipv4=use_v4,
                )
                try:
                    with yt_dlp.YoutubeDL(retry_opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                    if info:
                        break
                except Exception as rerr:
                    if isinstance(rerr, JobCancelled) or _CANCEL_FLAGS.get(job_id):
                        raise JobCancelled()
                    last_retry_err = rerr
                    info = None
            if info is None:
                raise last_retry_err

        if info and info.get("_type") == "playlist" and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            if entries:
                info = entries[0]

        if info:
            with _CACHE_LOCK:
                _INFO_CACHE[url] = (time.time(), info)

        cands = [
            p for p in work_dir.iterdir()
            if p.is_file() and p.stat().st_size > 0 and p.suffix.lstrip(".").lower() not in ("part", "ytdl", "json", "jpg", "webp", "png", "srt", "vtt", "aria2")
        ]
        if not cands:
            # Handle photo-only posts (e.g. TikTok photo slideshow or image posts) gracefully instead of failing!
            img_cands = [
                p for p in work_dir.iterdir()
                if p.is_file() and p.stat().st_size > 0 and p.suffix.lstrip(".").lower() in ("jpg", "jpeg", "png", "webp")
            ]
            if img_cands:
                cands = img_cands
            else:
                raise RuntimeError("No downloadable media stream was produced.")

        src = max(cands, key=lambda p: p.stat().st_size)
        emit({
            "req_id": req_id,
            "type": "done",
            "result": {
                "src_path": str(src),
                "title": str((info or {}).get("title") or ""),
                "uploader": str((info or {}).get("uploader") or (info or {}).get("channel") or ""),
                "thumbnail": str((info or {}).get("thumbnail") or ""),
                "duration": float((info or {}).get("duration") or 0.0),
                "applied_remote_trim": applied_remote_trim,
            },
        })
    except JobCancelled:
        emit({"req_id": req_id, "type": "cancelled"})
    except Exception as exc:
        emit({"req_id": req_id, "type": "error", "error": _friendly_error(str(exc))})
    finally:
        _CANCEL_FLAGS.pop(job_id, None)


def _handle_telegram_rpc(req: dict[str, Any]) -> None:
    req_id = req["req_id"]
    cmd = req["cmd"]
    try:
        with _TG_LOCK:
            if cmd == "tg_status":
                res = _TG_MANAGER.get_status()
            elif cmd == "tg_send_code":
                res = _TG_MANAGER.send_code(int(req["api_id"]), str(req["api_hash"]), str(req["phone"]))
            elif cmd == "tg_verify_code":
                res = _TG_MANAGER.verify_code(str(req["code"]))
            elif cmd == "tg_verify_2fa":
                res = _TG_MANAGER.verify_2fa(str(req["password"]))
            elif cmd == "tg_qr_start":
                res = _TG_MANAGER.qr_login_start(int(req.get("api_id") or 0), str(req.get("api_hash") or ""))
            elif cmd == "tg_qr_wait":
                res = _TG_MANAGER.qr_login_wait()
            elif cmd == "tg_logout":
                res = _TG_MANAGER.logout()
            else:
                raise ValueError(f"Unknown Telegram command: {cmd}")
        emit({"req_id": req_id, "type": "done", "result": res})
    except Exception as exc:
        emit({"req_id": req_id, "type": "error", "error": str(exc)[:240]})


def _prewarm_yt_ejs_cache_if_cold() -> None:
    """Silently build YouTube's preprocessed EJS player cache once every 6h if cold, so Video #1 starts fast."""
    if not CACHE_DIR or not _js_runtimes():
        return
    try:
        cs_dir = Path(CACHE_DIR) / "challenge-solver"
        if cs_dir.is_dir():
            now = time.time()
            for p in cs_dir.iterdir():
                if p.is_file() and "player" in p.name and p.stat().st_size > 1024 and (now - p.stat().st_mtime) < 21600:
                    return
        time.sleep(1.5)
        with _CACHE_LOCK:
            if _IN_FLIGHT or _INFO_CACHE:
                return
        opts = _base_ydl_opts("youtube")
        opts["socket_timeout"] = 8
        opts["retries"] = 1
        opts["extractor_retries"] = 1
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info("https://www.youtube.com/watch?v=jNQXAC9IVRw", download=False)
    except Exception:
        pass


def main() -> None:
    emit({
        "type": "ready",
        "yt_dlp_version": getattr(yt_dlp.version, "__version__", "unknown"),
        "telethon_available": _TG_MANAGER.is_telethon_available(),
        "telethon_error": telethon_import_error() or "",
    })
    threading.Thread(target=_prewarm_yt_ejs_cache_if_cold, name="yt-ejs-prewarm", daemon=True).start()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        cmd = req.get("cmd")
        if cmd == "shutdown":
            break
        elif cmd == "cancel":
            jid = req.get("job_id")
            if jid:
                _CANCEL_FLAGS[jid] = True
        elif cmd == "prewarm":
            _EXECUTOR.submit(_handle_prewarm, req)
        elif cmd == "inspect":
            _EXECUTOR.submit(_handle_inspect, req)
        elif cmd == "download":
            _EXECUTOR.submit(_handle_download, req)
        elif cmd and cmd.startswith("tg_"):
            _EXECUTOR.submit(_handle_telegram_rpc, req)

    _EXECUTOR.shutdown(wait=False)


if __name__ == "__main__":
    main()
