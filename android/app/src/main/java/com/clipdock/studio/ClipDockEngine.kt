package com.clipdock.studio

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ContentValues
import android.content.Context
import android.media.MediaScannerConnection
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Log
import androidx.core.app.NotificationCompat
import com.yausername.aria2c.Aria2c
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URI
import java.net.URL
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.regex.Pattern

class ClipDockEngine(private val context: Context) {

    companion object {
        private const val TAG = "ClipDockEngine"
        private const val CHANNEL_ID = "clipdock_transfers"
        private const val BUNDLED_YTDLP_STAMP = "2026.12.12"
        private const val INFO_CACHE_TTL_MS = 8 * 60 * 1000L
        private val ANSI_REGEX = Regex("\\u001B\\[[0-9;]*m")
        private val URL_EXTRACT_REGEX = Regex("((?:https?|tg)://[^\\s<>\"']+)", RegexOption.IGNORE_CASE)
        private val SPEED_REGEX = Pattern.compile("at\\s+([0-9.]+)\\s*(KiB|MiB|GiB|KB|MB|GB|B)/s")
        private val ARIA2_SPEED_REGEX = Pattern.compile("DL:([0-9.]+)\\s*(KiB|MiB|GiB|KB|MB|GB|B)")
        private val ARIA2_PCT_REGEX = Pattern.compile("\\((\\d+(?:\\.\\d+)?)%\\)")
        private val ARIA2_SIZE_REGEX = Pattern.compile("([0-9.]+)(KiB|MiB|GiB|B)/([0-9.]+)(KiB|MiB|GiB|B)")
        private val ARIA2_ETA_REGEX = Pattern.compile("ETA:(?:(\\d+)h)?(?:(\\d+)m)?(?:(\\d+)s)?")
        private val CD_FILENAME_STAR = Pattern.compile("filename\\*\\s*=\\s*(?:UTF-8''|utf-8'')?([^;\\r\\n]+)")
        private val CD_FILENAME_PLAIN = Pattern.compile("filename\\s*=\\s*\"?([^\";\\r\\n]+)\"?")

        private val DIRECT_FILE_EXTS = setOf(
            "apk", "xapk", "apks", "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz",
            "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "epub", "odt", "rtf",
            "exe", "msi", "dmg", "pkg", "deb", "rpm", "appimage", "iso", "img", "bin",
            "mp4", "mkv", "webm", "mov", "avi", "mp3", "m4a", "flac", "wav", "ogg", "opus",
            "png", "jpg", "jpeg", "webp", "gif", "svg", "csv", "json", "txt", "xml", "torrent"
        )

        private val PLATFORM_RULES = listOf(
            Triple("youtube", "YouTube", listOf("youtube.com", "youtu.be", "music.youtube.com")),
            Triple("tiktok", "TikTok", listOf("tiktok.com", "vm.tiktok.com", "vt.tiktok.com")),
            Triple("instagram", "Instagram", listOf("instagram.com", "instagr.am")),
            Triple("twitter", "X / Twitter", listOf("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com")),
            Triple("telegram", "Telegram", listOf("t.me", "telegram.me", "telegram.dog")),
            Triple("reddit", "Reddit", listOf("reddit.com", "redd.it", "v.redd.it")),
            Triple("vimeo", "Vimeo", listOf("vimeo.com", "player.vimeo.com")),
            Triple("soundcloud", "SoundCloud", listOf("soundcloud.com", "snd.sc")),
            Triple("twitch", "Twitch", listOf("twitch.tv", "clips.twitch.tv")),
            Triple("facebook", "Facebook", listOf("facebook.com", "fb.watch", "fb.com")),
            Triple("dailymotion", "Dailymotion", listOf("dailymotion.com", "dai.ly")),
            Triple("bandcamp", "Bandcamp", listOf("bandcamp.com")),
            Triple("bluesky", "Bluesky", listOf("bsky.app")),
            Triple("threads", "Threads", listOf("threads.net"))
        )
    }

    private data class ProbeResult(
        val hasVideo: Boolean,
        val hasAudio: Boolean,
        val vcodec: String,
        val acodec: String,
        val duration: Double?
    )

    val downloadsDir: File = File(context.filesDir, "downloads").apply { mkdirs() }
    val thumbsDir: File = File(downloadsDir, ".thumbs").apply { mkdirs() }
    private val infoCacheDir: File = File(context.cacheDir, "info_cache").apply { mkdirs() }
    private val historyFile: File = File(downloadsDir, ".library.json")

    val updater = AppUpdater(context.applicationContext)
    val diagnostics = DiagnosticsLog(context.applicationContext)
    private val warmWorker = WarmPythonWorker(context.applicationContext)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    // Independent concurrency pools so Telegram transfers never block YouTube/Social/Direct Files!
    private val socialSemaphore = Semaphore(4)
    private val telegramSemaphore = Semaphore(3)
    private val directFileSemaphore = Semaphore(3)

    @Volatile
    var engineReady: Boolean = false
        private set

    @Volatile
    var ffmpegReady: Boolean = false
        private set

    @Volatile
    var aria2cReady: Boolean = false
        private set

    @Volatile
    var ytDlpVersion: String = "initializing..."
        private set

    @Volatile
    var initError: String? = null
        private set

    private val jobs = ConcurrentHashMap<String, JSONObject>()
    private val jobRequests = ConcurrentHashMap<String, JSONObject>()
    private val cancelFlags = ConcurrentHashMap<String, Boolean>()
    private val pauseFlags = ConcurrentHashMap<String, Boolean>()
    private val activeNativeProcesses = ConcurrentHashMap<String, Process>()
    private val dnsPreflightExecutor = java.util.concurrent.Executors.newSingleThreadExecutor()
    private val library = CopyOnWriteArrayList<JSONObject>()
    private val sseListeners = CopyOnWriteArrayList<(String) -> Unit>()

    init {
        createNotificationChannel()
        loadLibrary()
        scope.launch {
            initNativeEngine()
        }
    }

    fun shutdown() {
        for ((_, proc) in activeNativeProcesses) {
            try {
                proc.destroy()
            } catch (_: Exception) {
            }
        }
        activeNativeProcesses.clear()
        DownloadForegroundService.stop(context)
        warmWorker.shutdown()
        dnsPreflightExecutor.shutdownNow()
        scope.cancel()
    }

    private fun initNativeEngine() {
        try {
            YoutubeDL.getInstance().init(context.applicationContext)
            try {
                FFmpeg.getInstance().init(context.applicationContext)
                ffmpegReady = true
            } catch (e: Exception) {
                Log.w(TAG, "FFmpeg init warning: ${e.message}")
            }
            try {
                Aria2c.getInstance().init(context.applicationContext)
                aria2cReady = true
            } catch (e: Exception) {
                Log.w(TAG, "Aria2c init warning: ${e.message}")
            }
            // Ensure fresh bundled yt-dlp 2026.12.12 (with yt-dlp-ejs) is installed even after in-place APK upgrades
            ensureFreshBundledYtDlp()
            ytDlpVersion = YoutubeDL.getInstance().version(context.applicationContext) ?: BUNDLED_YTDLP_STAMP
            engineReady = true
            initError = null

            warmWorker.registerNetworkCallback()
            // Boot persistent warm Python worker in background so first link starts with 0.0s cold-boot overhead
            scope.launch {
                val warmed = warmWorker.ensureStarted()
                if (warmed && warmWorker.ytDlpVersion.isNotEmpty()) {
                    ytDlpVersion = warmWorker.ytDlpVersion
                }
                diagnostics.record(
                    category = "system",
                    event = "worker_boot",
                    status = if (warmed) "ok" else "error",
                    durationMs = warmWorker.bootMs,
                    detail = if (warmed) {
                        "yt-dlp=$ytDlpVersion tg_crypto=${warmWorker.telegramCrypto} ejs_daemon=${warmWorker.ejsDaemonAvailable} dns=${warmWorker.currentDnsServers().size}"
                    } else {
                        warmWorker.lastBootError ?: "Warm worker failed to start"
                    }
                )
            }
            Log.i(TAG, "ClipDock native engine ready: yt-dlp=$ytDlpVersion ffmpeg=$ffmpegReady aria2c=$aria2cReady")
        } catch (e: Exception) {
            initError = e.message ?: "Engine initialization failed"
            diagnostics.record("system", "engine_init", status = "error", detail = initError ?: "init failed")
            Log.e(TAG, "Engine init failed", e)
        }
    }

    private fun ensureFreshBundledYtDlp() {
        try {
            val prefs = context.getSharedPreferences("clipdock_engine", Context.MODE_PRIVATE)
            val currentVer = YoutubeDL.getInstance().version(context.applicationContext) ?: ""
            val installedStamp = prefs.getString("bundled_ytdlp_stamp", "") ?: ""
            val needsUpgrade = installedStamp != BUNDLED_YTDLP_STAMP || currentVer.startsWith("2025.")
            if (needsUpgrade) {
                val target = File(context.noBackupFilesDir, "youtubedl-android/yt-dlp/yt-dlp")
                target.parentFile?.mkdirs()
                val tmp = File(target.parentFile, "yt-dlp.tmp")
                context.resources.openRawResource(R.raw.ytdlp).use { input ->
                    tmp.outputStream().use { out -> input.copyTo(out) }
                }
                tmp.setExecutable(true, false)
                if (target.exists()) target.delete()
                tmp.renameTo(target)
                target.setExecutable(true, false)
                prefs.edit().putString("bundled_ytdlp_stamp", BUNDLED_YTDLP_STAMP).apply()
                Log.i(TAG, "Upgraded on-device yt-dlp binary to $BUNDLED_YTDLP_STAMP")
            }
        } catch (e: Exception) {
            Log.w(TAG, "Could not refresh bundled yt-dlp: ${e.message}")
        }
    }

    fun updateEngine(): JSONObject {
        if (!engineReady) initNativeEngine()
        val status = YoutubeDL.getInstance().updateYoutubeDL(
            context.applicationContext,
            YoutubeDL.UpdateChannel.STABLE
        )
        ytDlpVersion = YoutubeDL.getInstance().version(context.applicationContext) ?: ytDlpVersion
        scope.launch { warmWorker.restart() }
        return JSONObject()
            .put("status", status?.name ?: "ALREADY_UP_TO_DATE")
            .put("yt_dlp_version", ytDlpVersion)
    }

    fun diagnosticsSummaryJson(): JSONObject = diagnostics.buildSummaryJson(healthJson())

    fun diagnosticsReportText(): String = diagnostics.buildTextReport(healthJson())

    fun clearDiagnostics() = diagnostics.clear()

    fun exportDiagnosticsReport(): JSONObject {
        val text = diagnosticsReportText()
        val stamp = java.text.SimpleDateFormat("yyyyMMdd_HHmmss", java.util.Locale.US).format(java.util.Date())
        val fname = "ClipDock_Diagnostics_$stamp.txt"
        val localFile = File(context.cacheDir, fname)
        localFile.writeText(text, Charsets.UTF_8)
        val exported = try {
            exportToPublicDownloads(localFile, "txt")
        } catch (_: Exception) {
            false
        }
        return JSONObject()
            .put("filename", fname)
            .put("exported_to_downloads", exported)
            .put("saved_path", if (exported) "Downloads/ClipDock/$fname" else localFile.absolutePath)
            .put("report", text)
    }

    // ------------------------------------------------------------------
    // Telegram Account Session RPCs (Local On-Device Telethon MTProto)
    // ------------------------------------------------------------------
    /** Plain-language failure classification. Raw extractor text never reaches the UI. */
    fun classifyError(raw: String?, platform: String = ""): Pair<String, String> {
        val low = (raw ?: "").lowercase()
        val siteName = when (platform.lowercase()) {
            "youtube" -> "YouTube"
            "instagram" -> "Instagram"
            "tiktok" -> "TikTok"
            "facebook" -> "Facebook"
            "twitter" -> "X / Twitter"
            "telegram" -> "Telegram"
            else -> "This site"
        }
        return when {
            low.contains("errno 7") || low.contains("no address associated") ||
                low.contains("name or service not known") || low.contains("temporary failure in name resolution") ->
                "dns" to "Network/DNS problem: this phone could not resolve the site address. Check internet, VPN and Private DNS settings, then tap Retry."
            low.contains("timed out") || low.contains("timeout") || low.contains("connection reset") ||
                low.contains("errno 103") || low.contains("errno 104") || low.contains("broken pipe") ->
                "timeout" to "Network connection dropped or timed out. Check internet/VPN, then tap Retry. Partial download is kept for resume."
            low.contains("429") || low.contains("too many requests") || low.contains("rate-limit") || low.contains("rate limit") ->
                "rate_limit" to "$siteName temporarily rate-limited this network/IP (429). Switch Wi-Fi/Mobile Data or toggle VPN, then tap Retry."
            low.contains("http error 403") || low.contains("403 forbidden") || low.contains("http 403") ->
                "forbidden" to "Site refused the download (403). Link may be expired or login-only. Copy a fresh public link and retry."
            low.contains("http error 404") || low.contains("404 not found") || low.contains("http 404") ->
                "not_found" to "Link not found (404). It may be deleted or copied incomplete. Check the link and retry."
            low.contains("drm") ->
                "drm" to "This media is DRM-protected. ClipDock only downloads publicly accessible, non-DRM media."
            low.contains("not a bot") || low.contains("confirm you") ->
                "bot_check" to "$siteName asked for bot verification on this network/IP. Switch Wi-Fi/Mobile Data or toggle VPN, then tap Retry."
            low.contains("sign in") || low.contains("login") || low.contains("private") || low.contains("cookies") ->
                "private" to "This link is private or needs sign-in. Only publicly accessible links are supported."
            low.contains("requested format") || low.contains("no video formats") || low.contains("format is not available") ->
                "format" to "Chosen quality is not available for this link. Retry with Best or a lower quality."
            low.contains("ffmpeg") || low.contains("merging") || low.contains("postprocessing") ->
                "merge" to "Downloaded parts could not be merged (ffmpeg). Retry, or choose MP4/Best format."
            low.contains("no space") || low.contains("storage") && low.contains("full") ->
                "storage" to "Phone storage is full. Free space, then tap Retry."
            low.contains("expired") || low.contains("410") ->
                "expired" to "This temporary link has expired. Copy a fresh link and retry."
            else -> "unknown" to (raw?.replace("ERROR:", "")?.trim()?.take(220)?.ifBlank { null }
                ?: "Download failed. Tap Retry; partial download is kept for resume.")
        }
    }

    /**
     * Android-native DNS preflight (parallel with worker start). Returns ms taken,
     * or -1 when Android itself cannot resolve, which separates phone-network DNS
     * failure from embedded-Python resolver failure.
     */
    fun dnsPreflightMs(url: String): Long {
        val host = try { URI(url).host } catch (_: Exception) { null } ?: return -1L
        val started = System.currentTimeMillis()
        val future = java.util.concurrent.Executors.newSingleThreadExecutor().submit<Boolean> {
            try { InetAddress.getAllByName(host).isNotEmpty() } catch (_: Exception) { false }
        }
        return try {
            if (future.get(4, java.util.concurrent.TimeUnit.SECONDS)) System.currentTimeMillis() - started else -1L
        } catch (_: Exception) {
            future.cancel(true); -1L
        }
    }

    fun telegramStatus(): JSONObject {
        return try {
            warmWorker.call("tg_status", JSONObject(), timeoutSec = 25)
        } catch (e: Exception) {
            JSONObject()
                .put("telethon_available", warmWorker.telethonAvailable)
                .put("telethon_error", warmWorker.telethonError ?: JSONObject.NULL)
                .put("configured", false)
                .put("connected", false)
                .put("error", e.message ?: "Starting Telegram runtime...")
        }
    }

    fun telegramSendCode(apiId: Int, apiHash: String, phone: String): JSONObject {
        return warmWorker.call(
            "tg_send_code",
            JSONObject().put("api_id", apiId).put("api_hash", apiHash).put("phone", phone),
            timeoutSec = 45
        )
    }

    fun telegramVerifyCode(code: String): JSONObject {
        return warmWorker.call("tg_verify_code", JSONObject().put("code", code), timeoutSec = 45)
    }

    fun telegramVerify2fa(password: String): JSONObject {
        return warmWorker.call("tg_verify_2fa", JSONObject().put("password", password), timeoutSec = 45)
    }

