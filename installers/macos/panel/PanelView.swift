// The Control Panel's window: whether Ninaivu is running, the buttons that
// change it, and how the Mac is doing, in the Mac's own controls.

import AppKit
import Charts
import SwiftUI

struct PanelView: View {
    @Bindable var model: PanelModel
    var showLog: () -> Void = {}

    var body: some View {
        Form {
            Section { StatusRow(model: model) }
            if let card = model.sample.card {
                Section { CardView(card: card, stop: model.stopThisStart, showLog: showLog) }
            }
            Section("This Mac") { Readings(model: model) }
            Section("Settings") { settings }
        }
        .formStyle(.grouped)
        .frame(minWidth: 480, idealWidth: 560, minHeight: 420, idealHeight: 720)
        .animation(.default, value: model.sample.card == nil)
        .toolbar { toolbar }
        .sheet(isPresented: Binding(get: { model.people != nil },
                                    set: { if !$0 { model.people = nil } })) {
            PasswordSheet(model: model)
        }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .primaryAction) {
            if model.stopped {
                Button(action: model.start) { Label("Start", systemImage: "play.fill") }
                    .help("Start Ninaivu")
            } else {
                Button(action: model.stop) { Label("Stop", systemImage: "stop.fill") }
                    .help("Stop Ninaivu. It finishes the files in hand first.")
                    .disabled(!model.running)
            }
            Button(action: model.restart) { Label("Restart", systemImage: "arrow.clockwise") }
                .help("Restart Ninaivu")
                .disabled(!model.running)
            Button(action: showLog) { Label("Log", systemImage: "text.alignleft") }
                .help("Show what Ninaivu is writing in its log")
        }
    }

    @ViewBuilder private var settings: some View {
        Toggle("Start Ninaivu when I log in",
               isOn: Binding(get: { model.sample.autostart }, set: model.startAtLogin))
        if model.sample.https {
            LabeledContent("Secure address") {
                Button("Trust the Certificate…", action: model.trustCertificate)
            }
        }
        LabeledContent("Forgotten password") {
            Button("Reset a Password…", action: model.askForPeople)
        }
        LabeledContent("Version \(model.version)") {
            HStack {
                if !model.sample.goBack.isEmpty {
                    Button("Go Back to \(model.sample.goBack)…", action: model.goBack)
                        .disabled(model.busy)
                }
                Button("How to Update…", action: model.update)
            }
        }
    }
}

struct StatusRow: View {
    let model: PanelModel

    private var colour: Color { model.running ? .green : model.busy ? .orange : .secondary }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 14) {
                Image(nsImage: NSApplication.shared.applicationIconImage)
                    .resizable().frame(width: 56, height: 56)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Ninaivu").font(.title2.weight(.semibold))
                    HStack(spacing: 6) {
                        Circle().fill(colour).frame(width: 9, height: 9).accessibilityHidden(true)
                        Text(model.heardFirst ? model.sample.status + (model.busy ? "…" : "") : "Looking…")
                        if model.running {
                            Text("for \(Self.length(model.sample.uptime))").foregroundStyle(.secondary)
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
                Spacer()
            }
            HStack {
                Button { model.open("family") } label: {
                    Label("Open Family App", systemImage: "photo.stack").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                Button { model.open("console") } label: {
                    Label("Open Console", systemImage: "gearshape.2").frame(maxWidth: .infinity)
                }
            }
            .controlSize(.large)
            .disabled(model.busy || !model.heardFirst)
            if !model.notice.isEmpty {
                Label(model.notice, systemImage: model.noticeIsProblem
                        ? "exclamationmark.triangle.fill" : "info.circle")
                    .font(.callout)
                    .foregroundStyle(model.noticeIsProblem ? Color.orange : .secondary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 4)
        if !model.sample.family.isEmpty {
            address("Family app", model.sample.family)
            address("Console", model.sample.console)
        }
    }

    private func address(_ name: String, _ text: String) -> some View {
        LabeledContent(name) {
            HStack(spacing: 6) {
                Text(text).textSelection(.enabled)
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                } label: {
                    Label("Copy the address", systemImage: "doc.on.doc").labelStyle(.iconOnly)
                }
                .buttonStyle(.borderless)
                .help("Copy the address")
            }
        }
    }

    static func length(_ seconds: Double) -> String {
        let format = DateComponentsFormatter()
        format.allowedUnits = [.day, .hour, .minute]
        format.unitsStyle = .full
        format.maximumUnitCount = 2
        return format.string(from: max(60, seconds)) ?? ""
    }
}

struct CardView: View {
    let card: Card
    let stop: () -> Void
    let showLog: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(card.heading).font(.caption).foregroundStyle(.secondary)
            HStack(alignment: .firstTextBaseline) {
                Text(card.title).font(.headline)
                Spacer()
                Text(card.figure).font(.headline.monospacedDigit())
            }
            if let share = card.share {
                ProgressView(value: min(max(share, 0), 1))
            } else {
                ProgressView().progressViewStyle(.linear)
            }
            HStack(alignment: .firstTextBaseline) {
                Text(card.detail).fixedSize(horizontal: false, vertical: true)
                Spacer()
                Text(card.left)
            }
            .font(.callout).foregroundStyle(.secondary)
            if !card.warning.isEmpty {
                Label(card.warning, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if card.stoppable || !card.warning.isEmpty {
                HStack {
                    Spacer()
                    Button("Show Log", action: showLog)
                    if card.stoppable { Button("Stop This Start…", action: stop) }
                }
            }
        }
        .padding(.vertical, 4)
    }
}

struct Readings: View {
    let model: PanelModel

    private static func size(_ bytes: Double, _ style: ByteCountFormatter.CountStyle = .memory) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: style)
    }

    var body: some View {
        let sample = model.sample
        VStack(alignment: .leading, spacing: 6) {
            LabeledContent("Processor") {
                Text("\(Int(sample.cpu.rounded()))%").monospacedDigit()
            }
            Chart(Array(model.history.enumerated()), id: \.offset) { second, value in
                let at = second + PanelModel.kept - model.history.count
                AreaMark(x: .value("Second", at), y: .value("CPU", value))
                    .foregroundStyle(.linearGradient(colors: [.accentColor.opacity(0.35), .accentColor.opacity(0.03)],
                                                     startPoint: .top, endPoint: .bottom))
                LineMark(x: .value("Second", at), y: .value("CPU", value))
                    .foregroundStyle(Color.accentColor)
            }
            .chartXScale(domain: 0...(PanelModel.kept - 1))
            .chartYScale(domain: 0...100)
            .chartXAxis(.hidden)
            .chartYAxis { AxisMarks(values: [0, 50, 100]) { AxisGridLine(); AxisValueLabel() } }
            .frame(height: 72)
            .accessibilityLabel("Processor use over the last minute")
        }
        LabeledContent("Memory") {
            HStack {
                Text("\(Self.size(sample.ram_used)) of \(Self.size(sample.ram_total))").monospacedDigit()
                Gauge(value: min(max(sample.ram_percent, 0), 100), in: 0...100) { EmptyView() }
                    .gaugeStyle(.accessoryLinearCapacity).frame(width: 90)
                    .accessibilityLabel("Memory in use")
            }
        }
        LabeledContent("Ninaivu itself") {
            Text(model.running || sample.server_ram > 0
                 ? "\(sample.server_cpu.formatted(.number.precision(.fractionLength(1))))% · \(Self.size(sample.server_ram))"
                 : "Not running")
                .monospacedDigit()
        }
        LabeledContent("Free disk space", value: Self.size(sample.disk_free, .file))
        if let battery = sample.battery {
            LabeledContent("Battery", value: "\(Int(battery))%" + (sample.plugged == true ? ", charging" : ""))
        }
    }
}

