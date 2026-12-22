// A window on the Mac that photographs old prints with an iPhone.
//
// Continuity Camera: macOS puts "Take Photo" and "Scan Documents" for each
// iPhone or iPad nearby into a menu an app offers, opens the camera on the
// phone, and hands the full-size picture back over the home's own Wi-Fi and
// Bluetooth. A web page cannot offer that menu, so Scan old prints
// (ninaivu/runtime/print_camera.py) opens this small window instead.
//
//   print-camera <folder> <most>
//
// Every picture is written to <folder> as it arrives (01.heic, 02.jpg, …; a
// document scan's pages as pictures). Exits 0 when "Use these photos" is
// pressed, 2 when the window is closed or cancelled.

import AppKit
import PDFKit

/// The part that knows no window: what the phone sent, written as files.
final class Tray {
    let folder: URL
    let most: Int
    private(set) var files: [URL] = []

    init(folder: URL, most: Int) {
        self.folder = folder
        self.most = most
    }

    var full: Bool { files.count >= most }

    /// The pictures' own bytes first, as the phone took them; anything else
    /// macOS can draw, as a JPEG.
    static let kinds: [(NSPasteboard.PasteboardType, String)] = [
        (.init("public.heic"), "heic"), (.init("public.jpeg"), "jpg"),
        (.png, "png"), (.tiff, "tiff"),
    ]
    static var accepted: [NSPasteboard.PasteboardType] {
        kinds.map { $0.0 } + [.pdf] + NSImage.imageTypes.map { NSPasteboard.PasteboardType($0) }
    }

    /// Everything on the pasteboard, in order. How many pictures were kept.
    @discardableResult
    func take(_ board: NSPasteboard) -> Int {
        let before = files.count
        for item in board.pasteboardItems ?? [] {
            if let data = item.data(forType: .pdf), let pages = PDFDocument(data: data) {
                for at in 0..<pages.pageCount {
                    if let page = pages.page(at: at), let picture = Tray.drawn(page) {
                        keep(picture, "jpg")
                    }
                }
            } else if let (data, suffix) = Tray.kinds.lazy.compactMap({ kind, suffix in
                item.data(forType: kind).map { ($0, suffix) }
            }).first {
                keep(data, suffix)
            }
        }
        if files.count == before, let picture = NSImage(pasteboard: board),
           let tiff = picture.tiffRepresentation,
           let jpeg = NSBitmapImageRep(data: tiff)?.representation(
                using: .jpeg, properties: [.compressionFactor: 0.95]) {
            keep(jpeg, "jpg")
        }
        return files.count - before
    }

    /// A scanned page, at 300 dots to the inch or as many as 6000 a side.
    static func drawn(_ page: PDFPage) -> Data? {
        let box = page.bounds(for: .mediaBox)
        guard box.width > 0, box.height > 0 else { return nil }
        let scale = min(300.0 / 72.0, 6000.0 / max(box.width, box.height))
        guard let bitmap = NSBitmapImageRep(
                bitmapDataPlanes: nil, pixelsWide: Int(box.width * scale),
                pixelsHigh: Int(box.height * scale), bitsPerSample: 8, samplesPerPixel: 4,
                hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                bytesPerRow: 0, bitsPerPixel: 0),
              let context = NSGraphicsContext(bitmapImageRep: bitmap)?.cgContext else { return nil }
        context.setFillColor(.white)
        context.fill(CGRect(x: 0, y: 0, width: bitmap.pixelsWide, height: bitmap.pixelsHigh))
        context.scaleBy(x: scale, y: scale)
        page.draw(with: .mediaBox, to: context)
        return bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.95])
    }

    private func keep(_ data: Data, _ suffix: String) {
        guard !full else { return }
        let file = folder.appendingPathComponent(String(format: "%02d.%@", files.count + 1, suffix))
        guard (try? data.write(to: file, options: .atomic)) != nil else { return }
        files.append(file)
    }
}

/// The view macOS asks "can you take a picture?" and hands it to.
final class Taker: NSView, NSServicesMenuRequestor {
    var tray: Tray!
    var arrived: () -> Void = {}

    override var acceptsFirstResponder: Bool { true }

    override func validRequestor(forSendType sendType: NSPasteboard.PasteboardType?,
                                 returnType: NSPasteboard.PasteboardType?) -> Any? {
        if sendType == nil, let returnType, Tray.accepted.contains(returnType), !tray.full {
            return self
        }
        return super.validRequestor(forSendType: sendType, returnType: returnType)
    }

    func readSelection(from board: NSPasteboard) -> Bool {
        let took = tray.take(board) > 0
        if took { DispatchQueue.main.async(execute: arrived) }
        return took
    }

    func writeSelection(to board: NSPasteboard, types: [NSPasteboard.PasteboardType]) -> Bool { false }
}

