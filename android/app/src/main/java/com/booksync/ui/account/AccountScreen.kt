package com.booksync.ui.account

import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.widget.Toast
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import com.booksync.data.auth.canChangeOwnAccount
import com.booksync.diagnostics.COMMUNITY_DISCORD_URL
import com.booksync.diagnostics.REPORT_PROBLEM_DISCORD_FORUM
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Logout
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.OpenInBrowser
import com.booksync.player.castAddressLine
import com.booksync.player.castFallbackLine
import com.booksync.player.speaker.speakerConnectionFacts
import com.booksync.player.speaker.speakerLinkWarning
import com.booksync.player.speaker.speakerTokenCopy
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.material3.Button
import androidx.compose.material3.CenterAlignedTopAppBar
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.net.toUri
import androidx.hilt.navigation.compose.hiltViewModel
import com.booksync.data.remote.normalizeServerUrl
import com.booksync.BuildConfig
import com.booksync.R
import com.booksync.ui.components.ActionRow
import com.booksync.ui.theme.Tandem
import com.booksync.ui.theme.TandemTheme
import androidx.activity.ComponentActivity
import androidx.compose.foundation.lazy.rememberLazyListState
import com.booksync.ui.tour.TourState
import com.booksync.ui.tour.TourViewModel
import com.booksync.ui.tour.TourAnchor
import com.booksync.ui.tour.tourAnchor
import kotlinx.coroutines.launch

// ---------------------------------------------------------------------------
// Theme swatch colors — locked to match each TandemTheme's accent (mirrors
// the swatches on the web Account page).
// ---------------------------------------------------------------------------

private val themeSwatchColors = mapOf(
    TandemTheme.BLUEPRINT    to Color(0xFF7C3AED),
    TandemTheme.FOREST_NIGHT to Color(0xFF22C55E),
    TandemTheme.EMBER        to Color(0xFFF59E0B),
    TandemTheme.AURORA       to Color(0xFF06B6D4),
    TandemTheme.SLATE        to Color(0xFF38BDF8),
)

