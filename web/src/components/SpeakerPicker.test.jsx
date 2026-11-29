import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import SpeakerPicker from './SpeakerPicker'
import { AuthProvider } from '../contexts/AuthContext'

// "Play on speaker": the picker in the full player. Offered only when the
// admin made it available AND this person switched it on AND connected their
// own Music Assistant token; never to the demo account.

const m = vi.hoisted(() => ({
    getSpeakerConnection: vi.fn(),
    getSpeakers: vi.fn(),
    player: null,
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return {
        ...actual, getSpeakers: m.getSpeakers,
        getSpeakerConnection: m.getSpeakerConnection,
    }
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
    m.getSpeakerConnection.mockReset().mockResolvedValue({ available: true, enabled: true, connected: true })
    m.getSpeakers.mockReset().mockResolvedValue({ configured: true, players: PLAYERS })
    m.player = basePlayer()
})

const button = () => screen.findByRole('button', { name: 'Play on Music Assistant speakers' })

describe('SpeakerPicker — naming', () => {
    it('says Music Assistant on the button tooltip and while looking', async () => {
        m.getSpeakers.mockReturnValue(new Promise(() => {}))
        renderAs()
        const b = await button()
        expect(b).toHaveAttribute('title', 'Play on Music Assistant speakers')
        fireEvent.click(b)
        expect(await screen.findByText('Looking for Music Assistant speakers…')).toBeInTheDocument()
    })
})

describe('SpeakerPicker gating', () => {
    it('shows the button when available, switched on and connected', async () => {
        renderAs()
        expect(await button()).toBeInTheDocument()
        expect(m.getSpeakers).not.toHaveBeenCalled() // nothing contacts Music Assistant until it opens
    })

    it.each([
        ['the server has no Music Assistant', { available: false, enabled: true, connected: true }],
        ['the person has it switched off', { available: true, enabled: false, connected: true }],
        ['the person has not connected a token', { available: true, enabled: true, connected: false }],
    ])('hides it when %s', async (_why, status) => {
        m.getSpeakerConnection.mockResolvedValue(status)
        renderAs()
        await waitFor(() => expect(m.getSpeakerConnection).toHaveBeenCalled())
        await new Promise((r) => setTimeout(r, 0))
        expect(screen.queryByRole('button', { name: 'Play on Music Assistant speakers' })).toBeNull()
        expect(m.getSpeakers).not.toHaveBeenCalled()
    })

    it('hides it when the connection cannot be read', async () => {
        m.getSpeakerConnection.mockRejectedValue(new Error('nope'))
        renderAs()
        await waitFor(() => expect(m.getSpeakerConnection).toHaveBeenCalled())
        expect(screen.queryByRole('button', { name: 'Play on Music Assistant speakers' })).toBeNull()
    })

    it('never shows it to the demo account, and does not even ask', async () => {
        renderAs('demo')
        await new Promise((r) => setTimeout(r, 0))
        expect(screen.queryByRole('button', { name: 'Play on Music Assistant speakers' })).toBeNull()
        expect(m.getSpeakerConnection).not.toHaveBeenCalled()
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
        expect(await screen.findByText('Music Assistant speakers are not set up on this server.')).toBeInTheDocument()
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
