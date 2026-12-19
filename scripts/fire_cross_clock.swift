// Read only the visible header. Emit only date-like text and its confidence.
import Foundation
import Vision

let scan = VNRecognizeTextRequest()
scan.recognitionLevel = .accurate
scan.usesLanguageCorrection = false
scan.recognitionLanguages = ["en-US"]
scan.minimumTextHeight = 0.003
scan.regionOfInterest = CGRect(x: 0, y: 0.91, width: 1, height: 0.09)
let pattern = try NSRegularExpression(pattern: #"(?<!\d)20\d\d[-/]?\d\d[-/]?\d\d[ .T_-]+\d\d:?\d\d:?\d\d(?:\.\d{1,6})?(?:\s*(?:PDT|PST|UTC|GMT))?(?!\d)"#)
while let path = readLine() {
    try autoreleasepool {
        let file = URL(fileURLWithPath: path)
        let handler = VNImageRequestHandler(url: file, options: [:])
        try handler.perform([scan])
        var candidates = [[String: Any]]()
        for result in scan.results ?? [] {
            guard let text = result.topCandidates(1).first else { continue }
            let line = text.string as NSString
            for match in pattern.matches(in: text.string, range: NSRange(location: 0, length: line.length)) {
                candidates.append(["text": line.substring(with: match.range), "confidence": text.confidence])
            }
        }
        let data = try JSONSerialization.data(withJSONObject: candidates, options: [.sortedKeys])
        FileHandle.standardOutput.write(data + Data([10]))
    }
}
