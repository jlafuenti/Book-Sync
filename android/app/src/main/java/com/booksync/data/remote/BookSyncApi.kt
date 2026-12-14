package com.booksync.data.remote

import com.booksync.data.remote.dto.QueueItemResponse
import com.booksync.data.remote.dto.SpeakerCommandRequest
import com.booksync.data.remote.dto.SpeakerConnectRequest
import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.remote.dto.SpeakerConnectionStatus
import com.booksync.data.remote.dto.SpeakerEnableRequest
import com.booksync.data.remote.dto.SpeakerListResponse
import com.booksync.data.remote.dto.SpeakerPlayRequest
import com.booksync.data.remote.dto.SpeakerStateResponse
import com.booksync.data.remote.dto.TranscriptionStatusResponse
import okhttp3.MultipartBody
import retrofit2.Response
import retrofit2.http.*

/**
 * Retrofit API interface for the BookSync server.
 */
interface BookSyncApi {

    // ============ Health ============

    /**
     * Readiness probe, used by the first-run "Check connection" (issue #175).
     *
     * Unauthenticated and cheap, which is what makes it the right thing to point
     * at a URL a stranger just typed: it answers "is there a Tandem server here"
     * before any credentials exist. Returns 503 when the server is up but its
     * database is not, which surfaces as an `HttpException` rather than success —
     * correct, since signing in would fail too.
     *
     * Takes an **absolute** URL, and carries [BYPASS_BASE_URL_HEADER] so
     * `BaseUrlInterceptor` leaves it alone. The address being probed is by
     * definition not the configured one — that is the question — and it must not
     * be stored to become reachable: storing an unverified address put a
     * mistyped host in DataStore and replaced the first-run screen with a login
     * form for a server that does not exist. Only a verified address is stored,
     * afterwards.
     */
    @Headers("$BYPASS_BASE_URL_HEADER: 1")
    @GET
    suspend fun getHealth(@Url url: String): HealthResponse

    // ============ Auth ============

    @POST("api/auth/login")
    suspend fun login(@Body request: LoginRequest): TokenResponse

    /**
     * Sign in at an **absolute** URL, bypassing [BaseUrlInterceptor] (issue #147).
     *
     * For "Try the demo", which has the same problem the health probe has and one
     * more besides. The demo server is not the configured one — nothing is
     * configured yet — and it must not *become* the configured one until the
     * credentials have actually been accepted: storing it first is how the demo
     * flow ended up writing the URL, having the login destination re-created
     * underneath it, and losing everything after the login response.
     *
     * So the address travels with the request, and [ServerUrlManager.setServerUrl]
     * happens afterwards, once there is something worth storing it for.
     */
    @Headers("$BYPASS_BASE_URL_HEADER: 1")
    @POST
    suspend fun loginAt(@Url url: String, @Body request: LoginRequest): TokenResponse

    /**
     * `GET /api/auth/me` at an absolute URL — the [loginAt] companion.
     *
     * Same reason: the demo flow reads the role before it has stored the server,
     * and a request routed through the interceptor at that moment would go to
     * whatever was configured before (nothing, on a fresh install). The bearer
     * token still comes from [AuthInterceptor], which does not care about the host.
     */
    @Headers("$BYPASS_BASE_URL_HEADER: 1")
    @GET
    suspend fun getMeAt(@Url url: String): UserResponse

    /**
     * Submit an access request. 201 with a bare `{"message": …}` — the account
     * is created pending an admin's approval, so there is no user to return and
     * no session. Was declared as `UserResponse` until issue #221 first called
     * it from a device; see [RegisterResponse].
     */
    @POST("api/auth/register")
    suspend fun register(@Body request: RegisterRequest): RegisterResponse

    /**
     * Whether this server takes access requests, and on what terms (issue #210).
     *
     * Unauthenticated, like `getHealth`, and for the same reason: the sign-in
     * screen has to decide what to offer before anyone has a credential. One
     * field — nothing else about the operator's configuration is a stranger's
     * business (issue #263).
     */
    @GET("api/auth/registration")
    suspend fun getRegistrationMode(): RegistrationModeResponse

