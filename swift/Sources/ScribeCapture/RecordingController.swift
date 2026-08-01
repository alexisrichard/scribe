// RecordingController — ties trigger, capture, job emission and the worker gate.
//
// Also owns ~/.local/state/scribe/recording.json, the contract the pipeline
// worker reads before every stage: while this file says recording with a fresh
// updated_at, the worker refuses to start or continue a job (CLAUDE.md
// invariant #3 — 16 GB machine, no transcription during a live meeting).

import AppKit
import Foundation

@MainActor
protocol RecordingControllerDelegate: AnyObject {
    func recordingStateChanged(isRecording: Bool, since: Date?)
}

@MainActor
final class RecordingController {
    weak var delegate: RecordingControllerDelegate?

    private let config: Config
    private let engine = CaptureEngine()
    private let monitor: AudioProcessMonitor
    private var staging: URL?
    private var jobID: String?
    private var target: AudioProcess?
    private var heartbeat: Timer?

    var isRecording: Bool { engine.isRunning }
    var recordingSince: Date? { engine.startedAt }

    init(config: Config) {
        self.config = config
        self.monitor = AudioProcessMonitor(config: config)
        self.monitor.delegate = self
    }

    func start() {
        recoverOrphans()
        monitor.start()
        clearRecordingState()
    }

    // MARK: - Capture lifecycle

    func beginCapture(target: AudioProcess, manual: Bool = false) {
        guard !engine.isRunning else { return }
        let startedAt = Date()
        do {
            let (staging, jobID) = try JobWriter.makeStagingDirectory(config: config,
                                                                     startedAt: startedAt)
            self.staging = staging
            self.jobID = jobID
            self.target = target
            try engine.start(target: target, directory: staging)
            writeRecordingState(recording: true, jobID: jobID)
            startHeartbeat()
            if manual { monitor.noteManualStart(target) }
            delegate?.recordingStateChanged(isRecording: true, since: engine.startedAt)
            notify("Recording started", target.bundleID)
        } catch {
            Log.error("capture failed to start: \(error.localizedDescription)")
            if let staging { JobWriter.discard(staging: staging) }
            reset()
            notify("scribe: recording failed to start", error.localizedDescription)
        }
    }

    /// Normal end: finalize into inbox/ if the recording is worth keeping.
    func endCapture(manual: Bool = false) {
        guard engine.isRunning, let staging, let jobID else { return }
        let bundleID = engine.targetBundleID
        guard let result = engine.stop() else { return }
        stopHeartbeat()
        clearRecordingState()
        if manual { monitor.noteManualStop() }

        if let writeError = result.writeError {
            Log.error("write error during capture: \(writeError)")
            notify("scribe: recording problem", writeError)
        }

        // Below the floor it is a misfire, not a meeting — the pipeline would
        // fail it anyway, so don't create the job.
        if result.duration < config.minDurationS {
            Log.info(String(format: "discarding %.1fs capture (below %.0fs floor)",
                            result.duration, config.minDurationS))
            JobWriter.discard(staging: staging)
            reset()
            delegate?.recordingStateChanged(isRecording: false, since: nil)
            return
        }

        // A digitally silent track means a permission was never granted — the
        // spike proved macOS fails silently here. Say so loudly; still keep the
        // recording, because half a meeting beats none.
        var notes: [String] = []
        if result.sysSilent {
            notes.append("sys track is digitally silent — system audio recording permission?")
            notify("scribe: no meeting audio captured",
                   "The other side's audio was silent. Check Screen & System Audio Recording permission.")
        }
        if result.micSilent {
            notes.append("mic track is digitally silent — microphone permission?")
            notify("scribe: no microphone audio", "Check Microphone permission for scribe.")
        }

        do {
            try JobWriter.finalize(config: config, staging: staging, jobID: jobID,
                                   result: result, bundleID: bundleID,
                                   triggerApp: appName(for: bundleID),
                                   notes: notes.isEmpty ? nil : notes.joined(separator: "; "))
            notify("Meeting captured", String(format: "%.0f min queued for transcription",
                                              result.duration / 60))
        } catch {
            Log.error("failed to emit job: \(error.localizedDescription)")
            notify("scribe: could not queue recording", error.localizedDescription)
        }
        reset()
        delegate?.recordingStateChanged(isRecording: false, since: nil)
    }

