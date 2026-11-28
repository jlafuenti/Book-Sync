import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import SpeakerPicker from './SpeakerPicker'
import { AuthProvider } from '../contexts/AuthContext'

// "Play on speaker": the picker in the full player. Offered only when the
// server says Music Assistant is configured, never to the demo account.

const m = vi.hoisted(() => ({
    getSettings: vi.fn(),
    getSpeakers: vi.fn(),
    player: null,
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return { ...actual, getSettings: m.getSettings, getSpeakers: m.getSpeakers }
})

vi.mock('../contexts/AudioPlayerContext', () => ({
    useAudioPlayer: () => m.player,
}))

function basePlayer(over = {}) {
    return {
        currentAudiobook: { id: 7, title: 'A Book' },
        playing: true,
        loading: false,
        remote: null,
        castToSpeaker: vi.fn().mockResolvedValue(true),
        returnToDevice: vi.fn().mockResolvedValue(),
        ...over,
    }
}

const PLAYERS = [
    { id: 'kitchen', name: 'Kitchen', available: true, state: 'idle', volume: 30, kind: 'player' },
    { id: 'attic', name: 'Attic', available: false, state: 'idle', volume: null, kind: 'player' },
    { id: 'down', name: 'Downstairs', available: true, state: 'playing', volume: null, kind: 'group' },
]

function renderAs(role = 'user') {
    return render(
        <AuthProvider user={{ id: 1, username: 'alice', role }}>
            <SpeakerPicker />
        </AuthProvider>,
    )
}

beforeEach(() => {
    m.getSettings.mockReset().mockResolvedValue({ music_assistant_configured: true })
    m.getSpeakers.mockReset().mockResolvedValue({ configured: true, players: PLAYERS })
    m.player = basePlayer()
})

const button = () => screen.findByRole('button', { name: 'Play on speaker' })

describe('SpeakerPicker gating', () => {
    it('shows the button when speakers are configured', async () => {
        renderAs()
        expect(await button()).toBeInTheDocument()
    })

    it('hides it when the server has no Music Assistant', async () => {
        m.getSettings.mockResolvedValue({ music_assistant_configured: false })
        renderAs()
        await waitFor(() => expect(m.getSettings).toHaveBeenCalled())
        expect(screen.queryByRole('button', { name: 'Play on speaker' })).toBeNull()
    })

    it('hides it when settings cannot be read', async () => {
        m.getSettings.mockRejectedValue(new Error('nope'))
        renderAs()
        await waitFor(() => expect(m.getSettings).toHaveBeenCalled())
        expect(screen.queryByRole('button', { name: 'Play on speaker' })).toBeNull()
    })

    it('never shows it to the demo account, and does not even ask', async () => {
        renderAs('demo')
        await new Promise((r) => setTimeout(r, 0))
        expect(screen.queryByRole('button', { name: 'Play on speaker' })).toBeNull()
        expect(m.getSettings).not.toHaveBeenCalled()
    })
})

describe('SpeakerPicker list', () => {
    it('lists this device and the speakers, with unavailable ones disabled', async () => {
        renderAs()
        fireEvent.click(await button())
        expect(await screen.findByRole('button', { name: /Kitchen/ })).toBeEnabled()
        expect(screen.getByRole('button', { name: /This device/ })).toBeInTheDocument()
        expect(screen.getByRole('button', { name: /Attic/ })).toBeDisabled()
        expect(screen.getByRole('button', { name: /Downstairs/ })).toHaveTextContent(/Playing/)
    })

    it('hands the book to the chosen speaker and closes', async () => {
        renderAs()
        fireEvent.click(await button())
        fireEvent.click(await screen.findByRole('button', { name: /Kitchen/ }))
        expect(m.player.castToSpeaker).toHaveBeenCalledWith(PLAYERS[0])
        await waitFor(() => expect(screen.queryByRole('button', { name: /Kitchen/ })).toBeNull())
    })

    it('says why when the list cannot be loaded', async () => {
        m.getSpeakers.mockRejectedValue(new Error('speaker_unreachable'))
        renderAs()
        fireEvent.click(await button())
        expect(await screen.findByText(/Could not reach Music Assistant/)).toBeInTheDocument()
        // This device stays offered, so the listener is never stuck.
        expect(screen.getByRole('button', { name: /This device/ })).toBeInTheDocument()
    })

    it('says so when there are no speakers', async () => {
        m.getSpeakers.mockResolvedValue({ configured: true, players: [] })
        renderAs()
        fireEvent.click(await button())
        expect(await screen.findByText(/No speakers/)).toBeInTheDocument()
    })

    it('says so when the server has turned speakers off since', async () => {
        m.getSpeakers.mockResolvedValue({ configured: false, players: [] })
        renderAs()
        fireEvent.click(await button())
        expect(await screen.findByText(/not set up/)).toBeInTheDocument()
    })

    it('"This device" brings a playing book back and keeps it playing', async () => {
        m.player = basePlayer({ remote: { playerId: 'kitchen', name: 'Kitchen', state: 'playing' }, playing: true })
        renderAs()
        fireEvent.click(await button())
        expect(await screen.findByRole('button', { name: /Kitchen/ })).toHaveAttribute('aria-pressed', 'true')
        fireEvent.click(screen.getByRole('button', { name: /This device/ }))
        expect(m.player.returnToDevice).toHaveBeenCalledWith({ resume: true })
    })

    it('"This device" from a paused speaker comes back paused', async () => {
        m.player = basePlayer({ remote: { playerId: 'kitchen', name: 'Kitchen', state: 'paused' }, playing: false })
        renderAs()
        fireEvent.click(await button())
        fireEvent.click(await screen.findByRole('button', { name: /This device/ }))
        expect(m.player.returnToDevice).toHaveBeenCalledWith({ resume: false })
    })

    it('"This device" while already here just closes', async () => {
        renderAs()
        fireEvent.click(await button())
        const here = await screen.findByRole('button', { name: /This device/ })
        expect(here).toHaveAttribute('aria-pressed', 'true')
        fireEvent.click(here)
        expect(m.player.returnToDevice).not.toHaveBeenCalled()
    })

    it('is disabled while the player is loading', async () => {
        m.player = basePlayer({ loading: true })
        renderAs()
        expect(await button()).toBeDisabled()
    })

    it('toggles closed on a second press', async () => {
        renderAs()
        fireEvent.click(await button())
        await screen.findByRole('button', { name: /Kitchen/ })
        fireEvent.click(await button())
        expect(screen.queryByRole('button', { name: /Kitchen/ })).toBeNull()
    })
})
