import AppKit
import Foundation

// Run by browsify-setup.sh. The setter uses Apple's supported Launch Services
// path, which may ask the logged-in user to approve a default-browser change.
let bundleID = "to.yumi.Browsify"
let workspace = NSWorkspace.shared

func handlerID(for scheme: String) -> String? {
    guard let url = URL(string: "\(scheme)://example.com"),
          let appURL = workspace.urlForApplication(toOpen: url) else {
        return nil
    }
    return Bundle(url: appURL)?.bundleIdentifier
}

func isDefault() -> Bool {
    handlerID(for: "http") == bundleID && handlerID(for: "https") == bundleID
}

func waitForHandler(_ scheme: String, seconds: TimeInterval) -> Bool {
    let deadline = Date().addingTimeInterval(seconds)
    while Date() < deadline {
        if handlerID(for: scheme) == bundleID { return true }
        _ = RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.1))
    }
    return handlerID(for: scheme) == bundleID
}

func requestDefault(_ appURL: URL, scheme: String) -> Bool {
    var completed = false
    var failure: Error?
    workspace.setDefaultApplication(at: appURL, toOpenURLsWithScheme: scheme) { error in
        DispatchQueue.main.async {
            failure = error
            completed = true
        }
    }

    // A consent dialog can remain unanswered. Bound the wait so post-setup
    // eventually returns with manual instructions instead of hanging forever.
    let deadline = Date().addingTimeInterval(120)
    while !completed && Date() < deadline {
        _ = RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.1))
    }
    guard completed else {
        fputs("Timed out waiting for macOS default-browser consent.\n", stderr)
        return false
    }
    if let failure {
        fputs("macOS did not change the \(scheme) handler: \(failure)\n", stderr)
        return false
    }
    return waitForHandler(scheme, seconds: 3)
}

guard CommandLine.arguments.count == 2,
      ["status", "set"].contains(CommandLine.arguments[1]) else {
    fputs("Usage: browsify-default.swift {status|set}\n", stderr)
    exit(2)
}

guard let appURL = workspace.urlForApplication(withBundleIdentifier: bundleID),
      FileManager.default.fileExists(atPath: appURL.path),
      Bundle(url: appURL)?.bundleIdentifier == bundleID else {
    print("Browsify is not installed or not registered with Launch Services.")
    exit(3)
}

if isDefault() {
    print("Browsify is already the default browser for HTTP and HTTPS.")
    exit(0)
}

if CommandLine.arguments[1] == "status" {
    print("Browsify is installed but is not the default browser for HTTP and HTTPS.")
    exit(4)
}

for scheme in ["http", "https"] {
    if handlerID(for: scheme) == bundleID { continue }
    if !requestDefault(appURL, scheme: scheme) { exit(5) }
}

if isDefault() {
    print("Browsify is now the default browser for HTTP and HTTPS.")
    exit(0)
}

fputs("macOS did not report Browsify as the default browser for both schemes.\n", stderr)
exit(5)
