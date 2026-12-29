# 图片转 SMILES v1.3.0 发布说明

发布日期：2026-12-29

这一版把应用从“网页套了个窗口”补成**真正的桌面小软件**，同时做了一轮安全加固和误报面收敛；
识别引擎保持不变（DECIMER + MolScribe 双模型），因为 2026-12 调研的新模型没有带来增益。

## 下载与校验

- 发布包：`image-to-smiles-v1.3.0.zip`（纯源码，**不含** `.exe` / `.dll` / `.vbs`，也不含
  `venv/`、模型权重、个人数据和研究用 trial 目录）
- 校验：同一 Release 附件里的 `SHA256SUMS.txt`。Windows PowerShell：

  ```powershell
  Get-FileHash .\image-to-smiles-v1.3.0.zip -Algorithm SHA256
  ```

- 仓库：<https://github.com/ICl3/image-to-smiles>（源码、Issue、历史 Release）

## 这一版有什么新东西

### 托盘 / 快捷键 / 开机自启 / 设置

- **关闭窗口隐藏到托盘**：点关闭默认不退出，托盘菜单「打开主界面 / 设置… / 截图识别 /
  开机自启 / 退出」；左键单击托盘图标也可唤回窗口。
- **全局快捷键截图识别，默认 `Alt+Shift+S`**：按一下屏幕变暗，拖拽框选结构式，松开即自动
  识别并唤回主窗口载入；`Esc` 或右键取消。支持多屏/高 DPI。可在设置中换成 `Ctrl+Alt+S`、
  `Ctrl+Shift+S`、`Ctrl+Alt+A` 或关闭；新键被占用会保留旧键并提示。
- **开机自启（默认关闭）**：设置或托盘菜单里打开，写当前用户
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，登录后以 `--minimized` 进托盘；
  不写计划任务/服务/隐藏 VBS。
- **设置弹窗**：首页与工作台右上角齿轮；可开关「最小化到托盘」「开机自启」、切换快捷键、
  点「立即截图识别」，显示桌面/浏览器模式与组件就绪状态。设置存
  `%LOCALAPPDATA%\ImageToSMILES\settings.json`。
- **单实例**：重复启动只唤醒已有窗口；`--minimized` 隐藏启动；`--browser` 强制浏览器模式
  （自动降级并说明原因，不假装桌面功能可用）。
- **已修**：最小化到托盘后由热键/第二实例唤醒，窗口不再停在最小化状态。

### 安全加固

- 本地服务加 **Host 白名单 + Origin / `Sec-Fetch-Site` 校验 + 每进程随机 token**；写接口与
  桌面接口需 `X-IOSM-Token`，防其他网页跨站调用、DNS rebinding 与点击劫持；加
  `X-Frame-Options: DENY`、`frame-ancestors 'none'`、`nosniff`、`no-referrer` 等响应头。
- 服务器模式未配 `IOSM_TOKEN` 又未显式 `IOSM_OPEN=1` 时**拒绝启动**；公开模式限流覆盖
  识别与导出/性质等计算接口，导出串行，图片大小/像素数、SMILES/标题/确认字段设上限；
  公开模式不返回错误详情。
- `/api/open_in_chemdraw`、`/api/copy_to_ppt` 仅本机回环可用；临时文件随机命名并清理。
- `make_shortcut.py` 从 PowerShell 编码命令改为**纯 ctypes `IShellLinkW` COM**，移除
  `-EncodedCommand` 与 `-ExecutionPolicy Bypass`。
- 桌面版与云端共用 token 机制；`/api/status` 等只读状态仍可用。**本地 token 不防本机恶意
  软件**，不要把应用直接暴露到公网。
- 云服务器入口 `远程使用.bat`（含口令）与 `tunnel.vbs`（SSH 密钥路径）已停止被 git 跟踪，
  不进公开仓库和发布包。**若这两个文件曾随任何仓库/压缩包外传，请轮换云端访问口令**。

### 识别模型：调研了，但这次不换

- 新增实测：OCSRGlyph（Apache-2.0，轻量 CPU 模型）在本项目 120 张基准上 exact
  **83/120**；现有 DECIMER + MolScribe 双模型 **102/120**。在双模型不一致的 20 张里，
  MolScribe 备选结果 20/20 正确，OCSRGlyph 没有独特增益。
- MolSight、MinerU.Chem（无公开权重）、COMO（CC BY-NC）、MolParser（CC BY-NC-SA）等
  也未接入。
