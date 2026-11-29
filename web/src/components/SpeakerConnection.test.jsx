import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import SpeakerConnection from './SpeakerConnection'

/**
 * "Play on speaker" on the Account page: each person's own switch (off by
 * default) and their own Music Assistant token.
 *
 * Pinned: the section exists only when the admin made the feature available
 * and never for the demo account; it leads with the switch, and the token
 * controls appear only once it is on; the token field never shows a stored
 * value (the server never sends one back); connecting does not switch the
 * feature on, and switching off keeps the token.
 */

const m = vi.hoisted(() => ({
    get: vi.fn(),
    connect: vi.fn(),
    setEnabled: vi.fn(),
    disconnect: vi.fn(),
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return {
        ...actual,
        getSpeakerConnection: m.get,
        connectSpeakers: m.connect,
        setSpeakersEnabled: m.setEnabled,
        disconnectSpeakers: m.disconnect,
    }
})

const user = { id: 1, username: 'alice', role: 'user' }
const OFF = { available: true, enabled: false, connected: false }

beforeEach(() => {
    m.get.mockReset().mockResolvedValue(OFF)
    m.connect.mockReset()
    m.setEnabled.mockReset().mockImplementation(async (enabled) => ({ ...OFF, enabled }))
    m.disconnect.mockReset().mockResolvedValue({ available: true, enabled: true, connected: false })
})

const toggle = () => screen.findByLabelText('Play on speaker')

describe('SpeakerConnection — when it shows', () => {
    it('is hidden when the admin has not made it available', async () => {
        m.get.mockResolvedValue({ available: false, enabled: false, connected: false })
        const { container } = render(<SpeakerConnection user={user} />)
        await waitFor(() => expect(m.get).toHaveBeenCalled())
        await new Promise((r) => setTimeout(r, 0))
        expect(container).toBeEmptyDOMElement()
    })

    it('is hidden when the status cannot be read', async () => {
        m.get.mockRejectedValue(new Error('nope'))
        const { container } = render(<SpeakerConnection user={user} />)
        await waitFor(() => expect(m.get).toHaveBeenCalled())
        await new Promise((r) => setTimeout(r, 0))
        expect(container).toBeEmptyDOMElement()
    })

    it('is never shown to the demo account, which is not even asked', async () => {
        const { container } = render(<SpeakerConnection user={{ ...user, role: 'demo' }} />)
        await new Promise((r) => setTimeout(r, 0))
        expect(container).toBeEmptyDOMElement()
        expect(m.get).not.toHaveBeenCalled()
    })
})

describe('SpeakerConnection — the switch', () => {
    it('leads with the switch, off by default, and hides the token controls', async () => {
        render(<SpeakerConnection user={user} />)
        expect(await toggle()).not.toBeChecked()
        expect(screen.queryByLabelText('Music Assistant token')).toBeNull()
        expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull()
    })

    it('turning it on reveals the token field and the how-to', async () => {
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await toggle())
        await waitFor(() => expect(m.setEnabled).toHaveBeenCalledWith(true))
        const field = await screen.findByLabelText('Music Assistant token')
        expect(field).toHaveAttribute('type', 'password')
        expect(field).toHaveValue('')
        expect(screen.getByText(/open your profile and create a long-lived token/)).toBeInTheDocument()
        expect(screen.getByText('Not connected')).toBeInTheDocument()
    })

    it('turning it off keeps the token: no disconnect is sent', async () => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: true })
        m.setEnabled.mockResolvedValue({ available: true, enabled: false, connected: true })
        render(<SpeakerConnection user={user} />)
        const t = await toggle()
        await waitFor(() => expect(t).toBeChecked())
        fireEvent.click(t)
        await waitFor(() => expect(m.setEnabled).toHaveBeenCalledWith(false))
        await waitFor(() => expect(t).not.toBeChecked())
        expect(m.disconnect).not.toHaveBeenCalled()
        expect(screen.queryByLabelText('Music Assistant token')).toBeNull()
    })

    it('says so when the switch cannot be saved', async () => {
        m.setEnabled.mockRejectedValue(new Error('HTTP 500'))
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await toggle())
        expect(await screen.findByText('HTTP 500')).toBeInTheDocument()
        expect(await toggle()).not.toBeChecked()
    })
})

describe('SpeakerConnection — the token', () => {
    beforeEach(() => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: false })
    })

    it('connects, clears the field and shows what the check found', async () => {
        m.connect.mockResolvedValue({
            available: true, enabled: true, connected: true, server_version: '2.10.0',
            player_count: 3, tandem_provider_count: 1, linked: true, link_code: null,
        })
        render(<SpeakerConnection user={user} />)
        const field = await screen.findByLabelText('Music Assistant token')
        const connect = screen.getByRole('button', { name: 'Connect' })
        expect(connect).toBeDisabled()
        fireEvent.change(field, { target: { value: 'ma-example-token' } })
        fireEvent.click(connect)
        await waitFor(() => expect(m.connect).toHaveBeenCalledWith('ma-example-token'))
        expect(await screen.findByText(/Music Assistant 2\.10\.0/)).toBeInTheDocument()
        expect(screen.getByText(/3 players/)).toBeInTheDocument()
        expect(screen.getByText('Connected')).toBeInTheDocument()
        expect(screen.getByLabelText('Music Assistant token')).toHaveValue('')
        expect(screen.queryByText(/ma-example-token/)).toBeNull()
    })

    it('says when no Tandem provider can be linked yet', async () => {
        m.connect.mockResolvedValue({
            available: true, enabled: true, connected: true, server_version: '2.10.0',
            player_count: 1, tandem_provider_count: 1, linked: false, link_code: 'speaker_account_not_linked',
        })
        render(<SpeakerConnection user={user} />)
        fireEvent.change(await screen.findByLabelText('Music Assistant token'), { target: { value: 't' } })
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
        expect(await screen.findByText(/no Tandem provider linked to your account/)).toBeInTheDocument()
    })

    it('shows the server reason when the token is refused, and stays not connected', async () => {
        m.connect.mockRejectedValue(new Error('Music Assistant refused the token.'))
        render(<SpeakerConnection user={user} />)
        fireEvent.change(await screen.findByLabelText('Music Assistant token'), { target: { value: 'bad' } })
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
        expect(await screen.findByText('Music Assistant refused the token.')).toBeInTheDocument()
        expect(screen.getByText('Not connected')).toBeInTheDocument()
    })

    it('disconnects', async () => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: true })
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Disconnect' }))
        await waitFor(() => expect(m.disconnect).toHaveBeenCalled())
        expect(await screen.findByText('Not connected')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: 'Disconnect' })).toBeNull()
    })
})
