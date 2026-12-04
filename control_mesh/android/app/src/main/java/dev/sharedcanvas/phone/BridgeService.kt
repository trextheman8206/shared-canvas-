package dev.sharedcanvas.phone

import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.net.Uri
import android.os.Environment
import android.os.StatFs
import android.provider.DocumentsContract
import android.util.Base64
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

private const val STATUS_CHANNEL = "status"
private const val ASK_CHANNEL = "ask_now"
private const val STATUS_ID = 1
private const val ASK_ID = 2
private const val GRANT_MS = 10 * 60 * 1000L
private const val ASK_SECONDS = 60L
private const val UPDATE_ID = 3
private const val MAX_FILE_BYTES = 8L * 1024 * 1024
private const val NOTICE_CHANNEL = "task_updates"

/** Stays connected to the laptop, reports this phone, and passes on what the AI asks once the owner has agreed. */
class BridgeService : Service() {
    private val client = OkHttpClient.Builder().pingInterval(25, TimeUnit.SECONDS).readTimeout(0, TimeUnit.MILLISECONDS).build()
    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var socket: WebSocket? = null
    @Volatile private var stopped = false
    private var allowedUntil = 0L
    private var answer: CountDownLatch? = null
    private var said = false
    private var lending: Process? = null
    private val reporting = java.util.concurrent.atomic.AtomicBoolean(false)
    private var lastReportCpu = 0L
    private var lastReportTime = 0L
    private val reportAgain = Runnable { if (!stopped && socket != null) { queueReport(); scheduleReport() } }
    private val reconnectAgain = Runnable { if (!stopped && socket == null) connect() }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(STATUS_CHANNEL, "Connected", NotificationManager.IMPORTANCE_LOW))
        manager.createNotificationChannel(NotificationChannel(ASK_CHANNEL, "Asking permission", NotificationManager.IMPORTANCE_HIGH).apply {
            enableVibration(true)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC  // so it can be answered without opening anything
        })
        Updater.channel(this)
        manager.createNotificationChannel(NotificationChannel(NOTICE_CHANNEL, "Task updates", NotificationManager.IMPORTANCE_DEFAULT))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            "ALLOW" -> { said = true; answer?.countDown(); return START_STICKY }
            "DENY" -> { said = false; answer?.countDown(); return START_STICKY }
            "END" -> { allowedUntil = 0; showStatus("Connected"); return START_STICKY }
            "QUIT" -> {  // the Close App button: nothing keeps running until the app is opened again
                stopped = true
                socket?.close(1000, "closed the app")
                socket = null
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
        }
        showStatus("Connecting…")
        if (socket == null) connect()
        return START_STICKY
    }

    private fun action(name: String): PendingIntent =
        PendingIntent.getService(this, name.hashCode(), Intent(this, BridgeService::class.java).setAction(name), PendingIntent.FLAG_IMMUTABLE)

    private fun statusNotification(text: String): Notification {
        val builder = Notification.Builder(this, STATUS_CHANNEL).setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("Shared Canvas").setContentText(text).setOngoing(true)
        if (System.currentTimeMillis() < allowedUntil) builder.addAction(Notification.Action.Builder(null, "Stop the AI", action("END")).build())
        return builder.build()
    }

    private fun showStatus(text: String) {
        val notification = statusNotification(text)
        if (Build.VERSION.SDK_INT >= 29) startForeground(STATUS_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else startForeground(STATUS_ID, notification)
    }

    private fun connect() {
        val store = getSharedPreferences("connection", Context.MODE_PRIVATE)
        val server = store.getString("server", null)
        val token = store.getString("token", null)
        if (server == null || token == null) { stopSelf(); return }
        val url = server.replaceFirst("https://", "wss://").replaceFirst("http://", "ws://") + "/ws/device"
        val request = Request.Builder().url(url).header("Authorization", "Bearer $token").build()
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                main.post { if (!stopped && socket === webSocket) { failures = 0; showStatus("Connected"); queueReport(); scheduleReport(); offerUpdate(server); learnAddresses(server) } }
            }
            override fun onMessage(webSocket: WebSocket, text: String) { if (socket === webSocket && !stopped) runCatching { handle(JSONObject(text)) } }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { main.post { if (socket === webSocket) retry() } }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, reason) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                main.post {
                    if (socket !== webSocket) return@post
                    if (response?.code == 403 || response?.code == 401) {
                        store.edit().remove("token").apply()
                        socket = null
                        main.removeCallbacks(reportAgain)
                        showStatus("This phone was removed from the app")
                    } else retry()
                }
            }
        })
    }

    /** New versions come in by themselves: checked on connecting, then every half hour while connected. */
    private fun offerUpdate(server: String) {
        worker.execute { Updater.check(this, server) }
        main.removeCallbacks(checkAgain)
        main.postDelayed(checkAgain, 30 * 60 * 1000L)
    }

    private val checkAgain = Runnable {
        val server = getSharedPreferences("connection", Context.MODE_PRIVATE).getString("server", null)
        if (server != null && socket != null) offerUpdate(server)
    }

    /** Swiping the app away: a user's phone leaves. The host's stays connected, so the AI can still reach it. */
    override fun onTaskRemoved(rootIntent: Intent?) {
        if (stopped) { super.onTaskRemoved(rootIntent); return }  // closed with Close App: it stays closed
        if (!getSharedPreferences("connection", Context.MODE_PRIVATE).getBoolean("host", true)) {
            stopped = true
            socket?.close(1000, "closed the app")
            socket = null
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        } else {
            // Some phones close this too when the app is swiped away, and the host's has to stay to hear the laptop.
            val again = PendingIntent.getForegroundService(this, 11, Intent(this, BridgeService::class.java), PendingIntent.FLAG_IMMUTABLE)
            (getSystemService(ALARM_SERVICE) as android.app.AlarmManager).set(android.app.AlarmManager.ELAPSED_REALTIME_WAKEUP, android.os.SystemClock.elapsedRealtime() + 1500, again)
        }
        super.onTaskRemoved(rootIntent)
    }

    private var failures = 0

    /** Home Wi-Fi and Tailscale both: away from home the Wi-Fi one stops working, so it moves on to the next. */
    private fun learnAddresses(server: String) = worker.execute {
        try {
            val list = client.newCall(Request.Builder().url("$server/device/addresses").build()).execute().use { JSONObject(it.body?.string() ?: "{}").optJSONArray("addresses") }
            if (list != null && list.length() > 0) {
                val all = org.json.JSONArray().put(server)
                for (i in 0 until list.length()) if (list.getString(i) != server) all.put(list.getString(i))
                getSharedPreferences("connection", Context.MODE_PRIVATE).edit().putString("servers", all.toString()).apply()
            }
        } catch (_: Exception) {
        }
    }

    private fun nextAddress() {
        val store = getSharedPreferences("connection", Context.MODE_PRIVATE)
        val all = try { org.json.JSONArray(store.getString("servers", "[]")) } catch (_: Exception) { org.json.JSONArray() }
        if (all.length() < 2) return
        val now = store.getString("server", "")
        var at = 0
        for (i in 0 until all.length()) if (all.getString(i) == now) at = i
        store.edit().putString("server", all.getString((at + 1) % all.length())).apply()
    }

    private fun retry() {
        main.removeCallbacks(reportAgain)
        main.removeCallbacks(reconnectAgain)
        socket = null
        if (stopped) return
        failures += 1
        if (failures % 2 == 0) nextAddress()
        showStatus("Trying to reconnect…")
        val delay = (2000L shl failures.coerceAtMost(5)).coerceAtMost(60000L) + kotlin.random.Random.nextLong(1000)
        main.postDelayed(reconnectAgain, delay)
    }

    private fun scheduleReport() {
        main.removeCallbacks(reportAgain)
        main.postDelayed(reportAgain, if (AppActivity.visible) 6000L else 30000L)
    }

    private fun queueReport() {
        if (!reporting.compareAndSet(false, true) || stopped) return
        worker.execute { try { report() } finally { reporting.set(false) } }
    }

    /** Android hides how busy the processor is from apps, so this goes by how fast each core is running compared with its top speed. */
    private fun processorLoad(): Double? {
        val cores = java.io.File("/sys/devices/system/cpu").listFiles { f -> f.name.matches(Regex("cpu\\d+")) } ?: return null
        val levels = cores.mapNotNull { core ->
            try {
                val now = java.io.File(core, "cpufreq/scaling_cur_freq").readText().trim().toDouble()
                val top = java.io.File(core, "cpufreq/cpuinfo_max_freq").readText().trim().toDouble()
                if (top > 0) 100.0 * now / top else null
            } catch (e: Exception) { null }
        }
        return if (levels.isEmpty()) null else levels.average()
    }

    private fun batteryTemperature(): Double? {
        val battery = registerReceiver(null, android.content.IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return null
        val tenths = battery.getIntExtra(android.os.BatteryManager.EXTRA_TEMPERATURE, -1)
        return if (tenths > 0) tenths / 10.0 else null
    }

    private fun report() {
        val memory = ActivityManager.MemoryInfo().also { getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
        val mb = 1048576L
        val used = (memory.totalMem - memory.availMem) / mb
        val total = memory.totalMem / mb
        val ram = JSONObject().put("usage", 100.0 * used / total).put("used_mb", used).put("total_mb", total)
        val process = android.os.Debug.MemoryInfo().also { android.os.Debug.getMemoryInfo(it) }
        val now = android.os.SystemClock.elapsedRealtime()
        val cpuTime = android.os.Process.getElapsedCpuTime()
        val appCpu = if (lastReportTime > 0 && now > lastReportTime) 100.0 * (cpuTime - lastReportCpu) / (now - lastReportTime) else 0.0
        lastReportCpu = cpuTime; lastReportTime = now
        val app = JSONObject().put("pss_mb", process.totalPss / 1024.0).put("cpu_percent", appCpu)
            .put("scope", "Android app process; WebView renderer is separate")
        val ready = PhoneControlService.instance != null
        val space = StatFs(Environment.getDataDirectory().path)
        val disk = JSONObject().put("total_mb", space.totalBytes / mb).put("used_mb", (space.totalBytes - space.availableBytes) / mb)
        val cpu = JSONObject().put("estimated", true)
        processorLoad()?.let { cpu.put("usage", it) }
        batteryTemperature()?.let { cpu.put("temp_c", it) }
        socket?.send(JSONObject().put("type", "status").put("stats", JSONObject().put("ram", ram).put("app", app).put("cpu", cpu).put("gpus", JSONArray()).put("disk", disk))
            .put("models", JSONArray())
            .put("rpc", if (lending?.isAlive == true) JSONObject().put("port", 50052) else JSONObject())
            .put("runner", JSONObject().put("state", if (ready) "ready" else "idle").put("detail", if (ready) "Can control this phone" else "Turn on the accessibility permission"))
            .put("info", JSONObject().put("os", "Android").put("name", Build.MODEL).put("notifications", true).put("app_version", BuildConfig.VERSION_CODE)).toString())
    }

    private fun handle(m: JSONObject) {
        val id = m.optString("id")
        when (m.optString("type")) {
            "notice" -> showNotice(m)
            "chat" -> socket?.send(JSONObject().put("type", "done").put("id", id).put("error", "A phone can't run the AI model").toString())
            "act" -> worker.execute {
                val action = m.getJSONObject("action")
                val result = if (action.optString("action") == "info") {
                    // The Terminal's phone commands only read: no screen, no OK needed, nothing changes.
                    JSONObject().put("ok", true).put("text", PhoneInfo.answer(this, action.optString("what")))
                } else try { act(action) } catch (e: Exception) { failure(e.message ?: "That didn't work") }
                socket?.send(JSONObject().put("type", "act_result").put("id", id).put("result", result).toString())
            }
            "rpc" -> worker.execute { lend(m.optBoolean("on")); report() }
            "files" -> worker.execute {
                val result = try { files(m.optString("op"), m.optString("path")) } catch (e: Exception) { failure("Couldn't read that on this phone") }
                socket?.send(JSONObject().put("type", "act_result").put("id", id).put("result", result).toString())
            }
        }
    }

    private fun showNotice(m: JSONObject) {
        val id = m.optString("id")
        if (!id.matches(Regex("[a-f0-9]{32}"))) return
        val manager = getSystemService(NotificationManager::class.java)
        val store = getSharedPreferences("notices", Context.MODE_PRIVATE)
        val blocked = !manager.areNotificationsEnabled() || manager.getNotificationChannel(NOTICE_CHANNEL)?.importance == NotificationManager.IMPORTANCE_NONE
        var state = if (blocked) "blocked" else "posted"
        if (!blocked && !store.contains(id)) {
            val open = PendingIntent.getActivity(this, 30, Intent(this, AppActivity::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            try {
                manager.notify(id, 4, Notification.Builder(this, NOTICE_CHANNEL).setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(m.optString("title", "Shared Canvas").take(100)).setContentText(m.optString("text").take(2000))
                    .setStyle(Notification.BigTextStyle().bigText(m.optString("text").take(2000)))
                    .setContentIntent(open).setAutoCancel(true).build())
                val editor = store.edit()
                store.all.entries.sortedBy { it.value as? Long ?: 0L }.dropLast(99).forEach { editor.remove(it.key) }
                editor.putLong(id, System.currentTimeMillis()).apply()
            } catch (_: SecurityException) { state = "blocked" }
        }
        socket?.send(JSONObject().put("type", "notice_ack").put("id", id).put("state", state).toString())
    }

    /** Only the one folder its owner chose in the app, read through Android's own picker permission. */
    private fun files(op: String, path: String): JSONObject {
        val folder = getSharedPreferences("connection", Context.MODE_PRIVATE).getString("folder", null)
            ?: return failure("No folder is shared on this phone yet. Choose one in the app there.")
        val tree = Uri.parse(folder)
        val document = path.ifEmpty { DocumentsContract.getTreeDocumentId(tree) }
        if (op == "read") {
            val uri = DocumentsContract.buildDocumentUriUsingTree(tree, document)
            val bytes = contentResolver.openInputStream(uri)?.use { input ->
                val data = input.readNBytesSafely(MAX_FILE_BYTES + 1)
                if (data.size > MAX_FILE_BYTES) return failure("That's too big to send this way (8 MB at most)")
                data
            } ?: return failure("Couldn't open that")
            return JSONObject().put("ok", true).put("data", Base64.encodeToString(bytes, Base64.NO_WRAP))
        }
        val items = JSONArray()
        val columns = arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE)
        contentResolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(tree, document), columns, null, null, null)?.use { rows ->
            while (rows.moveToNext() && items.length() < 500) {
                val isFolder = rows.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR
                items.put(JSONObject().put("name", rows.getString(1)).put("path", rows.getString(0)).put("folder", isFolder).put("size", if (isFolder) 0 else rows.getLong(3)))
            }
        }
        return JSONObject().put("ok", true).put("path", path).put("items", items)
    }

    private fun java.io.InputStream.readNBytesSafely(limit: Long): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        val chunk = ByteArray(65536)
        while (out.size() < limit) {
            val count = read(chunk)
            if (count < 0) break
            out.write(chunk, 0, count)
        }
        return out.toByteArray()
    }

    /** Lets the laptop run part of one big model on this phone. It only listens on the connection the laptop reaches this on, and stops when told or when the app closes. */
    private fun lend(on: Boolean) {
        if (!on) { lending?.destroy(); lending = null; showStatus("Connected"); return }
        if (lending?.isAlive == true) return
        val server = java.net.URI(getSharedPreferences("connection", Context.MODE_PRIVATE).getString("server", "") ?: "").host ?: return
        val here = java.net.DatagramSocket().use { it.connect(java.net.InetAddress.getByName(server), 9); it.localAddress.hostAddress } ?: return
        val folder = applicationInfo.nativeLibraryDir
        lending = try {
            ProcessBuilder("$folder/libggmlrpcserver.so", "-H", here, "-p", "50052").directory(java.io.File(folder)).redirectErrorStream(true)
                .apply { environment()["LD_LIBRARY_PATH"] = folder; redirectOutput(java.io.File(cacheDir, "lending.log")) }.start()
        } catch (e: Exception) { null }
        if (lending != null) showStatus("Lending this phone's power to a big model")
    }

    private fun failure(text: String) = JSONObject().put("ok", false).put("error", text)

    private fun act(action: JSONObject): JSONObject {
        val hands = PhoneControlService.instance
            ?: return failure("The owner needs to turn on the Shared Canvas accessibility permission on this phone")
        if (System.currentTimeMillis() > allowedUntil) {
            if (!ask()) return failure("The owner of this phone said no.")
            Thread.sleep(2000)  // the notification panel is still closing, and hides the screen until it has
        }
        return hands.run(action)
    }

    /** The phone's owner decides, on the phone. No answer counts as no. */
    private fun ask(): Boolean {
        said = false
        val latch = CountDownLatch(1)
        answer = latch
        val notice = Notification.Builder(this, ASK_CHANNEL).setSmallIcon(android.R.drawable.ic_dialog_alert)
            .setContentTitle("Let the AI use this phone?")
            .setContentText("For the next 10 minutes it can open apps, tap and type.")
            .setStyle(Notification.BigTextStyle().bigText("Your AI chat wants to open apps, tap and type on this phone for the next 10 minutes. You can stop it from the Shared Canvas notification."))
            .addAction(Notification.Action.Builder(null, "Allow", action("ALLOW")).build())
            .addAction(Notification.Action.Builder(null, "No", action("DENY")).build())
            .setCategory(Notification.CATEGORY_CALL).setVisibility(Notification.VISIBILITY_PUBLIC)
            .setTimeoutAfter(ASK_SECONDS * 1000).setAutoCancel(true).build()
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(ASK_ID, notice)
        latch.await(ASK_SECONDS, TimeUnit.SECONDS)
        manager.cancel(ASK_ID)
        if (said) {
            allowedUntil = System.currentTimeMillis() + GRANT_MS
            main.post { showStatus("The AI can use this phone for 10 minutes") }
            main.postDelayed({ showStatus("Connected") }, GRANT_MS)
        }
        return said
    }

    override fun onDestroy() {
        stopped = true
        main.removeCallbacksAndMessages(null)
        answer?.countDown()
        lending?.destroy()
        socket?.close(1000, "bye")
        socket = null
        worker.shutdownNow()
        client.dispatcher.executorService.shutdown()
        client.connectionPool.evictAll()
        super.onDestroy()
    }
}
