package com.booksync.ui.player

import android.content.Context
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModelStore
import androidx.media3.session.MediaController
import androidx.work.WorkManager
import com.booksync.data.local.entity.BookPairEntity
import com.booksync.data.remote.dto.SpeakerPlayerDto
import com.booksync.data.remote.dto.SpeakerStateResponse
import com.booksync.data.repository.BookSyncRepository
import com.booksync.data.repository.SpeakerRepository
import com.booksync.data.repository.SpeakerResult
import com.booksync.player.speaker.SpeakerPositionSource
import com.booksync.player.speaker.SpeakerSession
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.coVerifyOrder
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkObject
import io.mockk.unmockkObject
import io.mockk.verify
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The player's half of "Play on Music Assistant speakers" (issue #966): the
 * hand-off write, the transport that goes to the speaker, and the teardown that
 * must write nothing while a speaker has the book.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PlayerViewModelSpeakerTest {

    private val dispatcher = StandardTestDispatcher()
    private val repository = mockk<BookSyncRepository>(relaxed = true)
    private val speakers = mockk<SpeakerRepository>(relaxed = true)
    private val sessionScope = CoroutineScope(dispatcher + SupervisorJob())
    private val session = SpeakerSession(
        speakers,
        object : SpeakerPositionSource {
            override val deviceId = "phone-1"
            override suspend fun serverPosition(scope: String, id: Int) = null
        },
        sessionScope,
    )
    private val kitchen = SpeakerPlayerDto(id = "media_player.kitchen", name = "Kitchen", available = true, state = "idle")
    private val pair = BookPairEntity(
        id = 42, ebookId = 3, ebookTitle = "Bartleby", ebookAuthor = "Herman Melville",
        ebookFilename = "bartleby.epub", ebookFormat = "epub",
        audiobookId = 12, audiobookTitle = "Bartleby", audiobookAuthor = "Herman Melville",
        audiobookFilename = "bartleby.m4b", audiobookFormat = "m4b",
        audiobookDurationSeconds = 3600, status = "synced",
    )

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
        mockkObject(WorkManager.Companion)
        every { WorkManager.getInstance(any<Context>()) } returns mockk(relaxed = true)
        every { repository.getPairsFlow() } returns flowOf(listOf(pair))
        coEvery { speakers.isOffered() } returns true
        coEvery { repository.savePlaybackPosition(any(), any(), any(), any(), any()) } returns true
        coEvery { speakers.play(any(), any()) } returns SpeakerResult.Ok(
            SpeakerStateResponse(state = "playing", position_s = 90.0, duration_s = 3600.0, audiobook_id = 12),
        )
        coEvery { speakers.command(any(), any(), any(), any()) } returns SpeakerResult.Ok(
            SpeakerStateResponse(state = "paused", audiobook_id = 12),
        )
    }

    @After
    fun tearDown() {
        sessionScope.cancel()
        unmockkObject(WorkManager.Companion)
        Dispatchers.resetMain()
    }

    private fun viewModel() = PlayerViewModel(
        repository = repository,
        appContext = mockk(relaxed = true),
        serverUrlManager = mockk(relaxed = true),
        coverArtHelper = mockk(relaxed = true),
        networkMonitor = mockk(relaxed = true),
        castSessionMonitor = relaxedCastMonitor(),
        speakerSession = session,
        savedStateHandle = SavedStateHandle(mapOf("pairId" to 42)),
    )

    private fun playingController(positionMs: Long = 90_000): MediaController {
        val ctrl = mockk<MediaController>(relaxed = true)
        every { ctrl.isPlaying } returns true
        every { ctrl.isConnected } returns true
        every { ctrl.currentPosition } returns positionMs
        return ctrl
    }

    private suspend fun TestScope.handedOff(): Pair<PlayerViewModel, MediaController> {
        val ctrl = playingController()
        val vm = viewModel()
        runCurrent()
        vm.attachControllerForTest(ctrl)
        vm.playOnSpeaker(kitchen)
        runCurrent()
        return vm to ctrl
    }

    @Test
    fun `the player offers speakers when the server says so`() = runTest(dispatcher.scheduler) {
        val vm = viewModel()
        runCurrent()
        assertTrue(vm.speakersOffered.value)
    }

    @Test
    fun `switched off, the player offers nothing and asks for no list`() = runTest(dispatcher.scheduler) {
        coEvery { speakers.isOffered() } returns false
        val vm = viewModel()
        runCurrent()
        assertFalse(vm.speakersOffered.value)
        coVerify(exactly = 0) { speakers.speakers() }
    }

    @Test
    fun `the hand-off pauses, writes once and waits, then plays on the speaker`() = runTest(dispatcher.scheduler) {
        val (_, ctrl) = handedOff()

        coVerifyOrder {
            ctrl.pause()
            repository.savePlaybackPosition(
                pairId = 42, audioPositionMs = 90_000, appendToLog = true, claimFormat = true, pushToServer = true,
            )
            speakers.play("media_player.kitchen", 12)
        }
        assertNotNull(session.modeFor("pair_42"))
        assertTrue(session.suppressesWritesFor("pair_42"))
    }

    @Test
    fun `transport goes to the speaker, not the phone`() = runTest(dispatcher.scheduler) {
        val (vm, ctrl) = handedOff()

        vm.togglePlayback()
        runCurrent()

        coVerify { speakers.command("media_player.kitchen", "pause", null, null) }
        verify(exactly = 1) { ctrl.pause() } // the hand-off's, no other
        verify(exactly = 0) { ctrl.play() }
        verify(exactly = 0) { ctrl.seekTo(any<Long>()) }
    }

    @Test
    fun `a seek goes to the speaker in whole seconds`() = runTest(dispatcher.scheduler) {
        val (vm, ctrl) = handedOff()

        vm.seekTo(125_400)
        runCurrent()

        coVerify { speakers.command("media_player.kitchen", "seek", 125.0, null) }
        verify(exactly = 0) { ctrl.seekTo(any<Long>()) }
    }

    @Test
    fun `leaving the screen while a speaker plays writes nothing`() = runTest(dispatcher.scheduler) {
        val (vm, _) = handedOff()

        ViewModelStore().apply { put("player", vm) }.clear()
        // Not advanceUntilIdle: that would run the session's poll timer, and a
        // poll is what ends speaker mode, which is not what this test is about.
        runCurrent()

        verify(exactly = 0) { repository.savePlaybackPositionDetached(any(), any(), any(), any()) }
        verify(exactly = 0) { repository.savePlaybackPositionStandaloneDetached(any(), any(), any(), any()) }
        // Speaker mode outlives the screen: it is the session's, not the view model's.
        assertNotNull(session.modeFor("pair_42"))
    }

    @Test
    fun `without a speaker the teardown save is as before`() = runTest(dispatcher.scheduler) {
        val vm = viewModel()
        advanceUntilIdle()

        ViewModelStore().apply { put("player", vm) }.clear()

        verify(exactly = 1) { repository.savePlaybackPositionDetached(pairId = 42, any(), any(), any()) }
    }

    @Test
    fun `the picker lists the speakers`() = runTest(dispatcher.scheduler) {
        coEvery { speakers.speakers() } returns SpeakerResult.Ok(
            com.booksync.data.remote.dto.SpeakerListResponse(configured = true, players = listOf(kitchen)),
        )
        val vm = viewModel()
        runCurrent()

        vm.loadSpeakers()
        runCurrent()

        assertEquals(
            com.booksync.player.speaker.SpeakerPickerState.Ready(listOf(kitchen)),
            vm.speakerPicker.value,
        )
    }
}
