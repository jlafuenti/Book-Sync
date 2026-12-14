package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerListResponse
import com.booksync.data.remote.dto.SpeakerPlayerDto
import com.booksync.data.repository.SpeakerRepository
import com.booksync.data.repository.SpeakerResult
import com.booksync.di.ApplicationScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import javax.inject.Inject
import javax.inject.Singleton
import kotlin.math.roundToLong

/**
 * The book the player wants to hand to a speaker.
 *
 * @property mediaId the phone's media id ("pair_7" / "audiobook_12"), which is
 *   what [SpeakerSession.suppressesWritesFor] is asked with.
 * @property positionScope / [positionId] where the position lives:
 *   `pair/{pairId}` for a paired book, `audiobook/{id}` for a standalone one.
 */
data class SpeakerTarget(
    val mediaId: String,
    val audiobookId: Int,
    val positionScope: String,
    val positionId: Int,
    val durationS: Double,
)

/** What the hand-off did on the phone: where it paused, and whether it had been playing. */
data class HandOff(val positionMs: Long, val wasPlaying: Boolean)

/**
 * Speaker mode is over and the book is the phone's again: seek the local player
 * to [positionMs] (without a seek flush) and play if [resume].
 */
data class SpeakerExit(val mediaId: String, val audiobookId: Int, val positionMs: Long, val resume: Boolean)

/** The server's record for a book, and this phone's device id: what coming back compares. */
interface SpeakerPositionSource {
    val deviceId: String

    /** The record, or null when there is none or the server cannot be reached. */
    suspend fun serverPosition(scope: String, id: Int): ServerPosition?
}

/**
 * "Play on Music Assistant speakers" on the phone (issue #966): one speaker
 * session for the process, mirroring the web player's remote mode
 * (`castToSpeaker` / `returnToDevice` in `AudioPlayerContext.jsx`).
 *
 * **Who writes the position.** While a speaker has a book, the Tandem provider
 * inside Music Assistant writes it, every 30 s and on pause and stop. The phone
 * must write none — no heartbeat, no pause or seek write, no teardown flush —
 * or its stale clock drags the record back (docs/position-sync-contract.md,
 * "Playing on a speaker"). Every phone writer asks [suppressesWritesFor] first:
 * `AudioPlayerService.saveCurrentPositionForAuto` (heartbeat, 30-min tick,
 * pause/stop, seek flush, natural end, Cast switch, controller disconnect,
 * onDestroy) and `PlayerViewModel.saveBookmark` (teardown). The gate closes
 * before the hand-off pauses the phone and opens only once speaker mode is
 * over, and it covers only the book on the speaker.
 *
 * **Memory only.** Nothing here is persisted: an app restart ends speaker mode
 * and the speaker carries on, writing. Signing out ends it the same way
 * ([followSignOut]): the session is app-wide, so otherwise the next account
 * would find its writes for that book suppressed. Never touches the Music Assistant token
 * either; the server holds it.
 *
 * Unlike Google Cast on this phone, which serves the *downloaded* file over the
 * LAN, a speaker streams from Tandem's server, so the book need not be
 * downloaded; the phone does need to be online to drive it.
 */
