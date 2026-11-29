import { useEffect, useState } from 'react'
import { getSpeakerConnection, getSpeakers, speakerErrorMessage } from '../api'
import { useAudioPlayer } from '../contexts/AudioPlayerContext'
import { useAuth } from '../contexts/AuthContext'
import { isDemoUser } from '../roles'

const STATE_LABEL = { playing: 'Playing', paused: 'Paused', idle: 'Idle' }

/**
 * "Play on Music Assistant speakers": a toolbar button in the full player that lists the
 * Music Assistant speakers the server can reach, plus "This device".
 *
 * Offered only when `GET /api/speakers/connection` says all three: the admin
 * made it available, this person switched it on, and this person connected
 * their own Music Assistant token (Account page). Switched off, the player is
 * exactly as it was before this feature: no button, no speaker calls. Never
 * offered to the demo account, whose public visitors must not drive real
 * speakers; the server refuses it too. That status call reads Tandem's
 * database only; the list comes from `GET /api/speakers` when the picker
 * opens, so nothing contacts Music Assistant until someone asks.
 *
 * The hand-off and the way back are the player context's
 * (`castToSpeaker`, `returnToDevice`): the position rules live there.
 */
export default function SpeakerPicker() {
    const player = useAudioPlayer()
    const { user } = useAuth()
    const demo = isDemoUser(user)
    const [offered, setOffered] = useState(false)
    const [open, setOpen] = useState(false)
    const [list, setList] = useState(null) // null while loading; { players, error, configured }

    useEffect(() => {
        if (demo) return undefined
        let cancelled = false
        Promise.resolve()
            .then(() => getSpeakerConnection())
            .then((c) => {
                if (!cancelled) setOffered(c?.available === true && c?.enabled === true && c?.connected === true)
            })
            .catch(() => { if (!cancelled) setOffered(false) })
        return () => { cancelled = true }
    }, [demo])

    useEffect(() => {
        if (!open) return undefined
        let cancelled = false
        setList(null)
        getSpeakers()
            .then((r) => { if (!cancelled) setList({ players: r?.players || [], configured: r?.configured !== false }) })
            .catch((err) => { if (!cancelled) setList({ players: [], configured: true, error: speakerErrorMessage(err) }) })
        return () => { cancelled = true }
    }, [open])

    if (demo || !offered || !player?.currentAudiobook) return null

    const remote = player.remote
    const choose = (speaker) => {
        setOpen(false)
        player.castToSpeaker(speaker)
    }
    const comeBack = () => {
        setOpen(false)
        if (remote) player.returnToDevice({ resume: !!player.playing })
    }

    return (
        <div className="speaker-picker">
            <button
                className={`btn-icon${remote ? ' active' : ''}`}
                onClick={() => setOpen((o) => !o)}
                disabled={!!player.loading}
                aria-label="Play on Music Assistant speakers"
                aria-expanded={open}
                title={remote ? `Playing on ${remote.name}` : 'Play on Music Assistant speakers'}
            >
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                    <rect x="5" y="2" width="14" height="20" rx="2" />
                    <circle cx="12" cy="14" r="4" />
                    <line x1="12" y1="6" x2="12.01" y2="6" />
                </svg>
            </button>
            {open && (
                <div className="speaker-picker-menu" role="group" aria-label="Choose where to play">
                    <button
                        className={`speaker-picker-item${remote ? '' : ' active'}`}
                        aria-pressed={!remote}
                        onClick={comeBack}
                    >
                        <span className="speaker-picker-name">This device</span>
                    </button>
                    {list === null && <div className="speaker-picker-note">Looking for Music Assistant speakers…</div>}
                    {list?.error && <div className="speaker-picker-note" role="alert">{list.error}</div>}
                    {list && !list.error && !list.configured && (
                        <div className="speaker-picker-note">Music Assistant speakers are not set up on this server.</div>
                    )}
                    {list && !list.error && list.configured && list.players.length === 0 && (
                        <div className="speaker-picker-note">No speakers found in Music Assistant.</div>
                    )}
                    {list?.players.map((p) => {
                        const current = remote?.playerId === p.id
                        return (
                            <button
                                key={p.id}
                                className={`speaker-picker-item${current ? ' active' : ''}`}
                                aria-pressed={current}
                                disabled={!p.available}
                                onClick={() => (current ? setOpen(false) : choose(p))}
                            >
                                <span className="speaker-picker-name">{p.name}</span>
                                <span className="speaker-picker-state">
                                    {p.available ? (STATE_LABEL[p.state] || p.state) : 'Unavailable'}
                                </span>
                            </button>
                        )
                    })}
                </div>
            )}
        </div>
    )
}
