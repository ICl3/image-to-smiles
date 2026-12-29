# 图片转 SMILES v1.3.1 发布说明

发布日期：2026-12-29

v1.3.1 只做一件事：**把升级变成解压后双击一个 bat**。不用再手工判断哪些目录要保留、
不用再复制文件、不用重新装 2GB 模型环境。识别引擎、桌面功能和安全加固与 v1.3.0 相同。

## 下载与校验

- 发布包：`image-to-smiles-v1.3.1.zip`（纯源码；不含 `venv/`、模型权重、个人数据、测试目录）
- 校验：同一 Release 附件里的 `SHA256SUMS.txt`。Windows PowerShell：

  ```powershell
  Get-FileHash .\image-to-smiles-v1.3.1.zip -Algorithm SHA256
  ```

- 仓库：<https://github.com/ICl3/image-to-smiles>（源码、Issue、历史 Release）

## 旧版怎么更新（三步）

1. **退出旧版**：新版右键托盘图标 →「退出」；旧版 v1.1 关闭命令行窗口和浏览器页面。升级工具也会检查旧版是否还在运行。
2. 下载 `image-to-smiles-v1.3.1.zip`，**解压到任意临时文件夹**（桌面、下载目录都行），不要解压到旧版目录里面。
3. 双击解压出来的 **`升级图片转SMILES.bat`**，确认窗口里选中的是「当前使用」的旧版，点 **「一键更新到 v1.3.1」**。

升级工具会自动完成：

- 备份旧版程序文件与 `data/` 到 `%LOCALAPPDATA%\ImageToSMILES\backups\`
- 原地覆盖程序、脚本、文档和图标；**保留** `venv/`、模型权重、`molscribe_trial/`、`data/`、设置和开机自启
- 复用旧 `venv` 补装新增依赖（v1.3.0 起需要 `pystray`、`pillow`），并运行 `check_env.py --full` 做真实验证
- 更新桌面快捷方式，启动新版
- 解压出的新版安装包之后可以直接删除，不会留下第二份程序

旧版已经装有 MolScribe 时通常 1–5 分钟；从 v1.1.0 升级会顺带装 MolScribe（约 1.08 GB 下载，10–30 分钟，取决于网速）。如果旧版本来就是「只装了 DECIMER、没装 MolScribe」的状态，可以设置环境变量 `IOSM_SETUP_MOLSCRIBE=0` 再运行升级工具，跳过 MolScribe 安装和验证。

## 失败与回滚

- 覆盖程序文件失败：自动从本次备份恢复旧版程序文件。
- 依赖安装或环境校验失败：程序文件已备份，窗口提供 **「恢复备份」**；也可以手动把 `backup-*.zip` 解压回旧目录。
- 回滚会恢复备份里的旧版文件，并删除「这次更新新增、旧版没有」的文件（如 `VERSION`、`scripts/upgrade_app.py`、`升级图片转SMILES.bat`）；`venv/`、模型、`data/` 不受影响。
- 备份 zip 和每次更新的日志都在 `%LOCALAPPDATA%\ImageToSMILES\` 下，确认新版稳定后可自行清理旧备份。

命令行（可选，排查用）：`python scripts/upgrade_app.py --list` 列出发现的旧版，`--target <目录> --no-launch` 直接更新，`--rollback <备份.zip> --target <目录>` 恢复备份。

## 实测结果

- 真机 **v1.1.0 → v1.3.1**（旧版没有 `VERSION` 文件、没有桌面快捷方式）：自动发现旧版、备份 47 个文件、覆盖 117 个文件（发布包白名单，不含开发脚本）、复用旧 venv 安装 `pystray`/`pywebview`、`check_env --full` 18 项 OK（1 项 MolScribe 未安装警告，测试时设了 `IOSM_SETUP_MOLSCRIBE=0`）、快捷方式改指旧目录、启动后 `/api/status` 返回 `1.3.1`。
- 真机 **v1.3.1 覆盖修复**：通过更新窗口选择活跃安装，备份后覆盖成功，快捷方式仍指向活跃安装。
- **回滚实测**：恢复 47 个旧版文件、清理 22 个仅新版新增的文件；回滚后无 `VERSION`、无 `scripts/desktop.py`、无 `升级图片转SMILES.bat`，README 版本回到 v1.1.0。
- 自动发现测试：当前活跃安装、旧 v1.1.0、以及解压出的新版包本身都只列出正确的安装；其它含 `scripts/` 的项目不会被误认。
- 未验证项（如实列出）：真实鼠标逐项点击更新窗口的每个按钮（窗口与更新流程已实际运行，按钮回调由自动化脚本触发）；更新过程中断（强制关机/断电）后的恢复；从 v1.2.0 更新（与 v1.3.x 结构相同，走同一路径，未单独留档）。

## 安全与误报说明

- 仍只发布**纯源码 zip**，不发布未签名的 `.exe` 安装器；`升级图片转SMILES.bat` 只负责启动 `scripts/upgrade_app.py`，不含编码命令、不写计划任务/服务、不常驻后台。
- 升级工具只使用 Python 标准库；会写 `%LOCALAPPDATA%\ImageToSMILES\`（备份与更新日志）和更新所选旧版目录。
- 没有代码签名，**不承诺 100% 不被杀毒软件误报**；本机 Windows Defender 处于关闭状态，未做真实杀软扫描。如遇报毒，先核对 `SHA256SUMS.txt`，再把误报文件提交给杀毒厂商或 VirusTotal 复核；详见 [SECURITY.md](../SECURITY.md)。
- 升级不会上传任何识别图片、识别记录或聊天记录；没有联网遥测。

## 手动兜底（升级工具用不了时）

解压新版 zip，把里面的文件/文件夹复制覆盖到旧目录，**保留旧目录的 `venv/`、`molscribe_trial/`、`data/`**；旧版 v1.1 没有 `VERSION` 文件，覆盖后会得到新版。之后在旧目录运行：

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe scripts\check_env.py --full
```

## 文件变化

- 新增 `升级图片转SMILES.bat`、`scripts/upgrade_app.py`、`docs/release-v1.3.1.md`
- `VERSION` → `1.3.1`；`README.md` 升级章节、`CHANGELOG.md`、`SECURITY.md` 同步更新
- v1.3.0 的桌面/托盘/热键/安全改动保持不变
