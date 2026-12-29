"""Pydantic schemas and configuration constants for ClipDock."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DOWNLOADS_DIR = BASE_DIR / "downloads"
THUMBS_DIR = DOWNLOADS_DIR / ".thumbs"
SAMPLES_DIR = DOWNLOADS_DIR / ".samples"
HISTORY_FILE = DOWNLOADS_DIR / ".library.json"

DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
THUMBS_DIR.mkdir(parents=True, exist_ok=True)
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)


class MediaMode(str, Enum):
    VIDEO = "video"
    AUDIO = "audio"
    VIDEO_ONLY = "video_only"
    GIF = "gif"
    FILE = "file"


class JobStatus(str, Enum):
    QUEUED = "queued"
    INSPECTING = "inspecting"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)


class ProbeFileRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    referer: Optional[str] = None
    user_agent: Optional[str] = None
    cookie: Optional[str] = None


class FormatOption(BaseModel):
    format_id: str
    ext: str
    resolution: str
    height: Optional[int] = None
    width: Optional[int] = None
    fps: Optional[float] = None
    vcodec: Optional[str] = None
    acodec: Optional[str] = None
    filesize: Optional[int] = None
    tbr: Optional[float] = None
    note: Optional[str] = None
    has_video: bool = False
    has_audio: bool = False


class ChapterInfo(BaseModel):
    title: str
    start_time: float
    end_time: float


class SubtitleInfo(BaseModel):
    lang: str
    name: str
    auto: bool = False


class MediaMetadata(BaseModel):
    url: str
    id: str
    title: str
    uploader: str = "Unknown Creator"
    platform: str = "generic"
    platform_label: str = "Web Media"
    duration: float = 0.0
    thumbnail: Optional[str] = None
    upload_date: Optional[str] = None
    view_count: Optional[int] = None
    like_count: Optional[int] = None
    description: Optional[str] = None
    is_live: bool = False
    is_audio_only: bool = False
    is_direct_file: bool = False
    is_sample: bool = False
    filename: Optional[str] = None
    ext: Optional[str] = None
    filesize: Optional[int] = None
    resumable: bool = False
    formats: list[FormatOption] = Field(default_factory=list)
    quality_presets: list[dict[str, Any]] = Field(default_factory=list)
    chapters: list[ChapterInfo] = Field(default_factory=list)
    subtitles: list[SubtitleInfo] = Field(default_factory=list)


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    mode: MediaMode = MediaMode.VIDEO
    quality: str = "best"
    container: str = "mp4"
    audio_bitrate: str = "192"
    trim_start: Optional[float] = Field(default=None, ge=0.0)
    trim_end: Optional[float] = Field(default=None, ge=0.0)
    embed_metadata: bool = True
    embed_thumbnail: bool = True
    subtitle_lang: Optional[str] = None
    normalize_audio: bool = False
    gif_fps: int = Field(default=15, ge=5, le=30)
    gif_width: int = Field(default=480, ge=240, le=960)
    filename_template: str = "{title}"
    # Direct File Manager optional fields
    custom_filename: Optional[str] = None
    referer: Optional[str] = None
    user_agent: Optional[str] = None
    cookie: Optional[str] = None
    # Optional pre-fetched info for snappy queue cards
    title_hint: Optional[str] = None
    thumbnail_hint: Optional[str] = None
    platform_hint: Optional[str] = None
    duration_hint: Optional[float] = None


class BatchDownloadRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=25)
    mode: MediaMode = MediaMode.VIDEO
    quality: str = "1080"
    container: str = "mp4"
    audio_bitrate: str = "192"
    embed_metadata: bool = True
    embed_thumbnail: bool = True


class JobState(BaseModel):
    job_id: str
    url: str
    title: str
    platform: str = "generic"
    platform_label: str = "Web Media"
    thumbnail: Optional[str] = None
    mode: MediaMode = MediaMode.VIDEO
    quality: str = "best"
    container: str = "mp4"
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    speed_bps: Optional[float] = None
    speed_text: str = ""
    eta_seconds: Optional[int] = None
    downloaded_bytes: int = 0
    total_bytes: Optional[int] = None
    stage_label: str = "Queued"
    error: Optional[str] = None
    created_at: float
    completed_at: Optional[float] = None
    filename: Optional[str] = None
    filesize: Optional[int] = None
    duration: Optional[float] = None
    trim_range: Optional[list[float]] = None
    speed_history: list[float] = Field(default_factory=list)
    resumable: bool = False


class LibraryItem(BaseModel):
    id: str
    title: str
    filename: str
    media_type: Literal["video", "audio", "gif", "file"]
    ext: str
    filesize: int
    duration: Optional[float] = None
    platform: str = "generic"
    platform_label: str = "Web Media"
    source_url: str = ""
    thumbnail_url: Optional[str] = None
    created_at: float
    quality: str = ""
    trim_range: Optional[list[float]] = None
