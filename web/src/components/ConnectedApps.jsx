import React, { useCallback, useEffect, useState } from 'react'
import { createApiKey, getApiKeys, revokeApiKey } from '../api'
import { formatDate, formatDateTime, parseServerDate } from '../lib/datetime'
import { isDemoUser } from '../roles'

const NAME_MAX_LENGTH = 100

// The lifetimes the server accepts (`ApiKeyCreate.expires_in_days`); 'never'
// is sent as null.
const EXPIRY_CHOICES = [
    { value: '30', label: '30 days' },
    { value: '90', label: '90 days' },
    { value: '180', label: '180 days' },
    { value: '365', label: '365 days' },
    { value: 'never', label: 'Never' },
]
const DEFAULT_EXPIRY = '90'

function expiryLabel(expiresAt) {
    if (!expiresAt) return 'No expiry'
    const when = parseServerDate(expiresAt)
    if (when && when.getTime() <= Date.now()) return `Expired ${formatDate(expiresAt)}`
    return `Expires ${formatDate(expiresAt)}`
}

export const REVOKE_CONFIRM = (name) =>
    `Revoke "${name}"?\n\n` +
    'Any app using this key stops working straight away. This cannot be undone; ' +
    'make a new key if you connect it again.'

/**
 * Connected apps: per-user API keys (issue #966).
 *
 * A key is for a client that cannot sign in the way this page does, such as a
 * Music Assistant provider. It reaches the library, audio and covers, and this
 * account's reading positions, and nothing else; the server enforces that.
 *
 * The key is shown once, straight after it is made. The server keeps only its
 * hash, so nothing can show it again, and the list identifies each key by the
 * first few characters instead.
 *
 * Not offered to the demo account (issue #963): a key made by one visitor would
 * outlive them and work for whoever found it, and the server refuses it anyway.
 */
