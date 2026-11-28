package com.wayhome.child

import android.content.Context
import android.content.SharedPreferences
import android.os.Handler
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject

/** Everything the app remembers on the phone. Thread-safe; notifies the screen when it changes. */
object Store {
    private lateinit var prefs: SharedPreferences
    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableListOf<() -> Unit>()
    private const val MAX_QUEUE = 3000
    private const val MAX_MSGS = 200

    fun init(ctx: Context) {
        if (!::prefs.isInitialized) prefs = ctx.applicationContext.getSharedPreferences("wayhome", Context.MODE_PRIVATE)
    }

    var server: String
        get() = prefs.getString("server", BuildConfig.DEFAULT_SERVER) ?: BuildConfig.DEFAULT_SERVER
        set(v) = prefs.edit().putString("server", v).apply()
    var token: String?
        get() = prefs.getString("token", null)
        set(v) = prefs.edit().putString("token", v).apply()
    var name: String
        get() = prefs.getString("name", "") ?: ""
        set(v) = prefs.edit().putString("name", v).apply()
    var family: String
        get() = prefs.getString("family", "") ?: ""
        set(v) = prefs.edit().putString("family", v).apply()
    var approved: Boolean
        get() = prefs.getBoolean("approved", false)
        set(v) = prefs.edit().putBoolean("approved", v).apply()
    var removed: Boolean
        get() = prefs.getBoolean("removed", false)
        set(v) = prefs.edit().putBoolean("removed", v).apply()
    var lastMsgId: Int
        get() = prefs.getInt("lastMsgId", 0)
        set(v) = prefs.edit().putInt("lastMsgId", v).apply()
    var status: String
        get() = prefs.getString("status", "{}") ?: "{}"
        set(v) = prefs.edit().putString("status", v).apply()
    var lastSyncOk: Long
        get() = prefs.getLong("lastSyncOk", 0)
        set(v) = prefs.edit().putLong("lastSyncOk", v).apply()
    var lastError: String
        get() = prefs.getString("lastError", "") ?: ""
        set(v) = prefs.edit().putString("lastError", v).apply()

    val paired get() = token != null

    // ---- location queue (kept while offline) ----
    @Synchronized fun queue(): JSONArray = JSONArray(prefs.getString("queue", "[]"))

    @Synchronized fun enqueue(p: JSONObject) {
        val q = queue()
        q.put(p)
        val trimmed = if (q.length() > MAX_QUEUE) JSONArray().also { n -> for (i in q.length() - MAX_QUEUE until q.length()) n.put(q.get(i)) } else q
        prefs.edit().putString("queue", trimmed.toString()).apply()
    }

    /** Remove the first [n] items after they were sent successfully. */
    @Synchronized fun dropQueued(n: Int) {
        val q = queue()
        val rest = JSONArray()
        for (i in n until q.length()) rest.put(q.get(i))
        prefs.edit().putString("queue", rest.toString()).apply()
    }

    // ---- outgoing messages (kept until delivered) ----
    @Synchronized fun outbox(): JSONArray = JSONArray(prefs.getString("outbox", "[]"))

    @Synchronized fun addOutbox(m: JSONObject) {
        val o = outbox(); o.put(m)
        prefs.edit().putString("outbox", o.toString()).apply()
        changed()
    }

    @Synchronized fun dropOutbox(n: Int) {
        val o = outbox()
        val rest = JSONArray()
        for (i in n until o.length()) rest.put(o.get(i))
        prefs.edit().putString("outbox", rest.toString()).apply()
    }

    // ---- received messages ----
    @Synchronized fun messages(): JSONArray = JSONArray(prefs.getString("messages", "[]"))

    @Synchronized fun addMessages(new: JSONArray) {
        if (new.length() == 0) return
        val all = messages()
        for (i in 0 until new.length()) all.put(new.getJSONObject(i))
        val start = maxOf(0, all.length() - MAX_MSGS)
        val keep = JSONArray()
        for (i in start until all.length()) keep.put(all.get(i))
        prefs.edit().putString("messages", keep.toString()).apply()
    }

    fun reset() {
        val server = server
        prefs.edit().clear().apply()
        this.server = server
        changed()
    }

    // ---- change notifications for the screen ----
    fun listen(l: () -> Unit) = synchronized(listeners) { listeners.add(l) }
    fun unlisten(l: () -> Unit) = synchronized(listeners) { listeners.remove(l) }
    fun changed() {
        val copy = synchronized(listeners) { listeners.toList() }
        main.post { copy.forEach { it() } }
    }
}
