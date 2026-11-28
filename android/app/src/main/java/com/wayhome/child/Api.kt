package com.wayhome.child

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Small HTTP helper. Returns (status code, JSON body). Code 0 = no connection. */
object Api {
    data class Result(val code: Int, val body: JSONObject) {
        val ok get() = code in 200..299
        val error: String
            get() = when {
                code == 0 -> "No internet connection"
                body.optString("detail").isNotEmpty() -> body.optString("detail")
                else -> "Server problem ($code). Please try again."
            }
    }

    fun post(path: String, json: JSONObject, token: String? = Store.token, server: String = Store.server,
             timeoutMs: Int = 20000): Result {
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(server.trimEnd('/') + path).openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Accept", "application/json")
                if (token != null) setRequestProperty("X-Device-Token", token)
            }
            conn.outputStream.use { it.write(json.toString().toByteArray(Charsets.UTF_8)) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            val body = try { JSONObject(text) } catch (e: Exception) { JSONObject() }
            Result(code, body)
        } catch (e: IOException) {
            Result(0, JSONObject())
        } catch (e: Exception) {
            Result(0, JSONObject().put("detail", e.message ?: "Error"))
        } finally {
            conn?.disconnect()
        }
    }
}
