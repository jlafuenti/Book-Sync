package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.repository.SpeakerResult

/**
 * The words for "Play on Music Assistant speakers" (issue #966), kept word for
 * word with `web/src/api/speakers.js` (`SPEAKER_ERRORS`) and
 * `web/src/components/SpeakerConnection.jsx`, so a person reads the same
 * sentence on either client. Pure, so `SpeakerMessagesTest` pins them.
 */

private val SPEAKER_ERRORS = mapOf(
    "speakers_not_configured" to "Music Assistant speakers are not set up on this server.",
    "speaker_unreachable" to "Could not reach Music Assistant. Check that it is running.",
    "speaker_auth_failed" to
        "Music Assistant refused your Music Assistant token. Connect a new one on your Account page.",
    "speaker_not_connected" to
        "Your Music Assistant account is not connected any more. Connect it again on your Account page.",
    "speaker_disabled" to
        "Play on Music Assistant speakers is switched off for your account. Turn it on from your Account page.",
    "speaker_url_rejected" to "The Music Assistant address is not allowed. Ask your admin to check it.",
    "speaker_provider_missing" to "Music Assistant has no Tandem provider installed yet.",
    "speaker_provider_unavailable" to "Your Tandem provider in Music Assistant is not available right now.",
    "speaker_account_not_linked" to
        "Music Assistant has no Tandem provider linked to your account yet. Add one with your own " +
        "API key (Music Assistant: Settings → Music sources), then either play a Tandem book from " +
        "Music Assistant for about a minute or name the provider “Tandem yourusername”.",
    "speaker_not_found" to "That speaker is no longer in Music Assistant.",
    "speaker_unavailable" to "That speaker is not available right now.",
    "speaker_not_playing_yours" to "That speaker is playing something else now.",
    "speaker_error" to "Music Assistant could not do that.",
)

private const val SPEAKER_FALLBACK = "Could not play on the Music Assistant speaker. Try again."

/** Shown in the player when Tandem's server could not be reached: speakers need the phone online. */
const val SPEAKER_OFFLINE_MESSAGE =
    "Could not reach your Tandem server. Playing on a speaker needs a connection."

/** Shown on the Account screen when Tandem's server could not be reached. */
const val SPEAKER_ACCOUNT_OFFLINE_MESSAGE = "Could not reach your Tandem server. Check your connection."

/** Words for a stable `detail` code; the generic line for anything else. */
fun speakerErrorMessage(code: String?): String = SPEAKER_ERRORS[code] ?: SPEAKER_FALLBACK

/** Words for a failed player call (list, play, poll, transport). */
fun speakerFailureMessage(failure: SpeakerResult.Failed): String =
    if (failure.offline) SPEAKER_OFFLINE_MESSAGE else speakerErrorMessage(failure.detail)

/**
 * Words for a failed Account-screen call. A known code gets its words; the
 * connect/check routes answer a refused token or an unreachable Music Assistant
 * with a sentence of their own, which is shown as it is.
 */
fun speakerAccountMessage(failure: SpeakerResult.Failed): String = when {
    failure.offline -> SPEAKER_ACCOUNT_OFFLINE_MESSAGE
    failure.detail != null -> SPEAKER_ERRORS[failure.detail] ?: failure.detail
    else -> SPEAKER_ERRORS.getValue("speaker_error")
}

private fun plural(n: Int, word: String) = "$n $word${if (n == 1) "" else "s"}"

/**
 * The connection facts after a connect or check: a success line. "Your Tandem
 * provider is linked." is added only when it is, because a token that works
 * with nothing linked still cannot play — that is [speakerLinkWarning]'s job.
 */
fun speakerConnectionFacts(result: SpeakerConnectionResult): String {
    val version = result.server_version?.takeIf { it.isNotBlank() }?.let { " $it" }.orEmpty()
    val facts = "Connected to Music Assistant$version: ${plural(result.player_count, "player")}, " +
        "${plural(result.tandem_provider_count, "Tandem provider")}."
    return if (result.linked) "$facts Your Tandem provider is linked." else facts
}

/** The Account screen's words around the token, which depend on whether one is saved. */
data class SpeakerTokenCopy(
    val status: String,
    val help: String,
    val fieldLabel: String,
    val submitLabel: String,
)

/**
 * A token connected on the web is the same token the app uses: it is stored
 * on the server, per person. So when one is saved, say so plainly, so nobody
 * thinks the app needs its own.
 */
fun speakerTokenCopy(connected: Boolean): SpeakerTokenCopy = if (connected) {
    SpeakerTokenCopy(
        status = "Connected. A Music Assistant token is saved.",
        help = "Your token is saved on your Tandem server, so it works on the web and in this app. " +
            "You do not need to enter it again. Replace it only if you made a new one in Music Assistant.",
        fieldLabel = "New Music Assistant token",
        submitLabel = "Replace",
    )
} else {
    SpeakerTokenCopy(
        status = "Not connected. No Music Assistant token is saved.",
        help = "In Music Assistant, open your profile and create a long-lived token, then paste " +
            "it here. Music Assistant also needs the Tandem provider set up with an API key " +
            "of yours, from Connected apps on your Account page on the web.",
        fieldLabel = "Music Assistant token",
        submitLabel = "Connect",
    )
}

/** The caution shown under the facts when no Tandem provider could be tied to this person. */
data class SpeakerLinkWarning(val title: String, val body: String?, val where: String)

/** The caution, or null when the provider is linked. */
fun speakerLinkWarning(result: SpeakerConnectionResult, username: String?): SpeakerLinkWarning? {
    if (result.linked) return null
    val where = "The Tandem provider is in Music Assistant under Settings → Music sources, not under " +
        "Player providers."
    return if (result.link_code == "speaker_account_not_linked") {
        SpeakerLinkWarning(
            title = "No Tandem provider is linked to your account yet.",
            body = "Either play a Tandem book from Music Assistant for about a minute, or name your Tandem " +
                "provider “Tandem ${username?.takeIf { it.isNotBlank() } ?: "yourusername"}”.",
            where = where,
        )
    } else {
        SpeakerLinkWarning(title = speakerErrorMessage(result.link_code), body = null, where = where)
    }
}
