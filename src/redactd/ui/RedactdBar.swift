// redactd's menu bar app. Shows what the guard has redacted, and tells you when it redacts something new.
// It talks to the running guard over a Unix socket that only you can open. Secret values are fetched one at a time,
// only when you press Reveal, and are never written to disk by this app.
import AppKit
import SwiftUI
import UserNotifications

struct Event: Identifiable, Equatable {
    let id: Int
    let ts: Double
    let kind: String      // text | screenshot | screenshot_withheld
    let command: String
    let context: String   // the line the value was on, with the value blocked out
    let preview: String
    let length: Int
    var tool = ""         // the tool the agent called, e.g. Read
    var path = ""         // the file that tool was asked for, if any
    var cwd = ""          // the folder the agent was working in, if the request said
    var line = 0          // line of the tool's output the value was on
    var lines = 0
    var sent = false      // the user chose to send it as it is
    var said = ""         // what the agent wrote just before the call
    var purpose = ""      // the call's own description
    var asked = ""        // the user's latest message
    var what = ""         // secret, or the kind of personal data: card number, email address ...
    var placeholder = ""  // what the agent was given in its place, e.g. [EMAIL_1]
    var value = ""        // in a question only, and only for personal data: the value itself

    static func from(_ m: [String: Any], id: Int) -> Event {
        var e = Event(id: id, ts: m["ts"] as? Double ?? 0, kind: m["kind"] as? String ?? "text",
                      command: m["command"] as? String ?? "", context: m["where"] as? String ?? "",
                      preview: m["preview"] as? String ?? "", length: m["length"] as? Int ?? 0)
        e.tool = m["tool"] as? String ?? ""; e.path = m["path"] as? String ?? ""; e.cwd = m["cwd"] as? String ?? ""
        e.line = m["line"] as? Int ?? 0; e.lines = m["lines"] as? Int ?? 0
        e.sent = m["status"] as? String == "sent"
        e.what = m["what"] as? String ?? ""; e.placeholder = m["placeholder"] as? String ?? ""
        e.value = m["value"] as? String ?? ""
        e.said = m["said"] as? String ?? ""; e.purpose = m["purpose"] as? String ?? ""; e.asked = m["asked"] as? String ?? ""
        return e
    }

    var title: String {
        switch kind {
        case "screenshot": return "Screenshot" + (tool.isEmpty ? "" : " · " + tool)
        case "screenshot_withheld": return "Screenshot withheld" + (tool.isEmpty ? "" : " · " + tool)
        default:
            if !command.isEmpty { return command }
            if !path.isEmpty { return (tool.isEmpty ? "" : tool + " ") + (path as NSString).lastPathComponent }
            return tool.isEmpty ? "Tool output" : tool
        }
    }

    /// Where it came from: the file's full path, or the folder a command ran in, and the line of the output.
    var place: String {
        var parts: [String] = []
        let home = NSHomeDirectory()
        let short = { (p: String) in p.hasPrefix(home) ? "~" + p.dropFirst(home.count) : p }
        if !path.isEmpty { parts.append(short(path)) }
        if !cwd.isEmpty && !path.hasPrefix("/") { parts.append("in " + short(cwd)) }
        if line > 0 { parts.append(lines > 1 ? "line \(line) of \(lines)" : "line \(line)") }
        return parts.joined(separator: " · ")
    }

    var personal: Bool { !what.isEmpty && what != "secret" }
    /// "email address → [EMAIL_1]" for personal data; empty for a secret.
    var swap: String { personal ? what + (placeholder.isEmpty ? "" : " → " + placeholder) : "" }
}

