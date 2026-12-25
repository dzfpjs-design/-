// Offline verification of cropped timestamp cells only. No clip names or expected times.
import Foundation
import Vision

let scan = VNRecognizeTextRequest()
scan.recognitionLevel = .accurate
scan.usesLanguageCorrection = false
scan.recognitionLanguages = ["en-US"]
scan.minimumTextHeight = 0.025

while let path = readLine() {
    try autoreleasepool {
        let file = URL(fileURLWithPath: path)
        let handler = VNImageRequestHandler(url: file, options: [:])
        try handler.perform([scan])
        let words = (scan.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        let data = try JSONSerialization.data(withJSONObject: [file.lastPathComponent, words.joined(separator: " ")])
        FileHandle.standardOutput.write(data + Data([10]))
    }
}
