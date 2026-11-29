/**
 * "Play on speaker" through Music Assistant.
 *
 * Every call goes to Tandem's server, which talks to Music Assistant for us:
 * MA is plain HTTP on the LAN, this app is HTTPS, and MA's token stays on the
 * server. Failures throw an Error whose message is the server's stable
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

/** Admin: check a Music Assistant URL and token from the server. */
export async function testMusicAssistantConnection(url, token = '') {
    if (!url) throw new Error('URL is required');
    // POST with a body: the token is long-lived and a URL lands in the access log (issue #284).
    const resp = await fetchWithAuth(`${API_BASE}/settings/test-music-assistant`, {
        method: 'POST',
        body: JSON.stringify({ url, token }),
    });
    return jsonOrThrow(resp, `HTTP ${resp.status}`);
}

const SPEAKER_ERRORS = {
    speakers_not_configured: 'Speakers are not set up on this server.',
    speaker_unreachable: 'Could not reach Music Assistant. Check that it is running.',
    speaker_auth_failed: 'Music Assistant refused the server’s token. Ask your admin to check it.',
    speaker_url_rejected: 'The Music Assistant address is not allowed. Ask your admin to check it.',
    speaker_provider_missing: 'Music Assistant has no Tandem provider installed yet.',
    speaker_provider_unavailable: 'Your Tandem provider in Music Assistant is not available right now.',
    speaker_account_not_linked:
        'Music Assistant has no Tandem provider linked to your account yet. Add one with your own '
        + 'API key, then either play a Tandem book from Music Assistant once or rename the provider '
        + 'to “Tandem [your username]”.',
    speaker_not_found: 'That speaker is no longer in Music Assistant.',
    speaker_unavailable: 'That speaker is not available right now.',
    speaker_not_playing_yours: 'That speaker is playing something else now.',
    speaker_error: 'Music Assistant could not do that.',
};

/** Words for a speaker failure, from the server's stable `detail` code. */
export function speakerErrorMessage(err) {
    return SPEAKER_ERRORS[err?.message] || 'Could not play on the speaker. Try again.';
}
