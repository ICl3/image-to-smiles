// Ketcher 入口：挂载 Editor，并把实例暴露成 window.ketcher 供页面脚本调用。
//
// 为什么从 `node_modules/.../binaryWasm/main.js` 直接相对导入，而不是
// `from "ketcher-standalone"`：该包 3.18.0 的 package.json 里
//   main   -> dist/index.js          （**只有许可证头的空壳**）
//   module -> dist/index.modern.js   （这个文件在包里根本不存在）
//   exports "./dist/binaryWasm" -> dist/binaryWasm/index.js（**也是空壳**）
// 所以按正常入口导入会打出一个"没有 Indigo 引擎"的 bundle，页面能画界面但
// 所有结构操作都失败。真正的实现是 dist/binaryWasm/main.js（41KB），
// 配合同目录的 indigoWorker-*.js 与 indigo-ketcher-*.wasm。
import React from "react";
import { createRoot } from "react-dom/client";
import { Editor } from "ketcher-react";
import { StandaloneStructServiceProvider } from "./node_modules/ketcher-standalone/dist/binaryWasm/main.js";
import "ketcher-react/dist/index.css";

const provider = new StandaloneStructServiceProvider();
const el = document.getElementById("ketcher-root");
if (!el) throw new Error("缺少 #ketcher-root 容器");

createRoot(el).render(
  React.createElement(Editor, {
    // Ketcher 自己的图标/资源前缀（与 bundle 同目录）
    staticResourcesUrl: "static/ketcher/",
    structServiceProvider: provider,
    onInit: (k) => {
      window.ketcher = k;
      window.__ketcherReady = true;
      window.dispatchEvent(new Event("ketcher-ready"));
      console.log("[ketcher] ready");
    },
  })
);
