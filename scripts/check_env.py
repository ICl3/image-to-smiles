# -*- coding: utf-8 -*-
"""环境自检。

--quick（start_app.bat 每次启动跑，10 秒内）：
    venv / 轻量依赖 / decimer+TF 包文件存在（不真 import）/ 模型权重 /
    Ketcher / MolScribe 文件在位 / 端口
--full（setup.bat 终验跑）：
    以上全部 + 真正加载识别引擎（走 app 实际用的 fast loader 路径）+ 一次冒烟推理
    + MolScribe 第二引擎（如已安装）真实启动与一次冒烟识别

退出码语义（重要，别改回去）：
    0 = 所有检查通过
    1 = 有**致命**项不通过（缺少依赖、引擎起不来、端口全占…）
    [BAD] 计为致命、[WARN] 只提示不影响退出码。
    历史教训：旧版 bad() 只打印不计数、末尾无条件 sys.exit(0)，
    结果「画板文件缺了」「端口全被占」也照样报 All checks passed，
    setup.bat 会在环境已经坏掉的情况下打印 setup finished OK。
"""
import base64
import importlib.util
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)

SUPPORTED_ARGS = ('--quick', '--full')
UNKNOWN = [a for a in sys.argv[1:] if a not in SUPPORTED_ARGS]
if UNKNOWN:
    print('Unknown argument(s): ' + ' '.join(UNKNOWN))
    print('Usage: check_env.py [--quick | --full]   (default: --quick)')
    sys.exit(2)

FULL = '--full' in sys.argv
ok_count = 0
bad_count = 0
warn_count = 0


def ok(msg: str) -> None:
    global ok_count
    ok_count += 1
    print(f'  [OK]   {msg}')


def bad(msg: str, hint: str = '') -> None:
    """致命项：最终退出码为 1。"""
    global bad_count
    bad_count += 1
    print(f'  [BAD]  {msg}')
    if hint:
        print(f'         -> {hint}')


def warn(msg: str, hint: str = '') -> None:
    """非致命项：只提示，不影响退出码。"""
    global warn_count
    warn_count += 1
    print(f'  [WARN] {msg}')
    if hint:
        print(f'         -> {hint}')


def section(title: str) -> None:
    print(f'\n-- {title} ' + '-' * max(0, 52 - len(title)))


# ---------------------------------------------------------------- venv
section('1. Python environment')
if sys.prefix == sys.base_prefix:
    bad('not running inside a venv', 'run setup.bat first')
    sys.exit(1)
ok(f'venv at {sys.prefix}')
ok(f'Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')
if not (3, 10) <= sys.version_info[:2] < (3, 14):
    bad('Python version not supported (need 3.10-3.13)',
        'TensorFlow has no Windows wheel outside this range')
    sys.exit(1)
ok('Python version supported (3.10-3.13)')

# ------------------------------------------------------ light imports
section('2. Light dependencies (fast import)')
LIGHT_DEPS = ['flask', 'rdkit', 'PIL', 'numpy', 'cv2', 'pystow']
missing_light = []
for mod in LIGHT_DEPS:
    try:
        __import__(mod)
        ok(mod)
    except Exception as e:
        missing_light.append(mod)
        bad(mod, str(e)[:120])
if missing_light:
    print('\nDependency check failed. Fix with:')
    print('  venv\\Scripts\\python.exe -m pip install -r requirements.txt')
    sys.exit(1)

# ------------------------------------------------------ optional desktop deps
section('2b. Optional desktop dependencies (tray / native window)')
for mod, pkg in [('webview', 'pywebview'), ('pystray', 'pystray')]:
    try:
        __import__(mod)
        ok(pkg)
    except Exception as e:
        warn('%s not installed' % pkg,
             'tray / native window unavailable; app falls back to the browser '
             '(fix: venv\\Scripts\\python.exe -m pip install -r requirements.txt)')

# --------------------------------------------- heavy packages (no import)
section('3. Recognition engine files (checked without importing)')
for pkg in ['DECIMER', 'tensorflow']:
    # 注意：PyPI 包名 decimer，真实模块名是大写 DECIMER（import 区分大小写）
    spec = importlib.util.find_spec(pkg)
    if spec is None:
        bad(f'{pkg} not installed', 'rerun setup.bat')
        sys.exit(1)
    ok(f'{pkg} package present')

