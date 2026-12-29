package com.clipdock.studio

import android.content.Context
import android.util.Log
import org.json.JSONObject
import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.File
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.util.UUID
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Persistent warm Python 3.12 JSON-RPC worker running on the bundled libpython.so.
 * Imports yt-dlp and Telethon once at app startup (zero cold-boot delay per download),
 * idles at 0% CPU when unused, and shuts down cleanly with the Activity lifecycle.
 */
class WarmPythonWorker(private val context: Context) {

    companion object {
        private const val TAG = "WarmPythonWorker"
        private const val WORKER_ASSET_STAMP = "3.2.0"
    }

    private data class PendingCall(
        val future: CompletableFuture<JSONObject>,
        val onEvent: ((JSONObject) -> Unit)?
    )

    private val scriptDir = File(context.noBackupFilesDir, "clipdock_py").apply { mkdirs() }
    private val ytdlpCacheDir = File(context.cacheDir, "ytdlp_cache").apply { mkdirs() }
    val telegramDir = File(context.filesDir, "telegram").apply { mkdirs() }

    private val startLock = Any()
    private val writeLock = Any()
    private val pending = ConcurrentHashMap<String, PendingCall>()

    @Volatile
    private var process: Process? = null

    @Volatile
    private var writer: BufferedWriter? = null

    @Volatile
    var isReady: Boolean = false
        private set

    @Volatile
    var ytDlpVersion: String = ""
        private set

    @Volatile
    var telethonAvailable: Boolean = false
        private set

    @Volatile
    var lastBootError: String? = null
        private set

    @Volatile
    private var lastFailedBootMs: Long = 0L

    @Volatile
    private var shuttingDown = false

    /** Restart the warm Python process (e.g. after Android network switch / DNS Errno 7) when idle. */
    fun restartIfIdle(): Boolean {
        if (shuttingDown || pending.isNotEmpty()) return false
        synchronized(startLock) {
            if (pending.isNotEmpty()) return false
            stopProcessLocked()
            lastFailedBootMs = 0L
        }
        return ensureStarted(waitTimeoutMs = 10_000L)
    }

