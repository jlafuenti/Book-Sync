package com.booksync.ui.account

import com.booksync.ui.tour.TourAnchor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * The Account list is lazy, so a walkthrough step scrolls to its section's
 * title before spotlighting it (issue #597). The indices follow the fixed
 * item order in `AccountScreen`: user card, then title/content pairs.
 */
class AccountTourScrollTest {

    @Test
    fun `each Account anchor maps to its section title`() {
        // User card, Appearance, Storage, Device, Google Cast, Diagnostics,
        // About, then Server (13) and Help (15).
        assertEquals(3, accountSectionIndex(TourAnchor.AccountStorage))
        assertEquals(13, accountSectionIndex(TourAnchor.AccountServer))
        assertEquals(15, accountSectionIndex(TourAnchor.AccountReplayTour))
    }

    @Test
    fun `the Music Assistant section after Google Cast shifts the later sections by two`() {
        // Issue #966: the section sits right below Google Cast, which is
        // after Storage and before Server and Help.
        assertEquals(3, accountSectionIndex(TourAnchor.AccountStorage, speakerSectionVisible = true))
        assertEquals(15, accountSectionIndex(TourAnchor.AccountServer, speakerSectionVisible = true))
        assertEquals(17, accountSectionIndex(TourAnchor.AccountReplayTour, speakerSectionVisible = true))
    }

    @Test
    fun `anchors from other screens are not on this list`() {
        assertNull(accountSectionIndex(TourAnchor.HomeInQueue))
        assertNull(accountSectionIndex(TourAnchor.DetailsUnlink))
    }
}
