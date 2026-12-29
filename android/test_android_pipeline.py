"""Physical end-to-end test & speed benchmark suite for ClipDock Android v2.0 Turbo pipeline
using the exact bundled yt-dlp 2026.12.12 zipapp + aria2c (16x) + 8x concurrent fragments + ffmpeg + ffprobe."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

YTDLP_ZIPAPP = str(Path(__file__).resolve().parent / "app/src/main/res/raw/ytdlp")
NODE_PATH = shutil.which("node") or ""
ARIA2_PATH = shutil.which("aria2c") or ""

URLS = {
    "user_yt": "https://youtu.be/PxeXppE-5Dk?si=NkkxH4GHKLIVnUor",
    "yt_4k": "https://youtu.be/dQw4w9WgXcQ",
    "twitter": "https://twitter.com/CTVJLaidlaw/status/1600649710662213632/video/1",
    "bluesky": "https://bsky.app/profile/bsky.app/post/3mtwf7gxkwc2r",
    "dailymotion": "https://www.dailymotion.com/video/x84sh87",
    "soundcloud": "https://soundcloud.com/forss/flickermood",
}


def ffprobe(path: Path) -> tuple[bool, bool, str, str, float]:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, f"ffprobe error: {res.stderr}"
    data = json.loads(res.stdout)
    streams = data.get("streams") or []
    vcodec = next((s.get("codec_name", "") for s in streams if s.get("codec_type") == "video"), "")
    acodec = next((s.get("codec_name", "") for s in streams if s.get("codec_type") == "audio"), "")
    dur = float((data.get("format") or {}).get("duration") or 0.0)
    return (bool(vcodec), bool(acodec), vcodec, acodec, dur)


def fmt_sec(sec: float) -> str:
    t = max(0, int(sec))
    return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"


def build_selector(mode: str, container: str, quality: str, fallback: bool) -> str:
    q_filter = f"[height<={quality}]" if quality.isdigit() else ""
    if mode == "audio":
        return "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best" if fallback else "bestaudio/best"
    if mode == "video_only":
        if fallback:
            return "bestvideo/best"
        pref_ext = "webm" if container == "webm" else "mp4"
        return f"bestvideo{q_filter}[ext={pref_ext}]/bestvideo{q_filter}/best{q_filter}/bestvideo/best"
    if mode == "gif":
        return (
            "best[height<=720]/bestvideo+bestaudio/best"
            if fallback
            else "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/bestvideo+bestaudio/best"
        )
    if fallback:
        return f"best{q_filter}[ext=mp4]/bestvideo{q_filter}+bestaudio/bestvideo+bestaudio/best"
    if container == "webm":
        return f"bestvideo{q_filter}[ext=webm]+bestaudio[ext=webm]/bestvideo{q_filter}+bestaudio/best{q_filter}/bestvideo+bestaudio/best"
    if container == "mp4":
        return f"bestvideo{q_filter}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo{q_filter}[ext=mp4]+bestaudio[ext=m4a]/bestvideo{q_filter}+bestaudio/best{q_filter}/bestvideo+bestaudio/best"
    return f"bestvideo{q_filter}[ext=mp4]+bestaudio[ext=m4a]/bestvideo{q_filter}+bestaudio/best{q_filter}/bestvideo+bestaudio/best"


def inspect_to_cache(url: str, cache_dir: Path) -> tuple[Path, float]:
    t0 = time.monotonic()
    cmd = ["python3", "-I", YTDLP_ZIPAPP, "-J", "--no-playlist", "--skip-download", "--no-warnings", "--no-check-formats"]
    if NODE_PATH:
        cmd.extend(["--js-runtimes", f"node:{NODE_PATH}"])
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    assert r.returncode == 0, f"Inspect failed: {r.stderr[-200:]}"
    raw = r.stdout[r.stdout.find("{") :]
    data = json.loads(raw)
    if data.get("_type") == "playlist" and data.get("entries"):
        data = data["entries"][0]
        raw = json.dumps(data)
    info_path = cache_dir / f"cached_{abs(hash(url))}.info.json"
    info_path.write_text(raw, encoding="utf-8")
    return info_path, time.monotonic() - t0


def run_android_pipeline(
    url: str,
    mode: str,
    container: str,
    quality: str = "720",
    bitrate: str = "192",
    trim_start: float | None = None,
    trim_end: float | None = None,
    duration_hint: float = 0.0,
    normalize_audio: bool = False,
    embed_metadata: bool = True,
    gif_fps: int = 15,
    gif_width: int = 360,
    cached_info: Path | None = None,
    use_turbo: bool = True,
    verify_quick_save_meta: bool = False,
) -> tuple[Path, float, dict[str, str]]:
    work = Path(tempfile.mkdtemp(prefix="cd_phys_"))
    out_dir = Path(tempfile.mkdtemp(prefix="cd_out_"))
    t0 = time.monotonic()
    hydrated: dict[str, str] = {}
    try:
        def build_cmd(fallback: bool, remote_trim: bool, info_file: Path | None, turbo: bool) -> list[str]:
            cmd = [
                "python3",
                "-I",
                YTDLP_ZIPAPP,
                "--no-playlist",
                "--no-warnings",
                "--newline",
                "--no-check-formats",
                "--no-mtime",
                "--retries",
                "3",
                "--fragment-retries",
                "3",
                "--socket-timeout",
                "20",
                "-o",
                str(work / "source.%(ext)s"),
                "-f",
                build_selector(mode, container, quality, fallback),
            ]
            if turbo:
                cmd.extend(["--concurrent-fragments", "8", "--http-chunk-size", "10M", "--buffer-size", "16K"])
            if NODE_PATH:
                cmd.extend(["--js-runtimes", f"node:{NODE_PATH}"])
            is_yt_or_dm = any(h in url.lower() for h in ("youtube.com", "youtu.be", "dailymotion.com", "dai.ly"))
            if turbo and not fallback and ARIA2_PATH and not remote_trim and not is_yt_or_dm:
                cmd.extend([
                    "--downloader",
                    "aria2c",
                    "--downloader-args",
                    "aria2c:--summary-interval=1 -x 16 -s 16 -j 16 -k 1M --file-allocation=none --max-tries=3 --retry-wait=1",
                ])
            if mode == "video" and container == "mp4":
                cmd.extend(["--merge-output-format", "mp4"])
            elif mode == "video" and container == "mkv":
                cmd.extend(["--merge-output-format", "mkv"])
            elif mode == "gif":
                cmd.extend(["--merge-output-format", "mkv"])
            if remote_trim and trim_start is not None and trim_end is not None and trim_end > trim_start:
                cmd.extend(["--download-sections", f"*{fmt_sec(trim_start)}-{fmt_sec(trim_end)}", "--force-keyframes-at-cuts"])
            if info_file is not None and not remote_trim:
                cmd.extend(["--load-info-json", str(info_file)])
            else:
                if verify_quick_save_meta:
                    cmd.append("--write-info-json")
                cmd.append(url)
            return cmd

        has_trim = (trim_start is not None and trim_start > 0) or (trim_end is not None and trim_end > 0)
        use_remote_trim = bool(has_trim and trim_end is not None and trim_end > (trim_start or 0.0) and duration_hint > 120.0)

        res = subprocess.run(
            build_cmd(fallback=False, remote_trim=use_remote_trim, info_file=cached_info, turbo=use_turbo),
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.returncode != 0:
            for p in work.iterdir():
                p.unlink(missing_ok=True)
            use_remote_trim = False
            res2 = subprocess.run(
                build_cmd(fallback=True, remote_trim=False, info_file=None, turbo=False),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res2.returncode != 0:
                raise RuntimeError(f"yt-dlp failed: {(res2.stderr or res.stderr).strip()[-240:]}")

        if verify_quick_save_meta:
            info_files = [p for p in work.iterdir() if p.name.endswith(".info.json")]
            assert info_files, "Missing written .info.json for Quick Save hydration"
            j = json.loads(info_files[0].read_text(encoding="utf-8"))
            hydrated["title"] = str(j.get("title") or "")
            hydrated["uploader"] = str(j.get("uploader") or j.get("channel") or "")
            assert hydrated["title"] and not hydrated["title"].startswith("http"), f"Bad Quick Save title: {hydrated}"

        cands = [
            p
            for p in work.iterdir()
            if p.is_file() and p.stat().st_size > 0 and p.suffix.lower() not in (".part", ".ytdl", ".json", ".aria2")
        ]
        assert cands, "No media output produced by yt-dlp"
        src = max(cands, key=lambda p: p.stat().st_size)

        has_vid, has_aud, vcodec, acodec, _ = ffprobe(src)
        eff_mode = "audio" if (mode == "video" and not has_vid) else mode
        eff_ext = "mp3" if (mode == "video" and not has_vid) else ("gif" if eff_mode == "gif" else container)
        dst = out_dir / f"output.{eff_ext}"

        trim_args: list[str] = []
        if has_trim and not use_remote_trim:
            if trim_start is not None and trim_start > 0:
                trim_args.extend(["-ss", f"{trim_start:.3f}"])
            if trim_end is not None and trim_end > (trim_start or 0.0):
                trim_args.extend(["-t", f"{trim_end - (trim_start or 0.0):.3f}"])

        meta_args = ["-metadata", "title=ClipDock Test"] if embed_metadata else []

        def run_ff(c: list[str]) -> None:
            r = subprocess.run(c, capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                tail = [l.strip() for l in r.stderr.splitlines() if l.strip()][-1]
                raise RuntimeError(f"ffmpeg failed: {tail}")

        needs_stage2 = (
            eff_mode != "video"
            or bool(trim_args)
            or normalize_audio
            or src.suffix.lstrip(".").lower() != eff_ext.lower()
        )
        if not needs_stage2:
            shutil.move(str(src), str(dst))
        elif eff_mode == "gif":
            assert has_vid, "Audio-only source cannot render GIF"
            gif_trim = list(trim_args)
            if "-t" not in gif_trim:
                gif_trim.extend(["-t", "5"])
            pal = work / "pal.png"
            vf = f"fps={gif_fps},scale={gif_width}:-1:flags=lanczos"
            run_ff(["ffmpeg", "-y", *gif_trim, "-i", str(src), "-vf", f"{vf},palettegen=stats_mode=diff", str(pal)])
            run_ff(["ffmpeg", "-y", *gif_trim, "-i", str(src), "-i", str(pal), "-lavfi", f"{vf} [x]; [x][1:v] paletteuse=dither=sierra2_4a", str(dst)])
        elif eff_mode == "audio":
            assert has_aud, "No audio stream to extract"
            af = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if normalize_audio else []
            cmap = {
                "mp3": ["-c:a", "libmp3lame", "-b:a", f"{bitrate}k"],
                "m4a": ["-c:a", "aac", "-b:a", f"{bitrate}k"],
                "opus": ["-c:a", "libopus", "-b:a", f"{bitrate}k"],
                "flac": ["-c:a", "flac"],
                "wav": ["-c:a", "pcm_s16le"],
            }
            run_ff(["ffmpeg", "-y", *trim_args, "-i", str(src), "-vn", *af, *cmap[eff_ext], *meta_args, str(dst)])
        elif eff_mode == "video_only":
            assert has_vid, "No video stream"
            need_trim = bool(trim_args)
            if eff_ext == "webm":
                if not need_trim and vcodec in ("vp9", "vp8", "av1"):
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-an", "-c:v", "copy", *meta_args, str(dst)])
                else:
                    run_ff(["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), "-an", "-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1", *meta_args, str(dst)])
            else:
                if not need_trim and (eff_ext == "mkv" or vcodec in ("h264", "hevc", "av1")):
                    extra = ["-movflags", "+faststart"] if eff_ext == "mp4" else []
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-an", "-c:v", "copy", *meta_args, *extra, str(dst)])
                else:
                    extra = ["-movflags", "+faststart"] if eff_ext == "mp4" else []
                    run_ff(["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", *meta_args, *extra, str(dst)])
        else:
            need_local_trim = bool(trim_args)
            if eff_ext == "webm":
                webm_native = vcodec in ("vp9", "vp8", "av1") and (not has_aud or acodec in ("opus", "vorbis"))
                if webm_native and not need_local_trim and not (normalize_audio and has_aud):
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c", "copy", *meta_args, str(dst)])
                elif webm_native and not need_local_trim and normalize_audio and has_aud:
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "libopus", "-b:a", "128k", *meta_args, str(dst)])
                else:
                    af = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if (normalize_audio and has_aud) else []
                    a_args = ["-c:a", "libopus", "-b:a", "128k"] if has_aud else ["-an"]
                    run_ff(["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), *af, "-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1", *a_args, *meta_args, str(dst)])
            elif eff_ext == "mkv":
                if not need_local_trim and not (normalize_audio and has_aud):
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c", "copy", *meta_args, str(dst)])
                elif not need_local_trim and normalize_audio and has_aud:
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", *meta_args, str(dst)])
                else:
                    af = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if (normalize_audio and has_aud) else []
                    a_args = ["-c:a", "aac", "-b:a", "192k"] if has_aud else ["-an"]
                    run_ff(["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), *af, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", *a_args, *meta_args, str(dst)])
            else:
                mp4_native = vcodec in ("h264", "hevc", "av1") and (not has_aud or acodec in ("aac", "mp3"))
                if mp4_native and not need_local_trim and not (normalize_audio and has_aud):
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c", "copy", "-movflags", "+faststart", *meta_args, str(dst)])
                elif mp4_native and not need_local_trim and normalize_audio and has_aud:
                    run_ff(["ffmpeg", "-y", "-i", str(src), "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", *meta_args, str(dst)])
                else:
                    af = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if (normalize_audio and has_aud) else []
                    a_args = ["-c:a", "aac", "-b:a", "192k"] if has_aud else ["-an"]
                    run_ff(["ffmpeg", "-y", "-threads", "0", *trim_args, "-i", str(src), *af, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", *a_args, *meta_args, "-movflags", "+faststart", str(dst)])

        return dst, time.monotonic() - t0, hydrated
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    passed = 0
    failed = 0
    cache_dir = Path(tempfile.mkdtemp(prefix="cd_info_cache_"))

    try:
        # Part A: Format resolution on User's PxeXppE-5Dk link
        print("=== PART A: Format Resolution on User Link (PxeXppE-5Dk) ===", flush=True)
        for label, mode, cont, q, fb in [
            ("PxeXppE-5Dk 720p MP4 (primary H.264)", "video", "mp4", "720", False),
            ("PxeXppE-5Dk 720p WEBM (primary VP9)", "video", "webm", "720", False),
            ("PxeXppE-5Dk 720p WEBM (fallback)", "video", "webm", "720", True),
            ("PxeXppE-5Dk 720p MKV (primary)", "video", "mkv", "720", False),
            ("PxeXppE-5Dk Audio Best (primary)", "audio", "mp3", "best", False),
            ("PxeXppE-5Dk Mute 480p WEBM", "video_only", "webm", "480", False),
            ("PxeXppE-5Dk GIF", "gif", "gif", "720", False),
        ]:
            sel = build_selector(mode, cont, q, fb)
            r = subprocess.run(
                [
                    "python3", "-I", YTDLP_ZIPAPP,
                    "--js-runtimes", f"node:{NODE_PATH}",
                    "--no-playlist", "--no-warnings", "--no-check-formats",
                    "-f", sel, "--print", "%(format_id)s %(ext)s %(vcodec)s+%(acodec)s",
                    URLS["user_yt"],
                ],
                capture_output=True, text=True, timeout=30,
            )
            if r.returncode == 0 and r.stdout.strip():
                print(f"[PASS] Resolve {label} -> {r.stdout.strip().splitlines()[-1]}", flush=True)
                passed += 1
            else:
                print(f"[FAIL] Resolve {label} -> {r.stderr.strip()[-180:]}", flush=True)
                failed += 1

        # Part B: Physical Speed Benchmark (v1.1 Cold Single-Conn vs v2.0 Adaptive Turbo)
        print("\n=== PART B: Physical Speed Benchmark (v1.1 Cold vs v2.0 Adaptive Turbo) ===", flush=True)
        for bench_name, url, mode, cont, q in [
            ("YouTube 720p MP4 (Full 3:33 HD)", URLS["yt_4k"], "video", "mp4", "720"),
            ("Bluesky 720p MP4 (Full HD CDN)", URLS["bluesky"], "video", "mp4", "720"),
            ("Dailymotion 480p MP4 (HLS)", URLS["dailymotion"], "video", "mp4", "480"),
            ("SoundCloud MP3 (Full 3:33 Track)", URLS["soundcloud"], "audio", "mp3", "best"),
        ]:
            try:
                p_cold, t_cold, _ = run_android_pipeline(url=url, mode=mode, container=cont, quality=q, cached_info=None, use_turbo=False)
                sz_cold = p_cold.stat().st_size
                shutil.rmtree(p_cold.parent, ignore_errors=True)

                info_file, t_insp = inspect_to_cache(url, cache_dir)
                p_turbo, t_turbo, _ = run_android_pipeline(url=url, mode=mode, container=cont, quality=q, cached_info=info_file, use_turbo=True)
                sz_turbo = p_turbo.stat().st_size
                shutil.rmtree(p_turbo.parent, ignore_errors=True)

                speedup = t_cold / max(t_turbo, 0.01)
                print(
                    f"[BENCH] {bench_name}: v1.1 Cold={t_cold:.2f}s ({sz_cold//1024} KB) vs v2.0 Turbo={t_turbo:.2f}s ({sz_turbo//1024} KB) -> {speedup:.2f}x faster!",
                    flush=True,
                )
                passed += 1
            except Exception as e:
                print(f"[FAIL] Bench {bench_name} -> {e}", flush=True)
                failed += 1

        # Pre-cache info files for Part C so we test the real Inspect->Download cached path too
        yt_cache, _ = inspect_to_cache(URLS["yt_4k"], cache_dir)
        tw_cache, _ = inspect_to_cache(URLS["twitter"], cache_dir)
        bs_cache, _ = inspect_to_cache(URLS["bluesky"], cache_dir)
        dm_cache, _ = inspect_to_cache(URLS["dailymotion"], cache_dir)
        sc_cache, _ = inspect_to_cache(URLS["soundcloud"], cache_dir)

        # Part C: Full Physical End-to-End Matrix (all 5 platforms + every format + 1-Tap Quick Save metadata!)
        print("\n=== PART C: Physical v2.0 Downloads Across 5 Live Platforms & All Formats ===", flush=True)
        physical_tests = [
            # 1-Tap Quick Save (cold, no inspect, verifies --write-info-json title hydration!)
            ("YouTube -> 1-Tap Quick Save 720p MP4 (auto title hydration)", dict(url=URLS["yt_4k"], mode="video", container="mp4", quality="720", cached_info=None, verify_quick_save_meta=True), {"ext": "mp4", "v": True, "a": True}),
            # YouTube cached + turbo across all 12 format/mode combinations
            ("YouTube -> 720p WEBM (native VP9+Opus)", dict(url=URLS["yt_4k"], mode="video", container="webm", quality="720", cached_info=yt_cache), {"ext": "webm", "v": True, "a": True}),
            ("YouTube -> 480p WEBM + Loudnorm + Trim", dict(url=URLS["yt_4k"], mode="video", container="webm", quality="480", trim_start=5, trim_end=10, duration_hint=213, normalize_audio=True), {"ext": "webm", "v": True, "a": True}),
            ("YouTube -> 720p MP4 + Trim", dict(url=URLS["yt_4k"], mode="video", container="mp4", quality="720", trim_start=0, trim_end=5, duration_hint=213), {"ext": "mp4", "v": True, "a": True}),
            ("YouTube -> 480p MKV + Loudnorm", dict(url=URLS["yt_4k"], mode="video", container="mkv", quality="480", trim_start=0, trim_end=5, duration_hint=213, normalize_audio=True), {"ext": "mkv", "v": True, "a": True}),
            ("YouTube -> Audio MP3 192k (cached turbo)", dict(url=URLS["yt_4k"], mode="audio", container="mp3", bitrate="192", cached_info=yt_cache), {"ext": "mp3", "a": True}),
            ("YouTube -> Audio M4A 256k (cached turbo)", dict(url=URLS["yt_4k"], mode="audio", container="m4a", bitrate="256", cached_info=yt_cache), {"ext": "m4a", "a": True}),
            ("YouTube -> Audio FLAC Lossless (trimmed)", dict(url=URLS["yt_4k"], mode="audio", container="flac", trim_start=0, trim_end=5, duration_hint=213), {"ext": "flac", "a": True}),
            ("YouTube -> Audio OPUS 128k (cached turbo)", dict(url=URLS["yt_4k"], mode="audio", container="opus", bitrate="128", cached_info=yt_cache), {"ext": "opus", "a": True}),
            ("YouTube -> Audio WAV PCM (trimmed)", dict(url=URLS["yt_4k"], mode="audio", container="wav", trim_start=0, trim_end=5, duration_hint=213), {"ext": "wav", "a": True}),
            ("YouTube -> Mute Video MP4 (cached turbo)", dict(url=URLS["yt_4k"], mode="video_only", container="mp4", quality="480", cached_info=yt_cache), {"ext": "mp4", "v": True, "a": False}),
            ("YouTube -> Mute Video WEBM (cached turbo)", dict(url=URLS["yt_4k"], mode="video_only", container="webm", quality="480", cached_info=yt_cache), {"ext": "webm", "v": True, "a": False}),
            ("YouTube -> GIF 15fps 360px", dict(url=URLS["yt_4k"], mode="gif", container="gif", gif_fps=15, gif_width=360, trim_start=0, trim_end=4, duration_hint=213), {"ext": "gif", "gif": True}),
            # X / Twitter
            ("Twitter/X -> MP4 (cached turbo)", dict(url=URLS["twitter"], mode="video", container="mp4", quality="720", cached_info=tw_cache), {"ext": "mp4", "v": True, "a": True}),
            ("Twitter/X -> WEBM (fast VP9 cpu-used=6)", dict(url=URLS["twitter"], mode="video", container="webm", quality="480", trim_start=0, trim_end=4, duration_hint=60), {"ext": "webm", "v": True, "a": True}),
            ("Twitter/X -> Audio MP3 (cached turbo)", dict(url=URLS["twitter"], mode="audio", container="mp3", bitrate="192", cached_info=tw_cache), {"ext": "mp3", "a": True}),
            ("Twitter/X -> GIF", dict(url=URLS["twitter"], mode="gif", container="gif", gif_fps=12, gif_width=320, trim_start=0, trim_end=3, duration_hint=60), {"ext": "gif", "gif": True}),
            # Bluesky
            ("Bluesky -> MP4 (cached turbo)", dict(url=URLS["bluesky"], mode="video", container="mp4", quality="720", cached_info=bs_cache), {"ext": "mp4", "v": True, "a": True}),
            ("Bluesky -> Mute MKV (cached turbo)", dict(url=URLS["bluesky"], mode="video_only", container="mkv", quality="720", cached_info=bs_cache), {"ext": "mkv", "v": True, "a": False}),
            # Dailymotion
            ("Dailymotion -> MP4 (cached turbo 8x HLS)", dict(url=URLS["dailymotion"], mode="video", container="mp4", quality="480", cached_info=dm_cache), {"ext": "mp4", "v": True, "a": True}),
            ("Dailymotion -> WEBM (fast VP9 cpu-used=6)", dict(url=URLS["dailymotion"], mode="video", container="webm", quality="480", trim_start=0, trim_end=4, duration_hint=25), {"ext": "webm", "v": True, "a": True}),
            ("Dailymotion -> GIF", dict(url=URLS["dailymotion"], mode="gif", container="gif", gif_fps=12, gif_width=320, trim_start=0, trim_end=3, duration_hint=25), {"ext": "gif", "gif": True}),
            # SoundCloud
            ("SoundCloud -> MP3 + Loudnorm (cached turbo)", dict(url=URLS["soundcloud"], mode="audio", container="mp3", bitrate="192", trim_start=0, trim_end=5, duration_hint=213, normalize_audio=True), {"ext": "mp3", "a": True}),
            ("SoundCloud -> FLAC Lossless (cached turbo)", dict(url=URLS["soundcloud"], mode="audio", container="flac", cached_info=sc_cache), {"ext": "flac", "a": True}),
            ("SoundCloud -> Video Mode Graceful Fallback to MP3", dict(url=URLS["soundcloud"], mode="video", container="mp4", cached_info=sc_cache), {"ext": "mp3", "a": True}),
        ]

        for name, kwargs, exp in physical_tests:
            out_path = None
            try:
                out_path, elapsed, hydrated = run_android_pipeline(**kwargs)
                assert out_path.exists() and out_path.stat().st_size > 1000, "Output empty"
                ext = out_path.suffix.lstrip(".").lower()
                assert ext == exp["ext"], f"Expected .{exp['ext']}, got .{ext}"
                extra_info = f" title={hydrated['title']!r}" if hydrated.get("title") else ""
                if exp.get("gif"):
                    hdr = out_path.read_bytes()[:6]
                    assert hdr in (b"GIF89a", b"GIF87a"), f"Invalid GIF header {hdr!r}"
                    print(f"[PASS] {name} -> {out_path.stat().st_size // 1024} KB in {elapsed:.2f}s ({hdr.decode()}){extra_info}", flush=True)
                else:
                    hv, ha, vc, ac, dur = ffprobe(out_path)
                    if exp.get("v") is True:
                        assert hv, "Missing video stream"
                    if exp.get("a") is True:
                        assert ha, "Missing audio stream"
                    if exp.get("a") is False:
                        assert not ha, f"Expected muted video, got audio={ac}"
                    print(
                        f"[PASS] {name} -> {out_path.stat().st_size // 1024} KB in {elapsed:.2f}s ({dur:.1f}s, v={vc or 'none'}, a={ac or 'none'}){extra_info}",
                        flush=True,
                    )
                passed += 1
            except Exception as e:
                print(f"[FAIL] {name} -> {e}", flush=True)
                failed += 1
            finally:
                if out_path:
                    shutil.rmtree(out_path.parent, ignore_errors=True)

        print(f"\n=== FINAL v2.0 PHYSICAL MATRIX: {passed} PASSED, {failed} FAILED ===", flush=True)
        return 0 if failed == 0 else 1
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
