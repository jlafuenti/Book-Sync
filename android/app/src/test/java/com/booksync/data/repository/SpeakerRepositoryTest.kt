package com.booksync.data.repository

import com.booksync.data.remote.BookSyncApi
import com.booksync.data.remote.dto.SpeakerConnectionStatus
import com.jakewharton.retrofit2.converter.kotlinx.serialization.asConverterFactory
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.Retrofit
import java.util.concurrent.TimeUnit

/**
 * "Play on Music Assistant speakers" through the real Retrofit stack (issue
 * #966): the routes, the bodies, and how each failure comes back. A mocked
 * [BookSyncApi] would only prove what the declarations claim.
 */
class SpeakerRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var repo: SpeakerRepository

    @Before
    fun setUp() {
        server = MockWebServer().also { it.start() }
        // The same Json the app builds in AppModule.
        val json = Json { ignoreUnknownKeys = true; coerceInputValues = true }
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(OkHttpClient.Builder().readTimeout(2, TimeUnit.SECONDS).build())
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(BookSyncApi::class.java)
        repo = SpeakerRepository(api)
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun json(code: Int, body: String) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private val stateBody =
        """{"state":"playing","position_s":12.5,"position_updated_at":1800000000.0,"duration_s":3600.0,""" +
            """"audiobook_id":12,"title":"Bartleby","volume":30}"""

    // ---- connection status ---------------------------------------------

    @Test
    fun `the status is read from GET connection`() = runBlocking {
        server.enqueue(json(200, """{"available":true,"enabled":true,"connected":false}"""))

        val status = repo.connectionStatus()

        assertEquals(SpeakerConnectionStatus(available = true, enabled = true, connected = false), status)
        val req = server.takeRequest()
        assertEquals("GET", req.method)
        assertEquals("/api/speakers/connection", req.path)
    }

    @Test
    fun `an older server without the route is simply not available`() = runBlocking {
        // A server from before #966 answers 404 here: no banner, no error, just
        // no feature.
        server.enqueue(json(404, """{"detail":"Not Found"}"""))
        assertEquals(SpeakerConnectionStatus(), repo.connectionStatus())
    }

    @Test
    fun `a refused or unreachable status is hidden, not shown`() = runBlocking {
        // 403 is the demo account; a dropped connection is offline.
        server.enqueue(json(403, """{"detail":"demo_account_locked"}"""))
        assertEquals(SpeakerConnectionStatus(), repo.connectionStatus())
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        assertEquals(SpeakerConnectionStatus(), repo.connectionStatus())
    }

    @Test
    fun `the player offers speakers only when all three hold`() = runBlocking {
        server.enqueue(json(200, """{"available":true,"enabled":true,"connected":true}"""))
        assertTrue(repo.isOffered())
        for (body in listOf(
            """{"available":false,"enabled":true,"connected":true}""",
            """{"available":true,"enabled":false,"connected":true}""",
            """{"available":true,"enabled":true,"connected":false}""",
        )) {
            server.enqueue(json(200, body))
            assertFalse(body, repo.isOffered())
        }
    }

    // ---- this person's connection --------------------------------------

    @Test
    fun `connect sends the token once, in a PUT body`() = runBlocking {
        server.enqueue(json(200,
            """{"available":true,"enabled":true,"connected":true,"server_version":"2.10.0",""" +
                """"player_count":3,"tandem_provider_count":1,"linked":true,"link_code":null}"""))

        val result = repo.connect("  a-long-lived-token  ") as SpeakerResult.Ok

        assertEquals(3, result.value.player_count)
        assertTrue(result.value.linked)
        val req = server.takeRequest()
        assertEquals("PUT", req.method)
        assertEquals("/api/speakers/connection", req.path)
        // Trimmed, like the web; never in the URL.
        assertEquals("""{"token":"a-long-lived-token"}""", req.body.readUtf8())
    }

    @Test
    fun `a refused token comes back with the server's sentence`() = runBlocking {
        server.enqueue(json(400, """{"detail":"Music Assistant refused the token."}"""))

        val failed = repo.connect("bad") as SpeakerResult.Failed

        assertEquals("Music Assistant refused the token.", failed.detail)
        assertEquals(400, failed.status)
    }

    @Test
    fun `check, enable and disconnect hit their routes`() = runBlocking {
        server.enqueue(json(200, """{"available":true,"enabled":true,"connected":true,"player_count":1,""" +
            """"tandem_provider_count":1,"linked":false,"link_code":"speaker_account_not_linked"}"""))
        server.enqueue(json(200, """{"available":true,"enabled":true,"connected":true}"""))
        server.enqueue(json(200, """{"available":true,"enabled":true,"connected":false}"""))

        val checked = repo.check() as SpeakerResult.Ok
        assertEquals("speaker_account_not_linked", checked.value.link_code)
        assertTrue((repo.setEnabled(true) as SpeakerResult.Ok).value.enabled)
        assertFalse((repo.disconnect() as SpeakerResult.Ok).value.connected)

        server.takeRequest().let {
            assertEquals("POST", it.method)
            assertEquals("/api/speakers/connection/check", it.path)
        }
        server.takeRequest().let {
            assertEquals("PATCH", it.method)
            assertEquals("/api/speakers/connection", it.path)
            assertEquals("""{"enabled":true}""", it.body.readUtf8())
        }
        server.takeRequest().let {
            assertEquals("DELETE", it.method)
            assertEquals("/api/speakers/connection", it.path)
        }
    }

    // ---- speakers --------------------------------------------------------

    @Test
    fun `the list is read from GET speakers`() = runBlocking {
        server.enqueue(json(200, """{"configured":true,"players":[{"id":"media_player.kitchen",""" +
            """"name":"Kitchen","available":true,"state":"idle","volume":20,"kind":"player"}]}"""))

        val list = (repo.speakers() as SpeakerResult.Ok).value

        assertTrue(list.configured)
        assertEquals("Kitchen", list.players.single().name)
        assertEquals("/api/speakers", server.takeRequest().path)
    }

    @Test
    fun `play posts the audiobook to the speaker`() = runBlocking {
        server.enqueue(json(200, stateBody))

        val st = (repo.play("media_player.kitchen", 12) as SpeakerResult.Ok).value

        assertEquals(12, st.audiobook_id)
        assertEquals(12.5, st.position_s!!, 1e-9)
        val req = server.takeRequest()
        assertEquals("POST", req.method)
        assertEquals("/api/speakers/media_player.kitchen/play", req.path)
        assertEquals("""{"audiobook_id":12}""", req.body.readUtf8())
    }

    @Test
    fun `a player id is one path segment, however it is spelt`() = runBlocking {
        server.enqueue(json(200, stateBody))
        repo.state("group/living room")
        assertEquals("/api/speakers/group%2Fliving%20room/state", server.takeRequest().path)
    }

    @Test
    fun `commands carry only their own argument`() = runBlocking {
        repeat(3) { server.enqueue(json(200, stateBody)) }

        repo.command("media_player.kitchen", "pause")
        repo.command("media_player.kitchen", "seek", positionS = 42.0)
        repo.command("media_player.kitchen", "volume", volume = 35)

        assertEquals("""{"action":"pause"}""", server.takeRequest().body.readUtf8())
        assertEquals("""{"action":"seek","position_s":42.0}""", server.takeRequest().body.readUtf8())
        server.takeRequest().let {
            assertEquals("/api/speakers/media_player.kitchen/command", it.path)
            assertEquals("""{"action":"volume","volume":35}""", it.body.readUtf8())
        }
    }

    @Test
    fun `a stable code comes back as the detail`() = runBlocking {
        server.enqueue(json(409, """{"detail":"speaker_not_playing_yours"}"""))

        val failed = repo.command("media_player.kitchen", "resume") as SpeakerResult.Failed

        assertEquals("speaker_not_playing_yours", failed.detail)
        assertEquals(409, failed.status)
        assertFalse(failed.offline)
    }

    @Test
    fun `no answer at all is offline`() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))

        val failed = repo.state("media_player.kitchen") as SpeakerResult.Failed

        assertNull(failed.detail)
        assertNull(failed.status)
        assertTrue(failed.offline)
    }

    @Test
    fun `an error page that is not JSON has no detail`() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>"))

        val failed = repo.speakers() as SpeakerResult.Failed

        assertNull(failed.detail)
        assertEquals(502, failed.status)
    }
}
