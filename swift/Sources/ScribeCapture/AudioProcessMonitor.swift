// AudioProcessMonitor — the trigger (D-08).
//
// Watches the Core Audio HAL's process objects and reports when an allowlisted
// app acquires or releases the microphone. Verified against macOS 26.6: the
// process list, bundle IDs, IsRunningInput and property listeners all behave as
// documented (see Specs/01-capture-daemon.md).
//
// Debounce is deliberate on both edges: ~10 s of sustained mic use before
// committing to a job (kills mic tests and huddle previews), ~30 s of release
// before finalizing (survives an AirPods switch mid-call).

import CoreAudio
import Foundation

struct AudioProcess: Sendable, Equatable {
    let objectID: AudioObjectID
    let pid: pid_t
    /// The process's own bundle id, e.g. "com.google.Chrome.helper".
    let bundleID: String
    /// The allowlisted app it belongs to, e.g. "com.google.Chrome". This is
    /// what gets tapped (the whole family) and recorded in meta.
    let appBundleID: String
}

protocol AudioProcessMonitorDelegate: AnyObject, Sendable {
    /// Sustained mic use by an allowlisted app — start capturing.
    func monitorDidConfirmStart(_ process: AudioProcess)
    /// Sustained release — finalize the job.
    func monitorDidConfirmStop()
}

/// How the current capture began. Manual captures are NOT governed by the
/// release debounce: their target may not hold the mic at all (a desk
/// conversation), so watching for release would cut them off (review B3).
enum CaptureMode: Sendable {
    case automatic
    case manual
}

final class AudioProcessMonitor {
    weak var delegate: AudioProcessMonitorDelegate?

    private let config: Config
    private let queue = DispatchQueue(label: "com.alexisrichard.scribe.monitor")
    private var listenerBlock: AudioObjectPropertyListenerBlock?
    private var pollTimer: DispatchSourceTimer?

    private var candidate: AudioProcess?          // seen using mic, not yet confirmed
    private var candidateSince: Date?
    private var active: AudioProcess?             // confirmed, capture running
    private var activeMode: CaptureMode = .automatic
    private var releasedSince: Date?
    /// After an explicit stop/discard, refuse to re-arm on the SAME process
    /// until it actually releases the mic. Without this the panic button
    /// silently starts a new recording one debounce later (review B2).
    private var suppressedPID: pid_t?

    init(config: Config) {
        self.config = config
    }

    func start() {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyProcessObjectList,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)

        let block: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.queue.async { self?.evaluate() }
        }
        listenerBlock = block
        let status = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject), &address, queue, block)
        if status != noErr {
            Log.warn("process-list listener failed (\(status)); relying on polling")
        }

        // The listener fires on list membership changes; IsRunningInput can flip
        // without the list changing, so poll as well. Spec 01 says measure before
        // assuming — this cadence is cheap (a few property reads).
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now(), repeating: 2.0)
        timer.setEventHandler { [weak self] in self?.evaluate() }
        timer.resume()
        pollTimer = timer
        Log.info("trigger monitor started (allowlist: \(config.allowlist.count) apps)")
    }

    func stop() {
        pollTimer?.cancel()
        pollTimer = nil
        if var address = listenerAddress(), let block = listenerBlock {
            AudioObjectRemovePropertyListenerBlock(
                AudioObjectID(kAudioObjectSystemObject), &address, queue, block)
        }
        listenerBlock = nil
    }

    private func listenerAddress() -> AudioObjectPropertyAddress? {
        AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyProcessObjectList,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
    }

    /// Current allowlisted processes holding the input device.
    func micHolders() -> [AudioProcess] {
        CoreAudioHelpers.processObjects().compactMap { objectID in
            guard let bundleID = CoreAudioHelpers.string(objectID, kAudioProcessPropertyBundleID),
                  CoreAudioHelpers.uint32(objectID, kAudioProcessPropertyIsRunningInput) == 1
            else { return nil }
            // Match helpers too: it is `com.google.Chrome.helper` that holds the
            // mic, never `com.google.Chrome`, so exact matching would mean the
            // trigger never fires for Chrome, Teams, Slack or any Electron app.
            // Blocklist wins over allowlist, always.
            guard !config.blocklist.contains(where: {
                      CoreAudioHelpers.bundleID(bundleID, belongsTo: $0) }),
                  let app = config.allowlist.first(where: {
                      CoreAudioHelpers.bundleID(bundleID, belongsTo: $0) })
            else { return nil }
            var pid: pid_t = 0
            _ = CoreAudioHelpers.data(objectID, kAudioProcessPropertyPID, &pid)
            return AudioProcess(objectID: objectID, pid: pid,
                                bundleID: bundleID, appBundleID: app)
        }
    }

    private func evaluate() {
        let holders = micHolders()
        let now = Date()

        if let active {
            // A manual capture is not release-driven: it ends when the human
            // says so (or when the app quits, handled by the controller).
            if activeMode == .manual { return }
            // Recording: watch for sustained release.
            let stillHolding = holders.contains { $0.pid == active.pid }
            if stillHolding {
                releasedSince = nil
            } else if let since = releasedSince {
                if now.timeIntervalSince(since) >= config.stopDebounceS {
                    Log.info("stop confirmed after \(Int(config.stopDebounceS))s release")
                    self.active = nil
                    releasedSince = nil
                    let delegate = self.delegate
                    DispatchQueue.main.async { delegate?.monitorDidConfirmStop() }
                }
            } else {
                releasedSince = now
                Log.info("\(active.bundleID) released the mic; \(Int(config.stopDebounceS))s debounce")
            }
            return
        }

        // Idle: watch for sustained acquisition.
        guard let holder = holders.first else {
            candidate = nil
            candidateSince = nil
            suppressedPID = nil     // everyone let go; re-arm for next time
            return
        }
        if let suppressedPID, holders.contains(where: { $0.pid == suppressedPID }) {
            // The app the user explicitly stopped still holds the mic. Stay off.
            candidate = nil
            candidateSince = nil
            return
        }
        suppressedPID = nil
        if candidate?.pid != holder.pid {
            candidate = holder
            candidateSince = now
            Log.info("\(holder.bundleID) took the mic; \(Int(config.startDebounceS))s debounce")
            return
        }
        if let since = candidateSince, now.timeIntervalSince(since) >= config.startDebounceS {
            Log.info("start confirmed for \(holder.bundleID)")
            active = holder
            candidate = nil
            candidateSince = nil
            let delegate = self.delegate
            DispatchQueue.main.async { delegate?.monitorDidConfirmStart(holder) }
        }
    }

    /// Manual start/stop bypasses debounce but keeps the state machine honest.
    func noteManualStart(_ process: AudioProcess?) {
        queue.async {
            self.active = process
            self.activeMode = .manual
            self.candidate = nil
            self.candidateSince = nil
            self.releasedSince = nil
            self.suppressedPID = nil
        }
    }

    /// Explicit stop or discard. Suppresses re-arming for the process that was
    /// being captured until it releases the mic (review B2).
    func noteManualStop() {
        queue.async {
            self.suppressedPID = self.active?.pid
            self.active = nil
            self.activeMode = .automatic
            self.candidate = nil
            self.candidateSince = nil
            self.releasedSince = nil
        }
    }

    /// The controller failed to start a capture the monitor had confirmed.
    /// Release the state so the debounce can re-arm and try again, rather than
    /// believing a recording is running for the rest of the meeting (review M7).
    func noteStartFailed() {
        queue.async {
            self.active = nil
            self.activeMode = .automatic
            self.candidate = nil
            self.candidateSince = nil
            self.releasedSince = nil
        }
    }
}
