// JobWriter — emits the job folder contract (Guidelines/ARCHITECTURE.md).
//
// Assemble in .tmp/, write meta.json LAST, then rename() into inbox/ atomically.
// A half-written folder picked up by the worker produces a truncated transcript
// and no error, so the completion signal must be indivisible.

import CryptoKit
import Foundation

enum JobWriter {
    static let schemaVersion = 1
    static let ownerMarker = ".scribe-capture-owner"
    static let discardedMarker = ".scribe-capture-discarded"

    /// A staging directory on the same filesystem as inbox/, so the final move
    /// is a rename and not a copy.
    static func makeStagingDirectory(config: Config, startedAt: Date) throws -> (URL, String) {
        let jobID = makeJobID(startedAt: startedAt)
        try FileManager.default.createDirectory(at: config.tmp, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: config.inbox, withIntermediateDirectories: true)
        let staging = config.tmp.appendingPathComponent(jobID)
        try FileManager.default.createDirectory(at: staging, withIntermediateDirectories: false)
        try Data().write(to: staging.appendingPathComponent(ownerMarker), options: .atomic)
        return (staging, jobID)
    }

    static func makeJobID(startedAt: Date) -> String {
        let alphabet = Array("abcdefghijklmnopqrstuvwxyz0123456789")
        let suffix = String((0..<6).map { _ in alphabet.randomElement()! })
        return "\(jobTimestamp(startedAt))-\(suffix)"
    }

    private static func jobTimestamp(_ date: Date) -> String {
        iso8601(date).replacingOccurrences(of: ":", with: "")
    }

    /// Finalizes a capture into inbox/. Returns the job id.
    @discardableResult
    static func finalize(config: Config, staging: URL, jobID stagingID: String,
                         result: CaptureEngine.Result, bundleID: String?,
                         triggerApp: String?, notes: String?,
                         timeSource: String = "exact") throws -> String {
        // Staging starts before Core Audio opens. Keep its random suffix and
        // use the actual first capture time for both fields at the inbox move.
        // Recovered jobs keep their original identity and derived timestamps.
        let jobID = timeSource == "exact"
            ? jobTimestamp(result.startedAt) + stagingID.suffix(7) : stagingID
        // Roles and channel counts come from the engine, which is the only thing
        // that knows what it actually recorded. A mic-only capture reports one
        // track with role "single" — NOT "mic". The pipeline's diarize stage
        // gates on `roles == ["single"]` exactly, so a one-track job labelled
        // "mic" would validate, archive and publish, and silently never be
        // diarized — every speaker merged under one label.
        var tracks: [[String: Any]] = []
        for track in result.tracks {
            guard FileManager.default.fileExists(atPath: track.url.path) else { continue }
            var entry: [String: Any] = [
                "file": track.url.lastPathComponent,
                "role": track.role,
                "sample_rate": Int(result.sampleRate),
                "channels": track.channels,
            ]
            entry["sha256"] = try sha256(track.url)
            tracks.append(entry)
        }

        // ENFORCE the role contract, do not merely document it. The existence
        // filter above can degrade a dual capture to a single "mic" track (a
        // crash between creating mic.wav and sys.wav leaves exactly that), and
        // `stages.diarize` gates on `roles == ["single"]` exactly. A lone "mic"
        // track skips diarization AND takes ROLE_LABELS["mic"] == "Me", so every
        // voice in the room is published as Alexis — worse than unlabelled.
        guard !tracks.isEmpty, tracks.count != 1 || tracks[0]["role"] as? String != "sys" else {
            throw CocoaError(.fileReadNoSuchFile)
        }
        if tracks.count == 1, tracks[0]["role"] as? String == "mic" {
            let from = staging.appendingPathComponent(CaptureEngine.dualMicFilename)
            let to = staging.appendingPathComponent(CaptureEngine.singleFilename)
            try FileManager.default.moveItem(at: from, to: to)
            tracks[0]["file"] = CaptureEngine.singleFilename
            tracks[0]["role"] = "single"
            Log.warn("only the mic track survived — relabelling as role \"single\" "
                   + "so the pipeline diarizes it instead of attributing the room to Me")
        }

        var meta: [String: Any] = [
            "schema_version": schemaVersion,
            "job_id": jobID,
            "source": "mac",
            "started_at": iso8601(result.startedAt),
            "ended_at": iso8601(result.endedAt),
            // The daemon owns a real clock for live captures; recovery passes
            // "derived-from-mtime" because it reconstructs times from the
            // filesystem and must not launder a guess as fact (D-20).
            "time_source": timeSource,
            "tracks": tracks,
            "language": config.defaultLanguage,
            // The daemon cannot know a meeting's language in advance; this is
            // the configured default, and saying so lets the pipeline run
            // measured detection instead of transcribing English as French.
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

    enum DiscardResult { case deleted, pending, failed }

    // A recursive delete can remove any marker inside the folder before it fails.
    static func discardRequest(_ staging: URL) -> URL {
        staging.deletingLastPathComponent().appendingPathComponent(".discard-" + staging.lastPathComponent)
    }

    static func discardRequested(_ staging: URL) -> Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: discardRequest(staging).path)
            || fm.fileExists(atPath: staging.appendingPathComponent(discardedMarker).path)
    }

