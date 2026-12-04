package dev.sharedcanvas.phone

import android.app.Activity
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.RenderProcessGoneDetail
import android.widget.Toast

private const val PICK_FILES = 11

/** The app itself comes from the laptop each time it opens, so it's always the newest one, with nothing to download. */
class AppActivity : Activity() {
    companion object { @Volatile var visible = false; private set }
    private lateinit var web: WebView
    private var rendererGone = false
    private var picking: ValueCallback<Array<Uri>>? = null

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        val server = getSharedPreferences("connection", Context.MODE_PRIVATE).getString("server", null)
        if (server == null) { finish(); return }
        web = WebView(this).apply { setBackgroundColor(Color.rgb(8, 13, 24)) }
        web.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_BOUND, true)
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            cacheMode = WebSettings.LOAD_DEFAULT
            userAgentString += " SharedCanvasAndroid/${BuildConfig.VERSION_CODE}"
        }
        CookieManager.getInstance().setAcceptCookie(true)
        // The page's Close App button reaches the app through this. It only closes; it can't do anything else.
        web.addJavascriptInterface(object {
            @android.webkit.JavascriptInterface
            fun closeApp() = runOnUiThread { Closer.closeAll(this@AppActivity) }
        }, "SharedCanvasPhone")
        val home = Uri.parse(server)
        web.webViewClient = object : WebViewClient() {
            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                rendererGone = true
                (view.parent as? android.view.ViewGroup)?.removeView(view)
                view.destroy()
                if (visible && !isFinishing) recreate()
                return true
            }
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                if (request.url.host == home.host && request.url.port == home.port) return false
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, request.url)) }  // anywhere else opens in the browser
                return true
            }
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
                picking?.onReceiveValue(null)
                picking = callback
                return runCatching { startActivityForResult(params.createIntent(), PICK_FILES); true }.getOrElse { picking = null; false }
            }
        }
        web.setDownloadListener { url, agent, disposition, type, _ ->
            val uri = Uri.parse(url)
            if (uri.scheme !in listOf("http", "https")) {
                Toast.makeText(this, "This file needs to be saved through Shared Canvas", Toast.LENGTH_SHORT).show()
                return@setDownloadListener
            }
            val name = URLUtil.guessFileName(url, disposition, type)
            val request = DownloadManager.Request(uri).setTitle(name).addRequestHeader("User-Agent", agent)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name)
            CookieManager.getInstance().getCookie(url)?.let { request.addRequestHeader("Cookie", it) }
            val started = runCatching { getSystemService(DownloadManager::class.java).enqueue(request) }.isSuccess
            Toast.makeText(this, if (started) "Downloading $name" else "Couldn't start the download", Toast.LENGTH_SHORT).show()
        }
        setContentView(web)
        if (saved != null) web.restoreState(saved) else web.loadUrl("$server/mobile")
    }

    override fun onSaveInstanceState(out: Bundle) { super.onSaveInstanceState(out); if (::web.isInitialized && !rendererGone) web.saveState(out) }
    override fun onResume() { super.onResume(); visible = true; if (rendererGone) recreate() else if (::web.isInitialized) web.onResume() }
    override fun onPause() { visible = false; if (::web.isInitialized && !rendererGone) web.onPause(); super.onPause() }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        super.onActivityResult(request, result, data)
        if (request == PICK_FILES) {
            picking?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data))
            picking = null
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (::web.isInitialized && !rendererGone && web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    override fun onDestroy() {
        visible = false
        picking?.onReceiveValue(null); picking = null
        if (::web.isInitialized && !rendererGone) { (web.parent as? android.view.ViewGroup)?.removeView(web); web.destroy() }
        super.onDestroy()
    }
}
