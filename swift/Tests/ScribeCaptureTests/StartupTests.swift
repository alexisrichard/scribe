import AVFoundation
import Foundation
import Testing
@testable import ScribeCapture

private func startupConfig(_ root: URL) -> Config {
    Config(jobsRoot: root, stateDir: root.appendingPathComponent("state"),
           calBinary: root.appendingPathComponent("no-calendar").path,
           quick: [], families: [:], meetingApps: [], blocklist: [],
           minDurationS: 30, defaultLanguage: "fr", heartbeatS: 30,
           warnings: [], fromConfig: [])
}

@Test func inboxTimestampComesFromTheActualCapture() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let config = startupConfig(root)
    let request = try #require(ISO8601DateFormatter().date(from: "2026-12-31T23:59:59Z"))
    let (staging, id) = try JobWriter.makeStagingDirectory(config: config, startedAt: request)
    let file = staging.appendingPathComponent(CaptureEngine.singleFilename)
    try Data("fixture".utf8).write(to: file)
    let start = request.addingTimeInterval(4)
    let result = CaptureEngine.Result(
        tracks: [.init(url: file, role: "single", channels: 1)],
        startedAt: start, endedAt: start.addingTimeInterval(60), duration: 60,
        sampleRate: 16_000, micSilent: false, micPeak: 0.1, sysPeak: 0,
        sysSilent: false, writeError: nil)
    let emitted = try JobWriter.finalize(config: config, staging: staging, jobID: id,
                                         result: result, bundleID: nil, triggerApp: nil, notes: nil)
    #expect(emitted == "2027-01-01T000003Z-" + id.suffix(6))
    let url = config.inbox.appendingPathComponent(emitted + "/meta.json")
    let meta = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    #expect(meta["job_id"] as? String == emitted)
    #expect(meta["started_at"] as? String == JobWriter.iso8601(start))
    #expect(!FileManager.default.fileExists(atPath: staging.path))
}

@MainActor
private final class StartupProbe: RecordingControllerDelegate {
    var events = [String]()
    weak var controller: RecordingController?

    func recordingStateChanged(isRecording: Bool, since: Date?) {
        events.append(isRecording ? (since == nil ? "starting" : "recording") : "idle")
    }

    func inspect(_ config: Config, staging: URL, action: String) throws {
        let controller = try #require(controller)
        #expect(events == ["starting"])
        #expect(controller.isRecording)
        let data = try Data(contentsOf: config.recordingState)
        let gate = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(gate["recording"] as? Bool == true)
        #expect(gate["job_id"] as? String == staging.lastPathComponent)
        events.append("opening")
        if action == "panic" {
            controller.discardCapture()
            #expect(JobWriter.discardRequested(staging))
            controller.recoverOrphans()
            #expect(FileManager.default.fileExists(atPath: staging.path))
        } else if action == "stop" {
            controller.endCapture()
        }
    }
}

@MainActor
@Test(arguments: ["failure", "panic", "stop"])
func startupProtectsTheWorkerAndRespondsToUserActions(action: String) async throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: root) }
    let config = startupConfig(root)
    let probe = StartupProbe()
    var messages = [String]()
    let controller = RecordingController(config: config, notify: { title, _ in
        messages.append(title)
    }, openAudio: { config, _, staging in
        try await probe.inspect(config, staging: staging, action: action)
        try Task.checkCancellation()
        throw CaptureError.noInputDevice
    })
    probe.controller = controller
    controller.delegate = probe
    controller.startInPerson()
    controller.startInPerson()
    #expect(probe.events == ["starting"])
    let startup = try #require(controller.startup)
    await startup.value
    #expect(probe.events == ["starting", "opening", "idle"])
    #expect(!controller.isRecording)
    #expect(controller.startup == nil)
    let data = try Data(contentsOf: config.recordingState)
    let gate = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    #expect(gate["recording"] as? Bool == false)
    #expect(try fm.contentsOfDirectory(atPath: config.tmp.path).isEmpty)
    #expect(try fm.contentsOfDirectory(atPath: config.inbox.path).isEmpty)
    if action == "panic" { #expect(messages == ["Recording discarded"]) }
    if action == "failure" { #expect(messages == ["Recording did not start"]) }
    if action == "stop" { #expect(messages.isEmpty) }
}

@MainActor
@Test func aPreviousSaveCannotClearTheNextWorkerGate() async throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: root) }
    var config = startupConfig(root)
    config.minDurationS = 0.5
    let (staging, savedID) = try JobWriter.makeStagingDirectory(config: config, startedAt: Date())
    let audio = staging.appendingPathComponent(CaptureEngine.singleFilename)
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 16_000, channels: 1))
    do {
        let file = try AVAudioFile(forWriting: audio, settings: format.settings)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 16_000))
        buffer.frameLength = 16_000
        buffer.floatChannelData![0].update(repeating: 0.1, count: 16_000)
        try file.write(from: buffer)
    }
    try fm.setAttributes([.modificationDate: Date().addingTimeInterval(-90)], ofItemAtPath: audio.path)
    let controller = RecordingController(config: config, notify: { _, _ in }, openAudio: { _, _, _ in
        // Model a second device that is still starting when the previous job moves.
        try await Task.sleep(for: .seconds(30))
        throw CaptureError.noInputDevice
    })
    controller.recoverOrphans()
    #expect(controller.isSaving)
    controller.startInPerson()
    let startup = try #require(controller.startup)
    defer { startup.cancel() }
    let deadline = ContinuousClock.now + .seconds(5)
    while controller.isSaving && ContinuousClock.now < deadline {
        try await Task.sleep(for: .milliseconds(10))
    }
    #expect(!controller.isSaving)
    #expect(fm.fileExists(atPath: config.inbox.appendingPathComponent(savedID + "/meta.json").path))
    #expect(controller.isRecording)
    let data = try Data(contentsOf: config.recordingState)
    let gate = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    #expect(gate["recording"] as? Bool == true)
    #expect(gate["job_id"] as? String != savedID)
    controller.prepareToQuit()
    await controller.waitForSaves()
    #expect(!controller.isRecording)
}