@MainActor
final class Camera: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let tray: Tray
    let taker = Taker(frame: NSRect(x: 0, y: 0, width: 520, height: 330))
    let said = NSTextField(wrappingLabelWithString: "")
    let shown = NSStackView()
    let phone = NSButton(title: "Use iPhone…", target: nil, action: nil)
    let done = NSButton(title: "Use these photos", target: nil, action: nil)
    var window: NSWindow!

    init(tray: Tray) { self.tray = tray }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApplication.shared.registerServicesMenuSendTypes([], returnTypes: Tray.accepted)
        taker.tray = tray
        taker.arrived = { [weak self] in self?.show() }
        let title = NSTextField(labelWithString: "Photograph old prints with your iPhone")
        title.font = .boldSystemFont(ofSize: 15)
        said.textColor = .secondaryLabelColor
        said.preferredMaxLayoutWidth = 480
        shown.orientation = .horizontal
        shown.spacing = 6
        shown.heightAnchor.constraint(equalToConstant: 110).isActive = true
        phone.target = self
        phone.action = #selector(choose)
        phone.bezelStyle = .rounded
        done.target = self
        done.action = #selector(finish)
        done.bezelStyle = .rounded
        done.keyEquivalent = "\r"
        let cancel = NSButton(title: "Cancel", target: self, action: #selector(leave))
        cancel.bezelStyle = .rounded
        cancel.keyEquivalent = "\u{1b}"
        let foot = NSStackView(views: [phone, NSView(), cancel, done])
        let all = NSStackView(views: [title, said, shown, foot])
        all.orientation = .vertical
        all.alignment = .leading
        all.spacing = 14
        all.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
        all.translatesAutoresizingMaskIntoConstraints = false
        taker.addSubview(all)
        NSLayoutConstraint.activate([
            all.topAnchor.constraint(equalTo: taker.topAnchor),
            all.bottomAnchor.constraint(equalTo: taker.bottomAnchor),
            all.leadingAnchor.constraint(equalTo: taker.leadingAnchor),
            all.trailingAnchor.constraint(equalTo: taker.trailingAnchor),
            all.widthAnchor.constraint(equalToConstant: 520),
            foot.widthAnchor.constraint(equalToConstant: 480),
        ])
        window = NSWindow(contentRect: taker.frame, styleMask: [.titled, .closable],
                          backing: .buffered, defer: false)
        window.title = "Ninaivu"
        window.contentView = taker
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.setContentSize(taker.fittingSize)
        window.center()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(taker)
        show()
        NSApplication.shared.activate(ignoringOtherApps: true)
        // Ninaivu stopped: nobody is waiting for the photographs any more.
        Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { _ in
            if getppid() == 1 { exit(2) }
        }
    }

    func show() {
        let count = tray.files.count
        said.stringValue = count == 0
            ? "Lay one print, or several with a little space between them, on a table. "
              + "Press “Use iPhone…”, choose your iPhone and Take Photo: its camera opens by itself. "
              + "The iPhone has to be near, with Wi-Fi and Bluetooth on and the same Apple Account."
            : tray.full
                ? "\(count) photos, as many as fit in one go."
                : count == 1 ? "1 photo. Take another, or use it."
                             : "\(count) photos. Take another, or use these."
        for (at, file) in tray.files.enumerated() where at >= shown.arrangedSubviews.count {
            let view = NSImageView()
            view.image = NSImage(contentsOf: file)
            view.imageScaling = .scaleProportionallyUpOrDown
            view.widthAnchor.constraint(lessThanOrEqualToConstant: 110).isActive = true
            view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            view.setContentCompressionResistancePriority(.defaultLow, for: .vertical)
            shown.addArrangedSubview(view)
        }
        phone.isEnabled = !tray.full
        done.isEnabled = count > 0
    }

    /// The menu macOS fills with the phones it can reach.
    static func menu() -> NSMenu {
        let menu = NSMenu()
        let item = NSMenuItem(title: "Import from iPhone or iPad", action: nil, keyEquivalent: "")
        item.identifier = NSMenuItem.importFromDeviceIdentifier
        menu.addItem(item)
        return menu
    }

    @objc func choose() {
        window.makeFirstResponder(taker)
        guard let event = NSApp.currentEvent else { return }
        NSMenu.popUpContextMenu(Camera.menu(), with: event, for: taker)
    }

    @objc func finish() { exit(tray.files.isEmpty ? 2 : 0) }
    @objc func leave() { exit(2) }
    func windowWillClose(_ notification: Notification) { exit(2) }
}

#if !NINAIVU_CAMERA_TEST
@main
enum PrintCamera {
    @MainActor static var camera: Camera!

    @MainActor static func main() {
        let arguments = CommandLine.arguments
        guard arguments.count == 3, let most = Int(arguments[2]), most > 0 else { exit(64) }
        camera = Camera(tray: Tray(folder: URL(fileURLWithPath: arguments[1], isDirectory: true),
                                   most: most))
        let application = NSApplication.shared
        application.setActivationPolicy(.regular)
        application.delegate = camera
        application.run()
    }
}
#endif