final class Store: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    @Published var events: [Event] = []          // newest first
    @Published var unseen = 0
    @Published var connected = false
    @Published var revealed: [Int: String] = [:]
    @Published var open: Int? = nil
    @Published var asks: [Ask] = []              // questions from the guard, oldest first
    @Published var globalOn = false              // every Claude Code session is guarded (redactd global on)
    @Published var globalBusy = false
    @Published var globalError = ""
    @Published var modes: [String: String] = [:] // each kind's setting: always, ask or off
    @Published var kinds: [(key: String, name: String)] = []
    @Published var asking = true                 // the guard was started with asking on
    @Published var showSettings = false
    var home: String { (path as NSString).deletingLastPathComponent }

    /// The order the kinds are listed in; the guard sends their names.
    static let order = ["secret", "card", "id", "iban", "email", "phone", "name", "address", "dob"]

    func setMode(_ kind: String, _ mode: String) {
        modes[kind] = mode
        send(["set": kind, "mode": mode])
    }
    func refreshSettings() { send(["settings": true]) }

    func refreshGlobal() {
        let on = FileManager.default.fileExists(atPath: home + "/global.json")
        if on != globalOn { globalOn = on }
    }

    /// Turn global protection on or off by running `redactd global on|off`, the same as in a terminal.
    func setGlobal(_ on: Bool, done: ((Bool) -> Void)? = nil) {
        guard !globalBusy else { return }
        globalBusy = true; globalError = ""
        let home = self.home
        DispatchQueue.global().async {
            var message = "", ok = false
            if let data = FileManager.default.contents(atPath: home + "/cli.json"),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let command = obj["command"] as? [String], let first = command.first {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: first)
                p.arguments = Array(command.dropFirst()) + ["global", on ? "on" : "off"]
                var env = ProcessInfo.processInfo.environment
                for (k, v) in obj["env"] as? [String: String] ?? [:] { env[k] = v }
                p.environment = env
                let pipe = Pipe()
                p.standardOutput = pipe; p.standardError = pipe
                do {
                    try p.run()
                    let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
                    p.waitUntilExit()
                    ok = p.terminationStatus == 0
                    if !ok { message = out.split(separator: "\n").last.map(String.init) ?? "redactd global failed" }
                } catch { message = error.localizedDescription }
            } else {
                message = "Run `redactd setup` again to use this switch."
            }
            DispatchQueue.main.async {
                self.globalBusy = false; self.globalError = message
                self.refreshGlobal()
                done?(ok)
            }
        }
    }
    private var handle: FileHandle?
    private var burst: [Event] = []   // redactions that arrived together get one notice
    private let path: String

    override init() {
        let args = CommandLine.arguments
        if args.count > 1 && !args[1].hasPrefix("--") {
            path = args[1]
        } else if let home = ProcessInfo.processInfo.environment["REDACTD_HOME"] {
            path = home + "/ui.sock"
        } else {
            path = NSHomeDirectory() + "/Library/Application Support/redactd/ui.sock"
        }
        super.init()
        refreshGlobal()
        Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.refreshGlobal() }
        if Bundle.main.bundleIdentifier != nil {
            let center = UNUserNotificationCenter.current()
            center.delegate = self
            center.requestAuthorization(options: [.alert]) { _, _ in }
        }
        Thread.detachNewThread { [self] in
            while true {
                listen()
                DispatchQueue.main.async { self.connected = false; self.handle = nil; self.asks = []; AskWindow.update(self) }
                Thread.sleep(forTimeInterval: 2)
            }
        }
    }

    private func listen() {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { close(fd); return }
        withUnsafeMutableBytes(of: &addr.sun_path) { $0.copyBytes(from: bytes) }
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard ok == 0 else { close(fd); return }
        let h = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        DispatchQueue.main.async {
            self.handle = h; self.connected = true; self.events = []; self.revealed = [:]
            self.send(["app": true])   // this client can show the guard's questions
        }
        var buffer = Data()
        while true {
            let chunk = h.availableData
            if chunk.isEmpty { break }
            buffer.append(chunk)
            while let nl = buffer.firstIndex(of: 10) {
                let line = buffer.subdata(in: buffer.startIndex..<nl)
                buffer.removeSubrange(buffer.startIndex...nl)
                if let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any] {
                    DispatchQueue.main.async { self.receive(obj) }
                }
            }
        }
    }

    private func receive(_ m: [String: Any]) {
        switch m["type"] as? String {
        case "event":
            guard let id = m["id"] as? Int else { return }
            let e = Event.from(m, id: id)
            events.insert(e, at: 0)
            if m["backlog"] as? Bool != true && !e.sent {
                unseen += 1
                burst.append(e)
                if burst.count == 1 {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { self.notify(self.burst); self.burst = [] }
                }
            }
        case "value":
            if let id = m["id"] as? Int, let v = m["value"] as? String {
                revealed[id] = v
                DispatchQueue.main.asyncAfter(deadline: .now() + 30) { self.revealed[id] = nil }
            }
        case "ask":
            guard let id = m["ask"] as? Int, let items = m["items"] as? [[String: Any]], !asks.contains(where: { $0.id == id }) else { return }
            asks.append(Ask(id: id, deadline: m["deadline"] as? Double ?? Date().timeIntervalSince1970 + 60,
                            items: items.enumerated().map { Event.from($1, id: $0) }))
            AskWindow.update(self)
        case "ask_done":
            asks.removeAll { $0.id == m["ask"] as? Int }
            AskWindow.update(self)
        case "hello":
            asking = m["ask"] as? Bool ?? true
        case "settings":
            modes = m["modes"] as? [String: String] ?? [:]
            let names = m["names"] as? [String: String] ?? [:]
            kinds = Store.order.filter { names[$0] != nil }.map { (key: $0, name: names[$0]!) }
        case "cleared":
            events = []; revealed = [:]; unseen = 0
        default:
            break
        }
    }

    private func send(_ obj: [String: Any]) {
        guard let h = handle, var data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        data.append(10)
        try? h.write(contentsOf: data)
    }

    func reveal(_ id: Int) { send(["reveal": id]) }
    func answer(_ ask: Int, allow: Bool) {
        send(["answer": ask, "allow": allow])
        asks.removeAll { $0.id == ask }
        AskWindow.update(self)
    }
    func clear() { send(["clear": true]) }

    private func notify(_ batch: [Event]) {
        guard Bundle.main.bundleIdentifier != nil, let e = batch.first else { return }
        let c = UNMutableNotificationContent()
        let source = e.command.isEmpty ? "a tool output" : "the output of \(e.command.prefix(80))"
        if batch.count > 1 {
            c.title = batch.contains { $0.personal } ? "redactd hid \(batch.count) values" : "redactd hid \(batch.count) secrets"
            c.body = "Before they were sent to the model provider. Open the shield in the menu bar to see them."
        } else if e.kind == "screenshot" {
            c.title = "redactd painted over a secret"
            c.body = "A line of text in a screenshot was hidden before it was sent."
        } else if e.kind == "screenshot_withheld" {
            c.title = "redactd withheld a screenshot"
            c.body = "It could not be checked, so it was not sent."
        } else {
            c.title = e.personal ? "redactd replaced \(["a", "e", "i", "o", "u"].contains(e.what.prefix(1)) ? "an" : "a") \(e.what)" : "redactd hid a secret"
            c.body = "In \(source), \(e.length) characters. Open the shield in the menu bar to see it."
        }
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "redactd-\(e.id)-\(Int(e.ts))", content: c, trigger: nil))
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner])
    }
}

