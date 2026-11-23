import Foundation
import PDFKit
import Vision
import AppKit

guard CommandLine.arguments.count == 2 else {
    fputs("Usage: pdf_extract <pdf-path>\n", stderr)
    exit(2)
}

let fileURL = URL(fileURLWithPath: CommandLine.arguments[1])
guard let document = PDFDocument(url: fileURL) else {
    fputs("Unable to open PDF\n", stderr)
    exit(1)
}
guard !document.isLocked else {
    fputs("Password-protected PDFs are not supported.\n", stderr)
    exit(1)
}
guard document.pageCount <= 500 else {
    fputs("PDF has more than 500 pages.\n", stderr)
    exit(1)
}

var pageTexts: [String] = []
for pageIndex in 0..<document.pageCount {
    guard let page = document.page(at: pageIndex) else {
        pageTexts.append("")
        continue
    }
    if let pageText = page.string {
        let trimmedText = pageText.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedText.count > 100 {
            pageTexts.append(pageText)
            continue
        }
    }
    let image = page.thumbnail(of: CGSize(width: 1200, height: 1700), for: .mediaBox)
    var imageRect = CGRect(origin: .zero, size: image.size)
    guard let cgImage = image.cgImage(forProposedRect: &imageRect, context: nil, hints: nil) else {
        pageTexts.append("")
        continue
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = true
    do {
        try VNImageRequestHandler(cgImage: cgImage).perform([request])
        let recognizedLines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        pageTexts.append(recognizedLines.joined(separator: "\n"))
    } catch {
        pageTexts.append("")
    }
}

let response: [String: Any] = [
    "pageCount": document.pageCount,
    "pages": pageTexts,
    "text": pageTexts.joined(separator: "\n")
]
do {
    let data = try JSONSerialization.data(withJSONObject: response, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([0x0A]))
} catch {
    fputs("Unable to encode extracted text.\n", stderr)
    exit(1)
}