import AppKit
import Foundation

struct UpdateRepository: Equatable, Sendable {
    let owner: String
    let name: String
    var slug: String { "\(owner)/\(name)" }

    init?(_ input: String) {
        var path = input.trimmingCharacters(in: .whitespacesAndNewlines)
        if path.contains("://") {
            guard let url = URLComponents(string: path), url.scheme?.lowercased() == "https",
                  url.host?.lowercased() == "github.com", url.user == nil, url.password == nil,
                  url.port == nil, url.query == nil, url.fragment == nil, url.percentEncodedPath.hasPrefix("/") else { return nil }
            path = String(url.percentEncodedPath.dropFirst())
        }
        if path.hasSuffix("/") { path.removeLast() }
        if path.hasSuffix(".git") { path.removeLast(4) }
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 2 else { return nil }
        let owner = String(parts[0]), name = String(parts[1])
        let letters = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
        func matches(_ text: String, allowing punctuation: String) -> Bool {
            let allowed = letters.union(CharacterSet(charactersIn: punctuation))
            return text.unicodeScalars.allSatisfy { allowed.contains($0) }
        }
        guard (1...39).contains(owner.utf8.count), matches(owner, allowing: "-"),
              !owner.hasPrefix("-"), !owner.hasSuffix("-"), !owner.contains("--"),
              (1...100).contains(name.utf8.count), matches(name, allowing: "._-"), name != ".", name != ".." else { return nil }
        self.owner = owner
        self.name = name
    }

    var apiURL: URL { URL(string: "https://api.github.com/repos/\(slug)/releases/latest")! }

    func page(for tag: String) -> URL {
        URL(string: "https://github.com/\(slug)/releases/tag")!.appendingPathComponent(tag)
    }
}

struct ReleaseVersion: Comparable, Sendable {
    private let numbers: [String]
    let prerelease: [String]

    init?(_ tag: String) {
        var text = tag[...]
        if text.first == "v" || text.first == "V" { text = text.dropFirst() }
        let metadata = text.split(separator: "+", maxSplits: 1, omittingEmptySubsequences: false)
        guard !text.isEmpty, metadata.count == 1 || Self.identifiers(metadata[1], prerelease: false) != nil else { return nil }
        let version = metadata[0].split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        guard !version.isEmpty else { return nil }
        let core = version[0].split(separator: ".", omittingEmptySubsequences: false)
        guard !core.isEmpty, core.allSatisfy({ Self.isNumber($0) && ($0.count == 1 || $0.first != "0") }) else { return nil }
        var numbers = core.map(String.init)
        while numbers.count > 1 && numbers.last == "0" { numbers.removeLast() }
        self.numbers = numbers
        if version.count == 2 {
            guard let parts = Self.identifiers(version[1], prerelease: true) else { return nil }
            self.prerelease = parts
        } else { self.prerelease = [] }
    }

    private static func isNumber<S: StringProtocol>(_ value: S) -> Bool {
        !value.isEmpty && value.utf8.allSatisfy { (48...57).contains($0) }
    }

    private static func identifiers(_ text: Substring, prerelease: Bool) -> [String]? {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        for part in parts {
            guard !part.isEmpty, part.utf8.allSatisfy({ (48...57).contains($0) || (65...90).contains($0) || (97...122).contains($0) || $0 == 45 }) else { return nil }
            if prerelease && isNumber(part) && part.count > 1 && part.first == "0" { return nil }
        }
        return parts.isEmpty ? nil : parts.map(String.init)
    }

    // Comparing digit lengths first also works for version components larger than Int.max.
    private static func numericLess(_ a: String, _ b: String) -> Bool {
        a.count == b.count ? a < b : a.count < b.count
    }

    static func < (lhs: Self, rhs: Self) -> Bool {
        for i in 0..<max(lhs.numbers.count, rhs.numbers.count) {
            let a = i < lhs.numbers.count ? lhs.numbers[i] : "0"
            let b = i < rhs.numbers.count ? rhs.numbers[i] : "0"
            if a != b { return numericLess(a, b) }
        }
        if lhs.prerelease.isEmpty || rhs.prerelease.isEmpty { return !lhs.prerelease.isEmpty && rhs.prerelease.isEmpty }
        for (a, b) in zip(lhs.prerelease, rhs.prerelease) where a != b {
            let aNumeric = isNumber(a), bNumeric = isNumber(b)
            if aNumeric != bNumeric { return aNumeric }
            return aNumeric ? numericLess(a, b) : a < b
        }
        return lhs.prerelease.count < rhs.prerelease.count
    }
}

