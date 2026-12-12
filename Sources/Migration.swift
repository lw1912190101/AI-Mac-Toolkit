import AppKit
import Darwin
import Foundation
import SwiftUI
import UniformTypeIdentifiers

private typealias ViewState<Value> = SwiftUI.State<Value>

private let migrationGreen = Color(red: 21 / 255, green: 89 / 255, blue: 68 / 255)
private let migrationAccent = Color(nsColor: NSColor(name: nil) { appearance in
    if appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua {
        return NSColor(srgbRed: 104 / 255, green: 203 / 255, blue: 160 / 255, alpha: 1)
    }
    return NSColor(srgbRed: 21 / 255, green: 89 / 255, blue: 68 / 255, alpha: 1)
})

private enum Page: String, CaseIterable, Identifiable {
    case backup = "创建备份"
    case verify = "核验备份"
    case restore = "恢复数据"
    case history = "恢复管理"

    var id: Self { self }
    var symbol: String {
        switch self {
        case .backup: return "externaldrive.badge.plus"
        case .verify: return "checkmark.shield"
        case .restore: return "arrow.down.to.line"
        case .history: return "clock.arrow.circlepath"
        }
    }
    var description: String {
        switch self {
        case .backup: return "在旧 Mac 上，把应用、本机数据和项目保存到加密磁盘映像。"
        case .verify: return "逐文件检查备份内容。将映像复制到新 Mac 后，也可以在这里复核。"
        case .restore: return "在新 Mac 上选择映像，核对项目及目标路径，然后恢复。"
        case .history: return "查看迁移验收报告、核对聊天和附件，或处理本机的恢复事务。"
        }
    }
}

private struct Notice: Identifiable {
    let id = UUID()
    var title: String
    var detail: String
    var isError = false
}

private struct PasswordPrompt: Identifiable {
    enum Operation { case backup, verify, preview }
    let id = UUID()
    let operation: Operation
    let file: URL
}

private struct RestorePlan: Identifiable {
    let id = UUID()
    let filename: String
    let summary: String
    let input: FileHandle
}

private struct AcceptanceCount: Decodable {
    let app: String
    let label: String
    let source, image, target: Int?
}

private struct AcceptanceReport: Identifiable, Decodable {
    let id, status: String
    let created: TimeInterval
    let source, image, target, saved: TimeInterval?
    let rows: [AcceptanceCount]
    let notes: [String]
    let editable: Bool
    let checks: [String: String]
    let samples: [String: String]
    let revision: Int
}

private func backendResult(_ data: Data) -> [String: Any]? {
    (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
}

private func displayText(_ object: Any?) -> String {
    if let text = object as? String { return text }
    guard let object = object, JSONSerialization.isValidJSONObject(object),
          let data = try? JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys]) else { return "" }
    return String(decoding: data, as: UTF8.self)
}

@MainActor
private final class Migration: ObservableObject {
    @Published var page = Page.backup
    @Published var busy = false
    @Published var taskLabel = ""
    @Published var logs = [String]()
    @Published var projects = [URL]()
    @Published private(set) var projectCandidates = [String]()
    @Published var scanSummary = ""
    @Published var historySummary = ""
    @Published private(set) var reports = [AcceptanceReport]()
    @Published var notices = [Page: Notice]()
    @Published var passwordPrompt: PasswordPrompt?
    @Published var plan: RestorePlan?
    @Published var quickRestore = true
    @Published var managementAction: String?
    private var activity: NSObjectProtocol?

    func scan() {
        run("scan", title: "扫描本机数据") { [weak self] ok, summary in
            guard let self = self else { return }
            if ok { self.scanSummary = summary }
            else { self.notices[.backup] = Notice(title: "扫描未完成", detail: summary, isError: true) }
        }
    }

    func status() {
        run("status", title: "读取本机恢复记录") { [weak self] ok, summary in
            if ok { self?.historySummary = summary }
            else { self?.notices[.history] = Notice(title: "无法读取记录", detail: summary, isError: true) }
        }
    }

