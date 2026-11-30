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
    check: vi.fn(),
    setEnabled: vi.fn(),
    disconnect: vi.fn(),
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return {
        ...actual,
        getSpeakerConnection: m.get,
        connectSpeakers: m.connect,
        checkSpeakerConnection: m.check,
        setSpeakersEnabled: m.setEnabled,
        disconnectSpeakers: m.disconnect,
    }
})

const user = { id: 1, username: 'alice', role: 'user' }
const OFF = { available: true, enabled: false, connected: false }

beforeEach(() => {
    m.get.mockReset().mockResolvedValue(OFF)
    m.connect.mockReset()
    m.check.mockReset()
    m.setEnabled.mockReset().mockImplementation(async (enabled) => ({ ...OFF, enabled }))
    m.disconnect.mockReset().mockResolvedValue({ available: true, enabled: true, connected: false })
})

const LINKED = {
    available: true, enabled: true, connected: true, server_version: '2.10.0',
    player_count: 3, tandem_provider_count: 1, linked: true, link_code: null,
}
const NOT_LINKED = {
    ...LINKED, player_count: 1, linked: false, link_code: 'speaker_account_not_linked',
}

const toggle = () => screen.findByLabelText('Play on Music Assistant speakers')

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
        expect(screen.getByText('Connected. A Music Assistant token is saved.')).toBeInTheDocument()
        // The field goes away with the token it held: nothing is left to read.
        expect(screen.queryByLabelText('Music Assistant token')).toBeNull()
        expect(screen.queryByText(/ma-example-token/)).toBeNull()
    })

    it('says plainly when the provider is linked', async () => {
        m.connect.mockResolvedValue(LINKED)
        render(<SpeakerConnection user={user} />)
        fireEvent.change(await screen.findByLabelText('Music Assistant token'), { target: { value: 't' } })
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
        const ok = await screen.findByTestId('speaker-connection-facts')
        expect(ok).toHaveClass('alert', 'alert-success')
        expect(ok).toHaveTextContent('Your Tandem provider is linked')
        expect(screen.queryByTestId('speaker-link-problem')).toBeNull()
    })

    it('a not-linked result is a warning beside the facts, not a success', async () => {
        m.connect.mockResolvedValue(NOT_LINKED)
        render(<SpeakerConnection user={user} />)
        fireEvent.change(await screen.findByLabelText('Music Assistant token'), { target: { value: 't' } })
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
        const facts = await screen.findByTestId('speaker-connection-facts')
        expect(facts).toHaveClass('alert-success')
        expect(facts).toHaveTextContent('Connected to Music Assistant 2.10.0: 1 player, 1 Tandem provider.')
        expect(facts).not.toHaveTextContent(/linked/i)
        const problem = screen.getByTestId('speaker-link-problem')
        expect(problem).toHaveClass('alert', 'alert-warning')
        expect(problem).not.toHaveClass('alert-success')
        expect(problem).toHaveTextContent(/No Tandem provider is linked to your account yet/)
        // Both fixes, with this person's own username, and where MA keeps the provider.
        expect(problem).toHaveTextContent(/play a Tandem book from Music Assistant for about a minute/i)
        expect(problem).toHaveTextContent('Tandem alice')
        expect(problem).toHaveTextContent(/Settings → Music sources/)
        expect(problem).toHaveTextContent(/not under Player providers/)
    })

    it('a missing provider is a warning too, with where to add it', async () => {
        m.connect.mockResolvedValue({ ...NOT_LINKED, tandem_provider_count: 0, link_code: 'speaker_provider_missing' })
        render(<SpeakerConnection user={user} />)
        fireEvent.change(await screen.findByLabelText('Music Assistant token'), { target: { value: 't' } })
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
        const problem = await screen.findByTestId('speaker-link-problem')
        expect(problem).toHaveClass('alert-warning')
        expect(problem).toHaveTextContent(/no Tandem provider installed/)
        expect(problem).toHaveTextContent(/Settings → Music sources/)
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

describe('SpeakerConnection — check connection', () => {
    it('is offered only once connected', async () => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: false })
        render(<SpeakerConnection user={user} />)
        await screen.findByLabelText('Music Assistant token')
        expect(screen.queryByRole('button', { name: 'Check connection' })).toBeNull()
    })

    it('checks the stored token without pasting it, and shows what it found', async () => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: true })
        m.check.mockResolvedValue(NOT_LINKED)
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Check connection' }))
        await waitFor(() => expect(m.check).toHaveBeenCalledTimes(1))
        expect(m.connect).not.toHaveBeenCalled()
        expect(await screen.findByTestId('speaker-connection-facts')).toHaveTextContent('1 player')
        expect(screen.getByTestId('speaker-link-problem')).toHaveClass('alert-warning')
    })

    it('shows the reason when the stored token no longer works', async () => {
        m.get.mockResolvedValue({ available: true, enabled: true, connected: true })
        m.check.mockRejectedValue(new Error('Music Assistant refused the token.'))
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Check connection' }))
        expect(await screen.findByText('Music Assistant refused the token.')).toBeInTheDocument()
        expect(screen.queryByTestId('speaker-connection-facts')).toBeNull()
        // Still connected: the check stores and removes nothing.
        expect(screen.getByText('Connected. A Music Assistant token is saved.')).toBeInTheDocument()
    })
})

