package dev.sharedcanvas.phone

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.util.Base64
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

private const val MAX_EDGE = 1280
private const val MAX_ELEMENTS = 60

/** The AI's hands on this phone. It's only called by BridgeService, and only after the owner said yes. */
class PhoneControlService : AccessibilityService() {
    private var scale = 1f

    companion object {
        @Volatile var instance: PhoneControlService? = null
    }

    override fun onServiceConnected() { setScale(); instance = this }
    override fun onDestroy() { instance = null; super.onDestroy() }
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onInterrupt() = Unit

    /** Runs on a background thread. */
    fun run(action: JSONObject): JSONObject {
        val kind = action.optString("action")
        val error: String? = when (kind) {
            "screenshot" -> null
            "open_app" -> openApp(action.optString("name"))
            "open_url" -> openUrl(action.optString("url"))
            "click" -> if (action.has("text")) clickText(action.optString("text")) else gesture(point(action), point(action), 80)
            "double_click" -> gesture(point(action), point(action), 80) ?: gesture(point(action), point(action), 80)
            "type" -> typeText(action.optString("text"))
            "key" -> pressKey(action.optString("keys"))
            "scroll" -> scroll(action.optString("direction", "down")).also { Thread.sleep(800) }
            "wait" -> { Thread.sleep((action.optDouble("seconds", 1.0).coerceIn(0.0, 10.0) * 1000).toLong()); null }
            else -> "unknown action $kind"
        }
        if (error != null) return JSONObject().put("ok", false).put("error", error)
        Thread.sleep(700)
        return look()
    }

    private fun point(a: JSONObject) = Pair((a.optDouble("x") * scale).toFloat(), (a.optDouble("y") * scale).toFloat())