    func saveChecks(_ report: AcceptanceReport, _ checks: [String: String]) {
        let args: [String: Any] = ["transaction_id": report.id, "revision": report.revision, "checks": checks]
        run("save_acceptance", title: "保存人工验收记录", args: args) { [weak self] ok, summary in
            if ok { self?.historySummary = summary }
            self?.notices[.history] = Notice(title: ok ? "验收结果已保存" : "无法保存验收结果",
                detail: ok ? "手动检查结果已保存到这台 Mac 的恢复记录。" : summary, isError: !ok)
        }
    }

    func selectProjects() {
        let picker = NSOpenPanel()
        picker.title = "添加需要一起迁移的其他项目"
        picker.prompt = "添加文件夹"
        picker.canChooseDirectories = true
        picker.canChooseFiles = false
        picker.allowsMultipleSelection = true
        if picker.runModal() == .OK {
            addProjects(picker.urls)
        }
    }

    func addProjects(_ folders: [URL]) {
        let prior = Set(projects.map { $0.standardizedFileURL.path })
        var known = prior
        for folder in folders {
            let url = folder.standardizedFileURL
            if known.insert(url.path).inserted { projects.append(url) }
        }
        if known != prior { scan() }
    }

    func chooseBackup() {
        let picker = NSSavePanel()
        picker.title = "保存加密备份"
        picker.prompt = "选择位置"
        picker.canCreateDirectories = true
        picker.isExtensionHidden = false
        if let type = UTType(filenameExtension: "sparseimage") { picker.allowedContentTypes = [type] }
        let date = DateFormatter()
        date.dateFormat = "yyyyMMdd-HHmmss"
        picker.nameFieldStringValue = "Codex-Antigravity-" + date.string(from: Date()) + ".sparseimage"
        if picker.runModal() == .OK, var file = picker.url {
            if file.pathExtension.isEmpty { file.appendPathExtension("sparseimage") }
            if FileManager.default.fileExists(atPath: file.path) {
                notices[.backup] = Notice(title: "该文件已存在", detail: "请选择新的备份名称，已有映像会保留。", isError: true)
                return
            }
            passwordPrompt = PasswordPrompt(operation: .backup, file: file)
        }
    }

    func chooseImage(_ operation: PasswordPrompt.Operation) {
        let picker = NSOpenPanel()
        picker.title = "选择加密迁移映像"
        picker.prompt = "选择映像"
        picker.canChooseDirectories = false
        picker.canChooseFiles = true
        picker.allowsMultipleSelection = false
        if let type = UTType(filenameExtension: "sparseimage") { picker.allowedContentTypes = [type] }
        if picker.runModal() == .OK, let file = picker.url {
            passwordPrompt = PasswordPrompt(operation: operation, file: file)
        }
    }

    func unlock(_ prompt: PasswordPrompt, password: String) {
        passwordPrompt = nil
        let args: [String: Any] = ["image": prompt.file.path, "password": password]
        switch prompt.operation {
        case .backup:
            run("backup", title: "正在创建加密备份", args: args) { [weak self] ok, detail in
                self?.notices[.backup] = Notice(title: ok ? "加密备份已完成" : "备份未完成",
                                               detail: detail, isError: !ok)
            }
        case .verify:
            run("verify", title: "正在核验备份", args: args) { [weak self] ok, detail in
                self?.notices[.verify] = Notice(title: ok ? "备份核验通过" : "备份核验未通过",
                                               detail: detail, isError: !ok)
            }
        case .preview:
            var request = args
            request["quick_restore"] = quickRestore
            let title = quickRestore ? "正在读取备份清单" : "正在核验并准备恢复预览"
            run("review_restore", title: title, args: request) { [weak self] ok, detail in
                self?.notices[.restore] = Notice(title: ok ? "目标数据已恢复" : "恢复未完成", detail: detail, isError: !ok)
                self?.historySummary = ""
            }
        }
    }

    func respond(_ preview: RestorePlan, confirmed: Bool) {
        guard plan?.id == preview.id else { return }
        plan = nil
        taskLabel = confirmed ? (quickRestore ? "正在复制数据并调整索引" : "正在恢复并核验目标数据") : "正在关闭只读映像"
        if confirmed { try? preview.input.write(contentsOf: Data("RESTORE\n".utf8)) }
        try? preview.input.close()
    }

