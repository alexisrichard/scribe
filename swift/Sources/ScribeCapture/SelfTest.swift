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
            exit(1)
        }
        Log.fileURL = config.log

        let family = CoreAudioHelpers.processObjects(inFamily: bundleID)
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
            try engine.start(target: target, directory: directory)
        } catch {
            print("self-test: capture failed to start — \(error.localizedDescription)")
            exit(3)
        }
        print("self-test: capturing \(Int(seconds))s…")
        Thread.sleep(forTimeInterval: seconds)
        guard let result = engine.stop() else {
            print("self-test: no result")
            exit(4)
        }

        print(String(format: "self-test: %.1fs captured", result.duration))
        print("  mic: \(result.micSilent ? "SILENT ✗ (microphone permission?)" : "carries audio ✓")")
        print("  tap: \(result.sysSilent ? "SILENT ✗ (system audio permission, or app not playing?)" : "carries audio ✓")")
        if let writeError = result.writeError { print("  write error: \(writeError)") }
        print("  files: \(directory.path)")
        exit(result.micSilent || result.sysSilent ? 5 : 0)
    }
}
