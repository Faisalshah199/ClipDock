# ClipDock

Fast, standalone Android media studio & download manager — with a synced FastAPI web studio — supporting social video/audio, Telegram public & private chats, and 16× multi-connection direct website file downloads with Pause & Resume.

## Highlights

- **Standalone Android APK (`android/`):** Runs a warm on-device Python 3.12 + `yt-dlp` worker, bundled `libaria2c.so` (16× connections), bundled `libffmpeg.so`, and pure-Python Telethon 1.46.0 directly inside the app — zero external server or Termux required.
- **Instant Startup & Adaptive Transport:** Persistent warm Python worker eliminates per-request cold-boot overhead, paired with speculative paste pre-warming, YouTube native chunked streaming, session-cookie-safe native streaming for TikTok/Instagram/Facebook, and 16× `aria2c` acceleration for Bluesky, X, Reddit, Vimeo, SoundCloud, and Direct Files.
- **TikTok Reliability:** Portrait-aware format selection (`height <= Q` or `width <= Q`) plus automatic multi-region mobile API host rotation.
- **Website File Download Manager:** Probe filename, MIME type, size, and `Accept-Ranges` resume capability; download APKs, ZIPs, PDFs, ISOs, videos, and documents at 16× speed with Pause & Resume and optional `Referer` / `Cookie` headers.
- **Telegram Downloader:** Public `t.me` posts work without sign-in; private chats/channels and large files (up to 2 GB) work via official on-device Telegram MTProto sign-in using your own `my.telegram.org` API credentials stored strictly locally (`0600`). Respects Telegram `noforwards` restrictions.
- **Studio Workbench & Vault:** Dual-handle timeline trimmer, chapter snapping, MP4/MKV/WebM video, MP3/M4A/FLAC/Opus/WAV audio, two-pass Lanczos GIF rendering, loudness normalization (`-14 LUFS`), video frame snapshots, and a Web Audio live spectrum visualizer.
- **One-Tap In-App Self-Updater:** Built-in GitHub Releases update checker in **Settings → App Updates** with SHA-256 and signing-certificate verification before triggering the native Android installer.

## Project Structure

- `android/` — Kotlin Android app (`com.clipdock.studio`, targetSdk 35, R8 minification & resource shrinking enabled).
- `web/` — Synced FastAPI + Vanilla HTML/CSS/JS web studio.
- `.github/workflows/android-release.yml` — Automated signed release APK + SHA-256 checksum build workflow for `v*` tags.

## Building the Android Release APK

Configure signing via environment variables (or gitignored `android/local.properties`):

```bash
export CLIPDOCK_KEYSTORE_PATH="/path/to/release.keystore"
export CLIPDOCK_STORE_PASSWORD="..."
export CLIPDOCK_KEY_ALIAS="clipdock"
export CLIPDOCK_KEY_PASSWORD="..."

cd android
gradle assembleRelease --no-daemon
```

## Running the Web Studio Locally

```bash
cd web
pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8000
```

## Responsible Use

ClipDock is designed exclusively for public, non-DRM media and files you are authorized to download. It does not bypass DRM, paywalls, CAPTCHAs, or Telegram content-protection (`noforwards`) flags.
