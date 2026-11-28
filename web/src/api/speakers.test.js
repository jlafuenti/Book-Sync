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

    it('tests a Music Assistant connection with the token in the body', async () => {
        const fetchMock = vi.fn().mockResolvedValue(okJson({ success: true }))
        vi.stubGlobal('fetch', fetchMock)
        const { testMusicAssistantConnection } = await import('../api')
        await testMusicAssistantConnection('http://192.0.2.20:8095', 'tok')
        const [url, opts] = fetchMock.mock.calls[0]
        expect(url).toBe('/api/settings/test-music-assistant')
        expect(url).not.toContain('tok')
        expect(JSON.parse(opts.body)).toEqual({ url: 'http://192.0.2.20:8095', token: 'tok' })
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
        expect(speakerErrorMessage(new Error('speaker_provider_missing'))).toMatch(/Tandem provider/i)
        expect(speakerErrorMessage(new Error('speaker_unreachable'))).toMatch(/reach/i)
        expect(speakerErrorMessage(new Error('speaker_unavailable'))).toMatch(/available/i)
    })

    it('falls back to a generic message for anything else', async () => {
        const { speakerErrorMessage } = await import('./speakers')
        expect(speakerErrorMessage(new Error('Failed to fetch'))).toMatch(/speaker/i)
        expect(speakerErrorMessage(null)).toMatch(/speaker/i)
    })
})
