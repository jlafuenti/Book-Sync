package com.booksync

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build
import android.util.Log
import androidx.hilt.work.HiltWorkerFactory
import androidx.work.Configuration
import coil.Coil
import coil.ImageLoader
import com.booksync.data.sync.SyncWorker
import com.booksync.data.util.NetworkMonitor
import com.booksync.diagnostics.CrashContext
import com.booksync.diagnostics.CrashLogHandler
import com.booksync.diagnostics.DiagnosticLogger
import com.google.android.gms.cast.framework.CastContext
import dagger.hilt.android.HiltAndroidApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import javax.inject.Inject

/**
 * The version / device / OS facts a crash report or a problem report needs
 * (issue #230).
 *
 * Lives here, not in `com.booksync.diagnostics`, so that package stays free of
 * Android types and unit-testable: this is the one function that reads
 * [Build] and [BuildConfig], and it has nothing to assert on the JVM.
 */
internal fun deviceCrashContext(): CrashContext = CrashContext(
    versionName = BuildConfig.VERSION_NAME,
    versionCode = BuildConfig.VERSION_CODE,
    deviceManufacturer = Build.MANUFACTURER ?: "unknown",
    deviceModel = Build.MODEL ?: "unknown",
    androidRelease = Build.VERSION.RELEASE ?: "unknown",
    androidSdkInt = Build.VERSION.SDK_INT,
)

/**
 * BookSync Application class.
 * Initializes Hilt dependency injection and WorkManager with Hilt support.
 */
@HiltAndroidApp
class BookSyncApp : Application(), Configuration.Provider {

    companion object {
        const val DIAG_CHANNEL_ID = "booksync_diagnostics"
    }

    @Inject
    lateinit var workerFactory: HiltWorkerFactory

    @Inject
    lateinit var diagnosticLogger: DiagnosticLogger

    /** Same OkHttpClient used by Retrofit — carries AuthInterceptor so Coil can fetch
     *  authenticated cover images from /api/files/covers/{filename}. */
    @Inject
    lateinit var okHttpClient: OkHttpClient

    @Inject
    lateinit var networkMonitor: NetworkMonitor

    /** For refreshing the signed-in user's role at startup (issue #170). */
    @Inject
    lateinit var tokenManager: com.booksync.data.remote.TokenManager

    @Inject
    lateinit var api: com.booksync.data.remote.BookSyncApi

    /**
     * Music Assistant speaker mode (issue #966) is app-wide and in memory, so
     * a sign-out has to end it here: the next account's position writes for
     * that book would otherwise stay suppressed. See [com.booksync.player.speaker.SpeakerSession.followSignOut].
     */
    @Inject
    lateinit var speakerSession: com.booksync.player.speaker.SpeakerSession

    /** Lives as long as the process — this observer must outlive every screen. */
    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onCreate() {
        super.onCreate()

        // Catch what nothing else catches (issue #230). Installed first: an
        // exception thrown by anything below this line is exactly the kind of
        // startup crash the owner would otherwise only learn about from a Play
        // Vitals aggregate days later, if the user shares usage data at all.
        // Delegates to the platform handler, so the process still dies normally.
        CrashLogHandler.install(
            context = deviceCrashContext(),
            appendToLog = diagnosticLogger::appendCrashReport,
        )

        // Clear any leftover "until app closed" diagnostic session from a previous run.
        diagnosticLogger.clearAppCloseMode()

        // Wire Coil with the same auth-capable OkHttpClient that Retrofit uses.
        // This lets AsyncImage fetch /api/files/covers/{filename} with bearer tokens.
        Coil.setImageLoader {
            ImageLoader.Builder(this)
                .okHttpClient(okHttpClient)
                .crossfade(true)
                .build()
        }

        // Create the notification channel for diagnostic status notifications (API 26+).
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                DIAG_CHANNEL_ID,
                "Android Auto Diagnostics",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Shown while diagnostic log collection is active"
                setShowBadge(false)
            }
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(channel)
        }

        // Drain the offline write queue (`pending_sync`).
        //
        // Neither scheduler was called before, so nothing ever ran SyncWorker:
        // the queue only drained if the user happened to open the Library
        // screen (LibraryViewModel's own processPendingSync call). Reconnecting
        // did not flush it, and neither did relaunching — verified on a device,
        // where 366 writes from a morning's listening away from the LAN sat
        // queued until the Library tab was opened.
        SyncWorker.enqueuePeriodicSync(this)

        // ...and drain as soon as the device is actually reachable again, which
        // is the case the periodic run handles badly: getting home mid-session
        // would otherwise wait up to 15 minutes.
        //
        // `isOnline` is a StateFlow, so this also fires once at startup when
        // already online. That is intentional — but it means two runs can
        // overlap, which is why `processPendingSync` holds a mutex. Enqueuing
        // both unconditionally at startup without that guard made the two
        // workers replay the same 366-row queue twice over.
        // Refresh the role for an already-signed-in user (issue #170). The login
        // path fetches it, but an install that upgraded into this build has a
        // stored token and may never log in again — without this its role stays
        // unknown, and unknown means no permission, so an editor would see the
        // library actions disappear. Best-effort and off the main thread; the
        // gate simply stays closed if the server is unreachable.
        appScope.launch {
            runCatching {
                if (!tokenManager.cachedAccessToken().isNullOrEmpty()) {
                    tokenManager.saveRole(api.getMe().role)
                }
            }
        }

        // Signing out ends speaker mode without stopping the speaker: it
        // carries on, writing to the account that started it.
        speakerSession.followSignOut(tokenManager.getAccessToken())

        appScope.launch {
            // StateFlow already conflates duplicates, so this yields the
            // current value (if online) and then each offline -> online edge.
            networkMonitor.isOnline
                .filter { online -> online }
                .collect { SyncWorker.triggerImmediateSync(this@BookSyncApp) }
        }

        // Initialize Cast SDK here so it's ready whether the app is launched by the user
        // or by Android Auto starting the media service directly.
        // Wrapped in try/catch because Cast is unavailable on some devices (e.g. Amazon Fire).
        try {
            CastContext.getSharedInstance(this)
        } catch (e: Exception) {
            Log.d("BookSyncApp", "Cast not available: ${e.message}")
        }
    }

    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder()
            .setWorkerFactory(workerFactory)
            .build()
}
