// Config — reads ~/.config/scribe/config.toml.
//
// A deliberately small TOML subset (tables, strings, ints, doubles, bools,
// string arrays) rather than a package dependency: the daemon must build from a
// bare checkout on a new Mac with no network. Anything this parser cannot read
// is a config the pipeline could not read either.

import Foundation

struct Config: Sendable {
    var jobsRoot: URL
    var stateDir: URL
    var calBinary: String

    /// Bundle ids behind the "Teams meeting" menu item, tried in order. An
    /// ORDERED ARRAY, not a table: MiniTOML's `keys(in:)` returns Dictionary
    /// order, and a consent surface whose items reshuffle between openings is
    /// not acceptable.
    var quick: [String]
    /// Extra bundle-id prefixes that belong to an app's audio family, for apps
    /// whose helpers do not share the app's prefix. Safari renders audio in
    /// com.apple.WebKit.*, which no prefix rule would ever match.
    var families: [String: [String]]
    /// Apps shown at the top of "Other ▸". Every other Dock app that makes
    /// sound goes one level down, in "Other apps ▸". Matching is exact or
    /// dot-prefix, like the quick list.
    var meetingApps: [String]
    var blocklist: [String]
    var minDurationS: Double
    var defaultLanguage: String
    var heartbeatS: Double
    /// Non-fatal complaints raised while parsing, to be logged once the log
    /// file is known. `load()` runs before `Log.fileURL` is set, so warning
    /// from inside it would reach stderr only.
    var warnings: [String]
    /// Setting names that were actually read from the file, as opposed to
    /// falling back to a built-in default. The defaults deliberately mirror
    /// the shipped example config, so a knob that silently failed to parse
    /// reads back as exactly the value you meant — provenance is the only way
    /// to tell "it worked" from "it was ignored".
    var fromConfig: Set<String>

    var inbox: URL { jobsRoot.appendingPathComponent("inbox") }
    var tmp: URL { jobsRoot.appendingPathComponent(".tmp") }
    var recordingState: URL { stateDir.appendingPathComponent("recording.json") }
    var log: URL { stateDir.appendingPathComponent("capture.log") }

    static func path() -> URL {
        if let override = ProcessInfo.processInfo.environment["SCRIBE_CONFIG"] {
            return URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
        }
        return URL(fileURLWithPath: ("~/.config/scribe/config.toml" as NSString).expandingTildeInPath)
    }

    static func validateStorage(jobs: URL, state: URL, archive: URL?, vault: URL?) throws {
        guard let vault else { return }
        func components(_ url: URL) -> [String] {
            // Foundation can leave the entire path unresolved when its last
            // component is missing. Resolve the closest existing parent first.
            var parent = url.standardizedFileURL
            var missing: [String] = []
            while parent.pathComponents.count > 1 && !FileManager.default.fileExists(atPath: parent.path) {
                missing.append(parent.lastPathComponent)
                parent.deleteLastPathComponent()
            }
            let resolved = parent.resolvingSymlinksInPath().pathComponents + missing.reversed()
            return resolved.map { $0.lowercased() }
        }
        let notes = components(vault)
        var directories = ["inbox", "processing", "done", "failed", ".tmp"].map {
            jobs.appendingPathComponent($0)
        }
        directories.append(state)
        if let archive { directories.append(archive) }
        for directory in directories {
            let path = components(directory)
            if path.starts(with: notes) || notes.starts(with: path) {
                throw ConfigError.overlap
            }
        }
    }

    static func load() throws -> Config {
        let url = path()
        guard let text = try? String(contentsOf: url, encoding: .utf8) else {
            throw ConfigError.missing(url.path)
        }
        let toml = MiniTOML.parse(text)

        func expand(_ value: String) -> URL {
            URL(fileURLWithPath: (value as NSString).expandingTildeInPath)
        }
        guard let jobsRoot = toml.string("paths", "jobs_root") else {
            throw ConfigError.missingKey("[paths].jobs_root")
        }

        let (families, familyWarnings) = Config.parseFamilies(toml)

        // Read once, so presence in the file can be reported separately from
        // the value that ends up in use.
        let heartbeat = toml.double("capture", "heartbeat_s")
        let quick = toml.stringArray("capture", "quick")
        let blocklist = toml.stringArray("capture", "blocklist")
        let meetingApps = toml.stringArray("capture", "meeting_apps")
        var fromConfig: Set<String> = []
        if heartbeat != nil { fromConfig.insert("heartbeat_s") }
        if quick != nil { fromConfig.insert("quick") }
        if blocklist != nil { fromConfig.insert("blocklist") }
        if meetingApps != nil { fromConfig.insert("meeting_apps") }
        if !families.isEmpty { fromConfig.insert("families") }

        let jobs = expand(jobsRoot)
        let state = expand(toml.string("paths", "state_dir") ?? "~/.local/state/scribe")
        try validateStorage(jobs: jobs, state: state,
                            archive: toml.string("paths", "archive").map(expand),
                            vault: toml.string("paths", "vault").map(expand))
        return Config(
            jobsRoot: jobs,
            stateDir: state,
            calBinary: toml.string("tools", "cal") ?? "scribe-cal",
            quick: quick ?? defaultQuick,
            families: defaultFamilies.merging(families) { _, configured in configured },
            meetingApps: meetingApps ?? defaultMeetingApps,
            blocklist: blocklist ?? [],
            minDurationS: toml.double("worker", "min_duration_s") ?? 30,
            defaultLanguage: toml.string("transcribe", "default_language") ?? "fr",
            heartbeatS: heartbeat ?? 30,
            // Parser-level complaints first: they explain the fallbacks below them.
            warnings: toml.warnings + familyWarnings,
            fromConfig: fromConfig
        )
    }