    // NOTE: /api/auth/refresh is deliberately NOT here. It lives on
    // AuthRefreshApi, which is built on a client carrying no AuthInterceptor and
    // no authenticator. Refreshing through this API is what let a rejected
    // refresh token recurse until every dispatcher thread was parked and no
    // request in the process could complete (issue #143). Putting it back would
    // restore the deadlock.

    @GET("api/auth/me")
    suspend fun getMe(): UserResponse

    @PUT("api/auth/me")
    suspend fun updateMe(@Body request: UpdateMeRequest): UserResponse

    @POST("api/auth/change-password")
    suspend fun changePassword(@Body request: PasswordChangeRequest): Response<Unit>

    @POST("api/auth/logout")
    suspend fun logout(): Response<Unit>

    /**
     * Delete the signed-in account and everything belonging to it (issue #146) —
     * the in-app deletion path Google Play requires of any app that can create
     * an account, which Tandem's `register` above can.
     *
     * `@HTTP(hasBody = true)` rather than `@DELETE`: Retrofit's `@DELETE` takes
     * no `@Body`, and the password has to travel in one — a query string would
     * land it in the server's access log and in any proxy in between.
     *
     * 204 on success. 403 means the password was wrong, 409 that the caller is
     * the last active superadmin; both carry a `detail` worth showing
     * ([com.booksync.data.remote.serverDetail]).
     */
    @HTTP(method = "DELETE", path = "api/auth/me", hasBody = true)
    suspend fun deleteAccount(@Body request: AccountDeleteRequest): Response<Unit>

    // Signs out every device on the account, not just this one (issue #250).
    // `logout` above revokes only this device's session — which is what you
    // want when you put the phone down, and useless when you have lost it.
    // This is the account-wide revoke: it bumps `token_version` server-side,
    // so every access, refresh and media token the account holds dies at once.
    // Takes no body: there is no session to name when all of them are ending.
    @POST("api/auth/logout-all")
    suspend fun logoutAll(): Response<Unit>

    // ============ Library ============

    // The list endpoints are paginated (issue #48): `{items,total,page,limit}`,
    // limit ≤ 500. The repository walks every page before touching Room —
    // see BookSyncRepository.fetchAllPages.
    @GET("api/library/ebooks")
    suspend fun getEbooks(@Query("page") page: Int, @Query("limit") limit: Int): PageResponse<EBookResponse>

    @GET("api/library/audiobooks")
    suspend fun getAudiobooks(@Query("page") page: Int, @Query("limit") limit: Int): PageResponse<AudioBookResponse>

    @GET("api/library/pairs")
    suspend fun getPairs(@Query("page") page: Int, @Query("limit") limit: Int): PageResponse<BookPairResponse>

    // ---- Per-book extended metadata (description, publisher, etc.) ----
    // These endpoints return richer metadata than the list endpoints. We use
    // them for the Book Details screen, which shows the description.

    @GET("api/library/ebooks/{ebookId}")
    suspend fun getEbookMetadata(@Path("ebookId") ebookId: Int): BookMetadataResponse

    @GET("api/library/audiobooks/{audiobookId}")
    suspend fun getAudiobookMetadata(@Path("audiobookId") audiobookId: Int): BookMetadataResponse

    // ---- Single book, decoded into the same shape as the list endpoints ----
    //
    // Same two URLs as the metadata calls above; the server's detail schemas
    // extend the list ones, so these decode the fields Room stores (filename,
    // format, size, cover) rather than the description slice. Used to fill a
    // cold cache for one book instead of walking the whole library — see
    // BookSyncRepository.resolveAudiobookById (issue #338).

    @GET("api/library/ebooks/{ebookId}")
    suspend fun getEbook(@Path("ebookId") ebookId: Int): EBookResponse

    @GET("api/library/audiobooks/{audiobookId}")
    suspend fun getAudiobook(@Path("audiobookId") audiobookId: Int): AudioBookResponse

    @POST("api/library/scan")
    suspend fun scanLibrary(): Response<Unit>

    @POST("api/library/pairs")
    suspend fun createPair(@Body request: CreatePairRequest): BookPairResponse

