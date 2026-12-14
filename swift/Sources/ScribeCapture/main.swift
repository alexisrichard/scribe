// ScribeCapture — menu bar daemon (LSUIElement).
//
// Detects meetings, records two synchronized tracks, emits a job folder.
// It does nothing else: no transcription, no notes, no storage of content.

import AppKit
import Carbon.HIToolbox
import Darwin
import Foundation

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var controller: RecordingController?
    private var menuBar: MenuBarController?
    private var hotKeyRef: EventHotKeyRef?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let config: Config
        do {
            config = try Config.load()
        } catch {
            presentFatal(error.localizedDescription)
            return
        }
        try? FileManager.default.createDirectory(at: config.stateDir, withIntermediateDirectories: true)
        Log.fileURL = config.log
        Log.info("scribe capture starting")
        // Effective values AND where each came from. The defaults mirror the
        // shipped example config, so a knob that failed to parse reads back as
        // the value you meant — "(default)" is the only tell.
        func source(_ key: String) -> String {
            config.fromConfig.contains(key) ? "config" : "default"
        }
        Log.info("config: heartbeat \(config.heartbeatS)s (\(source("heartbeat_s"))), "
               + "quick \(config.quick) (\(source("quick"))), "
               + "meeting apps \(config.meetingApps.count) (\(source("meeting_apps"))), "
               + "blocklist \(config.blocklist.count) apps (\(source("blocklist")))")
        for warning in config.warnings { Log.warn(warning) }

        Notifications.requestAuthorization()

        let controller = RecordingController(config: config)
        guard controller.acquireInstanceLock() else {
            presentFatal("scribe is already running. Two instances would fight over "
                       + "in-progress recordings, so this one will exit.")
            return
        }
        let menuBar = MenuBarController(controller: controller, config: config)
        self.controller = controller
        self.menuBar = menuBar
        controller.start()
        registerPanicHotKey()
        // "Be in the menu bar whenever the Mac is on" — a meeting can start at any
        // time, and a capture daemon that isn't running captures nothing. One-shot:
        // a later opt-out from the menu or System Settings is never undone.
        LoginItem.registerOnFirstRun(stateDir: config.stateDir)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let controller else { return .terminateNow }
        controller.prepareToQuit()
        guard controller.startup != nil || controller.isSaving else { return .terminateNow }
        Task {
            await controller.waitForSaves()
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        // Finalize rather than lose a meeting; the controller guards the
        // not-recording case.
        controller?.endCapture()
        // endCapture() posts "Meeting captured"; posting is asynchronous.
        Notifications.waitForPending(timeout: 3)
        Log.flush()
    }

    /// ⌃⌥⌘D — stop and discard, from anywhere. The panic button.
    private func registerPanicHotKey() {
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                      eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            var hotKeyID = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject),
                              EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &hotKeyID)
            if hotKeyID.id == 1 {
                Task { @MainActor in
                    (NSApp.delegate as? AppDelegate)?.panic()
                }
            }
            return noErr
        }, 1, &eventType, nil, nil)

        let hotKeyID = EventHotKeyID(signature: OSType(0x53435242), id: 1)  // 'SCRB'
        let modifiers = UInt32(controlKey | optionKey | cmdKey)
        let status = RegisterEventHotKey(UInt32(kVK_ANSI_D), modifiers, hotKeyID,
                                         GetApplicationEventTarget(), 0, &hotKeyRef)
        if status == noErr {
            Log.info("panic hotkey registered: ⌃⌥⌘D (stop and discard)")
        } else {
            Log.warn("panic hotkey registration failed (\(status)) — use the menu instead")
        }
    }

    func panic() {
        Log.info("panic hotkey pressed")
        controller?.discardCapture()
    }

    private func presentFatal(_ message: String) {
        Log.error(message)
        let alert = NSAlert()
        alert.messageText = "scribe cannot start"
        alert.informativeText = message
        alert.alertStyle = .critical
        alert.runModal()
        NSApp.terminate(nil)
    }
}

// New audio, staging directories and logs are private to the current account.
umask(0o077)

// Exercise startup without opening devices, registering login or showing UI.
if CommandLine.arguments.contains("--check-install") {
    do {
        _ = try Config.load()
        exit(EXIT_SUCCESS)
    } catch {
        FileHandle.standardError.write(Data("Scribe cannot load its configuration.\n".utf8))
        exit(EXIT_FAILURE)
    }
}

// --self-test <bundle-id> [seconds]: run a real capture through the production
// CaptureEngine and report per-track signal, then exit. Exists because a tap can
// succeed and deliver silence (wrong process family, or an ungranted
// permission), and no return code reveals that — only measuring the samples does.
if let index = CommandLine.arguments.firstIndex(of: "--self-test") {
    let bundleID = index + 1 < CommandLine.arguments.count
        ? CommandLine.arguments[index + 1] : "com.google.Chrome"
    let seconds = index + 2 < CommandLine.arguments.count
        ? Double(CommandLine.arguments[index + 2]) ?? 12 : 12
    SelfTest.run(bundleID: bundleID, seconds: seconds)
}

// --self-test-in-person [seconds]: the same measured check for the mic-only
// path, which has no app to point --self-test at.
if let index = CommandLine.arguments.firstIndex(of: "--self-test-in-person") {
    let seconds = index + 1 < CommandLine.arguments.count
        ? Double(CommandLine.arguments[index + 1]) ?? 12 : 12
    SelfTest.runInPerson(seconds: seconds)
}

// --test-notification: post one notification through the production path and
// log whether the system accepted it, then exit.
if CommandLine.arguments.contains("--test-notification") {
    SelfTest.runNotification()
}

// --list-apps: print what "Other ▸" would show, then exit.
if CommandLine.arguments.contains("--list-apps") {
    AudioProcessCatalog.printAndExit()
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)   // LSUIElement: menu bar only, no Dock icon
app.run()
