// LoginItem — "start scribe when the Mac starts, and keep it in the menu bar".
//
// Uses SMAppService.mainApp, NOT a LaunchAgent plist, and the reason is load-bearing
// rather than stylistic. TCC grants "screen & system audio recording" against the
// *responsible process* (Specs/01, "TCC is per responsible process"; D-16). A LaunchAgent
// that exec's Contents/MacOS/ScribeCapture makes launchd the responsible process — the
// exact shape that captured digital silence with no error during the Phase 2 spike.
// SMAppService launches the .app the way a double-click does, so the app remains its own
// responsible process and keeps the microphone and system-audio grants it was given.
//
// The setting stays visible and reversible from the menu: an unannounced background
// launcher the user cannot see would sit badly with the consent posture.

import Foundation
import ServiceManagement

enum LoginItem {
    /// A single snapshot of `SMAppService.status`. Callers must read this **once** and
    /// branch on it: every read is a synchronous round trip to backgroundtaskmanagementd
    /// on the main thread, and two reads can disagree with each other.
    enum State {
        case enabled
        /// Registered, but switched off by the user in System Settings. `register()`
        /// keeps returning success in this state and changes nothing.
        case blocked
        case disabled
        /// The bundle SMAppService recorded is gone — usually a registration made from
        /// a build directory that has since been rebuilt.
        case missingBundle
    }

    static var state: State {
        switch SMAppService.mainApp.status {
        case .enabled: return .enabled
        case .requiresApproval: return .blocked
        case .notRegistered: return .disabled
        case .notFound: return .missingBundle
        @unknown default: return .disabled
        }
    }

    /// Registration records the path of the *running* bundle, so registering from a build
    /// directory pins the login item to `swift/.build/release` — which `build-app.sh`
    /// then `rm -rf`s on the next build, and which carries different TCC grants when it
    /// is ad-hoc signed. Both the auto path and the menu toggle refuse on this.
    static var isInstalledCopy: Bool {
        Bundle.main.bundleURL.path.hasPrefix("/Applications/")
    }

    @discardableResult
    static func enable() -> Bool {
        do {
            try SMAppService.mainApp.register()
            Log.info("login item registered (\(Bundle.main.bundleURL.path))")
            return true
        } catch {
            Log.error("could not register login item: \(error.localizedDescription)")
            return false
        }
    }

    @discardableResult
    static func disable() -> Bool {
        do {
            try SMAppService.mainApp.unregister()
            Log.info("login item unregistered")
            return true
        } catch {
            Log.error("could not unregister login item: \(error.localizedDescription)")
            return false
        }
    }

    static func openSystemSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }

    // MARK: - One-shot registration

    /// The marker that makes autostart a decision taken *once*. Without it, an opt-out
    /// would be silently undone on the next launch — a daemon that re-enables its own
    /// autostart is exactly the pattern people are right to distrust.
    ///
    /// It holds the bundle path and a timestamp rather than being empty, so `cat` answers
    /// "what did scribe decide, and about which copy" — job state is directory state here
    /// too.
    private static func markerURL(stateDir: URL) -> URL {
        stateDir.appendingPathComponent("login-item.registered")
    }

    /// Records that the autostart question is settled. Called on the auto path *and* on an
    /// explicit opt-out from the menu — otherwise turning it off before the marker was
    /// ever written would leave the next launch free to turn it back on.
    static func markSettled(stateDir: URL, note: String) {
        let marker = markerURL(stateDir: stateDir)
        let body = "\(note)\n\(Bundle.main.bundleURL.path)\n\(ISO8601DateFormatter().string(from: Date()))\n"
        do {
            try FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
            try body.write(to: marker, atomically: true, encoding: .utf8)
        } catch {
            // Not fatal, but it must not be silent: a missing marker means the next
            // launch re-registers, which is precisely what this file exists to prevent.
            Log.error("could not write \(marker.path): \(error.localizedDescription) — "
                    + "start-at-login may be re-enabled on the next launch")
        }
    }

    /// Register the first time an installed copy runs, and never again.
    static func registerOnFirstRun(stateDir: URL) {
        guard !FileManager.default.fileExists(atPath: markerURL(stateDir: stateDir).path) else { return }
        guard isInstalledCopy else {
            // Deliberately no marker: the next run from /Applications should still register.
            Log.info("not registering a login item — running from "
                   + "\(Bundle.main.bundleURL.path), not /Applications "
                   + "(install with scripts/build-app.sh --install)")
            return
        }
        // Registering unconditionally rather than skipping when already enabled:
        // register() is idempotent, and it re-points an existing registration at *this*
        // bundle — which repairs a login item an earlier dev build pinned to .build.
        let registered = enable()
        if registered || state == .enabled {
            markSettled(stateDir: stateDir, note: "enabled automatically on first run")
        }
    }
}
