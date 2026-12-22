// What the Control Panel's window, menus and icon are drawn from, and what
// their buttons ask of the bridge (Bridge.swift).

import AppKit
import Observation
import SwiftUI

@MainActor @Observable
final class PanelModel {
    var sample = Sample()
    /// Nothing is known before the first reading.
    var heardFirst = false
    var version = ""
    /// The last thing Ninaivu said about an action.
    var notice = ""
    var noticeIsProblem = false
    /// The last minute of CPU, a reading a second.
    var history: [Double] = []
    /// The people a password can be reset for, while the sheet is up.
    var people: [String]?
    var passwordProblem = ""
    var logSource = LogSource.server
    let logText = LogText()

    @ObservationIgnored var send: ([String: Any]) -> Void = { _ in }

    enum LogSource: String, CaseIterable, Identifiable {
        case server, ai
        var id: String { rawValue }
        var name: String { self == .server ? "Server" : "Local AI" }
    }

    static let kept = 60

    var running: Bool { sample.state == "running" }
    var stopped: Bool { sample.state == "stopped" }
    var busy: Bool { sample.state == "busy" }

    func take(_ new: Sample) {
        heardFirst = true
        history = Array((history + [new.cpu]).suffix(Self.kept))
        if new != sample { sample = new }
    }

    /// Shown at once, before the next reading says the same.
    private func begin(_ label: String) {
        sample.state = "busy"
        sample.status = label
        notice = ""
    }

    func start() { begin("Starting"); send(["do": "start"]) }
    func stop() { begin("Stopping"); send(["do": "stop"]) }
    func restart() { begin("Restarting"); send(["do": "restart"]) }
    func stopThisStart() { send(["do": "stop-start"]) }
    func open(_ page: String, place: String = "") {
        send(["do": "open", "page": page, "place": place])
    }
    func startAtLogin(_ on: Bool) {
        sample.autostart = on
        send(["do": "autostart", "on": on])
    }
    func trustCertificate() { send(["do": "trust"]) }
    func askForPeople() { passwordProblem = ""; send(["do": "people"]) }
    func resetPassword(_ who: String, _ password: String) {
        send(["do": "reset-password", "who": who, "password": password])
    }
    func update() { send(["do": "update"]) }
    func goBack() { send(["do": "go-back"]) }
    func follow(_ source: LogSource?) { send(["do": "logs", "source": source?.rawValue ?? ""]) }
}

/// The log being followed, kept in the text storage the log window shows.
@MainActor
final class LogText {
    let storage = NSTextStorage()
    /// Called after new lines are in.
    var changed: () -> Void = {}
    static let most = 200_000

    func replace(with text: String) {
        storage.setAttributedString(NSAttributedString())
        append(text)
    }

    func append(_ text: String) {
        storage.beginEditing()
        for line in text.split(separator: "\n", omittingEmptySubsequences: false).joinedLines() {
            storage.append(NSAttributedString(string: line, attributes: [
                .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .regular),
                .foregroundColor: Self.colour(line),
            ]))
        }
        if storage.length > Self.most {
            // Whole lines off the top.
            let cut = (storage.string as NSString).range(
                of: "\n", range: NSRange(location: storage.length - Self.most, length: Self.most))
            if cut.location != NSNotFound {
                storage.deleteCharacters(in: NSRange(location: 0, length: cut.location + 1))
            }
        }
        storage.endEditing()
        changed()
    }

    static func colour(_ line: String) -> NSColor {
        if line.contains("ERROR") || line.contains("CRITICAL") || line.hasPrefix("Traceback") {
            return .systemRed
        }
        return line.contains("WARNING") ? .systemOrange : .labelColor
    }
}

private extension Array where Element == Substring {
    /// The lines with their ends back on, the last as it was written.
    func joinedLines() -> [String] {
        enumerated().compactMap { index, line in
            let text = index < count - 1 ? line + "\n" : String(line)[...]
            return text.isEmpty ? nil : String(text)
        }
    }
}
