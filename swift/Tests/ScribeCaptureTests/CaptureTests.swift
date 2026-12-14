import AVFoundation
import CoreAudio
import Foundation
import Testing
@testable import ScribeCapture

@Test func silentBuffersDoNotReuseTheSessionPeak() throws {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: dir) }
    let format = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
    func makeTrack(_ name: String) throws -> AVAudioFile {
        try AVAudioFile(forWriting: dir.appendingPathComponent(name), settings: format.settings)
    }
    let sink = try CaptureSink(micFile: makeTrack("mic.caf"), sysFile: makeTrack("sys.caf"),
                               micFormat: format, sysFormat: format, tapBufferIndex: 1)
    let callback = makeCaptureBlock(sink)
    let inputs = AudioBufferList.allocate(maximumBuffers: 2)
    defer { free(inputs.unsafeMutablePointer) }
    var output = AudioBufferList()
    var now = AudioTimeStamp()
    var inputTime = AudioTimeStamp()
    var outputTime = AudioTimeStamp()
    func feed(_ peak: Float) {
        var samples: [Float] = [peak, 0, 0, 0]
        samples.withUnsafeMutableBytes { raw in
            let buffer = AudioBuffer(mNumberChannels: 1, mDataByteSize: UInt32(raw.count),
                                     mData: raw.baseAddress)
            inputs[0] = buffer
            inputs[1] = buffer
            callback(&now, inputs.unsafePointer, &inputTime, &output, &outputTime)
        }
    }
    feed(0.5)
    #expect(sink.writeError == nil)
    #expect(sink.takeWindowPeak() == 0.5)
    feed(0)
    #expect(sink.takeWindowPeak() == 0)
    feed(0.25)
    feed(0.125)
    #expect(sink.takeWindowPeak() == 0.25)
    #expect(sink.sysPeak == 0.5)
    #expect(sink.sysFrames == 16)
}

@Test func warningRequiresTwoMinutesOfContinuousSilence() {
    var monitor = SystemSilenceMonitor()
    let start = ContinuousClock.now
    func sample(peak: Float, now: ContinuousClock.Instant) -> Bool {
        monitor.shouldWarn(peak: peak, now: now)
    }
    #expect(!sample(peak: 0, now: start))
    #expect(!sample(peak: 1, now: start + .seconds(119)))
    #expect(!sample(peak: 0, now: start + .seconds(120)))
    #expect(!sample(peak: 0, now: start + .seconds(239)))
    #expect(sample(peak: 0, now: start + .seconds(240)))
    #expect(!sample(peak: 0, now: start + .seconds(245)))
}

@MainActor
@Test func recoveryRetriesPartialDeletionBeforeReadingAudio() throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: root) }
    let config = Config(jobsRoot: root, stateDir: root.appendingPathComponent("state"),
                        calBinary: "", quick: [], families: [:], meetingApps: [], blocklist: [],
                        minDurationS: 30, defaultLanguage: "fr", heartbeatS: 30,
                        warnings: [], fromConfig: [])
    let (staging, _) = try JobWriter.makeStagingDirectory(config: config, startedAt: Date())
    let audio = staging.appendingPathComponent("mic.wav")
    try Data("fixture".utf8).write(to: audio)
    let result = JobWriter.discard(staging: staging) { _ in
        throw CocoaError(.fileWriteNoPermission)
    }
    #expect(result == .pending)
    #expect(JobWriter.discardRequested(staging))
    #expect(fm.fileExists(atPath: audio.path))
    RecordingController(config: config).recoverOrphans()
    #expect(!fm.fileExists(atPath: staging.path))
    #expect(!JobWriter.discardRequested(staging))
    #expect(try fm.contentsOfDirectory(atPath: config.inbox.path).isEmpty)
}

@MainActor
@Test func quickRestartLeavesRecentAudioForTheNextIdleCheck() async throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: root) }
    let config = Config(jobsRoot: root, stateDir: root.appendingPathComponent("state"),
                        calBinary: root.appendingPathComponent("no-calendar").path,
                        quick: [], families: [:], meetingApps: [], blocklist: [],
                        minDurationS: 0.5, defaultLanguage: "fr", heartbeatS: 30,
                        warnings: [], fromConfig: [])
    let (staging, id) = try JobWriter.makeStagingDirectory(config: config, startedAt: Date())
    let audio = staging.appendingPathComponent(CaptureEngine.singleFilename)
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 16_000, channels: 1))
    do {
        let file = try AVAudioFile(forWriting: audio, settings: format.settings)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 16_000))
        buffer.frameLength = 16_000
        buffer.floatChannelData![0].update(repeating: 0.1, count: 16_000)
        try file.write(from: buffer)
    }
    var messages: [String] = []
    let controller = RecordingController(config: config) { title, _ in messages.append(title) }
    controller.recoverOrphans()
    #expect(fm.fileExists(atPath: audio.path))
    #expect(messages.isEmpty)
    try fm.setAttributes([.modificationDate: Date().addingTimeInterval(-90)], ofItemAtPath: audio.path)
    controller.recoverOrphans()
    controller.recoverOrphans()
    await controller.waitForSaves()
    #expect(messages == ["Recovered a recording"])
    #expect(fm.fileExists(atPath: config.inbox.appendingPathComponent(id + "/audio.wav").path))
    #expect(!fm.fileExists(atPath: staging.path))
}

