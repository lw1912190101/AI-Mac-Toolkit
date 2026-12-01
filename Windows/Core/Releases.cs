using System.Net;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace AIToolkit.Windows;

public sealed record WindowsRelease(Version Version, Uri Page);

public static partial class Releases
{
    [GeneratedRegex(@"^windows-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$",
        RegexOptions.CultureInvariant)]
    private static partial Regex StableTag();

    [GeneratedRegex(@"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$", RegexOptions.CultureInvariant)]
    private static partial Regex RepositoryName();

    public static async Task<WindowsRelease?> LatestAsync(HttpClient client, string repository,
        string architecture, CancellationToken token)
    {
        if (!RepositoryName().IsMatch(repository) || repository.Split('/')[1] is "." or "..")
            throw new ArgumentException("GitHub 仓库地址无效。", nameof(repository));
        if (architecture is not ("x64" or "arm64"))
            throw new ArgumentException("当前处理器架构缺少对应的 Windows 下载包。", nameof(architecture));

        var assetName = $"AI-Toolkit-Windows-{architecture}.zip";
        WindowsRelease? newest = null;
        for (int page = 1; ; page++)
        {
            using var request = new HttpRequestMessage(HttpMethod.Get,
                $"https://api.github.com/repos/{repository}/releases?per_page=100&page={page}");
            request.Headers.UserAgent.ParseAdd("AI-Toolkit-Windows/1.0");
            request.Headers.Accept.ParseAdd("application/vnd.github+json");
            using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, token)
                .ConfigureAwait(false);
            if (response.StatusCode is HttpStatusCode.Forbidden or HttpStatusCode.TooManyRequests)
                throw new HttpRequestException("GitHub 暂时限制了更新查询，请稍后再试。");
            response.EnsureSuccessStatusCode();
            using var body = await response.Content.ReadAsStreamAsync(token).ConfigureAwait(false);
            using var json = await JsonDocument.ParseAsync(body, cancellationToken: token).ConfigureAwait(false);
            if (json.RootElement.ValueKind != JsonValueKind.Array)
                throw new InvalidDataException("GitHub 返回了无法识别的更新信息。");
            foreach (var release in json.RootElement.EnumerateArray())
            {
                if (release.GetProperty("draft").GetBoolean() || release.GetProperty("prerelease").GetBoolean())
                    continue;
                var tag = release.GetProperty("tag_name").GetString() ?? "";
                if (!StableTag().IsMatch(tag) || !Version.TryParse(tag["windows-v".Length..], out var version))
                    continue;
                if (newest is not null && newest.Version >= version) continue;
                if (!release.GetProperty("assets").EnumerateArray()
                        .Any(asset => asset.GetProperty("name").GetString() == assetName)) continue;
                newest = new WindowsRelease(version, new Uri($"https://github.com/{repository}/releases/tag/{tag}"));
            }
            if (json.RootElement.GetArrayLength() < 100) return newest;
        }
    }
}
