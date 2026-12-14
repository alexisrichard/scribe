// CaptureEngine — process tap + aggregate device, two files, one IOProc.
//
// Verified shape (Specs/01, spike 2026-08-01):
//   tap on the triggering process  ─┐
//                                   ├─ private aggregate ─ one IOProc ─ mic.wav + sys.wav
//   default input device           ─┘
//
// The single-IOProc design is the point: two independently started recordings
// drift, and the pipeline's merge step interleaves by timestamp, so drift
// mis-attributes speech. Both buffers arrive in the same callback, so alignment
// is structural rather than best-effort.
//
// Writing is incremental (AVAudioFile per track). A crash at minute 55 leaves
// two valid, playable files, not a lost meeting.

import AVFoundation
import CoreAudio
import Foundation
import Synchronization

/// Only the audio callback writes the tracks and the session statistics.
/// The watchdog reads atomic snapshots until AudioDeviceStop returns.
final class CaptureSink: @unchecked Sendable {
    let micFile: AVAudioFile
    /// nil in mic-only mode — an in-person meeting has no app to tap.
    let sysFile: AVAudioFile?
    let micFormat: AVAudioFormat
    let sysFormat: AVAudioFormat?

    var micFrames: AVAudioFramePosition = 0
    var sysFrames: AVAudioFramePosition = 0
    // Digital-silence detectors: a tap without TCC returns all-zero samples and
    // no error (spike finding). Measured, not assumed.
    var micPeak: Float = 0
    var sysPeak: Float = 0
    let progress = Atomic<Int64>(0)
    private let window = Atomic<UInt32>(0)
    private let failed = Atomic<Bool>(false)
    private var firstError: String?

    var writeError: String? {
        get { failed.load(ordering: .acquiring) ? firstError : nil }
        set {
            // The callback publishes the first error once. It never changes it.
            guard firstError == nil, let newValue else { return }
            firstError = newValue
            failed.store(true, ordering: .releasing)
        }
    }

    var sysWindowPeak: Float {
        get { Float(bitPattern: window.load(ordering: .relaxed)) }
        set { window.store(newValue.bitPattern, ordering: .relaxed) }
    }

    func takeWindowPeak() -> Float {
        Float(bitPattern: window.exchange(0, ordering: .relaxed))
    }

    func recordSystemPeak(_ peak: Float) {
        sysPeak = max(sysPeak, peak)
        // The callback is the only producer. The watchdog can only reset to zero.
        if peak > sysWindowPeak { sysWindowPeak = peak }
    }
    /// nil in mic-only mode: there is no tap buffer and the IO block must not
    /// go looking for one. Non-nil is the verified index of the tap buffer.
    let tapBufferIndex: Int?

    init(micFile: AVAudioFile, sysFile: AVAudioFile?,
         micFormat: AVAudioFormat, sysFormat: AVAudioFormat?,
         tapBufferIndex: Int?) {
        precondition((sysFile == nil) == (tapBufferIndex == nil),
                     "a sink has either both a tap buffer and a sys file, or neither")
        self.tapBufferIndex = tapBufferIndex
        self.micFile = micFile
        self.sysFile = sysFile
        self.micFormat = micFormat
        self.sysFormat = sysFormat
    }
}

enum CaptureError: LocalizedError {
    case noInputDevice
    case tapCreation(OSStatus)
    case aggregateCreation(OSStatus)
    case ioProc(OSStatus)
    case start(OSStatus)
    case fileCreate(String)
    case unexpectedStreamLayout([Int])
    case blocklisted(String)

    var errorDescription: String? {
        switch self {
        case .noInputDevice: return "no default input device"
        case .tapCreation(let s): return "AudioHardwareCreateProcessTap failed (\(s)) — is system audio recording permitted?"
        case .aggregateCreation(let s): return "AudioHardwareCreateAggregateDevice failed (\(s))"
        case .ioProc(let s): return "AudioDeviceCreateIOProcIDWithBlock failed (\(s))"
        case .start(let s): return "AudioDeviceStart failed (\(s)) — is microphone access permitted?"
        case .fileCreate(let m): return "cannot create output file: \(m)"
        case .unexpectedStreamLayout(let l): return "unexpected aggregate input layout \(l) — refusing to record rather than mis-route tracks"
        case .blocklisted(let b): return "\(b) is in [capture].blocklist — refusing to record it"
        }
    }
}

