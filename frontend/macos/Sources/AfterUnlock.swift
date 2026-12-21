import AppKit
import Carbon

/// The password field of the lock screen takes the ABC keyboard only, and macOS often leaves it selected after unlocking (seen in its log:
/// this input method is activated and 20 ms later deactivated). Selected when the screen was locked: select it again.
final class AfterUnlock {
    static let shared = AfterUnlock()
    var lastUsed = Date.distantPast  // the lock notice may arrive just after the switch

    private var restore = false
    private let ours = Bundle.main.bundleIdentifier ?? ""

    func watch() {
        let center = DistributedNotificationCenter.default()
        center.addObserver(forName: .init("com.apple.screenIsLocked"), object: nil, queue: .main) { [self] _ in
            restore = selected() || Date().timeIntervalSince(lastUsed) < 1
        }
        center.addObserver(forName: .init("com.apple.screenIsUnlocked"), object: nil, queue: .main) { [self] _ in
            guard restore else { return }
            restore = false
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [self] in select() }
        }
    }

    private func selected() -> Bool {
        guard let source = TISCopyCurrentKeyboardInputSource()?.takeRetainedValue(),
              let id = TISGetInputSourceProperty(source, kTISPropertyBundleID) else { return false }
        return Unmanaged<CFString>.fromOpaque(id).takeUnretainedValue() as String == ours
    }

    private func select() {
        guard !selected() else { return }
        let filter = [kTISPropertyBundleID as String: ours] as CFDictionary
        guard let source = (TISCreateInputSourceList(filter, false)?.takeRetainedValue() as? [TISInputSource])?.first else { return }
        let status = TISSelectInputSource(source)
        NSLog("Monkime: selected again after unlocking (%d)", status)
    }
}
