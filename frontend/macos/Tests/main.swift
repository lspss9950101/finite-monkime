// Types into a pretend program through the real backend. Usage: test <folder for the backend's data> <picture to write> <backend command...>
import AppKit

final class Page: TextClient {
    var text = "", marked = ""
    var underlines: [Int] = []

    func insert(_ new: String, replacing: NSRange?) {
        if let r = replacing { text = (text as NSString).replacingCharacters(in: r, with: new) } else { text += new }
        marked = ""
    }
    func setComposition(_ new: NSAttributedString, caret: Int) {
        marked = new.string
        underlines = []
        new.enumerateAttribute(.underlineStyle, in: NSRange(location: 0, length: new.length)) { v, _, _ in underlines.append(v as? Int ?? 0) }
    }
    func text(before: Int, after: Int) -> (before: String, after: String)? { (String(text.suffix(before)), "") }
    func rangeBeforeCaret(of old: String) -> NSRange? {
        text.hasSuffix(old) ? NSRange(location: text.utf16.count - old.utf16.count, length: old.utf16.count) : nil
    }
    func caretRect() -> NSRect { NSRect(x: 300, y: 500, width: 1, height: 18) }
}

var failed = false
func expect<T: Equatable>(_ got: T, _ want: T, _ what: String, line: Int = #line) {
    if got != want {
        print("line \(line): \(what): got \(got), want \(want)")
        failed = true
    }
}

func wait(_ seconds: Double, until done: () -> Bool) {
    let end = Date().addingTimeInterval(seconds)
    while !done() && Date() < end { RunLoop.main.run(until: Date().addingTimeInterval(0.02)) }
}

let codes: [Character: UInt16] = ["j": 38, "i": 34, "3": 20, "a": 0, "p": 35, "h": 4, "o": 31, ",": 43, " ": 49]
func key(_ code: UInt16, _ chars: String = "", _ flags: NSEvent.ModifierFlags = []) -> NSEvent {
    NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0, windowNumber: 0, context: nil,
                     characters: chars, charactersIgnoringModifiers: chars, isARepeat: false, keyCode: code)!
}
func flags(_ code: UInt16, _ flags: NSEvent.ModifierFlags) -> NSEvent {
    NSEvent.keyEvent(with: .flagsChanged, location: .zero, modifierFlags: flags, timestamp: 0, windowNumber: 0, context: nil,
                     characters: "", charactersIgnoringModifiers: "", isARepeat: false, keyCode: code)!
}

_ = NSApplication.shared
let args = CommandLine.arguments
Backend.folder = args[1]
Backend.command = Array(args[3...])
let page = Page(), windows = Windows()
let typing = Typing(app: "com.apple.TextEdit", pid: 1, windows: windows)

expect(typing.handle(key(38, "j"), client: page), false, "keys go to the program until the backend is ready")
typing.activate(page)
wait(40) { typing.connection.ready }
expect(typing.connection.ready, true, "connected")

func type(_ text: String) { for c in text { if !typing.handle(key(codes[c]!, String(c)), client: page) { page.text.append(c) } } }
let down: UInt16 = 125, enter: UInt16 = 36, escape: UInt16 = 53, backspace: UInt16 = 51

type("ji3ap")
expect(page.marked, "我們", "composition")
expect(windows.list.visible, true, "what was typed is shown")
expect(typing.handle(key(8, "c", .command), client: page), false, "Command shortcuts go to the program")
expect(typing.handle(key(enter, "\r"), client: page), true, "Enter")
expect(page.text, "我們", "committed")
expect(page.marked, "", "no composition left")
expect(windows.list.visible, false, "window closed")
expect(typing.handle(key(enter, "\r"), client: page), false, "Enter without a composition")
expect(typing.handle(key(123, "\u{F702}"), client: page), false, "arrow without a composition")

// candidates
type("ji3")
_ = typing.handle(key(down, "\u{F701}"), client: page)
let items = windows.list.view.items
expect(items.texts.count > 1 && items.labels.first == "1" && items.highlighted != nil, true, "candidate list")
let second = items.texts[1]
if let picture = windows.list.view.bitmapImageRepForCachingDisplay(in: windows.list.view.bounds) {
    windows.list.view.cacheDisplay(in: windows.list.view.bounds, to: picture)
    try? picture.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: args[2]))
}
_ = typing.handle(key(19, "2"), client: page)
expect(page.marked, second, "picked with its key")
_ = typing.handle(key(escape, "\u{1B}"), client: page)
if !page.marked.isEmpty { _ = typing.handle(key(escape, "\u{1B}"), client: page) }
expect(page.marked, "", "Esc clears")

// hold Option to pick: 2 moves the highlight, letting go takes it
type("ji3")
_ = typing.handle(flags(58, .option), client: page)
expect(windows.list.view.items.texts.count > 1, true, "Option opens the list")
let want = windows.list.view.items.texts[1]
_ = typing.handle(key(19, "™", .option), client: page)
_ = typing.handle(flags(58, []), client: page)
expect(page.marked, want, "picked by letting go of Option")

// Control+comma
_ = typing.handle(key(43, ",", .control), client: page)
expect(page.marked, want + "，", "full-width comma")

// the program ends the composition
let before = page.text, shown = page.marked
typing.end()
expect(page.text, before + shown, "the text stays")

// Shift alone switches to English; Command+Shift and Shift+key do not
func tapShift(spoiledBy event: NSEvent? = nil) {
    _ = typing.handle(flags(56, .shift), client: page)
    if let event { _ = typing.handle(event, client: page) }
    _ = typing.handle(flags(56, []), client: page)
}
tapShift(spoiledBy: key(21, "$", [.command, .shift]))
type("j")
expect(page.marked.isEmpty, false, "still Chinese after Command+Shift+4")
_ = typing.handle(key(backspace, "\u{7F}"), client: page)
expect(page.marked, "", "Backspace")
page.text = ""
tapShift()
expect(windows.messageWindow.visible, true, "says which mode")
type("hi")
expect(page.text, "hi", "English mode")
tapShift()

expect(typing.menu().isEmpty, false, "menu")
typing.deactivate()
expect(windows.messageWindow.visible, false, "nothing left on the screen")

// outside Python's code points and UTF-16 agree only without emoji
expect("a👍b".utf16Offset(2), 3, "UTF-16 offset")
let screen = NSRect(x: 0, y: 0, width: 1000, height: 800), size = NSSize(width: 100, height: 200)
expect(Popup.place(size, near: NSRect(x: 950, y: 100, width: 1, height: 20), above: false, gap: 4, in: screen), NSPoint(x: 900, y: 124), "no room below")

print(failed ? "FAILED" : "OK")
exit(failed ? 1 : 0)
