package com.booksync.di

import com.booksync.data.repository.BookSyncRepository
import com.booksync.player.speaker.ServerPosition
import com.booksync.player.speaker.SpeakerPositionSource
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

/**
 * "Play on Music Assistant speakers" (issue #966): what the speaker session
 * reads when the book comes back to the phone. The server's canonical record,
 * through the same fetch the player's restore uses, and this install's device
 * id, which is how the session tells our own hand-off write from the
 * provider's.
 */
@Module
@InstallIn(SingletonComponent::class)
object SpeakerModule {

    @Provides
    @Singleton
    fun provideSpeakerPositionSource(repository: BookSyncRepository): SpeakerPositionSource =
        object : SpeakerPositionSource {
            override val deviceId: String get() = repository.deviceId

            override suspend fun serverPosition(scope: String, id: Int): ServerPosition? =
                repository.fetchPosition(scope, id).position?.let {
                    ServerPosition(audioPositionMs = it.audio_position_ms, deviceId = it.device_id)
                }
        }
}