    fun ensureStarted(waitTimeoutMs: Long = 12_000L): Boolean {
        if (shuttingDown) return false
        if (isReady && process?.isAlive == true) return true
        // Avoid repeated slow boot retries back-to-back if boot just failed
        val now = System.currentTimeMillis()
        if (lastFailedBootMs > 0L && now - lastFailedBootMs < 5_000L) return false

        val readySignal = CompletableFuture<Boolean>()
        synchronized(startLock) {
            if (isReady && process?.isAlive == true) return true
            stopProcessLocked()
            extractWorkerAssets()

            val pythonBin = findPythonBin()
            if (pythonBin == null) {
                lastBootError = "Bundled libpython.so binary not found"
                lastFailedBootMs = System.currentTimeMillis()
                Log.e(TAG, lastBootError!!)
                return false
            }

            val basePkgDir = File(context.noBackupFilesDir, "youtubedl-android/packages")
            val pythonHome = File(basePkgDir, "python/usr").absolutePath
            val sslCert = File(basePkgDir, "python/usr/etc/tls/cert.pem").absolutePath
            val ytdlpZip = File(context.noBackupFilesDir, "youtubedl-android/yt-dlp/yt-dlp").absolutePath
            val qjsBin = findBundledLib("libqjs.so", "youtubedl-android/packages/quickjs/usr/bin/qjs")?.absolutePath ?: ""
            val aria2Bin = findBundledLib("libaria2c.so", "youtubedl-android/packages/aria2c/usr/bin/aria2c")?.absolutePath ?: ""
            val ffmpegBin = findBundledLib("libffmpeg.so", "youtubedl-android/packages/ffmpeg/usr/bin/ffmpeg")?.absolutePath ?: ""
            val nativeDir = context.applicationInfo.nativeLibraryDir
            val ldPath = listOf(
                File(basePkgDir, "python/usr/lib").absolutePath,
                File(basePkgDir, "ffmpeg/usr/lib").absolutePath,
                File(basePkgDir, "aria2c/usr/lib").absolutePath,
                nativeDir
            ).joinToString(":")

            val workerScript = File(scriptDir, "clipdock_worker.py")
            val telethonZip = File(scriptDir, "telethon_bundle.zip")

            try {
                // CRITICAL: Do NOT pass "-I" to libpython.so! "-I" implies "-E", which ignores PYTHONHOME on Android!
                val pb = ProcessBuilder(pythonBin.absolutePath, "-u", workerScript.absolutePath).apply {
                    val env = environment()
                    env["PYTHONHOME"] = pythonHome
                    env["HOME"] = pythonHome
                    env["LD_LIBRARY_PATH"] = ldPath
                    env["SSL_CERT_FILE"] = sslCert
                    env["TMPDIR"] = context.cacheDir.absolutePath
                    val sysPath = System.getenv("PATH") ?: "/system/bin"
                    env["PATH"] = "$sysPath:$nativeDir"
                    env["PYTHONDONTWRITEBYTECODE"] = "1"
                    env["CLIPDOCK_YTDLP_PATH"] = ytdlpZip
                    env["CLIPDOCK_TELETHON_ZIP"] = telethonZip.absolutePath
                    env["CLIPDOCK_CACHE_DIR"] = ytdlpCacheDir.absolutePath
                    env["CLIPDOCK_TG_DIR"] = telegramDir.absolutePath
                    env["CLIPDOCK_QJS_PATH"] = qjsBin
                    env["CLIPDOCK_ARIA2C_PATH"] = aria2Bin
                    env["CLIPDOCK_FFMPEG_PATH"] = ffmpegBin
                    redirectErrorStream(false)
                }

                val proc = pb.start()
                process = proc
                writer = BufferedWriter(OutputStreamWriter(proc.outputStream, Charsets.UTF_8))

                // Drain stderr silently to prevent pipe deadlock and capture boot error if any
                thread(name = "clipdock-py-err", isDaemon = true) {
                    try {
                        BufferedReader(InputStreamReader(proc.errorStream, Charsets.UTF_8)).use { br ->
                            while (true) {
                                val errLine = br.readLine() ?: break
                                if (errLine.isNotBlank()) {
                                    if (!isReady && lastBootError == null) {
                                        lastBootError = errLine.take(200)
                                    }
                                    Log.d(TAG, "[py-err] ${errLine.take(180)}")
                                }
                            }
                        }
                    } catch (_: Exception) {
                    }
                }

                // Read newline-delimited JSON events from stdout
                thread(name = "clipdock-py-out", isDaemon = true) {
                    try {
                        BufferedReader(InputStreamReader(proc.inputStream, Charsets.UTF_8)).use { br ->
                            while (true) {
                                val line = br.readLine() ?: break
                                if (!line.startsWith("{")) continue
                                val msg = try {
                                    JSONObject(line)
                                } catch (_: Exception) {
                                    continue
                                }
                                val type = msg.optString("type")
                                if (type == "ready") {
                                    ytDlpVersion = msg.optString("yt_dlp_version", ytDlpVersion)
                                    telethonAvailable = msg.optBoolean("telethon_available", false)
                                    lastBootError = null
                                    lastFailedBootMs = 0L
                                    isReady = true
                                    readySignal.complete(true)
                                    Log.i(TAG, "Warm Python worker ready: yt-dlp=$ytDlpVersion telethon=$telethonAvailable")
                                    continue
                                }
                                val reqId = msg.optString("req_id")
                                if (reqId.isEmpty()) continue
                                val call = pending[reqId] ?: continue
                                when (type) {
                                    "progress", "meta" -> {
                                        try {
                                            call.onEvent?.invoke(msg)
                                        } catch (_: Exception) {
                                        }
                                    }
                                    "done", "error", "cancelled" -> {
                                        pending.remove(reqId)
                                        call.future.complete(msg)
                                    }
                                }
                            }
                        }
                    } catch (_: Exception) {
                    } finally {
                        if (!isReady) lastFailedBootMs = System.currentTimeMillis()
                        isReady = false
                        readySignal.complete(false)
                        failAllPending("Media worker restarted unexpectedly.")
                    }
                }
            } catch (e: Exception) {
                lastBootError = e.message ?: "Failed to start Python process"
                lastFailedBootMs = System.currentTimeMillis()
                Log.e(TAG, "Failed to start warm Python worker", e)
                readySignal.complete(false)
                return false
            }
        }

        val ok = try {
            readySignal.get(waitTimeoutMs, TimeUnit.MILLISECONDS)
        } catch (_: Exception) {
            lastFailedBootMs = System.currentTimeMillis()
            false
        }
        return ok
    }

