// Ninaivu's bridge to Apple's own on-device AI (ninaivu/runtime/apple.py).
//
// Built once on this Mac with swiftc and run as a small helper process. It
// reads one JSON request per line on stdin and answers with one JSON line on
// stdout, in order. Nothing here leaves the Mac: Vision and the Foundation
// Models framework both run on the device.
//
//   {"op": "hello"}                       what this Mac can do
//   {"op": "text", "path": "..."}         the words in a picture (Vision)
//   {"op": "looks", "path": "..."}        how well made a picture is (Vision)
//   {"op": "describe", "path": "..."}     one sentence about a picture
//                                         (the on-device language model)
//   {"op": "see", "path": "..."}          what a picture shows, as Vision's
//                                         own labels with their confidence
//   {"op": "embed", "texts": [...]}       a sentence vector for each text
//                                         (Natural Language, English)
//   {"op": "picture", "path": "...",      a smaller copy of a photograph
//    "edge": 640, "out": "..."}           made by Image I/O (HEIC, RAW,
//                                         ProRAW), written as a JPEG that
//                                         keeps the original's metadata
//   {"op": "frame", "path": "...",        one frame of a video, decoded by
//    "at": 1.0, "edge": 640, "out": "..."} the media engine (AVFoundation)
//   {"op": "plan", "system": "...",       a search question read into
//    "user": "..."}                       fields by the on-device model
//
// Every answer has "ok": true or false; a failed answer says why in "error".

import AVFoundation
import CoreGraphics
import Foundation
import ImageIO
import NaturalLanguage
import UniformTypeIdentifiers
import Vision

#if canImport(FoundationModels)
import FoundationModels
#endif

@main
struct Helper {
    static func main() async {
        setvbuf(stdout, nil, _IOLBF, 0)
        while let line = readLine(strippingNewline: true) {
            if line.isEmpty { continue }
            let answer = await handle(line)
            let data = (try? JSONSerialization.data(withJSONObject: answer, options: []))
                ?? Data("{\"ok\":false,\"error\":\"unencodable answer\"}".utf8)
            FileHandle.standardOutput.write(data)
            FileHandle.standardOutput.write(Data("\n".utf8))
        }
    }

    static func handle(_ line: String) async -> [String: Any] {
        guard let data = line.data(using: .utf8),
              let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let op = request["op"] as? String
        else { return ["ok": false, "error": "not a request"] }
        do {
            switch op {
            case "hello":
                return hello()
            case "text":
                return try await text(url(request))
            case "looks":
                return try await looks(url(request))
            case "describe":
                return try await describe(url(request), request["instructions"] as? String)
            case "see":
                return try await see(url(request), request["limit"] as? Int ?? 12,
                                     request["floor"] as? Double ?? 0.1)
            case "embed":
                return try embed(request["texts"] as? [String] ?? [])
            case "picture":
                return try picture(url(request), edge: request["edge"] as? Int ?? 640,
                                   out: output(request))
            case "frame":
                return try await frame(url(request), at: request["at"] as? Double ?? 1.0,
                                       edge: request["edge"] as? Int ?? 0, out: output(request))
            case "plan":
                return try await plan(request["system"] as? String ?? "",
                                      request["user"] as? String ?? "")
            default:
                return ["ok": false, "error": "no such request: \(op)"]
            }
        } catch {
            return ["ok": false, "error": String(describing: error)]
        }
    }

    struct Failure: Error, CustomStringConvertible {
        let description: String
    }

    static func url(_ request: [String: Any]) throws -> URL {
        guard let path = request["path"] as? String, !path.isEmpty else {
            throw Failure(description: "no path")
        }
        let url = URL(fileURLWithPath: path)
        guard FileManager.default.fileExists(atPath: path) else {
            throw Failure(description: "no such file")
        }
        return url
    }

    static func output(_ request: [String: Any]) throws -> URL {
        guard let path = request["out"] as? String, !path.isEmpty else {
            throw Failure(description: "no out")
        }
        return URL(fileURLWithPath: path)
    }

    static func image(_ url: URL) throws -> CGImage {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
        else { throw Failure(description: "not a picture this Mac can open") }
        return image
    }

    // -- what this Mac can do ------------------------------------------------