    @DELETE("api/library/pairs/{pairId}")
    suspend fun deletePair(@Path("pairId") pairId: Int): Response<Unit>

    // ---- Acknowledging NEW items (issue #222) ----
    // `acknowledged` is a property of the item on the server, not of the
    // viewer, so these are the same two endpoints the web posts to
    // (web/src/api.js acknowledgeNewItems / acknowledgeNewPairs) and clearing
    // NEW here clears it everywhere.

    @POST("api/library/new-items/acknowledge")
    suspend fun acknowledgeNewItems(@Body request: AcknowledgeItemsRequest): AcknowledgeResponse

    @POST("api/library/new-pairs/acknowledge")
    suspend fun acknowledgeNewPairs(@Body request: AcknowledgePairsRequest): AcknowledgeResponse

    // ---- Next up dismissals (issue #923) ----
    // Per account on the server; the phone replaces its local table from the
    // GET on every library refresh.

    @GET("api/next-up/dismissals")
    suspend fun getNextUpDismissals(): List<NextUpDismissalDto>

    @POST("api/next-up/dismissals")
    suspend fun dismissNextUp(@Body request: NextUpDismissalRequest): NextUpDismissalDto

    @DELETE("api/next-up/dismissals")
    suspend fun undoDismissNextUp(@Query("series") series: String): Response<Unit>

    // ============ Search ============

    @GET("api/library/search")
    suspend fun searchLibrary(@Query("q") query: String): com.booksync.data.remote.SearchResponse

    // ============ Files ============

    @GET("api/files/ebook/{ebookId}")
    @Streaming
    suspend fun downloadEbook(@Path("ebookId") ebookId: Int): Response<okhttp3.ResponseBody>

    @GET("api/files/audiobook/{audiobookId}")
    @Streaming
    suspend fun downloadAudiobook(@Path("audiobookId") audiobookId: Int): Response<okhttp3.ResponseBody>

    // ============ Sync Map ============

    @GET("api/files/syncmap/{pairId}")
    suspend fun getSyncMap(@Path("pairId") pairId: Int): SyncMapResponse

    /** Per-word start times for the points that have them (issue #836). */
    @GET("api/files/syncmap/{pairId}/words")
    suspend fun getSyncMapWords(@Path("pairId") pairId: Int): SyncMapWordsResponse

    // ============ Bookmark ============
    //
    // Only the history log is left here. The bookmark GET/PUT were adapters
    // over the canonical position service and are gone (issue #102) — read and
    // write positions through getPosition/updatePosition below.

    @GET("api/sync/bookmark/{pairId}/log")
    suspend fun getBookmarkLog(
        @Path("pairId") pairId: Int,
        @Query("limit") limit: Int = 50
    ): List<BookmarkLogResponse>

    // ============ Canonical position ============

    // Response<T> so callers can tell 204 ("never opened") from 200. That
    // distinction matters: a position at chapter 0 and no position at all are
    // different things, and conflating them is how a failed restore came to
    // overwrite a real position.
    @GET("api/sync/position/{scope}/{id}")
    suspend fun getPosition(
        @Path("scope") scope: String,
        @Path("id") id: Int,
    ): Response<PositionResponse>

    /**
     * Every position the caller has, one page at a time (issue #653).
     *
     * A plain (non-`Response`) return type: an old server that predates this
     * endpoint answers 404, which Retrofit turns into an `HttpException` here
     * rather than a body to inspect — exactly the signal
     * `PositionRepository.syncAllBookmarksAndProgress` needs to fall back to
     * its old per-pair loop. There is no 204/409 case to preserve, unlike
     * [getPosition]/[updatePosition]: an empty page is just `items: []`.
     */
    @GET("api/sync/positions")
    suspend fun getPositions(
        @Query("page") page: Int,
        @Query("limit") limit: Int,
    ): PageResponse<PositionResponse>

    // Response<T> again, this time so callers can detect HTTP 409 — the
    // multi-device conflict-resolution contract (issue #54) returns the current
    // authoritative server state with a 409 status when captured_at is stale,
    // rather than a normal 200. A plain suspend return type would make Retrofit
    // throw HttpException for that case, losing the response body.
    @PUT("api/sync/position/{scope}/{id}")
    suspend fun updatePosition(
        @Path("scope") scope: String,
        @Path("id") id: Int,
        @Body update: PositionUpdateRequest,
    ): Response<PositionResponse>