    fun telegramQrStart(apiId: Int, apiHash: String): JSONObject {
        return warmWorker.call(
            "tg_qr_start",
            JSONObject().put("api_id", apiId).put("api_hash", apiHash),
            timeoutSec = 45
        )
    }

    fun telegramQrWait(): JSONObject {
        return warmWorker.call("tg_qr_wait", JSONObject(), timeoutSec = 20)
    }

    fun telegramLogout(): JSONObject {
        return warmWorker.call("tg_logout", JSONObject(), timeoutSec = 20)
    }

    // ------------------------------------------------------------------
    // SSE Pub/Sub
    // ------------------------------------------------------------------
    fun addListener(listener: (String) -> Unit): () -> Unit {
        sseListeners.add(listener)
        return { sseListeners.remove(listener) }
    }

    fun buildSnapshotEvent(): String {
        return JSONObject()
            .put("type", "snapshot")
            .put("jobs", listJobsJson())
            .put("library", listLibraryJson())
            .put("storage_bytes", storageUsageBytes())
            .toString()
    }

    private fun broadcast(payload: JSONObject) {
        val raw = payload.toString()
        for (l in sseListeners) {
            try {
                l(raw)
            } catch (_: Exception) {
            }
        }
    }

    @Volatile
    private var lastFgsSyncMs: Long = 0L

    @Volatile
    private var fgsActive: Boolean = false

    private fun emitJob(job: JSONObject) {
        broadcast(JSONObject().put("type", "job_update").put("job", job))
        syncForegroundService()
    }

    private fun syncForegroundService() {
        val activeStatuses = setOf("queued", "inspecting", "downloading", "processing")
        val active = jobs.values.filter { it.optString("status") in activeStatuses }
        if (active.isEmpty()) {
            if (fgsActive) {
                fgsActive = false
                DownloadForegroundService.stop(context)
            }
            return
        }
        val now = System.currentTimeMillis()
        if (fgsActive && now - lastFgsSyncMs < 550L) return
        lastFgsSyncMs = now
        fgsActive = true

        val lead = active.firstOrNull { it.optString("status") == "downloading" } ?: active.first()
        val avgPct = active.map { it.optDouble("progress", 0.0).coerceIn(0.0, 100.0) }.average().toInt()
        val title = if (active.size == 1) {
            lead.optClean("title", "ClipDock Transfer").take(46)
        } else {
            "Downloading ${active.size} items · $avgPct%"
        }
        val dl = lead.optLong("downloaded_bytes", 0L)
        val tot = lead.optLong("total_bytes", 0L)
        val spd = lead.optClean("speed_text")
        val sizePart = when {
            dl > 0L && tot > 0L -> "${formatBytesShort(dl)} / ${formatBytesShort(tot)}"
            dl > 0L -> formatBytesShort(dl)
            else -> lead.optClean("stage_label", "Downloading…")
        }
        val detail = listOfNotNull(sizePart, spd.takeIf { it.isNotEmpty() }).joinToString(" · ")
        DownloadForegroundService.startOrUpdate(context, title, detail, avgPct)
    }

    private fun formatBytesShort(bytes: Long): String = when {
        bytes >= 1024L * 1024L * 1024L -> String.format("%.2f GB", bytes / (1024.0 * 1024.0 * 1024.0))
        bytes >= 1024L * 1024L -> String.format("%.1f MB", bytes / (1024.0 * 1024.0))
        bytes >= 1024L -> String.format("%.0f KB", bytes / 1024.0)
        else -> "$bytes B"
    }

    private fun emitLibrary() {
        broadcast(
            JSONObject()
                .put("type", "library_update")
                .put("library", listLibraryJson())
                .put("storage_bytes", storageUsageBytes())
        )
    }

    // ------------------------------------------------------------------
    // URL Validation, Platform Fingerprinting & Direct File Detection
    // ------------------------------------------------------------------
    fun extractAndValidateUrl(raw: String): String {
        val text = raw.trim()
        if (text.isEmpty()) throw IllegalArgumentException("Please enter a media or file URL.")

        val matched = URL_EXTRACT_REGEX.find(text)?.groupValues?.get(1)?.trimEnd('.', ',', ')', ';', ']', '>', '"', '\'')
        val candidate = matched ?: run {
            val tok = text.split(Regex("\\s+")).firstOrNull()?.trimEnd('.', ',', ')', ';', ']', '>', '"', '\'') ?: ""
            if (tok.contains(".") && !tok.startsWith("http://") && !tok.startsWith("https://") && !tok.startsWith("tg://") && !tok.contains("://")) {
                "https://$tok"
            } else {
                tok
            }
        }

        val uri = try {
            URI(candidate)
        } catch (_: Exception) {
            throw IllegalArgumentException("Invalid URL format.")
        }

        val scheme = uri.scheme?.lowercase()
        if (scheme == "tg") {
            return candidate
        }
        if (scheme != "http" && scheme != "https") {
            throw IllegalArgumentException("Only http://, https://, and tg:// links are supported.")
        }

        val host = uri.host?.lowercase() ?: throw IllegalArgumentException("URL is missing a hostname.")
        if (host == "localhost" || host == "localhost.localdomain" || host == "metadata.google.internal" ||
            host.endsWith(".local") || host.endsWith(".internal") || host.endsWith(".localhost")
        ) {
            throw IllegalArgumentException("Local and private network addresses cannot be fetched.")
        }

        val bare = host.trim('[', ']')
        if (bare.matches(Regex("^[0-9.]+$")) || bare.contains(":")) {
            try {
                val addr = InetAddress.getByName(bare)
                if (addr.isLoopbackAddress || addr.isSiteLocalAddress || addr.isLinkLocalAddress || addr.isAnyLocalAddress) {
                    throw IllegalArgumentException("Private or loopback IP addresses cannot be fetched.")
                }
            } catch (e: IllegalArgumentException) {
                throw e
            } catch (_: Exception) {
            }
        }

        return candidate
    }

    private fun isInstagramProfileUrl(url: String): Boolean {
        return try {
            val uri = URI(url)
            val host = (uri.host ?: "").lowercase().removePrefix("www.").removePrefix("m.")
            if (host != "instagram.com" && host != "instagr.am") return false
            val segs = (uri.path ?: "").split('/').filter { it.isNotBlank() }
            if (segs.size != 1) return false
            val cand = segs[0].removePrefix("@")
            val reserved = setOf(
                "p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct",
                "share", "about", "legal", "developer", "developers", "api", "graphql",
                "static", "challenge", "session", "emails", "audio", "locations", "popular",
                "directory", "nametag", "lite", "web", "oauth", "ar", "s", "tags", "channel"
            )
            cand.lowercase() !in reserved && cand.matches(Regex("^[A-Za-z0-9._]{1,30}$"))
        } catch (_: Exception) {
            false
        }
    }

    fun detectPlatform(url: String): Pair<String, String> {
        if (url.lowercase().startsWith("tg://")) return "telegram" to "Telegram"
        if (isInstagramProfileUrl(url)) return "instagram" to "Instagram Profile"
        val host = try {
            (URI(url).host ?: "").lowercase().removePrefix("www.").removePrefix("m.")
        } catch (_: Exception) {
            ""
        }
        for ((key, label, domains) in PLATFORM_RULES) {
            if (domains.any { d -> host == d || host.endsWith(".$d") }) {
                return key to label
            }
        }
        return if (looksLikeDirectFileUrl(url)) "file" to "Direct File" else "generic" to "Web Media"
    }

    fun looksLikeDirectFileUrl(url: String): Boolean {
        val (plat, _) = try {
            val host = (URI(url).host ?: "").lowercase().removePrefix("www.").removePrefix("m.")
            val found = PLATFORM_RULES.firstOrNull { (_, _, domains) -> domains.any { d -> host == d || host.endsWith(".$d") } }
            (found?.first ?: "generic") to ""
        } catch (_: Exception) {
            "generic" to ""
        }
        if (plat != "generic") return false
        val path = try {
            (URI(url).path ?: "").lowercase()
        } catch (_: Exception) {
            ""
        }
        val lastSeg = path.substringAfterLast('/')
        if (!lastSeg.contains('.')) return false
        val ext = lastSeg.substringAfterLast('.')
        return ext in DIRECT_FILE_EXTS
    }

    fun prewarmUrl(rawUrl: String): JSONObject {
        val url = extractAndValidateUrl(rawUrl)
        val (platform, _) = detectPlatform(url)
        if (platform == "file" || looksLikeDirectFileUrl(url) || isInstagramProfileUrl(url)) {
            return JSONObject().put("warmed", true).put("direct_file", true)
        }
        if (!engineReady || !warmWorker.isReady) {
            return JSONObject().put("warmed", false)
        }
        scope.launch {
            try {
                warmWorker.call("prewarm", JSONObject().put("url", url).put("platform", platform), timeoutSec = 25)
            } catch (_: Exception) {
            }
        }
        return JSONObject().put("warmed", true).put("queued", true)
    }

    private fun JSONObject.optClean(key: String, fallback: String = ""): String {
        if (!has(key) || isNull(key)) return fallback
        val v = optString(key, "").trim()
        return if (v.isEmpty() || v.equals("null", ignoreCase = true)) fallback else v
    }

    private fun normalizeDirectFileUrl(rawUrl: String): String {
        val url = rawUrl.trim()
        // Convert Google Drive share links -> direct usercontent download URL
        val driveFileRe = Regex("https?://drive\\.google\\.com/file/d/([A-Za-z0-9_-]+)")
        driveFileRe.find(url)?.groupValues?.get(1)?.let { id ->
            return "https://drive.usercontent.google.com/download?id=$id&export=download&confirm=t"
        }
        val driveOpenRe = Regex("https?://drive\\.google\\.com/(?:open|uc)\\?.*[?&]?id=([A-Za-z0-9_-]+)")
        driveOpenRe.find(url)?.groupValues?.get(1)?.let { id ->
            if (!url.contains("drive.usercontent.google.com")) {
                return "https://drive.usercontent.google.com/download?id=$id&export=download&confirm=t"
            }
        }
        // Convert Dropbox ?dl=0 share links -> direct download ?dl=1
        if (url.contains("dropbox.com/", ignoreCase = true)) {
            return when {
                url.contains("dl=0") -> url.replace("dl=0", "dl=1")
                url.contains("dl=1") -> url
                url.contains("?") -> "$url&dl=1"
                else -> "$url?dl=1"
            }
        }
        return url
    }

    private fun isSignedOrSingleUseUrl(url: String): Boolean {
        val low = url.lowercase()
        return listOf(
            "token=", "sig=", "signature=", "expires=", "x-amz-", "x-goog-",
            "auth=", "hdnea=", "policy=", "key-pair-id=", "se=", "sp=", "rscd="
        ).any { low.contains(it) }
    }

    /**
     * Fast pure-Kotlin HTTP HEAD / Range probe (~150ms) for any website file URL.
     * Enforces SSRF protection on every redirect hop and extracts real filename, size, MIME, and resumability.
     */
    fun probeDirectFile(
        rawUrl: String,
        referer: String? = null,
        userAgent: String? = null,
        cookie: String? = null
    ): JSONObject {
        var currentUrl = normalizeDirectFileUrl(extractAndValidateUrl(rawUrl))
        if (currentUrl.lowercase().startsWith("tg://")) {
            throw IllegalArgumentException("Telegram links use the built-in Telegram downloader, not Direct File mode.")
        }
        val cleanRef = referer?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
        val cleanCookie = cookie?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
        val ua = userAgent?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
            ?: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"

        var finalConn: HttpURLConnection? = null
        // Presigned S3/CDN URLs are often signed only for GET — start with GET Range=0-0 for signed URLs!
        var method = if (isSignedOrSingleUseUrl(currentUrl)) "GET" else "HEAD"
        var redirects = 0
        try {
            while (redirects < 10) {
                extractAndValidateUrl(currentUrl)
                val conn = (URL(currentUrl).openConnection() as HttpURLConnection).apply {
                    requestMethod = method
                    instanceFollowRedirects = false
                    connectTimeout = 12_000
                    readTimeout = 12_000
                    setRequestProperty("User-Agent", ua)
                    setRequestProperty("Accept", "*/*")
                    setRequestProperty("Accept-Language", "en-US,en;q=0.9")
                    if (cleanRef != null) setRequestProperty("Referer", cleanRef)
                    if (cleanCookie != null && sameHost(currentUrl, rawUrl)) setRequestProperty("Cookie", cleanCookie)
                    if (method == "GET") setRequestProperty("Range", "bytes=0-0")
                }
                val code = conn.responseCode
                if (code in listOf(301, 302, 303, 307, 308)) {
                    val loc = conn.getHeaderField("Location")
                    conn.disconnect()
                    if (loc.isNullOrBlank()) break
                    currentUrl = URL(URL(currentUrl), loc).toString()
                    redirects++
                    continue
                }
                if (method == "HEAD" && code in listOf(400, 401, 403, 405, 410, 501)) {
                    conn.disconnect()
                    method = "GET"
                    continue
                }
                finalConn = conn
                break
            }

            val conn = finalConn ?: throw IllegalArgumentException("Could not reach file URL.")
            val code = conn.responseCode
            if (code !in 200..299 && code != 206) {
                throw IllegalArgumentException("Server returned HTTP $code for this file link.")
            }

            val contentType = (conn.getHeaderField("Content-Type") ?: "application/octet-stream").substringBefore(";").trim().lowercase()
            val contentDisp = conn.getHeaderField("Content-Disposition") ?: ""
            val acceptRanges = (conn.getHeaderField("Accept-Ranges") ?: "").lowercase()
            val contentRange = conn.getHeaderField("Content-Range") ?: ""
            var totalBytes = conn.contentLengthLong
            if (contentRange.contains("/")) {
                val rangeTotal = contentRange.substringAfterLast("/").trim().toLongOrNull()
                if (rangeTotal != null && rangeTotal > 0L) totalBytes = rangeTotal
            }
            val resumable = acceptRanges.contains("bytes") || code == 206 || contentRange.isNotEmpty()
            val filename = extractFilenameFromHeadersOrUrl(contentDisp, currentUrl, contentType)
            val ext = filename.substringAfterLast('.', "").lowercase().ifEmpty { extFromMime(contentType) }
            val isHtml = contentType.contains("text/html") || contentType.contains("application/xhtml")
            val isDirectFile = !isHtml || contentDisp.contains("attachment", ignoreCase = true) || ext in DIRECT_FILE_EXTS

            return JSONObject()
                .put("url", currentUrl)
                .put("filename", filename)
                .put("ext", ext)
                .put("content_type", contentType)
                .put("filesize", if (totalBytes > 0L) totalBytes else JSONObject.NULL)
                .put("resumable", resumable)
                .put("is_direct_file", isDirectFile)
                .put("status_code", code)
        } finally {
            try {
                finalConn?.disconnect()
            } catch (_: Exception) {
            }
        }
    }

    private fun sameHost(a: String, b: String): Boolean {
        val ha = try { URI(a).host?.lowercase() } catch (_: Exception) { null }
        val hb = try { URI(b).host?.lowercase() } catch (_: Exception) { null }
        if (ha == null || hb == null) return false
        return ha == hb || ha.endsWith(".$hb") || hb.endsWith(".$ha")
    }

    private fun extractFilenameFromHeadersOrUrl(contentDisp: String, urlStr: String, contentType: String): String {
        val mStar = CD_FILENAME_STAR.matcher(contentDisp)
        if (mStar.find()) {
            val raw = mStar.group(1)?.trim()?.trim('"') ?: ""
            val decoded = try {
                URLDecoder.decode(raw, "UTF-8")
            } catch (_: Exception) {
                raw
            }
            if (decoded.isNotEmpty()) return sanitizeFullFilename(decoded)
        }
        val mPlain = CD_FILENAME_PLAIN.matcher(contentDisp)
        if (mPlain.find()) {
            val raw = mPlain.group(1)?.trim() ?: ""
            if (raw.isNotEmpty()) return sanitizeFullFilename(raw)
        }
        val pathSeg = try {
            URLDecoder.decode((URI(urlStr).path ?: "").substringAfterLast('/'), "UTF-8")
        } catch (_: Exception) {
            ""
        }
        if (pathSeg.isNotBlank() && pathSeg.contains('.')) {
            return sanitizeFullFilename(pathSeg)
        }
        val ext = extFromMime(contentType)
        val hostStem = try {
            (URI(urlStr).host ?: "download").removePrefix("www.").substringBefore('.')
        } catch (_: Exception) {
            "download"
        }
        return sanitizeFullFilename("${hostStem}_file.$ext")
    }

