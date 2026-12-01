import AppKit
import WebKit
import Darwin

@main
enum AIToolkit {
    @MainActor static func main() {
        signal(SIGPIPE, SIG_IGN)
        let application = NSApplication.shared
        let delegate = AppController()
        application.delegate = delegate
        application.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { application.run() }
    }
}

@MainActor
final class AppController: NSObject, NSApplicationDelegate, NSWindowDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    private let migration = MigrationWorkspace()
    private let updates = UpdateController()
    private let content = NSView()
    private var navigation: NSSegmentedControl!
    private var isMigrationVisible = false
    private var window: NSWindow!
    private var web: WKWebView!
    private let queue = DispatchQueue(label: "local.aispace.measurement", qos: .userInitiated)
    private var current: ScanToken?
    private var report: ScanResult?
    private var custom: [CustomEntry] = []
    private let preferencesKey = "selectedDirectories.v1"
    private let page = Bundle.main.url(forResource: "index", withExtension: "html", subdirectory: "UI")!

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let data = UserDefaults.standard.data(forKey: preferencesKey),
           let entries = try? JSONDecoder().decode([CustomEntry].self, from: data) {
            custom = entries
        }
        configureMenu()
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(self, name: "bridge")
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.allowsMagnification = false
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1040, height: 750),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "AI 空间与迁移"
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.appearance = NSAppearance(named: .aqua)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = NSColor(srgbRed: 0.984, green: 0.988, blue: 0.976, alpha: 1)
        window.contentMinSize = NSSize(width: 800, height: 600)
        assembleWindow()
        window.center()
        window.setFrameAutosaveName("AISpace.Main")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        web.loadFileURL(page, allowingReadAccessTo: page.deletingLastPathComponent())
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool { migration.canLeave() }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        migration.canLeave() ? .terminateNow : .terminateCancel
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) { current?.cancel() }

    private func configureMenu() {
        let bar = NSMenu()
        func submenu(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            bar.addItem(item)
            let menu = NSMenu(title: title)
            item.submenu = menu
            return menu
        }
        let app = submenu("AI 空间与迁移")
        app.addItem(withTitle: "关于 AI 空间与迁移", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(withTitle: "检查更新…", action: #selector(checkUpdates), keyEquivalent: "").target = self
        app.addItem(withTitle: "设置更新仓库…", action: #selector(configureUpdates), keyEquivalent: "").target = self
        app.addItem(.separator())
        app.addItem(withTitle: "隐藏 AI 空间与迁移", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "退出 AI 空间与迁移", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let scan = submenu("工具")
        scan.addItem(withTitle: "空间盘点", action: #selector(showStorage), keyEquivalent: "1").target = self
        scan.addItem(withTitle: "备份与迁移", action: #selector(showMigration), keyEquivalent: "2").target = self
        scan.addItem(.separator())
        scan.addItem(withTitle: "重新扫描", action: #selector(startFromMenu), keyEquivalent: "r").target = self
        scan.addItem(withTitle: "添加目录…", action: #selector(addFromMenu), keyEquivalent: "o").target = self
        let edit = submenu("编辑")
        for (title, action, key) in [("撤销","undo:","z"),("剪切","cut:","x"),("复制","copy:","c"),("粘贴","paste:","v"),("全选","selectAll:","a")] {
            edit.addItem(withTitle: title, action: Selector(action), keyEquivalent: key)
        }
        edit.addItem(withTitle: "搜索软件", action: #selector(searchFromMenu), keyEquivalent: "f").target = self
        let windowMenu = submenu("窗口")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        NSApp.windowsMenu = windowMenu
        NSApp.mainMenu = bar
    }
    @objc private func startFromMenu() { if switchWorkspace(toMigration: false) { startScan() } }
    @objc private func addFromMenu() { if switchWorkspace(toMigration: false) { chooseDirectory() } }
    @objc private func searchFromMenu() { if switchWorkspace(toMigration: false) { event("search", true) } }
    @objc private func showStorage() { switchWorkspace(toMigration: false) }
    @objc private func showMigration() { switchWorkspace(toMigration: true) }
    @objc private func changeWorkspace() { switchWorkspace(toMigration: navigation.selectedSegment == 1) }
    @objc private func checkUpdates() { if window.attachedSheet == nil { updates.check(from: window) } }
    @objc private func configureUpdates() { if window.attachedSheet == nil { updates.configure(from: window) } }

    private func assembleWindow() {
        let shell = NSView()
        window.contentView = shell
        let header = NSView()
        let logo = NSImageView()
        logo.image = NSApp.applicationIconImage
        logo.imageScaling = .scaleProportionallyUpOrDown
        let brand = NSTextField(labelWithString: "AI 空间与迁移")
        brand.font = NSFont.systemFont(ofSize: 17, weight: .semibold)
        brand.textColor = NSColor(srgbRed: 0.09, green: 0.19, blue: 0.13, alpha: 1)
        let line = NSBox()
        line.boxType = .separator
        navigation = NSSegmentedControl(labels: ["空间盘点", "备份与迁移"], trackingMode: .selectOne,
                                          target: self, action: #selector(changeWorkspace))
        navigation.selectedSegment = 0
        navigation.segmentStyle = .rounded
        navigation.controlSize = .large
        navigation.setWidth(104, forSegment: 0)
        navigation.setWidth(117, forSegment: 1)
        navigation.setImage(NSImage(systemSymbolName: "internaldrive", accessibilityDescription: nil), forSegment: 0)
        navigation.setImage(NSImage(systemSymbolName: "externaldrive.badge.plus", accessibilityDescription: nil), forSegment: 1)
        navigation.setAccessibilityLabel("选择工作区")
        let update = NSButton(title: "检查更新", target: self, action: #selector(checkUpdates))
        update.bezelStyle = .rounded
        update.controlSize = .large
        update.image = NSImage(systemSymbolName: "arrow.triangle.2.circlepath", accessibilityDescription: nil)
        update.imagePosition = .imageLeading
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        update.toolTip = "当前版本 " + version + " · 检查 GitHub Releases"
        for view in [header, line, content] { view.translatesAutoresizingMaskIntoConstraints = false; shell.addSubview(view) }
        for view in [logo, brand, navigation!, update] { view.translatesAutoresizingMaskIntoConstraints = false; header.addSubview(view) }
        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: shell.topAnchor), header.leadingAnchor.constraint(equalTo: shell.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: shell.trailingAnchor), header.heightAnchor.constraint(equalToConstant: 55),
            logo.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 23), logo.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            logo.widthAnchor.constraint(equalToConstant: 35), logo.heightAnchor.constraint(equalTo: logo.widthAnchor),
            brand.leadingAnchor.constraint(equalTo: logo.trailingAnchor, constant: 6), brand.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            navigation.centerXAnchor.constraint(equalTo: header.centerXAnchor), navigation.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            update.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -23), update.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            line.leadingAnchor.constraint(equalTo: shell.leadingAnchor), line.trailingAnchor.constraint(equalTo: shell.trailingAnchor),
            line.topAnchor.constraint(equalTo: header.bottomAnchor), content.topAnchor.constraint(equalTo: line.bottomAnchor),
            content.leadingAnchor.constraint(equalTo: shell.leadingAnchor), content.trailingAnchor.constraint(equalTo: shell.trailingAnchor),
            content.bottomAnchor.constraint(equalTo: shell.bottomAnchor)
        ])
        embed(web)
    }

    private func embed(_ view: NSView) {
        view.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(view)
        NSLayoutConstraint.activate([view.leadingAnchor.constraint(equalTo: content.leadingAnchor),
                                     view.trailingAnchor.constraint(equalTo: content.trailingAnchor),
                                     view.topAnchor.constraint(equalTo: content.topAnchor),
                                     view.bottomAnchor.constraint(equalTo: content.bottomAnchor)])
    }

    @discardableResult
    private func switchWorkspace(toMigration next: Bool) -> Bool {
        guard window.attachedSheet == nil else { navigation.selectedSegment = isMigrationVisible ? 1 : 0; return false }
        guard isMigrationVisible != next else { return true }
        if isMigrationVisible && !migration.canLeave() { navigation.selectedSegment = 1; return false }
        let migrationView = migration.view
        if migrationView.superview == nil { embed(migrationView) }
        web.isHidden = next
        migrationView.isHidden = !next
        isMigrationVisible = next
        navigation.selectedSegment = next ? 1 : 0
        window.makeFirstResponder(next ? migrationView : web)
        return true
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let url = navigationAction.request.url
        decisionHandler(url?.isFileURL == true && url?.standardizedFileURL.path == page.path ? .allow : .cancel)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.loadFileURL(page, allowingReadAccessTo: page.deletingLastPathComponent())
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        switch action {
        case "ready":
            event("home", FileManager.default.homeDirectoryForCurrentUser.path)
            startScan()
        case "scan": startScan()
        case "cancel":
            guard current?.cancel() == true else { return }
            current = nil
            event("cancel", true)
        case "add": chooseDirectory()
        case "remove":
            guard let id = body["value"] as? String, custom.contains(where: { $0.id == id }) else { return }
            custom.removeAll { $0.id == id }
            saveCustom()
            web.evaluateJavaScript("document.getElementById('detail').close()", completionHandler: nil)
            startScan()
        case "reveal":
            guard let path = body["value"] as? String,
                  report?.apps.contains(where: { app in
                      app.paths.contains { root in
                          root.path == path || root.directories?.contains(where: { $0.path == path }) == true
                      }
                  }) == true else { return }
            if FileManager.default.fileExists(atPath: path) {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            } else {
                event("toast", "此位置已移动或当前不可访问。")
            }
        default: break
        }
    }

    private func event<T: Encodable>(_ name: String, _ payload: T) {
        guard let encoded = try? JSONEncoder().encode(payload), let json = String(data: encoded, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.nativeEvent('\(name)',\(json))", completionHandler: nil)
    }

    private func startScan() {
        current?.cancel()
        let token = ScanToken()
        current = token
        let entries = custom
        event("start", true)
        queue.async { [weak self] in
            guard !token.cancelled else { return }
            var nextUpdate = 0.0
            let result = Measurement.run(custom: entries, token: token) { name, done, count in
                let now = ProcessInfo.processInfo.systemUptime
                guard now >= nextUpdate else { return }
                nextUpdate = now + 0.12
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.current === token else { return }
                    struct Update: Encodable { let name: String; let done: Int; let count: Int }
                    self.event("progress", Update(name: name, done: done, count: count))
                }
            }
            guard var finished = result, token.finish() else { return }
            do {
                finished.snapshot = try SnapshotStore().record(finished)
            } catch {
                finished.snapshotError = true
            }
            let completed = finished
            DispatchQueue.main.async { [weak self] in
                guard let self, self.current === token else { return }
                var result = completed
                for index in result.apps.indices {
                    let paths = result.apps[index].paths
                    if let app = paths.first(where: { $0.category == StorageCategory.application.rawValue && ($0.path as NSString).pathExtension.lowercased() == "app" }) {
                        result.apps[index].icon = self.icon(at: app.path)
                    }
                }
                self.current = nil
                self.report = result
                self.event("result", result)
            }
        }
    }

    private func icon(at path: String) -> String? {
        let icon = NSWorkspace.shared.icon(forFile: path)
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 72, pixelsHigh: 72, bitsPerSample: 8,
                                            samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
              let context = NSGraphicsContext(bitmapImageRep: bitmap) else { return nil }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        context.imageInterpolation = .high
        icon.draw(in: NSRect(x: 0, y: 0, width: 72, height: 72), from: .zero, operation: .sourceOver, fraction: 1)
        NSGraphicsContext.restoreGraphicsState()
        guard let data = bitmap.representation(using: .png, properties: [:]) else { return nil }
        return "data:image/png;base64," + data.base64EncodedString()
    }

    private func chooseDirectory() {
        guard window.attachedSheet == nil else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.treatsFilePackagesAsDirectories = true
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false
        panel.prompt = "加入统计"
        panel.message = "选择要单独计量的软件或数据目录。已识别的子目录仍归入原软件。"
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let self else { return }
            var known = Set((self.report?.apps.flatMap { $0.paths.map(\.path) } ?? []) + self.custom.map { $0.url.path })
            var additions = 0
            for url in panel.urls {
                let root = url.standardizedFileURL
                guard known.insert(root.path).inserted else { continue }
                let name = root.pathExtension.lowercased() == "app" ? root.deletingPathExtension().lastPathComponent : root.lastPathComponent
                self.custom.append(CustomEntry(url: root, name: name.isEmpty ? root.path : name))
                additions += 1
            }
            guard additions > 0 else { self.event("toast", "所选目录已在统计范围内。"); return }
            self.saveCustom()
            self.startScan()
        }
    }

    private func saveCustom() {
        if let data = try? JSONEncoder().encode(custom) {
            UserDefaults.standard.set(data, forKey: preferencesKey)
        }
    }
}
