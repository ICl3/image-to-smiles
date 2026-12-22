# 更新记录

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
