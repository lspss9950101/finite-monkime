import AppKit
import InputMethodKit

struct IMKClient: TextClient {
    let client: IMKTextInput
    private let nowhere = NSRange(location: NSNotFound, length: 0)

    init(_ client: IMKTextInput) { self.client = client }

    func insert(_ text: String, replacing: NSRange?) { client.insertText(text, replacementRange: replacing ?? nowhere) }

    func setComposition(_ text: NSAttributedString, caret: Int) {
        client.setMarkedText(text, selectionRange: NSRange(location: caret, length: 0), replacementRange: nowhere)
    }

    func text(before: Int, after: Int) -> (before: String, after: String)? {
        let selection = client.selectedRange()
        guard selection.location != NSNotFound else { return nil }
        let start = max(0, selection.location - before)
        guard let left = string(NSRange(location: start, length: selection.location - start)) else { return nil }
        let end = selection.location + selection.length
        let length = client.length()
        let right = length > end ? string(NSRange(location: end, length: min(after, length - end))) : ""
        return (left, right ?? "")
    }

    func rangeBeforeCaret(of text: String) -> NSRange? {
        let selection = client.selectedRange(), n = text.utf16.count
        guard selection.location != NSNotFound, selection.length == 0, selection.location >= n else { return nil }
        let range = NSRange(location: selection.location - n, length: n)
        return string(range) == text ? range : nil
    }

    private func string(_ range: NSRange) -> String? {
        range.length == 0 ? "" : client.attributedSubstring(from: range)?.string
    }

    func caretRect() -> NSRect {
        var rect = NSRect.zero
        _ = client.attributes(forCharacterIndex: 0, lineHeightRectangle: &rect)
        if rect.height > 0 { return rect }
        rect = client.firstRect(forCharacterRange: client.selectedRange(), actualRange: nil)
        return rect.height > 0 ? rect : NSRect(origin: NSEvent.mouseLocation, size: NSSize(width: 1, height: 16))
    }
}

/// InputMethodKit makes one for every text field; those of a program share one Typing (a client of the backend is a program)
@objc(MonkimeInputController)
final class InputController: IMKInputController {
    private static let windows = Windows()
    private static var programs: [String: Typing] = [:]

    private var typing: Typing?

    private func typing(for client: IMKTextInput) -> Typing {
        if let typing { return typing }
        let app = client.bundleIdentifier() ?? ""
        let pid = NSRunningApplication.runningApplications(withBundleIdentifier: app).first?.processIdentifier ?? 0
        let key = "\(app) \(pid)"
        let t = Self.programs[key] ?? Typing(app: app, pid: Int(pid), windows: Self.windows)
        Self.programs[key] = t
        typing = t
        return t
    }

    static func forget(_ app: NSRunningApplication) {
        programs[(app.bundleIdentifier ?? "") + " \(app.processIdentifier)"] = nil
    }

    private func current(_ sender: Any?) -> IMKTextInput? { sender as? IMKTextInput ?? client() }

    override func recognizedEvents(_ sender: Any!) -> Int {
        Int(NSEvent.EventTypeMask([.keyDown, .flagsChanged]).rawValue)
    }

    override func activateServer(_ sender: Any!) {
        guard let client = current(sender) else { return }
        client.overrideKeyboard(withKeyboardNamed: "com.apple.keylayout.ABC")
        typing(for: client).activate(IMKClient(client))
    }

    override func deactivateServer(_ sender: Any!) {
        AfterUnlock.shared.lastUsed = Date()
        typing?.deactivate()
    }

    override func commitComposition(_ sender: Any!) { typing?.end() }

    override func handle(_ event: NSEvent!, client sender: Any!) -> Bool {
        guard let event, let client = current(sender) else { return false }
        return typing(for: client).handle(event, client: IMKClient(client))
    }

    // MARK: menu

    override func menu() -> NSMenu! {
        let menu = NSMenu()
        for item in typing?.menu() ?? [] {
            guard let text = item["text"] as? String, let id = item["id"] as? Int else {
                menu.addItem(.separator())
                continue
            }
            let title = text.replacingOccurrences(of: #" \(&.\)$"#, with: "", options: .regularExpression)
            let entry = NSMenuItem(title: title, action: #selector(choose(_:)), keyEquivalent: "")
            entry.tag = id
            entry.target = self
            menu.addItem(entry)
        }
        return menu
    }

    @objc private func choose(_ sender: Any?) {
        // InputMethodKit hands over a dictionary with the item in it
        let item = (sender as? NSDictionary)?[kIMKCommandMenuItemName] as? NSMenuItem ?? sender as? NSMenuItem
        if let item { typing?.command(item.tag) }
    }
}
