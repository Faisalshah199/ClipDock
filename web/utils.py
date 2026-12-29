"""Utility helpers: platform detection, URL validation, filename sanitization, and studio sample generator."""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from models import SAMPLES_DIR, THUMBS_DIR

_SAMPLE_LOCK = threading.Lock()

PLATFORM_PATTERNS: list[tuple[str, str, list[str]]] = [
    ("youtube", "YouTube", ["youtube.com", "youtu.be", "youtube-nocookie.com", "music.youtube.com"]),
    ("tiktok", "TikTok", ["tiktok.com", "vm.tiktok.com", "vt.tiktok.com"]),
    ("instagram", "Instagram", ["instagram.com", "instagr.am"]),
    ("twitter", "X / Twitter", ["twitter.com", "x.com", "t.co", "fxtwitter.com", "vxtwitter.com"]),
    ("telegram", "Telegram", ["t.me", "telegram.me", "telegram.dog"]),
    ("reddit", "Reddit", ["reddit.com", "redd.it", "v.redd.it"]),
    ("vimeo", "Vimeo", ["vimeo.com", "player.vimeo.com"]),
    ("soundcloud", "SoundCloud", ["soundcloud.com", "snd.sc"]),
    ("twitch", "Twitch", ["twitch.tv", "clips.twitch.tv"]),
    ("facebook", "Facebook", ["facebook.com", "fb.watch", "fb.com"]),
    ("pinterest", "Pinterest", ["pinterest.com", "pin.it"]),
    ("dailymotion", "Dailymotion", ["dailymotion.com", "dai.ly"]),
    ("bandcamp", "Bandcamp", ["bandcamp.com"]),
    ("bluesky", "Bluesky", ["bsky.app"]),
    ("threads", "Threads", ["threads.net"]),
]

DIRECT_FILE_EXTS: set[str] = {
    "apk", "xapk", "apks", "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz",
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "epub", "odt", "rtf",
    "exe", "msi", "dmg", "pkg", "deb", "rpm", "appimage", "iso", "img", "bin",
    "mp4", "mkv", "webm", "mov", "avi", "mp3", "m4a", "flac", "wav", "ogg", "opus",
    "png", "jpg", "jpeg", "webp", "gif", "svg", "csv", "json", "txt", "xml", "torrent",
}


STUDIO_SAMPLES: dict[str, dict] = {
    "sample://prism-reel": {
        "id": "prism-reel",
        "title": "Kinetic Color Study — 1080p Studio Reel",
        "uploader": "ClipDock Studio Lab",
        "platform": "sample",
        "platform_label": "Studio Sample",
        "duration": 18.0,
        "upload_date": "20261220",
        "view_count": 48200,
        "like_count": 3910,
        "description": "High-contrast procedural test reel with stereo harmonic soundtrack and 3 chapter markers. Ideal for testing timeline trimming, GIF conversion, audio extraction, and frame snapshots.",
        "chapters": [
            {"title": "Intro Signal", "start_time": 0.0, "end_time": 6.0},
            {"title": "Harmonic Sweep", "start_time": 6.0, "end_time": 12.0},
            {"title": "Final Cadence", "start_time": 12.0, "end_time": 18.0},
        ],
    },
    "sample://tape-groove": {
        "id": "tape-groove",
        "title": "Warm Analog Tape Loop — Stereo Session",
        "uploader": "ClipDock Audio Lab",
        "platform": "sample",
        "platform_label": "Studio Sample",
        "duration": 16.0,
        "upload_date": "20261218",
        "view_count": 21400,
        "like_count": 1840,
        "description": "Synthesized stereo chord progression with crisp percussive transients. Great for testing MP3/FLAC audio extraction, loudness normalization, and the live frequency spectrum player.",
        "chapters": [
            {"title": "Chord Entry", "start_time": 0.0, "end_time": 8.0},
            {"title": "Harmonic Bridge", "start_time": 8.0, "end_time": 16.0},
        ],
    },
}


def looks_like_direct_file_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        for _, _, domains in PLATFORM_PATTERNS:
            if any(host == d or host.endswith("." + d) for d in domains):
                return False
        seg = (parsed.path or "").rsplit("/", 1)[-1].lower()
        if "." not in seg:
            return False
        return seg.rsplit(".", 1)[-1] in DIRECT_FILE_EXTS
    except Exception:
        return False


