package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerPlayerDto
import com.booksync.data.remote.dto.SpeakerStateResponse
import com.booksync.data.repository.SpeakerRepository
import com.booksync.data.repository.SpeakerResult
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.mockk
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The speaker session (issue #966): the hand-off, polling, transport and the
 * way back, against docs/position-sync-contract.md, "Playing on a speaker".
 *
 * The rule under test above all is *who writes*. The phone's writers ask
 * [SpeakerSession.suppressesWritesFor] before every position write; these
 * tests pin when that gate is closed: from before the hand-off pause until
 * speaker mode is over, and never for another book.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SpeakerSessionTest {

    private val t0 = 1_800_000_000_000L
    private val dispatcher = StandardTestDispatcher()
    private val speakers = mockk<SpeakerRepository>()
    private var serverPosition: ServerPosition? = null
    private val serverReads = mutableListOf<Long>()
    private val events = mutableListOf<String>()

    private val target = SpeakerTarget(
        mediaId = "pair_7", audiobookId = 12, positionScope = "pair", positionId = 7, durationS = 3600.0,
    )
    private val kitchen = SpeakerPlayerDto(
        id = "media_player.kitchen", name = "Kitchen", available = true, state = "idle", volume = 30,
    )
    private val lounge = kitchen.copy(id = "media_player.lounge", name = "Lounge")

    private fun state(
        state: String = "playing",
        audiobookId: Int? = 12,
        positionS: Double? = 100.0,
        volume: Int? = 30,
    ) = SpeakerStateResponse(
        state = state, position_s = positionS, position_updated_at = null, duration_s = 3600.0,
        audiobook_id = audiobookId, title = "Bartleby", volume = volume,
    )

    private fun TestScope.newSession(): Pair<SpeakerSession, CoroutineScope> {
        val sessionScope = CoroutineScope(dispatcher + SupervisorJob())
        val positions = object : SpeakerPositionSource {
            override val deviceId = "phone-1"
            override suspend fun serverPosition(scope: String, id: Int): ServerPosition? {
                serverReads += testScheduler.currentTime
                events += "read-server"
                return serverPosition
            }
        }
        val session = SpeakerSession(speakers, positions, sessionScope)
        session.clock = { t0 + testScheduler.currentTime }
        return session to sessionScope
    }

    /** runTest, with the session's own scope (which polls forever) cancelled at the end. */
    private fun sessionTest(body: suspend TestScope.(SpeakerSession) -> Unit) = runTest(dispatcher) {
        val (session, scope) = newSession()
        try {
            body(session)
        } finally {
            scope.cancel()
        }
    }

    private fun stubPlay(result: SpeakerResult<SpeakerStateResponse> = SpeakerResult.Ok(state())) {
        coEvery { speakers.play(any(), any()) } coAnswers {
            events += "play"
            result
        }
    }

    private fun stubCommands(result: SpeakerResult<SpeakerStateResponse> = SpeakerResult.Ok(state())) {
        coEvery { speakers.command(any(), any(), any(), any()) } coAnswers {
            events += "command:${secondArg<String>()}"
            result
        }
    }

    private var resumedLocal = 0

    private fun SpeakerSession.cast(
        player: SpeakerPlayerDto = kitchen,
        positionMs: Long = 90_000,
        wasPlaying: Boolean = true,
        known: MutableList<Long?> = mutableListOf(),
    ) = castToSpeaker(
        target = target,
        player = player,
        handOff = { knownMs ->
            known += knownMs
            events += "handoff(gate=${suppressesWritesFor(target.mediaId)})"
            HandOff(positionMs = knownMs ?: positionMs, wasPlaying = wasPlaying)
        },
        resumeLocal = { resumedLocal++ },
    )

    // ---- the hand-off ---------------------------------------------------

    @Test
    fun `hand-off closes the gate, waits for the flush, then plays`() = sessionTest { session ->
        stubPlay()
        session.cast().join()

        // The handOff (pause + awaited position write) ran with the gate
        // already closed, so the service's own pause save was suppressed, and
        // play was not asked for until it had returned.
        assertEquals(listOf("handoff(gate=true)", "play"), events)
        coVerify(exactly = 1) { speakers.play("media_player.kitchen", 12) }

        val mode = session.mode.value!!
        assertEquals("Kitchen", mode.name)
        assertEquals("pair_7", mode.mediaId)
        assertFalse(mode.connecting)
        assertTrue(mode.seenOurs)
        assertEquals(100.0, mode.positionS, 1e-9)
        assertTrue(session.suppressesWritesFor("pair_7"))
        assertEquals(mode, session.modeFor("pair_7"))
    }

    @Test
    fun `the gate is only for the book on the speaker`() = sessionTest { session ->
        stubPlay()
        session.cast().join()
        assertFalse(session.suppressesWritesFor("pair_8"))
        assertFalse(session.suppressesWritesFor("audiobook_12"))
        assertFalse(session.suppressesWritesFor(null))
        assertNull(session.modeFor("pair_8"))
    }

    @Test
    fun `a speaker that has not switched items yet is still speaker mode`() = sessionTest { session ->
        stubPlay(SpeakerResult.Ok(state(audiobookId = null, state = "idle")))
        session.cast().join()

        val mode = session.mode.value!!
        assertFalse(mode.connecting)
        assertEquals(0, mode.misses)
        assertFalse(mode.seenOurs)
        // The hand-off position until the first poll says otherwise.
        assertEquals(90.0, mode.positionS, 1e-9)
    }

    @Test
    fun `a refused play opens the gate, says why and resumes the phone`() = sessionTest { session ->
        stubPlay(SpeakerResult.Failed("speaker_account_not_linked", 409))
        session.cast(wasPlaying = true).join()

        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        assertEquals(speakerErrorMessage("speaker_account_not_linked"), session.error.value)
        assertEquals(1, resumedLocal)
    }

    @Test
    fun `a refused play does not start a phone that was paused`() = sessionTest { session ->
        stubPlay(SpeakerResult.Failed(null, null))
        session.cast(wasPlaying = false).join()

        assertEquals(SPEAKER_OFFLINE_MESSAGE, session.error.value)
        assertEquals(0, resumedLocal)
    }

    @Test
    fun `a hand-off that fails before play asks nothing of the speaker`() = sessionTest { session ->
        stubPlay()
        session.castToSpeaker(target, kitchen, handOff = { error("controller gone") }, resumeLocal = {}).join()

        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        assertNotNull(session.error.value)
        coVerify(exactly = 0) { speakers.play(any(), any()) }
    }

    @Test
    fun `the same speaker again is a no-op`() = sessionTest { session ->
        stubPlay()
        session.cast().join()
        session.cast().join()
        coVerify(exactly = 1) { speakers.play(any(), any()) }
    }

    @Test
    fun `moving to a second speaker stops the first and hands off its position`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        session.cast(player = kitchen).join()
        serverPosition = ServerPosition(audioPositionMs = 250_000, deviceId = "music-assistant:abc")
        events.clear()
        val known = mutableListOf<Long?>()

        session.cast(player = lounge, known = known).join()

        assertEquals(listOf("command:stop", "read-server", "handoff(gate=true)", "play"), events)
        // The flush writes where the first speaker got to, not the phone's
        // stale clock, which the way back has not been applied to yet.
        assertEquals(listOf<Long?>(250_000L), known)
        assertEquals("media_player.lounge", session.mode.value!!.playerId)
        assertTrue(session.suppressesWritesFor("pair_7"))
    }

    // ---- polling --------------------------------------------------------

    @Test
    fun `an observed speaker is polled every five seconds`() = sessionTest { session ->
        stubPlay()
        coEvery { speakers.state(any()) } returns SpeakerResult.Ok(state(positionS = 140.0))
        session.setObserved(true)
        session.cast().join()

        advanceTimeBy(SpeakerModeRules.POLL_MS - 1)
        coVerify(exactly = 0) { speakers.state(any()) }
        advanceTimeBy(2)
        coVerify(exactly = 1) { speakers.state("media_player.kitchen") }
        assertEquals(140.0, session.mode.value!!.positionS, 1e-9)
    }

    @Test
    fun `off screen it is polled slowly, and at once when the player comes back`() = sessionTest { session ->
        stubPlay()
        coEvery { speakers.state(any()) } returns SpeakerResult.Ok(state())
        session.cast().join()

        advanceTimeBy(SpeakerModeRules.POLL_MS * 3)
        coVerify(exactly = 0) { speakers.state(any()) }

        session.setObserved(true)
        runCurrent()
        coVerify(exactly = 1) { speakers.state(any()) }

        session.setObserved(false)
        advanceTimeBy(SpeakerModeRules.POLL_MS + 1) // the observed wait already running
        advanceTimeBy(SpeakerModeRules.BACKGROUND_POLL_MS - SpeakerModeRules.POLL_MS)
        coVerify(exactly = 2) { speakers.state(any()) }
        advanceTimeBy(SpeakerModeRules.BACKGROUND_POLL_MS)
        coVerify(exactly = 3) { speakers.state(any()) }
    }

    @Test
    fun `two polls on something else leave speaker mode without stopping it`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        coEvery { speakers.state(any()) } returns SpeakerResult.Ok(state(audiobookId = null))
        serverPosition = ServerPosition(audioPositionMs = 300_000, deviceId = "music-assistant:abc")
        val exits = mutableListOf<SpeakerExit>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { session.exits.collect { exits += it } }
        session.setObserved(true)
        session.cast().join()

        advanceTimeBy(SpeakerModeRules.POLL_MS + 1)
        assertNotNull(session.mode.value)
        assertEquals(1, session.mode.value!!.misses)
        assertTrue(session.suppressesWritesFor("pair_7"))

        advanceTimeBy(SpeakerModeRules.POLL_MS)
        runCurrent()

        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        // Somebody else's listening now: no stop.
        coVerify(exactly = 0) { speakers.command(any(), "stop", any(), any()) }
        assertEquals(listOf(SpeakerExit("pair_7", 12, 300_000L, resume = false)), exits)
    }

    @Test
    fun `three failed polls give up on the speaker and say why`() = sessionTest { session ->
        stubPlay()
        coEvery { speakers.state(any()) } returns SpeakerResult.Failed("speaker_unreachable", 502)
        session.setObserved(true)
        session.cast().join()

        advanceTimeBy(SpeakerModeRules.POLL_MS * 2 + 1)
        assertEquals(2, session.mode.value!!.errors)
        advanceTimeBy(SpeakerModeRules.POLL_MS)
        runCurrent()

        assertNull(session.mode.value)
        assertEquals(speakerErrorMessage("speaker_unreachable"), session.error.value)
        coVerify(exactly = 0) { speakers.command(any(), "stop", any(), any()) }
    }

    @Test
    fun `a good poll clears the error count`() = sessionTest { session ->
        stubPlay()
        coEvery { speakers.state(any()) } returnsMany listOf(
            SpeakerResult.Failed(null, null), SpeakerResult.Failed(null, null), SpeakerResult.Ok(state()),
        )
        session.setObserved(true)
        session.cast().join()
        advanceTimeBy(SpeakerModeRules.POLL_MS * 3 + 1)
        assertEquals(0, session.mode.value!!.errors)
    }

    // ---- the way back ---------------------------------------------------

    @Test
    fun `This phone stops the speaker, waits the grace, then re-reads the server`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        serverPosition = ServerPosition(audioPositionMs = 222_000, deviceId = "music-assistant:abc")
        val exits = mutableListOf<SpeakerExit>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { session.exits.collect { exits += it } }
        session.cast().join()
        events.clear()
        val stoppedAt = testScheduler.currentTime

        session.returnToPhone().join()

        assertEquals(listOf("command:stop", "read-server"), events)
        assertEquals(stoppedAt + SpeakerModeRules.STOP_GRACE_MS, serverReads.single())
        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        // The speaker was playing, so the phone carries on.
        assertEquals(listOf(SpeakerExit("pair_7", 12, 222_000L, resume = true)), exits)
    }

    @Test
    fun `a record that still names this phone keeps the polled position`() = sessionTest { session ->
        stubPlay(SpeakerResult.Ok(state(state = "paused", positionS = 500.0)))
        stubCommands()
        serverPosition = ServerPosition(audioPositionMs = 90_000, deviceId = "phone-1")
        val exits = mutableListOf<SpeakerExit>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { session.exits.collect { exits += it } }
        session.cast().join()

        session.returnToPhone().join()

        // Paused on the speaker: back on the phone, paused, at 500 s, not at
        // the 90 s hand-off write the record still holds.
        assertEquals(listOf(SpeakerExit("pair_7", 12, 500_000L, resume = false)), exits)
    }

    @Test
    fun `nothing happens coming back when there is no speaker`() = sessionTest { session ->
        stubCommands()
        session.returnToPhone().join()
        coVerify(exactly = 0) { speakers.command(any(), any(), any(), any()) }
        assertTrue(serverReads.isEmpty())
    }

    // ---- transport ------------------------------------------------------

    @Test
    fun `play and pause go to the speaker, shown at once`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        session.cast().join()
        events.clear()

        session.togglePlayPause()
        assertEquals("paused", session.mode.value!!.state)
        runCurrent()
        session.togglePlayPause()
        assertEquals("playing", session.mode.value!!.state)
        runCurrent()

        assertEquals(listOf("command:pause", "command:resume"), events)
    }

    @Test
    fun `seeks and skips are one whole-second seek each, from where the speaker is`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        session.cast().join()
        advanceTimeBy(10_000) // playing: 100 s + 10 s

        session.skipBy(30.0)
        runCurrent()
        coVerify { speakers.command("media_player.kitchen", "seek", 140.0, null) }
        assertEquals(140.0, session.mode.value!!.positionS, 1e-9)

        session.seekTo(4000.0)
        runCurrent()
        coVerify { speakers.command("media_player.kitchen", "seek", 3600.0, null) }
    }

    @Test
    fun `volume is clamped to 0-100`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        session.cast().join()

        session.setVolume(140)
        runCurrent()
        coVerify { speakers.command("media_player.kitchen", "volume", null, 100) }
        assertEquals(100, session.mode.value!!.volume)
        session.setVolume(-3)
        runCurrent()
        coVerify { speakers.command("media_player.kitchen", "volume", null, 0) }
    }

    @Test
    fun `a refused command is shown but does not end speaker mode`() = sessionTest { session ->
        stubPlay()
        stubCommands(SpeakerResult.Failed("speaker_not_playing_yours", 409))
        session.cast().join()

        session.togglePlayPause()
        runCurrent()

        assertEquals(speakerErrorMessage("speaker_not_playing_yours"), session.error.value)
        assertNotNull(session.mode.value)
        session.clearError()
        assertNull(session.error.value)
    }

    @Test
    fun `transport does nothing without a speaker`() = sessionTest { session ->
        stubCommands()
        session.togglePlayPause()
        session.seekTo(10.0)
        session.skipBy(30.0)
        session.setVolume(10)
        runCurrent()
        coVerify(exactly = 0) { speakers.command(any(), any(), any(), any()) }
    }

    @Test
    fun `the position shown moves with the speaker`() = sessionTest { session ->
        stubPlay()
        session.cast().join()
        assertEquals(100_000L, session.positionMsFor("pair_7"))
        advanceTimeBy(2_500)
        assertEquals(102_500L, session.positionMsFor("pair_7"))
        assertNull(session.positionMsFor("pair_8"))
    }

    @Test
    fun `offered and the list come from the repository`() = sessionTest { session ->
        coEvery { speakers.isOffered() } returns true
        coEvery { speakers.speakers() } returns SpeakerResult.Failed(null, null)
        assertTrue(session.isOffered())
        assertTrue(session.listSpeakers() is SpeakerResult.Failed)
    }

    // ---- signing out ----------------------------------------------------

    @Test
    fun `signing out ends speaker mode without stopping the speaker or writing`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        val tokens = MutableStateFlow<String?>("access-a")
        val exits = mutableListOf<SpeakerExit>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { session.exits.collect { exits += it } }
        session.followSignOut(tokens)
        session.cast().join()
        runCurrent()
        assertTrue(session.suppressesWritesFor("pair_7"))

        tokens.value = null
        runCurrent()

        // The next account must not inherit the gate; the speaker carries on
        // and its provider keeps writing, as for an app restart.
        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        coVerify(exactly = 0) { speakers.command(any(), any(), any(), any()) }
        // No server read and no exit: nothing moves or plays the phone's player.
        assertTrue(serverReads.isEmpty())
        assertTrue(exits.isEmpty())
    }

    @Test
    fun `a refreshed token is not a sign-out`() = sessionTest { session ->
        stubPlay()
        val tokens = MutableStateFlow<String?>("access-a")
        session.followSignOut(tokens)
        session.cast().join()

        tokens.value = "access-b"
        runCurrent()

        assertNotNull(session.mode.value)
        assertTrue(session.suppressesWritesFor("pair_7"))
    }

    @Test
    fun `signing out mid hand-off still leaves the gate open`() = sessionTest { session ->
        stubPlay()
        val tokens = MutableStateFlow<String?>("access-a")
        session.followSignOut(tokens)
        val handOffStarted = kotlinx.coroutines.CompletableDeferred<Unit>()
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val job = session.castToSpeaker(
            target, kitchen,
            handOff = {
                handOffStarted.complete(Unit)
                release.await()
                HandOff(positionMs = 90_000, wasPlaying = true)
            },
            resumeLocal = {},
        )
        runCurrent()
        assertTrue(handOffStarted.isCompleted)

        tokens.value = null
        runCurrent()
        release.complete(Unit)
        job.join()
        runCurrent()

        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
    }


    // ---- Google Cast takes over -----------------------------------------

    @Test
    fun `Cast taking over comes back the normal way and says whether to carry on`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        serverPosition = ServerPosition(audioPositionMs = 222_000, deviceId = "music-assistant:abc")
        val exits = mutableListOf<SpeakerExit>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) { session.exits.collect { exits += it } }
        session.cast().join()
        events.clear()
        val stoppedAt = testScheduler.currentTime

        val back = session.leaveForCast("pair_7").await()

        // Stop, the grace for the provider's stop-write, re-read: "This phone".
        assertEquals(listOf("command:stop", "read-server"), events)
        assertEquals(stoppedAt + SpeakerModeRules.STOP_GRACE_MS, serverReads.single())
        assertNull(session.mode.value)
        assertFalse(session.suppressesWritesFor("pair_7"))
        // The caller learns the speaker was playing, so Cast carries on...
        assertEquals(SpeakerExit("pair_7", 12, 222_000L, resume = true), back)
        // ...but the announced exit does not start the phone: Cast plays it.
        assertEquals(listOf(SpeakerExit("pair_7", 12, 222_000L, resume = false)), exits)
    }

    @Test
    fun `Cast taking over another book leaves the speaker alone`() = sessionTest { session ->
        stubPlay()
        stubCommands()
        session.cast().join()

        assertNull(session.leaveForCast("pair_8").await())
        assertNull(session.leaveForCast(null).await())

        coVerify(exactly = 0) { speakers.command(any(), "stop", any(), any()) }
        assertTrue(session.suppressesWritesFor("pair_7"))
    }

    @Test
    fun `Cast taking over with no speaker does nothing`() = sessionTest { session ->
        stubCommands()
        assertNull(session.leaveForCast("pair_7").await())
        coVerify(exactly = 0) { speakers.command(any(), any(), any(), any()) }
        assertTrue(serverReads.isEmpty())
    }

}
