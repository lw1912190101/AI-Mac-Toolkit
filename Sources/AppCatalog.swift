import Darwin
import Foundation

enum StorageCategory: String, CaseIterable, Hashable {
    case application, data, cache, logs, models

    var title: String {
        switch self {
        case .application: return "程序"
        case .data: return "用户数据"
        case .cache: return "缓存"
        case .logs: return "日志"
        case .models: return "模型"
        }
    }
}

struct CatalogPath: Hashable {
    let url: URL
    let category: StorageCategory
}

struct CatalogApp: Hashable {
    let id: String
    let name: String
    let paths: [CatalogPath]
}

enum AppCatalog {
    private struct Product {
        let id: String
        let name: String
        let bundles: [String]
        let identifiers: [String]
        var extraIdentifiers: [String] = []
        var profiles: [String] = []
        var data: [String] = []
        var caches: [String] = []
        var logs: [String] = []
        var models: [String] = []
        var programs: [String] = []
        var systemPrograms: [String] = []
        var editorExtensions: [String] = []
        var brew: [String] = []
        var npm: [String] = []
        var binaries: [String] = []
    }

    private static let products: [Product] = [
        Product(id: "codex", name: "Codex", bundles: ["Codex", "Codex Computer Use"],
                identifiers: ["com.openai.codex", "com.openai.sky.CUAService"],
                extraIdentifiers: ["com.openai.sky.CUAService.cli"],
                profiles: ["Codex", "OpenAI/Codex"],
                data: [".codex", "Library/Group Containers/2DC432GLL2.com.openai.codex.notifications",
                       "Library/Group Containers/2DC432GLL2.com.openai.sky.CUAService",
                       "Library/Application Scripts/2DC432GLL2.com.openai.sky.CUAService"],
                caches: [".codex/cache", ".codex/tmp", ".codex/plugins/cache", ".cache/codex-runtimes", "Library/Caches/Codex"],
                logs: [".codex/log", ".codex/logs", "Library/Logs/Codex"],
                systemPrograms: ["/Library/Application Support/CodexComputerUseAuthorizationPlugin",
                                 "/Library/Security/SecurityAgentPlugins/CodexComputerUseAuthorizationPlugin.bundle"],
                editorExtensions: ["openai.chatgpt", "openai.codex-audio"],
                brew: ["Caskroom/codex", "Caskroom/codex-app", "Cellar/codex"],
                npm: ["@openai/codex", "@openai/codex-darwin-arm64", "@openai/codex-darwin-x64"], binaries: ["codex"]),
        Product(id: "antigravity", name: "Antigravity", bundles: ["Antigravity", "Antigravity IDE"],
                identifiers: ["com.google.antigravity", "com.google.antigravity-ide"],
                profiles: ["antigravity", "Antigravity IDE"],
                data: [".antigravity", ".antigravity-ide", ".gemini/antigravity", ".gemini/antigravity-ide", ".gemini/antigravity-backup"],
                caches: ["Library/Caches/antigravity", "Library/Caches/Antigravity IDE"],
                logs: ["Library/Logs/Antigravity", "Library/Logs/Antigravity IDE"]),
        Product(id: "workbuddy", name: "WorkBuddy", bundles: ["WorkBuddy"],
                identifiers: ["com.tencent.workbuddy.mac", "com.workbuddy.workbuddy"],
                extraIdentifiers: ["com.tencent.workbuddy.mac.WechatShare", "com.workbuddy.autoclicker"],
                profiles: ["WorkBuddy"],
                data: [".workbuddy", ".workbuddy-key-fallback"], caches: [".workbuddy/cache", "Library/Caches/WorkBuddy"],
                logs: [".workbuddy/logs", "Library/Logs/WorkBuddy"]),
        Product(id: "chatgpt", name: "ChatGPT", bundles: ["ChatGPT"], identifiers: ["com.openai.chat"],
                profiles: ["ChatGPT"], caches: ["Library/Caches/ChatGPT"], logs: ["Library/Logs/ChatGPT"]),
        Product(id: "claude", name: "Claude", bundles: ["Claude", "Claude Code URL Handler"],
                identifiers: ["com.anthropic.claudefordesktop", "com.anthropic.claude-code-url-handler"],
                profiles: ["Claude"], data: [".claude", ".claude.json", ".local/state/claude"],
                caches: [".claude/cache", ".cache/claude", ".cache/claude-cli-nodejs", "Library/Caches/Claude"],
                logs: [".claude/debug", "Library/Logs/Claude"],
                programs: [".local/share/claude/versions"], editorExtensions: ["anthropic.claude-code"],
                brew: ["Caskroom/claude-code", "Cellar/claude-code"],
                npm: ["@anthropic-ai/claude-code", "@anthropic-ai/claude-code-darwin-arm64", "@anthropic-ai/claude-code-darwin-x64"], binaries: ["claude"]),
        Product(id: "gemini", name: "Gemini", bundles: ["Gemini"], identifiers: ["com.google.GeminiMacOS"],
                extraIdentifiers: ["com.google.GeminiMacOS.launcher", "com.google.GeminiMacOS.WidgetExtension",
                                   "com.google.GeminiMacOS.FinderSync", "com.google.GeminiMacOS.shareddata"],
                data: [".gemini", "Library/Group Containers/group.com.google.gemini", "Library/Application Scripts/group.com.google.gemini"],
                caches: [".gemini/tmp"], logs: ["Library/Logs/Gemini"], brew: ["Cellar/gemini-cli"], npm: ["@google/gemini-cli"], binaries: ["gemini"]),
        Product(id: "deepseek", name: "DeepSeek Harness", bundles: ["DeepSeek Harness"], identifiers: ["com.deepseek.dsh"],
                profiles: ["@deepseek-ai/dsh-desktop"], data: [".dsh"],
                caches: ["Library/Caches/@deepseek-aidsh-desktop-updater"], logs: ["Library/Logs/DeepSeek Harness"],
                npm: ["@deepseek-ai/dsh"], binaries: ["dsh"]),
        Product(id: "doubao", name: "豆包", bundles: ["Doubao", "豆包"], identifiers: ["com.bot.pc.doubao"],
                extraIdentifiers: ["com.bot.pc.doubao.FinderSyncExtension"],
                profiles: ["Doubao"], caches: ["Library/Caches/Doubao"], logs: ["Library/Logs/Doubao"]),
        Product(id: "qianwen", name: "千问", bundles: ["Qianwen", "千问"], identifiers: ["com.alibaba.tongyi"],
                extraIdentifiers: ["com.qianwen.macinstaller"], profiles: ["Qianwen"],
                caches: ["Library/Caches/Qianwen"], logs: ["Library/Logs/Qianwen"]),
        Product(id: "cursor", name: "Cursor", bundles: ["Cursor"], identifiers: ["com.todesktop.230313mzl4w4u92"],
                profiles: ["Cursor"], data: [".cursor"], caches: ["Library/Caches/Cursor"], logs: ["Library/Logs/Cursor"]),
        Product(id: "windsurf", name: "Windsurf", bundles: ["Windsurf"], identifiers: ["com.exafunction.windsurf"],
                profiles: ["Windsurf"], data: [".windsurf", ".codeium/windsurf"], caches: ["Library/Caches/Windsurf"], logs: ["Library/Logs/Windsurf"]),
        Product(id: "ollama", name: "Ollama", bundles: ["Ollama"], identifiers: ["com.ollama.ollama"],
                profiles: ["Ollama"], data: [".ollama"], caches: ["Library/Caches/Ollama"], logs: [".ollama/logs", "Library/Logs/Ollama"],
                models: [".ollama/models"], brew: ["Cellar/ollama"], binaries: ["ollama"]),
        Product(id: "lmstudio", name: "LM Studio", bundles: ["LM Studio"], identifiers: [],
                profiles: ["LM Studio"], data: [".lmstudio", ".cache/lm-studio"],
                caches: [".lmstudio/cache", "Library/Caches/LM Studio"], logs: [".lmstudio/logs", "Library/Logs/LM Studio"],
                models: [".lmstudio/models", ".cache/lm-studio/models"]),
        Product(id: "cherrystudio", name: "Cherry Studio", bundles: ["Cherry Studio"], identifiers: ["com.kangfenmao.CherryStudio"],
                profiles: ["CherryStudio", "Cherry Studio"], logs: ["Library/Logs/CherryStudio"]),
        Product(id: "clawd", name: "Clawd on Desk", bundles: ["Clawd on Desk"], identifiers: ["com.clawd.on-desk"],
                profiles: ["clawd-on-desk"], data: [".clawd"], caches: ["Library/Caches/clawd-on-desk-updater"],
                logs: ["Library/Logs/Clawd on Desk"])
    ]

