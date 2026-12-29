package com.clipdock.studio

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * Built-in GitHub Releases in-app self-update checker, SHA-256 & signature verifier,
 * and native Android APK installer via FileProvider + REQUEST_INSTALL_PACKAGES.
 */
class AppUpdater(private val context: Context) {

    companion object {
        private const val PREFS_NAME = "clipdock_updater"
        private const val KEY_REPO = "github_repo"
        const val DEFAULT_REPO = "Faisalshah199/ClipDock"
        private val REPO_REGEX = Regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
        private val SHA256_REGEX = Regex("\\b([0-9a-fA-F]{64})\\b")
    }

    private val updatesDir = File(context.cacheDir, "updates").apply { mkdirs() }

    fun currentVersionName(): String {
        return try {
            val info = context.packageManager.getPackageInfo(context.packageName, 0)
            info.versionName ?: "3.2.1"
        } catch (_: Exception) {
            "3.2.1"
        }
    }

    fun currentVersionCode(): Long {
        return try {
            val info = context.packageManager.getPackageInfo(context.packageName, 0)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
        } catch (_: Exception) {
            7L
        }
    }

    fun getConfiguredRepo(): String {
        // Locked to the official repo: a saved/backup-restored value must never
        // repoint the self-updater at another publisher.
        return DEFAULT_REPO
    }

    fun setConfiguredRepo(repoInput: String): String {
        val cleaned = repoInput.trim()
            .removePrefix("https://github.com/")
            .removePrefix("http://github.com/")
            .removePrefix("github.com/")
            .trim('/')
            .removeSuffix(".git")
        if (cleaned.isNotEmpty() && !REPO_REGEX.matches(cleaned)) {
            throw IllegalArgumentException("Enter a valid GitHub repository in owner/repo format.")
        }
        // Repo is locked; ignore attempts to repoint the updater.
        return DEFAULT_REPO
    }

    fun getConfigJson(): JSONObject {
        return JSONObject()
            .put("current_version", currentVersionName())
            .put("version_code", currentVersionCode())
            .put("github_repo", getConfiguredRepo())
            .put("can_install_apks", canInstallPackages())
    }

    fun canInstallPackages(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    }

    fun checkForUpdate(overrideRepo: String? = null): JSONObject {
        val repo = (overrideRepo?.takeIf { it.isNotBlank() }?.let { setConfiguredRepo(it) }) ?: getConfiguredRepo()
        val current = currentVersionName()
        if (repo.isEmpty()) {
            return JSONObject()
                .put("status", "unconfigured")
                .put("current_version", current)
                .put("update_available", false)
                .put("message", "Set your GitHub Releases repository (owner/repo) to enable one-tap in-app updates.")
        }

        val apiUrl = "https://api.github.com/repos/$repo/releases/latest"
        val conn = (URL(apiUrl).openConnection() as HttpURLConnection).apply {
            connectTimeout = 12_000
            readTimeout = 12_000
            setRequestProperty("Accept", "application/vnd.github+json")
            setRequestProperty("User-Agent", "ClipDock/$current")
        }

        val code = conn.responseCode
        if (code == 404) {
            return JSONObject()
                .put("status", "no_releases")
                .put("current_version", current)
                .put("github_repo", repo)
                .put("update_available", false)
                .put("message", "No GitHub Releases published yet for $repo.")
        }
        if (code !in 200..299) {
            throw IllegalStateException("GitHub Releases check returned HTTP $code.")
        }

        val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        val rel = JSONObject(body)
        val tagName = rel.optString("tag_name").trim()
        val latestVer = tagName.removePrefix("v").removePrefix("V")
        val fullNotes = rel.optString("body", "")
        val notes = fullNotes.take(600)

        var apkUrl = ""
        var apkName = ""
        var apkSize = 0L
        var shaAssetUrl = ""

        val assets = rel.optJSONArray("assets")
        if (assets != null) {
            for (i in 0 until assets.length()) {
                val a = assets.optJSONObject(i) ?: continue
                val name = a.optString("name")
                val dl = a.optString("browser_download_url")
                if (name.endsWith(".apk", ignoreCase = true) && !name.contains("debug", ignoreCase = true)) {
                    val better = apkUrl.isEmpty() ||
                        (latestVer.isNotEmpty() && name.contains(latestVer) && !apkName.contains(latestVer))
                    if (better) {
                        apkUrl = dl
                        apkName = name
                        apkSize = a.optLong("size", 0L)
                    }
                } else if (name.endsWith(".sha256", ignoreCase = true) || name.equals("SHA256SUMS", ignoreCase = true)) {
                    shaAssetUrl = dl
                }
            }
        }

        var expectedSha = SHA256_REGEX.find(fullNotes)?.groupValues?.get(1)?.lowercase() ?: ""
        if (expectedSha.isEmpty() && shaAssetUrl.isNotEmpty()) {
            expectedSha = fetchSha256FromAsset(shaAssetUrl, apkName)
        }

        val isNewer = compareSemver(latestVer, current) > 0 && apkUrl.isNotEmpty()
        return JSONObject()
            .put("status", if (isNewer) "update_available" else "up_to_date")
            .put("current_version", current)
            .put("latest_version", latestVer.ifEmpty { current })
            .put("github_repo", repo)
            .put("update_available", isNewer)
            .put("apk_url", apkUrl)
            .put("apk_name", apkName)
            .put("apk_size", apkSize)
            .put("expected_sha256", expectedSha)
            .put("release_notes", notes)
            .put("published_at", rel.optString("published_at"))
            .put("release_url", rel.optString("html_url", "https://github.com/$repo/releases/latest"))
            .put("can_install_apks", canInstallPackages())
    }

