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

        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Quit scribe", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        statusItem.menu = menu
    }

    private func render(isRecording: Bool, since: Date?) {
        guard let button = statusItem.button else { return }
        let symbol = isRecording ? "record.circle.fill" : "waveform"
        let description = isRecording ? "scribe: RECORDING" : "scribe: idle"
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

        if isRecording, let since {
            let elapsed = Int(Date().timeIntervalSince(since))
            let text = String(format: " %d:%02d", elapsed / 60, elapsed % 60)
            // Red, bold, monospaced digits so the timer neither flickers in
            // width nor fades into the menu bar.
            button.attributedTitle = NSAttributedString(string: text, attributes: [
                .foregroundColor: NSColor.systemRed,
                .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .bold),
            ])
        } else {
            button.attributedTitle = NSAttributedString(string: "")
        }

        if let menu = statusItem.menu {
            // Start items and stop/discard are mutually exclusive: offering
            // "Teams meeting" mid-recording invites a click that silently does
            // nothing (beginCapture guards on isRunning).
            for tag in Tag.startItems { menu.item(withTag: tag)?.isHidden = isRecording }
            menu.item(withTag: Tag.stop)?.isHidden = !isRecording
            menu.item(withTag: Tag.discard)?.isHidden = !isRecording
        }
    }

    private func startTicking(since: Date) {
        tickTimer?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.controller.isRecording else { return }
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
            Notifications.post(title: "scribe",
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
        guard !apps.isEmpty else {
            let empty = NSMenuItem(title: "Nothing is playing audio", action: nil, keyEquivalent: "")
            empty.isEnabled = false
            menu.addItem(empty)
            return
        }
        for app in apps {
            let item = NSMenuItem(title: app.displayName,
                                  action: #selector(startOtherApp(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = app
            menu.addItem(item)
        }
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

enum Notifications {
    nonisolated(unsafe) private static var authorized = false

    static func requestAuthorization() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, _ in
            authorized = granted
        }
    }

    static func post(title: String, body: String) {
        guard authorized else {
            Log.info("notification (suppressed): \(title) — \(body)")
            return
        }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        let request = UNNotificationRequest(identifier: UUID().uuidString,
                                            content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request)
        Log.info("notification: \(title) — \(body)")
    }
}
