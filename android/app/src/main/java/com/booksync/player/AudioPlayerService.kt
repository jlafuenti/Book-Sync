package com.booksync.player

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.cast.CastPlayer
import androidx.media3.cast.MediaItemConverter
import androidx.media3.cast.SessionAvailabilityListener
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.booksync.auto.AUTO_EMPTY_LIBRARY_MESSAGE
import com.booksync.auto.AUTO_MESSAGE_ID
import com.booksync.auto.AUTO_NOTHING_STARTED_MESSAGE
import com.booksync.auto.AUTO_ROOT_ID
import com.booksync.auto.AUTO_SIGNED_OUT_PLAYBACK_MESSAGE
import com.booksync.auto.AUTO_TAB_CONTINUE
import com.booksync.auto.AUTO_TAB_LIBRARY
import com.booksync.auto.AUTO_UNAVAILABLE_MESSAGE
import com.booksync.auto.AutoBook
import com.booksync.auto.CoverArtHelper
import com.booksync.auto.asSearchable
import com.booksync.auto.autoBookItem
import com.booksync.auto.autoBrowseItems
import com.booksync.auto.autoEffectiveStartIndex
import com.booksync.auto.autoGatedBrowse
import com.booksync.auto.autoGatedPlayback
import com.booksync.auto.autoGatedSearch
import com.booksync.auto.autoHasAccount
import com.booksync.auto.autoMessageItem
import com.booksync.auto.autoRootTabs
import com.booksync.auto.autoSearch
import com.booksync.auto.autoSearchIndex
import com.booksync.auto.autoSearchPage
import com.booksync.auto.autoStartPositionMs
import com.booksync.auto.changesToNotify
import com.booksync.auto.continueListeningBooks
import com.booksync.auto.continueListeningWatchedIds
import com.booksync.auto.libraryBooks
import com.booksync.auto.mergedLibrary
import com.booksync.auto.toAutoBook
import com.booksync.MainActivity
import com.booksync.data.local.LibraryCacheOwner
import com.booksync.data.local.LibraryCacheReconcile
import com.booksync.data.local.entity.AudioBookEntity
import com.booksync.data.local.entity.BookPairEntity
import com.booksync.data.local.entity.BookmarkEntity
import com.booksync.data.local.entity.UserProgressEntity
import com.booksync.diagnostics.LogChannel
import com.booksync.data.remote.TokenManager
import com.booksync.data.repository.BookSyncRepository
import com.booksync.data.repository.PositionSyncTimeouts.SERVER_POSITION_TIMEOUT_MS
import com.booksync.data.repository.SyncMapInUse
import com.booksync.cast.CastPortManager
import com.booksync.cast.CastSessionMonitor
import com.google.android.gms.cast.framework.CastContext
import com.google.android.gms.cast.framework.CastSession
import com.google.android.gms.cast.framework.SessionManagerListener
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.cancel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.firstOrNull
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import javax.inject.Inject
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Foreground media playback service using Media3 MediaLibraryService.
 *
 * Serves as the single media service for both the phone app (via MediaController)
 * and Android Auto (via MediaLibrarySession browsing). A single ExoPlayer instance
 * is shared between both connections.
 *
 * Browse tree:
 *   [root]
 *   ├── continue_listening  — downloaded books with progress, ordered by most recently played
 *   └── library             — all downloaded audiobooks, alphabetical
 *
 * Custom session commands (phone app):
 *   SET_SPEED(speed: Float)
 *   SET_SLEEP_TIMER(minutes: Int) — 0 to cancel
 *   GET_SPEED
 *   GET_CHAPTERS
 *   SUPPRESS_NEXT_SEEK_FLUSH
 *   USER_PAUSE — "the stop you are about to see was asked for"
 */
@AndroidEntryPoint
class AudioPlayerService : MediaLibraryService() {

    companion object {
        const val CMD_SET_SPEED = "SET_SPEED"
        const val CMD_SET_SLEEP_TIMER = "SET_SLEEP_TIMER"
        const val CMD_GET_SPEED = "GET_SPEED"
        const val CMD_GET_CHAPTERS = "GET_CHAPTERS"
        // Sent by PlayerViewModel right before a programmatic RESTORE seek so
        // the seek flush (issue #166) skips it. The has-played gate alone is
        // not enough: reopening the player while its item is still loaded
        // means no media-item transition, so hasPlayedSinceItemTransition is
        // still true from the previous session — and the restore seek was
        // flushed with claimFormat=true on a mere screen open (found live).
        const val CMD_SUPPRESS_NEXT_SEEK_FLUSH = "SUPPRESS_NEXT_SEEK_FLUSH"
        // Sent by PlayerViewModel immediately before a deliberate pause
        // (play/pause tap, "switch to reader"). The service owns the one
        // position write for a stop; this command is the only thing the screen
        // knows that the service cannot infer — that this particular stop was
        // asked for, so its save may claim the format. Consumed by exactly one
        // stop; see [PauseSavePolicy] and issue #226.
        const val CMD_USER_PAUSE = "USER_PAUSE"
        // Sent by the reader right before it seeks to a read-along start and
        // plays (issue #772). That seek already lands exactly where the reader
        // wants, so the resume rewind that normally follows a pause would back
        // it up by another 5s. One-shot: it arms ResumeRewindPlayer's skip for
        // the next resume only; every other resume keeps the rewind.
        const val CMD_SUPPRESS_NEXT_RESUME_REWIND = "SUPPRESS_NEXT_RESUME_REWIND"

        // One stable request code for the session-activity PendingIntent (issue
        // #684): every rebuild goes through the same PendingIntent.getActivity
        // call with FLAG_UPDATE_CURRENT, so a transition replaces its extras in
        // place rather than leaking a second, separately-tracked PendingIntent.
        private const val SESSION_ACTIVITY_REQUEST_CODE = 1

        private const val TAG = "AudioPlayerService"
        private const val PREFS_NAME = "audio_player_prefs"
        private const val PREF_SPEED = "playback_speed"
        private const val PREF_LAST_POSITION = "last_position_ms"
        private const val PREF_LAST_MEDIA_ID = "last_media_id"
        private const val PREF_LAST_SAVED_AT = "last_position_saved_at"
        // Save cadence (issue #65): Room every AUTO_SAVE_INTERVAL_MS, the server
        // every NETWORK_SAVE_INTERVAL_MS, boundaries immediately. The web player
        // carries the same two numbers (AudioPlayerContext HEARTBEAT_TICK_MS /
        // NETWORK_SAVE_INTERVAL_MS); see docs/position-sync-contract.md § Save
        // cadence before changing either.
        private const val AUTO_SAVE_INTERVAL_MS = 5_000L
        private const val NETWORK_SAVE_INTERVAL_MS = 30_000L
        // User seeks flush after this quiet window (issue #166) — same number
        // as the web player's SEEK_FLUSH_DEBOUNCE_MS in AudioPlayerContext.
        private const val SEEK_FLUSH_DEBOUNCE_MS = 1_000L
        // Generous socket read timeout for slow Cast receivers downloading big audiobook files.
        private const val NanoHTTPDSocketReadTimeoutMs = 60_000
        // Write a history-log entry every 30 min of continuous playback
        // (in addition to pause/stop boundaries). Keeps the history tab scannable.
        private const val AUTO_LOG_INTERVAL_MS = 30L * 60L * 1000L
        // How long a browse node may spend fetching cover art before it gives up
        // and renders without it (issue #172). The car app quality checklist
        // requires browse content within ~10 s; the book rows themselves come
        // from Room and are instant, but the server rung of the cover ladder
        // (issue #331) is a network call, and an unreachable server would
        // otherwise hold the whole list behind OkHttp's timeouts.
        private const val AUTO_COVER_ART_BUDGET_MS = 4_000L
        // Concurrent cover fetches during one browse. Bounded so a big library
        // does not open a hundred sockets at once.
        private const val AUTO_COVER_ART_CONCURRENCY = 4
        // How many media ids onGetChildren logs per browse (issue #612) — enough
        // to see whether the head of the list is the expected book, not the
        // whole node.
        private const val AUTO_LOG_SAMPLE_IDS = 5
    }

    @Inject lateinit var repository: BookSyncRepository
    @Inject lateinit var coverArtHelper: CoverArtHelper
    @Inject lateinit var tokenManager: TokenManager
    @Inject lateinit var libraryCacheOwner: LibraryCacheOwner
    @Inject lateinit var serverUrlManager: com.booksync.data.remote.ServerUrlManager
    @Inject lateinit var castPortManager: CastPortManager
    @Inject lateinit var castSessionMonitor: CastSessionMonitor
    @Inject lateinit var diagnosticLogger: com.booksync.diagnostics.DiagnosticLogger
    // "Play on Music Assistant speakers" (issue #966). While a speaker has a
    // book, its provider is the only writer of that book's position, so every
    // write here asks this first (saveCurrentPositionForAuto); and the way back
    // from the speaker lands on this service's player (watchSpeakerExits).
    @Inject lateinit var speakerSession: com.booksync.player.speaker.SpeakerSession

    /**
     * The app's own client — the one carrying `AuthInterceptor` and
     * `TokenAuthenticator` — handed to ExoPlayer so streaming a book that is not
     * downloaded sends the same Bearer header as every other request, and a 401
     * mid-stream refreshes rather than stopping playback (issue #171).
     */
    @Inject lateinit var okHttpClient: okhttp3.OkHttpClient

    private var mediaLibrarySession: MediaLibrarySession? = null
    private var castPlayer: CastPlayer? = null
    private var exoPlayer: Player? = null
    private var sleepTimerJob: Job? = null
    private var autoPositionSaveJob: Job? = null
    // Keep Android Auto's browse tree live rather than frozen at whatever it
    // looked like when the head unit last subscribed (issue #583). Started in
    // onCreate once the session exists, cancelled explicitly in onDestroy —
    // serviceScope.cancel() would stop them too, but every other
    // service-lifetime job here (sleepTimerJob, autoPositionSaveJob) is
    // cancelled the same way, so this stays consistent with that.
    private var continueListeningNotifyJob: Job? = null
    private var libraryNotifyJob: Job? = null
    // When the next continuous-playback history entry is due. Advanced on pause,
    // track-end, service destroy, cast session transitions, and the 30-min tick.
    // Only advanced while isPlaying (the polling loop only runs then), so pauses
    // naturally freeze the clock. See [ContinuousPlaybackLog] for why this is a
    // seeded object rather than a `0L` long.
    private val continuousPlaybackLog = ContinuousPlaybackLog(AUTO_LOG_INTERVAL_MS)
    // When the heartbeat may next push to the server (issue #65). Advanced only
    // by pushes that actually landed — heartbeat or boundary — so a failed PUT
    // is retried on the next tick rather than 30s later.
    private val heartbeatThrottle = HeartbeatThrottle(NETWORK_SAVE_INTERVAL_MS)
    // Whether the stop the pause listener is about to save may claim the format
    // (issue #226). Armed by CMD_USER_PAUSE, consumed by the next stop; an
    // involuntary stop (focus loss, Bluetooth, sleep timer) finds it unarmed.
    private val pauseSavePolicy = PauseSavePolicy()
    private val serviceScope = CoroutineScope(Dispatchers.Main + SupervisorJob())
    private lateinit var sharedPrefs: SharedPreferences

    // The session player's rewind-on-resume wrapper (local playback only; Cast
    // is unwrapped). Kept as a field so the seek flush (issue #166) can tell
    // its programmatic rewind — and the restore seek at open — from user seeks.
    private var resumeRewindPlayer: ResumeRewindPlayer? = null
    // Trailing-edge debounce for the user-seek flush: a scrub burst collapses
    // into one save at its final position, like the web player's.
    private var seekFlushJob: Job? = null
    // One-shot: armed by CMD_SUPPRESS_NEXT_SEEK_FLUSH, consumed by the next
    // REASON_SEEK discontinuity. See the command's doc in the companion.
    private var suppressNextSeekFlush = false
    // The pair currently registered with SyncMapInUse (issue #678), so the
    // library-refresh prune leaves its sync map alone while this service has
    // it loaded — Android Auto resume and the phone player both go through
    // the same session, so one registration covers both. Null when nothing
    // loaded is a pair (a standalone audiobook, or nothing loaded at all).
    private var syncMapInUsePairId: Int? = null

    // Media3's search contract is two calls: onSearch runs the query and reports
    // how many hits there were, then the browser asks for them with
    // onGetSearchResult. This holds the result between the two (issue #172).
    private val autoSearchResults = ConcurrentHashMap<String, ImmutableList<MediaItem>>()
    // Caps concurrent cover fetches during a browse; see AUTO_COVER_ART_CONCURRENCY.
    private val coverFetchLimit = Semaphore(AUTO_COVER_ART_CONCURRENCY)

    // Local HTTP server that serves downloaded audiobooks to the Cast receiver over the LAN.
    // Started in castSessionListener.onSessionStarted, torn down in onSessionEnded. Avoids
    // depending on public DNS for a LAN-only hostname — Google Home devices hardcode 8.8.8.8.
    // The lifecycle rules live in [LocalCastServerController] (issue #225); this service
    // only supplies the Android pieces: the Wi-Fi address walk and the NanoHTTPD subclass.
    //
    // The port is the Account-screen cast port (issue #931), read at each start. The server
    // also tells us when the receiver actually comes to fetch (issue #932): that arrives on
    // the server's thread, so it hops to the main one before touching [castWatchdog].
    private val castServer by lazy {
        LocalCastServerController(
            readTimeoutMs = NanoHTTPDSocketReadTimeoutMs,
            detectIp = { WifiAddress.detectIpv4(this) },
            preferredPort = { castPortManager.currentPort },
            newServer = { token, port, onRequest ->
                LocalCastHttpServer(
                    File(filesDir, "audiobooks"),
                    token,
                    port = port,
                    onTokenMatchedRequest = onRequest,
                )
            },
        ).also { controller ->
            controller.onReceiverRequest = { nowMs ->
                mainHandler.post { onCastReceiverRequest(nowMs) }
            }
        }
    }

