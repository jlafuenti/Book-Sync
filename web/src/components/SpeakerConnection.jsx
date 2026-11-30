import React, { useEffect, useState } from 'react'
import {
    checkSpeakerConnection, connectSpeakers, disconnectSpeakers, getSpeakerConnection, setSpeakersEnabled,
    speakerErrorMessage,
} from '../api'
import { isDemoUser } from '../roles'

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`

function facts(r) {
    return `Connected to Music Assistant ${r.server_version || ''}: ${plural(r.player_count, 'player')}, `
        + `${plural(r.tandem_provider_count, 'Tandem provider')}.`
}

/**
 * What a connect or check found. The connection facts are a success; a
 * provider that cannot be tied to this person is a separate caution with the
 * fix, because a connected token with nothing linked still cannot play.
 */
function CheckResult({ result, username }) {
    return (
        <>
            <div className="alert alert-success" data-testid="speaker-connection-facts">
                {facts(result)}{result.linked ? ' Your Tandem provider is linked.' : ''}
            </div>
            {!result.linked && (
                <div className="alert alert-warning" data-testid="speaker-link-problem" style={{ display: 'block' }}>
                    {result.link_code === 'speaker_account_not_linked' ? (
                        <>
                            <div style={{ fontWeight: 600 }}>No Tandem provider is linked to your account yet.</div>
                            <div style={{ marginTop: 4 }}>
                                Either play a Tandem book from Music Assistant for about a minute, or name your
                                Tandem provider <strong>Tandem {username || 'yourusername'}</strong>.
                            </div>
                        </>
                    ) : (
                        <div style={{ fontWeight: 600 }}>{speakerErrorMessage(new Error(result.link_code))}</div>
                    )}
                    <div style={{ marginTop: 4 }}>
                        The Tandem provider is in Music Assistant under Settings → Music sources, not under
                        Player providers.
                    </div>
                </div>
            )}
        </>
    )
}

/**
 * Music Assistant speakers on the Account page: this person's own "Play on
 * Music Assistant speakers".
 *
 * Shown only when an admin has made the feature available on this server, and
 * never to the demo account (the server refuses it too). It leads with the
 * person's own switch, off by default; the token controls appear once it is
 * on. The token is the person's own Music Assistant long-lived token, checked
 * by the server before it is stored, and never sent back. With a token on
 * file the page says so and shows no field at all (the token may have been
 * saved from the app, and nobody should think it has to be typed again);
 * "Replace token" opens an empty one. Switching off keeps the token, so switching on again is one
 * click; connecting a token does not switch the feature on by itself.
 */
export default function SpeakerConnection({ user }) {
    const isDemo = isDemoUser(user)
    const [status, setStatus] = useState(null)
    const [token, setToken] = useState('')
    const [replacing, setReplacing] = useState(false)
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState('')
    const [result, setResult] = useState(null)

    useEffect(() => {
        if (isDemo) return undefined
        let cancelled = false
        Promise.resolve()
            .then(() => getSpeakerConnection())
            .then((s) => { if (!cancelled) setStatus(s || null) })
            .catch(() => { if (!cancelled) setStatus(null) })
        return () => { cancelled = true }
    }, [isDemo])

    if (isDemo || !status?.available) return null

    const run = async (fn) => {
        setBusy(true)
        setError('')
        try {
            await fn()
        } catch (err) {
            setError(err.message)
        } finally {
            setBusy(false)
        }
    }

    const toggle = (e) => {
        const enabled = e.target.checked
        setResult(null)
        run(async () => setStatus(await setSpeakersEnabled(enabled)))
    }

    const connect = (e) => {
        e.preventDefault()
        const value = token.trim()
        if (!value || busy) return
        setResult(null)
        run(async () => {
            const r = await connectSpeakers(value)
            setToken('')
            setReplacing(false)
            setStatus({ available: r.available, enabled: r.enabled, connected: r.connected })
            setResult(r)
        })
    }

    const cancelReplace = () => {
        setToken('')
        setReplacing(false)
    }

    const check = () => {
        setResult(null)
        run(async () => {
            const r = await checkSpeakerConnection()
            setStatus({ available: r.available, enabled: r.enabled, connected: r.connected })
            setResult(r)
        })
    }

    const disconnect = () => {
        setResult(null)
        cancelReplace()
        run(async () => setStatus(await disconnectSpeakers()))
    }

    return (
        <>
            <h2 style={{ fontSize: '1rem' }}>Music Assistant speakers</h2>
            <div className="card" data-testid="speaker-connection" style={{ padding: 16, marginBottom: 24 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
                    <input
                        type="checkbox"
                        checked={!!status.enabled}
                        disabled={busy}
                        onChange={toggle}
                    />
                    Play on Music Assistant speakers
                </label>
                <p style={{ fontSize: '0.9rem', marginTop: 6, marginBottom: 12, color: 'var(--text-muted)' }}>
                    Hand the audiobook you are listening to over to a speaker that Music Assistant
                    plays to, from the full player.
                </p>

                {error && <div className="alert alert-error">{error}</div>}

                {status.enabled && (
                    <>
                        {status.connected ? (
                            <>
                                <div style={{ fontSize: '0.9rem', fontWeight: 600, color: 'var(--success)' }}>
                                    Connected. A Music Assistant token is saved.
                                </div>
                                <p style={{ fontSize: '0.8rem', marginTop: 4, marginBottom: 8, color: 'var(--text-muted)' }}>
                                    It is kept on your Tandem server and works on the web and in the
                                    app. You do not need to enter it again.
                                </p>
                            </>
                        ) : (
                            <div style={{ fontSize: '0.9rem', marginBottom: 8 }}>
                                Music Assistant: <strong>Not connected</strong>
                            </div>
                        )}
                        {result && <CheckResult result={result} username={user?.username} />}
                        {(!status.connected || replacing) && (
                            <form onSubmit={connect}>
                                <div className="form-group">
                                    <label htmlFor="ma-user-token">
                                        {status.connected ? 'New Music Assistant token' : 'Music Assistant token'}
                                    </label>
                                    <input
                                        id="ma-user-token"
                                        type="password"
                                        className="form-input"
                                        autoComplete="off"
                                        value={token}
                                        onChange={(e) => setToken(e.target.value)}
                                    />
                                    <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem', marginTop: 4 }}>
                                        In Music Assistant, open your profile and create a long-lived token,
                                        then paste it here. Music Assistant also needs the Tandem provider set
                                        up with an API key of yours (Connected apps, below).
                                    </div>
                                </div>
                                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                                    <button type="submit" className="btn btn-primary" disabled={!token.trim() || busy}>
                                        {busy ? 'Checking…' : status.connected ? 'Replace' : 'Connect'}
                                    </button>
                                    {status.connected && (
                                        <button
                                            type="button"
                                            className="btn btn-secondary"
                                            disabled={busy}
                                            onClick={cancelReplace}
                                        >
                                            Cancel
                                        </button>
                                    )}
                                </div>
                            </form>
                        )}
                        {status.connected && !replacing && (
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                                <button type="button" className="btn btn-secondary" disabled={busy} onClick={check}>
                                    Check connection
                                </button>
                                <button
                                    type="button"
                                    className="btn btn-secondary"
                                    disabled={busy}
                                    onClick={() => setReplacing(true)}
                                >
                                    Replace token
                                </button>
                                <button type="button" className="btn btn-secondary" disabled={busy} onClick={disconnect}>
                                    Disconnect
                                </button>
                            </div>
                        )}
                    </>
                )}
            </div>
        </>
    )
}
