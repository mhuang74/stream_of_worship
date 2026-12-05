package org.streamofworship.android.core.serve

import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.net.Socket

class ArtifactServerTest {
    @get:Rule
    val temporaryFolder = TemporaryFolder()

    private val small = ByteArray(10) { it.toByte() }
    private val bigSize = 8 * 1024 * 1024

    private lateinit var smallFile: File
    private lateinit var bigFile: File
    private lateinit var server: ArtifactServer

    @After
    fun stop() {
        if (::server.isInitialized) server.close()
    }

    @Test
    fun `a known render job is served in full`() {
        start()

        val response = call("GET /video/job-1 HTTP/1.1")

        assertEquals("HTTP/1.1 200 OK", response.status)
        assertEquals("video/mp4", response.headers["content-type"])
        assertEquals("10", response.headers["content-length"])
        assertEquals("bytes", response.headers["accept-ranges"])
        assertArrayEquals(small, response.body)
    }

    @Test
    fun `head answers headers only`() {
        start()

        val response = call("HEAD /video/job-1 HTTP/1.1")

        assertEquals("HTTP/1.1 200 OK", response.status)
        assertEquals("10", response.headers["content-length"])
        assertEquals(0, response.body.size)
    }

    @Test
    fun `a closed range is answered with 206`() {
        start()

        val response = call("GET /video/job-1 HTTP/1.1", listOf("Range: bytes=2-5"))

        assertEquals("HTTP/1.1 206 Partial Content", response.status)
        assertEquals("bytes 2-5/10", response.headers["content-range"])
        assertEquals("4", response.headers["content-length"])
        assertArrayEquals(small.copyOfRange(2, 6), response.body)
    }

    @Test
    fun `an open range runs to the last byte`() {
        start()

        val response = call("GET /video/job-1 HTTP/1.1", listOf("Range: bytes=6-"))

        assertEquals("HTTP/1.1 206 Partial Content", response.status)
        assertEquals("bytes 6-9/10", response.headers["content-range"])
        assertArrayEquals(small.copyOfRange(6, 10), response.body)
    }

    @Test
    fun `an unknown render job is 404`() {
        start()

        val response = call("GET /video/missing HTTP/1.1")

        assertEquals("HTTP/1.1 404 Not Found", response.status)
        assertEquals("0", response.headers["content-length"])
        assertEquals(0, response.body.size)
    }

    @Test
    fun `an unsupported method is 405`() {
        start()

        val response = call("POST /video/job-1 HTTP/1.1")

        assertEquals("HTTP/1.1 405 Method Not Allowed", response.status)
        assertEquals("GET, HEAD", response.headers["allow"])
    }

    @Test
    fun `an unsatisfiable or malformed range is 416`() {
        start()

        listOf("bytes=20-30", "bytes=abc", "bytes=0-1,3-4", "bytes=-500").forEach { range ->
            val response = call("GET /video/job-1 HTTP/1.1", listOf("Range: $range"))

            assertEquals(range, "HTTP/1.1 416 Range Not Satisfiable", response.status)
            assertEquals(range, "bytes */10", response.headers["content-range"])
        }
    }

    @Test
    fun `malformed paths are 404`() {
        start()

        listOf("/video/", "/video/a/b", "/video/job-1?x=1", "/video/job%ZZ", "/other/job-1").forEach { path ->
            assertEquals(path, "HTTP/1.1 404 Not Found", call("GET $path HTTP/1.1").status)
        }
    }

    @Test
    fun `the id is decoded once`() {
        start()

        val response = call("GET /video/job%2D1 HTTP/1.1")

        assertEquals("HTTP/1.1 200 OK", response.status)
        assertEquals("10", response.headers["content-length"])
    }

    @Test
    fun `a stalled body does not block another receiver`() {
        start()

        Socket("127.0.0.1", server.boundPort).use { first ->
            first.receiveBufferSize = 4096
            first.soTimeout = 5_000
            write(first, "GET /video/big HTTP/1.1", listOf("Host: phone"))
            val input = first.getInputStream()
            val head = readHead(input)
            assertTrue(head.startsWith("HTTP/1.1 200 OK"))

            val ranged = call("GET /video/big HTTP/1.1", listOf("Host: phone", "Range: bytes=0-3"))

            assertEquals("HTTP/1.1 206 Partial Content", ranged.status)
            assertEquals(4, ranged.body.size)
            assertEquals(bigSize.toLong(), drain(input))
        }
    }

    @Test
    fun `a slow receiver still gets the whole video`() {
        start()

        Socket("127.0.0.1", server.boundPort).use { socket ->
            socket.soTimeout = 30_000
            write(socket, "GET /video/big HTTP/1.1", listOf("Host: phone"))
            val input = socket.getInputStream()
            readHead(input)
            assertEquals(1, input.read(ByteArray(1)))

            repeat(6) { Thread.sleep(1_000) }

            assertEquals(bigSize.toLong(), 1L + drain(input))
        }
    }

    private fun start() {
        smallFile = temporaryFolder.newFile("small.mp4").apply { writeBytes(small) }
        bigFile = temporaryFolder.newFile("big.mp4").apply { writeBytes(ByteArray(bigSize) { (it % 251).toByte() }) }
        server =
            ArtifactServer(port = 0) { id ->
                when (id) {
                    "job-1" -> smallFile
                    "big" -> bigFile
                    else -> null
                }
            }
        server.start()
    }

    private data class HttpResponse(
        val status: String,
        val headers: Map<String, String>,
        val body: ByteArray,
    )

    private fun call(
        requestLine: String,
        headers: List<String> = emptyList(),
    ): HttpResponse =
        Socket("127.0.0.1", server.boundPort).use { socket ->
            socket.soTimeout = 30_000
            write(socket, requestLine, headers)
            val input = socket.getInputStream()
            val head = readHead(input)
            val lines = head.split("\r\n")
            val parsed =
                lines
                    .drop(1)
                    .filter { ':' in it }
                    .associate { it.substringBefore(':').trim().lowercase() to it.substringAfter(':').trim() }
            val length = parsed["content-length"]?.toInt() ?: 0
            val body = ByteArray(length)
            var read = 0
            while (read < length) {
                val count = input.read(body, read, length - read)
                if (count < 0) break
                read += count
            }
            HttpResponse(lines.first(), parsed, body.copyOf(read))
        }

    private fun write(
        socket: Socket,
        requestLine: String,
        headers: List<String>,
    ) {
        val text =
            buildString {
                append(requestLine).append("\r\n")
                headers.forEach { append(it).append("\r\n") }
                append("Connection: close\r\n\r\n")
            }
        socket.getOutputStream().apply {
            write(text.toByteArray())
            flush()
        }
    }

    private fun readHead(input: InputStream): String {
        val bytes = ByteArrayOutputStream()
        var state = 0
        while (state < 4) {
            val next = input.read()
            if (next < 0) break
            bytes.write(next)
            state =
                when (next) {
                    '\r'.code -> if (state == 0 || state == 2) state + 1 else 1
                    '\n'.code -> if (state == 1 || state == 3) state + 1 else 0
                    else -> 0
                }
        }
        return bytes.toString("ISO-8859-1")
    }

    private fun drain(input: InputStream): Long {
        val chunk = ByteArray(64 * 1024)
        var total = 0L
        while (true) {
            val read = input.read(chunk)
            if (read < 0) break
            total += read
        }
        return total
    }
}