    @Volatile private var dlActive: Boolean = false
    @Volatile private var dlBytes: Long = 0L
    @Volatile private var dlTotal: Long = 0L
    @Volatile private var dlStage: String = "Idle"
    @Volatile private var dlCancel: Boolean = false

    fun cancelDownload(): JSONObject {
        dlCancel = true
        return JSONObject().put("status", "cancelling").put("active", dlActive)
    }

    fun getDownloadProgressJson(): JSONObject {
        val pct = if (dlTotal > 0L) ((dlBytes.toDouble() / dlTotal) * 100.0).coerceIn(0.0, 100.0) else 0.0
        return JSONObject()
            .put("active", dlActive)
            .put("downloaded_bytes", dlBytes)
            .put("total_bytes", dlTotal)
            .put("percent", kotlin.math.round(pct * 10.0) / 10.0)
            .put("stage", dlStage)
    }

    private fun computeFileSha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        FileInputStream(file).use { input ->
            val buf = ByteArray(65536)
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break
                digest.update(buf, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    fun downloadVerifyAndInstall(apkUrl: String, expectedSha256: String?): JSONObject {
        if (!apkUrl.startsWith("https://")) {
            throw IllegalArgumentException("Update APK URL must use HTTPS.")
        }
        val cleanUrl = URL(apkUrl)
        val host = cleanUrl.host.lowercase()
        val allowedHost = host == "github.com" || host.endsWith(".githubusercontent.com") || host.endsWith(".github.com")
        if (!allowedHost) {
            throw IllegalArgumentException("Updates can only be downloaded from official GitHub Releases.")
        }

        // Check Android "Install unknown apps" permission BEFORE downloading 104 MB!
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            val settingsIntent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(settingsIntent)
            return JSONObject()
                .put("status", "permission_required")
                .put("message", "Allow 'Install unknown apps' for ClipDock, then tap Download & Install Update again.")
        }

        updatesDir.mkdirs()
        val target = File(updatesDir, "ClipDock-update.apk")
        val exp = expectedSha256?.trim()?.lowercase() ?: ""
        if (!SHA256_REGEX.matches(exp)) {
            throw SecurityException(
                "Update checksum missing from GitHub release. In-app install refused; " +
                    "open the GitHub release in browser instead."
            )
        }
        dlCancel = false

        // Reuse already-downloaded & SHA-verified cached APK if it matches!
        if (exp.isNotEmpty() && target.exists() && target.length() > 1_000_000L) {
            dlActive = true
            dlStage = "Verifying cached update…"
            try {
                val cachedSha = computeFileSha256(target)
                if (cachedSha == exp) {
                    verifyApkPackageAndSignature(target)
                    val launched = launchInstaller(target)
                    return JSONObject()
                        .put("status", if (launched) "installing" else "permission_required")
                        .put("sha256", cachedSha)
                        .put("size", target.length())
                        .put("reused_cache", true)
                        .put("message", if (launched) "Verified cached APK — opening Android installer…" else "Allow 'Install unknown apps' for ClipDock, then tap Update again.")
                }
            } catch (_: Exception) {
            } finally {
                dlActive = false
            }
        }

        updatesDir.listFiles()?.forEach { it.delete() }
        dlActive = true
        dlBytes = 0L
        dlTotal = 0L
        dlStage = "Connecting to GitHub…"

        try {
            val conn = (cleanUrl.openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = true
                connectTimeout = 15_000
                readTimeout = 60_000
                setRequestProperty("User-Agent", "ClipDock/${currentVersionName()}")
            }
            if (conn.responseCode !in 200..299) {
                throw IllegalStateException("Failed to download update APK (HTTP ${conn.responseCode}).")
            }

            dlTotal = conn.contentLengthLong.coerceAtLeast(0L)
            dlStage = "Downloading update…"
            val digest = MessageDigest.getInstance("SHA-256")
            conn.inputStream.use { input ->
                target.outputStream().use { out ->
                    val buf = ByteArray(65536)
                    val deadline = System.currentTimeMillis() + 20 * 60 * 1000L
                    while (true) {
                        if (dlCancel) throw InterruptedException("Update download cancelled.")
                        if (System.currentTimeMillis() > deadline) {
                            throw IllegalStateException("Update download timed out after 20 minutes. Tap Update to retry (cached partial is discarded).")
                        }
                        val n = input.read(buf)
                        if (n <= 0) break
                        digest.update(buf, 0, n)
                        out.write(buf, 0, n)
                        dlBytes += n
                    }
                }
            }

            dlStage = "Verifying SHA-256 & signature…"
            val actualSha = digest.digest().joinToString("") { "%02x".format(it) }
            if (actualSha != exp) {
                target.delete()
                throw SecurityException("APK SHA-256 integrity check failed. Update aborted.")
            }

            verifyApkPackageAndSignature(target)
            val launched = launchInstaller(target)
            return JSONObject()
                .put("status", if (launched) "installing" else "permission_required")
                .put("sha256", actualSha)
                .put("size", target.length())
                .put("message", if (launched) "Opening Android installer…" else "Allow 'Install unknown apps' for ClipDock, then tap Update again.")
        } finally {
            dlActive = false
            dlStage = "Idle"
        }
    }

    private fun verifyApkPackageAndSignature(apkFile: File) {
        val pm = context.packageManager
        val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            PackageManager.GET_SIGNING_CERTIFICATES
        } else {
            @Suppress("DEPRECATION")
            PackageManager.GET_SIGNATURES
        }
        val archiveInfo = pm.getPackageArchiveInfo(apkFile.absolutePath, flags)
            ?: run {
                apkFile.delete()
                throw SecurityException("Downloaded file is not a valid Android APK.")
            }
        if (archiveInfo.packageName != context.packageName) {
            apkFile.delete()
            throw SecurityException("Update APK package name mismatch (${archiveInfo.packageName}).")
        }
        val archiveCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            archiveInfo.longVersionCode
        } else {
            @Suppress("DEPRECATION") archiveInfo.versionCode.toLong()
        }
        if (archiveCode <= currentVersionCode()) {
            apkFile.delete()
            throw SecurityException("Update APK is not newer than installed ClipDock (versionCode $archiveCode).")
        }

