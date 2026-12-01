using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;

namespace AIToolkit.Windows;

internal static class UpdateService
{
    private static readonly HttpClient Client = new();
    private static readonly Assembly Assembly = typeof(UpdateService).Assembly;
    internal static Version CurrentVersion
    {
        get
        {
            var version = Assembly.GetName().Version!;
            return new Version(version.Major, version.Minor, version.Build);
        }
    }

    public static async Task CheckAsync(IWin32Window owner, CancellationToken token)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(token);
        timeout.CancelAfter(TimeSpan.FromSeconds(25));
        try
        {
            string repository = Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
                .Single(a => a.Key == "GitHubRepository").Value!;
            var architecture = RuntimeInformation.OSArchitecture.ToString().ToLowerInvariant();
            var latest = await Releases.LatestAsync(Client, repository, architecture, timeout.Token);
            token.ThrowIfCancellationRequested();
            if (latest is not null && latest.Version > CurrentVersion)
            {
                if (MessageBox.Show(owner,
                    $"当前为 Windows {CurrentVersion}，已有新版 {latest.Version}。\n\n打开 GitHub 发布页下载 {architecture} 版？",
                    "发现 Windows 新版本", MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes)
                    Process.Start(new ProcessStartInfo(latest.Page.AbsoluteUri) { UseShellExecute = true });
                return;
            }
            var message = latest is null ? "暂未找到适用于本机的 Windows 正式版。"
                : latest.Version == CurrentVersion ? $"当前已是最新的 Windows 版（{CurrentVersion}）。"
                : $"当前 Windows 版本为 {CurrentVersion}，GitHub 上最新的正式版为 {latest.Version}。";
            MessageBox.Show(owner, message, "检查更新", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception ex)
        {
            if (token.IsCancellationRequested) return;
            string detail = ex is OperationCanceledException ? "连接 GitHub 超时，请稍后重试。" : ex.Message;
            MessageBox.Show(owner, detail, "检查更新失败", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}
