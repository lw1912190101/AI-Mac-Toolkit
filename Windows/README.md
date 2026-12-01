# AI 空间与迁移 · Windows

在 Windows 上查看 Codex、Antigravity、WorkBuddy 等 AI 软件的本地占用，比较两次扫描之间的变化，并在两台 Windows 电脑之间迁移受支持的 Codex 与 Antigravity 本地聊天数据。

## 下载与运行

在 [Windows 发布列表](https://github.com/lw1912190101/AI-Mac-Toolkit/releases?q=windows-v) 打开最新的 Windows 正式版，按“设置 → 系统 → 系统信息 → 系统类型”选择便携包。

| 系统类型 | 下载文件 |
| --- | --- |
| 基于 x64 的处理器（Intel 或 AMD） | `AI-Toolkit-Windows-x64.zip` |
| 基于 ARM64 的处理器（例如 Snapdragon） | `AI-Toolkit-Windows-arm64.zip` |

解压 ZIP，然后双击 `AI-Toolkit-Windows.exe`。包内含 .NET 运行环境，使用普通 Windows 账户即可。此版本未使用 Authenticode 签名，Windows 可能显示“未知发布者”。每次发布均附带 `SHA256SUMS-Windows.txt`。可在 PowerShell 中运行以下命令，并与对应文件名的校验值核对。

```powershell
Get-FileHash .\AI-Toolkit-Windows-x64.zip -Algorithm SHA256
```

## 空间盘点

打开后会扫描本机可识别的软件。选择软件可查看程序、用户数据、缓存、日志或模型的路径与大小，使用“添加目录”加入另一个本地模型库或安装目录。两种计量分别显示文件系统分配给文件的空间和文件长度。硬链接只计一次，受限目录、云端占位文件和重解析点会影响可测范围。

首次完成扫描会保存基准，之后可查看各软件及目录的增减。只有两次都能完整计量、且范围一致的目录才进入增减合计。快照和手动添加的路径存放在当前账户的 `%LOCALAPPDATA%\AI-Mac-Toolkit\Windows`。

![Windows 空间盘点界面，图中为测试数据](../Docs/windows-storage.png)

## 在两台 Windows 电脑之间迁移

1. 在旧电脑退出 Codex、Antigravity 及相关命令行会话。在“备份与迁移”中创建 `.aitbackup`，设置密码并妥善保存。备份会统计支持的本地文件，并在写完后重新打开核验。
2. 将备份复制到新电脑，使用“核验备份”检查密码、加密数据和逐文件 SHA-256，再预览目标位置及同名文件数量。
3. 确认预览后执行恢复。同名文件的原件会保存在本地恢复事务中。数据库按文件恢复，目标机已有聊天索引会随同名数据库一同替换。若目标机已有重要聊天，可先为它单独创建一份备份。
4. 用原账号打开相应软件，抽查一条近期聊天、归档记录和附件，在恢复管理中记录结果。恢复管理也可撤销最近一次恢复，或处理被中断的操作。

Codex 范围包括标准目录中的常规和归档会话记录、支持的附件及会话索引。Antigravity 和 Antigravity IDE 范围包括支持的本地会话文件、摘要库和文字记录。统计以匹配到的文件为单位。账号和登录凭据、云端内容、工作项目及 WorkBuddy 聊天均不在此版本的迁移范围。如果 Codex 把数据或 SQLite 索引重定向到支持范围之外，应用会提示相关路径。存在活动的 SQLite 日志时，请先正常打开并退出相应应用，再重新备份。请保留数据库的日志文件。聊天内容本身可能含私人信息，请妥善保存密码。软件不能找回遗失的密码。

Windows 使用 `.aitbackup`，采用 AES-256-GCM 分块加密和 PBKDF2-SHA256 密钥派生。Mac 版使用 macOS 稀疏磁盘映像 `.sparseimage`，两种格式当前不能互相导入。应用数据库记录的旧绝对路径及外部附件，在目标电脑上可能需要重新关联。

## 检查更新

点击窗口右上角“检查更新”。应用从 GitHub 获取带有本机架构下载包的最新 `windows-vX.Y.Z` 正式版，由你选择是否打开发布页。空间盘点和迁移在本机执行。更新查询只向 GitHub 请求公开发布信息。

## 从源码构建

在 Windows 上安装 .NET 10 SDK。以下命令在仓库根目录的 PowerShell 7 中运行。

```powershell
dotnet run -c Release --project Windows/Tests
dotnet run -c Release --no-build --project Windows/Tests -- --ui-smoke
./Windows/Scripts/Package.ps1 -Architecture x64
```

将架构改为 `arm64` 可生成 ARM64 包。ZIP 位于 `Windows/artifacts/`。维护 fork 时可传入 `-Repository OWNER/REPO` 设置更新源。发布前，更新 `Windows/Directory.Build.props` 中的版本与 `Windows/ReleaseNotes.md` 中的说明。推送对应的 `windows-vX.Y.Z` 标签后，GitHub Actions 会在两种原生架构测试、打包、从 ZIP 启动应用，两项均通过后才发布。
