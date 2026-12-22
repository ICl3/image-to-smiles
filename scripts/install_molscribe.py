# -*- coding: utf-8 -*-
"""安装/复用 MolScribe 第二识别模型的独立运行环境（幂等）。

- 优先复用已有的 molscribe_trial/venv（导入通过就不动）。
- 没有现成 venv 时，检测机器上已有且带 PyTorch 的 Python（例如已装 torch 的
  Python 3.14），用 --system-site-packages 建薄 venv，跳过重复下载 torch；
  同时自动补 torchvision / timm / albumentations 等缺项。
- 找不到可用 PyTorch 时，用应用自己的 Python 新建独立 venv，安装 CPU 版
  torch + torchvision（也可用 --cuda 安装 CUDA 版）。
- 验证失败会回退到全新 CPU 安装；已有 venv 不会被自动删除。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / 'scripts' / 'molscribe_worker.py'
REQ = ROOT / 'requirements-molscribe.txt'
CPU_INDEX = 'https://download.pytorch.org/whl/cpu'
CUDA_INDEX = 'https://download.pytorch.org/whl/cu130'
TSINGHUA = 'https://pypi.tuna.tsinghua.edu.cn/simple'
TORCH_VERSION = '2.14.1'
TORCHVISION_VERSION = '0.29.1'
ALL_MODULES = ['torch', 'torchvision', 'numpy', 'pandas', 'matplotlib', 'cv2', 'PIL',
               'rdkit', 'timm', 'albumentations']


def log(msg=''):
    print(msg, flush=True)


def run(cmd, timeout=None, env=None, cwd=None):
    log('  $ ' + subprocess.list2cmdline([str(x) for x in cmd]))
    e = os.environ.copy()
    e.update({'PIP_DISABLE_PIP_VERSION_CHECK': '1', 'PIP_NO_INPUT': '1', 'PYTHONUTF8': '1'})
    if env:
        e.update(env)
    try:
        return subprocess.run([str(x) for x in cmd], timeout=timeout, env=e,
                              cwd=str(cwd) if cwd else None,
                              stdin=subprocess.DEVNULL)
    except Exception as ex:
        log('  [ERROR] %s' % ex)
        return None


def _probe_code(modules, home=None):
    paths = []
    if home is not None:
        paths = [str(Path(home) / 'shims'), str(Path(home) / 'MolScribe-main')]
    src = 'import json, sys\n'
    if paths:
        src += 'sys.path[0:0] = %s\n' % json.dumps(paths)
    src += '''
import importlib.util
out = {'ok': True, 'missing': [], 'versions': {}}
for name in %s:
    try:
        m = importlib.import_module(name)
        out['versions'][name] = getattr(m, '__version__', '')
    except Exception as e:
        out['ok'] = False
        out['missing'].append(name)
        out.setdefault('errors', {})[name] = repr(e)[:240]
print(json.dumps(out))
''' % json.dumps(modules)
    if home is not None:
        src += '''
try:
    from molscribe import MolScribe
    out['molscribe_import'] = True
except Exception as e:
    out['ok'] = False
    out['molscribe_import'] = False
    out['molscribe_error'] = repr(e)[:300]
'''
    src += "print(json.dumps(out))\n"
    return src


def _run_probe(python, code, timeout=120):
    try:
        r = subprocess.run([str(python), '-c', code], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=timeout,
                           stdin=subprocess.DEVNULL,
                           env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})
    except Exception as e:
        return {'ok': False, 'error': str(e)[:300]}
    for line in reversed((r.stdout or '').splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except Exception:
            continue
    return {'ok': False, 'error': (r.stderr or r.stdout or '')[-300:]}


def _probe_torch_info(python, timeout=90):
    code = r'''
import json, sys
out = {'python': list(sys.version_info[:3]), 'prefix': sys.prefix,
       'base_prefix': sys.base_prefix, 'executable': sys.executable}
try:
    import torch
    out['torch'] = getattr(torch, '__version__', '')
    try:
        out['cuda'] = bool(torch.cuda.is_available())
    except Exception:
        out['cuda'] = False
    try:
        import torchvision
        out['torchvision'] = getattr(torchvision, '__version__', '')
    except Exception as e:
        out['torchvision_error'] = repr(e)[:200]
except Exception as e:
    out['error'] = repr(e)[:240]
print(json.dumps(out))
'''
    return _run_probe(python, code, timeout=timeout)


def _torch_minor_parts(version):
    """2.14.1+cu130 -> (2, 14, 1)；无法解析返回 None。"""
    m = re.match(r'^\s*(\d+)\.(\d+)(?:\.(\d+))?', str(version or ''))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def expected_torchvision(torch_version):
    """本机 PyTorch 2.x 与 torchvision 的配对：0.(x+15).patch。"""
    p = _torch_minor_parts(torch_version)
    if not p or p[0] != 2 or p[1] < 0:
        return None
    return '0.%d.%d' % (p[1] + 15, p[2])


def _add_candidate(paths, seen, p):
    if not p:
        return
    try:
        path = Path(p).expanduser().resolve()
    except OSError:
        return
    key = os.path.normcase(str(path))
    if key in seen or not path.is_file():
        return
    seen.add(key)
    paths.append(str(path))


def candidate_pythons():
    """列出机器上可能的 Python 解释器（不会导入 torch 或读它们的配置）。"""
    paths, seen = [], set()
    if os.name == 'nt':
        try:
            r = subprocess.run(['py', '-0p'], capture_output=True, text=True,
                               encoding='utf-8', errors='replace', timeout=15)
            for line in (r.stdout or '').splitlines():
                m = re.search(r'([A-Za-z]:\\.*?python\.exe)\s*$', line.strip(), re.I)
                if m:
                    _add_candidate(paths, seen, m.group(1))
        except Exception:
            pass
    base = getattr(sys, '_base_executable', None)
    if base:
        _add_candidate(paths, seen, base)
    _add_candidate(paths, seen, sys.executable)
    names = ['python', 'python3', 'python3.14', 'python3.13', 'python3.12',
             'python3.11', 'python3.10']
    if os.name == 'nt':
        names += ['python.exe', 'python3.exe']
    for name in names:
        _add_candidate(paths, seen, shutil.which(name))
    return paths


def find_torch_python(exclude=None):
    """找出可用、不在别的 venv 里、且有 PyTorch 的 Python；优先已有 torchvision。"""
    found = []
    for p in candidate_pythons():
        if exclude and os.path.normcase(str(p)) == os.path.normcase(str(exclude)):
            continue
        info = _probe_torch_info(p)
        if info.get('error') or not info.get('torch'):
            continue
        ver = info.get('python') or []
        if len(ver) < 2 or not (3, 10) <= (ver[0], ver[1]) <= (3, 14):
            continue
        if info.get('prefix') != info.get('base_prefix'):
            continue  # 不拿别的 venv 当底子；基础 Python 才是可复用的
        tv = expected_torchvision(info.get('torch'))
        if not tv:
            continue
        info['_path'] = p
        info['_tv_pin'] = tv
        found.append(info)
    found.sort(key=lambda x: (bool(x.get('torchvision')), x.get('python', [0, 0])),
               reverse=True)
    return found[0] if found else None


def venv_python(venv_dir):
    if os.name == 'nt':
        return Path(venv_dir) / 'Scripts' / 'python.exe'
    return Path(venv_dir) / 'bin' / 'python'


def base_python():
    b = getattr(sys, '_base_executable', None)
    if b and Path(b).is_file():
        return str(b)
    return sys.executable


def make_venv(python, venv_dir, system_site=False):
    if Path(venv_dir).exists():
        log('[ERROR] Environment folder already exists: %s' % venv_dir)
        return False
    cmd = [python, '-m', 'venv']
    if system_site:
        cmd.append('--system-site-packages')
    cmd.append(str(venv_dir))
    r = run(cmd, timeout=600)
    return bool(r is not None and r.returncode == 0)


def _pip(python, args, timeout=None):
    return run([python, '-m', 'pip', 'install', '--disable-pip-version-check',
                '--no-input', '--timeout', '60', '--retries', '5', '--prefer-binary'] + args,
               timeout=timeout)


def install_requirements(python):
    log('[..] Installing MolScribe Python packages (may take several minutes) ...')
    r = _pip(python, ['-r', str(REQ)])
    if r is not None and r.returncode == 0:
        return True
    log('[WARN] default index failed, retrying with Tsinghua mirror ...')
    r = _pip(python, ['-r', str(REQ), '-i', TSINGHUA])
    return bool(r is not None and r.returncode == 0)


def install_torch_pair(python, cuda=False):
    index = CUDA_INDEX if cuda else CPU_INDEX
    specs = ['torch==' + TORCH_VERSION, 'torchvision==' + TORCHVISION_VERSION]
    log('[..] Installing PyTorch %s + torchvision %s (%s) ...' % (
        TORCH_VERSION, TORCHVISION_VERSION, 'CUDA' if cuda else 'CPU'))
    r = _pip(python, ['--index-url', index] + specs, timeout=1800)
    if r is not None and r.returncode == 0:
        return True
    if not cuda and os.name == 'nt':
        log('[WARN] PyTorch CPU index failed; trying the default PyPI index ...')
        r = _pip(python, specs, timeout=1800)
        if r is not None and r.returncode == 0:
            return True
    log('[ERROR] PyTorch installation failed.')
    return False


def install_torchvision(python, version):
    log('[..] Installing torchvision %s (matching existing PyTorch) ...' % version)
    for args in (['--index-url', CPU_INDEX, '--no-deps', 'torchvision==' + version],
                 ['--no-deps', 'torchvision==' + version]):
        r = _pip(python, args, timeout=600)
        if r is not None and r.returncode == 0:
            return True
    return False


def probe_environment(python, home):
    return _run_probe(python, _probe_code(ALL_MODULES, home=home), timeout=180)


def ensure_environment(python, home, cuda=False, prefix='[..]'):
    """在已有可运行的 python 里补齐依赖；返回 True/False。"""
    info = _probe_torch_info(python)
    if info.get('error') or not info.get('torch'):
        log('%sNo PyTorch in this environment; installing a fresh pair.' % prefix)
        if not install_torch_pair(python, cuda=cuda):
            return False
    else:
        tv_pin = expected_torchvision(info.get('torch'))
        tv_ok = bool(info.get('torchvision'))
        if not tv_ok:
            if not tv_pin:
                log('[ERROR] Cannot infer a matching torchvision for torch %s' % info.get('torch'))
                return False
            if not install_torchvision(python, tv_pin):
                return False
        elif tv_pin and not str(info.get('torchvision', '')).startswith(tv_pin.rsplit('.', 1)[0]):
            log('[WARN] torchvision %s may not match torch %s; installing %s ...' % (
                info.get('torchvision'), info.get('torch'), tv_pin))
            if not install_torchvision(python, tv_pin):
                return False
    if not install_requirements(python):
        return False
    result = probe_environment(python, home)
    if result.get('ok'):
        ver = result.get('versions', {})
        tinfo = _probe_torch_info(python)
        log('[OK] MolScribe environment is ready.')
        log('     Python:     %s' % '.'.join(str(x) for x in tinfo.get('python', [])))
        log('     torch:      %s  CUDA=%s' % (
            ver.get('torch', '?'), bool(tinfo.get('cuda'))))
        log('     torchvision:%s' % ver.get('torchvision', '?'))
        log('     timm:       %s' % ver.get('timm', '?'))
        return True
    log('[ERROR] Verification failed: missing %s' % ', '.join(result.get('missing', [])))
    if result.get('molscribe_error'):
        log('        MolScribe import: %s' % result['molscribe_error'])
    return False


def remove_created_venv(venv_dir):
    # 只在本次脚本刚创建的目录上调用，绝不自动删用户已有的环境。
    try:
        shutil.rmtree(str(venv_dir))
        return True
    except Exception as e:
        log('[WARN] Could not remove temporary environment %s: %s' % (venv_dir, e))
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--home', default=os.environ.get('IOSM_MOLSCRIBE_HOME')
                    or str(ROOT / 'molscribe_trial'))
    ap.add_argument('--cuda', action='store_true', help='新装 torch 时使用 CUDA 版（默认 CPU）')
    ap.add_argument('--fresh', action='store_true',
                    help='不复用现有 MolScribe 或系统 Python 的 PyTorch，新建完全隔离的 venv（不会覆盖已有 venv）')
    ap.add_argument('--python', default=None, help='--fresh 或新建 venv 时使用的 Python 解释器')
    args = ap.parse_args()
    home = Path(args.home).expanduser().resolve()
    venv_dir = home / 'venv'
    venv_py = venv_python(venv_dir)
    log('MolScribe home: %s' % home)
    if not (home / 'MolScribe-main' / 'molscribe').is_dir() or not (home / 'shims' / 'SmilesPE').is_dir():
        log('[ERROR] MolScribe source is missing under %s' % home)
        log('        Restore the MolScribe-main/ and shims/ folders from the software package.')
        return 1
    if not WORKER.is_file() or not REQ.is_file():
        log('[ERROR] Missing scripts/molscribe_worker.py or requirements-molscribe.txt')
        return 1
    if args.python and not Path(args.python).is_file():
        log('[ERROR] Python interpreter not found: %s' % args.python)
        return 1
    if args.fresh and venv_dir.exists():
        log('[ERROR] --fresh does not overwrite an existing environment: %s' % venv_dir)
        log('        Rename/remove it first, or omit --fresh to reuse/repair it.')
        return 1

    # 1) 已有 venv：先验证；不完整就补齐，不重建。
    if not args.fresh and venv_py.is_file():
        log('[..] Found existing MolScribe environment; checking it ...')
        result = probe_environment(str(venv_py), home)
        if result.get('ok'):
            log('[OK] Existing MolScribe environment is usable; reusing it (no download).')
            log('     Environment: %s' % venv_py)
            return 0
        log('[..] Existing environment is incomplete (%s); completing missing pieces ...' %
            ', '.join(result.get('missing', []) or ['MolScribe import']))
        if ensure_environment(str(venv_py), home, cuda=args.cuda):
            log('[OK] MolScribe environment repaired: %s' % venv_py)
            return 0
        log('[ERROR] Could not repair existing environment %s' % venv_dir)
        log('        You can rename/remove that folder and rerun setup to start fresh.')
        return 1

    # 2) 没有 venv（且未要求全新环境）：先看本机是否有已装 torch 的 Python 可复用。
    found = None
    if not args.fresh:
        found = find_torch_python(exclude=str(ROOT / 'venv' / 'Scripts' / 'python.exe')
                                  if os.name == 'nt' else str(ROOT / 'venv' / 'bin' / 'python'))
    if found:
        p = found['_path']
        log('[..] Reusing existing Python %s with PyTorch %s (%s)' % (
            '.'.join(str(x) for x in found.get('python', [])) or p,
            found.get('torch'),
            'CUDA' if found.get('cuda') else 'CPU'))
        log('     Python: %s' % p)
        created = make_venv(p, venv_dir, system_site=True)
        if created:
            vp = venv_python(venv_dir)
            if ensure_environment(str(vp), home, cuda=args.cuda):
                log('[OK] MolScribe environment ready (thin venv reusing system PyTorch): %s' % vp)
                return 0
            log('[WARN] Thin-venv setup failed; falling back to a fresh CPU environment.')
            if not remove_created_venv(venv_dir):
                return 1
        else:
            log('[WARN] Could not create thin venv with that Python; falling back to a fresh CPU environment.')

    # 3) 全新 CPU（或 --cuda）venv。
    base = args.python or base_python()
    log('[..] Creating a fresh MolScribe environment with %s' % base)
    if not make_venv(base, venv_dir, system_site=False):
        log('[ERROR] Failed to create %s' % venv_dir)
        return 1
    vp = venv_python(venv_dir)
    if not ensure_environment(str(vp), home, cuda=args.cuda):
        log('[ERROR] MolScribe environment setup failed: %s' % venv_dir)
        return 1
    log('[OK] MolScribe environment ready: %s' % vp)
    return 0


if __name__ == '__main__':
    sys.exit(main())
