package com.booksync.data.remote.dto

import kotlinx.serialization.Serializable

/**
 * "Play on Music Assistant speakers" (issue #966): the shapes of
 * `server/routers/speakers.py`. The phone never talks to Music Assistant; every
 * call goes to Tandem's server, which drives it with this person's own Music
 * Assistant token. docs/api.md, "Speakers (Music Assistant)".
 */

/** One entry of `GET /api/speakers`. */
@Serializable
data class SpeakerPlayerDto(
    val id: String,
    val name: String,
    val available: Boolean,
    val state: String,
    val volume: Int? = null,
    val kind: String = "",
)

/**
 * `GET /api/speakers`. `configured: false` (and no players) when the admin has
 * not set Music Assistant up, or this person has it switched off or has no
 * token: the picker says so instead of treating it as an error.
 */
@Serializable
data class SpeakerListResponse(
    val configured: Boolean,
    val players: List<SpeakerPlayerDto> = emptyList(),
)

/**
 * What a speaker is doing (`/state`, and the answer to `/play` and
 * `/command`). [audiobook_id], the position and the title are set only while
 * it plays a Tandem audiobook through *this person's* provider; otherwise null,
 * so nothing about someone else's listening is disclosed.
 */
@Serializable
data class SpeakerStateResponse(
    val state: String,
    val position_s: Double? = null,
    // Unix seconds at which Music Assistant sampled position_s.
    val position_updated_at: Double? = null,
    val duration_s: Double? = null,
    val audiobook_id: Int? = null,
    val title: String? = null,
    val volume: Int? = null,
)

/**
 * This person's side of the feature, `GET|PATCH|DELETE /api/speakers/connection`.
 * Never the token itself.
 */
@Serializable
data class SpeakerConnectionStatus(
    /** The admin enabled it and saved an address. */
    val available: Boolean = false,
    /** This person switched it on for their account (off by default). */
    val enabled: Boolean = false,
    /** This person has a Music Assistant token of their own on file. */
    val connected: Boolean = false,
) {
    /** All three: only then does the player offer speakers. */
    val offered: Boolean get() = available && enabled && connected
}

/** What connecting (`PUT`) or checking (`POST .../check`) a token found. */
@Serializable
data class SpeakerConnectionResult(
    val available: Boolean = false,
    val enabled: Boolean = false,
    val connected: Boolean = false,
    val server_version: String? = null,
    val player_count: Int = 0,
    val tandem_provider_count: Int = 0,
    /** Whether a Tandem provider could be tied to this person. */
    val linked: Boolean = false,
    /** When not [linked], the stable code play would refuse with. */
    val link_code: String? = null,
) {
    val status: SpeakerConnectionStatus get() = SpeakerConnectionStatus(available, enabled, connected)
}

/**
 * `PUT /api/speakers/connection`. The token travels in the body, never in a
 * URL (an access log keeps URLs), and is never stored or logged on the phone.
 */
@Serializable
data class SpeakerConnectRequest(val token: String) {
    // A data class would print the token; nothing should, even by accident.
    override fun toString(): String = "SpeakerConnectRequest(token=<redacted>)"
}

/** `PATCH /api/speakers/connection`. Off keeps the token on the server. */
@Serializable
data class SpeakerEnableRequest(val enabled: Boolean)

/** `POST /api/speakers/{player_id}/play`. */
@Serializable
data class SpeakerPlayRequest(val audiobook_id: Int)

/**
 * `POST /api/speakers/{player_id}/command`: `pause`, `resume`, `stop`,
 * `seek` (with [position_s]) or `volume` (with [volume], 0–100). The nulls are
 * left out of the request body (kotlinx omits defaults).
 */
@Serializable
data class SpeakerCommandRequest(
    val action: String,
    val position_s: Double? = null,
    val volume: Int? = null,
)
