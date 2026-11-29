package com.booksync.ui.account

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Account screen's "Music Assistant speakers" section (issue #966). What it
 * does is [SpeakerConnectionModel]'s, tested there; the Compose half is
 * excluded from Kover, so its wiring is pinned by source guards, as in
 * `DemoAccountWiringTest`.
 */
class SpeakerConnectionWiringTest {

    private fun screen(): String {
        var dir = File("").absoluteFile
        val rel = "com/booksync/ui/account/AccountScreen.kt"
        repeat(4) {
            val candidate = File(dir, "app/src/main/java/$rel")
            if (candidate.exists()) return candidate.readText()
            val direct = File(dir, "src/main/java/$rel")
            if (direct.exists()) return direct.readText()
            dir = dir.parentFile ?: return@repeat
        }
        throw AssertionError("Could not locate $rel from ${File("").absolutePath}")
    }

    private fun card(): String =
        screen().substringAfter("private fun SpeakerConnectionCard(").substringBefore("private fun SectionTitle(")

    @Test
    fun `the section is drawn only when the server says it is available`() {
        val source = screen()
        val gate = source.indexOf("if (speakerUi.visible) {")
        val title = source.indexOf("SectionTitle(\"Music Assistant speakers\")")
        assertTrue("No visibility gate.", gate >= 0)
        assertTrue("The section title must sit inside the gate.", title > gate)
    }

    @Test
    fun `the demo account is decided by the role gate, once the user is known`() {
        val source = screen()
        assertTrue(source.contains("val known = user ?: return@LaunchedEffect"))
        assertTrue(source.contains("speakerModel.load(isDemo = !canChangeOwnAccount(known.role))"))
    }

    @Test
    fun `it comes after the walkthrough's fixed-index sections`() {
        val source = screen()
        val replay = source.indexOf(".tourAnchor(TourAnchor.AccountReplayTour)")
        val section = source.indexOf("if (speakerUi.visible) {")
        assertTrue("The section must not shift accountSectionIndex.", replay in 0 until section)
    }

    @Test
    fun `the token is never saved into instance state`() {
        val card = card()
        assertTrue(card.contains("var token by remember { mutableStateOf(\"\") }"))
        assertFalse(card.contains("rememberSaveable"))
        assertTrue(card.contains("PasswordVisualTransformation()"))
        assertTrue("The field is cleared when the server accepts it.", card.contains("model.connect(token) { token = \"\" }"))
    }

    @Test
    fun `check and disconnect are offered only with a token on file`() {
        val card = card()
        val gate = card.lastIndexOf("if (status.connected) {")
        assertTrue(gate >= 0)
        assertTrue(card.indexOf("model.check()") > gate)
        assertTrue(card.indexOf("model.disconnect()") > gate)
    }
}
