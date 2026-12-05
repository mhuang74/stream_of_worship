package org.streamofworship.android.core.session

import android.content.Context
import android.util.AtomicFile
import java.io.File
import java.io.IOException
import java.security.MessageDigest

interface OfflineAccountStore {
    fun read(): String?
    fun write(accountId: String)
    fun clear()
}

class AndroidOfflineAccountStore(context: Context, server: String) : OfflineAccountStore {
    private val key = MessageDigest.getInstance("SHA-256").digest(server.toByteArray()).joinToString("") { "%02x".format(it) }
    private val file = AtomicFile(File(context.noBackupFilesDir, "worship-accounts/$key"))

    override fun read(): String? = try {
        file.readFully().decodeToString().takeIf { it.isNotBlank() }
    } catch (_: IOException) {
        null
    }

    override fun write(accountId: String) {
        if (read() == accountId) return
        clear()
        val stream = try {
            file.startWrite()
        } catch (_: IOException) {
            return
        }
        try {
            stream.write(accountId.encodeToByteArray())
            file.finishWrite(stream)
        } catch (_: IOException) {
            file.failWrite(stream)
        }
    }

    override fun clear() {
        file.delete()
    }
}
