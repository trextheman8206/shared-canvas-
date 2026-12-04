package dev.agentmesh.bridge

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.os.Bundle
import android.util.DisplayMetrics
import android.view.WindowManager
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject

/**
 * Narrow executor for actions already approved by the companion UI and delivered
 * over its authenticated WSS session. Do not expose an exported broadcast/intent
 * that lets another app invoke this class directly.
 */
class AgentAccessibilityService : AccessibilityService() {
    private val allowedPackages = setOf(
        "com.mojang.minecraftpe",
        "com.android.settings",
    )

    override fun onAccessibilityEvent(event: android.view.accessibility.AccessibilityEvent?) = Unit
    override fun onInterrupt() = Unit

    /** Called only by the in-process bridge after it validates a fresh server grant. */
    fun executeApproved(action: JSONObject, grantValidated: Boolean, completion: (Boolean, String) -> Unit) {
        if (!grantValidated) {
            completion(false, "No valid approval grant")
            return
        }
        try {
            when (action.optString("kind")) {
                "launch_app" -> launchAllowed(action.optString("package"), completion)
                "tap" -> tap(action.getDouble("x"), action.getDouble("y"), completion)
                "scroll" -> scroll(action.optString("direction"), completion)
                "type_text" -> typeFocused(action.getString("text"), completion)
                else -> completion(false, "Unsupported action")
            }
        } catch (error: Exception) {
            completion(false, error.message ?: "Action failed")
        }
    }

    private fun launchAllowed(packageName: String, done: (Boolean, String) -> Unit) {
        if (packageName !in allowedPackages) return done(false, "Package not allowed")
        val launch = packageManager.getLaunchIntentForPackage(packageName)
            ?: return done(false, "App is not installed or has no launcher activity")
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        startActivity(launch)
        done(true, "Launched $packageName")
    }

    private fun tap(nx: Double, ny: Double, done: (Boolean, String) -> Unit) {
        if (nx !in 0.0..1.0 || ny !in 0.0..1.0) return done(false, "Tap coordinates out of range")
        val size = screenSize()
        val path = Path().apply { moveTo((nx * size.widthPixels).toFloat(), (ny * size.heightPixels).toFloat()) }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 90))
            .build()
        dispatchGesture(gesture, object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) = done(true, "Tap completed")
            override fun onCancelled(gestureDescription: GestureDescription?) = done(false, "Tap cancelled")
        }, null)
    }

    private fun scroll(direction: String, done: (Boolean, String) -> Unit) {
        val size = screenSize()
        val cx = size.widthPixels * 0.5f
        val cy = size.heightPixels * 0.5f
        val delta = size.heightPixels * 0.24f
        val path = Path()
        when (direction) {
            "up" -> { path.moveTo(cx, cy + delta); path.lineTo(cx, cy - delta) }
            "down" -> { path.moveTo(cx, cy - delta); path.lineTo(cx, cy + delta) }
            "left" -> { path.moveTo(cx + delta, cy); path.lineTo(cx - delta, cy) }
            "right" -> { path.moveTo(cx - delta, cy); path.lineTo(cx + delta, cy) }
            else -> return done(false, "Invalid scroll direction")
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 350))
            .build()
        dispatchGesture(gesture, object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) = done(true, "Scroll completed")
            override fun onCancelled(gestureDescription: GestureDescription?) = done(false, "Scroll cancelled")
        }, null)
    }

    private fun typeFocused(text: String, done: (Boolean, String) -> Unit) {
        if (text.length > 500) return done(false, "Text exceeds limit")
        val root = rootInActiveWindow ?: return done(false, "No active window")
        val field = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: return done(false, "No focused text field")
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        val ok = field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        field.recycle()
        done(ok, if (ok) "Text entered in focused field" else "Focused field rejected text")
    }

    private fun screenSize(): DisplayMetrics {
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        (getSystemService(WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(metrics)
        return metrics
    }
}
