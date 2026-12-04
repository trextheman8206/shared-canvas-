package dev.sharedcanvas.phone

import android.app.Activity
import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.IntentFilter
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.Settings
import android.view.Gravity
import android.net.Uri
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlin.concurrent.thread

private const val PICK_FOLDER = 21
const val ACTION_UPDATE = "dev.sharedcanvas.phone.UPDATE"

/** Connect once with the code from the app, then turn on the permission. */
class MainActivity : Activity() {
    private lateinit var status: TextView
    private lateinit var server: EditText
    private lateinit var code: EditText
    private lateinit var updateButton: Button
    private lateinit var folderText: TextView
    private var offered = 0L
    private val store by lazy { getSharedPreferences("connection", Context.MODE_PRIVATE) }

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        val pad = (20 * resources.displayMetrics.density).toInt()
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad * 2, pad, pad); setBackgroundColor(Color.rgb(8, 13, 24)) }
        fun text(words: String, size: Float = 15f) = TextView(this).apply { text = words; textSize = size; setTextColor(Color.WHITE); setPadding(0, pad / 2, 0, pad / 2) }
        page.addView(text("Shared Canvas", 26f))
        page.addView(text("Lets your AI open apps, tap and type on this phone when you ask it to. It asks you first, and you can stop it any time."))
        status = text("")
        page.addView(status)
        updateButton = Button(this).apply { visibility = android.view.View.GONE; text = "⬆ Update this app"; setOnClickListener { install() } }
        page.addView(updateButton)
        page.addView(Button(this).apply { text = "Open Shared Canvas"; setOnClickListener { openApp() } })
        page.addView(Button(this).apply { text = "Close app"; setOnClickListener { Closer.closeAll(this@MainActivity) } })
        server = EditText(this).apply { hint = "Server, like http://192.168.0.105:8765"; setTextColor(Color.WHITE); setHintTextColor(Color.GRAY); setText(store.getString("server", "")); inputType = 0x11 }
        code = EditText(this).apply { hint = "Code from the app"; setTextColor(Color.WHITE); setHintTextColor(Color.GRAY); inputType = 0x1001 }
        page.addView(Button(this).apply { text = "📷 Scan a code"; setOnClickListener { scan() } })
        page.addView(text("Or type them in. The code can also be your own connect key.", 13f))
        page.addView(server)
        page.addView(code)
        page.addView(Button(this).apply { text = "1. Connect this phone"; setOnClickListener { connect() } })
        page.addView(Button(this).apply { text = "2. Turn on the permission"; setOnClickListener { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) } })
        page.addView(text("Find Shared Canvas under Installed apps or Downloaded apps. If Android says the setting is restricted: open this app's App info, tap ⋮, then Allow restricted settings, and try again.", 13f))
        page.addView(CheckBox(this).apply {
            text = "Connect by itself when the phone starts"; setTextColor(Color.WHITE); isChecked = store.getBoolean("auto", true)
            setOnCheckedChangeListener { _, on -> store.edit().putBoolean("auto", on).apply() }
        })
        folderText = text("", 13f)
        page.addView(folderText)
        page.addView(Button(this).apply { text = "Choose a folder to share"; setOnClickListener { startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION), PICK_FOLDER) } })
        page.addView(Button(this).apply { text = "Disconnect this phone"; setOnClickListener { store.edit().clear().apply(); stopService(Intent(this@MainActivity, BridgeService::class.java)); refresh() } })
        setContentView(ScrollView(this).apply { addView(page); setBackgroundColor(Color.rgb(8, 13, 24)) })
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf("android.permission.POST_NOTIFICATIONS"), 1)
        }
        if (store.getString("token", null) != null) {
            startForegroundService(Intent(this, BridgeService::class.java))
            askToStayAwake()
        }
        val link = intent?.data
        if (saved == null) useLink(link)
        intent?.data = null  // reopening this screen mustn't use the same one-time code again
        if (saved == null && link == null && intent?.action != ACTION_UPDATE && store.getString("token", null) != null) openApp()
    }

    private fun openApp() {
        if (store.getString("server", null) == null) { status.text = "Connect this phone first."; return }
        startActivity(Intent(this, AppActivity::class.java))
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        super.onActivityResult(request, result, data)
        val folder = data?.data
        if (request == PICK_FOLDER && result == RESULT_OK && folder != null) {
            contentResolver.takePersistableUriPermission(folder, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            store.edit().putString("folder", folder.toString()).apply()
            refresh()
        }
    }

    private fun checkForUpdate() {
        val address = store.getString("server", null) ?: return
        thread {
            val newest = try {
                OkHttpClient().newCall(Request.Builder().url("$address/device/app-version").build()).execute().use { JSONObject(it.body?.string() ?: "{}").optLong("version") }
            } catch (e: Exception) { 0L }
            val mine = packageManager.getPackageInfo(packageName, 0).longVersionCode
            runOnUiThread {
                offered = newest
                updateButton.visibility = if (newest > mine) android.view.View.VISIBLE else android.view.View.GONE
                if (intent?.action == ACTION_UPDATE && newest > mine) { intent?.action = null; install() }
            }
        }
    }

    /** Android always asks you to agree to a new version, so this gets it to that one tap. */
    private fun install() {
        if (!packageManager.canRequestPackageInstalls()) {
            status.text = "Allow Shared Canvas to install updates, then come back and tap Update."
            startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
            return
        }
        val address = store.getString("server", null) ?: return
        val downloads = getSystemService(DownloadManager::class.java)
        updateButton.isEnabled = false
        updateButton.text = "Getting the update…"
        val job = downloads.enqueue(DownloadManager.Request(Uri.parse("$address/device/android.apk")).setTitle("Shared Canvas update")
            .setMimeType("application/vnd.android.package-archive").setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, "update-$offered.apk"))
        val done = object : BroadcastReceiver() {
            override fun onReceive(context: Context, broadcast: Intent) {
                if (broadcast.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1) != job) return
                unregisterReceiver(this)
                updateButton.isEnabled = true
                updateButton.text = "⬆ Update this app"
                val file = downloads.getUriForDownloadedFile(job)
                if (file == null) { status.text = "Couldn't get the update. Is the laptop on?"; return }
                startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(file, "application/vnd.android.package-archive").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        }
        val filter = IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE)
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(done, filter, RECEIVER_EXPORTED) else registerReceiver(done, filter)
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); setIntent(intent); useLink(intent.data); intent.data = null }

    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { useLink(Uri.parse(it.rawValue ?: "")) }
            .addOnFailureListener { status.text = "Couldn't open the scanner. Type the server and code instead." }
    }

    /** From a scanned code: the app's own link, or the web page's address that the code holds. */
    private fun useLink(link: Uri?) {
        if (link == null) return
        val found = when {
            link.scheme == "sharedcanvas" && link.host == "pair" -> Pair(link.getQueryParameter("server"), link.getQueryParameter("code"))
            link.scheme?.startsWith("http") == true && link.path == "/device/join" -> Pair("${link.scheme}://${link.authority}", link.getQueryParameter("code"))
            else -> null
        }
        if (found?.first?.startsWith("http") != true || found.second.isNullOrBlank()) { if (link.toString().isNotEmpty()) status.text = "That isn't a connect code. Find one in the laptop's Settings."; return }
        server.setText(found.first)
        code.setText(found.second)
        connect()
    }

    override fun onResume() { super.onResume(); refresh(); checkForUpdate() }

    private fun refresh() {
        val connected = store.getString("token", null) != null
        val hands = PhoneControlService.instance != null
        status.text = when {
            !connected -> "Not connected yet. Get a code from Devices in the app."
            !hands -> "Connected. Now turn on the permission."
            else -> "All set. Ask your AI to do something on this phone."
        }
        folderText.text = if (store.getString("folder", null) == null) "No folder shared yet. Only a folder you choose here can be seen from your other devices." else "Sharing the folder you chose with your other devices."
    }

    private fun connect() {
        val address = server.text.toString().trim().trimEnd('/')
        val words = code.text.toString().trim()
        if (!address.startsWith("http") || words.isEmpty()) { status.text = "Fill in the server and the code."; return }
        if (words == store.getString("used_code", null) && store.getString("token", null) != null) { refresh(); return }  // already connected with this one
        status.text = "Connecting…"
        thread {
            val message = try {
                val body = JSONObject().put("code", words).put("name", Build.MODEL).toString().toRequestBody("application/json".toMediaType())
                OkHttpClient().newCall(Request.Builder().url("$address/device/pair").post(body).build()).execute().use { r ->
                    val data = JSONObject(r.body?.string() ?: "{}")
                    if (!r.isSuccessful) data.optString("detail", "That didn't work")
                    else {
                        val host = data.optBoolean("host", true)
                        store.edit().putString("server", address).putString("token", data.getString("token")).putString("used_code", words).putBoolean("host", host).putBoolean("auto", host).apply()
                        startForegroundService(Intent(this, BridgeService::class.java))
                        null
                    }
                }
            } catch (e: Exception) { "Couldn't reach the server. Are you on the same Wi-Fi, or is Tailscale on?" }
            runOnUiThread { if (message != null) status.text = message else { refresh(); checkForUpdate() } }
        }
    }

    /** Without this, the phone may close the connection in the background, and then the laptop's question never arrives. It asks once. */
    private fun askToStayAwake() {
        val power = getSystemService(POWER_SERVICE) as android.os.PowerManager
        if (power.isIgnoringBatteryOptimizations(packageName) || store.getBoolean("asked_battery", false)) return
        store.edit().putBoolean("asked_battery", true).apply()
        try {
            startActivity(Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, android.net.Uri.parse("package:$packageName")))
        } catch (_: Exception) {
        }
    }
}
