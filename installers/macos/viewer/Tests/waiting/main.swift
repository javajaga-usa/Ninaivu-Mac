// The Viewer's window opened while Ninaivu is away: it must say so, and open
// the page asked for by itself once Ninaivu answers. A real web view in a window
// kept behind the others, on the Viewer's own helper and a pretend server.
//
//   waiting-test tries    Ninaivu comes back while the window is in view
//   waiting-test hidden   it comes back while nobody can see the window, where
//                         macOS all but stops the page's timers
import AppKit
import Network
import WebKit

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let hidden = CommandLine.arguments.dropFirst().first == "hidden"

/// Runs the main loop until *done*, or fails after *seconds*.
func wait(_ seconds: Double, _ what: String, until done: () -> Bool) {
    let end = Date().addingTimeInterval(seconds)
    while !done() {
        precondition(Date() < end, "timed out: \(what)")
        RunLoop.main.run(until: Date().addingTimeInterval(0.05))
    }
}

/// Answers every request with a small page naming the path asked for.
func pretendServer(_ port: UInt16) throws -> NWListener {
    let params = NWParameters.tcp
    params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: port)!)
    params.allowLocalEndpointReuse = true
    let listener = try NWListener(using: params)
    listener.newConnectionHandler = { connection in
        connection.start(queue: .global())
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, _, _ in
            let path = String(decoding: data ?? Data(), as: UTF8.self).split(separator: " ").dropFirst().first ?? ""
            let body = Data("<title>Gallery \(path)</title>".utf8)
            connection.send(content: responseHead(status: 200, headers: [
                ("Content-Type", "text/html"), ("Content-Length", String(body.count))]) + body,
                contentContext: .finalMessage, completion: .contentProcessed { _ in connection.cancel() })
        }
    }
    listener.start(queue: .global())
    return listener
}

let serverPort = UInt16.random(in: 30000..<40000)
let proxy = Proxy(upstream: URL(string: "http://127.0.0.1:\(serverPort)")!)
var started: Bool?
proxy.start(preferred: UInt16.random(in: 40000..<49000)) { started = $0 }
wait(10, "the helper starts") { started != nil }
precondition(started == true)

let config = WKWebViewConfiguration()
config.websiteDataStore = .nonPersistent()
let view = WKWebView(frame: NSRect(x: 0, y: 0, width: 800, height: 600), configuration: config)
let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 800, height: 600), styleMask: [.borderless],
                      backing: .buffered, defer: false)
window.contentView = view
/// In view as far as the page can tell, though other windows cover it.
func show() {
    let covered = NSSelectorFromString("_setWindowOcclusionDetectionEnabled:")
    precondition(view.responds(to: covered), "WebKit no longer lets a test show a covered window")
    typealias Setter = @convention(c) (AnyObject, Selector, Bool) -> Void
    unsafeBitCast(view.method(for: covered), to: Setter.self)(view, covered, false)
    window.orderBack(nil)
}
if !hidden { show() }
view.load(URLRequest(url: URL(string: proxy.localOrigin + "/?album=7")!))
wait(20, "the waiting page") { view.title == "Waiting for Ninaivu" }

// Something a page asks for is told in a line, not given a page.
var plain: (String?, String?)?
var ask = URLRequest(url: URL(string: proxy.localOrigin + "/api/me")!)
ask.setValue("application/json", forHTTPHeaderField: "Accept")
URLSession.shared.dataTask(with: ask) { _, response, _ in
    let http = response as? HTTPURLResponse
    let got = (http?.value(forHTTPHeaderField: "Content-Type"), http?.value(forHTTPHeaderField: WaitingPage.mark))
    DispatchQueue.main.async { plain = got }
}.resume()
wait(20, "the answer to a page's own question") { plain != nil }
precondition(plain?.0?.hasPrefix("text/plain") == true && plain?.1 == "1")

// Still away after a few tries: still waiting.
RunLoop.main.run(until: Date().addingTimeInterval(7))
precondition(view.title == "Waiting for Ninaivu")

if CommandLine.arguments.count > 2 {     // a picture of the page, to look at
    var saved = false
    view.takeSnapshot(with: nil) { image, _ in
        let png = image?.tiffRepresentation.flatMap(NSBitmapImageRep.init(data:))?.representation(using: .png, properties: [:])
        try? png?.write(to: URL(fileURLWithPath: CommandLine.arguments[2]))
        saved = true
    }
    wait(10, "the picture") { saved }
}

// Ninaivu starts: the page asked for opens, with nobody touching anything.
let server = try pretendServer(serverPort)
if hidden { show() }
wait(20, "the gallery opens by itself") { view.title == "Gallery /?album=7" }
server.cancel()

// The server's name and the reason are text on the page, never markup.
let page = WaitingPage.html(server: "http://a\"><script>", reason: "<b>")
precondition(!page.contains("a\"><script>") && !page.contains("<b>"))
print("waiting page (\(hidden ? "hidden" : "tries")): ok")
