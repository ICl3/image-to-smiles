# 安全说明与杀毒软件误报排查

本文件说明「图片转 SMILES」在电脑上做了什么、没做什么，以及遇到杀毒软件拦截时怎样判断和反馈。**我们不会承诺“绝对不被误报”**：这个项目没有购买商业代码签名证书，也不打算靠“免杀包装”躲检测；能做的是减少可疑行为、把权限写清楚、让每个发布包可校验。

## 这个软件是什么

- 一个本地小工具：把有机化学键线式截图识别成 SMILES，再用 Ketcher 画板校对、导出。
- 识别引擎（DECIMER，可选 MolScribe）和画板都**在本机运行**；默认只监听 `127.0.0.1`，页面和识别数据**不上传到我们的服务器**。
- 公开仓库只提供**源码压缩包**（`.zip`），不发布已打包的 `.exe` 安装器；压缩包里**没有 Windows `.exe` / `.dll` / `.vbs`**，只有 Python/批处理/前端代码、Ketcher 的 `.wasm` 离线画板文件与图片图标，以及 Linux 部署会用到的小型 `.so`（Indigo WASM 的加载库）。运行所需的 Python 依赖和模型权重在安装时由 pip 与官方源下载。

## 它会做哪些系统操作（都可解释、可关闭）

| 操作 | 触发方式 | 说明 / 关闭方式 |
|---|---|---|
| 监听 `127.0.0.1:5000-5009` | 启动应用 | 只接受本机回环连接；随机本地令牌校验写操作 |
| 创建桌面快捷方式 | 安装向导或手动运行 `make_shortcut.py` | 纯 Windows COM（`IShellLinkW`），不再通过 PowerShell 编码命令 |
| 开机自启 | 设置 → 开机自启（默认关闭） | 写入当前用户 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，启动参数 `--minimized`，登录后进托盘 |
| 全局快捷键（默认 `Alt+Shift+S`，`Ctrl+Alt+S` 常被其他程序占用） | 桌面端运行 | 用 `RegisterHotKey` 注册一个组合键，**不安装键盘钩子、不记录按键**；可在设置里关闭或换键 |
| 框选截图 | 按快捷键或点「截图识别」 | 只在触发时用系统截屏 API 抓一次屏幕，临时文件识别后即删；不常驻录屏 |
| 剪贴板 | 「复制到 PPT」 | 只有 Windows 本机 + ChemDraw 可用时才走 OLE 对象；可用 `IOSM_PPT_COPY=0` 关闭 |
| 启动 ChemDraw | 「复制到 PPT」/「用 ChemDraw 打开」 | 通过本机 ChemDraw 自动化或文件关联；会启动你已安装的 ChemDraw |
| 下载模型权重 | 首次安装/首次识别 | 从 Zenodo、Hugging Face 等公开源下载；位置在 `~/.data/DECIMER-V2/` 等，不下载到项目目录 |
| 原地升级 | 双击根目录 `图片转SMILES.bat` → 向导「升级已安装版本」（或命令行 `scripts\upgrade_app.py`） | 只覆盖所选旧版目录里的程序、脚本、文档，并清理旧根目录的旧启动器；保留 `venv/`、模型、`data/`、设置；旧启动器随备份保存、可回滚；备份与日志写到 `%LOCALAPPDATA%\ImageToSMILES\`；可先看 `--dry-run` 清单 |
| 安装前检查已有安装 | 根目录 `图片转SMILES.bat` → 安装向导，或 `scripts\setup.bat` | 只读检查桌面/开始菜单快捷方式、开机自启和常见目录；发现已有安装时停止新建，避免重复 venv 与覆盖快捷方式；只有显式 `--allow-new` 才另装独立副本 |

**不做的事**：不静默联网上传截图、不读取浏览器历史/聊天记录/其他文件、不修改系统安全设置、不装服务/驱动、不创建隐藏计划任务、不常驻后台录屏或键盘记录。云端公开部署是另一套模式（见 `deploy/README.md`），会明确提示“上传到服务器识别”。

## 2026-12-29（v1.3.0 / v1.3.1 / v1.3.2）针对误报和攻击面做的改动

- `scripts/make_shortcut.py` 重写为纯 ctypes COM；移除了旧版 `powershell -EncodedCommand <Base64>` 和 `-ExecutionPolicy Bypass` 调用。v1.2.0 公开包里的旧快捷方式脚本是杀毒软件最容易报“可疑 PowerShell”的点。
- 本地服务加 **Host 校验 + Origin/Fetch-Metadata 校验 + 每进程随机 token**；`/api/open_in_chemdraw`、`/api/copy_to_ppt` 只有回环本机请求可用；安全响应头（`X-Frame-Options: DENY`、`frame-ancestors 'none'` 等）。
- 识别与导出接口加 **图片大小/像素上限、并发上限、限流**，公开模式更严格；服务器模式没配口令又没显式开公开模式时**拒绝启动**。
- 托盘、自启、快捷键全部走 Windows 原生/标准库 API；不新增 `.vbs`、不写隐藏启动脚本。`tunnel.vbs` / `远程使用.bat`（现放在 `deploy\remote\`）只用于作者本机连云服务器，**不进入公开仓库和发布包**。
- 发布包附 `SHA256SUMS.txt`；公开仓库与发布包剔除 `venv/`、模型权重、个人数据、研究用 trial 目录和测试缓存。
- v1.3.1 的 `升级图片转SMILES.bat` 只启动 `scripts/upgrade_app.py`（纯 Python 标准库，无编码命令、无隐藏窗口、不写计划任务/服务）；升级时只写所选旧版目录与 `%LOCALAPPDATA%\ImageToSMILES\` 的备份/日志，不动 `venv/`、模型权重、`data/`、设置与开机自启。该根入口在 v1.3.2 已合并进 `图片转SMILES.bat`，不再随包发布。
- v1.3.2 新增 `scripts/setup_guard.py`：安装向导和 `scripts\setup.bat` 在创建 venv 前检查本机是否已有安装；检测到时停止新建，改为打开/原地升级已有版本，避免在解压目录重复建一套约 3GB 的环境并把桌面快捷方式改指过去。检查只读扫描快捷方式、自启项和常见目录；只有用户显式 `scripts\setup.bat --allow-new`（或升级器为原地更新设置的环境变量）才放行。升级工具本身会在运行 `scripts\setup.bat` 时带上该放行标记，因此原地升级不受影响。
- v1.3.2 收拢用户入口：根目录只保留 `图片转SMILES.bat` 与纯文本 `使用说明.txt`；旧根入口（`安装/升级/启动` bat、`start_app.bat`、`setup.bat`）在升级时删除并随备份保存，回滚会恢复。`.bat` 的图标由 Windows 固定，未通过发布未签名 exe 来改图标；应用图标用于桌面快捷方式、安装/升级向导和主窗口。程序本身仍只由 Python 启动，不新增常驻进程或服务。

## 遇到杀毒软件报毒怎么办

先判断来源和文件：

1. **确认你是从官方仓库下载的**：`https://github.com/ICl3/image-to-smiles/releases`。核对 `SHA256SUMS.txt` 的哈希：
   `Get-FileHash .\image-to-smiles-v1.3.2.zip -Algorithm SHA256`
