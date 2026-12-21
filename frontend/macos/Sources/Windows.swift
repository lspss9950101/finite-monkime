import AppKit

/// Colors and sizes from the settings (customizeUI; settings.py default_style). Sizes are pixels at 96 DPI there, points here.
struct Style {
    var font = NSFont.systemFont(ofSize: 16)
    private var values: Message = [:]

    mutating func update(_ ui: Message) {
        if let style = ui["candStyle"] as? Message { values = style }
        if let name = ui["candFontName"] as? String {
            let size = CGFloat(ui["candFontSize"] as? Double ?? 12) * 96 / 72
            font = NSFont(name: name, size: size) ?? .systemFont(ofSize: size)  // (the default is a Windows font)
        }
    }

    var dark: Bool {
        switch values["theme"] as? String {
        case "light": return false
        case "dark": return true
        default: return NSApp.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        }
    }

    func color(_ name: String) -> NSColor {
        let hex = (values[dark ? "dark" : "light"] as? Message)?[name] as? String ?? (name == "bg" ? "#ffffff" : "#000000")
        let v = Int(hex.dropFirst(), radix: 16) ?? 0
        return NSColor(srgbRed: CGFloat(v >> 16 & 255) / 255, green: CGFloat(v >> 8 & 255) / 255, blue: CGFloat(v & 255) / 255, alpha: 1)
    }

    func size(_ name: String, _ fallback: Double) -> CGFloat { CGFloat(values[name] as? Double ?? fallback) }
    func flag(_ name: String) -> Bool { values[name] as? Bool ?? true }
}

struct Items {
    var texts: [String] = []
    var labels: [String] = []  // selection keys; a blank one is not drawn
    var shaded: [Bool] = []
    var perRow = 1
    var highlighted: Int?
}

final class ItemsView: NSView {
    var items = Items()
    var style = Style()

    override var isFlipped: Bool { true }

    private func text(_ s: String, _ color: String) -> NSAttributedString {
        NSAttributedString(string: s, attributes: [.font: style.font, .foregroundColor: style.color(color)])
    }

    private struct Layout {
        var cell = NSSize.zero, label: CGFloat = 0, total = NSSize.zero
    }

    private func measure() -> Layout {
        var l = Layout()
        let pad = NSSize(width: style.size("padX", 10), height: style.size("padY", 4))
        let widest = items.labels.map { $0 == " " ? 0 : ceil(text($0, "subtext").size().width) }.max() ?? 0
        l.label = widest > 0 ? widest + style.size("selKeyGap", 8) : 0
        let texts = items.texts.map { text($0, "text").size() }
        l.cell = NSSize(width: ceil(texts.map(\.width).max() ?? 0) + l.label + 2 * pad.width,
                        height: ceil(texts.map(\.height).max() ?? 0) + 2 * pad.height)
        let columns = CGFloat(min(items.perRow, max(1, items.texts.count)))
        let rows = CGFloat((items.texts.count + items.perRow - 1) / items.perRow)
        let margin = style.size("margin", 4)
        l.total = NSSize(width: columns * l.cell.width + (columns - 1) * style.size("colSpacing", 2) + 2 * margin,
                         height: rows * l.cell.height + (rows - 1) * style.size("rowSpacing", 2) + 2 * margin)
        return l
    }

    var fittingContent: NSSize { measure().total }

    override func draw(_ dirtyRect: NSRect) {
        let l = measure()
        let radius = style.size("radius", 4), margin = style.size("margin", 4)
        let frame = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: radius + 2, yRadius: radius + 2)
        style.color("bg").setFill()
        frame.fill()
        style.color("border").setStroke()
        frame.stroke()
        for (i, item) in items.texts.enumerated() where !item.isEmpty {
            let cell = NSRect(x: margin + CGFloat(i % items.perRow) * (l.cell.width + style.size("colSpacing", 2)),
                              y: margin + CGFloat(i / items.perRow) * (l.cell.height + style.size("rowSpacing", 2)),
                              width: l.cell.width, height: l.cell.height)
            let shaded = i < items.shaded.count && items.shaded[i]
            if i == items.highlighted {
                if style.flag("hiliteFill") { fill(cell, "hilite", radius) }
                if style.flag("hiliteBar") {
                    let h = cell.height * style.size("barHeightPct", 50) / 100
                    fill(NSRect(x: cell.minX, y: cell.midY - h / 2, width: style.size("barWidth", 3), height: h), "accent", 1.5)
                }
            } else if shaded {
                fill(cell, "shade", radius)
            }
            let x = cell.minX + style.size("padX", 10), y = cell.minY + style.size("padY", 4)
            if i < items.labels.count, items.labels[i] != " " { text(items.labels[i], "subtext").draw(at: NSPoint(x: x, y: y)) }
            text(item, shaded ? "shadeText" : "text").draw(at: NSPoint(x: x + l.label, y: y))
        }
    }

    private func fill(_ rect: NSRect, _ color: String, _ radius: CGFloat) {
        style.color(color).setFill()
        NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius).fill()
    }
}

