package com.booksync.player.speaker

import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.repository.SpeakerResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The words for "Play on Music Assistant speakers", which mirror
 * `web/src/api/speakers.js` (`speakerErrorMessage`) and
 * `web/src/components/SpeakerConnection.jsx` so both clients say the same thing.
 */
class SpeakerMessagesTest {

    @Test
    fun `every stable code the server sends has words of its own`() {
        val codes = listOf(
            "speakers_not_configured", "speaker_unreachable", "speaker_auth_failed",
            "speaker_not_connected", "speaker_disabled", "speaker_url_rejected",
            "speaker_provider_missing", "speaker_provider_unavailable", "speaker_account_not_linked",
            "speaker_not_found", "speaker_unavailable", "speaker_not_playing_yours", "speaker_error",
        )
        val fallback = speakerErrorMessage(null)
        for (code in codes) {
            val words = speakerErrorMessage(code)
            assertTrue(code, words != fallback && !words.contains("_"))
        }
    }

    @Test
    fun `a few, word for word with the web`() {
        assertEquals(
            "That speaker is playing something else now.",
            speakerErrorMessage("speaker_not_playing_yours"),
        )
        assertEquals(
            "Music Assistant refused your Music Assistant token. Connect a new one on your Account page.",
            speakerErrorMessage("speaker_auth_failed"),
        )
        assertEquals(
            "Could not play on the Music Assistant speaker. Try again.",
            speakerErrorMessage("something_new"),
        )
    }

    @Test
    fun `the player says offline when the server was not reached`() {
        assertEquals(SPEAKER_OFFLINE_MESSAGE, speakerFailureMessage(SpeakerResult.Failed(null, null)))
        assertEquals(
            "That speaker is not available right now.",
            speakerFailureMessage(SpeakerResult.Failed("speaker_unavailable", 409)),
        )
        // A sentence (not a code) from the server is not shown in the player:
        // the generic line is, like the web.
        assertEquals(
            speakerErrorMessage(null),
            speakerFailureMessage(SpeakerResult.Failed("Audiobook not found", 404)),
        )
    }

    @Test
    fun `the Account page shows the server's own sentence when it is not a code`() {
        assertEquals(
            "Music Assistant refused the token. Create a long-lived token in your Music Assistant profile.",
            speakerAccountMessage(SpeakerResult.Failed(
                "Music Assistant refused the token. Create a long-lived token in your Music Assistant profile.", 400,
            )),
        )
        assertEquals(
            "Play on Music Assistant speakers is switched off for your account. Turn it on from your Account page.",
            speakerAccountMessage(SpeakerResult.Failed("speaker_disabled", 409)),
        )
        assertEquals(SPEAKER_ACCOUNT_OFFLINE_MESSAGE, speakerAccountMessage(SpeakerResult.Failed(null, null)))
        assertEquals("Music Assistant could not do that.", speakerAccountMessage(SpeakerResult.Failed(null, 500)))
    }

    // ---- what a connect / check found -------------------------------------

    private fun result(
        linked: Boolean = true,
        linkCode: String? = null,
        version: String? = "2.10.0",
        players: Int = 3,
        providers: Int = 1,
    ) = SpeakerConnectionResult(
        available = true, enabled = true, connected = true,
        server_version = version, player_count = players, tandem_provider_count = providers,
        linked = linked, link_code = linkCode,
    )

    @Test
    fun `a linked result is a plain success`() {
        assertEquals(
            "Connected to Music Assistant 2.10.0: 3 players, 1 Tandem provider. Your Tandem provider is linked.",
            speakerConnectionFacts(result()),
        )
        assertNull(speakerLinkWarning(result(), "alice"))
    }

    @Test
    fun `counts are singular and plural, and a missing version is left out`() {
        assertEquals(
            "Connected to Music Assistant: 1 player, 2 Tandem providers. Your Tandem provider is linked.",
            speakerConnectionFacts(result(version = null, players = 1, providers = 2)),
        )
    }

    @Test
    fun `a token with nothing linked is a caution with the fix, not a success`() {
        val r = result(linked = false, linkCode = "speaker_account_not_linked")
        assertEquals("Connected to Music Assistant 2.10.0: 3 players, 1 Tandem provider.", speakerConnectionFacts(r))

        val warning = speakerLinkWarning(r, "alice")!!
        assertEquals("No Tandem provider is linked to your account yet.", warning.title)
        assertEquals(
            "Either play a Tandem book from Music Assistant for about a minute, or name your Tandem provider " +
                "“Tandem alice”.",
            warning.body,
        )
        assertEquals(
            "The Tandem provider is in Music Assistant under Settings → Music sources, not under Player providers.",
            warning.where,
        )
        assertTrue(speakerLinkWarning(r, null)!!.body!!.contains("“Tandem yourusername”"))
    }

    @Test
    fun `any other link problem is named by its code's words`() {
        val warning = speakerLinkWarning(result(linked = false, linkCode = "speaker_provider_missing"), "alice")!!
        assertEquals("Music Assistant has no Tandem provider installed yet.", warning.title)
        assertNull(warning.body)
    }

    @Test
    fun `a saved token is said out loud, and replacing it is optional`() {
        val copy = speakerTokenCopy(connected = true)
        assertEquals("Connected. A Music Assistant token is saved.", copy.status)
        assertTrue(copy.help.contains("saved on your Tandem server"))
        assertTrue(copy.help.contains("You do not need to enter it again"))
        assertEquals("New Music Assistant token", copy.fieldLabel)
        assertEquals("Replace", copy.submitLabel)
    }

    @Test
    fun `without a token the field asks for one`() {
        val copy = speakerTokenCopy(connected = false)
        assertEquals("Not connected. No Music Assistant token is saved.", copy.status)
        assertTrue(copy.help.startsWith("In Music Assistant, open your profile and create a long-lived token"))
        assertEquals("Music Assistant token", copy.fieldLabel)
        assertEquals("Connect", copy.submitLabel)
    }
}
