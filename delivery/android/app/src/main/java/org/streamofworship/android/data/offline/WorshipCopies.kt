package org.streamofworship.android.data.offline

import android.app.DownloadManager
import android.content.Context
import android.media.MediaMetadataRetriever
import android.util.AtomicFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import org.streamofworship.android.core.download.AndroidArtifactDownloadScheduler
import org.streamofworship.android.core.download.ArtifactDownloadRequest
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.data.playback.ChaptersManifestDto
import org.streamofworship.android.data.playback.PlaybackManifest
import org.streamofworship.android.data.playback.normalized
import java.io.File
import java.io.FileNotFoundException
import java.util.UUID

@Serializable
data class WorshipRender(val songsetId: String, val title: String, val jobId: String)

@Serializable
data class WorshipCopy(val render: WorshipRender, val key: String, val videoBytes: Long, val chaptersBytes: Long)

@Serializable
data class WorshipDownload(
    val render: WorshipRender,
    val key: String,
    val error: String? = null,
    val progress: Int? = null,
)

@Serializable
data class WorshipCopyIndex(
    val ready: List<WorshipCopy> = emptyList(),
    val pending: List<WorshipDownload> = emptyList(),
)

/** What a readiness gate can prove about a copy without starting playback. */
data class CopyInspection(val video: Boolean, val manifest: PlaybackManifest?)

class WorshipCopies(private val context: Context, server: String, accountId: String) {
    private val scopeKey = accountScopeKey(server, accountId)
    private val root = File(context.noBackupFilesDir, "worship/$scopeKey")
    private val index = AtomicFile(File(root, "copies.json"))
    private val manager = context.getSystemService(DownloadManager::class.java)
    private val scheduler = AndroidArtifactDownloadScheduler(context)
    private val json = SowApiClientFactory.json

    suspend fun enqueue(render: WorshipRender, videoUrl: String, chaptersUrl: String) = transaction {
        val previous = read()
        val existing = previous.pending.find { it.render.songsetId == render.songsetId }
        if (existing != null && existing.error == null) return@transaction
        val pending = WorshipDownload(render, UUID.randomUUID().toString())
        val next = previous.copy(pending = previous.pending.filter { it != existing } + pending)
        write(next)
        try {
            enqueueFile(pending, OfflineArtifactKind.Video, videoUrl)
            enqueueFile(pending, OfflineArtifactKind.Chapters, chaptersUrl)
        } catch (error: Exception) {
            fail(next, pending, "Download could not start. Check storage and retry.")
            if (error is kotlinx.coroutines.CancellationException) throw error
        }
    }

    suspend fun remove(songsetId: String, keepReady: Boolean, pinnedKey: () -> String?) = transaction {
        val previous = read()
        val discarded = previous.pending.filter { it.render.songsetId == songsetId }
        val next = previous.copy(
            pending = previous.pending - discarded.toSet(),
            ready = if (keepReady) previous.ready else previous.ready.filter { it.render.songsetId != songsetId },
        )
        write(next)
        if (discarded.isNotEmpty()) {
            val downloads = downloads()
            discarded.forEach { removeDownloads(it, downloads) }
        }
        prune(next, pinnedKey())
    }

