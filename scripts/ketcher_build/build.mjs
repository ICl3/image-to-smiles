// Ketcher 离线打包：两件事都要做，少一件页面就"能画界面但任何结构操作都卡死"。
//
//  1. 主 bundle：ketcher-react + ketcher-standalone(binaryWasm) + React -> ESM。
//     必须 ESM（worker 靠 import.meta.url 定位），必须直接指向
//     `dist/binaryWasm/main.js`（该包 main/module/exports 全是空壳文件）。
//  2. worker bundle：官方 worker 文件里写的是裸模块名
//     `import _defineProperty from '@babel/runtime/...'`，浏览器 module worker
//     解析不了裸模块名，会静默起不来 —— 表现就是 setMolecule() 永远不 resolve、
//     wasm 一次都不请求。所以要把 worker 也打成自包含，并**用它原来的文件名**
//     输出（主 bundle 里 new URL("indigoWorker-d22340fa.js", import.meta.url) 是
//     构建期写死的字面量）。
//  另外要注入最小 Node 全局垫片：依赖里有裸 `process` 和 `global` 引用。
import { build } from "esbuild";

const NODE_ENV_KEY = "process." + "env.NODE_ENV";

const SHIM = `
globalThis.global = globalThis.global || globalThis;
globalThis.process = globalThis.process || {
  env: { NODE_ENV: "production" },
  versions: {},
  browser: true,
  title: "browser",
  platform: "browser",
  argv: [],
  cwd: function () { return "/"; },
  nextTick: function (fn) { var a = [].slice.call(arguments, 1); setTimeout(function () { fn.apply(null, a); }, 0); },
  on: function () {}, off: function () {}, once: function () {}, emit: function () {},
};
`;

const WORKER_SRC = "node_modules/ketcher-standalone/dist/binaryWasm/indigoWorker-d22340fa.js";
const WORKER_OUT = "indigoWorker-d22340fa";   // 必须与主 bundle 里的字面量一致

const common = {
  bundle: true,
  format: "esm",
  minify: true,
  target: "es2020",
  define: { [NODE_ENV_KEY]: '"production"' },
  loader: { ".css": "css", ".woff": "file", ".woff2": "file", ".ttf": "file", ".svg": "file", ".png": "file" },
  logLevel: "warning",
};

// 1) 主 bundle（带全局垫片）
await build({
  ...common,
  entryPoints: ["entry.mjs"],
  outdir: "dist",
  entryNames: "ketcher.bundle",
  banner: { js: SHIM },
});

// 2) worker（同样要垫片：worker 里也有 Node 全局引用）
await build({
  ...common,
  entryPoints: [WORKER_SRC],
  outdir: "dist",
  entryNames: WORKER_OUT,
  banner: { js: SHIM },
});

console.log("bundled -> dist/ (main + worker)");
