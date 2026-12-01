import AppKit

let target = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)

func color(_ hex: Int) -> NSColor {
    NSColor(srgbRed: CGFloat(hex >> 16) / 255, green: CGFloat((hex >> 8) & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: 1)
}

for point in [16,32,128,256,512] {
    for scale in [1,2] {
        let pixels = point * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        let context = NSGraphicsContext(bitmapImageRep: bitmap)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        let transform = NSAffineTransform()
        transform.scale(by: CGFloat(pixels) / 1024)
        transform.concat()
        let square = NSBezierPath(roundedRect: NSRect(x: 75, y: 76, width: 874, height: 874), xRadius: 192, yRadius: 192)
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowBlurRadius = CGFloat(pixels) * 0.024
        shadow.shadowOffset = NSSize(width: 0, height: -CGFloat(pixels) * 0.014)
        shadow.shadowColor = NSColor.black.withAlphaComponent(0.27)
        shadow.set()
        color(0x163F31).setFill(); square.fill()
        NSGraphicsContext.restoreGraphicsState()
        NSGradient(starting: color(0x286E51), ending: color(0x103B2F))!.draw(in: square, angle: -65)
        for (i,shade) in [0x66AF91,0x96CF9D,0xC8EDA7].enumerated() {
            let y = CGFloat(340 + i*147)
            let p = NSBezierPath()
            p.move(to: NSPoint(x:244,y:y)); p.line(to:NSPoint(x:512,y:y+133))
            p.line(to:NSPoint(x:780,y:y)); p.line(to:NSPoint(x:512,y:y-133)); p.close()
            p.lineJoinStyle = .round; p.lineWidth = 35
            color(shade).setFill();color(shade).setStroke();p.fill();p.stroke()
        }
        let line = NSBezierPath();line.move(to:NSPoint(x:432,y:626));line.line(to:NSPoint(x:516,y:583));line.line(to:NSPoint(x:634,y:642));line.lineWidth=24;line.lineCapStyle = .round;line.lineJoinStyle = .round;color(0x347554).setStroke();line.stroke()
        NSGraphicsContext.restoreGraphicsState()
        let suffix = scale == 2 ? "@2x" : ""
        try bitmap.representation(using: .png, properties: [:])!.write(to: target.appendingPathComponent("icon_\(point)x\(point)\(suffix).png"))
    }
}
