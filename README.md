# 图片转 SMILES（Image to SMILES）

把**单个分子的键线式截图**识别成 SMILES，在画板里对照原图校对、微调，再导出成可继续使用的结构文件。

> 设计原则：**机器出草案，人来校对**。识别结果不是最终答案，导出前请逐键核对。

当前版本：v1.2.0 · [更新记录](CHANGELOG.md)

![工作台截图](docs/workbench.png)

<details>
<summary>首页界面预览</summary>

![首页截图](docs/home.png)

</details>

<details>
<summary>桌面安装向导预览</summary>

![安装向导截图](docs/installer.png)

</details>

## 这是一个动态应用，不是纯静态网站

- 界面本身是 HTML/CSS/JS，但识别、RDKit 结构处理和分子画板引擎依赖本机 **Python + Flask** 服务。
- **GitHub Pages 只能放静态页面，不能部署完整应用**；下载后在本地运行，或者部署到能跑 Python / Docker 的机器上。
- Windows 上是安装向导 + 独立桌面窗口；没有安装 WebView2 或原生窗口失败时，会自动回退到浏览器。

## 功能

- **双识别引擎**：默认安装 [DECIMER](https://github.com/Kohulan/DECIMER-Image_Transformer) 2.8 与 [MolScribe](https://github.com/thomas0809/MolScribe)。可在「标准（双模型）」「快速（MolScribe）」「兼容（DECIMER）」三种模式之间切换；两个模型结果有分歧时会明确提示，不假装确定。
- **多预处理变体**：DECIMER 对多张变体图并行识别，用一致性辅助判断是否可信。
- **图内文字标签 OCR**：识别 `Ph`、`OMe`、`TBS` 等标签，并提醒“图上有、结果里没有”的情况。
- **可编辑画板**：[Ketcher](https://github.com/epam/ketcher)，离线内置，支持修改键、原子、环、电荷、立体键和撤销/重做。
- **导出**：SMILES、`.mol`（V2000）、`.cdxml`（ChemDraw 原生格式）、SVG、PNG。
- **复制到 PPT**：Windows 本机装有 ChemDraw 时，一键写入可编辑的 ChemDraw 对象，到 PowerPoint 直接粘贴；其他环境自动降级为 PNG。
- **PNG 可按期刊尺寸输出**：单栏 82.6 mm / 双栏 177.8 mm，300 或 600 dpi，并把物理尺寸写进图片元数据。
- **分子性质**：分子式、分子量、精确质量、logP、TPSA、氢键给受体、可旋转键、QED、InChIKey 等（内置 RDKit 计算）。
- **安装会复用已有环境**：检测到可用的 Python / PyTorch / 模型权重时会直接复用，不重复下载或重装。
- **桌面应用体验**：图形安装向导、独立原生窗口、桌面快捷方式、无控制台启动。
- 数据不出本机：识别和导出都在本地完成。界面为中文。

## 快速开始（Windows 10/11，64 位）

需要 64 位 Python **3.10–3.13**（推荐 3.12）。TensorFlow 目前没有 Python 3.14 的 Windows 安装包；如果电脑上只有 Python 3.14，安装向导会给出安装 3.12 的链接，3.14 可以保留共存。

1. 下载并解压发行包（或者 `git clone` 本仓库），放到一个可写的文件夹。
2. 双击 **`安装图片转SMILES.bat`** 打开图形安装向导：
   - 自动查找兼容的 Python、已有的 `venv`、已有的 PyTorch 环境与模型权重；
   - 安装 DECIMER + MolScribe 两个引擎并下载权重（DECIMER 约 1 GB，MolScribe 约 1.08 GB，支持断点续传）；
   - 没有可用 PyTorch 时安装 CPU 版；检测到已装好的 CUDA 版 PyTorch 会直接复用，也可以用
     `venv\Scripts\python.exe scripts\install_molscribe.py --cuda` 专门安装 CUDA 版；
   - 首次安装约 10–30 分钟，取决于网速。之后再次运行会跳过已完成的步骤；
   - 安装完成后可在向导中直接「启动应用」或「创建桌面快捷方式」。
   - 命令行版本：`setup.bat`（支持 `setup.bat --no-pause`）。
3. 之后每次使用：
   - 双击桌面快捷方式「图片转 SMILES」，或运行 **`启动图片转SMILES.bat`**；
   - 会打开一个独立的桌面窗口（Windows 使用系统自带的 WebView2）；
   - 如果原生窗口不可用，会自动改用默认浏览器；
   - `start_app.bat` 保留为控制台诊断入口，会显示环境检查与日志信息；
   - 强制使用浏览器：`venv\Scripts\python.exe scripts\desktop.py --browser`。

> 「复制到 PPT」和「用 ChemDraw 打开」需要本机安装 ChemDraw（Windows）；不装也能使用识别、画板、其他导出格式和性质计算。  
> 首次安装需要联网；之后识别和导出不需要联网（Ketcher 也是离线资源）。  
> **不要**把另一台电脑上的 `venv`、`molscribe_trial\venv` 直接拷贝过来；换电脑请重新运行安装向导，脚本会复用权重并重建需要的环境。

## 手动安装（macOS / Linux / 高级用户）

Windows 以外目前没有一键图形安装器，但核心代码和识别流程可以手动运行。需要 64 位 Python 3.10–3.13（推荐 3.12）：

```bash
python3.12 -m venv venv
source venv/bin/activate        # Windows 是 venv\Scripts\activate
pip install -r requirements.txt
python scripts/download_models.py          # DECIMER 权重
python scripts/install_molscribe.py         # 第二引擎；优先复用已有 PyTorch
python scripts/download_molscribe.py        # MolScribe 权重
python scripts/check_env.py --full
python scripts/desktop.py                   # 需要 pywebview；失败可运行 scripts/app.py
```

说明：

- `setup.bat`、`安装图片转SMILES.bat` 和桌面快捷方式脚本以 Windows 为主；macOS/Linux 下请使用上面的手动步骤。
- `scripts/desktop.py` 会尝试原生 WebView；缺少 WebView 依赖或无法创建窗口时会回退浏览器。
- 开发主要在 Windows 上验证；macOS/Linux 的问题欢迎提交 issue 并附上系统、Python 版本和报错信息。
- 也可以直接运行 `python scripts/app.py`，以网页方式使用。

## 双引擎与识别模式

安装向导完成后，默认同时具备 DECIMER 与 MolScribe。如果第二引擎暂时不可用：

- `/api/status` 会显示 `molscribe: "off"` 或 `"failed"`，界面自动禁用快速模式，并回到 DECIMER 单模型；
- 界面会明确显示“单模型识别 / 第二引擎未启用”，不会伪装成双模型；
- 在安装向导里点「重新运行安装/修复」，或手动运行
  `venv\Scripts\python.exe scripts\install_molscribe.py` 即可修复；
- 相关环境变量见 `scripts/app.py`：`IOSM_MOS`、`IOSM_MOLSCRIBE_HOME`、`IOSM_MOLSCRIBE_PY`、`IOSM_MOLSCRIBE_CKPT`、`IOSM_MOS_TIMEOUT`。

三种模式：

| 模式 | 行为 |
|---|---|
| 标准（双模型） | DECIMER + MolScribe 并发识别；一致会标记，不一致给出提示，需人工核对 |
| 快速（MolScribe） | 只跑 MolScribe，不加载 TensorFlow，适合先出草稿；没有交叉复核 |
| 兼容（DECIMER） | 只用 DECIMER，第二引擎不可用或想省资源时使用 |

CPU 和 NVIDIA GPU 都可以运行 MolScribe；`/api/status` 中的 `molscribe_device` 会显示实际设备（`cpu` / `cuda`）。

## 使用方法

1. 打开后先看到**说明首页**，点「开始识别」或「打开工作台」进入识别页；页面左上角可随时回「使用说明」。
2. 截图一个结构式（Win + Shift + S），在工作台按 `Ctrl + V` 粘贴，或者把图片拖进原图区、点击选择文件。粘贴后自动识别；引擎还在预热时贴也没关系，变绿后会自动开始。
3. 在右侧 Ketcher 画板核对结构：
   - 结构不对：直接在画板里改，或修改下方 SMILES；
   - 有图内标签提示：对照标签位置检查缩写基团；
   - 确认无误后点「核对无误，继续导出」，导出区才出现；
   - 确认后再次修改结构，导出区会重新锁上，要求重新确认。
4. 导出需要的格式。直接手输 SMILES 时不经过图片识别，可直接导出。

### 导出格式

| 格式 | 用途 |
|---|---|
| SMILES | 文本交换、后续计算 |
| `.mol` | ChemDraw 的 `File → Open` 可以打开 |
| `.cdxml` | ChemDraw 原生可编辑文件，双击即可打开；生成不要求本机安装 ChemDraw |
| SVG | 矢量图，适合插入文档或继续排版 |
| PNG | 位图；可选栏宽和 dpi，适合 Word / PPT / 投稿 |
| 复制到 PPT | 直接到 PowerPoint 的剪贴板：本机 ChemDraw 对象，或自动降级的 PNG |

**复制到 PPT** 的规则：

- Windows 本机通过 `127.0.0.1` / `localhost` 打开页面，且本机装有 ChemDraw：点击后会在后台调用 ChemDraw，把当前结构以可编辑的 ChemDraw 对象写入系统剪贴板。打开 PowerPoint 直接 `Ctrl+V` 即可。首次需要启动 ChemDraw，通常等待 **10–30 秒**。
- 云端页面、没装 ChemDraw 或其他系统：自动降级为图片模式；能访问安全剪贴板时复制高清 PNG，否则下载 PNG。
- 需要先完成图片识别并确认结构，导出区才会出现。

## 识别不准时怎么处理

- 截图尽量**只保留一个完整分子**，裁掉图注、坐标轴、表格边框和页面文字。
- 使用标准绘图软件导出的清晰键线式；**手绘、拍照**识别率明显低。
- 带楔形键、E/Z 双键、同位素、电荷、多个片段时，结果可能不可靠，请手动补。
- 置信度数字校准较差，不要只看数值：实测中错误结果的置信度可能高达 96–97%；请以原图核对和“多版本是否一致”的提示为准。

### 缩写基团是当前最大的短板

实测 16 个常见缩写基团中，约 7 个能正确识别（`Boc`、`CF3`、`CN`、`CO2Me`、`OBn`、`tBu`、`Ac`），其余 9 个（`OMe`、`Ph`、`Et`、`NMe2`、`NO2`、`NH2`、`TBS`、`Ts`、`Bpin`）经常出错或被漏读。常见错误是把标签字母当成元素符号：

| 图上写的 | 可能读成 |
|---|---|
| `Ph` | `[Pb]`（铅） |
| `TBS` | `[Sb]`（锑） |
| `Ts` | `[Tl]`（铊） |
| `Bpin` | `[77Br]` |
| `OMe` | 甲基整个丢失 |

检测到可疑元素（Pb、Tl、Sb、Bi、Hg、Cd 或镧系/锕系等）时，界面会弹出警告，并对 `Ph`、`TBS`、`Ts`、`Boc` 提供一键候选替换；**只有点击才会替换，不会自动修改结构**。其他缩写请按原图人工核对。

## “更多工具”：分子性质与原始输出

工作台底部「更多工具」包含：

- **计算分子性质**：优先调用本机安装的 [dsh-chem](https://github.com/hyzszyh/dsh-chem) 引擎；没有安装、调用失败或超时时，自动用应用自带的 RDKit 计算，因此任何环境都能用。
- **模型原始输出**：查看模型未规范化前的原始字符串（仅在和最终结果不同时出现）。
- **还原识别结果**：把画板恢复为本次识别输出的结构（需要先完成一次图片识别）。

手动输入的结构也可以直接计算性质；原始输出和还原识别结果需要先有识别结果。

## 数据与隐私

- 默认会把识别图片、模型原始输出、人工确认结果和导出记录写到本机：
  `data/collected/`（`samples.jsonl`、`labels.jsonl`、`exports.jsonl`、`images/`）。
- **这些数据只在本机，不会上传**；不记录 IP、账号或身份信息。
- 如果不想留存，启动前设置环境变量 `IOSM_COLLECT=0`。
- 画板和识别依赖均为本地文件/本地 Python 进程；安装时需要联网下载依赖和模型。

## 常见问题

- **只显示一个模型 / 第二引擎未启用**：运行安装向导的「重新运行安装/修复」，或
  `venv\Scripts\python.exe scripts\install_molscribe.py`。安装会优先复用现有 Python / PyTorch，不必重装整包。
- **桌面窗口没有打开**：会自动回退浏览器；也可以在命令行运行
  `venv\Scripts\python.exe scripts\desktop.py --browser`。Windows 桌面窗口依赖 WebView2。
- **想创建/重建桌面快捷方式**：`venv\Scripts\python.exe scripts\make_shortcut.py`。
- **模型权重下载中断**：重新运行 `scripts/download_models.py` / `scripts/download_molscribe.py`（均支持断点续传）。
- **环境自检**：`venv\Scripts\python.exe scripts\check_env.py --quick`（快速）或 `--full`（实际加载引擎并做冒烟推理）。
- **识别质量调优**：`venv\Scripts\python.exe scripts\benchmark.py --help`；修改预处理、择优规则或识别相关代码后，先跑基准防止回归。
- **启动报识别引擎错误**：查看日志或 `start_app.bat` 窗口。常见原因是 TensorFlow / Keras 版本不匹配，可尝试
  `venv\Scripts\python.exe -m pip install "tensorflow>=2.17,<2.19"` 后重启。
- **画板没有加载成功**：页面会明确提示，可以点「重试加载画板」或「先看只读结构图」继续；SMILES 文本框始终可以直接编辑，识别和大部分导出不依赖画板显示成功。
- **想贡献或报告问题**：欢迎在 GitHub Issue 里贴出复现步骤；如涉及识别错误，请说明图片类型（截图/手绘/拍照）、输入文件和期望结构。请勿上传包含未发表数据的截图。

## 开发与验证

- 主要代码：`scripts/app.py` 是唯一的 Flask 后端，`scripts/decimer_loader.py` 加载 DECIMER，`scripts/chem_validate.py` 做化学合理性与候选修复，`scripts/static/index.html` 是单文件前端。
- 桌面入口：`scripts/desktop.py`（pywebview 原生窗口）、`scripts/setup_gui.py`（图形安装向导）、`scripts/make_shortcut.py`（快捷方式）。
- 双模型环境：`scripts/install_molscribe.py`、`scripts/download_molscribe.py`、`requirements-molscribe.txt`；MolScribe 源码兼容层在 `molscribe_trial/MolScribe-main` 与 `molscribe_trial/shims`，权重和虚拟环境不在仓库内。
- 前端和后台之间全部走相对路径，方便部署在子路径下。
- 快速回归（约 1 分钟）：

  ```powershell
  venv\Scripts\python.exe scripts\benchmark.py --cases drug,abbrev --limit 8 --tag smoke
  ```

- 画板离线包位于 `scripts/static/ketcher/`，打包脚本及版本记录在 `scripts/ketcher_build/`；不要删除其中任何文件。
- 本仓库不包含 `venv/`、模型权重、个人数据和论文批量处理脚本；这些内容与本应用运行无关，或含有作者本地环境信息。

## 许可与致谢

本项目自有代码采用 [MIT License](LICENSE)。

第三方组件（完整说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）：

- **DECIMER**：MIT License，<https://github.com/Kohulan/DECIMER-Image_Transformer>
- **MolScribe**：MIT License，<https://github.com/thomas0809/MolScribe>（源码随仓库提供，权重在安装时下载）
- **Ketcher / Indigo**（离线内置画板及引擎）：Apache License 2.0，<https://github.com/epam/ketcher>、<https://github.com/epam/indigo>
- **RDKit**：BSD 3-Clause，<https://github.com/rdkit/rdkit>
- **Flask**、**TensorFlow**、**RapidOCR**、**Pillow**、**pywebview** 等依赖遵循各自的开源许可证
- **ChemDraw**（可选，不随本仓库分发）：用于「复制到 PPT」与「用 ChemDraw 打开」，需要用户自行安装并持有其许可

画板离线包（Ketcher / Indigo）与 MolScribe 的许可证文件见 `licenses/`。

---

## English summary

A local app that turns a single chemical structure drawing into an editable molecule:

**screenshot → DECIMER + MolScribe OCSR → Ketcher canvas → SMILES / MOL / CDXML / SVG / PNG / copy to PowerPoint (ChemDraw object on Windows, PNG fallback elsewhere)**

It is **not** a static-only site: the UI is static HTML/CSS/JS, but recognition and structure processing require the bundled Flask/Python backend, so GitHub Pages cannot host the full application.

The project is primarily tested on Windows with Python 3.12. Run `安装图片转SMILES.bat` (graphical installer) or `setup.bat` once; afterwards launch with the desktop shortcut or `启动图片转SMILES.bat`. The installer reuses existing Python/PyTorch environments and installs both DECIMER and MolScribe by default. Results are drafts — always verify labels, stereochemistry, charges and abbreviated groups before exporting. Own code is MIT licensed; third-party components retain their licenses (see `THIRD_PARTY_NOTICES.md`).