    static func hello() -> [String: Any] {
        var out: [String: Any] = ["ok": true, "vision": true, "picture": true, "frame": true]
        out["embed"] = NLEmbedding.sentenceEmbedding(for: .english) != nil
        let languages = RecognizeTextRequest().supportedRecognitionLanguages
        out["text_languages"] = languages.map { $0.maximalIdentifier }
        out["describe"] = false
        #if canImport(FoundationModels)
        let model = SystemLanguageModel.default
        switch model.availability {
        case .available:
            out["describe"] = true
            out["plan"] = true
            out["describe_languages"] = model.supportedLanguages.map { $0.maximalIdentifier }
        case .unavailable(let reason):
            out["describe_why_not"] = String(describing: reason)
        }
        #else
        out["describe_why_not"] = "this Mac's SDK has no Foundation Models framework"
        #endif
        return out
    }

    // -- Vision ----------------------------------------------------------------

    static func text(_ url: URL) async throws -> [String: Any] {
        var request = RecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        request.automaticallyDetectsLanguage = true
        let observations = try await request.perform(on: try image(url))
        var lines: [[String: Any]] = []
        for observation in observations {
            guard let best = observation.topCandidates(1).first else { continue }
            lines.append(["text": best.string, "score": Double(best.confidence)])
        }
        return ["ok": true, "lines": lines]
    }

    static func looks(_ url: URL) async throws -> [String: Any] {
        let request = CalculateImageAestheticsScoresRequest()
        let observation = try await request.perform(on: try image(url))
        return ["ok": true, "score": Double(observation.overallScore),
                "utility": observation.isUtility]
    }

    static func see(_ url: URL, _ limit: Int, _ floor: Double) async throws -> [String: Any] {
        let observations = try await ClassifyImageRequest().perform(on: try image(url))
        let kept = observations
            .filter { Double($0.confidence) >= floor }
            .sorted { $0.confidence > $1.confidence }
            .prefix(max(1, limit))
        return ["ok": true, "labels": kept.map {
            ["label": $0.identifier, "score": Double($0.confidence)] as [String: Any]
        }]
    }

    // -- Natural Language --------------------------------------------------------

    static let sentences = NLEmbedding.sentenceEmbedding(for: .english)

    static func embed(_ texts: [String]) throws -> [String: Any] {
        guard let model = sentences else {
            throw Failure(description: "this Mac has no English sentence embedding")
        }
        let vectors: [[Double]] = texts.map { text in
            model.vector(for: text) ?? Array(repeating: 0, count: model.dimension)
        }
        return ["ok": true, "dim": model.dimension, "vectors": vectors]
    }

    // -- Image I/O ---------------------------------------------------------------

