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
    var blocklist: [String]
    var minDurationS: Double
    var defaultLanguage: String
    var heartbeatS: Double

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

        return Config(
            jobsRoot: expand(jobsRoot),
            stateDir: expand(toml.string("paths", "state_dir") ?? "~/.local/state/scribe"),
            calBinary: toml.string("tools", "cal") ?? "scribe-cal",
            quick: toml.stringArray("capture", "quick") ?? defaultQuick,
            families: defaultFamilies.merging(
                Config.parseFamilies(toml)) { _, configured in configured },
            blocklist: toml.stringArray("capture", "blocklist") ?? [],
            minDurationS: toml.double("worker", "min_duration_s") ?? 30,
            defaultLanguage: toml.string("transcribe", "default_language") ?? "fr",
            heartbeatS: toml.double("capture", "heartbeat_s") ?? 30
        )
    }

    /// Apps whose audio helpers do not share their bundle prefix.
    static let defaultFamilies: [String: [String]] = [
        "com.apple.Safari": ["com.apple.WebKit"],
    ]

    /// `[capture.families]` — one key per app, each a list of extra prefixes.
    static func parseFamilies(_ toml: MiniTOML) -> [String: [String]] {
        var result: [String: [String]] = [:]
        for key in toml.keys(in: "capture.families") {
            if let values = toml.stringArray("capture.families", key) {
                result[key] = values
            }
        }
        return result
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
}

enum ConfigError: LocalizedError {
    case missing(String)
    case missingKey(String)

    var errorDescription: String? {
        switch self {
        case .missing(let path): return "config not found at \(path) — run bootstrap.sh"
        case .missingKey(let key): return "config is missing \(key)"
        }
    }
}

// MARK: - Minimal TOML

struct MiniTOML {
    private var values: [String: [String: Value]] = [:]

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
            let key = String(line[line.startIndex..<equals]).trimmingCharacters(in: .whitespaces)
            let raw = String(line[line.index(after: equals)...]).trimmingCharacters(in: .whitespaces)

            if raw.hasPrefix("[") {
                let items = parseArrayItems(raw)
                if raw.contains("]") {
                    toml.values[table, default: [:]][key] = .array(items)
                } else {
                    pendingKey = key
                    pendingArray = items
                }
            } else if raw.hasPrefix("\"") {
                toml.values[table, default: [:]][key] =
                    .string(raw.trimmingCharacters(in: CharacterSet(charactersIn: "\"")))
            } else if raw == "true" || raw == "false" {
                toml.values[table, default: [:]][key] = .bool(raw == "true")
            } else if let number = Double(raw) {
                toml.values[table, default: [:]][key] = .double(number)
            }
        }
        return toml
    }

    private static func insideQuotes(_ line: String, before index: String.Index) -> Bool {
        line[line.startIndex..<index].filter { $0 == "\"" }.count % 2 == 1
    }

    private static func parseArrayItems(_ text: String) -> [String] {
        text.trimmingCharacters(in: CharacterSet(charactersIn: "[], "))
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " \"")) }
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
