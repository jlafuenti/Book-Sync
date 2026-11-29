package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerListResponse
import com.booksync.data.remote.dto.SpeakerPlayerDto
import com.booksync.data.repository.SpeakerResult

/**
 * What the player's speaker picker shows (issue #966), as plain functions:
 * `PlayerScreen.kt`'s Compose half is not unit-testable in this module. Mirrors
 * `web/src/components/SpeakerPicker.jsx`.
 */
sealed interface SpeakerPickerState {
    /** Asking the server which speakers Music Assistant has. */
    data object Loading : SpeakerPickerState

    /** Speakers to choose from. */
    data class Ready(val players: List<SpeakerPlayerDto>) : SpeakerPickerState

    /** Nothing to choose: why, in words. */
    data class Note(val message: String) : SpeakerPickerState
}

fun speakerPickerState(result: SpeakerResult<SpeakerListResponse>): SpeakerPickerState = when (result) {
    is SpeakerResult.Failed -> SpeakerPickerState.Note(speakerFailureMessage(result))
    is SpeakerResult.Ok -> when {
        !result.value.configured ->
            SpeakerPickerState.Note("Music Assistant speakers are not set up on this server.")
        result.value.players.isEmpty() -> SpeakerPickerState.Note("No speakers found in Music Assistant.")
        else -> SpeakerPickerState.Ready(result.value.players)
    }
}

private val STATE_LABEL = mapOf("playing" to "Playing", "paused" to "Paused", "idle" to "Idle")

/** The small line under a speaker's name in the picker. */
fun speakerStateLabel(player: SpeakerPlayerDto): String =
    if (!player.available) "Unavailable" else STATE_LABEL[player.state] ?: player.state

/** The line the player shows while a speaker has the book. */
fun speakerStatusLine(mode: SpeakerMode): String = when {
    mode.leaving -> "Coming back to this phone…"
    mode.connecting -> "Connecting to ${mode.name}…"
    else -> "Playing on ${mode.name}"
}

/**
 * What the mini player shows in place of its play/pause button while a
 * speaker has the book it is showing ([mediaId]); null for the ordinary
 * button. The phone refuses play for that book, so a play button there would
 * do nothing; the line says why, and tapping the bar opens the full player,
 * whose controls drive the speaker.
 */
fun miniPlayerSpeakerLine(mediaId: String?, mode: SpeakerMode?): String? =
    mode?.takeIf { mediaId != null && it.mediaId == mediaId }?.let(::speakerStatusLine)

/**
 * Whether the speaker button can be pressed.
 *
 * Not while the restore seek is parked ([loading]): the phone's position is
 * not known yet, and it is what the hand-off writes. Not during a Google Cast
 * session either, which has the book already; Cast itself is untouched by
 * this feature. And not offline: a speaker streams from Tandem's server, so
 * unlike Cast it needs no download, but the phone has to reach the server to
 * drive it.
 */
fun speakerButtonEnabled(loading: Boolean, isCasting: Boolean, isOnline: Boolean): Boolean =
    !loading && !isCasting && isOnline

/** Whether the player's transport does anything while [mode]'s speaker has the book. */
fun speakerTransportEnabled(mode: SpeakerMode, isOnline: Boolean): Boolean = isOnline && !mode.connecting
