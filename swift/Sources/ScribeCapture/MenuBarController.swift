// MenuBarController — the consent surface.
//
// Requirement, not decoration (PROJECT_BRIEF "Consent"): whether you are being
// recorded must be knowable at a glance, without thinking. So the two states use
// different SHAPES, not a colour shift: a filled red record dot while recording,
// an outlined waveform while idle. Plus a live elapsed timer in the menu bar, so
// a forgotten recording is visibly counting.

import AppKit
import Foundation
import UserNotifications

@MainActor
final class MenuBarController: NSObject {
    /// Menu item tags. Named because `render` drives visibility by tag and a
    /// bare integer there is how a menu quietly stops matching its state.
    private enum Tag {
        static let startTeams = 10
        static let startInPerson = 11
        static let startOther = 12
        static let stop = 13
        static let discard = 14
        /// Every item that only makes sense while idle.
        static let startItems = [startTeams, startInPerson, startOther]
    }

    private let statusItem: NSStatusItem
    private let controller: RecordingController
    private let config: Config
    private var tickTimer: Timer?
    private var otherMenu: NSMenu?

    init(controller: RecordingController, config: Config) {
        self.controller = controller
        self.config = config
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        super.init()
        controller.delegate = self
        buildMenu()
        render(isRecording: false, since: nil)
    }

