package dev.sharedcanvas.phone

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** After the phone restarts, or after the app updated itself: reconnect, if it's connected to an account and the owner hasn't turned this off. */
class StartUpReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) { Updater.installed(context); return }
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val store = context.getSharedPreferences("connection", Context.MODE_PRIVATE)
        if (store.getString("token", null) != null && store.getBoolean("auto", true)) {
            context.startForegroundService(Intent(context, BridgeService::class.java))
        }
    }
}
