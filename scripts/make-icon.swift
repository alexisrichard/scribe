// Draw the ScribeCapture app icon and write AppIcon.icns.
//
// The icon is what macOS shows in every notification banner, in Notification
// Center and in System Settings. It uses the same `waveform` symbol as the idle
// menu bar item, so a banner and the menu bar read as one app. It is never red:
// red means "recording" in the menu bar (CLAUDE.md invariant #7), and an icon
// that is always red would dilute that signal.
//
// Usage: swift scripts/make-icon.swift <output.icns> [preview.png]

import AppKit

let arguments = CommandLine.arguments
guard arguments.count >= 2 else {
    FileHandle.standardError.write("usage: make-icon.swift <output.icns> [preview.png]\n".data(using: .utf8)!)
    exit(2)
}
let output = URL(fileURLWithPath: arguments[1])

/// Draws the icon on a square canvas of `size` pixels, following the macOS
/// icon grid: an 824/1024 rounded square, centred, with a soft shadow.
func render(size: Int) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                               isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let scale = CGFloat(size) / 1024
    let tile = NSRect(x: 100 * scale, y: 100 * scale, width: 824 * scale, height: 824 * scale)
    let shape = NSBezierPath(roundedRect: tile, xRadius: 185 * scale, yRadius: 185 * scale)

    NSGraphicsContext.saveGraphicsState()
    let shadow = NSShadow()
    shadow.shadowColor = NSColor.black.withAlphaComponent(0.3)
    shadow.shadowBlurRadius = 20 * scale
    shadow.shadowOffset = NSSize(width: 0, height: -8 * scale)
    shadow.set()
    NSColor.black.setFill()
    shape.fill()
    NSGraphicsContext.restoreGraphicsState()

    let gradient = NSGradient(colors: [
        NSColor(srgbRed: 0.33, green: 0.36, blue: 0.86, alpha: 1),  // top
        NSColor(srgbRed: 0.13, green: 0.14, blue: 0.42, alpha: 1),  // bottom
    ])!
    gradient.draw(in: shape, angle: -90)

    let configuration = NSImage.SymbolConfiguration(pointSize: 470 * scale, weight: .semibold)
        .applying(NSImage.SymbolConfiguration(paletteColors: [.white]))
    let glyph = NSImage(systemSymbolName: "waveform", accessibilityDescription: nil)!
        .withSymbolConfiguration(configuration)!
    let glyphRect = NSRect(x: tile.midX - glyph.size.width / 2,
                           y: tile.midY - glyph.size.height / 2,
                           width: glyph.size.width, height: glyph.size.height)
    glyph.draw(in: glyphRect)

    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let iconset = FileManager.default.temporaryDirectory
    .appendingPathComponent("AppIcon-\(UUID().uuidString).iconset")
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)
for points in [16, 32, 128, 256, 512] {
    for factor in [1, 2] {
        let name = factor == 1 ? "icon_\(points)x\(points).png" : "icon_\(points)x\(points)@2x.png"
        let png = render(size: points * factor).representation(using: .png, properties: [:])!
        try png.write(to: iconset.appendingPathComponent(name))
    }
}

let iconutil = Process()
iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
iconutil.arguments = ["-c", "icns", iconset.path, "-o", output.path]
try iconutil.run()
iconutil.waitUntilExit()
try? FileManager.default.removeItem(at: iconset)
guard iconutil.terminationStatus == 0 else { exit(iconutil.terminationStatus) }

if arguments.count >= 3 {
    let png = render(size: 512).representation(using: .png, properties: [:])!
    try png.write(to: URL(fileURLWithPath: arguments[2]))
}
print("wrote \(output.path)")
