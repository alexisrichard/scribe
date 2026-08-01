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
    private let statusItem: NSStatusItem
    private let controller: RecordingController
    private var tickTimer: Timer?

    init(controller: RecordingController) {
        self.controller = controller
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

        let toggle = NSMenuItem(title: "Start recording",
                                action: #selector(toggleRecording), keyEquivalent: "")
        toggle.target = self
        toggle.tag = 1
        menu.addItem(toggle)

        let discard = NSMenuItem(title: "Discard recording",
                                 action: #selector(discardRecording), keyEquivalent: "")
        discard.target = self
        discard.tag = 2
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
            menu.item(withTag: 1)?.title = isRecording ? "Stop and save recording" : "Start recording"
            menu.item(withTag: 2)?.isHidden = !isRecording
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

    @objc private func toggleRecording() {
        if controller.isRecording {
            controller.endCapture(manual: true)
        } else {
            controller.manualStart()
        }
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
            controller.endCapture(manual: true)
        }
        NSApp.terminate(nil)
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