# ---------------------------------------------------------- weights
section('4. Model weights')
try:
    import pystow
    base = Path(pystow.join('DECIMER-V2'))
except Exception:
    base = Path.home() / '.data' / 'DECIMER-V2'
if base.exists() and any(base.glob('*/saved_model.pb')):
    ok(f'weights found under {base}')
elif FULL:
    bad('DECIMER model weights missing',
        f'no weights under {base}\n'
        '         -> run: venv\\Scripts\\python.exe scripts\\download_models.py')
else:
    warn('DECIMER model weights missing',
         f'no weights under {base}\n'
         '         -> run: venv\\Scripts\\python.exe scripts\\download_models.py\n'
         '         -> the app can also download them itself on first use, just slow')

# ------------------------------------------------------ static assets
# 画板现在是 Ketcher：本地 vendor 的 ESM bundle（约 9.5MB）+ Indigo WASM（约 11MB）
# + 独立的 worker 脚本。少任何一个文件，页面表现都是"工具栏能画出来、但任何结构
# 操作永远不返回"——所以这里连体积下限一起查（缺文件比体积异常更常见）。
section('5. Front-end drawing board (Ketcher, vendored locally)')
_kdir = Path(__file__).resolve().parent / 'static' / 'ketcher'
_kproblems = []
if not _kdir.exists():
    _kproblems.append(('static/ketcher/ not found',
                       'copy scripts/static/ketcher/ back from a backup'))
else:
    _need = [
        ('ketcher.bundle.js', 5_000_000, '主 bundle'),
        ('ketcher.bundle.css', 50_000, 'Ketcher 样式'),
    ]
    for name, min_bytes, label in _need:
        p = _kdir / name
        if not p.is_file():
            _kproblems.append(('%s missing（%s）' % (name, label),
                               'drawing board will not load'))
        elif p.stat().st_size < min_bytes:
            _kproblems.append(('%s 只有 %d 字节（%s 应该 ≥%d）'
                               % (name, p.stat().st_size, label, min_bytes),
                               'the bundle is truncated; re-deploy it'))
    if not list(_kdir.glob('indigoWorker-*.js')):
        _kproblems.append(('indigoWorker-*.js missing',
                           'Ketcher 的 Indigo worker；缺了会让所有结构操作挂住'))
    wasm = list(_kdir.glob('indigo-ketcher-*.wasm'))
    if not wasm:
        _kproblems.append(('indigo-ketcher-*.wasm missing',
                           'Indigo 引擎本体（约 11MB）'))
    elif max(p.stat().st_size for p in wasm) < 5_000_000:
        _kproblems.append(('indigo-ketcher-*.wasm 体积异常',
                           'WASM 被截断；重新部署 static/ketcher/'))
for msg, hint in _kproblems:
    if FULL:
        bad(msg, hint)
    else:
        warn(msg, hint + ' (drawing board unavailable; SMILES box still works)')
if not _kproblems:
    ok('Ketcher present (%.1f MB bundle + %.1f MB Indigo WASM, works offline)'
       % ((_kdir / 'ketcher.bundle.js').stat().st_size / 1e6,
          max(p.stat().st_size for p in wasm) / 1e6))
# 图内标签 OCR 是可选增强（rapidocr_onnxruntime，纯 CPU）：没装不影响识别
try:
    import importlib.util as _ilu
    if _ilu.find_spec('rapidocr_onnxruntime'):
        print('  [INFO] label OCR available (rapidocr_onnxruntime) — '
              '图内缩写标签核对已启用')
    else:
        print('  [INFO] label OCR not installed — 缩写标签核对会跳过（识别不受影响）')
except Exception:
    pass

# ---------------------------------------------- MolScribe (optional 2nd engine)
section('6. MolScribe second engine (optional)')
ROOT = Path(__file__).resolve().parent.parent
MOS_ENABLED = os.environ.get('IOSM_MOS', '1') != '0'
MOS_HOME = Path(os.environ.get('IOSM_MOLSCRIBE_HOME') or (ROOT / 'molscribe_trial'))
_MOS_BIN = ('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')
MOS_PY = Path(os.environ.get('IOSM_MOLSCRIBE_PY') or (MOS_HOME.joinpath('venv', *_MOS_BIN)))
MOS_CKPT = Path(os.environ.get('IOSM_MOLSCRIBE_CKPT') or (MOS_HOME / 'swin_base_char_aux_1m.pth'))
MOS_WORKER = Path(__file__).resolve().parent / 'molscribe_worker.py'
_mos_py_cmd = ('%s' % MOS_PY) if MOS_PY.is_file() else 'venv/Scripts/python.exe'
_mos_hint = (
    '         -> run: %s scripts/install_molscribe.py\n'
    '         -> then: %s scripts/download_molscribe.py' % (_mos_py_cmd, _mos_py_cmd))
