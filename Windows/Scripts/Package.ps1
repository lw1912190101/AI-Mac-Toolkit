[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('x64', 'arm64')][string]$Architecture,
    [string]$Repository = 'lw1912190101/AI-Mac-Toolkit',
    [string]$Version = ''
)
$ErrorActionPreference = 'Stop'
$windowsRoot = Split-Path $PSScriptRoot -Parent
if (!$Version) {
    $Version = ([xml](Get-Content -Raw (Join-Path $windowsRoot 'Directory.Build.props'))).Project.PropertyGroup.Version
}
$artifactDir = Join-Path $windowsRoot 'artifacts'
$rid = "win-$Architecture"
$staging = Join-Path ([IO.Path]::GetTempPath()) ("ai-toolkit-publish-" + [Guid]::NewGuid())
$package = Join-Path $staging 'package'
try {
    [void](New-Item -ItemType Directory -Path $package -Force)
    [void](New-Item -ItemType Directory -Path $artifactDir -Force)
    dotnet publish (Join-Path $windowsRoot 'Desktop/AIToolkit.Windows.csproj') -c Release -r $rid --self-contained true -o $package "-p:Version=$Version" "-p:GitHubRepository=$Repository" -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -p:EnableCompressionInSingleFile=true -p:DebugSymbols=false -p:DebugType=None
    if ($LASTEXITCODE -ne 0) { throw 'dotnet publish failed' }

    # Copy the notices from the exact redistributable runtime packs resolved by the SDK.
    $assets = Get-Content -Raw (Join-Path $windowsRoot 'Desktop/obj/project.assets.json') | ConvertFrom-Json -AsHashtable
    foreach ($name in @("Microsoft.NETCore.App.Runtime.$rid", "Microsoft.WindowsDesktop.App.Runtime.$rid")) {
        $runtime = @($assets.project.frameworks.Values | ForEach-Object { $_.downloadDependencies } | Where-Object { $_.name -eq $name }) | Select-Object -First 1
        if (!$runtime) { throw "No resolved version for runtime pack $name" }
        $versionNumber = $runtime.version.Trim('[', ']').Split(',')[0].Trim()
        $packDir = $assets.packageFolders.Keys | ForEach-Object { Join-Path $_ "$($name.ToLowerInvariant())/$versionNumber" } | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (!$packDir) { throw "Missing runtime files for $name $versionNumber" }
        $notices = @(Get-ChildItem -File $packDir | Where-Object { $_.Name -match '^(license|third[-.]?party[-.]?notices)(\..*)?$' })
        if (!$notices.Count) { throw "Missing license in $packDir" }
        $dest = Join-Path $package "LICENSES/$name"
        [void](New-Item -ItemType Directory -Path $dest -Force)
        $notices | Copy-Item -Destination $dest
    }
    if (!(Test-Path (Join-Path $package 'AI-Toolkit-Windows.exe'))) { throw 'Missing Windows executable' }
    $zip = Join-Path $artifactDir "AI-Toolkit-Windows-$Architecture.zip"
    Compress-Archive -Path "$package/*" -DestinationPath $zip -CompressionLevel Optimal -Force
    Write-Host $zip
} finally {
    if (Test-Path $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}
