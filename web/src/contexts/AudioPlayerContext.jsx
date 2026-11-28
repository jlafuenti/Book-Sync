import React, { createContext, useContext, useState, useRef, useCallback, useEffect } from 'react'
import {
    getAudiobookStreamUrl, coverSrc, getPosition, getDeviceId,
    playOnSpeaker, getSpeakerState, speakerCommand, speakerErrorMessage,
} from '../api'
import {
    applyMetadata, applyPositionState, setPlaybackState, bindActionHandlers, clearMediaSession,
} from '../lib/mediaSession'
import { SKIP_SECONDS, RESUME_REWIND_SECONDS } from '../lib/playbackOffsets'
// The contract's write rules live in one module (issue #274): which scope a
// save addresses, the device triple, who may claim `source`, and what counts as
// a conflict. Nothing here assembles a position payload by hand.
import { positionTarget, writePosition, keepalivePosition, conflictFrom } from '../lib/position'

const AudioPlayerContext = createContext(null)

// Write a history-log entry every 30 min of continuous playback (in addition
// to pause / stop / ended boundaries). Keeps the Session History panel clean —
// a 1-hour uninterrupted session logs ~2 entries instead of ~720.
const LOG_INTERVAL_MS = 30 * 60 * 1000

// Position-save cadence (issue #65). The heartbeat ticks every 5s, but a
// network push only goes out once NETWORK_SAVE_INTERVAL_MS has elapsed since
// the last successful one — recording "position advanced 5s" as a Postgres
// UPDATE 720 times an hour per device bought nothing, since the server copy
// only matters for cross-device resume, where 30s of staleness is
// imperceptible. Session boundaries (pause, seek, sleep-timer stop, book
// change, stop, unload) flush immediately regardless. Android's
// AudioPlayerService keeps the same two numbers; see
// docs/position-sync-contract.md § Save cadence before changing either.
const HEARTBEAT_TICK_MS = 5000
const NETWORK_SAVE_INTERVAL_MS = 30_000
// A slider scrub fires many seeks; coalesce them into one write.
const SEEK_FLUSH_DEBOUNCE_MS = 1000

// Playback offsets (issue #42) live in ../lib/playbackOffsets: the two numbers
// are a cross-platform contract (Android's PlaybackOffsets, the server's
// default_rewind_seconds), and the reader -> audiobook handoff sites import
// the rewind from there too (issue #212), so they cannot drift from the
// player's own copy. See docs/position-sync-contract.md § Playback offsets.

// What the listener is told when the stream dies and the one-shot token
// re-mint could not bring it back (issue #214). Deliberately names the three
// plausible causes rather than blaming the network: the file may have been
// deleted or renamed server-side, which no amount of retrying fixes.
export const STREAM_ERROR_MESSAGE =
    'Playback stopped — the audio stream could not be loaded. Check your connection, or the file may have moved.'

// How often the Media Session scrubber is updated from `timeupdate` (issue
// #62). The OS interpolates between updates, so ~1 s is plenty.
const POSITION_STATE_INTERVAL_MS = 1000

// "Play on speaker" through Music Assistant: the player's remote mode. While a
// speaker plays the book, the Tandem provider inside Music Assistant writes the
// position (as `music-assistant:<instance>`), so this tab writes none at all —
// a local write of the paused element's stale clock would fight it. See
// docs/position-sync-contract.md § Playing on a speaker before changing any of
// this. Remote mode is held in memory only and does not survive a reload.
//
// How often the speaker's state is polled while the tab is visible.
export const SPEAKER_POLL_MS = 5000
// After telling the speaker to stop, how long to give the provider's stop-write
// to reach the server before re-reading the position from it.
export const SPEAKER_STOP_GRACE_MS = 1500
// Consecutive polls that show the speaker on something else (or stopped) before
// leaving remote mode. One is not enough: MA reports the old item for a moment
// while it switches.
const SPEAKER_MISS_LIMIT = 2
// Consecutive failed polls before giving up on the speaker.
const SPEAKER_ERROR_LIMIT = 3
// MA's `elapsed_time_last_updated` is MA's clock; trust the lag it implies only
// when it is plausible, so a skewed clock cannot throw the display off.
const MAX_SPEAKER_LAG_S = 60

