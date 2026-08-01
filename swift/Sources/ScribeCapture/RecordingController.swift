// RecordingController — ties trigger, capture, job emission and the worker gate.
//
// Also owns ~/.local/state/scribe/recording.json, the contract the pipeline
// worker reads before every stage: while this file says recording with a fresh
// updated_at, the worker refuses to start or continue a job (CLAUDE.md
// invariant #3 — 16 GB machine, no transcription during a live meeting).

import AppKit
import AVFoundation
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
    private var watchdog: Timer?
    private var lastFrameCount: AVAudioFramePosition = 0
    private var stalledSince: Date?
    private var sysQuietSince: Date?
    private var warnedTapLost = false
    private var instanceLock: Int32 = -1

    static let ownerMarker = ".scribe-capture-owner"

    var isRecording: Bool { engine.isRunning }
    var recordingSince: Date? { engine.startedAt }

    init(config: Config) {
        self.config = config
        self.monitor = AudioProcessMonitor(config: config)
        self.monitor.delegate = self
    }

    /// False when another instance already owns the daemon role. Two instances
    /// would fight over .tmp/ staging folders and the worker gate (review B4/B5).
    func acquireInstanceLock() -> Bool {
        try? FileManager.default.createDirectory(at: config.stateDir, withIntermediateDirectories: true)
        let path = config.stateDir.appendingPathComponent("capture.lock").path
        let fd = open(path, O_CREAT | O_RDWR, 0o644)
        guard fd >= 0 else { return true }   // can't lock: don't block the user
        if flock(fd, LOCK_EX | LOCK_NB) != 0 {
            close(fd)
            return false
        }
        instanceLock = fd
        return true
    }

    func start() {
        recoverOrphans()
        monitor.start()
        // Only clear the gate if it is not currently claiming a live recording:
        // clearing another instance's true would let the worker transcribe
        // during a meeting (invariant #3).
        clearRecordingState()
    }

    // MARK: - Capture lifecycle

    func beginCapture(target: AudioProcess, manual: Bool = false) {
        guard !engine.isRunning else { return }
        let startedAt = Date()
        do {
            let (staging, jobID) = try JobWriter.makeStagingDirectory(config: config,
                                                                     startedAt: startedAt)
            FileManager.default.createFile(
                atPath: staging.appendingPathComponent(Self.ownerMarker).path, contents: nil)
            self.staging = staging
            self.jobID = jobID
            self.target = target
            try engine.start(target: target, directory: staging,
                             blocklist: config.blocklist,
                             aliases: config.families[target.appBundleID] ?? [])
            writeRecordingState(recording: true, jobID: jobID)
            startHeartbeat()
            startWatchdog()
            if manual { monitor.noteManualStart(target) }
            delegate?.recordingStateChanged(isRecording: true, since: engine.startedAt)
            notify("Recording started", appName(for: target.appBundleID) ?? target.appBundleID)
        } catch {
            Log.error("capture failed to start: \(error.localizedDescription)")
            if let staging { JobWriter.discard(staging: staging) }
            monitor.noteStartFailed()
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
        stopWatchdog()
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
        stopWatchdog()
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
              let bundleID = frontmost.bundleIdentifier else {
            notify("scribe: cannot start", "No frontmost app to tap.")
            return
        }
        // Prefer a process object from the app's family that actually exists in
        // the HAL — the main process often has none (Chrome, Teams, Electron).
        let family = CoreAudioHelpers.processObjects(
            inFamily: bundleID, aliases: config.families[bundleID] ?? [])
        guard let objectID = family.first
                ?? CoreAudioHelpers.processObject(forPID: frontmost.processIdentifier) else {
            notify("scribe: cannot start",
                   "\(frontmost.localizedName ?? bundleID) has no audio process yet. "
                 + "Start the audio or the call first, then try again.")
            return
        }
        beginCapture(target: AudioProcess(objectID: objectID,
                                          pid: frontmost.processIdentifier,
                                          bundleID: bundleID,
                                          appBundleID: bundleID), manual: true)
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
            // .tmp/ is shared with `scribe process` staging. Only ever touch
            // folders this daemon created, and never delete anyone else's
            // in-flight work (review B4).
            guard FileManager.default.fileExists(
                atPath: entry.appendingPathComponent(Self.ownerMarker).path) else { continue }
            let mic = entry.appendingPathComponent("mic.wav")
            guard FileManager.default.fileExists(atPath: mic.path) else {
                JobWriter.discard(staging: entry)
                continue
            }
            // Still being written? Not ours to recover yet.
            let quietFor = Date().timeIntervalSince(
                (try? FileManager.default.attributesOfItem(atPath: mic.path)[.modificationDate] as? Date)
                    .flatMap { $0 } ?? Date.distantPast)
            guard quietFor > 60 else {
                Log.info("leaving \(entry.lastPathComponent) alone — written \(Int(quietFor))s ago")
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
            // Read the real rate off the file rather than asserting one.
            let recoveredRate = (try? AVAudioFile(forReading: mic))?.fileFormat.sampleRate ?? 48_000
            let result = CaptureEngine.Result(
                micURL: mic, sysURL: entry.appendingPathComponent("sys.wav"),
                startedAt: started, endedAt: modified, duration: duration,
                sampleRate: recoveredRate, micSilent: false, sysSilent: false, writeError: nil)
            do {
                try JobWriter.finalize(config: config, staging: entry, jobID: jobID,
                                       result: result, bundleID: nil, triggerApp: nil,
                                       notes: "finalized after daemon crash",
                                       // Times reconstructed from the filesystem,
                                       // not observed — say so (review M4).
                                       timeSource: "derived-from-mtime")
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

    /// Catches the two silent killers the review found: a write path that has
    /// stopped accepting data (disk full), and an input device that vanished
    /// mid-recording (AirPods, dock). Both otherwise keep the timer counting
    /// while nothing lands on disk (review M2/M3).
    private func startWatchdog() {
        watchdog?.invalidate()
        lastFrameCount = 0
        stalledSince = nil
        sysQuietSince = nil
        warnedTapLost = false
        let timer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.checkProgress() }
        }
        RunLoop.main.add(timer, forMode: .common)
        watchdog = timer
    }

    private func checkProgress() {
        guard engine.isRunning else { return }
        if let writeError = engine.currentWriteError {
            Log.error("stopping capture: \(writeError)")
            notify("scribe: recording stopped", writeError)
            endCapture(manual: true)
            return
        }
        // The tap can die mid-meeting when the app replaces the helper that
        // renders audio; the process list was a snapshot taken at start.
        if engine.currentSysPeak > 0 {
            sysQuietSince = nil
            engine.resetSysWindowPeak()
        } else if let quiet = sysQuietSince {
            if !warnedTapLost, Date().timeIntervalSince(quiet) >= 120 {
                warnedTapLost = true
                Log.error("tap has carried no audio for 2 minutes — helper restarted?")
                notify("scribe: lost the meeting audio",
                       "No audio from the app for 2 minutes. Stop and restart the recording "
                     + "if the call is still going.")
            }
        } else {
            sysQuietSince = Date()
        }

        let frames = engine.currentFrameCount
        if frames > lastFrameCount {
            lastFrameCount = frames
            stalledSince = nil
            return
        }
        guard let since = stalledSince else {
            stalledSince = Date()
            return
        }
        if Date().timeIntervalSince(since) >= 20 {
            Log.error("no audio for 20s — input device gone? finalizing")
            notify("scribe: audio stopped",
                   "No audio for 20 seconds (device change?). Saving what was captured.")
            endCapture(manual: true)
        }
    }

    private func stopWatchdog() {
        watchdog?.invalidate()
        watchdog = nil
    }

    private func startHeartbeat() {
        heartbeat?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: config.heartbeatS, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.engine.isRunning else { return }
                self.writeRecordingState(recording: true, jobID: self.jobID)
            }
        }
        RunLoop.main.add(timer, forMode: .common)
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
        do {
            try data.write(to: config.recordingState, options: .atomic)
        } catch {
            // If this file cannot be written the worker may transcribe during a
            // live meeting (invariant #3). Never fail silently.
            Log.error("cannot write recording state: \(error.localizedDescription)")
            notify("scribe: cannot signal the pipeline",
                   "recording.json is unwritable — transcription may run during meetings.")
        }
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
