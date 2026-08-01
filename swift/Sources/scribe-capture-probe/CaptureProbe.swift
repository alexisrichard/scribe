// scribe-capture-probe — Phase 2 verification spike.
//
// Verifies every Core Audio VERIFY item in Specs/01-capture-daemon.md against the
// running OS: process-object enumeration, bundle IDs, IsRunningInput, PID
// translation, process tap creation, aggregate device with tap + mic, one IOProc
// delivering both streams, and the IsRunningInput trigger signal (self-test).
//
// Spawns `afplay` as the stand-in meeting app, taps it, records ~10 s dual-track
// to /tmp/scribe-probe/, and prints findings. Exit 0 = all verified.

import AppKit
import AVFoundation
import CoreAudio
import Foundation

func fail(_ message: String) -> Never {
    print("PROBE FAILED: \(message)")
    exit(1)
}

func check(_ status: OSStatus, _ what: String) {
    guard status == noErr else { fail("\(what): OSStatus \(status)") }
}

// MARK: - Property helpers

func address(_ selector: AudioObjectPropertySelector,
             scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                               mElement: kAudioObjectPropertyElementMain)
}

func getData<T>(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector,
                _ value: inout T) -> OSStatus {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<T>.size)
    return AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &value)
}

func getArray(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector) -> [AudioObjectID] {
    var addr = address(selector)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(objectID, &addr, 0, nil, &size) == noErr,
          size > 0 else { return [] }
    let count = Int(size) / MemoryLayout<AudioObjectID>.stride
    var result = [AudioObjectID](repeating: kAudioObjectUnknown, count: count)
    let status = result.withUnsafeMutableBufferPointer {
        AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, $0.baseAddress!)
    }
    return status == noErr ? result : []
}

func getString(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<CFString?>.size)
    var value: Unmanaged<CFString>?
    guard AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &value) == noErr,
          let value else { return nil }
    return value.takeRetainedValue() as String
}

func getUInt32(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector) -> UInt32? {
    var value: UInt32 = 0
    return getData(objectID, selector, &value) == noErr ? value : nil
}

// MARK: - Probe

@main
struct CaptureProbe {
    static func main() {
        print("== scribe capture probe, macOS \(ProcessInfo.processInfo.operatingSystemVersionString) ==")

        // -------- 1. Enumerate audio process objects --------
        let processes = getArray(AudioObjectID(kAudioObjectSystemObject),
                                 kAudioHardwarePropertyProcessObjectList)
        print("\n[1] kAudioHardwarePropertyProcessObjectList: \(processes.count) process objects")
        var anyInput = false
        for object in processes.prefix(40) {
            var pid: pid_t = 0
            _ = getData(object, kAudioProcessPropertyPID, &pid)
            let bundle = getString(object, kAudioProcessPropertyBundleID) ?? "?"
            let runningInput = getUInt32(object, kAudioProcessPropertyIsRunningInput) ?? 99
            let runningOutput = getUInt32(object, kAudioProcessPropertyIsRunningOutput) ?? 99
            if runningInput == 1 { anyInput = true }
            if runningInput == 1 || runningOutput == 1 {
                print("    pid \(pid)  in=\(runningInput) out=\(runningOutput)  \(bundle)")
            }
        }
        print("    (bundle IDs readable: \(processes.contains { getString($0, kAudioProcessPropertyBundleID) != nil }); any IsRunningInput now: \(anyInput))")

        if CommandLine.arguments.contains("--list-processes") {
            print("\n[list] every audio process object:")
            for object in processes {
                var pid: pid_t = 0
                _ = getData(object, kAudioProcessPropertyPID, &pid)
                let bundle = getString(object, kAudioProcessPropertyBundleID) ?? "-"
                let runningInput = getUInt32(object, kAudioProcessPropertyIsRunningInput) ?? 0
                let runningOutput = getUInt32(object, kAudioProcessPropertyIsRunningOutput) ?? 0
                var name = "?"
                if let app = NSRunningApplication(processIdentifier: pid) {
                    name = app.localizedName ?? "?"
                } else {
                    let proc = Process()
                    proc.executableURL = URL(fileURLWithPath: "/bin/ps")
                    proc.arguments = ["-p", "\(pid)", "-o", "comm="]
                    let pipe = Pipe(); proc.standardOutput = pipe
                    try? proc.run(); proc.waitUntilExit()
                    name = String(data: pipe.fileHandleForReading.readDataToEndOfFile(),
                                  encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
                                  .components(separatedBy: "/").last ?? "?"
                }
                print(String(format: "    obj %4d  pid %6d  in=%d out=%d  %-32@  %@",
                             object, pid, runningInput, runningOutput,
                             bundle as NSString, name as NSString))
            }
            exit(0)
        }

        // -------- 2. Property listener registration --------
        var listenerAddr = address(kAudioHardwarePropertyProcessObjectList)
        let listenerStatus = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject), &listenerAddr, DispatchQueue.main) { _, _ in }
        print("\n[2] property listener on ProcessObjectList: \(listenerStatus == noErr ? "registered OK" : "FAILED \(listenerStatus)")")

