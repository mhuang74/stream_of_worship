package org.streamofworship.android.data.offline

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.network.SowApiClientFactory
import java.io.File
import java.security.MessageDigest

@RunWith(AndroidJUnit4::class)
class WorshipCopiesVideoTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val server = "https://app.streamofworship.com"
    private val account = "acc-1"
    private val videoBytes = ByteArray(64) { it.toByte() }
    private val chaptersBytes = """{"totalDurationSeconds":1.0,"chapters":[]}""".toByteArray()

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
        File(root, "files/key-1.json").writeBytes(chaptersBytes)
        File(root, "copies.json").writeText(SowApiClientFactory.json.encodeToString(WorshipCopyIndex(ready = listOf(copy))))
        return copy
    }

    private fun videoFile(copy: WorshipCopy): File = File(context.noBackupFilesDir, "worship/${scopeKey()}/files/${copy.key}.mp4")

    private fun scopeKey(): String =
        MessageDigest
            .getInstance("SHA-256")
            .digest("$server\n$account".toByteArray())
            .joinToString("") { "%02x".format(it) }
}
