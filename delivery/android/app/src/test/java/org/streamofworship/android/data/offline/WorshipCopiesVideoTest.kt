package org.streamofworship.android.data.offline

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.network.SowApiClientFactory
import java.io.File

@RunWith(AndroidJUnit4::class)
class WorshipCopiesVideoTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val server = "https://app.streamofworship.com"
    private val account = "acc-1"
    private val videoBytes = ByteArray(64) { it.toByte() }
    private val chaptersBytes =
        """
        {"totalDurationSeconds":4.0,"chapters":[{"position":1,"songTitle":"Song 1","startSeconds":0.0,
        "endSeconds":4.0,"lines":[{"text":"First line","startSeconds":0.0},{"text":"Second line","startSeconds":2.0}]}]}
        """.trimIndent().toByteArray()

    @Test
    fun `the video resolves by render job id and never by songset`() =
        runBlocking {
            val copy = seed()

            val copies = WorshipCopies(context, server, account)
            val video = copies.videoFor("job-1")

            assertArrayEquals(videoBytes, video?.readBytes())
            assertNull(copies.videoFor("job-other"))
            assertNull(copies.videoFor(copy.render.songsetId))
        }

    @Test
    fun `a copy whose files no longer match is not served`() =
        runBlocking {
            seed().let { videoFile(it).delete() }

            assertNull(WorshipCopies(context, server, account).videoFor("job-1"))
        }

    @Test
    fun `inspect reports the video and the parsed lyric manifest`() =
        runBlocking {
            val copy = seed()

            val inspection = WorshipCopies(context, server, account).inspect(copy)

            assertTrue(inspection.video)
            assertEquals(2, inspection.manifest?.chapters?.single()?.lines?.size)
            assertTrue(inspection.manifest?.totalDurationMillis == 4_000L)
        }

    @Test
    fun `an unreadable lyric manifest leaves the video standing`() =
        runBlocking {
            val copy = seed()
            chaptersFile(copy).writeText("{}")

            val inspection = WorshipCopies(context, server, account).inspect(copy)

            assertTrue(inspection.video)
            assertNull(inspection.manifest)
        }

    @Test
    fun `a missing video fails both halves of the inspection`() =
        runBlocking {
            val copy = seed()
            videoFile(copy).delete()

            val inspection = WorshipCopies(context, server, account).inspect(copy)

            assertFalse(inspection.video)
            assertNull(inspection.manifest)
        }

    @Test
    fun `a copy the index no longer lists is never inspected`() =
        runBlocking {
            val copy = seed()
            File(context.noBackupFilesDir, "worship/${scopeKey()}/copies.json")
                .writeText(SowApiClientFactory.json.encodeToString(WorshipCopyIndex()))

            val inspection = WorshipCopies(context, server, account).inspect(copy)

            assertFalse(inspection.video)
            assertNull(inspection.manifest)
        }

    private fun seed(): WorshipCopy {
        val root = File(context.noBackupFilesDir, "worship/${scopeKey()}")
        val copy =
            WorshipCopy(
                render = WorshipRender(songsetId = "set-1", title = "Sunday Morning", jobId = "job-1"),
                key = "key-1",
                videoBytes = videoBytes.size.toLong(),
                chaptersBytes = chaptersBytes.size.toLong(),
            )
        File(root, "files").mkdirs()
        videoFile(copy).writeBytes(videoBytes)
        chaptersFile(copy).writeBytes(chaptersBytes)
        File(root, "copies.json").writeText(SowApiClientFactory.json.encodeToString(WorshipCopyIndex(ready = listOf(copy))))
        return copy
    }

    private fun videoFile(copy: WorshipCopy): File = File(context.noBackupFilesDir, "worship/${scopeKey()}/files/${copy.key}.mp4")

    private fun chaptersFile(copy: WorshipCopy): File = File(context.noBackupFilesDir, "worship/${scopeKey()}/files/${copy.key}.json")

    private fun scopeKey(): String = accountScopeKey(server, account)
}
