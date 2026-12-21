import AppKit
import Carbon
import InputMethodKit

if CommandLine.arguments.contains("--register") {
    exit(TISRegisterInputSource(Bundle.main.bundleURL as CFURL) == noErr ? 0 : 1)
}

let server = IMKServer(name: Bundle.main.infoDictionary?["InputMethodConnectionName"] as? String, bundleIdentifier: Bundle.main.bundleIdentifier)
NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didTerminateApplicationNotification, object: nil, queue: .main) { note in
    if let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication { InputController.forget(app) }
}
AfterUnlock.shared.watch()
Backend.shared.start()
NSApplication.shared.run()