/// A small text button in the accent colour.
struct Link: View {
    let title: String
    let action: () -> Void
    init(_ title: String, action: @escaping () -> Void) { self.title = title; self.action = action }
    var body: some View {
        Text(title).font(.system(size: 11)).foregroundStyle(Color.accentColor)
            .contentShape(Rectangle()).onTapGesture(perform: action)
            .accessibilityAddTraits(.isButton)
    }
}

struct Row: View {
    let e: Event
    @ObservedObject var store: Store

    var body: some View {
        let isOpen = store.open == e.id
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                if e.sent {
                    Text("SENT").font(.system(size: 9, weight: .semibold)).foregroundStyle(.orange)
                        .padding(.horizontal, 4).padding(.vertical, 1)
                        .overlay(RoundedRectangle(cornerRadius: 3).stroke(Color.orange.opacity(0.6)))
                }
                Text(e.title)
                    .font(e.kind == "text" && !e.command.isEmpty ? .system(size: 12, weight: .medium, design: .monospaced) : .system(size: 12, weight: .medium))
                    .lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 8)
                Text(Date(timeIntervalSince1970: e.ts), style: .relative).font(.system(size: 10)).foregroundStyle(.secondary)
            }
            Text(e.context).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                .lineLimit(isOpen ? 6 : 1).truncationMode(.tail)
            if !e.swap.isEmpty {
                Text(e.swap).font(.system(size: 10, weight: .medium)).foregroundStyle(.secondary).lineLimit(1)
            }
            if !e.place.isEmpty {
                Text(e.place).font(.system(size: 10)).foregroundStyle(.tertiary)
                    .lineLimit(isOpen ? 4 : 1).truncationMode(.head).textSelection(.enabled)
            }
            if isOpen && e.length > 0 {
                if let value = store.revealed[e.id] {
                    Text(value).font(.system(size: 11, design: .monospaced)).textSelection(.enabled)
                        .padding(6).frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: 5).fill(Color.primary.opacity(0.06)))
                    HStack(spacing: 12) {
                        Link("Copy") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(value, forType: .string)
                        }
                        Link("Hide") { store.revealed[e.id] = nil }
                        Spacer()
                        Text("hides itself after 30 s").font(.system(size: 10)).foregroundStyle(.tertiary)
                    }
                } else {
                    HStack(spacing: 12) {
                        Text("\(e.preview) · \(e.length) characters").font(.system(size: 11, design: .monospaced))
                        Spacer()
                        Link("Reveal") { store.reveal(e.id) }
                    }
                }
            }
        }
        .padding(.vertical, 7).padding(.horizontal, 12)
        .contentShape(Rectangle())
        .onTapGesture { store.open = isOpen ? nil : e.id }
    }
}

