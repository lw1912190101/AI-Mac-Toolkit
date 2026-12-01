using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace AIToolkit.Windows;

internal static class StorageCatalog
{
    private sealed record Product(string Id, string Name, string[] Programs, string[] Profiles, string[] Home,
                                  string[]? Caches = null, string[]? Logs = null, string[]? Models = null,
                                  string[]? StoreFamilies = null, string[]? Npm = null);
    private static readonly Product[] Products =
    [
        new("codex", "Codex", ["Codex", @"OpenAI\Codex"], ["Codex", @"OpenAI\Codex"], [".codex"],
            [@".codex\cache", @".codex\tmp", @".codex\plugins\cache"], [@".codex\log", @".codex\logs"],
            StoreFamilies: ["OpenAI.Codex_2p2nqsd0c76g0"], Npm: [@"@openai\codex"]),
        new("antigravity", "Antigravity", ["Antigravity", "Antigravity IDE", @"Google\Antigravity"],
            ["Antigravity", "Antigravity IDE"], [".antigravity", ".antigravity-ide", @".gemini\antigravity", @".gemini\antigravity-ide", @".gemini\antigravity-backup"]),
        new("workbuddy", "WorkBuddy", ["WorkBuddy", @"Tencent\WorkBuddy"], ["WorkBuddy", @"Tencent\WorkBuddy"],
            [".workbuddy"], [@".workbuddy\cache"], [@".workbuddy\logs"]),
        new("claude", "Claude", ["Claude"], ["Claude"], [".claude", ".claude.json"], [@".claude\cache"], [@".claude\debug"],
            Npm: [@"@anthropic-ai\claude-code"]),
        new("chatgpt", "ChatGPT", ["ChatGPT"], ["ChatGPT"], [],
            StoreFamilies: ["OpenAI.ChatGPT-Desktop_2p2nqsd0c76g0"]),
        new("gemini", "Gemini", ["Gemini"], ["Gemini"], [".gemini"], [@".gemini\tmp"], Npm: [@"@google\gemini-cli"]),
        new("cursor", "Cursor", ["Cursor", "cursor"], ["Cursor"], [".cursor"]),
        new("windsurf", "Windsurf", ["Windsurf"], ["Windsurf"], [".windsurf", @".codeium\windsurf"]),
        new("ollama", "Ollama", ["Ollama"], ["Ollama"], [".ollama"], Logs: [@".ollama\logs"], Models: [@".ollama\models"]),
        new("lmstudio", "LM Studio", ["LM Studio", "lm-studio"], ["LM Studio"], [".lmstudio", @".cache\lm-studio"],
            Models: [@".lmstudio\models", @".cache\lm-studio\models"]),
        new("cherrystudio", "Cherry Studio", ["Cherry Studio"], ["CherryStudio", "Cherry Studio"], []),
        new("doubao", "豆包", ["Doubao", "豆包"], ["Doubao"], []),
        new("qianwen", "千问", ["Qianwen", "千问"], ["Qianwen"], []),
        new("deepseek", "DeepSeek Harness", ["DeepSeek Harness"], [@"@deepseek-ai\dsh-desktop"], [".dsh"])
    ];

