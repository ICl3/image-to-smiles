# 图片转 SMILES（Image to SMILES）

把**单个分子的键线式截图**识别成 SMILES，在网页画板里对照原图校对、微调，再导出成可继续使用的结构文件。

> 设计原则：**机器出草案，人来校对**。识别结果不是最终答案，导出前请逐键核对。

当前版本：v1.1.0 · [更新记录](CHANGELOG.md)

![工作台截图](docs/workbench.png)

<details>
<summary>首页界面预览</summary>

![首页截图](docs/home.png)

</details>

## 这是一个动态应用，不是纯静态网站

- 界面本身是 HTML/CSS/JS，但识别、RDKit 结构处理和分子画板引擎都依赖本机 **Python + Flask** 服务。
- 因此 **GitHub Pages 只能放静态页面，不能部署完整应用**；别人下载后在本地双击使用，或者部署到一台能跑 Python / Docker 的机器上。

## 功能

- 截图 → SMILES：默认使用 [DECIMER](https://github.com/Kohulan/DECIMER-Image_Transformer) 2.8 识别，纯 CPU 运行，不需要显卡。
- 多种预处理变体并行识别；结果有分歧时会明确提示，不假装确定。
- 图内文字标签 OCR：识别 `Ph`、`OMe`、`TBS` 等标签，并提醒“图上有、结果里没有”的情况。
- 可编辑画板：[Ketcher](https://github.com/epam/ketcher)，离线内置，支持修改键、原子、环、电荷、立体键和撤销/重做。
- 导出：SMILES、`.mol`（V2000）、`.cdxml`（ChemDraw 原生格式）、SVG、PNG。
- **复制到 PPT**：Windows 本机装有 ChemDraw 时，一键写入可编辑的 ChemDraw 对象，到 PowerPoint 里直接粘贴；其他环境自动降级为高清 PNG。
- PNG 可按期刊尺寸输出：单栏 82.6 mm / 双栏 177.8 mm，300 或 600 dpi，并把物理尺寸写进图片元数据。
- 分子性质：分子式、分子量、精确质量、logP、TPSA、氢键给受体、可旋转键、QED、InChIKey 等（内置 RDKit 计算）。
- 数据不出本机：除可选 MolScribe 模型外，识别和导出全部在本地完成。
- 界面为中文，首页为使用说明，工作台负责“放图 → 核对 → 导出”。

## 快速开始（Windows，推荐）

适用：Windows 10/11 64 位，Python **3.10–3.13**（推荐 3.12；TensorFlow 没有 Python 3.14 的 Windows 安装包，安装脚本会给出提示）。

1. 双击 `setup.bat`。
   - 自动查找 64 位 Python 3.10–3.13，创建 `venv`，安装依赖。
   - 自动下载 DECIMER 模型权重（约 1 GB，支持断点续传）。
   - TensorFlow 约 500 MB 下载、装完约 2 GB；整体通常 **10–30 分钟**，取决于网速。
   - 如果系统没有合适的 Python，请安装 [Python 3.12 64 位](https://www.python.org/downloads/release/python-31210/)，安装时勾选 **Add python.exe to PATH**。
2. 之后每次使用，双击 `start_app.bat`。
   - 会先检查环境，再启动本地网页并自动打开浏览器。
   - 显示“引擎就绪”后即可识别；黑色命令行窗口要一直开着，关掉就停止服务。
   - 端口 5000 被占用时会自动换到 5001–5009，以黑窗口里显示的地址为准。
3. 第一次启动需要加载模型（约几十秒），耐心等待；之后会快一些。

> 建议把项目文件夹放在**不含中文和空格**的路径下，兼容性更好。  
> 首次安装依赖和下载模型需要联网；之后识别和导出不需要联网（Ketcher 也是离线资源）。  
> 「复制到 PPT」和「用 ChemDraw 打开」需要本机另外安装 ChemDraw（Windows）；不装也能使用识别、画板、其他导出格式和性质计算。

## 手动安装（macOS / Linux / 高级用户）

项目主要面向 Windows 测试；其他系统可以手动执行等价步骤：

```bash
python3.12 -m venv venv
source venv/bin/activate        # Windows 是 venv\Scripts\activate
pip install -r requirements.txt
python scripts/download_models.py
python scripts/check_env.py --full
python scripts/app.py
```

说明：

- 需要 64 位 Python 3.10–3.13；优先使用 3.12。
- macOS/Linux 目前没有完整测试；如遇问题欢迎提交 issue。
- 也可直接查看 `scripts/app.py` 开头的环境变量说明。

## 使用方法

1. 打开页面后先看到说明首页，点「开始识别」进入工作台。
2. 用 `Win + Shift + S` 截一张结构式图，在工作台按 `Ctrl + V` 粘贴，或者把图片拖进原图区、点击选择文件。
3. 粘贴后自动识别，结果会进入右侧 Ketcher 画板；底部 SMILES 文本框会同步。
4. 左边原图、右边结构并排核对：
   - 结构不对：直接在画板里改，或修改 SMILES 文本；
   - 有图内标签提示：对照标签位置检查缩写基团；
   - 确认无误后点「核对无误，继续导出」，导出区才出现；
   - 确认后再次修改结构，导出区会重新锁上，要求重新确认。
5. 导出需要的格式。手动直接输入 SMILES 时不经过图片识别，可直接导出。

### 导出格式

| 格式 | 用途 |
|---|---|
| SMILES | 文本交换、后续计算 |
| `.mol` | ChemDraw 的 `File → Open` 可以打开 |
| `.cdxml` | ChemDraw 原生可编辑文件，双击即可打开；生成不要求本机安装 ChemDraw |
| SVG | 矢量图，适合插入文档或继续排版 |
| PNG | 位图；可选栏宽和 dpi，适合 Word / PPT / 投稿 |
| 复制到 PPT | 直接到 PowerPoint 的剪贴板：本机 ChemDraw 对象，或自动降级的 PNG |

“用 ChemDraw 打开”按钮会写一个临时 `.cdxml` 并调用系统关联打开，需要本机已安装 ChemDraw（Windows）。

**复制到 PPT** 的规则：

- Windows 本机通过 `127.0.0.1` / `localhost` 打开页面，且本机装有 ChemDraw：点击后会在后台调用 ChemDraw，
  把当前结构以可编辑的 ChemDraw 对象写入系统剪贴板。打开 PowerPoint 直接 `Ctrl+V` 即可，双击还能回到 ChemDraw 编辑。
  首次需要启动 ChemDraw，通常要等 **10–30 秒**。
- 云端页面、没装 ChemDraw 或其他系统：按钮会自动降级为图片模式。能访问安全剪贴板时复制一张高清 PNG；
  如果不能（例如纯 HTTP 的公网页面），则自动下载一张 PNG，插入 PPT 即可。
- 当结构式刚识别完或刚改过，仍要按页面要求先确认，导出区才会出现。

## 识别不准时怎么处理

- 截图尽量**只保留一个完整分子**，裁掉图注、坐标轴、表格边框和页面文字。
- 使用标准绘图软件导出的清晰键线式；**手绘、拍照**识别率明显低。
- 带楔形键、E/Z 双键、同位素、电荷、多个片段时，结果可能不可靠，请手动补。
- 置信度数字校准较差，不要只看数值：实测中错误结果的置信度可能高达 96–97%，请以原图核对和“多版本是否一致”的提示为准。

### 缩写基团是当前最大的短板

实测 16 个常见缩写基团中，约 7 个能正确识别（`Boc`、`CF3`、`CN`、`CO2Me`、`OBn`、`tBu`、`Ac`），其余 9 个（`OMe`、`Ph`、`Et`、`NMe2`、`NO2`、`NH2`、`TBS`、`Ts`、`Bpin`）经常出错或被漏读。常见错误是把标签字母当成元素符号，例如：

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

## 可选：MolScribe 第二引擎

默认只安装 DECIMER，即可使用完整流程。若本机另备有 [MolScribe](https://github.com/thomas0809/MolScribe) 环境，可启用双模型交叉检查或快速模式：

- 这是可选功能，不在本包的依赖安装范围内；需要自行准备兼容的 PyTorch 环境、MolScribe 代码与权重 `swin_base_char_aux_1m.pth`。
- 相关环境变量见 `scripts/app.py`：`IOSM_MOS`、`IOSM_MOLSCRIBE_HOME`、`IOSM_MOLSCRIBE_PY`、`IOSM_MOLSCRIBE_CKPT`、`IOSM_MOS_TIMEOUT`。
- 没有配置或启动失败时，`/api/status` 会显示 `molscribe: "off"`，界面禁用快速模式和双模型模式，自动使用 DECIMER；不会默默伪装成两个模型同时工作。
- 快速模式只跑 MolScribe，不做交叉复核，只适合先出草稿；缩写和退化图片更容易出错。

## 数据与隐私

- 默认会把识别图片、模型原始输出、你的人工确认结果和导出记录写到本机：
  `data/collected/`（`samples.jsonl`、`labels.jsonl`、`exports.jsonl`、`images/`）。
- **这些数据只在本机，不会上传**；不记录 IP、账号或身份信息。
- 如果不想留存，启动前设置环境变量 `IOSM_COLLECT=0`。Windows 可在命令行中先执行 `set IOSM_COLLECT=0` 再运行 `start_app.bat`；或把该变量加到用户环境变量中。
- 画板和识别依赖均为本地文件/本地 Python 进程；`setup.bat` 首次安装时需要联网下载依赖和模型。

## 常见问题

- **模型权重下载中断**：重新运行 `venv\Scripts\python.exe scripts\download_models.py`（支持断点续传）。
- **环境自检**：`venv\Scripts\python.exe scripts\check_env.py --quick`（快速）或 `--full`（实际加载引擎并做冒烟推理）。
- **识别质量调优**：`venv\Scripts\python.exe scripts\benchmark.py --help`；修改预处理、择优规则或识别相关代码后，建议先跑基准防止回归。
- **启动报识别引擎错误**：查看黑色窗口报错。常见原因是 TensorFlow / Keras 版本不匹配，可尝试 `venv\Scripts\python.exe -m pip install "tensorflow>=2.17,<2.19"` 后重启。
- **画板没有加载成功**：页面会明确提示，可以点「重试加载画板」或「先看只读结构图」继续；SMILES 文本框始终可以直接编辑，识别和大部分导出不依赖画板显示成功。
- **想贡献或报告问题**：欢迎在 GitHub Issue 里贴出复现步骤；如涉及识别错误，请说明图片类型（截图/手绘/拍照）、输入文件和期望结构。请勿上传包含未发表数据的截图。

## 开发与验证

- 主要代码：`scripts/app.py` 是唯一的 Flask 后端，`scripts/decimer_loader.py` 加载 DECIMER，`scripts/chem_validate.py` 做化学合理性与候选修复，`scripts/static/index.html` 是单文件前端。
- 前端和后台之间全部走相对路径，方便部署在子路径下。
- 快速回归（约 1 分钟）：

  ```powershell
  venv\Scripts\python.exe scripts\benchmark.py --cases drug,abbrev --limit 8 --tag smoke
  ```

- 画板离线包位于 `scripts/static/ketcher/`，打包脚本及版本记录在 `scripts/ketcher_build/`；不要删除其中任何文件。
- 本仓库不包含 `venv/`、模型权重、个人数据和论文批量处理脚本；这些内容和本应用运行无关，或含有作者本地环境信息。

## 许可与致谢

本项目自有代码采用 [MIT License](LICENSE)。

第三方组件（完整说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）：

- **DECIMER**：MIT License，<https://github.com/Kohulan/DECIMER-Image_Transformer>
- **MolScribe**（可选）：MIT License，<https://github.com/thomas0809/MolScribe>
- **Ketcher / Indigo**（离线内置画板及引擎）：Apache License 2.0，<https://github.com/epam/ketcher>、<https://github.com/epam/indigo>
- **RDKit**：BSD 3-Clause，<https://github.com/rdkit/rdkit>
- **Flask**、**TensorFlow**、**RapidOCR**、**Pillow** 等依赖遵循各自的开源许可证
- **ChemDraw**（可选，不随本仓库分发）：用于「复制到 PPT」与「用 ChemDraw 打开」，需要用户自行安装并持有其许可

画板离线包（Ketcher / Indigo）的许可证和 NOTICE 见 `licenses/`。

---

## English summary

A local web app that turns a single chemical structure drawing into an editable molecule:

**screenshot → DECIMER OCSR → Ketcher canvas → SMILES / MOL / CDXML / SVG / PNG / copy to PowerPoint (ChemDraw object on Windows, PNG fallback elsewhere)**

It is **not** a static-only site: the UI is static HTML/CSS/JS, but recognition and structure processing require the bundled Flask/Python backend, so GitHub Pages cannot host the full application.

The project is primarily tested on Windows with Python 3.12. Run `setup.bat` once, then `start_app.bat`. Recognition results are drafts — always verify labels, stereochemistry, charges and abbreviated groups before exporting. Own code is MIT licensed; third-party components retain their licenses (see `THIRD_PARTY_NOTICES.md`).