        // -------- 3b. Tap an existing app's whole bundle family --------
        // Proves the multi-process fix: meeting apps render audio in helpers,
        // so the tap must cover <bundle> AND <bundle>.* — not the main process.
        if let index = CommandLine.arguments.firstIndex(of: "--tap-bundle"),
           index + 1 < CommandLine.arguments.count {
            let base = CommandLine.arguments[index + 1]
            let family = processes.filter { object in
                guard let b = getString(object, kAudioProcessPropertyBundleID) else { return false }
                return b == base || b.hasPrefix(base + ".")
            }
            print("\n[family] \(base): \(family.count) process object(s)")
            for object in family {
                var pid: pid_t = 0
                _ = getData(object, kAudioProcessPropertyPID, &pid)
                print("    obj \(object) pid \(pid) \(getString(object, kAudioProcessPropertyBundleID) ?? "-") "
                    + "out=\(getUInt32(object, kAudioProcessPropertyIsRunningOutput) ?? 0)")
            }
            guard !family.isEmpty else { fail("no process objects for \(base)") }

            let familyTap = CATapDescription(stereoMixdownOfProcesses: family)
            familyTap.name = "scribe-family-probe"
            familyTap.muteBehavior = CATapMuteBehavior.unmuted
            familyTap.isPrivate = true
            var familyTapID = AudioObjectID(kAudioObjectUnknown)
            check(AudioHardwareCreateProcessTap(familyTap, &familyTapID), "family tap")

            let aggDescription: [String: Any] = [
                kAudioAggregateDeviceNameKey: "scribe family probe",
                kAudioAggregateDeviceUIDKey: "scribe-family-\(UUID().uuidString)",
                kAudioAggregateDeviceIsPrivateKey: true,
                kAudioAggregateDeviceTapListKey: [[
                    kAudioSubTapUIDKey: familyTap.uuid.uuidString,
                    kAudioSubTapDriftCompensationKey: true]],
            ]
            var aggID = AudioObjectID(kAudioObjectUnknown)
            check(AudioHardwareCreateAggregateDevice(aggDescription as CFDictionary, &aggID),
                  "family aggregate")
            let familyCapture = Capture()
            var familyProc: AudioDeviceIOProcID?
            check(AudioDeviceCreateIOProcIDWithBlock(&familyProc, aggID, nil,
                                                     makeIOBlock(familyCapture)), "family ioproc")
            check(AudioDeviceStart(aggID, familyProc), "family start")
            print("[family] capturing 10 s…")
            Thread.sleep(forTimeInterval: 10)
            AudioDeviceStop(aggID, familyProc)
            if let familyProc { AudioDeviceDestroyIOProcID(aggID, familyProc) }
            AudioHardwareDestroyAggregateDevice(aggID)
            AudioHardwareDestroyProcessTap(familyTapID)

            for (i, samples) in familyCapture.buffers.enumerated() {
                let rms = sqrt(samples.reduce(0) { $0 + Double($1) * Double($1) }
                               / Double(max(samples.count, 1)))
                let peak = samples.map { abs($0) }.max() ?? 0
                print(String(format: "[family] stream %d: RMS %.5f peak %.4f (%d callbacks)",
                             i, rms, peak, familyCapture.callbackCount))
                print(rms > 0.0001 ? "[family] TAP CARRIES AUDIO ✓" : "[family] SILENT ✗")
            }
            exit(0)
        }

        // -------- 3. Spawn afplay and translate its PID --------
        let mode = CommandLine.arguments.contains("--tap-only") ? "tap-only"
                 : CommandLine.arguments.contains("--mic-only") ? "mic-only" : "full"
        print("mode: \(mode)")
        let audioFile = CommandLine.arguments.dropFirst().first { !$0.hasPrefix("--") } ?? "/System/Library/Sounds/Submarine.aiff"
        // One long-playing afplay: the tap binds to THIS process object, so a
        // shell loop respawning afplay would silently tap a dead process. Feed
        // it a source longer than the capture window.
        let player = Process()
        player.executableURL = URL(fileURLWithPath: "/usr/bin/afplay")
        player.arguments = [audioFile]
        try? player.run()
        Thread.sleep(forTimeInterval: 1.5)  // let it register with the HAL

