// Ninaivu's desktop widgets: "On this day", a photograph from this day in an
// earlier year, and "Is everything safe?", the week's health in a line.
//
// installers/macos/build.sh compiles this into
// Ninaivu.app/Contents/PlugIns/NinaivuWidgets.appex when a Swift compiler is
// there. macOS runs a widget in a sandbox, so it can read neither the library
// nor Ninaivu's state folder, and is given neither: the server writes the few
// small pictures and words a widget shows into one folder
// (ninaivu/runtime/widgets.py), and that folder is all the sandbox opens
// (widgets.entitlements), to read. Nothing here uses the network.

import AppKit
import SwiftUI
import WidgetKit

// ---------------------------------------------------------------------------
// What the server wrote
// ---------------------------------------------------------------------------

struct Shown: Decodable {
    struct Photo: Decodable {
        let file: String
        /// The photograph a click opens; not in what an older server wrote.
        let id: Int?
        let title: String
        let line: String
    }
    struct Part: Decodable {
        let title: String
        let status: String
    }
    struct Health: Decodable {
        let verdict: String
        let headline: String
        let parts: [Part]
    }
    let day: String
    let made: Double
    let photos: [Photo]
    let health: Health?

    /// The person's own home folder: in a sandbox `NSHomeDirectory` is the
    /// container's.
    static var folder: URL {
        let home = getpwuid(getuid()).flatMap { $0.pointee.pw_dir }.map { String(cString: $0) }
            ?? NSHomeDirectory()
        return URL(fileURLWithPath: home, isDirectory: true)
            .appendingPathComponent("Library/Application Support/Ninaivu/Widgets", isDirectory: true)
    }

    static func read(_ folder: URL = Shown.folder) -> Shown? {
        guard let data = try? Data(contentsOf: folder.appendingPathComponent("widgets.json")) else {
            return nil
        }
        return try? JSONDecoder().decode(Shown.self, from: data)
    }

    static func picture(_ photo: Photo, in folder: URL = Shown.folder) -> NSImage? {
        // A bare name only: the file is always in the folder itself.
        guard !photo.file.contains("/") else { return nil }
        return NSImage(contentsOf: folder.appendingPathComponent(photo.file))
    }

    static func today(_ date: Date = Date()) -> String {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.dateFormat = "yyyy-MM-dd"
        return format.string(from: date)
    }
}

// ---------------------------------------------------------------------------
// On this day
// ---------------------------------------------------------------------------

struct DayEntry: TimelineEntry {
    let date: Date
    var photo: Shown.Photo?
    var picture: NSImage?
    /// What is said when there is no photograph.
    var words = ""
}

struct DayProvider: TimelineProvider {
    func placeholder(in context: Context) -> DayEntry {
        DayEntry(date: Date(), words: "On this day")
    }

    func getSnapshot(in context: Context, completion: @escaping (DayEntry) -> Void) {
        completion(Self.entries(Shown.read(), from: Date()).first!)
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<DayEntry>) -> Void) {
        let now = Date()
        let shown = Shown.read()
        let entries = Self.entries(shown, from: now)
        let calendar = Calendar.current
        let midnight = calendar.startOfDay(for: calendar.date(byAdding: .day, value: 1, to: now)!)
        // The server writes the new day's within a quarter of an hour of
        // midnight. Until it has written today's, ask again soon.
        let again = shown?.day == Shown.today(now)
            ? midnight.addingTimeInterval(20 * 60) : now.addingTimeInterval(20 * 60)
        completion(Timeline(entries: entries, policy: .after(again)))
    }

    /// A different photograph each hour until midnight, round and round.
    static func entries(_ shown: Shown?, from now: Date, folder: URL = Shown.folder) -> [DayEntry] {
        guard let shown else {
            return [DayEntry(date: now, words: "Open Ninaivu to see photographs from this day.")]
        }
        guard shown.day == Shown.today(now) else {
            return [DayEntry(date: now, words: "Ninaivu is not running, so there is nothing new to show.")]
        }
        let pictures = shown.photos.compactMap { photo in
            Shown.picture(photo, in: folder).map { (photo, $0) }
        }
        guard !pictures.isEmpty else {
            return [DayEntry(date: now, words: "No photographs from this day in earlier years.")]
        }
        let calendar = Calendar.current
        let hour = calendar.component(.hour, from: now)
        let start = calendar.date(bySettingHour: hour, minute: 0, second: 0, of: now) ?? now
        return (hour..<24).map { at in
            let (photo, picture) = pictures[at % pictures.count]
            return DayEntry(date: at == hour ? now : start.addingTimeInterval(Double(at - hour) * 3600),
                            photo: photo, picture: picture)
        }
    }
}

struct DayView: View {
    let entry: DayEntry
    var small = false