struct PasswordSheet: View {
    @Bindable var model: PanelModel
    @State private var who = ""
    @State private var first = ""
    @State private var again = ""

    private var problem: String {
        !again.isEmpty && first != again ? "The two passwords don’t match." : model.passwordProblem
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Form {
                Section {
                    Picker("Person", selection: $who) {
                        ForEach(model.people ?? [], id: \.self) { Text($0).tag($0) }
                    }
                    SecureField("New password", text: $first)
                    SecureField("The same again", text: $again)
                } header: {
                    Text("Reset a Password")
                } footer: {
                    Text(problem.isEmpty ? "They are signed out everywhere and use the new password next time." : problem)
                        .foregroundStyle(problem.isEmpty ? Color.secondary : .red)
                }
            }
            .formStyle(.grouped)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { model.people = nil }.keyboardShortcut(.cancelAction)
                Button("Set Password") { model.resetPassword(who, first) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(who.isEmpty || first.isEmpty || first != again)
            }
            .padding([.horizontal, .bottom], 20)
        }
        .frame(width: 420, height: 290)
        .onAppear { who = model.people?.first ?? "" }
    }
}

// ---------------------------------------------------------------------------
// The log
// ---------------------------------------------------------------------------

struct LogView: View {
    @Bindable var model: PanelModel
    @State private var follows = true

    var body: some View {
        LogTextView(text: model.logText, follows: follows)
            .frame(minWidth: 560, minHeight: 300)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    Picker("Log", selection: $model.logSource) {
                        ForEach(PanelModel.LogSource.allCases) { Text($0.name).tag($0) }
                    }
                    .pickerStyle(.segmented)
                }
                ToolbarItem {
                    Toggle(isOn: $follows) { Label("Follow", systemImage: "arrow.down.to.line") }
                        .help("Keep the newest lines in view")
                }
            }
            .onChange(of: model.logSource) { model.follow(model.logSource) }
    }
}

/// The Mac's own text view, for its Find bar (⌘F), selection and speed.
struct LogTextView: NSViewRepresentable {
    let text: LogText
    let follows: Bool

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        guard let view = scroll.documentView as? NSTextView else { return scroll }
        view.isEditable = false
        view.usesFindBar = true
        view.isIncrementalSearchingEnabled = true
        view.textContainerInset = NSSize(width: 8, height: 8)
        view.layoutManager?.replaceTextStorage(text.storage)
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let view = scroll.documentView as? NSTextView else { return }
        let follows = follows
        text.changed = { [weak view] in if follows { view?.scrollToEndOfDocument(nil) } }
        text.changed()
    }
}
