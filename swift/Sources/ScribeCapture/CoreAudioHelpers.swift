// Thin, typed wrappers over the AudioObject property API, plus the logger.
// Everything here was exercised by the Phase 2 spike; see Specs/01.

import CoreAudio
import Foundation

enum CoreAudioHelpers {
    static func address(_ selector: AudioObjectPropertySelector,
                        scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal)
        -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                                   mElement: kAudioObjectPropertyElementMain)
    }

    static func data<T>(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector,
                        _ value: inout T) -> OSStatus {
        var addr = address(selector)
        var size = UInt32(MemoryLayout<T>.size)
        return AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &value)
    }

    static func processObjects() -> [AudioObjectID] {
        var addr = address(kAudioHardwarePropertyProcessObjectList)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(
                AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr,
              size > 0 else { return [] }
        var result = [AudioObjectID](repeating: kAudioObjectUnknown,
                                     count: Int(size) / MemoryLayout<AudioObjectID>.stride)
        let status = result.withUnsafeMutableBufferPointer {
            AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject),
                                       &addr, 0, nil, &size, $0.baseAddress!)
        }
        return status == noErr ? result : []
    }

    static func string(_ objectID: AudioObjectID,
                       _ selector: AudioObjectPropertySelector) -> String? {
        var addr = address(selector)
        var size = UInt32(MemoryLayout<CFString?>.size)
        var value: Unmanaged<CFString>?
        guard AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &value) == noErr,
              let value else { return nil }
        return value.takeRetainedValue() as String
    }

    static func uint32(_ objectID: AudioObjectID,
                       _ selector: AudioObjectPropertySelector) -> UInt32? {
        var value: UInt32 = 0
        return data(objectID, selector, &value) == noErr ? value : nil
    }

    static func processObject(forPID pid: pid_t) -> AudioObjectID? {
        var pidValue = pid
        var object = AudioObjectID(kAudioObjectUnknown)
        var addr = address(kAudioHardwarePropertyTranslatePIDToProcessObject)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        let status = withUnsafePointer(to: &pidValue) { pointer in
            AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr,
                                       UInt32(MemoryLayout<pid_t>.size), pointer, &size, &object)
        }
        return (status == noErr && object != kAudioObjectUnknown) ? object : nil
    }

    static func defaultInputDevice() -> AudioObjectID? {
        var device = AudioObjectID(kAudioObjectUnknown)
        guard data(AudioObjectID(kAudioObjectSystemObject),
                   kAudioHardwarePropertyDefaultInputDevice, &device) == noErr,
              device != kAudioObjectUnknown else { return nil }
        return device
    }

    static func deviceUID(_ device: AudioObjectID) -> String? {
        string(device, kAudioDevicePropertyDeviceUID)
    }

    /// Every audio process object belonging to an app bundle family.
    ///
    /// Modern meeting apps are multi-process: Chrome renders audio in
    /// `com.google.Chrome.helper`, Teams in `com.microsoft.teams2.modulehost`,
    /// Electron apps in `<bundle>.helper`. The MAIN process usually renders no
    /// audio at all, so tapping it yields a technically-valid, permanently
    /// SILENT tap. Verified on macOS 26.6: `com.google.Chrome` has no audio
    /// process object while two `com.google.Chrome.helper` objects do.
    static func processObjects(inFamily baseBundleID: String,
                               aliases: [String] = []) -> [AudioObjectID] {
        processObjects().filter { object in
            guard let bundleID = string(object, kAudioProcessPropertyBundleID) else { return false }
            return self.bundleID(bundleID, belongsTo: baseBundleID, aliases: aliases)
        }
    }

    /// True when `bundleID` is the app itself, one of its helpers, or a member
    /// of a configured alias family (Safari -> com.apple.WebKit.*).
    static func bundleID(_ bundleID: String, belongsTo baseBundleID: String,
                         aliases: [String] = []) -> Bool {
        if bundleID == baseBundleID || bundleID.hasPrefix(baseBundleID + ".") { return true }
        return aliases.contains { bundleID == $0 || bundleID.hasPrefix($0 + ".") }
    }

    static func nominalSampleRate(_ device: AudioObjectID) -> Double {
        var rate: Float64 = 0
        _ = data(device, kAudioDevicePropertyNominalSampleRate, &rate)
        return rate > 0 ? rate : 48_000
    }
}

// MARK: - Logging

enum Log {
    nonisolated(unsafe) static var fileURL: URL?
    private static let queue = DispatchQueue(label: "com.alexisrichard.scribe.log")
    private static let formatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return f
    }()

    /// Blocks until every queued line has actually hit the file.
    ///
    /// `write` is async, so anything logged immediately before `exit()` dies
    /// with the process — which silently lost the self-test's verdict lines,
    /// the one place this project looks for capture evidence. Call before any
    /// deliberate exit.
    static func flush() { queue.sync { } }

    static func info(_ message: String) { write("INFO", message) }
    static func warn(_ message: String) { write("WARN", message) }
    static func error(_ message: String) { write("ERROR", message) }

    private static func write(_ level: String, _ message: String) {
        let line = "\(formatter.string(from: Date())) \(level) \(message)\n"
        FileHandle.standardError.write(line.data(using: .utf8)!)
        queue.async {
            guard let url = fileURL else { return }
            try? append(Data(line.utf8), to: url)
        }
    }

    /// Keep a single previous log. Enforce expiry when the app next writes.
    static func append(_ line: Data, to url: URL, now: Date = Date()) throws {
        let fm = FileManager.default
        let previous = url.appendingPathExtension("1")
        let week: TimeInterval = 7 * 24 * 3600
        for path in [previous, url] where fm.fileExists(atPath: path.path) {
            let attributes = try fm.attributesOfItem(atPath: path.path)
            guard attributes[.type] as? FileAttributeType == .typeRegular else {
                throw CocoaError(.fileWriteUnknown)
            }
            let age = now.timeIntervalSince(attributes[.creationDate] as? Date ?? now)
            if age >= 2 * week {
                try fm.removeItem(at: path)
            } else if path == url && (age >= week || (attributes[.size] as? Int ?? 0) >= 1_048_576) {
                // Both files live in the state directory. POSIX rename replaces only the old log.
                guard rename(url.path, previous.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
            }
        }
        if fm.fileExists(atPath: url.path) {
            let handle = try FileHandle(forWritingTo: url)
            defer { try? handle.close() }
            try handle.seekToEnd()
            try handle.write(contentsOf: line)
        } else {
            try line.write(to: url, options: .atomic)
        }
    }
}

extension CoreAudioHelpers {
    /// Channel count per input buffer of a device, in order. Core Audio presents
    /// each device stream as its own AudioBuffer, so this is the ground truth
    /// the IOProc's indices must be derived from.
    static func inputBufferLayout(_ device: AudioObjectID) -> [Int] {
        var addr = address(kAudioDevicePropertyStreamConfiguration,
                           scope: kAudioObjectPropertyScopeInput)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(device, &addr, 0, nil, &size) == noErr,
              size > 0 else { return [] }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size),
                                                   alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        guard AudioObjectGetPropertyData(device, &addr, 0, nil, &size, raw) == noErr else { return [] }
        let list = UnsafeMutableAudioBufferListPointer(
            raw.assumingMemoryBound(to: AudioBufferList.self))
        return list.map { Int($0.mNumberChannels) }
    }
}
