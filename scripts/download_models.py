# -*- coding: utf-8 -*-
"""预下载 DECIMER 识别模型权重（setup.bat 第 4 步调用）。

DECIMER 首次 import 时会自己下载权重，但没有进度条、不支持断点续传，
Zenodo 下载经常中途断掉。本脚本做同样的事，但带百分比进度 + Range 断点
续传 + 多次重试，落盘布局与 decimer 包内 ensure_models() 完全一致：
    ~/.data/DECIMER-V2/DECIMER_model/saved_model.pb        (+ .model_url)
    ~/.data/DECIMER-V2/DECIMER_HandDrawn_model/saved_model.pb (+ .model_url)
"""
import os
import shutil
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)

# 与 decimer/decimer.py 内 model_urls 保持一致
MODELS = {
    'DECIMER': 'https://zenodo.org/record/8300489/files/models.zip',
    'DECIMER_HandDrawn': 'https://zenodo.org/records/10781330/files/DECIMER_HandDrawn_model.zip',
}

CHUNK = 8 * 1024 * 1024  # 8 MB
RETRIES = 5
RETRY_WAIT = 3  # 秒


def base_dir() -> Path:
    """与 decimer 的 pystow.join('DECIMER-V2') 拿同一个目录。"""
    import pystow
    return Path(pystow.join('DECIMER-V2'))


def model_ok(model_dir: Path, url: str) -> bool:
    """saved_model.pb 存在且版本标记匹配（与 ensure_models 的判断一致）。"""
    if not (model_dir / 'saved_model.pb').exists():
        return False
    vf = model_dir / '.model_url'
    if not vf.exists():
        return False
    return vf.read_text(encoding='utf-8').strip() == url


def download_with_resume(url: str, dest: Path) -> None:
    """分块下载 + 断点续传 + 进度显示，失败重试 RETRIES 次。"""
    for attempt in range(1, RETRIES + 1):
        try:
            done = dest.stat().st_size if dest.exists() else 0
            headers = {'Range': f'bytes={done}-'} if done else {}
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = resp.headers.get('Content-Length')
                total = int(total) + done if total else None
                mode = 'ab' if done else 'wb'
                got = done
                t0 = time.time()
                with open(dest, mode) as f:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            pct = got * 100 // total
                            speed = got / max(time.time() - t0, 0.1) / 1024 / 1024
                            print(f'\r    {got/1e6:8.1f} / {total/1e6:.1f} MB  '
                                  f'{pct:3d}%  ({speed:.1f} MB/s)   ', end='')
                print()
                if total and got < total:
                    raise IOError(f'incomplete download: {got}/{total}')
                return
        except Exception as e:
            print(f'\n    [attempt {attempt}/{RETRIES}] {e}')
            if attempt < RETRIES:
                print(f'    retrying in {RETRY_WAIT}s ...')
                time.sleep(RETRY_WAIT)
    raise IOError(f'failed to download after {RETRIES} attempts: {url}')


def install_model(name: str, url: str, target: Path) -> None:
    """下载 zip -> 解压 -> 归位到 {name}_model/ -> 写 .model_url 标记。"""
    if model_ok(target, url):
        print(f'[OK] {name}: weights already present, skip.')
        return
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        zip_path = tdp / 'model.zip'
        print(f'[..] {name}: downloading from Zenodo ...')
        download_with_resume(url, zip_path)
        print(f'[..] {name}: extracting ...')
        extract_dir = tdp / 'unzipped'
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(extract_dir)
        # 在解压结果里找含 saved_model.pb 的目录，挪到标准位置
        src = None
        for root, _dirs, files in os.walk(extract_dir):
            if 'saved_model.pb' in files:
                src = Path(root)
                break
        if src is None:
            raise IOError(f'{name}: downloaded zip has no saved_model.pb inside')
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(src), str(target))
        (target / '.model_url').write_text(url, encoding='utf-8')
    print(f'[OK] {name}: installed to {target}')


def main() -> int:
    try:
        base = base_dir()
    except Exception as e:
        print(f'[ERROR] cannot resolve pystow dir: {e}')
        return 1
    print(f'Model directory: {base}')
    base.mkdir(parents=True, exist_ok=True)
    for name, url in MODELS.items():
        try:
            install_model(name, url, base / f'{name}_model')
        except Exception as e:
            print(f'[ERROR] {name}: {e}')
            return 1
    print('All model weights are in place.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