    private fun sanitizeFullFilename(name: String): String {
        val clean = name.substringAfterLast('/').substringAfterLast('\\')
            .replace(Regex("[<>:\"/\\\\|?*\\x00-\\x1f]"), "_")
            .trim(' ', '.')
        return if (clean.isEmpty()) "download.bin" else clean.take(120)
    }

    private fun sanitizeFilename(name: String, maxLen: Int = 88): String {
        val cleaned = name.replace(Regex("[<>:\"/\\\\|?*\\x00-\\x1f]"), "")
            .replace(Regex("\\s+"), " ")
            .trim(' ', '.', '_', '-')
        val safe = if (cleaned.isEmpty()) "clipdock_media" else cleaned
        return if (safe.length > maxLen) safe.substring(0, maxLen).trimEnd(' ', '.', '_', '-') else safe
    }

    // ------------------------------------------------------------------
    // Health & Library
    // ------------------------------------------------------------------
    fun healthJson(): JSONObject {
        val activeCount = jobs.values.count {
            val s = it.optString("status")
            s == "queued" || s == "inspecting" || s == "downloading" || s == "processing"
        }
        return JSONObject()
            .put("status", if (engineReady) "ok" else "initializing")
            .put("app_version", updater.currentVersionName())
            .put("version_code", updater.currentVersionCode())
            .put("yt_dlp_version", ytDlpVersion)
            .put("ffmpeg_available", ffmpegReady)
            .put("aria2c_available", aria2cReady)
            .put("warm_worker_ready", warmWorker.isReady)
            .put("worker_boot_ms", warmWorker.bootMs)
            .put("ejs_daemon", warmWorker.ejsDaemonAvailable)
            .put("telegram_crypto", warmWorker.telegramCrypto)
            .put("telethon_available", warmWorker.telethonAvailable)
            .put("telethon_error", warmWorker.telethonError ?: JSONObject.NULL)
            .put("dns_servers", JSONArray(warmWorker.currentDnsServers()))
            .put("is_android", true)
            .put("init_error", initError ?: JSONObject.NULL)
            .put("active_jobs", activeCount)
            .put("library_count", listLibrary().size)
            .put("storage_bytes", storageUsageBytes())
    }

    private fun infoCacheFile(url: String): File {
        val digest = MessageDigest.getInstance("SHA-256").digest(url.toByteArray(Charsets.UTF_8))
        val hex = digest.joinToString("") { "%02x".format(it) }.take(32)
        return File(infoCacheDir, "$hex.info.json")
    }

    private fun saveInfoCache(url: String, jsonText: String) {
        try {
            if (!infoCacheDir.exists()) infoCacheDir.mkdirs()
            val target = infoCacheFile(url)
            val tmp = File(infoCacheDir, "${target.name}.tmp")
            tmp.writeText(jsonText, Charsets.UTF_8)
            if (target.exists()) target.delete()
            tmp.renameTo(target)
            pruneOldInfoCache()
        } catch (_: Exception) {
        }
    }

    private fun getFreshCachedInfoFile(url: String): File? {
        val f = infoCacheFile(url)
        if (!f.exists() || f.length() < 50L) return null
        val age = System.currentTimeMillis() - f.lastModified()
        return if (age in 0L..INFO_CACHE_TTL_MS) f else {
            f.delete()
            null
        }
    }

    private fun pruneOldInfoCache() {
        try {
            val now = System.currentTimeMillis()
            val files = infoCacheDir.listFiles()?.filter { it.isFile } ?: return
            for (f in files) {
                if (now - f.lastModified() > INFO_CACHE_TTL_MS * 2) {
                    f.delete()
                }
            }
            val remaining = infoCacheDir.listFiles()?.filter { it.isFile }?.sortedByDescending { it.lastModified() } ?: return
            if (remaining.size > 24) {
                remaining.drop(24).forEach { it.delete() }
            }
        } catch (_: Exception) {
        }
    }

    private fun loadLibrary() {
        if (!historyFile.exists()) return
        try {
            val arr = JSONArray(historyFile.readText())
            val valid = mutableListOf<JSONObject>()
            for (i in 0 until arr.length()) {
                val obj = arr.getJSONObject(i)
                val fname = obj.optString("filename")
                if (fname.isNotEmpty() && File(downloadsDir, fname).exists()) {
                    valid.add(obj)
                }
            }
            valid.sortByDescending { it.optDouble("created_at", 0.0) }
            library.clear()
            library.addAll(valid)
        } catch (_: Exception) {
        }
    }

    private fun saveLibrary() {
        try {
            val arr = JSONArray()
            for (item in library) arr.put(item)
            historyFile.writeText(arr.toString(2))
        } catch (_: Exception) {
        }
    }

    fun listLibrary(): List<JSONObject> {
        val valid = library.filter { File(downloadsDir, it.optString("filename")).exists() }
        if (valid.size != library.size) {
            library.clear()
            library.addAll(valid)
            saveLibrary()
        }
        return valid
    }

    fun listLibraryJson(): JSONArray {
        val arr = JSONArray()
        for (item in listLibrary()) arr.put(item)
        return arr
    }

    fun getLibraryItem(id: String): JSONObject? {
        return listLibrary().firstOrNull { it.optString("id") == id }
    }

    fun getLibraryFile(id: String): File? {
        val item = getLibraryItem(id) ?: return null
        val f = File(downloadsDir, item.optString("filename"))
        return if (f.exists() && f.canonicalPath.startsWith(downloadsDir.canonicalPath)) f else null
    }

    fun deleteLibraryItem(id: String): Boolean {
        val item = getLibraryItem(id) ?: return false
        File(downloadsDir, item.optString("filename")).delete()
        val thumbUrl = item.optString("thumbnail_url")
        if (thumbUrl.startsWith("/api/thumbs/")) {
            File(thumbsDir, thumbUrl.substringAfterLast("/")).delete()
        }
        library.removeAll { it.optString("id") == id }
        saveLibrary()
        emitLibrary()
        return true
    }

    fun storageUsageBytes(): Long {
        var total = 0L
        for (item in listLibrary()) {
            val f = File(downloadsDir, item.optString("filename"))
            if (f.exists()) total += f.length()
        }
        return total
    }

    // ------------------------------------------------------------------
    // Inspect Media / Telegram / Direct File URL (Warm Worker -> < 0.05s if prewarmed!)
    // ------------------------------------------------------------------
    fun inspectUrl(rawUrl: String): JSONObject {
        if (!engineReady) {
            initNativeEngine()
            if (!engineReady) throw IllegalStateException(initError ?: "Media engine is still starting up. Try again in a moment.")
        }
        val url = extractAndValidateUrl(rawUrl)
        val (platform, platformLabelDefault) = detectPlatform(url)

        // Direct File fast-path (pure Kotlin HTTP probe in ~150ms — bypasses Python completely!)
        if (platform == "file" || looksLikeDirectFileUrl(url)) {
            val probe = probeDirectFile(url)
            val fname = probe.optString("filename", "download.bin")
            val ext = probe.optString("ext", "bin")
            val size = if (probe.has("filesize") && !probe.isNull("filesize")) probe.optLong("filesize") else 0L
            return JSONObject()
                .put("url", probe.optString("url", url))
                .put("id", UUID.randomUUID().toString().take(10))
                .put("title", fname)
                .put("uploader", try { URI(url).host ?: "Direct Server" } catch (_: Exception) { "Direct Server" })
                .put("platform", "file")
                .put("platform_label", "Direct File")
                .put("duration", 0.0)
                .put("thumbnail", JSONObject.NULL)
                .put("is_live", false)
                .put("is_audio_only", false)
                .put("is_direct_file", true)
                .put("is_sample", false)
                .put("filename", fname)
                .put("ext", ext)
                .put("filesize", if (size > 0L) size else JSONObject.NULL)
                .put("resumable", probe.optBoolean("resumable", false))
                .put("content_type", probe.optString("content_type", "application/octet-stream"))
                .put("formats", JSONArray())
                .put(
                    "quality_presets",
                    JSONArray().put(
                        JSONObject()
                            .put("quality", "best")
                            .put("label", "Original File (${ext.uppercase()})")
                            .put("height", JSONObject.NULL)
                            .put("fps", JSONObject.NULL)
                            .put("vcodec", "file")
                            .put("filesize", if (size > 0L) size else JSONObject.NULL)
                    )
                )
                .put("chapters", JSONArray())
                .put("subtitles", JSONArray())
        }

        // Primary fast-path: warm worker, DNS preflight in parallel (latency diagnostics).
        val inspectStarted = System.currentTimeMillis()
        val dnsFuture = dnsPreflightExecutor
            .submit<Long> { dnsPreflightMs(url) }
        if (warmWorker.ensureStarted(waitTimeoutMs = 15_000L)) {
            val payload = JSONObject()
                .put("url", url)
                .put("platform", platform)
                .put("platform_label", platformLabelDefault)
            try {
                val result = warmWorker.call("inspect", payload, timeoutSec = 40)
                val elapsedMs = System.currentTimeMillis() - inspectStarted
                val dnsMs = try { dnsFuture.get(1, java.util.concurrent.TimeUnit.SECONDS) } catch (_: Exception) { -1L }
                result.put("diagnostics", JSONObject()
                    .put("inspect_ms", elapsedMs)
                    .put("dns_ms", dnsMs)
                    .put("warm_worker", true))
                diagnostics.record(
                    category = "inspect",
                    event = "inspect",
                    platform = platform,
                    status = "ok",
                    durationMs = elapsedMs,
                    dnsMs = if (dnsMs >= 0L) dnsMs else null,
                    extra = result.optJSONObject("worker_diag")
                )
                return result
            } catch (e: Exception) {
                val (kind, plain) = classifyError(e.message, platform)
                if (kind == "dns") {
                    // Android resolves but Python did not (or vice versa): refresh
                    // resolv.conf via worker restart and retry exactly once.
                    warmWorker.restartIfIdle()
                    try {
                        return warmWorker.call("inspect", payload, timeoutSec = 40)
                    } catch (e2: Exception) {
                        val (k2, p2) = classifyError(e2.message, platform)
                        diagnostics.record(
                            category = "inspect",
                            event = "inspect",
                            platform = platform,
                            status = "error",
                            durationMs = System.currentTimeMillis() - inspectStarted,
                            detail = p2,
                            extra = JSONObject().put("error_kind", k2)
                        )
                        throw IllegalArgumentException(p2)
                    }
                }
                diagnostics.record(
                    category = "inspect",
                    event = "inspect",
                    platform = platform,
                    status = "error",
                    durationMs = System.currentTimeMillis() - inspectStarted,
                    detail = plain,
                    extra = JSONObject().put("error_kind", kind)
                )
                throw IllegalArgumentException(plain)
            }
        }

        // Fallback path if warm worker failed to start (legacy YoutubeDL subprocess)
        val request = YoutubeDLRequest(url).apply {
            addOption("-J")
            addOption("--no-playlist")
            addOption("--skip-download")
            addOption("--no-warnings")
            addOption("--no-check-formats")
            addOption("--cache-dir", File(context.cacheDir, "ytdlp_cache").apply { mkdirs() }.absolutePath)
            addOption("--socket-timeout", "18")
        }

        val resp = try {
            YoutubeDL.getInstance().execute(request)
        } catch (e: Exception) {
            val rawMsg = ANSI_REGEX.replace(e.message ?: "Inspection failed", "")
            throw IllegalArgumentException(classifyError(rawMsg).second)
        }

        val rawOut = resp.out.trim()
        val jsonStart = rawOut.indexOf('{')
        if (jsonStart < 0) throw IllegalArgumentException("Unexpected response from media extractor.")
        val rawJson = rawOut.substring(jsonStart)
        var info = JSONObject(rawJson)
        var cacheJson = rawJson

        if (info.optString("_type") == "playlist") {
            val entries = info.optJSONArray("entries")
            if (entries != null && entries.length() > 0) {
                info = entries.getJSONObject(0)
                cacheJson = info.toString()
            }
        }

        if (info.optBoolean("has_drm", false)) {
            throw IllegalArgumentException("This media is DRM-protected and cannot be downloaded.")
        }

        saveInfoCache(url, cacheJson)

        val duration = info.optDouble("duration", 0.0).let { if (it.isNaN()) 0.0 else it }
        val rawFormats = info.optJSONArray("formats") ?: JSONArray()

        data class PresetCandidate(
            val bucket: Int,
            val label: String,
            val height: Int,
            val fps: Int?,
            val vcodec: String,
            val filesize: Long?,
            val score: Double
        )

        val bestByHeight = mutableMapOf<Int, PresetCandidate>()
        var bestAudioSize = 0L
        var hasAnyVideo = false
        var hasAnyAudio = false

        for (i in 0 until rawFormats.length()) {
            val f = rawFormats.optJSONObject(i) ?: continue
            val ext = f.optString("ext", "mp4").lowercase()
            if (ext in listOf("mhtml", "jpg", "jpeg", "png", "webp")) continue
            if (f.optString("format_note").equals("storyboard", ignoreCase = true)) continue

            val vcodec = f.optString("vcodec", "none").ifEmpty { "none" }
            val acodec = f.optString("acodec", "none").ifEmpty { "none" }
            val height = if (f.has("height") && !f.isNull("height")) f.optInt("height", 0) else 0
            val width = if (f.has("width") && !f.isNull("width")) f.optInt("width", 0) else 0
            val effRes = if (width > 0 && height > width) minOf(width, height) else height
            val fps = if (f.has("fps") && !f.isNull("fps")) f.optDouble("fps", 0.0) else 0.0
            val hasVideo = vcodec != "none" || (height > 0 && acodec == "none")
            val hasAudio = acodec != "none" || (!hasVideo && ext in listOf("mp3", "m4a", "opus", "ogg", "wav", "flac", "aac"))

            var fsize = f.optLong("filesize", 0L)
            if (fsize <= 0L) fsize = f.optLong("filesize_approx", 0L)
            val tbr = f.optDouble("tbr", f.optDouble("abr", 0.0))
            if (fsize <= 0L && !tbr.isNaN() && tbr > 0.0 && duration > 0.0) {
                fsize = ((tbr * 1000.0 / 8.0) * duration).toLong()
            }

            if (hasVideo) hasAnyVideo = true
            if (hasAudio) hasAnyAudio = true
            if (!hasVideo && hasAudio && fsize > bestAudioSize) {
                bestAudioSize = fsize
            }

            if (hasVideo && effRes > 0) {
                val bucket = snapHeight(effRes)
                val score = (if (fps > 0) fps else 30.0) * 1_000_000.0 + (if (!tbr.isNaN()) tbr else 0.0) * 1000.0 + (fsize / 1024.0)
                val prev = bestByHeight[bucket]
                if (prev == null || score > prev.score) {
                    val estTotal = if (fsize > 0L) fsize + (if (hasAudio) 0L else bestAudioSize) else 0L
                    bestByHeight[bucket] = PresetCandidate(
                        bucket = bucket,
                        label = heightLabel(bucket),
                        height = effRes,
                        fps = if (fps > 0) kotlin.math.round(fps).toInt() else null,
                        vcodec = if (vcodec != "none") vcodec.substringBefore(".") else "auto",
                        filesize = if (estTotal > 0L) estTotal else null,
                        score = score
                    )
                }
            }
        }

        val isAudioOnly = !hasAnyVideo && (hasAnyAudio || platform in listOf("soundcloud", "bandcamp"))

        val presetsArr = JSONArray()
        if (bestByHeight.isNotEmpty()) {
            bestByHeight.values.sortedByDescending { it.bucket }.forEach { p ->
                presetsArr.put(
                    JSONObject()
                        .put("quality", p.bucket.toString())
                        .put("label", p.label)
                        .put("height", p.height)
                        .put("fps", p.fps ?: JSONObject.NULL)
                        .put("vcodec", p.vcodec)
                        .put("filesize", p.filesize ?: JSONObject.NULL)
                )
            }
        } else {
            presetsArr.put(
                JSONObject()
                    .put("quality", "best")
                    .put("label", if (isAudioOnly) "Best Audio" else "Best Available")
                    .put("height", JSONObject.NULL)
                    .put("fps", JSONObject.NULL)
                    .put("vcodec", if (isAudioOnly) "audio" else "auto")
                    .put("filesize", if (bestAudioSize > 0L) bestAudioSize else JSONObject.NULL)
            )
        }

        val chaptersArr = JSONArray()
        val rawChapters = info.optJSONArray("chapters")
        if (rawChapters != null) {
            for (i in 0 until rawChapters.length()) {
                val c = rawChapters.optJSONObject(i) ?: continue
                if (c.has("start_time") && c.has("end_time")) {
                    chaptersArr.put(
                        JSONObject()
                            .put("title", c.optString("title", "Chapter ${i + 1}"))
                            .put("start_time", c.optDouble("start_time", 0.0))
                            .put("end_time", c.optDouble("end_time", 0.0))
                    )
                }
            }
        }

        val subsArr = JSONArray()
        val seenLangs = mutableSetOf<String>()
        val subsObj = info.optJSONObject("subtitles")
        if (subsObj != null) {
            val keys = subsObj.keys()
            while (keys.hasNext() && subsArr.length() < 15) {
                val lang = keys.next()
                val tracks = subsObj.optJSONArray(lang)
                if (tracks != null && tracks.length() > 0 && seenLangs.add(lang)) {
                    val name = tracks.optJSONObject(0)?.optString("name")?.ifEmpty { lang.uppercase() } ?: lang.uppercase()
                    subsArr.put(JSONObject().put("lang", lang).put("name", name).put("auto", false))
                }
            }
        }
        val autoObj = info.optJSONObject("automatic_captions")
        val commonLangs = setOf("en", "es", "fr", "de", "ja", "ko", "ar", "ur", "hi", "pt")
        if (autoObj != null) {
            for (lang in commonLangs) {
                if (seenLangs.contains(lang) || !autoObj.has(lang)) continue
                val tracks = autoObj.optJSONArray(lang)
                if (tracks != null && tracks.length() > 0) {
                    seenLangs.add(lang)
                    val name = tracks.optJSONObject(0)?.optString("name")?.ifEmpty { lang.uppercase() } ?: lang.uppercase()
                    subsArr.put(JSONObject().put("lang", lang).put("name", "$name (Auto)").put("auto", true))
                }
            }
        }

        val extractorKey = info.optString("extractor_key")
        val finalPlatformLabel = if (platform == "generic" && extractorKey.isNotEmpty() && !extractorKey.equals("generic", true)) {
            extractorKey
        } else {
            platformLabelDefault
        }

        return JSONObject()
            .put("url", url)
            .put("id", info.optString("id", UUID.randomUUID().toString().take(10)))
            .put("title", info.optString("title", "Untitled Media"))
            .put("uploader", info.optString("uploader", info.optString("channel", "Unknown Creator")))
            .put("platform", platform)
            .put("platform_label", finalPlatformLabel)
            .put("duration", duration)
            .put("thumbnail", info.optString("thumbnail").ifEmpty { JSONObject.NULL })
            .put("upload_date", info.optString("upload_date").ifEmpty { JSONObject.NULL })
            .put("view_count", if (info.has("view_count") && !info.isNull("view_count")) info.optLong("view_count") else JSONObject.NULL)
            .put("like_count", if (info.has("like_count") && !info.isNull("like_count")) info.optLong("like_count") else JSONObject.NULL)
            .put("description", info.optString("description").take(400).ifEmpty { JSONObject.NULL })
            .put("is_live", info.optBoolean("is_live", false))
            .put("is_audio_only", isAudioOnly)
            .put("is_sample", false)
            .put("formats", JSONArray())
            .put("quality_presets", presetsArr)
            .put("chapters", chaptersArr)
            .put("subtitles", subsArr)
    }

