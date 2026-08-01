// JobWriter — emits the job folder contract (Guidelines/ARCHITECTURE.md).
//
// Assemble in .tmp/, write meta.json LAST, then rename() into inbox/ atomically.
// A half-written folder picked up by the worker produces a truncated transcript
// and no error, so the completion signal must be indivisible.

import CryptoKit
import Foundation

enum JobWriter {
    static let schemaVersion = 1

    /// A staging directory on the same filesystem as inbox/, so the final move
    /// is a rename and not a copy.
    static func makeStagingDirectory(config: Config, startedAt: Date) throws -> (URL, String) {
        let jobID = makeJobID(startedAt: startedAt)
        try FileManager.default.createDirectory(at: config.tmp, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: config.inbox, withIntermediateDirectories: true)
        let staging = config.tmp.appendingPathComponent(jobID)
        try FileManager.default.createDirectory(at: staging, withIntermediateDirectories: false)
        return (staging, jobID)
    }

    static func makeJobID(startedAt: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd'T'HHmmss'Z'"
        formatter.timeZone = TimeZone(identifier: "UTC")
        let alphabet = Array("abcdefghijklmnopqrstuvwxyz0123456789")
        let suffix = String((0..<6).map { _ in alphabet.randomElement()! })
        return "\(formatter.string(from: startedAt))-\(suffix)"
    }

    /// Finalizes a capture into inbox/. Returns the job id.
    @discardableResult
    static func finalize(config: Config, staging: URL, jobID: String,
                         result: CaptureEngine.Result, bundleID: String?,
                         triggerApp: String?, notes: String?) throws -> String {
        var tracks: [[String: Any]] = []
        for (url, role, channels) in [(result.micURL, "mic", 1), (result.sysURL, "sys", 2)] {
            guard FileManager.default.fileExists(atPath: url.path) else { continue }
            var track: [String: Any] = [
                "file": url.lastPathComponent,
                "role": role,
                "sample_rate": Int(result.sampleRate),
                "channels": channels,
            ]
            if let digest = sha256(url) { track["sha256"] = digest }
            tracks.append(track)
        }

        var meta: [String: Any] = [
            "schema_version": schemaVersion,
            "job_id": jobID,
            "source": "mac",
            "started_at": iso8601(result.startedAt),
            "ended_at": iso8601(result.endedAt),
            // The daemon owns a real clock: capture start is the true start.
            "time_source": "exact",
            "tracks": tracks,
            "language": config.defaultLanguage,
            "language_source": "default",
        ]
        if let bundleID { meta["bundle_id"] = bundleID }
        if let triggerApp { meta["trigger_app"] = triggerApp }
        if let notes { meta["notes"] = notes }

        // Calendar context while the time window is precisely known.
        if let calendar = CalendarLookup.run(config: config,
                                             from: result.startedAt, to: result.endedAt) {
            meta["calendar"] = calendar
        }

        // meta.json LAST: its presence is the completion signal.
        let data = try JSONSerialization.data(withJSONObject: meta,
                                              options: [.prettyPrinted, .sortedKeys])
        let metaURL = staging.appendingPathComponent("meta.json")
        try data.write(to: metaURL, options: .atomic)

        let destination = config.inbox.appendingPathComponent(jobID)
        try FileManager.default.moveItem(at: staging, to: destination)
        Log.info("job emitted: \(jobID) (\(tracks.count) tracks)")
        return jobID
    }

    /// Panic path: no job, no residue.
    static func discard(staging: URL) {
        try? FileManager.default.removeItem(at: staging)
        Log.info("discarded \(staging.lastPathComponent)")
    }

    static func iso8601(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ss'Z'"
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.string(from: date)
    }

    private static func sha256(_ url: URL) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try? handle.read(upToCount: 1 << 20), !chunk.isEmpty {
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

// MARK: - scribe-cal

enum CalendarLookup {
    /// Best-effort: a denied or missing helper must never cost a recording.
    static func run(config: Config, from: Date, to: Date) -> [String: Any]? {
        let process = Process()
        process.executableURL = resolve(config.calBinary)
        process.arguments = ["--from", JobWriter.iso8601(from.addingTimeInterval(-300)),
                             "--to", JobWriter.iso8601(to.addingTimeInterval(300))]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            Log.warn("scribe-cal unavailable (\(error.localizedDescription)); note will be untitled")
            return nil
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let events = json["events"] as? [[String: Any]] else {
            Log.warn("scribe-cal returned no usable events; note will be untitled")
            return nil
        }

        // Overlap scoring mirrors the pipeline's enrich stage: a clear winner is
        // attached, near-ties attach all candidates rather than guessing.
        let scored = events.compactMap { event -> (Double, [String: Any])? in
            guard let start = parse(event["start"] as? String),
                  let end = parse(event["end"] as? String) else { return nil }
            let overlap = min(end, to).timeIntervalSince(max(start, from))
            return overlap > 0 ? (overlap, event) : nil
        }.sorted { $0.0 > $1.0 }

        guard let (topOverlap, top) = scored.first else { return nil }
        if scored.count > 1, scored[1].0 >= 0.8 * topOverlap {
            return ["candidates": scored.map { $0.1 }]
        }
        var calendar: [String: Any] = [:]
        calendar["event_id"] = top["event_id"]
        calendar["title"] = top["title"]
        if let organiser = top["organiser"] { calendar["organiser"] = organiser }
        if let attendees = top["attendees"] { calendar["attendees"] = attendees }
        return calendar
    }

    private static func resolve(_ binary: String) -> URL {
        if binary.hasPrefix("/") { return URL(fileURLWithPath: binary) }
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidate = home.appendingPathComponent(".local/bin/\(binary)")
        return FileManager.default.isExecutableFile(atPath: candidate.path)
            ? candidate : URL(fileURLWithPath: "/usr/bin/env")
    }

    private static func parse(_ value: String?) -> Date? {
        guard let value else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: value)
    }
}
