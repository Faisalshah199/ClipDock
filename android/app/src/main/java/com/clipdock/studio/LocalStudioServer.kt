package com.clipdock.studio

import android.content.Context
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.OutputStream
import java.io.RandomAccessFile
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URL
import java.net.URLDecoder
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * Lightweight on-device loopback HTTP/1.1 + Range-streaming + SSE server.
 * Runs exclusively on 127.0.0.1 inside the Android app process (zero external server required).
 */
class LocalStudioServer(
    private val context: Context,
    private val engine: ClipDockEngine,
    private val onShareFile: (File, String) -> Unit,
    private val onOpenFile: (File, String) -> Unit
) {
    companion object {
        private const val TAG = "LocalStudioServer"
    }

    // Per-launch loopback auth token: other apps on the phone cannot call the API,
    // Telegram login, updater or library endpoints without it.
    val authToken: String = java.security.SecureRandom().let { rng ->
        ByteArray(24).also { rng.nextBytes(it) }.joinToString("") { "%02x".format(it) }
    }

    private fun tokenOk(query: Map<String, String>, headers: Map<String, String>): Boolean {
        val supplied = headers["x-clipdock-token"] ?: query["token"] ?: return false
        return java.security.MessageDigest.isEqual(
            supplied.toByteArray(Charsets.UTF_8), authToken.toByteArray(Charsets.UTF_8)
        )
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var serverSocket: ServerSocket? = null

    val port: Int
        get() = serverSocket?.localPort ?: 0

    fun start(): Int {
        val ss = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))
        serverSocket = ss
        scope.launch {
            while (!ss.isClosed) {
                try {
                    val client = ss.accept()
                    scope.launch { handleClient(client) }
                } catch (_: Exception) {
                    if (ss.isClosed) break
                }
            }
        }
        Log.i(TAG, "Loopback studio server listening on 127.0.0.1:${ss.localPort}")
        return ss.localPort
    }

    fun stop() {
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        scope.cancel()
    }

    private fun handleClient(socket: Socket) {
        socket.use { sock ->
            try {
                sock.soTimeout = 60_000
                val input = BufferedInputStream(sock.getInputStream())
                val output = sock.getOutputStream()

                val requestLine = readLine(input) ?: return
                val parts = requestLine.split(" ")
                if (parts.size < 2) return
                val method = parts[0].uppercase()
                val rawTarget = parts[1]
                val qIndex = rawTarget.indexOf('?')
                val path = if (qIndex >= 0) rawTarget.substring(0, qIndex) else rawTarget
                val query = if (qIndex >= 0) parseQuery(rawTarget.substring(qIndex + 1)) else emptyMap()

                val headers = mutableMapOf<String, String>()
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    val sep = line.indexOf(':')
                    if (sep > 0) {
                        headers[line.substring(0, sep).trim().lowercase()] = line.substring(sep + 1).trim()
                    }
                }

                val contentLength = headers["content-length"]?.toIntOrNull() ?: 0
                val bodyBytes = if (contentLength in 1..(4 * 1024 * 1024)) {
                    readExact(input, contentLength)
                } else {
                    ByteArray(0)
                }

                route(method, path, query, headers, bodyBytes, sock, output)
            } catch (_: Exception) {
            }
        }
    }

    private fun route(
        method: String,
        path: String,
        query: Map<String, String>,
        headers: Map<String, String>,
        body: ByteArray,
        socket: Socket,
        out: OutputStream
    ) {
        // Static UI assets bundled inside APK (token-gated; MainActivity passes it)
        if (method == "GET" && (path == "/" || path == "/index.html")) {
            if (!tokenOk(query, headers)) {
                writeJson(out, 401, JSONObject().put("detail", "Unauthorized").toString())
                return
            }
            serveIndexWithToken(out)
            return
        }
        if (method == "GET" && path == "/favicon.ico") {
            val svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 28 28'><rect x='2' y='4' width='24' height='20' rx='5' fill='#1A1917'/><circle cx='9.5' cy='14' r='3.4' fill='none' stroke='#F5F3EE' stroke-width='1.8'/><circle cx='18.5' cy='14' r='3.4' fill='none' stroke='#F5F3EE' stroke-width='1.8'/><circle cx='9.5' cy='14' r='1.4' fill='#EC4A1F'/></svg>"
            writeBytes(out, 200, "OK", "image/svg+xml", svg.toByteArray())
            return
        }
        if (method == "GET" && path.startsWith("/static/")) {
            if (!tokenOk(query, headers)) {
                writeJson(out, 401, JSONObject().put("detail", "Unauthorized").toString())
                return
            }
            val rel = path.removePrefix("/static/").replace("..", "")
            val ext = rel.substringAfterLast('.', "")
            serveAsset(out, "www/$rel", engine.mimeTypeForExt(ext))
            return
        }

        if (path.startsWith("/api/") && !tokenOk(query, headers)) {
            writeJson(out, 401, JSONObject().put("detail", "Unauthorized").toString())
            return
        }

        // SSE Live Events Stream
        if (method == "GET" && path == "/api/events") {
            handleSse(socket, out)
            return
        }

        // REST API Endpoints
        try {
            when {
                method == "GET" && path == "/api/health" -> {
                    writeJson(out, 200, engine.healthJson().toString())
                }
                method == "GET" && path == "/api/diagnostics" -> {
                    writeJson(out, 200, engine.diagnosticsSummaryJson().toString())
                }
                method == "GET" && path == "/api/diagnostics/report" -> {
                    val text = engine.diagnosticsReportText()
                    writeBytes(out, 200, "OK", "text/plain; charset=utf-8", text.toByteArray(Charsets.UTF_8))
                }
                method == "POST" && path == "/api/diagnostics/export" -> {
                    writeJson(out, 200, engine.exportDiagnosticsReport().toString())
                }
                method == "POST" && path == "/api/diagnostics/clear" -> {
                    engine.clearDiagnostics()
                    writeJson(out, 200, JSONObject().put("cleared", true).toString())
                }
                method == "GET" && path == "/api/samples" -> {
                    writeJson(out, 200, "[]")
                }
                method == "POST" && path == "/api/update-engine" -> {
                    writeJson(out, 200, engine.updateEngine().toString())
                }
                method == "POST" && path == "/api/prewarm" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    writeJson(out, 200, engine.prewarmUrl(req.optString("url")).toString())
                }
                method == "POST" && path == "/api/probe-file" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val probed = engine.probeDirectFile(
                        rawUrl = cleanJsonStr(req, "url"),
                        referer = cleanJsonStr(req, "referer").takeIf { it.isNotBlank() },
                        userAgent = cleanJsonStr(req, "user_agent").takeIf { it.isNotBlank() },
                        cookie = cleanJsonStr(req, "cookie").takeIf { it.isNotBlank() }
                    )
                    writeJson(out, 200, probed.toString())
                }
                method == "GET" && path == "/api/telegram/status" -> {
                    writeJson(out, 200, engine.telegramStatus().toString())
                }
                method == "POST" && path == "/api/telegram/send-code" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val res = engine.telegramSendCode(
                        apiId = req.optInt("api_id", 0),
                        apiHash = cleanJsonStr(req, "api_hash"),
                        phone = cleanJsonStr(req, "phone")
                    )
                    writeJson(out, 200, res.toString())
                }
                method == "POST" && path == "/api/telegram/verify-code" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    writeJson(out, 200, engine.telegramVerifyCode(cleanJsonStr(req, "code")).toString())
                }
                method == "POST" && path == "/api/telegram/verify-2fa" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    writeJson(out, 200, engine.telegramVerify2fa(cleanJsonStr(req, "password")).toString())
                }
                method == "POST" && path == "/api/telegram/qr-start" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    writeJson(out, 200, engine.telegramQrStart(req.optInt("api_id", 0), cleanJsonStr(req, "api_hash")).toString())
                }
                method == "POST" && path == "/api/telegram/qr-wait" -> {
                    writeJson(out, 200, engine.telegramQrWait().toString())
                }
                method == "POST" && path == "/api/telegram/logout" -> {
                    writeJson(out, 200, engine.telegramLogout().toString())
                }
                method == "GET" && path == "/api/app-update/config" -> {
                    writeJson(out, 200, engine.updater.getConfigJson().toString())
                }
                method == "POST" && path == "/api/app-update/config" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    engine.updater.setConfiguredRepo(cleanJsonStr(req, "github_repo"))
                    writeJson(out, 200, engine.updater.getConfigJson().toString())
                }
                method == "GET" && path == "/api/app-update/check" -> {
                    val repo = query["repo"]?.takeIf { it.isNotBlank() }
                    writeJson(out, 200, engine.updater.checkForUpdate(repo).toString())
                }
                method == "GET" && path == "/api/app-update/progress" -> {
                    writeJson(out, 200, engine.updater.getDownloadProgressJson().toString())
                }
                method == "POST" && path == "/api/app-update/cancel" -> {
                    writeJson(out, 200, engine.updater.cancelDownload().toString())
                }
                method == "POST" && path == "/api/app-update/install" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val res = engine.updater.downloadVerifyAndInstall(
                        apkUrl = cleanJsonStr(req, "apk_url"),
                        expectedSha256 = cleanJsonStr(req, "expected_sha256").takeIf { it.isNotBlank() }
                    )
                    writeJson(out, 200, res.toString())
                }
                method == "POST" && path == "/api/inspect" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val meta = engine.inspectUrl(req.optString("url"))
                    writeJson(out, 200, meta.toString())
                }
                method == "POST" && path == "/api/download" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val job = engine.enqueueDownload(req)
                    writeJson(out, 200, job.toString())
                }
                method == "POST" && path == "/api/download/batch" -> {
                    val req = JSONObject(String(body, Charsets.UTF_8))
                    val urls = req.optJSONArray("urls") ?: JSONArray()
                    val jobsArr = JSONArray()
                    val errsArr = JSONArray()
                    for (i in 0 until urls.length()) {
                        val u = urls.optString(i).trim()
                        if (u.isEmpty()) continue
                        try {
                            val single = JSONObject()
                                .put("url", u)
                                .put("mode", req.optString("mode", "video"))
                                .put("quality", req.optString("quality", "1080"))
                                .put("container", req.optString("container", "mp4"))
                                .put("audio_bitrate", req.optString("audio_bitrate", "192"))
                                .put("embed_metadata", req.optBoolean("embed_metadata", true))
                                .put("embed_thumbnail", req.optBoolean("embed_thumbnail", true))
                            jobsArr.put(engine.enqueueDownload(single))
                        } catch (e: Exception) {
                            errsArr.put(JSONObject().put("url", u).put("error", e.message ?: "Invalid URL"))
                        }
                    }
                    writeJson(out, 200, JSONObject().put("jobs", jobsArr).put("errors", errsArr).toString())
                }
                method == "GET" && path == "/api/jobs" -> {
                    writeJson(out, 200, engine.listJobsJson().toString())
                }
                method == "POST" && path.matches(Regex("^/api/jobs/[^/]+/pause$")) -> {
                    val id = path.split("/")[3]
                    val ok = engine.pauseJob(id)
                    if (ok) writeJson(out, 200, JSONObject().put("paused", true).toString())
                    else writeJson(out, 404, JSONObject().put("detail", "Job cannot be paused").toString())
                }
                method == "POST" && path.matches(Regex("^/api/jobs/[^/]+/resume$")) -> {
                    val id = path.split("/")[3]
                    val ok = engine.resumeJob(id)
                    if (ok) writeJson(out, 200, JSONObject().put("resumed", true).toString())
                    else writeJson(out, 404, JSONObject().put("detail", "Job cannot be resumed").toString())
                }
                method == "POST" && path.matches(Regex("^/api/jobs/[^/]+/cancel$")) -> {
                    val id = path.split("/")[3]
                    val ok = engine.cancelJob(id)
                    if (ok) writeJson(out, 200, JSONObject().put("cancelled", true).toString())
                    else writeJson(out, 404, JSONObject().put("detail", "Job not found").toString())
                }
                method == "POST" && path.matches(Regex("^/api/jobs/[^/]+/retry$")) -> {
                    val id = path.split("/")[3]
                    val job = engine.retryJob(id)
                    if (job != null) writeJson(out, 200, job.toString())
                    else writeJson(out, 404, JSONObject().put("detail", "Job not found").toString())
                }
                method == "DELETE" && path.matches(Regex("^/api/jobs/[^/]+$")) -> {
                    val id = path.split("/")[3]
                    engine.removeJob(id)
                    writeJson(out, 200, JSONObject().put("removed", true).toString())
                }
                method == "GET" && (path == "/api/library" || path == "/api/vault") -> {
                    val resp = JSONObject()
                        .put("items", engine.listLibraryJson())
                        .put("storage_bytes", engine.storageUsageBytes())
                    writeJson(out, 200, resp.toString())
                }
                method == "GET" && path.matches(Regex("^/api/library/[^/]+/stream$")) -> {
                    val id = path.split("/")[3]
                    val file = engine.getLibraryFile(id)
                    if (file == null) writeJson(out, 404, JSONObject().put("detail", "File not found").toString())
                    else serveFileWithRange(out, file, headers["range"], attachment = false)
                }
                method == "GET" && path.matches(Regex("^/api/library/[^/]+/download$")) -> {
                    val id = path.split("/")[3]
                    val file = engine.getLibraryFile(id)
                    if (file == null) writeJson(out, 404, JSONObject().put("detail", "File not found").toString())
                    else {
                        engine.exportToPublicDownloads(file, file.extension)
                        serveFileWithRange(out, file, null, attachment = true)
                    }
                }
                method == "POST" && path.matches(Regex("^/api/library/[^/]+/open$")) -> {
                    val id = path.split("/")[3]
                    val file = engine.getLibraryFile(id)
                    if (file == null) writeJson(out, 404, JSONObject().put("detail", "File not found").toString())
                    else {
                        onOpenFile(file, engine.mimeTypeForExt(file.extension))
                        writeJson(out, 200, JSONObject().put("opened", true).toString())
                    }
                }
                method == "POST" && path.matches(Regex("^/api/library/[^/]+/share$")) -> {
                    val id = path.split("/")[3]
                    val file = engine.getLibraryFile(id)
                    if (file == null) writeJson(out, 404, JSONObject().put("detail", "File not found").toString())
                    else {
                        onShareFile(file, engine.mimeTypeForExt(file.extension))
                        writeJson(out, 200, JSONObject().put("shared", true).toString())
                    }
                }
                method == "DELETE" && path.matches(Regex("^/api/library/[^/]+$")) -> {
                    val id = path.split("/")[3]
                    val ok = engine.deleteLibraryItem(id)
                    if (ok) writeJson(out, 200, JSONObject().put("deleted", true).toString())
                    else writeJson(out, 404, JSONObject().put("detail", "Item not found").toString())
                }
                method == "GET" && path.startsWith("/api/thumbs/") -> {
                    val name = File(path.removePrefix("/api/thumbs/")).name
                    val tf = File(engine.thumbsDir, name)
                    if (tf.exists()) writeBytes(out, 200, "OK", "image/jpeg", tf.readBytes())
                    else writeJson(out, 404, JSONObject().put("detail", "Thumbnail not found").toString())
                }
                method == "GET" && path == "/api/proxy-thumbnail" -> {
                    val targetUrl = query["url"] ?: throw IllegalArgumentException("Missing url")
                    val filename = File(query["filename"] ?: "cover.jpg").name
                    val validated = engine.extractAndValidateUrl(targetUrl)
                    val conn = (URL(validated).openConnection() as HttpURLConnection).apply {
                        connectTimeout = 10_000
                        readTimeout = 10_000
                        setRequestProperty("User-Agent", "Mozilla/5.0")
                    }
                    val bytes = conn.inputStream.use { it.readBytes() }
                    val ctype = conn.contentType ?: "image/jpeg"
                    val header = "HTTP/1.1 200 OK\r\n" +
                        "Content-Type: $ctype\r\n" +
                        "Content-Disposition: attachment; filename=\"$filename\"\r\n" +
                        "Content-Length: ${bytes.size}\r\n" +
                        "Connection: close\r\n\r\n"
                    out.write(header.toByteArray())
                    out.write(bytes)
                    out.flush()
                }
                else -> {
                    writeJson(out, 404, JSONObject().put("detail", "Not found").toString())
                }
            }
        } catch (e: IllegalArgumentException) {
            writeJson(out, 400, JSONObject().put("detail", e.message ?: "Bad request").toString())
        } catch (e: Exception) {
            writeJson(out, 500, JSONObject().put("detail", e.message ?: "Internal server error").toString())
        }
    }

    private fun handleSse(socket: Socket, out: OutputStream) {
        socket.soTimeout = 0
        val queue = LinkedBlockingQueue<String>(128)
        val unsubscribe = engine.addListener { msg -> queue.offer(msg) }
        try {
            val header = "HTTP/1.1 200 OK\r\n" +
                "Content-Type: text/event-stream\r\n" +
                "Cache-Control: no-cache\r\n" +
                "Connection: keep-alive\r\n\r\n"
            out.write(header.toByteArray())
            out.write("data: ${engine.buildSnapshotEvent()}\n\n".toByteArray())
            out.flush()

            while (!socket.isClosed) {
                val msg = queue.poll(15, TimeUnit.SECONDS)
                if (msg != null) {
                    out.write("data: $msg\n\n".toByteArray())
                } else {
                    out.write(": keep-alive\n\n".toByteArray())
                }
                out.flush()
            }
        } catch (_: Exception) {
        } finally {
            unsubscribe()
        }
    }

    private fun serveIndexWithToken(out: OutputStream) {
        try {
            var html = context.assets.open("www/index.html").bufferedReader(Charsets.UTF_8).use { it.readText() }
            html = html.replace("/static/styles.css", "/static/styles.css?token=$authToken")
                .replace("/static/app.js", "/static/app.js?token=$authToken")
            val inject = "<script>window.__CLIPDOCK_TOKEN='$authToken';" +
                "(function(){var t=window.__CLIPDOCK_TOKEN;var f=window.fetch;" +
                "window.fetch=function(u,o){o=o||{};o.headers=Object.assign({},o.headers||{},{'X-ClipDock-Token':t});return f(u,o);};" +
                "var ES=window.EventSource;window.EventSource=function(u){return new ES(u+(u.indexOf('?')>=0?'&':'?')+'token='+t);};" +
                "function fix(n){if(!n||!n.querySelectorAll)return;n.querySelectorAll('a[href^=\"/api/\"],video[src^=\"/api/\"],audio[src^=\"/api/\"],img[src^=\"/api/\"]').forEach(function(e){var a=e.tagName==='A'?'href':'src';var v=e.getAttribute(a);if(v&&v.indexOf('token=')<0)e.setAttribute(a,v+(v.indexOf('?')>=0?'&':'?')+'token='+t);});}" +
                "new MutationObserver(function(ms){ms.forEach(function(m){m.addedNodes.forEach(fix);if(m.target)fix(m.target.parentNode||document);});}).observe(document.documentElement,{childList:true,subtree:true,attributes:true,attributeFilter:['href','src']});" +
                "document.addEventListener('DOMContentLoaded',function(){fix(document);});})();</script>"
            html = html.replace("</head>", "$inject</head>")
            writeBytes(out, 200, "OK", "text/html; charset=utf-8", html.toByteArray(Charsets.UTF_8))
        } catch (_: Exception) {
            writeJson(out, 500, JSONObject().put("detail", "UI asset missing").toString())
        }
    }

    private fun serveAsset(out: OutputStream, assetPath: String, contentType: String) {
        try {
            val bytes = context.assets.open(assetPath).use { it.readBytes() }
            writeBytes(out, 200, "OK", contentType, bytes)
        } catch (_: Exception) {
            writeJson(out, 404, JSONObject().put("detail", "Asset not found").toString())
        }
    }

    private fun serveFileWithRange(out: OutputStream, file: File, rangeHeader: String?, attachment: Boolean) {
        val total = file.length()
        val mime = engine.mimeTypeForExt(file.extension)
        var start = 0L
        var end = total - 1
        var statusLine = "200 OK"

        if (!attachment && rangeHeader != null && rangeHeader.startsWith("bytes=")) {
            val spec = rangeHeader.removePrefix("bytes=").split(",")[0].trim()
            val bounds = spec.split("-")
            val parsedStart = bounds.getOrNull(0)?.toLongOrNull()
            val parsedEnd = bounds.getOrNull(1)?.toLongOrNull()
            if (parsedStart != null) start = parsedStart.coerceIn(0L, total - 1)
            if (parsedEnd != null) end = parsedEnd.coerceIn(start, total - 1)
            statusLine = "206 Partial Content"
        }

        val length = (end - start + 1).coerceAtLeast(0L)
        val sb = StringBuilder()
        sb.append("HTTP/1.1 $statusLine\r\n")
        sb.append("Content-Type: $mime\r\n")
        sb.append("Accept-Ranges: bytes\r\n")
        sb.append("Content-Length: $length\r\n")
        if (statusLine.startsWith("206")) {
            sb.append("Content-Range: bytes $start-$end/$total\r\n")
        }
        if (attachment) {
            val safeName = file.name.replace("\"", "")
            sb.append("Content-Disposition: attachment; filename=\"$safeName\"\r\n")
        }
        sb.append("Connection: close\r\n\r\n")
        out.write(sb.toString().toByteArray())

        RandomAccessFile(file, "r").use { raf ->
            raf.seek(start)
            val buf = ByteArray(64 * 1024)
            var remaining = length
            while (remaining > 0) {
                val read = raf.read(buf, 0, minOf(buf.size.toLong(), remaining).toInt())
                if (read <= 0) break
                out.write(buf, 0, read)
                remaining -= read
            }
        }
        out.flush()
    }

    private fun writeJson(out: OutputStream, status: Int, json: String) {
        val reason = when (status) {
            200 -> "OK"
            400 -> "Bad Request"
            401 -> "Unauthorized"
            404 -> "Not Found"
            else -> "Error"
        }
        writeBytes(out, status, reason, "application/json; charset=utf-8", json.toByteArray(Charsets.UTF_8))
    }

    private fun writeBytes(out: OutputStream, status: Int, reason: String, contentType: String, bytes: ByteArray) {
        val header = "HTTP/1.1 $status $reason\r\n" +
            "Content-Type: $contentType\r\n" +
            "Content-Length: ${bytes.size}\r\n" +
            "Cache-Control: no-store\r\n" +
            "Connection: close\r\n\r\n"
        out.write(header.toByteArray())
        out.write(bytes)
        out.flush()
    }

    private fun readLine(input: BufferedInputStream): String? {
        val baos = ByteArrayOutputStream()
        var prev = -1
        while (true) {
            val b = input.read()
            if (b == -1) return if (baos.size() == 0) null else baos.toString("UTF-8")
            if (b == '\n'.code) {
                val bytes = baos.toByteArray()
                val len = if (prev == '\r'.code && bytes.isNotEmpty()) bytes.size - 1 else bytes.size
                return String(bytes, 0, len, Charsets.UTF_8)
            }
            baos.write(b)
            prev = b
        }
    }

    private fun readExact(input: BufferedInputStream, len: Int): ByteArray {
        val buf = ByteArray(len)
        var offset = 0
        while (offset < len) {
            val n = input.read(buf, offset, len - offset)
            if (n <= 0) break
            offset += n
        }
        return buf
    }

    private fun parseQuery(qs: String): Map<String, String> {
        val map = mutableMapOf<String, String>()
        for (pair in qs.split("&")) {
            val idx = pair.indexOf('=')
            if (idx > 0) {
                val k = URLDecoder.decode(pair.substring(0, idx), "UTF-8")
                val v = URLDecoder.decode(pair.substring(idx + 1), "UTF-8")
                map[k] = v
            }
        }
        return map
    }

    private fun cleanJsonStr(obj: JSONObject, key: String, fallback: String = ""): String {
        if (!obj.has(key) || obj.isNull(key)) return fallback
        val v = obj.optString(key, "").trim()
        return if (v.isEmpty() || v.equals("null", ignoreCase = true)) fallback else v
    }
}