    fun call(
        cmd: String,
        payload: JSONObject = JSONObject(),
        onEvent: ((JSONObject) -> Unit)? = null,
        timeoutSec: Long = 300L
    ): JSONObject {
        if (!ensureStarted()) {
            throw IllegalStateException("Warm media worker is not ready yet.")
        }
        val reqId = UUID.randomUUID().toString().replace("-", "").take(12)
        payload.put("req_id", reqId)
        payload.put("cmd", cmd)

        val future = CompletableFuture<JSONObject>()
        pending[reqId] = PendingCall(future, onEvent)

        try {
            sendRaw(payload.toString())
        } catch (e: Exception) {
            pending.remove(reqId)
            throw e
        }

        val resp = try {
            future.get(timeoutSec, TimeUnit.SECONDS)
        } catch (e: Exception) {
            pending.remove(reqId)
            throw IllegalStateException("Request timed out waiting for media engine.")
        }

        return when (resp.optString("type")) {
            "done" -> resp.optJSONObject("result") ?: JSONObject()
            "cancelled" -> throw InterruptedException("Cancelled")
            else -> throw IllegalArgumentException(resp.optString("error", "Media engine request failed."))
        }
    }

    fun sendCancel(jobId: String) {
        try {
            sendRaw(JSONObject().put("cmd", "cancel").put("job_id", jobId).toString())
        } catch (_: Exception) {
        }
    }

    fun restart() {
        synchronized(startLock) {
            stopProcessLocked()
        }
        ensureStarted()
    }

    fun shutdown() {
        shuttingDown = true
        try {
            sendRaw(JSONObject().put("cmd", "shutdown").toString())
        } catch (_: Exception) {
        }
        synchronized(startLock) {
            stopProcessLocked()
        }
    }

    private fun sendRaw(jsonLine: String) {
        synchronized(writeLock) {
            val w = writer ?: throw IllegalStateException("Worker stdin closed")
            w.write(jsonLine)
            w.newLine()
            w.flush()
        }
    }

    private fun stopProcessLocked() {
        isReady = false
        try {
            writer?.close()
        } catch (_: Exception) {
        }
        writer = null
        try {
            process?.destroy()
        } catch (_: Exception) {
        }
        process = null
        failAllPending("Media worker stopped.")
    }

    private fun failAllPending(reason: String) {
        val keys = pending.keys.toList()
        for (k in keys) {
            pending.remove(k)?.future?.complete(
                JSONObject().put("type", "error").put("error", reason)
            )
        }
    }

    private fun extractWorkerAssets() {
        val prefs = context.getSharedPreferences("clipdock_engine", Context.MODE_PRIVATE)
        val stamped = prefs.getString("py_worker_stamp", "")
        val files = listOf("clipdock_worker.py", "telegram_client.py", "telethon_bundle.zip")
        val missing = files.any { !File(scriptDir, it).exists() }
        if (stamped == WORKER_ASSET_STAMP && !missing) return

        scriptDir.mkdirs()
        for (name in files) {
            val target = File(scriptDir, name)
            val tmp = File(scriptDir, "$name.tmp")
            context.assets.open("py/$name").use { input ->
                tmp.outputStream().use { out -> input.copyTo(out) }
            }
            if (target.exists()) target.delete()
            tmp.renameTo(target)
        }
        prefs.edit().putString("py_worker_stamp", WORKER_ASSET_STAMP).apply()
    }

    private fun findPythonBin(): File? {
        return findBundledLib("libpython.so", "youtubedl-android/packages/python/usr/bin/python")
    }

    private fun findBundledLib(libName: String, fallbackSubpath: String): File? {
        val candidates = listOf(
            File(context.applicationInfo.nativeLibraryDir, libName),
            File(context.noBackupFilesDir, fallbackSubpath),
            File(context.filesDir, fallbackSubpath)
        )
        return candidates.firstOrNull { it.exists() && it.canExecute() }
    }
}
