package dev.sharedcanvas.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.util.concurrent.TimeUnit

private const val UPDATE_CHANNEL = "updates"
private const val READY_ID = 3
private const val DONE_ID = 4
private const val RESULT = "dev.sharedcanvas.phone.INSTALLED"

/**
 * Keeps the app up to date by itself. It downloads a new version in the background and installs it. Android lets an app
 * update itself without asking only once it was the one that installed it, so the very first time there's one tap;
 * after that it just happens, and a notification says so.
 */
object Updater {
    private val client = OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS).readTimeout(120, TimeUnit.SECONDS).build()
    @Volatile private var busy = false

    fun channel(context: Context) {
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(UPDATE_CHANNEL, "App updates", NotificationManager.IMPORTANCE_HIGH))
    }

    private fun mine(context: Context): Long = context.packageManager.getPackageInfo(context.packageName, 0).longVersionCode

    /** Checks, and if there's a newer one, gets it. Runs on a background thread. */
    fun check(context: Context, server: String) {
        if (busy) return
        busy = true
        try {
            val newest = client.newCall(Request.Builder().url("$server/device/app-version").build()).execute().use { JSONObject(it.body?.string() ?: "{}").optLong("version") }
            if (newest <= mine(context)) return
            val apk = client.newCall(Request.Builder().url("$server/device/android.apk").build()).execute().use { if (it.isSuccessful) it.body?.bytes() else null } ?: return
            val installer = context.packageManager.packageInstaller
            val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
                setAppPackageName(context.packageName)
                if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
            }
            val id = installer.createSession(params)
            installer.openSession(id).use { session ->
                session.openWrite("SharedCanvas.apk", 0, apk.size.toLong()).use { it.write(apk); session.fsync(it) }
                val done = PendingIntent.getBroadcast(context, id, Intent(context, UpdateResult::class.java).setAction(RESULT),
                    PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0))
                session.commit(done.intentSender)
            }
            context.getSharedPreferences("connection", Context.MODE_PRIVATE).edit().putLong("updating_to", newest).apply()
        } catch (_: Exception) {
        } finally {
            busy = false
        }
    }

    /** Android wants a tap: the notification is that tap. */
    fun askToInstall(context: Context, confirm: Intent) {
        channel(context)
        val open = PendingIntent.getActivity(context, 9, confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        context.getSystemService(NotificationManager::class.java).notify(READY_ID, Notification.Builder(context, UPDATE_CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_download_done).setContentTitle("Shared Canvas update is ready")
            .setContentText("Tap to install it. After this one, updates install by themselves.").setContentIntent(open).setAutoCancel(true).build())
    }

    /** After it's installed: says so, then gets the app connected again. */
    fun installed(context: Context) {
        channel(context)
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.cancel(READY_ID)
        val version = context.packageManager.getPackageInfo(context.packageName, 0).versionName
        val open = PendingIntent.getActivity(context, 10, Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)
        manager.notify(DONE_ID, Notification.Builder(context, UPDATE_CHANNEL).setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("Shared Canvas has been updated").setContentText("You're on version $version now.").setContentIntent(open).setAutoCancel(true).build())
        val store = context.getSharedPreferences("connection", Context.MODE_PRIVATE)
        store.edit().remove("updating_to").apply()
        if (store.getString("token", null) != null && store.getBoolean("auto", true)) {
            try { context.startForegroundService(Intent(context, BridgeService::class.java)) } catch (_: Exception) {}
        }
    }
}

class UpdateResult : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java) else intent.getParcelableExtra(Intent.EXTRA_INTENT)
                if (confirm != null) Updater.askToInstall(context, confirm)
            }
        }
    }
}
