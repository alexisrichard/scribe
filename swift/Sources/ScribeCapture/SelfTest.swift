// SelfTest — prove the production capture path on demand.
//
//   ScribeCapture --self-test com.google.Chrome [seconds]
//
// Runs the real CaptureEngine against a real app while it plays audio and
// reports whether each track carries signal. This is the only honest check:
// macOS returns success for a tap it never permits, and a tap on an app's main
// process is valid but silent when the audio lives in a helper.

import AVFoundation
import Foundation

enum SelfTest {
    static func run(bundleID: String, seconds: Double) -> Never {
        let config: Config
        do {
            config = try Config.load()
        } catch {
            print("self-test: \(error.localizedDescription)")
            Log.flush()
            exit(1)
        }
        Log.fileURL = config.log
        for warning in config.warnings { Log.warn(warning) }

        // Never run a second capture on top of a live meeting.
        if let state = try? Data(contentsOf: config.recordingState),
           let json = try? JSONSerialization.jsonObject(with: state) as? [String: Any],
           json["recording"] as? Bool == true {
            print("self-test: a recording is in progress — refusing to open a second capture")
            Log.flush()
            exit(6)
        }

        let aliases = config.families[bundleID] ?? []
        print("self-test: aliases for \(bundleID): \(aliases.isEmpty ? "none" : aliases.joined(separator: ", "))"
              + " (\(config.fromConfig.contains("families") ? "config" : "built-in default"))")
        let family = CoreAudioHelpers.processObjects(
            inFamily: bundleID, aliases: aliases)
        print("self-test: \(bundleID) -> \(family.count) audio process object(s)")
        for object in family {
            var pid: pid_t = 0
            _ = CoreAudioHelpers.data(object, kAudioProcessPropertyPID, &pid)
            let own = CoreAudioHelpers.string(object, kAudioProcessPropertyBundleID) ?? "-"
            let out = CoreAudioHelpers.uint32(object, kAudioProcessPropertyIsRunningOutput) ?? 0
            print("  obj \(object) pid \(pid) out=\(out) \(own)")
        }
        guard let first = family.first else {
            print("self-test: no audio processes for \(bundleID) — is it running and playing?")
            Log.flush()
            exit(2)
        }

        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("scribe-self-test-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)

        var pid: pid_t = 0
        _ = CoreAudioHelpers.data(first, kAudioProcessPropertyPID, &pid)
        let target = AudioProcess(objectID: first, pid: pid,
                                  bundleID: bundleID, appBundleID: bundleID)
        let engine = CaptureEngine()
        do {
            try engine.start(target: target, directory: directory,
                             blocklist: config.blocklist,
                             families: config.families)
        } catch {
            print("self-test: capture failed to start — \(error.localizedDescription)")
            Log.flush()
            exit(3)
        }
        print("self-test: capturing \(Int(seconds))s…")
        Thread.sleep(forTimeInterval: seconds)
        guard let result = engine.stop() else {
            print("self-test: no result")
            Log.flush()
            exit(4)
        }

        print(String(format: "self-test: %.1fs captured", result.duration))
        print("  mic: \(result.micSilent ? "SILENT ✗ (microphone permission?)" : "carries audio ✓")")
        print("  tap: \(result.sysSilent ? "SILENT ✗ (system audio permission, or app not playing?)" : "carries audio ✓")")
        if let writeError = result.writeError { print("  write error: \(writeError)") }
        // The temp capture is real microphone audio; do not leave it lying
        // around outside the retention model.
        if CommandLine.arguments.contains("--keep") {
            print("  files: \(directory.path)")
        } else {
            try? FileManager.default.removeItem(at: directory)
        }
        Log.flush()
        exit(result.micSilent || result.sysSilent ? 5 : 0)
    }

    /// `ScribeCapture --self-test-in-person [seconds] [--keep]`
    ///
    /// The mic-only path has no app to point at, so `--self-test` cannot reach
    /// it — and the only other way in is clicking a menu item, which is not a
    /// repeatable check. Reports the same measured-samples verdict, plus the
    /// track shape the pipeline will see: role "single" and `audio.wav` are what
    /// make the difference between a diarized transcript and one where every
    /// voice in the room is merged under a single label.
    static func runInPerson(seconds: Double) -> Never {
        let config: Config
        do {
            config = try Config.load()
        } catch {
            print("self-test: \(error.localizedDescription)")
            Log.flush()
            exit(1)
        }
        Log.fileURL = config.log

        if let state = try? Data(contentsOf: config.recordingState),
           let json = try? JSONSerialization.jsonObject(with: state) as? [String: Any],
           json["recording"] as? Bool == true {
            print("self-test: a recording is in progress — refusing to open a second capture")
            Log.flush()
            exit(6)
        }

        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("scribe-self-test-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)

        let engine = CaptureEngine()
        do {
            try engine.startMicOnly(directory: directory)
        } catch {
            print("self-test: mic-only capture failed to start — \(error.localizedDescription)")
            Log.flush()
            exit(3)
        }
        print("self-test: in-person (mic only), capturing \(Int(seconds))s…")
        Thread.sleep(forTimeInterval: seconds)
        guard let result = engine.stop() else {
            print("self-test: no result")
            Log.flush()
            exit(4)
        }

        print(String(format: "self-test: %.1fs captured", result.duration))
        print("  mic: \(result.micSilent ? "SILENT ✗ (microphone permission?)" : "carries audio ✓")")
        for track in result.tracks {
            print("  track: \(track.url.lastPathComponent) role=\(track.role) ch=\(track.channels)")
        }
        // The thing most worth asserting: a one-track job MUST be role "single",
        // or stages.diarize skips it silently.
        // Logged, not just printed: `open -a ScribeCapture --args …` is the only
        // way to run this under the bundle's own TCC grants, and it discards
        // stdout. The log is where this project looks for capture evidence.
        let roles = result.tracks.map(\.role)
        let files = result.tracks.map { $0.url.lastPathComponent }
        if roles != ["single"] {
            Log.error("self-test in-person: expected roles [\"single\"], got \(roles)")
            print("  ✗ expected exactly one track with role \"single\", got \(roles)")
            Log.flush()
            exit(7)
        }
        // Say "carries audio", not a number: the real peak is already in the
        // "capture stopped" line above, and formatting an Int through %f is
        // undefined in C varargs — it printed 0.0000 for a non-silent capture.
        Log.info("self-test in-person: \(files) roles=\(roles) "
               + "mic \(result.micSilent ? "SILENT" : "carries audio") — "
               + "shape OK for stages.diarize")
        print("  ✓ shape is what stages.diarize requires (roles == [\"single\"])")
        if let writeError = result.writeError { print("  write error: \(writeError)") }
        if CommandLine.arguments.contains("--keep") {
            print("  files: \(directory.path)")
        } else {
            try? FileManager.default.removeItem(at: directory)
        }
        Log.flush()
        exit(result.micSilent ? 5 : 0)
    }
}
