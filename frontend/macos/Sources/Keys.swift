import AppKit

/// Mac keys as the backend knows them: Windows virtual key codes (src/monkime/pime/keys.py)
enum Keys {
    static let shift = 0x10, control = 0x11, option = 0x12, capsLock = 0x14

    /// By position: the backend compares these for shortcuts and Ctrl+punctuation; what is typed comes from the character
    private static let virtualKeys: [UInt16: Int] = {
        var map: [UInt16: Int] = [
            51: 0x08, 48: 0x09, 36: 0x0D, 76: 0x0D, 53: 0x1B, 49: 0x20, 116: 0x21, 121: 0x22, 119: 0x23, 115: 0x24,
            123: 0x25, 126: 0x26, 124: 0x27, 125: 0x28, 117: 0x2E,
            41: 0xBA, 24: 0xBB, 43: 0xBC, 27: 0xBD, 47: 0xBE, 44: 0xBF, 50: 0xC0, 33: 0xDB, 42: 0xDC, 30: 0xDD, 39: 0xDE,
            82: 0x60, 83: 0x61, 84: 0x62, 85: 0x63, 86: 0x64, 87: 0x65, 88: 0x66, 89: 0x67, 91: 0x68, 92: 0x69,
            67: 0x6A, 69: 0x6B, 78: 0x6D, 65: 0x6E, 75: 0x6F,
            122: 0x70, 120: 0x71, 99: 0x72, 118: 0x73, 96: 0x74, 97: 0x75, 98: 0x76, 100: 0x77, 101: 0x78, 109: 0x79, 103: 0x7A, 111: 0x7B,
        ]
        let letters: [(Character, UInt16)] = [
            ("A", 0), ("S", 1), ("D", 2), ("F", 3), ("H", 4), ("G", 5), ("Z", 6), ("X", 7), ("C", 8), ("V", 9), ("B", 11), ("Q", 12),
            ("W", 13), ("E", 14), ("R", 15), ("Y", 16), ("T", 17), ("1", 18), ("2", 19), ("3", 20), ("4", 21), ("6", 22), ("5", 23),
            ("9", 25), ("7", 26), ("8", 28), ("0", 29), ("O", 31), ("U", 32), ("I", 34), ("P", 35), ("L", 37), ("J", 38), ("K", 40),
            ("N", 45), ("M", 46),
        ]
        for (letter, key) in letters { map[key] = Int(letter.asciiValue!) }
        return map
    }()

    /// The modifier of a flagsChanged event, and whether it was pressed
    static func modifier(_ event: NSEvent) -> (key: Int, down: Bool)? {
        let flags = event.modifierFlags
        switch event.keyCode {
        case 56, 60: return (shift, flags.contains(.shift))
        case 59, 62: return (control, flags.contains(.control))
        case 58, 61: return (option, flags.contains(.option))
        default: return nil
        }
    }

    static func message(_ event: NSEvent) -> Message {
        var code = 0, char = 0
        if event.type == .flagsChanged {
            code = modifier(event)?.key ?? 0
        } else {
            code = virtualKeys[event.keyCode] ?? 0
            let flags = event.modifierFlags
            // Option and Control change the character (Option+1 is ¡): the key itself is wanted
            let plain = flags.contains(.option) || flags.contains(.control)
            let text = plain ? event.characters(byApplyingModifiers: flags.intersection(.shift)) : event.characters
            if let c = text?.unicodeScalars.first, text?.unicodeScalars.count == 1, (0x20..<0x7F).contains(c.value) { char = Int(c.value) }
        }
        return ["keyCode": code, "charCode": char, "repeatCount": 1, "keyStates": states(event.modifierFlags)]
    }

    private static func states(_ flags: NSEvent.ModifierFlags) -> [Int] {
        var states = [Int](repeating: 0, count: 256)
        func set(_ flag: NSEvent.ModifierFlags, _ key: Int, left: Int, right: Int, leftBit: UInt, rightBit: UInt) {
            guard flags.contains(flag) else { return }
            states[key] = 0x80
            if flags.rawValue & rightBit != 0 { states[right] = 0x80 }
            if flags.rawValue & leftBit != 0 || flags.rawValue & rightBit == 0 { states[left] = 0x80 }
        }
        set(.shift, shift, left: 0xA0, right: 0xA1, leftBit: 0x2, rightBit: 0x4)
        set(.control, control, left: 0xA2, right: 0xA3, leftBit: 0x1, rightBit: 0x2000)
        set(.option, option, left: 0xA4, right: 0xA5, leftBit: 0x20, rightBit: 0x40)
        if flags.contains(.capsLock) { states[capsLock] = 0x01 }
        return states
    }
}
