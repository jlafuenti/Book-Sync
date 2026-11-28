import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { AudioPlayerView, MiniPlayer } from './AudioPlayer'

// "Play on speaker": what the full and mini players show while a Music
// Assistant speaker has the book. The picker itself is SpeakerPicker.test.jsx.

const { useAudioPlayerMock } = vi.hoisted(() => ({ useAudioPlayerMock: vi.fn() }))

vi.mock('../api', () => ({
    getAudiobookChapters: vi.fn().mockResolvedValue([]),
    getBookmarkLog: vi.fn().mockResolvedValue([]),
    coverSrc: vi.fn(async () => null),
}))
vi.mock('../contexts/AudioPlayerContext', () => ({ useAudioPlayer: useAudioPlayerMock }))
vi.mock('./SpeakerPicker', () => ({ default: () => <div data-testid="speaker-picker" /> }))

function player(over = {}) {
    return {
        currentAudiobook: { id: 7, title: 'A Book', author: 'Author', coverPath: null, pairId: null },
        playing: true, currentTime: 10, duration: 100, speed: 1, sleepMinutes: null,
        staleConflict: null, playbackError: null, loading: false,
        remote: null, speakerError: null,
        clearSpeakerError: vi.fn(), setSpeakerVolume: vi.fn(),
        seekTo: vi.fn(), togglePlayPause: vi.fn(), skipForward: vi.fn(), skipBackward: vi.fn(),
        setSpeed: vi.fn(), setSleepTimer: vi.fn(), stop: vi.fn(),
        ...over,
    }
}

const ON_KITCHEN = { playerId: 'kitchen', name: 'Kitchen', state: 'playing', volume: 40, connecting: false }

beforeEach(() => useAudioPlayerMock.mockReset())

describe('full player on a speaker', () => {
    it('mounts the speaker picker in the toolbar', () => {
        useAudioPlayerMock.mockReturnValue(player())
        render(<AudioPlayerView onClose={vi.fn()} />)
        expect(screen.getByTestId('speaker-picker')).toBeInTheDocument()
    })

    it('says where it is playing and offers the speaker volume', () => {
        const p = player({ remote: ON_KITCHEN })
        useAudioPlayerMock.mockReturnValue(p)
        render(<AudioPlayerView onClose={vi.fn()} />)
        expect(screen.getByText('Playing on Kitchen')).toBeInTheDocument()
        const volume = screen.getByLabelText('Speaker volume')
        expect(volume).toHaveValue('40')
        fireEvent.change(volume, { target: { value: '65' } })
        expect(p.setSpeakerVolume).toHaveBeenCalledWith(65)
        // Speed is the browser's; a speaker plays at 1x.
        expect(screen.queryByText('1.5x')).toBeNull()
    })

    it('hides the volume when the speaker reports none', () => {
        useAudioPlayerMock.mockReturnValue(player({ remote: { ...ON_KITCHEN, volume: null } }))
        render(<AudioPlayerView onClose={vi.fn()} />)
        expect(screen.queryByLabelText('Speaker volume')).toBeNull()
    })

    it('says when it is still connecting', () => {
        useAudioPlayerMock.mockReturnValue(player({ remote: { ...ON_KITCHEN, connecting: true } }))
        render(<AudioPlayerView onClose={vi.fn()} />)
        expect(screen.getByText('Connecting to Kitchen…')).toBeInTheDocument()
    })

    it('shows a speaker failure and lets it be dismissed', () => {
        const p = player({ speakerError: 'Could not reach Music Assistant.' })
        useAudioPlayerMock.mockReturnValue(p)
        render(<AudioPlayerView onClose={vi.fn()} />)
        expect(screen.getByRole('alert')).toHaveTextContent('Could not reach Music Assistant.')
        fireEvent.click(screen.getByTitle('Dismiss speaker message'))
        expect(p.clearSpeakerError).toHaveBeenCalled()
    })
})

describe('mini player on a speaker', () => {
    it('names the speaker in place of the author', () => {
        useAudioPlayerMock.mockReturnValue(player({ remote: ON_KITCHEN }))
        render(<MiniPlayer onExpand={vi.fn()} />)
        expect(screen.getByText('On Kitchen')).toBeInTheDocument()
        expect(screen.queryByText('Author')).toBeNull()
    })
})