/// An on/off switch drawn by hand, so it looks the same in the panel and in a picture of it.
struct Switch: View {
    let on: Bool
    let busy: Bool
    let action: () -> Void
    var body: some View {
        ZStack(alignment: on ? .trailing : .leading) {
            Capsule().fill(on ? Color.green : Color.primary.opacity(0.2)).frame(width: 34, height: 20)
            Circle().fill(Color.white).frame(width: 16, height: 16).padding(2).shadow(radius: 0.5)
        }
        .opacity(busy ? 0.5 : 1)
        .contentShape(Rectangle()).onTapGesture(perform: action)
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel("Guard every Claude Code session").accessibilityValue(on ? "on" : "off")
    }
}

/// One kind's setting: a row of choices with the current one filled in.
struct ModeRow: View {
    let kind: String
    let name: String
    @ObservedObject var store: Store

    private let choices = [(mode: "always", title: "Redact all"), (mode: "ask", title: "Ask"), (mode: "off", title: "Allow all")]

    var body: some View {
        let current = store.modes[kind] ?? ""
        HStack(spacing: 6) {
            Text(name.prefix(1).uppercased() + name.dropFirst()).font(.system(size: 11)).lineLimit(1).truncationMode(.tail)
            Spacer(minLength: 4)
            HStack(spacing: 0) {
                ForEach(choices, id: \.mode) { c in
                    let on = c.mode == current
                    Text(c.title).font(.system(size: 10, weight: on ? .semibold : .regular))
                        .lineLimit(1).fixedSize()
                        .foregroundStyle(on ? Color.white : Color.primary)
                        .padding(.horizontal, 7).padding(.vertical, 3)
                        .background(RoundedRectangle(cornerRadius: 4).fill(on ? (c.mode == "off" ? Color.orange : Color.accentColor) : Color.clear))
                        .contentShape(Rectangle()).onTapGesture { store.setMode(kind, c.mode) }
                        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
                        .accessibilityLabel("\(name): \(c.title)")
                }
            }
            .padding(1).background(RoundedRectangle(cornerRadius: 5).fill(Color.primary.opacity(0.07)))
        }
    }
}

/// Every kind's setting, folded away until asked for.
struct SettingsView: View {
    @ObservedObject var store: Store

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text("What to redact").font(.system(size: 12))
                Spacer()
                Image(systemName: store.showSettings ? "chevron.up" : "chevron.down").font(.system(size: 9)).foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
            .onTapGesture { store.showSettings.toggle(); if store.showSettings { store.refreshSettings() } }
            .accessibilityAddTraits(.isButton)
            if store.showSettings {
                if store.kinds.isEmpty {
                    Text(store.connected ? "This guard is older than the app. Restart it to change settings here."
                                         : "Settings show when the guard is running.")
                        .font(.system(size: 10)).foregroundStyle(.secondary)
                } else {
                    ForEach(store.kinds, id: \.key) { k in ModeRow(kind: k.key, name: k.name, store: store) }
                    Text(store.asking ? "No answer to a question means redact." : "Asking is off for this guard, so Ask redacts.")
                        .font(.system(size: 10)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    if store.modes["secret"] == "off" {
                        Text("Secrets are being sent to the model provider as they are.")
                            .font(.system(size: 10, weight: .medium)).foregroundStyle(.orange)
                    }
                    Text("Applies to new tool output. Output already checked keeps its earlier result.")
                        .font(.system(size: 10)).foregroundStyle(.tertiary).fixedSize(horizontal: false, vertical: true)
                }
            }
        }.padding(.horizontal, 12).padding(.vertical, 8)
    }
}