    private val mainHandler = Handler(Looper.getMainLooper())

    // Fail-fast for a speaker that cannot reach the phone (issue #932). The decision is
    // [CastFetchWatchdog]'s; this service supplies the clock, schedules the one check, and
    // ends the Cast session on a bad verdict.
    private val castWatchdog = CastFetchWatchdog()
    private val castFetchCheck = Runnable { evaluateCastFetch() }

    private fun startCastServer() {
        castSessionMonitor.setServerAddress(castServer.start())
    }

    private fun stopCastServer() {
        castServer.stop()
        castSessionMonitor.setServerAddress(null)
    }

    private fun resetCastWatchdog() {
        mainHandler.removeCallbacks(castFetchCheck)
        castWatchdog.reset()
    }

    /** A LOAD was acknowledged: the receiver now has [CastFetchWatchdog.windowMs] to come and fetch. */
    private fun onCastLoadAcked() {
        castWatchdog.onLoadAcked(castClockMs())
        mainHandler.removeCallbacks(castFetchCheck)
        mainHandler.postDelayed(castFetchCheck, castWatchdog.windowMs)
    }

    /** A request carrying the session token reached the LAN server: the speaker can reach the phone. */
    private fun onCastReceiverRequest(nowMs: Long) {
        castWatchdog.onReceiverRequest(nowMs)
        mainHandler.removeCallbacks(castFetchCheck)
    }

    /** The receiver said it failed (`IDLE`/`IDLE_REASON_ERROR` or `onMediaError`): no point waiting out the window. */
    private fun onCastReceiverError() {
        castWatchdog.onReceiverError()
        evaluateCastFetch()
    }

    /**
     * Acts on the watchdog's verdict, once: publish why, then end the Cast session. The existing
     * `onSessionEnded` path switches playback back to the phone at the last known position, so
     * nothing here duplicates that.
     */
    private fun evaluateCastFetch() {
        val reason = when (castWatchdog.verdict(castClockMs())) {
            CastFetchVerdict.TIMED_OUT -> CastFailure.Reason.RECEIVER_NEVER_FETCHED
            CastFetchVerdict.RECEIVER_ERROR -> CastFailure.Reason.RECEIVER_ERROR
            CastFetchVerdict.WAITING, CastFetchVerdict.FETCHED -> return
        }
        resetCastWatchdog()
        // Host and port only, never the path token (issue #231).
        val address = castServer.address
        Log.w(
            TAG,
            "Cast failed ($reason): receiver ${if (reason == CastFailure.Reason.RECEIVER_NEVER_FETCHED) "never fetched from" else "errored after"} " +
                "http://${address?.ip}:${address?.port}/ — ending the Cast session",
        )
        castSessionMonitor.report(CastFailure(reason, address))
        try {
            CastContext.getSharedInstance()?.sessionManager?.endCurrentSession(true)
        } catch (e: Exception) {
            Log.w(TAG, "evaluateCastFetch: endCurrentSession failed", e)
        }
    }
    // Serialises player switches (see [requestPlayerSwitch]).
    private val playerSwitchMutex = Mutex()
    // The local (file://) MediaItem we were playing when casting started. Remembered so that
    // when the Cast session ends we can restore local playback — CastPlayer's own
    // currentMediaItem carries the http:// LAN URL (we bypass setMediaItem), which ExoPlayer
    // cannot play (cleartext blocked) and whose mediaId we can't map back to a file.
    private var lastLocalMediaItem: MediaItem? = null
    // Last position (ms) the Cast receiver reported. When a Cast session ends, CastPlayer's
    // currentPosition reads 0 (already disconnected), so we restore local playback from this
    // value instead of jumping back to 0:00.
    private var lastKnownCastPositionMs: Long = 0L

    private val remoteMediaClientCallback = object : com.google.android.gms.cast.framework.media.RemoteMediaClient.Callback() {
        override fun onStatusUpdated() {
            val client = CastContext.getSharedInstance()?.sessionManager?.currentCastSession?.remoteMediaClient
            val status = client?.mediaStatus ?: return
            val pos = status.streamPosition
            lastKnownCastPositionMs = castReportedPosition(lastKnownCastPositionMs, pos)
            Log.d(TAG, "Cast status: ${castStatusLabel(status.playerState, status.idleReason)} pos=$pos")
            if (isCastReceiverError(status.playerState, status.idleReason)) onCastReceiverError()
        }

        override fun onMediaError(error: com.google.android.gms.cast.MediaError) {
            Log.e(
                TAG,
                "Cast onMediaError: type=${error.type} reason=${error.reason} detailedCode=${error.detailedErrorCode}"
            )
            onCastReceiverError()
        }
    }

    private fun attachRemoteMediaClientCallback() {
        try {
            val client = CastContext.getSharedInstance()
                ?.sessionManager?.currentCastSession?.remoteMediaClient
            client?.registerCallback(remoteMediaClientCallback)
        } catch (e: Exception) {
            Log.w(TAG, "attachRemoteMediaClientCallback failed", e)
        }
    }

    private fun detachRemoteMediaClientCallback() {
        try {
            val client = CastContext.getSharedInstance()
                ?.sessionManager?.currentCastSession?.remoteMediaClient
            client?.unregisterCallback(remoteMediaClientCallback)
        } catch (_: Exception) {}
    }

    private val castSessionListener = object : SessionManagerListener<CastSession> {
        override fun onSessionStarted(session: CastSession, sessionId: String) {
            resetCastWatchdog()
            attachRemoteMediaClientCallback()
            startCastServer()
            castPlayer?.let { switchToCast(it, savePosition = true) }
        }
        override fun onSessionResumed(session: CastSession, wasSuspended: Boolean) {
            resetCastWatchdog()
            attachRemoteMediaClientCallback()
            startCastServer()
            castPlayer?.let { switchToCast(it, savePosition = false) }
        }
        override fun onSessionEnded(session: CastSession, error: Int) {
            resetCastWatchdog()
            detachRemoteMediaClientCallback()
            exoPlayer?.let { requestPlayerSwitch(it, savePosition = true) }
            stopCastServer()
        }
        override fun onSessionSuspended(session: CastSession, reason: Int) {
            resetCastWatchdog()
            detachRemoteMediaClientCallback()
            exoPlayer?.let { requestPlayerSwitch(it, savePosition = true) }
            stopCastServer()
        }
        override fun onSessionStartFailed(session: CastSession, error: Int) {}
        override fun onSessionEnding(session: CastSession) {}
        override fun onSessionResumeFailed(session: CastSession, error: Int) {}
        override fun onSessionResuming(session: CastSession, sessionId: String) {}
        override fun onSessionStarting(session: CastSession) {}
    }