enum UpdateProblem: Error, LocalizedError, Equatable {
    case unavailable, rateLimited, denied, moved, invalidResponse, invalidTag, invalidLocalVersion, http(Int)

    var errorDescription: String? {
        switch self {
        case .unavailable: return "没有找到公开的正式版本。请确认仓库地址正确、仓库公开，并已发布正式 Release。"
        case .rateLimited: return "GitHub 暂时限制了检查次数，请稍后再试。"
        case .denied: return "GitHub 拒绝了请求，请确认仓库可以公开访问。"
        case .moved: return "GitHub 返回了重定向。若仓库已迁移，请在更新设置中填写新地址。"
        case .invalidResponse: return "GitHub 返回的发布信息无法识别，请稍后再试。"
        case .invalidTag: return "正式版标签需要使用数字版本号，例如 v1.2.0。"
        case .invalidLocalVersion: return "当前软件包缺少有效的版本号。"
        case let .http(code): return "GitHub 请求失败（HTTP \(code)），请稍后再试。"
        }
    }
}

enum UpdateResult: Equatable {
    case available(tag: String, url: URL)
    case current(latest: String)
}

private final class RejectUpdateRedirect: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct ReleaseClient {
    private struct Release: Decodable {
        let tag_name: String
        let draft: Bool
        let prerelease: Bool
    }

    private let session: URLSession
    init(configuration: URLSessionConfiguration = .ephemeral) {
        configuration.timeoutIntervalForRequest = 12
        configuration.timeoutIntervalForResource = 20
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        self.session = URLSession(configuration: configuration, delegate: RejectUpdateRedirect(), delegateQueue: nil)
    }

    func check(_ repository: UpdateRepository, currentVersion: String) async throws -> UpdateResult {
        guard let local = ReleaseVersion(currentVersion) else { throw UpdateProblem.invalidLocalVersion }
        var request = URLRequest(url: repository.apiURL)
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("AI-Mac-Toolkit", forHTTPHeaderField: "User-Agent")
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, response.url == repository.apiURL else { throw UpdateProblem.invalidResponse }
        switch http.statusCode {
        case 200: break
        case 300..<400: throw UpdateProblem.moved
        case 404: throw UpdateProblem.unavailable
        case 429: throw UpdateProblem.rateLimited
        case 403:
            let body = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["message"] as? String
            if http.value(forHTTPHeaderField: "X-RateLimit-Remaining") == "0" || http.value(forHTTPHeaderField: "Retry-After") != nil
                || body?.lowercased().contains("rate limit") == true { throw UpdateProblem.rateLimited }
            throw UpdateProblem.denied
        default: throw UpdateProblem.http(http.statusCode)
        }
        guard let release = try? JSONDecoder().decode(Release.self, from: data) else { throw UpdateProblem.invalidResponse }
        guard !release.draft && !release.prerelease else { throw UpdateProblem.unavailable }
        guard let version = ReleaseVersion(release.tag_name) else { throw UpdateProblem.invalidTag }
        guard version.prerelease.isEmpty else { throw UpdateProblem.unavailable }
        return version > local ? .available(tag: release.tag_name, url: repository.page(for: release.tag_name)) : .current(latest: release.tag_name)
    }
}

@MainActor
final class UpdateController {
    private let key = "updates.githubRepository"
    private let client = ReleaseClient()
    private var operation: Task<Void, Never>?

    private var bundledRepository: UpdateRepository? {
        (Bundle.main.object(forInfoDictionaryKey: "GitHubRepository") as? String).flatMap(UpdateRepository.init)
    }

    private var repository: UpdateRepository? {
        UserDefaults.standard.string(forKey: key).flatMap(UpdateRepository.init) ?? bundledRepository
    }

    func configure(from window: NSWindow?) {
        guard operation == nil, window?.attachedSheet == nil else { return }
        operation = Task {
            defer { self.operation = nil }
            _ = await self.editRepository(from: window, checking: false)
        }
    }