    // Deletes the canonical bookmark (+ hints) and every user_progress row for
    // this pair, server-side. Used by "Reset Progress" for a paired book —
    // the per-media PUT-with-zeros this replaced only pinned position at 0 and
    // left the old bookmark in place, which then re-seeded progress right back
    // (issue: reset buttons not actually resetting). Aliases
    // `DELETE /api/sync/position/pair/{id}`.
    @DELETE("api/sync/progress/pair/{pairId}")
    suspend fun resetPairProgress(@Path("pairId") pairId: Int): Response<Unit>

    // Scoped true reset for standalone (unpaired) media (issue #103): deletes
    // the canonical bookmark + hints + progress projection so GET /position
    // answers 204 ("unread") again, instead of the legacy zero-write's
    // 200-with-zeros. Scope is "ebook" or "audiobook".
    @DELETE("api/sync/position/{scope}/{id}")
    suspend fun resetPosition(
        @Path("scope") scope: String,
        @Path("id") id: Int,
    ): Response<Unit>

    // ============ Transcription ============

    /** Add a book pair to the transcription queue (user-role endpoint). */
    @POST("api/transcription/{pairId}/start")
    suspend fun startTranscription(@Path("pairId") pairId: Int): QueueItemResponse

    /** Get transcription status for a specific pair (status + optional progress). */
    @GET("api/transcription/{pairId}/status")
    suspend fun getTranscriptionStatus(@Path("pairId") pairId: Int): TranscriptionStatusResponse

    /** Cancel an in-progress or queued transcription job for this pair. */
    @POST("api/transcription/{pairId}/cancel")
    suspend fun cancelTranscription(@Path("pairId") pairId: Int): QueueItemResponse

    /** List all active queue items (pending + processing). Used by Home "In Queue" section. */
    @GET("api/transcription/queue")
    suspend fun getTranscriptionQueue(): List<QueueItemResponse>

    // ============ Speakers (Music Assistant, issue #966) ============
    //
    // `server/routers/speakers.py`. The phone never talks to Music Assistant:
    // the server does, with this person's own Music Assistant token. Every
    // route refuses the demo account (403) and an older server has none of
    // them (404); `SpeakerRepository` turns both into "not available".

    /** `{available, enabled, connected}` for the signed-in person. Reads Tandem's database only. */
    @GET("api/speakers/connection")
    suspend fun getSpeakerConnection(): SpeakerConnectionStatus

    /** Check this person's Music Assistant token, then store it (encrypted, server-side). */
    @PUT("api/speakers/connection")
    suspend fun connectSpeakers(@Body request: SpeakerConnectRequest): SpeakerConnectionResult

    /** The `PUT` check again, with the token already on file. Stores nothing. */
    @POST("api/speakers/connection/check")
    suspend fun checkSpeakerConnection(): SpeakerConnectionResult

    /** This person's switch. Off keeps the token. */
    @PATCH("api/speakers/connection")
    suspend fun setSpeakersEnabled(@Body request: SpeakerEnableRequest): SpeakerConnectionStatus

    /** Forget this person's Music Assistant token. */
    @DELETE("api/speakers/connection")
    suspend fun disconnectSpeakers(): SpeakerConnectionStatus

    @GET("api/speakers")
    suspend fun getSpeakers(): SpeakerListResponse

    /** Start the audiobook on the speaker, from the server's saved position. */
    @POST("api/speakers/{playerId}/play")
    suspend fun playOnSpeaker(
        @Path("playerId") playerId: String,
        @Body request: SpeakerPlayRequest,
    ): SpeakerStateResponse

    @GET("api/speakers/{playerId}/state")
    suspend fun getSpeakerState(@Path("playerId") playerId: String): SpeakerStateResponse

    @POST("api/speakers/{playerId}/command")
    suspend fun speakerCommand(
        @Path("playerId") playerId: String,
        @Body request: SpeakerCommandRequest,
    ): SpeakerStateResponse
}
