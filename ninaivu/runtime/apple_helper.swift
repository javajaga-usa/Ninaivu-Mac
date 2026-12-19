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
//
// Every answer has "ok": true or false; a failed answer says why in "error".

import CoreGraphics
import Foundation
import ImageIO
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

    static func image(_ url: URL) throws -> CGImage {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
        else { throw Failure(description: "not a picture this Mac can open") }
        return image
    }

    // -- what this Mac can do ------------------------------------------------

    static func hello() -> [String: Any] {
        var out: [String: Any] = ["ok": true, "vision": true]
        let languages = RecognizeTextRequest().supportedRecognitionLanguages
        out["text_languages"] = languages.map { $0.maximalIdentifier }
        out["describe"] = false
        #if canImport(FoundationModels)
        let model = SystemLanguageModel.default
        switch model.availability {
        case .available:
            out["describe"] = true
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
}
