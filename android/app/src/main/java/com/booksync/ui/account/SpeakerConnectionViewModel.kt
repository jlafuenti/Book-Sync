package com.booksync.ui.account

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.booksync.data.repository.SpeakerRepository
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject

/**
 * The Account screen's "Music Assistant speakers" section (issue #966). Its
 * own view model, as [CastSettingsViewModel] is, so [AccountViewModel] does not
 * grow; everything it does is [SpeakerConnectionModel]'s, tested without
 * Android.
 */
@HiltViewModel
class SpeakerConnectionViewModel @Inject constructor(
    speakers: SpeakerRepository,
) : ViewModel() {
    val model = SpeakerConnectionModel(speakers, viewModelScope)
}