/**
 * Account tab — bottom-nav destination. Replaces the old overlay [SettingsScreen].
 *
 * Sections (top → bottom):
 *   1. User card   — avatar, username, "Change password" button
 *   2. Appearance  — 5 theme swatches (persists to DataStore + server)
 *   3. Storage     — auto-cleanup toggles, "Clear all downloads"
 *   4. Diagnostics — Auto / App log capture (overlay)
 *   5. About       — version + build
 *   6. Logout      — destructive-tinted button
 *
 * @param onDiagnosticsAuto / [onDiagnosticsApp] navigate to `diagnostics/{channel}`
 * @param onClearAllDownloads wired by BookSyncNavigation to the DownloadedViewModel
 * @param onReplayTour "Replay the walkthrough" in the Help section (issue #597) — wired by
 *   BookSyncNavigation to `TourController.start()`, the same idiom as [onDiagnosticsApp].
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AccountScreen(
    onDiagnosticsAuto: () -> Unit,
    onDiagnosticsApp: () -> Unit,
    onClearAllDownloads: () -> Unit = {},
    onReplayTour: () -> Unit = {},
    viewModel: AccountViewModel = hiltViewModel(),
    speakerViewModel: SpeakerConnectionViewModel = hiltViewModel(),
) {
    val colors = Tandem.colors
    val autoCleanupEbooks    by viewModel.autoCleanupEbooks.collectAsState()
    val autoCleanupAudiobooks by viewModel.autoCleanupAudiobooks.collectAsState()
    val syncMapWithEbook      by viewModel.syncMapWithEbook.collectAsState()
    val syncMapWifiOnly       by viewModel.syncMapWifiOnly.collectAsState()
    val syncMapStorage        by viewModel.syncMapStorage.collectAsState()
    val appTheme              by viewModel.appTheme.collectAsState()
    val user                  by viewModel.user.collectAsState()
    val isOnline              by viewModel.isOnline.collectAsState()
    val serverUrl             by viewModel.serverUrl.collectAsState()
    val deviceName             by viewModel.deviceName.collectAsState()

    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()

    // Issue #963: the shared demo account cannot change itself; the server
    // refuses it, so the controls are not offered.
    val canChangeAccount = canChangeOwnAccount(user?.role)

    val speakerModel = speakerViewModel.model
    val speakerUi by speakerModel.state.collectAsState()
    LaunchedEffect(user?.role, user != null) {
        val known = user ?: return@LaunchedEffect
        speakerModel.load(isDemo = !canChangeOwnAccount(known.role))
    }
    var showChangePassword     by remember { mutableStateOf(false) }
    var confirmLogout          by remember { mutableStateOf(false) }
    var confirmLogoutAll       by remember { mutableStateOf(false) }
    var confirmClearDownloads  by remember { mutableStateOf(false) }
    var confirmClearSyncData   by remember { mutableStateOf(false) }
    var showDeleteAccount      by remember { mutableStateOf(false) }
    // Issue #715: Report a problem asks where the report goes.
    var showReportChoice       by remember { mutableStateOf(false) }
    val dialogContext = LocalContext.current

    if (showReportChoice) {
        AlertDialog(
            onDismissRequest = { showReportChoice = false },
            title = { Text(stringResource(R.string.account_report_problem)) },
            text = { Text(stringResource(R.string.report_problem_choose_body, REPORT_PROBLEM_DISCORD_FORUM)) },
            // Email stays the default: it is the route that carries the logs.
            confirmButton = {
                TextButton(onClick = {
                    showReportChoice = false
                    viewModel.shareProblemReport { intent -> dialogContext.startActivity(intent) }
                }) { Text(stringResource(R.string.report_problem_email)) }
            },
            dismissButton = {
                TextButton(onClick = {
                    showReportChoice = false
                    reportToDiscord(dialogContext, viewModel.problemReportTextForDiscord())
                }) { Text(stringResource(R.string.report_problem_discord)) }
            },
            containerColor = colors.bgSecondary,
        )
    }

    if (showDeleteAccount) {
        DeleteAccountDialog(
            isOnline = isOnline,
            onDismiss = { showDeleteAccount = false },
        )
    }

    if (showChangePassword) {
        ChangePasswordSheet(
            isOnline = isOnline,
            onDismiss = { showChangePassword = false },
            onSuccess = {
                showChangePassword = false
                scope.launch { snackbar.showSnackbar("Password updated") }
            },
        )
    }

    if (confirmLogout) {
        ConfirmDialog(
            title = "Log out?",
            message = "You'll need to sign in again to access your library.",
            confirmLabel = "Log out",
            destructive = true,
            onConfirm = {
                confirmLogout = false
                viewModel.logout()
            },
            onDismiss = { confirmLogout = false },
        )
    }

    // Issue #250. Separate confirm from "Log out?" on purpose: this one cannot
    // be undone from here and takes down every other device too, including one
    // that is mid-book with positions it has not pushed yet
    // (docs/position-sync-contract.md).
    if (confirmLogoutAll) {
        ConfirmDialog(
            title = "Sign out everywhere?",
            message = "This ends every session on your account — this phone, the web app, and any " +
                "other device. Use it if a device has been lost. A signed-out device cannot send " +
                "reading positions it has not synced yet; they wait on that device until it signs " +
                "in again.",
            confirmLabel = "Sign out everywhere",
            destructive = true,
            onConfirm = {
                confirmLogoutAll = false
                viewModel.logoutAll()
            },
            onDismiss = { confirmLogoutAll = false },
        )
    }

    if (confirmClearDownloads) {
        ConfirmDialog(
            title = "Clear all downloads?",
            message = "Every downloaded ebook and audiobook will be removed from this device. Your progress stays safe on the server.",
            confirmLabel = "Clear downloads",
            destructive = true,
            onConfirm = {
                confirmClearDownloads = false
                onClearAllDownloads()
                scope.launch { snackbar.showSnackbar("Downloads cleared") }
            },
            onDismiss = { confirmClearDownloads = false },
        )
    }

    // Issue #678: local sync-map cache only, never user content — the maps
    // are freely re-fetched by downloading again or "Refresh sync data".
    if (confirmClearSyncData) {
        ConfirmDialog(
            title = "Clear sync data?",
            message = "Every cached sync map will be removed from this device. Downloading a book again, " +
                "or using \"Refresh sync data\" for it, fetches it back.",
            confirmLabel = "Clear sync data",
            destructive = true,
            onConfirm = {
                confirmClearSyncData = false
                viewModel.clearAllSyncMaps()
                scope.launch { snackbar.showSnackbar("Sync data cleared") }
            },
            onDismiss = { confirmClearSyncData = false },
        )
    }

    Scaffold(
        topBar = {
            CenterAlignedTopAppBar(
                title = {
                    Text(
                        "Account",
                        color = colors.textPrimary,
                        fontSize = 18.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                },
                colors = TopAppBarDefaults.centerAlignedTopAppBarColors(
                    containerColor = colors.bgSecondary,
                    titleContentColor = colors.textPrimary,
                ),
            )
        },
        snackbarHost = { SnackbarHost(snackbar) },
        containerColor = colors.bgPrimary,
    ) { padding ->
        // The walkthrough (issue #597) spotlights sections of this lazy list;
        // an item below the fold is not composed, so scroll to it first.
        val tour: TourViewModel = hiltViewModel(LocalContext.current as ComponentActivity)
        val tourState by tour.controller.state.collectAsState()
        val wantedSection = (tourState as? TourState.Running)?.step?.anchor?.let {
            accountSectionIndex(it, speakerSectionVisible = speakerUi.visible)
        }
        val listState = rememberLazyListState()
        LaunchedEffect(wantedSection) {
            wantedSection?.let { listState.animateScrollToItem(it) }
        }
        LazyColumn(
            state = listState,
            modifier = Modifier
                .padding(padding)
                .fillMaxSize(),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            item {
                UserCard(
                    username = user?.username ?: "Loading…",
                    email = user?.email,
                    isOnline = isOnline,
                    canChangePassword = canChangeAccount,
                    onChangePassword = { showChangePassword = true },
                )
            }

            item { SectionTitle("Appearance") }
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard)
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text(
                        "Color theme",
                        color = colors.textPrimary,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Medium,
                    )
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(14.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        TandemTheme.entries.forEach { theme ->
                            ThemeSwatch(
                                color = themeSwatchColors[theme] ?: Color.Gray,
                                selected = theme == appTheme,
                                onClick = { viewModel.setTheme(theme) },
                            )
                        }
                    }
                    Text(
                        "Current: ${appTheme.label}",
                        color = colors.textMuted,
                        fontSize = 12.sp,
                    )
                }
            }

            item { SectionTitle("Storage") }
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .tourAnchor(TourAnchor.AccountStorage)
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard),
                ) {
                    ToggleRow(
                        title = "Auto-cleanup ebooks",
                        description = "Remove downloaded ebooks after you finish them.",
                        checked = autoCleanupEbooks,
                        onCheckedChange = viewModel::setAutoCleanupEbooks,
                    )
                    Divider()
                    ToggleRow(
                        title = "Auto-cleanup audiobooks",
                        description = "Remove downloaded audiobooks after you finish them.",
                        checked = autoCleanupAudiobooks,
                        onCheckedChange = viewModel::setAutoCleanupAudiobooks,
                    )
                    Divider()
                    // Issue #655: the sync map is often bigger than the ebook it
                    // describes, so downloading it is worth a setting of its own
                    // rather than always bundling it into an ebook-only download.
                    ToggleRow(
                        title = "Download sync maps with the ebook",
                        description = "Also fetch this book's sync data when you download just the " +
                            "ebook, so chapter-position sync is ready without a later connection.",
                        checked = syncMapWithEbook,
                        onCheckedChange = viewModel::setSyncMapWithEbook,
                    )
                    Divider()
                    ToggleRow(
                        title = "Only download sync maps over Wi-Fi",
                        description = "Sync data can run several megabytes. Turning this off lets it " +
                            "download over cellular too — leave it on and a book that hasn't synced " +
                            "over Wi-Fi yet may resume at an older position until it can.",
                        checked = syncMapWifiOnly,
                        onCheckedChange = viewModel::setSyncMapWifiOnly,
                    )
                    Divider()
                    ActionRow(
                        title = "Clear all downloads",
                        description = "Delete every downloaded file. Progress stays on the server.",
                        destructive = true,
                        onClick = { confirmClearDownloads = true },
                    )
                    Divider()
                    // Issue #678: sync maps now follow the last download —
                    // this line is the one place a user sees how much of the
                    // per-device cache is left and can drop all of it.
                    ActionRow(
                        title = syncDataStorageTitle(syncMapStorage.pairCount, syncMapStorage.approxBytes),
                        description = "Cached chapter-position data. Removed automatically for streamed " +
                            "books once you stop reading or listening; kept for downloaded ones. " +
                            "Tap to clear it all now.",
                        destructive = true,
                        onClick = { confirmClearSyncData = true },
                    )
                }
            }

            item { SectionTitle("Device") }
            item {
                var deviceNameEdit by remember(deviceName) { mutableStateOf(deviceName) }
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard)
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    OutlinedTextField(
                        value = deviceNameEdit,
                        onValueChange = { if (it.length <= 60) deviceNameEdit = it },
                        label = { Text("Device name") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    )
                    Button(
                        onClick = { viewModel.setDeviceName(deviceNameEdit.trim()) },
                        enabled = deviceNameEdit.isNotBlank() && deviceNameEdit.trim() != deviceName,
                        modifier = Modifier.fillMaxWidth().height(44.dp),
                    ) {
                        Text("Save")
                    }
                    Text(
                        "Shown to your other devices in Session History (e.g. \"Kitchen Pixel\").",
                        color = colors.textMuted,
                        fontSize = 12.sp,
                    )
                    Text(
                        "Reset to default",
                        color = colors.accent,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.clickable { viewModel.resetDeviceName() },
                    )
                }
            }

            item { SectionTitle("Google Cast") }
            item { CastSettingsCard() }

            // Issue #966: right below Google Cast, the other way to play on a
            // speaker. Only once an admin has made it available, never for the
            // demo account (not even asked), and only after the user is known,
            // so a demo visitor is never mistaken for an ordinary one. It comes
            // and goes, so accountSectionIndex is told whether it is shown.
            if (speakerUi.visible) {
                item { SectionTitle("Music Assistant speakers") }
                item {
                    SpeakerConnectionCard(
                        ui = speakerUi,
                        username = user?.username,
                        model = speakerModel,
                    )
                }
            }

            item { SectionTitle("Diagnostics") }
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard),
                ) {
                    ActionRow(
                        title = "Android Auto logs",
                        description = "Capture events from the in-car experience.",
                        onClick = onDiagnosticsAuto,
                    )
                    Divider()
                    ActionRow(
                        title = "Tandem app logs",
                        description = "Capture in-app events for support.",
                        onClick = onDiagnosticsApp,
                    )
                    Divider()
                    // Issue #230. The only route by which a stack trace reaches
                    // the person who can fix it: there is no crash SDK, and Play
                    // Vitals only reports users who share usage data.
                    val reportContext = LocalContext.current
                    ActionRow(
                        title = stringResource(R.string.account_report_problem),
                        description = stringResource(R.string.account_report_problem_desc),
                        // Issue #715: email (with logs) or Discord (text only).
                        onClick = { showReportChoice = true },
                    )
                    Divider()
                    // Issue #714: the project's community Discord.
                    ActionRow(
                        title = stringResource(R.string.account_community_discord),
                        description = stringResource(R.string.account_community_discord_desc),
                        onClick = { openCommunityDiscord(reportContext) },
                    )
                }
            }

            item { SectionTitle("About") }
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard)
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    AboutRow("Version", BuildConfig.VERSION_NAME)
                    AboutRow("Build",   BuildConfig.VERSION_CODE.toString())
                }
            }

            item { SectionTitle("Server") }
            item {
                val context = LocalContext.current
                var serverUrlEdit by remember(serverUrl) { mutableStateOf(serverUrl) }
                // Issue #149: a refused URL leaves the app running on the old server,
                // so the failure has to be said out loud — nothing else changes.
                val serverUrlError by viewModel.serverUrlError.collectAsState()
                // The field is only `remember`ed while the error lives in the
                // ViewModel, so scrolling this LazyColumn item out and back — or a
                // rotation — resets the text to the stored value and leaves the red
                // border and message describing input that is no longer there.
                LaunchedEffect(Unit) { viewModel.clearServerUrlError() }
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .tourAnchor(TourAnchor.AccountServer)
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard)
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    OutlinedTextField(
                        value = serverUrlEdit,
                        onValueChange = {
                            serverUrlEdit = it
                            viewModel.clearServerUrlError()
                        },
                        label = { Text("Server URL") },
                        singleLine = true,
                        isError = serverUrlError != null,
                        modifier = Modifier.fillMaxWidth(),
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Uri,
                            imeAction = ImeAction.Done,
                        ),
                    )
                    Button(
                        onClick = { viewModel.saveServerUrl(serverUrlEdit.trim()) },
                        // Normalized comparison: retyping the same server without
                        // its scheme must not kill and relaunch the process for a
                        // value that ends up identical. Still enabled when it does
                        // not normalize, so the button can surface the error.
                        enabled = serverUrlEdit.isNotBlank() &&
                            normalizeServerUrl(serverUrlEdit).let { it == null || it != serverUrl },
                        modifier = Modifier.fillMaxWidth().height(44.dp),
                    ) {
                        Text("Save")
                    }
                    Text(
                        serverUrlError ?: "Changing this signs you out; the new server applies immediately.",
                        color = if (serverUrlError != null) colors.statusError else colors.textMuted,
                        fontSize = 12.sp,
                    )
                }
            }

            item { SectionTitle("Help") }
            item {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard)
                        // Track A's one Compose anchor (issue #597) — the rest are Track B/C's.
                        .tourAnchor(TourAnchor.AccountReplayTour),
                ) {
                    ActionRow(
                        title = "Replay the walkthrough",
                        description = "About five minutes, on your own library.",
                        onClick = onReplayTour,
                    )
                }
            }

            // Shortcut into the browser-based version of Book Sync, for uploads /
            // admin operations that aren't surfaced in the Android client yet.
            item {
                val context = LocalContext.current
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.bgCard),
                ) {
                    ActionRow(
                        title = "Open web app",
                        description = "Launch Tandem in your browser.",
                        trailingIcon = Icons.Default.OpenInBrowser,
                        onClick = {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW, serverUrl.toUri())
                            )
                        },
                    )
                }
            }

            item {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(Tandem.shapes.card)
                        .background(colors.statusError.copy(alpha = 0.12f))
                        .clickable { confirmLogout = true }
                        .padding(vertical = 14.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(
                            Icons.AutoMirrored.Filled.Logout,
                            contentDescription = null,
                            tint = colors.statusError,
                            modifier = Modifier.size(18.dp),
                        )
                        Spacer(Modifier.width(10.dp))
                        Text(
                            "Log out",
                            color = colors.statusError,
                            fontSize = 14.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                }
            }

            // Issue #963: neither is offered to the shared demo account.
            if (canChangeAccount) {
                // Sign out everywhere (issue #250). Under Log out, and quieter than
                // it: the per-device sign-out is the one people want, this is the
                // one for a lost device. It is also the only normal user action
                // that still bumps `token_version`.
                item {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(Tandem.shapes.card)
                            .background(colors.bgCard),
                    ) {
                        ActionRow(
                            title = "Sign out everywhere",
                            description = "End every session on this account, on all devices.",
                            destructive = true,
                            onClick = { confirmLogoutAll = true },
                        )
                    }
                }

                // Danger zone. Play requires an in-app deletion path for any app
                // that can create an account (issue #146), and Tandem's login
                // screen offers "Request access". Kept below Log out, in its own
                // section, and behind a typed confirmation — the two rows do very
                // different things and sit a few millimetres apart.
                item { SectionTitle("Danger zone") }
                item {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(Tandem.shapes.card)
                            .background(colors.bgCard),
                    ) {
                        ActionRow(
                            title = stringResource(R.string.delete_account_title),
                            description = stringResource(R.string.delete_account_row_description),
                            destructive = true,
                            onClick = { showDeleteAccount = true },
                        )
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Subcomponents
// ---------------------------------------------------------------------------

/**
 * The cast port (issue #931). Saved when the field loses focus or on Done; an
 * entry that is not a port in 1024..65535 is refused and the saved value shown
 * again. The address line is what a firewall rule has to allow, so it can be
 * written from the phone without reading logcat.
 */
