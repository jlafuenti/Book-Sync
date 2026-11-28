import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import ConnectedApps, { REVOKE_CONFIRM } from './ConnectedApps'

/**
 * Connected apps: per-user API keys on the Account page (issue #966).
 *
 * What is worth pinning is the one-time key: it appears once, after a create,
 * with a way to copy it and a line saying it will not come back; the list never
 * has it. And revocation is behind a confirm, because an app using the key
 * stops working the moment it goes.
 */

const { getApiKeysMock, createApiKeyMock, revokeApiKeyMock } = vi.hoisted(() => ({
    getApiKeysMock: vi.fn(),
    createApiKeyMock: vi.fn(),
    revokeApiKeyMock: vi.fn(),
}))

vi.mock('../api', () => ({
    getApiKeys: getApiKeysMock,
    createApiKey: createApiKeyMock,
    revokeApiKey: revokeApiKeyMock,
}))

const user = { username: 'alice', role: 'user' }

const KEY_A = {
    id: 1, name: 'Kitchen speaker', key_prefix: 'tandem_abcde',
    created_at: '2026-11-01T10:00:00', last_used_at: null,
}
const KEY_B = {
    id: 2, name: 'Living room', key_prefix: 'tandem_vwxyz',
    created_at: '2026-11-02T10:00:00', last_used_at: '2026-11-03T09:30:00',
}
const PLAINTEXT = 'tandem_example-key-for-tests'

beforeEach(() => {
    getApiKeysMock.mockReset()
    createApiKeyMock.mockReset()
    revokeApiKeyMock.mockReset()
})

afterEach(() => {
    vi.restoreAllMocks()
})

async function renderLoaded(keys = []) {
    getApiKeysMock.mockResolvedValue(keys)
    render(<ConnectedApps user={user} />)
    await waitFor(() => expect(getApiKeysMock).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByTestId('connected-apps-loading')).toBeNull())
}

function openForm() {
    fireEvent.click(screen.getByRole('button', { name: /connect an app/i }))
}

describe('ConnectedApps — list', () => {
    it('says so when there are no keys', async () => {
        await renderLoaded([])
        expect(screen.getByText(/no connected apps yet/i)).toBeInTheDocument()
    })

    it('lists each key by name and prefix, with Never for an unused one', async () => {
        await renderLoaded([KEY_B, KEY_A])

        const rows = screen.getAllByTestId('api-key-row')
        expect(rows).toHaveLength(2)
        expect(within(rows[0]).getByText('Living room')).toBeInTheDocument()
        expect(within(rows[0]).getByText('tandem_vwxyz…')).toBeInTheDocument()
        expect(within(rows[0]).queryByText(/never/i)).toBeNull()
        expect(within(rows[1]).getByText('Kitchen speaker')).toBeInTheDocument()
        expect(within(rows[1]).getByText(/never/i)).toBeInTheDocument()
    })

    it('shows the server message when the list cannot load', async () => {
        getApiKeysMock.mockRejectedValue(new Error('Server unavailable'))
        render(<ConnectedApps user={user} />)
        expect(await screen.findByText('Server unavailable')).toBeInTheDocument()
    })

    it('is not offered to the demo account', () => {
        const { container } = render(<ConnectedApps user={{ username: 'demo', role: 'demo' }} />)
        expect(container).toBeEmptyDOMElement()
        expect(getApiKeysMock).not.toHaveBeenCalled()
    })
})

