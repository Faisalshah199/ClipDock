package com.clipdock.studio

import android.Manifest
import android.annotation.SuppressLint
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import org.json.JSONObject
import java.io.File

class MainActivity : AppCompatActivity() {

    private lateinit var engine: ClipDockEngine
    private lateinit var server: LocalStudioServer
    private lateinit var rootContainer: FrameLayout
    private lateinit var webView: WebView
    private var pendingSharedText: String? = null
    private var pageLoaded = false

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Enable clean edge-to-edge handling and apply real system bar / notch / keyboard insets natively
        WindowCompat.setDecorFitsSystemWindows(window, false)
        requestRuntimePermissions()

        engine = ClipDockEngine(applicationContext)
        server = LocalStudioServer(
            context = applicationContext,
            engine = engine,
            onShareFile = { file, mime -> shareMediaFile(file, mime) },
            onOpenFile = { file, mime -> openMediaFile(file, mime) }
        )
        val port = server.start()

        val initialBg = Color.parseColor("#F5F3EE")
        @Suppress("DEPRECATION")
        window.statusBarColor = Color.TRANSPARENT
        @Suppress("DEPRECATION")
        window.navigationBarColor = Color.TRANSPARENT
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = true
            isAppearanceLightNavigationBars = true
        }
        rootContainer = FrameLayout(this).apply {
            setBackgroundColor(initialBg)
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        }

        // Apply exact status bar, camera cutout, bottom navigation bar, and IME keyboard padding
        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { view, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout()
            )
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            val bottomInset = maxOf(bars.bottom, ime.bottom)
            view.setPadding(bars.left, bars.top, bars.right, bottomInset)
            WindowInsetsCompat.CONSUMED
        }

        webView = WebView(this).apply {
            setBackgroundColor(initialBg)
            overScrollMode = WebView.OVER_SCROLL_NEVER
            isHorizontalScrollBarEnabled = false
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                useWideViewPort = true
                loadWithOverviewMode = true
                textZoom = 100
                setSupportZoom(false)
                builtInZoomControls = false
                displayZoomControls = false
                mediaPlaybackRequiresUserGesture = false
                allowFileAccess = false
                allowContentAccess = true
                mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
                cacheMode = WebSettings.LOAD_NO_CACHE
            }
            addJavascriptInterface(AndroidStudioBridge(), "ClipDockNative")
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    pageLoaded = true
                    deliverPendingShare()
                }

                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val uri = request?.url ?: return false
                    if (uri.host == "127.0.0.1" || uri.host == "localhost") {
                        return false
                    }
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, uri))
                    } catch (_: Exception) {
                    }
                    return true
                }
            }
            setDownloadListener { url, _, _, _, _ ->
                val cleanPath = try { android.net.Uri.parse(url).path ?: "" } catch (_: Exception) { "" }
                if (cleanPath.startsWith("/api/library/") && cleanPath.endsWith("/download")) {
                    val id = cleanPath.substringAfter("/api/library/").substringBefore("/download")
                    val file = engine.getLibraryFile(id)
                    if (file != null) {
                        val ok = engine.exportToPublicDownloads(file, file.extension)
                        runOnUiThread {
                            Toast.makeText(
                                this@MainActivity,
                                if (ok) "Saved to Downloads/ClipDock/${file.name}" else "Saved inside ClipDock Vault",
                                Toast.LENGTH_LONG
                            ).show()
                        }
                    }
                }
            }
        }

        rootContainer.addView(webView)
        setContentView(rootContainer)
        ViewCompat.requestApplyInsets(rootContainer)

        extractShareIntent(intent)
        webView.loadUrl("http://127.0.0.1:$port/?token=${server.authToken}")

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                webView.evaluateJavascript(
                    "(function(){ if(window.clipDockHandleBack && window.clipDockHandleBack()) return 'handled'; return 'exit'; })()"
                ) { result ->
                    if (result != "\"handled\"") {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        extractShareIntent(intent)
        if (pageLoaded) deliverPendingShare()
    }

    override fun onDestroy() {
        server.stop()
        engine.shutdown()
        webView.destroy()
        super.onDestroy()
    }

    private fun extractShareIntent(intent: Intent?) {
        if (intent?.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            val shared = intent.getStringExtra(Intent.EXTRA_TEXT)
            if (!shared.isNullOrBlank()) {
                pendingSharedText = shared
            }
        }
    }

    private fun deliverPendingShare() {
        val text = pendingSharedText ?: return
        pendingSharedText = null
        val escaped = JSONObject.quote(text)
        runOnUiThread {
            webView.evaluateJavascript("if (window.receiveSharedUrl) window.receiveSharedUrl($escaped);", null)
        }
    }

    private fun openMediaFile(file: File, mimeType: String) {
        runOnUiThread {
            try {
                if (file.extension.equals("apk", ignoreCase = true) && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !packageManager.canRequestPackageInstalls()) {
                    val settingsIntent = Intent(
                        android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        android.net.Uri.parse("package:$packageName")
                    )
                    startActivity(settingsIntent)
                    Toast.makeText(this, "Allow 'Install unknown apps' for ClipDock to install APKs.", Toast.LENGTH_LONG).show()
                    return@runOnUiThread
                }
                val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", file)
                val openIntent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, mimeType)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                startActivity(Intent.createChooser(openIntent, "Open ${file.name}"))
            } catch (e: Exception) {
                Toast.makeText(this, "No app available to open ${file.extension.uppercase()} file.", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun shareMediaFile(file: File, mimeType: String) {
        runOnUiThread {
            try {
                val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", file)
                val shareIntent = Intent(Intent.ACTION_SEND).apply {
                    type = mimeType
                    putExtra(Intent.EXTRA_STREAM, uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                startActivity(Intent.createChooser(shareIntent, "Share ${file.name}"))
            } catch (e: Exception) {
                Toast.makeText(this, "Could not share file: ${e.message}", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun requestRuntimePermissions() {
        val perms = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        if (Build.VERSION.SDK_INT <= Build.VERSION_CODES.P) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.WRITE_EXTERNAL_STORAGE)
            }
        }
        if (perms.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, perms.toTypedArray(), 101)
        }
    }

    inner class AndroidStudioBridge {
        @JavascriptInterface
        fun readClipboard(): String {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return ""
            val clip = cm.primaryClip ?: return ""
            return if (clip.itemCount > 0) clip.getItemAt(0).coerceToText(this@MainActivity)?.toString() ?: "" else ""
        }

        @JavascriptInterface
        fun setThemeColors(isDark: Boolean) {
            runOnUiThread {
                val bg = Color.parseColor(if (isDark) "#151412" else "#F5F3EE")
                rootContainer.setBackgroundColor(bg)
                webView.setBackgroundColor(bg)
                @Suppress("DEPRECATION")
                window.statusBarColor = Color.TRANSPARENT
                @Suppress("DEPRECATION")
                window.navigationBarColor = Color.TRANSPARENT
                val controller = WindowInsetsControllerCompat(window, window.decorView)
                controller.isAppearanceLightStatusBars = !isDark
                controller.isAppearanceLightNavigationBars = !isDark
            }
        }

        @JavascriptInterface
        fun copyText(label: String, text: String): Boolean {
            return try {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return false
                cm.setPrimaryClip(android.content.ClipData.newPlainText(label.ifBlank { "ClipDock" }, text))
                true
            } catch (_: Exception) {
                false
            }
        }

        @JavascriptInterface
        fun shareText(title: String, text: String) {
            runOnUiThread {
                try {
                    val shareIntent = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_SUBJECT, title.ifBlank { "ClipDock Diagnostics Report" })
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    startActivity(Intent.createChooser(shareIntent, title.ifBlank { "Share Diagnostics Report" }))
                } catch (e: Exception) {
                    Toast.makeText(this@MainActivity, "Could not share report: ${e.message}", Toast.LENGTH_SHORT).show()
                }
            }
        }

        @JavascriptInterface
        fun toast(message: String) {
            runOnUiThread {
                Toast.makeText(this@MainActivity, message, Toast.LENGTH_SHORT).show()
            }
        }
    }
}
