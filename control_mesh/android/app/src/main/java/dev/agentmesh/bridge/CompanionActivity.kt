package dev.agentmesh.bridge

import dev.sharedcanvas.phone.R

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/** Minimal mobile shell with an always-visible global STOP control. */
class CompanionActivity : Activity() {
    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_companion)
        val host = findViewById<EditText>(R.id.host_url)
        val pairingKey = findViewById<EditText>(R.id.pairing_key)
        val status = findViewById<TextView>(R.id.status)
        val stop = findViewById<Button>(R.id.stop_button)
        stop.setOnClickListener {
            val baseUrl = host.text.toString().trim().trimEnd('/')
            val key = pairingKey.text.toString().trim()
            if (!baseUrl.startsWith("https://") || key.length < 12) {
                status.text = "Enter an HTTPS host and a pairing key of at least 12 characters."
                return@setOnClickListener
            }
            stop.isEnabled = false
            status.text = "Sending emergency STOP…"
            io.execute {
                val result = runCatching {
                    val paired = postJson(baseUrl, "/api/mobile/pair", JSONObject().put("pairing_key", key).toString())
                    val session = JSONObject(paired).getString("access_token")
                    postJson(baseUrl, "/api/stop", "{}", session)
                    "STOP sent. Inference and queued actions were cancelled."
                }.getOrElse { "STOP failed: ${it.message ?: "host unavailable"}" }
                main.post { status.text = result; stop.isEnabled = true }
            }
        }
    }

    override fun onDestroy() {
        io.shutdownNow()
        super.onDestroy()
    }

    private fun postJson(baseUrl: String, path: String, body: String, bearer: String? = null): String {
        val connection = (URL("$baseUrl$path").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 3000
            readTimeout = 5000
            setRequestProperty("Content-Type", "application/json")
            if (bearer != null) setRequestProperty("Authorization", "Bearer $bearer")
            doOutput = true
        }
        connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
        val code = connection.responseCode
        val stream = if (code in 200..299) connection.inputStream else connection.errorStream
        val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
        connection.disconnect()
        if (code !in 200..299) {
            val detail = runCatching { JSONObject(response).optString("detail") }.getOrDefault("")
            error(detail.ifBlank { "Host returned HTTP $code" })
        }
        return response
    }
}