// Where a speaker is now, by its last sample: interpolated while it plays.
function remotePositionOf(r) {
    if (!r) return 0
    let pos = r.positionS || 0
    if (r.state === 'playing') pos += Math.max(0, (Date.now() - r.sampledAt) / 1000)
    return r.durationS > 0 ? Math.min(pos, r.durationS) : pos
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

// Playback speed persists across sessions (issue #57). Kept in localStorage —
// device-local, like Android's SharedPreferences equivalent.
const SPEED_STORAGE_KEY = 'tandem_player_speed'
const MIN_SPEED = 0.5
const MAX_SPEED = 3

function loadStoredSpeed() {
    const stored = parseFloat(localStorage.getItem(SPEED_STORAGE_KEY))
    if (Number.isFinite(stored) && stored >= MIN_SPEED && stored <= MAX_SPEED) {
        return stored
    }
    return 1
}

export function useAudioPlayer() {
    return useContext(AudioPlayerContext)
}

export function AudioPlayerProvider({ children }) {
    const audioRef = useRef(null)
    const saveIntervalRef = useRef(null)
    const sleepTimerRef = useRef(null)
    // Last time we wrote a history-log entry (append_to_log=true). Updated on
    // pause, ended, 30-min tick, and beforeunload. Only advanced while playing,
    // so pauses freeze the 30-min clock.
    const lastLogTimeRef = useRef(0)
    // Latest audiobook / timing refs so the beforeunload handler can read
    // current state without re-binding the listener on every state change.
    const currentAudiobookRef = useRef(null)
    // Live "was playing at this instant" snapshot for the unload handler
    // (product rule: a save only claims `source` when playing or triggered
    // by an explicit user command — see `onUnload` below). A plain `playing`
    // state read would be stale here since this ref, like currentAudiobookRef,
    // exists so the mount-only unload listener can see current state without
    // re-binding on every play/pause.
    const playingRef = useRef(false)
    // Guards the stream-error recovery below against retry loops: only one
    // re-mint attempt per load. Cleared once playback resumes successfully —
    // and, since issue #214, also on the error that says the re-minted source
    // is broken too, so the guard cannot latch for the rest of the session.
    const recoveringStreamRef = useRef(false)
    // The `canplay` listener a recovery attempt is waiting on, so a failed
    // attempt can detach it instead of leaving it armed on the element.
    const pendingCanPlayRef = useRef(null)
    // Re-mints the stream and resumes; installed by the mount-only effect
    // below so `retryPlayback` can call it from the provider scope.
    const restartStreamRef = useRef(async () => {})
    // Network-push throttle (issue #65): when the last push *succeeded*, and
    // whether one is still in flight. A failed push leaves lastPushTimeRef
    // alone so the next tick retries instead of waiting out another 30s.
    const lastPushTimeRef = useRef(0)
    const pushInFlightRef = useRef(false)
    const seekFlushTimerRef = useRef(null)
    // Latest flushPosition, readable from timer callbacks (sleep timer, seek
    // debounce) that would otherwise close over a stale one.
    const flushRef = useRef(() => Promise.resolve())
    // Last time the OS scrubber was fed (Media Session position state).
    const lastPositionStateRef = useRef(0)
    // Issue #697: the start position play() asked for, in seconds, held from
    // play() until the `canplay` handler has applied it. Until then the element
    // sits at 0 with no duration, so anything that reads `audio.currentTime`
    // would see 0 — and a write of 0 on a paired book moves the ebook back to
    // the start too. `positionSeconds()` answers with this instead, and the
    // transport ignores commands while it is set. Null once the audio is ready.
    const pendingStartRef = useRef(null)
    // play()'s one-shot start listener, so a second play() before the first
    // book was ready can detach it rather than let it seek the new book to the
    // old book's position.
    const startCanPlayRef = useRef(null)

    // Remote mode (Music Assistant). The ref is what every write path checks,
    // synchronously; the state mirrors it for rendering. Null when this device
    // plays. Otherwise { playerId, name, audiobookId, state, positionS,
    // sampledAt, durationS, volume, connecting, misses, errors, seenOurs }.
    const remoteRef = useRef(null)
    const [remote, setRemoteState] = useState(null)
    const [speakerError, setSpeakerError] = useState(null)
    // Re-renders once a second while a speaker plays, so the interpolated
    // position moves on screen between polls.
    const [, setRemoteTick] = useState(0)
    const commitRemote = useCallback((next) => {
        remoteRef.current = next
        setRemoteState(next)
    }, [])

    const [currentAudiobook, setCurrentAudiobook] = useState(null) // { id, title, author, coverPath, durationSeconds, pairId, pairedEbookId }
    const [pairedEbookId, setPairedEbookId] = useState(null)
    const [playing, setPlaying] = useState(false)
    const [currentTime, setCurrentTime] = useState(0)
    const [duration, setDuration] = useState(0)
    const [speed, setSpeedState] = useState(loadStoredSpeed)
    const [sleepMinutes, setSleepMinutes] = useState(null)
    // Set when a bookmark/progress write comes back `rejected: true` (issue
    // #54 stale-write conflict) carrying a newer position from a genuinely
    // *different* device. { position (seconds), deviceName }. Never set (and
    // never auto-seeked) for a rejection that just echoes this device's own
    // id -- e.g. this device's retried/out-of-order write bouncing off itself.
    const [staleConflict, setStaleConflict] = useState(null)
    // Playback failure the listener needs to know about (issue #214): the
    // stream died and the one-shot token re-mint did not bring it back. Null
    // while playback is healthy; cleared the moment the element can play
    // again. Without it a network drop, a deleted file or a second failing
    // source just showed a normal-looking paused player.
    const [playbackError, setPlaybackError] = useState(null)
    // True from play() until the saved position has been applied (issue #697).
    const [loading, setLoading] = useState(false)

    // Where the player is, for anything that saves or reports it: the pending
    // start while loading, the element's clock after.
    const positionSeconds = useCallback(() => (
        pendingStartRef.current ?? audioRef.current?.currentTime ?? 0
    ), [])

    // Attach to every updatePosition call as `.then(handleConflict)`.
    // Passes the result through unchanged so it stays chainable.
    const handleConflict = useCallback((result) => {
        const conflict = conflictFrom(result)
        if (conflict) {
            setStaleConflict({
                position: conflict.audioPositionMs / 1000,
                deviceName: conflict.deviceName,
            })
        }
        return result
    }, [])

    const clearStaleConflict = useCallback(() => setStaleConflict(null), [])

    // Issue #214. Retry re-mints the stream and resumes at the *exact*
    // position: a transparent refresh, not a user resume, so it is one of the
    // paths the contract exempts from the resume rewind (§ Playback offsets).
    const clearPlaybackError = useCallback(() => setPlaybackError(null), [])
    const retryPlayback = useCallback(() => {
        setPlaybackError(null)
        return restartStreamRef.current({ resume: true })
    }, [])

    // The one position write for the player (issue #65). Boundary flushes call
    // it directly; the heartbeat calls it only when the throttle says so.
    //
    // `appendToLog` marks a session boundary (history entry + resets the
    // 30-min continuous-playback clock). `claimFormat` follows the product
    // rule from `onUnload`: only a playing player or an explicit user command
    // claims `source`. `target` lets a book-change flush name the book being
    // left after state has already moved on.
    const flushPosition = useCallback(({ appendToLog = false, claimFormat = true, target = null } = {}) => {
        const audio = audioRef.current
        const ab = target || currentAudiobookRef.current
        if (!audio || !ab) return Promise.resolve()
        // A speaker has the book: its provider is the writer (remote mode).
        if (remoteRef.current) return Promise.resolve()
        if (appendToLog) lastLogTimeRef.current = Date.now()
        pushInFlightRef.current = true
        return writePosition(positionTarget(ab, 'audiobook'), {
            audio_position_ms: Math.floor(positionSeconds() * 1000),
            append_to_log: appendToLog,
        }, { claimSource: claimFormat ? 'audiobook' : null }).then((result) => {
            lastPushTimeRef.current = Date.now()
            return handleConflict(result)
        }).catch(() => {}).finally(() => {
            pushInFlightRef.current = false
        })
    }, [handleConflict, positionSeconds])

    useEffect(() => {
        flushRef.current = flushPosition
    }, [flushPosition])

    // Seek / speed changes: one write after the last change settles, so a
    // slider scrub doesn't turn into a burst of PUTs.
    const scheduleFlush = useCallback(() => {
        if (!currentAudiobookRef.current || remoteRef.current) return
        if (seekFlushTimerRef.current) clearTimeout(seekFlushTimerRef.current)
        seekFlushTimerRef.current = setTimeout(() => {
            seekFlushTimerRef.current = null
            flushRef.current({ appendToLog: false, claimFormat: playingRef.current })
        }, SEEK_FLUSH_DEBOUNCE_MS)
    }, [])

    // Create audio element once
    useEffect(() => {
        audioRef.current = new Audio()
        audioRef.current.preload = 'auto'
        // Apply the restored speed to the element from the start; play() also
        // re-applies it on every src swap.
        audioRef.current.playbackRate = loadStoredSpeed()

        const audio = audioRef.current
        // Media Session (issue #62): mirror element state to the OS so the
        // lock-screen / notification controls and scrubber stay truthful.
        // Position state is throttled — timeupdate fires ~4×/s and the OS
        // scrubber interpolates between updates anyway.
        const positionState = () => applyPositionState({
            duration: audio.duration, position: audio.currentTime, playbackRate: audio.playbackRate,
        })
        // Playback happening at all is the proof the failure is over
        // (issue #214) — clear the banner on either signal.
        const onPlay = () => { setPlaying(true); setPlaybackState('playing'); setPlaybackError(null) }
        const onPause = () => { setPlaying(false); setPlaybackState('paused') }
        const onCanPlay = () => setPlaybackError(null)
        const onTimeUpdate = () => {
            // Loading (issue #697): the element's 0 is not a position; keep
            // showing the saved one until the start seek has landed.
            if (pendingStartRef.current !== null) return
            setCurrentTime(audio.currentTime)
            const now = Date.now()
            if (now - lastPositionStateRef.current >= POSITION_STATE_INTERVAL_MS) {
                lastPositionStateRef.current = now
                positionState()
            }
        }
        const onDurationChange = () => {
            // An emptied element reports no duration; while loading, keep the
            // book's known length on screen rather than dropping to 0:00.
            if (audio.duration || pendingStartRef.current === null) setDuration(audio.duration || 0)
            positionState()
        }
        const onEnded = () => {
            setPlaying(false)
            setPlaybackState('paused')
            // Mark complete on finish. Reads currentAudiobookRef (not the
            // `currentAudiobook` state closed over by this mount-only effect,
            // which is permanently null) -- same fix as onError below, which
            // already uses the ref for the same reason.
            const ab = currentAudiobookRef.current
            if (ab) {
                // ONE write: completion, final position, and the "finished"
                // history entry travel together. As two writes they were
                // adjudicated separately, so the completion flag could land
                // while the position was rejected as stale (or vice versa).
                writePosition(positionTarget(ab, 'audiobook'), {
                    is_completed: true,
                    audio_position_ms: audio ? Math.floor(audio.currentTime * 1000) : undefined,
                    append_to_log: true,
                    // Reaching the end of the file *is* the explicit playback
                    // event the contract lets claim the format.
                }, { claimSource: 'audiobook' }).then(handleConflict).catch(() => {})
                lastLogTimeRef.current = Date.now()
            }
        }

        // A recovery attempt waits on one `canplay`. If the attempt fails
        // instead, that listener has to come off the element — an armed
        // listener from a dead attempt would fire on the *next* successful
        // load and yank the position back to where the failure happened.
        const detachPendingCanPlay = () => {
            if (pendingCanPlayRef.current) {
                audio.removeEventListener('canplay', pendingCanPlayRef.current)
                pendingCanPlayRef.current = null
            }
        }

        // Re-mint a fresh scoped stream URL and pick up where we left off.
        // `resume` forces playback (an explicit Retry tap); by default the
        // element's own paused state decides, so a recovery does not start
        // playing a player the user had paused.
        const restartStream = async ({ resume = null } = {}) => {
            const ab = currentAudiobookRef.current
            if (!ab) return
            const wasPlaying = resume === null ? !audio.paused : resume
            // During the load window this is the saved start, not the empty
            // element's 0 (issue #697).
            const posSeconds = positionSeconds()
            const rate = audio.playbackRate
            detachPendingCanPlay()
            try {
                const url = await getAudiobookStreamUrl(ab.id)
                audio.src = url
                audio.load()
                const onRecovered = () => {
                    // Exact position, no resume rewind: this is a transparent
                    // token refresh, not a user resume (issue #42). Same for
                    // speed — load() may reset playbackRate to default.
                    // A recovery inside the load window applies the start
                    // itself, so it finishes what play() began — including
                    // starting playback (issue #697).
                    const finishingLoad = pendingStartRef.current !== null
                    audio.currentTime = posSeconds
                    audio.playbackRate = rate
                    if (finishingLoad) {
                        pendingStartRef.current = null
                        setLoading(false)
                    }
                    if (wasPlaying || finishingLoad) audio.play()
                    detachPendingCanPlay()
                    recoveringStreamRef.current = false
                    setPlaybackError(null)
                }
                pendingCanPlayRef.current = onRecovered
                audio.addEventListener('canplay', onRecovered)
            } catch {
                // Couldn't even get a URL — offline, or the file is gone.
                recoveringStreamRef.current = false
                setPlaybackError(STREAM_ERROR_MESSAGE)
            }
        }
        restartStreamRef.current = restartStream

        // The media token embedded in audio.src is short-lived (15 min, see
        // issue #50). A long pause/seek session can outlive it, causing the
        // browser to fail a byte-range (re)request with a 401. Re-mint a
        // fresh scoped URL and resume from the same position -- once per
        // load, to avoid retry loops on genuine playback failures.
        //
        // Issue #214: when the re-minted source errors too, no `canplay` ever
        // fires, so the guard used to stay `true` and every later error was
        // silently swallowed for the rest of the session. That second error
        // now ends the attempt: it releases the guard (a later transient
        // failure can self-heal) and tells the listener what happened.
        const onError = () => {
            const ab = currentAudiobookRef.current
            if (!ab) return
            if (recoveringStreamRef.current) {
                recoveringStreamRef.current = false
                detachPendingCanPlay()
                setPlaybackError(STREAM_ERROR_MESSAGE)
                return
            }
            recoveringStreamRef.current = true
            restartStream()
        }

        audio.addEventListener('play', onPlay)
        audio.addEventListener('pause', onPause)
        audio.addEventListener('canplay', onCanPlay)
        audio.addEventListener('timeupdate', onTimeUpdate)
        audio.addEventListener('durationchange', onDurationChange)
        audio.addEventListener('ended', onEnded)
        audio.addEventListener('error', onError)

        return () => {
            // Issue #469: both of these live in refs and are otherwise cleared
            // only when re-scheduled or when they fire, so unmounting left them
            // running. A leaked seek flush writes a position for the book the
            // user has just left -- the silent wrong-position write that
            // docs/position-sync-contract.md exists to prevent -- and a leaked
            // sleep timer pauses a detached element minutes later. The
            // heartbeat interval below already clears itself this way.
            if (seekFlushTimerRef.current) {
                clearTimeout(seekFlushTimerRef.current)
                seekFlushTimerRef.current = null
            }
            if (sleepTimerRef.current) {
                clearTimeout(sleepTimerRef.current)
                sleepTimerRef.current = null
            }
            audio.removeEventListener('play', onPlay)
            audio.removeEventListener('pause', onPause)
            audio.removeEventListener('canplay', onCanPlay)
            detachPendingCanPlay()
            audio.removeEventListener('timeupdate', onTimeUpdate)
            audio.removeEventListener('durationchange', onDurationChange)
            audio.removeEventListener('ended', onEnded)
            audio.removeEventListener('error', onError)
            audio.pause()
            audio.src = ''
        }
    }, []) // eslint-disable-line react-hooks/exhaustive-deps

    // Keep the latest audiobook in a ref so the beforeunload handler can read
    // it without having to re-bind every time it changes.
    useEffect(() => {
        currentAudiobookRef.current = currentAudiobook
    }, [currentAudiobook])

    useEffect(() => {
        playingRef.current = playing
    }, [playing])

    // Media Session metadata (issue #62): what the lock screen shows. The
    // cover goes through coverSrc() — the same short-lived scoped media token
    // every other <img> uses (issue #50) — so it resolves asynchronously;
    // publish title/author at once and add the artwork when the token lands.
    useEffect(() => {
        if (!currentAudiobook) return
        let cancelled = false
        const base = { title: currentAudiobook.title, artist: currentAudiobook.author, artworkUrl: null }
        applyMetadata(base)
        if (currentAudiobook.coverPath) {
            coverSrc(currentAudiobook.coverPath)
                .then((url) => { if (!cancelled && url) applyMetadata({ ...base, artworkUrl: url }) })
                .catch(() => {})
        }
        return () => { cancelled = true }
    }, [currentAudiobook])

    // Heartbeat while playing (issue #65): ticks every 5s, but only pushes to
    // the server once NETWORK_SAVE_INTERVAL_MS has passed since the last
    // successful push. The unload keepalive covers a tab close; a browser
    // crash costs at most 30s, which is what the server copy is for anyway
    // (cross-device resume). The history entry is gated separately on
    // `append_to_log`, which flips true once every 30 min of continuous
    // playback (pauses freeze both clocks because this interval stops running
    // when `playing` goes false).
    useEffect(() => {
        if (saveIntervalRef.current) clearInterval(saveIntervalRef.current)

        if (playing && currentAudiobook) {
            // Seed both timers so the first log entry lands 30 min into the
            // session and the first push 30s in — not immediately on resume,
            // which just flushed on the pause boundary.
            if (lastLogTimeRef.current === 0) {
                lastLogTimeRef.current = Date.now()
            }
            lastPushTimeRef.current = Date.now()
            saveIntervalRef.current = setInterval(() => {
                const now = Date.now()
                const shouldLog = now - lastLogTimeRef.current >= LOG_INTERVAL_MS
                const pushDue = now - lastPushTimeRef.current >= NETWORK_SAVE_INTERVAL_MS
                if (shouldLog || (pushDue && !pushInFlightRef.current)) {
                    flushPosition({ appendToLog: shouldLog, claimFormat: true })
                }
            }, HEARTBEAT_TICK_MS)
        }

        return () => {
            if (saveIntervalRef.current) clearInterval(saveIntervalRef.current)
        }
    }, [playing, currentAudiobook, flushPosition])

    // Final history entry when the tab closes / reloads. Regular fetch is
    // aborted during unload, so we use the keepalive helper that sends the
    // request in the background. sendBeacon can't be used here because the
    // canonical position endpoint is PUT, not POST.
    //
    // claimFormat = was actually playing at this instant (product rule: a
    // save only claims `source` when playing, or triggered by an explicit
    // user command — this teardown is neither when the player is paused/idle
    // in the background). `PositionUpdate.source` is optional precisely so
    // this save can move the position without re-claiming the format.
    // Idempotence for the lifecycle flush below (issue #158): what the last
    // keepalive sent, as `scope:id:positionMs`. visibilitychange → hidden
    // fires on every tab switch and the payload carries `append_to_log:
    // true`, so an un-deduped handler would spam the session history with
    // identical entries. Playback moving on changes the key and re-arms it.
    const lastKeepaliveRef = useRef(null)

    useEffect(() => {
        const onUnload = () => {
            const audio = audioRef.current
            const ab = currentAudiobookRef.current
            if (!ab || !audio) return
            // Remote mode: the element's clock is the hand-off position, long
            // stale; the speaker's provider is writing the real one.
            if (remoteRef.current) return
            const claimFormat = playingRef.current
            const target = positionTarget(ab, 'audiobook')
            const positionMs = Math.floor(positionSeconds() * 1000)
            const key = `${target[0]}:${target[1]}:${positionMs}`
            if (lastKeepaliveRef.current === key) return
            lastKeepaliveRef.current = key
            keepalivePosition(target, {
                audio_position_ms: positionMs,
                append_to_log: true,
            }, { claimSource: claimFormat ? 'audiobook' : null })
        }
        // pagehide fires more reliably than beforeunload on mobile Safari; on
        // an iOS PWA neither is guaranteed — visibilitychange → hidden is the
        // last event that reliably runs there (issue #158).
        const onVisibilityChange = () => {
            if (document.visibilityState === 'hidden') onUnload()
        }
        window.addEventListener('pagehide', onUnload)
        window.addEventListener('beforeunload', onUnload)
        document.addEventListener('visibilitychange', onVisibilityChange)
        return () => {
            window.removeEventListener('pagehide', onUnload)
            window.removeEventListener('beforeunload', onUnload)
            document.removeEventListener('visibilitychange', onVisibilityChange)
        }
    }, [positionSeconds])

    // ---- Remote mode: a Music Assistant speaker has the book ----

    // Fold one `GET /api/speakers/{id}/state` (or play response) into the
    // remote record. Returns false when the speaker is not on our book, or has
    // stopped — a "miss" the poller counts.
    const applySpeakerState = useCallback((st) => {
        const r = remoteRef.current
        if (!r || !st) return false
        const volume = Number.isFinite(st.volume) ? st.volume : r.volume
        const onOurs = st.audiobook_id === r.audiobookId && st.state !== 'idle'
        if (!onOurs) {
            commitRemote({ ...r, volume, connecting: false, misses: r.misses + 1, errors: 0 })
            return false
        }
        let positionS = Number.isFinite(st.position_s) ? st.position_s : remotePositionOf(r)
        if (st.state === 'playing' && Number.isFinite(st.position_s) && Number.isFinite(st.position_updated_at)) {
            const lag = Date.now() / 1000 - st.position_updated_at
            if (lag > 0 && lag <= MAX_SPEAKER_LAG_S) positionS += lag
        }
        commitRemote({
            ...r, state: st.state, positionS, sampledAt: Date.now(),
            durationS: Number.isFinite(st.duration_s) && st.duration_s > 0 ? st.duration_s : r.durationS,
            volume, connecting: false, misses: 0, errors: 0, seenOurs: true,
        })
        return true
    }, [commitRemote])

    // Transport while remote: update the record optimistically (the next poll
    // corrects it) and send the command. A failure is shown, not fatal — the
    // poller decides whether the speaker is still ours.
    const sendRemote = useCallback((action, args = {}, patch = {}) => {
        const r = remoteRef.current
        if (!r || r.connecting) return
        commitRemote({ ...r, positionS: remotePositionOf(r), sampledAt: Date.now(), ...patch })
        speakerCommand(r.playerId, action, args).catch((err) => setSpeakerError(speakerErrorMessage(err)))
    }, [commitRemote])

    // Come back from the speaker to this device.
    //
    // `stopSpeaker` when the speaker is still on our book (the user picked
    // "This device", or stopped the player); not when it has moved on to
    // something else, which is somebody else's listening now. The position is
    // then re-read from the server — the single source of truth — once the
    // provider's stop-write has had a moment to land. If the record still names
    // *this* device, the provider's write has not arrived, and the last polled
    // speaker position is used instead, so a slow write cannot send the
    // listener back to where the hand-off began.
    const leaveRemote = useCallback(async ({ resume = false, stopSpeaker = false } = {}) => {
        const r = remoteRef.current
        if (!r || r.leaving) return
        commitRemote({ ...r, connecting: true, leaving: true })
        if (stopSpeaker) {
            try { await speakerCommand(r.playerId, 'stop', {}) } catch { /* it may be gone already */ }
            await sleep(SPEAKER_STOP_GRACE_MS)
        }
        const polledS = remotePositionOf(r)
        const ab = currentAudiobookRef.current
        let targetS = polledS
        if (ab) {
            try {
                const pos = await getPosition(...positionTarget(ab, 'audiobook'))
                const serverS = pos && Number.isFinite(pos.audio_position_ms) ? pos.audio_position_ms / 1000 : null
                const stillOurs = pos?.device_id && pos.device_id === getDeviceId()
                if (serverS !== null && (!stillOurs || !r.seenOurs)) targetS = serverS
            } catch {
                // Offline: the last polled position is the best there is.
            }
        }
        commitRemote(null)
        const audio = audioRef.current
        if (!audio || currentAudiobookRef.current?.id !== r.audiobookId) return
        audio.currentTime = targetS
        setCurrentTime(targetS)
        applyPositionState({ duration: audio.duration, position: targetS, playbackRate: audio.playbackRate })
        if (resume) audio.play()
    }, [commitRemote])

    const leaveRemoteRef = useRef(leaveRemote)
    useEffect(() => { leaveRemoteRef.current = leaveRemote }, [leaveRemote])

    // Hand the book to a speaker: (1) pause here, (2) flush the position and
    // wait — Music Assistant resumes from the server's copy, and the last
    // heartbeat may be 30 s old — (3) ask the server to play, (4) remote mode.
    // A refusal at (3) restores local playback and says why.
    const castToSpeaker = useCallback(async (player) => {
        const audio = audioRef.current
        const ab = currentAudiobookRef.current
        if (!audio || !ab || !player?.id || pendingStartRef.current !== null) return false
        if (remoteRef.current) {
            if (remoteRef.current.playerId === player.id) return true
            await leaveRemoteRef.current({ resume: false, stopSpeaker: true })
        }
        setSpeakerError(null)
        const wasPlaying = !audio.paused
        if (seekFlushTimerRef.current) {
            clearTimeout(seekFlushTimerRef.current)
            seekFlushTimerRef.current = null
        }
        audio.pause()
        // Moving the book to a speaker is an explicit user command: it claims the format.
        await flushPosition({ appendToLog: true, claimFormat: true })
        const startS = positionSeconds()
        commitRemote({
            playerId: player.id, name: player.name || player.id, audiobookId: ab.id,
            state: 'playing', positionS: startS, sampledAt: Date.now(),
            durationS: duration || ab.durationSeconds || 0,
            volume: Number.isFinite(player.volume) ? player.volume : null,
            connecting: true, misses: 0, errors: 0, seenOurs: false,
        })
        try {
            const st = await playOnSpeaker(player.id, ab.id)
            if (!applySpeakerState(st)) {
                // MA has not switched items yet; the poller will see it.
                const r = remoteRef.current
                if (r) commitRemote({ ...r, connecting: false, misses: 0 })
            }
            return true
        } catch (err) {
            commitRemote(null)
            setSpeakerError(speakerErrorMessage(err))
            if (wasPlaying) audio.play()
            return false
        }
    }, [applySpeakerState, commitRemote, duration, flushPosition, positionSeconds])

    const returnToDevice = useCallback(({ resume = true } = {}) => (
        leaveRemote({ resume, stopSpeaker: true })
    ), [leaveRemote])

    const setSpeakerVolume = useCallback((volume) => {
        const v = Math.max(0, Math.min(100, Math.round(volume)))
        sendRemote('volume', { volume: v }, { volume: v })
    }, [sendRemote])

    const clearSpeakerError = useCallback(() => setSpeakerError(null), [])

    // Poll the speaker while remote and the tab is visible; catch up at once
    // when it becomes visible again.
    const remotePlayerId = remote?.playerId || null
    useEffect(() => {
        if (!remotePlayerId) return
        let timer = null
        let cancelled = false
        const poll = async () => {
            const r = remoteRef.current
            if (!r || r.playerId !== remotePlayerId || r.connecting) return
            try {
                const st = await getSpeakerState(remotePlayerId)
                if (cancelled || remoteRef.current?.playerId !== remotePlayerId) return
                applySpeakerState(st)
                if (remoteRef.current.misses >= SPEAKER_MISS_LIMIT) {
                    leaveRemoteRef.current({ resume: false, stopSpeaker: false })
                }
            } catch (err) {
                const cur = remoteRef.current
                if (cancelled || !cur || cur.playerId !== remotePlayerId) return
                const errors = cur.errors + 1
                commitRemote({ ...cur, errors })
                if (errors >= SPEAKER_ERROR_LIMIT) {
                    setSpeakerError(speakerErrorMessage(err))
                    leaveRemoteRef.current({ resume: false, stopSpeaker: false })
                }
            }
        }
        const start = () => { if (!timer) timer = setInterval(poll, SPEAKER_POLL_MS) }
        const halt = () => { if (timer) clearInterval(timer); timer = null }
        const onVisibility = () => {
            if (document.visibilityState === 'hidden') { halt(); return }
            poll()
            start()
        }
        if (document.visibilityState !== 'hidden') start()
        document.addEventListener('visibilitychange', onVisibility)
        return () => {
            cancelled = true
            halt()
            document.removeEventListener('visibilitychange', onVisibility)
        }
    }, [remotePlayerId, applySpeakerState, commitRemote])

    // Move the shown position along between polls.
    const remotePlaying = remote?.state === 'playing' && !remote?.connecting
    useEffect(() => {
        if (!remotePlaying) return
        const t = setInterval(() => setRemoteTick((n) => n + 1), 1000)
        return () => clearInterval(t)
    }, [remotePlaying])

    // Lock screen / notification follow the speaker while it has the book.
    useEffect(() => {
        if (!remote) return
        setPlaybackState(remote.state === 'playing' ? 'playing' : 'paused')
        applyPositionState({
            duration: remote.durationS, position: remotePositionOf(remote), playbackRate: 1,
        })
    }, [remote])

    const play = useCallback(async (audiobookId, audiobook, positionMs = 0, pairedEbookIdArg = null) => {
        // A speaker has the book: "play" the same book means resume it there;
        // another book comes back here first.
        if (remoteRef.current) {
            if (remoteRef.current.audiobookId === audiobookId) {
                if (remoteRef.current.state !== 'playing') sendRemote('resume', {}, { state: 'playing' })
                return
            }
            await leaveRemoteRef.current({ resume: false, stopSpeaker: true })
        }
        setPairedEbookId(pairedEbookIdArg)
        const audio = audioRef.current
        if (!audio) return

        // If same audiobook, seek to requested position (if any) then resume
        if (currentAudiobook?.id === audiobookId && audio.src) {
            if (pendingStartRef.current !== null) {
                // Still loading (issue #697): the start listener will seek and
                // play; only the target can change.
                if (positionMs > 0) {
                    pendingStartRef.current = positionMs / 1000
                    setCurrentTime(positionMs / 1000)
                }
                return
            }
            if (positionMs > 0) {
                audio.currentTime = positionMs / 1000
            }
            audio.play()
            return
        }

        // Leaving one book for another is a session boundary for the book
        // being left: flush it before the src swap moves the clock.
        if (currentAudiobookRef.current && currentAudiobookRef.current.id !== audiobookId) {
            flushPosition({
                appendToLog: true, claimFormat: playingRef.current,
                target: currentAudiobookRef.current,
            })
        }

        // Until the start seek lands, show and save the requested position, not
        // the empty element's 0:00 (issue #697). Set after the flush above,
        // which still describes the book being left.
        pendingStartRef.current = positionMs / 1000
        setLoading(true)
        setCurrentTime(positionMs / 1000)
        setDuration(audiobook?.duration_seconds || audiobook?.durationSeconds || 0)
        if (startCanPlayRef.current) {
            audio.removeEventListener('canplay', startCanPlayRef.current)
            startCanPlayRef.current = null
        }

        // Load new audiobook. A failed mint must not leave the transport
        // disabled behind a load that will never finish.
        let url
        try {
            url = await getAudiobookStreamUrl(audiobookId)
        } catch (err) {
            pendingStartRef.current = null
            setLoading(false)
            throw err
        }
        audio.src = url
        audio.playbackRate = speed

        const info = {
            id: audiobookId,
            title: audiobook?.title || 'Audiobook',
            author: audiobook?.author || '',
            coverPath: audiobook?.cover_path || audiobook?.coverPath || null,
            durationSeconds: audiobook?.duration_seconds || audiobook?.durationSeconds || 0,
            pairId: audiobook?.pair_id || audiobook?.pairId || null,
        }
        setCurrentAudiobook(info)

        const onCanPlay = () => {
            audio.removeEventListener('canplay', onCanPlay)
            startCanPlayRef.current = null
            // A stream recovery may have applied the start already.
            if (pendingStartRef.current === null) return
            if (pendingStartRef.current > 0) {
                audio.currentTime = pendingStartRef.current
            }
            setCurrentTime(pendingStartRef.current)
            pendingStartRef.current = null
            setLoading(false)
            audio.play()
        }
        startCanPlayRef.current = onCanPlay
        audio.addEventListener('canplay', onCanPlay)
        audio.load()
    }, [currentAudiobook, speed, flushPosition, sendRemote])

    const pause = useCallback(() => {
        if (remoteRef.current) {
            sendRemote('pause', {}, { state: 'paused' })
            return
        }
        // Nothing is playing yet and the saved position is already on the
        // server; a write here could only restate it (issue #697).
        if (pendingStartRef.current !== null) return
        audioRef.current?.pause()
        // Save position immediately on pause. Pause is a session boundary —
        // log a history entry and reset the 30-min continuous-playback timer.
        // An explicit user command, so it claims the format.
        flushPosition({ appendToLog: true, claimFormat: true })
    }, [flushPosition, sendRemote])

    // For the sleep timer, whose callback outlives any one render.
    const pauseRef = useRef(pause)
    useEffect(() => { pauseRef.current = pause }, [pause])

    // The one resume path in this app -- the audio element is a bare `new
    // Audio()` with no controls, and the Media Session `play` action (lock
    // screen, headset, media keys) is routed here too, so nothing can start
    // playback behind our back. Resuming rewinds RESUME_REWIND_SECONDS so you
    // don't restart mid-word (issue #42).
    //
    // Deliberately NOT applied at the other two play() sites: `play()` below
    // carries an explicit position from Home/Continue, and the stream-error
    // recovery restores the exact position it was interrupted at.
    const togglePlayPause = useCallback(() => {
        // Loading (issue #697): play starts by itself at the saved position
        // once the audio is ready; a press now would rewind from the empty
        // element's 0 and start at the top of the file.
        if (pendingStartRef.current !== null) return
        if (remoteRef.current) {
            // No resume rewind on a speaker: MA resumes where it paused.
            if (remoteRef.current.state === 'playing') pause()
            else sendRemote('resume', {}, { state: 'playing' })
            return
        }
        if (playing) {
            pause()
            return
        }
        const audio = audioRef.current
        if (!audio) return
        audio.currentTime = Math.max(audio.currentTime - RESUME_REWIND_SECONDS, 0)
        audio.play()
    }, [playing, pause, sendRemote])

    // Seeks and skips are boundaries too — the position jumped, so the
    // server copy should follow promptly rather than in up to 30s — but a
    // slider scrub is many seeks, hence the debounce.
    // A jump or a speed change should reach the OS scrubber at once, not on
    // the next throttled timeupdate.
    const pushPositionState = useCallback(() => {
        const audio = audioRef.current
        if (!audio) return
        lastPositionStateRef.current = Date.now()
        applyPositionState({ duration: audio.duration, position: audio.currentTime, playbackRate: audio.playbackRate })
    }, [])

    // On a speaker, seeks and skips become one `seek` command each, from the
    // interpolated position.
    const remoteSeek = useCallback((toSeconds) => {
        const r = remoteRef.current
        const max = r?.durationS > 0 ? r.durationS : Infinity
        // Whole seconds: that is what Music Assistant seeks by.
        const s = Math.round(Math.max(0, Math.min(toSeconds, max)))
        sendRemote('seek', { position_s: s }, { positionS: s })
    }, [sendRemote])

    const seekTo = useCallback((seconds) => {
        if (remoteRef.current) { remoteSeek(seconds); return }
        if (audioRef.current && pendingStartRef.current === null) {
            audioRef.current.currentTime = seconds
            pushPositionState()
            scheduleFlush()
        }
    }, [scheduleFlush, pushPositionState, remoteSeek])

    const skipForward = useCallback((seconds = SKIP_SECONDS) => {
        if (remoteRef.current) { remoteSeek(remotePositionOf(remoteRef.current) + seconds); return }
        if (audioRef.current && pendingStartRef.current === null) {
            audioRef.current.currentTime = Math.min(
                audioRef.current.currentTime + seconds,
                audioRef.current.duration || Infinity
            )
            pushPositionState()
            scheduleFlush()
        }
    }, [scheduleFlush, pushPositionState, remoteSeek])

    const skipBackward = useCallback((seconds = SKIP_SECONDS) => {
        if (remoteRef.current) { remoteSeek(remotePositionOf(remoteRef.current) - seconds); return }
        if (audioRef.current && pendingStartRef.current === null) {
            audioRef.current.currentTime = Math.max(audioRef.current.currentTime - seconds, 0)
            pushPositionState()
            scheduleFlush()
        }
    }, [scheduleFlush, pushPositionState, remoteSeek])

    const setSpeed = useCallback((rate) => {
        setSpeedState(rate)
        localStorage.setItem(SPEED_STORAGE_KEY, String(rate))
        if (audioRef.current) {
            audioRef.current.playbackRate = rate
            pushPositionState()
            scheduleFlush()
        }
    }, [scheduleFlush, pushPositionState])

    const setSleepTimer = useCallback((minutes) => {
        if (sleepTimerRef.current) clearTimeout(sleepTimerRef.current)
        if (!minutes) {
            setSleepMinutes(null)
            return
        }
        setSleepMinutes(minutes)
        sleepTimerRef.current = setTimeout(() => {
            // A sleep-timer stop is a session boundary like a pause: flush now
            // rather than leaving the last position to the unload keepalive.
            // The player was playing until this instant, so it claims the format.
            // On a speaker, the speaker is what goes to sleep.
            if (remoteRef.current) {
                pauseRef.current()
                setSleepMinutes(null)
                return
            }
            audioRef.current?.pause()
            flushRef.current({ appendToLog: true, claimFormat: true })
            setSleepMinutes(null)
        }, minutes * 60 * 1000)
    }, [])

    const stop = useCallback(() => {
        // On a speaker: stop it (the provider writes the final position) and
        // tear down here without a write of our own.
        const r = remoteRef.current
        if (r) {
            speakerCommand(r.playerId, 'stop', {}).catch(() => {})
            commitRemote(null)
        }
        if (audioRef.current) {
            // Flush before the src swap resets the clock — unless the book
            // never finished loading: nothing played, so there is no session
            // to log and no position beyond the saved one (issue #697).
            if (pendingStartRef.current === null && !r) {
                flushPosition({ appendToLog: true, claimFormat: playingRef.current })
            }
            audioRef.current.pause()
            audioRef.current.src = ''
        }
        if (audioRef.current && startCanPlayRef.current) {
            audioRef.current.removeEventListener('canplay', startCanPlayRef.current)
        }
        startCanPlayRef.current = null
        pendingStartRef.current = null
        setLoading(false)
        setCurrentAudiobook(null)
        setPlaying(false)
        setCurrentTime(0)
        setDuration(0)
    }, [flushPosition, commitRemote])

    // Media Session actions (issue #62): the OS controls call the *same*
    // functions as the on-screen transport, so a lock-screen resume gets the
    // 5 s rewind, a lock-screen skip is the contract's 30 s, and every one of
    // them is an explicit user command that claims `source` the way the
    // buttons do. With no book loaded the session is cleared so the OS drops
    // the controls (and metadata) rather than showing a dead player.
    useEffect(() => {
        if (!currentAudiobook) {
            clearMediaSession()
            return
        }
        bindActionHandlers({
            play: () => { if (!playingRef.current) togglePlayPause() },
            pause: () => { if (playingRef.current) pause() },
            stop: () => stop(),
            seekbackward: () => skipBackward(SKIP_SECONDS),
            seekforward: () => skipForward(SKIP_SECONDS),
            seekto: (details) => {
                if (details && Number.isFinite(details.seekTime)) seekTo(details.seekTime)
            },
        })
    }, [currentAudiobook, togglePlayPause, pause, stop, seekTo, skipForward, skipBackward])

    // A speaker's clock replaces the element's in everything shown.
    const value = {
        currentAudiobook,
        pairedEbookId,
        playing: remote ? remote.state === 'playing' : playing,
        currentTime: remote ? remotePositionOf(remote) : currentTime,
        duration: remote?.durationS > 0 ? remote.durationS : duration,
        remote: remote ? {
            playerId: remote.playerId, name: remote.name, state: remote.state,
            volume: remote.volume, connecting: remote.connecting,
        } : null,
        speakerError,
        clearSpeakerError,
        castToSpeaker,
        returnToDevice,
        setSpeakerVolume,
        speed,
        sleepMinutes,
        staleConflict,
        clearStaleConflict,
        playbackError,
        clearPlaybackError,
        loading: loading || !!remote?.connecting,
        retryPlayback,
        play,
        pause,
        togglePlayPause,
        seekTo,
        skipForward,
        skipBackward,
        setSpeed,
        setSleepTimer,
        stop,
    }

    return (
        <AudioPlayerContext.Provider value={value}>
            {children}
        </AudioPlayerContext.Provider>
    )
}
