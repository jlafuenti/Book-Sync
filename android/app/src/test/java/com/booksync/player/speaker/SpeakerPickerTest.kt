package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerListResponse
import com.booksync.data.remote.dto.SpeakerPlayerDto
import com.booksync.data.repository.SpeakerResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * What the player's speaker picker shows (issue #966). Mirrors
 * `web/src/components/SpeakerPicker.jsx`; the Compose half is not unit-testable
 * here, so the choices live in plain functions.
 */
class SpeakerPickerTest {

    private val kitchen = SpeakerPlayerDto(id = "a", name = "Kitchen", available = true, state = "idle")

    @Test
    fun `speakers are listed`() {
        val state = speakerPickerState(SpeakerResult.Ok(SpeakerListResponse(true, listOf(kitchen))))
        assertEquals(SpeakerPickerState.Ready(listOf(kitchen)), state)
    }

    @Test
    fun `not set up, none found and failures are notes`() {
        assertEquals(
            SpeakerPickerState.Note("Music Assistant speakers are not set up on this server."),
            speakerPickerState(SpeakerResult.Ok(SpeakerListResponse(configured = false))),
        )
        assertEquals(
            SpeakerPickerState.Note("No speakers found in Music Assistant."),
            speakerPickerState(SpeakerResult.Ok(SpeakerListResponse(configured = true))),
        )
        assertEquals(
            SpeakerPickerState.Note(speakerErrorMessage("speaker_auth_failed")),
            speakerPickerState(SpeakerResult.Failed("speaker_auth_failed", 401)),
        )
        assertEquals(
            SpeakerPickerState.Note(SPEAKER_OFFLINE_MESSAGE),
            speakerPickerState(SpeakerResult.Failed(null, null)),
        )
    }

    @Test
    fun `each speaker says what it is doing`() {
        assertEquals("Idle", speakerStateLabel(kitchen))
        assertEquals("Playing", speakerStateLabel(kitchen.copy(state = "playing")))
        assertEquals("Paused", speakerStateLabel(kitchen.copy(state = "paused")))
        assertEquals("buffering", speakerStateLabel(kitchen.copy(state = "buffering")))
        assertEquals("Unavailable", speakerStateLabel(kitchen.copy(available = false, state = "playing")))
    }

    @Test
    fun `the player says where the book is`() {
        val mode = SpeakerMode(
            playerId = "a", name = "Kitchen", mediaId = "pair_7", audiobookId = 12, state = "playing",
            positionS = 0.0, sampledAtMs = 0, durationS = 0.0, volume = null, connecting = false,
            misses = 0, errors = 0, seenOurs = true,
        )
        assertEquals("Playing on Kitchen", speakerStatusLine(mode))
        assertEquals("Connecting to Kitchen…", speakerStatusLine(mode.copy(connecting = true)))
        assertEquals("Coming back to this phone…", speakerStatusLine(mode.copy(connecting = true, leaving = true)))
    }

    @Test
    fun `the speaker button needs a ready book, no Google Cast session and a connection`() {
        assertTrue(speakerButtonEnabled(loading = false, isCasting = false, isOnline = true))
        assertFalse(speakerButtonEnabled(loading = true, isCasting = false, isOnline = true))
        assertFalse(speakerButtonEnabled(loading = false, isCasting = true, isOnline = true))
        assertFalse(speakerButtonEnabled(loading = false, isCasting = false, isOnline = false))
    }

    @Test
    fun `on a speaker the transport needs a connection and a settled hand-off`() {
        val mode = SpeakerMode(
            playerId = "a", name = "Kitchen", mediaId = "pair_7", audiobookId = 12, state = "playing",
            positionS = 0.0, sampledAtMs = 0, durationS = 0.0, volume = null, connecting = false,
            misses = 0, errors = 0, seenOurs = true,
        )
        assertTrue(speakerTransportEnabled(mode, isOnline = true))
        assertFalse(speakerTransportEnabled(mode, isOnline = false))
        assertFalse(speakerTransportEnabled(mode.copy(connecting = true), isOnline = true))
    }

    @Test
    fun `the mini player says where the book is instead of offering play`() {
        val mode = SpeakerMode(
            playerId = "a", name = "Kitchen", mediaId = "pair_7", audiobookId = 12, state = "paused",
            positionS = 0.0, sampledAtMs = 0, durationS = 0.0, volume = null, connecting = false,
            misses = 0, errors = 0, seenOurs = true,
        )
        // Paused on the speaker too: play from the phone is refused either way.
        assertEquals("Playing on Kitchen", miniPlayerSpeakerLine("pair_7", mode))
        assertEquals("Connecting to Kitchen…", miniPlayerSpeakerLine("pair_7", mode.copy(connecting = true)))
        // Another book in the mini player, or no speaker: the ordinary button.
        assertNull(miniPlayerSpeakerLine("pair_8", mode))
        assertNull(miniPlayerSpeakerLine(null, mode))
        assertNull(miniPlayerSpeakerLine("pair_7", null))
    }

}
