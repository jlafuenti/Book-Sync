import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import {
    AudioPlayerProvider, useAudioPlayer, SPEAKER_POLL_MS, SPEAKER_STOP_GRACE_MS,
} from './AudioPlayerContext'

/**
 * "Play on speaker" (Music Assistant): the player's remote mode.
 *
 * The rules under test, from docs/position-sync-contract.md ("Playing on a
 * speaker"):
 *  - hand-off is pause -> flush the position and wait for it -> ask the server to play;
 *  - while a speaker plays, this tab writes no position at all (the MA provider is the writer);
 *  - transport goes to the speaker; the shown position comes from polling, interpolated;
 *  - coming back re-reads the server's position; a failed hand-off restores local playback.
 */

const m = vi.hoisted(() => ({
    getAudiobookStreamUrl: vi.fn(),
    updatePosition: vi.fn(),
    sendPositionKeepalive: vi.fn(),
    getPosition: vi.fn(),
    playOnSpeaker: vi.fn(),
    getSpeakerState: vi.fn(),
    speakerCommand: vi.fn(),
    coverSrc: vi.fn(async () => null),
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return {
        ...actual,
        getAudiobookStreamUrl: m.getAudiobookStreamUrl,
        updatePosition: m.updatePosition,
        sendPositionKeepalive: m.sendPositionKeepalive,
        getPosition: m.getPosition,
        playOnSpeaker: m.playOnSpeaker,
        getSpeakerState: m.getSpeakerState,
        speakerCommand: m.speakerCommand,
        coverSrc: m.coverSrc,
        getDeviceId: () => 'device-123',
        getDeviceName: () => 'Web · Chrome',
    }
})

class MockAudio extends EventTarget {
    constructor() {
        super()
        this.currentTime = 0
        this.duration = 0
        this.paused = true
        this.src = ''
        this.playbackRate = 1
    }
    play() {
        this.paused = false
        this.dispatchEvent(new Event('play'))
        return Promise.resolve()
    }
    pause() {
        this.paused = true
        this.dispatchEvent(new Event('pause'))
    }
    load() {}
}

let audio
let calls

const KITCHEN = { id: 'kitchen', name: 'Kitchen', available: true, state: 'idle', volume: 30 }

function ours(over = {}) {
    return {
        state: 'playing', position_s: 100, position_updated_at: null, duration_s: 3600,
        audiobook_id: 7, title: 'A Book', volume: 30, ...over,
    }
}

function Harness() {
    const p = useAudioPlayer()
    return (
        <>
            <button onClick={() => p.play(7, { title: 'A Book', pair_id: 99, duration_seconds: 3600 })}>play</button>
            <button onClick={() => p.castToSpeaker(KITCHEN)}>cast</button>
            <button onClick={() => p.returnToDevice({ resume: true })}>come-back</button>
            <button onClick={() => p.togglePlayPause()}>toggle</button>
            <button onClick={() => p.pause()}>pause</button>
            <button onClick={() => p.seekTo(500)}>seek-500</button>
            <button onClick={() => p.skipForward()}>skip-fwd</button>
            <button onClick={() => p.skipBackward()}>skip-back</button>
            <button onClick={() => p.setSpeakerVolume(55)}>vol-55</button>
            <button onClick={() => p.stop()}>stop</button>
            <button onClick={() => p.setSleepTimer(1)}>sleep-1</button>
            <div data-testid="remote">{p.remote ? `${p.remote.name}|${p.remote.state}` : 'local'}</div>
            <div data-testid="playing">{String(p.playing)}</div>
            <div data-testid="time">{Math.round(p.currentTime)}</div>
            <div data-testid="loading">{String(p.loading)}</div>
            <div data-testid="speaker-error">{p.speakerError || ''}</div>
            <div data-testid="volume">{p.remote?.volume ?? ''}</div>
        </>
    )
}

beforeEach(() => {
    localStorage.clear()
    calls = []
    vi.stubGlobal('Audio', vi.fn(function () {
        audio = new MockAudio()
        const realPause = audio.pause.bind(audio)
        audio.pause = () => { calls.push('pause'); realPause() }
        return audio
    }))
    m.getAudiobookStreamUrl.mockReset().mockResolvedValue('/api/files/audiobook/7?token=t')
    m.updatePosition.mockReset().mockImplementation(async () => { calls.push('flush'); return {} })
    m.sendPositionKeepalive.mockReset()
    m.getPosition.mockReset().mockResolvedValue({ audio_position_ms: 100_000, device_id: 'device-123' })
    m.playOnSpeaker.mockReset().mockImplementation(async () => { calls.push('play'); return ours() })
    m.getSpeakerState.mockReset().mockResolvedValue(ours())
    m.speakerCommand.mockReset().mockResolvedValue(ours())
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
})

afterEach(() => {
    vi.useRealTimers()
})

function setVisibility(state) {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    document.dispatchEvent(new Event('visibilitychange'))
}

async function playingLocally(at = 100) {
    render(<AudioPlayerProvider><Harness /></AudioPlayerProvider>)
    fireEvent.click(screen.getByText('play'))
    await waitFor(() => expect(audio?.src).toBe('/api/files/audiobook/7?token=t'))
    act(() => audio.dispatchEvent(new Event('canplay')))
    audio.currentTime = at
    expect(audio.paused).toBe(false)
}

function fakeClock() {
    vi.useFakeTimers({
        toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'Date'],
        shouldClearNativeTimers: true,
    })
}

