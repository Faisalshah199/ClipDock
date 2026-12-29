# ClipDock — Interactive Social Media Downloader & Clip Studio

A tactile, self-hosted media studio web application powered by **FastAPI**, **yt-dlp**, and **ffmpeg**. Inspect public social media links, trim exact clip ranges with chapter snapping, extract studio audio, render two-pass palette-dithered GIFs, monitor live SSE download speed curves, and play/snapshot saved clips directly in the built-in Vault.

## Features

- **Universal Public Link Dropbar**: Live platform detection (YouTube, TikTok, Instagram, X/Twitter, Reddit, Vimeo, SoundCloud, Twitch, Bluesky, and 1,000+ public `yt-dlp` extractors), clipboard paste, keyboard shortcut (`⌘K` / `Ctrl+K`), global drag-and-drop URL catching, and **Batch Queue** mode.
- **Interactive Dual-Handle Timeline Trimmer**: Drag Start/End handles or type `MM:SS` timecodes, snap directly to video chapters, and see live estimated file size scaling before downloading.
- **Multi-Mode Export Workbench**:
  - **Video + Audio** (`MP4`, `MKV`, `WebM`) with dynamic resolution matrix (`4K` down to `360p`) and subtitle embedding
  - **Audio Extraction** (`MP3`, `M4A`, `FLAC`, `OPUS`, `WAV`) with bitrate control (`128–320 kbps`) and cover art/ID3 metadata embedding
  - **Mute Video** (strips audio cleanly)
  - **Two-Pass GIF Maker** (Lanczos scaling + Sierra2 palette dithering with configurable FPS and width)
  - **Studio Post-Processing**: Broadcast loudness normalization (`-14 LUFS`), custom filename templates (`{title}`, `{uploader}`, `{resolution}`, `{date}`), and high-resolution cover thumbnail downloads.
- **Real-Time Transfer Queue**: Server-Sent Events (SSE) progress streaming with download speed, ETA, inline SVG throughput sparklines, cancellation/retry controls, and optional Web Audio completion chime.
- **Media Vault & Studio Player**: Search, filter (`Video`, `Audio`, `GIF`), sort, and play saved files with variable playback speed, loop toggle, **lossless PNG Video Frame Capture**, and a **60fps Web Audio Frequency Spectrum Visualizer** for audio tracks.
- **Interactive Studio Samples**: Built-in procedural `ffmpeg` demo reels so every trimming, GIF, audio extraction, and player feature can be tested immediately.

## Running Locally

```bash
cd clipdock
pip install -r requirements.txt
# Ensure ffmpeg is installed (e.g. sudo apt-get install ffmpeg / brew install ffmpeg)
uvicorn server:app --host 0.0.0.0 --port 8000
```

> **Note**: ClipDock is built strictly for publicly accessible, non-DRM media. It does not circumvent DRM, paywalls, authentication gates, or anti-bot checks. Please respect creators, copyright, and platform terms of service.
