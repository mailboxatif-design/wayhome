package com.wayhome.child

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONObject

class MainActivity : Activity() {
    private lateinit var web: WebView
    private var pageReady = false
    private val onChange: () -> Unit = { pushState() }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Store.init(this)
        web = WebView(this)
        web.setBackgroundColor(0xFF1E3A8A.toInt())
        setContentView(web)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.settings.textZoom = 100
        web.addJavascriptInterface(Bridge(), "WH")
        web.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(m: ConsoleMessage): Boolean {
                Log.i("WayHomeJS", "${m.messageLevel()} ${m.message()} @${m.lineNumber()}")
                return true
            }
        }
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String) {
                pageReady = true
                view.setBackgroundColor(0xFFEEF2F7.toInt())
                pushState()
                intent?.getStringExtra("tab")?.let { js("showTab('$it')") }
            }
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                if (req.url.scheme == "file") return false
                try { startActivity(Intent(Intent.ACTION_VIEW, req.url)) } catch (_: Exception) {}
                return true
            }
        }
        web.loadUrl("file:///android_asset/ui.html")
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        intent.getStringExtra("tab")?.let { js("showTab('$it')") }
    }

    override fun onResume() {
        super.onResume()
        Store.listen(onChange)
        TrackingService.uiVisible = true
        if (Store.paired && TrackingService.hasFineLocation(this)) TrackingService.start(this, TrackingService.ACTION_FAST_ON)
        pushState()
    }

    override fun onPause() {
        Store.unlisten(onChange)
        TrackingService.uiVisible = false
        if (Store.paired && TrackingService.running) TrackingService.start(this, TrackingService.ACTION_FAST_OFF)
        super.onPause()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        web.evaluateJavascript("goBack()") { handled -> if (handled != "true") moveTaskToBack(true) }
    }

    private fun js(code: String) = runOnUiThread { web.evaluateJavascript(code, null) }

    private fun granted(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun permState(): JSONObject {
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        val lm = getSystemService(LOCATION_SERVICE) as android.location.LocationManager
        return JSONObject()
            .put("locationOn", lm.isLocationEnabled)
            .put("location", granted(Manifest.permission.ACCESS_FINE_LOCATION))
            .put("background", Build.VERSION.SDK_INT < 29 || granted(Manifest.permission.ACCESS_BACKGROUND_LOCATION))
            .put("notifications", Build.VERSION.SDK_INT < 33 || granted(Manifest.permission.POST_NOTIFICATIONS))
            .put("battery", pm.isIgnoringBatteryOptimizations(packageName))
    }

    private fun pushState() {
        val s = JSONObject()
            .put("paired", Store.paired).put("approved", Store.approved).put("removed", Store.removed)
            .put("name", Store.name).put("family", Store.family).put("server", Store.server)
            .put("status", JSONObject(Store.status)).put("messages", Store.messages()).put("outbox", Store.outbox())
            .put("queued", Store.queue().length()).put("lastSyncOk", Store.lastSyncOk).put("lastError", Store.lastError)
            .put("running", TrackingService.running).put("perms", permState())
        js("onState(${JSONObject.quote(s.toString())})")
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (Store.paired && TrackingService.hasFineLocation(this)) TrackingService.start(this, TrackingService.ACTION_FAST_ON)
        pushState()
    }

    private fun openAppSettings() {
        try {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
        } catch (_: Exception) {}
    }

    inner class Bridge {
        @JavascriptInterface
        fun refresh() = pushState()

        @JavascriptInterface
        fun pair(server: String, code: String, name: String) {
            Thread {
                val srv = server.trim().ifEmpty { BuildConfig.DEFAULT_SERVER }.let {
                    if (it.startsWith("http://") || it.startsWith("https://")) it else "https://$it"
                }.trimEnd('/')
                val r = Api.post("/api/device/pair", JSONObject().put("code", code).put("name", name.trim()), token = null, server = srv)
                if (r.ok) {
                    Store.reset()
                    Store.server = srv
                    Store.token = r.body.getString("token")
                    Store.name = name.trim()
                    Store.family = r.body.optString("family")
                    js("onPairResult(true, '')")
                    if (TrackingService.hasFineLocation(this@MainActivity)) TrackingService.start(this@MainActivity, TrackingService.ACTION_FAST_ON)
                } else {
                    js("onPairResult(false, ${JSONObject.quote(r.error)})")
                }
                pushState()
            }.start()
        }

        @JavascriptInterface
        fun askLocation() = runOnUiThread {
            requestPermissions(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION), 1)
        }

        @JavascriptInterface
        fun askBackground() = runOnUiThread {
            // Android 11+ opens the location settings page where the child picks "Allow all the time"
            if (Build.VERSION.SDK_INT >= 29) requestPermissions(arrayOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION), 2)
        }

        @JavascriptInterface
        fun askNotifications() = runOnUiThread {
            if (Build.VERSION.SDK_INT >= 33) requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 3)
        }

        @SuppressLint("BatteryLife")
        @JavascriptInterface
        fun askBattery() = runOnUiThread {
            try {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            } catch (_: Exception) {
                try { startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) } catch (_: Exception) {}
            }
        }

        @JavascriptInterface
        fun openSettings() = runOnUiThread { openAppSettings() }

        @JavascriptInterface
        fun openLocationSettings() = runOnUiThread {
            try { startActivity(Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS)) } catch (_: Exception) {}
        }

        @JavascriptInterface
        fun startSharing() = runOnUiThread {
            if (Store.paired && TrackingService.hasFineLocation(this@MainActivity)) TrackingService.start(this@MainActivity, TrackingService.ACTION_FAST_ON)
            pushState()
        }

        @JavascriptInterface
        fun send(text: String, kind: String) {
            val t = text.trim()
            if (t.isEmpty()) return
            Store.addOutbox(JSONObject().put("text", t).put("kind", kind).put("local_at", System.currentTimeMillis()))
            TrackingService.start(this@MainActivity, TrackingService.ACTION_SYNC_NOW)
        }

        @JavascriptInterface
        fun unpair() {
            Thread {
                Api.post("/api/device/unpair", JSONObject(), timeoutMs = 8000)
                stopService(Intent(this@MainActivity, TrackingService::class.java))
                Store.reset()
                pushState()
            }.start()
        }

        @JavascriptInterface
        fun pairAgain() {
            Store.reset()
            pushState()
        }
    }
}
