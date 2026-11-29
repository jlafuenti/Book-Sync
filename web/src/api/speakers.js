/**
 * "Play on Music Assistant speakers".
 *
 * Every call goes to Tandem's server, which talks to Music Assistant for us:
 * MA is plain HTTP on the LAN, this app is HTTPS, and MA's token stays on the
 * server. The token is each person's own, saved through `connectSpeakers`
 * from the Account page; the server never sends it back. Failures throw an Error whose message is the server's stable
 * `detail` code (`speaker_account_not_linked`, ...); `speakerErrorMessage`
 * turns one into words.
 */

import { API_BASE, fetchWithAuth, jsonOrThrow } from './http';

const base = (playerId) => `${API_BASE}/speakers/${encodeURIComponent(playerId)}`;

/** `{configured, players: [{id, name, available, state, volume, kind}]}`. */
export async function getSpeakers() {
    const resp = await fetchWithAuth(`${API_BASE}/speakers`);
    return jsonOrThrow(resp, 'speaker_error');
}

/** Start an audiobook on a speaker, from the server's saved position. */
export async function playOnSpeaker(playerId, audiobookId) {
    const resp = await fetchWithAuth(`${base(playerId)}/play`, {
        method: 'POST',
        body: JSON.stringify({ audiobook_id: audiobookId }),
    });
    return jsonOrThrow(resp, 'speaker_error');
}

/** `{state, position_s, position_updated_at, duration_s, audiobook_id, title, volume}`. */
export async function getSpeakerState(playerId) {
    const resp = await fetchWithAuth(`${base(playerId)}/state`);
    return jsonOrThrow(resp, 'speaker_error');
}

/** action: pause | resume | stop | seek ({position_s}) | volume ({volume}). */
export async function speakerCommand(playerId, action, args = {}) {
    const resp = await fetchWithAuth(`${base(playerId)}/command`, {
        method: 'POST',
        body: JSON.stringify({ action, ...args }),
    });
    return jsonOrThrow(resp, 'speaker_error');
}

/** Admin: check that a Music Assistant address answers (no token involved). */
export async function testMusicAssistantConnection(url) {
    if (!url) throw new Error('URL is required');
    const resp = await fetchWithAuth(`${API_BASE}/settings/test-music-assistant`, {
        method: 'POST',
        body: JSON.stringify({ url }),
    });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

const CONNECTION = `${API_BASE}/speakers/connection`;

/** `{available, enabled, connected}` for the signed-in person. No Music Assistant call. */
export async function getSpeakerConnection() {
    const resp = await fetchWithAuth(CONNECTION);
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

/**
 * Save this person's own Music Assistant token; the server checks it first.
 * Resolves to the status plus what the check found; rejects with the server's
 * reason when the token is refused (nothing is stored then).
 */
export async function connectSpeakers(token) {
    // PUT with a body: the token is long-lived and a URL lands in the access log (issue #284).
    const resp = await fetchWithAuth(CONNECTION, {
        method: 'PUT',
        body: JSON.stringify({ token }),
    });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

/**
 * Run the connect check again with the token already on file: the same answer
 * as `connectSpeakers`, with nothing pasted and nothing stored. Rejects with the
 * server's reason when Music Assistant now refuses that token.
 */
export async function checkSpeakerConnection() {
    const resp = await fetchWithAuth(`${CONNECTION}/check`, { method: 'POST' });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

/** Switch Play on Music Assistant speakers on or off for this person; the token is kept either way. */
export async function setSpeakersEnabled(enabled) {
    const resp = await fetchWithAuth(CONNECTION, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: !!enabled }),
    });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

/** Forget this person's Music Assistant token. */
export async function disconnectSpeakers() {
    const resp = await fetchWithAuth(CONNECTION, { method: 'DELETE' });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

const SPEAKER_ERRORS = {
    speakers_not_configured: 'Music Assistant speakers are not set up on this server.',
    speaker_unreachable: 'Could not reach Music Assistant. Check that it is running.',
    speaker_auth_failed:
        'Music Assistant refused your Music Assistant token. Connect a new one on your Account page.',
    speaker_not_connected:
        'Your Music Assistant account is not connected any more. Connect it again on your Account page.',
    speaker_disabled:
        'Play on Music Assistant speakers is switched off for your account. Turn it on from your Account page.',
    speaker_url_rejected: 'The Music Assistant address is not allowed. Ask your admin to check it.',
    speaker_provider_missing: 'Music Assistant has no Tandem provider installed yet.',
    speaker_provider_unavailable: 'Your Tandem provider in Music Assistant is not available right now.',
    speaker_account_not_linked:
        'Music Assistant has no Tandem provider linked to your account yet. Add one with your own '
        + 'API key (Music Assistant: Settings → Music sources), then either play a Tandem book from '
        + 'Music Assistant for about a minute or name the provider “Tandem yourusername”.',
    speaker_not_found: 'That speaker is no longer in Music Assistant.',
    speaker_unavailable: 'That speaker is not available right now.',
    speaker_not_playing_yours: 'That speaker is playing something else now.',
    speaker_error: 'Music Assistant could not do that.',
};

/** Words for a speaker failure, from the server's stable `detail` code. */
export function speakerErrorMessage(err) {
    return SPEAKER_ERRORS[err?.message] || 'Could not play on the Music Assistant speaker. Try again.';
}