    var body: some View {
        if let photo = entry.photo {
            VStack(alignment: .leading, spacing: 1) {
                Spacer(minLength: 0)
                Text(photo.title)
                    .font(small ? .caption.weight(.semibold) : .headline)
                    .lineLimit(2)
                if !photo.line.isEmpty && !small {
                    Text(photo.line).font(.caption).lineLimit(1)
                }
            }
            .foregroundStyle(.white)
            .shadow(color: .black.opacity(0.6), radius: 2, y: 1)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
            .accessibilityElement(children: .combine)
        } else {
            VStack(spacing: 6) {
                Image(systemName: "photo.on.rectangle.angled").font(.title2)
                Text(entry.words).font(.caption).multilineTextAlignment(.center)
            }
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

/// The photograph, filling the widget, darker at the foot where the words are.
struct DayBackground: View {
    let entry: DayEntry

    var body: some View {
        if let picture = entry.picture {
            GeometryReader { space in
                Image(nsImage: picture)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                    .frame(width: space.size.width, height: space.size.height)
                    .clipped()
                    .overlay(LinearGradient(colors: [.clear, .black.opacity(0.55)],
                                            startPoint: .center, endPoint: .bottom))
            }
        } else {
            Color(nsColor: .windowBackgroundColor)
        }
    }
}

struct DayWidgetView: View {
    @Environment(\.widgetFamily) private var family
    let entry: DayEntry

    var body: some View {
        DayView(entry: entry, small: family == .systemSmall)
            .containerBackground(for: .widget) { DayBackground(entry: entry) }
            .widgetURL(URL(string: entry.photo?.id.map { "ninaivu://photo/\($0)" } ?? "ninaivu://family"))
    }
}

struct OnThisDayWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "org.ninaivu.day", provider: DayProvider()) { entry in
            DayWidgetView(entry: entry)
        }
        .configurationDisplayName("On this day")
        .description("A photograph from this day in an earlier year, a different one each hour.")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
    }
}

// ---------------------------------------------------------------------------
// Is everything safe?
// ---------------------------------------------------------------------------

struct HealthEntry: TimelineEntry {
    let date: Date
    var health: Shown.Health?
    /// When the server last said so.
    var made: Date?
}

struct HealthProvider: TimelineProvider {
    /// The server writes every quarter of an hour while it runs: nothing for
    /// this long means it is not running.
    static let stale: TimeInterval = 2 * 3600

    func placeholder(in context: Context) -> HealthEntry { HealthEntry(date: Date()) }

    func getSnapshot(in context: Context, completion: @escaping (HealthEntry) -> Void) {
        completion(Self.entry(Shown.read(), at: Date()))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<HealthEntry>) -> Void) {
        let now = Date()
        completion(Timeline(entries: [Self.entry(Shown.read(), at: now)],
                            policy: .after(now.addingTimeInterval(30 * 60))))
    }

    static func entry(_ shown: Shown?, at now: Date) -> HealthEntry {
        guard let shown else { return HealthEntry(date: now) }
        let made = Date(timeIntervalSince1970: shown.made)
        let fresh = now.timeIntervalSince(made) < stale
        return HealthEntry(date: now, health: fresh ? shown.health : nil, made: made)
    }
}

struct HealthView: View {
    let entry: HealthEntry
    var small = false

    static func mark(_ status: String) -> (String, Color) {
        switch status {
        case "ok": return ("checkmark.circle.fill", .green)
        case "problem": return ("xmark.octagon.fill", .red)
        default: return ("exclamationmark.triangle.fill", .orange)
        }
    }

    var body: some View {
        if let health = entry.health {
            let (symbol, colour) = Self.mark(health.verdict)
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Image(systemName: symbol).font(.title).foregroundStyle(colour)
                    Text(health.headline).font(small ? .caption : .callout).lineLimit(5)
                    Spacer(minLength: 0)
                    Text("Ninaivu").font(.caption2).foregroundStyle(.secondary)
                }
                if !small {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(Array(health.parts.prefix(6).enumerated()), id: \.offset) { _, part in
                            let (symbol, colour) = Self.mark(part.status)
                            HStack(spacing: 5) {
                                Image(systemName: symbol).foregroundStyle(colour)
                                Text(part.title)
                            }
                            .font(.caption)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else {
            VStack(spacing: 6) {
                Image(systemName: "moon.zzz").font(.title2)
                Text(entry.made == nil ? "Open Ninaivu to see how the library is."
                                       : "Ninaivu is not running.")
                    .font(.caption).multilineTextAlignment(.center)
            }
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

struct HealthWidgetView: View {
    @Environment(\.widgetFamily) private var family
    let entry: HealthEntry

    var body: some View {
        HealthView(entry: entry, small: family == .systemSmall)
            .containerBackground(.background, for: .widget)
            .widgetURL(URL(string: "ninaivu://console"))
    }
}

struct SafeWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "org.ninaivu.health", provider: HealthProvider()) { entry in
            HealthWidgetView(entry: entry)
        }
        .configurationDisplayName("Is everything safe?")
        .description("The backups, the drives and the week's work: whether anything needs you.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

#if !NINAIVU_WIDGET_TEST
@main
struct NinaivuWidgets: WidgetBundle {
    var body: some Widget {
        OnThisDayWidget()
        SafeWidget()
    }
}
#endif