    /// Panic path: stop now, delete everything, produce no job.
    func discardCapture() {
        guard engine.isRunning, let staging else { return }
        _ = engine.stop()
        stopHeartbeat()
        clearRecordingState()
        monitor.noteManualStop()
        JobWriter.discard(staging: staging)
        reset()
        delegate?.recordingStateChanged(isRecording: false, since: nil)
        notify("Recording discarded", "Nothing was saved.")
    }

    /// Manual start picks the frontmost allowlisted mic holder, else the
    /// frontmost app, so in-person desk conversations can be captured too.
    func manualStart() {
        if let holder = monitor.micHolders().first {
            beginCapture(target: holder, manual: true)
            return
        }
        guard let frontmost = NSWorkspace.shared.frontmostApplication,
              let bundleID = frontmost.bundleIdentifier,
              let objectID = CoreAudioHelpers.processObject(forPID: frontmost.processIdentifier) else {
            notify("scribe: cannot start", "No audio process to tap. Open the meeting app first.")
            return
        }
        beginCapture(target: AudioProcess(objectID: objectID,
                                          pid: frontmost.processIdentifier,
                                          bundleID: bundleID), manual: true)
    }

    private func reset() {
        staging = nil
        jobID = nil
        target = nil
    }

    private func appName(for bundleID: String?) -> String? {
        guard let bundleID else { return nil }
        return NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
            .first?.localizedName ?? bundleID
    }

    // MARK: - Crash recovery

    /// A daemon killed mid-recording leaves a staging folder with valid,
    /// incrementally written audio. Finalize it rather than losing the meeting.
    private func recoverOrphans() {
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: config.tmp, includingPropertiesForKeys: [.contentModificationDateKey]) else { return }
        for entry in entries where entry.hasDirectoryPath {
            let mic = entry.appendingPathComponent("mic.wav")
            guard FileManager.default.fileExists(atPath: mic.path) else {
                JobWriter.discard(staging: entry)
                continue
            }
            let jobID = entry.lastPathComponent
            let attributes = try? FileManager.default.attributesOfItem(atPath: mic.path)
            let modified = (attributes?[.modificationDate] as? Date) ?? Date()
            let started = parseJobIDDate(jobID) ?? modified
            let duration = modified.timeIntervalSince(started)
            guard duration >= config.minDurationS else {
                JobWriter.discard(staging: entry)
                continue
            }
            let result = CaptureEngine.Result(
                micURL: mic, sysURL: entry.appendingPathComponent("sys.wav"),
                startedAt: started, endedAt: modified, duration: duration,
                sampleRate: 48_000, micSilent: false, sysSilent: false, writeError: nil)
            do {
                try JobWriter.finalize(config: config, staging: entry, jobID: jobID,
                                       result: result, bundleID: nil, triggerApp: nil,
                                       notes: "finalized after daemon crash")
                Log.info("recovered orphaned recording \(jobID)")
                notify("Recovered a recording", "\(jobID) was finalized after an unclean exit.")
            } catch {
                Log.error("could not recover \(jobID): \(error.localizedDescription)")
            }
        }
    }

    private func parseJobIDDate(_ jobID: String) -> Date? {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd'T'HHmmss'Z'"
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.date(from: String(jobID.prefix(18)))
    }

    // MARK: - recording.json (the worker gate)

    private func startHeartbeat() {
        heartbeat?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: config.heartbeatS, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.engine.isRunning else { return }
                self.writeRecordingState(recording: true, jobID: self.jobID)
            }
        }
        heartbeat = timer
    }

    private func stopHeartbeat() {
        heartbeat?.invalidate()
        heartbeat = nil
    }

    private func writeRecordingState(recording: Bool, jobID: String?) {
        var state: [String: Any] = [
            "recording": recording,
            "updated_at": JobWriter.iso8601(Date()),
        ]
        if let jobID { state["job_id"] = jobID }
        try? FileManager.default.createDirectory(at: config.stateDir, withIntermediateDirectories: true)
        guard let data = try? JSONSerialization.data(withJSONObject: state,
                                                     options: [.prettyPrinted, .sortedKeys]) else { return }
        try? data.write(to: config.recordingState, options: .atomic)
    }

    private func clearRecordingState() {
        writeRecordingState(recording: false, jobID: nil)
    }

    private func notify(_ title: String, _ body: String) {
        Notifications.post(title: title, body: body)
    }
}

extension RecordingController: AudioProcessMonitorDelegate {
    nonisolated func monitorDidConfirmStart(_ process: AudioProcess) {
        Task { @MainActor in self.beginCapture(target: process) }
    }

    nonisolated func monitorDidConfirmStop() {
        Task { @MainActor in self.endCapture() }
    }
}
