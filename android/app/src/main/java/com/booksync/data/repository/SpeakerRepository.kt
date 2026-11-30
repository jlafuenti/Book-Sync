package com.booksync.data.repository

import com.booksync.data.remote.BookSyncApi
import com.booksync.data.remote.dto.SpeakerCommandRequest
import com.booksync.data.remote.dto.SpeakerConnectRequest
import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.remote.dto.SpeakerConnectionStatus
import com.booksync.data.remote.dto.SpeakerEnableRequest
import com.booksync.data.remote.dto.SpeakerListResponse
import com.booksync.data.remote.dto.SpeakerPlayRequest
import com.booksync.data.remote.dto.SpeakerStateResponse
import com.booksync.data.remote.serverDetail
import kotlinx.coroutines.CancellationException
import retrofit2.HttpException
import java.io.IOException
import javax.inject.Inject
import javax.inject.Singleton

/**
 * The outcome of one speaker call.
 *
 * A failure keeps the server's `detail` because it is the useful part: on the
 * player routes it is a stable code (`speaker_not_playing_yours`, ...) and on
 * the connect/check routes it is a sentence a person can act on. The words are
 * chosen by `player/speaker/SpeakerMessages.kt`.
 */
sealed interface SpeakerResult<out T> {
    data class Ok<T>(val value: T) : SpeakerResult<T>

    /**
     * @property detail the server's `detail` string, or null when there was none
     *   (an HTML error page, a dropped connection).
     * @property status the HTTP status, or null when the server was not reached.
     */
    data class Failed(val detail: String?, val status: Int?) : SpeakerResult<Nothing> {
        /** The phone could not reach Tandem's server at all. */
        val offline: Boolean get() = status == null && detail == null
    }
}

/**
 * "Play on Music Assistant speakers" (issue #966): this person's connection
 * and the speakers it reaches, all through Tandem's server
 * (`server/routers/speakers.py`).
 *
 * **Never logs or keeps the Music Assistant token.** [connect] sends it once,
 * in a request body, and forgets it; the server stores it encrypted and never
 * sends it back. The app's HTTP logging is request-line only (`BASIC`, debug
 * builds; see `HttpLoggingPolicy`), so the body never reaches logcat either.
 *
 * Writes no positions, like the server router it calls: while a speaker plays,
 * Music Assistant's Tandem provider is the writer.
 */
@Singleton
class SpeakerRepository @Inject constructor(
    private val api: BookSyncApi,
) {

    /**
     * This person's status, or "nothing available" on any failure.
     *
     * Silent on purpose: an older server has no such route (404), the demo
     * account is refused it (403), and offline there is nothing to show. In
     * every case the feature is simply absent, with no banner and no error, so
     * nothing in the player or on the Account screen changes.
     */
    suspend fun connectionStatus(): SpeakerConnectionStatus =
        (call { api.getSpeakerConnection() } as? SpeakerResult.Ok)?.value ?: SpeakerConnectionStatus()

    /** Whether the player offers speakers: available, switched on and connected. */
    suspend fun isOffered(): Boolean = connectionStatus().offered

    /** Check [token] against Music Assistant and store it. Refused means nothing was stored. */
    suspend fun connect(token: String): SpeakerResult<SpeakerConnectionResult> =
        call { api.connectSpeakers(SpeakerConnectRequest(token.trim())) }

    suspend fun check(): SpeakerResult<SpeakerConnectionResult> =
        call { api.checkSpeakerConnection() }

    suspend fun setEnabled(enabled: Boolean): SpeakerResult<SpeakerConnectionStatus> =
        call { api.setSpeakersEnabled(SpeakerEnableRequest(enabled)) }

    suspend fun disconnect(): SpeakerResult<SpeakerConnectionStatus> =
        call { api.disconnectSpeakers() }

    suspend fun speakers(): SpeakerResult<SpeakerListResponse> =
        call { api.getSpeakers() }

    suspend fun play(playerId: String, audiobookId: Int): SpeakerResult<SpeakerStateResponse> =
        call { api.playOnSpeaker(playerId, SpeakerPlayRequest(audiobookId)) }

    suspend fun state(playerId: String): SpeakerResult<SpeakerStateResponse> =
        call { api.getSpeakerState(playerId) }

    /** `pause`, `resume`, `stop`, `seek` ([positionS]) or `volume` ([volume]). */
    suspend fun command(
        playerId: String,
        action: String,
        positionS: Double? = null,
        volume: Int? = null,
    ): SpeakerResult<SpeakerStateResponse> =
        call { api.speakerCommand(playerId, SpeakerCommandRequest(action, positionS, volume)) }

    private suspend fun <T> call(block: suspend () -> T): SpeakerResult<T> =
        try {
            SpeakerResult.Ok(block())
        } catch (e: CancellationException) {
            throw e
        } catch (e: HttpException) {
            SpeakerResult.Failed(e.serverDetail(), e.code())
        } catch (e: IOException) {
            // Offline, or a timeout. The message is not kept: it is not for a person.
            SpeakerResult.Failed(null, null)
        } catch (e: Exception) {
            // An answer that is not what the route promises (a body that does not decode).
            SpeakerResult.Failed(GENERIC_SPEAKER_ERROR, null)
        }

    private companion object {
        /** The server's own catch-all code, `music_assistant.MusicAssistantError`. */
        const val GENERIC_SPEAKER_ERROR = "speaker_error"
    }
}
