import { useEffect, useState } from 'react'
import { getSettings, testMusicAssistantConnection, updateSettings } from '../api'
import '../pages/SystemPage.css'

/**
 * The admin's part of "Play on Music Assistant speakers": whether it exists on this server, and
 * Music Assistant's address as the Tandem server reaches it.
 *
 * There is no token here. Each person connects their own Music Assistant
 * account from their Account page, so speakers are driven as that person and
 * nobody borrows the household's identity. The address stays admin-only on
 * purpose: the server reaches it with private LAN addresses allowed, which is
 * sound only while an admin chose it.
 */
export default function MusicAssistantSettings() {
    const [enabled, setEnabled] = useState(false)
    const [url, setUrl] = useState('')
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
            const r = await testMusicAssistantConnection(url)
            setTestResult(`✅ Music Assistant ${r.server_version || ''} answers at this address.`)
        } catch (err) {
            setTestResult(`❌ ${err.message}`)
        } finally {
            setTesting(false)
        }
    }

    return (
        <>
            <p className="system-card-desc">
                Lets the web player hand an audiobook to a speaker that Music Assistant plays to. Each
                person connects their own Music Assistant account from their Account page.
            </p>
            <div className="system-form-toggle">
                <input type="checkbox" id="maEnabledToggle" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
                <div>
                    <label htmlFor="maEnabledToggle" className="system-form-toggle-label">Enable Play on Music Assistant speakers</label>
                    <p className="system-form-toggle-hint">People can then turn it on for themselves on their Account page.</p>
                </div>
            </div>
            {enabled && (
                <div className="system-form-indent">
                    <div className="system-form-row">
                        <label className="system-form-label" htmlFor="maUrl">Music Assistant URL</label>
                        <div className="system-form-inline">
                            <input id="maUrl" type="text" className="input" value={url} onChange={e => setUrl(e.target.value)}
                                placeholder="http://music-assistant:8095" style={{ flex: '1 1 240px', maxWidth: 360 }} />
                            <button className="btn btn-secondary" onClick={test} disabled={testing} style={{ whiteSpace: 'nowrap' }}>
                                {testing ? 'Testing…' : 'Test address'}
                            </button>
                        </div>
                        <p className="system-form-hint">Internal Docker hostname or LAN address, as the Tandem server reaches it.</p>
                        {testResult && <p className="system-form-hint" style={{ marginTop: 6 }}>{testResult}</p>}
                    </div>
                </div>
            )}
            {msg && <div className={`alert alert-${msg.type}`} style={{ marginBottom: 12 }}>{msg.text}</div>}
            <button className="btn btn-primary" onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </>
    )
}
