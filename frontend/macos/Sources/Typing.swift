import AppKit

/// The program being typed in
protocol TextClient {
    /// Replaces the composition, or the given range (UTF-16) of the document
    func insert(_ text: String, replacing: NSRange?)
    func setComposition(_ text: NSAttributedString, caret: Int)
    /// Text around the caret, nil if the program does not tell
    func text(before: Int, after: Int) -> (before: String, after: String)?
    /// Range of the given text when it is what is right before the caret
    func rangeBeforeCaret(of text: String) -> NSRange?
    /// The line the caret or the composition is on, in screen coordinates
    func caretRect() -> NSRect
}

/// One program: hands its keys to the backend and shows the replies. As the PIME DLL does on Windows: `filter` asks whether a key is
/// wanted, `on` handles it; the requests and replies are those of src/monkime/pime/service.py.
final class Typing {
    let connection: Connection
    let windows: Windows
    private(set) var composition = ""
    private var client: TextClient?
    private var active = false
    private var clicks = Typing.clickCount()
    private var tapSpoiled = false  // the modifier held is part of something else (Command+Shift+4, Shift+click)

    init(app: String, pid: Int, windows: Windows) {
        connection = Connection(app: ["app": app, "pid": pid])
        self.windows = windows
        connection.onReady = { [weak self] in
            guard let self, self.active else { return }
            self.send("onActivate")
        }
        connection.open()
    }

    func activate(_ client: TextClient) {
        self.client = client
        active = true
        clicks = Typing.clickCount()
        send("onActivate")
    }

    func deactivate() {
        end()
        send("onDeactivate")
        windows.hideAll()
        active = false
        client = nil
    }

    /// The program ends the composition (a click, another window): what is shown stays in the document
    func end() {
        guard !composition.isEmpty else { return }
        client?.insert(composition, replacing: nil)
        composition = ""
        send("onCompositionTerminated")
        windows.hideAll()
    }

    func menu() -> [Message] { connection.ask("onMenu")?["return"] as? [Message] ?? [] }

    func command(_ id: Int) { send("onCommand", ["id": id]) }

    /// Returns whether the key was used; otherwise it goes to the program
    func handle(_ event: NSEvent, client: TextClient) -> Bool {
        self.client = client
        if event.modifierFlags.contains(.command) {
            tapSpoiled = true
            return false
        }
        if event.type == .flagsChanged {
            if let (_, down) = Keys.modifier(event) { modifier(event, down: down) }
            return false  // the program always hears about modifiers
        }
        guard event.type == .keyDown else { return false }

        var message = Keys.message(event)
        message["fresh"] = !event.isARepeat
        let now = Typing.clickCount()
        if now != clicks { message["caretMoved"] = true }
        clicks = now
        let around = composition.isEmpty ? client.text(before: 32, after: 4) : nil
        if let around { message["textBefore"] = around.before }
        guard let filtered = ask("filterKeyDown", message) else { return false }
        showHint(filtered)
        guard filtered["return"] as? Bool == true else { return false }
        message["caretMoved"] = nil
        if let around { message["textAfter"] = around.after }
        guard let reply = ask("onKeyDown", message) else { return false }
        return show(reply)
    }

    private func modifier(_ event: NSEvent, down: Bool) {
        var message = Keys.message(event)
        if down {
            tapSpoiled = false
            clicks = Typing.clickCount()
        } else if tapSpoiled || Typing.clickCount() != clicks {
            message["mouseClicked"] = true
        }
        let kind = down ? "KeyDown" : "KeyUp"
        guard let filtered = ask("filter" + kind, message) else { return }
        showHint(filtered)
        if filtered["return"] as? Bool == true, let reply = ask("on" + kind, message) { _ = show(reply) }
    }

    private func send(_ method: String, _ message: Message = [:]) {
        if let reply = ask(method, message) { _ = show(reply) }
    }

    private func ask(_ method: String, _ message: Message = [:]) -> Message? {
        if let reply = connection.ask(method, message) { return reply }
        if !composition.isEmpty {  // the backend is gone, and the composition with it: keep the text
            client?.insert(composition, replacing: nil)
            composition = ""
        }
        windows.hideAll()
        return nil
    }

    // MARK: replies

    /// What a reply changes in the windows next to the caret; also for a key left to the program (Enter in a chat closes a question).
    private func showHint(_ reply: Message) {
        if let hint = reply["spellHint"] as? String { windows.hint(hint, near: caret) }
        if reply["hideMessage"] as? Bool == true { windows.hideMessage() }
    }

    private var caret: NSRect { client?.caretRect() ?? .zero }

    private func show(_ reply: Message) -> Bool {
        windows.customize(reply)
        if let text = reply["commitString"] as? String, !text.isEmpty {
            client?.insert(text, replacing: nil)
            composition = ""
        }
        if let text = reply["compositionString"] as? String, !(text.isEmpty && composition.isEmpty) {
            composition = text
            client?.setComposition(Typing.styled(text, reply["compositionHighlight"] as? [Int]),
                                   caret: text.utf16Offset(reply["compositionCursor"] as? Int ?? 0))
        }
        if let replace = reply["replaceBeforeCaret"] as? [String: String], let old = replace["expect"], let new = replace["text"],
           let range = client?.rangeBeforeCaret(of: old) {
            client?.insert(new, replacing: range)
        }
        windows.candidates(reply, near: { self.caret })
        showHint(reply)
        if let message = reply["showMessage"] as? Message, let text = message["message"] as? String {
            windows.message(text, seconds: message["duration"] as? Double ?? 2, near: caret)
        }
        return reply["return"] as? Bool ?? false
    }

    /// Underlined, the current segment thicker: the only styling programs agree on
    static func styled(_ text: String, _ highlight: [Int]?) -> NSAttributedString {
        let out = NSMutableAttributedString(string: text)
        let length = text.utf16.count
        var parts = [NSRange(location: 0, length: length)], target = -1
        if let h = highlight, h.count == 2, h[1] > h[0] {
            let a = text.utf16Offset(h[0]), b = text.utf16Offset(h[1])
            parts = [NSRange(location: 0, length: a), NSRange(location: a, length: b - a), NSRange(location: b, length: length - b)]
            target = 1
        }
        for (i, range) in parts.enumerated() where range.length > 0 {
            let line: NSUnderlineStyle = i == target ? .thick : .single
            out.addAttributes([.underlineStyle: line.rawValue, .markedClauseSegment: i], range: range)
        }
        return out
    }

    /// Mouse clicks so far, anywhere
    private static func clickCount() -> UInt32 {
        CGEventSource.counterForEventType(.combinedSessionState, eventType: .leftMouseDown)
            &+ CGEventSource.counterForEventType(.combinedSessionState, eventType: .rightMouseDown)
    }
}

extension String {
    /// Python counts characters by code point, AppKit by UTF-16 unit
    func utf16Offset(_ codePoints: Int) -> Int {
        unicodeScalars.prefix(max(0, codePoints)).reduce(0) { $0 + UTF16.width($1) }
    }
}
