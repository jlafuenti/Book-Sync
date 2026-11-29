import React, { useState } from 'react'
import { Link } from 'react-router-dom'
import { deleteAccount } from '../api'
import ChangePasswordForm from '../components/ChangePasswordForm'
import ConnectedApps from '../components/ConnectedApps'
import SpeakerConnection from '../components/SpeakerConnection'
import { COMMUNITY_DISCORD_URL } from '../lib/community'
import { isDemoUser } from '../roles'
import { useTourAnchor, useTourScreen, TourAnchors, TourScreens } from '../tour/anchors'
import { useTour } from '../tour/TourContext'

const CONFIRM_WORD = 'DELETE'

export const CHANGE_PASSWORD_CONFIRM =
    'Change your password and sign out on every device?\n\n' +
    'This ends every session on this account, this browser included, so you ' +
    'will sign in again with the new password.\n\n' +
    'A device that is signed out cannot push reading positions it has not synced ' +
    'yet; they stay on that device until it signs in again.'

/**
 * Account settings, and the web half of self-service deletion (issue #146).
 *
 * Play requires both an in-app path and a public web link for any app that
 * offers account creation; the Android app has the first, this page and
 * `/account-deletion` are its web counterparts. The same account, so the same
 * control.
 *
 * Two gates before the request goes out. The password is the server's — it is
 * re-verified there, so a tab left open on a shared machine is not enough on its
 * own. Typing the word is this page's, and it is here because the alternative is
 * a single button in a settings list that destroys an account on one click.
 */