    func check(from window: NSWindow?) {
        guard operation == nil, window?.attachedSheet == nil else { return }
        operation = Task {
            defer { self.operation = nil }
            let source: UpdateRepository
            if let repository { source = repository }
            else if let chosen = await editRepository(from: window, checking: true) { source = chosen }
            else { return }
            await check(source, from: window)
        }
    }

    private func present(_ alert: NSAlert, from window: NSWindow?) async -> NSApplication.ModalResponse {
        guard let window, window.isVisible else { return alert.runModal() }
        return await withCheckedContinuation { result in
            alert.beginSheetModal(for: window) { response in result.resume(returning: response) }
        }
    }

    private func editRepository(from window: NSWindow?, checking: Bool) async -> UpdateRepository? {
        var text = repository?.slug ?? ""
        var complaint: String?
        while true {
            let alert = NSAlert()
            alert.messageText = "更新来源"
            alert.informativeText = complaint ?? "输入此软件的公开 GitHub 仓库，例如 owner/repo 或其 HTTPS 地址。"
            alert.addButton(withTitle: checking ? "保存并检查" : "保存")
            alert.addButton(withTitle: "取消")
            let source = NSTextField(frame: NSRect(x: 0, y: 0, width: 336, height: 26))
            source.stringValue = text
            source.placeholderString = bundledRepository?.slug ?? "owner/repo"
            source.setAccessibilityLabel("GitHub 仓库")
            alert.accessoryView = source
            alert.window.initialFirstResponder = source
            guard await present(alert, from: window) == .alertFirstButtonReturn else { return nil }
            text = source.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty && (!checking || bundledRepository != nil) {
                UserDefaults.standard.removeObject(forKey: key)
                return bundledRepository
            }
            if let parsed = UpdateRepository(text) {
                if parsed == bundledRepository { UserDefaults.standard.removeObject(forKey: key) }
                else { UserDefaults.standard.set(parsed.slug, forKey: key) }
                return parsed
            }
            complaint = "请输入 owner/repo 或完整的 https://github.com/owner/repo 地址。"
        }
    }

    private func check(_ source: UpdateRepository, from window: NSWindow?) async {
        let local = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        let progress = NSAlert()
        progress.messageText = "正在检查更新…"
        progress.informativeText = source.slug
        progress.addButton(withTitle: "取消")
        if let window, window.isVisible {
            progress.beginSheetModal(for: window) { [weak self] response in
                if response == .alertFirstButtonReturn { self?.operation?.cancel() }
            }
        }
        let result: Result<UpdateResult, Error>
        do { result = .success(try await client.check(source, currentVersion: local)) }
        catch { result = .failure(error) }
        if let window, window.attachedSheet === progress.window { window.endSheet(progress.window, returnCode: .abort) }
        guard !Task.isCancelled else { return }

        let alert = NSAlert()
        var page: URL?
        switch result {
        case let .success(.available(tag, url)):
            alert.messageText = "发现新版本 \(tag)"
            alert.informativeText = "当前版本 \(local) · \(source.slug)"
            alert.addButton(withTitle: "打开发布页")
            alert.addButton(withTitle: "稍后")
            page = url
        case let .success(.current(latest)):
            alert.messageText = "当前版本已是最新"
            alert.informativeText = "当前版本 \(local) · 最新正式版本 \(latest)\n\(source.slug)"
            alert.addButton(withTitle: "好")
        case .failure(let error):
            alert.alertStyle = .warning
            alert.messageText = "未能完成更新检查"
            if let urlError = error as? URLError {
                switch urlError.code {
                case .notConnectedToInternet: alert.informativeText = "当前处于离线状态，请联网后重试。"
                case .timedOut: alert.informativeText = "连接 GitHub 超时，请稍后重试。"
                default: alert.informativeText = "无法连接 GitHub，请检查网络后重试。\n\(urlError.localizedDescription)"
                }
            } else { alert.informativeText = error.localizedDescription }
            alert.addButton(withTitle: "好")
        }
        if await present(alert, from: window) == .alertFirstButtonReturn, let page { NSWorkspace.shared.open(page) }
    }
}
