package org.streamofworship.android.data.offline

import java.security.MessageDigest

/**
 * The on-disk directory name for one signed-in account on one server. Shared by every store that
 * keeps account-scoped state under `worship/`, so sign-out can never leak data across accounts.
 */
internal fun accountScopeKey(server: String, accountId: String): String =
    MessageDigest
        .getInstance("SHA-256")
        .digest("$server\n$accountId".toByteArray())
        .joinToString("") { "%02x".format(it) }