final class CaptureEngine {
    /// Track filenames. `audio.wav` is the pipeline's canonical single-track
    /// name (Guidelines/ARCHITECTURE.md) — a mic-only job is a `single`-role
    /// job, not a dual job missing half its tracks.
    static let dualMicFilename = "mic.wav"
    static let sysFilename = "sys.wav"
    static let singleFilename = "audio.wav"

    private(set) var isRunning = false
    private(set) var startedAt: Date?
    private(set) var targetBundleID: String?
    private(set) var directory: URL?
    /// Set at start; decides the track roles the Result reports.
    private(set) var isMicOnly = false

    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    /// The raw input device a mic-only capture runs its IOProc on. Unlike the
    /// aggregate it is owned by the system, so it is stopped but never destroyed.
    private var micOnlyDevice = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private var sink: CaptureSink?
    private var sampleRate: Double = 48_000

    /// Starts capture into `directory`, producing mic.wav and sys.wav.
    ///
    /// `families` is the whole alias table, not just this target's aliases: the
    /// blocklist has to be matched with aliases too, or blocklisting
    /// `com.apple.Safari` would fail to exclude `com.apple.WebKit.*`.
    func start(target: AudioProcess, directory: URL, blocklist: [String] = [],
               families: [String: [String]] = [:]) throws {
        precondition(!isRunning)
        let aliases = families[target.appBundleID] ?? []

        guard let inputDevice = CoreAudioHelpers.defaultInputDevice(),
              let inputUID = CoreAudioHelpers.deviceUID(inputDevice) else {
            throw CaptureError.noInputDevice
        }
        sampleRate = CoreAudioHelpers.nominalSampleRate(inputDevice)

        // 1. Tap the triggering app's WHOLE process family — main plus helpers.
        //    Meeting apps render audio in a helper, so tapping only the process
        //    that holds the mic (or the main app) produces a valid but silent
        //    tap. Still scoped to that one app: unrelated system audio (Spotify,
        //    notifications) never reaches sys.wav, which is what a BlackHole
        //    setup gets wrong.
        let blocked: (AudioObjectID) -> Bool = { object in
            guard let own = CoreAudioHelpers.string(object, kAudioProcessPropertyBundleID)
            else { return false }
            return blocklist.contains {
                CoreAudioHelpers.bundleID(own, belongsTo: $0, aliases: families[$0] ?? [])
            }
        }
        var targets = CoreAudioHelpers.processObjects(inFamily: target.appBundleID,
                                                      aliases: aliases)
            .filter { !blocked($0) }
        // The caller's own target is added only when it survives the blocklist.
        // Appending it unconditionally made the filter above decorative: the one
        // process the user explicitly forbade was put straight back, so a
        // blocklisted app was still tapped, recorded, archived and published.
        if !targets.contains(target.objectID) {
            guard !blocked(target.objectID) else {
                Log.warn("refusing to tap \(target.appBundleID) — it is in [capture].blocklist")
                throw CaptureError.blocklisted(target.appBundleID)
            }
            targets.append(target.objectID)
        }
        guard !targets.isEmpty else {
            Log.warn("every process of \(target.appBundleID) is blocklisted — refusing")
            throw CaptureError.blocklisted(target.appBundleID)
        }
        Log.info("tapping \(targets.count) process object(s) of \(target.appBundleID)")
        let description = CATapDescription(stereoMixdownOfProcesses: targets)
        description.name = "scribe capture (\(target.appBundleID))"
        description.muteBehavior = CATapMuteBehavior.unmuted  // never mute the call
        description.isPrivate = true               // invisible to other apps
        var tap = AudioObjectID(kAudioObjectUnknown)
        let tapStatus = AudioHardwareCreateProcessTap(description, &tap)
        guard tapStatus == noErr, tap != kAudioObjectUnknown else {
            throw CaptureError.tapCreation(tapStatus)
        }
        tapID = tap

        // 2. Aggregate: mic sub-device + tap, drift-compensated.
        let aggregateDescription: [String: Any] = [
            kAudioAggregateDeviceNameKey: "scribe capture",
            kAudioAggregateDeviceUIDKey: "com.alexisrichard.scribe.aggregate.\(UUID().uuidString)",
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceMainSubDeviceKey: inputUID,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: inputUID]],
            kAudioAggregateDeviceTapListKey: [[
                kAudioSubTapUIDKey: description.uuid.uuidString,
                kAudioSubTapDriftCompensationKey: true,
            ]],
        ]
        var aggregate = AudioObjectID(kAudioObjectUnknown)
        let aggregateStatus = AudioHardwareCreateAggregateDevice(
            aggregateDescription as CFDictionary, &aggregate)
        guard aggregateStatus == noErr else {
            cleanup()
            throw CaptureError.aggregateCreation(aggregateStatus)
        }
        aggregateID = aggregate

        // 3. Verify the aggregate's INPUT stream layout before trusting buffer
        //    indices. The spike proved the shape for one configuration (mono
        //    built-in mic + stereo tap = 2 buffers); a stereo USB interface
        //    yields [mic L][mic R][tap] and blind indexing would write the
        //    mic's right channel into sys.wav and drop the meeting entirely,
        //    with the silence detector none the wiser (review M1).
        let layout = CoreAudioHelpers.inputBufferLayout(aggregateID)
        guard layout.count >= 2, let tapChannels = layout.last else {
            cleanup()
            throw CaptureError.unexpectedStreamLayout(layout)
        }
        // Mic buffers are everything before the tap; the tap is the last entry
        // because it is appended to the aggregate after the sub-device.
        let micBufferCount = layout.count - 1
        let micChannels = layout[0]
        guard micBufferCount >= 1, micChannels >= 1, tapChannels >= 1 else {
            cleanup()
            throw CaptureError.unexpectedStreamLayout(layout)
        }
        Log.info("aggregate input layout: \(layout) (mic buffers 0..<\(micBufferCount), tap at \(micBufferCount))")

        // 4. Output files at the device rate — never 16 kHz; the pipeline
        //    downsamples for transcription and the originals go to the archive.
        let micFormat = AVAudioFormat(standardFormatWithSampleRate: sampleRate,
                                      channels: AVAudioChannelCount(micChannels))!
        let sysFormat = AVAudioFormat(standardFormatWithSampleRate: sampleRate,
                                      channels: AVAudioChannelCount(tapChannels))!
        let micURL = directory.appendingPathComponent(CaptureEngine.dualMicFilename)
        let sysURL = directory.appendingPathComponent(CaptureEngine.sysFilename)
        let micFile: AVAudioFile
        let sysFile: AVAudioFile
        do {
            micFile = try AVAudioFile(forWriting: micURL, settings: fileSettings(micFormat),
                                      commonFormat: .pcmFormatFloat32, interleaved: false)
            sysFile = try AVAudioFile(forWriting: sysURL, settings: fileSettings(sysFormat),
                                      commonFormat: .pcmFormatFloat32, interleaved: false)
        } catch {
            cleanup()
            throw CaptureError.fileCreate(error.localizedDescription)
        }
        let sink = CaptureSink(micFile: micFile, sysFile: sysFile,
                               micFormat: micFormat, sysFormat: sysFormat,
                               tapBufferIndex: micBufferCount)
        self.sink = sink

        // 5. One IOProc for both streams. The block MUST be built nonisolated —
        //    a closure formed in an actor-isolated context traps on the HAL's
        //    realtime thread under Swift 6 (spike finding, cost a SIGTRAP).
        var proc: AudioDeviceIOProcID?
        let ioStatus = AudioDeviceCreateIOProcIDWithBlock(
            &proc, aggregateID, nil, makeCaptureBlock(sink))
        guard ioStatus == noErr else {
            cleanup()
            throw CaptureError.ioProc(ioStatus)
        }
        procID = proc

        if Task.isCancelled {
            cleanup()
            throw CancellationError()
        }
        let startStatus = AudioDeviceStart(aggregateID, proc)
        guard startStatus == noErr else {
            cleanup()
            throw CaptureError.start(startStatus)
        }

        isRunning = true
        isMicOnly = false
        startedAt = Date()
        targetBundleID = target.appBundleID
        self.directory = directory
        Log.info("capture started: \(target.bundleID) -> \(directory.lastPathComponent) @ \(Int(sampleRate)) Hz")
    }

    /// Starts a MIC-ONLY capture into `directory`, producing `audio.wav`.
    ///
    /// For an in-person meeting there is no app to tap, so this is a plain
    /// IOProc on the default input device: no process tap, no aggregate device,
    /// no drift compensation, and none of `start`'s stream-layout failure modes.
    ///
    /// It also needs only the Microphone TCC grant — Screen & System Audio
    /// Recording is never touched, because nothing is being tapped. A desk
    /// conversation is the least invasive thing this daemon can record.
    func startMicOnly(directory: URL) throws {
        precondition(!isRunning)

        guard let inputDevice = CoreAudioHelpers.defaultInputDevice() else {
            throw CaptureError.noInputDevice
        }
        sampleRate = CoreAudioHelpers.nominalSampleRate(inputDevice)

        // Verify the device's real input layout rather than assuming mono, for
        // the same reason start() does: a stereo USB interface would otherwise
        // have its channel count mis-declared in the WAV header.
        // Refuse an unexpected shape rather than blindly recording stream 0, for
        // the same reason start() does. If the default input is itself an
        // aggregate (a "BlackHole + built-in mic" device is a normal thing to
        // own), layout is e.g. [2, 1]: stream 0 is BlackHole and the microphone
        // is on stream 1. Recording stream 0 yields a full-length, perfectly
        // valid file of digital silence, discovered only after the meeting.
        let layout = CoreAudioHelpers.inputBufferLayout(inputDevice)
        guard layout.count == 1, let micChannels = layout.first, micChannels >= 1 else {
            throw CaptureError.unexpectedStreamLayout(layout)
        }
        Log.info("mic-only input layout: \(layout) (recording buffer 0, \(micChannels) ch)")

        let micFormat = AVAudioFormat(standardFormatWithSampleRate: sampleRate,
                                      channels: AVAudioChannelCount(micChannels))!
        let micURL = directory.appendingPathComponent(CaptureEngine.singleFilename)
        let micFile: AVAudioFile
        do {
            micFile = try AVAudioFile(forWriting: micURL, settings: fileSettings(micFormat),
                                      commonFormat: .pcmFormatFloat32, interleaved: false)
        } catch {
            throw CaptureError.fileCreate(error.localizedDescription)
        }
        let sink = CaptureSink(micFile: micFile, sysFile: nil,
                               micFormat: micFormat, sysFormat: nil,
                               tapBufferIndex: nil)
        self.sink = sink

        // Same nonisolated-block discipline as start(): a closure formed in an
        // actor-isolated context traps on the HAL's realtime thread.
        var proc: AudioDeviceIOProcID?
        let ioStatus = AudioDeviceCreateIOProcIDWithBlock(
            &proc, inputDevice, nil, makeCaptureBlock(sink))
        guard ioStatus == noErr else {
            micOnlyCleanup(device: inputDevice)
            throw CaptureError.ioProc(ioStatus)
        }
        procID = proc
        micOnlyDevice = inputDevice

        if Task.isCancelled {
            micOnlyCleanup(device: inputDevice)
            throw CancellationError()
        }
        let startStatus = AudioDeviceStart(inputDevice, proc)
        guard startStatus == noErr else {
            micOnlyCleanup(device: inputDevice)
            throw CaptureError.start(startStatus)
        }

        isRunning = true
        isMicOnly = true
        startedAt = Date()
        targetBundleID = nil
        self.directory = directory
        Log.info("capture started: in-person (mic only) -> \(directory.lastPathComponent) @ \(Int(sampleRate)) Hz")
    }

    /// Int16, not float32: float32 costs ~2 GB/meeting-hour and RIFF's 32-bit
    /// chunk size wraps at ~3.1 h, silently corrupting long recordings. Int16 at
    /// 48 kHz is archive-grade and the pipeline re-encodes to Opus (review M6).
    private func fileSettings(_ format: AVAudioFormat) -> [String: Any] {
        [AVFormatIDKey: kAudioFormatLinearPCM,
         AVSampleRateKey: format.sampleRate,
         AVNumberOfChannelsKey: format.channelCount,
         AVLinearPCMBitDepthKey: 16,
         AVLinearPCMIsFloatKey: false,
         AVLinearPCMIsNonInterleaved: false]
    }

    var bytesPerSecond: Int64 {
        guard let sink else { return 0 }
        let channels = sink.micFormat.channelCount + (sink.sysFormat?.channelCount ?? 0)
        return Int64(sampleRate * Double(channels) * 2)
    }

    var currentFrameCount: AVAudioFramePosition { sink?.progress.load(ordering: .relaxed) ?? 0 }
    var currentWriteError: String? { sink?.writeError }
    func takeSysWindowPeak() -> Float { sink?.takeWindowPeak() ?? 0 }

    /// One recorded track, as the job contract sees it. The engine is the only
    /// thing that knows the real channel count, so it reports it rather than
    /// letting the writer guess (it used to hardcode 1 and 2, which lied about
    /// every stereo input device).
    struct Track {
        let url: URL
        /// "mic" | "sys" | "single" — the pipeline's role enum.
        let role: String
        let channels: Int
    }

    struct Result {
        /// Every track actually written, already carrying its pipeline role.
        let tracks: [Track]
        let startedAt: Date
        let endedAt: Date
        let duration: TimeInterval
        let sampleRate: Double
        let micSilent: Bool
        /// Highest absolute sample seen on each track, in float scale where 1.0
        /// is full scale. The HAL does NOT clamp to 1.0 — macOS applies voice
        /// processing to a shared input stream once a VoIP app opens it, and the
        /// boosted samples reach every reader of that device. Anything above 1.0
        /// is clipped when we write Int16, so the number is worth keeping.
        let micPeak: Float
        let sysPeak: Float
        /// Only meaningful when a tap was recorded; always false for mic-only,
        /// so an in-person meeting cannot trip the "no meeting audio" alarm.
        let sysSilent: Bool
        let writeError: String?
    }

    @discardableResult
    func stop() -> Result? {
        guard isRunning, let sink, let directory, let startedAt else { return nil }
        let device = isMicOnly ? micOnlyDevice : aggregateID
        if let procID, device != kAudioObjectUnknown {
            AudioDeviceStop(device, procID)
            AudioDeviceDestroyIOProcID(device, procID)
        }
        procID = nil
        let wasMicOnly = isMicOnly
        cleanup()
        isRunning = false

        let endedAt = Date()
        let duration = Double(max(sink.micFrames, sink.sysFrames)) / sampleRate
        let micChannels = Int(sink.micFormat.channelCount)
        let tracks: [Track] = wasMicOnly
            ? [Track(url: directory.appendingPathComponent(CaptureEngine.singleFilename),
                     role: "single", channels: micChannels)]
            : [Track(url: directory.appendingPathComponent(CaptureEngine.dualMicFilename),
                     role: "mic", channels: micChannels),
               Track(url: directory.appendingPathComponent(CaptureEngine.sysFilename),
                     role: "sys", channels: Int(sink.sysFormat?.channelCount ?? 2))]
        let result = Result(
            tracks: tracks,
            startedAt: startedAt,
            endedAt: endedAt,
            // Frames only. Falling back to wall clock made a disk-full capture
            // look like a full-length meeting (review M2).
            duration: duration,
            sampleRate: sampleRate,
            // Digital silence, not "quiet": all-zero samples mean the tap or mic
            // was never actually permitted (spike: TCC fails silently).
            micSilent: sink.micPeak == 0,
            micPeak: sink.micPeak,
            sysPeak: wasMicOnly ? 0 : sink.sysPeak,
            sysSilent: !wasMicOnly && sink.sysPeak == 0,
            writeError: sink.writeError
        )
        self.sink = nil
        self.directory = nil
        self.startedAt = nil
        self.targetBundleID = nil
        self.isMicOnly = false
        if wasMicOnly {
            Log.info(String(format: "capture stopped: %.1fs, mic peak %.4f (mic only)",
                            result.duration, sink.micPeak))
        } else {
            Log.info(String(format: "capture stopped: %.1fs, mic peak %.4f, sys peak %.4f",
                            result.duration, sink.micPeak, sink.sysPeak))
        }
        return result
    }

    /// Unwinds a failed mic-only start. The input device belongs to the system —
    /// stop the IOProc on it, never destroy it.
    private func micOnlyCleanup(device: AudioObjectID) {
        if let procID {
            AudioDeviceDestroyIOProcID(device, procID)
        }
        procID = nil
        sink = nil
        micOnlyDevice = kAudioObjectUnknown
    }

    private func cleanup() {
        // Roll the IOProc back too, or a failed start leaks it along with two
        // open files until the next attempt.
        let device = micOnlyDevice != kAudioObjectUnknown ? micOnlyDevice : aggregateID
        if let procID, device != kAudioObjectUnknown {
            AudioDeviceDestroyIOProcID(device, procID)
        }
        procID = nil
        sink = nil
        micOnlyDevice = kAudioObjectUnknown
        if aggregateID != kAudioObjectUnknown {
            AudioHardwareDestroyAggregateDevice(aggregateID)
            aggregateID = kAudioObjectUnknown
        }
        if tapID != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapID)
            tapID = kAudioObjectUnknown
        }
    }
}

