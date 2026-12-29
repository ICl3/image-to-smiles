# 更新记录

## v1.3.2 — 2026-12-29

### 修复：已经装过时，解压包里的安装向导还能再装一遍

- 根因：v1.3.1 及更早的安装向导只检查**当前解压目录**是否有可用的 `venv` 和依赖，不查询本机是否已有安装。
  把 zip 解压到新目录后该目录没有 `venv`，向导就按“首次安装”重建一套 venv + MolScribe（约 3GB），
  收尾时还会把桌面快捷方式改指到新目录，出现同一台电脑两份安装、快捷方式被抢的情况。用户提供了实际截图。
- 新增 `scripts/setup_guard.py`：安装前调用升级器的安装发现逻辑（桌面/开始菜单快捷方式、开机自启、
  常见目录有限深度扫描），并结合“当前目录是否已有 venv / 是否为当前活跃安装”判断是否应阻止新建。
  规则：当前解压目录没有 venv 时，只要本机已有其它安装且当前目录不是活跃安装 → 拦；
  当前目录有 venv 但不是活跃安装、且另有活跃安装 → 也拦；当前目录就是活跃安装（或唯一安装）时放行修复。
- `scripts/setup_gui.py`：启动检查时先跑防重复检查；命中后不再进入安装流程，显示“已有安装，不用再装一遍”，
  列出已安装版本/位置与当前解压包版本，提供「打开已安装版本」和「升级已安装版本」；
  当前包比已安装版本旧时，覆盖按钮会二次确认，避免误降级。GUI 不再提供“仍要新建”。
  “打开已安装版本”直接启动旧目录的桌面端；“升级已安装版本”启动新版包里的 `upgrade_app.py` 原地更新。
