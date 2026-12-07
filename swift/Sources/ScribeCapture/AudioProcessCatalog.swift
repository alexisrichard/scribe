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
    let tier: Tier

    /// Where the app shows in "Other ▸". Nothing is hidden: an app that the
    /// configuration did not expect must never be a dead end.
    enum Tier: Sendable, Equatable {
        /// In `[capture].meeting_apps`: directly under "Other ▸".
        case meeting
        /// Any other app with a Dock icon: "Other ▸ Other apps ▸".
        case other
        /// No Dock app owns the process (system daemons, menu bar agents):
        /// "Other ▸ Other apps ▸ System processes ▸". A call can play in one
        /// of these, for example FaceTime in `avconferenced` (UNVERIFIED).
        case system
    }
}

enum AudioProcessCatalog {
    /// Apps with at least one audio process object right now, de-duplicated by
    /// family and sorted by display name so the menu does not reshuffle between
    /// openings.
    ///
    /// Only an app with a Dock icon (`.regular`) can own a family. The HAL
    /// also reports system daemons (`com.apple.audiomxd`, PowerChime), menu
    /// bar agents (Control Centre, scribe itself) and helpers whose app is
    /// gone. Those made the menu unreadable: 23 rows on 2026-12-02, with Teams
    /// listed three times. They now go in the `.system` tier, two levels down.
    ///
    /// Apps in `[capture].quick` never show here: "Teams meeting" covers them.
    ///
    /// Deliberately NOT filtered by `IsRunningOutput`: a call that happens to be
    /// silent at the instant the menu opens would vanish from the list, and a
    /// missing entry is a dead end whereas a spurious one costs a glance.
    static func audioApps(config: Config) -> [AudioApp] {
        var byFamily: [String: AudioApp] = [:]
        // Snapshot once: NSWorkspace.runningApplications rebuilds the whole
        // array on every access, and this loop runs while a menu is opening.
        let owners = NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular }

        for objectID in CoreAudioHelpers.processObjects() {
            // An empty bundle id (systemstats, PerfPowerServices on 2026-12-02)
            // has no family: a tap on "" would group unrelated processes.
            guard let own = CoreAudioHelpers.string(objectID, kAudioProcessPropertyBundleID),
                  !own.isEmpty
            else { continue }
            if isBlocklisted(own, config: config) { continue }

            var pid: pid_t = 0
            _ = CoreAudioHelpers.data(objectID, kAudioProcessPropertyPID, &pid)

            let family: String
            let name: String
            let tier: AudioApp.Tier
            if let owner = owner(of: own, among: owners, config: config),
               let ownerID = owner.bundleIdentifier {
                family = ownerID
                name = owner.localizedName ?? ownerID
                tier = config.meetingApps.contains {
                    CoreAudioHelpers.bundleID(ownerID, belongsTo: $0) } ? .meeting : .other
            } else {
                // Named by its own process, then its id, as before the tiers.
                family = own
                name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? own
                tier = .system
            }
            // A `quick` app already has its own item, "Teams meeting". A second
            // row for it in "Other ▸" taps the same family and only adds noise.
            if config.quick.contains(where: {
                CoreAudioHelpers.bundleID(family, belongsTo: $0) }) { continue }
            // First process object of a family wins; the rest are its helpers.
            guard byFamily[family] == nil else { continue }
            byFamily[family] = AudioApp(
                displayName: name,
                process: AudioProcess(objectID: objectID, pid: pid,
                                      bundleID: own, appBundleID: family),
                tier: tier)
        }

        return byFamily.values.sorted {
            $0.displayName.localizedCaseInsensitiveCompare($1.displayName) == .orderedAscending
        }
    }

    private static func isBlocklisted(_ bundleID: String, config: Config) -> Bool {
        config.blocklist.contains {
            CoreAudioHelpers.bundleID(bundleID, belongsTo: $0,
                                      aliases: config.families[$0] ?? [])
        }
    }

    /// The Dock app that a (possibly helper) bundle id belongs to, or nil.
    ///
    /// `owners` must hold `.regular` apps only. A helper such as
    /// `com.microsoft.teams2.helper` is ALSO a running application of its own,
    /// with the name "Microsoft Teams WebView". With every running app as a
    /// candidate, the longest-match rule below picked the helper itself, and
    /// the menu showed "Microsoft Teams WebView", "Microsoft Teams ModuleHost"
    /// and "Microsoft Teams (Notification Center)" as three apps.
    ///
    /// The longest matching owner wins. VERIFY: a Chrome web app
    /// (`com.google.Chrome.app.<id>`) is a `.regular` app and wins over Chrome
    /// for any process object of its own. Chrome plays web app audio in
    /// `com.google.Chrome.helper`, which only Chrome matches, so tap Chrome,
    /// not the web app row, if both show.
    private static func owner(of bundleID: String,
                              among owners: [NSRunningApplication],
                              config: Config) -> NSRunningApplication? {
        var best: NSRunningApplication?
        for app in owners {
            guard let candidate = app.bundleIdentifier else { continue }
            guard CoreAudioHelpers.bundleID(bundleID, belongsTo: candidate,
                                            aliases: config.families[candidate] ?? [])
            else { continue }
            if let current = best?.bundleIdentifier, current.count >= candidate.count { continue }
            best = app
        }
        return best
    }

    /// `--list-apps`: print what "Other ▸" would show, then exit. The menu is
    /// the only other way to see the catalog, and a menu cannot be asserted on.
    static func printAndExit() -> Never {
        let config: Config
        do {
            config = try Config.load()
        } catch {
            print("scribe: \(error.localizedDescription)")
            exit(1)
        }
        let apps = audioApps(config: config)
        let sections: [(String, AudioApp.Tier)] = [
            ("Other ▸", .meeting),
            ("Other ▸ Other apps ▸", .other),
            ("Other ▸ Other apps ▸ System processes ▸", .system),
        ]
        for (title, tier) in sections {
            print(title)
            for app in apps where app.tier == tier {
                print("  \(app.displayName)  [\(app.process.appBundleID)]")
            }
        }
        exit(0)
    }
}
