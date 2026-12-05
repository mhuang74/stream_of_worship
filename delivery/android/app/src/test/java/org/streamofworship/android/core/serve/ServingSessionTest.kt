package org.streamofworship.android.core.serve

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.ServerSocket

class ServingSessionTest {
    private val states = mutableListOf<ServingState>()
    private val failures = mutableListOf<ServingFailure>()

    @Test
    fun `a successful start reports the wifi address and serves`() {
        val session = session(port = 0, address = "192.168.1.24")

        assertTrue(session.start())

        assertTrue(session.running)
        assertEquals(listOf(ServingState(running = true, address = "192.168.1.24")), states)
        assertEquals("http://192.168.1.24:8090", states.single().url)
        assertTrue(failures.isEmpty())
        session.stop()
    }

    @Test
    fun `a missing account fails without serving`() {
        val session = session(port = 0, account = null)

        assertFalse(session.start())

        assertEquals(listOf(ServingFailure.NoAccount), failures)
        assertEquals(ServingState(), states.last())
        assertFalse(session.running)
    }

    @Test
    fun `a missing wifi address fails without serving`() {
        val session = session(port = 0, address = null)

        assertFalse(session.start())

        assertEquals(listOf(ServingFailure.NoWifiAddress), failures)
        assertEquals(ServingState(), states.last())
        assertFalse(session.running)
    }

    @Test
    fun `a busy port fails and a later start after release succeeds`() {
        val blocker = ServerSocket(0)
        val port = blocker.localPort
        val first = session(port = port)

        assertFalse(first.start())
        assertEquals(listOf(ServingFailure.PortBusy), failures)
        assertFalse(first.running)

        blocker.close()
        val second = session(port = port)

        assertTrue(second.start())
        assertEquals("http://192.168.1.24:8090", states.last().url)
        second.stop()
    }

    @Test
    fun `stop reports a cleared state and frees the port`() {
        val port = ServerSocket(0).use { it.localPort }
        val session = session(port = port)

        assertTrue(session.start())
        session.stop()

        assertEquals(ServingState(), states.last())
        assertFalse(session.running)
        ServerSocket(port).close()
    }

    @Test
    fun `a second start while running reports nothing new`() {
        val session = session(port = 0)

        assertTrue(session.start())
        assertTrue(session.start())

        assertEquals(1, states.size)
        assertTrue(failures.isEmpty())
        session.stop()
    }

    private fun session(
        port: Int,
        account: String? = "acc-1",
        address: String? = "192.168.1.24",
    ) = ServingSession(
        accountId = { account },
        lanAddress = { address },
        copiesFor = { noVideos },
        port = port,
        onFailure = { failures += it },
        onState = { states += it },
    )

    private companion object {
        val noVideos: VideoResolver = { null }
    }
}