    func manage(_ action: String) {
        managementAction = nil
        let title = action == "undo" ? "撤销上次恢复" : "修复中断事务"
        run(action, title: title) { [weak self] ok, detail in
            let notice = Notice(title: ok ? "操作已完成" : "操作未完成", detail: detail, isError: !ok)
            self?.historySummary = ""
            self?.reports = []
            self?.status()
            self?.notices[.history] = notice
        }
    }

    func run(_ action: String, title: String, args: [String: Any] = [:],
             complete: @escaping @MainActor (Bool, String) -> Void) {
        guard !busy else { return }
        guard let resources = Bundle.main.resourceURL else { complete(false, "无法定位应用资源。"); return }
        #if arch(arm64)
        let runtime = "runtime-arm64"
        #else
        let runtime = "runtime-x86_64"
        #endif
        let python = resources.appendingPathComponent(runtime + "/bin/python3")
        let script = resources.appendingPathComponent("Backend/main.py")
        var payload = args
        payload["projects"] = projects.map { $0.path }
        guard var input = try? JSONSerialization.data(withJSONObject: payload) else {
            complete(false, "无法读取本次操作参数。")
            return
        }
        input.append(0x0A)
        let data = input
        let password = args["password"] as? String ?? ""
        let filename = URL(fileURLWithPath: args["image"] as? String ?? "").lastPathComponent
        busy = true
        taskLabel = title
        logs = []
        notices[page] = nil
        activity = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleSystemSleepDisabled],
                                                         reason: title)
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            let writer = Pipe()
            let reader = Pipe()
            process.executableURL = python
            process.arguments = ["-I", "-B", "-u", script.path, action]
            process.standardInput = writer
            process.standardOutput = reader
            process.standardError = reader
            var result: (Bool, String)?
            var cancelled = false
            var candidatePaths = [String]()
            var reports: [AcceptanceReport]?
            func redact(_ message: String) -> String {
                password.isEmpty ? message : message.replacingOccurrences(of: password, with: "••••")
            }
            func consume(_ line: Data) {
                guard let obj = backendResult(line) else { return }
                if let text = obj["log"] as? String {
                    let safe = redact(text)
                    DispatchQueue.main.async { self.logs.append(safe) }
                } else if action == "review_restore", let summary = obj["review"] as? String {
                    let review = RestorePlan(filename: filename, summary: redact(summary), input: writer.fileHandleForWriting)
                    DispatchQueue.main.async {
                        self.taskLabel = "等待确认恢复范围"
                        self.plan = review
                    }
                } else if let ok = obj["ok"] as? Bool {
                    result = (ok, redact(displayText(obj[ok ? "summary" : "error"])))
                    cancelled = ok && obj["cancelled"] as? Bool == true
                    if ok && (action == "status" || action == "save_acceptance") {
                        do {
                            let data = try JSONSerialization.data(withJSONObject: obj["reports"] ?? [])
                            reports = try JSONDecoder().decode([AcceptanceReport].self, from: data)
                        } catch {
                            result = (false, "验收记录格式无效，请检查本机恢复记录。")
                        }
                    }
                    if action == "scan", let paths = obj["project_candidates"] as? [String] {
                        candidatePaths = paths.filter { $0.hasPrefix("/") }
                    }
                }
            }
            do {
                try process.run()
                do { try writer.fileHandleForWriting.write(contentsOf: data) }
                catch { try? writer.fileHandleForWriting.close() }
                if action != "review_restore" { try? writer.fileHandleForWriting.close() }
                var buffer = Data()
                while true {
                    let chunk = reader.fileHandleForReading.availableData
                    if chunk.isEmpty { break }
                    buffer.append(chunk)
                    while let end = buffer.firstIndex(of: 0x0A) {
                        consume(buffer.subdata(in: buffer.startIndex..<end))
                        buffer.removeSubrange(buffer.startIndex...end)
                    }
                }
                if !buffer.isEmpty { consume(buffer) }
                process.waitUntilExit()
                if process.terminationStatus != 0 && result?.0 != false {
                    result = (false, "迁移程序意外退出（状态 " + String(process.terminationStatus) + "）。如在恢复数据时中断，请打开“恢复管理”。")
                }
            } catch {
                result = (false, "无法启动内置迁移程序。" + error.localizedDescription)
            }
            let final = result ?? (false, "内置程序未返回完整的操作结果。请查看日志。")
            try? writer.fileHandleForWriting.close()
            let wasCancelled = cancelled && final.0
            let candidates = candidatePaths
            let receivedReports = reports
            DispatchQueue.main.async {
                if action == "scan" {
                    let included = Set(self.projects.map { $0.standardizedFileURL.path })
                    self.projectCandidates = final.0 ? Set(candidates).subtracting(included).sorted() : []
                }
                if action == "review_restore" { self.plan = nil }
                if let receivedReports = receivedReports, final.0 { self.reports = receivedReports }
                if let held = self.activity { ProcessInfo.processInfo.endActivity(held) }
                self.activity = nil
                self.busy = false
                self.taskLabel = ""
                if wasCancelled { self.logs.append(final.1) }
                else { complete(final.0, final.1) }
            }
        }
    }
}

