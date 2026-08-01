// ScribeCapture — menu bar daemon (LSUIElement).
//
// Detects meetings, records two synchronized tracks, emits a job folder.
// It does nothing else: no transcription, no notes, no storage of content.

import AppKit
import Carbon.HIToolbox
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
        Log.info("scribe capture starting (jobs root: \(config.jobsRoot.path))")

        Notifications.requestAuthorization()

        let controller = RecordingController(config: config)
        guard controller.acquireInstanceLock() else {
            presentFatal("scribe is already running. Two instances would fight over "
                       + "in-progress recordings, so this one will exit.")
            return
        }
        let menuBar = MenuBarController(controller: controller)
        self.controller = controller
        self.menuBar = menuBar
        controller.start()
        registerPanicHotKey()
    }

    func applicationWillTerminate(_ notification: Notification) {
        // Finalize rather than lose a meeting; the controller guards the
        // not-recording case.
        controller?.endCapture(manual: true)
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

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)   // LSUIElement: menu bar only, no Dock icon
app.run()