    private fun snapHeight(h: Int): Int {
        for (std in listOf(2160, 1440, 1080, 720, 480, 360, 240)) {
            if (h >= std - 40) return std
        }
        return h
    }

    private fun heightLabel(h: Int): String = when (h) {
        2160 -> "4K Ultra HD"
        1440 -> "1440p QHD"
        1080 -> "1080p Full HD"
        720 -> "720p HD"
        480 -> "480p SD"
        360 -> "360p Compact"
        240 -> "240p Lite"
        else -> "${h}p"
    }

    // ------------------------------------------------------------------
    // Download Queue, Direct File Manager (Pause/Resume) & Warm Media Pipeline
    // ------------------------------------------------------------------
    fun listJobsJson(): JSONArray {
        val sorted = jobs.values.sortedByDescending { it.optDouble("created_at", 0.0) }
        val arr = JSONArray()
        for (j in sorted) arr.put(j)
        return arr
    }

    fun enqueueDownload(req: JSONObject): JSONObject {
        val rawUrl = req.optClean("url")
        val url = extractAndValidateUrl(rawUrl)
        req.put("url", url)

        val (detectedPlatform, detectedLabel) = detectPlatform(url)
        val isIgProfile = isInstagramProfileUrl(url)
        val requestedMode = req.optClean("mode", "video")
        val autoDirectFile = requestedMode == "file" || (detectedPlatform == "file" && requestedMode == "video")
        val mode = if (autoDirectFile) "file" else requestedMode
        req.put("mode", mode)

        val platform = if (mode == "file") "file" else req.optClean("platform_hint").ifEmpty { detectedPlatform }
        val platformLabel = if (mode == "file") "Direct File" else detectedLabel
        val quality = when {
            mode == "file" -> "original"
            isIgProfile -> "HD"
            else -> req.optClean("quality", "best")
        }
        val cleanCustomName = req.optClean("custom_filename")
        val cleanTitleHint = req.optClean("title_hint")
        val container = when {
            isIgProfile -> "jpg"
            mode == "file" -> {
                val hintName = cleanCustomName.ifEmpty {
                    cleanTitleHint.takeIf { !it.startsWith("http") } ?: extractFilenameFromHeadersOrUrl("", url, "application/octet-stream")
                }
                val extFromName = hintName.substringAfterLast('.', "").lowercase()
                if (extFromName.length in 1..6 && extFromName.all { it.isLetterOrDigit() }) extFromName else "file"
            }
            else -> resolveOutputExt(mode, req.optClean("container", "mp4"))
        }

        val jobId = UUID.randomUUID().toString().replace("-", "").take(12)
        val initialTitle = when {
            cleanCustomName.isNotEmpty() -> cleanCustomName
            cleanTitleHint.isNotEmpty() && !cleanTitleHint.startsWith("http") && !cleanTitleHint.startsWith("tg://") -> cleanTitleHint
            mode == "file" -> extractFilenameFromHeadersOrUrl("", url, "application/octet-stream")
            else -> "$platformLabel · Fetching title…"
        }
        val cleanThumbHint = req.optClean("thumbnail_hint")
        val nowSec = System.currentTimeMillis() / 1000.0

        val trimRange = JSONArray()
        val hasStart = req.has("trim_start") && !req.isNull("trim_start")
        val hasEnd = req.has("trim_end") && !req.isNull("trim_end")
        if (mode != "file" && (hasStart || hasEnd)) {
            val s = if (hasStart) req.optDouble("trim_start", 0.0) else 0.0
            val e = if (hasEnd) req.optDouble("trim_end", 0.0) else req.optDouble("duration_hint", 0.0)
            if (e > s) {
                trimRange.put(s).put(e)
            }
        }

        val job = JSONObject()
            .put("job_id", jobId)
            .put("url", url)
            .put("title", initialTitle)
            .put("platform", platform)
            .put("platform_label", platformLabel)
            .put("thumbnail", if (cleanThumbHint.startsWith("http") || cleanThumbHint.startsWith("/api/")) cleanThumbHint else JSONObject.NULL)
            .put("mode", mode)
            .put("quality", quality)
            .put("container", container)
            .put("status", "queued")
            .put("progress", 0.0)
            .put("speed_bps", JSONObject.NULL)
            .put("speed_text", "")
            .put("eta_seconds", JSONObject.NULL)
            .put("downloaded_bytes", 0)
            .put("total_bytes", JSONObject.NULL)
            .put("stage_label", "Queued")
            .put("error", JSONObject.NULL)
            .put("created_at", nowSec)
            .put("completed_at", JSONObject.NULL)
            .put("filename", JSONObject.NULL)
            .put("filesize", JSONObject.NULL)
            .put("duration", if (req.has("duration_hint") && !req.isNull("duration_hint")) req.optDouble("duration_hint") else JSONObject.NULL)
            .put("trim_range", if (trimRange.length() == 2) trimRange else JSONObject.NULL)
            .put("speed_history", JSONArray())
            .put("resumable", mode == "file")

        jobs[jobId] = job
        jobRequests[jobId] = JSONObject(req.toString())
        cancelFlags[jobId] = false
        pauseFlags[jobId] = false
        emitJob(job)

        scope.launch {
            if (mode == "file") {
                runDirectFileJob(jobId)
            } else {
                runJob(jobId)
            }
        }
        return job
    }

    fun pauseJob(jobId: String): Boolean {
        val job = jobs[jobId] ?: return false
        val st = job.optString("status")
        if (job.optString("mode") != "file" || st !in listOf("queued", "inspecting", "downloading")) return false
        pauseFlags[jobId] = true
        activeNativeProcesses.remove(jobId)?.let { proc ->
            try {
                proc.destroy()
            } catch (_: Exception) {
            }
        }
        job.put("status", "paused")
            .put("stage_label", "Paused — tap Resume")
            .put("speed_text", "")
            .put("eta_seconds", JSONObject.NULL)
        emitJob(job)
        clearNotification(jobId)
        return true
    }

    fun resumeJob(jobId: String): Boolean {
        val job = jobs[jobId] ?: return false
        if (job.optString("mode") != "file" || job.optString("status") != "paused") return false
        pauseFlags[jobId] = false
        cancelFlags[jobId] = false
        job.put("status", "queued")
            .put("stage_label", "Resuming transfer…")
        emitJob(job)
        scope.launch {
            runDirectFileJob(jobId)
        }
        return true
    }

    fun cancelJob(jobId: String): Boolean {
        val job = jobs[jobId] ?: return false
        val st = job.optString("status")
        if (st in listOf("completed", "failed", "cancelled")) return false
        cancelFlags[jobId] = true
        pauseFlags[jobId] = false
        warmWorker.sendCancel(jobId)
        activeNativeProcesses.remove(jobId)?.let { proc ->
            try {
                proc.destroy()
            } catch (_: Exception) {
            }
        }
        try {
            YoutubeDL.getInstance().destroyProcessById(jobId)
        } catch (_: Exception) {
        }
        File(downloadsDir, ".work_$jobId").deleteRecursively()
        job.put("status", "cancelled")
            .put("stage_label", "Cancelled")
            .put("speed_text", "")
            .put("eta_seconds", JSONObject.NULL)
        emitJob(job)
        clearNotification(jobId)
        return true
    }

    fun retryJob(jobId: String): JSONObject? {
        val orig = jobRequests[jobId] ?: return null
        return enqueueDownload(JSONObject(orig.toString()))
    }

    fun removeJob(jobId: String): Boolean {
        if (!jobs.containsKey(jobId)) return false
        cancelJob(jobId)
        jobs.remove(jobId)
        jobRequests.remove(jobId)
        File(downloadsDir, ".work_$jobId").deleteRecursively()
        broadcast(JSONObject().put("type", "job_removed").put("job_id", jobId))
        return true
    }

    // ------------------------------------------------------------------
    // Native 16x Direct File Download Manager (Zero Python, Pause/Resume!)
    // ------------------------------------------------------------------
    private suspend fun runDirectFileJob(jobId: String) {
        directFileSemaphore.withPermit {
            val job = jobs[jobId] ?: return@withPermit
            val req = jobRequests[jobId] ?: return@withPermit
            if (cancelFlags[jobId] == true || pauseFlags[jobId] == true) return@withPermit

            val workDir = File(downloadsDir, ".work_$jobId").apply { mkdirs() }
            var keepWorkDirForResume = false
            try {
                val rawUrl = normalizeDirectFileUrl(req.optClean("url"))
                val referer = req.optClean("referer").takeIf { it.isNotEmpty() }
                val defaultUa = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
                val userAgent = req.optClean("user_agent").ifEmpty { defaultUa }
                val cookie = req.optClean("cookie").takeIf { it.isNotEmpty() }
                val customFilename = req.optClean("custom_filename").takeIf { it.isNotEmpty() }

                job.put("status", "inspecting").put("stage_label", "Connecting…")
                emitJob(job)
                updateNotification(jobId, job.optClean("title", "File"), 0, "Connecting to file server...")

                // Fast probe to resolve final URL, real Content-Disposition filename, resumability, and exact size
                val probe = try {
                    probeDirectFile(rawUrl, referer, userAgent, cookie)
                } catch (_: Exception) {
                    JSONObject()
                        .put("url", rawUrl)
                        .put("filename", customFilename ?: extractFilenameFromHeadersOrUrl("", rawUrl, "application/octet-stream"))
                        .put("resumable", !isSignedOrSingleUseUrl(rawUrl))
                }

                val targetUrl = probe.optClean("url", rawUrl)
                val resolvedName = sanitizeFullFilename(customFilename ?: probe.optClean("filename", "download.bin"))
                val ext = resolvedName.substringAfterLast('.', "bin").lowercase().ifEmpty { "bin" }
                val totalExpected = if (probe.has("filesize") && !probe.isNull("filesize")) probe.optLong("filesize", 0L) else 0L
                val serverResumable = probe.optBoolean("resumable", true)
                val signedSingleUse = isSignedOrSingleUseUrl(targetUrl) || isSignedOrSingleUseUrl(rawUrl)

                job.put("title", resolvedName)
                    .put("container", ext)
                    .put("resumable", serverResumable)
                if (totalExpected > 0L) job.put("total_bytes", totalExpected)
                emitJob(job)

                val partName = "payload.$ext"
                val partFile = File(workDir, partName)
                val speedHist = mutableListOf<Double>()
                var lastEmitMs = 0L

                // Use 16x aria2c only when server supports ranges and URL is not a single-use signed token
                val aria2Bin = findBundledBinary("libaria2c.so", "youtubedl-android/packages/aria2c/usr/bin/aria2c")
                var downloadedOk = false

                if (aria2Bin != null && aria2cReady && serverResumable && !signedSingleUse) {
                    val caFile = File(context.noBackupFilesDir, "youtubedl-android/packages/python/usr/etc/tls/cert.pem")
                    val cmd = mutableListOf(
                        aria2Bin.absolutePath,
                        "--no-conf",
                        "--dir", workDir.absolutePath,
                        "--out", partName,
                        "--continue=true",
                        "--allow-overwrite=true",
                        "--auto-file-renaming=false",
                        "--file-allocation=none",
                        "--summary-interval=1",
                        "--console-log-level=notice",
                        "--download-result=hide",
                        "--user-agent=$userAgent",
                        "--header", "Accept: */*",
                        "-x", "16",
                        "-s", "16",
                        "-j", "16",
                        "-k", "1M",
                        "--max-tries=4",
                        "--retry-wait=1"
                    )
                    if (caFile.exists()) cmd.add("--ca-certificate=${caFile.absolutePath}")
                    val activeDns = warmWorker.currentDnsServers()
                    if (activeDns.isNotEmpty()) {
                        cmd.add("--async-dns=true")
                        cmd.add("--async-dns-server=${activeDns.joinToString(",")}")
                    }
                    if (!referer.isNullOrBlank()) cmd.add("--referer=$referer")
                    if (!cookie.isNullOrBlank()) {
                        cmd.add("--header")
                        cmd.add("Cookie: $cookie")
                    }
                    cmd.add("--")
                    cmd.add(targetUrl)

                    val proc = ProcessBuilder(cmd).apply {
                        environment()["LD_LIBRARY_PATH"] = bundledLdLibraryPath()
                        redirectErrorStream(true)
                    }.start()
                    activeNativeProcesses[jobId] = proc

                    BufferedReader(InputStreamReader(proc.inputStream, Charsets.UTF_8)).use { br ->
                        while (true) {
                            val line = br.readLine() ?: break
                            if (cancelFlags[jobId] == true || pauseFlags[jobId] == true) break
                            val now = System.currentTimeMillis()
                            val pct = parseAria2Progress(line)
                            val speedStr = parseSpeedFromLine(line)
                            val etaSec = parseAria2Eta(line)
                            val sizes = parseAria2Sizes(line)

                            if (pct != null || speedStr != null || sizes != null) {
                                if (pct != null) job.put("progress", kotlin.math.round(pct * 10.0) / 10.0)
                                if (sizes != null) {
                                    job.put("downloaded_bytes", sizes.first)
                                    if (sizes.second > 0L) job.put("total_bytes", sizes.second)
                                }
                                if (speedStr != null) {
                                    job.put("speed_text", speedStr)
                                    val mbps = parseSpeedMbps(speedStr)
                                    if (mbps != null && now - lastEmitMs >= 300L) {
                                        speedHist.add(mbps)
                                        if (speedHist.size > 24) speedHist.removeAt(0)
                                        val arr = JSONArray()
                                        speedHist.forEach { arr.put(it) }
                                        job.put("speed_history", arr)
                                    }
                                }
                                job.put("status", "downloading")
                                    .put("stage_label", "Turbo File Manager (16×)")
                                    .put("eta_seconds", etaSec ?: JSONObject.NULL)

                                if (now - lastEmitMs >= 250L || (pct != null && pct >= 99.5f)) {
                                    lastEmitMs = now
                                    emitJob(job)
                                    updateNotification(jobId, resolvedName, (pct ?: 0f).toInt(), "Downloading ${speedStr ?: ""}".trim())
                                }
                            }
                        }
                    }

                    val code = proc.waitFor()
                    activeNativeProcesses.remove(jobId)
                    if (pauseFlags[jobId] == true) {
                        keepWorkDirForResume = true
                        return@withPermit
                    }
                    if (cancelFlags[jobId] == true) {
                        clearNotification(jobId)
                        return@withPermit
                    }
                    downloadedOk = (code == 0 && partFile.exists() && partFile.length() > 0L)
                    if (!downloadedOk) {
                        File(workDir, "$partName.aria2").delete()
                        partFile.delete()
                    }
                }

                // Pure-Kotlin Resumable HTTP Streaming Downloader (handles signed single-connection servers & cross-protocol redirects!)
                if (!downloadedOk) {
                    val streamUrl = if (signedSingleUse) rawUrl else targetUrl
                    downloadDirectHttpStream(jobId, job, streamUrl, partFile, referer, userAgent, cookie, speedHist)
                    if (pauseFlags[jobId] == true) {
                        keepWorkDirForResume = true
                        return@withPermit
                    }
                    if (cancelFlags[jobId] == true) {
                        clearNotification(jobId)
                        return@withPermit
                    }
                }

                if (!partFile.exists() || partFile.length() == 0L) {
                    throw IllegalStateException("Downloaded file was empty.")
                }

                val updatedTitle = job.optClean("title", resolvedName)
                val finalExt = updatedTitle.substringAfterLast('.', ext).lowercase().ifEmpty { ext }
                val stem = sanitizeFilename(updatedTitle.substringBeforeLast('.', updatedTitle))
                val finalName = uniqueFilename(stem, finalExt)
                val finalFile = File(downloadsDir, finalName)
                if (!partFile.renameTo(finalFile)) {
                    partFile.copyTo(finalFile, overwrite = true)
                }

                exportToPublicDownloads(finalFile, finalExt)

                val mediaType = when (finalExt) {
                    "gif" -> "gif"
                    in listOf("mp4", "mkv", "webm", "mov", "avi") -> "video"
                    in listOf("mp3", "m4a", "flac", "opus", "wav", "ogg") -> "audio"
                    else -> "file"
                }

                // Generate real thumbnail for direct video or image files
                val localThumbUrl: String? = when {
                    mediaType == "video" -> extractVideoThumbnailFrame(jobId, finalFile)
                    finalExt in listOf("jpg", "jpeg", "png", "webp") -> {
                        try {
                            val t = File(thumbsDir, "$jobId.$finalExt")
                            finalFile.copyTo(t, overwrite = true)
                            "/api/thumbs/${t.name}"
                        } catch (_: Exception) {
                            null
                        }
                    }
                    else -> null
                }

                val doneTime = System.currentTimeMillis() / 1000.0
                job.put("status", "completed")
                    .put("progress", 100.0)
                    .put("title", finalName)
                    .put("container", finalExt)
                    .put("stage_label", "Saved to Downloads/ClipDock")
                    .put("completed_at", doneTime)
                    .put("filename", finalName)
                    .put("filesize", finalFile.length())
                    .put("downloaded_bytes", finalFile.length())
                    .put("total_bytes", finalFile.length())
                    .put("speed_text", "")
                    .put("eta_seconds", 0)
                if (localThumbUrl != null) job.put("thumbnail", localThumbUrl)
                emitJob(job)
                updateNotification(jobId, finalName, 100, "Saved to Downloads/ClipDock", finished = true)

                val libItem = JSONObject()
                    .put("id", jobId)
                    .put("title", finalName)
                    .put("filename", finalName)
                    .put("media_type", mediaType)
                    .put("ext", finalExt)
                    .put("filesize", finalFile.length())
                    .put("duration", JSONObject.NULL)
                    .put("platform", "file")
                    .put("platform_label", "Direct File")
                    .put("source_url", targetUrl)
                    .put("thumbnail_url", localThumbUrl ?: JSONObject.NULL)
                    .put("created_at", doneTime)
                    .put("quality", finalExt.uppercase())
                    .put("trim_range", JSONObject.NULL)

                library.add(0, libItem)
                saveLibrary()
                emitLibrary()
            } catch (e: Exception) {
                if (pauseFlags[jobId] == true) {
                    keepWorkDirForResume = true
                } else if (cancelFlags[jobId] == true) {
                    clearNotification(jobId)
                } else {
                    markJobFailed(job, ANSI_REGEX.replace(e.message ?: "File download failed", "").take(240))
                }
            } finally {
                activeNativeProcesses.remove(jobId)
                if (!keepWorkDirForResume) {
                    workDir.deleteRecursively()
                }
            }
        }
    }