private struct PasswordSheet: View {
    let prompt: PasswordPrompt
    let cancel: () -> Void
    let submit: (String) -> Void
    @ViewState private var password = ""
    @ViewState private var confirmation = ""
    @FocusState private var focused: Bool
    private var creating: Bool { prompt.operation == .backup }
    private var valid: Bool { !password.isEmpty && (!creating || password == confirmation) }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Image(systemName: "lock.fill").font(.system(size: 26)).foregroundStyle(.tint)
            Text(creating ? "设置备份密码" : "解锁加密备份").font(.title2.bold())
            Text(prompt.file.lastPathComponent).foregroundStyle(.secondary).lineLimit(2).textSelection(.enabled)
            SecureField(creating ? "新密码" : "备份密码", text: $password)
                .textFieldStyle(.roundedBorder).focused($focused)
            if creating {
                SecureField("再次输入密码", text: $confirmation).textFieldStyle(.roundedBorder)
                Text("请妥善保存密码。遗失密码后无法打开这份备份。").font(.callout).foregroundStyle(.secondary)
            }
            HStack {
                Spacer()
                Button("取消", action: cancel).keyboardShortcut(.cancelAction)
                Button(creating ? "开始备份" : (prompt.operation == .preview ? "查看恢复预览" : "开始核验")) {
                    submit(password)
                    password = ""
                    confirmation = ""
                }.keyboardShortcut(.defaultAction).disabled(!valid)
            }
        }.padding(26).frame(width: 430).onAppear { focused = true }
    }
}

private struct PanelBox<Content: View>: View {
    @ViewBuilder let content: () -> Content
    var body: some View {
        VStack(alignment: .leading, spacing: 12, content: content)
            .padding(17).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 11))
            .overlay(RoundedRectangle(cornerRadius: 11).stroke(Color.primary.opacity(0.11), lineWidth: 1))
    }
}

private struct ProjectPicker: View {
    let candidates: [String]
    let dismiss: () -> Void
    let add: ([URL]) -> Void
    @ViewState private var selection = Set<String>()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("选择已识别的项目").font(.title2.bold())
            Text("勾选需要随备份迁移的工作区。").foregroundStyle(.secondary)
            HStack {
                Text("已选 \(selection.count) / \(candidates.count) 个").font(.callout)
                Spacer()
                Button(selection.count == candidates.count ? "清除选择" : "全选") {
                    selection = selection.count == candidates.count ? [] : Set(candidates)
                }
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(candidates, id: \.self) { path in
                        Toggle(isOn: Binding(get: { selection.contains(path) }, set: { checked in
                            if checked { selection.insert(path) } else { selection.remove(path) }
                        })) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(URL(fileURLWithPath: path).lastPathComponent).font(.body.weight(.medium))
                                Text(path).font(.caption).foregroundStyle(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }.toggleStyle(.checkbox).padding(.horizontal, 12).padding(.vertical, 9)
                        Divider()
                    }
                }
            }.background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.primary.opacity(0.12)))
            HStack {
                Button("取消", action: dismiss).keyboardShortcut(.cancelAction)
                Spacer()
                Button("添加已选项目") {
                    add(candidates.filter { selection.contains($0) }.map { URL(fileURLWithPath: $0, isDirectory: true) })
                }.keyboardShortcut(.defaultAction).disabled(selection.isEmpty)
            }
        }.padding(24).frame(width: 550, height: 435)
    }
}

