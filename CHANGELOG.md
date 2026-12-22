# 更新记录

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
