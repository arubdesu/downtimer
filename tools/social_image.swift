// The site's link-preview image, site/social.png: an Icon Composer render centered on the page's
// light background, 1200 by 630, 8-bit sRGB with no alpha. Pillow is not on the Mac and sips
// cannot draw one image over another, so CoreGraphics does both the flattening and the conversion
// from the render's 16-bit Display P3.
//
//     swift tools/social_image.swift <icon render> site/social.png
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let width = 1200
let height = 630
// style.css's light --background, #ffffff.
let background = CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1)

let arguments = CommandLine.arguments
guard arguments.count == 3 else {
    let usage = "usage: social_image.swift <icon render> <output png>\n"
    FileHandle.standardError.write(usage.data(using: .utf8)!)
    exit(1)
}
let input = URL(fileURLWithPath: arguments[1])
let output = URL(fileURLWithPath: arguments[2])
guard let source = CGImageSourceCreateWithURL(input as CFURL, nil),
      let icon = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    FileHandle.standardError.write("cannot read \(input.path)\n".data(using: .utf8)!)
    exit(1)
}
guard let sRGB = CGColorSpace(name: CGColorSpace.sRGB),
      let context = CGContext(
          data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
          space: sRGB, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
    FileHandle.standardError.write("cannot make an 8-bit sRGB context\n".data(using: .utf8)!)
    exit(1)
}
context.setFillColor(background)
context.fill(CGRect(x: 0, y: 0, width: width, height: height))
context.interpolationQuality = .high
// The render drawn at its own size, centered, so the icon is never scaled twice.
let iconRect = CGRect(
    x: (width - icon.width) / 2, y: (height - icon.height) / 2,
    width: icon.width, height: icon.height)
context.draw(icon, in: iconRect)
guard let flattened = context.makeImage(),
      let destination = CGImageDestinationCreateWithURL(
          output as CFURL, UTType.png.identifier as CFString, 1, nil) else {
    FileHandle.standardError.write("cannot write \(output.path)\n".data(using: .utf8)!)
    exit(1)
}
CGImageDestinationAddImage(destination, flattened, nil)
guard CGImageDestinationFinalize(destination) else {
    FileHandle.standardError.write("cannot write \(output.path)\n".data(using: .utf8)!)
    exit(1)
}
