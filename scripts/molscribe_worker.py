# -*- coding: utf-8 -*-
"""MolScribe 常驻 worker（跑在 molscribe_trial 的独立 venv 里）。

协议：stdin 一行一个 JSON 请求，stdout 一行一个 JSON 响应（UTF-8）。

  请求  {"id": 1, "png_b64": "..."}      # 也接受 "image_b64"
  响应  {"id": 1, "status": "ok", "smiles": "...", "confidence": 0.93,
         "atoms": [{"atom_symbol":..., "x":..., "y":...}, ...]}
       {"id": 1, "status": "error", "message": "..."}

启动后先输出一行 {"event": "ready"}（模型加载 + 预热完成），应用收到才算可
用。为什么不每次调用起进程：模型加载 3 秒 + GPU 首次推理预热 ~12 秒，冷启动
太慢，必须常驻。
"""
import argparse
import base64
import io
import json
import sys
import traceback

import numpy as np
import torch
from PIL import Image


def _find_paths():
    import os
    home = os.environ.get("IOSM_MOLSCRIBE_HOME") or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))
    return home


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=None, help="molscribe_trial 目录")
    ap.add_argument("--ckpt", default=None)
    ap.add_argument("--warmup", default=None, help="预热用图片路径")
    args = ap.parse_args()

    home = args.home or _find_paths()
    import os
    sys.path.insert(0, os.path.join(home, "shims"))
    sys.path.insert(0, os.path.join(home, "MolScribe-main"))

    from molscribe import MolScribe
    # 生成长度上限：默认 256，遇到垃圾图会一路解码到上限（单张几十秒）。
    # 正常分子 <100 token，降到 160 既足够，又能把退化图的时间砍掉一大半。
    import molscribe.utils as _msu
    for _fmt in ("chartok_coords", "atomtok_coords", "atomtok"):
        if _fmt in _msu.FORMAT_INFO:
            _msu.FORMAT_INFO[_fmt]["max_len"] = min(_msu.FORMAT_INFO[_fmt]["max_len"], 160)

    ckpt = args.ckpt or os.path.join(home, "swin_base_char_aux_1m.pth")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = MolScribe(ckpt, device=device)

    # 预热：GPU 首次推理要 kernel 预热（实测 11.7s），放在启动阶段，别让第一个请求等
    warm = args.warmup
    if warm and os.path.exists(warm):
        try:
            img = np.asarray(Image.open(warm).convert("RGB"))
            model.predict_image(img, return_atoms_bonds=False, return_confidence=True)
        except Exception:
            pass
    print(json.dumps({"event": "ready", "device": str(device)}), flush=True)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        rid = req.get("id")
        b64 = req.get("png_b64") or req.get("image_b64") or ""
        try:
            raw = base64.b64decode(b64)
            img = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))
            out = model.predict_image(img, return_atoms_bonds=True,
                                      return_confidence=True)
            resp = {"id": rid, "status": "ok",
                    "smiles": out.get("smiles"),
                    "confidence": out.get("confidence"),
                    "atoms": out.get("atoms") or []}
        except Exception as e:
            resp = {"id": rid, "status": "error",
                    "message": "%s: %s" % (type(e).__name__, e),
                    "trace": traceback.format_exc()[-500:]}
        print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