    /// Apps whose audio helpers do not share their bundle prefix.
    static let defaultFamilies: [String: [String]] = [
        "com.apple.Safari": ["com.apple.WebKit"],
    ]

    /// `[capture.families]` — one key per app, each a list of extra prefixes.
    ///
    /// Anything in there that is not a list is almost certainly a `[capture]`
    /// key that drifted below the `[capture.families]` header: TOML binds keys
    /// to the nearest table above them, so `start_debounce_s` written after the
    /// header becomes `capture.families.start_debounce_s` and the daemon
    /// silently falls back to its default. That is exactly how the debounce
    /// knobs were dead for a month, so say so out loud rather than skipping.
    static func parseFamilies(_ toml: MiniTOML) -> ([String: [String]], [String]) {
        var result: [String: [String]] = [:]
        var warnings: [String] = []
        for key in toml.keys(in: "capture.families").sorted() {
            if let values = toml.stringArray("capture.families", key) {
                result[key] = values
            } else {
                warnings.append(
                    "config: [capture.families].\(key) is not a list of bundle-id prefixes "
                    + "and is being ignored — if it is a [capture] setting, move it ABOVE the "
                    + "[capture.families] header or it will never take effect")
            }
        }
        return (result, warnings)
    }

    /// Fallback for "Teams meeting" so a missing [capture] section still yields
    /// a working daemon. Both ids are needed: `bundleID(_:belongsTo:)` matches
    /// exactly or on a dot-prefix, so `com.microsoft.teams` does NOT match
    /// `com.microsoft.teams2` — new and classic Teams are separate families.
    ///
    /// Everything else reachable through "Other ▸" needs no list at all: that
    /// menu enumerates whatever is making sound. The old `allowlist` existed
    /// only to decide what the auto-trigger was allowed to start on its own, and
    /// went away with it (D-23).
    static let defaultQuick = [
        "com.microsoft.teams2",
        "com.microsoft.teams",
    ]

    /// Fallback for `[capture].meeting_apps`. It mirrors the example config.
    /// Teams is here too, but a `quick` app never shows in "Other ▸": it has
    /// its own item. The entries apply when Teams leaves the quick list.
    /// Browsers are here because a browser is where Meet, Teams web and Zoom
    /// web calls play.
    static let defaultMeetingApps = [
        "com.google.Chrome",
        "com.apple.Safari",
        "company.thebrowser.Browser",   // Arc
        "com.microsoft.edgemac",
        "org.mozilla.firefox",
        "com.brave.Browser",
        "com.microsoft.teams2",
        "com.microsoft.teams",
        "us.zoom.xos",
        "com.skype.skype",
        "com.microsoft.SkypeForBusiness",
        "Cisco-Systems.Spark",          // Webex
        "com.tinyspeck.slackmacgap",
        "net.whatsapp.WhatsApp",
        "com.hnc.Discord",
    ]
}

enum ConfigError: LocalizedError {
    case missing(String)
    case missingKey(String)
    case overlap

    var errorDescription: String? {
        switch self {
        case .overlap: return "Keep the vault separate from job, archive and state folders."
        case .missing(let path): return "config not found at \(path) — run bootstrap.sh"
        case .missingKey(let key): return "config is missing \(key)"
        }
    }
}

// MARK: - Minimal TOML

struct MiniTOML {
    private var values: [String: [String: Value]] = [:]
    /// Lines this parser understood as a key/value pair but could not store.
    /// A subset of TOML is fine; silently discarding a line the user wrote is
    /// not — that is indistinguishable from the setting having no effect.
    private(set) var warnings: [String] = []

