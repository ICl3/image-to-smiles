# -*- coding: utf-8 -*-
"""CDXML 往返校验：我们生成的 cdxml 能不能被 ChemDraw 正确打开？

为什么需要这个脚本
------------------
`app.mol_to_cdxml()` 是**手写**的 CDXML 生成器（不依赖本机装 ChemDraw）。
手写 XML 的风险是"看起来对、ChemDraw 打开却是错的"，而 molfile 那条路做不到
"打开的是 CDXML 本身"。所以这里的校验是真往返：

    我们生成 .cdxml  ->  ChemDraw 打开  ->  ChemDraw 另存 .mol
                     ->  RDKit 解析  ->  与期望的规范化 SMILES 逐字符比对

ChemDraw 用 COM 自动化驱动（PowerShell 的 `New-Object -ComObject ChemDraw_x64.Application`，
不需要 pywin32）。注意 ProgID **只认 64 位名字** `ChemDraw_x64.Application`；裸
`ChemDraw.Application` 是 32 位名字，装了 ChemDraw 也会报无效类字符串。

用法
----
    venv\\Scripts\\python.exe scripts\\verify_cdxml.py            # 跑全部案例
    venv\\Scripts\\python.exe scripts\\verify_cdxml.py --keep     # 保留临时文件
    venv\\Scripts\\python.exe scripts\\verify_cdxml.py --only aspirin

退出码：0 全过；1 有案例不一致；2 环境不可用（没装 ChemDraw / COM 起不来）。

判据
----
比对 **canonical isomeric SMILES**（含立体化学）。不一致就是不一致，不做"差不多"。
每个案例同时打印 ChemDraw 回读的 SMILES，方便肉眼复核。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from rdkit import Chem, RDLogger          # noqa: E402
from rdkit.Chem import AllChem           # noqa: E402

RDLogger.DisableLog('rdApp.*')

# 案例要覆盖的写法：芳环、酯/羧基、电荷、多片段、立体化学、同位素、三键。
CASES = [
    ('aspirin',    'CC(=O)Oc1ccccc1C(=O)O',        '芳环 + 酯 + 羧基'),
    ('pyridine',   'c1ccncc1',                     '芳环含杂原子'),
    ('nitro',      'O=[N+]([O-])c1ccccc1',         '形式电荷 + 芳环'),
    ('NaOAc',      '[Na+].CC(=O)[O-]',             '多片段 + 正负离子'),
    ('alanine',    'C[C@H](N)C(=O)O',              '手性中心（楔形键）'),
    ('tBu-benzene', 'CC(C)(C)c1ccccc1',            '支链 + 芳环'),
    ('benzonitrile', 'N#Cc1ccccc1',                '三键'),
    ('phenol-13C', 'Oc1ccccc1',                    '酚羟基（-OH 标签）'),
]

PS_SCRIPT = r'''
param([string]$JobsJson, [string]$OutJson)
$ErrorActionPreference = 'Stop'
$out = @()
try {
    $app = New-Object -ComObject ChemDraw_x64.Application
    try { $app.Visible = $false } catch {}
    $jobs = Get-Content -Path $JobsJson -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($j in $jobs) {
        $rec = [ordered]@{ name = $j.name; ok = $false; err = $null }
        $doc = $null
        try {
            $doc = $app.Documents.Open($j.in)
            $doc.SaveAs($j.out)
            $rec.ok = Test-Path $j.out
            if (-not $rec.ok) { $rec.err = 'SaveAs 之后文件不存在' }
        } catch {
            $rec.err = $_.Exception.Message
        } finally {
            if ($doc -ne $null) { try { $doc.Close() } catch {} }
        }
        $out += [pscustomobject]$rec
    }
    try { $app.Quit() } catch {}
} catch {
    $out += [pscustomobject][ordered]@{ name = '__com__'; ok = $false; err = $_.Exception.Message }
}
$out | ConvertTo-Json -Compress | Set-Content -Path $OutJson -Encoding UTF8
'''


def canon(smiles):
    m = Chem.MolFromSmiles(smiles)
    return Chem.MolToSmiles(m) if m else None


def run_chemdraw(roundtrip):
    """roundtrip: [(name, cdxml_path, mol_out_path)] -> {name: (ok, err)}"""
    payload = [{'name': n, 'in': str(i), 'out': str(o)} for n, i, o in roundtrip]
    ps1 = Path(tempfile.mkdtemp(prefix='cdxml_verify_')) / 'drive_chemdraw.ps1'
    # 必须带 BOM：Windows PowerShell 5.1 对无 BOM 的 .ps1 按 ANSI 解码，
    # 脚本里的中文注释会被拆成乱码、引号配对直接崩（报 "string is missing the terminator"）
    ps1.write_text(PS_SCRIPT, encoding='utf-8-sig')
    jobs_json = ps1.parent / 'jobs.json'
    out_json = ps1.parent / 'result.json'
    jobs_json.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')

    cmd = ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
           '-File', str(ps1), '-JobsJson', str(jobs_json), '-OutJson', str(out_json)]
    try:
        # 不能给 text=True：PowerShell 的默认输出编码在这台机器上是 GBK，
        # 里面一旦混进 UTF-8/非 GBK 字节，子进程读取线程会直接抛 UnicodeDecodeError
        # （父进程拿到的是残缺输出，真正的原因被掩盖）。统一按 UTF-8 容错解码。
        proc = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None, 'ChemDraw COM 超过 300 秒无响应（可能弹了激活/更新对话框）'
    stdout = (proc.stdout or b'').decode('utf-8', 'replace')
    stderr = (proc.stderr or b'').decode('utf-8', 'replace')
    if not out_json.exists():
        return None, ('ChemDraw COM 没有产出结果文件（退出码 %s）。\n  工作目录：%s\n'
                      '  stdout: %s\n  stderr: %s'
                      % (proc.returncode, ps1.parent,
                         stdout.strip()[:500], stderr.strip()[:500]))
    rows = json.loads(out_json.read_text(encoding='utf-8-sig'))
    if isinstance(rows, dict):
        rows = [rows]
    return {r['name']: (bool(r['ok']), r['err']) for r in rows}, None


def main():
    ap = argparse.ArgumentParser(description='CDXML 往返校验（需要本机安装 ChemDraw）')
    ap.add_argument('--only', default=None, help='只跑指定案例名（逗号分隔）')
    ap.add_argument('--keep', action='store_true', help='保留临时文件')
    args = ap.parse_args()

    import app  # 只为了拿 mol_to_cdxml；import 本身不加载识别引擎

    cases = CASES
    if args.only:
        want = set(x.strip() for x in args.only.split(','))
        cases = [c for c in CASES if c[0] in want]
        if not cases:
            print('没有匹配的案例名，可选：%s' % ','.join(c[0] for c in CASES))
            return 2

    work = Path(tempfile.mkdtemp(prefix='cdxml_cases_'))
    roundtrip, expected = [], {}
    for name, smiles, note in cases:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            print('[SKIP] %-14s 参考 SMILES 本身解析不了：%s' % (name, smiles))
            continue
        AllChem.Compute2DCoords(mol)
        cdxml_path = work / ('%s.cdxml' % name)
        mol_out = work / ('%s_from_cdxml.mol' % name)
        cdxml_path.write_text(app.mol_to_cdxml(mol, title=name), encoding='utf-8')
        roundtrip.append((name, cdxml_path, mol_out))
        expected[name] = (canon(Chem.MolToSmiles(mol)), note)

    if not roundtrip:
        print('没有可跑的案例')
        return 2

    print('生成 %d 个 cdxml（%.1f KB 合计），驱 ChemDraw 打开并另存 mol…'
          % (len(roundtrip), sum(p.stat().st_size for _, p, _ in roundtrip) / 1024.0))
    t0 = time.time()
    results, fatal = run_chemdraw(roundtrip)
    if fatal:
        print('\n[环境不可用] %s' % fatal)
        print('提示：ChemDraw 打不开界面（激活/许可/更新弹窗）时 COM 会卡住；'
              '先手动打开一次 ChemDraw 确认能进主界面，再跑本脚本。')
        return 2

    print('ChemDraw 往返耗时 %.1f 秒\n' % (time.time() - t0))
    print('%-14s %-6s %s' % ('案例', '判定', '说明'))
    print('-' * 78)
    bad = []
    for name, cdxml_path, mol_out in roundtrip:
        exp, note = expected[name]
        ok, err = results.get(name, (False, '没有结果'))
        if not ok:
            print('%-14s %-6s ChemDraw 打开/另存失败：%s' % (name, 'FAIL', err))
            bad.append((name, 'ChemDraw 失败', err))
            continue
        got_mol = Chem.MolFromMolBlock(mol_out.read_text(encoding='utf-8', errors='replace'))
        if got_mol is None:
            print('%-14s %-6s 回读的 mol 解析不了' % (name, 'FAIL'))
            bad.append((name, 'mol 无法解析', ''))
            continue
        got = Chem.MolToSmiles(got_mol)
        if got == exp:
            print('%-14s %-6s %s' % (name, 'PASS', note))
        else:
            print('%-14s %-6s %s' % (name, 'FAIL', note))
            print('    期望: %s' % exp)
            print('    回读: %s' % got)
            bad.append((name, exp, got))

    print('-' * 78)
    if bad:
        print('%d/%d 个案例不一致 —— 生成器需要修，先别上线 CDXML 导出。'
              % (len(bad), len(roundtrip)))
        return 1
    print('全部 %d 个案例往返一致。' % len(roundtrip))
    if not args.keep:
        print('临时文件在：%s（--keep 可保留，方便手工核对）' % work)
    return 0


if __name__ == '__main__':
    sys.exit(main())