    private fun downloadDirectHttpStream(
        jobId: String,
        job: JSONObject,
        targetUrl: String,
        destFile: File,
        referer: String?,
        userAgent: String?,
        cookie: String?,
        speedHist: MutableList<Double>
    ) {
        val existingBytes = if (destFile.exists()) destFile.length() else 0L
        val cleanRef = referer?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
        val cleanCookie = cookie?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
        val ua = userAgent?.trim()?.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
            ?: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"

        var currentUrl = targetUrl
        var conn: HttpURLConnection? = null
        var redirects = 0
        while (redirects < 10) {
            extractAndValidateUrl(currentUrl)
            val attempt = (URL(currentUrl).openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                connectTimeout = 15_000
                readTimeout = 30_000
                setRequestProperty("User-Agent", ua)
                setRequestProperty("Accept", "*/*")
                setRequestProperty("Accept-Language", "en-US,en;q=0.9")
                if (cleanRef != null) setRequestProperty("Referer", cleanRef)
                if (cleanCookie != null && sameHost(currentUrl, targetUrl)) setRequestProperty("Cookie", cleanCookie)
                if (existingBytes > 0L) setRequestProperty("Range", "bytes=$existingBytes-")
            }
            val code = attempt.responseCode
            if (code in listOf(301, 302, 303, 307, 308)) {
                val loc = attempt.getHeaderField("Location")
                attempt.disconnect()
                if (loc.isNullOrBlank()) throw IllegalStateException("Redirect missing Location header.")
                currentUrl = URL(URL(currentUrl), loc).toString()
                redirects++
                continue
            }
            conn = attempt
            break
        }

        val activeConn = conn ?: throw IllegalStateException("Too many redirects while downloading file.")
        val code = activeConn.responseCode
        if (code !in 200..299 && code != 206) {
            activeConn.disconnect()
            val hint = when (code) {
                401, 403 -> "File server returned HTTP $code (link may require login or a valid Cookie/Referer header)."
                410 -> "File server returned HTTP 410 (this temporary download link has expired — copy a fresh link)."
                else -> "File server returned HTTP $code."
            }
            throw IllegalStateException(hint)
        }

        val cdisp = activeConn.getHeaderField("Content-Disposition") ?: ""
        val ctype = (activeConn.getHeaderField("Content-Type") ?: "application/octet-stream").substringBefore(";").trim().lowercase()
        if (cdisp.isNotBlank() && job.optClean("title").endsWith(".bin")) {
            val betterName = extractFilenameFromHeadersOrUrl(cdisp, currentUrl, ctype)
            if (betterName.isNotBlank()) job.put("title", betterName)
        }

        val append = (code == 206 && existingBytes > 0L)
        val startOffset = if (append) existingBytes else 0L
        val contentLen = activeConn.contentLengthLong
        val totalBytes = if (contentLen > 0L) startOffset + contentLen else job.optLong("total_bytes", 0L)

        val startMs = System.currentTimeMillis()
        var lastEmitMs = 0L
        var downloaded = startOffset

        activeConn.inputStream.use { input ->
            FileOutputStream(destFile, append).use { out ->
                val buf = ByteArray(65536)
                while (true) {
                    if (cancelFlags[jobId] == true || pauseFlags[jobId] == true) break
                    val n = input.read(buf)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    downloaded += n

                    val now = System.currentTimeMillis()
                    if (now - lastEmitMs >= 260L) {
                        lastEmitMs = now
                        val elapsedSec = ((now - startMs) / 1000.0).coerceAtLeast(0.05)
                        val bps = (downloaded - startOffset) / elapsedSec
                        val speedText = formatSpeedBps(bps)
                        val pct = if (totalBytes > 0L) ((downloaded.toDouble() / totalBytes) * 100.0).coerceIn(0.0, 99.5) else 0.0
                        val eta = if (totalBytes > 0L && bps > 0.0) ((totalBytes - downloaded) / bps).toLong() else -1L

                        speedHist.add(bps / (1024.0 * 1024.0))
                        if (speedHist.size > 24) speedHist.removeAt(0)
                        val arr = JSONArray()
                        speedHist.forEach { arr.put(it) }

                        job.put("status", "downloading")
                            .put("stage_label", "Downloading file")
                            .put("progress", kotlin.math.round(pct * 10.0) / 10.0)
                            .put("downloaded_bytes", downloaded)
                            .put("total_bytes", if (totalBytes > 0L) totalBytes else JSONObject.NULL)
                            .put("speed_text", speedText)
                            .put("speed_history", arr)
                            .put("eta_seconds", if (eta >= 0L) eta else JSONObject.NULL)
                        emitJob(job)
                        updateNotification(jobId, job.optClean("title", "File"), pct.toInt(), "Downloading $speedText")
                    }
                }
            }
        }
        activeConn.disconnect()
    }