@Composable
private fun CastSettingsCard(viewModel: CastSettingsViewModel = hiltViewModel()) {
    val colors = Tandem.colors
    val port by viewModel.port.collectAsState()
    val portError by viewModel.portError.collectAsState()
    val liveAddress by viewModel.serverAddress.collectAsState()
    // The Wi-Fi address can change while the screen is open, but a rule is written
    // against whatever the phone has when it is looked at; no live updates needed.
    val wifiIp = remember { viewModel.wifiIp() }
    var edit by remember(port) { mutableStateOf(port.toString()) }
    var wasFocused by remember { mutableStateOf(false) }
    val focusManager = LocalFocusManager.current

    fun commit() {
        if (!viewModel.commitPort(edit)) edit = port.toString()
    }

    LaunchedEffect(Unit) { viewModel.clearPortError() }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(Tandem.shapes.card)
            .background(colors.bgCard)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        OutlinedTextField(
            value = edit,
            onValueChange = { text ->
                edit = text.filter { it.isDigit() }.take(5)
                viewModel.clearPortError()
            },
            label = { Text("Cast port") },
            singleLine = true,
            isError = portError != null,
            modifier = Modifier
                .fillMaxWidth()
                .onFocusChanged { state ->
                    if (wasFocused && !state.isFocused) commit()
                    wasFocused = state.isFocused
                },
            keyboardOptions = KeyboardOptions(
                keyboardType = KeyboardType.Number,
                imeAction = ImeAction.Done,
            ),
            keyboardActions = KeyboardActions(onDone = {
                commit()
                focusManager.clearFocus()
            }),
        )
        if (portError != null) {
            Text(portError.orEmpty(), color = colors.statusError, fontSize = 12.sp)
        }
        Text(castAddressLine(wifiIp, port), color = colors.textPrimary, fontSize = 13.sp)
        liveAddress?.takeIf { it.usingFallbackPort }?.let { live ->
            Text(castFallbackLine(live.port, port), color = colors.textSecondary, fontSize = 12.sp)
        }
        Text(
            "Casting plays the downloaded file from this phone over Wi-Fi. If your network keeps " +
                "speakers on their own VLAN, allow them to reach this phone on this port. " +
                "A new port applies at the next cast.",
            color = colors.textMuted,
            fontSize = 12.sp,
        )
    }
}