// Start local playback under real timers (the src swap resolves through
// promises waitFor polls on), then hand off. With `fake`, the clock is faked
// *before* the hand-off, so the poller's interval is created on it.
async function onSpeaker({ fake = false } = {}) {
    await playingLocally()
    if (fake) fakeClock()
    fireEvent.click(screen.getByText('cast'))
    if (fake) {
        for (let i = 0; i < 5; i++) await act(async () => { await vi.advanceTimersByTimeAsync(0) })
        expect(screen.getByTestId('remote').textContent).toBe('Kitchen|playing')
    } else {
        await waitFor(() => expect(screen.getByTestId('remote').textContent).toBe('Kitchen|playing'))
    }
    calls.length = 0
    m.updatePosition.mockClear()
}

describe('hand-off to a speaker', () => {
    it('pauses, flushes the position and waits for it, then asks the server to play', async () => {
        await playingLocally(321)
        let releaseFlush
        m.updatePosition.mockImplementation(() => {
            calls.push('flush')
            return new Promise((resolve) => { releaseFlush = () => resolve({}) })
        })

        fireEvent.click(screen.getByText('cast'))
        await waitFor(() => expect(calls).toEqual(['pause', 'flush']))
        // Music Assistant resumes from the server's copy: no play until the flush lands.
        expect(m.playOnSpeaker).not.toHaveBeenCalled()
        expect(m.updatePosition).toHaveBeenCalledWith('pair', 99, expect.objectContaining({
            audio_position_ms: 321_000, append_to_log: true,
        }))

        await act(async () => { releaseFlush() })
        await waitFor(() => expect(calls).toEqual(['pause', 'flush', 'play']))
        expect(m.playOnSpeaker).toHaveBeenCalledWith('kitchen', 7)
        await waitFor(() => expect(screen.getByTestId('remote').textContent).toBe('Kitchen|playing'))
        expect(audio.paused).toBe(true)
        expect(screen.getByTestId('playing').textContent).toBe('true')
    })

    it('restores local playback and explains, when the server refuses', async () => {
        await playingLocally()
        m.playOnSpeaker.mockRejectedValue(new Error('speaker_account_not_linked'))

        fireEvent.click(screen.getByText('cast'))
        await waitFor(() => expect(screen.getByTestId('speaker-error').textContent).toMatch(/linked to your account/))
        expect(screen.getByTestId('remote').textContent).toBe('local')
        expect(audio.paused).toBe(false)
    })

    it('does not resume a player that was paused before a failed hand-off', async () => {
        await playingLocally()
        act(() => audio.pause())
        m.playOnSpeaker.mockRejectedValue(new Error('speaker_unreachable'))

        fireEvent.click(screen.getByText('cast'))
        await waitFor(() => expect(screen.getByTestId('speaker-error').textContent).toMatch(/reach Music Assistant/))
        expect(audio.paused).toBe(true)
    })
})