    // ------------------------------------------------------------------
    // Social Media & Telegram Two-Stage Job Execution (Warm Python Worker!)
    // ------------------------------------------------------------------
    private suspend fun runJob(jobId: String) {
        val jobSem = if (jobs[jobId]?.optClean("platform") == "telegram") telegramSemaphore else socialSemaphore
        jobSem.withPermit {
            val job = jobs[jobId] ?: return@withPermit
            val req = jobRequests[jobId] ?: return@withPermit
            if (cancelFlags[jobId] == true) return@withPermit

            if (!engineReady) {
                initNativeEngine()
                if (!engineReady) {
                    markJobFailed(job, initError ?: "Engine not initialized")
                    return@withPermit
                }
            }

            val workDir = File(downloadsDir, ".work_$jobId").apply { mkdirs() }
            try {
                val url = req.optClean("url")
                val mode = req.optClean("mode", "video")
                val quality = req.optClean("quality", "best")
                val requestedExt = resolveOutputExt(mode, req.optClean("container", "mp4"))
                val bitrate = req.optClean("audio_bitrate", "192")
                val embedMeta = req.optBoolean("embed_metadata", true)
                val embedThumb = req.optBoolean("embed_thumbnail", true)
                val normalizeAudio = req.optBoolean("normalize_audio", false)
                val subLang = req.optClean("subtitle_lang").takeIf { it.isNotEmpty() }
                val hasStart = req.has("trim_start") && !req.isNull("trim_start")
                val hasEnd = req.has("trim_end") && !req.isNull("trim_end")
                val trimStart = if (hasStart) req.optDouble("trim_start", 0.0) else null
                val trimEnd = if (hasEnd) req.optDouble("trim_end", 0.0) else null
                val durationHint = req.optDouble("duration_hint", 0.0).let { if (it.isNaN()) 0.0 else it }
                val hasTrim = (trimStart != null && trimStart > 0.0) || (trimEnd != null && trimEnd > 0.0)
                val platformKey = job.optClean("platform", detectPlatform(url).first)
                var appliedRemoteTrim = hasTrim && trimEnd != null && trimEnd > (trimStart ?: 0.0) && durationHint > 120.0

                fun isPlaceholderTitle(t: String): Boolean {
                    val s = t.trim()
                    return s.isEmpty() || s.startsWith("http://") || s.startsWith("https://") ||
                        s.startsWith("tg://") || s.endsWith("Fetching title…") || s.equals("null", ignoreCase = true)
                }

                job.put("status", "inspecting").put("stage_label", "Starting instant stream")
                emitJob(job)
                updateNotification(jobId, job.optClean("title", "ClipDock"), 0, "Starting stream...")

                val jobStartMs = System.currentTimeMillis()
                val speedHist = mutableListOf<Double>()
                var lastEmitMs = 0L
                var workerResult: JSONObject? = null
                var srcFile: File? = null

                // Primary ultra-fast path: Persistent Warm Python Worker (0.0s cold boot, prewarmed RAM cache, TikTok multi-host, Telegram!)
                if (warmWorker.ensureStarted(waitTimeoutMs = 10_000L)) {
                    val useTurboAria2c = aria2cReady && !appliedRemoteTrim &&
                        platformKey !in listOf("youtube", "dailymotion", "tiktok", "instagram", "facebook", "telegram")
                    val rpcPayload = JSONObject()
                        .put("job_id", jobId)
                        .put("url", url)
                        .put("work_dir", workDir.absolutePath)
                        .put("mode", mode)
                        .put("quality", quality)
                        .put("container", requestedExt)
                        .put("platform", platformKey)
                        .put("duration_hint", durationHint)
                        .put("use_aria2c", useTurboAria2c)
                        .put("ig_dp_mode", req.optClean("ig_dp_mode", "current"))
                    if (subLang != null && mode == "video") rpcPayload.put("sub_lang", subLang)
                    if (appliedRemoteTrim && trimStart != null) rpcPayload.put("trim_start", trimStart)
                    if (appliedRemoteTrim && trimEnd != null) rpcPayload.put("trim_end", trimEnd)

                    val onWorkerEvent: (JSONObject) -> Unit = { ev ->
                        if (cancelFlags[jobId] != true) {
                            when (ev.optString("type")) {
                                "meta" -> {
                                    val t = ev.optClean("title")
                                    if (t.isNotEmpty() && isPlaceholderTitle(job.optClean("title"))) {
                                        job.put("title", t)
                                    }
                                    val up = ev.optClean("uploader")
                                    if (up.isNotEmpty() && req.optClean("uploader_hint").isEmpty()) req.put("uploader_hint", up)
                                    val th = ev.optClean("thumbnail")
                                    if (th.startsWith("http") && !job.optClean("thumbnail").startsWith("http")) job.put("thumbnail", th)
                                    val d = ev.optDouble("duration", 0.0)
                                    if (!d.isNaN() && d > 0.0) job.put("duration", d)
                                    val estSz = ev.optLong("total_bytes", 0L)
                                    if (estSz > 0L && job.optLong("total_bytes", 0L) <= 0L) job.put("total_bytes", estSz)
                                    emitJob(job)
                                }
                                "progress" -> {
                                    val now = System.currentTimeMillis()
                                    val rawPct = ev.optDouble("progress", -1.0)
                                    val scaled = if (rawPct >= 0.0) (rawPct.coerceIn(0.0, 100.0) * 0.86) else job.optDouble("progress", 0.0)
                                    val speedStr = ev.optClean("speed_text")
                                    if (speedStr.isNotEmpty()) {
                                        job.put("speed_text", speedStr)
                                        val mbps = parseSpeedMbps(speedStr)
                                        if (mbps != null && now - lastEmitMs >= 300L) {
                                            speedHist.add(mbps)
                                            if (speedHist.size > 24) speedHist.removeAt(0)
                                            val arr = JSONArray()
                                            speedHist.forEach { arr.put(it) }
                                            job.put("speed_history", arr)
                                        }
                                    }
                                    if (ev.has("downloaded_bytes")) job.put("downloaded_bytes", ev.optLong("downloaded_bytes", 0L))
                                    if (ev.has("total_bytes") && !ev.isNull("total_bytes")) job.put("total_bytes", ev.optLong("total_bytes"))
                                    val stage = ev.optClean("stage_label", "Downloading stream")
                                    val eta = if (ev.has("eta_seconds") && !ev.isNull("eta_seconds")) ev.optLong("eta_seconds") else -1L

                                    job.put("status", "downloading")
                                        .put("stage_label", stage)
                                        .put("progress", kotlin.math.round(scaled * 10.0) / 10.0)
                                        .put("eta_seconds", if (eta >= 0L) eta else JSONObject.NULL)

                                    if (now - lastEmitMs >= 240L || rawPct >= 99.0) {
                                        lastEmitMs = now
                                        emitJob(job)
                                        updateNotification(jobId, job.optClean("title", "ClipDock"), scaled.toInt(), stage)
                                    }
                                }
                            }
                        }
                    }

                    val wr: JSONObject = try {
                        warmWorker.call(
                            cmd = "download",
                            payload = rpcPayload,
                            onEvent = onWorkerEvent,
                            timeoutSec = 3600L
                        )
                    } catch (dnsErr: Exception) {
                        val msgLow = (dnsErr.message ?: "").lowercase()
                        val isDnsBlip = cancelFlags[jobId] != true && (
                            msgLow.contains("errno 7") || msgLow.contains("no address associated") || msgLow.contains("transporterror")
                        )
                        if (isDnsBlip) {
                            job.put("stage_label", "Reconnecting network & resuming…")
                            emitJob(job)
                            kotlinx.coroutines.delay(2200L)
                            warmWorker.restartIfIdle()
                            warmWorker.call(
                                cmd = "download",
                                payload = rpcPayload,
                                onEvent = onWorkerEvent,
                                timeoutSec = 3600L
                            )
                        } else {
                            throw dnsErr
                        }
                    }
                    workerResult = wr

                    if (wr.has("applied_remote_trim")) {
                        appliedRemoteTrim = wr.optBoolean("applied_remote_trim", appliedRemoteTrim)
                    }
                    val realTitle = wr.optClean("title")
                    if (realTitle.isNotEmpty() && isPlaceholderTitle(job.optClean("title"))) {
                        job.put("title", realTitle)
                    }
                    val up = wr.optClean("uploader")
                    if (up.isNotEmpty() && req.optClean("uploader_hint").isEmpty()) req.put("uploader_hint", up)
                    val th = wr.optClean("thumbnail")
                    if (th.startsWith("http") && !job.optClean("thumbnail").startsWith("http")) job.put("thumbnail", th)
                    val d = wr.optDouble("duration", 0.0)
                    if (!d.isNaN() && d > 0.0 && (job.isNull("duration") || job.optDouble("duration", 0.0) <= 0.0)) job.put("duration", d)

                    val sp = wr.optClean("src_path")
                    if (sp.isNotEmpty() && File(sp).exists()) {
                        srcFile = File(sp)
                    }
                } else {
                    // Legacy subprocess fallback if warm worker could not boot
                    val cachedInfo = if (subLang == null && !appliedRemoteTrim) getFreshCachedInfoFile(url) else null
                    val outTemplate = File(workDir, "source.%(ext)s").absolutePath
                    val onProgress: (Float, Long, String) -> Unit = { progress, etaSec, line ->
                        if (cancelFlags[jobId] != true) {
                            val now = System.currentTimeMillis()
                            val scaled = if (progress >= 0f) (progress.coerceIn(0f, 100f) * 0.84f).toDouble() else job.optDouble("progress", 0.0)
                            val speedStr = parseSpeedFromLine(line)
                            if (speedStr != null) job.put("speed_text", speedStr)
                            job.put("status", "downloading")
                                .put("stage_label", "Downloading stream")
                                .put("progress", kotlin.math.round(scaled * 10.0) / 10.0)
                                .put("eta_seconds", if (etaSec >= 0L) etaSec else JSONObject.NULL)
                            if (now - lastEmitMs >= 260L) {
                                lastEmitMs = now
                                emitJob(job)
                            }
                        }
                    }
                    val primaryReq = buildAcquisitionRequest(
                        url = url,
                        outTemplate = outTemplate,
                        mode = mode,
                        quality = quality,
                        container = requestedExt,
                        subLang = if (mode == "video") subLang else null,
                        trimStart = if (appliedRemoteTrim) trimStart else null,
                        trimEnd = if (appliedRemoteTrim) trimEnd else null,
                        fallback = false,
                        cachedInfoFile = cachedInfo,
                        useAria2c = false
                    )
                    YoutubeDL.getInstance().execute(primaryReq, jobId, onProgress)
                    val infoJson = workDir.listFiles()?.firstOrNull { it.name.endsWith(".info.json") }
                    if (infoJson != null) {
                        hydrateJobFromInfoJson(job, req, infoJson)
                        emitJob(job)
                    }
                }

                if (cancelFlags[jobId] == true) {
                    clearNotification(jobId)
                    return@withPermit
                }

                if (srcFile == null) {
                    val mediaCandidates = workDir.listFiles()?.filter { f ->
                        f.isFile && f.length() > 0 && f.extension.lowercase() !in listOf("part", "ytdl", "json", "srt", "vtt", "aria2")
                    } ?: emptyList()
                    srcFile = mediaCandidates.maxByOrNull { it.length() }
                }
                val resolvedSrc = srcFile ?: throw IllegalStateException("No downloadable media stream was produced.")

                // Direct non-media files from Telegram (APKs, ZIPs, PDFs, Photos, Docs) skip FFmpeg completely!
                val isDirectAsset = workerResult?.optBoolean("is_direct_file", false) == true ||
                    resolvedSrc.extension.lowercase() !in listOf("mp4", "mkv", "webm", "mov", "avi", "ts", "flv", "m4v", "mp3", "m4a", "flac", "opus", "wav", "ogg", "aac")

                if (isDirectAsset) {
                    val origName = workerResult?.optClean("filename").orEmpty().ifEmpty {
                        val safeTitle = job.optClean("title", "file").takeIf { !isPlaceholderTitle(it) } ?: "telegram_file"
                        "${sanitizeFilename(safeTitle)}.${resolvedSrc.extension.ifEmpty { "bin" }}"
                    }
                    val cleanOrig = sanitizeFullFilename(origName)
                    val ext = cleanOrig.substringAfterLast('.', resolvedSrc.extension.ifEmpty { "bin" }).lowercase()
                    val stem = sanitizeFilename(cleanOrig.substringBeforeLast('.', cleanOrig))
                    val finalName = uniqueFilename(stem, ext)
                    val finalFile = File(downloadsDir, finalName)
                    if (!resolvedSrc.renameTo(finalFile)) {
                        resolvedSrc.copyTo(finalFile, overwrite = true)
                    }
                    exportToPublicDownloads(finalFile, ext)

                    val assetThumb: String? = if (ext in listOf("jpg", "jpeg", "png", "webp")) {
                        try {
                            val t = File(thumbsDir, "$jobId.$ext")
                            finalFile.copyTo(t, overwrite = true)
                            "/api/thumbs/${t.name}"
                        } catch (_: Exception) {
                            null
                        }
                    } else {
                        cacheThumbnail(jobId, job.optClean("thumbnail").takeIf { it.startsWith("http") })
                    }

                    val displayTitle = job.optClean("title").takeIf { !isPlaceholderTitle(it) } ?: finalName
                    val doneTime = System.currentTimeMillis() / 1000.0

                    // Handle optional extra files (e.g. Instagram Current + Older DP returning both distinct avatars)
                    var savedExtras = 0
                    val extraArr = workerResult?.optJSONArray("extra_files")
                    if (extraArr != null && extraArr.length() > 0) {
                        for (ei in 0 until extraArr.length()) {
                            val exObj = extraArr.optJSONObject(ei) ?: continue
                            val exSrcPath = exObj.optClean("src_path")
                            if (exSrcPath.isEmpty()) continue
                            val exSrc = File(exSrcPath)
                            if (!exSrc.isFile || exSrc.length() <= 0L) continue
                            val exOrigName = sanitizeFullFilename(exObj.optClean("filename").ifEmpty { exSrc.name })
                            val exExt = exOrigName.substringAfterLast('.', exSrc.extension.ifEmpty { "jpg" }).lowercase()
                            val exStem = sanitizeFilename(exOrigName.substringBeforeLast('.', exOrigName))
                            val exFinalName = uniqueFilename(exStem, exExt)
                            val exFinalFile = File(downloadsDir, exFinalName)
                            if (!exSrc.renameTo(exFinalFile)) {
                                exSrc.copyTo(exFinalFile, overwrite = true)
                            }
                            exportToPublicDownloads(exFinalFile, exExt)
                            val exThumb: String? = if (exExt in listOf("jpg", "jpeg", "png", "webp")) {
                                try {
                                    val t = File(thumbsDir, "${jobId}_extra_${ei}.$exExt")
                                    exFinalFile.copyTo(t, overwrite = true)
                                    "/api/thumbs/${t.name}"
                                } catch (_: Exception) {
                                    null
                                }
                            } else null
                            val exTitle = exObj.optClean("title").ifEmpty { exFinalName }
                            val exBadge = exObj.optClean("quality_badge").ifEmpty { exExt.uppercase() }
                            val exItem = JSONObject()
                                .put("id", "${jobId}_e${ei}")
                                .put("title", exTitle)
                                .put("filename", exFinalName)
                                .put("media_type", "file")
                                .put("ext", exExt)
                                .put("filesize", exFinalFile.length())
                                .put("duration", JSONObject.NULL)
                                .put("platform", job.optClean("platform", "file"))
                                .put("platform_label", job.optClean("platform_label", "Direct File"))
                                .put("source_url", url)
                                .put("thumbnail_url", exThumb ?: JSONObject.NULL)
                                .put("created_at", doneTime - 0.01 * (ei + 1))
                                .put("quality", exBadge)
                                .put("trim_range", JSONObject.NULL)
                            library.add(0, exItem)
                            savedExtras += 1
                        }
                    }

                    val doneStage = workerResult?.optClean("stage_note").orEmpty().ifEmpty {
                        if (savedExtras > 0) "Saved ${1 + savedExtras} photos to Downloads/ClipDock"
                        else "Saved to Downloads/ClipDock"
                    }
                    job.put("status", "completed")
                        .put("progress", 100.0)
                        .put("title", displayTitle)
                        .put("mode", "file")
                        .put("container", ext)
                        .put("stage_label", doneStage)
                        .put("completed_at", doneTime)
                        .put("filename", finalName)
                        .put("filesize", finalFile.length())
                        .put("speed_text", "")
                        .put("eta_seconds", 0)
                    if (assetThumb != null) job.put("thumbnail", assetThumb)
                    emitJob(job)
                    updateNotification(jobId, displayTitle, 100, doneStage, finished = true)

                    val libItem = JSONObject()
                        .put("id", jobId)
                        .put("title", displayTitle)
                        .put("filename", finalName)
                        .put("media_type", "file")
                        .put("ext", ext)
                        .put("filesize", finalFile.length())
                        .put("duration", JSONObject.NULL)
                        .put("platform", job.optClean("platform", "file"))
                        .put("platform_label", job.optClean("platform_label", "Direct File"))
                        .put("source_url", url)
                        .put("thumbnail_url", assetThumb ?: JSONObject.NULL)
                        .put("created_at", doneTime)
                        .put("quality", workerResult?.optClean("quality_badge").orEmpty().ifEmpty { ext.uppercase() })
                        .put("trim_range", JSONObject.NULL)
                    library.add(0, libItem)
                    saveLibrary()
                    emitLibrary()
                    val totalMs = System.currentTimeMillis() - jobStartMs
                    val wd = workerResult?.optJSONObject("worker_diag")
                    val ttfb = wd?.optLong("first_byte_ms", -1L)?.takeIf { it >= 0L }
                    val avgSpd = if (totalMs > 0L) finalFile.length() * 1000.0 / totalMs else null
                    diagnostics.record(
                        category = "download",
                        event = "complete",
                        platform = platformKey,
                        status = "ok",
                        durationMs = totalMs,
                        firstByteMs = ttfb,
                        speedBps = avgSpd,
                        bytes = finalFile.length(),
                        extra = wd
                    )
                    return@withPermit
                }

                val subFile = workDir.listFiles()?.firstOrNull { f ->
                    f.isFile && f.extension.lowercase() in listOf("srt", "vtt")
                }

                // Fetch remote thumbnail in parallel with ffprobe so thumbnail I/O never slows down saving!
                val thumbDeferred = scope.async {
                    cacheThumbnail(jobId, job.optClean("thumbnail").takeIf { it.startsWith("http") })
                }

                // Stage 2: Probe streams once & process cleanly with bundled libffmpeg.so
                val probe = probeStreams(resolvedSrc)
                val effectiveMode = if (mode == "video" && !probe.hasVideo && probe.hasAudio) "audio" else mode
                val effectiveExt = if (mode == "video" && !probe.hasVideo && probe.hasAudio) "mp3" else requestedExt
                if (effectiveMode != mode) {
                    job.put("mode", effectiveMode).put("container", effectiveExt)
                }

                val processingLabel = processingStageLabel(effectiveMode, effectiveExt, hasTrim)
                job.put("status", "processing").put("stage_label", processingLabel).put("progress", 90.0)
                emitJob(job)
                updateNotification(jobId, job.optClean("title", "ClipDock"), 90, processingLabel)

                val cleanDisplayTitle = job.optClean("title").takeIf { !isPlaceholderTitle(it) }
                    ?: "${job.optClean("platform_label", "ClipDock")} Clip"
                job.put("title", cleanDisplayTitle)

                val template = req.optClean("filename_template", "{title}").ifEmpty { "{title}" }
                val stem = sanitizeFilename(
                    template
                        .replace("{title}", cleanDisplayTitle)
                        .replace("{uploader}", req.optClean("uploader_hint", "creator"))
                        .replace("{resolution}", if (quality.all { it.isDigit() }) "${quality}p" else quality)
                        .replace("{date}", "clipdock")
                )
                val finalName = uniqueFilename(stem, effectiveExt)
                val finalFile = File(downloadsDir, finalName)

                val needsLocalTrim = hasTrim && !appliedRemoteTrim
                val needsStage2 = effectiveMode != "video" ||
                    needsLocalTrim ||
                    normalizeAudio ||
                    subFile != null ||
                    resolvedSrc.extension.lowercase() != effectiveExt

                var localThumbUrl = thumbDeferred.await()
                val localThumbFile = localThumbUrl?.let { File(thumbsDir, it.substringAfterLast("/")) }?.takeIf { it.exists() }

                if (needsStage2) {
                    processWithBundledFfmpeg(
                        src = resolvedSrc,
                        dst = finalFile,
                        probe = probe,
                        mode = effectiveMode,
                        outExt = effectiveExt,
                        bitrate = bitrate,
                        trimStart = if (needsLocalTrim) trimStart else null,
                        trimEnd = if (needsLocalTrim) trimEnd else null,
                        normalizeAudio = normalizeAudio,
                        embedMetadata = embedMeta,
                        embedThumbnail = embedThumb,
                        title = cleanDisplayTitle,
                        uploader = req.optClean("uploader_hint"),
                        subtitleFile = subFile,
                        thumbFile = localThumbFile,
                        gifFps = req.optInt("gif_fps", 15).coerceIn(5, 30),
                        gifWidth = req.optInt("gif_width", 480).coerceIn(240, 960)
                    )
                } else {
                    if (!resolvedSrc.renameTo(finalFile)) {
                        resolvedSrc.copyTo(finalFile, overwrite = true)
                    }
                }

                if (!finalFile.exists() || finalFile.length() == 0L) {
                    throw IllegalStateException("Output file was empty after processing.")
                }

                // If remote thumbnail was missing or blocked, extract a crisp real frame directly from the video!
                if (localThumbUrl == null && effectiveMode != "audio" && effectiveExt != "gif") {
                    localThumbUrl = extractVideoThumbnailFrame(jobId, finalFile)
                }

                exportToPublicDownloads(finalFile, effectiveExt)

                val finalDuration = if (needsStage2) probeStreams(finalFile).duration else probe.duration
                val mediaType = when {
                    effectiveExt == "gif" -> "gif"
                    effectiveMode == "audio" || effectiveExt in listOf("mp3", "m4a", "flac", "opus", "wav", "ogg") -> "audio"
                    else -> "video"
                }

                val doneTime = System.currentTimeMillis() / 1000.0
                job.put("status", "completed")
                    .put("progress", 100.0)
                    .put("title", cleanDisplayTitle)
                    .put("stage_label", "Saved to Downloads/ClipDock")
                    .put("completed_at", doneTime)
                    .put("filename", finalName)
                    .put("filesize", finalFile.length())
                    .put("duration", finalDuration ?: job.opt("duration") ?: JSONObject.NULL)
                    .put("speed_text", "")
                    .put("eta_seconds", 0)
                if (localThumbUrl != null) job.put("thumbnail", localThumbUrl)
                emitJob(job)
                updateNotification(jobId, cleanDisplayTitle, 100, "Saved to Downloads/ClipDock", finished = true)

                val libItem = JSONObject()
                    .put("id", jobId)
                    .put("title", cleanDisplayTitle)
                    .put("filename", finalName)
                    .put("media_type", mediaType)
                    .put("ext", effectiveExt)
                    .put("filesize", finalFile.length())
                    .put("duration", finalDuration ?: job.opt("duration") ?: JSONObject.NULL)
                    .put("platform", job.optClean("platform", "generic"))
                    .put("platform_label", job.optClean("platform_label", "Web Media"))
                    .put("source_url", url)
                    .put("thumbnail_url", localThumbUrl ?: job.opt("thumbnail") ?: JSONObject.NULL)
                    .put("created_at", doneTime)
                    .put("quality", if (quality.all { it.isDigit() }) "${quality}p" else quality.uppercase())
                    .put("trim_range", job.opt("trim_range") ?: JSONObject.NULL)

                library.add(0, libItem)
                saveLibrary()
                emitLibrary()
                val totalMs = System.currentTimeMillis() - jobStartMs
                val wd = workerResult?.optJSONObject("worker_diag")
                val ttfb = wd?.optLong("first_byte_ms", -1L)?.takeIf { it >= 0L }
                val avgSpd = if (totalMs > 0L) finalFile.length() * 1000.0 / totalMs else null
                diagnostics.record(
                    category = "download",
                    event = "complete",
                    platform = platformKey,
                    status = "ok",
                    durationMs = totalMs,
                    firstByteMs = ttfb,
                    speedBps = avgSpd,
                    bytes = finalFile.length(),
                    extra = wd
                )
            } catch (e: Exception) {
                if (cancelFlags[jobId] == true || e is InterruptedException) {
                    clearNotification(jobId)
                } else {
                    markJobFailed(job, ANSI_REGEX.replace(e.message ?: "Download failed", "").take(240))
                }
            } finally {
                workDir.deleteRecursively()
            }
        }
    }