/**
 * "Play on Music Assistant speakers" (issue #966), mirroring the web's
 * `SpeakerConnection.jsx`: this person's switch first, and the token controls
 * once it is on.
 *
 * The token lives only in this composition: `remember`, never
 * `rememberSaveable`, so it is not written into saved instance state, and it is
 * cleared as soon as the server accepts it. The server never sends it back,
 * so the field always starts empty.
 */
@Composable
private fun SpeakerConnectionCard(
    ui: SpeakerConnectionUi,
    username: String?,
    model: SpeakerConnectionModel,
) {
    val colors = Tandem.colors
    val status = ui.status ?: return
    var token by remember { mutableStateOf("") }
    // A token saved from the web is the one this app uses too, so with one on
    // file the field stays out of the way until the person asks to replace it.
    var replacing by remember { mutableStateOf(false) }
    val focusManager = LocalFocusManager.current
    val copy = speakerTokenCopy(status.connected)
    val showField = !status.connected || replacing

    fun connect() {
        focusManager.clearFocus()
        model.connect(token) {
            token = ""
            replacing = false
        }
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(Tandem.shapes.card)
            .background(colors.bgCard),
    ) {
        ToggleRow(
            title = "Play on Music Assistant speakers",
            description = "Hand the audiobook you are listening to over to a speaker that Music " +
                "Assistant plays to, from the full player.",
            checked = status.enabled,
            onCheckedChange = { if (!ui.busy) model.setEnabled(it) },
        )
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 16.dp, end = 16.dp, bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            ui.error?.let { Text(it, color = colors.statusError, fontSize = 13.sp) }
            if (!ui.showTokenControls) return@Column

            Text(
                copy.status,
                color = if (status.connected) colors.statusSuccess else colors.textPrimary,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
            )
            ui.result?.let { result ->
                Text(speakerConnectionFacts(result), color = colors.statusSuccess, fontSize = 13.sp)
                speakerLinkWarning(result, username)?.let { warning ->
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(
                            warning.title,
                            color = colors.statusWarning,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                        warning.body?.let { Text(it, color = colors.textPrimary, fontSize = 12.sp) }
                        Text(warning.where, color = colors.textSecondary, fontSize = 12.sp)
                    }
                }
            }
            Text(copy.help, color = colors.textMuted, fontSize = 12.sp)
            if (showField) {
                OutlinedTextField(
                    value = token,
                    onValueChange = { token = it },
                    label = { Text(copy.fieldLabel) },
                    singleLine = true,
                    enabled = !ui.busy,
                    visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Password,
                        autoCorrectEnabled = false,
                        imeAction = ImeAction.Done,
                    ),
                    keyboardActions = KeyboardActions(onDone = { connect() }),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (showField) {
                    Button(onClick = { connect() }, enabled = token.isNotBlank() && !ui.busy) {
                        Text(if (ui.busy) "Checking…" else copy.submitLabel)
                    }
                }
                if (status.connected && replacing) {
                    TextButton(
                        onClick = {
                            token = ""
                            replacing = false
                        },
                        enabled = !ui.busy,
                    ) {
                        Text("Cancel")
                    }
                }
                if (status.connected && !replacing) {
                    TextButton(onClick = { model.check() }, enabled = !ui.busy) {
                        Text("Check connection")
                    }
                    TextButton(onClick = { replacing = true }, enabled = !ui.busy) {
                        Text("Replace token")
                    }
                    TextButton(onClick = { model.disconnect() }, enabled = !ui.busy) {
                        Text("Disconnect")
                    }
                }
            }
        }
    }
}