// MARK: - Realtime IO block (nonisolated by construction)

nonisolated func makeCaptureBlock(_ sink: CaptureSink) -> AudioDeviceIOBlock {
    { _, inInputData, _, _, _ in
        let bufferList = UnsafeMutableAudioBufferListPointer(
            UnsafeMutablePointer(mutating: inInputData))
        // Mic-only: one device, no tap. Nothing to index past buffer 0, and no
        // second file to write — so the layout assertion below does not apply.
        guard let tapBufferIndex = sink.tapBufferIndex,
              let sysFile = sink.sysFile, let sysFormat = sink.sysFormat else {
            // Mic-only was started against a verified single-stream device, so
            // any other count means the device reshaped under us. Record it the
            // same way the dual branch does — the watchdog acts on writeError
            // within 5 s — rather than silently recording a different stream.
            guard bufferList.count == 1 else {
                if sink.writeError == nil {
                    sink.writeError = "input stream layout changed mid-recording "
                                    + "(\(bufferList.count) buffers)"
                }
                return
            }
            write(bufferList[0], to: sink.micFile, format: sink.micFormat,
                  frames: &sink.micFrames, peak: &sink.micPeak, sink: sink)
            sink.progress.store(sink.micFrames, ordering: .relaxed)
            return
        }
        // Indices were derived from the aggregate's verified stream layout at
        // start(); if the list reshapes under us (device change), record the
        // anomaly rather than writing one track into the other's file.
        guard bufferList.count == tapBufferIndex + 1 else {
            if sink.writeError == nil {
                sink.writeError = "audio stream layout changed mid-recording (\(bufferList.count) buffers)"
            }
            return
        }
        write(bufferList[0], to: sink.micFile, format: sink.micFormat,
              frames: &sink.micFrames, peak: &sink.micPeak, sink: sink)
        sink.progress.store(sink.micFrames, ordering: .relaxed)
        var bufferPeak: Float = 0
        write(bufferList[tapBufferIndex], to: sysFile, format: sysFormat,
              frames: &sink.sysFrames, peak: &bufferPeak, sink: sink)
        sink.recordSystemPeak(bufferPeak)
    }
}