describe('SpeakerConnection — a token already on file', () => {
    const CONNECTED = { available: true, enabled: true, connected: true }

    it('says a token is saved and asks for nothing', async () => {
        m.get.mockResolvedValue(CONNECTED)
        render(<SpeakerConnection user={user} />)
        expect(await screen.findByText('Connected. A Music Assistant token is saved.')).toBeInTheDocument()
        expect(screen.getByText(/You do not need to enter it again/)).toBeInTheDocument()
        expect(screen.queryByLabelText('Music Assistant token')).toBeNull()
        expect(screen.queryByLabelText('New Music Assistant token')).toBeNull()
        expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull()
        expect(screen.getByRole('button', { name: 'Check connection' })).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Replace token' })).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Disconnect' })).toBeInTheDocument()
    })

    it('Replace token opens an empty field, and Cancel closes it without sending', async () => {
        m.get.mockResolvedValue(CONNECTED)
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Replace token' }))
        const field = screen.getByLabelText('New Music Assistant token')
        expect(field).toHaveValue('')
        expect(screen.getByRole('button', { name: 'Replace' })).toBeDisabled()
        fireEvent.change(field, { target: { value: 'ma-example-token' } })
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
        expect(screen.queryByLabelText('New Music Assistant token')).toBeNull()
        expect(m.connect).not.toHaveBeenCalled()
        // Opening it again does not bring the abandoned value back.
        fireEvent.click(screen.getByRole('button', { name: 'Replace token' }))
        expect(screen.getByLabelText('New Music Assistant token')).toHaveValue('')
    })

    it('Replace sends the new token and closes the field', async () => {
        m.get.mockResolvedValue(CONNECTED)
        m.connect.mockResolvedValue(LINKED)
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Replace token' }))
        fireEvent.change(screen.getByLabelText('New Music Assistant token'), { target: { value: 'ma-example-token' } })
        fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
        await waitFor(() => expect(m.connect).toHaveBeenCalledWith('ma-example-token'))
        expect(await screen.findByTestId('speaker-connection-facts')).toBeInTheDocument()
        expect(screen.queryByLabelText('New Music Assistant token')).toBeNull()
    })

    it('a refused replacement keeps the field open and the old token connected', async () => {
        m.get.mockResolvedValue(CONNECTED)
        m.connect.mockRejectedValue(new Error('Music Assistant refused the token.'))
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Replace token' }))
        fireEvent.change(screen.getByLabelText('New Music Assistant token'), { target: { value: 'bad' } })
        fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
        expect(await screen.findByText('Music Assistant refused the token.')).toBeInTheDocument()
        expect(screen.getByLabelText('New Music Assistant token')).toBeInTheDocument()
        expect(screen.getByText('Connected. A Music Assistant token is saved.')).toBeInTheDocument()
    })

    it('disconnecting brings back the first-time field', async () => {
        m.get.mockResolvedValue(CONNECTED)
        render(<SpeakerConnection user={user} />)
        fireEvent.click(await screen.findByRole('button', { name: 'Disconnect' }))
        expect(await screen.findByLabelText('Music Assistant token')).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Connect' })).toBeInTheDocument()
    })
})