    internal static List<StorageLocation> Discover(CancellationToken cancellation)
    {
        string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
        var prefixes = new[] { Path.Combine(local, "Programs"),
                               Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                               Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86) };
        return DiscoverIn(home, local, roaming, prefixes, StorePackages.Installations, Environment.GetEnvironmentVariable, cancellation);
    }

    internal static List<StorageLocation> DiscoverIn(string home, string local, string roaming, string[] prefixes,
        Func<string, List<string>> installations, Func<string, string?> environment, CancellationToken cancellation)
    {
        var roots = new List<StorageLocation>();
        var localDrives = new Dictionary<string, bool>(StringComparer.OrdinalIgnoreCase);
        foreach (var product in Products)
        {
            cancellation.ThrowIfCancellationRequested();
            void Add(string path, string category, bool registered = false)
            {
                if (!Path.IsPathFullyQualified(path) || path.StartsWith(@"\\", StringComparison.Ordinal)) return;
                string drive = Path.GetPathRoot(path)!;
                if (!localDrives.TryGetValue(drive, out bool allowed))
                    localDrives[drive] = allowed = new DriveInfo(drive).DriveType != DriveType.Network;
                if (!allowed) return;
                // A registered Store package can have protected metadata. Preserve
                // its exact path so the scanner can report incomplete coverage.
                if (registered || Directory.Exists(path) || File.Exists(path))
                    roots.Add(new(product.Id, product.Name, false, path, category));
            }
            void Profile(string path)
            {
                Add(path, "data");
                foreach (var cache in new[] { "Cache", "Code Cache", "GPUCache", "CachedData", "CachedExtensions",
                                               "CachedExtensionVSIXs", "DawnGraphiteCache", "DawnWebGPUCache" })
                    Add(Path.Combine(path, cache), "cache");
                Add(Path.Combine(path, "logs"), "logs");
            }
            foreach (string prefix in prefixes.Where(p => !string.IsNullOrWhiteSpace(p)))
                foreach (string program in product.Programs) Add(Path.Combine(prefix, program), "application");
            foreach (string family in product.StoreFamilies ?? [])
            {
                foreach (string install in installations(family)) Add(install, "application", true);
                var state = Path.Combine(local, "Packages", family);
                Add(state, "data");
                Add(Path.Combine(state, "TempState"), "cache");
                foreach (string profile in product.Profiles)
                    foreach (string parent in new[] { "Local", "Roaming" })
                        Profile(Path.Combine(state, "LocalCache", parent, profile));
            }
            foreach (string profile in product.Profiles)
            {
                Profile(Path.Combine(roaming, profile));
                Profile(Path.Combine(local, profile));
            }
            foreach (string entry in product.Home) Add(Path.Combine(home, entry), "data");
            foreach (string entry in product.Caches ?? []) Add(Path.Combine(home, entry), "cache");
            foreach (string entry in product.Logs ?? []) Add(Path.Combine(home, entry), "logs");
            foreach (string entry in product.Models ?? []) Add(Path.Combine(home, entry), "models");
            foreach (string package in product.Npm ?? [])
                Add(Path.Combine(roaming, "npm", "node_modules", package), "application");
            var variable = product.Id switch { "codex" => "CODEX_HOME", "ollama" => "OLLAMA_MODELS", _ => null };
            if (variable != null && environment(variable) is { Length: > 0 } value)
            {
                string path;
                try { path = StorageScanner.Normalize(value); } catch (ArgumentException) { continue; }
                if (!StorageScanner.Names.Equals(path, home) && !StorageScanner.Names.Equals(path, Path.GetPathRoot(path)))
                    Add(path, product.Id == "ollama" ? "models" : "data");
            }
        }
        return roots;
    }

    // Ask the OS for packages registered to this user. Never enumerate the
    // protected WindowsApps parent or trust a similarly named install folder.
    internal static class StorePackages
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int GetPackagesByPackageFamily(string family, ref uint count, IntPtr names,
                                                             ref uint chars, IntPtr buffer);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int GetPackagePathByFullName(string fullName, ref uint chars, StringBuilder? path);

        internal static List<string> Installations(string family)
        {
            var paths = new List<string>();
            uint count = 0, chars = 0;
            var status = GetPackagesByPackageFamily(family, ref count, IntPtr.Zero, ref chars, IntPtr.Zero);
            if (status != 122 || count == 0 || count > 512 || chars > 1_000_000) return paths;
            var names = Marshal.AllocHGlobal(checked((int)count * IntPtr.Size));
            var buffer = Marshal.AllocHGlobal(checked((int)chars * sizeof(char)));
            try
            {
                if (GetPackagesByPackageFamily(family, ref count, names, ref chars, buffer) != 0) return paths;
                for (int i = 0; i < count; i++)
                {
                    var full = Marshal.PtrToStringUni(Marshal.ReadIntPtr(names, i * IntPtr.Size));
                    if (full == null) continue;
                    uint length = 0;
                    if (GetPackagePathByFullName(full, ref length, null) != 122 || length == 0 || length > 32768) continue;
                    var path = new StringBuilder((int)length);
                    if (GetPackagePathByFullName(full, ref length, path) == 0) paths.Add(path.ToString());
                }
            }
            finally { Marshal.FreeHGlobal(names); Marshal.FreeHGlobal(buffer); }
            return paths;
        }
    }
}
