package org.streamofworship.android.data.offline

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.network.SowApiClientFactory
import java.io.File

@RunWith(AndroidJUnit4::class)
class CastFallbackStoreTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val server = "https://app.streamofworship.com"
    private val account = "acc-1"
    private val now = 1_700_000_000_000L
    private val credential = CastFallbackCredential("job-1", "https://r2.example/video.mp4?sig=1", now + 60_000)

    @Test
    fun `a credential round-trips through the account scoped path`() =
        runBlocking {
            val store = CastFallbackStore(context, server, account)

            store.write(credential)

            assertEquals(credential, store.read(now))
            assertEquals(credential, CastFallbackStore(context, server, account).read(now))
            assertTrue(file().isFile)
            assertEquals(
                File(context.noBackupFilesDir, "worship/${accountScopeKey(server, account)}/cast-fallback.json").path,
                file().path,
            )
        }

    @Test
    fun `an expired credential reads as absent and prunes away`() =
        runBlocking {
            val store = CastFallbackStore(context, server, account)
            store.write(credential)

            assertNull(store.read(now + 60_000))

            store.prune(validRenderJobIds = emptySet(), nowMillis = now)

            assertFalse(file().isFile)
            assertNull(store.read(now))
        }

    @Test
    fun `prune keeps an unexpired credential for a copy still on the device`() =
        runBlocking {
            val store = CastFallbackStore(context, server, account)
            store.write(credential)

            store.prune(validRenderJobIds = setOf(credential.renderJobId), nowMillis = now)
            assertEquals(credential, store.read(now))

            store.prune(validRenderJobIds = setOf("other"), nowMillis = now)
            assertFalse(file().isFile)
            assertNull(store.read(now))
        }

    @Test
    fun `clear deletes the credential`() =
        runBlocking {
            val store = CastFallbackStore(context, server, account)
            store.write(credential)

            store.clear()

            assertFalse(file().isFile)
            assertNull(store.read(now))
        }

    @Test
    fun `malformed json reads as absent instead of throwing`() =
        runBlocking {
            val store = CastFallbackStore(context, server, account)
            store.write(credential)
            file().writeText("{}")

            assertNull(store.read(now))
            assertNotNull(SowApiClientFactory.json)
        }

    private fun file(): File =
        File(context.noBackupFilesDir, "worship/${accountScopeKey(server, account)}/cast-fallback.json")
}