/// A question from the guard: it is holding a request until the user chooses.
struct Ask: Identifiable, Equatable {
    let id: Int
    let deadline: Double
    let items: [Event]

    private static func name(_ e: Event) -> String { e.personal ? e.what : "secret" }
    static func plural(_ k: String, _ n: Int) -> String {
        n == 1 ? k : k == "date of birth" ? "dates of birth" : k + (k.hasSuffix("s") ? "es" : "s")
    }

    /// What was found, one group per kind and one row per different value.
    var groups: [(kind: String, rows: [AskRow])] {
        var order: [String] = [], rows: [String: [AskRow]] = [:]
        for e in items {
            let k = Ask.name(e)
            if rows[k] == nil { order.append(k); rows[k] = [] }
            if !e.value.isEmpty, let i = rows[k]!.firstIndex(where: { $0.text == e.value }) { rows[k]![i].times += 1; continue }
            rows[k]!.append(AskRow(id: e.id, text: e.value.isEmpty ? "starts \(e.preview) · \(e.length) characters" : e.value,
                                   detail: e.value.isEmpty ? e.context : "", times: 1))
        }
        return order.map { (kind: $0, rows: rows[$0]!) }
    }

    /// The commands or files the values came from, each once.
    var sources: [String] {
        var seen = Set<String>()
        return items.map { $0.title + ($0.path.isEmpty || !$0.command.isEmpty ? "" : "  " + $0.place) }.filter { seen.insert($0).inserted }
    }

    /// "Send this secret to the model?", "Send 6 email addresses and 6 phone numbers to the model?"
    var question: String {
        let found = groups   // different values, so the headline agrees with the list under it
        let kinds = found.map { $0.kind }
        let counts = Dictionary(uniqueKeysWithValues: found.map { ($0.kind, $0.rows.count) })
        if items.count == 1, let k = kinds.first { return "Send this \(k) to the model?" }
        let parts = kinds.map { k in "\(counts[k]!) \(Ask.plural(k, counts[k]!))" }
        let list = parts.count > 1 ? parts.dropLast().joined(separator: ", ") + " and " + parts.last! : parts[0]
        return "Send \(list) to the model?"
    }

    /// One of each kind first, so the few lines shown cover everything that was found.
    var shown: [Event] {
        var seen = Set<String>()
        let firsts = items.filter { seen.insert(Ask.name($0)).inserted }
        return firsts + items.filter { e in !firsts.contains { $0.id == e.id } }
    }
}

struct AskRow: Identifiable {
    let id: Int
    let text: String     // the value, or for a secret how it starts and how long it is
    let detail: String   // for a secret: the line it was on, with the secret blocked out
    var times: Int
}

struct PillButton: View {
    let title: String
    let strong: Bool
    let action: () -> Void
    var body: some View {
        Text(title).font(.system(size: 12, weight: strong ? .semibold : .regular))
            .foregroundStyle(strong ? Color.white : Color.primary)
            .padding(.horizontal, 14).padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 6).fill(strong ? Color.accentColor : Color.primary.opacity(0.08)))
            .contentShape(Rectangle()).onTapGesture(perform: action)
            .accessibilityAddTraits(.isButton)
    }
}

/// The question itself: what the agent is doing, where the secret is, and the two choices.
struct AskView: View {
    @ObservedObject var store: Store
    var still = false   // for a picture: no scrolling

