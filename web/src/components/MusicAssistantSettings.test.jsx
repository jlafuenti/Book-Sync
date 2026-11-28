import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import MusicAssistantSettings from './MusicAssistantSettings'

// "Play on speaker": the Music Assistant connection on the System page. Stored
// like the Audiobookshelf connection: a saved token comes back masked, and
// saving or testing the mask means "the token already on file".

const m = vi.hoisted(() => ({
    getSettings: vi.fn(),
    updateSettings: vi.fn(),
    test: vi.fn(),
}))

vi.mock('../api', async (importOriginal) => {
    const actual = await importOriginal()
    return {
        ...actual,
        getSettings: m.getSettings,
        updateSettings: m.updateSettings,
        testMusicAssistantConnection: m.test,
    }
})

const SAVED = {
    music_assistant_enabled: true,
    music_assistant_url: 'http://192.0.2.20:8095',
    music_assistant_token: '********',
}

beforeEach(() => {
    m.getSettings.mockReset().mockResolvedValue({
        music_assistant_enabled: false, music_assistant_url: '', music_assistant_token: '',
    })
    m.updateSettings.mockReset().mockResolvedValue({})
    m.test.mockReset().mockResolvedValue({
        success: true, server_version: '2.10.0', schema_version: 28, player_count: 3, tandem_provider_count: 1,
    })
})

describe('Music Assistant settings', () => {
    it('hides the connection fields until enabled', async () => {
        render(<MusicAssistantSettings />)
        const toggle = await screen.findByLabelText('Enable Play on speaker')
        await waitFor(() => expect(m.getSettings).toHaveBeenCalled())
        expect(screen.queryByLabelText('Music Assistant URL')).toBeNull()
        fireEvent.click(toggle)
        expect(screen.getByLabelText('Music Assistant URL')).toBeInTheDocument()
    })

    it('shows a saved token masked, in a password field', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        const token = await screen.findByLabelText('Music Assistant token')
        await waitFor(() => expect(token).toHaveValue('********'))
        expect(token).toHaveAttribute('type', 'password')
        expect(screen.getByLabelText('Music Assistant URL')).toHaveValue('http://192.0.2.20:8095')
    })

    it('saves all three, the mask included so the server leaves the token alone', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        await waitFor(() => expect(screen.getByLabelText('Music Assistant token')).toHaveValue('********'))
        fireEvent.click(screen.getByRole('button', { name: 'Save' }))
        await waitFor(() => expect(m.updateSettings).toHaveBeenCalledWith({
            music_assistant_enabled: true,
            music_assistant_url: 'http://192.0.2.20:8095',
            music_assistant_token: '********',
        }))
        expect(await screen.findByText('Saved')).toBeInTheDocument()
    })

    it('shows the server reason when saving fails', async () => {
        m.updateSettings.mockRejectedValue(new Error('music_assistant_url must start with http:// or https://'))
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByRole('button', { name: 'Save' }))
        expect(await screen.findByText(/must start with http/)).toBeInTheDocument()
    })

    it('tests the saved token when the field shows the mask', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        await waitFor(() => expect(screen.getByLabelText('Music Assistant token')).toHaveValue('********'))
        fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
        await waitFor(() => expect(m.test).toHaveBeenCalledWith('http://192.0.2.20:8095', ''))
        expect(await screen.findByText(/Music Assistant 2\.10\.0/)).toBeInTheDocument()
        expect(screen.getByText(/3 players/)).toBeInTheDocument()
    })

    it('warns when Music Assistant has no Tandem provider', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        m.test.mockResolvedValue({ success: true, server_version: '2.10.0', schema_version: 28,
            player_count: 1, tandem_provider_count: 0 })
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByRole('button', { name: 'Test Connection' }))
        expect(await screen.findByText(/no Tandem provider/)).toBeInTheDocument()
    })

    it('tests a typed token, and reports a failure', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        m.test.mockRejectedValue(new Error('Music Assistant refused the token'))
        render(<MusicAssistantSettings />)
        const token = await screen.findByLabelText('Music Assistant token')
        fireEvent.change(token, { target: { value: 'new-token' } })
        fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
        await waitFor(() => expect(m.test).toHaveBeenCalledWith('http://192.0.2.20:8095', 'new-token'))
        expect(await screen.findByText(/refused the token/)).toBeInTheDocument()
    })

    it('asks for a URL before testing', async () => {
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByLabelText('Enable Play on speaker'))
        fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
        expect(await screen.findByText(/Enter the URL first/)).toBeInTheDocument()
        expect(m.test).not.toHaveBeenCalled()
    })
})
