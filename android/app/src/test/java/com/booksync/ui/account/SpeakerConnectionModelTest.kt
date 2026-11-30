package com.booksync.ui.account

import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.remote.dto.SpeakerConnectionStatus
import com.booksync.data.repository.SpeakerRepository
import com.booksync.data.repository.SpeakerResult
import com.booksync.player.speaker.SPEAKER_ACCOUNT_OFFLINE_MESSAGE
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Account screen's "Music Assistant speakers" section (issue #966): this
 * person's own switch and Music Assistant token, mirroring
 * `web/src/components/SpeakerConnection.jsx`. The same server-side setting the
 * web edits; the admin's half (address, global enable) is web-only.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SpeakerConnectionModelTest {

    private val dispatcher = StandardTestDispatcher()
    private val speakers = mockk<SpeakerRepository>()

    private val off = SpeakerConnectionStatus(available = true, enabled = false, connected = false)
    private val on = off.copy(enabled = true)
    private val connected = on.copy(connected = true)

    private fun linked(linked: Boolean = true, code: String? = null) = SpeakerConnectionResult(
        available = true, enabled = true, connected = true, server_version = "2.10.0",
        player_count = 2, tandem_provider_count = 1, linked = linked, link_code = code,
    )

    private fun TestScope.model() = SpeakerConnectionModel(speakers, this)

    @Test
    fun `hidden until the server says an admin made it available`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns SpeakerConnectionStatus()
        val m = model()
        assertFalse(m.state.value.visible)
        m.load(isDemo = false)
        runCurrent()
        assertFalse(m.state.value.visible)
    }

    @Test
    fun `shown once it is available, switch first`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns off
        val m = model()
        m.load(isDemo = false)
        runCurrent()
        assertTrue(m.state.value.visible)
        assertFalse(m.state.value.showTokenControls)
    }

    @Test
    fun `never for the demo account, which is not even asked`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns connected
        val m = model()
        m.load(isDemo = true)
        runCurrent()
        assertFalse(m.state.value.visible)
        coVerify(exactly = 0) { speakers.connectionStatus() }
    }

    @Test
    fun `the switch saves and shows the token controls`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns off
        coEvery { speakers.setEnabled(true) } returns SpeakerResult.Ok(on)
        val m = model()
        m.load(isDemo = false)
        runCurrent()

        m.setEnabled(true)
        assertTrue(m.state.value.busy)
        runCurrent()

        assertFalse(m.state.value.busy)
        assertTrue(m.state.value.showTokenControls)
        coVerify { speakers.setEnabled(true) }
    }

    @Test
    fun `connect sends the token, clears the field and shows what it found`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns on
        coEvery { speakers.connect("tok") } returns SpeakerResult.Ok(linked())
        val m = model()
        m.load(isDemo = false)
        runCurrent()
        var cleared = 0

        m.connect("  tok  ") { cleared++ }
        runCurrent()

        assertEquals(1, cleared)
        val ui = m.state.value
        assertEquals(connected, ui.status)
        assertEquals(linked(), ui.result)
        assertNull(ui.error)
        coVerify(exactly = 1) { speakers.connect("tok") }
    }

    @Test
    fun `a blank token, or one while busy, is not sent`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns on
        val gate = CompletableDeferred<SpeakerResult<SpeakerConnectionResult>>()
        coEvery { speakers.connect(any()) } coAnswers { gate.await() }
        val m = model()
        m.load(isDemo = false)
        runCurrent()

        m.connect("   ") {}
        m.connect("one") {}
        runCurrent()
        m.connect("two") {}
        runCurrent()
        gate.complete(SpeakerResult.Ok(linked()))
        runCurrent()

        coVerify(exactly = 1) { speakers.connect(any()) }
        coVerify(exactly = 1) { speakers.connect("one") }
    }

    @Test
    fun `a refused token keeps the field and says the server's reason`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns on
        coEvery { speakers.connect(any()) } returns
            SpeakerResult.Failed("Music Assistant refused the token.", 400)
        val m = model()
        m.load(isDemo = false)
        runCurrent()
        var cleared = 0

        m.connect("bad") { cleared++ }
        runCurrent()

        assertEquals(0, cleared)
        assertEquals("Music Assistant refused the token.", m.state.value.error)
        assertEquals(on, m.state.value.status)
        assertNull(m.state.value.result)
    }

    @Test
    fun `check runs again with the token on file and can come back not linked`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns connected
        coEvery { speakers.check() } returns SpeakerResult.Ok(linked(false, "speaker_account_not_linked"))
        val m = model()
        m.load(isDemo = false)
        runCurrent()

        m.check()
        runCurrent()

        assertEquals("speaker_account_not_linked", m.state.value.result!!.link_code)
        assertFalse(m.state.value.result!!.linked)
    }

    @Test
    fun `a check refused with a code gets that code's words`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns connected
        coEvery { speakers.check() } returns SpeakerResult.Failed("speaker_disabled", 409)
        val m = model()
        m.load(isDemo = false)
        runCurrent()

        m.check()
        runCurrent()

        assertEquals(
            "Play on Music Assistant speakers is switched off for your account. Turn it on from your Account page.",
            m.state.value.error,
        )
    }

    @Test
    fun `disconnect forgets the token and the last result`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns connected
        coEvery { speakers.check() } returns SpeakerResult.Ok(linked())
        coEvery { speakers.disconnect() } returns SpeakerResult.Ok(on)
        val m = model()
        m.load(isDemo = false)
        runCurrent()
        m.check()
        runCurrent()

        m.disconnect()
        runCurrent()

        assertEquals(on, m.state.value.status)
        assertNull(m.state.value.result)
        assertFalse(m.state.value.status!!.connected)
    }

    @Test
    fun `offline says so, and a new action clears the old error`() = runTest(dispatcher) {
        coEvery { speakers.connectionStatus() } returns off
        coEvery { speakers.setEnabled(any()) } returnsMany listOf(SpeakerResult.Failed(null, null), SpeakerResult.Ok(on))
        val m = model()
        m.load(isDemo = false)
        runCurrent()

        m.setEnabled(true)
        runCurrent()
        assertEquals(SPEAKER_ACCOUNT_OFFLINE_MESSAGE, m.state.value.error)
        assertEquals(off, m.state.value.status)

        m.setEnabled(true)
        runCurrent()
        assertNull(m.state.value.error)
    }
}
