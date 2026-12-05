package org.streamofworship.android.core.serve

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap

internal const val ServePort = 8090

/** Resolves a render job id to a verified Lyrics Video file; null when this device cannot serve it. */
internal typealias VideoResolver = suspend (String) -> File?

private const val Backlog = 8
private const val HeaderLimit = 8 * 1024
private const val HeaderTimeoutMillis = 5_000
private const val BufferSize = 64 * 1024
private const val HandlerParallelism = 8
private const val ContentType = "video/mp4"
private const val Route = "/video/"

/**
 * Minimal render-job-keyed HTTP server for the Cast receiver: `GET|HEAD /video/<renderJobId>`.
 *
 * Concurrent by design — a receiver that opens several range requests at once, or that stalls on
 * one body while asking for another, is never head-of-line blocked. Nothing is logged so ids and
 * paths never reach logcat. Single use: the owning service creates a new instance per start.
 */
internal class ArtifactServer(
    private val port: Int = ServePort,
    private val resolve: VideoResolver,
) {
    private val acceptScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val handlers = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(HandlerParallelism))
    private val sockets = Collections.newSetFromMap(ConcurrentHashMap<Socket, Boolean>())

    @Volatile
    private var listener: ServerSocket? = null

    @Volatile
    private var closed = false

    /** The port actually bound; the requested port, or the ephemeral one when [port] is 0. */
    val boundPort: Int get() = listener?.localPort ?: 0

    /** Binds the wildcard address so any receiver on the LAN can reach it. */
    fun start() {
        check(listener == null) { "ArtifactServer is single-use." }
        val socket = ServerSocket(port, Backlog)
        listener = socket
        acceptScope.launch {
            while (!closed) {
                val client =
                    try {
                        socket.accept()
                    } catch (_: IOException) {
                        if (closed) break else continue
                    }
                sockets += client
                handlers.launch {
                    try {
                        handle(client)
                    } catch (_: Throwable) {
                        // The receiver hung up mid-request; this request ends here.
                    } finally {
                        sockets -= client
                        runCatching { client.close() }
                    }
                }
            }
        }
    }

    /** Idempotent: releases the port and drops every in-flight connection. */
    fun close() {
        closed = true
        listener?.let { runCatching { it.close() } }
        listener = null
        sockets.toList().forEach { runCatching { it.close() } }
        sockets.clear()
        handlers.cancel()
        acceptScope.cancel()
    }

    private suspend fun handle(client: Socket) {
        val output = client.getOutputStream()
        client.soTimeout = HeaderTimeoutMillis
        val head = readHead(client.getInputStream())
        // No timeout after the head: a slow receiver is never cut off mid-body.
        client.soTimeout = 0
        if (head == null) {
            writeHead(output, Found, listOf("Content-Length: 0"))
            return
        }
        val lines = head.split("\r\n")
        val request = lines.firstOrNull()?.split(" ").orEmpty()
        val method = request.getOrNull(0)?.uppercase()
        val target = request.getOrNull(1)
        val id = routeId(target)
        if (id == null) {
            writeHead(output, Found, listOf("Content-Length: 0"))
            return
        }
        if (method != "GET" && method != "HEAD") {
            writeHead(output, MethodNotAllowed, listOf("Allow: GET, HEAD", "Content-Length: 0"))
            return
        }
        val file = runCatching { resolve(id) }.getOrNull()
        val total = if (file != null && file.isFile) file.length() else 0L
        if (file == null || total <= 0) {
            writeHead(output, Found, listOf("Content-Length: 0"))
            return
        }
        if (method == "HEAD") {
            writeHead(output, Ok, okHeaders(total))
            return
        }
        val spec = lines.drop(1).firstOrNull { headerName(it).equals("Range", ignoreCase = true) }?.let(::headerValue)
        if (spec == null || spec.isBlank()) {
            writeHead(output, Ok, okHeaders(total))
            writeBody(file, output, 0L, total - 1)
            return
        }
        val range = parseRange(spec.trim(), total)
        if (range == null) {
            writeHead(output, RangeNotSatisfiable, listOf("Content-Range: bytes */$total", "Content-Length: 0"))
            return
        }
        val (start, end) = range
        writeHead(
            output,
            Partial,
            listOf(
                "Content-Type: $ContentType",
                "Content-Length: ${end - start + 1}",
                "Content-Range: bytes $start-$end/$total",
                "Accept-Ranges: bytes",
            ),
        )
        writeBody(file, output, start, end)
    }

    /** `/video/<id>` with no query, no fragment, and no extra path segment; the id is decoded once. */
    private fun routeId(target: String?): String? {
        if (target == null || '?' in target || '#' in target) return null
        if (!target.startsWith(Route)) return null
        val raw = target.removePrefix(Route)
        if (raw.isEmpty() || '/' in raw) return null
        val id = runCatching { URLDecoder.decode(raw, "UTF-8") }.getOrNull() ?: return null
        return id.takeIf { it.isNotEmpty() && '/' !in it }
    }

    /** `bytes=<start>-<end>` or `bytes=<start>-`; anything else (including `bytes=-N`) is null. */
    private fun parseRange(spec: String, total: Long): Pair<Long, Long>? {
        if (!spec.startsWith("bytes=")) return null
        val value = spec.removePrefix("bytes=")
        if (',' in value) return null
        val dash = value.indexOf('-')
        if (dash <= 0) return null
        val start = value.substring(0, dash).toLongOrNull() ?: return null
        if (start < 0 || start >= total) return null
        val last = value.substring(dash + 1)
        if (last.isEmpty()) return start to total - 1
        val requested = last.toLongOrNull() ?: return null
        if (requested < start) return null
        return start to minOf(requested, total - 1)
    }

    private fun okHeaders(total: Long): List<String> =
        listOf("Content-Type: $ContentType", "Content-Length: $total", "Accept-Ranges: bytes")

    private fun writeHead(output: OutputStream, statusLine: String, headers: List<String>) {
        val text =
            buildString {
                append(statusLine).append("\r\n")
                headers.forEach { append(it).append("\r\n") }
                append("Connection: close\r\n\r\n")
            }
        output.write(text.toByteArray(Charsets.US_ASCII))
        output.flush()
    }

    private fun writeBody(file: File, output: OutputStream, start: Long, end: Long) {
        val buffer = ByteArray(BufferSize)
        var remaining = end - start + 1
        FileInputStream(file).use { input ->
            input.channel.position(start)
            while (remaining > 0) {
                val read = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                if (read <= 0) break
                output.write(buffer, 0, read)
                remaining -= read
            }
        }
        output.flush()
    }

    private fun readHead(input: InputStream): String? {
        val bytes = ByteArrayOutputStream(HeaderLimit.coerceAtMost(1024))
        var state = 0
        while (state < 4) {
            val next = input.read()
            if (next < 0) return null
            bytes.write(next)
            if (bytes.size() > HeaderLimit) return null
            state =
                when (next) {
                    '\r'.code -> if (state == 0 || state == 2) state + 1 else 1
                    '\n'.code -> if (state == 1 || state == 3) state + 1 else 0
                    else -> 0
                }
        }
        return bytes.toString("ISO-8859-1")
    }

    private fun headerName(line: String): String = line.substringBefore(':').trim()

    private fun headerValue(line: String): String = line.substringAfter(':', "").trim()

    private companion object {
        const val Ok = "HTTP/1.1 200 OK"
        const val Partial = "HTTP/1.1 206 Partial Content"
        const val Found = "HTTP/1.1 404 Not Found"
        const val MethodNotAllowed = "HTTP/1.1 405 Method Not Allowed"
        const val RangeNotSatisfiable = "HTTP/1.1 416 Range Not Satisfiable"
    }
}