export default function AccountPage({ user, onAccountDeleted, onPasswordChanged }) {
    // Issue #962: collapsed like the deletion form, and remounted on Cancel so
    // nothing typed survives being put away.
    const [changingPassword, setChangingPassword] = useState(false)
    const [open, setOpen] = useState(false)
    const [password, setPassword] = useState('')
    const [confirm, setConfirm] = useState('')
    const [error, setError] = useState('')
    const [busy, setBusy] = useState(false)
    const { replay } = useTour()
    const replayAnchorRef = useTourAnchor(TourAnchors.AccountReplayTour)
    // Nothing on this page loads asynchronously — settled the moment it
    // mounts (issue #598 Track B).
    useTourScreen(TourScreens.Account, true)

    const ready = password.length > 0 && confirm === CONFIRM_WORD && !busy
    // Issue #963: the shared account on a public demo server. Its password is
    // published, so the server refuses every change to the account itself;
    // offering the controls would only hand each visitor a 403.
    const isDemo = isDemoUser(user)

    const handleDelete = async () => {
        if (!ready) return
        setBusy(true)
        setError('')
        try {
            await deleteAccount(password)
            // The tokens are already cleared by the API call; dropping the user
            // unmounts to the login form through React rather than a reload.
            onAccountDeleted?.()
        } catch (err) {
            // 403 (wrong password) and 409 (last active superadmin) need
            // completely different things from the user, and only the server's
            // sentence tells them apart.
            setError(err.message)
            setBusy(false)
        }
    }

    return (
        <div className="page-content">
            <div className="page-header">
                <h2>Account</h2>
            </div>

            <div className="card" style={{ padding: 16, marginBottom: 24 }}>
                <div style={{ fontWeight: 600 }}>{user?.username}</div>
                <div style={{ color: 'var(--text-muted)', fontSize: '0.9rem' }}>
                    {user?.email}
                </div>
                <div style={{ color: 'var(--text-muted)', fontSize: '0.85rem', marginTop: 4 }}>
                    Role: {user?.role || 'user'}
                </div>
            </div>

            {isDemo && (
                <div
                    className="card"
                    data-testid="demo-account-note"
                    style={{ padding: 16, marginBottom: 24 }}
                >
                    <p style={{ fontSize: '0.9rem', margin: 0 }}>
                        This is a shared demo account, so its password and other account
                        settings cannot be changed, and it cannot be deleted. Reading and
                        listening work as usual.
                    </p>
                </div>
            )}

            {!isDemo && (<>
                {/* Issue #962: the web had no voluntary change-password form; only the
                    forced-reset screen did. Same endpoint and rules as Android's
                    Account -> Change password. */}
                <h2 style={{ fontSize: '1rem' }}>Password</h2>
                <div className="card" style={{ padding: 16, marginBottom: 24 }}>
                    <p style={{ fontSize: '0.9rem', marginTop: 0, marginBottom: 12 }}>
                        Changing your password signs you out on every device, this one included.
                        Sign in again with the new password afterwards.
                    </p>
                    {!changingPassword && (
                        <button
                            className="btn btn-secondary"
                            onClick={() => setChangingPassword(true)}
                        >
                            Change password
                        </button>
                    )}
                    {changingPassword && (
                        <ChangePasswordForm
                            idPrefix="account"
                            submitLabel="Change password and sign out"
                            confirmMessage={CHANGE_PASSWORD_CONFIRM}
                            onChanged={() => onPasswordChanged?.()}
                        >
                            <button
                                type="button"
                                className="btn btn-secondary"
                                onClick={() => setChangingPassword(false)}
                            >
                                Cancel
                            </button>
                        </ChangePasswordForm>
                    )}
                </div>

                {/* Play on speaker, per person: their own switch and Music Assistant
                    token. Renders nothing unless an admin made it available. */}
                <SpeakerConnection user={user} />

                {/* Issue #966: API keys for a headless client such as Music Assistant. */}
                <ConnectedApps user={user} />
            </>)}

            {/* Issue #714: the community Discord, also on the Android Account screen. */}
            <h2 style={{ fontSize: '1rem' }}>Community</h2>
            <div className="card" style={{ padding: 16, marginBottom: 24 }}>
                <p style={{ fontSize: '0.9rem', marginTop: 0 }}>
                    Ask questions, report bugs and suggest features on the Tandem Discord.
                </p>
                <a
                    className="btn btn-secondary"
                    href={COMMUNITY_DISCORD_URL}
                    target="_blank"
                    rel="noopener noreferrer"
                >
                    Join the community on Discord
                </a>
            </div>

            {/* Issue #598: the walkthrough is offered once (TourProvider), but a
                new admin, or anyone who dismissed it, needs a way back in. */}
            <h2 style={{ fontSize: '1rem' }}>Help</h2>
            <div className="card" style={{ padding: 16, marginBottom: 24 }}>
                <div
                    ref={replayAnchorRef}
                    style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}
                >
                    <div>
                        <div style={{ fontWeight: 600 }}>Replay the walkthrough</div>
                        <div style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
                            About five minutes, on your own library.
                        </div>
                    </div>
                    <button className="btn btn-secondary" onClick={replay}>
                        Replay
                    </button>
                </div>
            </div>

            {!isDemo && (<>
                <h2 style={{ fontSize: '1rem', color: 'var(--error)' }}>
                    Danger zone
                </h2>
                <div className="card" style={{ padding: 16 }}>
                    <p style={{ fontSize: '0.9rem', marginTop: 0 }}>
                        Permanently delete your account, bookmarks and reading positions from
                        this server. The books themselves belong to whoever runs the server
                        and are not affected.
                    </p>

                    {!open && (
                        <button
                            className="btn btn-danger"
                            onClick={() => setOpen(true)}
                        >
                            Delete account
                        </button>
                    )}

                    {open && (
                        <div>
                            <div className="form-group">
                                <label htmlFor="delete-password">Current password</label>
                                <input
                                    id="delete-password"
                                    type="password"
                                    className="form-input"
                                    autoComplete="current-password"
                                    value={password}
                                    onChange={e => { setPassword(e.target.value); setError('') }}
                                />
                            </div>
                            <div className="form-group">
                                <label htmlFor="delete-confirm">
                                    Type {CONFIRM_WORD} to confirm
                                </label>
                                <input
                                    id="delete-confirm"
                                    type="text"
                                    className="form-input"
                                    autoComplete="off"
                                    value={confirm}
                                    onChange={e => setConfirm(e.target.value)}
                                />
                            </div>

                            {error && <div className="alert alert-error">{error}</div>}

                            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                                <button
                                    className="btn btn-danger"
                                    data-testid="confirm-delete-account"
                                    disabled={!ready}
                                    onClick={handleDelete}
                                >
                                    {busy ? 'Deleting…' : 'Delete account permanently'}
                                </button>
                                <button
                                    className="btn btn-secondary"
                                    disabled={busy}
                                    onClick={() => {
                                        setOpen(false)
                                        setPassword('')
                                        setConfirm('')
                                        setError('')
                                    }}
                                >
                                    Cancel
                                </button>
                            </div>

                            <p style={{ marginTop: 12, fontSize: '0.85rem' }}>
                                <Link to="/account-deletion">
                                    How account deletion works
                                </Link>
                            </p>
                        </div>
                    )}
                </div>
            </>)}
        </div>
    )
}