@Composable
private fun SectionTitle(label: String) {
    val colors = Tandem.colors
    Text(
        text = label.uppercase(),
        color = colors.textSecondary,
        fontSize = 11.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = 0.8.sp,
        modifier = Modifier.padding(start = 4.dp, top = 4.dp),
    )
}

@Composable
private fun UserCard(
    username: String,
    email: String?,
    isOnline: Boolean,
    canChangePassword: Boolean,
    onChangePassword: () -> Unit,
) {
    val colors = Tandem.colors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(Tandem.shapes.card)
            .background(colors.bgCard)
            .padding(16.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            // Avatar (initials fallback)
            Box(
                modifier = Modifier
                    .size(56.dp)
                    .clip(CircleShape)
                    .background(colors.accent.copy(alpha = 0.20f)),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = username.take(1).uppercase(),
                    color = colors.accent,
                    fontSize = 22.sp,
                    fontWeight = FontWeight.Bold,
                )
            }
            Spacer(Modifier.width(14.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    username,
                    color = colors.textPrimary,
                    fontSize = 17.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                if (!email.isNullOrBlank()) {
                    Text(
                        email,
                        color = colors.textSecondary,
                        fontSize = 13.sp,
                    )
                }
            }
        }
        Spacer(Modifier.height(14.dp))
        if (canChangePassword) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(Tandem.shapes.button)
                    .background(colors.accent.copy(alpha = 0.15f))
                    .clickable(enabled = isOnline, onClick = onChangePassword)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    Icons.Default.Key,
                    contentDescription = null,
                    tint = if (isOnline) colors.accent else colors.textMuted,
                    modifier = Modifier.size(18.dp),
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    if (isOnline) "Change password" else "Change password (offline)",
                    color = if (isOnline) colors.accent else colors.textMuted,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Spacer(Modifier.weight(1f))
                Icon(
                    Icons.Default.ChevronRight,
                    contentDescription = null,
                    tint = if (isOnline) colors.accent else colors.textMuted,
                    modifier = Modifier.size(18.dp),
                )
            }
        } else {
            // Issue #963: the shared demo account; its password is published.
            Text(
                stringResource(R.string.account_demo_note),
                color = colors.textSecondary,
                fontSize = 13.sp,
            )
        }
    }
}

