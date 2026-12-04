package dev.sharedcanvas.phone

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.os.SystemClock
import java.net.NetworkInterface

/**
 * The Terminal's phone commands. Each one only reads something and answers in words: nothing on the phone changes, nothing
 * opens on its screen, and it doesn't need the owner's OK the way using the screen does.
 */
object PhoneInfo {
    private fun gb(bytes: Long) = String.format("%.1f GB", bytes / 1073741824.0)

    fun answer(context: Context, what: String): String = when (what) {
        "ram" -> ram(context)
        "storage" -> storage()
        "battery" -> battery(context)
        "cpu" -> "Processor: ${Runtime.getRuntime().availableProcessors()} cores" + (load()?.let { ", about ${it}% busy" } ?: "")
        "device" -> "${Build.MANUFACTURER} ${Build.MODEL}, Android ${Build.VERSION.RELEASE} (SDK ${Build.VERSION.SDK_INT})"
        "network" -> network(context)
        "uptime" -> SystemClock.elapsedRealtime().let { val m = it / 60000; "Up ${m / 1440} days, ${m % 1440 / 60} hours, ${m % 60} minutes" }
        "apps" -> {
            val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
            "${context.packageManager.queryIntentActivities(launcher, 0).map { it.activityInfo.packageName }.toSet().size} apps you can open"
        }
        "status" -> listOf(ram(context), storage(), battery(context)).joinToString("\n")
        else -> "That isn't a phone command."
    }

    private fun ram(context: Context): String {
        val memory = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
        val used = memory.totalMem - memory.availMem
        return "Memory: ${gb(used)} of ${gb(memory.totalMem)} in use (${100 * used / memory.totalMem}%)"
    }

    private fun storage(): String {
        val space = StatFs(Environment.getDataDirectory().path)
        val used = space.totalBytes - space.availableBytes
        return "Storage: ${gb(used)} of ${gb(space.totalBytes)} used (${100 * used / space.totalBytes}%), ${gb(space.availableBytes)} free"
    }

    private fun battery(context: Context): String {
        val status = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return "Battery: unknown"
        val level = status.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) * 100 / status.getIntExtra(BatteryManager.EXTRA_SCALE, 100).coerceAtLeast(1)
        val plugged = status.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0
        val temp = status.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1)
        return "Battery $level%, ${if (plugged) "charging" else "not charging"}" + (if (temp > 0) ", ${temp / 10.0}°C" else "")
    }

    private fun network(context: Context): String {
        val manager = context.getSystemService(ConnectivityManager::class.java)
        val caps = manager.getNetworkCapabilities(manager.activeNetwork)
        val kind = when {
            caps == null -> "No connection"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "Wi-Fi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "Mobile data"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "VPN"
            else -> "Connected"
        }
        val addresses = NetworkInterface.getNetworkInterfaces()?.toList().orEmpty().filter { it.isUp && !it.isLoopback }
            .flatMap { n -> n.inetAddresses.toList().filter { it.address.size == 4 }.map { "${n.name}: ${it.hostAddress}" } }
        return (listOf(kind) + addresses).joinToString("\n")
    }

    /** Android doesn't let apps read the processor's use directly, so it's an estimate from how fast the cores are running. */
    private fun load(): Int? = try {
        val cores = Runtime.getRuntime().availableProcessors()
        var now = 0L; var most = 0L
        for (i in 0 until cores) {
            now += java.io.File("/sys/devices/system/cpu/cpu$i/cpufreq/scaling_cur_freq").readText().trim().toLong()
            most += java.io.File("/sys/devices/system/cpu/cpu$i/cpufreq/cpuinfo_max_freq").readText().trim().toLong()
        }
        if (most > 0) (100 * now / most).toInt() else null
    } catch (_: Exception) { null }
}