- 结论：**继续使用 DECIMER + MolScribe 双模型**，不增加安装体积与维护面；调研环境/权重/
  基准 JSON 只留本地 `ocsr_trial/`，不进发布包。详见 README「新模型调研（2026-12）」。

## 升级说明（推荐原地覆盖，不重装环境）

这个应用是“绿色目录”式的：`venv/`、`molscribe_trial/`、`data/` 都在应用目录里，DECIMER 权重在
`C:\Users\<用户名>\.data\DECIMER-V2`（所有版本共用），没有注册表卸载项。升级步骤：

1. 托盘菜单「退出」旧版（不要覆盖正在运行的文件）。
2. 解压新版 zip 到临时目录，把解压出的文件/文件夹**复制覆盖到旧版目录**；
   保留旧目录里的 `venv/`、`molscribe_trial/`、`data/`、`test_images/`（新版 zip 不含这些）。
3. 双击旧目录里的 `安装图片转SMILES.bat`（v1.1 旧目录复制新版文件后也会有；也可用 `setup.bat`）。
   向导检测到已有环境会直接复用，只补新增依赖（v1.3 新增 `pystray` 等）并更新桌面快捷方式，
   不会重下模型，也不会新建 2GB 环境。不装 `pystray` 会退回浏览器模式（自动降级并提示），
   不影响识别/导出。
4. 从快捷方式启动。之前开过开机自启的，进设置关一次再开，确保写入的是新路径/参数。

**不要**把新版解压到新文件夹后又运行安装向导：那会在新目录再建一套约 2GB 的 `venv` 和第二个
快捷方式，变成两个版本抢空间；只有旧环境损坏时才建议全新安装。

- 首次启动会创建托盘图标；如果关闭窗口后“程序不见了”，看右下角托盘区（`^` 展开）。
- 卸载：设置里关闭开机自启 → 托盘「退出」→ 删除整个应用目录；模型权重目录
  `~/.data/DECIMER-V2` 可保留给其他版本用。
- 浏览器/云端用户：URL 与使用方式不变；云端没有托盘/全局热键/开机自启/桌面截图，
  仍可 `Ctrl+V` 粘贴截图。云端公开模式没有账号体系，请不要识别未公开的敏感结构。

## 验收范围（如实）

已验证：

- 桌面真机 78/78：`--minimized`、托盘隐藏/唤醒、单实例、Alt+Shift+S 真实按键与 Esc 取消、
  框选拖拽→pending→识别、热键切换/占用回滚、注册表自启写读删、关闭隐藏、退出清理、
  `--browser` 降级。
- 前端 Playwright E2E **166/166**：桌面设置、截图、pending、token/403 回滚、导出确认闸门、
  浏览器/桌面两种模式、无未捕获页面错误。
- 安全回归 12 项：Host 403、跨站 Origin 403、无/错 token 403、本机/非本机接口策略、
  XFF 处理、安全头、fail-closed 退出。
- MolScribe 复测：干净图 dual 识别一致（`c1ccncc1`），worker 保持 ready；`fast` 约 0.4 秒。
- 本机自动验证后已清理测试进程与临时目录；发布包会从干净工作树构建并核对内容。

未自动验证 / 已知限制：

- **真实鼠标点击托盘图标/菜单项**与托盘图标视觉未自动化（需人工确认；菜单动作与设置弹窗
  的同一函数路径有单测/接口测试覆盖）。
- **未做真实杀毒软件扫描**：开发机 Windows Defender 处于关闭状态，`MpCmdRun` 返回
  `0x80004005`；没有取得任何引擎的“通过”结论。不要把这版宣传为“已通过杀毒检测”。
- 没有代码签名证书，仍只发布纯源码 zip；`copy_to_ppt.ps1` 仍是隐藏窗口 PowerShell +
  ChemDraw COM（唯一这类调用，可用 `IOSM_PPT_COPY=0` 关闭），高启发式杀软可能关注。
- 最大化窗口关闭后从托盘唤醒，会回到普通窗口而不是最大化；多屏/高 DPI 已在本机验证，
  其他缩放组合未穷举。
- 托盘菜单「设置…」与 `iosmOpenSettings` 的弹窗由函数路径测试覆盖，未做真实托盘鼠标点击
  到弹窗的端到端录屏。

## 反馈

遇到 Bug/误报/模型建议：GitHub Issue 附版本、系统、复现步骤、截图、压缩包 SHA256。
安全问题请勿在公开 Issue 贴个人截图、口令或 token。
