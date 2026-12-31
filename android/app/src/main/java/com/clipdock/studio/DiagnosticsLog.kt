package com.clipdock.studio

import android.content.Context
import android.os.Build
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Privacy-safe, ring-buffered Diagnostics & Performance Log for ClipDock.
 *
 * Automatically captures stage timings (DNS, prewarm hit, EJS solver mode/ms, time-to-first-byte,
 * total duration, throughput, Telegram crypto backend) and sanitized errors so the user can share
 * a single compact report without manually explaining every delay or failure.
 *
 * Stored exclusively in noBackupFilesDir (never cloud-backed up) and auto-redacts tokens, cookies,
 * phone numbers, API hashes, and private Telegram chat IDs.
 */
class DiagnosticsLog(private val context: Context) {

    companion object {
        private const val MAX_EVENTS = 220
        private const val MAX_FILE_BYTES = 256 * 1024L
        private val PHONE_RE = Regex("\\+[0-9]{7,16}")
        private val HEX32_RE = Regex("\\b[0-9a-fA-F]{32}\\b")
        private val TG_PRIV_RE = Regex("(t\\.me/c/)\\d+(/\\d+)?", RegexOption.IGNORE_CASE)
        private val SECRET_QUERY_RE = Regex("([?&](?:token|sig|signature|auth|key|cookie|hash|pass|password|api_hash)=)[^&\\s]+", RegexOption.IGNORE_CASE)
        private val COOKIE_RE = Regex("(cookie\\s*[:=]\\s*)[^\\r\\n;]+", RegexOption.IGNORE_CASE)
    }

    private val logFile = File(context.noBackupFilesDir, "clipdock_diagnostics.jsonl")
    private val events = CopyOnWriteArrayList<JSONObject>()
    private val fileLock = Any()

    init {
        loadFromDisk()
    }

    fun redact(input: String?): String {
        if (input.isNullOrBlank()) return ""
        var s = input
        s = TG_PRIV_RE.replace(s, "$1[private]")
        s = SECRET_QUERY_RE.replace(s, "$1[redacted]")
        s = COOKIE_RE.replace(s, "$1[redacted]")
        s = PHONE_RE.replace(s, "+[redacted]")
        s = HEX32_RE.replace(s, "[redacted-hex]")
        return s.take(260)
    }

    private fun isoNow(): String {
        val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
        sdf.timeZone = TimeZone.getTimeZone("UTC")
        return sdf.format(Date())
    }

    fun record(
        category: String,
        event: String,
        platform: String = "",
        status: String = "ok",
        durationMs: Long? = null,
        firstByteMs: Long? = null,
        dnsMs: Long? = null,
        speedBps: Double? = null,
        bytes: Long? = null,
        detail: String = "",
        extra: JSONObject? = null
    ) {
        val obj = JSONObject()
            .put("ts", isoNow())
            .put("ts_ms", System.currentTimeMillis())
            .put("cat", category)
            .put("ev", event)
            .put("status", status)
        if (platform.isNotBlank()) obj.put("platform", platform)
        if (durationMs != null && durationMs >= 0L) obj.put("ms", durationMs)
        if (firstByteMs != null && firstByteMs >= 0L) obj.put("ttfb_ms", firstByteMs)
        if (dnsMs != null && dnsMs >= 0L) obj.put("dns_ms", dnsMs)
        if (speedBps != null && speedBps > 0.0) obj.put("speed_bps", speedBps.toLong())
        if (bytes != null && bytes > 0L) obj.put("bytes", bytes)
        if (detail.isNotBlank()) obj.put("detail", redact(detail))
        if (extra != null) {
            val keys = extra.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                val v = extra.opt(k)
                if (v is String) obj.put(k, redact(v))
                else if (v != null && v != JSONObject.NULL) obj.put(k, v)
            }
        }