    suspend fun reconcile(pinnedKey: () -> String?): WorshipCopyIndex = transaction {
        val original = read()
        var next = original.copy(ready = original.ready.filter(::filesMatch))
        val downloads = downloads()
        val completed = mutableListOf<WorshipDownload>()
        for (pending in next.pending.filter { it.error == null }) {
            val video = downloads[title(pending, OfflineArtifactKind.Video)]
            val chapters = downloads[title(pending, OfflineArtifactKind.Chapters)]
            if (video == null || chapters == null || video.failed || chapters.failed) {
                next = fail(next, pending, "Download interrupted. Check the connection and free storage, then retry.", downloads)
            } else if (video.complete && chapters.complete) {
                val verified = runCatching { verify(pending, video, chapters) }.getOrNull()
                if (verified == null) {
                    next = fail(next, pending, "Could not verify both files. Check free storage and retry.", downloads)
                } else {
                    next = next.copy(
                        ready = next.ready.filter { it.render.songsetId != pending.render.songsetId } + verified,
                        pending = next.pending - pending,
                    )
                    completed += pending
                }
            } else {
                val percent = if (video.total > 0 && chapters.total > 0) {
                    ((video.bytes + chapters.bytes) * 100 / (video.total + chapters.total)).toInt().coerceIn(0, 99)
                } else null
                next = next.copy(pending = next.pending.map {
                    if (it.key == pending.key) it.copy(progress = percent) else it
                })
            }
        }
        if (next != original) write(next)
        completed.forEach { removeDownloads(it, downloads) }
        val retainedTitles = next.pending.filter { it.error == null }.flatMap {
            listOf(title(it, OfflineArtifactKind.Video), title(it, OfflineArtifactKind.Chapters))
        }.toSet()
        downloads.filterKeys { it !in retainedTitles }.values.forEach { manager.remove(it.id) }
        prune(next, pinnedKey())
        next
    }

    suspend fun open(copy: WorshipCopy): Pair<File, PlaybackManifest> = transaction {
        check(read().ready.any { it.key == copy.key } && filesMatch(copy)) {
            "This Offline Copy is unavailable. Download it again."
        }
        file(copy.key, OfflineArtifactKind.Video) to readChapters(file(copy.key, OfflineArtifactKind.Chapters))
    }

    /**
     * The verified Lyrics Video of the Offline Copy rendered by [renderJobId], for serving it to a
     * Cast receiver. Keyed by render job id, never by songset: one set can be rendered repeatedly.
     */
    suspend fun videoFor(renderJobId: String): File? = transaction {
        val copy = read().ready.firstOrNull { it.render.jobId == renderJobId } ?: return@transaction null
        if (!filesMatch(copy)) return@transaction null
        file(copy.key, OfflineArtifactKind.Video)
    }

    /**
     * What the readiness gate can prove about [copy] without starting playback: the video's byte
     * count still matches the index, and the lyric manifest still parses. An unreadable manifest is
     * reported as absent rather than thrown, so the gate can offer a fix.
     */
    suspend fun inspect(copy: WorshipCopy): CopyInspection = transaction {
        if (read().ready.none { it.key == copy.key }) return@transaction CopyInspection(false, null)
        // The two checks are independent: a good video with a damaged manifest must still report
        // its video, so the gate can name the manifest rather than the whole copy as broken.
        val video = videoMatches(copy)
        val manifest =
            if (video) {
                runCatching { readChapters(file(copy.key, OfflineArtifactKind.Chapters)) }.getOrNull()
            } else {
                null
            }
        CopyInspection(video, manifest)
    }

    private suspend fun enqueueFile(pending: WorshipDownload, kind: OfflineArtifactKind, url: String) {
        scheduler.enqueue(ArtifactDownloadRequest(
            renderJobId = pending.render.jobId,
            kind = kind,
            url = url,
            expiresAt = null,
            title = title(pending, kind),
            privateStaging = true,
        ))
    }

