// AudioProcessCatalog — what is currently making sound, as pickable apps.
//
// This file used to be AudioProcessMonitor, the D-08 auto-trigger: it watched
// IsRunningInput and started a recording by itself after a debounce. That is
// gone (D-23). Recording now starts only when a human picks a mode, so there is
// no state machine, no debounce, no poll timer and no delegate left — only the
// question "which apps could I tap right now", asked when a menu opens.
//
// Enumeration is family-aware because meeting apps render audio in helper
// processes: the HAL reports `com.google.Chrome.helper`, often several of them,
// and never `com.google.Chrome`. Showing those raw would put three identical
// rows in the menu, labelled with a bundle id.

import AppKit
import CoreAudio
import Foundation

struct AudioProcess: Sendable, Equatable {
    let objectID: AudioObjectID
    let pid: pid_t
    /// The process's own bundle id, e.g. "com.google.Chrome.helper".
    let bundleID: String
    /// The app it belongs to, e.g. "com.google.Chrome". This is what gets
    /// tapped (the whole family) and recorded in meta.
    let appBundleID: String
}

/// An app the user can choose to record, collapsed from however many helper
/// processes it happens to be rendering audio through.
struct AudioApp: Sendable, Equatable {
    let displayName: String
    let process: AudioProcess
}

enum AudioProcessCatalog {
    /// Apps with at least one audio process object right now, de-duplicated by
    /// family and sorted by display name so the menu does not reshuffle between
    /// openings.
    ///
    /// Deliberately NOT filtered by `IsRunningOutput`: a call that happens to be
    /// silent at the instant the menu opens would vanish from the list, and a
    /// missing entry is a dead end whereas a spurious one costs a glance.
    static func audioApps(config: Config) -> [AudioApp] {
        var byFamily: [String: AudioApp] = [:]
        // Snapshot once: NSWorkspace.runningApplications rebuilds the whole
        // array on every access, and this loop runs while a menu is opening.
        let running = NSWorkspace.shared.runningApplications

        for objectID in CoreAudioHelpers.processObjects() {
            guard let own = CoreAudioHelpers.string(objectID, kAudioProcessPropertyBundleID)
            else { continue }
            if config.blocklist.contains(where: {
                CoreAudioHelpers.bundleID(own, belongsTo: $0,
                                          aliases: config.families[$0] ?? []) }) { continue }

            var pid: pid_t = 0
            _ = CoreAudioHelpers.data(objectID, kAudioProcessPropertyPID, &pid)

            let (family, name) = resolveApp(for: own, pid: pid,
                                            running: running, config: config)
            // First process object of a family wins; the rest are its helpers.
            if byFamily[family] == nil {
                byFamily[family] = AudioApp(
                    displayName: name,
                    process: AudioProcess(objectID: objectID, pid: pid,
                                          bundleID: own, appBundleID: family))
            }
        }

        return byFamily.values.sorted {
            $0.displayName.localizedCaseInsensitiveCompare($1.displayName) == .orderedAscending
        }
    }

    /// Maps a (possibly helper) bundle id to the app family it belongs to, plus
    /// a human-readable name.
    ///
    /// Matching against running applications is what makes the helper case work:
    /// `com.google.Chrome.helper` has no registered app of its own, so asking
    /// NSRunningApplication for it returns nothing and a naive implementation
    /// falls through to showing the raw bundle id. The longest matching running
    /// app wins, so `com.microsoft.teams2` is preferred over any shorter prefix.
    private static func resolveApp(for bundleID: String, pid: pid_t,
                                   running: [NSRunningApplication],
                                   config: Config) -> (family: String, name: String) {
        var best: NSRunningApplication?
        for app in running {
            guard let candidate = app.bundleIdentifier else { continue }
            guard CoreAudioHelpers.bundleID(bundleID, belongsTo: candidate,
                                            aliases: config.families[candidate] ?? [])
            else { continue }
            if let current = best?.bundleIdentifier, current.count >= candidate.count { continue }
            best = app
        }
        if let best, let family = best.bundleIdentifier {
            return (family, best.localizedName ?? family)
        }
        // No registered app claims it (a daemon, or an app that exited between
        // the enumeration and now). Name it by its own process, then its id.
        let ownName = NSRunningApplication(processIdentifier: pid)?.localizedName
        return (bundleID, ownName ?? bundleID)
    }
}