def detect_platform(url: str) -> tuple[str, str]:
    """Return (platform_key, human_label) based on URL hostname."""
    if url.startswith("sample://"):
        return ("sample", "Studio Sample")
    if url.lower().startswith("tg://"):
        return ("telegram", "Telegram")
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host.startswith("m."):
            host = host[2:]
        for key, label, domains in PLATFORM_PATTERNS:
            for d in domains:
                if host == d or host.endswith("." + d):
                    return (key, label)
    except Exception:
        pass
    if looks_like_direct_file_url(url):
        return ("file", "Direct File")
    return ("generic", "Web Media")


def extract_url_from_text(raw: str) -> str:
    """Extract a clean URL from raw input or mobile share-sheet text."""
    text = (raw or "").strip()
    if not text:
        return ""
    if text in STUDIO_SAMPLES:
        return text
    # Match explicit http(s)://, tg://, or sample:// URL inside arbitrary share text
    m = re.search(r"((?:https?|tg|sample)://[^\s<>\"']+)", text, re.IGNORECASE)
    if m:
        return m.group(1).rstrip(".,);]>\"'")
    # Support schemeless domain URLs like youtube.com/watch?v=... or t.me/...
    token = text.split()[0].rstrip(".,);]>\"'")
    if "." in token and not token.startswith(("http://", "https://", "tg://", "file://", "ftp://")):
        return f"https://{token}"
    return token


def validate_url(url: str) -> str:
    """Validate that URL is either an allowed studio sample or a safe public http(s)/tg URL."""
    cleaned = extract_url_from_text(url)
    if not cleaned:
        raise ValueError("Please enter a media or file URL.")

    if cleaned in STUDIO_SAMPLES:
        return cleaned

    parsed = urlparse(cleaned)
    if parsed.scheme == "tg":
        return cleaned
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http://, https://, and tg:// URLs are supported.")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL is missing a valid hostname.")

    lower_host = hostname.lower()
    if (
        lower_host in ("localhost", "localhost.localdomain", "metadata.google.internal", "metadata")
        or lower_host.endswith((".local", ".internal", ".localhost"))
    ):
        raise ValueError("Local and private network addresses cannot be fetched.")

    # Reject literal private, loopback, link-local, multicast, or reserved IP addresses (SSRF protection).
    try:
        literal_ip = ipaddress.ip_address(lower_host.strip("[]"))
        if (
            literal_ip.is_private
            or literal_ip.is_loopback
            or literal_ip.is_link_local
            or literal_ip.is_multicast
            or literal_ip.is_reserved
            or literal_ip.is_unspecified
        ):
            raise ValueError("Private or internal IP addresses cannot be fetched.")
    except ValueError as exc:
        if "Private or internal IP" in str(exc):
            raise
        # Hostname is a domain name (not a literal IP); check only explicit loopback DNS rebinding
        try:
            addr_infos = socket.getaddrinfo(hostname, None)
            for info in addr_infos:
                ip_obj = ipaddress.ip_address(info[4][0])
                if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
                    raise ValueError("Target resolves to a loopback or link-local address.")
        except socket.gaierror:
            pass

    return cleaned


