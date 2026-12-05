package org.streamofworship.android.data.offline

import android.content.Context
import android.util.AtomicFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import org.streamofworship.android.core.network.SowApiClientFactory
import java.io.File
import java.io.FileNotFoundException

/**
 * A Cast-ready signed URL for one Render, kept so a TV preflight can still fall back to cloud
 * playback after the phone has gone offline. Account-scoped and never logged.
 */
@Serializable
data class CastFallbackCredential(
    val renderJobId: String,
    val url: String,
    val expiresAtEpochMillis: Long,
)

/**
 * Persists the single [CastFallbackCredential] the TV preflight may use. Only the newest Render is
 * worth keeping: a set is preflighted one at a time, and [prune] drops a credential as soon as its
 * copy leaves the device.
 */
class CastFallbackStore(
    context: Context,
    server: String,
    accountId: String,
) {
    private val root = File(context.noBackupFilesDir, "worship/${accountScopeKey(server, accountId)}")
    private val index = AtomicFile(File(root, "cast-fallback.json"))
    private val json = SowApiClientFactory.json

    suspend fun read(nowMillis: Long = System.currentTimeMillis()): CastFallbackCredential? =
        transaction {
            val credential = readFile() ?: return@transaction null
            credential.takeIf { it.expiresAtEpochMillis > nowMillis }
        }

    suspend fun write(credential: CastFallbackCredential) = transaction {
        root.mkdirs()
        val stream = index.startWrite()
        try {
            stream.write(json.encodeToString(credential).encodeToByteArray())
            index.finishWrite(stream)
        } catch (error: Exception) {
            index.failWrite(stream)
            throw error
        }
    }

    suspend fun clear() = transaction {
        index.delete()
        Unit
    }

    suspend fun prune(
        validRenderJobIds: Set<String>,
        nowMillis: Long = System.currentTimeMillis(),
    ) = transaction {
        val credential = readFile() ?: return@transaction
        if (credential.renderJobId !in validRenderJobIds || credential.expiresAtEpochMillis <= nowMillis) {
            index.delete()
        }
    }

    private fun readFile(): CastFallbackCredential? =
        try {
            json.decodeFromString<CastFallbackCredential>(index.readFully().decodeToString())
        } catch (_: FileNotFoundException) {
            null
        } catch (_: Exception) {
            // Malformed JSON is treated as absent; the next write replaces it.
            null
        }

    private suspend fun <T> transaction(block: () -> T): T =
        withContext(Dispatchers.IO) { lock.withLock { block() } }

    private companion object {
        val lock = Mutex()
    }
}