private func reportTime(_ timestamp: TimeInterval) -> String {
    Date(timeIntervalSince1970: timestamp).formatted(date: .numeric, time: .shortened)
}

private struct AcceptanceDetail: View {
    let report: AcceptanceReport
    let busy: Bool
    let save: ([String: String]) -> Void
    @ViewState private var checks: [String: String]
    private let items = [("recent", "在原应用打开一条最近的聊天"),
                         ("archived", "打开一条归档聊天，查看历史消息"),
                         ("attachment", "从原会话打开一个附件")]

    init(report: AcceptanceReport, busy: Bool, save: @escaping ([String: String]) -> Void) {
        self.report = report
        self.busy = busy
        self.save = save
        _checks = State(initialValue: report.checks)
    }

    @ViewBuilder private func number(_ value: Int?) -> some View {
        Text(value.map(String.init) ?? "—").monospacedDigit()
            .frame(minWidth: 48, alignment: .trailing)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !report.rows.isEmpty {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 7) {
                    GridRow {
                        Text("统计项目").fontWeight(.semibold)
                        Text("旧 Mac").gridColumnAlignment(.trailing)
                        Text("映像").gridColumnAlignment(.trailing)
                        Text("新 Mac").gridColumnAlignment(.trailing)
                    }
                    Divider()
                    ForEach(Array(report.rows.enumerated()), id: \.offset) { _, row in
                        GridRow {
                            Text(row.app + " · " + row.label)
                            number(row.source)
                            number(row.image)
                            number(row.target)
                        }
                    }
                }.font(.callout)
                Text("— 表示该阶段没有测量值。新 Mac 一栏记录恢复时通过核验的结果。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            VStack(alignment: .leading, spacing: 4) {
                if let t = report.source { Text("旧 Mac 备份时盘点　" + reportTime(t)) }
                if let t = report.image { Text("只读映像核验　" + reportTime(t)) }
                if let t = report.target { Text("目标文件安装后核验　" + reportTime(t)) }
            }.font(.caption).foregroundStyle(.secondary)
            ForEach(report.notes, id: \.self) { note in
                Text(note).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            if report.editable || report.saved != nil {
                Divider()
                Text("在原应用中手动验收").font(.headline)
                ForEach(items, id: \.0) { key, label in
                    VStack(alignment: .leading, spacing: 3) {
                        Picker(label, selection: Binding(get: { checks[key] ?? "pending" },
                                                     set: { checks[key] = $0 })) {
                            Text("待检查").tag("pending")
                            Text("已打开").tag("passed")
                            Text("发现问题").tag("issue")
                            Text("不适用").tag("na")
                        }.pickerStyle(.menu)
                        if key != "attachment" {
                            Text(report.samples[key] ?? "请在原应用中自行选择一条对应的聊天。")
                                .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                        }
                    }
                }.disabled(!report.editable || busy)
                HStack {
                    if report.editable {
                        Button("保存检查结果") {
                            save(Dictionary(uniqueKeysWithValues: items.map { ($0.0, checks[$0.0] ?? "pending") }))
                        }.disabled(busy)
                    }
                    if let saved = report.saved {
                        Text("上次保存 " + reportTime(saved)).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
    }
}

private struct AcceptancePanel: View {
    @ObservedObject var model: Migration
    @ViewState private var selectedID = ""

    var body: some View {
        PanelBox {
            HStack {
                Label("迁移验收报告", systemImage: "checklist").font(.headline)
                Spacer()
                Button("刷新") { model.status() }.disabled(model.busy)
            }
            if let report = model.reports.first(where: { $0.id == selectedID }) ?? model.reports.first {
                if model.reports.count > 1 {
                    Picker("恢复事务", selection: Binding(get: { report.id }, set: { selectedID = $0 })) {
                        ForEach(model.reports) { item in
                            Text(reportTime(item.created) + " · " + item.status + " · " + item.id.suffix(4)).tag(item.id)
                        }
                    }.disabled(model.busy)
                } else {
                    Text(reportTime(report.created) + " · " + report.status).font(.callout)
                }
                AcceptanceDetail(report: report, busy: model.busy) { model.saveChecks(report, $0) }
                    .id("\(report.id)-\(report.revision)-\(report.editable)-\(report.status)")
            } else {
                Text(model.busy ? "正在读取本机报告…" : "完成一次恢复后，可在这里核对三阶段的记录并保存人工检查结果。")
                    .font(.callout).foregroundStyle(.secondary)
            }
        }
    }
}

private struct MigrationView: View {
    @ObservedObject var model: Migration
    @ViewState private var showLog = false
    @ViewState private var showScanDetails = false
    @ViewState private var showProjectPicker = false

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 20) {
                HStack(spacing: 9) {
                    Image(systemName: "externaldrive.connected.to.line.below.fill")
                        .font(.system(size: 20, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                        .background(LinearGradient(colors: [Color(red: 0.15, green: 0.45, blue: 0.36), migrationGreen],
                                                   startPoint: .topLeading, endPoint: .bottomTrailing),
                                    in: RoundedRectangle(cornerRadius: 10))
                    Text("迁移助手").font(.system(size: 17, weight: .semibold))
                }.padding(.horizontal, 6)
                VStack(spacing: 4) {
                    ForEach(Page.allCases) { page in
                        Button {
                            model.page = page
                            showLog = false
                            if page == .history { model.status() }
                        } label: {
                            HStack(spacing: 11) {
                                Image(systemName: page.symbol).frame(width: 18)
                                Text(page.rawValue)
                                Spacer()
                            }.padding(.horizontal, 11).padding(.vertical, 9)
                                .contentShape(Rectangle())
                        }.buttonStyle(.plain)
                            .foregroundStyle(model.page == page ? Color.accentColor : Color.primary)
                            .background(model.page == page ? Color.accentColor.opacity(0.13) : .clear,
                                        in: RoundedRectangle(cornerRadius: 7))
                            .accessibilityAddTraits(model.page == page ? [.isSelected] : [])
                    }
                }.disabled(model.busy)
                Spacer()
                Text("Codex  /  Antigravity").font(.caption).foregroundStyle(.secondary).padding(.horizontal, 7)
            }.padding(.horizontal, 12).padding(.top, 24).padding(.bottom, 16)
                .frame(width: 175).background(.regularMaterial)
            Divider()
            VStack(alignment: .leading, spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        Text(model.page.rawValue).font(.system(size: 29, weight: .bold))
                        Text(model.page.description).foregroundStyle(.secondary)
                            .padding(.top, -10)
                        switch model.page {
                        case .backup: backupView
                        case .verify: fileView(isRestore: false)
                        case .restore: fileView(isRestore: true)
                        case .history: historyView
                        }
                        if let notice = model.notices[model.page] {
                            PanelBox {
                                Label(notice.title, systemImage: notice.isError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                                    .font(.headline).foregroundStyle(notice.isError ? Color.orange : Color.green)
                                Text(notice.detail).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }.padding(25).frame(maxWidth: .infinity, alignment: .leading)
                }
                Divider()
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 9) {
                        if model.busy { ProgressView().controlSize(.small); Text(model.taskLabel).font(.callout) }
                        else {
                            Image(systemName: "circle.fill").font(.system(size: 6)).foregroundStyle(.secondary)
                            Text("就绪").font(.callout).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button(showLog ? "收起日志" : "查看日志") { showLog.toggle() }.buttonStyle(.link)
                    }
                    if showLog {
                        ScrollView {
                            Text(model.logs.isEmpty ? "本次操作暂无日志。" : model.logs.joined(separator: "\n"))
                                .font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .topLeading)
                        }.frame(height: 92)
                    }
                }.padding(.horizontal, 24).padding(.vertical, 12)
            }.frame(maxWidth: .infinity, maxHeight: .infinity).background(Color(nsColor: .windowBackgroundColor))
        }.frame(minWidth: 790, minHeight: 530)
            .tint(migrationAccent)
            .accentColor(migrationAccent)
            .sheet(item: $model.passwordPrompt) { item in
                PasswordSheet(prompt: item, cancel: { model.passwordPrompt = nil },
                              submit: { model.unlock(item, password: $0) })
            }
            .sheet(isPresented: $showProjectPicker) {
                ProjectPicker(candidates: model.projectCandidates, dismiss: { showProjectPicker = false }) { urls in
                    showProjectPicker = false
                    model.addProjects(urls)
                }
            }
            .sheet(item: $model.plan) { plan in
                VStack(alignment: .leading, spacing: 15) {
                    Label("确认恢复范围", systemImage: "externaldrive.badge.checkmark").font(.title2.bold())
                    Text(plan.filename).foregroundStyle(.secondary)
                    ScrollView {
                        Text(plan.summary).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    }.padding(12).frame(maxHeight: .infinity).background(Color(nsColor: .controlBackgroundColor),
                                                                       in: RoundedRectangle(cornerRadius: 8))
                    Text(model.quickRestore
                         ? "快速恢复会保留目标原数据，跳过逐文件内容校验。请保持相关应用退出。"
                         : "确认后会保存目标位置现有数据，并切换为备份中的数据。请保持相关应用退出。")
                        .font(.callout).foregroundStyle(.secondary)
                    HStack {
                        Button("取消") { model.respond(plan, confirmed: false) }.keyboardShortcut(.cancelAction)
                        Spacer()
                        Button("保留原数据并恢复") { model.respond(plan, confirmed: true) }.buttonStyle(.borderedProminent)
                    }
                }.padding(24).frame(width: 575, height: 460).interactiveDismissDisabled()
            }
            .alert(model.managementAction == "undo" ? "撤销上次恢复？" : "处理本机中断的事务？",
                   isPresented: Binding(get: { model.managementAction != nil }, set: { if !$0 { model.managementAction = nil } }),
                   presenting: model.managementAction) { action in
                Button("取消", role: .cancel) { model.managementAction = nil }
                Button("继续") { model.manage(action) }
            } message: { _ in
                Text("请先完全退出 Codex 和 Antigravity。撤销会恢复迁移前的目标位置，并单独保留迁移后产生的数据。")
            }
    }

    @ViewBuilder private var backupView: some View {
        PanelBox {
            HStack {
                Label("本机迁移范围", systemImage: "macbook").font(.headline)
                Spacer()
                Button(model.scanSummary.isEmpty ? "扫描本机" : "重新扫描") { model.scan() }.disabled(model.busy)
            }
            if model.scanSummary.isEmpty {
                Text(model.busy && model.taskLabel == "扫描本机数据" ? "正在读取本机可迁移项目…" : "点击“扫描本机”可查看此 Mac 上可迁移的应用、聊天数据和项目。")
                    .foregroundStyle(.secondary)
            }
            else {
                let lines = model.scanSummary.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: true)
                Text(lines.first.map(String.init) ?? model.scanSummary)
                    .font(.callout).textSelection(.enabled)
                if lines.count > 1 {
                    DisclosureGroup(isExpanded: $showScanDetails) {
                        ScrollView {
                            Text(String(lines[1]).trimmingCharacters(in: .whitespacesAndNewlines))
                                .font(.callout).textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .topLeading).padding(.top, 4)
                        }.frame(height: min(130, 8 + 25 * CGFloat(lines[1].split(separator: "\n").count)))
                    } label: {
                        Text("查看目录与大小").font(.callout)
                    }
                }
            }
        }
        PanelBox {
            HStack {
                Label("其他项目文件夹", systemImage: "folder").font(.headline)
                Spacer()
                if !model.projectCandidates.isEmpty {
                    Button("从已识别的项目选择…") { showProjectPicker = true }.disabled(model.busy)
                }
                Button("添加文件夹…") { model.selectProjects() }.disabled(model.busy)
            }
            if model.projects.isEmpty {
                Text("如有保存在其他位置的项目，可在此添加。").font(.callout).foregroundStyle(.secondary)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(model.projects, id: \.path) { folder in
                            HStack {
                                Text(folder.path).font(.callout).lineLimit(2).truncationMode(.middle)
                                Spacer()
                                Button {
                                    model.projects.removeAll { $0 == folder }
                                    model.scan()
                                } label: { Image(systemName: "minus.circle") }
                                    .buttonStyle(.plain).accessibilityLabel("移除 " + folder.lastPathComponent).disabled(model.busy)
                            }
                        }
                    }
                }.frame(height: min(CGFloat(model.projects.count) * 31, 100))
            }
        }
        Text("备份前请完全退出两个应用。可以把加密映像直接保存到有足够空间的移动硬盘。")
            .font(.callout).foregroundStyle(.secondary)
        Button("选择位置并备份…") { model.chooseBackup() }
            .buttonStyle(.borderedProminent).controlSize(.large).disabled(model.busy)
    }

    @ViewBuilder private func fileView(isRestore: Bool) -> some View {
        PanelBox {
            Label("加密迁移映像", systemImage: "lock.doc").font(.headline)
            Text(isRestore
                 ? "选择旧 Mac 创建的 .sparseimage 文件。预览会列出恢复位置和已有数据。"
                 : "选择旧 Mac 创建的 .sparseimage 文件，并输入备份密码。核验完成后会显示结果。")
                .foregroundStyle(.secondary)
            if isRestore {
                Toggle("快速恢复", isOn: $model.quickRestore)
                    .toggleStyle(.switch).disabled(model.busy)
                Text(model.quickRestore
                     ? "只读清单即可预览。复制后检查文件大小和目录结构，跳过内容校验与聊天盘点，无法发现大小不变的损坏。"
                     : "完整恢复会逐文件校验内容，并核对聊天和附件数量。大型备份需要更长时间。")
                    .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            Button(isRestore ? "选择映像并预览…" : "选择映像并核验…") {
                model.chooseImage(isRestore ? .preview : .verify)
            }.buttonStyle(.borderedProminent).controlSize(.large).disabled(model.busy)
        }
        if isRestore {
            if model.notices[.restore]?.isError == false {
                Button("打开迁移验收报告") { model.page = .history; model.status() }.disabled(model.busy)
            }
            Label(model.quickRestore ? "账户名不同时会自动调整已识别的本地索引。恢复后请打开原应用抽查聊天、附件和项目。"
                  : "账户名不同时会自动调整已识别的本地索引。预览可查看调整数量，恢复后请在验收报告中检查缺失路径。", systemImage: "info.circle")
                .font(.callout).foregroundStyle(.secondary)
        }
    }

    @ViewBuilder private var historyView: some View {
        AcceptancePanel(model: model)
        PanelBox {
            HStack {
                Label("本机恢复记录", systemImage: "clock").font(.headline)
            }
            Text(model.historySummary.isEmpty ? "点击刷新可查看当前记录。" : model.historySummary)
                .font(.callout).textSelection(.enabled)
        }
        PanelBox {
            Text("撤销恢复").font(.headline)
            Text("回到最近一次恢复前的状态。恢复后产生的数据会另行保留。").foregroundStyle(.secondary)
            Button("撤销上次恢复…") { model.managementAction = "undo" }.disabled(model.busy)
        }
        PanelBox {
            Text("处理意外中断").font(.headline)
            Text("恢复中途断电或程序退出时，可从持久化事务记录继续回滚。").foregroundStyle(.secondary)
            Button("修复中断事务…") { model.managementAction = "recover" }.disabled(model.busy)
        }
    }
}

/// Keep one workspace for the lifetime of the application and retain its view
/// across mode changes. Call canLeave() before changing modes, closing, or quitting.
@MainActor
final class MigrationWorkspace {
    private let model = Migration()
    private(set) lazy var view: NSView = NSHostingView(rootView: MigrationView(model: model))

    var isBusy: Bool { model.busy }

    init() {
        // A helper may exit before reading all of its input. Handle EPIPE in run().
        signal(SIGPIPE, SIG_IGN)
    }

    func canLeave() -> Bool {
        guard isBusy else { return true }
        let alert = NSAlert()
        alert.messageText = "迁移操作正在进行"
        alert.informativeText = "请等待当前操作完成后再切换工具或关闭应用。"
        alert.addButton(withTitle: "继续等待")
        alert.runModal()
        return false
    }
}
