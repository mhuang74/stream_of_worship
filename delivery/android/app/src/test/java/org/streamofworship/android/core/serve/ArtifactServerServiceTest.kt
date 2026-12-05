package org.streamofworship.android.core.serve

import android.app.Service
import android.content.Context
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.Shadows.shadowOf
import org.streamofworship.android.core.design.SowToasts

@RunWith(AndroidJUnit4::class)
class ArtifactServerServiceTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Before
    fun clearState() {
        Serving.update(ServingState())
    }

    @Test
    fun `the stop action clears the serving state`() {
        Serving.update(ServingState(running = true, address = "192.168.1.24"))
        val service = Robolectric.buildService(ArtifactServerService::class.java).create().get()

        val result = service.onStartCommand(stopIntent(service), 0, 0)

        assertEquals(Service.START_NOT_STICKY, result)
        assertEquals(ServingState(), Serving.state.value)
    }

    @Test
    fun `starting without a saved account stops and explains why`() {
        val service = Robolectric.buildService(ArtifactServerService::class.java).create().get()
        val toast = CompletableDeferred<String>()
        val collector = CoroutineScope(Dispatchers.Unconfined).launch { SowToasts.messages.collect { toast.complete(it.text) } }

        val result =
            try {
                service.onStartCommand(Intent(service, ArtifactServerService::class.java), 0, 0)
            } finally {
                collector.cancel()
            }

        assertEquals(Service.START_NOT_STICKY, result)
        assertEquals("Sign in to serve this phone to the TV", runBlocking { withTimeout(1_000) { toast.await() } })
        assertEquals(ServingState(), Serving.state.value)
        assertTrue(shadowOf(service).isStoppedBySelf)
    }

    @Test
    fun `failure messages name the exact reason`() {
        assertEquals("Sign in to serve this phone to the TV", context.getString(ServingFailure.NoAccount.messageRes))
        assertEquals("Join the Wi-Fi the TV is on", context.getString(ServingFailure.NoWifiAddress.messageRes))
        assertEquals("Could not start serving — port 8090 is busy", context.getString(ServingFailure.PortBusy.messageRes))
    }

    private fun stopIntent(service: Service): Intent =
        Intent(service, ArtifactServerService::class.java).setAction(ArtifactServerService.ACTION_STOP)
}