    private func label(_ name: String, _ text: String, mono: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(name.uppercased()).font(.system(size: 9, weight: .semibold)).foregroundStyle(.tertiary)
            Text(text).font(.system(size: 12, design: mono ? .monospaced : .default)).lineLimit(4)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    var body: some View {
        if let ask = store.asks.first, let first = ask.items.first {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 6) {
                    Image(systemName: "lock.shield")
                    Text(ask.question).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                        .font(.system(size: 13, weight: .semibold))
                    Spacer()
                    TimelineView(.periodic(from: .now, by: 1)) { t in
                        Text("redacts in \(max(0, Int(ask.deadline - t.date.timeIntervalSince1970))) s")
                            .font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
                    }
                }
                if !first.asked.isEmpty { label("You asked", first.asked) }
                if !first.said.isEmpty || !first.purpose.isEmpty {
                    label("The agent says", first.said.isEmpty ? first.purpose : first.said)
                }
                let sources = ask.sources
                label("From", sources.prefix(2).joined(separator: "\n") + (sources.count > 2 ? "\nand \(sources.count - 2) more" : ""), mono: true)
                let groups = ask.groups
                let count = groups.reduce(0) { $0 + $1.rows.count }
                let list = VStack(alignment: .leading, spacing: 10) {
                    ForEach(groups, id: \.kind) { g in
                        VStack(alignment: .leading, spacing: 4) {
                            Text("\(g.rows.count) \(Ask.plural(g.kind, g.rows.count))".uppercased())
                                .font(.system(size: 9, weight: .semibold)).foregroundStyle(.secondary)
                            ForEach(still ? Array(g.rows.prefix(12)) : g.rows) { r in
                                VStack(alignment: .leading, spacing: 1) {
                                    HStack(spacing: 6) {
                                        Text(r.text).font(.system(size: 12, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                                        Spacer(minLength: 4)
                                        if r.times > 1 { Text("×\(r.times)").font(.system(size: 10)).foregroundStyle(.tertiary) }
                                    }
                                    if !r.detail.isEmpty {
                                        Text(r.detail).font(.system(size: 10, design: .monospaced)).foregroundStyle(.secondary).lineLimit(2)
                                    }
                                }
                            }
                            if still && g.rows.count > 12 {
                                Text("and \(g.rows.count - 12) more").font(.system(size: 10)).foregroundStyle(.tertiary)
                            }
                        }
                    }
                }.padding(8).frame(maxWidth: .infinity, alignment: .leading)
                // Short lists are laid out directly; long ones scroll at a fixed height.
                Group {
                    if still || count <= 10 { list } else { ScrollView { list }.frame(height: 260) }
                }
                .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.05)))
                if count > 10 && !still {
                    Text("\(count) values · scroll to see them all").font(.system(size: 10)).foregroundStyle(.tertiary)
                }
                HStack(spacing: 8) {
                    if store.asks.count > 1 {
                        Text("\(store.asks.count - 1) more waiting").font(.system(size: 10)).foregroundStyle(.tertiary)
                    }
                    Spacer()
                    PillButton(title: "Send as is", strong: false) { store.answer(ask.id, allow: true) }
                    PillButton(title: "Redact", strong: true) { store.answer(ask.id, allow: false) }
                }
            }
            .padding(14).frame(width: 420)
        }
    }
}

/// A small floating window for the question, top right of the screen. It does not take the keyboard,
/// so a key pressed while you type somewhere else can never send a secret.
enum AskWindow {
    static var panel: NSPanel?

    static func update(_ store: Store) {
        guard Bundle.main.bundleIdentifier != nil, !CommandLine.arguments.contains("--snapshot") else { return }
        guard !store.asks.isEmpty else { panel?.orderOut(nil); return }
        if panel == nil {
            let p = NSPanel(contentRect: .zero, styleMask: [.titled, .nonactivatingPanel, .fullSizeContentView], backing: .buffered, defer: false)
            p.titleVisibility = .hidden
            p.titlebarAppearsTransparent = true
            p.isFloatingPanel = true
            p.level = .floating
            p.hidesOnDeactivate = false
            p.isMovableByWindowBackground = true
            p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            p.contentView = NSHostingView(rootView: AskView(store: store))
            panel = p
        }
        DispatchQueue.main.async {
            guard let p = panel, let view = p.contentView, let screen = NSScreen.main else { return }
            let size = view.fittingSize
            let area = screen.visibleFrame
            p.setFrame(NSRect(x: area.maxX - size.width - 16, y: area.maxY - size.height - 16, width: size.width, height: size.height), display: true)
            p.orderFrontRegardless()
        }
    }
}