@Test func captureKeepsPrivateStorageOutsideTheVault() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let jobs = root.appendingPathComponent("jobs")
    let state = root.appendingPathComponent("state")
    let vault = root.appendingPathComponent("notes")
    func validate(_ url: URL, archive: URL? = nil) throws {
        try Config.validateStorage(jobs: jobs, state: state, archive: archive, vault: url)
    }
    try validate(vault)
    try validate(root.appendingPathComponent("state-notes"))
    try validate(jobs.appendingPathComponent("notes"))
    for directory in ["inbox", "processing", "failed", "done", ".tmp", "FAILED"] {
        #expect(throws: ConfigError.self) {
            try validate(jobs.appendingPathComponent(directory).appendingPathComponent("notes"))
        }
    }
    #expect(throws: ConfigError.self) { try validate(state) }
    #expect(throws: ConfigError.self) { try validate(root) }
    #expect(throws: ConfigError.self) { try validate(vault, archive: vault.appendingPathComponent("audio")) }
}

@Test func captureLogRotatesAndExpires() throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try fm.createDirectory(at: root, withIntermediateDirectories: false)
    defer { try? fm.removeItem(at: root) }
    let log = root.appendingPathComponent("capture.log")
    let backup = log.appendingPathExtension("1")
    try Data(repeating: 0, count: 1_048_576).write(to: log)
    try Log.append(Data("current".utf8), to: log)
    #expect(try Data(contentsOf: backup).count == 1_048_576)
    #expect(try String(contentsOf: log, encoding: .utf8) == "current")
    try Log.append(Data("recent".utf8), to: log, now: Date().addingTimeInterval(8 * 86400))
    #expect(try String(contentsOf: backup, encoding: .utf8) == "current")
    try Log.append(Data("fresh".utf8), to: log, now: Date().addingTimeInterval(15 * 86400))
    #expect(try String(contentsOf: log, encoding: .utf8) == "fresh")
    #expect(!fm.fileExists(atPath: backup.path))
}

@Test func linkedJobRootIsCheckedBeforeCapture() throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let vault = root.appendingPathComponent("notes")
    let jobs = root.appendingPathComponent("jobs")
    try fm.createDirectory(at: vault, withIntermediateDirectories: true)
    defer { try? fm.removeItem(at: root) }
    try fm.createSymbolicLink(at: jobs, withDestinationURL: vault)
    #expect(throws: ConfigError.self) {
        try Config.validateStorage(jobs: jobs, state: root.appendingPathComponent("state"),
                                   archive: nil, vault: vault)
    }
}

@Test func diskWarningsFollowTheActualTrackRate() {
    var monitor = DiskBudget()
    let mono: Int64 = 48_000 * 2
    let free = DiskBudget.reserve + mono * 1200
    #expect(monitor.check(available: -1, bytesPerSecond: mono) == nil)
    #expect(monitor.check(available: free, bytesPerSecond: mono) == nil)
    #expect(monitor.check(available: free, bytesPerSecond: mono * 2) == 10)
    #expect(monitor.check(available: free, bytesPerSecond: mono * 2) == nil)
    #expect(monitor.check(available: DiskBudget.reserve + mono * 120, bytesPerSecond: mono) == 2)
    #expect(monitor.check(available: 0, bytesPerSecond: mono) == nil)
    monitor = DiskBudget()
    #expect(monitor.check(available: 0, bytesPerSecond: mono) == 0)
}

@MainActor
@Test(arguments: [(5, 65), (65, 5), (5, 30), (65, 65), (5, 5)])
func recoverUsingBothQuietTracks(mic: Int, meeting: Int) async throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: root) }
    let config = Config(jobsRoot: root, stateDir: root.appendingPathComponent("state"),
                        calBinary: root.appendingPathComponent("no-calendar").path,
                        quick: [], families: [:], meetingApps: [], blocklist: [],
                        minDurationS: 30, defaultLanguage: "fr", heartbeatS: 30,
                        warnings: [], fromConfig: [])
    let start = Date().addingTimeInterval(-240)
    let (staging, id) = try JobWriter.makeStagingDirectory(config: config, startedAt: start)
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 16_000, channels: 1))
    let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 16_000))
    buffer.frameLength = 16_000
    buffer.floatChannelData![0].update(repeating: 0.1, count: 16_000)
    for (name, seconds) in [("mic.wav", mic), ("sys.wav", meeting)] {
        let file = try AVAudioFile(forWriting: staging.appendingPathComponent(name), settings: format.settings)
        for _ in 0..<seconds { try file.write(from: buffer) }
    }
    var messages = [String]()
    let controller = RecordingController(config: config) { title, _ in messages.append(title) }
    for name in ["mic.wav", "sys.wav"] {
        try fm.setAttributes([.modificationDate: start], ofItemAtPath: staging.appendingPathComponent(name).path)
        controller.recoverOrphans()
        if name == "mic.wav" { #expect(!controller.isSaving) }
    }
    if max(mic, meeting) < 30 {
        #expect(!controller.isSaving)
        #expect(fm.fileExists(atPath: staging.path))
        return
    }
    #expect(controller.isSaving)
    controller.recoverOrphans()
    controller.prepareToQuit()
    await controller.waitForSaves()
    #expect(!controller.isSaving)
    #expect(messages == ["Recovered a recording"])
    let job = config.inbox.appendingPathComponent(id)
    let data = try Data(contentsOf: job.appendingPathComponent("meta.json"))
    let meta = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    #expect(meta["ended_at"] as? String == JobWriter.iso8601(start.addingTimeInterval(Double(max(mic, meeting)))))
    #expect((meta["tracks"] as? [[String: Any]])?.count == 2)
    let sys = try AVAudioFile(forReading: job.appendingPathComponent("sys.wav"))
    #expect(sys.length == Int64(meeting * 16_000))
}