/// A small window that never takes the focus
final class Popup {
    let view = ItemsView()
    private let panel: NSPanel

    init() {
        panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.level = NSWindow.Level(Int(CGWindowLevelForKey(.popUpMenuWindow)))
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.ignoresMouseEvents = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.contentView = view
    }

    var visible: Bool { panel.isVisible }
    var frame: NSRect { panel.frame }

    func show(_ items: Items, _ style: Style, near line: NSRect, above: Bool) {
        view.items = items
        view.style = style
        let screen = NSScreen.screens.first { NSMouseInRect(NSPoint(x: line.minX, y: line.midY), $0.frame, false) } ?? NSScreen.main
        let origin = Popup.place(view.fittingContent, near: line, above: above, gap: style.size("windowGap", 4), in: screen?.visibleFrame ?? .zero)
        panel.setFrame(NSRect(origin: origin, size: view.fittingContent), display: false)
        view.needsDisplay = true
        panel.orderFrontRegardless()
        panel.invalidateShadow()
    }

    func hide() { panel.orderOut(nil) }

    /// Beside the line, never over it: on the other side when there is no room
    static func place(_ size: NSSize, near line: NSRect, above: Bool, gap: CGFloat, in screen: NSRect) -> NSPoint {
        let up = line.maxY + gap, down = line.minY - gap - size.height
        let fitsUp = up + size.height <= screen.maxY, fitsDown = down >= screen.minY
        let y = above ? (fitsUp || !fitsDown ? up : down) : (fitsDown || !fitsUp ? down : up)
        return NSPoint(x: max(screen.minX, min(line.minX, screen.maxX - size.width)), y: y)
    }
}

/// Everything shown next to the caret: candidates (or what was typed) below the line; hints and messages above it
final class Windows {
    private(set) var style = Style()
    let list = Popup(), hintWindow = Popup(), messageWindow = Popup()
    private var labels: [String] = [], perRow = 1, useCursor = true
    private var hiding: DispatchWorkItem?

    func customize(_ reply: Message) {
        if let keys = reply["setSelKeys"] as? String { labels = keys.map(String.init) }
        guard let ui = reply["customizeUI"] as? Message else { return }
        style.update(ui)
        perRow = max(1, ui["candPerRow"] as? Int ?? perRow)
        useCursor = ui["candUseCursor"] as? Bool ?? useCursor
    }

    func candidates(_ reply: Message, near caret: () -> NSRect) {
        guard let on = reply["showCandidates"] as? Bool else { return }
        guard on else { return list.hide() }
        guard let texts = reply["candidateList"] as? [String] else { return }
        list.show(Items(texts: texts, labels: labels, shaded: reply["candidateShaded"] as? [Bool] ?? [], perRow: perRow,
                        highlighted: useCursor ? reply["candidateCursor"] as? Int ?? 0 : nil), style, near: caret(), above: false)
    }

    func hint(_ text: String, near caret: NSRect) {
        text.isEmpty ? hintWindow.hide() : hintWindow.show(Items(texts: [text]), style, near: caret, above: true)
    }

    func message(_ text: String, seconds: Double, near caret: NSRect) {
        hideMessage()
        messageWindow.show(Items(texts: [text]), style, near: caret, above: true)
        let work = DispatchWorkItem { [weak self] in self?.messageWindow.hide() }
        hiding = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    func hideMessage() {
        hiding?.cancel()
        messageWindow.hide()
    }

    func hideAll() {
        list.hide()
        hintWindow.hide()
        hideMessage()
    }
}