    enum Value {
        case string(String)
        case double(Double)
        case bool(Bool)
        case array([String])
    }

    static func parse(_ text: String) -> MiniTOML {
        var toml = MiniTOML()
        var table = ""
        var pendingKey: String?
        var pendingArray: [String] = []

        for rawLine in text.split(separator: "\n", omittingEmptySubsequences: false) {
            var line = String(rawLine)
            if let hash = line.firstIndex(of: "#"), !insideQuotes(line, before: hash) {
                line = String(line[line.startIndex..<hash])
            }
            line = line.trimmingCharacters(in: .whitespaces)
            if line.isEmpty { continue }

            // Continuation of a multi-line array
            if let key = pendingKey {
                pendingArray.append(contentsOf: parseArrayItems(line))
                if line.contains("]") {
                    toml.values[table, default: [:]][key] = .array(pendingArray)
                    pendingKey = nil
                    pendingArray = []
                }
                continue
            }

            if line.hasPrefix("[") {
                table = line.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
                continue
            }
            guard let equals = line.firstIndex(of: "=") else { continue }
            let rawKey = String(line[line.startIndex..<equals]).trimmingCharacters(in: .whitespaces)
            guard let key = unquoteKey(rawKey) else {
                toml.warnings.append(
                    "config: [\(table)] key \(rawKey) is malformed (unbalanced quotes) and is "
                    + "being ignored")
                continue
            }
            let raw = String(line[line.index(after: equals)...]).trimmingCharacters(in: .whitespaces)

            if raw.hasPrefix("[") {
                let items = parseArrayItems(raw)
                if raw.contains("]") {
                    toml.values[table, default: [:]][key] = .array(items)
                } else {
                    pendingKey = key
                    pendingArray = items
                }
            } else if raw.hasPrefix("\"") || raw.hasPrefix("'") {
                // Either quote style, matching `unquoteKey`.
                toml.values[table, default: [:]][key] =
                    .string(raw.trimmingCharacters(in: CharacterSet(charactersIn: "\"'")))
            } else if raw == "true" || raw == "false" {
                toml.values[table, default: [:]][key] = .bool(raw == "true")
            } else if let number = Double(raw) {
                toml.values[table, default: [:]][key] = .double(number)
            } else if let number = Double(raw.replacingOccurrences(of: "_", with: "")),
                      raw.contains("_") {
                // TOML allows digit separators (1_000). Accepting them costs a
                // line; dropping them costs a setting that reads as its default.
                toml.values[table, default: [:]][key] = .double(number)
            } else {
                // The whole point of this change: a value this parser cannot
                // read must never look the same as a value that was never set.
                toml.warnings.append(
                    "config: [\(table)].\(key) = \(raw) is not a value this parser understands "
                    + "and is being ignored — the built-in default will be used instead")
            }
        }
        return toml
    }

    /// Strips a TOML quoted key, rejecting one whose quoting is unbalanced.
    /// Bundle ids contain dots, so `[capture.families]` entries MUST be quoted
    /// — and TOML allows either quote style, so honouring only `"` silently
    /// dropped every `'com.apple.Safari'` alias.
    private static func unquoteKey(_ raw: String) -> String? {
        guard let first = raw.first else { return nil }
        if first == "\"" || first == "'" {
            guard raw.count >= 2, raw.last == first else { return nil }
            let inner = String(raw.dropFirst().dropLast())
            return inner.contains(first) ? nil : inner
        }
        // A bare key may not contain quotes at all.
        return raw.contains("\"") || raw.contains("'") ? nil : raw
    }

    private static func insideQuotes(_ line: String, before index: String.Index) -> Bool {
        line[line.startIndex..<index].filter { $0 == "\"" }.count % 2 == 1
    }

    private static func parseArrayItems(_ text: String) -> [String] {
        text.trimmingCharacters(in: CharacterSet(charactersIn: "[], "))
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " \"'")) }
            .filter { !$0.isEmpty }
    }

    func string(_ table: String, _ key: String) -> String? {
        if case .string(let value)? = values[table]?[key] { return value }
        return nil
    }

    func double(_ table: String, _ key: String) -> Double? {
        if case .double(let value)? = values[table]?[key] { return value }
        return nil
    }

    func bool(_ table: String, _ key: String) -> Bool? {
        if case .bool(let value)? = values[table]?[key] { return value }
        return nil
    }

    func keys(in table: String) -> [String] {
        Array(values[table]?.keys ?? [:].keys)
    }

    func stringArray(_ table: String, _ key: String) -> [String]? {
        if case .array(let value)? = values[table]?[key] { return value }
        return nil
    }
}
