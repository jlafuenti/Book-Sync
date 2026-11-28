import { useEffect, useState } from 'react'
import { getSettings, testMusicAssistantConnection, updateSettings } from '../api'
import '../pages/SystemPage.css'

const SECRET_PLACEHOLDER = '********'

/**
 * The Music Assistant connection, for "Play on speaker" in the web player.
 *
 * Kept like the Audiobookshelf connection: the URL is a setting, the token is
 * stored encrypted on the server and comes back masked, and saving or testing
 * the mask means "the token already on file". The server is the only thing
 * that talks to Music Assistant, so a LAN address is expected here.
 */
export default function MusicAssistantSettings() {
    const [enabled, setEnabled] = useState(false)
    const [url, setUrl] = useState('')
    const [token, setToken] = useState('')
    const [saving, setSaving] = useState(false)
    const [msg, setMsg] = useState(null)
    const [testing, setTesting] = useState(false)
    const [testResult, setTestResult] = useState(null)

    useEffect(() => {
        let cancelled = false
        getSettings()
            .then((s) => {
                if (cancelled) return
                setEnabled(s.music_assistant_enabled === true)
                setUrl(s.music_assistant_url || '')
                setToken(s.music_assistant_token || '')
            })
            .catch(() => {})
        return () => { cancelled = true }
    }, [])

    const save = async () => {
        setSaving(true); setMsg(null)
        try {
            await updateSettings({
                music_assistant_enabled: enabled,
                music_assistant_url: url,
                music_assistant_token: token,
            })
            setMsg({ type: 'success', text: 'Saved' })
        } catch (err) {
            setMsg({ type: 'error', text: err.message || 'Failed to save' })
        } finally {
            setSaving(false)
        }
    }

    const test = async () => {
        if (!url) { setTestResult('Enter the URL first.'); return }
        setTesting(true); setTestResult(null)
        try {
            const r = await testMusicAssistantConnection(url, token === SECRET_PLACEHOLDER ? '' : token)
            const players = `${r.player_count} player${r.player_count === 1 ? '' : 's'}`
            const provider = r.tandem_provider_count > 0
                ? `${r.tandem_provider_count} Tandem provider${r.tandem_provider_count === 1 ? '' : 's'}`
                : 'no Tandem provider yet — install it in Music Assistant before anyone can play'
            setTestResult(`✅ Connected to Music Assistant ${r.server_version || ''}: ${players}, ${provider}.`)
        } catch (err) {
            setTestResult(`❌ ${err.message}`)
        } finally {
            setTesting(false)
        }
    }

    return (
        <>
            <p className="system-card-desc">
                Lets the web player hand an audiobook to a speaker that Music Assistant plays to. Music
                Assistant needs the Tandem provider, set up with each person&apos;s own API key.
            </p>
            <div className="system-form-toggle">
                <input type="checkbox" id="maEnabledToggle" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
                <div>
                    <label htmlFor="maEnabledToggle" className="system-form-toggle-label">Enable Play on speaker</label>
                    <p className="system-form-toggle-hint">Shows a speaker button in the player.</p>
                </div>
            </div>
            {enabled && (
                <div className="system-form-indent">
                    <div className="system-form-row">
                        <label className="system-form-label" htmlFor="maUrl">Music Assistant URL</label>
                        <input id="maUrl" type="text" className="input" value={url} onChange={e => setUrl(e.target.value)}
                            placeholder="http://music-assistant:8095" style={{ maxWidth: 360, width: '100%' }} />
                        <p className="system-form-hint">Internal Docker hostname or LAN address, as the Tandem server reaches it.</p>
                    </div>
                    <div className="system-form-row">
                        <label className="system-form-label" htmlFor="maToken">Music Assistant token</label>
                        <div className="system-form-inline">
                            <input id="maToken" type="password" className="input" value={token} onChange={e => setToken(e.target.value)}
                                placeholder="A long-lived token from your Music Assistant profile" style={{ flex: '1 1 240px' }} />
                            <button className="btn btn-secondary" onClick={test} disabled={testing} style={{ whiteSpace: 'nowrap' }}>
                                {testing ? 'Testing…' : 'Test Connection'}
                            </button>
                        </div>
                        {testResult && <p className="system-form-hint" style={{ marginTop: 6 }}>{testResult}</p>}
                    </div>
                </div>
            )}
            {msg && <div className={`alert alert-${msg.type}`} style={{ marginBottom: 12 }}>{msg.text}</div>}
            <button className="btn btn-primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </>
    )
}
