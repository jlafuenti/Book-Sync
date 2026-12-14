package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerStateResponse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure half of "Play on Music Assistant speakers" on Android: how a
 * speaker's polled state folds into speaker mode, where it is between polls,
 * and where the phone picks up when the book comes back. Mirrors the web's
 * `applySpeakerState` / `remotePositionOf` / `leaveRemote` in
 * AudioPlayerContext.jsx; docs/position-sync-contract.md, "Playing on a speaker".
 */
class SpeakerModeRulesTest {

    private val t0 = 1_800_000_000_000L

    private fun mode(
        state: String = "playing",
        positionS: Double = 100.0,
        sampledAtMs: Long = t0,
        durationS: Double = 3600.0,
        misses: Int = 0,
        errors: Int = 0,
        seenOurs: Boolean = true,
        volume: Int? = 40,
    ) = SpeakerMode(
        playerId = "media_player.kitchen",
        name = "Kitchen",
        mediaId = "pair_7",
        audiobookId = 12,
        state = state,
        positionS = positionS,
        sampledAtMs = sampledAtMs,
        durationS = durationS,
        volume = volume,
        connecting = false,
        misses = misses,
        errors = errors,
        seenOurs = seenOurs,
    )

    // ---- positionAt -------------------------------------------------------

    @Test
    fun `a playing speaker moves on between polls`() {
        assertEquals(103.5, SpeakerModeRules.positionAt(mode(), t0 + 3_500), 1e-9)
    }

    @Test
    fun `a paused speaker stays where it was sampled`() {
        assertEquals(100.0, SpeakerModeRules.positionAt(mode(state = "paused"), t0 + 60_000), 1e-9)
    }

    @Test
    fun `interpolation never runs past the end of the book`() {
        val m = mode(positionS = 3598.0)
        assertEquals(3600.0, SpeakerModeRules.positionAt(m, t0 + 10_000), 1e-9)
    }

    @Test
    fun `an unknown duration does not cap the position`() {
        val m = mode(positionS = 10.0, durationS = 0.0)
        assertEquals(20.0, SpeakerModeRules.positionAt(m, t0 + 10_000), 1e-9)
    }

    @Test
    fun `a clock that went backwards does not rewind the position`() {
        assertEquals(100.0, SpeakerModeRules.positionAt(mode(), t0 - 5_000), 1e-9)
    }

    // ---- applyState -------------------------------------------------------

    private fun st(
        state: String = "playing",
        audiobookId: Int? = 12,
        positionS: Double? = 250.0,
        updatedAt: Double? = null,
        durationS: Double? = 3700.0,
        volume: Int? = 55,
    ) = SpeakerStateResponse(
        state = state,
        position_s = positionS,
        position_updated_at = updatedAt,
        duration_s = durationS,
        audiobook_id = audiobookId,
        title = null,
        volume = volume,
    )

    @Test
    fun `a poll on our book takes its position, duration and volume and clears the counters`() {
        val (next, ours) = SpeakerModeRules.applyState(
            mode(misses = 1, errors = 2, seenOurs = false).copy(connecting = true),
            st(), nowMs = t0 + 5_000,
        )
        assertTrue(ours)
        assertEquals(250.0, next.positionS, 1e-9)
        assertEquals(t0 + 5_000, next.sampledAtMs)
        assertEquals(3700.0, next.durationS, 1e-9)
        assertEquals(55, next.volume)
        assertEquals("playing", next.state)
        assertEquals(0, next.misses)
        assertEquals(0, next.errors)
        assertFalse(next.connecting)
        assertTrue(next.seenOurs)
    }

    @Test
    fun `a playing sample is advanced by the plausible lag since Music Assistant took it`() {
        val nowMs = t0 + 5_000
        val (next, _) = SpeakerModeRules.applyState(
            mode(), st(updatedAt = (nowMs - 2_000) / 1000.0), nowMs,
        )
        assertEquals(252.0, next.positionS, 1e-6)
    }

    @Test
    fun `an implausible lag (skewed clock) is ignored`() {
        val nowMs = t0 + 5_000
        val ahead = SpeakerModeRules.applyState(mode(), st(updatedAt = (nowMs + 30_000) / 1000.0), nowMs).first
        val ancient = SpeakerModeRules.applyState(mode(), st(updatedAt = (nowMs - 120_000) / 1000.0), nowMs).first
        assertEquals(250.0, ahead.positionS, 1e-9)
        assertEquals(250.0, ancient.positionS, 1e-9)
    }

    @Test
    fun `a paused sample is not advanced by lag`() {
        val nowMs = t0 + 5_000
        val (next, _) = SpeakerModeRules.applyState(
            mode(), st(state = "paused", updatedAt = (nowMs - 2_000) / 1000.0), nowMs,
        )
        assertEquals(250.0, next.positionS, 1e-9)
        assertEquals("paused", next.state)
    }

