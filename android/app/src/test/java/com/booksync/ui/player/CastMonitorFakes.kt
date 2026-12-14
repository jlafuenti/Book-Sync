package com.booksync.ui.player

import com.booksync.cast.CastSessionMonitor
import com.booksync.player.CastFailure
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * A relaxed [CastSessionMonitor] whose `castFailure` is a real flow.
 *
 * `PlayerViewModel` collects `castFailure` for its whole life (issue #932). A
 * plain `mockk(relaxed = true)` hands back a mocked `StateFlow`, whose
 * `collect` cannot return normally and throws `KotlinNothingValueException`
 * the first time the view model starts.
 */
internal fun relaxedCastMonitor(
    failure: MutableStateFlow<CastFailure?> = MutableStateFlow(null),
): CastSessionMonitor = mockk<CastSessionMonitor>(relaxed = true).also {
    every { it.castFailure } returns failure
}

/**
 * A [com.booksync.player.speaker.SpeakerSession] with no speaker and the
 * feature unavailable (issue #966): what every player test that is not about
 * speakers wants. A real session rather than a mock, because the view model
 * reads its StateFlows; its relaxed repository answers "not offered".
 */
internal fun idleSpeakerSession(): com.booksync.player.speaker.SpeakerSession =
    com.booksync.player.speaker.SpeakerSession(
        speakers = mockk(relaxed = true),
        positions = mockk(relaxed = true),
        scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined),
    )
