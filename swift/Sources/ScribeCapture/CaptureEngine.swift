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

/// State shared with the realtime IO thread. `@unchecked Sendable` because the
/// HAL calls the block on its own thread and Swift cannot prove our discipline:
/// the IO thread is the only writer of the file handles, and control-thread
/// access happens only after AudioDeviceStop.
final class CaptureSink: @unchecked Sendable {
    let micFile: AVAudioFile
    let sysFile: AVAudioFile
    let micFormat: AVAudioFormat
    let sysFormat: AVAudioFormat

    var micFrames: AVAudioFramePosition = 0
    var sysFrames: AVAudioFramePosition = 0
    // Digital-silence detectors: a tap without TCC returns all-zero samples and
    // no error (spike finding). Measured, not assumed.
    var micPeak: Float = 0
    var sysPeak: Float = 0
    var writeError: String?

    init(micFile: AVAudioFile, sysFile: AVAudioFile,
         micFormat: AVAudioFormat, sysFormat: AVAudioFormat) {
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

    var errorDescription: String? {
        switch self {
        case .noInputDevice: return "no default input device"
        case .tapCreation(let s): return "AudioHardwareCreateProcessTap failed (\(s)) — is system audio recording permitted?"
        case .aggregateCreation(let s): return "AudioHardwareCreateAggregateDevice failed (\(s))"
        case .ioProc(let s): return "AudioDeviceCreateIOProcIDWithBlock failed (\(s))"
        case .start(let s): return "AudioDeviceStart failed (\(s)) — is microphone access permitted?"
        case .fileCreate(let m): return "cannot create output file: \(m)"
        }
    }
}

final class CaptureEngine {
    private(set) var isRunning = false
    private(set) var startedAt: Date?
    private(set) var targetBundleID: String?
    private(set) var directory: URL?

    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private var sink: CaptureSink?
    private var sampleRate: Double = 48_000

    /// Starts capture into `directory`, producing mic.wav and sys.wav.
    func start(target: AudioProcess, directory: URL) throws {
        precondition(!isRunning)

        guard let inputDevice = CoreAudioHelpers.defaultInputDevice(),
              let inputUID = CoreAudioHelpers.deviceUID(inputDevice) else {
            throw CaptureError.noInputDevice
        }
        sampleRate = CoreAudioHelpers.nominalSampleRate(inputDevice)

        // 1. Tap only the triggering process: unrelated system audio (Spotify,
        //    notifications) never reaches sys.wav. This is what a BlackHole
        //    setup gets wrong.
        let description = CATapDescription(stereoMixdownOfProcesses: [target.objectID])
        description.name = "scribe capture (\(target.bundleID))"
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

        // 3. Output files at the device rate — never 16 kHz; the pipeline
        //    downsamples for transcription and the originals go to the archive.
        let micFormat = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
        let sysFormat = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 2)!
        let settings: (AVAudioFormat) -> [String: Any] = { format in
            [AVFormatIDKey: kAudioFormatLinearPCM,
             AVSampleRateKey: format.sampleRate,
             AVNumberOfChannelsKey: format.channelCount,
             AVLinearPCMBitDepthKey: 32,
             AVLinearPCMIsFloatKey: true,
             AVLinearPCMIsNonInterleaved: false]
        }
        let micURL = directory.appendingPathComponent("mic.wav")
        let sysURL = directory.appendingPathComponent("sys.wav")
        let micFile: AVAudioFile
        let sysFile: AVAudioFile
        do {
            micFile = try AVAudioFile(forWriting: micURL, settings: settings(micFormat),
                                      commonFormat: .pcmFormatFloat32, interleaved: false)
            sysFile = try AVAudioFile(forWriting: sysURL, settings: settings(sysFormat),
                                      commonFormat: .pcmFormatFloat32, interleaved: false)
        } catch {
            cleanup()
            throw CaptureError.fileCreate(error.localizedDescription)
        }
        let sink = CaptureSink(micFile: micFile, sysFile: sysFile,
                               micFormat: micFormat, sysFormat: sysFormat)
        self.sink = sink

        // 4. One IOProc for both streams. The block MUST be built nonisolated —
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

        let startStatus = AudioDeviceStart(aggregateID, proc)
        guard startStatus == noErr else {
            cleanup()
            throw CaptureError.start(startStatus)
        }

        isRunning = true
        startedAt = Date()
        targetBundleID = target.bundleID
        self.directory = directory
        Log.info("capture started: \(target.bundleID) -> \(directory.lastPathComponent) @ \(Int(sampleRate)) Hz")
    }

    struct Result {
        let micURL: URL
        let sysURL: URL
        let startedAt: Date
        let endedAt: Date
        let duration: TimeInterval
        let sampleRate: Double
        let micSilent: Bool
        let sysSilent: Bool
        let writeError: String?
    }

    @discardableResult
    func stop() -> Result? {
        guard isRunning, let sink, let directory, let startedAt else { return nil }
        if let procID {
            AudioDeviceStop(aggregateID, procID)
            AudioDeviceDestroyIOProcID(aggregateID, procID)
        }
        procID = nil
        cleanup()
        isRunning = false

        let endedAt = Date()
        let duration = Double(sink.micFrames) / sampleRate
        let result = Result(
            micURL: directory.appendingPathComponent("mic.wav"),
            sysURL: directory.appendingPathComponent("sys.wav"),
            startedAt: startedAt,
            endedAt: endedAt,
            duration: duration > 0 ? duration : endedAt.timeIntervalSince(startedAt),
            sampleRate: sampleRate,
            // Digital silence, not "quiet": all-zero samples mean the tap or mic
            // was never actually permitted (spike: TCC fails silently).
            micSilent: sink.micPeak == 0,
            sysSilent: sink.sysPeak == 0,
            writeError: sink.writeError
        )
        self.sink = nil
        self.directory = nil
        self.startedAt = nil
        self.targetBundleID = nil
        Log.info(String(format: "capture stopped: %.1fs, mic peak %.4f, sys peak %.4f",
                        result.duration, sink.micPeak, sink.sysPeak))
        return result
    }

    private func cleanup() {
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
        // Stream order follows the aggregate's composition: sub-device (mic)
        // first, then the tap. Guard anyway — a device change could reshape it.
        guard bufferList.count >= 2 else { return }

        write(bufferList[0], to: sink.micFile, format: sink.micFormat,
              frames: &sink.micFrames, peak: &sink.micPeak, sink: sink)
        write(bufferList[1], to: sink.sysFile, format: sink.sysFormat,
              frames: &sink.sysFrames, peak: &sink.sysPeak, sink: sink)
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