    @Test
    fun `a sample without a position keeps the interpolated one`() {
        val nowMs = t0 + 4_000
        val (next, ours) = SpeakerModeRules.applyState(mode(), st(positionS = null), nowMs)
        assertTrue(ours)
        assertEquals(104.0, next.positionS, 1e-9)
    }

    @Test
    fun `a missing duration or volume keeps the previous ones`() {
        val (next, _) = SpeakerModeRules.applyState(mode(), st(durationS = null, volume = null), t0)
        assertEquals(3600.0, next.durationS, 1e-9)
        assertEquals(40, next.volume)
    }

    @Test
    fun `another book, or the book through someone else's provider, is a miss`() {
        // The server reports audiobook_id null for anything not played through
        // this person's provider (speaker_not_playing_yours territory).
        for (other in listOf(st(audiobookId = 99), st(audiobookId = null))) {
            val (next, ours) = SpeakerModeRules.applyState(mode(misses = 1, errors = 2), other, t0)
            assertFalse(ours)
            assertEquals(2, next.misses)
            assertEquals(0, next.errors)
            // The position is left alone: a miss says nothing about our book.
            assertEquals(100.0, next.positionS, 1e-9)
            assertEquals(55, next.volume)
        }
    }

    @Test
    fun `an idle speaker on our book is a miss too`() {
        val (next, ours) = SpeakerModeRules.applyState(mode(), st(state = "idle"), t0)
        assertFalse(ours)
        assertEquals(1, next.misses)
    }

    @Test
    fun `two misses leave speaker mode, one does not`() {
        assertFalse(SpeakerModeRules.shouldLeave(mode(misses = 1)))
        assertTrue(SpeakerModeRules.shouldLeave(mode(misses = 2)))
        assertFalse(SpeakerModeRules.shouldLeave(mode(errors = 2)))
        assertTrue(SpeakerModeRules.shouldLeave(mode(errors = 3)))
    }

    // ---- seek target ------------------------------------------------------

    @Test
    fun `a seek is whole seconds, inside the book`() {
        assertEquals(42.0, SpeakerModeRules.seekTarget(mode(), 41.6), 1e-9)
        assertEquals(0.0, SpeakerModeRules.seekTarget(mode(), -30.0), 1e-9)
        assertEquals(3600.0, SpeakerModeRules.seekTarget(mode(), 4000.0), 1e-9)
        assertEquals(4000.0, SpeakerModeRules.seekTarget(mode(durationS = 0.0), 4000.0), 1e-9)
    }

    // ---- return to the phone ----------------------------------------------

    @Test
    fun `coming back uses the server position once it no longer names this phone`() {
        val target = SpeakerModeRules.returnPositionS(
            mode(), polledS = 300.0,
            server = ServerPosition(audioPositionMs = 290_000, deviceId = "music-assistant:abc"),
            thisDeviceId = "phone-1",
        )
        assertEquals(290.0, target, 1e-9)
    }

    @Test
    fun `coming back uses the polled position while the record still names this phone`() {
        // The provider's stop-write has not landed: the record is still our
        // hand-off write, and using it would rewind the listener.
        val target = SpeakerModeRules.returnPositionS(
            mode(), polledS = 300.0,
            server = ServerPosition(audioPositionMs = 100_000, deviceId = "phone-1"),
            thisDeviceId = "phone-1",
        )
        assertEquals(300.0, target, 1e-9)
    }

    @Test
    fun `a speaker never seen on our book defers to the server even if it names this phone`() {
        val target = SpeakerModeRules.returnPositionS(
            mode(seenOurs = false), polledS = 300.0,
            server = ServerPosition(audioPositionMs = 100_000, deviceId = "phone-1"),
            thisDeviceId = "phone-1",
        )
        assertEquals(100.0, target, 1e-9)
    }

    @Test
    fun `offline, or no position on the server, keeps the polled position`() {
        assertEquals(300.0, SpeakerModeRules.returnPositionS(mode(), 300.0, null, "phone-1"), 1e-9)
        assertEquals(
            300.0,
            SpeakerModeRules.returnPositionS(
                mode(), 300.0, ServerPosition(audioPositionMs = null, deviceId = "music-assistant:abc"), "phone-1",
            ),
            1e-9,
        )
    }

    @Test
    fun `the constants match the web player`() {
        assertEquals(5_000L, SpeakerModeRules.POLL_MS)
        assertEquals(1_500L, SpeakerModeRules.STOP_GRACE_MS)
        assertEquals(2, SpeakerModeRules.MISS_LIMIT)
        assertEquals(3, SpeakerModeRules.ERROR_LIMIT)
    }

    @Test
    fun `isPlaying follows the speaker, not the phone`() {
        assertTrue(mode(state = "playing").isPlaying)
        assertFalse(mode(state = "paused").isPlaying)
        assertFalse(mode(state = "idle").isPlaying)
        assertNull(mode().copy(volume = null).volume)
    }
}