    /// A copy no smaller than *edge* on its short side, upright as stored
    /// (the orientation tag is carried over, not applied), as a JPEG with the
    /// original's metadata: the caller reads the date, camera and orientation
    /// from it as it would from the original.
    static func picture(_ url: URL, edge: Int, out: URL) throws -> [String: Any] {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else {
            throw Failure(description: "not a picture this Mac can open")
        }
        let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any] ?? [:]
        let width = properties[kCGImagePropertyPixelWidth] as? Int ?? 0
        let height = properties[kCGImagePropertyPixelHeight] as? Int ?? 0
        var longest = edge
        if width > 0, height > 0, edge > 0 {
            let ratio = Double(max(width, height)) / Double(min(width, height))
            longest = Int((Double(edge) * ratio).rounded(.up))
        }
        var options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: false,
            kCGImageSourceShouldCacheImmediately: true,
        ]
        if longest > 0, width == 0 || longest < max(width, height) {
            options[kCGImageSourceThumbnailMaxPixelSize] = longest
        }
        guard let small = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else {
            throw Failure(description: "this Mac could not read the picture")
        }
        var kept = properties
        for key in [kCGImagePropertyPixelWidth, kCGImagePropertyPixelHeight,
                    kCGImagePropertyDepth, kCGImagePropertyColorModel] {
            kept.removeValue(forKey: key)
        }
        kept[kCGImageDestinationLossyCompressionQuality] = 0.92
        try write(small, kept, to: out)
        return ["ok": true, "width": width, "height": height,
                "made_width": small.width, "made_height": small.height]
    }

    static func write(_ picture: CGImage, _ properties: [CFString: Any], to out: URL) throws {
        guard let target = CGImageDestinationCreateWithURL(
            out as CFURL, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw Failure(description: "could not write \(out.path)") }
        CGImageDestinationAddImage(target, picture, properties as CFDictionary)
        guard CGImageDestinationFinalize(target) else {
            throw Failure(description: "could not write \(out.path)")
        }
    }

    // -- AVFoundation --------------------------------------------------------------

    /// One frame, decoded by the media engine rather than the processor, stood
    /// upright as the video plays, at most *edge* pixels on its long side
    /// (0: as large as the video).
    static func frame(_ url: URL, at seconds: Double, edge: Int, out: URL) async throws -> [String: Any] {
        let asset = AVURLAsset(url: url)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        let tolerance = CMTime(seconds: 0.5, preferredTimescale: 600)
        generator.requestedTimeToleranceBefore = tolerance
        generator.requestedTimeToleranceAfter = tolerance
        if edge > 0 {
            generator.maximumSize = CGSize(width: edge, height: edge)
        }
        let length = try await asset.load(.duration).seconds
        var wanted = max(0, seconds)
        if length.isFinite, length > 0, wanted >= length {
            wanted = length / 2
        }
        let (picture, actual) = try await generator.image(
            at: CMTime(seconds: wanted, preferredTimescale: 600))
        try write(picture, [kCGImageDestinationLossyCompressionQuality: 0.92], to: out)
        return ["ok": true, "width": picture.width, "height": picture.height,
                "at": actual.seconds]
    }

    // -- the on-device language model -----------------------------------------

    static let defaultInstructions = """
        You write one plain sentence describing a family photograph, for \
        searching a private photo library. Say who or what is in it, what is \
        happening and where, using ordinary words. Do not guess names, ages \
        or anything not visible. No preamble, no quotation marks.
        """

    static func describe(_ url: URL, _ instructions: String?) async throws -> [String: Any] {
        #if canImport(FoundationModels)
        guard case .available = SystemLanguageModel.default.availability else {
            throw Failure(description: "Apple Intelligence is not available on this Mac")
        }
        let picture = try image(url)
        let session = LanguageModelSession(instructions: instructions ?? defaultInstructions)
        let response = try await session.respond(
            options: GenerationOptions(samplingMode: .greedy)
        ) {
            "Describe this photograph in one sentence."
            Attachment(picture)
        }
        let sentence = response.content.trimmingCharacters(in: .whitespacesAndNewlines)
        return ["ok": true, "text": sentence]
        #else
        throw Failure(description: "this Mac's SDK has no Foundation Models framework")
        #endif
    }

    /// A question read into the fields a search needs, held to their shape by
    /// guided generation rather than by asking nicely.
    static func plan(_ system: String, _ user: String) async throws -> [String: Any] {
        #if canImport(FoundationModels)
        guard case .available = SystemLanguageModel.default.availability else {
            throw Failure(description: "Apple Intelligence is not available on this Mac")
        }
        let text = DynamicGenerationSchema(type: String.self)
        let shape = DynamicGenerationSchema(name: "Plan", properties: [
            .init(name: "intent", schema: DynamicGenerationSchema(
                name: "Intent",
                anyOf: ["count", "when", "first", "last", "where", "who", "new", "show"])),
            .init(name: "search", schema: text),
            .init(name: "people", schema: DynamicGenerationSchema(arrayOf: text)),
            .init(name: "place", schema: text),
            .init(name: "from", schema: text),
            .init(name: "to", schema: text),
        ])
        let schema = try GenerationSchema(root: shape, dependencies: [])
        let session = LanguageModelSession(instructions: system)
        let response = try await session.respond(
            to: user, schema: schema, options: GenerationOptions(samplingMode: .greedy))
        let json = response.content.jsonString
        guard let data = json.data(using: .utf8),
              let fields = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { throw Failure(description: "the model gave no plan") }
        return ["ok": true, "plan": fields]
        #else
        throw Failure(description: "this Mac's SDK has no Foundation Models framework")
        #endif
    }
}
