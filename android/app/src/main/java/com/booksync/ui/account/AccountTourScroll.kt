package com.booksync.ui.account

import com.booksync.ui.tour.TourAnchor

/**
 * Which item of the Account `LazyColumn` a walkthrough step needs on screen
 * (issue #597). The list is the user card, then title/content pairs for
 * Appearance, Storage, Device, Google Cast, Diagnostics, About, Server, Help.
 * The "Music Assistant speakers" pair (issue #966) sits right below Google
 * Cast and comes and goes with the server's setting, so when it is shown it
 * pushes every later section down by two. Scrolling to the *title* keeps the
 * section's first row visible below it. Returns null for an anchor that is not
 * on this screen.
 */
fun accountSectionIndex(anchor: TourAnchor, speakerSectionVisible: Boolean = false): Int? {
    val shift = if (speakerSectionVisible) 2 else 0
    return when (anchor) {
        TourAnchor.AccountStorage -> 3
        TourAnchor.AccountServer -> 13 + shift
        TourAnchor.AccountReplayTour -> 15 + shift
        else -> null
    }
}
