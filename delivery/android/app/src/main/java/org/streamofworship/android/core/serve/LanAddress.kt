package org.streamofworship.android.core.serve

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import java.net.Inet4Address
import java.net.InetAddress

/**
 * The bare IPv4 address a Cast receiver on the same Wi-Fi can reach, or null when this device is
 * not on Wi-Fi. Cellular and VPN addresses are never returned: the TV cannot route to them.
 */
internal fun lanIpv4(context: Context): String? {
    val manager = context.applicationContext.getSystemService(ConnectivityManager::class.java) ?: return null
    val network = manager.activeNetwork ?: return null
    val wifi = manager.getNetworkCapabilities(network)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    if (!wifi) return null
    return firstLanIpv4(manager.getLinkProperties(network)?.linkAddresses.orEmpty().map { it.address })
}

internal fun firstLanIpv4(addresses: List<InetAddress>): String? =
    addresses.filterIsInstance<Inet4Address>().firstOrNull { !it.isLoopbackAddress }?.hostAddress
