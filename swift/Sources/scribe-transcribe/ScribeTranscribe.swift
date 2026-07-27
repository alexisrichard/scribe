// scribe-transcribe — file transcription via Apple SpeechAnalyzer (macOS 26+).
//
// Usage:
//   scribe-transcribe --audio <path> --locale <bcp47> [--glossary <path>] [--output <path>]
//   scribe-transcribe --prepare --locale <bcp47>          # ensure the model is installed
//   scribe-transcribe --list-locales
//
// Output JSON:
//   { engine, locale, audio_duration_s, elapsed_s,
//     segments: [ { start, end, text, words: [ { text, start, end, confidence } ] } ] }
//
// The locale is always pinned by the caller (D-10) — there is no auto-detect path.
// Word timestamps refer to the original audio file; nothing here compresses time.
//
// Exit codes: 0 ok, 2 bad arguments, 3 locale unsupported, 4 asset install failed,
// 5 audio unreadable, 6 analysis failed.
//
// Verified against macOS 26.5.1 on 2026-07-27: fr_FR supported, model auto-downloads
// without any TCC prompt, word-level audioTimeRange + transcriptionConfidence present.

import AVFoundation
import CoreMedia
import Foundation
import Speech

struct Word: Codable {
    let text: String
    let start: Double
    let end: Double
    let confidence: Double?
}

struct Segment: Codable {
    let start: Double
    let end: Double
    let text: String
    let words: [Word]
}

struct TranscribeOutput: Codable {
    let engine: String
    let locale: String
    let audio_duration_s: Double
    let elapsed_s: Double
    let segments: [Segment]
}

func fail(_ message: String, code: Int32) -> Never {
    FileHandle.standardError.write(("scribe-transcribe: " + message + "\n").data(using: .utf8)!)
    exit(code)
}

func note(_ message: String) {
    FileHandle.standardError.write(("scribe-transcribe: " + message + "\n").data(using: .utf8)!)
}

@main
struct ScribeTranscribe {
    static func main() async {
        var audioPath: String?
        var localeID: String?
        var glossaryPath: String?
        var outputPath: String?
        var prepareOnly = false
        var listLocales = false

        var args = Array(CommandLine.arguments.dropFirst())
        while !args.isEmpty {
            let arg = args.removeFirst()
            switch arg {
            case "--audio":
                guard !args.isEmpty else { fail("--audio needs a path", code: 2) }
                audioPath = args.removeFirst()
            case "--locale":
                guard !args.isEmpty else { fail("--locale needs a BCP-47 identifier", code: 2) }
                localeID = args.removeFirst()
            case "--glossary":
                guard !args.isEmpty else { fail("--glossary needs a path", code: 2) }
                glossaryPath = args.removeFirst()
            case "--output":
                guard !args.isEmpty else { fail("--output needs a path", code: 2) }
                outputPath = args.removeFirst()
            case "--prepare":
                prepareOnly = true
            case "--list-locales":
                listLocales = true
            default:
                fail("unknown argument '\(arg)'", code: 2)
            }
        }

        guard SpeechTranscriber.isAvailable else {
            fail("SpeechTranscriber is not available on this system", code: 3)
        }

        if listLocales {
            let supported = await SpeechTranscriber.supportedLocales
            let installed = await SpeechTranscriber.installedLocales
            let installedSet = Set(installed.map(\.identifier))
            for locale in supported.sorted(by: { $0.identifier < $1.identifier }) {
                print("\(locale.identifier)\(installedSet.contains(locale.identifier) ? " (installed)" : "")")
            }
            exit(0)
        }

        guard let localeID else { fail("--locale is required (the language is pinned, never auto-detected)", code: 2) }
        guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: localeID)) else {
            fail("locale '\(localeID)' is not supported by SpeechTranscriber", code: 3)
        }

        let transcriber = SpeechTranscriber(
            locale: locale,
            transcriptionOptions: [],
            reportingOptions: [],
            attributeOptions: [.audioTimeRange, .transcriptionConfidence]
        )

        do {
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                note("downloading speech model for \(locale.identifier)…")
                try await request.downloadAndInstall()
                note("model installed")
            }
        } catch {
            fail("asset installation failed: \(error)", code: 4)
        }

        if prepareOnly {
            print("ready: \(locale.identifier)")
            exit(0)
        }

        guard let audioPath else { fail("--audio is required", code: 2) }
        guard FileManager.default.fileExists(atPath: audioPath) else {
            fail("no such file: \(audioPath)", code: 5)
        }

        let file: AVAudioFile
        do {
            file = try AVAudioFile(forReading: URL(fileURLWithPath: audioPath))
        } catch {
            fail("cannot read audio: \(error)", code: 5)
        }
        let audioDuration = Double(file.length) / file.processingFormat.sampleRate

        let context = AnalysisContext()
        if let glossaryPath {
            let terms = loadGlossary(glossaryPath)
            if !terms.isEmpty {
                context.contextualStrings[.general] = terms
                note("glossary: \(terms.count) terms")
            }
        }

        let started = Date()
        var segments: [Segment] = []
        do {
            let analyzer = try await SpeechAnalyzer(
                inputAudioFile: file,
                modules: [transcriber],
                analysisContext: context,
                finishAfterFile: true
            )
            _ = analyzer

            for try await result in transcriber.results where result.isFinal {
                segments.append(makeSegment(result))
            }
        } catch {
            fail("analysis failed: \(error)", code: 6)
        }

        let output = TranscribeOutput(
            engine: "apple-speechanalyzer",
            locale: locale.identifier,
            audio_duration_s: audioDuration,
            elapsed_s: Date().timeIntervalSince(started),
            segments: segments
        )

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let json = try! encoder.encode(output)
        if let outputPath {
            // Atomic write: the pipeline may be watching the destination directory.
            do {
                try json.write(to: URL(fileURLWithPath: outputPath), options: .atomic)
            } catch {
                fail("cannot write output: \(error)", code: 6)
            }
        } else {
            print(String(data: json, encoding: .utf8)!)
        }
    }

    /// One term per line; blank lines and #-comments ignored.
    static func loadGlossary(_ path: String) -> [String] {
        guard let raw = try? String(contentsOfFile: path, encoding: .utf8) else {
            note("warning: cannot read glossary at \(path); continuing without it")
            return []
        }
        return raw.split(separator: "\n")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && !$0.hasPrefix("#") }
    }

    static func makeSegment(_ result: SpeechTranscriber.Result) -> Segment {
        let text = result.text
        var words: [Word] = []
        for run in text.runs {
            guard let timeRange = run.audioTimeRange else { continue }
            let raw = String(text[run.range].characters).trimmingCharacters(in: .whitespaces)
            guard !raw.isEmpty else { continue }
            words.append(Word(
                text: raw,
                start: timeRange.start.seconds,
                end: timeRange.end.seconds,
                confidence: run.transcriptionConfidence
            ))
        }
        return Segment(
            start: result.range.start.seconds,
            end: result.range.end.seconds,
            text: String(text.characters).trimmingCharacters(in: .whitespaces),
            words: words
        )
    }
}
