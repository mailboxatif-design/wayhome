package com.wayhome.child

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/**
 * Runs in the background (with a visible notification) while the child is paired:
 * collects GPS points, sends them to the server (or keeps them while offline),
 * and fetches new messages from the parents.
 */
class TrackingService : Service(), LocationListener {

    companion object {
        const val ACTION_SYNC_NOW = "sync_now"
        const val ACTION_FAST_ON = "fast_on"
        const val ACTION_FAST_OFF = "fast_off"
        const val ACTION_STOP = "stop"
        private const val CH_TRACK = "tracking"
        private const val CH_MSG = "messages"
        private const val NOTIF_ID = 101
        @Volatile var running = false
        @Volatile var uiVisible = false

        fun start(ctx: Context, action: String? = null) {
            val i = Intent(ctx, TrackingService::class.java).setAction(action)
            try {
                ctx.startForegroundService(i)
            } catch (e: Exception) {
                // e.g. Android blocks starting from the background; it will start next time the app opens
                Store.lastError = "Could not start background sharing: ${e.message}"
            }
        }

        fun hasFineLocation(ctx: Context) =
            ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
                ctx.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED
    }

    private val handler = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private lateinit var lm: LocationManager
    private var lastQueued: Location? = null
    private var lastMoveAt = 0L
    private var listening = false
    @Volatile private var syncing = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        Store.init(this)
        lm = getSystemService(LOCATION_SERVICE) as LocationManager
        createChannels()
        try {
            goForeground("Sharing location with family")
            running = true
        } catch (e: Exception) {
            // Android refuses (e.g. only "while using the app" permission after a restart). Wait for the app to be opened.
            Store.lastError = "Open WayHome once so it can share your location"
            foregroundFailed = true
        }
    }

    private var foregroundFailed = false

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (foregroundFailed || !Store.paired || intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        when (intent?.action) {
            ACTION_FAST_ON -> uiVisible = true
            ACTION_FAST_OFF -> uiVisible = false
        }
        startLocation()
        scheduleSync(if (intent?.action == ACTION_FAST_OFF) 30_000 else 0)
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        handler.removeCallbacksAndMessages(null)
        try { lm.removeUpdates(this) } catch (_: Exception) {}
        io.shutdown()
        super.onDestroy()
    }

    // ---------------- location ----------------
    /** All location sources this phone has: GPS (precise, slow indoors), network + fused (fast, Wi-Fi/towers). */
    private fun providers(): List<String> {
        val all = lm.allProviders
        val wanted = mutableListOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
        if (Build.VERSION.SDK_INT >= 31) wanted.add(LocationManager.FUSED_PROVIDER)
        return wanted.filter { all.contains(it) }
    }

    private fun startLocation() {
        if (listening || !hasFineLocation(this)) return
        try {
            for (p in providers()) lm.requestLocationUpdates(p, 15_000L, 10f, this, Looper.getMainLooper())
            // 1) instant: the last place the phone already knows (any app may have found it)
            providers().mapNotNull { p -> try { lm.getLastKnownLocation(p) } catch (_: SecurityException) { null } }
                .filter { System.currentTimeMillis() - it.time < 10 * 60_000 }
                .minByOrNull { if (it.hasAccuracy()) it.accuracy else 9999f }
                ?.let { onLocationChanged(it) }
            // 2) fast fresh fix from Wi-Fi / mobile towers, without waiting for GPS satellites
            if (Build.VERSION.SDK_INT >= 30) {
                for (p in providers().filter { it != LocationManager.GPS_PROVIDER }) {
                    lm.getCurrentLocation(p, null, mainExecutor) { loc -> if (loc != null) onLocationChanged(loc) }
                }
            }
            listening = true
        } catch (e: SecurityException) {
            Store.lastError = "Location permission is off"
        }
    }

    private var sentFirstFix = false

    override fun onLocationChanged(loc: Location) {
        val prev = lastQueued
        // Accept a rough first position (up to 2 km) so parents see something at once; after that only good fixes.
        val limit = if (prev == null) 2000f else 250f
        if (loc.hasAccuracy() && loc.accuracy > limit) return
        if (forceNextFix) {
            forceNextFix = false  // parent asked for a fresh position: send it even if the child hasn't moved
        } else if (prev != null && prev.hasAccuracy() && prev.accuracy > 250 && (!loc.hasAccuracy() || loc.accuracy < prev.accuracy)) {
            // the first position was rough and this one is better: always take it
        } else if (prev != null) {
            val moved = prev.distanceTo(loc)
            val secs = (loc.time - prev.time) / 1000
            if (moved < 15 && secs < 90) return            // nothing new, save battery and data
            if (loc.hasAccuracy() && prev.hasAccuracy() && loc.accuracy > prev.accuracy * 2 && secs < 30) return
            if (moved > 40) {
                val wasStill = System.currentTimeMillis() - lastMoveAt >= 3 * 60_000
                lastMoveAt = System.currentTimeMillis()
                if (wasStill) syncSoon()  // just started moving (e.g. left school): tell parents now, not in 4 minutes
            }
        }
        lastQueued = loc
        Store.enqueue(JSONObject().apply {
            put("lat", loc.latitude)
            put("lon", loc.longitude)
            if (loc.hasAccuracy()) put("acc", loc.accuracy.toDouble())
            put("battery", battery())
            put("t", System.currentTimeMillis())
        })
        // Send the first position (and the first good one after a rough one) right away instead of waiting minutes
        if (!sentFirstFix || System.currentTimeMillis() < fastUntil || (prev != null && prev.hasAccuracy() && prev.accuracy > 250)) {
            sentFirstFix = true
            syncSoon()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
    override fun onProviderEnabled(provider: String) {}
    override fun onProviderDisabled(provider: String) {}

    private fun battery(): Int =
        (getSystemService(BATTERY_SERVICE) as BatteryManager).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)

    // ---------------- sync ----------------
    private val syncTask = Runnable { syncNow() }

    private fun scheduleSync(delayMs: Long) {
        handler.removeCallbacks(syncTask)
        handler.postDelayed(syncTask, delayMs)
    }

    private fun nextInterval(): Long = when {
        uiVisible -> 8_000L                                              // screen open: chat feels live
        System.currentTimeMillis() < fastUntil -> 10_000L                // parent pressed Refresh
        !Store.approved -> 20_000L                                       // waiting for the parent to approve
        System.currentTimeMillis() - lastMoveAt < 3 * 60_000 -> 45_000L  // moving
        else -> 120_000L                                                 // sitting still
    }

    @Volatile private var fastUntil = 0L
    @Volatile private var forceNextFix = false

    /** Parent pressed Refresh: take a fresh position now (even if the child hasn't moved) and report quickly. */
    private fun onLocateRequest(seconds: Int) {
        val wasFast = System.currentTimeMillis() < fastUntil
        fastUntil = System.currentTimeMillis() + seconds * 1000L
        if (wasFast || !hasFineLocation(this)) return
        forceNextFix = true
        handler.post {
            try {
                if (Build.VERSION.SDK_INT >= 30) {
                    for (p in providers()) lm.getCurrentLocation(p, null, mainExecutor) { loc -> if (loc != null) onLocationChanged(loc) }
                } else {
                    providers().mapNotNull { p -> try { lm.getLastKnownLocation(p) } catch (_: SecurityException) { null } }
                        .maxByOrNull { it.time }?.let { onLocationChanged(it) }
                }
            } catch (_: SecurityException) {}
        }
    }

    /** Set when something must be sent soon (first fix, approval just given, more cached points). */
    @Volatile private var urgent = false

    private fun syncSoon() {
        urgent = true
        handler.post { if (!syncing) scheduleSync(1_500) }  // if a sync is running, it re-syncs right after
    }

    private fun syncNow() {
        if (!listening) startLocation()
        if (syncing) { urgent = true; return }
        syncing = true
        urgent = false
        io.execute {
            try { doSync() } finally {
                syncing = false
                handler.post {
                    if (!Store.paired) stopSelf()
                    else scheduleSync(if (urgent) 1_500 else nextInterval())
                }
            }
        }
    }

    private fun doSync() {
        // 1. send any waiting messages (quick replies, SOS, chat)
        val out = Store.outbox()
        var sent = 0
        for (i in 0 until out.length()) {
            val r = Api.post("/api/device/message", out.getJSONObject(i))
            if (r.ok || r.code in 400..499 && r.code != 401) sent++ else break
        }
        if (sent > 0) Store.dropOutbox(sent)

        // 2. send locations and get status + new messages
        val q = Store.queue()
        val n = minOf(q.length(), 500)
        val batch = JSONArray().also { b -> for (i in 0 until n) b.put(q.get(i)) }
        val body = JSONObject().put("pings", batch).put("battery", battery()).put("after_msg_id", Store.lastMsgId)
        val r = Api.post("/api/device/sync", body)
        if (r.code == 401) {
            Store.removed = true
            Store.token = null
            Store.changed()
            return
        }
        if (!r.ok) {
            Store.lastError = r.error
            Store.changed()
            return
        }
        val wasApproved = Store.approved
        val approved = r.body.optBoolean("approved")
        // The server only stores locations after approval, so keep them on the phone until then
        if (n > 0 && approved) Store.dropQueued(n)
        Store.lastSyncOk = System.currentTimeMillis()
        Store.lastError = ""
        Store.approved = approved
        val locate = r.body.optInt("locate_s", 0)
        if (locate > 0) onLocateRequest(locate)
        if (approved && !wasApproved && Store.queue().length() > 0) urgent = true  // just approved: send position now
        Store.name = r.body.optString("name", Store.name)
        Store.family = r.body.optString("family", Store.family)
        r.body.optJSONObject("status")?.let { Store.status = it.toString(); updateNotification(it) }
        val msgs = r.body.optJSONArray("messages") ?: JSONArray()
        if (msgs.length() > 0) {
            Store.addMessages(msgs)
            Store.lastMsgId = msgs.getJSONObject(msgs.length() - 1).optInt("id", Store.lastMsgId)
            for (i in 0 until msgs.length()) {
                val m = msgs.getJSONObject(i)
                if (m.optString("sender") == "parent" && !uiVisible) notifyMessage(m)
            }
        }
        Store.changed()
        if (approved && q.length() > n) urgent = true  // more cached points to send
    }

    // ---------------- notifications ----------------
    private fun createChannels() {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_TRACK, "Location sharing", NotificationManager.IMPORTANCE_LOW).apply {
            description = "Shows while WayHome shares your location with your family"
        })
        nm.createNotificationChannel(NotificationChannel(CH_MSG, "Messages from family", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "Messages from your parents"
            enableVibration(true)
        })
    }

    private fun openAppIntent(tab: String = "home"): PendingIntent {
        val i = Intent(this, MainActivity::class.java).putExtra("tab", tab)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        return PendingIntent.getActivity(this, tab.hashCode(), i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun trackingNotification(text: String): Notification =
        Notification.Builder(this, CH_TRACK)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("WayHome · Sharing location with family")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(openAppIntent())
            .build()

    private fun goForeground(text: String) {
        val n = trackingNotification(text)
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
        else startForeground(NOTIF_ID, n)
    }

    private fun updateNotification(st: JSONObject) {
        val text = when (st.optString("state")) {
            "transit" -> st.optJSONObject("trip")?.let { t ->
                "On the way to ${t.optString("to")} · about ${(t.optInt("eta_s") / 60.0).roundToInt().coerceAtLeast(1)} min"
            } ?: "Out and about"
            "home", "school", "place" -> "At ${st.optString("place")}"
            "pending" -> "Waiting for your parent to approve"
            else -> "Sharing location with family"
        }
        getSystemService(NotificationManager::class.java).notify(NOTIF_ID, trackingNotification(text))
    }

    private fun notifyMessage(m: JSONObject) {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val title = if (m.optBoolean("broadcast")) "📣 Family (to all)" else "💬 ${Store.family.ifEmpty { "Family" }}"
        val n = Notification.Builder(this, CH_MSG)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(m.optString("text"))
            .setStyle(Notification.BigTextStyle().bigText(m.optString("text")))
            .setAutoCancel(true)
            .setContentIntent(openAppIntent("chat"))
            .build()
        getSystemService(NotificationManager::class.java).notify(1000 + m.optInt("id") % 100000, n)
    }
}