    private fun hydrateJobFromInfoJson(job: JSONObject, req: JSONObject, infoFile: File) {
        try {
            val info = JSONObject(infoFile.readText(Charsets.UTF_8))
            val realTitle = info.optClean("title")
            val curTitle = job.optClean("title")
            if (realTitle.isNotEmpty() && (curTitle.isEmpty() || curTitle.startsWith("http://") || curTitle.startsWith("https://") || curTitle.endsWith("Fetching title…"))) {
                job.put("title", realTitle)
            }
            val uploader = info.optClean("uploader", info.optClean("channel"))
            if (uploader.isNotEmpty() && req.optClean("uploader_hint").isEmpty()) {
                req.put("uploader_hint", uploader)
            }
            val thumb = info.optClean("thumbnail")
            if (thumb.startsWith("http") && !job.optClean("thumbnail").startsWith("http")) {
                job.put("thumbnail", thumb)
            }
            val dur = info.optDouble("duration", 0.0)
            if (!dur.isNaN() && dur > 0.0 && (job.isNull("duration") || job.optDouble("duration", 0.0) <= 0.0)) {
                job.put("duration", dur)
            }
        } catch (_: Exception) {
        }
    }

    private fun buildFormatSelector(mode: String, container: String, quality: String, fallback: Boolean): String {
        val qH = if (quality.all { it.isDigit() } && quality.isNotEmpty()) "[height<=$quality]" else ""
        val qW = if (quality.all { it.isDigit() } && quality.isNotEmpty()) "[width<=$quality]" else ""
        return when (mode) {
            "audio" -> if (fallback) {
                "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best"
            } else {
                "bestaudio/best"
            }
            "video_only" -> if (fallback) {
                "bestvideo/best"
            } else {
                val prefExt = if (container == "webm") "webm" else "mp4"
                "bestvideo$qH[ext=$prefExt]/bestvideo$qW[ext=$prefExt]/bestvideo$qH/bestvideo$qW/best$qH/best$qW/bestvideo/best"
            }
            "gif" -> if (fallback) {
                "best[height<=720]/best[width<=720]/bestvideo+bestaudio/best"
            } else {
                "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[width<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/best[width<=720]/bestvideo+bestaudio/best"
            }
            else -> when {
                fallback -> "best$qH[ext=mp4]/best$qW[ext=mp4]/bestvideo$qH+bestaudio/bestvideo$qW+bestaudio/bestvideo+bestaudio/best"
                container == "webm" -> "bestvideo$qH[ext=webm]+bestaudio[ext=webm]/bestvideo$qW[ext=webm]+bestaudio[ext=webm]/bestvideo$qH+bestaudio/bestvideo$qW+bestaudio/best$qH/best$qW/bestvideo+bestaudio/best"
                container == "mp4" -> "bestvideo$qH[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo$qW[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo$qH[ext=mp4]+bestaudio[ext=m4a]/bestvideo$qW[ext=mp4]+bestaudio[ext=m4a]/best$qH[ext=mp4]/best$qW[ext=mp4]/bestvideo$qH+bestaudio/bestvideo$qW+bestaudio/bestvideo+bestaudio/best"
                else -> "bestvideo$qH[ext=mp4]+bestaudio[ext=m4a]/bestvideo$qW[ext=mp4]+bestaudio[ext=m4a]/bestvideo$qH+bestaudio/bestvideo$qW+bestaudio/best$qH/best$qW/bestvideo+bestaudio/best"
            }
        }
    }

    private fun buildAcquisitionRequest(
        url: String,
        outTemplate: String,
        mode: String,
        quality: String,
        container: String,
        subLang: String?,
        trimStart: Double?,
        trimEnd: Double?,
        fallback: Boolean,
        cachedInfoFile: File? = null,
        useAria2c: Boolean = false
    ): YoutubeDLRequest {
        val req = if (cachedInfoFile != null) {
            YoutubeDLRequest(emptyList()).apply {
                addOption("--load-info-json", cachedInfoFile.absolutePath)
            }
        } else {
            YoutubeDLRequest(url)
        }
        return req.apply {
            addOption("--no-playlist")
            addOption("--no-warnings")
            addOption("--newline")
            addOption("--no-check-formats")
            addOption("--no-mtime")
            addOption("--continue")
            addOption("--concurrent-fragments", "8")
            addOption("--buffer-size", "64K")
            addOption("--retries", "10")
            addOption("--fragment-retries", "10")
            addOption("--socket-timeout", "20")
            if (cachedInfoFile == null) {
                addOption("--write-info-json")
            }
            addOption("-o", outTemplate)
            addOption("-f", buildFormatSelector(mode, container, quality, fallback))

            // 16-connection native aria2c acceleration for direct CDN streams (with valid -k 1M split size)
            if (useAria2c && !fallback && aria2cReady && trimStart == null && trimEnd == null) {
                addOption("--downloader", "libaria2c.so")
                val caFile = File(context.noBackupFilesDir, "youtubedl-android/packages/python/usr/etc/tls/cert.pem")
                if (caFile.exists()) {
                    // addCommands appends after YoutubeDL.executeImpl's options so both --ca-certificate and --summary-interval=1 apply together
                    val activeDns = warmWorker.currentDnsServers()
                    val dnsArg = if (activeDns.isNotEmpty()) " --async-dns=true --async-dns-server=${activeDns.joinToString(",")}" else ""
                    addCommands(
                        listOf(
                            "--downloader-args",
                            "aria2c:--ca-certificate=${caFile.absolutePath} --summary-interval=1 -x 16 -s 16 -j 16 -k 1M --file-allocation=none --max-tries=3 --retry-wait=1$dnsArg"
                        )
                    )
                }
            }

            // Merge safely: MP4->mp4, MKV/GIF->mkv; for WebM let yt-dlp merge naturally (webm if VP9+Opus, mkv otherwise)
            // so H.264+AAC never fails merging into WebM before Stage 2 handles transcoding cleanly!
            when {
                mode == "video" && container == "mp4" -> addOption("--merge-output-format", "mp4")
                mode == "video" && container == "mkv" -> addOption("--merge-output-format", "mkv")
                mode == "gif" -> addOption("--merge-output-format", "mkv")
            }

            if (subLang != null && mode == "video") {
                addOption("--write-subs")
                addOption("--write-auto-subs")
                addOption("--sub-langs", subLang)
                addOption("--sub-format", "srt/vtt/best")
            }

            if (trimStart != null || trimEnd != null) {
                val startStr = formatSectionTime(trimStart ?: 0.0)
                val endStr = if (trimEnd != null && trimEnd > (trimStart ?: 0.0)) formatSectionTime(trimEnd) else "inf"
                addOption("--download-sections", "*$startStr-$endStr")
                addOption("--force-keyframes-at-cuts")
            }
        }
    }

    // ------------------------------------------------------------------
    // Stage 2: Native Bundled libffmpeg.so & libffprobe.so Engine
    // ------------------------------------------------------------------
    private fun bundledLdLibraryPath(): String {
        val baseDir = File(context.noBackupFilesDir, "youtubedl-android/packages")
        return listOf(
            File(baseDir, "ffmpeg/usr/lib").absolutePath,
            File(baseDir, "aria2c/usr/lib").absolutePath,
            File(baseDir, "python/usr/lib").absolutePath,
            context.applicationInfo.nativeLibraryDir
        ).joinToString(":")
    }

    private fun findBundledBinary(libName: String, fallbackSubpath: String): File? {
        val candidates = listOf(
            File(context.applicationInfo.nativeLibraryDir, libName),
            File(context.noBackupFilesDir, fallbackSubpath),
            File(context.filesDir, fallbackSubpath)
        )
        return candidates.firstOrNull { it.exists() && it.canExecute() }
    }

    private fun runBundledFfmpeg(args: List<String>) {
        val ffmpegBin = findBundledBinary("libffmpeg.so", "youtubedl-android/packages/ffmpeg/usr/bin/ffmpeg")
            ?: throw IllegalStateException("Bundled ffmpeg binary not found on this device.")
        val cmd = listOf(ffmpegBin.absolutePath) + args
        val proc = ProcessBuilder(cmd).apply {
            environment()["LD_LIBRARY_PATH"] = bundledLdLibraryPath()
            redirectErrorStream(true)
        }.start()
        val output = proc.inputStream.bufferedReader().readText()
        val code = proc.waitFor()
        if (code != 0) {
            val tail = output.lines().map { it.trim() }.lastOrNull { it.isNotEmpty() } ?: "exit code $code"
            throw IllegalStateException("ffmpeg failed: ${tail.take(180)}")
        }
    }

    private fun probeStreams(file: File): ProbeResult {
        val ffprobeBin = findBundledBinary("libffprobe.so", "youtubedl-android/packages/ffmpeg/usr/bin/ffprobe")
            ?: return ProbeResult(hasVideo = true, hasAudio = true, vcodec = "", acodec = "", duration = null)
        return try {
            val proc = ProcessBuilder(
                ffprobeBin.absolutePath,
                "-v", "error",
                "-show_entries", "stream=codec_type,codec_name:format=duration",
                "-of", "json",
                file.absolutePath
            ).apply {
                environment()["LD_LIBRARY_PATH"] = bundledLdLibraryPath()
            }.start()
            val out = proc.inputStream.bufferedReader().readText()
            if (proc.waitFor() != 0 || out.isBlank()) {
                return ProbeResult(true, true, "", "", null)
            }
            val json = JSONObject(out)
            val streams = json.optJSONArray("streams") ?: JSONArray()
            var vcodec = ""
            var acodec = ""
            for (i in 0 until streams.length()) {
                val s = streams.optJSONObject(i) ?: continue
                when (s.optString("codec_type")) {
                    "video" -> if (vcodec.isEmpty()) vcodec = s.optString("codec_name", "")
                    "audio" -> if (acodec.isEmpty()) acodec = s.optString("codec_name", "")
                }
            }
            val durStr = json.optJSONObject("format")?.optString("duration")
            val dur = durStr?.toDoubleOrNull()?.let { kotlin.math.round(it * 100.0) / 100.0 }
            ProbeResult(
                hasVideo = vcodec.isNotEmpty(),
                hasAudio = acodec.isNotEmpty(),
                vcodec = vcodec,
                acodec = acodec,
                duration = dur
            )
        } catch (_: Exception) {
            ProbeResult(true, true, "", "", null)
        }
    }