@Composable
private fun ThemeSwatch(
    color: Color,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val borderColor = if (selected) Tandem.colors.textPrimary else Color.Transparent
    Box(
        modifier = Modifier
            .size(38.dp)
            .clip(CircleShape)
            .background(color)
            .border(3.dp, borderColor, CircleShape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        if (selected) {
            Text(
                text = "✓",
                color = if (color.luminance() > 0.4f) Color.Black else Color.White,
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}

@Composable
private fun ToggleRow(
    title: String,
    description: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    val colors = Tandem.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, color = colors.textPrimary, fontSize = 14.sp, fontWeight = FontWeight.Medium)
            Text(description, color = colors.textSecondary, fontSize = 12.sp)
        }
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            colors = SwitchDefaults.colors(
                checkedThumbColor = Color.White,
                checkedTrackColor = colors.accent,
                uncheckedThumbColor = colors.textMuted,
                uncheckedTrackColor = colors.bgInput,
                uncheckedBorderColor = colors.border,
            ),
        )
    }
}


@Composable
private fun AboutRow(label: String, value: String) {
    val colors = Tandem.colors
    Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = colors.textSecondary, fontSize = 13.sp, modifier = Modifier.weight(1f))
        Text(value, color = colors.textPrimary, fontSize = 13.sp, fontWeight = FontWeight.Medium)
    }
}