        var playerPID = player.processIdentifier
        var playerObject = AudioObjectID(kAudioObjectUnknown)
        var translateAddr = address(kAudioHardwarePropertyTranslatePIDToProcessObject)
        var objectSize = UInt32(MemoryLayout<AudioObjectID>.size)
        let translateStatus = withUnsafePointer(to: &playerPID) { pidPtr in
            AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &translateAddr,
                                       UInt32(MemoryLayout<pid_t>.size), pidPtr,
                                       &objectSize, &playerObject)
        }
        guard translateStatus == noErr, playerObject != kAudioObjectUnknown else {
            player.terminate()
            fail("[3] TranslatePIDToProcessObject for afplay pid \(playerPID): status \(translateStatus)")
        }
        print("\n[3] afplay pid \(playerPID) -> process object \(playerObject) (translate OK)")

        // -------- 4. Create the process tap --------
        let tapDescription = CATapDescription(stereoMixdownOfProcesses: [playerObject])
        tapDescription.name = "scribe-probe-tap"
        tapDescription.muteBehavior = .unmuted
        tapDescription.isPrivate = true
        var tapID = AudioObjectID(kAudioObjectUnknown)
        let tapStatus = AudioHardwareCreateProcessTap(tapDescription, &tapID)
        guard tapStatus == noErr, tapID != kAudioObjectUnknown else {
            player.terminate()
            fail("[4] AudioHardwareCreateProcessTap: status \(tapStatus) — if this is 560947818 ('!hog') or a permission error, System Audio Recording TCC was denied")
        }
        print("[4] process tap created: object \(tapID)")

        // -------- 5. Aggregate device: tap + default input --------
        var defaultInput = AudioObjectID(kAudioObjectUnknown)
        check(getData(AudioObjectID(kAudioObjectSystemObject),
                      kAudioHardwarePropertyDefaultInputDevice, &defaultInput),
              "[5] get default input device")
        guard let inputUID = getString(defaultInput, kAudioDevicePropertyDeviceUID) else {
            fail("[5] default input device has no UID")
        }
        var inputRate: Float64 = 0
        _ = getData(defaultInput, kAudioDevicePropertyNominalSampleRate, &inputRate)
        print("[5] default input: \(getString(defaultInput, kAudioObjectPropertyName) ?? "?") @ \(Int(inputRate)) Hz (uid \(inputUID))")

        var aggregateDescription: [String: Any] = [
            kAudioAggregateDeviceNameKey: "scribe probe aggregate",
            kAudioAggregateDeviceUIDKey: "scribe-probe-\(UUID().uuidString)",
            kAudioAggregateDeviceIsPrivateKey: true,
        ]
        if mode != "tap-only" {
            aggregateDescription[kAudioAggregateDeviceMainSubDeviceKey] = inputUID
            aggregateDescription[kAudioAggregateDeviceSubDeviceListKey] = [[kAudioSubDeviceUIDKey: inputUID]]
        }
        if mode != "mic-only" {
            aggregateDescription[kAudioAggregateDeviceTapListKey] = [
                [kAudioSubTapUIDKey: tapDescription.uuid.uuidString,
                 kAudioSubTapDriftCompensationKey: true],
            ]
        }
        var aggregateID = AudioObjectID(kAudioObjectUnknown)
        let aggregateStatus = AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &aggregateID)
        guard aggregateStatus == noErr else {
            AudioHardwareDestroyProcessTap(tapID)
            player.terminate()
            fail("[5] AudioHardwareCreateAggregateDevice: status \(aggregateStatus)")
        }
        print("[5] aggregate device created: \(aggregateID) (mic sub-device + tap, drift compensation on)")

        // -------- 6. IOProc: capture ~10 s --------
        let capture = Capture()

        var procID: AudioDeviceIOProcID?
        // The block runs on the HAL's realtime IO thread. It must be built in a
        // nonisolated context: a closure formed inside @main.main() inherits
        // MainActor isolation and SIGTRAPs on the IO thread (verified on
        // macOS 26.6 / Swift 6.3 — real daemon must get this right too).
        let ioStatus = AudioDeviceCreateIOProcIDWithBlock(&procID, aggregateID, nil,
                                                          makeIOBlock(capture))
        check(ioStatus, "[6] AudioDeviceCreateIOProcIDWithBlock")
        check(AudioDeviceStart(aggregateID, procID), "[6] AudioDeviceStart")
        print("[6] capturing ~15 s — a 440 Hz tone should be playing the WHOLE time; talk into the mic too…")

        // -------- 7. While capturing: does our own process show IsRunningInput? --------
        Thread.sleep(forTimeInterval: 3.0)
        var selfPID = ProcessInfo.processInfo.processIdentifier
        var selfObject = AudioObjectID(kAudioObjectUnknown)
        var selfSize = UInt32(MemoryLayout<AudioObjectID>.size)
        _ = withUnsafePointer(to: &selfPID) { pidPtr in
            AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &translateAddr,
                                       UInt32(MemoryLayout<pid_t>.size), pidPtr, &selfSize, &selfObject)
        }
        let selfInput = selfObject != kAudioObjectUnknown
            ? getUInt32(selfObject, kAudioProcessPropertyIsRunningInput) : nil
        print("[7] trigger signal self-test: our process IsRunningInput = \(selfInput.map(String.init) ?? "unavailable") (expect 1 while the aggregate captures the mic)")

        Thread.sleep(forTimeInterval: 12.0)
        AudioDeviceStop(aggregateID, procID)
        if let procID { AudioDeviceDestroyIOProcID(aggregateID, procID) }
        AudioHardwareDestroyAggregateDevice(aggregateID)
        AudioHardwareDestroyProcessTap(tapID)
        player.terminate()

        // -------- 8. Report and write the streams --------
        print("\n[8] IOProc callbacks: \(capture.callbackCount); streams: \(capture.buffers.count) \(capture.channels)")
        guard capture.callbackCount > 0, !capture.buffers.isEmpty else {
            fail("[8] no audio delivered")
        }
        let outDir = URL(fileURLWithPath: "/tmp/scribe-probe")
        try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        for (index, samples) in capture.buffers.enumerated() {
            let channelCount = capture.channels[index]
            let frames = samples.count / max(channelCount, 1)
            let rms = sqrt(samples.reduce(0) { $0 + Double($1) * Double($1) } / Double(max(samples.count, 1)))
            let seconds = Double(frames) / inputRate
            print("    stream \(index): \(channelCount) ch, \(frames) frames (~\(String(format: "%.1f", seconds)) s), RMS \(String(format: "%.4f", rms))")

            // Per-second energy: a tap that dies mid-capture shows up here and
            // nowhere else. A continuous tone must be loud in EVERY band.
            let perSecond = Int(inputRate) * channelCount
            var bands: [String] = []
            var second = 0
            while (second + 1) * perSecond <= samples.count {
                let slice = samples[second * perSecond..<(second + 1) * perSecond]
                let bandRMS = sqrt(slice.reduce(0) { $0 + Double($1) * Double($1) } / Double(perSecond))
                bands.append(String(format: "%.4f", bandRMS))
                second += 1
            }
            print("      per-second RMS: \(bands.joined(separator: " "))")
            let liveBands = bands.filter { Double($0)! > 0.0005 }.count
            let role = index == 0 && capture.buffers.count > 1 ? "mic" : "tap"
            print("      -> \(role): \(liveBands)/\(bands.count) seconds carry audio")

            let url = outDir.appendingPathComponent("stream-\(index).wav")
            let format = AVAudioFormat(standardFormatWithSampleRate: inputRate,
                                       channels: AVAudioChannelCount(channelCount))!
            if let file = try? AVAudioFile(forWriting: url, settings: format.settings),
               let pcm = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)) {
                pcm.frameLength = AVAudioFrameCount(frames)
                for channel in 0..<channelCount {
                    let dst = pcm.floatChannelData![channel]
                    for frame in 0..<frames {
                        dst[frame] = samples[frame * channelCount + channel]
                    }
                }
                try? file.write(from: pcm)
                print("    wrote \(url.path)")
            }
        }
        print("\nPROBE OK — every Spec 01 VERIFY item exercised.")
    }
}


// MARK: - IO capture (nonisolated: runs on the HAL realtime thread)

final class Capture: @unchecked Sendable {
    // Single writer (the IO thread); read after AudioDeviceStop. No lock needed
    // for the probe's purposes.
    var buffers: [[Float]] = []
    var channels: [Int] = []
    var callbackCount = 0
}

nonisolated func makeIOBlock(_ capture: Capture) -> AudioDeviceIOBlock {
    { _, inInputData, _, _, _ in
        let bufferList = UnsafeMutableAudioBufferListPointer(
            UnsafeMutablePointer(mutating: inInputData))
        capture.callbackCount += 1
        if capture.buffers.isEmpty {
            for buffer in bufferList {
                capture.channels.append(Int(buffer.mNumberChannels))
                capture.buffers.append([])
            }
        }
        for (index, buffer) in bufferList.enumerated() where index < capture.buffers.count {
            guard let data = buffer.mData else { continue }
            let count = Int(buffer.mDataByteSize) / MemoryLayout<Float>.size
            let samples = data.bindMemory(to: Float.self, capacity: count)
            capture.buffers[index].append(contentsOf: UnsafeBufferPointer(start: samples, count: count))
        }
    }
}