    private fun processWithBundledFfmpeg(
        src: File,
        dst: File,
        probe: ProbeResult,
        mode: String,
        outExt: String,
        bitrate: String,
        trimStart: Double?,
        trimEnd: Double?,
        normalizeAudio: Boolean,
        embedMetadata: Boolean,
        embedThumbnail: Boolean,
        title: String,
        uploader: String,
        subtitleFile: File?,
        thumbFile: File?,
        gifFps: Int,
        gifWidth: Int
    ) {
        val trimArgs = mutableListOf<String>()
        if (trimStart != null && trimStart > 0.0) {
            trimArgs.addAll(listOf("-ss", String.format("%.3f", trimStart)))
        }
        if (trimEnd != null && trimEnd > (trimStart ?: 0.0)) {
            val dur = trimEnd - (trimStart ?: 0.0)
            trimArgs.addAll(listOf("-t", String.format("%.3f", dur)))
        }

        val metaArgs = mutableListOf<String>()
        if (embedMetadata) {
            if (title.isNotEmpty()) metaArgs.addAll(listOf("-metadata", "title=$title"))
            if (uploader.isNotEmpty()) metaArgs.addAll(listOf("-metadata", "artist=$uploader"))
        }

        // ---- 1. GIF Mode (Two-pass Lanczos + Sierra2) ----
        if (mode == "gif") {
            if (!probe.hasVideo) throw IllegalArgumentException("Cannot render a GIF from an audio-only track. Switch to Audio mode.")
            val gifTrim = trimArgs.toMutableList()
            val tIdx = gifTrim.indexOf("-t")
            if (tIdx < 0) {
                gifTrim.addAll(listOf("-t", "12"))
            } else if (tIdx + 1 < gifTrim.size) {
                val cap = (gifTrim[tIdx + 1].toDoubleOrNull() ?: 12.0).coerceAtMost(20.0)
                gifTrim[tIdx + 1] = String.format("%.3f", cap)
            }
            val palette = File(dst.parentFile, "${dst.nameWithoutExtension}.palette.png")
            val vfBase = "fps=$gifFps,scale=$gifWidth:-1:flags=lanczos"
            try {
                runBundledFfmpeg(listOf("-y") + gifTrim + listOf("-i", src.absolutePath, "-vf", "$vfBase,palettegen=stats_mode=diff", palette.absolutePath))
                runBundledFfmpeg(listOf("-y") + gifTrim + listOf("-i", src.absolutePath, "-i", palette.absolutePath, "-lavfi", "$vfBase [x]; [x][1:v] paletteuse=dither=sierra2_4a", dst.absolutePath))
            } finally {
                palette.delete()
            }
            return
        }

        // ---- 2. Audio Only Mode ----
        if (mode == "audio") {
            if (!probe.hasAudio) throw IllegalArgumentException("This media has no audio stream to extract.")
            val afArgs = if (normalizeAudio) listOf("-af", "loudnorm=I=-14:TP=-1.5:LRA=11") else emptyList()
            val codecArgs = when (outExt) {
                "mp3" -> listOf("-c:a", "libmp3lame", "-b:a", "${bitrate}k")
                "m4a" -> listOf("-c:a", "aac", "-b:a", "${bitrate}k")
                "opus" -> listOf("-c:a", "libopus", "-b:a", "${bitrate}k")
                "flac" -> listOf("-c:a", "flac")
                "wav" -> listOf("-c:a", "pcm_s16le")
                else -> listOf("-c:a", "libmp3lame", "-b:a", "192k")
            }
            val tryCover = embedThumbnail && thumbFile != null && thumbFile.exists() && outExt in listOf("mp3", "m4a")
            if (tryCover) {
                try {
                    val coverArgs = if (outExt == "mp3") {
                        listOf("-c:v", "mjpeg", "-id3v2_version", "3")
                    } else {
                        listOf("-c:v", "mjpeg", "-disposition:v:0", "attached_pic")
                    }
                    runBundledFfmpeg(
                        listOf("-y") + trimArgs + listOf("-i", src.absolutePath, "-i", thumbFile!!.absolutePath, "-map", "0:a", "-map", "1:v") +
                            coverArgs + afArgs + codecArgs + metaArgs + listOf(dst.absolutePath)
                    )
                    return
                } catch (_: Exception) {
                    dst.delete()
                }
            }
            runBundledFfmpeg(listOf("-y") + trimArgs + listOf("-i", src.absolutePath, "-vn") + afArgs + codecArgs + metaArgs + listOf(dst.absolutePath))
            return
        }

        // ---- 3. Video Only (Mute) Mode ----
        if (mode == "video_only") {
            if (!probe.hasVideo) throw IllegalArgumentException("This source has no video stream. Switch to Audio mode.")
            val needTrim = trimArgs.isNotEmpty()
            val faststart = if (outExt == "mp4") listOf("-movflags", "+faststart") else emptyList()
            if (outExt == "webm") {
                if (!needTrim && probe.vcodec in listOf("vp9", "vp8", "av1")) {
                    runBundledFfmpeg(listOf("-y", "-i", src.absolutePath, "-an", "-c:v", "copy") + metaArgs + listOf(dst.absolutePath))
                } else {
                    runBundledFfmpeg(
                        listOf("-y", "-threads", "0") + trimArgs + listOf("-i", src.absolutePath, "-an", "-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1") +
                            metaArgs + listOf(dst.absolutePath)
                    )
                }
            } else {
                val canCopy = !needTrim && (outExt == "mkv" || probe.vcodec in listOf("h264", "hevc", "av1"))
                if (canCopy) {
                    runBundledFfmpeg(listOf("-y", "-i", src.absolutePath, "-an", "-c:v", "copy") + metaArgs + faststart + listOf(dst.absolutePath))
                } else {
                    runBundledFfmpeg(
                        listOf("-y", "-threads", "0") + trimArgs + listOf("-i", src.absolutePath, "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p") +
                            metaArgs + faststart + listOf(dst.absolutePath)
                    )
                }
            }
            return
        }

        // ---- 4. Standard Video + Audio Mode (with Fast Stream-Copy when native codecs already match!) ----
        val needLocalTrim = trimArgs.isNotEmpty()
        val applyLoudnorm = normalizeAudio && probe.hasAudio
        val subCodec = when (outExt) {
            "mp4" -> "mov_text"
            "webm" -> "webvtt"
            else -> "srt"
        }

        fun buildVideoCmd(includeSubs: Boolean): List<String> {
            val cmd = mutableListOf("-y", "-threads", "0")
            cmd.addAll(trimArgs)
            cmd.addAll(listOf("-i", src.absolutePath))
            if (includeSubs && subtitleFile != null && subtitleFile.exists()) {
                cmd.addAll(listOf("-i", subtitleFile.absolutePath, "-map", "0:v:0", "-map", "0:a?", "-map", "1:s", "-c:s", subCodec))
            }

            when (outExt) {
                "webm" -> {
                    val webmNative = probe.vcodec in listOf("vp9", "vp8", "av1") && (!probe.hasAudio || probe.acodec in listOf("opus", "vorbis"))
                    when {
                        webmNative && !needLocalTrim && !applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "copy")) else cmd.add("-an")
                        }
                        webmNative && !needLocalTrim && applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "libopus", "-b:a", "128k"))
                        }
                        else -> {
                            if (applyLoudnorm) cmd.addAll(listOf("-af", "loudnorm=I=-14:TP=-1.5:LRA=11"))
                            cmd.addAll(listOf("-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "libopus", "-b:a", "128k")) else cmd.add("-an")
                        }
                    }
                }
                "mkv" -> {
                    when {
                        !needLocalTrim && !applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "copy")) else cmd.add("-an")
                        }
                        !needLocalTrim && applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k"))
                        }
                        else -> {
                            if (applyLoudnorm) cmd.addAll(listOf("-af", "loudnorm=I=-14:TP=-1.5:LRA=11"))
                            cmd.addAll(listOf("-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "aac", "-b:a", "192k")) else cmd.add("-an")
                        }
                    }
                }
                else -> {
                    val mp4Native = probe.vcodec in listOf("h264", "hevc", "av1") && (!probe.hasAudio || probe.acodec in listOf("aac", "mp3"))
                    when {
                        mp4Native && !needLocalTrim && !applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "copy")) else cmd.add("-an")
                        }
                        mp4Native && !needLocalTrim && applyLoudnorm -> {
                            cmd.addAll(listOf("-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k"))
                        }
                        else -> {
                            if (applyLoudnorm) cmd.addAll(listOf("-af", "loudnorm=I=-14:TP=-1.5:LRA=11"))
                            cmd.addAll(listOf("-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p"))
                            if (probe.hasAudio) cmd.addAll(listOf("-c:a", "aac", "-b:a", "192k")) else cmd.add("-an")
                        }
                    }
                    cmd.addAll(listOf("-movflags", "+faststart"))
                }
            }

            cmd.addAll(metaArgs)
            cmd.add(dst.absolutePath)
            return cmd
        }

        if (subtitleFile != null && subtitleFile.exists()) {
            try {
                runBundledFfmpeg(buildVideoCmd(includeSubs = true))
                return
            } catch (_: Exception) {
                dst.delete()
            }
        }
        runBundledFfmpeg(buildVideoCmd(includeSubs = false))
    }

    // ------------------------------------------------------------------
    // Public Downloads Export, Thumbnails, Helpers & Notifications
    // ------------------------------------------------------------------
    fun exportToPublicDownloads(file: File, ext: String): Boolean {
        return try {
            val mime = mimeTypeForExt(ext)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, file.name)
                    put(MediaStore.Downloads.MIME_TYPE, mime)
                    put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/ClipDock")
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val resolver = context.contentResolver
                val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: return false
                resolver.openOutputStream(uri)?.use { out ->
                    FileInputStream(file).use { input -> input.copyTo(out, bufferSize = 131072) }
                }
                values.clear()
                values.put(MediaStore.Downloads.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
                true
            } else {
                @Suppress("DEPRECATION")
                val pubDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "ClipDock")
                pubDir.mkdirs()
                val dest = File(pubDir, file.name)
                file.copyTo(dest, overwrite = true)
                MediaScannerConnection.scanFile(context, arrayOf(dest.absolutePath), arrayOf(mime), null)
                true
            }
        } catch (e: Exception) {
            Log.w(TAG, "Public Downloads export warning: ${e.message}")
            false
        }
    }

    private fun cacheThumbnail(jobId: String, thumbUrl: String?): String? {
        if (thumbUrl.isNullOrEmpty() || thumbUrl.equals("null", ignoreCase = true)) return null
        return try {
            val conn = (URL(thumbUrl).openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = true
                connectTimeout = 5_000
                readTimeout = 5_000
                setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
            }
            if (conn.responseCode in 200..299) {
                val target = File(thumbsDir, "$jobId.jpg")
                conn.inputStream.use { input ->
                    target.outputStream().use { out -> input.copyTo(out) }
                }
                if (target.exists() && target.length() > 100) "/api/thumbs/${target.name}" else null
            } else {
                null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun extractVideoThumbnailFrame(jobId: String, mediaFile: File): String? {
        if (!ffmpegReady || !mediaFile.exists()) return null
        val target = File(thumbsDir, "$jobId.jpg")
        for (seek in listOf("1", "0")) {
            try {
                runBundledFfmpeg(
                    listOf(
                        "-y",
                        "-ss", seek,
                        "-i", mediaFile.absolutePath,
                        "-frames:v", "1",
                        "-vf", "scale=640:-2",
                        "-q:v", "4",
                        target.absolutePath
                    )
                )
                if (target.exists() && target.length() > 200) {
                    return "/api/thumbs/${target.name}"
                }
            } catch (_: Exception) {
            }
        }
        return null
    }

    private fun markJobFailed(job: JSONObject, message: String) {
        val plat = job.optClean("platform")
        val (kind, plain) = classifyError(message, plat)
        job.put("status", "failed")
            .put("stage_label", "Failed")
            .put("error_kind", kind)
            .put("error", plain)
            .put("speed_text", "")
            .put("eta_seconds", JSONObject.NULL)
        diagnostics.record(
            category = "download",
            event = "failed",
            platform = plat,
            status = "error",
            detail = plain,
            extra = JSONObject().put("error_kind", kind).put("mode", job.optClean("mode"))
        )
        emitJob(job)
        clearNotification(job.optString("job_id"))
    }

    private fun uniqueFilename(stem: String, ext: String): String {
        var candidate = "$stem.$ext"
        var n = 2
        while (File(downloadsDir, candidate).exists()) {
            candidate = "$stem ($n).$ext"
            n++
        }
        return candidate
    }

    private fun resolveOutputExt(mode: String, container: String): String = when (mode) {
        "file" -> container.ifEmpty { "bin" }
        "gif" -> "gif"
        "audio" -> if (container in listOf("mp3", "m4a", "flac", "wav", "opus")) container else "mp3"
        else -> if (container in listOf("mp4", "mkv", "webm")) container else "mp4"
    }

    private fun processingStageLabel(mode: String, ext: String, trimmed: Boolean): String = when (mode) {
        "file" -> "Saving file"
        "gif" -> "Rendering palette-dithered GIF"
        "audio" -> "Encoding ${ext.uppercase()} audio"
        "video_only" -> "Stripping audio track"
        else -> if (trimmed) "Trimming & muxing ${ext.uppercase()}" else "Finalizing ${ext.uppercase()}"
    }

    private fun formatSectionTime(sec: Double): String {
        val total = sec.toLong().coerceAtLeast(0L)
        val h = total / 3600
        val m = (total % 3600) / 60
        val s = total % 60
        return String.format("%02d:%02d:%02d", h, m, s)
    }

    private fun formatSpeedBps(bps: Double): String {
        if (bps <= 0.0) return ""
        return when {
            bps >= 1024.0 * 1024.0 * 1024.0 -> String.format("%.2f GiB/s", bps / (1024.0 * 1024.0 * 1024.0))
            bps >= 1024.0 * 1024.0 -> String.format("%.1f MiB/s", bps / (1024.0 * 1024.0))
            bps >= 1024.0 -> String.format("%.0f KiB/s", bps / 1024.0)
            else -> "${bps.toInt()} B/s"
        }
    }

    private fun parseSpeedFromLine(line: String): String? {
        val m = SPEED_REGEX.matcher(line)
        if (m.find()) return "${m.group(1)} ${m.group(2)}/s"
        val a = ARIA2_SPEED_REGEX.matcher(line)
        if (a.find()) return "${a.group(1)} ${a.group(2)}/s"
        return null
    }

    private fun parseAria2Progress(line: String): Float? {
        if (!line.contains("%)")) return null
        val m = ARIA2_PCT_REGEX.matcher(line)
        return if (m.find()) m.group(1)?.toFloatOrNull() else null
    }

    private fun parseAria2Sizes(line: String): Pair<Long, Long>? {
        val m = ARIA2_SIZE_REGEX.matcher(line)
        if (!m.find()) return null
        val d = toBytes(m.group(1)?.toDoubleOrNull() ?: return null, m.group(2) ?: "B")
        val t = toBytes(m.group(3)?.toDoubleOrNull() ?: return null, m.group(4) ?: "B")
        return d to t
    }

    private fun toBytes(value: Double, unit: String): Long = when (unit) {
        "GiB", "GB" -> (value * 1024.0 * 1024.0 * 1024.0).toLong()
        "MiB", "MB" -> (value * 1024.0 * 1024.0).toLong()
        "KiB", "KB" -> (value * 1024.0).toLong()
        else -> value.toLong()
    }

    private fun parseAria2Eta(line: String): Long? {
        if (!line.contains("ETA:")) return null
        val m = ARIA2_ETA_REGEX.matcher(line)
        if (!m.find()) return null
        val h = m.group(1)?.toLongOrNull() ?: 0L
        val min = m.group(2)?.toLongOrNull() ?: 0L
        val s = m.group(3)?.toLongOrNull() ?: 0L
        return if (h > 0L || min > 0L || s > 0L) h * 3600L + min * 60L + s else null
    }

    private fun parseSpeedMbps(speedText: String): Double? {
        val parts = speedText.removeSuffix("/s").trim().split(" ")
        if (parts.size != 2) return null
        val v = parts[0].toDoubleOrNull() ?: return null
        return when (parts[1]) {
            "GiB", "GB" -> v * 1024.0
            "MiB", "MB" -> v
            "KiB", "KB" -> v / 1024.0
            else -> v / (1024.0 * 1024.0)
        }
    }

    private fun extFromMime(mime: String): String = when (mime.lowercase()) {
        "application/vnd.android.package-archive" -> "apk"
        "application/zip", "application/x-zip-compressed" -> "zip"
        "application/x-rar-compressed", "application/vnd.rar" -> "rar"
        "application/x-7z-compressed" -> "7z"
        "application/gzip", "application/x-gzip" -> "gz"
        "application/pdf" -> "pdf"
        "application/msword" -> "doc"
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document" -> "docx"
        "application/vnd.ms-excel" -> "xls"
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" -> "xlsx"
        "application/vnd.ms-powerpoint" -> "ppt"
        "application/vnd.openxmlformats-officedocument.presentationml.presentation" -> "pptx"
        "application/epub+zip" -> "epub"
        "application/json" -> "json"
        "text/plain" -> "txt"
        "text/csv" -> "csv"
        "video/mp4" -> "mp4"
        "video/webm" -> "webm"
        "video/x-matroska" -> "mkv"
        "audio/mpeg" -> "mp3"
        "audio/mp4" -> "m4a"
        "audio/flac" -> "flac"
        "audio/ogg" -> "ogg"
        "audio/wav" -> "wav"
        "image/jpeg" -> "jpg"
        "image/png" -> "png"
        "image/webp" -> "webp"
        "image/gif" -> "gif"
        else -> "bin"
    }

    fun mimeTypeForExt(ext: String): String = when (ext.lowercase()) {
        "mp4" -> "video/mp4"
        "mkv" -> "video/x-matroska"
        "webm" -> "video/webm"
        "mov" -> "video/quicktime"
        "mp3" -> "audio/mpeg"
        "m4a" -> "audio/mp4"
        "flac" -> "audio/flac"
        "opus" -> "audio/opus"
        "wav" -> "audio/wav"
        "ogg" -> "audio/ogg"
        "gif" -> "image/gif"
        "jpg", "jpeg" -> "image/jpeg"
        "png" -> "image/png"
        "webp" -> "image/webp"
        "svg" -> "image/svg+xml"
        "apk" -> "application/vnd.android.package-archive"
        "zip" -> "application/zip"
        "rar" -> "application/vnd.rar"
        "7z" -> "application/x-7z-compressed"
        "gz", "tgz" -> "application/gzip"
        "tar" -> "application/x-tar"
        "pdf" -> "application/pdf"
        "doc" -> "application/msword"
        "docx" -> "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        "xls" -> "application/vnd.ms-excel"
        "xlsx" -> "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        "ppt" -> "application/vnd.ms-powerpoint"
        "pptx" -> "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        "epub" -> "application/epub+zip"
        "txt" -> "text/plain; charset=utf-8"
        "csv" -> "text/csv; charset=utf-8"
        "json" -> "application/json; charset=utf-8"
        "css" -> "text/css; charset=utf-8"
        "js" -> "application/javascript; charset=utf-8"
        "html" -> "text/html; charset=utf-8"
        else -> "application/octet-stream"
    }

    private fun createNotificationChannel() {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        val channel = NotificationChannel(CHANNEL_ID, "ClipDock Transfers", NotificationManager.IMPORTANCE_LOW)
        nm.createNotificationChannel(channel)
    }

    private fun updateNotification(jobId: String, title: String, progress: Int, text: String, finished: Boolean = false) {
        try {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            val builder = NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle(title.take(48))
                .setContentText(text)
                .setOnlyAlertOnce(true)
                .setOngoing(!finished)
            if (finished) {
                builder.setSmallIcon(android.R.drawable.stat_sys_download_done).setProgress(0, 0, false)
            } else {
                builder.setProgress(100, progress.coerceIn(0, 100), progress <= 0)
            }
            nm.notify(jobId.hashCode(), builder.build())
        } catch (_: Exception) {
        }
    }

    private fun clearNotification(jobId: String) {
        try {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            nm.cancel(jobId.hashCode())
        } catch (_: Exception) {
        }
    }
}