    private fun gesture(from: Pair<Float, Float>, to: Pair<Float, Float>, ms: Long): String? {
        val path = Path().apply { moveTo(from.first, from.second); lineTo(to.first, to.second) }
        val done = CountDownLatch(1)
        var ok = false
        val stroke = GestureDescription.StrokeDescription(path, 0, ms)
        val sent = dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), object : GestureResultCallback() {
            override fun onCompleted(g: GestureDescription?) { ok = true; done.countDown() }
            override fun onCancelled(g: GestureDescription?) { done.countDown() }
        }, null)
        if (!sent) return "The phone refused that tap"
        done.await(5, TimeUnit.SECONDS)
        return if (ok) null else "The tap didn't finish"
    }

    private fun scroll(direction: String): String? {
        val size = resources.displayMetrics
        val x = size.widthPixels / 2f
        val top = size.heightPixels * 0.3f
        val bottom = size.heightPixels * 0.7f
        return if (direction == "up") gesture(Pair(x, top), Pair(x, bottom), 350) else gesture(Pair(x, bottom), Pair(x, top), 350)
    }

    private fun openApp(name: String): String? {
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = packageManager.queryIntentActivities(launcher, 0)
        val wanted = name.trim().lowercase()
        val hit = apps.firstOrNull { it.loadLabel(packageManager).toString().lowercase() == wanted }
            ?: apps.firstOrNull { it.loadLabel(packageManager).toString().lowercase().contains(wanted) }
            ?: return "$name isn't installed on this phone"
        val open = packageManager.getLaunchIntentForPackage(hit.activityInfo.packageName) ?: return "$name can't be opened"
        startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        return null
    }

    private fun openUrl(url: String): String? {
        if (!url.startsWith("https://")) return "Only https links can be opened"
        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        return null
    }

    private fun typeText(text: String): String? {
        val root = rootInActiveWindow ?: return "Nothing is open to type into"
        val field = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)?.takeIf { it.isEditable } ?: firstEditable(root) ?: return "There's no text box here. Tap one first."
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text.take(2000)) }
        return if (field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) null else "That box wouldn't take the text"
    }

    private fun firstEditable(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        if (node.isEditable) return node
        for (i in 0 until node.childCount) node.getChild(i)?.let { child -> firstEditable(child)?.let { return it } }
        return null
    }

    private fun pressKey(keys: String): String? {
        val done = when (keys.trim().lowercase()) {
            "back", "esc", "escape" -> performGlobalAction(GLOBAL_ACTION_BACK)
            "home" -> performGlobalAction(GLOBAL_ACTION_HOME)
            "recents" -> performGlobalAction(GLOBAL_ACTION_RECENTS)
            "enter", "return" -> pressEnter()
            else -> return "This phone only knows back, home, recents and enter"
        }
        return if (done) null else "That key didn't work here"
    }

    private fun pressEnter(): Boolean {
        val field = rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return false
        return Build.VERSION.SDK_INT >= 30 && field.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
    }

    private fun clickText(text: String): String? {
        val root = rootInActiveWindow ?: return "Nothing is open"
        val node = root.findAccessibilityNodeInfosByText(text).firstOrNull { it.isVisibleToUser } ?: return "\"$text\" isn't on the screen"
        var target: AccessibilityNodeInfo? = node
        while (target != null && !target.isClickable) target = target.parent
        if (target != null && target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return null
        val box = Rect().also { node.getBoundsInScreen(it) }
        val at = Pair(box.exactCenterX(), box.exactCenterY())
        return gesture(at, at, 80)
    }

    private fun look(): JSONObject {
        setScale()
        val out = JSONObject().put("ok", true)
        val elements = JSONArray()
        // The active window is briefly missing while the screen changes, such as a notification closing.
        var root = rootInActiveWindow
        var tries = 0
        while (root == null && tries++ < 10) {
            Thread.sleep(300)
            root = rootInActiveWindow
        }
        root?.let {
            out.put("app", it.packageName?.toString() ?: "")
            collect(it, elements)
        }
        takeImage(out)
        // Android allows about one screenshot a second, so a refusal is worth one more try.
        if (!out.has("image")) {
            Thread.sleep(1100)
            takeImage(out)
        }
        out.put("elements", elements)
        return out
    }

    /** What's on screen as text. Works even where apps black out screenshots, like video apps. */
    private fun collect(node: AccessibilityNodeInfo, into: JSONArray) {
        if (into.length() >= MAX_ELEMENTS || !node.isVisibleToUser) return
        val label = (node.text ?: node.contentDescription)?.toString()?.trim().orEmpty()
        if (label.isNotEmpty() || node.isEditable) {
            val box = Rect().also { node.getBoundsInScreen(it) }
            val x = (box.exactCenterX() / scale).roundToInt()
            val y = (box.exactCenterY() / scale).roundToInt()
            val what = if (node.isEditable) "text box" else if (node.isClickable) "button" else "text"
            into.put("$what \"${label.take(70)}\" at x=$x y=$y")
        }
        for (i in 0 until node.childCount) node.getChild(i)?.let { collect(it, into) }
    }

    private fun setScale() {
        val size = resources.displayMetrics
        scale = max(1f, max(size.widthPixels, size.heightPixels).toFloat() / MAX_EDGE)
    }

    private fun takeImage(out: JSONObject) {
        if (Build.VERSION.SDK_INT < 30) {
            out.put("image_note", "This Android version can't take pictures, so use the list of what's on screen")
            return
        }
        val done = CountDownLatch(1)
        takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(shot: ScreenshotResult) {
                try {
                    val hardware = Bitmap.wrapHardwareBuffer(shot.hardwareBuffer, shot.colorSpace)
                    val soft = hardware?.copy(Bitmap.Config.ARGB_8888, false)
                    shot.hardwareBuffer.close()
                    if (soft != null) {
                        val w = (soft.width / scale).roundToInt()
                        val h = (soft.height / scale).roundToInt()
                        val small = Bitmap.createScaledBitmap(soft, min(w, soft.width), min(h, soft.height), true)
                        val bytes = ByteArrayOutputStream()
                        small.compress(Bitmap.CompressFormat.JPEG, 60, bytes)
                        out.put("image", JSONObject().put("media_type", "image/jpeg").put("width", small.width).put("height", small.height)
                            .put("data", Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP)))
                        out.remove("image_note")
                    }
                } catch (e: Exception) {
                    out.put("image_note", "The picture failed: ${e.message}")
                } finally { done.countDown() }
            }
            override fun onFailure(code: Int) {
                out.put("image_note", "Android refused the picture (code $code), so use the list of what's on screen")
                done.countDown()
            }
        })
        if (!done.await(8, TimeUnit.SECONDS)) out.put("image_note", "The picture took too long, so use the list of what's on screen")
    }
}
