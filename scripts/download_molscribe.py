# -*- coding: utf-8 -*-
"""预下载 MolScribe 第二识别模型权重（setup 调用）。

默认放到 molscribe_trial/swin_base_char_aux_1m.pth（或 IOSM_MOLSCRIBE_HOME 指定目录）。
支持断点续传、失效文件校验与镜像回退；已存在且校验通过的权重会直接跳过。
"""
import argparse
import hashlib
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = ROOT / 'molscribe_trial' / 'swin_base_char_aux_1m.pth'
MODEL_FILENAME = 'swin_base_char_aux_1m.pth'
MODEL_SIZE = 1134940406
MODEL_SHA256 = '6f0df56fa32b5ffc21f8c7f311ef333da522f590bf5622e966c6bcb1f2d9ea1d'
URLS = (
    'https://hf-mirror.com/yujieq/MolScribe/resolve/main/' + MODEL_FILENAME,
    'https://huggingface.co/yujieq/MolScribe/resolve/main/' + MODEL_FILENAME,
)
CHUNK = 4 * 1024 * 1024
RETRIES = 5
RETRY_WAIT = 3
TIMEOUT = 120


def _p(msg='', end='\n'):
    print(msg, end=end, flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def is_valid(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != MODEL_SIZE:
            return False
        return sha256_file(path) == MODEL_SHA256
    except OSError:
        return False


def _progress_line(done: int, t0: float) -> str:
    pct = min(100, done * 100 // MODEL_SIZE)
    speed = done / max(time.time() - t0, 0.1) / 1024 / 1024
    return '    %8.1f / %.1f MB  %3d%%  (%.1f MB/s)' % (
        done / 1e6, MODEL_SIZE / 1e6, pct, speed)


def _download_part(part: Path) -> None:
    """把文件下载到 .part；中途断链会保留已下部分供下一次续传。"""
    part.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for attempt in range(1, RETRIES + 1):
        for url in URLS:
            have = part.stat().st_size if part.exists() else 0
            if have > MODEL_SIZE:
                try:
                    part.unlink()
                except OSError:
                    pass
                have = 0
            if have == MODEL_SIZE:
                return
            headers = {'User-Agent': 'image-to-smiles-setup/1.1'}
            if have:
                headers['Range'] = 'bytes=%d-' % have
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    status = getattr(resp, 'status', None) or resp.getcode()
                    if status == 416:
                        if have == MODEL_SIZE:
                            return
                        raise IOError('server rejected resume range (416)')
                    if have and status == 206:
                        mode = 'ab'
                        start = have
                        crange = resp.headers.get('Content-Range', '')
                        if crange:
                            try:
                                if int(crange.rsplit('/', 1)[1]) != MODEL_SIZE:
                                    raise IOError('remote size does not match expected model size')
                            except ValueError:
                                pass
                    else:
                        # 服务器不支持 Range 时只能从头下；已下部分会被覆盖。
                        mode = 'wb'
                        start = 0
                        have = 0
                    done = start
                    t0 = time.time()
                    last_pct = -10
                    tty = bool(getattr(sys.stdout, 'isatty', lambda: False)())
                    with part.open(mode) as f:
                        while True:
                            chunk = resp.read(CHUNK)
                            if not chunk:
                                break
                            f.write(chunk)
                            done += len(chunk)
                            pct = done * 100 // MODEL_SIZE
                            if tty:
                                _p(_progress_line(done, t0), end='\r')
                            elif pct >= last_pct + 5:
                                _p(_progress_line(done, t0))
                                last_pct = pct
                    if tty:
                        _p()
                    got = part.stat().st_size if part.exists() else 0
                    if got != MODEL_SIZE:
                        raise IOError('incomplete download: %d / %d bytes' % (got, MODEL_SIZE))
                    return
            except Exception as e:
                last_err = e
                _p('    [attempt %d/%d, %s] %s' % (attempt, RETRIES, url.split('/')[2], e))
        if attempt < RETRIES:
            time.sleep(RETRY_WAIT)
    raise IOError('failed to download %s: %s' % (MODEL_FILENAME, last_err))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dest', default=None, help='权重落盘路径（默认 molscribe_trial/ 下）')
    ap.add_argument('--force', action='store_true', help='即使已有正确文件也重新下载')
    args = ap.parse_args()
    dest = Path(args.dest) if args.dest else DEFAULT_DEST
    if dest.is_dir():
        _p('[ERROR] --dest points to a directory: %s' % dest)
        return 1
    _p('[..] MolScribe weights: %s' % dest)
    if dest.is_file() and not args.force:
        if is_valid(dest):
            _p('[OK] MolScribe weights already present and verified, skip.')
            return 0
        _p('[WARN] Existing MolScribe weights failed the size/hash check; downloading a fresh copy.')
    part = dest.with_name(dest.name + '.part')
    if args.force and part.exists():
        try:
            part.unlink()
        except OSError:
            pass
    for attempt in (1, 2):
        try:
            _download_part(part)
        except Exception as e:
            _p('[ERROR] %s' % e)
            _p('        Retry later with:  venv\\Scripts\\python.exe scripts\\download_molscribe.py')
            return 1
        _p('[..] Verifying SHA-256 (about 2-4 seconds) ...')
        if is_valid(part):
            try:
                os.replace(part, dest)
            except OSError as e:
                _p('[ERROR] Cannot move downloaded file into place: %s' % e)
                return 1
            _p('[OK] MolScribe weights installed: %s' % dest)
            return 0
        try:
            part.unlink()
        except OSError:
            pass
        _p('[WARN] Downloaded file failed verification (attempt %d/2).' % attempt)
    _p('[ERROR] Could not obtain a valid MolScribe weight file.')
    _p('        Retry later with:  venv\\Scripts\\python.exe scripts\\download_molscribe.py')
    return 1


if __name__ == '__main__':
    sys.exit(main())