    private fun verify(pending: WorshipDownload, video: Download, chapters: Download): WorshipCopy {
        val mp4 = saveFile(pending.key, OfflineArtifactKind.Video, video)
        val manifestFile = saveFile(pending.key, OfflineArtifactKind.Chapters, chapters)
        val metadata = MediaMetadataRetriever()
        try {
            metadata.setDataSource(mp4.absolutePath)
            check(metadata.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO) == "yes")
            check(metadata.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == "yes")
            check((metadata.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0) > 0)
        } finally {
            metadata.release()
        }
        readChapters(manifestFile)
        return WorshipCopy(pending.render, pending.key, mp4.length(), manifestFile.length())
    }

    private fun saveFile(key: String, kind: OfflineArtifactKind, download: Download): File {
        val destination = file(key, kind)
        destination.parentFile?.mkdirs()
        android.os.ParcelFileDescriptor.AutoCloseInputStream(manager.openDownloadedFile(download.id)).use { input ->
            destination.outputStream().use { output ->
                val copied = input.copyTo(output)
                check(copied > 0 && copied == download.bytes && (download.total <= 0 || copied == download.total))
                output.fd.sync()
            }
        }
        return destination
    }

    private fun readChapters(file: File): PlaybackManifest {
        val data = json.decodeFromString<ChaptersManifestDto>(file.readText())
        check(data.totalDurationSeconds.isFinite() && data.totalDurationSeconds > 0 && data.chapters.isNotEmpty())
        check(data.chapters.all { it.startSeconds >= 0 && it.endSeconds > it.startSeconds })
        val manifest = data.normalized()
        check(manifest.chapters.size == data.chapters.size)
        return manifest
    }

    private fun filesMatch(copy: WorshipCopy): Boolean =
        videoMatches(copy) &&
            file(copy.key, OfflineArtifactKind.Chapters).length() == copy.chaptersBytes && copy.chaptersBytes > 0

    private fun videoMatches(copy: WorshipCopy): Boolean =
        file(copy.key, OfflineArtifactKind.Video).length() == copy.videoBytes && copy.videoBytes > 0

    private fun file(key: String, kind: OfflineArtifactKind): File = File(root, "files/$key.${kind.extension}")

    private fun prune(current: WorshipCopyIndex, pinnedKey: String?) {
        val keep = current.ready.map { it.key }.toSet() + pinnedKey
        File(root, "files").listFiles()?.filter { it.nameWithoutExtension !in keep }?.forEach { it.delete() }
    }

    private fun title(pending: WorshipDownload, kind: OfflineArtifactKind): String =
        "worship-$scopeKey-${pending.key}-${kind.apiName}"

    private data class Download(val id: Long, val status: Int, val bytes: Long, val total: Long) {
        val failed get() = status == DownloadManager.STATUS_FAILED
        val complete get() = status == DownloadManager.STATUS_SUCCESSFUL
    }

    private fun downloads(): Map<String, Download> = buildMap {
        manager.query(DownloadManager.Query())?.use { cursor ->
            while (cursor.moveToNext()) {
                val title = cursor.getString(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_TITLE)) ?: continue
                if (!title.startsWith("worship-$scopeKey-")) continue
                put(title, Download(
                    cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_ID)),
                    cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS)),
                    cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR)),
                    cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES)),
                ))
            }
        }
    }

    private fun removeDownloads(pending: WorshipDownload, downloads: Map<String, Download>) {
        val ids = OfflineArtifactKind.entries.mapNotNull { downloads[title(pending, it)]?.id }
        if (ids.isNotEmpty()) manager.remove(*ids.toLongArray())
    }

    private fun fail(
        previous: WorshipCopyIndex,
        pending: WorshipDownload,
        message: String,
        downloads: Map<String, Download> = downloads(),
    ): WorshipCopyIndex {
        val next = previous.copy(pending = previous.pending.map { if (it.key == pending.key) it.copy(error = message) else it })
        write(next)
        removeDownloads(pending, downloads)
        return next
    }

    private fun read(): WorshipCopyIndex = try {
        json.decodeFromString(index.readFully().decodeToString())
    } catch (_: FileNotFoundException) {
        WorshipCopyIndex()
    }

    private fun write(value: WorshipCopyIndex) {
        val stream = index.startWrite()
        try {
            stream.write(json.encodeToString(value).encodeToByteArray())
            index.finishWrite(stream)
        } catch (error: Exception) {
            index.failWrite(stream)
            throw error
        }
    }

    private suspend fun <T> transaction(block: suspend () -> T): T =
        withContext(Dispatchers.IO) { lock.withLock { block() } }

    private companion object {
        val lock = Mutex()
    }
}