2. 查看杀毒软件报的具体文件。v1.3.2 源码包里**没有 Windows `.exe`、`.dll`、`.vbs`**；主要为 `.py / .bat / .html / .js / .css / .md / .txt / .json` 等文本文件，另有 Ketcher 的 `.wasm`、`MolScribe` 自带的 4 个 Linux `.so` 与图片/图标。根目录只有 `图片转SMILES.bat` 一个启动器（另附纯文本 `使用说明.txt`）；升级工具是 `scripts/upgrade_app.py` 和 `scripts/setup_guard.py`（安装防重复检查），旧根入口已收进 `scripts\` 或清理。如果报的是 `scripts/copy_to_ppt.ps1`，这是“复制到 PPT”的 ChemDraw 自动化脚本；不用该功能可以设 `IOSM_PPT_COPY=0`，或从源码包删掉该脚本（不影响识别）。
3. 如果报的是 `pythonw.exe` / `python.exe` / `chemdraw`，多半是 Python 或 ChemDraw 本身被启发式误报，而不是本项目的源码；可以先用 `scripts\启动图片转SMILES.bat --browser` 走浏览器模式对比。
4. 仍有疑虑时，把压缩包上传 VirusTotal 查一遍（注意：不要上传含个人数据的文件；公开源码包可以）。**未实际扫描过就不写“已通过杀毒检测”**——本机 Windows Defender 处于关闭状态，开发时无法代你做这项验证。

如果你确认是误报，欢迎在 GitHub 提 Issue 附上：杀毒软件名称/版本、报毒文件、报毒名、压缩包 SHA256、截图。也可以直接向对应厂商提交误报样本（例如 Microsoft Defender 的“提交样本”页面）。作者没有代码签名证书，因此不会通过“签名”来消除所有误报；最可靠的办法是让安全厂商看到源码和固定哈希。

## 安全边界与已知限制

- 本地随机 token 只防“别的网页/别的本机用户”顺手调用，**不能防本机恶意软件**；不要把应用暴露到公网。
- 云端公开模式（`IOSM_OPEN=1`）没有账号体系，只有每 IP 限流与推理排队；不要在上面处理未公开的敏感结构。
- 完整 CSP 暂未开启（页面有内联脚本、Ketcher 依赖 WASM 与 module worker）；目前已上 `frame-ancestors`、`X-Frame-Options` 等低成本头。
- `copy_to_ppt` 仍通过一个隐藏窗口的 PowerShell 脚本调用 ChemDraw COM（这是 ChemDraw 自动化的现实做法）；脚本固定、无网络请求、只读本地结构，但在高启发式杀软下仍可能被关注，所以提供 `IOSM_PPT_COPY=0` 开关。
- 源码包未做代码签名；公开二进制 exe 暂不发布。如果以后发布 exe，需要签名证书并单独做误报测试。

## 报告问题

发现安全问题请通过 GitHub 仓库（`https://github.com/ICl3/image-to-smiles`）的 Issues 联系，或在对话里直接告诉作者。请不要在公开 Issue 里贴个人截图、口令或 token。