    private func buildMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: "scribe", action: nil, keyEquivalent: "").isEnabled = false
        menu.addItem(.separator())

        // Three situations, not three mechanisms. Nothing here can refuse for a
        // reason the user would have to understand: "Teams meeting" falls back
        // to the room if the call has no audio yet, and "In person meeting"
        // needs nothing but the microphone.
        let teams = NSMenuItem(title: "Teams meeting",
                               action: #selector(startTeams), keyEquivalent: "")
        teams.target = self
        teams.tag = Tag.startTeams
        menu.addItem(teams)

        let inPerson = NSMenuItem(title: "In person meeting",
                                  action: #selector(startInPerson), keyEquivalent: "")
        inPerson.target = self
        inPerson.tag = Tag.startInPerson
        menu.addItem(inPerson)

        let other = NSMenuItem(title: "Other", action: nil, keyEquivalent: "")
        other.tag = Tag.startOther
        let otherMenu = NSMenu()
        // Populated when it opens, not at launch: the HAL's process list is a
        // live snapshot and the menu is built exactly once.
        otherMenu.delegate = self
        other.submenu = otherMenu
        self.otherMenu = otherMenu
        menu.addItem(other)

        let stop = NSMenuItem(title: "Stop and save recording",
                              action: #selector(stopRecording), keyEquivalent: "")
        stop.target = self
        stop.tag = Tag.stop
        menu.addItem(stop)

        let discard = NSMenuItem(title: "Discard recording",
                                 action: #selector(discardRecording), keyEquivalent: "")
        discard.target = self
        discard.tag = Tag.discard
        menu.addItem(discard)

        menu.addItem(.separator())
        let reveal = NSMenuItem(title: "Open inbox…", action: #selector(openInbox), keyEquivalent: "")
        reveal.target = self
        menu.addItem(reveal)
        let logs = NSMenuItem(title: "Open log…", action: #selector(openLog), keyEquivalent: "")
        logs.target = self
        menu.addItem(logs)
        let permissions = NSMenuItem(title: "Check audio permissions…",
                                     action: #selector(openPermissions), keyEquivalent: "")
        permissions.target = self
        menu.addItem(permissions)
        let login = NSMenuItem(title: "Start at login",
                               action: #selector(toggleLoginItem), keyEquivalent: "")
        login.target = self
        login.tag = 3
        menu.addItem(login)

        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Quit scribe", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        menu.delegate = self
        statusItem.menu = menu
        refreshLoginItem()
    }

    /// One status read, then branch. Reading `SMAppService.status` is a synchronous
    /// round trip to backgroundtaskmanagementd on the main thread, and two reads can
    /// disagree — which on the consent surface would mean showing the user a lie.
    private func refreshLoginItem() {
        guard let item = statusItem.menu?.item(withTag: 3) else { return }
        switch LoginItem.state {
        case .enabled:
            item.title = "Start at login"
            item.state = .on
            item.toolTip = nil
        case .blocked:
            // Registered but switched off in System Settings. Flattening that into an
            // unchecked box would misreport it as "scribe is not set to start" when the
            // truth is "scribe is set to start and the system is refusing".
            item.title = "Start at login (blocked in System Settings)"
            item.state = .mixed
            item.toolTip = "Allow scribe in System Settings → General → Login Items & Extensions"
        case .disabled:
            item.title = "Start at login"
            item.state = .off
            item.toolTip = nil
        case .missingBundle:
            item.title = "Start at login (reinstall needed)"
            item.state = .off
            item.toolTip = "The registered copy of scribe is gone — reinstall to /Applications"
        }
    }

    private func render(isRecording: Bool, since: Date?) {
        guard let button = statusItem.button else { return }
        let symbol = isRecording ? "record.circle.fill" : "waveform"
        let starting = isRecording && since == nil
        let description = starting ? "scribe: starting" : (isRecording ? "scribe: RECORDING" : "scribe: idle")
        var image = NSImage(systemSymbolName: symbol, accessibilityDescription: description)

        if isRecording {
            // Force red with a palette configuration rather than a template +
            // tint: a non-template image ignores contentTintColor and renders
            // black, which is nearly invisible on a dark menu bar. Bigger and
            // bolder too — this is the consent surface, it must be unmissable.
            let configuration = NSImage.SymbolConfiguration(
                pointSize: 15, weight: .bold)
                .applying(NSImage.SymbolConfiguration(paletteColors: [.systemRed]))
            image = image?.withSymbolConfiguration(configuration)
            image?.isTemplate = false
        } else {
            // Template: adapts to light/dark menu bar automatically.
            image?.isTemplate = true
        }
        button.image = image
        button.contentTintColor = nil
        button.toolTip = description

        if isRecording {
            let text = since.map { start in
                let elapsed = max(0, Int(Date().timeIntervalSince(start)))
                return String(format: " %d:%02d", elapsed / 60, elapsed % 60)
            } ?? " Starting…"
            // Red, bold, monospaced digits so the timer neither flickers in
            // width nor fades into the menu bar.
            button.attributedTitle = NSAttributedString(string: text, attributes: [
                .foregroundColor: NSColor.systemRed,
                .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .bold),
            ])
        } else {
            button.attributedTitle = NSAttributedString(string: controller.isSaving ? " Saving…" : "")
        }

        if starting { button.window?.displayIfNeeded() }
        if let menu = statusItem.menu {
            // Start items and stop/discard are mutually exclusive: offering
            // "Teams meeting" mid-recording invites a click that silently does
            // nothing (beginCapture guards on isRecording).
            for tag in Tag.startItems { menu.item(withTag: tag)?.isHidden = isRecording }
            menu.item(withTag: Tag.stop)?.isHidden = !isRecording
            menu.item(withTag: Tag.discard)?.isHidden = !isRecording
        }
    }

    private func startTicking(since: Date) {
        tickTimer?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.controller.recordingSince == since else { return }
                self.render(isRecording: true, since: since)
            }
        }
        // .common: an open menu must not freeze the consent indicator.
        RunLoop.main.add(timer, forMode: .common)
        tickTimer = timer
    }

    // MARK: - Actions

    @objc private func startTeams() {
        controller.startTeams()
    }

    @objc private func startInPerson() {
        controller.startInPerson()
    }

    @objc private func startOtherApp(_ sender: NSMenuItem) {
        guard let app = sender.representedObject as? AudioApp else { return }
        controller.startApp(app.process)
    }

    @objc private func stopRecording() {
        controller.endCapture()
    }

    @objc private func discardRecording() {
        controller.discardCapture()
    }

    @objc private func openInbox() {
        if let config = try? Config.load() {
            NSWorkspace.shared.open(config.inbox)
        }
    }

    @objc private func openLog() {
        if let config = try? Config.load() {
            NSWorkspace.shared.open(config.log)
        }
    }

    /// Launch scribe at login so the menu bar indicator — and the meeting
    /// trigger behind it — is present without anyone remembering to start it.
    @objc private func toggleLoginItem() {
        defer { refreshLoginItem() }

        if LoginItem.state == .enabled {
            LoginItem.disable()
            // Record the opt-out even though the automatic path may never have run:
            // otherwise the next launch sees no marker and turns autostart back on.
            if let config = try? Config.load() {
                LoginItem.markSettled(stateDir: config.stateDir, note: "disabled from the menu")
            }
            return
        }

        // Same guard as the automatic path: registration records the running bundle's
        // path, so enabling this from a build-directory copy would pin the login item to
        // a bundle that the next build deletes.
        guard LoginItem.isInstalledCopy else {
            Notifications.post(title: "Start at login is not on",
                               body: "Install scribe to /Applications first "
                                   + "(scripts/build-app.sh --install).")
            return
        }

        let registered = LoginItem.enable()
        // register() reports success even when the user has switched the app off in
        // System Settings; only the status afterwards tells the truth.
        if LoginItem.state == .blocked {
            Notifications.post(title: "Start at login is blocked",
                               body: "Allow scribe in System Settings → General → "
                                   + "Login Items & Extensions.")
            LoginItem.openSystemSettings()
        } else if !registered {
            // Otherwise the click does nothing, the checkmark stays off, and the only
            // trace is a log line the user has no reason to open.
            Notifications.post(title: "Start at login failed",
                               body: "See the log (menu: Open log…).")
        } else if let config = try? Config.load() {
            LoginItem.markSettled(stateDir: config.stateDir, note: "enabled from the menu")
        }
    }

    /// System audio capture fails silently when unauthorized, so make the
    /// settings pane one click away.
    @objc private func openPermissions() {
        // Both panes matter: the daemon needs Microphone AND system audio, and
        // either failing is silent.
        let panes = [
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
        ]
        let opened = panes.compactMap(URL.init(string:)).filter { NSWorkspace.shared.open($0) }
        if opened.isEmpty {
            Log.warn("could not open privacy settings")
            Notifications.post(title: "Could not open the privacy settings",
                               body: "Open System Settings → Privacy & Security → "
                                   + "Screen & System Audio Recording, and Microphone.")
        }
    }

    @objc private func quit() {
        if controller.isRecording {
            // Never lose a meeting to a quit: finalize rather than drop.
            controller.endCapture()
        }
        NSApp.terminate(nil)
    }
}

extension MenuBarController: NSMenuDelegate {
    /// Rebuilds "Other ▸" each time it opens. AppKit calls this only for the
    /// submenu about to display, so the HAL enumeration costs nothing until the
    /// user actually looks — and what they see is never a stale snapshot from
    /// whenever the app happened to launch.
    func menuNeedsUpdate(_ menu: NSMenu) {
        guard menu === otherMenu else { return }
        menu.removeAllItems()

        let apps = AudioProcessCatalog.audioApps(config: config)
        let meeting = apps.filter { $0.tier == .meeting }
        let others = apps.filter { $0.tier == .other }
        let system = apps.filter { $0.tier == .system }

        if meeting.isEmpty {
            let empty = NSMenuItem(title: "No meeting app found", action: nil, keyEquivalent: "")
            empty.isEnabled = false
            menu.addItem(empty)
        }
        for app in meeting { menu.addItem(appItem(app)) }

        // The other apps stay one or two levels down, not hidden: an app
        // missing from [capture].meeting_apps must never be a dead end.
        guard !others.isEmpty || !system.isEmpty else { return }
        let moreMenu = NSMenu()
        for app in others { moreMenu.addItem(appItem(app)) }
        if !system.isEmpty {
            if !others.isEmpty { moreMenu.addItem(.separator()) }
            let systemMenu = NSMenu()
            for app in system { systemMenu.addItem(appItem(app)) }
            let systemItem = NSMenuItem(title: "System processes", action: nil, keyEquivalent: "")
            systemItem.submenu = systemMenu
            moreMenu.addItem(systemItem)
        }
        menu.addItem(.separator())
        let more = NSMenuItem(title: "Other apps", action: nil, keyEquivalent: "")
        more.submenu = moreMenu
        menu.addItem(more)
    }

    private func appItem(_ app: AudioApp) -> NSMenuItem {
        let item = NSMenuItem(title: app.displayName,
                              action: #selector(startOtherApp(_:)), keyEquivalent: "")
        item.target = self
        item.representedObject = app
        return item
    }

    /// Refreshes the login-item checkmark when the TOP menu opens.
    ///
    /// Scoped deliberately: `SMAppService.status` is a synchronous round trip to
    /// backgroundtaskmanagementd on the main thread (see refreshLoginItem), and
    /// opening the "Other" submenu has nothing to do with the login item. The
    /// two delegate methods coexist because they answer different questions —
    /// menuNeedsUpdate rebuilds a submenu's contents, menuWillOpen refreshes a
    /// checkmark on the menu that owns it.
    func menuWillOpen(_ menu: NSMenu) {
        guard menu !== otherMenu else { return }
        refreshLoginItem()
    }
}

extension MenuBarController: RecordingControllerDelegate {
    func recordingStateChanged(isRecording: Bool, since: Date?) {
        render(isRecording: isRecording, since: since)
        if isRecording, let since {
            startTicking(since: since)
        } else {
            tickTimer?.invalidate()
            tickTimer = nil
        }
    }
}

// MARK: - Notifications

/// The status is read from the system on every post, never cached. A cached
/// launch-time answer suppressed all 112 notifications the daemon ever sent:
/// the launch request failed (`hasError: 1` in the system log, reason not
/// kept), the error was discarded, and nothing asked again. The status can
/// also change later in System Settings. See Specs/01, "Notifications must be
/// measured too".
enum Notifications {
    enum Outcome: Sendable {
        /// Accepted, and the settings show a banner or an alert.
        case shown
        /// Accepted, but the settings show nothing on screen (style None, or
        /// alerts off). It only lands in Notification Center.
        case silent
        case suppressed
    }

    /// Every post is asynchronous (two XPC round trips). The app waits on this
    /// at quit, or the "Meeting captured" notification that quit itself
    /// triggers dies with the process.
    private static let pending = DispatchGroup()

    static func requestAuthorization() {
        request(context: "launch") { _ in }
    }

    /// Blocks until in-flight posts finish, or until `timeout` seconds pass.
    static func waitForPending(timeout: Double) {
        _ = pending.wait(timeout: .now() + timeout)
    }

    static func post(title: String, body: String,
                     completion: (@Sendable (Outcome) -> Void)? = nil) {
        // Synchronous, so the call is in the log even if the system never answers.
        Log.info("notification (posting)")
        pending.enter()
        let finish: @Sendable (Outcome) -> Void = { outcome in
            completion?(outcome)
            pending.leave()
        }
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .authorized, .provisional:
                deliver(title: title, body: body, settings: settings, finish: finish)
            case .notDetermined:
                // The launch request failed or was never answered. Ask again:
                // a prompt now is better than a silent problem.
                request(context: "post") { settings in
                    if settings.authorizationStatus == .authorized {
                        deliver(title: title, body: body, settings: settings, finish: finish)
                    } else {
                        suppress(settings: describe(settings))
                        finish(.suppressed)
                    }
                }
            case .denied:
                suppress(settings: describe(settings)
                         + " — allow scribe in System Settings → Notifications")
                finish(.suppressed)
            @unknown default:
                suppress(settings: describe(settings))
                finish(.suppressed)
            }
        }
    }

    /// `completion` receives the settings read after the request answered.
    private static func request(context: String,
                                completion: @escaping @Sendable (UNNotificationSettings) -> Void) {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, error in
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                let reason = error.map { " — code \(($0 as NSError).code)" } ?? ""
                let line = "notifications: authorization request (\(context)) granted=\(granted), "
                         + "\(describe(settings))\(reason)"
                if granted { Log.info(line) } else { Log.warn(line) }
                completion(settings)
            }
        }
    }

    private static func deliver(title: String, body: String, settings: UNNotificationSettings,
                                finish: @escaping @Sendable (Outcome) -> Void) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        let request = UNNotificationRequest(identifier: UUID().uuidString,
                                            content: content, trigger: nil)
        let state = describe(settings)
        let onScreen = settings.alertStyle != .none && settings.alertSetting == .enabled
        UNUserNotificationCenter.current().add(request) { error in
            if let error {
                Log.error("notification failed (\((error as NSError).code), \(state))")
                finish(.suppressed)
            } else if onScreen {
                Log.info("notification delivered")
                finish(.shown)
            } else {
                Log.warn("notification (not on screen: \(state) — set a banner style in "
                       + "System Settings → Notifications → scribe)")
                finish(.silent)
            }
        }
    }

    private static func suppress(settings: String) {
        Log.warn("notification (suppressed: \(settings))")
    }

    private static func describe(_ settings: UNNotificationSettings) -> String {
        let status: String
        switch settings.authorizationStatus {
        case .notDetermined: status = "notDetermined"
        case .denied: status = "denied"
        case .authorized: status = "authorized"
        case .provisional: status = "provisional"
        @unknown default: status = "unknown(\(settings.authorizationStatus.rawValue))"
        }
        let style: String
        switch settings.alertStyle {
        case .none: style = "none"
        case .banner: style = "banner"
        case .alert: style = "alert"
        @unknown default: style = "unknown(\(settings.alertStyle.rawValue))"
        }
        let alerts = settings.alertSetting == .enabled ? "alerts on" : "alerts off"
        return "status \(status), style \(style), \(alerts)"
    }
}
