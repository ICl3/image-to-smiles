# Ketcher 画板打包说明（构建期用，运行时不需要）

`scripts/static/ketcher/` 里那份画板是**客户端 bundle**，用 esbuild 从 npm 包打出来的。
运行时只要 `static/ketcher/` 那几个文件，**不需要 node、不需要联网**。

## 什么时候需要重打

- 升级 Ketcher（改下面版本号）
- 改了 `entry.mjs`（比如换 `staticResourcesUrl`、加 Ketcher 配置）
- 想瘦身（比如只保留 `binaryWasmNoRender`）

## 步骤

```powershell
# 1) 建构建目录（放系统 Temp 即可，别放进项目）
mkdir $env:TEMP\ketcher-build; cd $env:TEMP\ketcher-build
npm init -y
npm install esbuild ketcher-react@3.18.0 ketcher-standalone@3.18.0 react@18 react-dom@18 events buffer process

# 2) 把本目录的两个文件复制过去
copy <项目>\scripts\ketcher_build\entry.mjs .
copy <项目>\scripts\ketcher_build\build.mjs .

# 3) 打包（约 1-2 分钟，产物 9.5MB + 70KB worker）
node build.mjs

# 4) 覆盖到项目
copy dist\ketcher.bundle.js      <项目>\scripts\static\ketcher\
copy dist\ketcher.bundle.css     <项目>\scripts\static\ketcher\
copy dist\indigoWorker-d22340fa.js <项目>\scripts\static\ketcher\
copy node_modules\ketcher-standalone\dist\binaryWasm\indigo-ketcher-1.46.0.wasm <项目>\scripts\static\ketcher\

# 5) 验收（不动主页面，单独验画板）
#    浏览器打开 http://127.0.0.1:5000/static/ketcher_selftest.html ，点「跑一遍往返」
```

## 实测版本

| 包 | 版本 |
|---|---|
| ketcher-react / ketcher-standalone | 3.18.0 |
| react / react-dom | 18.3.1 |
| esbuild | 0.28.2 |
| events / buffer / process（垫片） | 3.3.0 / 6.0.3 / 0.11.10 |
| Indigo WASM | 1.46.0（随 ketcher-standalone） |

## 四个必须做对的点（缺一个就"能画界面、任何结构操作永远不返回"）

1. **输出必须是 ESM**：Ketcher 用 `new Worker(new URL("indigoWorker-xxx.js", import.meta.url))` 定位 worker，iife 里没有 `import.meta.url`。
2. **入口必须直接相对导入** `node_modules/ketcher-standalone/dist/binaryWasm/main.js`：该包 3.18.0 的 `main` / `module` / `exports` 全指向空壳文件（只有许可证头），按包名 `from "ketcher-standalone"` 导入会得到一个**没有 Indigo 引擎**的 bundle。
3. **要有 `process` / `global` 垫片**：依赖里有裸 `process`、`global` 引用，浏览器直接 ReferenceError。
4. **worker 也要单独打包**并用**原来的文件名**输出：官方 worker 文件里写的是裸模块名 `import '@babel/runtime/...'`，浏览器 module worker 解析不了，会静默起不来（现象：`setMolecule()` 永远不 resolve、WASM 一次都不请求）。
