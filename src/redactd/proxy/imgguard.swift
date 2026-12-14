// On-device text reader and painter for screenshots (macOS Vision). Used by proxy/imageguard.py.
//
// Reads one JSON command per line on stdin and answers with one JSON line:
//   {"op":"read","path":P,"scale":1,"contrast":1}   -> {"ok":true,"ms":..,"lines":[{"text":..,"box":[x,y,w,h]}]}
//   {"op":"paint","path":P,"out":Q,"boxes":[[x,y,w,h]],"pad":6} -> {"ok":true,"ms":..,"area":share of image covered}
// Boxes are fractions of the image, origin at the bottom left (Vision's convention).
import AppKit
import CoreImage
import Foundation
import Vision

func load(_ path: String) -> CGImage? {
  guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil) else { return nil }
  return CGImageSourceCreateImageAtIndex(src, 0, nil)
}

let ci = CIContext()

func prepared(_ cg: CGImage, scale: Double, contrast: Double) -> CGImage {
  if scale == 1 && contrast == 1 { return cg }
  var img = CIImage(cgImage: cg)
  if scale != 1 {
    img = img.applyingFilter("CILanczosScaleTransform", parameters: [kCIInputScaleKey: scale, kCIInputAspectRatioKey: 1.0])
  }
  if contrast != 1 {
    img = img.applyingFilter("CIColorControls", parameters: [kCIInputContrastKey: contrast, kCIInputSaturationKey: 0.0])
  }
  return ci.createCGImage(img, from: img.extent) ?? cg
}

func read(_ c: [String: Any]) throws -> [String: Any] {
  guard let path = c["path"] as? String, let cg = load(path) else { return ["ok": false, "error": "cannot load image"] }
  let img = prepared(cg, scale: c["scale"] as? Double ?? 1, contrast: c["contrast"] as? Double ?? 1)
  let req = VNRecognizeTextRequest()
  req.recognitionLevel = .accurate
  req.usesLanguageCorrection = false
  try VNImageRequestHandler(cgImage: img, options: [:]).perform([req])
  let lines = (req.results ?? []).map { o -> [String: Any] in
    let b = o.boundingBox
    return ["text": o.topCandidates(1).first?.string ?? "", "box": [b.origin.x, b.origin.y, b.width, b.height]]
  }
  return ["ok": true, "lines": lines, "width": cg.width, "height": cg.height]
}

func paint(_ c: [String: Any]) -> [String: Any] {
  guard let path = c["path"] as? String, let out = c["out"] as? String, let cg = load(path),
        let boxes = c["boxes"] as? [[Double]] else { return ["ok": false, "error": "bad paint command"] }
  let w = cg.width, h = cg.height, pad = CGFloat(c["pad"] as? Double ?? 6)
  guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return ["ok": false, "error": "no context"] }
  ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
  ctx.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
  var area = 0.0
  for b in boxes where b.count == 4 {
    let r = CGRect(x: b[0] * Double(w), y: b[1] * Double(h), width: b[2] * Double(w), height: b[3] * Double(h)).insetBy(dx: -pad, dy: -pad)
    ctx.fill(r)
    area += Double(r.intersection(CGRect(x: 0, y: 0, width: w, height: h)).width * r.intersection(CGRect(x: 0, y: 0, width: w, height: h)).height)
  }
  guard let done = ctx.makeImage() else { return ["ok": false, "error": "no image"] }
  let rep = NSBitmapImageRep(cgImage: done)
  let png = out.lowercased().hasSuffix(".png")
  guard let data = rep.representation(using: png ? .png : .jpeg, properties: png ? [:] : [.compressionFactor: 0.85]) else { return ["ok": false, "error": "cannot encode"] }
  do { try data.write(to: URL(fileURLWithPath: out)) } catch { return ["ok": false, "error": "cannot write"] }
  return ["ok": true, "area": area / Double(w * h)]
}

while let line = readLine() {
  let t = Date()
  var answer: [String: Any] = ["ok": false, "error": "bad command"]
  if let c = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] {
    switch c["op"] as? String {
    case "read": answer = (try? read(c)) ?? ["ok": false, "error": "read failed"]
    case "paint": answer = paint(c)
    default: break
    }
  }
  answer["ms"] = (Date().timeIntervalSince(t) * 1000).rounded()
  let data = (try? JSONSerialization.data(withJSONObject: answer)) ?? Data("{\"ok\":false}".utf8)
  FileHandle.standardOutput.write(data + Data("\n".utf8))
}
