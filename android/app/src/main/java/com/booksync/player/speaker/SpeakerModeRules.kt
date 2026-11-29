package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerStateResponse
import kotlin.math.roundToLong

/**
 * Speaker mode: a Music Assistant speaker has this book (issue #966).
 *
 * While it does, the Tandem provider inside Music Assistant is the only writer
 * of the position; the phone writes none (docs/position-sync-contract.md,
 * "Playing on a speaker"). Held in memory only, by [SpeakerSession]: an app
 * restart ends it, and the speaker carries on and keeps writing.
 *
 * Mirrors the web player's remote record in `AudioPlayerContext.jsx`.
 *
 * @property mediaId the phone's media id for the book ("pair_7",
 *   "audiobook_12"): what the position writers are gated on.
 * @property positionS where the speaker was at [sampledAtMs] (phone clock).
 * @property misses consecutive polls that showed the speaker on something else.
 * @property errors consecutive polls that failed outright.
 * @property seenOurs whether any poll has shown the speaker on our book; until
 *   then the polled position is only the hand-off position.
 */
data class SpeakerMode(
    val playerId: String,
    val name: String,
    val mediaId: String,
    val audiobookId: Int,
    val state: String,
    val positionS: Double,
    val sampledAtMs: Long,
    val durationS: Double,
    val volume: Int?,
    val connecting: Boolean,
    val misses: Int,
    val errors: Int,
    val seenOurs: Boolean,
    val leaving: Boolean = false,
) {
    /** What the play/pause button shows: the speaker's state, not the phone's. */
    val isPlaying: Boolean get() = state == STATE_PLAYING
}

/** The server's record for the book, as far as coming back needs it. */
data class ServerPosition(val audioPositionMs: Int?, val deviceId: String?)

private const val STATE_PLAYING = "playing"
private const val STATE_IDLE = "idle"

/**
 * The decisions, kept pure so they are tested without a session, a clock or a
 * network (the Compose and service glue around them is not unit-testable here).
 */
object SpeakerModeRules {
    /** How often the speaker's state is polled while the player is on screen. Web: SPEAKER_POLL_MS. */
    const val POLL_MS = 5_000L

    /**
     * How often it is polled while the player is *not* on screen. The web stops
     * polling in a hidden tab; the phone keeps a slow poll so speaker mode (and
     * the write gate that comes with it) ends within about a minute of the
     * speaker moving on, even with the app in the background.
     */
    const val BACKGROUND_POLL_MS = 30_000L

    /** After `stop`, how long the provider's stop-write gets before the server is re-read. Web: SPEAKER_STOP_GRACE_MS. */
    const val STOP_GRACE_MS = 1_500L

    /** Consecutive polls on something else before speaker mode ends. One is not enough: MA reports the old item for a moment while it switches. */
    const val MISS_LIMIT = 2

    /** Consecutive failed polls before giving up on the speaker. */
    const val ERROR_LIMIT = 3

    /** Music Assistant's sample time is its own clock; a lag beyond this is a skewed clock, not a lag. */
    private const val MAX_LAG_S = 60.0

    /** Where the speaker is now, by its last sample: moving while it plays, never past the end. */
    fun positionAt(mode: SpeakerMode, nowMs: Long): Double {
        var pos = mode.positionS
        if (mode.state == STATE_PLAYING) pos += maxOf(0L, nowMs - mode.sampledAtMs) / 1000.0
        return if (mode.durationS > 0) minOf(pos, mode.durationS) else pos
    }

    /**
     * Fold one `/state` (or `/play`) answer into [mode]. The boolean is whether
     * the speaker is on our book; when it is not, that is a miss and the
     * position is left alone. `audiobook_id` is null whenever the speaker plays
     * through somebody else's provider, so that counts as a miss too.
     */
    fun applyState(mode: SpeakerMode, st: SpeakerStateResponse, nowMs: Long): Pair<SpeakerMode, Boolean> {
        val volume = st.volume ?: mode.volume
        val onOurs = st.audiobook_id == mode.audiobookId && st.state != STATE_IDLE
        if (!onOurs) {
            return mode.copy(volume = volume, connecting = false, misses = mode.misses + 1, errors = 0) to false
        }
        var positionS = st.position_s ?: positionAt(mode, nowMs)
        val sampledAt = st.position_updated_at
        if (st.state == STATE_PLAYING && st.position_s != null && sampledAt != null) {
            val lag = nowMs / 1000.0 - sampledAt
            if (lag > 0 && lag <= MAX_LAG_S) positionS += lag
        }
        val duration = st.duration_s?.takeIf { it > 0 } ?: mode.durationS
        return mode.copy(
            state = st.state,
            positionS = positionS,
            sampledAtMs = nowMs,
            durationS = duration,
            volume = volume,
            connecting = false,
            misses = 0,
            errors = 0,
            seenOurs = true,
        ) to true
    }

    /** Whether polling has seen enough to leave speaker mode (without stopping the speaker). */
    fun shouldLeave(mode: SpeakerMode): Boolean =
        mode.misses >= MISS_LIMIT || mode.errors >= ERROR_LIMIT

    /** A seek or skip on the speaker: whole seconds (what Music Assistant seeks by), inside the book. */
    fun seekTarget(mode: SpeakerMode, toSeconds: Double): Double {
        val max = if (mode.durationS > 0) mode.durationS else Double.MAX_VALUE
        return toSeconds.coerceIn(0.0, max).roundToLong().toDouble().coerceAtMost(max)
    }

    /**
     * Where the phone picks up when the book comes back from the speaker.
     *
     * The server is the source of truth once the provider's stop-write has
     * landed, which shows as a record that no longer names this phone. While it
     * still names this phone, the record is our own hand-off write and the last
     * polled speaker position is the better answer: using the record would
     * rewind the listener to where the hand-off began. A speaker never seen on
     * our book has no polled position worth keeping, so the server wins then.
     * Offline (no record), the polled position is all there is.
     */
    fun returnPositionS(
        mode: SpeakerMode,
        polledS: Double,
        server: ServerPosition?,
        thisDeviceId: String,
    ): Double {
        val serverS = server?.audioPositionMs?.let { it / 1000.0 } ?: return polledS
        val stillOurs = server.deviceId != null && server.deviceId == thisDeviceId
        return if (!stillOurs || !mode.seenOurs) serverS else polledS
    }
}