- `scripts/setup.bat`（v1.3.2 起位于 `scripts\`）：创建 venv 前同样运行 `setup_guard.py`；命中时打印原因并以
  退出码 3 结束，不再创建第二套环境、也不改快捷方式。显式 `scripts\setup.bat --allow-new`
  （或环境变量 `IOSM_SETUP_ALLOW_NEW=1`）才允许另装独立副本；升级器 `upgrade_app.py` 在复用旧 venv
  运行 `scripts\setup.bat` 时会自动带上该放行标记，因此原地升级不受影响。
- 文档：README 安装/升级/疑难解答、SECURITY 操作清单、`docs/release-v1.3.2.md` 同步说明“已装过会先拦下”。

### 入口收成一个：解压后只双击 `图片转SMILES.bat`

- 根目录原来同时有 `安装图片转SMILES.bat`、`升级图片转SMILES.bat`、`启动图片转SMILES.bat`、`start_app.bat`、
  `setup.bat`，普通用户解压后不知道该点哪个。v1.3.2 起根目录**只保留一个用户入口 `图片转SMILES.bat`**：
  没装过 → 安装；本机已有安装 → 「打开 / 升级」选择页；当前目录已装好 → 维护向导（启动 / 修复 / 创建快捷方式）。
  日常使用仍以桌面快捷方式「图片转 SMILES」为主。
- `scripts\setup.bat`、`scripts\start_app.bat`、`scripts\启动图片转SMILES.bat` 保留为**高级兜底入口**；
  原 `升级图片转SMILES.bat` 不再放在根目录，升级统一从 `图片转SMILES.bat` 的向导进入
  （`scripts\upgrade_app.py` 的 `--list/--target/--rollback` 命令行用法保留）。
- 升级器新增 `OBSOLETE_ROOT_FILES` 清理：从 v1.3.1 及更早版本原地升级时，自动删除旧根目录的那 5 个旧入口，
  统一成新入口；旧入口先随备份保存，回滚时会恢复。
- 根目录另附一份纯文本 `使用说明.txt`（三步指引 + 日常打开方式 + 不要重复安装的提醒），第一次用先看它即可。
- 图标说明：Windows 的 `.bat` 文件图标由系统固定，不能单独换；为了不发布未签名 `.exe`（与降低杀软误报的目标冲突），
  根目录保留 bat。应用图标（深绿六元环）用于桌面快捷方式、安装/升级向导和主窗口；日常从桌面快捷方式打开看到的就是应用图标。
- 升级流程同步简化：下载新版 zip → 解压 → 双击 `图片转SMILES.bat` → 在「已有安装」页点「升级已安装版本到 vX」。
  旧的“双击 `升级图片转SMILES.bat`”说明只适用于 v1.3.1。

### 实测（2026-12-29，入口整理后重新验证）

- 最终候选包（118 个文件、新根目录布局）解压到全新临时目录：`setup_guard.py` 返回 3；
  `scripts\setup.bat --no-pause` 返回 3，且未创建 `venv`；GUI 显示“已有安装，不用再装一遍”，
  主按钮「打开已安装版本」、次按钮「覆盖/修复已安装版本」，快捷方式勾选隐藏。
- 当前已装 root 的向导：等待环境检查完成后显示「图片转 SMILES 已就绪」，
  有「启动应用 / 创建桌面快捷方式 / 重新运行安装/修复」，并提示以后从桌面快捷方式或根目录 bat 更新。
- 旧根目录布局的备份/覆盖/回滚（隔离副本）：模拟 v1.3.1 根布局（5 个旧根入口、无新 `scripts\` 启动器），
  `create_backup` 备份 67 个文件；`copy_source` 覆盖 118 个文件并删除 5 个旧根入口、写入新 `图片转SMILES.bat`
  与 `scripts\setup.bat`/`start_app.bat`/`启动图片转SMILES.bat`；`restore_backup` 恢复 67 个旧文件
  （含 5 个旧根入口）、删除 4 个仅新版新增的文件，`scripts\` 启动器回到无、`VERSION` 回到 1.3.1。
- **完整原地升级（当前 root，注入 5 个旧根入口模拟旧布局）**：从解压的新包运行
  `scripts\upgrade_app.py --target <root> --no-launch`，退出码 0；自动备份 67 个文件；覆盖 118 个文件；
  清理 5 个旧根入口后根目录只剩 `图片转SMILES.bat`；复用旧 venv 运行 `scripts\setup.bat --no-pause`，
  20 项检查全部通过（DECIMER 加载 35 秒、MolScribe 冒烟 14 秒）；桌面快捷方式更新回读正确；
  `VERSION` 保持 1.3.2。日志显示“v1.3.2 → v1.3.2”，因为旧入口是注入到已升级的 root 上来模拟旧布局。
- 版本高低分支（入口整理前）：已安装 v1.3.1、解压包 VERSION 设为 1.3.2 时主按钮「升级已安装版本到 v1.3.2」；
  当前包较旧时覆盖按钮走降级二次确认。
- 按钮命令：替身 `Popen` 验证「升级」启动当前解压包的 `scripts\upgrade_app.py`（cwd=解压目录），
  「打开」启动目标安装自己的 `venv\Scripts\pythonw.exe` + `scripts\desktop.py`（cwd=目标目录）。
- `scripts\setup.bat` 参数/环境放行：隔离副本中用假 guard + 桩安装脚本验证：
  不带放行 → 退出 3 且未创建 venv；`--allow-new` 与 `IOSM_SETUP_ALLOW_NEW=1` 均跳过 guard 并跑完桩安装（退出 0）。
- 现场收尾：用户已清理桌面上的重复安装目录，桌面快捷方式回读指向 root；`upgrade_app.py --list` 无其它安装。
- 未验证项（如实列出）：真实鼠标逐项点击 GUI 按钮（界面与按钮回调实际运行，触发由自动化脚本调用）；
  `--allow-new` 在全新机器上真实重装全套依赖的完整流程（只验证到桩安装跑完）；
  真实旧版二进制（v1.1.0/v1.3.1）→ v1.3.2 的完整升级未再跑一遍（v1.1.0→v1.3.1 已在 v1.3.1 实测；
  本次验证了旧根布局的清理/回滚与完整升级流程，包括 `scripts\setup.bat` 新路径、守卫放行和快捷方式更新）。

## v1.3.1 — 2026-12-29

### 一键原地升级：不用再手工备份、复制、判断保留哪些目录

- 新增 `升级图片转SMILES.bat` 与 `scripts/upgrade_app.py`（Tkinter 图形界面 + 命令行）：
  下载新版 zip → 解压到任意临时文件夹 → 双击 bat → 选择旧版 → 点「一键更新」即可。
- 自动发现旧版安装：桌面/开始菜单快捷方式、`HKCU\...\Run` 开机自启，以及
  Desktop / Downloads / Documents / 用户目录 / 常见程序目录的有限深度扫描；找不到时可手动选择
  “含 `scripts\` 与 `venv\`”的旧版根目录。支持旧版 v1.1（README 里写版本、没有 `VERSION` 文件）
  与 v1.2 / v1.3（`VERSION` 文件）；只把带 DECIMER 专属脚本的目录认作本应用，避免误认其它项目。
- 更新前检测旧版是否仍在运行（托盘退出才算退出；旧版 v1.1 需关闭命令行/浏览器），提示先退出。
- 更新流程：备份旧版程序文件与 `data/` 到 `%LOCALAPPDATA%\ImageToSMILES\backups\` → 白名单覆盖
  程序、脚本、文档、图标、模板示例（**不动** `venv/`、模型权重、`molscribe_trial/`、`data/`、
  设置、开机自启）→ 复用旧 `venv` 运行 `setup.bat --no-pause` 补齐依赖并做真实验证 → 更新桌面
  快捷方式 → 自动启动新版。更新日志写入 `%LOCALAPPDATA%\ImageToSMILES\logs\`。
- 失败保护：覆盖失败自动用备份恢复；依赖安装/校验失败时程序文件已有备份，窗口提供「恢复备份」；
  命令行支持 `--target`、`--no-launch`、`--no-shortcut`、`--dry-run`、`--rollback`、`--list`。
- 更新完成后提示“解压出的新版安装包可删除”，避免留下重复目录；README 升级章节改为三步操作，
  并保留手动兜底步骤。
- 真机实测：旧 v1.1.0 原地更新到 v1.3.1（保留 venv/数据、自动补装 pystray/pywebview、快捷方式改指旧目录、
  启动后 `/api/status` 返回 1.3.1）；活跃 v1.3.1 通过更新窗口覆盖修复；回滚恢复 47 个旧文件并清理
  22 个新增文件，目录回到 v1.1.0 结构。测试以 `IOSM_SETUP_MOLSCRIBE=0` 跳过 MolScribe 下载。

## v1.3.0 — 2026-12-29

### 桌面应用：托盘、快捷键、开机自启、设置

- 新增系统托盘（pystray）：关闭主窗口默认隐藏到托盘而不退出；托盘菜单提供
  **打开主界面 / 设置… / 截图识别 / 开机自启 / 退出**，左键单击托盘图标也可唤回窗口。
- 新增全局快捷键截图识别（默认 **Alt+Shift+S**，可在设置中换键或关闭；`Ctrl+Alt+S`
  常被其他程序占用，所以不再作为默认）：按快捷键出现多屏 DPI 感知的框选遮罩，
  `Esc` 或右键取消；拖拽松开后自动识别、唤回主窗口并载入截图。截图使用系统截屏 API，
  不安装键盘钩子、不常驻录屏。
- 新增「设置」弹窗（首页与工作台右上角齿轮）：最小化到托盘、开机自启、截图识别快捷键、
  「立即截图识别」、桌面/浏览器模式状态与降级说明；设置保存在
  `%LOCALAPPDATA%\ImageToSMILES\settings.json`。
- 新增开机自启（默认关闭）：写入当前用户
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，启动命令带 `--minimized`，
  登录后直接进托盘；可在设置或托盘菜单里开关，不写计划任务、服务或隐藏 VBS。
- 新增单实例：重复启动只唤醒已有窗口并退出；`--minimized` 隐藏启动；
  `--browser` 强制浏览器模式（不启用托盘/热键/截图，功能自动降级并说明原因）。
- 新增 `scripts/desktop_settings.py`、`scripts/desktop_bridge.py`、`scripts/snip.py`；
  `scripts/desktop.py` 增加托盘、热键线程、单实例事件、退出清理与窗口恢复逻辑。
- 修复“最小化→托盘→第二实例/热键唤醒后窗口仍是最小化”的问题；`scripts/desktop.py`
  的 `_show_window` 改为先 `show()` 再 `restore()`。
- `requirements.txt` 增加 `pystray`、`pillow`；`scripts/check_env.py` 增加托盘/桌面依赖检查。

### 安全加固与误报面收敛

- 本地服务新增 **Host 白名单 + Origin / `Sec-Fetch-Site` 校验 + 每进程随机 token**：
  页面 meta 注入随机 token，写操作与桌面接口要求 `X-IOSM-Token`；防 DNS rebinding、
  跨站请求和点击劫持。安全响应头：`X-Frame-Options: DENY`、
  `Content-Security-Policy: frame-ancestors 'none'`、`X-Content-Type-Options: nosniff`、
  `Referrer-Policy: no-referrer`。
- 服务器模式无口令且未显式选择公开模式时 **fail-closed 拒绝启动**；公开模式保留
  每 IP 限流、全局推理排队与超时；限流覆盖 PNG/CDXML/分子性质/桌面接口等计算类接口；
  导出加信号量串行；图片大小/像素数、SMILES/标题/确认字段长度设上限。
- `/api/open_in_chemdraw` 与 `/api/copy_to_ppt` 仅本机回环可用；临时文件随机命名并清理；
  `X-Forwarded-For` 只信任本机反代来源；错误详情在公开模式不返回客户端。
- 修复页面 token 注入：`app.py` 只替换 `<meta name="iosm-token">` 占位符，不再全文替换
  前端 `localToken()` 守卫；修复后前端 E2E **166/166** 通过。
- `scripts/make_shortcut.py` 重写为纯 ctypes `IShellLinkW` COM 实现，移除
  `powershell -EncodedCommand` 与 `-ExecutionPolicy Bypass`。
- 本地 `远程使用.bat`（含云端口令）与 `tunnel.vbs`（含 SSH 密钥路径）停止被 git 跟踪并
  加入 `.gitignore`；**公开仓库与发布包均不含**。提示：若这两个文件曾随任何仓库/压缩包
  外传，请轮换云端访问口令。
- 新增 [SECURITY.md](SECURITY.md)：系统操作清单、误报排查、无代码签名边界与 SHA-256 校验。

### 识别模型调研（结论：不新增引擎）

- 检索并实测了候选 **OCSRGlyph**（Apache-2.0，轻量、CPU 快）：在本项目 120 张基准上
  exact **83/120**，低于现有 DECIMER + MolScribe 双模型 **102/120**；在双模型不一致的
  20 张里，MolScribe 备选结果 20/20 正确，OCSRGlyph 没有独特增益。因此**不接入、不默认
  安装**，继续使用现有双模型体系。
- 同时评估了 MolSight、MinerU.Chem、COMO、MolParser 等：或权重/代码未公开，或
  许可不允许直接集成，或指标与现有方案接近；暂不引入。
- 调研脚本、OCSRGlyph 源码/权重/独立环境和基准 JSON 仅留在本地 `ocsr_trial/`，
  已在 `.gitignore` 排除，不进入发布包。

### 文档与发布

- `VERSION` 更新为 `1.3.0`；README 增加桌面功能、安全边界、模型调研、疑难解答；
  `SECURITY.md` 随发布包提供；`docs/release-v1.3.0.md` 为发布说明。
- 发布包仍为**纯源码 zip**（不含未签名的 `.exe` 安装器），附 `SHA256SUMS` 供校验。
- 验收：桌面真机 78/78；前端 Playwright E2E 166/166（含 token 修复后回归）；
  安全回归 12 项通过；MolScribe 干净图复测双模型一致；在真机 Windows 上验证了
  `--minimized`、托盘隐藏/唤醒、Alt+Shift+S 框选、`/snip`→pending→识别、热键切换与
  占用回滚、注册表开机自启写读删、`--browser` 降级与 token/Host 校验。
- 未自动验证（如实列出）：真实鼠标点击托盘图标/菜单项、`iosmOpenSettings` 弹窗由托盘
  触发、托盘图标视觉、真实杀毒软件扫描（本机 Windows Defender 处于关闭状态）；
  最大化窗口关闭后唤醒会回到普通窗口；无代码签名，不承诺“绝不误报”。

## v1.2.0 — 2026-12-22

### 安装与双模型

- `setup.bat` 与新的图形安装向导会自动安装 **DECIMER + MolScribe** 两个识别引擎，
  并下载 MolScribe 权重（约 1.08 GB，支持断点续传）。
- 新增跨环境安装器 `scripts/install_molscribe.py`：优先复用已有的 Python / PyTorch 环境，
  再创建隔离的 MolScribe 环境；没有可用 PyTorch 时自动安装 CPU 版；
  可通过 `--cuda` 选择 CUDA 版本。已存在的模型与环境不会重复下载。
- 新增 `scripts/download_molscribe.py`，支持 hf-mirror 备用源与校验。
- 环境自检（`scripts/check_env.py --quick/--full`）现在会检查并冒烟测试 MolScribe；
  识别状态新增 `molscribe_device`，快速模式会标明实际使用的 CPU/GPU。

### 桌面应用与图形安装向导

- 新增 `scripts/desktop.py`：使用 **pywebview + WebView2** 打开独立桌面窗口，
  不再必须依赖浏览器；窗口失败时自动回退到浏览器。
- 新增 `安装图片转SMILES.bat` 与 `scripts/setup_gui.py`：Tkinter 图形安装/修复向导，
  实时显示安装日志、步骤提示，支持一键启动应用与创建桌面快捷方式。
- 新增 `启动图片转SMILES.bat` 与 `scripts/make_shortcut.py`：可创建带应用图标的
  Windows 桌面/开始菜单快捷方式；Linux 可生成 `.desktop` 文件。
- 新增应用图标 `scripts/static/app-icon.png` / `.ico`；窗口与任务栏使用应用图标和
  独立 AppUserModelID。
- 修复桌面应用关闭后窗口进程不退出（TensorFlow 线程阻塞）的问题。

### 其他

- 本地启动脚本 `start_app.bat` 默认调用桌面启动器；仍保留 --browser 控制台诊断模式。
- README 更新安装、双模型、桌面窗口与跨环境说明。

## v1.1.0 — 2026-12-22

### 新增

- 「复制到 PPT」按钮：在 Windows 本机通过本机地址打开页面、且本机装有 ChemDraw 时，
  会把当前结构作为 **ChemDraw 可编辑对象**写入系统剪贴板，直接到 PowerPoint 中粘贴即可。
  首次需要启动 ChemDraw，通常等待 10–30 秒。
- 新增 `POST /api/copy_to_ppt` 与本机辅助脚本 `scripts/copy_to_ppt.ps1`；
  接口只在本机回环地址可用，可用环境变量 `IOSM_PPT_COPY=0` 关闭。
- 云端或其他环境自动降级为图片方式：安全上下文复制高清 PNG，否则下载一张 PPT 用 PNG。
- 首页 FAQ 与 README 补充「复制到 PPT」说明。

### 修复与改进

- 完善识别后的导出流程校验与降级提示。
- 更新 `deploy/README.md`：补充上传辅助脚本、修正重启方式、更新分子性质与复制到 PPT 的云端说明。

## v1.0.0 — 2026-12-21

- 首个公开版本。
- 首页 + 工作台两页界面；截图识别、Ketcher 画板校对、确认后导出。
- DECIMER 多变体识别；可选 MolScribe 第二引擎。
- 导出 SMILES、molfile、CDXML、SVG、PNG（支持期刊栏宽与 dpi）。
- 分子性质计算：优先本机 dsh-chem，没有时自动用内置 RDKit。
- 图内标签 OCR、缩写误读提示与候选修复。
- Windows 一键安装/启动脚本；公开仓库提供源码与发行包。
