import Foundation
import Vision
import AppKit

// usage: ocr <image path> [lang]
let args = CommandLine.arguments
guard args.count >= 2, let img = NSImage(contentsOfFile: args[1]),
      let tiff = img.tiffRepresentation,
      let rep = NSBitmapImageRep(data: tiff),
      let cg = rep.cgImage else {
    FileHandle.standardError.write("cannot read image\n".data(using: .utf8)!)
    exit(2)
}
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
if args.count >= 3 { req.recognitionLanguages = args[2].split(separator: ",").map(String.init) }
else { req.recognitionLanguages = ["zh-Hans","en-US"] }
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
try handler.perform([req])
var lines: [String] = []
for obs in (req.results ?? []) {
    if let top = obs.topCandidates(1).first { lines.append(top.string) }
}
print(lines.joined(separator: "\n"))
