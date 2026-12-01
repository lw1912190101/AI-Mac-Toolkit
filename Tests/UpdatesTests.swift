#if UPDATE_CHECKER_TESTING
import Foundation

private final class UpdateFixtureProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        guard let url = request.url, url.host == "api.github.com",
              url.pathComponents.count == 6, url.pathComponents[1] == "repos",
              url.pathComponents[2] == "owner", url.pathComponents[4] == "releases", url.pathComponents[5] == "latest",
              request.httpMethod == "GET", request.value(forHTTPHeaderField: "Accept") == "application/vnd.github+json" else {
            fatalError("Unexpected request in update checker fixture")
        }
        var status = 200
        var headers: [String: String] = [:]
        var responseURL = url
        var json: [String: Any] = ["tag_name": "v1.12.0", "draft": false, "prerelease": false,
                                   "html_url": "https://example.invalid/other-project"]
        switch url.pathComponents[3] {
        case "stable": break
        case "with-build": json["tag_name"] = "v1.12.0+2025.12"
        case "empty": status = 404
        case "limited": status = 403; headers["X-RateLimit-Remaining"] = "0"
        case "secondary": status = 403; json = ["message": "You have exceeded a secondary rate limit."]
        case "retry": status = 403; headers["Retry-After"] = "15"
        case "many": status = 429
        case "denied": status = 403
        case "moved": status = 301; headers["Location"] = "https://github.com/another/repo"
        case "server": status = 503
        case "draft": json["draft"] = true
        case "beta": json["prerelease"] = true
        case "beta-tag": json["tag_name"] = "v2.0.0-rc.10"
        case "bad-tag": json["tag_name"] = "release-candidate"
        case "empty-data": json = [:]
        case "wrong-host": responseURL = URL(string: "https://example.invalid/")!
        case "offline":
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        default: fatalError("Unknown fixture")
        }
        let http = HTTPURLResponse(url: responseURL, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
        let body = try! JSONSerialization.data(withJSONObject: json)
        client?.urlProtocol(self, didReceive: http, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
}

@main
private enum UpdatesTests {
    static func main() async throws {
        let slug = "some-user/AI-Mac.Toolkit_1"
        let repo = UpdateRepository(slug)!
        for input in [slug, slug + ".git", slug + "/", "https://github.com/" + slug + ".git/", "  https://github.com/" + slug + "  "] {
            precondition(UpdateRepository(input) == repo, input)
        }
        for input in ["", "/", "owner", "owner//repo", "/owner/repo", "a/b/c", "../repo", "owner/..",
                      "a--b/repo", "owner/re po", "owner/evil?next=1", "git@github.com:owner/repo.git",
                      "https://github.com.evil.invalid/owner/repo", "http://github.com/owner/repo",
                      "https://u@github.com/owner/repo", "https://github.com:88/owner/repo",
                      "https://github.com/owner/repo?x", "https://github.com/owner/repo#x",
                      "https://github.com/owner/%2E%2E", "https://github.com//owner/repo", "https://github.com/owner/repo/releases"] {
            precondition(UpdateRepository(input) == nil, input)
        }

        func v(_ text: String) -> ReleaseVersion { ReleaseVersion(text)! }
        precondition(v("v1.0.0") == v("1"))
        precondition(v("1.0.0+001") == v("1.0.0+dev.sha.23"))
        precondition(v("1.2.9") < v("1.2.10") && v("1.2.10") < v("1.10"))
        precondition(v("1.0.0.11") > v("1.0.0.9"))
        precondition(v("199999999999999999999999999") > v("99999999999999999999999999"))
        let semver = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2",
                      "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0"]
        for (a, b) in zip(semver, semver.dropFirst()) { precondition(v(a) < v(b), a) }
        for invalid in ["", "v", "dev", "1..0", "1.01.3", "1.2.", "+", "1-",
                        "1+a+b", "1-01", "1.0-rc..1", "1.0+", "v1.0+bad/meta", "1.0.0\n"] {
            precondition(ReleaseVersion(invalid) == nil, invalid)
        }

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UpdateFixtureProtocol.self]
        let client = ReleaseClient(configuration: configuration)
        func check(_ fixture: String, _ version: String = "1.2.0") async throws -> UpdateResult {
            try await client.check(UpdateRepository("owner/" + fixture)!, currentVersion: version)
        }
        let newer = try await check("stable")
        precondition(newer == .available(tag: "v1.12.0", url: URL(string: "https://github.com/owner/stable/releases/tag/v1.12.0")!))
        let build = try await check("with-build")
        precondition(build == .available(tag: "v1.12.0+2025.12", url: URL(string: "https://github.com/owner/with-build/releases/tag/v1.12.0+2025.12")!))
        for local in ["1.12", "v1.12.0+build", "2.0"] {
            let result = try await check("stable", local)
            precondition(result == .current(latest: "v1.12.0"))
        }
        let fromBeta = try await check("stable", "1.12.0-rc.1")
        precondition(fromBeta == newer)
        let scenarios: [(String, UpdateProblem)] = [
            ("empty", .unavailable), ("limited", .rateLimited), ("secondary", .rateLimited), ("retry", .rateLimited),
            ("many", .rateLimited), ("denied", .denied), ("moved", .moved), ("server", .http(503)), ("draft", .unavailable),
            ("beta", .unavailable), ("beta-tag", .unavailable), ("bad-tag", .invalidTag), ("empty-data", .invalidResponse),
            ("wrong-host", .invalidResponse)
        ]
        for (fixture, expected) in scenarios {
            do { _ = try await check(fixture); fatalError("Expected \(expected) for \(fixture)") }
            catch let error as UpdateProblem { precondition(error == expected, fixture) }
        }
        do { _ = try await check("stable", "development"); fatalError("Expected bad local version") }
        catch let error as UpdateProblem { precondition(error == .invalidLocalVersion) }
        do { _ = try await check("offline"); fatalError("Expected an offline error") }
        catch let error as URLError { precondition(error.code == .notConnectedToInternet) }
        print("GitHub update checks passed (repository, version, response and offline fixtures).")
    }
}
#endif