struct Panel: View {
    @ObservedObject var store: Store
    var still = false   // for a picture of the panel: no scrolling, newest rows only

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "lock.shield")
                Text("redactd").font(.system(size: 13, weight: .semibold))
                Spacer()
                Circle().fill(store.connected ? Color.green : Color.secondary.opacity(0.5)).frame(width: 7, height: 7)
                Text(store.connected ? "guarding" : "not running").font(.system(size: 11)).foregroundStyle(.secondary)
            }.padding(.horizontal, 12).padding(.vertical, 10)
            Divider()
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Guard every Claude Code session").font(.system(size: 12))
                    Text(store.globalBusy ? (store.globalOn ? "Turning off…" : "Turning on, loading the model…")
                         : !store.globalError.isEmpty ? store.globalError
                         : store.globalOn ? "On. The guard also starts when you log in."
                         : "Off. Only agents started with redactd run are guarded.")
                        .font(.system(size: 10)).foregroundStyle(store.globalError.isEmpty || store.globalBusy ? Color.secondary : Color.orange)
                        .lineLimit(3).fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                Switch(on: store.globalOn, busy: store.globalBusy) { store.setGlobal(!store.globalOn) }
            }.padding(.horizontal, 12).padding(.vertical, 8)
            Divider()
            SettingsView(store: store)
            Divider()
            if store.events.isEmpty {
                Text(store.connected ? "Nothing redacted yet." : "Start it with `redactd run claude`.")
                    .font(.system(size: 12)).foregroundStyle(.secondary).padding(.vertical, 28)
            } else {
                let rows = VStack(spacing: 0) {
                    ForEach(still ? Array(store.events.prefix(6)) : store.events) { e in
                        Row(e: e, store: store)
                        Divider().padding(.leading, 12)
                    }
                }
                // A scroll view has no height of its own, so in the menu bar window it collapsed to nothing:
                // short lists are laid out directly, long ones scroll at a fixed height.
                if still || store.events.count <= 6 { rows } else { ScrollView { rows }.frame(height: 420) }
            }
            Divider()
            HStack {
                Text(store.events.isEmpty ? "" : "\(store.events.filter { !$0.sent }.count) hidden · kept in memory only").font(.system(size: 10)).foregroundStyle(.tertiary)
                Spacer()
                if !store.events.isEmpty { Link("Clear") { store.clear() }.padding(.trailing, 8) }
                Link("Quit") { NSApplication.shared.terminate(nil) }
            }.padding(.horizontal, 12).padding(.vertical, 8)
        }
        .frame(width: 380)
        .onAppear { store.unseen = 0 }
    }
}

struct RedactdBar: App {
    @StateObject private var store = Store()

    var body: some Scene {
        MenuBarExtra {
            Panel(store: store)
        } label: {
            HStack(spacing: 3) {
                Image(systemName: store.unseen > 0 ? "lock.shield.fill" : "lock.shield")
                if store.unseen > 0 { Text("\(store.unseen)") }
            }
        }
        .menuBarExtraStyle(.window)
    }
}

@main
enum Entry {
    /// `redactd-bar SOCKET --snapshot OUT.png` writes a picture of the panel and exits (used for the README and for checks).
    static func main() {
        let args = CommandLine.arguments
        if args.contains("--notify-status") {   // has the user allowed this app to show notifications?
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                let names: [UNAuthorizationStatus: String] = [.authorized: "allowed", .denied: "turned off", .notDetermined: "not asked yet", .provisional: "allowed"]
                print(names[settings.authorizationStatus] ?? "unknown")
                exit(0)
            }
            RunLoop.main.run(until: Date().addingTimeInterval(5))
            exit(1)
        }
        if let g = args.firstIndex(of: "--set-global"), g + 1 < args.count {   // what the switch does, from a terminal
            let app = NSApplication.shared
            let store = Store()
            store.setGlobal(args[g + 1] == "on") { ok in
                print(ok ? "global protection is \(store.globalOn ? "on" : "off")" : "failed: \(store.globalError)")
                exit(ok ? 0 : 1)
            }
            app.run()
        }
        guard let i = args.firstIndex(of: "--snapshot"), i + 1 < args.count else {
            RedactdBar.main()
            return
        }
        let app = NSApplication.shared
        let store = Store()
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
            if args.contains("--settings") { store.showSettings = true }
            if args.contains("--reveal"), let first = store.events.first {
                store.open = first.id
                store.reveal(first.id)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                let scheme: ColorScheme = args.contains("--dark") ? .dark : .light
                let view = args.contains("--question")
                    ? AnyView(AskView(store: store, still: true).background(Color(nsColor: .windowBackgroundColor)).environment(\.colorScheme, scheme))
                    : AnyView(Panel(store: store, still: true).background(Color(nsColor: .windowBackgroundColor)).environment(\.colorScheme, scheme))
                let renderer = ImageRenderer(content: view)
                renderer.scale = 2
                if let image = renderer.nsImage, let tiff = image.tiffRepresentation,
                   let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: args[i + 1]))
                }
                exit(0)
            }
        }
        app.run()
    }
}
