// The Control Panel's other half: `ninaivu-launcher --bridge`, the Python
// that knows how to start and stop Ninaivu (ninaivu/desktop/bridge.py, which
// says what each message means). One JSON object per line, both ways.

import Foundation

struct Card: Decodable, Equatable {
    var heading = "", title = "", detail = ""
    var share: Double?
    var figure = "", left = "", warning = ""
    var stoppable = false
}

/// One reading: everything the window shows.
struct Sample: Decodable, Equatable {
    var state = "stopped"
    var status = ""
    var card: Card?
    var family = "", console = ""
    var https = false, autostart = false
    var goBack = ""
    var cpu = 0.0
    var ram_percent = 0.0, ram_used = 0.0, ram_total = 0.0
    var server_cpu = 0.0, server_ram = 0.0
    var threads = 0
    var battery: Double?
    var plugged: Bool?
    var disk_free = 0.0
    var uptime = 0.0
}

/// Any other message.
struct Message: Decodable {
    let event: String
    var message: String?, title: String?, text: String?, yes: String?, url: String?
    var id: Int?
    var names: [String]?
    var problem: String?
    var fresh: Bool?
    var version: String?
}

final class Bridge: @unchecked Sendable {
    enum Heard { case sample(Sample), message(Message), ended(String) }

    private let process = Process()
    private let input = Pipe(), output = Pipe(), errors = Pipe()
    private let writing = DispatchQueue(label: "org.ninaivu.panel.bridge")
    private var partial = Data()
    private var lastErrors = Data()
    private let hear: @MainActor (Heard) -> Void

    init(launcher: URL, arguments: [String], hear: @escaping @MainActor (Heard) -> Void) {
        self.hear = hear
        process.executableURL = launcher
        process.arguments = ["--bridge"] + arguments
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
    }

    func start() throws {
        // A write to a bridge that has ended is an error to handle, not a
        // signal that ends the app.
        signal(SIGPIPE, SIG_IGN)
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard let self else { return }
            if data.isEmpty {
                handle.readabilityHandler = nil
                self.finish()
            } else {
                self.take(data)
            }
        }
        errors.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            guard let self else { return }
            self.writing.async {
                self.lastErrors.append(data)
                self.lastErrors = Data(self.lastErrors.suffix(4000))
            }
        }
        try process.run()
    }

    func send(_ request: [String: Any]) {
        guard var line = try? JSONSerialization.data(withJSONObject: request) else { return }
        line.append(0x0A)
        writing.async { [input] in try? input.fileHandleForWriting.write(contentsOf: line) }
    }

    /// The app is going: the bridge's input ends, and it leaves by itself.
    func close() {
        writing.sync { try? input.fileHandleForWriting.close() }
    }

    private func finish() {
        // A moment for what it said on standard error to arrive.
        writing.asyncAfter(deadline: .now() + 0.2) { [self] in
            let said = String(decoding: lastErrors, as: UTF8.self)
                .split(separator: "\n").last.map(String.init) ?? ""
            deliver(.ended(said))
        }
    }

    private func take(_ data: Data) {
        partial.append(data)
        while let end = partial.firstIndex(of: 0x0A) {
            let line = Data(partial[partial.startIndex..<end])
            partial = Data(partial[partial.index(after: end)...])
            guard let heard = Bridge.read(line) else { continue }
            deliver(heard)
        }
    }

    /// In the order they came: the main queue keeps it.
    private func deliver(_ heard: Heard) {
        DispatchQueue.main.async { MainActor.assumeIsolated { self.hear(heard) } }
    }

    static func read(_ line: Data) -> Heard? {
        let decoder = JSONDecoder()
        guard let message = try? decoder.decode(Message.self, from: line) else { return nil }
        if message.event == "sample" {
            return (try? decoder.decode(Sample.self, from: line)).map(Heard.sample)
        }
        return .message(message)
    }
}