export default function ConnectedApps({ user }) {
    const isDemo = isDemoUser(user)
    const [keys, setKeys] = useState([])
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')
    const [creating, setCreating] = useState(false)
    const [name, setName] = useState('')
    // Held only while the form is open; cleared on create and on cancel.
    const [password, setPassword] = useState('')
    const [expiry, setExpiry] = useState(DEFAULT_EXPIRY)
    const [busy, setBusy] = useState(false)
    const [issued, setIssued] = useState(null)
    const [copyState, setCopyState] = useState('idle')

    const load = useCallback(async () => {
        try {
            setKeys(await getApiKeys())
        } catch (err) {
            setError(err.message)
        } finally {
            setLoading(false)
        }
    }, [])

    useEffect(() => {
        if (!isDemo) load()
    }, [isDemo, load])

    if (isDemo) return null

    const trimmed = name.trim()

    const handleCreate = async (e) => {
        e.preventDefault()
        if (!trimmed || !password || busy) return
        setBusy(true)
        setError('')
        try {
            const made = await createApiKey(
                trimmed, password, expiry === 'never' ? null : Number(expiry))
            setIssued(made)
            setCopyState('idle')
            setCreating(false)
            setName('')
            setPassword('')
            setExpiry(DEFAULT_EXPIRY)
            await load()
        } catch (err) {
            setError(err.message)
        } finally {
            setBusy(false)
        }
    }

    const handleCopy = async () => {
        try {
            await navigator.clipboard.writeText(issued.key)
            setCopyState('copied')
        } catch {
            setCopyState('failed')
        }
    }

    const handleRevoke = async (key) => {
        if (!window.confirm(REVOKE_CONFIRM(key.name))) return
        setError('')
        try {
            await revokeApiKey(key.id)
            await load()
        } catch (err) {
            setError(err.message)
        }
    }

    return (
        <>
            <h2 style={{ fontSize: '1rem' }}>Connected apps</h2>
            <div className="card" data-testid="connected-apps" style={{ padding: 16, marginBottom: 24 }}>
                <p style={{ fontSize: '0.9rem', marginTop: 0, marginBottom: 12 }}>
                    An API key lets an app such as Music Assistant play your audiobooks and
                    keep your place in step with Tandem. A key can browse the library, stream
                    audio and covers, and read and save your reading positions, and nothing
                    else. Changing your password or signing out everywhere disables every key.
                </p>

                {error && <div className="alert alert-error">{error}</div>}

                {issued && (
                    <div className="alert alert-success" data-testid="new-api-key-box">
                        <div style={{ marginBottom: 6 }}>
                            Key for <strong>{issued.name}</strong>:
                        </div>
                        <code
                            data-testid="new-api-key"
                            style={{ display: 'block', wordBreak: 'break-all', userSelect: 'all' }}
                        >
                            {issued.key}
                        </code>
                        <div style={{ fontSize: '0.85rem', marginTop: 6 }}>
                            Copy it now and paste it into the app. It won&apos;t be shown again.
                        </div>
                        {copyState === 'failed' && (
                            <div style={{ fontSize: '0.85rem', marginTop: 6 }}>
                                Couldn&apos;t reach the clipboard. Select the key and copy it by hand.
                            </div>
                        )}
                        <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                            <button type="button" className="btn btn-secondary" onClick={handleCopy}>
                                {copyState === 'copied' ? 'Copied' : 'Copy'}
                            </button>
                            <button
                                type="button"
                                className="btn btn-secondary"
                                onClick={() => setIssued(null)}
                            >
                                Done
                            </button>
                        </div>
                    </div>
                )}

                {loading ? (
                    <div data-testid="connected-apps-loading" style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
                        Loading…
                    </div>
                ) : keys.length === 0 ? (
                    <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
                        No connected apps yet.
                    </p>
                ) : (
                    <ul style={{ listStyle: 'none', padding: 0, margin: '0 0 12px' }}>
                        {keys.map(key => (
                            <li
                                key={key.id}
                                data-testid="api-key-row"
                                style={{
                                    display: 'flex', justifyContent: 'space-between',
                                    alignItems: 'center', gap: 12, padding: '8px 0',
                                    borderBottom: '1px solid var(--border)',
                                }}
                            >
                                <div style={{ minWidth: 0 }}>
                                    <div style={{ fontWeight: 600, overflowWrap: 'anywhere' }}>{key.name}</div>
                                    <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem' }}>
                                        <code>{`${key.key_prefix}…`}</code>
                                        {' · '}Created {formatDate(key.created_at)}
                                        {' · '}Last used{' '}
                                        {key.last_used_at ? formatDateTime(key.last_used_at) : 'Never'}
                                        {' · '}{expiryLabel(key.expires_at)}
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    className="btn btn-danger"
                                    style={{ padding: '2px 8px', fontSize: '0.8rem' }}
                                    onClick={() => handleRevoke(key)}
                                >
                                    Revoke
                                </button>
                            </li>
                        ))}
                    </ul>
                )}

                {!creating && (
                    <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => { setCreating(true); setError('') }}
                    >
                        Connect an app
                    </button>
                )}

                {creating && (
                    <form onSubmit={handleCreate}>
                        <div className="form-group">
                            <label htmlFor="api-key-name">App name</label>
                            <input
                                id="api-key-name"
                                type="text"
                                className="form-input"
                                autoComplete="off"
                                maxLength={NAME_MAX_LENGTH}
                                placeholder="Music Assistant"
                                value={name}
                                onChange={e => setName(e.target.value)}
                            />
                        </div>
                        <div className="form-group">
                            <label htmlFor="api-key-expiry">Expires after</label>
                            <select
                                id="api-key-expiry"
                                className="form-input"
                                value={expiry}
                                onChange={e => setExpiry(e.target.value)}
                            >
                                {EXPIRY_CHOICES.map(choice => (
                                    <option key={choice.value} value={choice.value}>
                                        {choice.label}
                                    </option>
                                ))}
                            </select>
                            <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem', marginTop: 4 }}>
                                When a key expires the app stops working until you give it a new one.
                            </div>
                        </div>
                        <div className="form-group">
                            <label htmlFor="api-key-password">Your password</label>
                            <input
                                id="api-key-password"
                                type="password"
                                className="form-input"
                                autoComplete="current-password"
                                value={password}
                                onChange={e => setPassword(e.target.value)}
                            />
                            <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem', marginTop: 4 }}>
                                A key keeps working after you sign out of this device, so
                                making one needs your password.
                            </div>
                        </div>
                        <div style={{ display: 'flex', gap: 8 }}>
                            <button type="submit" className="btn btn-primary" disabled={!trimmed || !password || busy}>
                                {busy ? 'Creating…' : 'Create key'}
                            </button>
                            <button
                                type="button"
                                className="btn btn-secondary"
                                disabled={busy}
                                onClick={() => { setCreating(false); setName(''); setPassword(''); setExpiry(DEFAULT_EXPIRY) }}
                            >
                                Cancel
                            </button>
                        </div>
                    </form>
                )}
            </div>
        </>
    )
}
