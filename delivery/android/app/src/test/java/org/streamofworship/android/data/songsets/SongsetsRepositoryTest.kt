package org.streamofworship.android.data.songsets

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.config.BuildVariant
import org.streamofworship.android.core.network.ApiErrorKind
import org.streamofworship.android.core.network.ApiException
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.core.session.InMemorySessionCookieStore

class SongsetsRepositoryTest {
    private lateinit var server: MockWebServer
    private lateinit var repository: SongsetsRepository

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        val client =
            SowApiClientFactory.create(
                config = AppConfig(server.url("/").toString(), BuildVariant.Debug),
                cookieStore = InMemorySessionCookieStore(),
            )
        repository = HttpSongsetsRepository(client.create<SongsetsApi>())
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `lists songsets with pagination query`() =
        runTest {
            server.enqueue(json("""{"songsets":[${summaryJson("set-1")}],"total":1}"""))

            val page = repository.listSongsets(limit = 10, offset = 20)

            assertEquals(1, page.songsets.size)
            assertEquals("/api/songsets?limit=10&offset=20", server.takeRequest().path)
        }

    @Test
    fun `gets a songset with its items`() =
        runTest {
            server.enqueue(json(detailJson("set-1")))

            val detail = repository.getSongset("set-1")

            assertEquals("/api/songsets/set-1", server.takeRequest().path)
            assertEquals("set-1", detail.id)
            assertEquals("Morning Set", detail.name)
            assertEquals(1, detail.itemCount)
            assertEquals(180.0, detail.durationSeconds)
            assertEquals("Amazing Grace", detail.items.single().song?.title)
        }

    @Test
    fun `maps common http errors through shared repository execution`() =
        runTest {
            val cases =
                listOf(
                    400 to ApiErrorKind.Validation,
                    401 to ApiErrorKind.Unauthorized,
                    404 to ApiErrorKind.Unknown,
                    409 to ApiErrorKind.Unknown,
                    500 to ApiErrorKind.Server,
                )
            cases.forEach { (status, kind) ->
                server.enqueue(json("""{"message":"error $status"}""", status))

                val error = assertApiException { repository.getSongset("set-$status") }

                assertEquals(status, error.error.statusCode)
                assertEquals(kind, error.error.kind)
                assertEquals("error $status", error.error.message)
            }
        }

    @Test
    fun `maps empty successful bodies malformed json and network failures`() =
        runTest {
            server.enqueue(json("", 200))
            val empty = assertApiException { repository.getSongset("empty") }
            assertEquals(ApiErrorKind.Malformed, empty.error.kind)

            server.enqueue(json("""{"id":""", 200))
            val malformed = assertApiException { repository.getSongset("malformed") }
            assertEquals(ApiErrorKind.Malformed, malformed.error.kind)

            val networkServer = MockWebServer()
            networkServer.start()
            val networkRepository = repositoryFor(networkServer)
            networkServer.shutdown()
            val network = assertApiException { networkRepository.listSongsets() }
            assertEquals(ApiErrorKind.Network, network.error.kind)
        }

    private fun json(
        body: String,
        code: Int = 200,
    ): MockResponse =
        MockResponse()
            .setResponseCode(code)
            .setHeader("Content-Type", "application/json")
            .setBody(body)

    private fun repositoryFor(server: MockWebServer): SongsetsRepository {
        val client =
            SowApiClientFactory.create(
                config = AppConfig(server.url("/").toString(), BuildVariant.Debug),
                cookieStore = InMemorySessionCookieStore(),
            )
        return HttpSongsetsRepository(client.create<SongsetsApi>())
    }

    private suspend fun assertApiException(block: suspend () -> Unit): ApiException =
        try {
            block()
            error("Expected ApiException")
        } catch (error: ApiException) {
            error
        }

    private fun summaryJson(id: String): String =
        """
        {
          "id":"$id",
          "name":"Morning Set",
          "description":null,
          "createdAt":"2026-01-01T00:00:00.000Z",
          "updatedAt":"2026-01-01T00:00:00.000Z",
          "latestRenderJobId":null,
          "lastFailedRenderJobId":null,
          "lastCompletedRenderJobId":null,
          "itemCount":1,
          "durationSeconds":180,
          "renderState":"fresh",
          "renderErrorMessage":null,
          "failedAt":null,
          "lastCompletedRenderHasVideo":true,
          "latestCompletedVideoRenderId":"video-1"
        }
        """.trimIndent()

    private fun detailJson(id: String): String =
        """
        ${summaryJson(id).dropLast(1)},
          "items":[${itemJson("item-1")}]
        }
        """.trimIndent()

    private fun itemJson(id: String): String =
        """
        {
          "id":"$id",
          "songId":"song-1",
          "recordingHashPrefix":"hash1",
          "position":0,
          "gapBeats":0,
          "crossfadeEnabled":0,
          "crossfadeDurationSeconds":0,
          "keyShiftSemitones":0,
          "tempoRatio":1,
          "markedLineCount":4,
          "song":{"id":"song-1","title":"Amazing Grace","composer":"Newton","lyricist":null,"albumName":"Hymns","musicalKey":"G"},
          "recording":{"contentHash":"content1","durationSeconds":180,"tempoBpm":72,"musicalKey":"G","r2AudioUrl":null}
        }
        """.trimIndent()
}
