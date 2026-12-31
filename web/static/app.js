/* ==========================================================================
   ClipDock Client — Interactive Media Workbench, SSE Telemetry & Studio Player
   ========================================================================== */

(() => {
  "use strict";

  // --------------------------------------------------------------------------
  // Application State
  // --------------------------------------------------------------------------
  const state = {
    view: "capture",
    inputMode: "single", // single | file | batch
    isAndroid: false,
    theme: localStorage.getItem("clipdock_theme") || "light",
    soundEnabled: localStorage.getItem("clipdock_sound") !== "false",
    quickPreset: localStorage.getItem("clipdock_quick_preset") || "mp4_720",
    igDpMode: localStorage.getItem("clipdock_ig_dp_mode") || "current",
    inspected: null,
    probedFile: null,
    pendingUpdate: null,
    prewarmTimer: null,
    lastPrewarmUrl: "",
    selectedMode: "video", // video | audio | video_only | gif
    selectedQuality: "best",
    videoContainer: "mp4",
    audioContainer: "mp3",
    audioBitrate: "192",
    gifFps: 15,
    gifWidth: 480,
    trimStart: 0,
    trimEnd: 0,
    jobs: [],
    library: [],
    storageBytes: 0,
    vaultFilter: "all",
    vaultSearch: "",
    vaultSort: "newest",
    completedNotified: new Set(),
    sse: null,
  };

  const QUICK_PRESETS = {
    mp4_480: { label: "Quick Save 480p", mode: "video", quality: "480", container: "mp4" },
    mp4_720: { label: "Quick Save 720p", mode: "video", quality: "720", container: "mp4" },
    mp4_1080: { label: "Quick Save 1080p", mode: "video", quality: "1080", container: "mp4" },
    mp4_best: { label: "Quick Save Best", mode: "video", quality: "best", container: "mp4" },
    mp3_192: { label: "Quick Save MP3", mode: "audio", quality: "best", container: "mp3", audio_bitrate: "192" },
    mute_720: { label: "Quick Save Mute", mode: "video_only", quality: "720", container: "mp4" },
  };

  // Web Audio Visualizer state
  let audioCtx = null;
  let audioSourceNode = null;
  let analyserNode = null;
  let spectrumRaf = null;
  let activePlayerItem = null;

  // --------------------------------------------------------------------------
  // DOM References
  // --------------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);
  const withAuthToken = (u) => {
    const t = window.__CLIPDOCK_TOKEN;
    if (!t || !u || !String(u).startsWith("/api/") || String(u).includes("token=")) return u;
    return `${u}${String(u).includes("?") ? "&" : "?"}token=${encodeURIComponent(t)}`;
  };

  const dom = {
    // Topbar
    tabCapture: $("tabCapture"),
    tabQueue: $("tabQueue"),
    tabVault: $("tabVault"),
    queueCountBadge: $("queueCountBadge"),
    vaultCountBadge: $("vaultCountBadge"),
    mobileQueueBadge: $("mobileQueueBadge"),
    mobileVaultBadge: $("mobileVaultBadge"),
    engineDot: $("engineDot"),
    engineStatusText: $("engineStatusText"),
    soundToggle: $("soundToggle"),
    soundOnIcon: $("soundOnIcon"),
    soundOffIcon: $("soundOffIcon"),
    settingsBtn: $("settingsBtn"),
    themeToggle: $("themeToggle"),
    sunIcon: $("sunIcon"),
    moonIcon: $("moonIcon"),
    brandHome: $("brandHome"),

    // Views
    viewCapture: $("viewCapture"),
    viewQueue: $("viewQueue"),
    viewVault: $("viewVault"),
    captureHero: $("captureHero"),
    idleShowcase: $("idleShowcase"),
    samplesGrid: $("samplesGrid"),

    // Input bar & modes
    btnSingleMode: $("btnSingleMode"),
    btnTelegramMode: $("btnTelegramMode"),
    btnFileMode: $("btnFileMode"),
    btnBatchMode: $("btnBatchMode"),
    inspectForm: $("inspectForm"),
    urlInput: $("urlInput"),
    clearUrlBtn: $("clearUrlBtn"),
    pasteBtn: $("pasteBtn"),
    inspectBtn: $("inspectBtn"),
    quickSaveBtn: $("quickSaveBtn"),
    quickSaveLabel: $("quickSaveLabel"),
    platformChip: $("platformChip"),
    platformIcon: $("platformIcon"),
    platformLabel: $("platformLabel"),
    telegramHintRow: $("telegramHintRow"),
    telegramHintText: $("telegramHintText"),
    openTgSettingsBtn: $("openTgSettingsBtn"),
    igDpModeRow: $("igDpModeRow"),

    // Dedicated Telegram form
    telegramForm: $("telegramForm"),
    tgUrlInput: $("tgUrlInput"),
    clearTgUrlBtn: $("clearTgUrlBtn"),
    tgTabBadge: $("tgTabBadge"),
    tgTabStatusText: $("tgTabStatusText"),
    tgTabConnectBtn: $("tgTabConnectBtn"),
    pasteTgBtn: $("pasteTgBtn"),
    inspectTgBtn: $("inspectTgBtn"),
    startTgDownloadBtn: $("startTgDownloadBtn"),

    // File Manager form
    fileManagerForm: $("fileManagerForm"),
    fileUrlInput: $("fileUrlInput"),
    clearFileUrlBtn: $("clearFileUrlBtn"),
    fileProbeCard: $("fileProbeCard"),
    fileProbeName: $("fileProbeName"),
    fileProbeSize: $("fileProbeSize"),
    fileProbeType: $("fileProbeType"),
    fileProbeResume: $("fileProbeResume"),
    fileCustomNameInput: $("fileCustomNameInput"),
    fileRefererInput: $("fileRefererInput"),
    fileCookieInput: $("fileCookieInput"),
    pasteFileBtn: $("pasteFileBtn"),
    probeFileBtn: $("probeFileBtn"),
    startFileDownloadBtn: $("startFileDownloadBtn"),

    // Batch form
    batchForm: $("batchForm"),
    batchTextarea: $("batchTextarea"),
    batchModeSelect: $("batchModeSelect"),
    batchQualitySelect: $("batchQualitySelect"),
    batchContainerSelect: $("batchContainerSelect"),
    batchCountLabel: $("batchCountLabel"),
    batchEnqueueBtn: $("batchEnqueueBtn"),
    inspectAlert: $("inspectAlert"),
    inspectAlertText: $("inspectAlertText"),
    inspectAlertClose: $("inspectAlertClose"),

    // Workbench
    workbench: $("workbench"),
    wbCloseBtn: $("wbCloseBtn"),
    wbPlatformBadge: $("wbPlatformBadge"),
    wbDurationBadge: $("wbDurationBadge"),
    wbDateBadge: $("wbDateBadge"),
    wbThumb: $("wbThumb"),
    saveThumbBtn: $("saveThumbBtn"),
    wbTitle: $("wbTitle"),
    wbUploader: $("wbUploader"),
    wbStats: $("wbStats"),
    wbDesc: $("wbDesc"),

    // Trimmer
    trimmerBox: $("trimmerBox"),
    trimDurationBadge: $("trimDurationBadge"),
    resetTrimBtn: $("resetTrimBtn"),
    timelineTrack: $("timelineTrack"),
    timelineChapters: $("timelineChapters"),
    timelineSelection: $("timelineSelection"),
    handleStart: $("handleStart"),
    handleEnd: $("handleEnd"),
    trimStartInput: $("trimStartInput"),
    trimEndInput: $("trimEndInput"),
    trimFractionLabel: $("trimFractionLabel"),
    chaptersList: $("chaptersList"),

    // Controls
    qualitySection: $("qualitySection"),
    qualityGrid: $("qualityGrid"),
    estSizeHeader: $("estSizeHeader"),
    videoOptionsSection: $("videoOptionsSection"),
    videoContainerChips: $("videoContainerChips"),
    subtitleGroup: $("subtitleGroup"),
    subtitleSelect: $("subtitleSelect"),
    audioOptionsSection: $("audioOptionsSection"),
    audioContainerChips: $("audioContainerChips"),
    audioBitrateGroup: $("audioBitrateGroup"),
    bitrateChips: $("bitrateChips"),
    gifOptionsSection: $("gifOptionsSection"),
    gifFpsChips: $("gifFpsChips"),
    gifWidthChips: $("gifWidthChips"),
    optNormalize: $("optNormalize"),
    optMetadata: $("optMetadata"),
    filenameTemplateInput: $("filenameTemplateInput"),
    filenamePreview: $("filenamePreview"),
    startDownloadBtn: $("startDownloadBtn"),
    downloadBtnText: $("downloadBtnText"),

    // Queue & Dock
    liveDock: $("liveDock"),
    dockActiveSummary: $("dockActiveSummary"),
    liveDockList: $("liveDockList"),
    openFullQueueBtn: $("openFullQueueBtn"),
    fullQueueList: $("fullQueueList"),
    queueEmptyState: $("queueEmptyState"),
    clearFinishedJobsBtn: $("clearFinishedJobsBtn"),
    retryFailedJobsBtn: $("retryFailedJobsBtn"),
    queueStatsBar: $("queueStatsBar"),
    queueStatsSummary: $("queueStatsSummary"),
    queueStatsSpeed: $("queueStatsSpeed"),

    // Vault
    vaultStoragePill: $("vaultStoragePill"),
    vaultSearchInput: $("vaultSearchInput"),
    vaultSortSelect: $("vaultSortSelect"),
    vaultGrid: $("vaultGrid"),
    vaultEmptyState: $("vaultEmptyState"),

    // Player Modal
    playerModal: $("playerModal"),
    playerBadge: $("playerBadge"),
    playerTitle: $("playerTitle"),
    closePlayerBtn: $("closePlayerBtn"),
    videoPlayer: $("videoPlayer"),
    audioDeck: $("audioDeck"),
    audioCover: $("audioCover"),
    audioPlatformTag: $("audioPlatformTag"),
    audioTrackName: $("audioTrackName"),
    audioTrackSub: $("audioTrackSub"),
    spectrumCanvas: $("spectrumCanvas"),
    audioPlayer: $("audioPlayer"),
    gifStage: $("gifStage"),
    gifPreviewImg: $("gifPreviewImg"),
    snapshotBtn: $("snapshotBtn"),
    speedControlWrap: $("speedControlWrap"),
    playbackSpeedSelect: $("playbackSpeedSelect"),
    loopControlWrap: $("loopControlWrap"),
    loopToggle: $("loopToggle"),
    playerSaveLink: $("playerSaveLink"),

    // Settings & Updates Modal
    settingsModal: $("settingsModal"),
    closeSettingsBtn: $("closeSettingsBtn"),
    tgStatusBadge: $("tgStatusBadge"),
    tgStatusDetail: $("tgStatusDetail"),
    tgStepCredentials: $("tgStepCredentials"),
    tgApiIdInput: $("tgApiIdInput"),
    tgApiHashInput: $("tgApiHashInput"),
    tgPhoneInput: $("tgPhoneInput"),
    tgSendCodeBtn: $("tgSendCodeBtn"),
    tgQrBtn: $("tgQrBtn"),
    tgClearConfigBtn: $("tgClearConfigBtn"),
    tgCodeWrap: $("tgCodeWrap"),
    tgCodeInput: $("tgCodeInput"),
    tgVerifyCodeBtn: $("tgVerifyCodeBtn"),
    tgResetAuthBtn: $("tgResetAuthBtn"),
    tg2faWrap: $("tg2faWrap"),
    tg2faInput: $("tg2faInput"),
    tgVerify2faBtn: $("tgVerify2faBtn"),
    tgConnectedActions: $("tgConnectedActions"),
    tgLogoutBtn: $("tgLogoutBtn"),
    appVerLabel: $("appVerLabel"),
    updateRepoInput: $("updateRepoInput"),
    checkAppUpdateBtn: $("checkAppUpdateBtn"),
    updateYtDlpBtn: $("updateYtDlpBtn"),
    appUpdateResult: $("appUpdateResult"),
    appUpdateMsg: $("appUpdateMsg"),
    installAppUpdateBtn: $("installAppUpdateBtn"),
    cancelAppUpdateBtn: $("cancelAppUpdateBtn"),
    appUpdateFallbackLink: $("appUpdateFallbackLink"),
    settingsSoundToggle: $("settingsSoundToggle"),
    diagErrorBadge: $("diagErrorBadge"),
    diagPills: $("diagPills"),
    diagIssuesBox: $("diagIssuesBox"),
    diagCopyBtn: $("diagCopyBtn"),
    diagShareBtn: $("diagShareBtn"),
    diagRefreshBtn: $("diagRefreshBtn"),
    diagClearBtn: $("diagClearBtn"),
    diagLogPreview: $("diagLogPreview"),

    // Drag overlay + Toast + Footer
    dropOverlay: $("dropOverlay"),
    toastStack: $("toastStack"),
    footerVersion: $("footerVersion"),
  };

  // --------------------------------------------------------------------------
  // Platform Fingerprinting & SVG Icons
  // --------------------------------------------------------------------------
  const DIRECT_FILE_EXT_RE = /\.(apk|zip|rar|7z|tar|gz|bz2|xz|pdf|doc|docx|xls|xlsx|ppt|pptx|iso|dmg|exe|msi|deb|rpm|bin|img|epub|csv|json|xml|txt|mp4|mkv|webm|mov|avi|mp3|m4a|flac|wav|ogg|opus|jpg|jpeg|png|webp|gif|svg)(\?.*)?$/i;
  const IG_RESERVED_SEGS = new Set([
    "p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct",
    "share", "about", "legal", "developer", "developers", "api", "graphql",
    "static", "challenge", "session", "emails", "audio", "locations", "popular",
    "directory", "nametag", "lite", "web", "oauth", "ar", "s", "tags", "channel",
  ]);

  function parseInstagramProfileUsername(url) {
    try {
      const u = new URL((url || "").trim());
      const host = u.hostname.toLowerCase().replace(/^www\./, "").replace(/^m\./, "");
      if (host !== "instagram.com" && host !== "instagr.am") return null;
      const segs = u.pathname.split("/").filter(Boolean);
      if (segs.length !== 1) return null;
      const cand = segs[0].replace(/^@/, "");
      if (!IG_RESERVED_SEGS.has(cand.toLowerCase()) && /^[A-Za-z0-9._]{1,30}$/.test(cand)) {
        return cand;
      }
    } catch {}
    return null;
  }

  const PLATFORM_RULES = [
    { key: "sample", label: "Studio", match: (u) => u.startsWith("sample://") },
    { key: "telegram", label: "Telegram", match: (u) => /(^tg:\/\/|(?:^https?:\/\/)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)\/)/i.test(u) },
    { key: "youtube", label: "YouTube", match: (u) => /(youtube\.com|youtu\.be)/i.test(u) },
    { key: "tiktok", label: "TikTok", match: (u) => /tiktok\.com/i.test(u) },
    { key: "instagram", label: "Instagram", match: (u) => /(instagram\.com|instagr\.am)/i.test(u) },
    { key: "twitter", label: "X", match: (u) => /(twitter\.com|x\.com|fxtwitter\.com|vxtwitter\.com)/i.test(u) },
    { key: "reddit", label: "Reddit", match: (u) => /(reddit\.com|redd\.it)/i.test(u) },
    { key: "vimeo", label: "Vimeo", match: (u) => /vimeo\.com/i.test(u) },
    { key: "soundcloud", label: "SoundCloud", match: (u) => /(soundcloud\.com|snd\.sc)/i.test(u) },
    { key: "twitch", label: "Twitch", match: (u) => /twitch\.tv/i.test(u) },
    { key: "facebook", label: "Facebook", match: (u) => /(facebook\.com|fb\.watch)/i.test(u) },
    { key: "bluesky", label: "Bluesky", match: (u) => /bsky\.app/i.test(u) },
    { key: "file", label: "Direct File", match: (u) => /^https?:\/\//i.test(u) && DIRECT_FILE_EXT_RE.test(u) },
  ];

  const PLATFORM_ICONS = {
    generic: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
    telegram: '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M21.9 4.2 18.6 19.7c-.2 1.1-.9 1.4-1.8.9l-5-3.7-2.4 2.3c-.3.3-.5.5-1 .5l.4-5.1L18 6.3c.4-.4-.1-.6-.6-.2L6 13.3 1.1 11.8c-1.1-.3-1.1-1.1.2-1.6L20.4 2.8c.9-.3 1.7.2 1.5 1.4z"/></svg>',
    file: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
    youtube: '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M21.6 7.2a2.8 2.8 0 0 0-2-2C17.9 4.7 12 4.7 12 4.7s-5.9 0-7.6.5a2.8 2.8 0 0 0-2 2A29 29 0 0 0 2 12a29 29 0 0 0 .4 4.8 2.8 2.8 0 0 0 2 2c1.7.5 7.6.5 7.6.5s5.9 0 7.6-.5a2.8 2.8 0 0 0 2-2A29 29 0 0 0 22 12a29 29 0 0 0-.4-4.8zM10 15.2V8.8l5.3 3.2-5.3 3.2z"/></svg>',
    tiktok: '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M16.6 5.8A4.8 4.8 0 0 1 15 2h-3.1v13.2a2.6 2.6 0 1 1-2.6-2.6c.3 0 .6.1.9.2V9.6a5.8 5.8 0 1 0 4.8 5.7V8.9a7.8 7.8 0 0 0 4.5 1.4V7.2a4.8 4.8 0 0 1-2.9-1.4z"/></svg>',
    instagram: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1" fill="currentColor"/></svg>',
    twitter: '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M18.2 3h3.3l-7.2 8.2L22.7 21h-6.6l-5.2-6.8L5 21H1.7l7.7-8.8L1.3 3h6.8l4.7 6.2L18.2 3z"/></svg>',
    reddit: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="13" r="7"/><circle cx="9.5" cy="12.5" r="1" fill="currentColor"/><circle cx="14.5" cy="12.5" r="1" fill="currentColor"/><path d="M9.5 16c1.5 1 3.5 1 5 0"/></svg>',
    vimeo: '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M21.2 7.5c-.1 2.2-1.7 5.3-4.6 9.1-3 3.9-5.6 5.9-7.7 5.9-1.3 0-2.4-1.2-3.3-3.6L3.9 12c-.7-2.4-1.4-3.6-2.2-3.6-.2 0-.8.3-1.7 1L-.8 8.1c1-.9 2-1.8 3-2.7 1.3-1.2 2.4-1.8 3-1.9 1.6-.2 2.5.9 2.9 3.3.4 2.6.7 4.2.9 4.8.5 2.2 1 3.3 1.6 3.3.4 0 1.1-.7 2.1-2.1.9-1.4 1.4-2.5 1.5-3.2.1-1.2-.3-1.8-1.5-1.8-.5 0-1.1.1-1.7.4 1.1-3.7 3.3-5.4 6.4-5.3 2.3.1 3.5 1.6 3.6 4.6z"/></svg>',
    soundcloud: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 15v-2M7 16v-5M10 16V9M13 16a4 4 0 0 0 7-2.5A3.5 3.5 0 0 0 16.5 10a4.5 4.5 0 0 0-3.5 1.7V16z"/></svg>',
    sample: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
  };

  function detectClientPlatform(url) {
    const cleaned = (url || "").trim();
    if (!cleaned) return { key: "generic", label: "Link", isIgProfile: false };
    const igUser = parseInstagramProfileUsername(cleaned);
    if (igUser) return { key: "instagram", label: "IG Profile Pic", isIgProfile: true, igUser };
    for (const r of PLATFORM_RULES) {
      if (r.match(cleaned)) return { key: r.key, label: r.label, isIgProfile: false };
    }
    return { key: "generic", label: "Web", isIgProfile: false };
  }

  function schedulePrewarm(url, immediate = false) {
    if (state.prewarmTimer) {
      clearTimeout(state.prewarmTimer);
      state.prewarmTimer = null;
    }
    const cleaned = (url || "").trim();
    if (!cleaned || cleaned === state.lastPrewarmUrl) return;
    if (!/^(https?:\/\/|tg:\/\/)/i.test(cleaned)) return;
    if (DIRECT_FILE_EXT_RE.test(cleaned)) return;
    if (parseInstagramProfileUsername(cleaned)) return;
    const fire = () => {
      state.lastPrewarmUrl = cleaned;
      fetch("/api/prewarm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: cleaned }),
      }).catch(() => {});
    };
    if (immediate) {
      fire();
    } else {
      state.prewarmTimer = setTimeout(fire, 100);
    }
  }

  function applyIgDpMode(mode) {
    state.igDpMode = mode === "both" ? "both" : "current";
    localStorage.setItem("clipdock_ig_dp_mode", state.igDpMode);
    document.querySelectorAll("[data-ig-dp-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.igDpMode === state.igDpMode);
    });
    if (dom.urlInput) updatePlatformChip(dom.urlInput.value);
  }

  function updatePlatformChip(url) {
    const cleaned = (url || "").trim();
    const info = detectClientPlatform(cleaned);
    dom.platformChip.dataset.platform = info.key;
    dom.platformIcon.innerHTML = PLATFORM_ICONS[info.key] || PLATFORM_ICONS.generic;
    dom.platformLabel.textContent = info.label;
    dom.clearUrlBtn.classList.toggle("hidden", !cleaned);
    if (dom.igDpModeRow) {
      dom.igDpModeRow.classList.toggle("hidden", !info.isIgProfile);
    }
    if (dom.quickSaveLabel) {
      if (info.isIgProfile) {
        dom.quickSaveLabel.textContent = state.igDpMode === "both"
          ? `Save @${info.igUser} Current + Older`
          : `Save @${info.igUser} Current DP`;
      } else {
        const cur = QUICK_PRESETS[state.quickPreset] || QUICK_PRESETS.mp4_720;
        dom.quickSaveLabel.textContent = cur.label;
      }
    }
    if (dom.telegramHintRow) {
      const isTg = info.key === "telegram";
      dom.telegramHintRow.classList.toggle("hidden", !isTg);
      if (isTg && /\/c\/\d+\/\d+|tg:\/\/privatepost/i.test(cleaned)) {
        dom.telegramHintText.textContent = "Private Telegram chat link — sign in with your Telegram account in Settings to download.";
      } else if (isTg) {
        dom.telegramHintText.textContent = "Telegram link detected — public posts work instantly; connect your account for private chats & large files.";
      }
    }
    schedulePrewarm(cleaned);
  }

  // --------------------------------------------------------------------------
  // Formatting Helpers
  // --------------------------------------------------------------------------
  function formatTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "00:00";
    const s = Math.floor(sec);
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`;
  }

  function parseTime(str) {
    const parts = (str || "").trim().split(":").map((x) => Number(x));
    if (parts.some((n) => Number.isNaN(n) || n < 0)) return null;
    if (parts.length === 1) return parts[0];
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return null;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "—";
    const units = ["B", "KB", "MB", "GB"];
    let val = bytes;
    let i = 0;
    while (val >= 1024 && i < units.length - 1) {
      val /= 1024;
      i++;
    }
    return i === 0 ? `${Math.round(val)} B` : `${val.toFixed(1)} ${units[i]}`;
  }

  function formatCompactNumber(n) {
    if (!n && n !== 0) return "";
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
    return String(n);
  }

  function formatUploadDate(d) {
    if (!d || d.length !== 8) return "";
    return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // --------------------------------------------------------------------------
  // Toast & Subtle Web Audio Completion Chime
  // --------------------------------------------------------------------------
  function toast(message, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    dom.toastStack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      el.style.transition = "all 0.2s ease";
      setTimeout(() => el.remove(), 220);
    }, 3400);
  }

  function playCompletionChime() {
    if (!state.soundEnabled) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const now = ctx.currentTime;
      const notes = [523.25, 659.25]; // C5 -> E5 gentle warm studio chime
      notes.forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + idx * 0.11);
        gain.gain.setValueAtTime(0.001, now + idx * 0.11);
        gain.gain.exponentialRampToValueAtTime(0.08, now + idx * 0.11 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.11 + 0.36);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.11);
        osc.stop(now + idx * 0.11 + 0.38);
      });
      setTimeout(() => ctx.close(), 700);
    } catch {
      // AudioContext blocked until interaction; ignore silently
    }
  }

  // --------------------------------------------------------------------------
  // Theme & Navigation
  // --------------------------------------------------------------------------
  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("clipdock_theme", theme);
    dom.sunIcon.classList.toggle("hidden", theme !== "dark");
    dom.moonIcon.classList.toggle("hidden", theme === "dark");
    if (window.ClipDockNative && window.ClipDockNative.setThemeColors) {
      try { window.ClipDockNative.setThemeColors(theme === "dark"); } catch {}
    }
  }

  function applySoundPref(enabled) {
    state.soundEnabled = enabled;
    localStorage.setItem("clipdock_sound", String(enabled));
    dom.soundToggle.setAttribute("aria-pressed", String(enabled));
    dom.soundOnIcon.classList.toggle("hidden", !enabled);
    dom.soundOffIcon.classList.toggle("hidden", enabled);
    if (dom.settingsSoundToggle) dom.settingsSoundToggle.checked = enabled;
  }

  function switchInputMode(mode) {
    state.inputMode = mode;
    dom.btnSingleMode.classList.toggle("active", mode === "single");
    if (dom.btnTelegramMode) dom.btnTelegramMode.classList.toggle("active", mode === "telegram");
    if (dom.btnFileMode) dom.btnFileMode.classList.toggle("active", mode === "file");
    dom.btnBatchMode.classList.toggle("active", mode === "batch");
    dom.inspectForm.classList.toggle("hidden", mode !== "single");
    if (dom.telegramForm) dom.telegramForm.classList.toggle("hidden", mode !== "telegram");
    if (dom.fileManagerForm) dom.fileManagerForm.classList.toggle("hidden", mode !== "file");
    dom.batchForm.classList.toggle("hidden", mode !== "batch");
    hideAlert();
    if (mode === "telegram") {
      loadTelegramStatus();
      if (dom.tgUrlInput) dom.tgUrlInput.focus();
    } else if (mode === "file" && dom.fileUrlInput) {
      dom.fileUrlInput.focus();
    } else if (mode === "batch") {
      dom.batchTextarea.focus();
    }
  }

  function switchView(view) {
    state.view = view;
    const views = {
      capture: [dom.viewCapture, dom.tabCapture],
      queue: [dom.viewQueue, dom.tabQueue],
      vault: [dom.viewVault, dom.tabVault],
    };
    Object.entries(views).forEach(([key, [sec, tab]]) => {
      const active = key === view;
      sec.classList.toggle("active", active);
      if (tab) {
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      }
    });
    document.querySelectorAll(".mobile-bottom-nav .bnav-btn").forEach((btn) => {
      const active = btn.dataset.view === view;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function applyQuickPreset(presetKey) {
    if (!QUICK_PRESETS[presetKey]) presetKey = "mp4_720";
    state.quickPreset = presetKey;
    localStorage.setItem("clipdock_quick_preset", presetKey);
    document.querySelectorAll("[data-quick-preset]").forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.quickPreset === presetKey);
    });
    if (dom.quickSaveLabel) {
      dom.quickSaveLabel.textContent = QUICK_PRESETS[presetKey].label;
    }
  }

  async function readClipboardText() {
    try {
      if (window.ClipDockNative && window.ClipDockNative.readClipboard) {
        return (window.ClipDockNative.readClipboard() || "").trim();
      }
      if (navigator.clipboard && navigator.clipboard.readText) {
        return ((await navigator.clipboard.readText()) || "").trim();
      }
    } catch {}
    return "";
  }

  function deriveInitialTitle(url, plat) {
    try {
      if (plat.isIgProfile && plat.igUser) {
        return `@${plat.igUser} (Profile Picture)`;
      }
      if (plat.key === "file") {
        const path = new URL(url).pathname;
        const seg = decodeURIComponent(path.split("/").pop() || "").trim();
        if (seg && seg.includes(".")) return seg.slice(0, 100);
      }
      if (plat.key === "telegram") {
        const m = url.match(/t\.me\/(?:c\/)?([^/?#]+)\/(\d+)/i);
        if (m) return `Telegram · ${m[1]} #${m[2]}`;
        return "Telegram Media";
      }
    } catch {}
    if (plat.label && plat.key !== "generic") return `${plat.label} Media`;
    return "Web Media";
  }

  async function quickSaveNow() {
    let url = (dom.urlInput.value || "").trim();
    if (!url) {
      const clip = await readClipboardText();
      if (clip) {
        url = clip;
        dom.urlInput.value = clip;
        updatePlatformChip(clip);
      } else {
        showAlert("Paste a link first, or copy a link and tap Quick Save.");
        dom.urlInput.focus();
        return;
      }
    }
    hideAlert();
    const preset = QUICK_PRESETS[state.quickPreset] || QUICK_PRESETS.mp4_720;
    const plat = detectClientPlatform(url);
    const isDirectFile = plat.key === "file";
    const isIgProfile = Boolean(plat.isIgProfile);
    dom.quickSaveBtn.disabled = true;
    try {
      const body = {
        url,
        mode: isDirectFile ? "file" : preset.mode,
        quality: isIgProfile ? "best" : preset.quality,
        container: isDirectFile ? "bin" : (isIgProfile ? "jpg" : preset.container),
        audio_bitrate: preset.audio_bitrate || "192",
        embed_metadata: true,
        embed_thumbnail: true,
        platform_hint: plat.key,
        title_hint: deriveInitialTitle(url, plat),
        ig_dp_mode: isIgProfile ? state.igDpMode : "current",
      };
      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Quick Save failed.");
      upsertJob(data);
      toast(
        isIgProfile
          ? (state.igDpMode === "both" ? `Fetching @${plat.igUser} Current + Older DP…` : `Fetching @${plat.igUser} Current HD DP…`)
          : (isDirectFile ? "16× File download started" : `Turbo download started (${preset.container.toUpperCase()})`),
        "ok"
      );
      dom.urlInput.value = "";
      updatePlatformChip("");
      dom.liveDock.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showAlert(err.message || "Could not start Quick Save.");
    } finally {
      dom.quickSaveBtn.disabled = false;
    }
  }

  async function startTelegramDownload(evt) {
    evt.preventDefault();
    let url = (dom.tgUrlInput?.value || "").trim();
    if (!url) {
      const clip = await readClipboardText();
      if (clip) {
        url = clip;
        dom.tgUrlInput.value = clip;
        dom.clearTgUrlBtn?.classList.remove("hidden");
      } else {
        showAlert("Paste a Telegram post link (t.me/channel/123 or private t.me/c/…) first.");
        dom.tgUrlInput?.focus();
        return;
      }
    }
    hideAlert();
    dom.startTgDownloadBtn.disabled = true;
    try {
      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url,
          mode: "video",
          quality: "best",
          container: "mp4",
          embed_metadata: true,
          embed_thumbnail: true,
          platform_hint: "telegram",
          title_hint: deriveInitialTitle(url, { key: "telegram", label: "Telegram" }),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not start Telegram download.");
      upsertJob(data);
      toast("Telegram download started", "ok");
      dom.tgUrlInput.value = "";
      dom.clearTgUrlBtn?.classList.add("hidden");
      dom.liveDock.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showAlert(err.message || "Could not start Telegram download.");
    } finally {
      dom.startTgDownloadBtn.disabled = false;
    }
  }

  async function probeDirectFileUrl() {
    const url = (dom.fileUrlInput?.value || "").trim();
    if (!url) {
      showAlert("Paste a direct file URL (APK, ZIP, PDF, ISO, etc.) to probe.");
      dom.fileUrlInput?.focus();
      return;
    }
    hideAlert();
    dom.probeFileBtn.disabled = true;
    dom.probeFileBtn.querySelector(".btn-label").textContent = "Probing…";
    dom.probeFileBtn.querySelector(".spinner").classList.remove("hidden");
    try {
      const payload = { url };
      const refVal = (dom.fileRefererInput?.value || "").trim();
      const cookieVal = (dom.fileCookieInput?.value || "").trim();
      if (refVal) payload.referer = refVal;
      if (cookieVal) payload.cookie = cookieVal;

      const res = await fetch("/api/probe-file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not probe file URL.");
      state.probedFile = data;
      dom.fileProbeName.textContent = data.filename || "file";
      dom.fileProbeSize.textContent = data.filesize ? formatBytes(data.filesize) : "Unknown size";
      dom.fileProbeType.textContent = data.content_type || "application/octet-stream";
      dom.fileProbeResume.textContent = data.resumable ? "16× Pause & Resume supported" : "Single-stream download";
      dom.fileProbeCard.classList.remove("hidden");
      if (data.is_direct_file === false) {
        showAlert("This URL looks like a web page (HTML) rather than a direct file download. Try Social mode or copy the actual file link.");
      }
    } catch (err) {
      showAlert(err.message || "Could not probe file URL.");
      dom.fileProbeCard.classList.add("hidden");
    } finally {
      dom.probeFileBtn.disabled = false;
      dom.probeFileBtn.querySelector(".btn-label").textContent = "Probe Info";
      dom.probeFileBtn.querySelector(".spinner").classList.add("hidden");
    }
  }

  async function startDirectFileDownload(evt) {
    evt.preventDefault();
    let url = (dom.fileUrlInput?.value || "").trim();
    if (!url) {
      const clip = await readClipboardText();
      if (clip) {
        url = clip;
        dom.fileUrlInput.value = clip;
        dom.clearFileUrlBtn.classList.toggle("hidden", !clip);
      } else {
        showAlert("Paste a direct file URL first.");
        dom.fileUrlInput?.focus();
        return;
      }
    }
    hideAlert();
    const customName = (dom.fileCustomNameInput?.value || "").trim();
    const referer = (dom.fileRefererInput?.value || "").trim();
    const cookie = (dom.fileCookieInput?.value || "").trim();
    const probed = state.probedFile && state.probedFile.url === url ? state.probedFile : null;

    dom.startFileDownloadBtn.disabled = true;
    try {
      const payload = {
        url,
        mode: "file",
        quality: "best",
        container: probed?.ext || "file",
        platform_hint: "file",
        title_hint: customName || probed?.filename || deriveInitialTitle(url, { key: "file", label: "Direct File" }),
      };
      if (customName) payload.custom_filename = customName;
      if (referer) payload.referer = referer;
      if (cookie) payload.cookie = cookie;

      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not start file download.");
      upsertJob(data);
      toast(`File download started: ${data.title}`, "ok");
      dom.fileUrlInput.value = "";
      dom.clearFileUrlBtn.classList.add("hidden");
      dom.fileProbeCard.classList.add("hidden");
      state.probedFile = null;
      dom.liveDock.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showAlert(err.message || "Could not start file download.");
    } finally {
      dom.startFileDownloadBtn.disabled = false;
    }
  }

  function showAlert(message) {
    dom.inspectAlertText.textContent = message;
    dom.inspectAlert.classList.remove("hidden");
  }

  function hideAlert() {
    dom.inspectAlert.classList.add("hidden");
  }

  // --------------------------------------------------------------------------
  // Health Check & Studio Samples
  // --------------------------------------------------------------------------
  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      if (!res.ok) throw new Error();
      const data = await res.json();
      state.isAndroid = Boolean(data.is_android);

      if (data.status === "initializing") {
        dom.engineDot.classList.remove("ready", "error");
        dom.engineStatusText.textContent = "Starting…";
        setTimeout(loadHealth, 1200);
        return;
      }

      dom.engineDot.classList.add("ready");
      dom.engineDot.classList.remove("error");
      dom.engineStatusText.textContent = data.warm_worker_ready
        ? "Turbo Ready"
        : data.aria2c_available
          ? "Turbo Ready"
          : "Ready";
      if (dom.appVerLabel && data.app_version) {
        dom.appVerLabel.textContent = `v${data.app_version}`;
      }
      dom.footerVersion.textContent = `v${data.app_version || "3.2.0"} · yt-dlp ${data.yt_dlp_version} · ${data.aria2c_available ? "aria2c 16× · " : ""}ffmpeg ${data.ffmpeg_available ? "ready" : "missing"}`;

      const apkLink = document.getElementById("apkDownloadLink");
      if (apkLink) {
        apkLink.classList.toggle("hidden", !data.apk_available || state.isAndroid);
      }

      if (state.isAndroid) {
        const pill = document.getElementById("engineStatus");
        if (pill && !pill.dataset.boundUpdate) {
          pill.dataset.boundUpdate = "1";
          pill.style.cursor = "pointer";
          pill.title = "Open Settings & Updates";
          pill.addEventListener("click", () => openSettingsModal());
        }
      }
    } catch {
      dom.engineDot.classList.add("error");
      dom.engineStatusText.textContent = "Offline";
    }
  }

  async function loadSamples() {
    try {
      const res = await fetch("/api/samples");
      if (!res.ok) return;
      const samples = await res.json();
      const samplesSec = dom.samplesGrid.closest(".samples-section");
      if (!samples || samples.length === 0) {
        if (samplesSec) samplesSec.classList.add("hidden");
        return;
      }
      if (samplesSec) samplesSec.classList.remove("hidden");
      dom.samplesGrid.innerHTML = samples
        .map(
          (s) => `
          <button type="button" class="sample-card" data-sample-url="${escapeHtml(s.url)}">
            <div class="sample-thumb-wrap">
              <img src="${escapeHtml(s.thumbnail)}" alt="${escapeHtml(s.title)}" loading="lazy" />
              <span class="sample-dur mono">${formatTime(s.duration)}</span>
            </div>
            <div class="sample-body">
              <h3 class="sample-title">${escapeHtml(s.title)}</h3>
              <div class="sample-meta">${escapeHtml(s.uploader)} · Chapters included</div>
              <span class="sample-cta">Load in Workbench &rarr;</span>
            </div>
          </button>`
        )
        .join("");

      dom.samplesGrid.querySelectorAll(".sample-card").forEach((card) => {
        card.addEventListener("click", () => {
          const url = card.dataset.sampleUrl;
          dom.urlInput.value = url;
          updatePlatformChip(url);
          inspectUrl(url);
        });
      });
    } catch {
      // Ignore sample loading failure
    }
  }

  // --------------------------------------------------------------------------
  // Inspect URL -> Populate Media Workbench
  // --------------------------------------------------------------------------
  async function inspectUrl(rawUrl) {
    const url = (rawUrl || dom.urlInput.value || "").trim();
    if (!url) {
      showAlert("Paste a public media link first, or pick a Studio Sample below.");
      dom.urlInput.focus();
      return;
    }

    hideAlert();
    setInspectLoading(true);
    try {
      const res = await fetch("/api/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Could not inspect this link.");
      }
      openWorkbench(data);
    } catch (err) {
      showAlert(err.message || "Failed to inspect URL.");
    } finally {
      setInspectLoading(false);
    }
  }

  function setInspectLoading(loading) {
    dom.inspectBtn.disabled = loading;
    dom.inspectBtn.querySelector(".btn-label").textContent = loading ? "Inspecting…" : "Trim & Inspect";
    dom.inspectBtn.querySelector(".spinner").classList.toggle("hidden", !loading);
  }

  function openWorkbench(meta) {
    state.inspected = meta;
    state.selectedMode = "video";
    state.selectedQuality = meta.quality_presets?.[0]?.quality || "best";
    state.trimStart = 0;
    state.trimEnd = Math.max(0, Number(meta.duration || 0));

    // Toggle hero compact & show workbench
    dom.captureHero.classList.add("compact");
    dom.idleShowcase.classList.add("hidden");
    dom.workbench.classList.remove("hidden");

    // Populate metadata
    dom.wbPlatformBadge.textContent = meta.platform_label || "Web Media";
    dom.wbDurationBadge.textContent = meta.is_live ? "LIVE" : formatTime(meta.duration);
    const formattedDate = formatUploadDate(meta.upload_date);
    dom.wbDateBadge.textContent = formattedDate;
    dom.wbDateBadge.classList.toggle("hidden", !formattedDate);

    dom.wbThumb.removeAttribute("src");
    if (meta.thumbnail) {
      dom.wbThumb.src = meta.thumbnail;
      dom.saveThumbBtn.classList.remove("hidden");
    } else {
      dom.saveThumbBtn.classList.add("hidden");
    }

    dom.wbTitle.textContent = meta.title;
    dom.wbUploader.textContent = meta.uploader;

    const statsParts = [];
    if (meta.view_count != null) statsParts.push(`${formatCompactNumber(meta.view_count)} views`);
    if (meta.like_count != null) statsParts.push(`${formatCompactNumber(meta.like_count)} likes`);
    dom.wbStats.textContent = statsParts.join(" · ");

    if (meta.description) {
      const tmp = document.createElement("div");
      tmp.innerHTML = meta.description;
      const plainDesc = (tmp.textContent || tmp.innerText || "").replace(/\s+/g, " ").trim();
      dom.wbDesc.textContent = plainDesc;
      dom.wbDesc.classList.toggle("hidden", !plainDesc);
    } else {
      dom.wbDesc.classList.add("hidden");
    }

    // Subtitles select
    dom.subtitleSelect.innerHTML = '<option value="">None</option>';
    if (meta.subtitles && meta.subtitles.length > 0) {
      meta.subtitles.forEach((sub) => {
        const opt = document.createElement("option");
        opt.value = sub.lang;
        opt.textContent = sub.name;
        dom.subtitleSelect.appendChild(opt);
      });
      dom.subtitleGroup.classList.remove("hidden");
    } else {
      dom.subtitleGroup.classList.add("hidden");
    }

    // Trimmer & chapters
    const canTrim = meta.duration > 1 && !meta.is_live;
    dom.trimmerBox.classList.toggle("hidden", !canTrim);
    if (canTrim) {
      renderChapters(meta.chapters || [], meta.duration);
      updateTrimmerUI();
    }

    // Sync mode buttons & quality matrix
    setDownloadMode(meta.is_audio_only ? "audio" : "video");
    renderQualityGrid();
    updateFilenamePreview();
    dom.workbench.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function closeWorkbench() {
    state.inspected = null;
    dom.workbench.classList.add("hidden");
    dom.captureHero.classList.remove("compact");
    dom.idleShowcase.classList.remove("hidden");
    dom.urlInput.focus();
  }

  // --------------------------------------------------------------------------
  // Interactive Dual-Handle Timeline Trimmer & Chapter Snapping
  // --------------------------------------------------------------------------
  function renderChapters(chapters, totalDur) {
    dom.timelineChapters.innerHTML = "";
    dom.chaptersList.innerHTML = "";
    if (!chapters.length || totalDur <= 0) {
      dom.chaptersList.classList.add("hidden");
      return;
    }

    dom.chaptersList.classList.remove("hidden");
    chapters.forEach((ch, idx) => {
      if (ch.start_time > 0) {
        const divider = document.createElement("div");
        divider.className = "chapter-divider";
        divider.style.left = `${(ch.start_time / totalDur) * 100}%`;
        dom.timelineChapters.appendChild(divider);
      }

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chapter-btn";
      btn.dataset.start = String(ch.start_time);
      btn.dataset.end = String(ch.end_time);
      btn.innerHTML = `<span class="mono">${idx + 1}.</span> ${escapeHtml(ch.title)} <span class="mono muted-text">${formatTime(ch.start_time)}–${formatTime(ch.end_time)}</span>`;
      btn.addEventListener("click", () => {
        state.trimStart = Math.max(0, ch.start_time);
        state.trimEnd = Math.min(totalDur, ch.end_time);
        updateTrimmerUI();
        renderQualityGrid();
        updateDownloadCTA();
      });
      dom.chaptersList.appendChild(btn);
    });
  }

  function isTrimmed() {
    if (!state.inspected || !state.inspected.duration) return false;
    return state.trimStart > 0.25 || state.trimEnd < state.inspected.duration - 0.25;
  }

  function trimRatio() {
    const dur = state.inspected?.duration || 0;
    if (dur <= 0) return 1;
    const span = Math.max(0.5, state.trimEnd - state.trimStart);
    return Math.min(1, span / dur);
  }

  function updateTrimmerUI() {
    const dur = state.inspected?.duration || 0;
    if (dur <= 0) return;
    const startPct = (state.trimStart / dur) * 100;
    const endPct = (state.trimEnd / dur) * 100;

    dom.handleStart.style.left = `${startPct}%`;
    dom.handleEnd.style.left = `${endPct}%`;
    dom.timelineSelection.style.left = `${startPct}%`;
    dom.timelineSelection.style.width = `${Math.max(0, endPct - startPct)}%`;

    dom.trimStartInput.value = formatTime(state.trimStart);
    dom.trimEndInput.value = formatTime(state.trimEnd);

    const span = Math.max(0, state.trimEnd - state.trimStart);
    const trimmed = isTrimmed();
    dom.trimDurationBadge.textContent = trimmed ? `${formatTime(span)} clip` : `Full · ${formatTime(dur)}`;
    dom.trimFractionLabel.textContent = trimmed
      ? `${Math.round(trimRatio() * 100)}% selected`
      : "100% of original";
    dom.resetTrimBtn.classList.toggle("hidden", !trimmed);

    // Highlight matching chapter chip if snapped
    dom.chaptersList.querySelectorAll(".chapter-btn").forEach((btn) => {
      const s = Number(btn.dataset.start);
      const e = Number(btn.dataset.end);
      const match = Math.abs(state.trimStart - s) < 0.3 && Math.abs(state.trimEnd - e) < 0.3;
      btn.classList.toggle("active", match);
    });
  }

  function initTimelineDragging() {
    let activeHandle = null;

    const updateFromClientX = (clientX) => {
      const dur = state.inspected?.duration || 0;
      if (dur <= 0 || !activeHandle) return;
      const rect = dom.timelineTrack.getBoundingClientRect();
      const frac = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
      const sec = Math.round(frac * dur * 2) / 2; // 0.5s precision
      const minGap = Math.min(1, dur * 0.05);

      if (activeHandle === "start") {
        state.trimStart = Math.min(sec, state.trimEnd - minGap);
      } else {
        state.trimEnd = Math.max(sec, state.trimStart + minGap);
      }
      updateTrimmerUI();
      renderQualityGrid();
      updateDownloadCTA();
    };

    const startDrag = (which, evt) => {
      evt.preventDefault();
      activeHandle = which;
      const el = which === "start" ? dom.handleStart : dom.handleEnd;
      el.classList.add("dragging");
      el.setPointerCapture(evt.pointerId);
    };

    const moveDrag = (evt) => {
      if (!activeHandle) return;
      updateFromClientX(evt.clientX);
    };

    const endDrag = (evt) => {
      if (!activeHandle) return;
      dom.handleStart.classList.remove("dragging");
      dom.handleEnd.classList.remove("dragging");
      try {
        evt.target.releasePointerCapture(evt.pointerId);
      } catch {}
      activeHandle = null;
    };

    dom.handleStart.addEventListener("pointerdown", (e) => startDrag("start", e));
    dom.handleEnd.addEventListener("pointerdown", (e) => startDrag("end", e));
    dom.handleStart.addEventListener("pointermove", moveDrag);
    dom.handleEnd.addEventListener("pointermove", moveDrag);
    dom.handleStart.addEventListener("pointerup", endDrag);
    dom.handleEnd.addEventListener("pointerup", endDrag);

    // Click anywhere on timeline track to move nearest handle
    dom.timelineTrack.addEventListener("pointerdown", (e) => {
      if (e.target === dom.handleStart || e.target === dom.handleEnd) return;
      const dur = state.inspected?.duration || 0;
      if (dur <= 0) return;
      const rect = dom.timelineTrack.getBoundingClientRect();
      const sec = Math.min(dur, Math.max(0, ((e.clientX - rect.left) / rect.width) * dur));
      const distStart = Math.abs(sec - state.trimStart);
      const distEnd = Math.abs(sec - state.trimEnd);
      if (distStart <= distEnd) {
        state.trimStart = Math.min(sec, state.trimEnd - 1);
      } else {
        state.trimEnd = Math.max(sec, state.trimStart + 1);
      }
      updateTrimmerUI();
      renderQualityGrid();
      updateDownloadCTA();
    });

    // Manual timecode inputs
    dom.trimStartInput.addEventListener("change", () => {
      const val = parseTime(dom.trimStartInput.value);
      const dur = state.inspected?.duration || 0;
      if (val !== null && val >= 0 && val < state.trimEnd) {
        state.trimStart = Math.min(val, dur);
      }
      updateTrimmerUI();
      renderQualityGrid();
      updateDownloadCTA();
    });

    dom.trimEndInput.addEventListener("change", () => {
      const val = parseTime(dom.trimEndInput.value);
      const dur = state.inspected?.duration || 0;
      if (val !== null && val > state.trimStart && val <= dur) {
        state.trimEnd = val;
      }
      updateTrimmerUI();
      renderQualityGrid();
      updateDownloadCTA();
    });

    dom.resetTrimBtn.addEventListener("click", () => {
      if (!state.inspected) return;
      state.trimStart = 0;
      state.trimEnd = state.inspected.duration || 0;
      updateTrimmerUI();
      renderQualityGrid();
      updateDownloadCTA();
    });
  }

  // --------------------------------------------------------------------------
  // Mode, Quality Matrix & Filename Preview
  // --------------------------------------------------------------------------
  function setDownloadMode(mode) {
    state.selectedMode = mode;
    document.querySelectorAll(".mode-segmented .seg-btn").forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", String(active));
    });

    const isVideoLike = mode === "video" || mode === "video_only";
    dom.qualitySection.classList.toggle("hidden", !isVideoLike);
    dom.videoOptionsSection.classList.toggle("hidden", !isVideoLike);
    dom.audioOptionsSection.classList.toggle("hidden", mode !== "audio");
    dom.gifOptionsSection.classList.toggle("hidden", mode !== "gif");

    if (mode === "video_only") {
      dom.subtitleGroup.classList.add("hidden");
    } else if (mode === "video" && state.inspected?.subtitles?.length) {
      dom.subtitleGroup.classList.remove("hidden");
    }

    updateFilenamePreview();
    updateDownloadCTA();
  }

  function renderQualityGrid() {
    const presets = state.inspected?.quality_presets || [];
    const ratio = trimRatio();
    dom.qualityGrid.innerHTML = "";

    presets.forEach((p) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = `quality-card${state.selectedQuality === p.quality ? " active" : ""}`;
      const scaledBytes = p.filesize ? Math.round(p.filesize * ratio) : null;
      const subParts = [];
      if (p.fps) subParts.push(`${p.fps} fps`);
      if (p.vcodec) subParts.push(p.vcodec.toUpperCase());
      card.innerHTML = `
        <span class="q-top">
          <span class="q-label">${escapeHtml(p.label)}</span>
          <span class="q-size mono">${scaledBytes ? "~" + formatBytes(scaledBytes) : ""}</span>
        </span>
        <span class="q-sub mono">${escapeHtml(subParts.join(" · ") || "Adaptive stream")}</span>
      `;
      card.addEventListener("click", () => {
        state.selectedQuality = p.quality;
        renderQualityGrid();
        updateFilenamePreview();
        updateDownloadCTA();
      });
      dom.qualityGrid.appendChild(card);
    });

    const selected = presets.find((x) => x.quality === state.selectedQuality);
    if (selected?.filesize) {
      dom.estSizeHeader.textContent = `Est. ~${formatBytes(Math.round(selected.filesize * ratio))}`;
    } else {
      dom.estSizeHeader.textContent = "";
    }
  }

  function activeExtension() {
    if (state.selectedMode === "gif") return "gif";
    if (state.selectedMode === "audio") return state.audioContainer;
    return state.videoContainer;
  }

  function updateFilenamePreview() {
    const meta = state.inspected;
    if (!meta) return;
    const tpl = (dom.filenameTemplateInput.value || "{title}").trim() || "{title}";
    const resTag = /^\d+$/.test(state.selectedQuality) ? `${state.selectedQuality}p` : state.selectedQuality;
    const rendered = tpl
      .replaceAll("{title}", meta.title || "media")
      .replaceAll("{uploader}", meta.uploader || "creator")
      .replaceAll("{resolution}", resTag)
      .replaceAll("{date}", meta.upload_date || "undated")
      .replace(/[<>:"/\\|?*]/g, "")
      .trim();
    dom.filenamePreview.textContent = `${rendered || "clipdock_media"}.${activeExtension()}`;
  }

  function updateDownloadCTA() {
    const ext = activeExtension().toUpperCase();
    const trimmed = isTrimmed();
    const span = Math.max(0, state.trimEnd - state.trimStart);

    if (state.selectedMode === "gif") {
      const durText = trimmed ? `${Math.round(span)}s` : `${Math.min(12, Math.round(state.inspected?.duration || 12))}s`;
      dom.downloadBtnText.textContent = `Render ${state.gifFps}fps GIF (${durText})`;
    } else if (state.selectedMode === "audio") {
      const lossless = state.audioContainer === "flac" || state.audioContainer === "wav";
      const rate = lossless ? "Lossless" : `${state.audioBitrate}k`;
      dom.downloadBtnText.textContent = trimmed
        ? `Extract Trimmed ${ext} (${formatTime(span)})`
        : `Extract ${ext} · ${rate}`;
    } else if (state.selectedMode === "video_only") {
      dom.downloadBtnText.textContent = trimmed
        ? `Download Muted ${ext} (${formatTime(span)})`
        : `Download Muted ${ext}`;
    } else {
      const qTag = /^\d+$/.test(state.selectedQuality) ? `${state.selectedQuality}p ` : "";
      dom.downloadBtnText.textContent = trimmed
        ? `Download Trimmed ${qTag}${ext} (${formatTime(span)})`
        : `Download ${qTag}${ext}`;
    }
  }

  // --------------------------------------------------------------------------
  // Enqueue Single & Batch Downloads
  // --------------------------------------------------------------------------
  async function startDownload() {
    const meta = state.inspected;
    if (!meta) return;

    const payload = {
      url: meta.url,
      mode: state.selectedMode,
      quality: state.selectedQuality,
      container: activeExtension(),
      audio_bitrate: state.audioBitrate,
      trim_start: isTrimmed() ? Number(state.trimStart.toFixed(2)) : null,
      trim_end: isTrimmed() ? Number(state.trimEnd.toFixed(2)) : null,
      embed_metadata: dom.optMetadata.checked,
      embed_thumbnail: dom.optMetadata.checked,
      subtitle_lang: state.selectedMode === "video" && dom.subtitleSelect.value ? dom.subtitleSelect.value : null,
      normalize_audio: dom.optNormalize.checked,
      gif_fps: state.gifFps,
      gif_width: state.gifWidth,
      filename_template: dom.filenameTemplateInput.value || "{title}",
      title_hint: meta.title,
      thumbnail_hint: meta.thumbnail,
      platform_hint: meta.platform,
      duration_hint: meta.duration,
      ig_dp_mode: meta.is_profile_pic ? state.igDpMode : "current",
    };

    dom.startDownloadBtn.disabled = true;
    try {
      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not start download.");
      upsertJob(data);
      toast(`Queued: ${meta.title}`, "ok");
      dom.liveDock.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      toast(err.message || "Download request failed.", "err");
    } finally {
      dom.startDownloadBtn.disabled = false;
    }
  }

  async function submitBatch(evt) {
    evt.preventDefault();
    const lines = dom.batchTextarea.value
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
    if (!lines.length) {
      showAlert("Paste at least one public media URL in the batch box.");
      return;
    }
    hideAlert();
    dom.batchEnqueueBtn.disabled = true;
    try {
      const res = await fetch("/api/download/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          urls: lines,
          mode: dom.batchModeSelect.value,
          quality: dom.batchQualitySelect.value,
          container: dom.batchContainerSelect.value,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Batch enqueue failed.");
      (data.jobs || []).forEach(upsertJob);
      if (data.jobs?.length) {
        toast(`Queued ${data.jobs.length} download${data.jobs.length > 1 ? "s" : ""}`, "ok");
        dom.batchTextarea.value = "";
        updateBatchCount();
        switchView("queue");
      }
      if (data.errors?.length) {
        showAlert(`${data.errors.length} link(s) skipped: ${data.errors[0].error}`);
      }
    } catch (err) {
      showAlert(err.message || "Batch request failed.");
    } finally {
      dom.batchEnqueueBtn.disabled = false;
    }
  }

  function updateBatchCount() {
    const count = dom.batchTextarea.value
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean).length;
    dom.batchCountLabel.textContent = `${count} link${count === 1 ? "" : "s"} ready`;
  }

  // --------------------------------------------------------------------------
  // Real-Time SSE Connection & Queue Rendering
  // --------------------------------------------------------------------------
  function connectSSE() {
    if (state.sse) {
      state.sse.close();
    }
    const es = new EventSource("/api/events");
    state.sse = es;

    es.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "snapshot") {
          state.jobs = msg.jobs || [];
          state.library = msg.library || [];
          state.storageBytes = msg.storage_bytes || 0;
          state.jobs.forEach((j) => {
            if (j.status === "completed") state.completedNotified.add(j.job_id);
          });
          renderQueues();
          renderVault();
        } else if (msg.type === "job_update" && msg.job) {
          upsertJob(msg.job);
          if (msg.job.status === "completed" && !state.completedNotified.has(msg.job.job_id)) {
            state.completedNotified.add(msg.job.job_id);
            playCompletionChime();
            toast(`Saved to Vault: ${msg.job.title}`, "ok");
          }
        } else if (msg.type === "job_removed" && msg.job_id) {
          state.jobs = state.jobs.filter((j) => j.job_id !== msg.job_id);
          renderQueues();
        } else if (msg.type === "library_update") {
          state.library = msg.library || [];
          state.storageBytes = msg.storage_bytes || 0;
          renderVault();
        }
      } catch {
        // Malformed keepalive or chunk
      }
    };

    es.onerror = () => {
      es.close();
      setTimeout(connectSSE, 3000);
    };
  }

  function upsertJob(job) {
    const idx = state.jobs.findIndex((j) => j.job_id === job.job_id);
    if (idx >= 0) {
      state.jobs[idx] = job;
    } else {
      state.jobs.unshift(job);
    }
    renderQueues();
  }

  function buildSparklineSvg(points) {
    if (!points || points.length < 2) return "";
    const w = 84;
    const h = 22;
    const maxVal = Math.max(...points, 0.5);
    const step = w / (points.length - 1);
    const coords = points.map((v, i) => {
      const x = (i * step).toFixed(1);
      const y = (h - 2 - (v / maxVal) * (h - 5)).toFixed(1);
      return `${x},${y}`;
    });
    return `
      <svg class="sparkline-svg" viewBox="0 0 ${w} ${h}" aria-hidden="true">
        <polyline fill="none" stroke="var(--accent)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" points="${coords.join(" ")}" />
      </svg>`;
  }

  function cleanDisplayTitle(raw, fallback = "Media") {
    const t = String(raw ?? "").trim();
    if (!t || t.toLowerCase() === "null" || t.toLowerCase() === "undefined") return fallback;
    return t;
  }

  function buildThumbPlaceholder(platformKey, labelText, isVault = false) {
    const icon = PLATFORM_ICONS[platformKey] || PLATFORM_ICONS.generic;
    const cls = isVault ? "vault-thumb-placeholder" : "job-thumb-placeholder";
    return `<div class="${cls}">${icon}<span>${escapeHtml(labelText || "MEDIA")}</span></div>`;
  }

  function renderJobCardHtml(job) {
    const isActive = ["queued", "inspecting", "downloading", "processing"].includes(job.status);
    const isPaused = job.status === "paused";
    const isDone = job.status === "completed";
    const isErr = job.status === "failed" || job.status === "cancelled";
    const isFileJob = job.mode === "file";
    const safeTitle = cleanDisplayTitle(job.title, cleanDisplayTitle(job.filename, isFileJob ? "File Download" : "Media Download"));

    const cardStateClass = isActive ? "is-active" : isDone ? "is-done" : isPaused ? "is-paused" : isErr ? "is-error" : "";
    const fillClass = isDone ? "done" : isPaused ? "paused" : isErr ? "error" : isActive ? "is-active" : "";
    const stageClass = isDone ? "ok" : isErr ? "err" : "";
    const pct = Math.min(100, Math.max(0, job.progress || 0));

    const badgeExt = cleanDisplayTitle(job.container, isFileJob ? "FILE" : "MP4").toUpperCase();
    const badges = [];
    if (!isFileJob && job.quality && /^\d+$/.test(String(job.quality))) {
      badges.push(`<span class="tag mono">${escapeHtml(job.quality)}p</span>`);
    }
    badges.push(`<span class="tag mono">${escapeHtml(badgeExt)}</span>`);
    if (job.trim_range && job.trim_range.length === 2) {
      badges.push(`<span class="tag mono">${formatTime(job.trim_range[0])}–${formatTime(job.trim_range[1])}</span>`);
    }

    // Rich Telemetry Pills: Downloaded / Total Size, Live Speed, ETA, Duration
    const dlBytes = Number(job.downloaded_bytes || 0);
    const totBytes = Number(job.total_bytes || job.filesize || 0);
    const telemetryPills = [];

    if (isDone) {
      if (totBytes > 0) telemetryPills.push(`<span class="job-stat-pill mono">Size: ${formatBytes(totBytes)}</span>`);
      if (job.duration && job.duration > 0 && !isFileJob) {
        telemetryPills.push(`<span class="job-stat-pill mono">${formatTime(job.duration)}</span>`);
      }
      if (job.platform_label) {
        telemetryPills.push(`<span class="job-eta-pill">${escapeHtml(job.platform_label)}</span>`);
      }
    } else if (isActive || isPaused) {
      if (dlBytes > 0 && totBytes > 0) {
        telemetryPills.push(`<span class="job-stat-pill mono">${formatBytes(dlBytes)} / ${formatBytes(totBytes)}</span>`);
      } else if (dlBytes > 0) {
        telemetryPills.push(`<span class="job-stat-pill mono">${formatBytes(dlBytes)} downloaded</span>`);
      } else if (totBytes > 0) {
        telemetryPills.push(`<span class="job-stat-pill mono">Total: ${formatBytes(totBytes)}</span>`);
      }
      if (isActive && job.speed_text) {
        telemetryPills.push(`<span class="job-speed-pill mono">${escapeHtml(job.speed_text)}</span>`);
      }
      if (isActive && job.eta_seconds != null && job.eta_seconds > 0) {
        telemetryPills.push(`<span class="job-eta-pill mono">ETA ${formatTime(job.eta_seconds)}</span>`);
      }
    } else if (dlBytes > 0 || totBytes > 0) {
      const szText = dlBytes > 0 && totBytes > 0 ? `${formatBytes(dlBytes)} / ${formatBytes(totBytes)}` : formatBytes(totBytes || dlBytes);
      telemetryPills.push(`<span class="job-stat-pill mono">${szText}</span>`);
    }

    const metaParts = [`<span class="job-stage ${stageClass}">${escapeHtml(job.stage_label)}</span>`];
    if (job.error) metaParts.push(`<span class="job-stage err">${escapeHtml(job.error)}</span>`);

    const platKey = isFileJob ? "file" : (job.platform || "generic");
    const placeholderLabel = isFileJob ? badgeExt : (job.platform_label || badgeExt).slice(0, 8);
    const placeholderHtml = buildThumbPlaceholder(platKey, placeholderLabel, false);
    const durChip = (!isFileJob && job.duration && job.duration > 0)
      ? `<span class="job-thumb-dur mono">${formatTime(job.duration)}</span>`
      : "";
    const thumbHtml = job.thumbnail
      ? `<img src="${escapeHtml(job.thumbnail)}" alt="" loading="lazy" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='flex';" />${placeholderHtml.replace('class="job-thumb-placeholder"', 'class="job-thumb-placeholder" style="display:none"')}${durChip}`
      : `${placeholderHtml}${durChip}`;

    let actionsHtml = "";
    if (isActive) {
      actionsHtml = `
        ${isFileJob ? `<button type="button" class="btn btn-secondary btn-sm" data-job-action="pause" data-job-id="${job.job_id}">Pause</button>` : ""}
        <button type="button" class="btn btn-secondary btn-sm" data-job-action="cancel" data-job-id="${job.job_id}">Cancel</button>
      `;
    } else if (isPaused) {
      actionsHtml = `
        <button type="button" class="btn btn-primary btn-sm" data-job-action="resume" data-job-id="${job.job_id}">Resume</button>
        <button type="button" class="btn btn-secondary btn-sm" data-job-action="cancel" data-job-id="${job.job_id}">Cancel</button>
      `;
    } else if (isDone) {
      const libItem = state.library.find((x) => x.id === job.job_id);
      const isPlayable = !isFileJob && (!libItem || libItem.media_type !== "file");
      actionsHtml = `
        ${isPlayable
          ? `<button type="button" class="btn btn-secondary btn-sm" data-job-action="play" data-job-id="${job.job_id}">Play</button>`
          : state.isAndroid
            ? `<button type="button" class="btn btn-secondary btn-sm" data-job-action="open" data-job-id="${job.job_id}">Open</button>`
            : ""}
        <a href="${withAuthToken(`/api/library/${job.job_id}/download`)}" download class="btn btn-primary btn-sm">Save</a>
        <button type="button" class="btn btn-ghost btn-sm" data-job-action="remove" data-job-id="${job.job_id}" title="Dismiss">&times;</button>
      `;
    } else {
      actionsHtml = `
        <button type="button" class="btn btn-secondary btn-sm" data-job-action="retry" data-job-id="${job.job_id}">Retry</button>
        <button type="button" class="btn btn-ghost btn-sm" data-job-action="remove" data-job-id="${job.job_id}" title="Remove">&times;</button>
      `;
    }

    return `
      <article class="job-card ${cardStateClass}" data-job-id="${job.job_id}">
        <div class="job-thumb">${thumbHtml}</div>
        <div class="job-main">
          <div class="job-top-line">
            <h3 class="job-title" title="${escapeHtml(safeTitle)}">${escapeHtml(safeTitle)}</h3>
            <div class="job-badge-row">${badges.join("")}</div>
          </div>
          <div class="job-progress-row">
            <div class="progress-track">
              <div class="progress-fill ${fillClass}" style="width:${pct}%"></div>
            </div>
            <span class="mono muted-text">${Math.round(pct)}%</span>
            ${isActive ? buildSparklineSvg(job.speed_history) : ""}
          </div>
          ${telemetryPills.length ? `<div class="job-telemetry-row">${telemetryPills.join("")}</div>` : ""}
          <div class="job-meta-line">${metaParts.join("")}</div>
        </div>
        <div class="job-actions">${actionsHtml}</div>
      </article>
    `;
  }

  function renderQueues() {
    const activeJobs = state.jobs.filter((j) =>
      ["queued", "inspecting", "downloading", "processing", "paused"].includes(j.status)
    );
    const activeCount = activeJobs.length;
    const failedCount = state.jobs.filter((j) => j.status === "failed").length;
    const doneCount = state.jobs.filter((j) => j.status === "completed").length;

    const badgeVal = String(activeCount || state.jobs.length);
    dom.queueCountBadge.textContent = badgeVal;
    dom.queueCountBadge.classList.toggle("hidden", state.jobs.length === 0);
    if (dom.mobileQueueBadge) {
      dom.mobileQueueBadge.textContent = badgeVal;
      dom.mobileQueueBadge.classList.toggle("hidden", state.jobs.length === 0);
    }

    if (dom.retryFailedJobsBtn) {
      dom.retryFailedJobsBtn.classList.toggle("hidden", failedCount === 0);
      if (failedCount > 0) dom.retryFailedJobsBtn.textContent = `Retry Failed (${failedCount})`;
    }

    if (dom.queueStatsBar && dom.queueStatsSummary && dom.queueStatsSpeed) {
      if (state.jobs.length > 0) {
        dom.queueStatsBar.classList.remove("hidden");
        const parts = [];
        if (activeCount > 0) parts.push(`${activeCount} active`);
        if (doneCount > 0) parts.push(`${doneCount} saved`);
        if (failedCount > 0) parts.push(`${failedCount} failed`);
        dom.queueStatsSummary.textContent = parts.join(" · ") || `${state.jobs.length} transfers`;

        const activeSpeeds = activeJobs.map((j) => j.speed_text).filter(Boolean);
        if (activeSpeeds.length > 0) {
          dom.queueStatsSpeed.textContent = activeSpeeds.length === 1 ? activeSpeeds[0] : `${activeSpeeds.length} streams live`;
          dom.queueStatsSpeed.classList.remove("hidden");
        } else {
          dom.queueStatsSpeed.classList.add("hidden");
        }
      } else {
        dom.queueStatsBar.classList.add("hidden");
      }
    }

    // Compact live dock on Capture tab (shows up to 3 most recent transfers)
    if (state.jobs.length > 0) {
      dom.liveDock.classList.remove("hidden");
      dom.dockActiveSummary.textContent =
        activeCount > 0 ? `${activeCount} active` : `${state.jobs.length} recent`;
      dom.liveDockList.innerHTML = state.jobs.slice(0, 3).map(renderJobCardHtml).join("");
    } else {
      dom.liveDock.classList.add("hidden");
      dom.liveDockList.innerHTML = "";
    }

    // Full Queue view
    dom.queueEmptyState.classList.toggle("hidden", state.jobs.length > 0);
    dom.fullQueueList.innerHTML = state.jobs.map(renderJobCardHtml).join("");
  }

  async function openVaultFile(itemId) {
    if (state.isAndroid) {
      try {
        const res = await fetch(`/api/library/${itemId}/open`, { method: "POST" });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          toast(data.detail || "Could not open file.", "err");
        }
      } catch {
        toast("Could not open file.", "err");
      }
      return;
    }
    const a = document.createElement("a");
    a.href = withAuthToken(`/api/library/${itemId}/download`);
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  async function handleJobAction(action, jobId) {
    if (action === "pause") {
      const res = await fetch(`/api/jobs/${jobId}/pause`, { method: "POST" });
      if (res.ok) toast("Download paused");
      else toast("Could not pause transfer", "err");
    } else if (action === "resume") {
      const res = await fetch(`/api/jobs/${jobId}/resume`, { method: "POST" });
      if (res.ok) toast("Resuming download…", "ok");
      else toast("Could not resume transfer", "err");
    } else if (action === "cancel") {
      await fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
      toast("Transfer cancelled");
    } else if (action === "retry") {
      const res = await fetch(`/api/jobs/${jobId}/retry`, { method: "POST" });
      if (res.ok) {
        const job = await res.json();
        upsertJob(job);
        toast("Retrying transfer", "ok");
      }
    } else if (action === "remove") {
      await fetch(`/api/jobs/${jobId}`, { method: "DELETE" });
    } else if (action === "open") {
      await openVaultFile(jobId);
    } else if (action === "play") {
      const item = state.library.find((x) => x.id === jobId);
      if (item) {
        if (item.media_type === "file") await openVaultFile(jobId);
        else openPlayerModal(item);
      } else {
        toast("File is no longer in Vault.", "err");
      }
    }
  }

  // --------------------------------------------------------------------------
  // Media Vault Rendering & Filtering
  // --------------------------------------------------------------------------
  function renderVault() {
    dom.vaultCountBadge.textContent = String(state.library.length);
    if (dom.mobileVaultBadge) {
      dom.mobileVaultBadge.textContent = String(state.library.length);
      dom.mobileVaultBadge.classList.toggle("hidden", state.library.length === 0);
    }
    dom.vaultStoragePill.textContent = `${formatBytes(state.storageBytes)}`;

    let items = [...state.library];
    if (state.vaultFilter !== "all") {
      items = items.filter((i) => i.media_type === state.vaultFilter);
    }
    const q = state.vaultSearch.trim().toLowerCase();
    if (q) {
      items = items.filter(
        (i) =>
          (i.title || "").toLowerCase().includes(q) ||
          (i.platform_label || "").toLowerCase().includes(q) ||
          (i.ext || "").toLowerCase().includes(q)
      );
    }
    if (state.vaultSort === "largest") {
      items.sort((a, b) => (b.filesize || 0) - (a.filesize || 0));
    } else if (state.vaultSort === "name") {
      items.sort((a, b) => (a.title || "").localeCompare(b.title || ""));
    } else {
      items.sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
    }

    dom.vaultEmptyState.classList.toggle("hidden", items.length > 0);
    dom.vaultGrid.innerHTML = items
      .map((item) => {
        const isFile = item.media_type === "file";
        const safeItemTitle = cleanDisplayTitle(item.title, cleanDisplayTitle(item.filename, "Saved File"));
        const thumbSrc = withAuthToken(
          item.media_type === "gif"
            ? `/api/library/${item.id}/stream`
            : item.thumbnail_url || ""
        );
        const durBadge =
          item.duration != null && !isFile
            ? `<span class="vault-badge-dark vault-dur mono">${formatTime(item.duration)}</span>`
            : "";
        const vaultPlaceholder = buildThumbPlaceholder(item.platform || "generic", (item.ext || item.platform_label || "MEDIA").toUpperCase(), true);
        const thumbBody = isFile && !thumbSrc
          ? `
            <div class="vault-file-thumb">
              <svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
                <polyline points="14 2 14 8 20 8"/>
              </svg>
              <span class="vault-file-ext">.${escapeHtml(item.ext || "file")}</span>
            </div>`
          : `
            ${thumbSrc
              ? `<img src="${escapeHtml(thumbSrc)}" alt="${escapeHtml(safeItemTitle)}" loading="lazy" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='flex';" />${vaultPlaceholder.replace('class="vault-thumb-placeholder"', 'class="vault-thumb-placeholder" style="display:none"')}`
              : vaultPlaceholder}
            <div class="vault-badges-tl">
              <span class="vault-badge-dark mono">${escapeHtml(item.ext)}</span>
              ${item.quality ? `<span class="vault-badge-dark mono">${escapeHtml(item.quality)}</span>` : ""}
            </div>
            ${durBadge}
            ${!isFile ? `<div class="play-hover-pill">
              <span class="play-circle">
                <svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor"><polygon points="7 4 20 12 7 20 7 4"/></svg>
              </span>
            </div>` : ""}`;

        const primaryAction = isFile
          ? state.isAndroid
            ? `<button type="button" class="btn btn-secondary btn-sm" data-vault-action="open" data-item-id="${item.id}">Open</button>`
            : `<a href="${withAuthToken(`/api/library/${item.id}/download`)}" download class="btn btn-secondary btn-sm">Download</a>`
          : `<button type="button" class="btn btn-secondary btn-sm" data-vault-action="play" data-item-id="${item.id}">Play</button>`;

        return `
          <article class="vault-card" data-item-id="${item.id}">
            <div class="vault-thumb-box" data-vault-action="${isFile ? "open" : "play"}" data-item-id="${item.id}">
              ${thumbBody}
            </div>
            <div class="vault-body">
              <h3 class="vault-title" title="${escapeHtml(safeItemTitle)}">${escapeHtml(safeItemTitle)}</h3>
              <div class="vault-meta mono">
                <span>${escapeHtml(item.platform_label)}</span>
                <span>·</span>
                <span>${formatBytes(item.filesize)}</span>
                ${item.trim_range ? `<span>· Trimmed</span>` : ""}
              </div>
              <div class="vault-actions">
                ${primaryAction}
                <div style="display:flex;gap:0.3rem;">
                  ${state.isAndroid ? `<button type="button" class="btn btn-secondary btn-sm" data-vault-action="share" data-item-id="${item.id}">Share</button>` : ""}
                  <a href="${withAuthToken(`/api/library/${item.id}/download`)}" download class="btn btn-primary btn-sm">Save</a>
                  <button type="button" class="btn btn-danger-ghost btn-sm" data-vault-action="delete" data-item-id="${item.id}" title="Delete from Vault">Delete</button>
                </div>
              </div>
            </div>
          </article>`;
      })
      .join("");
  }

  // --------------------------------------------------------------------------
  // Interactive Studio Player Modal (Video Snapshots + Live Audio Spectrum)
  // --------------------------------------------------------------------------
  function openPlayerModal(item) {
    activePlayerItem = item;
    stopSpectrumLoop();

    dom.playerTitle.textContent = item.title;
    dom.playerBadge.textContent = `${item.ext.toUpperCase()} · ${formatBytes(item.filesize)}`;
    dom.playerSaveLink.href = withAuthToken(`/api/library/${item.id}/download`);
    dom.playerSaveLink.setAttribute("download", item.filename);

    const streamUrl = withAuthToken(`/api/library/${item.id}/stream`);

    // Hide all stages first
    dom.videoPlayer.classList.add("hidden");
    dom.audioDeck.classList.add("hidden");
    dom.gifStage.classList.add("hidden");
    dom.snapshotBtn.classList.add("hidden");
    dom.speedControlWrap.classList.add("hidden");
    dom.loopControlWrap.classList.add("hidden");
    dom.videoPlayer.pause();
    dom.audioPlayer.pause();
    dom.playbackSpeedSelect.value = "1";
    dom.loopToggle.checked = false;

    if (item.media_type === "video") {
      dom.videoPlayer.src = streamUrl;
      dom.videoPlayer.classList.remove("hidden");
      dom.snapshotBtn.classList.remove("hidden");
      dom.speedControlWrap.classList.remove("hidden");
      dom.loopControlWrap.classList.remove("hidden");
      dom.videoPlayer.playbackRate = 1;
      dom.videoPlayer.loop = false;
      dom.videoPlayer.play().catch(() => {});
    } else if (item.media_type === "audio") {
      dom.audioDeck.classList.remove("hidden");
      dom.speedControlWrap.classList.remove("hidden");
      dom.loopControlWrap.classList.remove("hidden");
      dom.audioTrackName.textContent = item.title;
      dom.audioTrackSub.textContent = `${item.platform_label} · ${item.ext.toUpperCase()} · ${formatBytes(item.filesize)}`;
      if (item.thumbnail_url) {
        dom.audioCover.src = withAuthToken(item.thumbnail_url);
        dom.audioCover.classList.remove("hidden");
      } else {
        dom.audioCover.classList.add("hidden");
      }
      dom.audioPlayer.src = streamUrl;
      dom.audioPlayer.playbackRate = 1;
      dom.audioPlayer.loop = false;
      drawIdleSpectrum();
      dom.audioPlayer.play().catch(() => {});
    } else {
      dom.gifPreviewImg.src = streamUrl;
      dom.gifStage.classList.remove("hidden");
    }

    dom.playerModal.classList.remove("hidden");
  }

  function closePlayerModal() {
    stopSpectrumLoop();
    dom.videoPlayer.pause();
    dom.videoPlayer.removeAttribute("src");
    dom.videoPlayer.load();
    dom.audioPlayer.pause();
    dom.audioPlayer.removeAttribute("src");
    dom.audioPlayer.load();
    dom.gifPreviewImg.removeAttribute("src");
    dom.playerModal.classList.add("hidden");
    activePlayerItem = null;
  }

  function captureVideoSnapshot() {
    const vid = dom.videoPlayer;
    if (!vid.videoWidth || !vid.videoHeight) {
      toast("Wait for video frame to load before snapping.", "err");
      return;
    }
    const canvas = document.createElement("canvas");
    canvas.width = vid.videoWidth;
    canvas.height = vid.videoHeight;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(vid, 0, 0, canvas.width, canvas.height);
    canvas.toBlob((blob) => {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const stamp = formatTime(vid.currentTime).replace(/:/g, "-");
      const base = (activePlayerItem?.title || "frame").replace(/[^a-z0-9_-]+/gi, "_").slice(0, 40);
      a.href = url;
      a.download = `${base}_${stamp}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`Captured frame at ${formatTime(vid.currentTime)}`, "ok");
    }, "image/png");
  }

  function ensureAudioAnalyser() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return false;
      audioCtx = new Ctx();
      audioSourceNode = audioCtx.createMediaElementSource(dom.audioPlayer);
      analyserNode = audioCtx.createAnalyser();
      analyserNode.fftSize = 128;
      analyserNode.smoothingTimeConstant = 0.82;
      audioSourceNode.connect(analyserNode);
      analyserNode.connect(audioCtx.destination);
    }
    if (audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return true;
  }

  function drawIdleSpectrum() {
    const canvas = dom.spectrumCanvas;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    const bars = 48;
    const gap = 4;
    const barW = (w - gap * (bars + 1)) / bars;
    for (let i = 0; i < bars; i++) {
      const x = gap + i * (barW + gap);
      const bh = 6 + Math.sin(i * 0.45) * 4 + 4;
      ctx.fillStyle = "hsla(36, 20%, 88%, 0.16)";
      ctx.beginPath();
      ctx.roundRect(x, h - bh - 12, barW, bh, 3);
      ctx.fill();
    }
  }

  function startSpectrumLoop() {
    if (!ensureAudioAnalyser()) return;
    stopSpectrumLoop();
    const canvas = dom.spectrumCanvas;
    const ctx = canvas.getContext("2d");
    const bufferLen = analyserNode.frequencyBinCount;
    const dataArray = new Uint8Array(bufferLen);
    const bars = 48;
    const peaks = new Float32Array(bars);

    const renderFrame = () => {
      spectrumRaf = requestAnimationFrame(renderFrame);
      analyserNode.getByteFrequencyData(dataArray);
      const w = canvas.width;
      const h = canvas.height;
      ctx.clearRect(0, 0, w, h);

      const gap = 4;
      const barW = (w - gap * (bars + 1)) / bars;
      for (let i = 0; i < bars; i++) {
        const binIdx = Math.min(bufferLen - 1, Math.floor((i / bars) * (bufferLen * 0.82)));
        const norm = dataArray[binIdx] / 255;
        const barH = Math.max(5, norm * (h - 28));
        if (barH > peaks[i]) peaks[i] = barH;
        else peaks[i] = Math.max(barH, peaks[i] - 1.3);

        const x = gap + i * (barW + gap);
        const y = h - barH - 10;

        // Warm Braun vermilion-to-amber studio metering gradient
        const hue = 14 + norm * 24;
        ctx.fillStyle = `hsl(${hue}, 88%, ${48 + norm * 14}%)`;
        ctx.beginPath();
        ctx.roundRect(x, y, barW, barH, 3);
        ctx.fill();

        // Crisp peak indicator cap
        ctx.fillStyle = "hsla(38, 45%, 94%, 0.78)";
        ctx.fillRect(x, h - peaks[i] - 14, barW, 2.5);
      }
    };
    renderFrame();
  }

  function stopSpectrumLoop() {
    if (spectrumRaf) {
      cancelAnimationFrame(spectrumRaf);
      spectrumRaf = null;
    }
  }

  // --------------------------------------------------------------------------
  // Settings Modal: Telegram Account (Private Chats) & GitHub App Updates
  // --------------------------------------------------------------------------
  function openSettingsModal() {
    if (!dom.settingsModal) return;
    dom.settingsModal.classList.remove("hidden");
    loadTelegramStatus();
    loadAppUpdateConfig();
    loadDiagnostics();
  }

  function closeSettingsModal() {
    if (!dom.settingsModal) return;
    dom.settingsModal.classList.add("hidden");
  }

  function renderTelegramAuthState(st) {
    const connected = Boolean(st?.connected);
    const avail = st?.telethon_available !== false;
    const who = st?.username ? `${st.user_name || "Connected"} (@${st.username})` : st?.user_name || "Connected";

    // Sync dedicated Telegram tab banner
    if (dom.tgTabBadge && dom.tgTabStatusText && dom.tgTabConnectBtn) {
      dom.tgTabBadge.classList.toggle("tag-ok", connected);
      if (connected) {
        dom.tgTabBadge.textContent = st?.username ? `Connected · @${st.username}` : "Connected";
        dom.tgTabStatusText.textContent = `Signed in as ${who}. Private chats, channels & large files (up to 2 GB) are unlocked.`;
        dom.tgTabConnectBtn.textContent = "Manage";
      } else if (!avail) {
        dom.tgTabBadge.textContent = "Public Ready";
        dom.tgTabStatusText.textContent = "Public channel posts (t.me/channel/123) work instantly without login.";
        dom.tgTabConnectBtn.textContent = "Settings";
      } else {
        dom.tgTabBadge.textContent = "Public Ready";
        dom.tgTabStatusText.textContent = "Public posts work instantly. Connect your Telegram account for private chats & large files (up to 2 GB).";
        dom.tgTabConnectBtn.textContent = "Connect Account";
      }
    }

    // Restore saved API ID / masked phone; API hash is never sent back to UI.
    if (st?.saved_api_id && dom.tgApiIdInput && !dom.tgApiIdInput.value) dom.tgApiIdInput.value = st.saved_api_id;
    if (dom.tgApiHashInput) {
      dom.tgApiHashInput.placeholder = st?.configured
        ? "Saved on this phone (leave blank to reuse)"
        : "32-character hex hash";
    }
    if (dom.tgPhoneInput && !dom.tgPhoneInput.value) {
      dom.tgPhoneInput.placeholder = st?.phone_masked
        ? `Saved: ${st.phone_masked} (leave blank to reuse)`
        : "+923001234567";
    }
    if (dom.tgClearConfigBtn) {
      dom.tgClearConfigBtn.classList.toggle("hidden", !(st?.configured && !connected));
    }
    if (!dom.tgStatusBadge) return;
    dom.tgStatusBadge.classList.toggle("tag-ok", connected);
    if (!avail) {
      dom.tgStatusBadge.textContent = "Unavailable";
      dom.tgStatusDetail.textContent = `Telegram runtime failed to load${st?.telethon_error ? `: ${st.telethon_error}` : ""}. Public t.me links still work.`;
      dom.tgStatusDetail.classList.remove("hidden");
      dom.tgStepCredentials.classList.add("hidden");
      dom.tgCodeWrap.classList.add("hidden");
      dom.tg2faWrap.classList.add("hidden");
      dom.tgConnectedActions.classList.add("hidden");
      return;
    }

    if (connected) {
      dom.tgStatusBadge.textContent = "Connected";
      dom.tgStatusDetail.textContent = `Signed in locally as ${who}${st.phone_masked ? ` · ${st.phone_masked}` : ""}. Private chats & large files (up to 2 GB) are ready.`;
      dom.tgStatusDetail.classList.remove("hidden");
      dom.tgStepCredentials.classList.add("hidden");
      dom.tgCodeWrap.classList.add("hidden");
      dom.tg2faWrap.classList.add("hidden");
      dom.tgConnectedActions.classList.remove("hidden");
    } else {
      dom.tgStatusBadge.textContent = "Not Connected";
      if (st?.error) {
        dom.tgStatusDetail.textContent = st.error;
        dom.tgStatusDetail.classList.remove("hidden");
      } else {
        dom.tgStatusDetail.classList.add("hidden");
      }
      dom.tgStepCredentials.classList.remove("hidden");
      dom.tgCodeWrap.classList.add("hidden");
      dom.tg2faWrap.classList.add("hidden");
      dom.tgConnectedActions.classList.add("hidden");
    }
  }

  async function loadTelegramStatus() {
    try {
      const res = await fetch("/api/telegram/status");
      if (!res.ok) return;
      const st = await res.json();
      renderTelegramAuthState(st);
    } catch {}
  }

  async function tgSendCode() {
    const apiId = Number((dom.tgApiIdInput?.value || "").trim());
    const apiHash = (dom.tgApiHashInput?.value || "").trim();
    const phone = (dom.tgPhoneInput?.value || "").trim();
    // Blank fields reuse the one-time saved setup on this phone.
    if ((!apiId && !dom.tgApiHashInput?.placeholder?.startsWith("Saved")) || (!apiHash && !phone && !apiId)) {
      const msg = "Enter API ID, API Hash, and Phone Number with country code (e.g. +923001234567).";
      if (dom.tgStatusDetail) {
        dom.tgStatusDetail.textContent = msg;
        dom.tgStatusDetail.classList.remove("hidden");
      }
      toast(msg, "err");
      return;
    }
    dom.tgSendCodeBtn.disabled = true;
    dom.tgSendCodeBtn.textContent = "Connecting…";
    if (dom.tgStatusDetail) {
      dom.tgStatusDetail.textContent = "Connecting to Telegram servers (trying Obfuscated2 / Abridged)…";
      dom.tgStatusDetail.classList.remove("hidden");
    }
    try {
      const res = await fetch("/api/telegram/send-code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_id: apiId, api_hash: apiHash, phone }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not send Telegram code.");
      if (data.status === "already_connected") {
        toast("Telegram account already connected!", "ok");
        await loadTelegramStatus();
      } else {
        dom.tgStepCredentials.classList.add("hidden");
        dom.tgCodeWrap.classList.remove("hidden");
        dom.tg2faWrap.classList.add("hidden");
        const viaTxt = data.via ? ` via ${data.via}` : "";
        dom.tgStatusDetail.textContent = `Verification code sent to ${data.phone_masked || phone}${viaTxt}. Check your Telegram app.`;
        dom.tgStatusDetail.classList.remove("hidden");
        dom.tgCodeInput.value = "";
        dom.tgCodeInput.focus();
        toast("Login code sent to your Telegram app", "ok");
      }
    } catch (err) {
      const msg = err.message || "Failed to send Telegram code.";
      if (dom.tgStatusDetail) {
        dom.tgStatusDetail.textContent = `Error: ${msg}`;
        dom.tgStatusDetail.classList.remove("hidden");
      }
      if (dom.tgClearConfigBtn) dom.tgClearConfigBtn.classList.remove("hidden");
      toast(msg, "err");
    } finally {
      dom.tgSendCodeBtn.disabled = false;
      dom.tgSendCodeBtn.textContent = "Send Telegram Code";
    }
  }

  async function tgVerifyCode() {
    const code = (dom.tgCodeInput?.value || "").trim();
    if (!code) {
      toast("Enter the login code from Telegram.", "err");
      return;
    }
    dom.tgVerifyCodeBtn.disabled = true;
    dom.tgVerifyCodeBtn.textContent = "Verifying…";
    try {
      const res = await fetch("/api/telegram/verify-code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Invalid Telegram code.");
      if (data.status === "2fa_required") {
        dom.tgCodeWrap.classList.add("hidden");
        dom.tg2faWrap.classList.remove("hidden");
        dom.tgStatusDetail.textContent = "Two-Step Verification is enabled on your account. Enter your cloud password.";
        dom.tgStatusDetail.classList.remove("hidden");
        dom.tg2faInput.value = "";
        dom.tg2faInput.focus();
      } else {
        toast("Telegram connected! Private chats are now unlocked.", "ok");
        await loadTelegramStatus();
      }
    } catch (err) {
      const msg = err.message || "Code verification failed.";
      if (dom.tgStatusDetail) {
        dom.tgStatusDetail.textContent = `Error: ${msg}`;
        dom.tgStatusDetail.classList.remove("hidden");
      }
      toast(msg, "err");
    } finally {
      dom.tgVerifyCodeBtn.disabled = false;
      dom.tgVerifyCodeBtn.textContent = "Verify Code";
    }
  }

  async function tgVerify2fa() {
    const password = dom.tg2faInput?.value || "";
    if (!password) {
      toast("Enter your Telegram 2FA password.", "err");
      return;
    }
    dom.tgVerify2faBtn.disabled = true;
    dom.tgVerify2faBtn.textContent = "Unlocking…";
    try {
      const res = await fetch("/api/telegram/verify-2fa", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Incorrect 2FA password.");
      dom.tg2faInput.value = "";
      toast("Telegram account unlocked!", "ok");
      await loadTelegramStatus();
    } catch (err) {
      const msg = err.message || "2FA verification failed.";
      if (dom.tgStatusDetail) {
        dom.tgStatusDetail.textContent = `Error: ${msg}`;
        dom.tgStatusDetail.classList.remove("hidden");
      }
      toast(msg, "err");
    } finally {
      dom.tgVerify2faBtn.disabled = false;
      dom.tgVerify2faBtn.textContent = "Unlock Account";
    }
  }

  async function tgLogout() {
    if (dom.tgLogoutBtn) dom.tgLogoutBtn.disabled = true;
    if (dom.tgClearConfigBtn) dom.tgClearConfigBtn.disabled = true;
    try {
      await fetch("/api/telegram/logout", { method: "POST" });
      if (dom.tgApiIdInput) dom.tgApiIdInput.value = "";
      if (dom.tgApiHashInput) dom.tgApiHashInput.value = "";
      if (dom.tgPhoneInput) dom.tgPhoneInput.value = "";
      toast("Telegram disconnected and all local API keys & session files removed", "ok");
      await loadTelegramStatus();
    } catch {
      toast("Could not disconnect Telegram.", "err");
    } finally {
      if (dom.tgLogoutBtn) dom.tgLogoutBtn.disabled = false;
      if (dom.tgClearConfigBtn) dom.tgClearConfigBtn.disabled = false;
    }
  }

  async function tgQrLogin() {
    const apiId = Number((dom.tgApiIdInput?.value || "").trim());
    const apiHash = (dom.tgApiHashInput?.value || "").trim();
    if (dom.tgQrBtn) { dom.tgQrBtn.disabled = true; dom.tgQrBtn.textContent = "Starting QR…"; }
    if (dom.tgStatusDetail) {
      dom.tgStatusDetail.textContent = "Connecting to Telegram for QR Login…";
      dom.tgStatusDetail.classList.remove("hidden");
    }
    try {
      const res = await fetch("/api/telegram/qr-start", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_id: apiId || 0, api_hash: apiHash }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "QR login failed.");
      if (data.status === "already_connected") { toast("Already connected.", "ok"); loadTelegramStatus(); return; }
      const qrHref = String(data.qr_url || "");
      dom.tgStatusDetail.innerHTML =
        `Approve in Telegram (Settings → Devices → Link Desktop Device) or tap: ` +
        `<a href="${escapeHtml(qrHref)}" class="btn btn-primary btn-sm" style="display:inline-flex;margin:6px 0;">Open in Telegram App</a> ` +
        `<span style="word-break:break-all;display:block;opacity:0.85;">${escapeHtml(qrHref)}</span>`;
      dom.tgStatusDetail.classList.remove("hidden");
      for (let i = 0; i < 15; i++) {
        const wr = await fetch("/api/telegram/qr-wait", { method: "POST" });
        const wd = await wr.json();
        if (wd.status === "connected") { toast("Telegram connected!", "ok"); loadTelegramStatus(); return; }
        if (wd.status === "2fa_required") {
          dom.tgStepCredentials.classList.add("hidden");
          dom.tg2faWrap.classList.remove("hidden");
          dom.tgStatusDetail.textContent = "Two-Step Verification enabled. Enter your Telegram cloud password.";
          return;
        }
      }
      const timeoutMsg = "QR login timed out before approval. Tap QR Login again for a fresh link.";
      dom.tgStatusDetail.textContent = timeoutMsg;
      toast(timeoutMsg, "err");
    } catch (err) {
      const msg = err.message || "QR login failed.";
      if (dom.tgStatusDetail) {
        dom.tgStatusDetail.textContent = `Error: ${msg}`;
        dom.tgStatusDetail.classList.remove("hidden");
      }
      toast(msg, "err");
    } finally {
      if (dom.tgQrBtn) { dom.tgQrBtn.disabled = false; dom.tgQrBtn.textContent = "QR Login"; }
    }
  }

  async function loadAppUpdateConfig() {
    try {
      const res = await fetch("/api/app-update/config");
      if (!res.ok) return;
      const cfg = await res.json();
      if (dom.appVerLabel && cfg.current_version) {
        dom.appVerLabel.textContent = `v${cfg.current_version}`;
      }
      if (dom.updateRepoInput && cfg.github_repo) {
        dom.updateRepoInput.value = cfg.github_repo;
      }
    } catch {}
  }

  async function checkAppUpdate() {
    const repo = (dom.updateRepoInput?.value || "").trim();
    dom.checkAppUpdateBtn.disabled = true;
    dom.checkAppUpdateBtn.textContent = "Checking…";
    state.pendingUpdate = null;
    dom.installAppUpdateBtn.classList.add("hidden");
    try {
      if (state.isAndroid && repo) {
        await fetch("/api/app-update/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ github_repo: repo }),
        });
      }
      const qs = repo ? `?repo=${encodeURIComponent(repo)}` : "";
      const res = await fetch(`/api/app-update/check${qs}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Update check failed.");

      dom.appUpdateResult.classList.remove("hidden");
      if (data.update_available && data.apk_url) {
        state.pendingUpdate = data;
        const sizeLabel = data.apk_size ? ` (${formatBytes(data.apk_size)})` : "";
        dom.appUpdateMsg.textContent = `Update available: v${data.latest_version}${sizeLabel}${data.release_notes ? ` — ${data.release_notes.slice(0, 160)}` : ""}`;
        dom.installAppUpdateBtn.classList.remove("hidden");
        if (dom.appUpdateFallbackLink) {
          dom.appUpdateFallbackLink.href = data.release_url || dom.appUpdateFallbackLink.href;
          dom.appUpdateFallbackLink.classList.remove("hidden");
        }
        toast(`New ClipDock v${data.latest_version} available!`, "ok");
      } else {
        dom.appUpdateMsg.textContent = data.message || `ClipDock v${data.current_version || "3.2.7"} is up to date.`;
      }
    } catch (err) {
      dom.appUpdateResult.classList.remove("hidden");
      dom.appUpdateMsg.textContent = err.message || "Could not check GitHub Releases.";
    } finally {
      dom.checkAppUpdateBtn.disabled = false;
      dom.checkAppUpdateBtn.textContent = "Check for Updates";
    }
  }

  let updateAbort = null;
  let updateAwaitingPermission = false;
  document.addEventListener("visibilitychange", () => {
    // Returned from Install unknown apps settings: resume automatically once.
    if (!document.hidden && updateAwaitingPermission && state.pendingUpdate?.apk_url) {
      updateAwaitingPermission = false;
      installAppUpdate();
    }
  });

  async function installAppUpdate() {
    if (!state.pendingUpdate?.apk_url) return;
    dom.installAppUpdateBtn.disabled = true;
    dom.installAppUpdateBtn.textContent = "Preparing update…";
    if (dom.cancelAppUpdateBtn) dom.cancelAppUpdateBtn.classList.remove("hidden");
    updateAbort = new AbortController();
    const abortTimer = setTimeout(() => updateAbort?.abort(), 21 * 60 * 1000);
    let pollTimer = null;
    const stopPoll = () => {
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    };
    pollTimer = setInterval(async () => {
      try {
        const pr = await fetch("/api/app-update/progress");
        if (!pr.ok) return;
        const p = await pr.json();
        if (p.active) {
          if (p.total_bytes > 0 && p.downloaded_bytes > 0) {
            const pctStr = `${Math.round(p.percent || 0)}%`;
            const szStr = `${formatBytes(p.downloaded_bytes)} / ${formatBytes(p.total_bytes)}`;
            dom.installAppUpdateBtn.textContent = `Downloading ${pctStr}…`;
            dom.appUpdateMsg.textContent = `${p.stage || "Downloading"} · ${pctStr} (${szStr})`;
          } else if (p.stage) {
            dom.installAppUpdateBtn.textContent = p.stage;
          }
        }
      } catch {}
    }, 500);

    try {
      const res = await fetch("/api/app-update/install", {
        method: "POST",
        signal: updateAbort.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          apk_url: state.pendingUpdate.apk_url,
          expected_sha256: state.pendingUpdate.expected_sha256 || "",
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "APK verification or install failed.");
      dom.appUpdateMsg.textContent = data.message || "Launching Android package installer…";
      if (data.status === "permission_required") {
        updateAwaitingPermission = true;
        dom.installAppUpdateBtn.textContent = "Tap to Continue Update";
      }
      toast(data.message || "Opening installer…", "ok");
    } catch (err) {
      const msg = err.name === "AbortError"
        ? "Update download cancelled or timed out. Tap Download & Install Update to retry, or open the GitHub release in browser."
        : (err.message || "Update install failed.");
      toast(msg, "err");
      dom.appUpdateMsg.textContent = msg;
      if (dom.appUpdateFallbackLink) dom.appUpdateFallbackLink.classList.remove("hidden");
    } finally {
      clearTimeout(abortTimer);
      stopPoll();
      if (dom.cancelAppUpdateBtn) dom.cancelAppUpdateBtn.classList.add("hidden");
      dom.installAppUpdateBtn.disabled = false;
      if (!updateAwaitingPermission) dom.installAppUpdateBtn.textContent = "Download & Install Update";
    }
  }

  async function updateYtDlpEngine() {
    if (!state.isAndroid) {
      toast("yt-dlp updates run directly inside the Android app.", "info");
      return;
    }
    dom.updateYtDlpBtn.disabled = true;
    dom.updateYtDlpBtn.textContent = "Updating yt-dlp…";
    dom.engineStatusText.textContent = "Updating…";
    try {
      const r = await fetch("/api/update-engine", { method: "POST" });
      const u = await r.json();
      if (!r.ok) throw new Error(u.detail || "Update failed");
      dom.engineStatusText.textContent = "Turbo Ready";
      toast(u.status === "DONE" ? `Updated yt-dlp to ${u.yt_dlp_version}` : `yt-dlp is up to date (${u.yt_dlp_version})`, "ok");
    } catch (e) {
      dom.engineStatusText.textContent = "Turbo Ready";
      toast(e.message || "yt-dlp update check failed", "err");
    } finally {
      dom.updateYtDlpBtn.disabled = false;
      dom.updateYtDlpBtn.textContent = "Update yt-dlp Extractor";
    }
  }

  // --------------------------------------------------------------------------
  // Diagnostics & Performance Support Log
  // --------------------------------------------------------------------------
  let lastDiagReportText = "";

  async function loadDiagnostics() {
    if (!dom.diagLogPreview) return;
    try {
      const [sumRes, repRes] = await Promise.all([
        fetch("/api/diagnostics"),
        fetch("/api/diagnostics/report"),
      ]);
      const summary = sumRes.ok ? await sumRes.json() : null;
      const report = repRes.ok ? await repRes.text() : "Diagnostics endpoint unavailable.";
      lastDiagReportText = report;
      dom.diagLogPreview.textContent = report;

      if (summary) {
        const errs = Number(summary.failure_count || 0);
        if (dom.diagErrorBadge) {
          dom.diagErrorBadge.textContent = errs === 1 ? "1 Error" : `${errs} Errors`;
          dom.diagErrorBadge.classList.toggle("tag-ok", errs === 0);
        }
        if (dom.diagPills) {
          const pills = [];
          const tgCrypto = summary.telegram_crypto || "unknown";
          pills.push(`<span class="diag-pill ${tgCrypto === "libcrypto-C" ? "ok" : "warn"}">TG Crypto: ${escapeHtml(tgCrypto)}</span>`);
          pills.push(`<span class="diag-pill ${summary.ejs_daemon ? "ok" : ""}">YT Warm Solver: ${summary.ejs_daemon ? "ON" : "OFF"}</span>`);
          const ps = summary.platform_stats || {};
          Object.keys(ps).forEach((plat) => {
            const st = ps[plat];
            if (st && st.avg_start_ms > 0) {
              const sec = (st.avg_start_ms / 1000).toFixed(1);
              pills.push(`<span class="diag-pill">${escapeHtml(plat)}: ${sec}s avg (${st.samples})</span>`);
            }
          });
          dom.diagPills.innerHTML = pills.join("");
        }
        if (dom.diagIssuesBox) {
          const issues = Array.isArray(summary.detected_issues) ? summary.detected_issues : [];
          if (issues.length > 0) {
            dom.diagIssuesBox.innerHTML = issues.map((x) => `<div>• ${escapeHtml(x)}</div>`).join("");
            dom.diagIssuesBox.classList.remove("hidden");
          } else {
            dom.diagIssuesBox.classList.add("hidden");
          }
        }
      }
    } catch (err) {
      dom.diagLogPreview.textContent = `Could not load diagnostics: ${err.message || "unknown error"}`;
    }
  }

  async function copyDiagnosticsReport() {
    if (!lastDiagReportText) await loadDiagnostics();
    const text = lastDiagReportText || dom.diagLogPreview?.textContent || "";
    if (!text) return;
    try {
      if (window.ClipDockNative && window.ClipDockNative.copyText) {
        if (window.ClipDockNative.copyText("ClipDock Diagnostics", text)) {
          toast("Diagnostics report copied — paste it into chat anytime!", "ok");
          return;
        }
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        toast("Diagnostics report copied!", "ok");
        return;
      }
    } catch {}
    toast("Select & copy the log box above.", "info");
  }

  async function shareDiagnosticsReport() {
    try {
      const res = await fetch("/api/diagnostics/export", { method: "POST" });
      const data = await res.json();
      const text = data.report || lastDiagReportText || "";
      if (data.exported_to_downloads) {
        toast(`Saved ${data.saved_path}`, "ok");
      }
      if (window.ClipDockNative && window.ClipDockNative.shareText && text) {
        window.ClipDockNative.shareText("ClipDock Diagnostics Report", text);
      } else if (text) {
        const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = data.filename || "ClipDock_Diagnostics.txt";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1500);
      }
    } catch (err) {
      toast(err.message || "Could not export diagnostics.", "err");
    }
  }

  async function clearDiagnosticsLog() {
    try {
      await fetch("/api/diagnostics/clear", { method: "POST" });
      toast("Diagnostics log cleared.", "ok");
      await loadDiagnostics();
    } catch {}
  }

  // --------------------------------------------------------------------------
  // Event Bindings & Drag-and-Drop URL Catcher
  // --------------------------------------------------------------------------
  function bindEvents() {
    // Topbar tabs, mobile bottom nav & brand
    [dom.tabCapture, dom.tabQueue, dom.tabVault].forEach((tab) => {
      if (tab) tab.addEventListener("click", () => switchView(tab.dataset.view));
    });
    document.querySelectorAll(".mobile-bottom-nav .bnav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    dom.brandHome.addEventListener("click", (e) => {
      e.preventDefault();
      switchView("capture");
    });
    document.querySelectorAll("[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.nav));
    });
    dom.openFullQueueBtn.addEventListener("click", () => switchView("queue"));

    // Quick Save Preset Chips & Instant Quick Save button
    document.querySelectorAll("[data-quick-preset]").forEach((chip) => {
      chip.addEventListener("click", () => applyQuickPreset(chip.dataset.quickPreset));
    });
    document.querySelectorAll("[data-ig-dp-mode]").forEach((pill) => {
      pill.addEventListener("click", () => applyIgDpMode(pill.dataset.igDpMode));
    });
    applyIgDpMode(state.igDpMode);
    if (dom.quickSaveBtn) {
      dom.quickSaveBtn.addEventListener("click", quickSaveNow);
    }

    // Theme, sound & settings triggers
    dom.themeToggle.addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    });
    dom.soundToggle.addEventListener("click", () => {
      applySoundPref(!state.soundEnabled);
      if (state.soundEnabled) playCompletionChime();
    });
    if (dom.settingsSoundToggle) {
      dom.settingsSoundToggle.addEventListener("change", () => {
        applySoundPref(dom.settingsSoundToggle.checked);
        if (state.soundEnabled) playCompletionChime();
      });
    }
    if (dom.settingsBtn) {
      dom.settingsBtn.addEventListener("click", openSettingsModal);
    }
    if (dom.openTgSettingsBtn) {
      dom.openTgSettingsBtn.addEventListener("click", openSettingsModal);
    }
    if (dom.closeSettingsBtn) {
      dom.closeSettingsBtn.addEventListener("click", closeSettingsModal);
    }
    if (dom.settingsModal) {
      dom.settingsModal.addEventListener("click", (e) => {
        if (e.target === dom.settingsModal) closeSettingsModal();
      });
    }
    if (dom.tgSendCodeBtn) dom.tgSendCodeBtn.addEventListener("click", tgSendCode);
    if (dom.tgQrBtn) dom.tgQrBtn.addEventListener("click", tgQrLogin);
    if (dom.tgVerifyCodeBtn) dom.tgVerifyCodeBtn.addEventListener("click", tgVerifyCode);
    if (dom.tgResetAuthBtn) {
      dom.tgResetAuthBtn.addEventListener("click", () => {
        dom.tgCodeWrap.classList.add("hidden");
        dom.tg2faWrap.classList.add("hidden");
        dom.tgStepCredentials.classList.remove("hidden");
      });
    }
    if (dom.tgVerify2faBtn) dom.tgVerify2faBtn.addEventListener("click", tgVerify2fa);
    if (dom.tgLogoutBtn) dom.tgLogoutBtn.addEventListener("click", tgLogout);
    if (dom.tgClearConfigBtn) dom.tgClearConfigBtn.addEventListener("click", tgLogout);
    if (dom.checkAppUpdateBtn) dom.checkAppUpdateBtn.addEventListener("click", checkAppUpdate);
    if (dom.installAppUpdateBtn) dom.installAppUpdateBtn.addEventListener("click", installAppUpdate);
    if (dom.cancelAppUpdateBtn) dom.cancelAppUpdateBtn.addEventListener("click", async () => {
      try { await fetch("/api/app-update/cancel", { method: "POST" }); } catch {}
      updateAbort?.abort();
    });
    if (dom.updateYtDlpBtn) dom.updateYtDlpBtn.addEventListener("click", updateYtDlpEngine);
    if (dom.diagCopyBtn) dom.diagCopyBtn.addEventListener("click", copyDiagnosticsReport);
    if (dom.diagShareBtn) dom.diagShareBtn.addEventListener("click", shareDiagnosticsReport);
    if (dom.diagRefreshBtn) dom.diagRefreshBtn.addEventListener("click", loadDiagnostics);
    if (dom.diagClearBtn) dom.diagClearBtn.addEventListener("click", clearDiagnosticsLog);

    // 4-mode capture switcher: Social / Telegram / Files / Batch
    dom.btnSingleMode.addEventListener("click", () => switchInputMode("single"));
    if (dom.btnTelegramMode) {
      dom.btnTelegramMode.addEventListener("click", () => switchInputMode("telegram"));
    }
    if (dom.btnFileMode) {
      dom.btnFileMode.addEventListener("click", () => switchInputMode("file"));
    }
    dom.btnBatchMode.addEventListener("click", () => switchInputMode("batch"));

    // Dedicated Telegram form
    if (dom.tgUrlInput) {
      dom.tgUrlInput.addEventListener("input", () => {
        const val = dom.tgUrlInput.value.trim();
        dom.clearTgUrlBtn?.classList.toggle("hidden", !val);
        if (val) schedulePrewarm(val);
      });
    }
    if (dom.clearTgUrlBtn) {
      dom.clearTgUrlBtn.addEventListener("click", () => {
        dom.tgUrlInput.value = "";
        dom.clearTgUrlBtn.classList.add("hidden");
        hideAlert();
        dom.tgUrlInput.focus();
      });
    }
    if (dom.tgTabConnectBtn) {
      dom.tgTabConnectBtn.addEventListener("click", openSettingsModal);
    }
    if (dom.pasteTgBtn) {
      dom.pasteTgBtn.addEventListener("click", async () => {
        const text = await readClipboardText();
        if (text) {
          dom.tgUrlInput.value = text;
          dom.clearTgUrlBtn?.classList.remove("hidden");
          hideAlert();
          schedulePrewarm(text, true);
          toast("Telegram link pasted");
        } else {
          dom.tgUrlInput?.focus();
          toast("Clipboard is empty or paste manually.");
        }
      });
    }
    if (dom.inspectTgBtn) {
      dom.inspectTgBtn.addEventListener("click", () => {
        const u = (dom.tgUrlInput?.value || "").trim();
        if (!u) {
          showAlert("Paste a Telegram post link (t.me/channel/123 or t.me/c/…) to inspect.");
          dom.tgUrlInput?.focus();
          return;
        }
        inspectUrl(u);
      });
    }
    if (dom.telegramForm) {
      dom.telegramForm.addEventListener("submit", startTelegramDownload);
    }

    // Single URL dropbar
    dom.urlInput.addEventListener("input", () => updatePlatformChip(dom.urlInput.value));
    dom.urlInput.addEventListener("paste", () => {
      setTimeout(() => {
        const v = (dom.urlInput.value || "").trim();
        if (v) {
          updatePlatformChip(v);
          schedulePrewarm(v, true);
        }
      }, 0);
    });
    dom.clearUrlBtn.addEventListener("click", () => {
      dom.urlInput.value = "";
      updatePlatformChip("");
      hideAlert();
      dom.urlInput.focus();
    });

    dom.pasteBtn.addEventListener("click", async () => {
      const text = await readClipboardText();
      if (text) {
        dom.urlInput.value = text;
        updatePlatformChip(text);
        schedulePrewarm(text, true);
        hideAlert();
        toast("Link pasted — pre-warming for instant start");
      } else {
        dom.urlInput.focus();
        toast("Clipboard is empty or paste manually.");
      }
    });

    dom.inspectForm.addEventListener("submit", (e) => {
      e.preventDefault();
      inspectUrl(dom.urlInput.value);
    });

    // Direct Website File Manager form
    if (dom.fileUrlInput) {
      dom.fileUrlInput.addEventListener("input", () => {
        dom.clearFileUrlBtn.classList.toggle("hidden", !dom.fileUrlInput.value.trim());
        dom.fileProbeCard.classList.add("hidden");
      });
    }
    if (dom.clearFileUrlBtn) {
      dom.clearFileUrlBtn.addEventListener("click", () => {
        dom.fileUrlInput.value = "";
        dom.clearFileUrlBtn.classList.add("hidden");
        dom.fileProbeCard.classList.add("hidden");
        state.probedFile = null;
        hideAlert();
        dom.fileUrlInput.focus();
      });
    }
    if (dom.pasteFileBtn) {
      dom.pasteFileBtn.addEventListener("click", async () => {
        const text = await readClipboardText();
        if (text) {
          dom.fileUrlInput.value = text;
          dom.clearFileUrlBtn.classList.remove("hidden");
          hideAlert();
          probeDirectFileUrl();
        } else {
          dom.fileUrlInput.focus();
          toast("Clipboard is empty or paste manually.");
        }
      });
    }
    if (dom.probeFileBtn) {
      dom.probeFileBtn.addEventListener("click", probeDirectFileUrl);
    }
    if (dom.fileManagerForm) {
      dom.fileManagerForm.addEventListener("submit", startDirectFileDownload);
    }

    dom.inspectAlertClose.addEventListener("click", hideAlert);

    // Batch form
    dom.batchTextarea.addEventListener("input", updateBatchCount);
    dom.batchForm.addEventListener("submit", submitBatch);
    dom.batchModeSelect.addEventListener("change", () => {
      if (dom.batchModeSelect.value === "audio") {
        dom.batchContainerSelect.value = "mp3";
      } else if (["mp3", "m4a"].includes(dom.batchContainerSelect.value)) {
        dom.batchContainerSelect.value = "mp4";
      }
    });

    // Workbench controls
    dom.wbCloseBtn.addEventListener("click", closeWorkbench);
    dom.saveThumbBtn.addEventListener("click", () => {
      if (!state.inspected?.thumbnail) return;
      const safeName = `${(state.inspected.title || "cover").replace(/[^a-z0-9_-]+/gi, "_").slice(0, 50)}.jpg`;
      const href = withAuthToken(`/api/proxy-thumbnail?url=${encodeURIComponent(state.inspected.thumbnail)}&filename=${encodeURIComponent(safeName)}`);
      const a = document.createElement("a");
      a.href = href;
      a.download = safeName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast("Saving cover thumbnail", "ok");
    });

    document.querySelectorAll(".mode-segmented .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => setDownloadMode(btn.dataset.mode));
    });

    dom.videoContainerChips.querySelectorAll(".choice-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.videoContainer = chip.dataset.container;
        dom.videoContainerChips.querySelectorAll(".choice-chip").forEach((c) => c.classList.toggle("active", c === chip));
        updateFilenamePreview();
        updateDownloadCTA();
      });
    });

    dom.audioContainerChips.querySelectorAll(".choice-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.audioContainer = chip.dataset.container;
        dom.audioContainerChips.querySelectorAll(".choice-chip").forEach((c) => c.classList.toggle("active", c === chip));
        const lossless = state.audioContainer === "flac" || state.audioContainer === "wav";
        dom.audioBitrateGroup.classList.toggle("hidden", lossless);
        updateFilenamePreview();
        updateDownloadCTA();
      });
    });

    dom.bitrateChips.querySelectorAll(".choice-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.audioBitrate = chip.dataset.bitrate;
        dom.bitrateChips.querySelectorAll(".choice-chip").forEach((c) => c.classList.toggle("active", c === chip));
        updateDownloadCTA();
      });
    });

    dom.gifFpsChips.querySelectorAll(".choice-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.gifFps = Number(chip.dataset.fps);
        dom.gifFpsChips.querySelectorAll(".choice-chip").forEach((c) => c.classList.toggle("active", c === chip));
        updateDownloadCTA();
      });
    });

    dom.gifWidthChips.querySelectorAll(".choice-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.gifWidth = Number(chip.dataset.width);
        dom.gifWidthChips.querySelectorAll(".choice-chip").forEach((c) => c.classList.toggle("active", c === chip));
      });
    });

    dom.filenameTemplateInput.addEventListener("input", updateFilenamePreview);
    document.querySelectorAll(".token-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const tok = chip.dataset.token;
        const cur = dom.filenameTemplateInput.value;
        dom.filenameTemplateInput.value = cur ? `${cur} - ${tok}` : tok;
        updateFilenamePreview();
      });
    });

    dom.startDownloadBtn.addEventListener("click", startDownload);

    // Delegated click handlers for Queue lists
    [dom.liveDockList, dom.fullQueueList].forEach((container) => {
      container.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-job-action]");
        if (!btn) return;
        handleJobAction(btn.dataset.jobAction, btn.dataset.jobId);
      });
    });

    dom.clearFinishedJobsBtn.addEventListener("click", async () => {
      const doneJobs = state.jobs.filter((j) =>
        ["completed", "failed", "cancelled"].includes(j.status)
      );
      await Promise.all(doneJobs.map((j) => fetch(`/api/jobs/${j.job_id}`, { method: "DELETE" })));
      toast("Cleared finished transfers");
    });

    if (dom.retryFailedJobsBtn) {
      dom.retryFailedJobsBtn.addEventListener("click", async () => {
        const failed = state.jobs.filter((j) => j.status === "failed");
        if (!failed.length) return;
        dom.retryFailedJobsBtn.disabled = true;
        let count = 0;
        for (const j of failed) {
          try {
            const res = await fetch(`/api/jobs/${j.job_id}/retry`, { method: "POST" });
            if (res.ok) {
              const nj = await res.json();
              upsertJob(nj);
              await fetch(`/api/jobs/${j.job_id}`, { method: "DELETE" }).catch(() => {});
              count++;
            }
          } catch {}
        }
        dom.retryFailedJobsBtn.disabled = false;
        if (count > 0) toast(`Retrying ${count} failed transfer${count > 1 ? "s" : ""}`, "ok");
      });
    }

    // Vault filter, search, sort & card actions
    document.querySelectorAll(".filter-pills .mini-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        state.vaultFilter = pill.dataset.filter;
        document.querySelectorAll(".filter-pills .mini-pill").forEach((p) => p.classList.toggle("active", p === pill));
        renderVault();
      });
    });

    dom.vaultSearchInput.addEventListener("input", () => {
      state.vaultSearch = dom.vaultSearchInput.value;
      renderVault();
    });

    dom.vaultSortSelect.addEventListener("change", () => {
      state.vaultSort = dom.vaultSortSelect.value;
      renderVault();
    });

    dom.vaultGrid.addEventListener("click", async (e) => {
      const target = e.target.closest("[data-vault-action]");
      if (!target) return;
      const action = target.dataset.vaultAction;
      const id = target.dataset.itemId;
      const item = state.library.find((i) => i.id === id);
      if (!item) return;

      if (action === "play") {
        openPlayerModal(item);
      } else if (action === "open") {
        await openVaultFile(id);
      } else if (action === "share") {
        fetch(`/api/library/${id}/share`, { method: "POST" }).catch(() => {});
      } else if (action === "delete") {
        const res = await fetch(`/api/library/${id}`, { method: "DELETE" });
        if (res.ok) toast("Deleted from Vault");
      }
    });

    // Studio Player Modal controls
    dom.closePlayerBtn.addEventListener("click", closePlayerModal);
    dom.playerModal.addEventListener("click", (e) => {
      if (e.target === dom.playerModal) closePlayerModal();
    });
    dom.snapshotBtn.addEventListener("click", captureVideoSnapshot);
    dom.playbackSpeedSelect.addEventListener("change", () => {
      const rate = Number(dom.playbackSpeedSelect.value) || 1;
      dom.videoPlayer.playbackRate = rate;
      dom.audioPlayer.playbackRate = rate;
    });
    dom.loopToggle.addEventListener("change", () => {
      dom.videoPlayer.loop = dom.loopToggle.checked;
      dom.audioPlayer.loop = dom.loopToggle.checked;
    });
    dom.audioPlayer.addEventListener("play", startSpectrumLoop);
    dom.audioPlayer.addEventListener("pause", stopSpectrumLoop);
    dom.audioPlayer.addEventListener("ended", stopSpectrumLoop);

    // Keyboard shortcuts (⌘K / Ctrl+K focus URL, Escape closes modal)
    window.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        switchView("capture");
        if (state.inputMode === "batch") dom.batchTextarea.focus();
        else if (state.inputMode === "telegram" && dom.tgUrlInput) {
          dom.tgUrlInput.focus();
          dom.tgUrlInput.select();
        } else if (state.inputMode === "file" && dom.fileUrlInput) {
          dom.fileUrlInput.focus();
          dom.fileUrlInput.select();
        } else {
          dom.urlInput.focus();
          dom.urlInput.select();
        }
      } else if (e.key === "Escape") {
        if (dom.settingsModal && !dom.settingsModal.classList.contains("hidden")) {
          closeSettingsModal();
        } else if (!dom.playerModal.classList.contains("hidden")) {
          closePlayerModal();
        }
      }
    });

    // Global Drag & Drop URL support
    let dragCounter = 0;
    window.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragCounter++;
      dom.dropOverlay.classList.remove("hidden");
    });
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("dragleave", () => {
      dragCounter = Math.max(0, dragCounter - 1);
      if (dragCounter === 0) dom.dropOverlay.classList.add("hidden");
    });
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      dragCounter = 0;
      dom.dropOverlay.classList.add("hidden");
      const raw =
        e.dataTransfer?.getData("text/uri-list") ||
        e.dataTransfer?.getData("text/plain") ||
        "";
      const firstLine = raw
        .split(/\r?\n/)
        .map((s) => s.trim())
        .find((s) => /^(https?:\/\/|tg:\/\/)/i.test(s));
      if (firstLine) {
        switchView("capture");
        const plat = detectClientPlatform(firstLine);
        if (plat.key === "telegram") {
          switchInputMode("telegram");
          dom.tgUrlInput.value = firstLine;
          dom.clearTgUrlBtn?.classList.remove("hidden");
          schedulePrewarm(firstLine);
        } else if (DIRECT_FILE_EXT_RE.test(firstLine)) {
          switchInputMode("file");
          dom.fileUrlInput.value = firstLine;
          dom.clearFileUrlBtn.classList.remove("hidden");
          probeDirectFileUrl();
        } else {
          switchInputMode("single");
          dom.urlInput.value = firstLine;
          updatePlatformChip(firstLine);
          inspectUrl(firstLine);
        }
      }
    });
  }

  // --------------------------------------------------------------------------
  // Bootstrap
  // --------------------------------------------------------------------------
  async function loadInitialState() {
    try {
      const [libRes, jobsRes] = await Promise.all([
        fetch("/api/library"),
        fetch("/api/jobs"),
      ]);
      if (libRes.ok) {
        const libData = await libRes.json();
        state.library = libData.items || [];
        state.storageBytes = libData.storage_bytes || 0;
        renderVault();
      }
      if (jobsRes.ok) {
        const jobsData = await jobsRes.json();
        if (Array.isArray(jobsData)) {
          state.jobs = jobsData;
          state.jobs.forEach((j) => {
            if (j.status === "completed") state.completedNotified.add(j.job_id);
          });
          renderQueues();
        }
      }
    } catch {
      // SSE snapshot will still hydrate once connected
    }
  }

  function init() {
    applyTheme(state.theme);
    applySoundPref(state.soundEnabled);
    applyQuickPreset(state.quickPreset);
    updatePlatformChip("");
    initTimelineDragging();
    bindEvents();
    loadHealth();
    loadSamples();
    loadTelegramStatus();
    loadInitialState();
    connectSSE();

    window.receiveSharedUrl = (sharedText) => {
      if (!sharedText || !String(sharedText).trim()) return;
      const cleaned = String(sharedText).trim();
      switchView("capture");
      const plat = detectClientPlatform(cleaned);
      if (plat.key === "telegram") {
        switchInputMode("telegram");
        dom.tgUrlInput.value = cleaned;
        dom.clearTgUrlBtn?.classList.remove("hidden");
        schedulePrewarm(cleaned);
        toast("Telegram link received — tap Download Telegram");
      } else if (DIRECT_FILE_EXT_RE.test(cleaned)) {
        switchInputMode("file");
        dom.fileUrlInput.value = cleaned;
        dom.clearFileUrlBtn.classList.remove("hidden");
        probeDirectFileUrl();
      } else {
        switchInputMode("single");
        dom.urlInput.value = cleaned;
        updatePlatformChip(cleaned);
        toast("Link received — tap Quick Save or Trim & Inspect");
      }
    };

    window.clipDockHandleBack = () => {
      if (dom.settingsModal && !dom.settingsModal.classList.contains("hidden")) {
        closeSettingsModal();
        return true;
      }
      if (!dom.playerModal.classList.contains("hidden")) {
        closePlayerModal();
        return true;
      }
      if (!dom.workbench.classList.contains("hidden") && state.view === "capture") {
        closeWorkbench();
        return true;
      }
      if (state.view !== "capture") {
        switchView("capture");
        return true;
      }
      return false;
    };
  }

  document.addEventListener("DOMContentLoaded", init);
})();
