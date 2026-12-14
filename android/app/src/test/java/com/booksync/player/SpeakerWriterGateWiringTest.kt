package com.booksync.player

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Source guards for "Play on Music Assistant speakers" (issue #966): while a
 * speaker has a book, the phone writes no position for it — no heartbeat, no
 * pause or seek write, no teardown flush. The Tandem provider in Music
 * Assistant is the only writer (docs/position-sync-contract.md, "Playing on a
 * speaker").
 *
 * `AudioPlayerService` and the Compose half of `PlayerScreen.kt` are excluded
 * from Kover (no emulator or Robolectric here), so — as with the heartbeat,
 * the seek flush and the pause ownership — the wiring is pinned by reading the
 * source. The gate itself is `SpeakerSession.suppressesWritesFor`, whose
 * behaviour `SpeakerSessionTest` covers.
 *
 * The approach that makes this checkable: every position write in the service
 * already funnels through one function, `saveCurrentPositionForAuto`, and every
 * write in the player view model through `saveBookmark`. So the gate is one
 * early return in each, and these tests assert both that it is there, ahead of
 * the writes, and that no write has appeared anywhere else.
 */
class SpeakerWriterGateWiringTest {

    private fun source(relativePath: String): String {
        var dir = File("").absoluteFile
        repeat(4) {
            val candidate = File(dir, "app/src/main/java/$relativePath")
            if (candidate.exists()) return candidate.readText()
            val direct = File(dir, "src/main/java/$relativePath")
            if (direct.exists()) return direct.readText()
            dir = dir.parentFile ?: return@repeat
        }
        throw AssertionError("Could not locate $relativePath from ${File("").absolutePath}")
    }

    /** Source with comment lines dropped, so a doc mentioning a call does not count as one. */
    private fun code(text: String): String =
        text.lines().filter { line ->
            val t = line.trim()
            !t.startsWith("//") && !t.startsWith("*") && !t.startsWith("/*")
        }.joinToString("\n")

    /** The body of the function whose declaration starts with [signature], braces matched. */
    private fun body(text: String, signature: String): String {
        val start = text.indexOf(signature)
        assertTrue("Could not find `$signature`", start >= 0)
        val open = text.indexOf('{', text.indexOf(')', start))
        var depth = 0
        for (i in open until text.length) {
            when (text[i]) {
                '{' -> depth++
                '}' -> if (--depth == 0) return text.substring(open, i + 1)
            }
        }
        throw AssertionError("Unbalanced braces after `$signature`")
    }

    private val playbackWrite = Regex("""repository\.savePlaybackPosition\w*\(""")

    private val service by lazy { code(source("com/booksync/player/AudioPlayerService.kt")) }
    private val playerScreen by lazy { code(source("com/booksync/ui/player/PlayerScreen.kt")) }
    private val app by lazy { code(source("com/booksync/BookSyncApp.kt")) }

    @Test
    fun `the service's one write path returns early while a speaker has the book`() {
        val save = body(service, "private fun saveCurrentPositionForAuto(")
        val gate = save.indexOf("speakerSession.suppressesWritesFor(mediaId)")
        assertTrue(
            "saveCurrentPositionForAuto must ask SpeakerSession.suppressesWritesFor(mediaId) — it is " +
                "the heartbeat, the 30-min tick, the pause/stop write, the seek flush, the natural end, " +
                "the Cast switch, the disconnect and onDestroy all at once.",
            gate >= 0,
        )
        val firstWrite = playbackWrite.find(save)?.range?.first ?: -1
        assertTrue("The gate must come before the first write", firstWrite > gate)
        assertTrue(
            "The gate must return before the history-log clock moves, too",
            save.indexOf("continuousPlaybackLog.onLogged") > gate,
        )
    }

    @Test
    fun `the service writes positions nowhere else`() {
        val save = body(service, "private fun saveCurrentPositionForAuto(")
        assertEquals(
            "Every playback write in AudioPlayerService must stay inside saveCurrentPositionForAuto, " +
                "behind the speaker gate. A new one elsewhere would write while a speaker plays.",
            playbackWrite.findAll(service).count(),
            playbackWrite.findAll(save).count(),
        )
    }

    @Test
    fun `the view model's teardown save is gated too`() {
        val save = body(playerScreen, "private fun saveBookmark(")
        val gate = save.indexOf("speakerSession.suppressesWritesFor(")
        assertTrue("PlayerViewModel.saveBookmark must ask the speaker gate", gate >= 0)
        assertTrue(
            "…before its first write",
            (playbackWrite.find(save)?.range?.first ?: -1) > gate,
        )
    }

    @Test
    fun `the view model writes only in saveBookmark and in the speaker hand-off`() {
        val save = body(playerScreen, "private fun saveBookmark(")
        val handOff = body(playerScreen, "private suspend fun flushForSpeakerHandOff(")
        assertEquals(
            "PlayerViewModel may write a position in exactly two places: saveBookmark (gated) and " +
                "the hand-off flush, which is the write the speaker resumes from.",
            playbackWrite.findAll(playerScreen).count(),
            playbackWrite.findAll(save).count() + playbackWrite.findAll(handOff).count(),
        )
        assertTrue(
            "The hand-off flush must wait for the write (the non-detached save), because Music " +
                "Assistant resumes from the server's copy.",
            Regex("""repository\.savePlaybackPosition(Standalone)?\(""").containsMatchIn(handOff),
        )
    }

    @Test
    fun `the service applies the way back without a seek flush`() {
        assertTrue(
            "AudioPlayerService must collect SpeakerSession.exits: it owns the phone's player, and the " +
                "way back has to land whether or not the player screen is open.",
            service.contains("speakerSession.exits.collect"),
        )
        val apply = body(service, "private fun applySpeakerExit(")
        val suppress = apply.indexOf("suppressNextSeekFlush = true")
        assertTrue(
            "The seek to the position the speaker reached is not a user seek: it must not be flushed " +
                "back to the server as this phone's.",
            suppress >= 0 && suppress < apply.indexOf(".seekTo("),
        )
    }

    @Test
    fun `the phone will not start a book a speaker is playing`() {
        val request = body(service, "override fun onPlayerCommandRequest(")
        assertTrue(
            "onPlayerCommandRequest must refuse play (notification, headset, Android Auto) for the book " +
                "on a speaker: it would be two copies of one book, and this one may not save.",
            request.contains("speakerSession.suppressesWritesFor(") &&
                request.contains("RESULT_ERROR_NOT_SUPPORTED"),
        )
    }

    @Test
    fun `signing out ends speaker mode for the whole process`() {
        assertTrue(
            "BookSyncApp must hand the access-token flow to SpeakerSession.followSignOut: speaker mode is " +
                "app-wide, and left running across a sign-out it would suppress the next account's writes " +
                "for that book. The app, not the service, because the service need not be running.",
            app.contains("speakerSession.followSignOut(tokenManager.getAccessToken())"),
        )
    }


    @Test
    fun `Google Cast taking over brings the book back from the speaker first`() {
        val listener = service.substring(service.indexOf("private val castSessionListener"))
        for (callback in listOf("override fun onSessionStarted(", "override fun onSessionResumed(")) {
            val cb = body(listener, callback)
            assertTrue(
                "$callback must go through switchToCast, which leaves speaker mode before Cast loads " +
                    "the book; switching straight to the CastPlayer would leave the speaker playing and " +
                    "the write gate closed for as long as it does.",
                cb.contains("switchToCast(") && !cb.contains("requestPlayerSwitch("),
            )
        }
        val toCast = body(service, "private fun switchToCast(")
        val leave = toCast.indexOf("speakerSession.leaveForCast(")
        assertTrue("switchToCast must ask SpeakerSession.leaveForCast", leave >= 0)
        assertTrue(
            "…and wait for it (stop, grace, re-read) before the switch",
            toCast.indexOf(".await()", leave) in leave until toCast.lastIndexOf("requestPlayerSwitch("),
        )
    }


    @Test
    fun `the mini player says the book is on a speaker instead of a dead play button`() {
        val mini = code(source("com/booksync/ui/components/MiniPlayerBar.kt"))
        assertTrue(
            "MiniPlayerBar must follow SpeakerSession.mode: play is refused for the book on a speaker, " +
                "so a play button there would silently do nothing.",
            mini.contains("speakerSession.mode.collectAsState()"),
        )
        val line = mini.indexOf("miniPlayerSpeakerLine(")
        val button = mini.indexOf("IconButton(")
        assertTrue(
            "The speaker line (miniPlayerSpeakerLine) must be decided before, and replace, the play button",
            line >= 0 && button > line && mini.substring(line, button).contains("if ("),
        )
    }

}
