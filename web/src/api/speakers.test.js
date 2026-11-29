import { describe, it, expect, vi, beforeEach } from 'vitest'

// "Play on speaker" (Music Assistant): the four /api/speakers calls and the
// admin connection test. The browser never talks to Music Assistant itself.

beforeEach(() => {
    localStorage.clear()
    vi.resetModules()
    vi.unstubAllGlobals()
})

function okJson(body) {
    return { ok: true, status: 200, json: async () => body }
}

describe('speaker api', () => {
    it('lists speakers', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ configured: true, players: [] }))
        vi.stubGlobal('fetch', fetchMock)
        const { getSpeakers } = await import('../api')
        expect(await getSpeakers()).toEqual({ configured: true, players: [] })
        expect(fetchMock.mock.calls[0][0]).toBe('/api/speakers')
    })

    it('plays an audiobook on a speaker, encoding the player id', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ state: 'playing' }))
        vi.stubGlobal('fetch', fetchMock)
        const { playOnSpeaker } = await import('../api')
        await playOnSpeaker('media_player.living room', 7)
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/media_player.living%20room/play')
        expect(opts.method).toBe('POST')
        expect(JSON.parse(opts.body)).toEqual({ audiobook_id: 7 })
    })

    it('reads a speaker state', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ state: 'paused', audiobook_id: 7 }))
        vi.stubGlobal('fetch', fetchMock)
        const { getSpeakerState } = await import('../api')
        expect((await getSpeakerState('kitchen')).audiobook_id).toBe(7)
        expect(fetchMock.mock.calls[0][0]).toBe('/api/speakers/kitchen/state')
    })

    it('sends a command with its arguments', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ state: 'playing' }))
        vi.stubGlobal('fetch', fetchMock)
        const { speakerCommand } = await import('../api')
        await speakerCommand('kitchen', 'seek', { position_s: 90 })
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/kitchen/command')
        expect(opts.method).toBe('POST')
        expect(JSON.parse(opts.body)).toEqual({ action: 'seek', position_s: 90 })
    })

    it('surfaces the stable detail code as the error message', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
            ok: false, status: 409, json: async () => ({ detail: 'speaker_account_not_linked' }),
        }))
        const { playOnSpeaker } = await import('../api')
        await expect(playOnSpeaker('kitchen', 7)).rejects.toThrow('speaker_account_not_linked')
    })

    it('tests a Music Assistant address, with no token', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ success: true }))
        vi.stubGlobal('fetch', fetchMock)
        const { testMusicAssistantConnection } = await import('../api')
        await testMusicAssistantConnection('http://192.0.2.20:8095')
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/settings/test-music-assistant')
        expect(JSON.parse(opts.body)).toEqual({ url: 'http://192.0.2.20:8095' })
    })

    it('reads this person\'s connection', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ available: true, enabled: false, connected: false }))
        vi.stubGlobal('fetch', fetchMock)
        const { getSpeakerConnection } = await import('../api')
        expect(await getSpeakerConnection()).toEqual({ available: true, enabled: false, connected: false })
        expect(fetchMock.mock.calls[0][0]).toBe('/api/speakers/connection')
    })

    it('connects a token with PUT, the token in the body only', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ connected: true }))
        vi.stubGlobal('fetch', fetchMock)
        const { connectSpeakers } = await import('../api')
        await connectSpeakers('ma-example-token')
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/connection')
        expect(url).not.toContain('ma-example-token')
        expect(opts.method).toBe('PUT')
        expect(JSON.parse(opts.body)).toEqual({ token: 'ma-example-token' })
    })

    it('checks the stored connection with a POST and no body', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ connected: true, linked: true }))
        vi.stubGlobal('fetch', fetchMock)
        const { checkSpeakerConnection } = await import('../api')
        expect(await checkSpeakerConnection()).toEqual({ connected: true, linked: true })
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/connection/check')
        expect(opts.method).toBe('POST')
        expect(opts.body).toBeUndefined()
    })

    it('shows the server reason when the stored token is refused', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
            ok: false, status: 400, json: async () => ({ detail: 'Music Assistant refused the token.' }),
        }))
        const { checkSpeakerConnection } = await import('../api')
        await expect(checkSpeakerConnection()).rejects.toThrow('Music Assistant refused the token.')
    })

    it('shows the server reason when a token is refused', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
            ok: false, status: 400, json: async () => ({ detail: 'Music Assistant refused the token.' }),
        }))
        const { connectSpeakers } = await import('../api')
        await expect(connectSpeakers('x')).rejects.toThrow('Music Assistant refused the token.')
    })

    it('switches the feature on and off with PATCH', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ enabled: true }))
        vi.stubGlobal('fetch', fetchMock)
        const { setSpeakersEnabled } = await import('../api')
        await setSpeakersEnabled(true)
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/connection')
        expect(opts.method).toBe('PATCH')
        expect(JSON.parse(opts.body)).toEqual({ enabled: true })
    })

    it('disconnects with DELETE', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ connected: false }))
        vi.stubGlobal('fetch', fetchMock)
        const { disconnectSpeakers } = await import('../api')
        await disconnectSpeakers()
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/speakers/connection')
        expect(opts.method).toBe('DELETE')
    })

    it('needs a url to test', async () => {
        vi.stubGlobal('fetch', vi.fn())
        const { testMusicAssistantConnection } = await import('../api')
        await expect(testMusicAssistantConnection('')).rejects.toThrow('URL is required')
    })
})

describe('speakerErrorMessage', () => {
    it('turns the stable codes into words', async () => {
        const { speakerErrorMessage } = await import('./speakers')
        expect(speakerErrorMessage(new Error('speaker_account_not_linked'))).toMatch(/linked/i)
        // The simplest spelling of the name link, and where the provider lives in MA.
        expect(speakerErrorMessage(new Error('speaker_account_not_linked'))).toMatch(/Tandem yourusername/)
        expect(speakerErrorMessage(new Error('speaker_account_not_linked'))).not.toMatch(/\[/)
        expect(speakerErrorMessage(new Error('speaker_provider_missing'))).toMatch(/Tandem provider/i)
        expect(speakerErrorMessage(new Error('speaker_unreachable'))).toMatch(/reach/i)
        expect(speakerErrorMessage(new Error('speaker_unavailable'))).toMatch(/available/i)
    })

    it('explains a token removed or a switch turned off mid-session', async () => {
        const { speakerErrorMessage } = await import('./speakers')
        expect(speakerErrorMessage(new Error('speaker_not_connected'))).toMatch(/Account page/)
        expect(speakerErrorMessage(new Error('speaker_disabled'))).toMatch(/Account page/)
        expect(speakerErrorMessage(new Error('speaker_disabled'))).toMatch(/^Play on Music Assistant speakers is switched off/)
        expect(speakerErrorMessage(new Error('speakers_not_configured'))).toBe('Music Assistant speakers are not set up on this server.')
        // The token is the person's own now, not the server's.
        expect(speakerErrorMessage(new Error('speaker_auth_failed'))).toMatch(/your Music Assistant token/i)
    })

    it('falls back to a generic message for anything else', async () => {
        const { speakerErrorMessage } = await import('./speakers')
        expect(speakerErrorMessage(new Error('Failed to fetch'))).toMatch(/speaker/i)
        expect(speakerErrorMessage(null)).toMatch(/speaker/i)
    })
})