    @OptIn(UnstableApi::class)
    override fun onCreate() {
        super.onCreate()
        Log.i(TAG, "onCreate — service starting")
        sharedPrefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val initialSpeed = sharedPrefs.getFloat(PREF_SPEED, 1.0f)

        val playerListener = object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (isPlaying) {
                    // Drop a CMD_USER_PAUSE that never produced a stop (sent
                    // while the player was already paused) — it must not leak
                    // onto a later involuntary stop.
                    pauseSavePolicy.onPlaybackStarted()
                    startAutoPositionSave()
                }
                // The not-playing side is in onEvents: a rebuffer also lands
                // here as isPlaying=false and must not be treated as a pause
                // (issue #766).
            }
            override fun onEvents(player: Player, events: Player.Events) {
                if (events.containsAny(
                        Player.EVENT_IS_PLAYING_CHANGED,
                        Player.EVENT_PLAY_WHEN_READY_CHANGED,
                        Player.EVENT_PLAYBACK_STATE_CHANGED,
                    )
                ) {
                    onPlaybackMaybeStopped(player)
                }
            }
            /**
             * Playback failed (issue #475).
             *
             * This listener is attached to both the local player and the Cast
             * player, and it is the only observer a failure gets when there is
             * no screen: in Android Auto, from the notification, or with the
             * app in the background. The phone's player screen maps the same
             * error into a banner of its own through its MediaController — the
             * service cannot reach a UI that may not exist, so it records
             * instead.
             *
             * Before this, nothing implemented `onPlayerError` anywhere, so the
             * failure was not merely unsurfaced: it was never observed, and the
             * only evidence it happened at all was a `PlaybackState {state=
             * ERROR(7)}` line in logcat that no user will ever see.
             */
            override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                Log.e(TAG, "playback failed errorCode=${error.errorCode} (${error.errorCodeName})", error)
                diagnosticLogger.w(
                    LogChannel.AUTO, TAG,
                    "playback failed errorCode=${error.errorCode} " +
                        "(${error.errorCodeName}) " +
                        "item=${mediaLibrarySession?.player?.currentMediaItem?.mediaId}",
                )
            }
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                // A different book: don't make its first heartbeat wait out the
                // previous book's push window (issue #65).
                heartbeatThrottle.reset()
                updateSyncMapInUse(mediaItem)
                // Keep the notification's content intent pointed at whatever is
                // actually playing now (issue #684) — otherwise a tap on the
                // notification keeps opening the first book of the session, or
                // nothing, forever.
                mediaLibrarySession?.setSessionActivity(sessionActivityPendingIntent(mediaItem?.mediaId))
            }
            override fun onPositionDiscontinuity(
                oldPosition: Player.PositionInfo,
                newPosition: Player.PositionInfo,
                reason: Int,
            ) {
                // User seeks flush the position (issue #166, contract § "Save
                // cadence") — debounced like the web player, so a scrub burst
                // produces one save at its final position. Two programmatic
                // seeks must NOT flush (their claimFormat=true save would
                // claim the format without any user command — the exact
                // hijack the claim rule forbids):
                //  - the wrapper's own 5s resume rewind, and
                //  - the restore seek when the player opens (no playback has
                //    been heard yet). Cast is exempt from that gate: the
                //    unwrapped CastPlayer never sees the restore seek.
                if (reason != Player.DISCONTINUITY_REASON_SEEK) return
                if (suppressNextSeekFlush) {
                    // A restore seek the PlayerViewModel announced — not a
                    // user scrub, regardless of what the gates below think.
                    suppressNextSeekFlush = false
                    return
                }
                val rewind = resumeRewindPlayer
                if (rewind != null && rewind.consumeResumeRewindSeek()) return
                val isCast = mediaLibrarySession?.player is CastPlayer
                if (!isCast && rewind?.hasPlayedSinceItemTransition != true) return
                scheduleSeekFlush()
            }
            override fun onPlaybackStateChanged(playbackState: Int) {
                // Track/audiobook reached its natural end (fires on both
                // ExoPlayer and CastPlayer since the same listener is attached
                // to both). Log as a session boundary. claimFormat=false:
                // the player is not playing at this moment (state is ENDED),
                // same conservative rule as the pause listener above.
                if (playbackState == Player.STATE_ENDED) {
                    saveCurrentPositionForAuto(appendToLog = true, claimFormat = false, detached = true)
                    val player = mediaLibrarySession?.player ?: return
                    val mediaId = player.currentMediaItem?.mediaId ?: return
                    serviceScope.launch {
                        try {
                            when (val id = MediaId.parse(mediaId)) {
                                is MediaId.Pair -> {
                                    val pair = repository.getPairById(id.pairId) ?: return@launch
                                    // One pair-scoped write (issue #56) — this
                                    // listener is the single end-of-book
                                    // completion path; PlayerScreen no longer
                                    // duplicates it.
                                    repository.markPairComplete(pair.id, pair.ebookId, pair.audiobookId)
                                }
                                is MediaId.Audiobook ->
                                    repository.markComplete("audiobook", id.audiobookId)
                                null -> {}
                            }
                        } catch (e: Exception) {
                            Log.w(TAG, "Failed to mark complete on end", e)
                        }
                    }
                }
            }
        }

        val localPlayer = ExoPlayer.Builder(this)
            // Streaming goes out on the app's authenticated client (issue #171).
            // DefaultDataSource wraps it so file://, content:// and asset:// URIs
            // still resolve locally — a downloaded book never touches the network.
            .setMediaSourceFactory(
                DefaultMediaSourceFactory(
                    DefaultDataSource.Factory(
                        this,
                        OkHttpDataSource.Factory(okHttpClient),
                    )
                )
            )
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setContentType(C.AUDIO_CONTENT_TYPE_SPEECH)
                    .setUsage(C.USAGE_MEDIA)
                    .build(),
                /* handleAudioFocus = */ true,
            )
            .setHandleAudioBecomingNoisy(true)
            // Drives the notification's and Android Auto's rewind/fast-forward
            // actions. Shared with the phone player's buttons via PlaybackOffsets
            // so one gesture means one distance everywhere (issue #42).
            .setSeekBackIncrementMs(PlaybackOffsets.SKIP_MS)
            .setSeekForwardIncrementMs(PlaybackOffsets.SKIP_MS)
            .build()
        localPlayer.playbackParameters = localPlayer.playbackParameters.withSpeed(initialSpeed)
        // Rewind-on-resume sits on the session player, not in a button handler, so
        // it covers Android Auto / notification / headset / Bluetooth as well as the
        // phone screen. Note the CastPlayer below is deliberately left unwrapped —
        // see ResumeRewindPlayer's docs and switchToPlayer's `is CastPlayer` checks.
        val resumeRewindPlayer = ResumeRewindPlayer(localPlayer)
        this.resumeRewindPlayer = resumeRewindPlayer
        // Android Auto on some head units renders rewind/fast-forward buttons based on
        // SEEK_TO_PREVIOUS/SEEK_TO_NEXT rather than SEEK_BACK/SEEK_FORWARD.
        // We wrap the player so those "track-style" commands behave like seeking by
        // PlaybackOffsets.SKIP_MS.
        val androidAutoPlayer = AndroidAutoSeekMappingPlayer(resumeRewindPlayer)
        androidAutoPlayer.addListener(playerListener)
        exoPlayer = androidAutoPlayer

        mediaLibrarySession = MediaLibrarySession.Builder(this, androidAutoPlayer, BrowseCallback())
            .setId("AudioPlayerSession")
            // The notification's content intent (issue #684): tapping the cover
            // art or body — never the transport buttons — opens this. Nothing is
            // loaded yet at build time, so it opens plain Home; onMediaItemTransition
            // replaces it with one carrying the playing book as soon as there is one.
            .setSessionActivity(sessionActivityPendingIntent(mediaId = null))
            .build()

        watchForSignOut()
        watchBrowseNodeChanges()
        watchSpeakerExits()

        // Hook up CastPlayer if Cast SDK was successfully initialized (in BookSyncApp).
        // CastContext.getSharedInstance() is safe here — it only returns the existing singleton
        // initialized by BookSyncApp; it never re-initializes.
        try {
            val castContext = CastContext.getSharedInstance() ?: return
            // Custom converter ensures the Cast LOAD command uses the HTTPS stream URL as
            // contentId. DefaultMediaItemConverter uses mediaItem.mediaId (e.g. "pair_62"),
            // which the Default Media Receiver rejects as INVALID_PARAMS (2001).
            val cast = CastPlayer(castContext, BookSyncCastMediaItemConverter())
            cast.addListener(playerListener)
            cast.setSessionAvailabilityListener(object : SessionAvailabilityListener {
                override fun onCastSessionAvailable() {}
                override fun onCastSessionUnavailable() {}
            })
            castPlayer = cast
            castContext.sessionManager.addSessionManagerListener(
                castSessionListener, CastSession::class.java
            )
            // If a cast session is already active when the service starts, switch immediately
            if (castContext.sessionManager.currentCastSession?.isConnected == true) {
                switchToCast(cast, savePosition = false)
            }
        } catch (e: Exception) {
            Log.d(TAG, "Cast not available: ${e.message}")
        }
    }

    /**
     * Empty the session the moment the account goes away (issue #573).
     *
     * Gating the browse and play callbacks is not enough on its own. Signing out
     * while a book is loaded leaves that book in the session — with its title,
     * its artwork and its position — and the car's own transport controls resume
     * it without passing through any callback above. On a downloaded file that
     * needs no token, so nothing else would ever stop it.
     *
     * Stopping and clearing is the whole action; the position was already saved
     * by the pause this causes, and the cache and the downloaded files stay
     * exactly where they are, which is the point of the gate-rather-than-wipe
     * design. Signed in, this collector does nothing at all.
     */
    private fun watchForSignOut() {
        serviceScope.launch {
            tokenManager.getAccessToken().collect { token ->
                if (autoHasAccount(token)) return@collect
                val player = mediaLibrarySession?.player ?: return@collect
                if (player.mediaItemCount == 0) return@collect
                Log.i(TAG, "signed out — stopping playback and clearing the session queue")
                diagnosticLogger.i(
                    LogChannel.AUTO, TAG,
                    "signed out — stopping playback and clearing the session queue (issue #573)",
                )
                player.stop()
                player.clearMediaItems()
            }
        }
    }

    /**
     * The way back from a Music Assistant speaker (issue #966).
     *
     * [com.booksync.player.speaker.SpeakerSession] decides where the phone
     * picks up (the server's record once the provider's stop-write has landed,
     * otherwise the last polled speaker position); this applies it to the
     * player, whether or not the player screen is open. Collected for the
     * service's life; an exit while the service is not running needs nothing,
     * since there is then no player holding the book.
     */
    private fun watchSpeakerExits() {
        serviceScope.launch {
            speakerSession.exits.collect { exit -> applySpeakerExit(exit) }
        }
    }

    /**
     * Move the phone's player to where the speaker got to, and play if the
     * speaker was playing. The seek is not a user seek, so it is not flushed:
     * the position came from the server (or the speaker) and writing it back as
     * this phone's would be a write nobody asked for. A heartbeat follows once
     * the phone plays, as for any resume.
     */
    private fun applySpeakerExit(exit: com.booksync.player.speaker.SpeakerExit) {
        val player = mediaLibrarySession?.player ?: return
        // Google Cast has the session: that player is not the one the speaker
        // took the book from.
        if (player is CastPlayer) return
        if (player.currentMediaItem?.mediaId != exit.mediaId) return
        suppressNextSeekFlush = true
        player.seekTo(exit.positionMs)
        if (exit.resume) player.play()
    }

    /**
     * Keeps Android Auto's browse tree live rather than frozen at whatever it
     * looked like when the head unit last subscribed (issue #583, reopened).
     *
     * `notifyChildrenChanged` is the only way Media3 tells a subscribed
     * browser "ask again" — without it, Continue Listening only refreshed on
     * reconnect, so a pause, a newly-finished book, or a fresh library scan
     * never moved it. Both nodes here are built from Room flows, so this
     * observes the same flows their builders read (`buildContinueListeningItems`,
     * `buildLibraryItems`) and notifies on every distinct change after the
     * first — decided by `changesToNotify()`, tested on its own in
     * `AutoChangeNotifierTest` because this class is excluded from Kover.
     *
     * Continue Listening's watched value is *not* the two source entity lists
     * — `getRecentlyPlayedPairsFlow` / `getRecentlyPlayedStandaloneAudiobooksFlow`
     * each keep their own stable order, unrelated to recency, so a play that
     * only changes the *merged* order (the reopening bug: the older of two
     * books gets played, and neither source list's own order or membership
     * moves) left the combined value identical and no notify ever fired. The
     * fix joins each source with its bookmark/progress row — the same data
     * `autoBookFor` reads — and reduces to `continueListeningWatchedIds`
     * (`AutoBrowseTree.kt`): the merged, capped id order the tab actually
     * shows, tested in `AutoBrowseTreeTest`.
     *
     * Continue Listening is the node issue #583 names directly. The Library
     * tab is included too: it is built from the same kind of flow, so
     * watching it costs one more `combine` rather than a second mechanism —
     * and a library scan finishing while the car is connected is exactly the
     * kind of change the tab would otherwise sit stale through. Library's
     * content does not depend on progress, so it keeps watching the raw
     * entity lists.
     */
    private fun watchBrowseNodeChanges() {
        continueListeningNotifyJob = serviceScope.launch(Dispatchers.IO) {
            combine(
                repository.getRecentlyPlayedPairsWithBookmarksFlow(),
                repository.getRecentlyPlayedStandaloneAudiobooksWithProgressFlow(),
            ) { pairs, standalone ->
                continueListeningWatchedIds(
                    pairs = pairs.map { (pair, bookmark) -> pair.toAutoBook(bookmark) },
                    standalone = standalone.map { (audio, progress) -> audio.toAutoBook(progress) },
                )
            }
                .changesToNotify()
                .collect { notifyBrowseNodeChanged(AUTO_TAB_CONTINUE) { buildContinueListeningItems() } }
        }
        libraryNotifyJob = serviceScope.launch(Dispatchers.IO) {
            combine(
                repository.getPairsFlow(),
                repository.getAudiobooksFlow(),
            ) { pairs, standalone -> pairs to standalone }
                .changesToNotify()
                .collect { notifyBrowseNodeChanged(AUTO_TAB_LIBRARY) { buildLibraryItems() } }
        }
    }

    /**
     * One browse-node notify: builds the node's current items to get an
     * accurate count, then tells every subscribed browser to re-fetch it.
     *
     * Gated on [hasAccount] rather than only on an empty count (issue #573's
     * rule applies here too) — signed out, the notify is skipped entirely
     * rather than sent with a count of zero, because even *that* a change
     * just happened is the previous account's information, and this is the
     * one path nothing else gates.
     */
    private suspend fun notifyBrowseNodeChanged(parentId: String, itemsFor: suspend () -> List<MediaItem>) {
        if (!hasAccount()) return
        val session = mediaLibrarySession ?: return
        val count = itemsFor().size
        session.notifyChildrenChanged(parentId, count, null)
        diagnosticLogger.i(LogChannel.AUTO, TAG, "notifyChildrenChanged parentId=$parentId count=$count")
    }

    /**
     * Maps Android Auto "previous/next" controls to relative seek backward/forward.
     *
     * This lets head units that only advertise `COMMAND_SEEK_TO_PREVIOUS/NEXT` still get the
     * expected rewind/fast-forward behavior ([PlaybackOffsets.SKIP_MS], driven by ExoPlayer's
     * seek increment setup).
     */
    internal class AndroidAutoSeekMappingPlayer(delegate: Player) : ForwardingPlayer(delegate) {
        override fun getAvailableCommands(): Player.Commands {
            val base = super.getAvailableCommands()
            return base.buildUpon()
                .add(Player.COMMAND_SEEK_TO_PREVIOUS)
                .add(Player.COMMAND_SEEK_TO_NEXT)
                .add(Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM)
                .add(Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM)
                .build()
        }

        // media3 1.11 removed the pre-1.0 aliases this used to override as well
        // (`hasNext`, `seekToPreviousWindow`, `seekToNextWindow`). Nothing can
        // call them any more, and the media-item overrides below carry the same
        // behaviour, so their removal is a deletion rather than a port.
        // AndroidAutoSeekMappingPlayerTest pins what remains.
        override fun hasPreviousMediaItem(): Boolean = true
        override fun hasNextMediaItem(): Boolean = true

        override fun seekToPrevious() { seekBack() }
        override fun seekToNext() { seekForward() }
        override fun seekToPreviousMediaItem() { seekBack() }
        override fun seekToNextMediaItem() { seekForward() }
    }

    /**
     * Builds Cast LOAD commands that the Default Media Receiver (CC1AD845) will accept.
     *
     * Media3's DefaultMediaItemConverter sets `contentId = mediaItem.mediaId` (e.g. "pair_62"),
     * which the Default Media Receiver rejects as INVALID_PARAMS (statusCode 2001). The receiver
     * requires contentId to look like a URL. We override the converter to put the HTTPS stream
     * URL in both contentId AND contentUrl, and copy over the minimal metadata the receiver
     * actually consumes (title, artist, artwork).
     */
    private class BookSyncCastMediaItemConverter : MediaItemConverter {
        override fun toMediaQueueItem(mediaItem: MediaItem): com.google.android.gms.cast.MediaQueueItem {
            val localConfig = checkNotNull(mediaItem.localConfiguration) {
                "MediaItem must have localConfiguration for casting"
            }
            val mimeType = checkNotNull(localConfig.mimeType) {
                "MediaItem must have a mimeType for casting"
            }
            val url = localConfig.uri.toString()

            val castMetadata = com.google.android.gms.cast.MediaMetadata(
                com.google.android.gms.cast.MediaMetadata.MEDIA_TYPE_MUSIC_TRACK
            )
            mediaItem.mediaMetadata.title?.let {
                castMetadata.putString(
                    com.google.android.gms.cast.MediaMetadata.KEY_TITLE,
                    it.toString()
                )
            }
            mediaItem.mediaMetadata.artist?.let {
                castMetadata.putString(
                    com.google.android.gms.cast.MediaMetadata.KEY_ARTIST,
                    it.toString()
                )
            }
            mediaItem.mediaMetadata.artworkUri?.let {
                castMetadata.addImage(com.google.android.gms.common.images.WebImage(it))
            }

            val mediaInfo = com.google.android.gms.cast.MediaInfo.Builder(url)
                .setStreamType(com.google.android.gms.cast.MediaInfo.STREAM_TYPE_BUFFERED)
                .setContentType(mimeType)
                .setContentUrl(url)
                .setMetadata(castMetadata)
                .build()

            // No verbose logging here — this path is now defensive only; Cast LOADs go through
            // sendDirectCastLoad which bypasses CastPlayer.setMediaItem entirely.
            return com.google.android.gms.cast.MediaQueueItem.Builder(mediaInfo).build()
        }

        override fun toMediaItem(mediaQueueItem: com.google.android.gms.cast.MediaQueueItem): MediaItem {
            val info = checkNotNull(mediaQueueItem.media) {
                "MediaQueueItem must have a MediaInfo"
            }
            val uri = info.contentUrl ?: info.contentId
            return MediaItem.Builder()
                .setUri(uri)
                .setMimeType(info.contentType)
                .build()
        }
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaLibrarySession? {
        Log.i(TAG, "onGetSession — pkg=${controllerInfo.packageName}, session=${if (mediaLibrarySession != null) "ok" else "NULL"}")
        return mediaLibrarySession
    }

    override fun onBind(intent: android.content.Intent?): android.os.IBinder? {
        val pkg = intent?.getStringExtra("android.media.session.CONTROLLER_PACKAGE_NAME") ?: intent?.`package` ?: "unknown"
        diagnosticLogger.i(LogChannel.AUTO, TAG, "onBind pkg=$pkg action=${intent?.action}")
        return super.onBind(intent)
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        val player = mediaLibrarySession?.player
        if (player != null) {
            saveLastPosition(player.currentPosition, player.currentMediaItem?.mediaId)
            // Note: we don't log a history entry here. If the player was
            // playing, the OS will stop it → onPlaybackMaybeStopped logs.
            // If it was already paused, that pause already logged. Adding
            // a log here would double-log in the common "pause, close app" flow.
            if (!player.playWhenReady) {
                stopSelf()
            }
        }
    }

    /**
     * Keeps [SyncMapInUse] in sync with whatever this service has loaded
     * (issue #678). A no-op when the loaded item's pair hasn't changed, so
     * repeated transitions to the same book (e.g. a Cast handoff that
     * reloads the same item) don't unregister-then-immediately-reregister.
     */
    private fun updateSyncMapInUse(mediaItem: MediaItem?) {
        val newPairId = (mediaItem?.mediaId?.let { MediaId.parse(it) } as? MediaId.Pair)?.pairId
        if (newPairId == syncMapInUsePairId) return
        syncMapInUsePairId?.let { SyncMapInUse.unregister(it) }
        syncMapInUsePairId = newPairId
        newPairId?.let { SyncMapInUse.register(it) }
    }

    /**
     * The notification's content intent (issue #684): opens `MainActivity` on
     * the player screen for [mediaId], or plain Home when nothing is loaded
     * yet (`mediaId == null`, only true at session-build time).
     *
     * `FLAG_ACTIVITY_SINGLE_TOP or FLAG_ACTIVITY_CLEAR_TOP` reuses a running
     * `MainActivity` instance rather than stacking a new one on top of it —
     * the same reason `onNewIntent` already exists there for play-from-search.
     * `FLAG_IMMUTABLE` is required for a PendingIntent handed to the system
     * (the notification); `FLAG_UPDATE_CURRENT` with the one stable
     * [SESSION_ACTIVITY_REQUEST_CODE] means each transition replaces this
     * PendingIntent's extras in place instead of creating a second one Media3
     * would have no reason to ever release.
     */
    private fun sessionActivityPendingIntent(mediaId: String?): PendingIntent {
        val intent = Intent(this, MainActivity::class.java).apply {
            action = ACTION_OPEN_PLAYER
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            mediaId?.let { putExtra(EXTRA_OPEN_PLAYER_MEDIA_ID, it) }
        }
        return PendingIntent.getActivity(
            this,
            SESSION_ACTIVITY_REQUEST_CODE,
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    override fun onDestroy() {
        // The service stopping is as much "no longer loaded" as a media-item
        // change (issue #678) — otherwise a killed process would leave a
        // stale in-use mark that nothing would ever clear (SyncMapInUse is
        // process-local and unpersisted, so a real process death already
        // clears it for free, but an ordinary onDestroy — e.g. the "stop
        // playback and clear the session" sign-out path — does not).
        syncMapInUsePairId?.let { SyncMapInUse.unregister(it) }
        syncMapInUsePairId = null
        sleepTimerJob?.cancel()
        continueListeningNotifyJob?.cancel()
        libraryNotifyJob?.cancel()
        stopAutoPositionSave()
        mainHandler.removeCallbacks(castFetchCheck)
        stopCastServer()
        // Final flush BEFORE the scope dies (issue #164): detached, so
        // cancelling serviceScope on the next line can't abort it. The
        // saveLastPosition below writes only the SharedPreferences hint for
        // Cast resumption — it is not a position save. claimFormat=false: the
        // service can't tell why it is being destroyed.
        saveCurrentPositionForAuto(appendToLog = false, claimFormat = false, detached = true)
        serviceScope.cancel()
        try {
            CastContext.getSharedInstance()?.sessionManager
                ?.removeSessionManagerListener(castSessionListener, CastSession::class.java)
        } catch (_: Exception) {}
        castPlayer?.setSessionAvailabilityListener(null)
        castPlayer?.release()
        castPlayer = null
        mediaLibrarySession?.run {
            saveLastPosition(player.currentPosition, player.currentMediaItem?.mediaId)
            player.release()
            release()
        }
        mediaLibrarySession = null
        exoPlayer = null
        super.onDestroy()
    }

    // =========================================================
    // Local Cast HTTP server
    // =========================================================

    // Start/stop and the per-session token live in [LocalCastServerController]
    // (issue #225); [castServer] is the instance. Only the Android part stays here:

    // The Wi-Fi address walk lives in [WifiAddress], shared with the Account screen.


    // =========================================================
    // Cast player switching
    // =========================================================

    /**
     * What the Cast handoff needs to know about one book, looked up off the
     * main thread before the swap (issue #225).
     */
    private class PlayableAudio(val audiobookId: Int, val filename: String?, val localFile: File?) {
        /**
         * The Cast precondition (issue #171): only a downloaded book can be
         * served over the LAN, so only a downloaded book may be cast.
         */
        val hasLocalCopy: Boolean get() = localFile?.isFile == true
    }

    /** The outgoing player, captured the moment a switch is requested. */
    private class OutgoingPlayer(val currentItem: MediaItem?, val decision: PlayerSwitchDecision)

    /**
     * Resolves a media id to its audio. Room, so never on the main thread.
     *
     * A standalone audiobook survives a missing Room row — its id is in the
     * mediaId, which is all the stream URL needs (issue #338) — while a pair
     * cannot, since only the row knows which audiobook it points at.
     */
    private suspend fun lookupPlayableAudio(mediaId: String): PlayableAudio? =
        withContext(Dispatchers.IO) {
            when (val id = MediaId.parse(mediaId)) {
                is MediaId.Pair -> repository.getPairById(id.pairId)?.let { pair ->
                    PlayableAudio(
                        audiobookId = pair.audiobookId,
                        filename = pair.audiobookFilename,
                        localFile = repository.localAudioFile(pair.audiobookFilename),
                    )
                }
                is MediaId.Audiobook -> {
                    val filename = repository.getAudiobookById(id.audiobookId)?.filename
                    PlayableAudio(
                        audiobookId = id.audiobookId,
                        filename = filename,
                        localFile = filename?.let { repository.localAudioFile(it) },
                    )
                }
                null -> null
            }
        }

    /**
     * Google Cast takes over (issue #966). Choosing Cast is an explicit choice
     * to move playback, so when a Music Assistant speaker has the book it comes
     * back first, the normal "This phone" way — stop the speaker, wait for the
     * provider's stop-write, re-read the server ([com.booksync.player.speaker.SpeakerSession.leaveForCast])
     * — and Cast then loads it from where the speaker got to, playing if the
     * speaker was. Switching straight away would leave the speaker playing too,
     * and the write gate closed for as long as it did, dropping every Cast
     * write. Without a speaker this is [requestPlayerSwitch] unchanged.
     *
     * The phone does not play in between: the announced exit carries
     * `resume = false`, and the seek here is the same one [watchSpeakerExits]
     * makes, applied directly so the switch's snapshot cannot miss it. If Cast
     * then refuses the book (not downloaded), the phone holds it, paused.
     */
    private fun switchToCast(cast: Player, savePosition: Boolean) {
        val mediaId = mediaLibrarySession?.player?.currentMediaItem?.mediaId
        if (speakerSession.modeFor(mediaId) == null) {
            requestPlayerSwitch(cast, savePosition)
            return
        }
        serviceScope.launch(Dispatchers.Main.immediate) {
            val exit = speakerSession.leaveForCast(mediaId).await()
            if (exit != null) applySpeakerExit(exit.copy(resume = false))
            // The Cast session may have ended during the grace wait; then the
            // phone keeps the book, paused, and there is nothing to switch to.
            val stillCasting = try {
                CastContext.getSharedInstance()?.sessionManager?.currentCastSession?.isConnected == true
            } catch (e: Exception) {
                false
            }
            if (stillCasting) requestPlayerSwitch(cast, savePosition, playOverride = exit?.resume)
        }
    }

    /**
     * Asks for the active player to become [newPlayer] — ExoPlayer (local) or
     * CastPlayer (Chromecast).
     *
     * The book lookup the swap needs used to be two `runBlocking` Room reads on
     * the main thread (issue #225). Now the outgoing player is snapshotted on
     * the main thread the moment the switch is requested — a CastPlayer whose
     * session just ended forgets its position and item within moments — the
     * lookup runs on IO, and the swap itself follows back on the main thread.
     * `Dispatchers.Main.immediate` is what makes "the moment" literal: launched
     * from the main thread, the coroutine runs synchronously up to the lookup,
     * so the snapshot happens inside the Cast callback exactly as the old
     * synchronous path read it, not one looper hop later.
     *
     * Requests are serialised through [playerSwitchMutex], which is fair
     * (FIFO): Cast callbacks that arrive in quick succession — started, then
     * ended — are applied in that order even though each one suspends for its
     * lookup, so a later request can never overtake an earlier one and each
     * snapshot sees the player the previous switch left behind. `serviceScope`
     * is cancelled in `onDestroy`, which drops any switch still waiting.
     *
     * [playOverride], when set, replaces the outgoing player's "was playing":
     * coming back from a Music Assistant speaker for Cast ([switchToCast]) the
     * phone's player sat paused, and it is the speaker's state that carries on.
     */
    private fun requestPlayerSwitch(newPlayer: Player, savePosition: Boolean, playOverride: Boolean? = null) {
        serviceScope.launch(Dispatchers.Main.immediate) {
            playerSwitchMutex.withLock {
                val session = mediaLibrarySession ?: return@withLock
                val currentPlayer = session.player
                if (currentPlayer === newPlayer) return@withLock
                val outgoing = OutgoingPlayer(
                    currentItem = currentPlayer.currentMediaItem,
                    decision = decidePlayerSwitch(
                        leavingCast = currentPlayer is CastPlayer,
                        rawPositionMs = currentPlayer.currentPosition,
                        lastKnownCastPositionMs = lastKnownCastPositionMs,
                        playWhenReady = currentPlayer.playWhenReady,
                        playbackState = currentPlayer.playbackState,
                    ).let { d -> if (playOverride == null) d else d.copy(shouldPlay = playOverride) },
                )
                // Going to Cast, the book is whatever is playing (or was, before
                // an earlier cast). Coming back, CastPlayer's own item carries the
                // LAN URL and an unmappable mediaId, so prefer the remembered one.
                val subject = if (newPlayer is CastPlayer) {
                    outgoing.currentItem ?: lastLocalMediaItem
                } else {
                    lastLocalMediaItem ?: outgoing.currentItem
                }
                val audio = subject?.let { lookupPlayableAudio(it.mediaId) }
                switchToPlayer(newPlayer, savePosition, outgoing, audio)
            }
        }
    }

    /**
     * Performs the switch decided by [requestPlayerSwitch]. Main thread only.
     * Saves the current position before switching if [savePosition] is true,
     * then transfers the current media item and position to the new player.
     */
    private fun switchToPlayer(
        newPlayer: Player,
        savePosition: Boolean,
        outgoing: OutgoingPlayer,
        audio: PlayableAudio?,
    ) {
        val session = mediaLibrarySession ?: return
        val currentPlayer = session.player
        if (currentPlayer === newPlayer) return

        // Cast serves the *phone's* copy over the LAN (LocalCastHttpServer) — the
        // receiver cannot send a Bearer header, so there is no server-side Cast
        // path. A book that is only being streamed therefore cannot be cast, and
        // handing the receiver the server URL anyway would earn a 401 and an idle
        // television. Refuse before the swap and keep playing on the phone
        // (issue #171); the player screen disables the Cast button for the same
        // reason, so this is the belt to that braces.
        if (newPlayer is CastPlayer && audio?.hasLocalCopy != true) {
            Log.w(TAG, "switchToPlayer: not casting — audiobook is not downloaded")
            return
        }

        // Every cast transition is a session boundary — log it when saving.
        // claimFormat=false: a cast handoff isn't itself a playback command
        // (the ExoPlayer<->CastPlayer switch, not a play/pause/seek), and
        // this path also fires during e.g. connection loss, so it gets the
        // same conservative treatment as the other background boundary saves.
        if (savePosition) saveCurrentPositionForAuto(appendToLog = true, claimFormat = false, detached = true)

        val currentItem = outgoing.currentItem
        val positionMs = outgoing.decision.positionMs
        val shouldPlay = outgoing.decision.shouldPlay

        currentPlayer.stop()
        session.player = newPlayer

        if (newPlayer is CastPlayer) {
            // Going to Cast. Remember the local item so we can restore it when casting ends.
            // Seed the last-known cast position with where we're starting so an immediate
            // disconnect still restores the right spot. Bypass Media3 CastPlayer.setMediaItem
            // (which calls queueLoad → INVALID_PARAMS) — send a plain LOAD directly via
            // RemoteMediaClient to the LAN HTTP server.
            lastKnownCastPositionMs = positionMs
            val sourceLocalItem = currentItem?.also { lastLocalMediaItem = it } ?: lastLocalMediaItem
            if (sourceLocalItem != null) {
                // No `?: sourceLocalItem` fallback: that quietly sent the receiver
                // whatever URI local playback was using, which since issue #171 can
                // be the server's authenticated stream URL. Better to load nothing
                // than to make the television ask for a token it does not have.
                val castItem = buildCastMediaItem(sourceLocalItem, audio)
                if (castItem == null) {
                    Log.w(TAG, "switchToPlayer: no LAN cast URL for this book; nothing loaded")
                } else {
                    sendDirectCastLoad(castItem, positionMs, autoplay = shouldPlay)
                }
            }
        } else {
            // Returning to local. CastPlayer's currentMediaItem carries the http:// LAN URL
            // with an unmappable mediaId, so rebuild from the remembered pre-cast local item.
            // Never replay the LAN URL through ExoPlayer: the local cast server is being torn
            // down as we speak. [buildLocalMediaItem] resolves the book afresh — the
            // downloaded file if there is one, the server stream otherwise (issue #171).
            val sourceItem = lastLocalMediaItem ?: currentItem
            val localItem = sourceItem?.let { buildLocalMediaItem(it, audio) }
            if (localItem != null) {
                newPlayer.setMediaItem(localItem, positionMs)
                newPlayer.prepare()
                newPlayer.playWhenReady = shouldPlay
            } else {
                Log.w(TAG, "switchToPlayer: no local item to restore after Cast; ExoPlayer left idle")
            }
        }
    }

    /**
     * Rebuilds a MediaItem pointing at the on-device LAN HTTP server
     * (`http://<phone-ip>:<port>/<token>/<filename>`) so the Cast receiver streams the
     * downloaded audiobook directly from the phone. Null if the local cast server
     * isn't running, the book could not be resolved, or the file isn't downloaded —
     * the rules are [CastMediaItemFactory]'s; this only supplies the pieces.
     */
    private fun buildCastMediaItem(original: MediaItem, audio: PlayableAudio?): MediaItem? {
        val address = castServer.address
        if (address == null) {
            Log.w(TAG, "buildCastMediaItem: local cast server not running — cannot build URL")
            return null
        }
        val castItem = CastMediaItemFactory.build(
            original,
            address,
            filename = audio?.filename,
            hasLocalFile = audio?.hasLocalCopy == true,
        )
        if (castItem == null) {
            Log.w(TAG, "buildCastMediaItem: nothing on the phone to cast for mediaId=${original.mediaId}")
        }
        return castItem
    }

    /**
     * Sends a LOAD command directly to the Cast receiver via RemoteMediaClient, bypassing
     * Media3 CastPlayer's queueLoad path. Diagnostic for INVALID_PARAMS rejections.
     *
     * The result callback logs the receiver's exact status code so we can distinguish between:
     *   - Receiver rejected the LOAD format (statusCode != SUCCESS)
     *   - Receiver accepted but couldn't fetch the URL (LOAD_FAILED)
     *   - Receiver played successfully (SUCCESS)
     */
    private fun sendDirectCastLoad(castItem: MediaItem, positionMs: Long, autoplay: Boolean) {
        try {
            val castContext = CastContext.getSharedInstance()
            val session = castContext?.sessionManager?.currentCastSession
            val client = session?.remoteMediaClient
            if (client == null) {
                Log.w(TAG, "sendDirectCastLoad: no RemoteMediaClient available")
                return
            }

            val localConfig = castItem.localConfiguration
            if (localConfig?.uri == null || localConfig.mimeType == null) {
                Log.w(TAG, "sendDirectCastLoad: cast item missing uri/mimeType")
                return
            }
            val url = localConfig.uri.toString()
            val mimeType = localConfig.mimeType!!

            val castMetadata = com.google.android.gms.cast.MediaMetadata(
                com.google.android.gms.cast.MediaMetadata.MEDIA_TYPE_MUSIC_TRACK
            )
            castItem.mediaMetadata.title?.let {
                castMetadata.putString(
                    com.google.android.gms.cast.MediaMetadata.KEY_TITLE,
                    it.toString()
                )
            }
            castItem.mediaMetadata.artist?.let {
                castMetadata.putString(
                    com.google.android.gms.cast.MediaMetadata.KEY_ARTIST,
                    it.toString()
                )
            }
            castItem.mediaMetadata.artworkUri?.let {
                castMetadata.addImage(com.google.android.gms.common.images.WebImage(it))
            }

            val mediaInfo = com.google.android.gms.cast.MediaInfo.Builder(url)
                .setStreamType(com.google.android.gms.cast.MediaInfo.STREAM_TYPE_BUFFERED)
                .setContentType(mimeType)
                .setContentUrl(url)
                .setMetadata(castMetadata)
                .build()

            val request = com.google.android.gms.cast.MediaLoadRequestData.Builder()
                .setMediaInfo(mediaInfo)
                .setAutoplay(autoplay)
                .setCurrentTime(positionMs)
                .build()

            Log.d(TAG, "sendDirectCastLoad: LOAD positionMs=$positionMs autoplay=$autoplay")
            val task = client.load(request)
            task.setResultCallback { result ->
                val status = result.status
                if (status.isSuccess) {
                    Log.d(TAG, "sendDirectCastLoad: receiver acked LOAD")
                    // Result callbacks arrive on the main looper; post anyway so the watchdog
                    // only ever runs where the check does.
                    mainHandler.post { onCastLoadAcked() }
                } else {
                    Log.w(
                        TAG,
                        "sendDirectCastLoad: LOAD rejected code=${status.statusCode} message=${status.statusMessage}"
                    )
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "sendDirectCastLoad: exception while dispatching LOAD", e)
        }
    }

    /**
     * The URI ExoPlayer should play for one audiobook: the downloaded file when
     * it is there, otherwise the server's stream URL (issue #171). Null only
     * when there is neither — no file *and* no usable server URL.
     *
     * The single place this service turns a book into a URI, so every entry
     * point (phone screen, Android Auto browse, notification resume, the
     * Cast-to-local restore) gets the same answer. Pinned by
     * `MediaSourceWiringTest`.
     */
    private fun mediaUriFor(localFile: File?, audiobookId: Int): Uri? =
        MediaSourceSelector.select(localFile, serverUrlManager.currentUrl, audiobookId)?.toUri()

    /**
     * Rebuilds a MediaItem for ExoPlayer, used when switching back from Cast to
     * local playback. Points at the downloaded file if there is one and at the
     * server otherwise; null if the book could not be resolved (see
     * [lookupPlayableAudio] for which books survive a missing Room row).
     */
    private fun buildLocalMediaItem(original: MediaItem, audio: PlayableAudio?): MediaItem? {
        val resolved = audio ?: return null
        val uri = mediaUriFor(resolved.localFile, resolved.audiobookId) ?: return null
        return original.buildUpon().setUri(uri).build()
    }

    // =========================================================
    // Position saving
    // =========================================================

    private fun saveLastPosition(positionMs: Long, mediaId: String?) {
        sharedPrefs.edit()
            .putLong(PREF_LAST_POSITION, positionMs)
            .putLong(PREF_LAST_SAVED_AT, System.currentTimeMillis())
            .also { editor ->
                if (mediaId != null) editor.putString(PREF_LAST_MEDIA_ID, mediaId)
            }
            .apply()
    }

    /**
     * Saves the current playback position to the local database.
     * Called every AUTO_SAVE_INTERVAL_MS while playing and on pause/stop boundaries.
     * This is the Auto counterpart to the phone app's PlayerViewModel save loop.
     *
     * @param appendToLog false for 5-second heartbeat saves (position-only, no
     *   history entry). True on pause / stop / 30-min-tick / cast transitions —
     *   those produce a BookmarkLog row and reset the continuous-playback timer.
     * @param claimFormat whether this save may claim "audiobook" as the format
     *   `resolvePairOpenTarget` routes to next (see
     *   [BookSyncRepository.savePlaybackPosition]'s doc for the full rule).
     *   No default — every call site decides explicitly. The still-playing
     *   heartbeat loop ([startAutoPositionSave]) and the user-seek flush pass
     *   true; the pause listener asks [PauseSavePolicy], which says true only
     *   for a stop the player screen announced with [CMD_USER_PAUSE]
     *   (issue #226). Every remaining call site (natural end, cast transition,
     *   controller disconnect, onDestroy) is a boundary where the player isn't
     *   playing and nothing announced a user command, so they pass false.
     */
    private fun saveCurrentPositionForAuto(
        appendToLog: Boolean = false,
        claimFormat: Boolean,
        // False = a throttled heartbeat tick (issue #65): Room only, no network.
        // Every boundary save leaves this true.
        pushToServer: Boolean = true,
        // The heartbeat's 0-guard drops saves from a player that hasn't
        // started yet; a user SEEK to 0 (skip back to the start) is a real
        // position, so the seek flush opts out of it (issue #166).
        allowZeroPosition: Boolean = false,
        // Boundary saves (pause, STATE_ENDED, cast switch, disconnect, seek
        // flush, onDestroy) run on the repository's app scope under
        // NonCancellable, because serviceScope is cancelled in onDestroy and
        // a save still inside the network call lost its Room write too
        // (issue #164). The throttled heartbeat stays on serviceScope — a
        // lost tick is recovered by the next one.
        detached: Boolean = false,
    ) {
        val player = mediaLibrarySession?.player ?: return
        val mediaId = player.currentMediaItem?.mediaId ?: return
        // A Music Assistant speaker has this book (issue #966): its provider is
        // the only writer, and this player sits paused at the hand-off position,
        // so anything written from here would drag the record back. Every write
        // in this service comes through here — heartbeat, 30-min tick, pause and
        // stop, seek flush, natural end, Cast switch, disconnect, onDestroy — so
        // this one return covers them all (pinned by SpeakerWriterGateWiringTest).
        // The hand-off's own write is the player screen's, made before the
        // speaker is asked to play; see PlayerViewModel.flushForSpeakerHandOff.
        if (speakerSession.suppressesWritesFor(mediaId)) return
        val posMs = player.currentPosition.toInt()
        if (posMs <= 0 && !allowZeroPosition) return
        // ExoPlayer reports C.TIME_UNSET (a large negative) until the media is
        // prepared; null it out rather than mistake that for a real duration
        // (mirrors PlaybackOffsets.skipForwardPosition's own guard). Used only
        // to mirror the server's completion crossing rule locally for a
        // standalone audiobook (issue #584) — unknown here just skips that
        // local check, same as an unknown duration server-side.
        val durationMs = player.duration.let { if (it > 0L) it else null }

        if (appendToLog) continuousPlaybackLog.onLogged(System.currentTimeMillis())

        if (detached) {
            when (val id = MediaId.parse(mediaId)) {
                is MediaId.Pair -> repository.savePlaybackPositionDetached(
                    pairId = id.pairId,
                    audioPositionMs = posMs,
                    appendToLog = appendToLog,
                    claimFormat = claimFormat,
                )
                is MediaId.Audiobook -> repository.savePlaybackPositionStandaloneDetached(
                    audiobookId = id.audiobookId,
                    audioPositionMs = posMs,
                    claimFormat = claimFormat,
                    durationMs = durationMs,
                )
                null -> {}
            }
            // Boundary saves don't advance the heartbeat throttle: the next
            // tick may push once more, which is harmless — the reverse (a
            // boundary counting as a push that then gets lost) is not.
            return
        }

        serviceScope.launch {
            try {
                val pushed = when (val id = MediaId.parse(mediaId)) {
                    is MediaId.Pair ->
                        repository.savePlaybackPosition(
                            pairId = id.pairId,
                            audioPositionMs = posMs,
                            appendToLog = appendToLog,
                            claimFormat = claimFormat,
                            pushToServer = pushToServer,
                        )
                    is MediaId.Audiobook ->
                        // Standalone audiobooks: no pair → no bookmark_log entry to
                        // worry about. updateProgress only writes UserProgress.
                        repository.savePlaybackPositionStandalone(
                            audiobookId = id.audiobookId,
                            audioPositionMs = posMs,
                            claimFormat = claimFormat,
                            pushToServer = pushToServer,
                            durationMs = durationMs,
                        )
                    null -> false
                }
                // Only a push that actually landed advances the throttle window.
                if (pushed) heartbeatThrottle.onPushed(System.currentTimeMillis())
            } catch (e: Exception) {
                Log.w(TAG, "Failed to save Auto position", e)
            }
        }
    }

    /**
     * Debounced flush for user seeks (issue #166): each new seek restarts the
     * quiet window; SEEK_FLUSH_DEBOUNCE_MS after the last one, the position is
     * saved — read at save time, so a scrub burst lands on its final position.
     * claimFormat=true: a seek is an explicit user playback command, one of
     * the actions the claim rule names (contract § "Who may claim source").
     */
    private fun scheduleSeekFlush() {
        seekFlushJob?.cancel()
        seekFlushJob = serviceScope.launch {
            delay(SEEK_FLUSH_DEBOUNCE_MS)
            saveCurrentPositionForAuto(
                appendToLog = false,
                claimFormat = true,
                allowZeroPosition = true,
                detached = true,
            )
        }
    }

    /**
     * The one periodic position save in the app.
     *
     * Started by `onIsPlayingChanged(true)` and torn down by the stop check in
     * `onEvents` ([onPlaybackMaybeStopped]), so it covers every source of playback —
     * the phone UI, Android Auto, and Cast alike. `PlayerViewModel` used to run
     * an identical 5-second loop of its own whenever the player screen was
     * open, which doubled the server write volume and made the app's two
     * near-simultaneous writes race each other into 409s in `apply_position`.
     *
     * The same is now true of the *boundary* saves: this service owns every
     * playback-position write, periodic and boundary alike (issue #226). The
     * screen contributes only [CMD_USER_PAUSE], the intent the service cannot
     * infer. If you are about to add a position write to `PlayerScreen.kt`,
     * add it here instead.
     *
     * Every tick writes Room; only every [NETWORK_SAVE_INTERVAL_MS] does one
     * also push to the server (issue #65) — see [HeartbeatThrottle]. Boundary
     * saves (pause, stop, track end, cast switch, disconnect) always push.
     */
    private fun startAutoPositionSave() {
        autoPositionSaveJob?.cancel()
        continuousPlaybackLog.onPlaybackStarted(System.currentTimeMillis())
        autoPositionSaveJob = serviceScope.launch {
            while (true) {
                delay(AUTO_SAVE_INTERVAL_MS)
                val now = System.currentTimeMillis()
                // 30-min continuous-playback tick: write a single history entry
                // and reset the timer. Only reached while playback is wanted (the
                // loop is torn down by stopAutoPositionSave on a stop), so pauses
                // freeze the clock automatically. A log entry is a boundary: it always
                // pushes, and doubles as this tick's heartbeat.
                if (continuousPlaybackLog.isDue(now)) {
                    saveCurrentPositionForAuto(appendToLog = true, claimFormat = true)
                    continue
                }
                // Heartbeat: keep the local position fresh, no history entry;
                // push to the server only when the throttle window has passed.
                // claimFormat=true: this loop only runs while the listener wants
                // playback (started on isPlaying=true, torn down on a stop). It
                // keeps running through a rebuffer (issue #766), where the
                // position is frozen but the intent to listen is unchanged.
                saveCurrentPositionForAuto(
                    appendToLog = false, claimFormat = true,
                    pushToServer = heartbeatThrottle.shouldPush(now),
                )
            }
        }
    }

    private fun stopAutoPositionSave() {
        autoPositionSaveJob?.cancel()
        autoPositionSaveJob = null
    }

    /**
     * THE position write for a stop (issue #226), run from the player
     * listener's `onEvents` whenever play state, play-when-ready or the
     * playback state changes.
     *
     * [PlaybackStopPolicy] decides whether this is a stop at all (issue #766):
     * a rebuffer while the user still wants playback is not, and keeps the
     * heartbeat running; a pause, including one pressed during a stall (which
     * changes only playWhenReady), audio-focus loss, the sleep timer (it drops
     * playWhenReady), an error and the end of the book are. The heartbeat job
     * doubles as the "were we playing" edge, so one stop writes once however
     * many callbacks report it.
     *
     * The listener still can't see WHY playback stopped — a deliberate pause,
     * audio focus loss, a Bluetooth disconnect, the sleep timer all land here.
     * So the screen announces its deliberate pauses with CMD_USER_PAUSE and
     * [PauseSavePolicy] hands the verdict over: armed → this one stop may claim
     * the format; unarmed → claimFormat stays false, the
     * background-save-hijacks-routing bug the claimFormat split exists to fix.
     * The player screen used to run a second write of its own just to claim
     * the format, so every pause with the screen open produced two PUTs.
     */
    private fun onPlaybackMaybeStopped(player: Player) {
        val stopped = PlaybackStopPolicy.isStop(
            heartbeatRunning = autoPositionSaveJob != null,
            isPlaying = player.isPlaying,
            playbackState = player.playbackState,
            playWhenReady = player.playWhenReady,
        )
        if (!stopped) return
        stopAutoPositionSave()
        // A stop is a session boundary — log it.
        saveCurrentPositionForAuto(
            appendToLog = true,
            claimFormat = pauseSavePolicy.consumeClaimFormat(),
            detached = true,
        )
    }

    // =========================================================
    // Sleep timer
    // =========================================================

    /**
     * The wait, the fade and the pause are [runSleepTimer]'s (issue #225);
     * this only turns the command into a job on the service scope. The target
     * is resolved after the wait, so a Cast switch mid-countdown fades whatever
     * player is current by then.
     */
    private fun handleSleepTimer(minutes: Int) {
        sleepTimerJob?.cancel()
        val schedule = SleepTimerSchedule.forMinutes(minutes) ?: return
        sleepTimerJob = serviceScope.launch {
            runSleepTimer(schedule) { mediaLibrarySession?.player?.let(::SleepTimerPlayer) }
        }
    }

    /** [SleepTimerTarget] over the session's current player. */
    private class SleepTimerPlayer(private val player: Player) : SleepTimerTarget {
        override val isPlaying: Boolean get() = player.isPlaying
        override var volume: Float
            get() = player.volume
            set(value) { player.volume = value }
        override fun pause() = player.pause()
    }

    // =========================================================
    // Chapter extraction
    // =========================================================

    @OptIn(UnstableApi::class)
    private fun getChaptersBundle(player: Player): Bundle {
        val result = Bundle()
        val titles = mutableListOf<String>()
        val startTimesMs = mutableListOf<Long>()

        try {
            val timeline = player.currentTimeline
            if (timeline.windowCount > 1) {
                val window = androidx.media3.common.Timeline.Window()
                for (i in 0 until timeline.windowCount) {
                    timeline.getWindow(i, window)
                    val title = window.mediaItem.mediaMetadata.title?.toString()
                        ?: "Chapter ${i + 1}"
                    titles.add(title)
                    startTimesMs.add(window.defaultPositionMs)
                }
            }
            // A single-window item has no chapter markers the player can see.
            // This used to open a media metadata probe on the item's URI here
            // and then read nothing from it — dead work that, for a streamed
            // audiobook, was a network read on the main thread and ended in an
            // ANR (issue #435). Chapter data for streamed books comes from the
            // server's chapter endpoints, not from probing the media.
        } catch (e: Exception) {
            Log.w(TAG, "Error extracting chapters", e)
        }

        result.putInt("count", titles.size)
        result.putStringArray("titles", titles.toTypedArray())
        result.putLongArray("startTimesMs", startTimesMs.toLongArray())
        return result
    }

    // =========================================================
    // MediaLibrarySession browse callback
    // =========================================================

    private inner class BrowseCallback : MediaLibrarySession.Callback {

        // --- Connection / custom commands (phone app) ---

        /**
         * A deliberate pause from any surface may claim the format (issue #480).
         *
         * The player screen announces itself with [CMD_USER_PAUSE] because it
         * can. Every other surface a listener actually uses — the notification,
         * the lock screen, Android Auto, a Bluetooth button — has no such
         * channel, so its pause left [PauseSavePolicy] unarmed and claimed
         * nothing. Listening through them therefore never changed which format
         * the book opens in next, and because a reader save always claims
         * `ebook`, routing ratcheted one way: a book opened once in the reader
         * stayed routed there however much it was later listened to.
         *
         * Every controller's transport command passes through this callback,
         * and the involuntary stops do not: audio-focus loss, a headphone
         * disconnect and the sleep timer never reach it. So it separates
         * precisely the cases the contract wants kept apart (§ "Who may claim
         * `source`"), without the conservative default having to guess.
         *
         * Only a command that will actually stop playback arms it, through the
         * same one-shot the screen uses — a single tap cannot license a later
         * involuntary stop.
         */
        override fun onPlayerCommandRequest(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            playerCommand: Int,
        ): Int {
            // A Music Assistant speaker has this book (issue #966). Playing it
            // here too, from the notification, a headset or Android Auto, would
            // be two copies of one book, and this one could not save its
            // position. Pausing is still allowed (the hand-off pauses through
            // here). Coming back to the phone goes through the player screen's
            // "This phone", which resumes the player directly.
            if (playerCommand == Player.COMMAND_PLAY_PAUSE && !session.player.isPlaying &&
                speakerSession.suppressesWritesFor(session.player.currentMediaItem?.mediaId)
            ) {
                diagnosticLogger.i(
                    LogChannel.AUTO, TAG,
                    "play from pkg=${controller.packageName} refused — a speaker has this book",
                )
                return SessionResult.RESULT_ERROR_NOT_SUPPORTED
            }
            if (playerCommand == Player.COMMAND_PLAY_PAUSE && session.player.isPlaying) {
                diagnosticLogger.i(
                    LogChannel.AUTO, TAG,
                    "deliberate pause from pkg=${controller.packageName} — claiming the format",
                )
                pauseSavePolicy.onUserPauseCommand()
            }
            return super.onPlayerCommandRequest(session, controller, playerCommand)
        }

        override fun onConnect(
            session: MediaSession,
            controller: MediaSession.ControllerInfo
        ): MediaSession.ConnectionResult {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onConnect pkg=${controller.packageName} uid=${controller.uid}")
            val sessionCommands = MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS.buildUpon()
                .add(SessionCommand(CMD_SET_SPEED, Bundle.EMPTY))
                .add(SessionCommand(CMD_SET_SLEEP_TIMER, Bundle.EMPTY))
                .add(SessionCommand(CMD_GET_SPEED, Bundle.EMPTY))
                .add(SessionCommand(CMD_GET_CHAPTERS, Bundle.EMPTY))
                .add(SessionCommand(CMD_SUPPRESS_NEXT_SEEK_FLUSH, Bundle.EMPTY))
                .add(SessionCommand(CMD_USER_PAUSE, Bundle.EMPTY))
                .add(SessionCommand(CMD_SUPPRESS_NEXT_RESUME_REWIND, Bundle.EMPTY))
                .build()
            // AudiobookPlayer (ForwardingPlayer) already removes SEEK_TO_PREVIOUS/NEXT globally,
            // so no per-controller command restriction is needed here.
            return MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailableSessionCommands(sessionCommands)
                .build()
        }

        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle
        ): ListenableFuture<SessionResult> {
            when (customCommand.customAction) {
                CMD_SET_SPEED -> {
                    val speed = args.getFloat("speed", 1.0f)
                    session.player.playbackParameters =
                        session.player.playbackParameters.withSpeed(speed)
                    sharedPrefs.edit().putFloat(PREF_SPEED, speed).apply()
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
                CMD_SET_SLEEP_TIMER -> {
                    val minutes = args.getInt("minutes", 0)
                    handleSleepTimer(minutes)
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
                CMD_GET_SPEED -> {
                    val result = Bundle()
                    result.putFloat("speed", session.player.playbackParameters.speed)
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS, result))
                }
                CMD_GET_CHAPTERS -> {
                    val result = getChaptersBundle(session.player)
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS, result))
                }
                CMD_SUPPRESS_NEXT_SEEK_FLUSH -> {
                    suppressNextSeekFlush = true
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
                CMD_USER_PAUSE -> {
                    // Arms the NEXT stop only. The pause itself comes through
                    // the normal transport command right after this.
                    pauseSavePolicy.onUserPauseCommand()
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
                CMD_SUPPRESS_NEXT_RESUME_REWIND -> {
                    // Local playback only: Cast is unwrapped, so there is no
                    // wrapper to arm and no resume rewind to skip there.
                    resumeRewindPlayer?.suppressNextResumeRewind()
                    return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
                }
            }
            return Futures.immediateFuture(SessionResult(SessionResult.RESULT_ERROR_NOT_SUPPORTED))
        }

        override fun onDisconnected(
            session: MediaSession,
            controller: MediaSession.ControllerInfo
        ) {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onDisconnected pkg=${controller.packageName}")
            // Save position when any client disconnects (covers Android Auto
            // disconnect on car shutoff). claimFormat=false: a disconnect is a
            // teardown boundary, not a playback command — the same
            // background-save treatment as the other boundary calls above.
            saveCurrentPositionForAuto(claimFormat = false, detached = true)
        }

        // --- Browse tree ---

        override fun onGetLibraryRoot(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<MediaItem>> {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onGetLibraryRoot pkg=${browser.packageName} isRecent=${params?.isRecent}")
            // Return the same root for all clients, including Android Auto (which always
            // sends isRecent=true). Playback resumption is handled by onPlaybackResumption.
            val root = MediaItem.Builder()
                .setMediaId(AUTO_ROOT_ID)
                .setMediaMetadata(
                    MediaMetadata.Builder()
                        .setTitle("Tandem")
                        .setIsBrowsable(true)
                        .setIsPlayable(false)
                        .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED)
                        .build()
                )
                .build()
            return Futures.immediateFuture(LibraryResult.ofItem(root, params))
        }

        override fun onGetChildren(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            parentId: String,
            page: Int,
            pageSize: Int,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onGetChildren parentId=$parentId page=$page pkg=${browser.packageName}")
            val future = SettableFuture.create<LibraryResult<ImmutableList<MediaItem>>>()
            serviceScope.launch(Dispatchers.IO) {
                // One gate above every node (issue #573): the root, both tabs,
                // and any node id a head unit remembers from a previous session.
                // Sign-out leaves the Room cache in place on purpose, so this is
                // what stops the car listing the previous account's library —
                // and [childrenOf] never runs, so that cache is not read at all.
                //
                // Elapsed time and the first few ids returned (issue #612): the
                // investigation there could not tell "we returned the wrong
                // order" from "we returned the right order too slowly" without
                // this. Ids only, never titles — this is the AUTO diagnostic
                // channel, not a place for what a driver is listening to.
                val startElapsedMs = android.os.SystemClock.elapsedRealtime()
                val items = autoGatedBrowse(hasAccount()) { childrenOf(parentId) }
                val elapsedMs = android.os.SystemClock.elapsedRealtime() - startElapsedMs
                val sampleIds = items.take(AUTO_LOG_SAMPLE_IDS).joinToString(",") { it.mediaId }
                diagnosticLogger.i(
                    LogChannel.AUTO, TAG,
                    "onGetChildren parentId=$parentId elapsedMs=$elapsedMs count=${items.size} ids=[$sampleIds]",
                )
                future.set(LibraryResult.ofItemList(ImmutableList.copyOf(items), params))
            }
            return future
        }

        /**
         * Voice search, half one (issue #172). Media3 splits it in two: run the
         * query, report how many hits there were, and let the browser come back
         * for them in [onGetSearchResult]. Without this override Media3 answers
         * every Assistant search with "not supported" — which is what the app
         * did while the manifest advertised voice search.
         *
         * Room only, like the browse tree: a query must not wait on the server.
         */
        override fun onSearch(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            query: String,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<Void>> {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onSearch query='$query' pkg=${browser.packageName}")
            val future = SettableFuture.create<LibraryResult<Void>>()
            serviceScope.launch(Dispatchers.IO) {
                // The search index is built from the same Room cache as the
                // browse tree, so it is gated the same way (issue #573). Signed
                // out it answers with nothing rather than a message row: a row
                // among results reads as a hit, and Assistant would play it.
                val items = ImmutableList.copyOf(
                    autoGatedSearch(hasAccount()) {
                        try {
                            autoSearchItems(query)
                        } catch (e: Exception) {
                            Log.e(TAG, "Auto search failed", e)
                            emptyList()
                        }
                    }
                )
                autoSearchResults[query] = items
                diagnosticLogger.i(LogChannel.AUTO, TAG, "onSearch query='$query' hits=${items.size}")
                withContext(Dispatchers.Main) {
                    session.notifySearchResultChanged(browser, query, items.size, params)
                }
                future.set(LibraryResult.ofVoid())
            }
            return future
        }

        /** Voice search, half two: hand back the page the browser asked for. */
        override fun onGetSearchResult(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            query: String,
            page: Int,
            pageSize: Int,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> {
            // Gated as well as [onSearch] (issue #573): this half answers out of
            // autoSearchResults, which can still hold a result set computed
            // while the previous account was signed in.
            val all = if (hasAccount()) {
                autoSearchResults[query] ?: ImmutableList.of()
            } else {
                ImmutableList.of()
            }
            return Futures.immediateFuture(
                LibraryResult.ofItemList(ImmutableList.copyOf(autoSearchPage(all, page, pageSize)), params)
            )
        }

        override fun onGetItem(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            mediaId: String
        ): ListenableFuture<LibraryResult<MediaItem>> {
            val future = SettableFuture.create<LibraryResult<MediaItem>>()
            serviceScope.launch(Dispatchers.IO) {
                // How a head unit asks for a row it remembers, by id, without
                // browsing first — so it is gated too (issue #573).
                val signedIn = hasAccount()
                val item = autoGatedPlayback(signedIn) { resolveMediaItem(mediaId) }
                future.set(
                    when {
                        item != null -> LibraryResult.ofItem(item, null)
                        // Told apart on purpose: "no such book" and "no account"
                        // are different answers, and the second one is the one
                        // worth seeing in a diagnostics log.
                        !signedIn -> LibraryResult.ofError(LibraryResult.RESULT_ERROR_PERMISSION_DENIED)
                        else -> LibraryResult.ofError(LibraryResult.RESULT_ERROR_BAD_VALUE)
                    }
                )
            }
            return future
        }

        override fun onPlaybackResumption(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            // No account, no resumption (issue #573). The local branch below
            // already refuses, but the Cast branch resumes from a media id saved
            // in SharedPreferences and would put the previous account's book on
            // a television. Above both, because this is also the media-button /
            // notification-resume entry point.
            if (!hasAccount()) {
                diagnosticLogger.w(
                    LogChannel.AUTO, TAG,
                    "resumption refused — no account signed in (issue #573)",
                )
                return Futures.immediateFailedFuture(
                    UnsupportedOperationException(AUTO_SIGNED_OUT_PLAYBACK_MESSAGE)
                )
            }
            // Cast path: bypass Media3's CastPlayer.queueLoad() entirely. queueLoad sends a
            // QUEUE_LOAD message which the Default Media Receiver consistently rejects with
            // INVALID_PARAMS (2001) even for properly-formed single-item queues. Instead, send
            // a plain LOAD via RemoteMediaClient.load() directly, with the result callback
            // logging the exact receiver status code so we can see what (if anything) is wrong.
            if (mediaLibrarySession?.player is CastPlayer) {
                val mediaId = sharedPrefs.getString(PREF_LAST_MEDIA_ID, null)
                    ?: return Futures.immediateFailedFuture(
                        UnsupportedOperationException("Cast resumption: no saved media id")
                    )
                serviceScope.launch(Dispatchers.IO) {
                    val placeholder = MediaItem.Builder().setMediaId(mediaId).build()
                    val castItem = buildCastMediaItem(placeholder, lookupPlayableAudio(mediaId))
                    if (castItem == null) {
                        Log.w(TAG, "Cast resumption: cannot build cast item for $mediaId")
                        return@launch
                    }
                    val positionMs = when (val id = MediaId.parse(mediaId)) {
                        is MediaId.Pair -> {
                            refreshPositionBeforeResume("pair", id.pairId)
                            // Through the audio-start ladder, like every other
                            // path that decides where playback begins (issue
                            // #643) — a Cast resume after a reading session
                            // must not land on the stale listening position.
                            val bm = repository.getBookmark(id.pairId)
                            repository.audioStartMsFor(id.pairId, bm).takeIf { it > 0 }
                                ?: bm?.audioPositionMs?.toLong()
                                ?: sharedPrefs.getLong(PREF_LAST_POSITION, 0L)
                        }
                        is MediaId.Audiobook -> {
                            // Same rule as the pair branch (issue #162): this
                            // decides where Cast playback starts, so pull the
                            // server's position first — bounded, cache fallback.
                            refreshPositionBeforeResume("audiobook", id.audiobookId)
                            repository.getProgressOnce("audiobook", id.audiobookId)?.audioPositionMs?.toLong()
                                ?: sharedPrefs.getLong(PREF_LAST_POSITION, 0L)
                        }
                        null -> sharedPrefs.getLong(PREF_LAST_POSITION, 0L)
                    }
                    // CastContext.getSharedInstance() requires the main thread.
                    withContext(Dispatchers.Main) {
                        sendDirectCastLoad(castItem, positionMs, autoplay = true)
                    }
                }
                return Futures.immediateFailedFuture(
                    UnsupportedOperationException("Cast LOAD dispatched directly via RemoteMediaClient")
                )
            }
            // For local playback, auto-resumption is disabled intentionally. When this future
            // fails, Android Auto falls back to the browse UI where "Continue Listening" shows
            // the book at the correct DB-backed position. The user presses play to start — no
            // auto-play on connect. This also eliminates the stale-SharedPrefs position bug
            // (PREF_LAST_POSITION was only written at service destroy time, so could be 0 if
            // the service was SIGKILL'd mid-session; the DB bookmark is always current).
            return Futures.immediateFailedFuture(
                UnsupportedOperationException("Auto-resumption disabled — user initiates playback")
            )
        }

        override fun onSetMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: List<MediaItem>,
            startIndex: Int,
            startPositionMs: Long
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            diagnosticLogger.i(LogChannel.AUTO, TAG, "onSetMediaItems count=${mediaItems.size} startIndex=$startIndex startPos=${startPositionMs}ms pkg=${controller.packageName} ids=${mediaItems.map { it.mediaId }}")

            // Every play request lands here — a tap in the browse tree, a voice
            // query, Assistant's "play X on Tandem", and MainActivity's
            // MEDIA_PLAY_FROM_SEARCH bridge — so the account gate goes first,
            // above the Cast branch and above every resolve below (issue #573).
            // It has to be first: a downloaded file needs no token and asks the
            // server nothing, so nothing further down could ever refuse it. That
            // is what let a signed-out car play the previous account's book from
            // local storage, at their stored position.
            if (!hasAccount()) {
                diagnosticLogger.w(
                    LogChannel.AUTO, TAG,
                    "play refused — no account signed in (issue #573)",
                )
                return Futures.immediateFailedFuture(
                    UnsupportedOperationException(AUTO_SIGNED_OUT_PLAYBACK_MESSAGE)
                )
            }

            // When Cast is active, returning items here triggers CastPlayer.setMediaItems → a LOAD,
            // AND handleMediaControllerPlayRequest still falls through to onPlaybackResumption
            // (because CastPlayer.getMediaItemCount() is async — stays 0 until the receiver
            // confirms). That fires a SECOND LOAD ~20ms later, and the Default Media Receiver
            // rejects the burst with INVALID_PARAMS (2001). Defer to onPlaybackResumption so
            // only one LOAD is issued.
            if (mediaLibrarySession?.player is CastPlayer) {
                Log.d(TAG, "onSetMediaItems: Cast active — deferring LOAD to onPlaybackResumption")
                return Futures.immediateFailedFuture(
                    UnsupportedOperationException("Cast path: LOAD owned by onPlaybackResumption")
                )
            }

            val future = SettableFuture.create<MediaSession.MediaItemsWithStartPosition>()

            // "Play <something> on Tandem". Assistant, Android Auto's legacy
            // onPlayFromSearch bridge and MainActivity's MEDIA_PLAY_FROM_SEARCH
            // handler all arrive here as one item with no media id and a search
            // query attached (issue #172). Resolve it to a real book before the
            // normal path, which only understands media ids.
            val searchQuery = mediaItems.singleOrNull()
                ?.takeIf { it.mediaId == MediaItem.DEFAULT_MEDIA_ID }
                ?.requestMetadata?.searchQuery?.toString()
            if (searchQuery != null) {
                diagnosticLogger.i(LogChannel.AUTO, TAG, "onSetMediaItems searchQuery='$searchQuery' pkg=${controller.packageName}")
                serviceScope.launch(Dispatchers.IO) {
                    val hit = runCatching { autoSearchBooks(searchQuery).firstOrNull() }
                        .onFailure { Log.e(TAG, "Play-from-search failed", it) }
                        .getOrNull()
                    val item = hit?.let { resolveMediaItem(it.mediaId) }
                    if (item == null) {
                        diagnosticLogger.w(LogChannel.AUTO, TAG, "no book matches '$searchQuery'")
                        future.setException(
                            UnsupportedOperationException("No book matches \"$searchQuery\"")
                        )
                    } else {
                        val resumeMs = item.mediaMetadata.extras?.getLong("resumePositionMs", 0L) ?: 0L
                        diagnosticLogger.i(LogChannel.AUTO, TAG, "play-from-search '$searchQuery' -> ${item.mediaId} at ${resumeMs}ms")
                        future.set(
                            MediaSession.MediaItemsWithStartPosition(listOf(item), 0, resumeMs)
                        )
                    }
                }
                return future
            }

            serviceScope.launch(Dispatchers.IO) {
                // Legacy Android Auto path (onPlayFromMediaId) sends MediaItems with only
                // mediaId set and no URI. Resolve them to full items with file:// URIs.
                val resolvedItems = mediaItems.map { item ->
                    if (item.localConfiguration?.uri == null) {
                        resolveMediaItem(item.mediaId) ?: item
                    } else {
                        item
                    }
                }
                // Google Assistant / Android Auto pass startIndex = C.INDEX_UNSET (-1) when
                // they want the player to use its default; the rules for both the
                // index and the position are pure (AutoPlayRequest.kt, issue #225).
                val effectiveStartIndex = autoEffectiveStartIndex(startIndex, resolvedItems.size)
                val item = resolvedItems.getOrNull(effectiveStartIndex)
                val resumeMs = item?.mediaMetadata?.extras?.getLong("resumePositionMs", 0L) ?: 0L
                val resolvedPosition = autoStartPositionMs(startPositionMs, resumeMs)
                diagnosticLogger.i(LogChannel.AUTO, TAG, "onSetMediaItems resolved effectiveStartIndex=$effectiveStartIndex resumeMs=$resumeMs resolvedPosition=$resolvedPosition mediaId=${item?.mediaId}")
                future.set(
                    MediaSession.MediaItemsWithStartPosition(resolvedItems, effectiveStartIndex, resolvedPosition)
                )
            }
            return future
        }

        /**
         * The other way items reach the player (issue #573).
         *
         * Media3 routes `MediaController.addMediaItem(s)` here rather than
         * through [onSetMediaItems], and the default implementation — not this
         * class — would otherwise be the thing deciding. Signed in, the default
         * is still what answers; signed out, nothing is added, so a controller
         * cannot queue the previous account's book past the gate above.
         */
        override fun onAddMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
        ): ListenableFuture<MutableList<MediaItem>> {
            if (!hasAccount()) {
                diagnosticLogger.w(
                    LogChannel.AUTO, TAG,
                    "add refused — no account signed in (issue #573)",
                )
                return Futures.immediateFailedFuture(
                    UnsupportedOperationException(AUTO_SIGNED_OUT_PLAYBACK_MESSAGE)
                )
            }
            return super.onAddMediaItems(mediaSession, controller, mediaItems)
        }
    }

    // =========================================================
    // Browse tree helpers
    // =========================================================

    /**
     * The tree's shape lives in `com.booksync.auto.AutoBrowseTree` (issue #172).
     * This class is excluded from Kover as framework glue, so anything decided
     * here — tab order, node caps, ordering, the empty-state leaf — would be
     * decided where no test can see it. Everything below is therefore reduced
     * to "read Room, hand the rows to the pure builder".
     */
    private fun buildRootTabs(): List<MediaItem> = autoRootTabs()

    /**
     * One browse node's rows, by node id. Only reached with an account — the
     * gate in `onGetChildren` is above this (issue #573), which is why nothing
     * here asks about the token.
     */
    private suspend fun childrenOf(parentId: String): List<MediaItem> {
        // Whose books these are, before any of them is read (issue #575).
        if (!libraryCacheReadable()) return listOf(autoMessageItem(AUTO_UNAVAILABLE_MESSAGE))
        return when (parentId) {
            AUTO_ROOT_ID -> buildRootTabs()
            AUTO_TAB_CONTINUE -> buildContinueListeningItems()
            AUTO_TAB_LIBRARY -> buildLibraryItems()
            else -> emptyList()
        }
    }

    /**
     * Pair row → browse row. Room only: no network on the browse path.
     *
     * The bookmark goes in whole. It carries both what the row needs from it —
     * the resume position and when the book was last played — and reducing it
     * here would put the timestamp normalisation Continue Listening orders by
     * inside this class, which Kover does not see (issue #574).
     */
    private suspend fun autoBookFor(pair: BookPairEntity): AutoBook =
        pair.toAutoBook(repository.getBookmark(pair.id))

    /** Standalone audiobook row → browse row. Room only, same as above. */
    private suspend fun autoBookFor(audio: AudioBookEntity): AutoBook =
        audio.toAutoBook(repository.getProgressOnce("audiobook", audio.id))

    /**
     * The playback source for a browse row: the download, else the stream
     * (issue #171). Through [mediaUriFor] like every other builder, so a book
     * that is not downloaded is still listed and still plays; stringified only
     * because the pure tree builder must not touch `android.net.Uri`.
     */
    private fun autoSourceUrlFor(book: AutoBook): String? = mediaUriFor(
        book.audioFilename?.let { repository.localAudioFile(it) },
        book.audiobookId,
    )?.toString()

    /**
     * Cover art for a whole browse node, fetched in parallel — and, since
     * issue #612, resolved from disk only. It used to walk the full cover
     * ladder (issue #331) for every row behind one `withTimeoutOrNull` shared
     * by the whole batch: the third rung is an HTTP GET, and in a car
     * reaching a LAN-only server that GET fails on *every* browse, not
     * occasionally — so the shared timeout didn't just drop the missing
     * covers, it held the ones that had already resolved from disk hostage
     * for the same [AUTO_COVER_ART_BUDGET_MS] and then dropped those too.
     *
     * [CoverArtHelper.getBrowseCoverUri] never touches the network, so this
     * method can't block on one either. A row with nothing local renders
     * without art for this browse; [warmCoverCache] fetches the server's
     * cover in the background so the *next* browse finds it cached.
     */
    private suspend fun autoCoverUris(books: List<AutoBook>): Map<String, Uri> = coroutineScope {
        books.map { book ->
            async(Dispatchers.IO) {
                coverFetchLimit.withPermit {
                    val cover = coverArtHelper.getBrowseCoverUri(
                        book.audiobookId, book.audioFilename, book.serverCoverPath,
                    )
                    cover.uri?.let { coverArtHelper.grantAutoReadPermission(it) }
                    cover.coverPathToWarm?.let { warmCoverCache(book.audiobookId, it) }
                    book.mediaId to cover.uri
                }
            }
        }.awaitAll().mapNotNull { (id, uri) -> uri?.let { id to it } }.toMap()
    }

    /**
     * Fetches and caches one book's server cover off the browse response
     * (issue #612) — fire-and-forget, on its own [AUTO_COVER_ART_BUDGET_MS]
     * bound so a hung connection can't leak a coroutine forever. Nothing
     * awaits this; the browse that triggered it has already rendered without
     * the art, and the next one picks up whatever landed in the cache.
     */
    private fun warmCoverCache(audiobookId: Int, coverPath: String) {
        serviceScope.launch(Dispatchers.IO) {
            withTimeoutOrNull(AUTO_COVER_ART_BUDGET_MS) {
                coverFetchLimit.withPermit {
                    coverArtHelper.cacheServerCover(audiobookId, coverPath)
                }
            }
        }
    }

    /**
     * One browse node, end to end: read Room, resolve art within budget, hand
     * both to the pure builder, and never return an empty list — [emptyMessage]
     * becomes a leaf saying why, because a blank screen in a car tells the
     * driver nothing.
     */
    private suspend fun autoNode(
        emptyMessage: String,
        load: suspend () -> List<AutoBook>,
    ): List<MediaItem> = try {
        val books = load()
        val covers = autoCoverUris(books)
        autoBrowseItems(
            books = books,
            emptyMessage = emptyMessage,
            urlFor = ::autoSourceUrlFor,
            artworkFor = { covers[it.mediaId] },
        )
    } catch (e: Exception) {
        Log.e(TAG, "Error building Auto browse node", e)
        listOf(autoMessageItem(AUTO_UNAVAILABLE_MESSAGE))
    }

    /**
     * The one question every Android Auto surface asks before it reads the cache
     * or starts audio (issue #573).
     *
     * A cached in-memory read, not a request, so it is free to sit in front of
     * every callback. The token is the only thing sign-out actually changes —
     * `clearTokens` leaves the Room cache and the downloaded files alone on
     * purpose — so it is the only honest signal for "is there an account here".
     */
    private fun hasAccount(): Boolean = autoHasAccount(tokenManager.cachedAccessToken())

    /**
     * Whether the library cache may be read — and, if its owner changed, the
     * point at which the previous account's leftovers go (issue #575).
     *
     * The second question after [hasAccount], and the one that gate cannot
     * answer: an account *is* signed in, it is simply not the one whose books
     * are cached. This is the only place the check can happen in the car.
     * `UserScopeProvider.onAuthenticated()` covers every phone entry — login,
     * demo sign-in and app start — but none of those run here: Android Auto and
     * system media resumption start this `MediaLibraryService` with no Activity
     * alive, so the browse tree, the voice index and a play-by-media-id can all
     * reach Room in a process where no login path ever executed.
     *
     * Cheap enough to sit in front of every browse: after the first call in a
     * process [LibraryCacheOwner.reconcile] answers from memory.
     *
     * `Unverified` is refused rather than served. Failing open here is the whole
     * bug — it renders another account's library — and the callers turn `false`
     * into an empty node, no search hits and an unresolvable media id.
     */
    private suspend fun libraryCacheReadable(): Boolean {
        val outcome = libraryCacheOwner.reconcile()
        if (outcome != LibraryCacheReconcile.Unchanged) {
            // Computed while the previous account was signed in, and
            // onGetSearchResult answers straight out of this map.
            autoSearchResults.clear()
            diagnosticLogger.i(LogChannel.AUTO, TAG, "library cache reconciled: $outcome")
        }
        return outcome != LibraryCacheReconcile.Unverified
    }

    /**
     * Continue Listening, built from the joined flows PR #594 added rather
     * than [autoBookFor]'s per-row `getBookmark`/`getProgressOnce` (issue
     * #612): a live library of 44 in-progress books used to run 44 extra Room
     * queries on every browse and every `notifyBrowseNodeChanged` count. The
     * join already reads every bookmark and every progress row in one query
     * each — see `LibraryRepository.getRecentlyPlayedPairsWithBookmarksFlow`
     * — so this is a bounded number of queries regardless of library size.
     */
    private suspend fun buildContinueListeningItems(): List<MediaItem> = autoNode(
        emptyMessage = AUTO_NOTHING_STARTED_MESSAGE,
    ) {
        continueListeningBooks(
            pairs = repository.getRecentlyPlayedPairsWithBookmarksFlow().first()
                .map { (pair, bookmark) -> pair.toAutoBook(bookmark) },
            standalone = repository.getRecentlyPlayedStandaloneAudiobooksWithProgressFlow().first()
                .map { (audio, progress) -> audio.toAutoBook(progress) },
        )
    }

    /**
     * Everything in the library, not only what is downloaded: since issue #171
     * an undownloaded book streams, so hiding it here just made the car show a
     * shorter library than the phone.
     */
    private suspend fun buildLibraryItems(): List<MediaItem> = autoNode(
        emptyMessage = AUTO_EMPTY_LIBRARY_MESSAGE,
    ) {
        libraryBooks(
            pairs = repository.getPairsFlow().first().map { autoBookFor(it) },
            standalone = repository.getAudiobooksFlow().first().map { autoBookFor(it) },
        )
    }

    /**
     * The whole local library as one flat search index, Continue Listening
     * first (issue #172).
     *
     * That order is load-bearing: [autoSearch] breaks ties in caller order, so
     * "play Bartleby" with two Bartlebys picks the one being listened to, and a
     * blank query — Assistant's "play Tandem" — resumes the most recent book.
     */
    private suspend fun loadAutoSearchIndex(): List<AutoBook> {
        // Both halves of voice search build on this, and so does "play X on
        // Tandem" — so the owner check goes here rather than in each caller
        // (issue #575). Unverified means no hits, never a stale index.
        if (!libraryCacheReadable()) return emptyList()
        val recentPairs = repository.getRecentlyPlayedPairsFlow().first().map { autoBookFor(it) }
        val recentStandalone = repository.getRecentlyPlayedStandaloneAudiobooksFlow().first()
            .map { autoBookFor(it) }
        val recent = continueListeningBooks(recentPairs, recentStandalone)
        // Uncapped on purpose: a node cap is a rendering limit, and applying it
        // here would make books past it unsayable.
        val all = mergedLibrary(
            pairs = repository.getPairsFlow().first().map { autoBookFor(it) },
            standalone = repository.getAudiobooksFlow().first().map { autoBookFor(it) },
        )
        return autoSearchIndex(recent, all)
    }

    /** The books [autoSearch] picked, as playable items. Empty means no hits. */
    private suspend fun autoSearchBooks(query: String): List<AutoBook> {
        val index = loadAutoSearchIndex()
        val byId = index.associateBy { it.mediaId }
        return autoSearch(query, index.map { it.asSearchable() }).mapNotNull { byId[it.mediaId] }
    }

    private suspend fun autoSearchItems(query: String): List<MediaItem> {
        val books = autoSearchBooks(query)
        val covers = autoCoverUris(books)
        // null: a search browser draws its own "no results" — a message row
        // among the results would read as a hit.
        return autoBrowseItems(books, null, ::autoSourceUrlFor) { covers[it.mediaId] }
    }

    /**
     * Pull the server's position before resuming, bounded so an unreachable
     * server can't stall playback.
     *
     * Only the paths that decide where audio *starts* do this. The browse-tree
     * builders deliberately don't: they render a list and would otherwise fire
     * one request per row on every browse.
     */
    private suspend fun refreshPositionBeforeResume(scope: String, id: Int) {
        when (scope) {
            "pair" -> {
                withTimeoutOrNull(SERVER_POSITION_TIMEOUT_MS) {
                    repository.refreshBookmark(id)
                } ?: Log.w(TAG, "resume: server position unavailable in time — using local cache")

                // Re-fetch the sync map if a re-transcription invalidated the cached one
                // (issue #55) — the synced-page display converts through these points,
                // and a stale cache resolves to audio timestamps that no longer exist.
                // Bounded like the position pull above: playback must not wait on it.
                withTimeoutOrNull(SERVER_POSITION_TIMEOUT_MS) {
                    repository.ensureSyncMapCached(id)
                } ?: Log.w(TAG, "resume: sync map not available in time — using local cache")
            }
            // Standalone audiobooks have no pair and no sync map — one bounded
            // pull of the canonical progress record (issue #162).
            "audiobook" -> {
                withTimeoutOrNull(SERVER_POSITION_TIMEOUT_MS) {
                    repository.refreshProgress("audiobook", id)
                } ?: Log.w(TAG, "resume: server position unavailable in time — using local cache")
            }
        }
    }

    private suspend fun resolveMediaItem(mediaId: String): MediaItem? {
        // The path the issue's downloaded book took: a head unit remembers an id
        // and asks for it directly, and a file already on disk needs no token,
        // so nothing below here could refuse it. Null is the refusal, and every
        // caller already turns it into one (issue #575).
        if (!libraryCacheReadable()) return null
        return when (val id = MediaId.parse(mediaId)) {
            is MediaId.Pair -> {
                val pair = repository.getPairById(id.pairId) ?: return null
                // This is the playback-start path — what it returns is where
                // audio actually begins — so pull the server's position first.
                // Reading only the local cache meant a position set on another
                // device was never seen here. Bounded, so an unreachable server
                // falls back to the cache instead of stalling playback.
                refreshPositionBeforeResume("pair", id.pairId)
                val bookmark = repository.getBookmark(id.pairId)
                // Where audio actually starts (issue #643). Not
                // `bookmark.audioPositionMs`: that is the last point the
                // *audiobook* was played, which is the wrong answer when the
                // user has been reading. The ladder derives the audio position
                // from the ebook anchor off the sync map re-cached just above,
                // and falls back to the stored position when it cannot.
                val resumeMs = repository.audioStartMsFor(id.pairId, bookmark)
                // Bytes, not a URI (issue #570): this item goes on the media
                // session, and SystemUI cannot open a FileProvider cover.
                val artwork = coverArtHelper.getCoverArtworkData(
                    pair.audiobookId, pair.audiobookFilename, pair.audiobookCoverPath,
                )
                buildPairMediaItem(pair, bookmark, resumeMs, artwork)
            }
            is MediaId.Audiobook -> {
                val audio = repository.getAudiobookById(id.audiobookId) ?: return null
                // Same rule as the pair branch (issue #162).
                refreshPositionBeforeResume("audiobook", id.audiobookId)
                val progress = repository.getProgressOnce("audiobook", id.audiobookId)
                // Bytes, not a URI — see the pair branch (issue #570).
                val artwork = coverArtHelper.getCoverArtworkData(
                    id.audiobookId, audio.filename, audio.coverFilename,
                )
                buildAudiobookMediaItem(audio, progress, artwork)
            }
            null -> null
        }
    }

    /**
     * Null only when there is nothing playable at all — no downloaded file
     * *and* no configured server.
     *
     * A filename the app refuses to resolve (issue #177) no longer removes the
     * book from the browse tree: it means "not downloaded", and the stream URL
     * is built from the audiobook id, which never came from a filename.
     *
     * The item itself comes from the same [autoBookItem] the browse tree uses
     * (issue #225); only the source selection stays here, because it stats
     * the filesystem.
     */
    private fun buildPairMediaItem(
        pair: BookPairEntity,
        bookmark: BookmarkEntity?,
        resumePositionMs: Long,
        artworkData: ByteArray?
    ): MediaItem? {
        val uri = mediaUriFor(repository.localAudioFile(pair.audiobookFilename), pair.audiobookId)
            ?: return null
        return autoBookItem(
            pair.toAutoBook(bookmark, resumePositionMs), uri.toString(),
            artwork = null, artworkData = artworkData,
        )
    }

    /** Null for the same reason as [buildPairMediaItem] (issue #177). */
    private fun buildAudiobookMediaItem(
        audio: AudioBookEntity,
        progress: UserProgressEntity?,
        artworkData: ByteArray?
    ): MediaItem? {
        val uri = mediaUriFor(repository.localAudioFile(audio.filename), audio.id)
            ?: return null
        return autoBookItem(
            audio.toAutoBook(progress), uri.toString(),
            artwork = null, artworkData = artworkData,
        )
    }
}
