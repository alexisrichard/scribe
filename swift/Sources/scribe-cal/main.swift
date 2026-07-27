// scribe-cal — EventKit lookup helper.
//
// Usage: scribe-cal --from <ISO8601> --to <ISO8601>
// Prints JSON: { "authorized": Bool, "events": [ { event_id, title, organiser,
// attendees, start, end, calendar } ] } for events overlapping the window.
//
// Exit codes: 0 ok, 2 bad arguments, 5 calendar access denied.
//
// Separate binary (not daemon-embedded) so the USB path gets the same lookup and
// the EventKit TCC grant belongs to one small thing — see ARCHITECTURE.md.

import EventKit
import Foundation

struct CalEvent: Codable {
    let event_id: String
    let title: String
    let organiser: String?
    let attendees: [String]
    let start: String
    let end: String
    let calendar: String
}

struct Output: Codable {
    let authorized: Bool
    let events: [CalEvent]
}

func fail(_ message: String, code: Int32) -> Never {
    FileHandle.standardError.write(("scribe-cal: " + message + "\n").data(using: .utf8)!)
    exit(code)
}

func parseISO(_ s: String) -> Date? {
    let withFractional = ISO8601DateFormatter()
    withFractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = withFractional.date(from: s) { return d }
    let plain = ISO8601DateFormatter()
    plain.formatOptions = [.withInternetDateTime]
    return plain.date(from: s)
}

func emit(_ output: Output) {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    print(String(data: try! encoder.encode(output), encoding: .utf8)!)
}

var from: Date?
var to: Date?
var args = Array(CommandLine.arguments.dropFirst())
while !args.isEmpty {
    let arg = args.removeFirst()
    switch arg {
    case "--from":
        guard !args.isEmpty, let d = parseISO(args.removeFirst()) else { fail("--from needs an ISO8601 date", code: 2) }
        from = d
    case "--to":
        guard !args.isEmpty, let d = parseISO(args.removeFirst()) else { fail("--to needs an ISO8601 date", code: 2) }
        to = d
    default:
        fail("unknown argument '\(arg)'. Usage: scribe-cal --from <ISO8601> --to <ISO8601>", code: 2)
    }
}
guard let from, let to, from < to else {
    fail("required: --from <ISO8601> --to <ISO8601>, from < to", code: 2)
}

let store = EKEventStore()
let (granted, requestError): (Bool, Error?) = await withCheckedContinuation { continuation in
    store.requestFullAccessToEvents { ok, error in
        continuation.resume(returning: (ok, error))
    }
}

if !granted {
    emit(Output(authorized: false, events: []))
    if let requestError {
        FileHandle.standardError.write("scribe-cal: access denied: \(requestError)\n".data(using: .utf8)!)
    }
    exit(5)
}

let predicate = store.predicateForEvents(withStart: from, end: to, calendars: nil)
let iso = ISO8601DateFormatter()
iso.formatOptions = [.withInternetDateTime]

let events = store.events(matching: predicate)
    .filter { !$0.isAllDay }
    .map { event in
        CalEvent(
            event_id: event.eventIdentifier ?? "",
            title: event.title ?? "",
            organiser: event.organizer?.name,
            attendees: (event.attendees ?? []).compactMap { $0.name },
            start: iso.string(from: event.startDate),
            end: iso.string(from: event.endDate),
            calendar: event.calendar?.title ?? ""
        )
    }
    .sorted { $0.start < $1.start }

emit(Output(authorized: true, events: events))
