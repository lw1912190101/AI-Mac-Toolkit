using System.Net;
using System.Text;
using System.Text.Json;

namespace AIToolkit.Windows;

internal static class UpdateTests
{
    private const string Repository = "example/toolkit";
    private static object Release(string tag, string asset = "x64", bool draft = false, bool prerelease = false) =>
        new { tag_name = tag, draft, prerelease, assets = new[] { new { name = $"AI-Toolkit-Windows-{asset}.zip" } } };

    private sealed class Feed(Func<HttpRequestMessage, HttpResponseMessage> serve) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            return Task.FromResult(serve(request));
        }
    }

    private static HttpResponseMessage Page(IEnumerable<object> items) => new(HttpStatusCode.OK)
        { Content = new StringContent(JsonSerializer.Serialize(items), Encoding.UTF8, "application/json") };

    public static async Task Run()
    {
        var first = Enumerable.Repeat(Release("v8.0.0"), 95).Concat(new[]
        {
            Release("windows-v1.2.0"), Release("windows-v7.0.0", draft: true),
            Release("windows-v8.0.0", prerelease: true), Release("windows-v99.0.0", "arm64"),
            Release("windows-v100.5.0-rc1")
        });
        using var mock = new HttpClient(new Feed(r =>
        {
            if (r.RequestUri?.Host != "api.github.com" || r.Headers.UserAgent.Count == 0)
                throw new Exception("Unexpected GitHub request");
            return r.RequestUri.Query.EndsWith("page=1", StringComparison.Ordinal)
                ? Page(first) : Page([Release("windows-v1.10.0"), Release("windows-v1.1.2")]);
        }));
        var latest = await Releases.LatestAsync(mock, Repository, "x64", default);
        if (latest?.Version != new Version(1, 10, 0) ||
            latest.Page.AbsoluteUri != "https://github.com/example/toolkit/releases/tag/windows-v1.10.0")
            throw new Exception("Expected latest stable Windows x64 release");
        var arm = await Releases.LatestAsync(mock, Repository, "arm64", default);
        if (arm?.Version != new Version(99, 0, 0)) throw new Exception("Expected ARM64 asset");
        using var empty = new HttpClient(new Feed(_ => Page([Release("v2.0.0")])));
        if (await Releases.LatestAsync(empty, Repository, "x64", default) is not null)
            throw new Exception("Mac releases crossed update channels");
        using var limited = new HttpClient(new Feed(_ => new HttpResponseMessage(HttpStatusCode.TooManyRequests)));
        try { await Releases.LatestAsync(limited, Repository, "x64", default); }
        catch (HttpRequestException e) when (e.Message.Contains("GitHub")) { return; }
        throw new Exception("Rate limit was reported as successful");
    }
}
