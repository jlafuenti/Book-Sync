package com.booksync.ui.account

import com.booksync.data.remote.dto.SpeakerConnectionResult
import com.booksync.data.remote.dto.SpeakerConnectionStatus
import com.booksync.data.repository.SpeakerRepository
import com.booksync.data.repository.SpeakerResult
import com.booksync.player.speaker.speakerAccountMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * What the "Music Assistant speakers" section shows.
 *
 * @property status null until the server answers; the section is hidden then,
 *   and whenever the admin has not made the feature available.
 * @property result what the last connect or check found, until the next action.
 */
data class SpeakerConnectionUi(
    val status: SpeakerConnectionStatus? = null,
    val busy: Boolean = false,
    val error: String? = null,
    val result: SpeakerConnectionResult? = null,
) {
    /** Only once an admin has made it available on this server. */
    val visible: Boolean get() = status?.available == true

    /** The token field and its buttons appear once this person switches it on. */
    val showTokenControls: Boolean get() = status?.enabled == true
}

/**
 * The Account screen's "Music Assistant speakers" (issue #966): this person's
 * own "Play on Music Assistant speakers" switch and Music Assistant token —
 * the same server-side setting the web's Account page edits, mirroring
 * `web/src/components/SpeakerConnection.jsx`. The admin's half (the address
 * and the global switch) stays on the web's System page.
 *
 * Plain Kotlin with a scope handed in, so it is tested without Android; the
 * view model only supplies its scope.
 *
 * **The token is never held here.** [connect] takes it as an argument, sends
 * it once and keeps nothing; the screen's field lives in plain composition
 * memory (not saved state) and is cleared when the server accepts it.
 */
class SpeakerConnectionModel(
    private val speakers: SpeakerRepository,
    private val scope: CoroutineScope,
) {
    private val _state = MutableStateFlow(SpeakerConnectionUi())
    val state: StateFlow<SpeakerConnectionUi> = _state.asStateFlow()

    /**
     * Ask the server where this person stands. Never for the demo account,
     * whose public visitors must not drive real speakers (the server refuses
     * it too). Silent on failure: the section simply stays hidden.
     */
    fun load(isDemo: Boolean) {
        if (isDemo) {
            _state.value = SpeakerConnectionUi()
            return
        }
        scope.launch {
            val status = speakers.connectionStatus()
            _state.update { it.copy(status = status) }
        }
    }

    /** Switch it on or off. Off keeps the token on the server, so on again is one tap. */
    fun setEnabled(enabled: Boolean) = run {
        when (val r = speakers.setEnabled(enabled)) {
            is SpeakerResult.Ok -> _state.update { it.copy(status = r.value) }
            is SpeakerResult.Failed -> fail(r)
        }
    }

    /**
     * Check [token] against Music Assistant and store it, server-side. On
     * success [onAccepted] runs so the screen can clear its field; a refused
     * token stores nothing and leaves the field as typed.
     */
    fun connect(token: String, onAccepted: () -> Unit) {
        val value = token.trim()
        if (value.isEmpty() || _state.value.busy) return
        run {
            when (val r = speakers.connect(value)) {
                is SpeakerResult.Ok -> {
                    onAccepted()
                    _state.update { it.copy(status = r.value.status, result = r.value) }
                }
                is SpeakerResult.Failed -> fail(r)
            }
        }
    }

    /** The connect check again, with the token on file. Stores nothing. */
    fun check() = run {
        when (val r = speakers.check()) {
            is SpeakerResult.Ok -> _state.update { it.copy(status = r.value.status, result = r.value) }
            is SpeakerResult.Failed -> fail(r)
        }
    }

    /** Forget this person's Music Assistant token. Leaves the switch alone. */
    fun disconnect() = run {
        when (val r = speakers.disconnect()) {
            is SpeakerResult.Ok -> _state.update { it.copy(status = r.value) }
            is SpeakerResult.Failed -> fail(r)
        }
    }

    private fun fail(r: SpeakerResult.Failed) = _state.update { it.copy(error = speakerAccountMessage(r)) }

    /** One action at a time; each clears the last error and the last result first. */
    private fun run(action: suspend () -> Unit) {
        _state.update { it.copy(busy = true, error = null, result = null) }
        scope.launch {
            try {
                action()
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }
}
