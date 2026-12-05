package org.streamofworship.android.core.serve

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkAddress
import android.net.LinkProperties
import android.net.NetworkCapabilities
import android.net.NetworkInfo
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.robolectric.shadows.ShadowNetworkCapabilities
import org.robolectric.shadows.ShadowNetworkInfo
import java.net.InetAddress

@RunWith(AndroidJUnit4::class)
class LanAddressTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Test
    fun `ipv4 selection skips loopback and ipv6 addresses`() {
        assertEquals(
            "192.168.1.24",
            firstLanIpv4(
                listOf(
                    InetAddress.getByName("127.0.0.1"),
                    InetAddress.getByName("192.168.1.24"),
                    InetAddress.getByName("fe80::1"),
                ),
            ),
        )
        assertNull(firstLanIpv4(listOf(InetAddress.getByName("127.0.0.1"))))
    }

    @Test
    fun `the active wifi link address is returned`() {
        attach(NetworkCapabilities.TRANSPORT_WIFI)

        assertEquals("192.168.1.24", lanIpv4(context))
    }

    @Test
    fun `a non wifi transport is never returned`() {
        attach(NetworkCapabilities.TRANSPORT_CELLULAR)

        assertNull(lanIpv4(context))
    }

    @Test
    fun `no active network yields no address`() {
        shadowOf(context.getSystemService(ConnectivityManager::class.java)).setActiveNetworkInfo(null)

        assertNull(lanIpv4(context))
    }

    private fun attach(transport: Int) {
        val manager = context.getSystemService(ConnectivityManager::class.java)
        val shadow = shadowOf(manager)
        shadow.setActiveNetworkInfo(
            ShadowNetworkInfo.newInstance(NetworkInfo.DetailedState.CONNECTED, ConnectivityManager.TYPE_WIFI, 0, true, true),
        )
        val network = manager.activeNetwork!!
        val capabilities = ShadowNetworkCapabilities.newInstance()
        shadowOf(capabilities).addTransportType(transport)
        shadow.setNetworkCapabilities(network, capabilities)
        shadow.setLinkProperties(network, LinkProperties().apply { setLinkAddresses(listOf(linkAddress("192.168.1.24", 24))) })
    }

    /** `LinkAddress(InetAddress, int)` is hidden from the SDK jar but present in the runtime. */
    private fun linkAddress(
        host: String,
        prefix: Int,
    ): LinkAddress =
        LinkAddress::class.java
            .getDeclaredConstructor(InetAddress::class.java, Int::class.javaPrimitiveType)
            .apply { isAccessible = true }
            .newInstance(InetAddress.getByName(host), prefix)
}
