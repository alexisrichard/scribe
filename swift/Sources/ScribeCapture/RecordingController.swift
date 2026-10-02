// RecordingController — ties the chosen mode, capture, job emission and the
// worker gate. There is no trigger any more: recording starts only from an
// explicit menu choice (D-23).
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
    private var staging: URL?
    private var jobID: String?
    private var target: AudioProcess?
    private var heartbeat: Timer?
    private var watchdog: Timer?
    private var lastFrameCount: AVAudioFramePosition = 0
    private var stalledSince: Date?
    private var sysQuietSince: Date?
    private var warnedTapLost = false
    /// Why this capture is mic-only when the user did not ask for in-person.
    /// Persisted into meta.notes so the job records it, not just a notification.
    private var startupNote: String?
    private var instanceLock: Int32 = -1

    static let ownerMarker = ".scribe-capture-owner"

    var isRecording: Bool { engine.isRunning }
    var recordingSince: Date? { engine.startedAt }

    init(config: Config) {
        self.config = config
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
        // Only clear the gate if it is not currently claiming a live recording:
        // clearing another instance's true would let the worker transcribe
        // during a meeting (invariant #3).
        clearRecordingState()
    }

    // MARK: - Capture lifecycle

    /// "Teams meeting": tap the first configured quick-list family that is
    /// actually rendering audio. If none is — you clicked record before joining,
    /// which is the natural order — record the room instead of refusing. On
    /// speakers that captures the whole call anyway, and it yields a `single`
    /// job, which the pipeline diarizes.
    func startTeams() {
        for bundleID in config.quick {
            if let process = resolveProcess(forFamily: bundleID) {
                beginCapture(target: process)
                return
            }
        }
        // appName() falls back to the bundle id, so compactMap here never
        // filtered and the notification read "com.microsoft.teams2 isn't
        // playing audio yet". Name an app only if one is actually running.
        let running = config.quick.first { bundleID in
            !NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).isEmpty
        }
        let name = running.flatMap { appName(for: $0) } ?? "The call"
        Log.info("quick-list app has no audio process yet — recording the room instead")
        let note = "\(name) isn't playing audio yet — recording the room. Stop and "
                 + "restart once the call is up if you want its audio on a separate track."
        beginCapture(target: nil, startupNote: note)
    }

    /// "In person meeting": microphone only. No tap, no aggregate device, and
    /// no Screen & System Audio Recording permission involved.
    func startInPerson() {
        beginCapture(target: nil)
    }

    /// "Other ▸": an app the user picked explicitly from the submenu.
    func startApp(_ process: AudioProcess) {
        beginCapture(target: process)
    }

    /// `target == nil` means mic-only (in-person).
    func beginCapture(target: AudioProcess?, startupNote: String? = nil) {
        guard !engine.isRunning else { return }
        self.startupNote = startupNote
        let startedAt = Date()
        do {
            let (staging, jobID) = try JobWriter.makeStagingDirectory(config: config,
                                                                     startedAt: startedAt)
            FileManager.default.createFile(
                atPath: staging.appendingPathComponent(Self.ownerMarker).path, contents: nil)
            self.staging = staging
            self.jobID = jobID
            self.target = target
            if let target {
                try engine.start(target: target, directory: staging,
                                 blocklist: config.blocklist,
                                 families: config.families)
            } else {
                try engine.startMicOnly(directory: staging)
            }
            writeRecordingState(recording: true, jobID: jobID)
            startHeartbeat()
            startWatchdog()
            delegate?.recordingStateChanged(isRecording: true, since: engine.startedAt)
            let what = target.map { appName(for: $0.appBundleID) ?? $0.appBundleID }
                ?? "In person — microphone only"
            notify("Recording started", startupNote ?? what)
        } catch {
            Log.error("capture failed to start: \(error.localizedDescription)")
            if let staging { JobWriter.discard(staging: staging) }
            reset()
            notify("Recording did not start", error.localizedDescription)
        }
    }

    /// First audio process object belonging to `bundleID`'s family, if the app
    /// is currently rendering audio. Matching is family-wide because meeting
    /// apps render in helper processes — `com.google.Chrome` itself usually has
    /// no audio process at all.
    private func resolveProcess(forFamily bundleID: String) -> AudioProcess? {
        // The blocklist wins here, not only in the engine. Skipping it meant a
        // blocklisted app could still be tapped via "Teams meeting", because
        // the engine re-adds the caller's target after filtering.
        if config.blocklist.contains(where: {
            CoreAudioHelpers.bundleID(bundleID, belongsTo: $0,
                                      aliases: config.families[$0] ?? []) }) {
            Log.info("\(bundleID) is blocklisted — refusing to tap it")
            return nil
        }
        let family = CoreAudioHelpers.processObjects(
            inFamily: bundleID, aliases: config.families[bundleID] ?? [])
        guard let objectID = family.first else { return nil }
        var pid: pid_t = 0
        _ = CoreAudioHelpers.data(objectID, kAudioProcessPropertyPID, &pid)
        let own = CoreAudioHelpers.string(objectID, kAudioProcessPropertyBundleID) ?? bundleID
        return AudioProcess(objectID: objectID, pid: pid,
                            bundleID: own, appBundleID: bundleID)
    }

    /// Normal end: finalize into inbox/ if the recording is worth keeping.
    func endCapture() {
        guard engine.isRunning, let staging, let jobID else { return }
        let bundleID = engine.targetBundleID
        guard let result = engine.stop() else { return }
        stopHeartbeat()
        stopWatchdog()
        clearRecordingState()

        if let writeError = result.writeError {
            Log.error("write error during capture: \(writeError)")
            notify("Problem writing the recording", writeError)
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
        //
        // `sysSilent` is false by construction for a mic-only capture: an
        // in-person meeting has no tap, so warning that "the other side was
        // silent" would be both wrong and alarming on every desk conversation.
        var notes: [String] = []
        // A "Teams meeting" that fell back to mic-only otherwise produces a
        // meta.json identical in shape to a deliberate in-person job. Record
        // why, or the job keeps no trace that a tap was meant to happen.
        if let startupNote { notes.append(startupNote) }
        if result.sysSilent {
            notes.append("sys track is digitally silent — system audio recording permission?")
            notify("No audio from the meeting app",
                   "The other side was silent. Check that the call plays on this Mac, "
                 + "and the Screen & System Audio Recording permission.")
        }
        if result.micSilent {
            notes.append("mic track is digitally silent — microphone permission?")
            notify("No audio from your microphone", "Check the Microphone permission for scribe.")
        }

        // Overload is the mirror image of silence, and until now only silence
        // was detected. The HAL does not clamp: once a VoIP app opens the shared
        // input device macOS applies voice processing to it, and the boosted
        // samples reach us well above 1.0. They are fine in float and clip hard
        // when written as Int16 (the format is deliberate — see D-14 and the
        // float32/RIFF note in CaptureEngine). Nothing the user can fix in
        // System Settings, so say what happened rather than leaving a quietly
        // distorted archive.
        for (label, peak) in [("mic", result.micPeak), ("sys", result.sysPeak)]
        where peak > 1.0 {
            let note = String(format: "%@ track overloaded — peak %.2f (%.1f dB over full "
                                    + "scale); samples above 1.0 are clipped by the Int16 "
                                    + "write. Another app's automatic gain control on the "
                                    + "shared input is the usual cause.",
                              label, peak, 20 * log10(peak))
            notes.append(note)
            Log.warn("\(label) peak \(peak) exceeds full scale — track is clipped")
        }
        if result.micPeak > 1.0 || result.sysPeak > 1.0 {
            notify("Recording was too loud",
                   "A track clipped. The transcript is usually still fine. "
                 + "The job note has the measured peak.")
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
            notify("Could not queue the recording", error.localizedDescription)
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
        JobWriter.discard(staging: staging)
        reset()
        delegate?.recordingStateChanged(isRecording: false, since: nil)
        notify("Recording discarded", "Nothing was saved.")
    }

    private func reset() {
        staging = nil
        jobID = nil
        target = nil
        startupNote = nil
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
            // A crashed in-person capture wrote audio.wav, not mic.wav. Looking
            // only for mic.wav would silently discard it.
            let dualMic = entry.appendingPathComponent(CaptureEngine.dualMicFilename)
            let single = entry.appendingPathComponent(CaptureEngine.singleFilename)
            let isMicOnly = !FileManager.default.fileExists(atPath: dualMic.path)
                && FileManager.default.fileExists(atPath: single.path)
            let mic = isMicOnly ? single : dualMic
            guard FileManager.default.fileExists(atPath: mic.path) else {
                // Never delete a folder that still holds audio. Hard invariant
                // #1 is about not losing source audio, and this branch used to
                // discard a sys.wav-only staging folder outright.
                let leftovers = (try? FileManager.default.contentsOfDirectory(
                    atPath: entry.path))?.filter { $0.hasSuffix(".wav") } ?? []
                if leftovers.isEmpty {
                    JobWriter.discard(staging: entry)
                } else {
                    Log.warn("\(entry.lastPathComponent) has no primary track but holds "
                           + "\(leftovers) — leaving it in .tmp/ for a human")
                }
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
            // Read the real rate and channel count off the file rather than
            // asserting them — the recovered job's meta must describe what is
            // actually on disk.
            let sysURL = entry.appendingPathComponent(CaptureEngine.sysFilename)
            let recovered = try? AVAudioFile(forReading: mic)
            let recoveredRate = recovered?.fileFormat.sampleRate ?? 48_000
            let recoveredChannels = Int(recovered?.fileFormat.channelCount ?? 1)
            let tracks: [CaptureEngine.Track] = isMicOnly
                ? [CaptureEngine.Track(url: single, role: "single", channels: recoveredChannels)]
                : [CaptureEngine.Track(url: dualMic, role: "mic", channels: recoveredChannels),
                   // Read the tap's real channel count too. Hardcoding 2 here is
                   // the same lie this change removed from JobWriter: a live job
                   // reports the measured count, so a recovered one must not
                   // describe the same capture differently.
                   CaptureEngine.Track(
                       url: sysURL, role: "sys",
                       channels: Int((try? AVAudioFile(forReading: sysURL))?
                           .fileFormat.channelCount ?? 2))]
            // Peaks are 0 for a recovered job: the sink that measured them died
            // with the daemon. Reporting 0 says "not measured" and keeps the
            // overload check quiet, rather than inventing a level.
            let result = CaptureEngine.Result(
                tracks: tracks,
                startedAt: started, endedAt: modified, duration: duration,
                sampleRate: recoveredRate, micSilent: false,
                micPeak: 0, sysPeak: 0, sysSilent: false,
                writeError: nil)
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
            notify("Recording stopped", writeError)
            endCapture()
            return
        }
        // The tap can die mid-meeting when the app replaces the helper that
        // renders audio; the process list was a snapshot taken at start.
        //
        // Skipped entirely for a mic-only capture: there is no tap, so the peak
        // is permanently 0 and this would fire "lost the meeting audio" two
        // minutes into every in-person conversation.
        if !engine.isMicOnly {
            if engine.currentSysPeak > 0 {
                sysQuietSince = nil
                engine.resetSysWindowPeak()
            } else if let quiet = sysQuietSince {
                if !warnedTapLost, Date().timeIntervalSince(quiet) >= 120 {
                    warnedTapLost = true
                    Log.error("tap has carried no audio for 2 minutes — helper restarted?")
                    notify("Lost the meeting audio",
                           "No audio from the meeting app for 2 minutes. If the call continues, "
                         + "stop and start the recording again.")
                }
            } else {
                sysQuietSince = Date()
            }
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
            notify("Audio stopped, recording saved",
                   "No audio for 20 seconds, possibly a device change. "
                 + "scribe saved what it captured.")
            endCapture()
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
            notify("Cannot signal the pipeline",
                   "recording.json is not writable. Transcription can run during meetings.")
        }
    }

    private func clearRecordingState() {
        writeRecordingState(recording: false, jobID: nil)
    }

    private func notify(_ title: String, _ body: String) {
        Notifications.post(title: title, body: body)
    }
}