def sanitize_filename(name: str, max_length: int = 96) -> str:
    """Produce a safe cross-platform filename stem without path traversal characters."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name or "media")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = "clipdock_media"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" ._-")
    return cleaned


def render_filename_template(
    template: str,
    title: str,
    uploader: str = "",
    resolution: str = "",
    upload_date: str = "",
) -> str:
    """Render a user filename template safely."""
    tpl = (template or "{title}").strip() or "{title}"
    replacements = {
        "{title}": title or "media",
        "{uploader}": uploader or "creator",
        "{resolution}": resolution or "best",
        "{date}": upload_date or "undated",
    }
    out = tpl
    for k, v in replacements.items():
        out = out.replace(k, str(v))
    return sanitize_filename(out)


def format_bytes(num_bytes: Optional[int | float]) -> str:
    if num_bytes is None or num_bytes <= 0:
        return "—"
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(num_bytes)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def format_speed(bps: Optional[float]) -> str:
    if bps is None or bps <= 0:
        return ""
    return f"{format_bytes(bps)}/s"


def ensure_studio_sample(sample_url: str) -> tuple[Path, Path]:
    """Generate (or return cached) real procedural MP4 + thumbnail JPG for interactive studio demo clips."""
    meta = STUDIO_SAMPLES[sample_url]
    sample_id = meta["id"]
    video_path = SAMPLES_DIR / f"{sample_id}.mp4"
    thumb_path = THUMBS_DIR / f"sample_{sample_id}.jpg"

    if video_path.exists() and thumb_path.exists():
        return video_path, thumb_path

    with _SAMPLE_LOCK:
        if not video_path.exists():
            duration = int(meta["duration"])
            if sample_id == "prism-reel":
                vf = (
                    "geq="
                    "r='128+110*sin(2*PI*(X/W*1.6+T*0.42))+25*cos(2*PI*(Y/H*1.2-T*0.25))':"
                    "g='92+88*sin(2*PI*(X/W*1.1-T*0.30)+1.2)+28*sin(2*PI*(Y/H*1.5+T*0.18))':"
                    "b='78+82*cos(2*PI*(X/W*0.9+Y/H*0.9+T*0.22))',"
                    "scale=1280:720:flags=bicubic,"
                    "drawbox=x=56:y=56:w=iw-112:h=ih-112:color=white@0.14:t=2,"
                    "drawbox=x=56:y=ih-128:w=iw-112:h=6:color=white@0.2:t=fill"
                )
                af = (
                    "aevalsrc="
                    "'0.22*sin(2*PI*220*t)+0.16*sin(2*PI*330*t)*(0.5+0.5*sin(2*PI*0.25*t))"
                    "+0.12*sin(2*PI*440*t)*exp(-2*mod(t,1.5))|"
                    "0.22*sin(2*PI*221*t)+0.16*sin(2*PI*277.18*t)*(0.5+0.5*cos(2*PI*0.25*t))"
                    "+0.12*sin(2*PI*554.37*t)*exp(-2*mod(t+0.75,1.5))'"
                    f":s=44100:d={duration}"
                )
            else:
                vf = (
                    "geq="
                    "r='36+180*pow(max(0,1-abs(Y/H-0.5-0.22*sin(2*PI*(X/W*2.2+T*0.55)))*7),2)+30*sin(2*PI*(X/W+T*0.2))':"
                    "g='28+110*pow(max(0,1-abs(Y/H-0.5-0.18*cos(2*PI*(X/W*1.8-T*0.40)))*7),2)+18*cos(2*PI*(Y/H+T*0.15))':"
                    "b='24+65*pow(max(0,1-abs(Y/H-0.5-0.15*sin(2*PI*(X/W*3.0+T*0.7)))*8),2)',"
                    "scale=1280:720:flags=bicubic,"
                    "drawbox=x=48:y=48:w=iw-96:h=ih-96:color=white@0.12:t=2"
                )
                af = (
                    "aevalsrc="
                    "'0.20*sin(2*PI*196*t)+0.16*sin(2*PI*246.94*t)+0.14*sin(2*PI*293.66*t)*(0.6+0.4*sin(2*PI*0.5*t))"
                    "+0.10*sin(2*PI*392*t)*exp(-3*mod(t,1.0))|"
                    "0.20*sin(2*PI*196.6*t)+0.16*sin(2*PI*293.66*t)+0.14*sin(2*PI*369.99*t)*(0.6+0.4*cos(2*PI*0.5*t))"
                    "+0.10*sin(2*PI*493.88*t)*exp(-3*mod(t+0.5,1.0))'"
                    f":s=44100:d={duration}"
                )

            tmp_video = SAMPLES_DIR / f".{sample_id}.tmp.mp4"
            cmd = [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c=#181816:s=480x270:r=24:d={duration}",
                "-f",
                "lavfi",
                "-i",
                af,
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(tmp_video),
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            tmp_video.replace(video_path)

        if not thumb_path.exists():
            tmp_thumb = THUMBS_DIR / f".sample_{sample_id}.tmp.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    "2.5",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                    "-q:v",
                    "3",
                    str(tmp_thumb),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            tmp_thumb.replace(thumb_path)

    return video_path, thumb_path