    static func markDiscard(staging: URL) {
        let request = discardRequest(staging)
        let fm = FileManager.default
        do {
            try Data().write(to: request, options: .atomic)
        } catch {
            // If the parent is read-only, revoke ownership inside the folder.
            do {
                try fm.moveItem(at: staging.appendingPathComponent(ownerMarker),
                                to: staging.appendingPathComponent(discardedMarker))
            } catch {
                Log.warn("cannot mark discard of \(staging.lastPathComponent): \(error)")
            }
        }
    }

    @discardableResult
    static func discard(staging: URL,
                        remove: (URL) throws -> Void = FileManager.default.removeItem(at:)) -> DiscardResult {
        let request = discardRequest(staging)
        let fm = FileManager.default
        if !fm.fileExists(atPath: request.path) { markDiscard(staging: staging) }
        do {
            try remove(staging)
        } catch {
            Log.error("cannot delete \(staging.lastPathComponent): \(error)")
        }
        do {
            _ = try fm.attributesOfItem(atPath: staging.path)
        } catch CocoaError.fileReadNoSuchFile {
            try? fm.removeItem(at: request)
            Log.info("discarded \(staging.lastPathComponent)")
            return .deleted
        } catch {
            Log.error("cannot confirm deletion of \(staging.lastPathComponent): \(error)")
        }
        return discardRequested(staging) ? .pending : .failed
    }

    static func iso8601(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ss'Z'"
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.string(from: date)
    }

    private static func sha256(_ url: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try handle.read(upToCount: 1 << 20), !chunk.isEmpty {
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

// MARK: - scribe-cal

enum CalendarLookup {
    /// Best-effort: a denied or missing helper must never cost a recording.
    static func run(config: Config, from: Date, to: Date) -> [String: Any]? {
        guard let executable = resolve(config.calBinary) else {
            Log.warn("scribe-cal not found; note will be untitled")
            return nil
        }
        let process = Process()
        process.executableURL = executable
        process.arguments = ["--from", JobWriter.iso8601(from.addingTimeInterval(-300)),
                             "--to", JobWriter.iso8601(to.addingTimeInterval(300))]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            Log.warn("scribe-cal unavailable (code \((error as NSError).code)); note will be untitled")
            return nil
        }
        // A first-run TCC prompt makes scribe-cal block until a human clicks.
        // Finalization must not wait on that: calendar context is optional.
        let deadline = DispatchTime.now() + .seconds(20)
        let watchdog = DispatchQueue(label: "com.alexisrichard.scribe.cal-watchdog")
        watchdog.asyncAfter(deadline: deadline) {
            if process.isRunning {
                Log.warn("scribe-cal timed out; note will be untitled")
                process.terminate()
            }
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
        // attached, near-ties and low coverage (D-27) attach candidates rather
        // than guessing.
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
        if let start = parse(top["start"] as? String), let end = parse(top["end"] as? String),
           topOverlap < 0.25 * min(end.timeIntervalSince(start), to.timeIntervalSince(from)) {
            return ["candidates": events]
        }
        var calendar: [String: Any] = [:]
        calendar["event_id"] = top["event_id"]
        calendar["title"] = top["title"]
        if let organiser = top["organiser"] { calendar["organiser"] = organiser }
        if let attendees = top["attendees"] { calendar["attendees"] = attendees }
        return calendar
    }

    private static func resolve(_ binary: String) -> URL? {
        if binary.hasPrefix("/") {
            return FileManager.default.isExecutableFile(atPath: binary)
                ? URL(fileURLWithPath: binary) : nil
        }
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidate = home.appendingPathComponent(".local/bin/\(binary)")
        return FileManager.default.isExecutableFile(atPath: candidate.path) ? candidate : nil
    }

    private static func parse(_ value: String?) -> Date? {
        guard let value else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: value)
    }
}
