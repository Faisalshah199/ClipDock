"""Exhaustive end-to-end test matrix for ClipDock across live social platforms and all export combinations."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

from engine import MediaEngine
from models import DOWNLOADS_DIR, DownloadRequest, JobStatus, MediaMode
from utils import validate_url


def ffprobe_info(path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height:format=format_name,duration,size",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, f"ffprobe failed on {path}: {res.stderr}"
    return json.loads(res.stdout)


async def wait_job(engine: MediaEngine, job_id: str, timeout: float = 120.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = {j.job_id: j for j in engine.list_jobs()}
        job = jobs[job_id]
        if job.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            return job
        await asyncio.sleep(0.3)
    raise TimeoutError(f"Job {job_id} timed out")


async def run_all_tests() -> int:
    engine = MediaEngine(max_concurrent=3)
    engine.attach_loop(asyncio.get_running_loop())

    passed = 0
    failed = 0

    def record(ok: bool, name: str, detail: str = ""):
        nonlocal passed, failed
        if ok:
            passed += 1
            status = "PASS"
        else:
            failed += 1
            status = "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)

    # ------------------------------------------------------------------
    # 1. URL Extraction, Schemeless Normalization & SSRF Security
    # ------------------------------------------------------------------
    try:
        assert validate_url("youtu.be/dQw4w9WgXcQ") == "https://youtu.be/dQw4w9WgXcQ"
        assert (
            validate_url("Check out this video! https://www.youtube.com/watch?v=dQw4w9WgXcQ #music")
            == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        )
        assert validate_url("sample://prism-reel") == "sample://prism-reel"
        for bad in ("http://127.0.0.1:8000", "http://localhost:8000", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "http://192.168.1.1"):
            try:
                validate_url(bad)
                raise AssertionError(f"SSRF URL not rejected: {bad}")
            except ValueError:
                pass
        record(True, "URL Normalization & SSRF Protection", "schemeless + share-text + private/loopback IPs blocked")
    except Exception as e:
        record(False, "URL Normalization & SSRF Protection", str(e))

    # ------------------------------------------------------------------
    # 2. Live External Platform Inspection Matrix
    # ------------------------------------------------------------------
    live_inspect_cases = [
        ("YouTube Standard 4K", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", True),
        ("YouTube Schemeless youtu.be", "youtu.be/dQw4w9WgXcQ", True),
        ("YouTube Share-Text Short", "Look at this: https://www.youtube.com/shorts/dQw4w9WgXcQ amazing!", True),
        ("SoundCloud Audio Track", "https://soundcloud.com/forss/flickermood", True),
        ("Dailymotion Video", "https://www.dailymotion.com/video/x84sh87", True),
        ("Archive.org Open Movie", "https://archive.org/details/ElephantsDream", True),
        ("Vimeo Auth-Wall Clean Handling", "https://vimeo.com/76979871", False),
    ]

    for label, url, expect_ok in live_inspect_cases:
        try:
            meta = await engine.inspect_url(url)
            detail = f"title={meta.title[:34]!r} dur={meta.duration:.1f}s presets={len(meta.quality_presets)} audio_only={meta.is_audio_only}"
            record(True, f"Inspect: {label}", detail)
        except Exception as e:
            if not expect_ok and any(k in str(e).lower() for k in ("sign-in", "private", "publicly")):
                record(True, f"Inspect: {label}", f"Clean auth-gate notice: {str(e)[:80]}")
            else:
                record(False, f"Inspect: {label}", str(e)[:140])

    # ------------------------------------------------------------------
    # 3. Real Live Download Combinations (YouTube, SoundCloud, Dailymotion)
    # ------------------------------------------------------------------
    created_item_ids: list[str] = []

    live_download_cases = [
        (
            "YouTube 720p MP4 Trimmed (0s-6s)",
            DownloadRequest(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                mode=MediaMode.VIDEO,
                quality="720",
                container="mp4",
                trim_start=0.0,
                trim_end=6.0,
                duration_hint=213.0,
            ),
            {"ext": "mp4", "video": True, "audio": True, "dur_range": (4.0, 9.0)},
        ),
        (
            "YouTube 480p MKV Trimmed (10s-15s + Loudnorm)",
            DownloadRequest(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                mode=MediaMode.VIDEO,
                quality="480",
                container="mkv",
                trim_start=10.0,
                trim_end=15.0,
                normalize_audio=True,
                duration_hint=213.0,
            ),
            {"ext": "mkv", "video": True, "audio": True, "dur_range": (3.0, 9.0)},
        ),
        (
            "YouTube Audio MP3 (192k + Cover Art + Metadata + Trim)",
            DownloadRequest(
                url="youtu.be/dQw4w9WgXcQ",
                mode=MediaMode.AUDIO,
                container="mp3",
                audio_bitrate="192",
                trim_start=0.0,
                trim_end=6.0,
                embed_metadata=True,
                embed_thumbnail=True,
                duration_hint=213.0,
            ),
            {"ext": "mp3", "audio": True, "dur_range": (4.0, 9.0)},
        ),
        (
            "YouTube Audio M4A (256k + Trim 5s-11s)",
            DownloadRequest(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                mode=MediaMode.AUDIO,
                container="m4a",
                audio_bitrate="256",
                trim_start=5.0,
                trim_end=11.0,
                duration_hint=213.0,
            ),
            {"ext": "m4a", "audio": True, "dur_range": (4.0, 9.0)},
        ),
        (
            "YouTube Two-Pass GIF (15fps 360px Trim 2s-6s)",
            DownloadRequest(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                mode=MediaMode.GIF,
                container="gif",
                gif_fps=15,
                gif_width=360,
                trim_start=2.0,
                trim_end=6.0,
                duration_hint=213.0,
            ),
            {"ext": "gif", "is_gif": True},
        ),
        (
            "YouTube Mute Video WebM (360p Trim 0s-4s)",
            DownloadRequest(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                mode=MediaMode.VIDEO_ONLY,
                quality="360",
                container="webm",
                trim_start=0.0,
                trim_end=4.0,
                duration_hint=213.0,
            ),
            {"ext": "webm", "video": True, "audio": False},
        ),
        (
            "SoundCloud Audio MP3 (Trimmed 0s-8s)",
            DownloadRequest(
                url="https://soundcloud.com/forss/flickermood",
                mode=MediaMode.AUDIO,
                container="mp3",
                audio_bitrate="192",
                trim_start=0.0,
                trim_end=8.0,
                duration_hint=213.0,
            ),
            {"ext": "mp3", "audio": True, "dur_range": (6.0, 10.0)},
        ),
        (
            "SoundCloud Audio OPUS (128k Trimmed 0s-6s)",
            DownloadRequest(
                url="https://soundcloud.com/forss/flickermood",
                mode=MediaMode.AUDIO,
                container="opus",
                audio_bitrate="128",
                trim_start=0.0,
                trim_end=6.0,
                duration_hint=213.0,
            ),
            {"ext": "opus", "audio": True, "dur_range": (4.0, 8.0)},
        ),
        (
            "SoundCloud Graceful Audio Fallback in Video Mode",
            DownloadRequest(
                url="https://soundcloud.com/forss/flickermood",
                mode=MediaMode.VIDEO,
                container="mp4",
                trim_start=0.0,
                trim_end=5.0,
                duration_hint=213.0,
            ),
            {"ext": "mp3", "audio": True},
        ),
        (
            "Dailymotion MP4 (Trimmed 0s-5s)",
            DownloadRequest(
                url="https://www.dailymotion.com/video/x84sh87",
                mode=MediaMode.VIDEO,
                quality="480",
                container="mp4",
                trim_start=0.0,
                trim_end=5.0,
                duration_hint=25.0,
            ),
            {"ext": "mp4", "video": True, "audio": True, "dur_range": (3.0, 7.0)},
        ),
    ]

    # ------------------------------------------------------------------
    # 4. Complete Remaining Container/Option Matrix on Studio Samples
    # ------------------------------------------------------------------
    sample_matrix_cases = [
        (
            "Sample Video MP4 (1080p Full)",
            DownloadRequest(url="sample://prism-reel", mode=MediaMode.VIDEO, quality="1080", container="mp4"),
            {"ext": "mp4", "video": True, "audio": True, "dur_range": (17.0, 19.0)},
        ),
        (
            "Sample Video MKV (720p + Custom Template)",
            DownloadRequest(
                url="sample://prism-reel",
                mode=MediaMode.VIDEO,
                quality="720",
                container="mkv",
                trim_start=0.0,
                trim_end=4.0,
                filename_template="{uploader} - {title} [{resolution}]",
            ),
            {"ext": "mkv", "video": True, "audio": True, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Video WebM (480p + Loudnorm)",
            DownloadRequest(
                url="sample://prism-reel",
                mode=MediaMode.VIDEO,
                quality="480",
                container="webm",
                trim_start=2.0,
                trim_end=6.0,
                normalize_audio=True,
            ),
            {"ext": "webm", "video": True, "audio": True, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Audio FLAC (Lossless)",
            DownloadRequest(url="sample://tape-groove", mode=MediaMode.AUDIO, container="flac", trim_start=0.0, trim_end=4.0),
            {"ext": "flac", "audio": True, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Audio WAV (PCM)",
            DownloadRequest(url="sample://tape-groove", mode=MediaMode.AUDIO, container="wav", trim_start=0.0, trim_end=4.0),
            {"ext": "wav", "audio": True, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Audio MP3 (320k + Loudnorm)",
            DownloadRequest(
                url="sample://tape-groove",
                mode=MediaMode.AUDIO,
                container="mp3",
                audio_bitrate="320",
                normalize_audio=True,
                trim_start=4.0,
                trim_end=8.0,
            ),
            {"ext": "mp3", "audio": True, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Mute Video MP4",
            DownloadRequest(url="sample://prism-reel", mode=MediaMode.VIDEO_ONLY, quality="480", container="mp4", trim_start=0.0, trim_end=4.0),
            {"ext": "mp4", "video": True, "audio": False, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample Mute Video MKV",
            DownloadRequest(url="sample://prism-reel", mode=MediaMode.VIDEO_ONLY, quality="360", container="mkv", trim_start=0.0, trim_end=4.0),
            {"ext": "mkv", "video": True, "audio": False, "dur_range": (3.0, 5.0)},
        ),
        (
            "Sample GIF (24fps 480px Trimmed 6s-10s)",
            DownloadRequest(url="sample://prism-reel", mode=MediaMode.GIF, container="gif", gif_fps=24, gif_width=480, trim_start=6.0, trim_end=10.0),
            {"ext": "gif", "is_gif": True},
        ),
    ]

    for label, req, expect in [*live_download_cases, *sample_matrix_cases]:
        try:
            job = await engine.enqueue(req)
            done = await wait_job(engine, job.job_id, timeout=120.0)
            if done.status != JobStatus.COMPLETED:
                raise RuntimeError(f"status={done.status.value} error={done.error}")
            assert done.filename, "No filename returned"
            fpath = DOWNLOADS_DIR / done.filename
            assert fpath.exists() and fpath.stat().st_size > 1000, f"Output file invalid: {fpath}"
            created_item_ids.append(done.job_id)

            actual_ext = fpath.suffix.lstrip(".").lower()
            assert actual_ext == expect["ext"], f"Expected .{expect['ext']}, got .{actual_ext}"

            if expect.get("is_gif"):
                hdr = fpath.read_bytes()[:6]
                assert hdr in (b"GIF89a", b"GIF87a"), f"Not a valid GIF header: {hdr!r}"
                record(True, f"Download: {label}", f"{done.filename} ({fpath.stat().st_size // 1024} KB, {hdr.decode()})")
            else:
                info = ffprobe_info(fpath)
                streams = info.get("streams") or []
                types = {s.get("codec_type") for s in streams}
                if expect.get("video") is True:
                    assert "video" in types, f"Missing video stream in {types}"
                if expect.get("audio") is True:
                    assert "audio" in types, f"Missing audio stream in {types}"
                if expect.get("audio") is False:
                    assert "audio" not in types, f"Expected muted video but found audio stream!"
                dur = float((info.get("format") or {}).get("duration") or 0.0)
                if "dur_range" in expect:
                    lo, hi = expect["dur_range"]
                    assert lo <= dur <= hi, f"Trimmed duration {dur:.2f}s outside [{lo}, {hi}]"
                record(
                    True,
                    f"Download: {label}",
                    f"{done.filename} ({fpath.stat().st_size // 1024} KB, {dur:.1f}s, streams={sorted(types)})",
                )
        except Exception as e:
            record(False, f"Download: {label}", str(e)[:180])

    # Clean up test artifacts from Vault
    for item_id in created_item_ids:
        engine.delete_library_item(item_id)

    print(f"\n=== SUMMARY: {passed} PASSED, {failed} FAILED ===", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run_all_tests()))
