import AppKit

typealias Message = [String: Any]

/// The engine backend (python -m monkime.pime.server): starts it when it is not running. It ends with this process (--with-parent).
final class Backend {
    static let shared = Backend()
    static var folder = NSHomeDirectory() + "/Library/Application Support/finite-monkime"
    static var command = Bundle.main.object(forInfoDictionaryKey: "MonkimeBackend") as? [String] ?? []

    private let lock = NSLock()
    private var process: Process?
    private var started = Date.distantPast

    func start() {
        lock.lock()
        defer { lock.unlock() }
        guard var program = Self.command.first, process?.isRunning != true, Date().timeIntervalSince(started) > 3 else { return }
        started = Date()
        if !program.hasPrefix("/") { program = (Bundle.main.resourcePath ?? "") + "/" + program }  // the installed app brings its own Python
        let p = Process()
        p.executableURL = URL(fileURLWithPath: program)
        p.arguments = Array(Self.command.dropFirst()) + ["--with-parent"]
        // nothing is written into the app, and nothing outside it is loaded
        p.environment = ProcessInfo.processInfo.environment.merging(["PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"]) { _, new in new }
        p.standardInput = Pipe()  // stays open as long as this process lives
        p.standardOutput = FileHandle.nullDevice
        p.standardError = Self.errorLog() ?? FileHandle.nullDevice
        do {
            try p.run()
            process = p
        } catch {
            NSLog("Monkime: the backend did not start: %@", error.localizedDescription)
        }
    }

    /// What Python prints before its own log is open
    private static func errorLog() -> FileHandle? {
        let folder = NSHomeDirectory() + "/Library/Logs/finite-monkime"
        try? FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
        let path = folder + "/backend-stderr.log"
        FileManager.default.createFile(atPath: path, contents: nil, attributes: [.posixPermissions: 0o600])
        return FileHandle(forWritingAtPath: path)
    }
}

/// One client of the backend: 4-byte length + JSON, one reply per request. Connects in the background; until it is ready, and after an
/// error, `ask` returns nil and the keys go to the program: typing never waits for the backend to load.
final class Connection {
    private(set) var ready = false
    /// On the main thread, each time the connection is ready
    var onReady: (() -> Void)?

    private var fd: Int32 = -1
    private var connecting = false
    private let app: Message

    init(app: Message) { self.app = app }

    deinit { if fd >= 0 { close(fd) } }

    func open() {
        guard !ready, !connecting else { return }
        connecting = true
        let hello = app.merging(["method": "init", "features": [String]()]) { a, _ in a }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var fd: Int32 = -1
            for _ in 0..<60 where fd < 0 {
                fd = Self.connect()
                if fd < 0 {
                    Backend.shared.start()
                    Thread.sleep(forTimeInterval: 0.25)
                }
            }
            var ok = false
            if fd >= 0 {
                Self.setTimeout(fd, seconds: 30)  // the first reply comes when the engine has loaded
                ok = Self.exchange(fd, hello)?["success"] as? Bool ?? false
                Self.setTimeout(fd, seconds: 1)
            }
            DispatchQueue.main.async {
                guard let self else {
                    if fd >= 0 { close(fd) }
                    return
                }
                self.connecting = false
                if ok {
                    self.fd = fd
                    self.ready = true
                    self.onReady?()
                } else if fd >= 0 {
                    close(fd)
                }
            }
        }
    }

    func ask(_ method: String, _ message: Message = [:]) -> Message? {
        guard ready else {
            open()
            return nil
        }
        let request = message.merging(app) { a, _ in a }.merging(["method": method]) { _, b in b }
        if let reply = Self.exchange(fd, request) { return reply }
        NSLog("Monkime: lost the backend at %@", method)
        close(fd)
        fd = -1
        ready = false
        open()
        return nil
    }

    // MARK: socket

    private static func connect() -> Int32 {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return -1 }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let path = Array((Backend.folder + "/engine.sock").utf8CString)
        guard path.count <= MemoryLayout.size(ofValue: address.sun_path) else {
            close(fd)
            return -1
        }
        withUnsafeMutableBytes(of: &address.sun_path) { to in path.withUnsafeBytes { to.copyMemory(from: $0) } }
        let result = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        if result == 0 { return fd }
        close(fd)
        return -1
    }

    private static func setTimeout(_ fd: Int32, seconds: Int) {
        var t = timeval(tv_sec: seconds, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &t, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &t, socklen_t(MemoryLayout<timeval>.size))
    }

    private static func exchange(_ fd: Int32, _ message: Message) -> Message? {
        guard let body = try? JSONSerialization.data(withJSONObject: message) else { return nil }
        var data = withUnsafeBytes(of: UInt32(body.count).littleEndian) { Data($0) }
        data.append(body)
        let sent = data.withUnsafeBytes { bytes -> Bool in
            var at = 0
            while at < bytes.count {
                let n = send(fd, bytes.baseAddress! + at, bytes.count - at, 0)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { return false }
                at += n
            }
            return true
        }
        guard sent, let head = receive(fd, 4) else { return nil }
        let size = head.enumerated().reduce(0) { $0 | Int($1.element) << (8 * $1.offset) }
        guard size <= 16 << 20, let reply = receive(fd, size) else { return nil }
        return (try? JSONSerialization.jsonObject(with: reply)) as? Message
    }

    private static func receive(_ fd: Int32, _ count: Int) -> Data? {
        var data = Data(count: count)
        let ok = data.withUnsafeMutableBytes { bytes -> Bool in
            var at = 0
            while at < count {
                let n = recv(fd, bytes.baseAddress! + at, count - at, 0)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { return false }
                at += n
            }
            return true
        }
        return ok ? data : nil
    }
}
