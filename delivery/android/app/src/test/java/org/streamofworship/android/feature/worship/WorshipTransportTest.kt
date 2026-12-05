package org.streamofworship.android.feature.worship

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WorshipTransportTest {
    @Test
    fun `uncertain connection requires confirmation before phone playback`() {
        val reconnecting = WorshipTransport(output = PlaybackOutput.Reconnecting, position = 42_000)
        assertFalse(reconnecting.canResumeOnPhone(tvStopped = false))
        assertTrue(reconnecting.canResumeOnPhone(tvStopped = true))
    }

    @Test
    fun `receiver ownership blocks phone recovery until handback`() {
        assertFalse(WorshipTransport(output = PlaybackOutput.Transferring).canResumeOnPhone(tvStopped = true))
        assertFalse(WorshipTransport(output = PlaybackOutput.Tv).canResumeOnPhone(tvStopped = true))
        assertTrue(WorshipTransport(output = PlaybackOutput.HandBack).canResumeOnPhone(tvStopped = false))
        assertFalse(WorshipTransport(output = PlaybackOutput.HandBack, busy = true).canResumeOnPhone(tvStopped = false))
    }

    @Test
    fun `tv cues go stale three seconds after the last accepted status`() {
        val tv = WorshipTransport(output = PlaybackOutput.Tv, lastStatusAtMillis = 1_000)

        assertFalse(tv.cuesStale(4_000))
        assertTrue(tv.cuesStale(4_001))
    }

    @Test
    fun `a tv transport that never saw a status is stale and a phone transport never is`() {
        assertTrue(WorshipTransport(output = PlaybackOutput.Tv, lastStatusAtMillis = 0).cuesStale(1_000))
        assertFalse(WorshipTransport(output = PlaybackOutput.Phone, lastStatusAtMillis = 0).cuesStale(1_000))
        assertFalse(WorshipTransport(output = PlaybackOutput.HandBack, lastStatusAtMillis = 0).cuesStale(10_000))
    }
}