private nonisolated func write(_ buffer: AudioBuffer, to file: AVAudioFile,
                               format: AVAudioFormat,
                               frames: inout AVAudioFramePosition,
                               peak: inout Float, sink: CaptureSink) {
    guard let data = buffer.mData else { return }
    let channels = Int(buffer.mNumberChannels)
    let sampleCount = Int(buffer.mDataByteSize) / MemoryLayout<Float>.size
    guard channels > 0, sampleCount > 0 else { return }
    let frameCount = sampleCount / channels
    let samples = data.bindMemory(to: Float.self, capacity: sampleCount)

    guard let pcm = AVAudioPCMBuffer(pcmFormat: format,
                                     frameCapacity: AVAudioFrameCount(frameCount)) else { return }
    pcm.frameLength = AVAudioFrameCount(frameCount)
    let destination = pcm.floatChannelData!
    let writableChannels = min(channels, Int(format.channelCount))
    // Any channel we do not fill must be explicitly silent, not whatever the
    // fresh allocation happened to contain.
    for channel in writableChannels..<Int(format.channelCount) {
        destination[channel].update(repeating: 0, count: frameCount)
    }
    for channel in 0..<writableChannels {
        let out = destination[channel]
        for frame in 0..<frameCount {
            let value = samples[frame * channels + channel]
            out[frame] = value
            let magnitude = abs(value)
            if magnitude > peak { peak = magnitude }
        }
    }
    do {
        try file.write(from: pcm)
        frames += AVAudioFramePosition(frameCount)
    } catch {
        // Disk full, or the volume vanished. Record it once; the controller
        // surfaces it and stops rather than writing garbage.
        if sink.writeError == nil { sink.writeError = error.localizedDescription }
    }
}
