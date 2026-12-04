package dev.sharedcanvas.phone

import android.app.Activity
import android.content.Intent

/** Close App: the screens and the connection to the laptop both stop. Opening the app starts it all again. */
object Closer {
    fun closeAll(activity: Activity) {
        runCatching { activity.startService(Intent(activity, BridgeService::class.java).setAction("QUIT")) }
        activity.finishAndRemoveTask()
    }
}