        events.add(obj)
        while (events.size > MAX_EVENTS) {
            events.removeAt(0)
        }
        appendToDisk(obj)
    }

    private fun loadFromDisk() {
        synchronized(fileLock) {
            if (!logFile.exists()) return
            try {
                val lines = logFile.readLines(Charsets.UTF_8).takeLast(MAX_EVENTS)
                events.clear()
                for (l in lines) {
                    if (l.isBlank()) continue
                    try {
                        events.add(JSONObject(l))
                    } catch (_: Exception) {
                    }
                }
            } catch (_: Exception) {
            }
        }
    }

    private fun appendToDisk(obj: JSONObject) {
        synchronized(fileLock) {
            try {
                logFile.parentFile?.mkdirs()
                if (logFile.exists() && logFile.length() > MAX_FILE_BYTES) {
                    val trimmed = events.takeLast(MAX_EVENTS / 2).joinToString("\n") { it.toString() } + "\n"
                    logFile.writeText(trimmed, Charsets.UTF_8)
                } else {
                    logFile.appendText(obj.toString() + "\n", Charsets.UTF_8)
                }
            } catch (_: Exception) {
            }
        }
    }

    fun clear() {
        events.clear()
        synchronized(fileLock) {
            try {
                if (logFile.exists()) logFile.delete()
            } catch (_: Exception) {
            }
        }
    }

    fun listRecentJson(limit: Int = 80): JSONArray {
        val arr = JSONArray()
        val slice = events.takeLast(limit).reversed()
        for (e in slice) arr.put(e)
        return arr
    }

    fun buildSummaryJson(health: JSONObject): JSONObject {
        val recent = events.toList()
        val failures = recent.filter { it.optString("status") == "error" }
        val byPlat = mutableMapOf<String, MutableList<Long>>()
        val speedByPlat = mutableMapOf<String, MutableList<Long>>()

        for (e in recent) {
            val plat = e.optString("platform", "").trim()
            if (plat.isEmpty()) continue
            val ttfb = e.optLong("ttfb_ms", -1L)
            val ms = e.optLong("ms", -1L)
            val startLatency = if (ttfb > 0L) ttfb else if (e.optString("ev") == "inspect" && ms > 0L) ms else -1L
            if (startLatency > 0L) {
                byPlat.getOrPut(plat) { mutableListOf() }.add(startLatency)
            }
            val spd = e.optLong("speed_bps", -1L)
            if (spd > 0L) {
                speedByPlat.getOrPut(plat) { mutableListOf() }.add(spd)
            }
        }

        val platStats = JSONObject()
        for ((plat, list) in byPlat) {
            val avgMs = list.average().toLong()
            val maxMs = list.maxOrNull() ?: 0L
            val avgSpd = speedByPlat[plat]?.average()?.toLong() ?: 0L
            platStats.put(
                plat,
                JSONObject()
                    .put("samples", list.size)
                    .put("avg_start_ms", avgMs)
                    .put("max_start_ms", maxMs)
                    .put("avg_speed_bps", avgSpd)
            )
        }

        val issues = JSONArray()
        val tgCrypto = health.optString("telegram_crypto", "unknown")
        if (tgCrypto == "pyaes") {
            issues.put("Telegram is using slow pure-Python pyaes instead of native libcrypto-C.")
        }
        val ytAvg = platStats.optJSONObject("youtube")?.optLong("avg_start_ms", 0L) ?: 0L
        if (ytAvg > 7000L) {
            issues.put("YouTube average start time is ${(ytAvg / 1000.0).let { String.format(Locale.US, "%.1fs", it) }} (check EJS daemon / network latency).")
        }
        if (failures.isNotEmpty()) {
            val last = failures.last()
            issues.put("Latest error (${last.optString("platform", last.optString("cat"))}): ${last.optString("detail").take(140)}")
        }

        return JSONObject()
            .put("app_version", health.optString("app_version", ""))
            .put("version_code", health.optInt("version_code", 0))
            .put("android_sdk", Build.VERSION.SDK_INT)
            .put("abi", Build.SUPPORTED_ABIS.firstOrNull() ?: "unknown")
            .put("yt_dlp_version", health.optString("yt_dlp_version", ""))
            .put("warm_worker_ready", health.optBoolean("warm_worker_ready", false))
            .put("ejs_daemon", health.optBoolean("ejs_daemon", false))
            .put("telegram_crypto", tgCrypto)
            .put("telethon_available", health.optBoolean("telethon_available", false))
            .put("dns_server_count", health.optJSONArray("dns_servers")?.length() ?: 0)
            .put("total_events", recent.size)
            .put("failure_count", failures.size)
            .put("platform_stats", platStats)
            .put("detected_issues", issues)
            .put("events", listRecentJson(60))
    }

    fun buildTextReport(health: JSONObject): String {
        val summary = buildSummaryJson(health)
        val sb = StringBuilder()
        sb.appendLine("=== CLIPDOCK DIAGNOSTICS REPORT ===")
        sb.appendLine("Generated: ${isoNow()}")
        sb.appendLine(
            "App: v${summary.optString("app_version")} (code ${summary.optInt("version_code")}) | " +
                "Android SDK ${summary.optInt("android_sdk")} (${summary.optString("abi")})"
        )
        sb.appendLine(
            "Engine: yt-dlp ${summary.optString("yt_dlp_version")} | " +
                "WarmWorker=${summary.optBoolean("warm_worker_ready")} | " +
                "EJSDaemon=${summary.optBoolean("ejs_daemon")} | " +
                "TG=${summary.optBoolean("telethon_available")} (${summary.optString("telegram_crypto")}) | " +
                "DNS=${summary.optInt("dns_server_count")} servers"
        )

        val issues = summary.optJSONArray("detected_issues")
        if (issues != null && issues.length() > 0) {
            sb.appendLine("\n--- AUTO-DETECTED ISSUES ---")
            for (i in 0 until issues.length()) {
                sb.appendLine("! ${issues.optString(i)}")
            }
        }

        val platStats = summary.optJSONObject("platform_stats")
        if (platStats != null && platStats.length() > 0) {
            sb.appendLine("\n--- PLATFORM PERFORMANCE ---")
            val keys = platStats.keys()
            while (keys.hasNext()) {
                val p = keys.next()
                val st = platStats.optJSONObject(p) ?: continue
                val avgS = String.format(Locale.US, "%.2fs", st.optLong("avg_start_ms") / 1000.0)
                val maxS = String.format(Locale.US, "%.2fs", st.optLong("max_start_ms") / 1000.0)
                val spd = st.optLong("avg_speed_bps", 0L)
                val spdTxt = if (spd > 0L) " | avg_speed=${formatSpeed(spd)}" else ""
                sb.appendLine("- $p: samples=${st.optInt("samples")} | avg_start=$avgS (max=$maxS)$spdTxt")
            }
        }

        sb.appendLine("\n--- RECENT EVENTS (newest first, secrets redacted) ---")
        val evs = listRecentJson(45)
        if (evs.length() == 0) {
            sb.appendLine("(No events recorded yet)")
        } else {
            for (i in 0 until evs.length()) {
                val e = evs.optJSONObject(i) ?: continue
                val ts = e.optString("ts").substringAfter("T").removeSuffix("Z")
                val st = e.optString("status").uppercase()
                val plat = e.optString("platform", e.optString("cat"))
                val ev = e.optString("ev")
                val parts = mutableListOf<String>()
                if (e.has("dns_ms")) parts.add("dns=${e.optLong("dns_ms")}ms")
                if (e.has("prewarm_hit")) parts.add("prewarm=${e.optBoolean("prewarm_hit")}")
                if (e.has("ejs_mode") && e.optString("ejs_mode") != "none") {
                    parts.add("ejs=${e.optString("ejs_mode")}(${e.optLong("ejs_ms")}ms)")
                }
                if (e.has("ttfb_ms")) parts.add("ttfb=${e.optLong("ttfb_ms")}ms")
                if (e.has("ms")) parts.add("total=${e.optLong("ms")}ms")
                if (e.has("speed_bps")) parts.add("spd=${formatSpeed(e.optLong("speed_bps"))}")
                if (e.has("bytes")) parts.add("sz=${formatSize(e.optLong("bytes"))}")
                if (e.has("transfer_mode")) parts.add("mode=${e.optString("transfer_mode")}")
                if (e.has("error_kind")) parts.add("kind=${e.optString("error_kind")}")
                val meta = if (parts.isNotEmpty()) " [" + parts.joinToString(" ") + "]" else ""
                val det = e.optString("detail").takeIf { it.isNotBlank() }?.let { " :: $it" } ?: ""
                sb.appendLine("[$ts] $st $plat/$ev$meta$det")
            }
        }
        sb.appendLine("=== END REPORT ===")
        return sb.toString()
    }

    private fun formatSpeed(bps: Long): String = when {
        bps >= 1024L * 1024L -> String.format(Locale.US, "%.1f MiB/s", bps / (1024.0 * 1024.0))
        bps >= 1024L -> "${bps / 1024L} KiB/s"
        else -> "$bps B/s"
    }

    private fun formatSize(bytes: Long): String = when {
        bytes >= 1024L * 1024L * 1024L -> String.format(Locale.US, "%.2f GB", bytes / (1024.0 * 1024.0 * 1024.0))
        bytes >= 1024L * 1024L -> String.format(Locale.US, "%.1f MB", bytes / (1024.0 * 1024.0))
        bytes >= 1024L -> "${bytes / 1024L} KB"
        else -> "$bytes B"
    }
}
