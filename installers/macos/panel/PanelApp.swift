// Ninaivu.app as the Mac sees it: the Control Panel's window, its icon in the
// menu bar, the menus, notifications, and what a click elsewhere on the Mac
// asks for (a widget, a Spotlight result, Siri).
//
// Closing the window leaves the icon in the menu bar; quitting leaves Ninaivu
// running, as it always has. One Ninaivu at a time: the bridge says when
// another is open already, and has told that one to show itself.

import AppKit
import CoreSpotlight
import SwiftUI
import UserNotifications

@MainActor
final class PanelApp: NSObject, NSApplicationDelegate, NSWindowDelegate, NSMenuItemValidation,
                      @preconcurrency UNUserNotificationCenterDelegate {
    private let model = PanelModel()
    private let arguments: [String]
    private var bridge: Bridge?
    private var greeted = false
    private var window: NSWindow?
    private var logWindow: NSWindow?
    private var icon: NSStatusItem?
    private var toldWhereItWent = false
    /// Asked for before the bridge was there to be asked.
    private var waiting: [[String: Any]] = []

    init(arguments: [String]) {
        self.arguments = arguments
        super.init()
    }

    static func run(_ arguments: [String]) {
        // Scroll bars show only while something scrolls, with a mouse plugged in
        // too. A default, so "Always" chosen in System Settings still wins.
        UserDefaults.standard.register(defaults: ["AppleShowScrollBars": "WhenScrolling"])
        let application = NSApplication.shared
        let delegate = PanelApp(arguments: arguments)
        application.delegate = delegate
        withExtendedLifetime(delegate) { application.run() }
    }

    // MARK: - Opening and ending

    func applicationWillFinishLaunching(_ notification: Notification) {
        NSApp.mainMenu = mainMenu()
        UNUserNotificationCenter.current().delegate = self
        model.send = { [weak self] in self?.ask($0) }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Opened by the person, or by macOS for Siri, a widget or Spotlight:
        // only the first brings up the window and starts Ninaivu.
        let byPerson = notification.userInfo?[NSApplication.launchIsDefaultUserInfoKey] as? Bool ?? true
        let minimised = !arguments.isEmpty || !byPerson
        putIconInMenuBar()
        if minimised {
            NSApp.setActivationPolicy(.accessory)
        } else {
            showWindow()
        }
        startBridge(arguments.isEmpty && !byPerson ? ["--quiet"] : arguments)
    }

    private func startBridge(_ arguments: [String]) {
        let bridge = Bridge(launcher: NinaivuMain.launcher(), arguments: arguments) { [weak self] in self?.hear($0) }
        self.bridge = bridge
        do {
            try bridge.start()
        } catch {
            fail(error.localizedDescription)
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return false
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ notification: Notification) { bridge?.close() }

    private func fail(_ words: String) {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Ninaivu could not be opened"
        alert.informativeText = words.isEmpty ? "Ninaivu’s own program ended unexpectedly." : words
        NSApp.activate()
        alert.runModal()
        NSApp.terminate(nil)
    }

    // MARK: - What a click elsewhere asks for

    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls {
            if let (page, place) = Self.destination(url) { model.open(page, place: place) }
        }
    }

    func application(_ application: NSApplication, continue activity: NSUserActivity,
                     restorationHandler: @escaping ([any NSUserActivityRestoring]) -> Void) -> Bool {
        guard activity.activityType == CSSearchableItemActionType,
              let item = activity.userInfo?[CSSearchableItemActivityIdentifier] as? String,
              let place = Self.place(ofItem: item) else { return false }
        model.open("family", place: place)
        return true
    }

    /// ninaivu://family, ://console, ://photo/12 and ://search?q=beach.
    static func destination(_ url: URL) -> (page: String, place: String)? {
        guard url.scheme == "ninaivu" else { return nil }
        switch url.host() {
        case "family": return ("family", "")
        case "console": return ("console", "")
        case "photo":
            return place(ofItem: "asset-" + url.lastPathComponent).map { ("family", $0) }
        case "search":
            let words = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "q" }?.value ?? ""
            guard let query = words.prefix(100).description
                .addingPercentEncoding(withAllowedCharacters: .alphanumerics), !query.isEmpty
            else { return ("family", "") }
            return ("family", "#search-" + query)
        default: return nil
        }
    }

    /// Where a photograph Spotlight holds ("asset-12", runtime/spotlight.py) is.
    static func place(ofItem item: String) -> String? {
        guard item.hasPrefix("asset-"), let number = Int64(item.dropFirst(6)), number > 0 else { return nil }
        return "#photo-\(number)"
    }

    // MARK: - The bridge

    private func ask(_ request: [String: Any]) {
        if greeted { bridge?.send(request) } else { waiting.append(request) }
    }

    private func hear(_ heard: Bridge.Heard) {
        switch heard {
        case .sample(let sample):
            model.take(sample)
            drawIcon()
        case .ended(let words):
            fail(words)
        case .message(let message):
            hear(message)
        }
    }

    private func hear(_ message: Message) {
        switch message.event {
        case "hello":
            model.version = message.version ?? ""
            greeted = true
            waiting.forEach { bridge?.send($0) }
            waiting = []
            bridge?.send(["do": "window", "on": window?.isVisible ?? false])
        case "already":
            // What was asked of this one is for the one that is open.
            exit(0)
        case "failed": fail(message.message ?? "")
        case "done": answered(message.message ?? "", problem: false)
        case "error":
            answered(message.message ?? "", problem: true)
            showWindow()
        case "log":
            if message.fresh == true { model.logText.replace(with: "") }
            model.logText.append(message.text ?? "")
        case "open":
            if let url = message.url.flatMap(URL.init(string:)) { NSWorkspace.shared.open(url) }
        case "show": showWindow()
        case "people":
            showWindow()
            model.people = message.names
        case "password":
            model.passwordProblem = message.problem ?? ""
            if model.passwordProblem.isEmpty { model.people = nil }
        case "tell":
            dialog(message.title ?? "Ninaivu", message.text ?? "", buttons: ["OK"])
        case "ask":
            let yes = dialog(message.title ?? "Ninaivu", message.text ?? "",
                             buttons: [message.yes ?? "OK", "Cancel"])
            bridge?.send(["do": "answer", "id": message.id ?? 0, "yes": yes])
        case "quit": NSApp.terminate(nil)
        default: break
        }
    }

    /// Ended actions are said in the window, or in a notification while it
    /// is put away.
    private func answered(_ words: String, problem: Bool) {
        model.notice = words
        model.noticeIsProblem = problem
        if window?.isVisible != true && !problem && !words.isEmpty { notify(words) }
    }

    @discardableResult
    private func dialog(_ title: String, _ text: String, buttons: [String]) -> Bool {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        buttons.forEach { alert.addButton(withTitle: $0) }
        NSApp.activate()
        return alert.runModal() == .alertFirstButtonReturn
    }

    // MARK: - Notifications

    private func notify(_ words: String) {
        let centre = UNUserNotificationCenter.current()
        centre.requestAuthorization(options: [.alert, .sound]) { allowed, _ in
            guard allowed else { return }
            let content = UNMutableNotificationContent()
            content.title = "Ninaivu"
            content.body = words
            UNUserNotificationCenter.current().add(
                UNNotificationRequest(identifier: "panel", content: content, trigger: nil))
        }
    }

    /// A click on one of Ninaivu's notifications: the console has the rest.
    func userNotificationCenter(_ centre: UNUserNotificationCenter,
                                didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if response.notification.request.identifier == "panel" { showWindow() } else { model.open("console") }
        done()
    }

    // MARK: - Windows

    @objc func showWindow() {
        if window == nil {
            let made = NSWindow(contentViewController: NSHostingController(
                rootView: PanelView(model: model, showLog: { [weak self] in self?.showLog() })))
            made.title = "Ninaivu Control Panel"
            made.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            made.toolbarStyle = .unified
            made.setContentSize(NSSize(width: 560, height: 720))
            made.isReleasedWhenClosed = false
            made.delegate = self
            made.center()
            made.setFrameAutosaveName("ControlPanel")
            window = made
        }
        bring(window)
        if greeted { bridge?.send(["do": "window", "on": true]) }
    }

    @objc func showLog() {
        if logWindow == nil {
            let made = NSWindow(contentViewController: NSHostingController(rootView: LogView(model: model)))
            made.title = "Ninaivu Log"
            made.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            made.setContentSize(NSSize(width: 860, height: 480))
            made.isReleasedWhenClosed = false
            made.delegate = self
            made.center()
            made.setFrameAutosaveName("Log")
            logWindow = made
        }
        model.follow(model.logSource)
        bring(logWindow)
    }

    private func bring(_ window: NSWindow?) {
        NSApp.setActivationPolicy(.regular)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    func windowWillClose(_ notification: Notification) {
        let closing = notification.object as? NSWindow
        if closing === logWindow { model.follow(nil) }
        if closing === window {
            bridge?.send(["do": "window", "on": false])
            if !toldWhereItWent {
                toldWhereItWent = true
                if model.running { notify("Ninaivu keeps running. Its icon is in the menu bar.") }
            }
        }
        // With no window left it is a menu bar app: out of the Dock.
        let others = [window, logWindow].compactMap { $0 }.filter { $0 !== closing && $0.isVisible }
        if others.isEmpty {
            DispatchQueue.main.async { NSApp.setActivationPolicy(.accessory) }
        }
    }

    // MARK: - The menu bar icon

    private func putIconInMenuBar() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.autosaveName = "Ninaivu"
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        icon = item
        drawIcon()
    }

    private func drawIcon() {
        let symbol = model.busy ? "arrow.triangle.2.circlepath"
            : model.running || !model.heardFirst ? "photo.stack.fill" : "photo.stack"
        let words = model.heardFirst ? "Ninaivu: \(model.sample.status)" : "Ninaivu"
        guard icon?.button?.toolTip != words else { return }
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: words)
        image?.isTemplate = true
        icon?.button?.image = image
        icon?.button?.toolTip = words
    }

    // MARK: - Menus

    @objc private func openFamily() { model.open("family") }
    @objc private func openConsole() { model.open("console") }
    @objc private func startNinaivu() { model.start() }
    @objc private func stopNinaivu() { model.stop() }
    @objc private func restartNinaivu() { model.restart() }

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        switch item.action {
        case #selector(startNinaivu): return model.stopped && model.heardFirst
        case #selector(stopNinaivu), #selector(restartNinaivu): return model.running
        case #selector(openFamily), #selector(openConsole): return !model.busy
        default: return true
        }
    }

    private func item(_ title: String, _ action: Selector, _ key: String = "",
                      symbol: String? = nil) -> NSMenuItem {
        let made = NSMenuItem(title: title, action: action, keyEquivalent: key)
        if responds(to: action) { made.target = self }
        if let symbol { made.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil) }
        return made
    }

    private func mainMenu() -> NSMenu {
        let bar = NSMenu()
        func add(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            let holder = NSMenuItem()
            holder.submenu = menu
            bar.addItem(holder)
            return menu
        }
        let others = item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h")
        others.keyEquivalentModifierMask = [.command, .option]
        _ = add("Ninaivu", [
            item("About Ninaivu", #selector(NSApplication.orderFrontStandardAboutPanel(_:))),
            .separator(),
            item("Hide Ninaivu", #selector(NSApplication.hide(_:)), "h"), others,
            item("Show All", #selector(NSApplication.unhideAllApplications(_:))),
            .separator(),
            item("Quit Control Panel", #selector(NSApplication.terminate(_:)), "q"),
        ])
        let stop = item("Stop", #selector(stopNinaivu), ".")
        _ = add("Library", [
            item("Open Family App", #selector(openFamily), "o"),
            item("Open Console", #selector(openConsole), "O"),
            .separator(),
            item("Start", #selector(startNinaivu)), stop,
            item("Restart", #selector(restartNinaivu), "r"),
        ])
        let find = item("Find…", #selector(NSTextView.performFindPanelAction(_:)), "f")
        find.tag = Int(NSTextFinder.Action.showFindInterface.rawValue)
        _ = add("Edit", [
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
            .separator(), find,
        ])
        NSApp.windowsMenu = add("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Close", #selector(NSWindow.performClose(_:)), "w"),
            .separator(),
            item("Control Panel", #selector(showWindow), "0"),
            item("Log", #selector(showLog), "l"),
        ])
        return bar
    }
}

extension PanelApp: NSMenuDelegate {
    /// The icon's menu, made afresh each time it opens.
    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let line = NSMenuItem(title: model.busy ? model.sample.status + "…"
                              : model.running ? "Ninaivu is running"
                              : model.heardFirst ? "Ninaivu is stopped" : "Ninaivu", action: nil, keyEquivalent: "")
        line.isEnabled = false
        menu.addItem(line)
        if let card = model.sample.card {
            let step = NSMenuItem(title: [card.title, card.figure].filter { !$0.isEmpty }.joined(separator: " · "),
                                  action: nil, keyEquivalent: "")
            step.isEnabled = false
            menu.addItem(step)
        }
        menu.addItem(.separator())
        menu.addItem(item("Open Family App", #selector(openFamily), symbol: "photo.stack"))
        menu.addItem(item("Open Console", #selector(openConsole), symbol: "gearshape.2"))
        menu.addItem(item("Show Control Panel", #selector(showWindow), symbol: "macwindow"))
        menu.addItem(.separator())
        menu.addItem(model.running ? item("Stop Ninaivu", #selector(stopNinaivu), symbol: "stop.fill")
                                   : item("Start Ninaivu", #selector(startNinaivu), symbol: "play.fill"))
        menu.addItem(.separator())
        menu.addItem(item(model.running ? "Quit (Ninaivu Keeps Running)" : "Quit",
                          #selector(NSApplication.terminate(_:))))
    }
}