describe('while a speaker plays', () => {
    it('writes no position: no heartbeat, no pause write, no unload keepalive', async () => {
        await onSpeaker({ fake: true })
        await act(async () => { await vi.advanceTimersByTimeAsync(65_000) })
        fireEvent.click(screen.getByText('pause'))
        fireEvent.click(screen.getByText('seek-500'))
        await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
        act(() => { window.dispatchEvent(new Event('pagehide')) })
        expect(m.updatePosition).not.toHaveBeenCalled()
        expect(m.sendPositionKeepalive).not.toHaveBeenCalled()
    })

    it('routes the transport to the speaker', async () => {
        await onSpeaker()
        fireEvent.click(screen.getByText('toggle'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'pause', {})
        expect(screen.getByTestId('playing').textContent).toBe('false')

        fireEvent.click(screen.getByText('toggle'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'resume', {})

        fireEvent.click(screen.getByText('seek-500'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'seek', { position_s: 500 })
        expect(screen.getByTestId('time').textContent).toBe('500')

        fireEvent.click(screen.getByText('skip-fwd'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'seek', { position_s: 530 })
        fireEvent.click(screen.getByText('skip-back'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'seek', { position_s: 500 })

        fireEvent.click(screen.getByText('vol-55'))
        expect(m.speakerCommand).toHaveBeenLastCalledWith('kitchen', 'volume', { volume: 55 })
        expect(screen.getByTestId('volume').textContent).toBe('55')
        expect(audio.paused).toBe(true)
    })

    it('shows a command failure without leaving remote mode', async () => {
        await onSpeaker()
        m.speakerCommand.mockRejectedValue(new Error('speaker_unreachable'))
        fireEvent.click(screen.getByText('pause'))
        await waitFor(() => expect(screen.getByTestId('speaker-error').textContent).toMatch(/reach/))
        expect(screen.getByTestId('remote').textContent).toBe('Kitchen|paused')
    })

    it('polls every few seconds and interpolates between polls', async () => {
        await onSpeaker({ fake: true })
        m.getSpeakerState.mockClear()

        await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
        // 100 s at the play response, three seconds of playing since.
        expect(screen.getByTestId('time').textContent).toBe('103')
        expect(m.getSpeakerState).not.toHaveBeenCalled()

        m.getSpeakerState.mockResolvedValue(ours({ position_s: 200 }))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS - 3_000) })
        expect(m.getSpeakerState).toHaveBeenCalledTimes(1)
        expect(screen.getByTestId('time').textContent).toBe('200')

        m.getSpeakerState.mockResolvedValue(ours({ position_s: 200, state: 'paused' }))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS) })
        await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
        expect(screen.getByTestId('time').textContent).toBe('200')  // paused: no drift
        expect(screen.getByTestId('playing').textContent).toBe('false')
    })

    it('stops polling while the tab is hidden and catches up when it is visible', async () => {
        await onSpeaker({ fake: true })
        m.getSpeakerState.mockClear()

        act(() => setVisibility('hidden'))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS * 4) })
        expect(m.getSpeakerState).not.toHaveBeenCalled()

        await act(async () => { setVisibility('visible') })
        expect(m.getSpeakerState).toHaveBeenCalledTimes(1)
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS) })
        expect(m.getSpeakerState).toHaveBeenCalledTimes(2)
    })

    it('leaves remote mode without stopping the speaker once it plays something else', async () => {
        await onSpeaker({ fake: true })
        m.getPosition.mockResolvedValue({ audio_position_ms: 777_000, device_id: 'music-assistant:t1' })
        m.getSpeakerState.mockResolvedValue(ours({ audiobook_id: null, title: null, position_s: null }))

        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS) })
        // One miss is not enough: MA may still be switching items.
        expect(screen.getByTestId('remote').textContent).toBe('Kitchen|playing')
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS) })
        await act(async () => { await vi.advanceTimersByTimeAsync(0) })

        expect(screen.getByTestId('remote').textContent).toBe('local')
        expect(m.speakerCommand).not.toHaveBeenCalledWith('kitchen', 'stop', expect.anything())
        expect(audio.currentTime).toBe(777)
        expect(audio.paused).toBe(true)
    })

    it('leaves remote mode when the speaker stops on its own', async () => {
        await onSpeaker({ fake: true })
        m.getSpeakerState.mockResolvedValue(ours({ state: 'idle' }))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS * 2) })
        await act(async () => { await vi.advanceTimersByTimeAsync(0) })
        expect(screen.getByTestId('remote').textContent).toBe('local')
    })

    it('gives up after repeated poll failures and says why', async () => {
        await onSpeaker({ fake: true })
        m.getSpeakerState.mockRejectedValue(new Error('speaker_unreachable'))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS * 3) })
        await act(async () => { await vi.advanceTimersByTimeAsync(0) })
        expect(screen.getByTestId('remote').textContent).toBe('local')
        expect(screen.getByTestId('speaker-error').textContent).toMatch(/reach/)
    })

    it('a sleep timer pauses the speaker', async () => {
        await onSpeaker({ fake: true })
        fireEvent.click(screen.getByText('sleep-1'))
        await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
        expect(m.speakerCommand).toHaveBeenCalledWith('kitchen', 'pause', {})
        expect(m.updatePosition).not.toHaveBeenCalled()
    })
})