describe('ConnectedApps — create', () => {
    it('keeps the form closed until it is asked for, and Cancel puts it away', async () => {
        await renderLoaded([])
        expect(screen.queryByLabelText(/app name/i)).toBeNull()

        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'half typed' } })
        fireEvent.click(screen.getByRole('button', { name: /cancel/i }))

        expect(screen.queryByLabelText(/app name/i)).toBeNull()
        openForm()
        expect(screen.getByLabelText(/app name/i)).toHaveValue('')
    })

    it('needs a name that is not just spaces', async () => {
        await renderLoaded([])
        openForm()
        const create = screen.getByRole('button', { name: /create key/i })
        expect(create).toBeDisabled()

        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: '   ' } })
        expect(create).toBeDisabled()

        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'Speaker' } })
        // A name alone is not enough: the server re-checks the password.
        expect(create).toBeDisabled()

        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        expect(create).toBeEnabled()
    })

    it('offers 30, 90, 180 and 365 days or never, and starts on 90 days', async () => {
        await renderLoaded([])
        openForm()
        const select = screen.getByLabelText(/expires/i)
        expect(within(select).getAllByRole('option').map(o => o.textContent)).toEqual(
            ['30 days', '90 days', '180 days', '365 days', 'Never'])
        expect(select).toHaveValue('90')
    })

    it('sends null for a key that never expires', async () => {
        await renderLoaded([])
        createApiKeyMock.mockResolvedValue({ ...KEY_B, key: PLAINTEXT })
        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'x' } })
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.change(screen.getByLabelText(/expires/i), { target: { value: 'never' } })
        fireEvent.click(screen.getByRole('button', { name: /create key/i }))
        await waitFor(() => expect(createApiKeyMock).toHaveBeenCalledWith('x', 'pw', null))
    })

    it('says when each key expires, and marks one that already has', async () => {
        vi.useFakeTimers({ toFake: ['Date'] })
        vi.setSystemTime(new Date('2026-11-10T00:00:00Z'))
        try {
            await renderLoaded([
                { ...KEY_A, expires_at: null },
                { ...KEY_B, expires_at: '2026-12-01T10:00:00' },
                { ...KEY_B, id: 3, name: 'Old', expires_at: '2026-11-05T10:00:00' },
            ])
            const rows = screen.getAllByTestId('api-key-row')
            expect(rows[0]).toHaveTextContent(/no expiry/i)
            expect(rows[1]).toHaveTextContent(/expires /i)
            expect(rows[1]).not.toHaveTextContent(/expired/i)
            expect(rows[2]).toHaveTextContent(/expired/i)
        } finally {
            vi.useRealTimers()
        }
    })

    it('forgets the typed password once the key is made or the form is cancelled', async () => {
        await renderLoaded([])
        openForm()
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.click(screen.getByRole('button', { name: /cancel/i }))
        openForm()
        expect(screen.getByLabelText(/your password/i)).toHaveValue('')
    })

    it('shows the new key once, with a copy button and a warning, then reloads the list', async () => {
        await renderLoaded([])
        createApiKeyMock.mockResolvedValue({ ...KEY_B, key: PLAINTEXT })
        getApiKeysMock.mockResolvedValue([KEY_B])

        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: '  Living room ' } })
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.click(screen.getByRole('button', { name: /create key/i }))

        expect(await screen.findByTestId('new-api-key')).toHaveTextContent(PLAINTEXT)
        expect(createApiKeyMock).toHaveBeenCalledWith('Living room', 'pw', 90)
        expect(screen.getByText(/won.t be shown again/i)).toBeInTheDocument()
        await waitFor(() => expect(screen.getAllByTestId('api-key-row')).toHaveLength(1))
        // The list row carries the prefix, never the key.
        expect(within(screen.getByTestId('api-key-row')).queryByText(PLAINTEXT)).toBeNull()
        expect(screen.queryByLabelText(/app name/i)).toBeNull()

        fireEvent.click(screen.getByRole('button', { name: /done/i }))
        expect(screen.queryByTestId('new-api-key')).toBeNull()
        expect(screen.queryByText(PLAINTEXT)).toBeNull()
    })

    it('copies the key to the clipboard', async () => {
        const writeText = vi.fn().mockResolvedValue(undefined)
        Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
        await renderLoaded([])
        createApiKeyMock.mockResolvedValue({ ...KEY_B, key: PLAINTEXT })

        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'x' } })
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.click(screen.getByRole('button', { name: /create key/i }))
        fireEvent.click(await screen.findByRole('button', { name: /^copy$/i }))

        await waitFor(() => expect(writeText).toHaveBeenCalledWith(PLAINTEXT))
        expect(await screen.findByRole('button', { name: /copied/i })).toBeInTheDocument()
    })

    it('says to copy by hand when the clipboard refuses', async () => {
        const writeText = vi.fn().mockRejectedValue(new Error('denied'))
        Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
        await renderLoaded([])
        createApiKeyMock.mockResolvedValue({ ...KEY_B, key: PLAINTEXT })

        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'x' } })
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.click(screen.getByRole('button', { name: /create key/i }))
        fireEvent.click(await screen.findByRole('button', { name: /^copy$/i }))

        expect(await screen.findByText(/copy it by hand/i)).toBeInTheDocument()
    })

    it('shows the server message when the create is refused', async () => {
        await renderLoaded([])
        createApiKeyMock.mockRejectedValue(new Error('You already have 20 API keys.'))

        openForm()
        fireEvent.change(screen.getByLabelText(/app name/i), { target: { value: 'x' } })
        fireEvent.change(screen.getByLabelText(/your password/i), { target: { value: 'pw' } })
        fireEvent.click(screen.getByRole('button', { name: /create key/i }))

        expect(await screen.findByText('You already have 20 API keys.')).toBeInTheDocument()
        expect(screen.queryByTestId('new-api-key')).toBeNull()
        // The form stays open, with what was typed, to try again.
        expect(screen.getByLabelText(/app name/i)).toHaveValue('x')
    })
})

describe('ConnectedApps — revoke', () => {
    it('does nothing when the confirm is cancelled', async () => {
        const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
        await renderLoaded([KEY_A])

        fireEvent.click(screen.getByRole('button', { name: /revoke/i }))

        expect(confirmSpy).toHaveBeenCalledWith(REVOKE_CONFIRM('Kitchen speaker'))
        expect(revokeApiKeyMock).not.toHaveBeenCalled()
    })

    it('revokes the key and reloads the list once confirmed', async () => {
        vi.spyOn(window, 'confirm').mockReturnValue(true)
        await renderLoaded([KEY_A])
        revokeApiKeyMock.mockResolvedValue(undefined)
        getApiKeysMock.mockResolvedValue([])

        fireEvent.click(screen.getByRole('button', { name: /revoke/i }))

        await waitFor(() => expect(revokeApiKeyMock).toHaveBeenCalledWith(1))
        expect(await screen.findByText(/no connected apps yet/i)).toBeInTheDocument()
    })

    it('shows the server message when the revoke fails', async () => {
        vi.spyOn(window, 'confirm').mockReturnValue(true)
        await renderLoaded([KEY_A])
        revokeApiKeyMock.mockRejectedValue(new Error('API key not found'))

        fireEvent.click(screen.getByRole('button', { name: /revoke/i }))

        expect(await screen.findByText('API key not found')).toBeInTheDocument()
    })
})
