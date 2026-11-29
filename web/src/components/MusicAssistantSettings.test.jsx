import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import MusicAssistantSettings from './MusicAssistantSettings'

// "Play on speaker": the Music Assistant part of the System page. The admin
// sets only the switch and the address; each person connects their own Music
// Assistant token from their Account page, so there is no token here.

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
}

beforeEach(() => {
    m.getSettings.mockReset().mockResolvedValue({
        music_assistant_enabled: false, music_assistant_url: '',
    })
    m.updateSettings.mockReset().mockResolvedValue({})
    m.test.mockReset().mockResolvedValue({ success: true, server_version: '2.10.0', schema_version: 28 })
})

describe('Music Assistant settings', () => {
    it('hides the address until enabled', async () => {
        render(<MusicAssistantSettings />)
        const toggle = await screen.findByLabelText('Enable Play on Music Assistant speakers')
        await waitFor(() => expect(m.getSettings).toHaveBeenCalled())
        expect(screen.queryByLabelText('Music Assistant URL')).toBeNull()
        fireEvent.click(toggle)
        expect(screen.getByLabelText('Music Assistant URL')).toBeInTheDocument()
    })

    it('has no token field, and says each person connects their own', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        await waitFor(() => expect(screen.getByLabelText('Music Assistant URL')).toHaveValue('http://192.0.2.20:8095'))
        expect(screen.queryByLabelText(/token/i)).toBeNull()
        expect(document.querySelector('input[type="password"]')).toBeNull()
        expect(screen.getByText(/connects their own Music Assistant account from their Account page/))
            .toBeInTheDocument()
    })

    it('saves the switch and the address only', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        await waitFor(() => expect(screen.getByLabelText('Music Assistant URL')).toHaveValue('http://192.0.2.20:8095'))
        fireEvent.click(screen.getByRole('button', { name: 'Save' }))
        await waitFor(() => expect(m.updateSettings).toHaveBeenCalledWith({
            music_assistant_enabled: true,
            music_assistant_url: 'http://192.0.2.20:8095',
        }))
        expect(await screen.findByText('Saved')).toBeInTheDocument()
    })

    it('shows the server reason when saving fails', async () => {
        m.updateSettings.mockRejectedValue(new Error('music_assistant_url must start with http:// or https://'))
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByRole('button', { name: 'Save' }))
        expect(await screen.findByText(/must start with http/)).toBeInTheDocument()
    })

    it('tests the address and reports the version', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        render(<MusicAssistantSettings />)
        await waitFor(() => expect(screen.getByLabelText('Music Assistant URL')).toHaveValue('http://192.0.2.20:8095'))
        fireEvent.click(screen.getByRole('button', { name: 'Test address' }))
        await waitFor(() => expect(m.test).toHaveBeenCalledWith('http://192.0.2.20:8095'))
        expect(await screen.findByText(/Music Assistant 2\.10\.0/)).toBeInTheDocument()
    })

    it('reports a failed address test', async () => {
        m.getSettings.mockResolvedValue(SAVED)
        m.test.mockRejectedValue(new Error('Could not reach Music Assistant: the connection failed.'))
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByRole('button', { name: 'Test address' }))
        expect(await screen.findByText(/Could not reach Music Assistant/)).toBeInTheDocument()
    })

    it('asks for a URL before testing', async () => {
        render(<MusicAssistantSettings />)
        fireEvent.click(await screen.findByLabelText('Enable Play on Music Assistant speakers'))
        fireEvent.click(screen.getByRole('button', { name: 'Test address' }))
        expect(await screen.findByText(/Enter the URL first/)).toBeInTheDocument()
        expect(m.test).not.toHaveBeenCalled()
    })
})