        // Verify signing certificate matches the installed ClipDock release signature
        val installedInfo = pm.getPackageInfo(context.packageName, flags)
        val installedDigests = extractCertDigests(installedInfo)
        val archiveDigests = extractCertDigests(archiveInfo)
        if (installedDigests.isEmpty() || archiveDigests.isEmpty() || installedDigests.intersect(archiveDigests).isEmpty()) {
            apkFile.delete()
            throw SecurityException("Update APK signature does not match ClipDock's release key.")
        }
    }

    private fun extractCertDigests(info: android.content.pm.PackageInfo): Set<String> {
        val sigs = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.signingInfo?.apkContentsSigners
        } else {
            @Suppress("DEPRECATION")
            info.signatures
        } ?: return emptySet()
        return sigs.map { sig ->
            MessageDigest.getInstance("SHA-256").digest(sig.toByteArray()).joinToString("") { "%02x".format(it) }
        }.toSet()
    }

    private fun launchInstaller(apkFile: File): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            val settingsIntent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(settingsIntent)
            return false
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apkFile)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
        return true
    }

    private fun fetchSha256FromAsset(urlStr: String, apkName: String): String {
        return try {
            val text = URL(urlStr).openConnection().apply {
                connectTimeout = 8000
                readTimeout = 8000
            }.getInputStream().bufferedReader().use { it.readText() }
            for (line in text.lines()) {
                if (apkName.isEmpty() || line.contains(apkName, ignoreCase = true)) {
                    val m = SHA256_REGEX.find(line)
                    if (m != null) return m.groupValues[1].lowercase()
                }
            }
            SHA256_REGEX.find(text)?.groupValues?.get(1)?.lowercase() ?: ""
        } catch (_: Exception) {
            ""
        }
    }

    private fun compareSemver(a: String, b: String): Int {
        val pa = a.split(".").map { it.takeWhile { ch -> ch.isDigit() }.toIntOrNull() ?: 0 }
        val pb = b.split(".").map { it.takeWhile { ch -> ch.isDigit() }.toIntOrNull() ?: 0 }
        val len = maxOf(pa.size, pb.size)
        for (i in 0 until len) {
            val diff = (pa.getOrElse(i) { 0 }) - (pb.getOrElse(i) { 0 })
            if (diff != 0) return diff
        }
        return 0
    }
}