@Singleton
class SpeakerSession @Inject constructor(
    private val speakers: SpeakerRepository,
    private val positions: SpeakerPositionSource,
    @param:ApplicationScope private val scope: CoroutineScope,
) {
    /** Wall clock; a test substitutes the scheduler's. */
    internal var clock: () -> Long = System::currentTimeMillis

    private val _mode = MutableStateFlow<SpeakerMode?>(null)

    /** The speaker that has a book, or null while the phone plays. */
    val mode: StateFlow<SpeakerMode?> = _mode.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)

    /** The last speaker failure, in words, until dismissed. */
    val error: StateFlow<String?> = _error.asStateFlow()

    // No replay: an exit nobody hears (the service is not running) needs no
    // seek, since there is no local player holding the book to move.
    private val _exits = MutableSharedFlow<SpeakerExit>(extraBufferCapacity = 4)

    /** Collected by `AudioPlayerService`, which owns the phone's player. */
    val exits: SharedFlow<SpeakerExit> = _exits.asSharedFlow()

    /** Whether the player screen is showing; it polls fast then, slowly otherwise. */
    private val observed = MutableStateFlow(false)

    /** The book whose writes are suppressed. Set before the hand-off pause, cleared when speaker mode ends. */
    @Volatile
    private var gateMediaId: String? = null

    @Volatile
    private var current: SpeakerTarget? = null

    // Hand-offs and returns run one at a time: switching speakers is a return
    // followed by a hand-off, and neither may interleave with another.
    private val transition = Mutex()
    private var pollJob: Job? = null

    /**
     * Whether a position write for [mediaId] must be dropped: a speaker has
     * that book, or is being handed it. Synchronous and cheap, for every writer.
     */
    fun suppressesWritesFor(mediaId: String?): Boolean = mediaId != null && mediaId == gateMediaId

    /** The speaker mode for [mediaId], or null when that book is on the phone. */
    fun modeFor(mediaId: String?): SpeakerMode? = _mode.value?.takeIf { mediaId != null && it.mediaId == mediaId }

    /** Where the speaker playing [mediaId] is now, interpolated; null when none is. */
    fun positionMsFor(mediaId: String?): Long? =
        modeFor(mediaId)?.let { (SpeakerModeRules.positionAt(it, clock()) * 1000).roundToLong() }

    /** Whether the player should offer speakers at all. Silent: false on any failure. */
    suspend fun isOffered(): Boolean = speakers.isOffered()

    /** The speakers Music Assistant offers this person, for the picker. */
    suspend fun listSpeakers(): SpeakerResult<SpeakerListResponse> = speakers.speakers()

    /** The player screen is showing (or not): poll every 5 s, or every 30 s. */
    fun setObserved(observed: Boolean) {
        this.observed.value = observed
    }

    fun clearError() {
        _error.value = null
    }

    /**
     * Hand [target] to [player]: (1) close the write gate, (2) [handOff] —
     * pause the phone and write its position through the ordinary save path,
     * *returning only once the write is done*, because Music Assistant resumes
     * from the server's copy and the last heartbeat may be 30 s old — (3) ask
     * the server to play, (4) speaker mode.
     *
     * [handOff] is given a known position when one speaker is being swapped for
     * another: the way back from the first has not been applied to the phone's
     * player yet, so its clock is stale and must not be what is written.
     *
     * A refusal at (3) opens the gate, says why, and resumes the phone with
     * [resumeLocal] if it had been playing.
     */
    fun castToSpeaker(
        target: SpeakerTarget,
        player: SpeakerPlayerDto,
        handOff: suspend (knownPositionMs: Long?) -> HandOff,
        resumeLocal: suspend () -> Unit,
    ): Job = scope.launch {
        transition.withLock {
            var knownPositionMs: Long? = null
            _mode.value?.let { active ->
                if (active.playerId == player.id && active.mediaId == target.mediaId) return@launch
                val exit = leaveLocked(resume = false, stopSpeaker = true)
                if (exit?.mediaId == target.mediaId) knownPositionMs = exit.positionMs
            }
            _error.value = null
            gateMediaId = target.mediaId
            val done = try {
                handOff(knownPositionMs)
            } catch (e: CancellationException) {
                gateMediaId = null
                throw e
            } catch (e: Exception) {
                gateMediaId = null
                _error.value = speakerErrorMessage(null)
                return@launch
            }
            current = target
            val now = clock()
            _mode.value = SpeakerMode(
                playerId = player.id,
                name = player.name.ifBlank { player.id },
                mediaId = target.mediaId,
                audiobookId = target.audiobookId,
                state = "playing",
                positionS = done.positionMs / 1000.0,
                sampledAtMs = now,
                durationS = target.durationS,
                volume = player.volume,
                connecting = true,
                misses = 0,
                errors = 0,
                seenOurs = false,
            )
            when (val res = speakers.play(player.id, target.audiobookId)) {
                is SpeakerResult.Ok -> {
                    _mode.update { m ->
                        m ?: return@update null
                        val (next, ours) = SpeakerModeRules.applyState(m, res.value, clock())
                        // Not on our book yet: Music Assistant has not switched
                        // items. Not a miss; the poller will see it.
                        if (ours) next else next.copy(connecting = false, misses = 0)
                    }
                    startPolling(player.id)
                }
                is SpeakerResult.Failed -> {
                    _mode.value = null
                    current = null
                    gateMediaId = null
                    _error.value = speakerFailureMessage(res)
                    if (done.wasPlaying) resumeLocal()
                }
            }
        }
    }

    /**
     * "This phone": stop the speaker, give the provider a moment for its
     * stop-write, re-read the server and carry on here — playing if the speaker
     * was. See [SpeakerModeRules.returnPositionS] for which position wins.
     */
    fun returnToPhone(): Job = scope.launch {
        transition.withLock {
            val resume = _mode.value?.isPlaying == true
            leaveLocked(resume = resume, stopSpeaker = true)
        }
    }

    /**
     * Google Cast is taking over [mediaId]: choosing Cast is choosing to move
     * the book, so come back exactly as "This phone" does — stop the speaker,
     * wait the grace for the provider's stop-write, re-read the server — and
     * only then may Cast load it. The way back is announced on [exits] with
     * `resume = false` (the phone must not start; Cast plays), and the exit
     * returned here carries whether the speaker was playing, for Cast to carry
     * on. Null, and nothing done, when no speaker has [mediaId].
     *
     * Runs in the session's scope, not the caller's, so a service torn down
     * mid-wait cannot leave the write gate closed.
     */
    fun leaveForCast(mediaId: String?): Deferred<SpeakerExit?> = scope.async {
        transition.withLock {
            val m = modeFor(mediaId) ?: return@withLock null
            leaveLocked(resume = false, stopSpeaker = true)?.copy(resume = m.isPlaying)
        }
    }

    /**
     * End speaker mode whenever [accessTokens] goes empty: the account signed
     * out. Collected for the process's life (`BookSyncApp`). A refreshed token
     * is not a sign-out and changes nothing.
     */
    fun followSignOut(accessTokens: Flow<String?>): Job = scope.launch {
        accessTokens.collect { token -> if (token.isNullOrEmpty()) endForSignOut() }
    }

    /**
     * Sign-out: forget the speaker as an app restart would. The speaker is not
     * stopped (it carries on, and its provider keeps writing to the account
     * that started it), the server is not re-read, and no exit is announced,
     * so nothing seeks, plays or writes on the phone. Waits for a hand-off or
     * a way back in progress, then clears whatever that left.
     */
    private suspend fun endForSignOut() {
        transition.withLock {
            pollJob?.cancel()
            pollJob = null
            _mode.value = null
            current = null
            gateMediaId = null
            _error.value = null
        }
    }

    /** Play/pause on the speaker. */
    fun togglePlayPause() {
        val m = _mode.value ?: return
        if (m.isPlaying) send("pause") { it.copy(state = "paused") }
        else send("resume") { it.copy(state = "playing") }
    }

    /** Seek the speaker to [seconds], whole seconds, inside the book. */
    fun seekTo(seconds: Double) {
        val m = _mode.value ?: return
        val s = SpeakerModeRules.seekTarget(m, seconds)
        send("seek", positionS = s) { it.copy(positionS = s) }
    }

    /** Skip by [seconds] (negative for back) from where the speaker is now. */
    fun skipBy(seconds: Double) {
        val m = _mode.value ?: return
        seekTo(SpeakerModeRules.positionAt(m, clock()) + seconds)
    }

    /** The speaker's volume, 0–100. */
    fun setVolume(volume: Int) {
        val v = volume.coerceIn(0, 100)
        send("volume", volume = v) { it.copy(volume = v) }
    }

    /**
     * Transport: show it at once (the next poll corrects it) and send it. A
     * refusal is shown, not fatal: the poller decides whether the speaker is
     * still ours.
     */
    private fun send(
        action: String,
        positionS: Double? = null,
        volume: Int? = null,
        patch: (SpeakerMode) -> SpeakerMode,
    ) {
        val m = _mode.value ?: return
        if (m.connecting) return
        val now = clock()
        _mode.update { cur ->
            if (cur == null || cur.playerId != m.playerId) cur
            else patch(cur.copy(positionS = SpeakerModeRules.positionAt(cur, now), sampledAtMs = now))
        }
        scope.launch {
            val res = speakers.command(m.playerId, action, positionS, volume)
            if (res is SpeakerResult.Failed) _error.value = speakerFailureMessage(res)
        }
    }

    private fun startPolling(playerId: String) {
        pollJob?.cancel()
        pollJob = scope.launch {
            while (true) {
                if (observed.value) {
                    delay(SpeakerModeRules.POLL_MS)
                } else {
                    // Off screen: slowly, but at once when the player comes back.
                    withTimeoutOrNull(SpeakerModeRules.BACKGROUND_POLL_MS) { observed.first { it } }
                }
                if (!pollOnce(playerId)) break
            }
        }
    }

    /** One poll. False when polling should stop. */
    private suspend fun pollOnce(playerId: String): Boolean {
        val before = _mode.value ?: return false
        if (before.playerId != playerId || before.leaving) return false
        if (before.connecting) return true
        val res = speakers.state(playerId)
        var next: SpeakerMode? = null
        _mode.update { cur ->
            if (cur == null || cur.playerId != playerId || cur.leaving) return@update cur.also { next = null }
            val folded = when (res) {
                is SpeakerResult.Ok -> SpeakerModeRules.applyState(cur, res.value, clock()).first
                is SpeakerResult.Failed -> cur.copy(errors = cur.errors + 1)
            }
            folded.also { next = it }
        }
        val after = next ?: return false
        if (!SpeakerModeRules.shouldLeave(after)) return true
        if (res is SpeakerResult.Failed) _error.value = speakerFailureMessage(res)
        // Stopped, on something else, or through someone else's provider:
        // that is not ours to stop. Leave from outside this job, which the
        // leave cancels.
        scope.launch { transition.withLock { leaveLocked(resume = false, stopSpeaker = false) } }
        return false
    }

    /**
     * Speaker mode ends. Callers hold [transition]. Returns the exit it
     * announced, or null when there was nothing to leave.
     */
    private suspend fun leaveLocked(resume: Boolean, stopSpeaker: Boolean): SpeakerExit? {
        val r = _mode.value ?: return null
        if (r.leaving) return null
        _mode.value = r.copy(connecting = true, leaving = true)
        pollJob?.cancel()
        pollJob = null
        if (stopSpeaker) {
            // It may be gone already; the way back carries on regardless.
            speakers.command(r.playerId, "stop")
            delay(SpeakerModeRules.STOP_GRACE_MS)
        }
        val polledS = SpeakerModeRules.positionAt(r, clock())
        val target = current
        val server = target?.let {
            try {
                positions.serverPosition(it.positionScope, it.positionId)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null // Offline: the polled position is the best there is.
            }
        }
        val targetS = SpeakerModeRules.returnPositionS(r, polledS, server, positions.deviceId)
        val exit = SpeakerExit(r.mediaId, r.audiobookId, (targetS * 1000).roundToLong(), resume)
        _mode.value = null
        current = null
        gateMediaId = null
        _exits.tryEmit(exit)
        return exit
    }
}