@Composable
private fun Divider() {
    val colors = Tandem.colors
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .height(1.dp)
            .background(colors.border),
    )
}


@Composable
private fun ConfirmDialog(
    title: String,
    message: String,
    confirmLabel: String,
    destructive: Boolean,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = Tandem.colors
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title, color = colors.textPrimary, fontWeight = FontWeight.SemiBold) },
        text = { Text(message, color = colors.textSecondary) },
        confirmButton = {
            androidx.compose.material3.TextButton(onClick = onConfirm) {
                Text(
                    confirmLabel,
                    color = if (destructive) colors.statusError else colors.accent,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        },
        dismissButton = {
            androidx.compose.material3.TextButton(onClick = onDismiss) {
                Text("Cancel", color = colors.textSecondary)
            }
        },
        containerColor = colors.bgSecondary,
    )
}

/**
 * Opens the project's community Discord (issue #714) in whatever handles the
 * link: the Discord app when installed, otherwise a browser.
 *
 * `startActivity` throws `ActivityNotFoundException` when nothing resolves a web
 * link (a device with no browser, such as the test emulator), so that is caught
 * and explained rather than allowed to crash the Account screen.
 */
internal fun openCommunityDiscord(context: Context) {
    val intent = Intent(Intent.ACTION_VIEW, COMMUNITY_DISCORD_URL.toUri())
    try {
        context.startActivity(intent)
    } catch (_: ActivityNotFoundException) {
        Toast.makeText(context, R.string.account_community_no_app, Toast.LENGTH_LONG).show()
    }
}

/**
 * Report a problem on Discord (issue #715): the report goes on the clipboard,
 * a toast says where to paste it, and the community Discord opens. It does not
 * share into the Discord app, which is what failed on a tester's first try, and
 * it works without the Discord app installed (a browser opens the invite).
 */
internal fun reportToDiscord(context: Context, reportText: String) {
    val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    clipboard.setPrimaryClip(ClipData.newPlainText("Tandem problem report", reportText))
    Toast.makeText(
        context,
        context.getString(R.string.report_problem_discord_copied, REPORT_PROBLEM_DISCORD_FORUM),
        Toast.LENGTH_LONG,
    ).show()
    openCommunityDiscord(context)
}
