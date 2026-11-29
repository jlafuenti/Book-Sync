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
            // A Windows checkout has CRLF; the guards below match on "\n".
            if (candidate.exists()) return candidate.readText().replace("\r\n", "\n")
            val direct = File(dir, "src/main/java/$rel")
            if (direct.exists()) return direct.readText().replace("\r\n", "\n")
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
    fun `it sits directly below Google Cast`() {
        val source = screen()
        val cast = source.indexOf("item { SectionTitle(\"Google Cast\") }")
        val castCard = source.indexOf("item { CastSettingsCard() }")
        val gate = source.indexOf("if (speakerUi.visible) {")
        val next = source.indexOf("item { SectionTitle(\"Diagnostics\") }")
        assertTrue("The Cast section is called Google Cast.", cast >= 0)
        assertFalse(source.contains("SectionTitle(\"Casting\")"))
        assertTrue("Music Assistant follows the Cast card.", castCard in 0 until gate)
        assertFalse(
            "Nothing sits between them.",
            source.substring(castCard + "item { CastSettingsCard() }".length, gate).contains("item {"),
        )
        assertTrue("And comes before Diagnostics.", gate < next)
    }

    @Test
    fun `the walkthrough scroll accounts for the section`() {
        assertTrue(screen().contains("accountSectionIndex(it, speakerSectionVisible = speakerUi.visible)"))
    }

    @Test
    fun `the card takes its token words from speakerTokenCopy`() {
        val card = card()
        assertTrue(card.contains("speakerTokenCopy(status.connected)"))
        assertFalse("The status line comes from the copy.", card.contains("\"Music Assistant: \" +"))
    }

    @Test
    fun `a saved token hides the field behind Replace token`() {
        val card = card()
        assertTrue(card.contains("var replacing by remember { mutableStateOf(false) }"))
        assertTrue(card.contains("val showField = !status.connected || replacing"))
        assertTrue(card.contains("Text(\"Replace token\")"))
        assertTrue("Accepting a token closes the field again.", card.contains("token = \"\"\n            replacing = false"))
    }

    @Test
    fun `the token is never saved into instance state`() {
        val card = card()
        assertTrue(card.contains("var token by remember { mutableStateOf(\"\") }"))
        assertFalse(card.contains("rememberSaveable"))
        assertTrue(card.contains("PasswordVisualTransformation()"))
        assertTrue("The field is cleared when the server accepts it.", card.contains("model.connect(token) {\n            token = \"\""))
    }

    @Test
    fun `check and disconnect are offered only with a token on file`() {
        val card = card()
        val gate = card.lastIndexOf("if (status.connected && !replacing) {")
        assertTrue(gate >= 0)
        assertTrue(card.indexOf("model.check()") > gate)
        assertTrue(card.indexOf("model.disconnect()") > gate)
    }
}