if not MOS_ENABLED:
    print('  [INFO] MolScribe disabled by IOSM_MOS=0 (single-engine mode)')
else:
    _mos_missing = []
    if not (MOS_HOME / 'MolScribe-main' / 'molscribe').is_dir():
        _mos_missing.append('MolScribe-main/ source')
    if not (MOS_HOME / 'shims' / 'SmilesPE').is_dir():
        _mos_missing.append('shims/SmilesPE')
    if not MOS_PY.is_file():
        _mos_missing.append('venv Python')
    if not MOS_CKPT.is_file():
        _mos_missing.append('model weight')
    if not MOS_WORKER.is_file():
        _mos_missing.append('scripts/molscribe_worker.py')
    if _mos_missing:
        warn('MolScribe second engine incomplete: ' + ', '.join(_mos_missing), _mos_hint)
    else:
        ok('MolScribe files present (source, venv, weight)')
        if not FULL:
            # 快速模式也要验证一次真实导入，避免“文件都在但 torch/torchvision 坏了”
            # 被安装向导误判为 MolScribe 可用。只导入，不加载模型，几秒钟。
            try:
                _import_probe = subprocess.run(
                    [str(MOS_PY), '-c',
                     "import sys,os; h=sys.argv[1]; "
                     "sys.path.insert(0,os.path.join(h,'shims')); "
                     "sys.path.insert(0,os.path.join(h,'MolScribe-main')); "
                     "import torch, torchvision; "
                     "from molscribe import MolScribe; "
                     "print('torch', torch.__version__, "
                     "'torchvision', torchvision.__version__, "
                     "'cuda', torch.cuda.is_available())",
                     str(MOS_HOME)],
                    cwd=str(MOS_HOME), capture_output=True, text=True,
                    encoding='utf-8', errors='replace', timeout=45,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if _import_probe.returncode == 0:
                    _tail = [x for x in (_import_probe.stdout or '').splitlines() if x.strip()]
                    ok('MolScribe imports OK (%s)'
                       % (_tail[-1] if _tail else 'torch ready'))
                else:
                    _err = ((_import_probe.stderr or _import_probe.stdout or '')
                            .strip().splitlines())
                    warn('MolScribe files present but import failed: %s'
                         % (_err[-1][:160] if _err else 'unknown error'),
                         'recognition still works with DECIMER only; '
                         'rerun install_molscribe.py')
            except Exception as _e:
                warn('MolScribe import check failed: %s' % str(_e)[:160],
                     'recognition still works with DECIMER only; '
                     'rerun install_molscribe.py')
        if FULL:
            _mos_py_exe = str(MOS_PY)
            _img_path = ROOT / 'test_images' / 'pyridine.png'
            _proc = None
            _lines = queue.Queue()

            def _mos_reader(stream):
                try:
                    for _raw in iter(stream.readline, b''):
                        _lines.put(_raw.decode('utf-8', 'replace').strip())
                except Exception:
                    pass
                finally:
                    _lines.put(None)

            def _mos_smoke(timeout=240):
                global _proc
                try:
                    _proc = subprocess.Popen(
                        [_mos_py_exe, str(MOS_WORKER), '--home', str(MOS_HOME),
                         '--ckpt', str(MOS_CKPT), '--warmup', str(_img_path)],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, cwd=str(MOS_HOME),
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                except Exception as e:
                    return None, 'cannot start worker: %r' % e
                threading.Thread(target=_mos_reader, args=(_proc.stdout,), daemon=True).start()
                t0 = time.time()
                ready = None
                while time.time() - t0 < timeout:
                    if _proc.poll() is not None:
                        return None, 'worker exited (%s)' % _proc.returncode
                    try:
                        _line = _lines.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    if _line is None:
                        return None, 'worker closed stdout'
                    if not _line:
                        continue
                    try:
                        _obj = json.loads(_line)
                    except Exception:
                        continue
                    if _obj.get('event') == 'ready':
                        ready = _obj
                        break
                if ready is None:
                    return None, 'worker was not ready within %ss' % timeout
                try:
                    _b64 = base64.b64encode(_img_path.read_bytes()).decode('ascii')
                    _proc.stdin.write((json.dumps({'id': 1, 'png_b64': _b64}) + '\n').encode('utf-8'))
                    _proc.stdin.flush()
                except Exception as e:
                    return None, 'cannot send smoke request: %r' % e
                while time.time() - t0 < timeout:
                    if _proc.poll() is not None:
                        return None, 'worker exited during smoke (%s)' % _proc.returncode
                    try:
                        _line = _lines.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    if _line is None:
                        return None, 'worker closed stdout'
                    try:
                        _obj = json.loads(_line)
                    except Exception:
                        continue
                    if _obj.get('id') != 1:
                        continue
                    if _obj.get('status') == 'ok' and _obj.get('smiles'):
                        return {'device': ready.get('device', '?'), 'smiles': _obj['smiles']}, None
                    return None, 'smoke failed: %s' % str(_obj.get('message'))[:160]
                return None, 'smoke timeout after %ss' % timeout

            try:
                _mos_start = time.time()
                _info, _err = _mos_smoke()
                if _info:
                    ok('MolScribe smoke OK (device=%s, %.0fs) -> %s'
                       % (_info['device'], time.time() - _mos_start, _info['smiles']))
                else:
                    warn('MolScribe smoke failed: %s' % _err,
                         'recognition still works with DECIMER only; rerun install_molscribe.py')
            finally:
                if _proc is not None:
                    try:
                        _proc.terminate()
                        _proc.wait(timeout=5)
                    except Exception:
                        try:
                            _proc.kill()
                        except Exception:
                            pass

# ------------------------------------------------- full: real load
if FULL:
    section('7. Real engine load + smoke prediction (1-2 minutes, not frozen)')
    t0 = time.time()
    engine = None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import decimer_loader
        engine = decimer_loader.load_engine()
        ok(f'fast loader ready (main model only) in {time.time() - t0:.0f} s')
    except Exception as e:
        warn('fast loader failed -> app will fall back to the full DECIMER load', repr(e)[:200])

    if engine is None:
        # 降级路径：这才会去 import 原厂 DECIMER（会同时加载 HandDrawn 模型）
        t1 = time.time()
        try:
            from DECIMER import predict_SMILES
            ok(f'legacy DECIMER path loaded in {time.time() - t1:.0f} s')

            class _Legacy:
                predict = staticmethod(lambda arr: predict_SMILES(arr))
            engine = _Legacy()
        except Exception as e:
            bad('DECIMER failed to load on both paths', repr(e)[:300])
            sys.exit(1)

    # 冒烟推理：只看"能不能跑出东西"，不判对错（准确率由 benchmark.py 管）
    try:
        import numpy as np
        from PIL import Image
        img_path = Path(__file__).resolve().parent.parent / 'test_images' / 'pyridine.png'
        if img_path.exists():
            arr = np.asarray(Image.open(img_path).convert('RGB'))
            smi = engine.predict(arr)
            if smi:
                ok(f'smoke prediction OK -> {smi}')
            else:
                bad('engine returned an empty SMILES on the built-in test image',
                    'recognition would always fail; check the DECIMER install')
        else:
            warn('test_images/pyridine.png missing, smoke prediction skipped')
    except Exception as e:
        bad('smoke prediction crashed', repr(e)[:300])

# ------------------------------------------------------------ ports
section('8. Ports 5000-5009')
free = []
for port in range(5000, 5010):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(('127.0.0.1', port))
        free.append(port)
    except OSError:
        pass
    finally:
        s.close()
if free:
    ok(f'{len(free)} of 10 ports free (first: {free[0]})')
else:
    bad('all ports 5000-5009 busy',
        'close other apps using these ports, or the app cannot start')

# ------------------------------------------------------------ summary
print()
if bad_count:
    print(f'FAILED: {bad_count} fatal problem(s), {warn_count} warning(s), {ok_count} item(s) OK.')
    print('Fix the [BAD] items above and run this script again.')
    sys.exit(1)
if warn_count:
    print(f'All fatal checks passed ({ok_count} OK, {warn_count} warning(s)).')
else:
    print(f'All checks passed ({ok_count} items).')
sys.exit(0)