    private struct InstalledBundle {
        let url: URL
        let identifier: String?
    }

    private static func children(of url: URL) -> [URL] {
        (try? FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])) ?? []
    }

    private static func status(of url: URL) -> stat? {
        var info = stat()
        return lstat(url.path, &info) == 0 ? info : nil
    }

    private static func isDirectory(_ url: URL) -> Bool {
        guard let info = status(of: url) else { return false }
        return (info.st_mode & S_IFMT) == S_IFDIR
    }

    private static func installedBundles(in directories: [URL]) -> [String: [InstalledBundle]] {
        var byIdentifier: [String: String] = [:]
        var byName: [String: String] = [:]
        for product in products {
            for identifier in product.identifiers { byIdentifier[identifier.lowercased()] = product.id }
            for name in product.bundles { byName[name.lowercased()] = product.id }
        }
        var result: [String: [InstalledBundle]] = [:]
        for directory in directories {
            for item in children(of: directory) {
                let candidates: [URL]
                if item.pathExtension.lowercased() == "app" {
                    candidates = [item]
                } else if item.pathExtension.isEmpty && isDirectory(item) {
                    candidates = children(of: item).filter { $0.pathExtension.lowercased() == "app" }
                } else { continue }
                for appURL in candidates {
                    guard isDirectory(appURL) else { continue }
                    let id = Bundle(url: appURL)?.bundleIdentifier
                    let name = appURL.deletingPathExtension().lastPathComponent.lowercased()
                    // A renamed app keeps its bundle ID. In particular, some Codex builds are named ChatGPT.app.
                    if let product = id.flatMap({ byIdentifier[$0.lowercased()] }) ?? byName[name] {
                        result[product, default: []].append(InstalledBundle(url: appURL, identifier: id))
                    }
                }
            }
        }
        return result
    }

    private static func nodePackageRoots(home: URL, brewRoots: [URL]) -> [URL] {
        let fixed = [".npm-global/lib/node_modules", ".local/lib/node_modules", ".volta/tools/shared"]
        var roots = brewRoots.map { $0.appendingPathComponent("lib/node_modules") } + fixed.map { home.appendingPathComponent($0) }
        for versions in [".nvm/versions/node", ".asdf/installs/nodejs", ".local/share/mise/installs/node", ".volta/tools/image/node"] {
            roots += children(of: home.appendingPathComponent(versions)).map { $0.appendingPathComponent("lib/node_modules") }
        }
        for versions in [".local/share/fnm/node-versions", "Library/Application Support/fnm/node-versions"] {
            roots += children(of: home.appendingPathComponent(versions)).map { $0.appendingPathComponent("installation/lib/node_modules") }
        }
        return roots
    }

    private static func editorPackages(home: URL) -> [String: [URL]] {
        let known = Set(products.flatMap(\.editorExtensions))
        var result: [String: [URL]] = [:]
        for relative in [".vscode/extensions", ".vscode-insiders/extensions"] {
            for url in children(of: home.appendingPathComponent(relative)) {
                let name = url.lastPathComponent.lowercased()
                guard known.contains(where: { name.hasPrefix($0 + "-") }), isDirectory(url),
                      let data = try? Data(contentsOf: url.appendingPathComponent("package.json")),
                      let metadata = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let publisher = metadata["publisher"] as? String,
                      let extensionName = metadata["name"] as? String else { continue }
                let identifier = (publisher + "." + extensionName).lowercased()
                if known.contains(identifier) { result[identifier, default: []].append(url) }
            }
        }
        return result
    }

    // Nested roots are intentional. The scanner gives the more specific root ownership of its entire subtree.
    static func discover() -> [CatalogApp] {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let brewRoots = [URL(fileURLWithPath: "/opt/homebrew"), URL(fileURLWithPath: "/usr/local")]
        let npmRoots = nodePackageRoots(home: home, brewRoots: brewRoots)
        let extensions = editorPackages(home: home)
        let installed = installedBundles(in: [URL(fileURLWithPath: "/Applications"), home.appendingPathComponent("Applications")])
        return products.map { product in
            var paths: [CatalogPath] = []
            var seen: Set<FileIdentity> = []
            func add(_ url: URL, _ category: StorageCategory) {
                guard let info = status(of: url) else { return }
                let identity = FileIdentity(device: info.st_dev, inode: info.st_ino)
                if seen.insert(identity).inserted {
                    // Match the names that the filesystem enumerator will see even on case-insensitive volumes.
                    let canonical = try? url.resourceValues(forKeys: [.canonicalPathKey]).canonicalPath
                    let actual = canonical.map { URL(fileURLWithPath: $0) } ?? url.standardizedFileURL
                    paths.append(CatalogPath(url: actual, category: category))
                }
            }
            func addHome(_ relative: String, _ category: StorageCategory) { add(home.appendingPathComponent(relative), category) }
            let bundles = (installed[product.id] ?? []).sorted {
                let left = $0.identifier.flatMap(product.identifiers.firstIndex(of:)) ?? product.identifiers.count
                let right = $1.identifier.flatMap(product.identifiers.firstIndex(of:)) ?? product.identifiers.count
                return left != right ? left < right : $0.url.path < $1.url.path
            }
            for bundle in bundles { add(bundle.url, .application) }
            let identifiers = Set(product.identifiers + product.extraIdentifiers + bundles.compactMap(\.identifier))
            let profiles = product.profiles + identifiers.sorted()
            for profile in profiles {
                let base = home.appendingPathComponent("Library/Application Support").appendingPathComponent(profile)
                add(base, .data)
                if isDirectory(base) {
                    for cache in ["Cache", "Caches", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache",
                                  "CachedData", "CachedExtensionVSIXs", "CachedExtensions", "CachedProfilesData", "CachedConfigurations"] {
                        add(base.appendingPathComponent(cache), .cache)
                    }
                    add(base.appendingPathComponent("logs"), .logs)
                }
            }
            for identifier in identifiers.sorted() {
                for directory in ["Containers", "Application Scripts", "HTTPStorages", "WebKit"] {
                    addHome("Library/\(directory)/\(identifier)", .data)
                }
                addHome("Library/HTTPStorages/\(identifier).binarycookies", .data)
                addHome("Library/Saved Application State/\(identifier).savedState", .data)
                addHome("Library/Preferences/\(identifier).plist", .data)
                addHome("Library/Caches/\(identifier)", .cache)
                addHome("Library/Caches/\(identifier).ShipIt", .cache)
                addHome("Library/Logs/\(identifier)", .logs)
            }
            for relative in product.data { addHome(relative, .data) }
            for relative in product.caches { addHome(relative, .cache) }
            for relative in product.logs { addHome(relative, .logs) }
            for relative in product.models { addHome(relative, .models) }
            for relative in product.programs { addHome(relative, .application) }
            for absolute in product.systemPrograms { add(URL(fileURLWithPath: absolute), .application) }
            for identifier in product.editorExtensions {
                for url in extensions[identifier, default: []] { add(url, .application) }
            }
            for root in brewRoots {
                for name in product.brew { add(root.appendingPathComponent(name), .application) }
            }
            for root in npmRoots {
                for name in product.npm { add(root.appendingPathComponent(name), .application) }
            }
            let binRoots = brewRoots.map { $0.appendingPathComponent("bin") } + [home.appendingPathComponent(".local/bin")]
            for root in binRoots {
                for name in product.binaries {
                    let bin = root.appendingPathComponent(name)
                    // Package roots include their executables. Keep only independent executable files here.
                    guard let info = status(of: bin), (info.st_mode & S_IFMT) == S_IFREG, (info.st_mode & 0o111) != 0 else { continue }
                    if !paths.contains(where: { bin.path.hasPrefix($0.url.path + "/") }) { add(bin, .application) }
                }
            }
            return CatalogApp(id: product.id, name: product.name, paths: paths)
        }
    }

    private struct FileIdentity: Hashable {
        let device: dev_t
        let inode: ino_t
    }
}