describe('coming back to this device', () => {
    it('stops the speaker, waits for its write, re-reads the server and resumes here', async () => {
        await onSpeaker({ fake: true })
        // The provider's stop-write has landed: the record names the speaker.
        m.getPosition.mockResolvedValue({ audio_position_ms: 640_000, device_id: 'music-assistant:t1' })

        fireEvent.click(screen.getByText('come-back'))
        await act(async () => { await vi.advanceTimersByTimeAsync(0) })
        expect(m.speakerCommand).toHaveBeenCalledWith('kitchen', 'stop', {})
        expect(m.getPosition).not.toHaveBeenCalled()  // still giving the provider its moment

        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_STOP_GRACE_MS) })
        expect(m.getPosition).toHaveBeenCalledWith('pair', 99)
        expect(screen.getByTestId('remote').textContent).toBe('local')
        expect(audio.currentTime).toBe(640)
        expect(audio.paused).toBe(false)
        // Local writes are back on: the next pause saves.
        fireEvent.click(screen.getByText('pause'))
        await act(async () => { await vi.advanceTimersByTimeAsync(0) })
        expect(m.updatePosition).toHaveBeenCalledTimes(1)
    })

    it('uses the last speaker position when the server still holds only our own hand-off write', async () => {
        await onSpeaker({ fake: true })
        m.getSpeakerState.mockResolvedValue(ours({ position_s: 900 }))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_POLL_MS) })
        m.getPosition.mockResolvedValue({ audio_position_ms: 100_000, device_id: 'device-123' })

        fireEvent.click(screen.getByText('come-back'))
        await act(async () => { await vi.advanceTimersByTimeAsync(SPEAKER_STOP_GRACE_MS + 10) })
        // 900 s at the poll, plus the grace it spent playing before the stop.
        expect(audio.currentTime).toBeGreaterThanOrEqual(900)
        expect(audio.currentTime).toBeLessThan(903)
    })

    it('stop on the mini player stops the speaker and writes nothing', async () => {
        await onSpeaker()
        fireEvent.click(screen.getByText('stop'))
        expect(m.speakerCommand).toHaveBeenCalledWith('kitchen', 'stop', {})
        expect(screen.getByTestId('remote').textContent).toBe('local')
        await act(async () => {})
        expect(m.updatePosition).not.toHaveBeenCalled()
    })
})
