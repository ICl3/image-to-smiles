#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""识别质量与速度基准（开发用，不是产品的一部分）。

为什么需要它：
  改预处理 / 降采样 / 择优规则 / 变体列表之后，光看几张图**无法判断有没有改坏**。
  这个脚本是唯一的"尺子"：同一批图跑出 Tanimoto + exact 命中率 + 耗时，
  改动前后用 --diff 一比，回归清单直接列出来。

铁律（见 CLAUDE.md）：
  **干净集 + 缩写集任何回归都是 blocker**，不接受"难集涨 3 个点、干净集掉 1 个点"。

最重要的设计决定：直接 import app 复用生产路径（app._recognize_best），
不在这里重写一份择优逻辑——否则测的是另一套代码，尺子本身就是错的。

用法速查：
  # 每次改动后跑的快子集（约 2 分钟）
  venv\\Scripts\\python.exe scripts\\benchmark.py --cases drug,abbrev --limit 8 --tag smoke

  # 改动前存基线
  venv\\Scripts\\python.exe scripts\\benchmark.py --cases drug,rings,abbrev,legit --specs orig,small --tag before
  # 改动后对比（会自动列出回归）
  venv\\Scripts\\python.exe scripts\\benchmark.py --diff before after

  # 并发确定性（改并行后必跑：SMILES 与置信度必须逐位一致）
  venv\\Scripts\\python.exe scripts\\benchmark.py --threadtest --n 120 --rss

  # 手里某张真实截图为什么识别不对：逐变体打印输出
  venv\\Scripts\\python.exe scripts\\benchmark.py --explain test_images\\hard\\xxx.png

把真实失败截图放进 test_images/hard/，跑 --cases user 就会纳入基准。
在旁边放同名 .smi 文件（内容是正确 SMILES）即可自动打分。
"""
import argparse
import io
import json
import os
import sys
import time
import traceback
from pathlib import Path

if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    except Exception:
        pass

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem, DataStructs
from rdkit.Chem.Draw import rdMolDraw2D

RDLogger.DisableLog('rdApp.*')

BENCH_DIR = ROOT / 'test_images' / 'bench'
USER_DIR = ROOT / 'test_images' / 'hard'


# ====================================================================
# 一、参考分子集
# ====================================================================
# 全部手工核对过键价。分组的意义：不同组代表不同的失败模式，
# --diff 要按组报告，因为"难集涨了但干净集掉了"是不允许的。

DRUG = [
    ('pyridine',     'c1ccncc1'),
    ('aspirin',      'CC(=O)Oc1ccccc1C(=O)O'),
    ('caffeine',     'Cn1cnc2c1c(=O)n(C)c(=O)n2C'),
    ('nicotine',     'CN1CCCC1c1cccnc1'),
    ('vanillin',     'COc1cc(C=O)ccc1O'),
    ('ibuprofen',    'CC(C)Cc1ccc(cc1)C(C)C(=O)O'),
    ('naproxen',     'COc1ccc2cc(ccc2c1)C(C)C(=O)O'),
    ('paracetamol',  'CC(=O)Nc1ccc(O)cc1'),
    ('diazepam',     'CN1c2ccc(Cl)cc2C(=NCC1=O)c1ccccc1'),
    ('warfarin',     'CC(=O)CC(c1ccccc1)c1c(O)c2ccccc2oc1=O'),
    ('omeprazole',   'COc1ccc2[nH]c(S(=O)Cc3ncc(C)c(OC)c3C)nc2c1'),
    ('indomethacin', 'COc1ccc2[nH]c(CC(=O)O)c(C(=O)c3ccc(Cl)cc3)c2c1'),
    ('fluconazole',  'OC(Cn1cncn1)(Cn1cncn1)c1ccc(F)cc1F'),
    ('diphenhydramine', 'CN(C)CCOC(c1ccccc1)c1ccccc1'),
    ('celecoxib',    'Cc1ccc(cc1)-c1cc(nn1-c1ccc(cc1)S(N)(=O)=O)C(F)(F)F'),
]

# 纯环系：用户抱怨"中等复杂度含环结构式"最多的一类，单独成组以便定位
RINGS = [
    ('benzene',      'c1ccccc1'),
    ('naphthalene',  'c1ccc2ccccc2c1'),
    ('anthracene',   'c1ccc2cc3ccccc3cc2c1'),
    ('phenanthrene', 'c1ccc2c(c1)ccc1ccccc12'),
    ('indole',       'c1ccc2[nH]ccc2c1'),
    ('benzofuran',   'c1ccc2occc2c1'),
    ('benzothiophene', 'c1ccc2sccc2c1'),
    ('quinoline',    'c1ccc2ncccc2c1'),
    ('isoquinoline', 'c1ccc2cnccc2c1'),
    ('carbazole',    'c1ccc2c(c1)[nH]c1ccccc12'),
    ('dibenzofuran', 'c1ccc2c(c1)oc1ccccc12'),
    ('benzimidazole', 'c1ccc2[nH]cnc2c1'),
    ('indazole',     'c1ccc2[nH]ncc2c1'),
    ('coumarin',     'O=c1ccc2ccccc2o1'),
    ('anthraquinone', 'O=C1c2ccccc2C(=O)c2ccccc21'),
    ('xanthene',     'C1c2ccccc2Oc2ccccc21'),
    ('piperazine',   'C1CNCCN1'),
    ('morpholine',   'C1COCCN1'),
    ('pyrimidine',   'c1cncnc1'),
    ('pyrazole',     'c1cc[nH]n1'),
]

# 缩写基团：(标签, 带 * 的缩写图 SMILES, 展开后的正确 SMILES)
# 实测（见 test_images/bench/results/）：16 个里只有 Boc/CF3/CN/CO2Me/OBn/tBu
# 能识别，其余 10 个会被读错，失败模式是**把标签字母当元素符号**
# （Ph→[Pb]、TBS→[Sb]、Ts→[Tl]、Bpin→[77Br]）。这是模型能力的硬边界，
# 本组用来监测"别变得更差"，不作为必须满分的目标。
ABBREV = [
    ('OMe',   '*c1ccc(CC(=O)O)cc1', 'COc1ccc(CC(=O)O)cc1'),
    ('Ph',    '*c1ccccc1',          'c1ccc(-c2ccccc2)cc1'),
    ('Et',    '*c1ccccc1',          'CCc1ccccc1'),
    ('Ac',    '*c1ccccc1',          'CC(=O)c1ccccc1'),
    ('CF3',   '*c1ccccc1',          'FC(F)(F)c1ccccc1'),
    ('NMe2',  '*c1ccccc1',          'CN(C)c1ccccc1'),
    ('CO2Me', '*c1ccccc1',          'COC(=O)c1ccccc1'),
    ('tBu',   '*c1ccccc1',          'CC(C)(C)c1ccccc1'),
    ('CN',    '*c1ccccc1',          'N#Cc1ccccc1'),
    ('NO2',   '*c1ccccc1',          'O=[N+]([O-])c1ccccc1'),
    ('NH2',   '*c1ccc(CC(=O)O)cc1', 'Nc1ccc(CC(=O)O)cc1'),
    ('Boc',   '*Nc1ccccc1',         'CC(C)(C)OC(=O)Nc1ccccc1'),
    ('TBS',   '*Oc1ccccc1',         'C[Si](C)(C)C(C)(C)Oc1ccccc1'),
    ('OBn',   '*Oc1ccccc1',         'c1ccc(COc2ccccc2)cc1'),
    ('Ts',    '*c1ccccc1',          'Cc1ccc(cc1)S(=O)(=O)c1ccccc1'),  # 已知失败
    ('Bpin',  '*c1ccccc1',          'CC1(C)OB(OC1(C)C)c1ccccc1'),
]

# "合法但少见"：专门用来量化化学合理性规则的**误杀率**。
# 这些分子在合成论文里都很常见，任何把它们判成"可疑"的规则都是有害的。
LEGIT = [
    ('aryl-iodide',  'Ic1ccccc1'),
    ('Bpin',         'CC1(C)OB(OC1(C)C)c1ccccc1'),
    ('TBS-ether',    'C[Si](C)(C)C(C)(C)Oc1ccccc1'),
    ('sodium-salt',  '[Na+].CC(=O)[O-]'),
    ('zwitterion',   'C[N+](C)(C)CC(=O)[O-]'),
    ('n-oxide',      '[O-][n+]1ccccc1'),
    ('nitro',        'O=[N+]([O-])c1ccccc1'),
    ('sulfonate',    '[O-]S(=O)(=O)c1ccccc1'),
    ('boronic-acid', 'OB(O)c1ccccc1'),
    ('aryl-bromide', 'Brc1ccc(cc1)C(=O)O'),
    ('triflate',     'FC(F)(F)S(=O)(=O)Oc1ccccc1'),
    ('phosphonate',  'CCOP(=O)(OCC)C'),
]

GROUP_MOLECULES = {'drug': DRUG, 'rings': RINGS, 'legit': LEGIT}


# 复杂有机结构：多官能团 + 环 + 基团简写（+金属）。这是下一个优化目标域——
# 真实论文里的分子往往同时挂好几个缩写标签，单标签都容易错，叠在一起更难。
# 格式：(名字, 带 * 的缩写图 SMILES, 标签列表（按 * 在 SMILES 里出现的顺序）, 展开后的正确 SMILES)
COMPLEX = [
    ('Boc-Phe-OMe',
     '*N[C@@H](C*)C(=O)*',
     ['Boc', 'Ph', 'OMe'],
     'CC(C)(C)OC(=O)N[C@@H](Cc1ccccc1)C(=O)OC'),
    ('TBS-aryl-OMe',
     '*Oc1ccc(*)cc1',
     ['TBS', 'OMe'],
     'CC(C)(C)[Si](C)(C)Oc1ccc(OC)cc1'),
    ('Ts-ester-OMe',
     '*S(=O)(=O)Oc1ccc(*)cc1',
     ['Ts', 'OMe'],
     'Cc1ccc(S(=O)(=O)Oc2ccc(OC)cc2)cc1'),
    ('Bpin-CF3-biaryl',
     '*c1ccc(*)cc1',
     ['Bpin', 'CF3'],
     'CC1(C)OB(c2ccc(C(F)(F)F)cc2)OC1(C)C'),
    ('NMe2-benzonitrile',
     '*N(C)c1ccc(*)cc1',
     ['NMe2', 'CN'],
     'CN(C)c1ccc(C#N)cc1'),
    ('Boc-piperazine-Ac',
     '*N1CCN(*)CC1',
     ['Boc', 'Ac'],
     'CC(=O)N1CCN(C(=O)OC(C)(C)C)CC1'),
]

# 含金属的有机物：金属直接按原子画（不是缩写），用来测"带金属"这一档。
METAL = [
    ('PhMgBr', 'c1ccccc1[Mg]Br'),
    ('EtZnBr', 'CC[Zn]Br'),
    ('Na-acetate', '[Na+].CC(=O)[O-]'),
]

# ====================================================================
# 二、渲染：把参考分子画成图
# ====================================================================

def _draw(mol, w, h, style='default'):
    d = rdMolDraw2D.MolDraw2DCairo(w, h)
    o = d.drawOptions()
    if style == 'thick':          # 论文里偏粗的键线
        o.bondLineWidth = 3
        o.useBWAtomPalette()
    elif style == 'tiny':         # 小字号 + 短键长，模拟缩小后的图
        o.fixedFontSize = 10
        o.fixedBondLength = 20
        o.bondLineWidth = 1
    elif style == 'serif':        # 换字体
        try:
            o.fontFile = 'C:/Windows/Fonts/times.ttf'
        except Exception:
            pass
    rdMolDraw2D.PrepareAndDrawMolecule(d, mol)
    d.FinishDrawing()
    return Image.open(io.BytesIO(d.GetDrawingText())).convert('RGB')


def render_ref(smiles, w=560, h=460, style='default'):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError('参考 SMILES 无法解析: %s' % smiles)
    return _draw(mol, w, h, style)


def render_abbrev(star_smiles, alias, w=560, h=460):
    """把 * 哑原子渲染成 alias 文本标签（OMe / Boc / Ph …）。"""
    mol = Chem.MolFromSmiles(star_smiles)
    if mol is None:
        raise ValueError('缩写图 SMILES 无法解析: %s' % star_smiles)
    hit = False
    for a in mol.GetAtoms():
        if a.GetAtomicNum() == 0:
            a.SetProp('atomLabel', alias)
            hit = True
    if not hit:
        raise ValueError('缩写图 SMILES 里没有 * 占位: %s' % star_smiles)
    return _draw(mol, w, h)


def render_abbrev_multi(star_smiles, aliases, w=620, h=520):
    """把多个 * 哑原子分别渲染成不同标签文本（复杂结构用）。

    aliases 的顺序必须与 SMILES 里 * 出现的顺序一致；个数对不上直接报错，
    不猜——画错标签会得出"模型认错了"的错误结论（2026-09 就因为别名替换错了
    渲染成展开结构，得出过"14/16 都能识别"的错误结论）。
    """
    mol = Chem.MolFromSmiles(star_smiles)
    if mol is None:
        raise ValueError('缩写图 SMILES 无法解析: %s' % star_smiles)
    dummies = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if len(dummies) != len(aliases):
        raise ValueError('标签数（%d）与 * 占位（%d）不一致: %s / %s'
                         % (len(aliases), len(dummies), aliases, star_smiles))
    for atom, alias in zip(dummies, aliases):
        atom.SetProp('atomLabel', alias)
    return _draw(mol, w, h)


# ====================================================================
# 三、退化规格：模拟真实截图管线
# ====================================================================

def _font(size=17):
    for p in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
              'C:/Windows/Fonts/arial.ttf'):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _jpeg(img, q):
    b = io.BytesIO()
    img.convert('RGB').save(b, 'JPEG', quality=q)
    b.seek(0)
    return Image.open(b).convert('RGB')


def _resize_long(img, side):
    w, h = img.size
    if max(w, h) == side:
        return img
    s = side / max(w, h)
    return img.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)


def spec_orig(img):
    return img


def spec_small(img):          # 结构占屏幕一小块
    return _resize_long(img, 280)


def spec_jpeg(img):           # 有损压缩
    return _jpeg(img, 60)


def spec_tiny(img):           # 又小又糊，最难的一档
    return _jpeg(_resize_long(img, 220), 40)


def spec_big(img):            # 高分屏截图，命中 1.2x padding 开销
    return _resize_long(img, 2000)


def spec_caption(img):        # 下方带图注文字（论文截图最常见的脏点）
    w, h = img.size
    c = Image.new('RGB', (w, h + 76), (252, 252, 250))
    c.paste(img, (0, 8))
    d = ImageDraw.Draw(c)
    f = _font()
    d.text((10, h + 16), 'Scheme 3. Synthesis of compound 7a. Reagents and', fill=(35, 35, 35), font=f)
    d.text((10, h + 38), 'conditions: (i) K2CO3, DMF, 80 C, 6 h.', fill=(35, 35, 35), font=f)
    return c


def spec_frame(img):          # 带图框（轴线/边框混入）
    w, h = img.size
    c = Image.new('RGB', (w + 24, h + 24), (255, 255, 255))
    c.paste(img, (12, 12))
    d = ImageDraw.Draw(c)
    d.rectangle([2, 2, w + 21, h + 21], outline=(30, 30, 30), width=2)
    return c


def spec_paper(img):          # 综合最狠：图框 + 图注 + 中等分辨率 + JPEG
    return _jpeg(_resize_long(spec_caption(spec_frame(img)), 900), 55)


SPECS = {
    'orig': spec_orig, 'small': spec_small, 'jpeg': spec_jpeg, 'tiny': spec_tiny,
    'big': spec_big, 'caption': spec_caption, 'frame': spec_frame, 'paper': spec_paper,
}
LIGHT_SPECS = ['orig', 'small', 'jpeg']
HEAVY_SPECS = ['big', 'caption', 'frame', 'paper', 'tiny']


# ====================================================================
# 四、案例生成（落盘复用，RDKit 版本变了 depiction 会变，落盘才能跨版本可比）
# ====================================================================

def _specs_fingerprint():
    """测试图的缓存指纹：规格函数源码 + 参考分子表 + RDKit 版本。

    测试图按 `<case>__<spec>.png` 落盘复用，文件名里不含内容信息。改了某个
    spec_* 的降质参数、或改了某个分子的参考结构之后，旧图会被静默复用，
    跑出来的数字一模一样——会得出"改了没效果"的错误结论。用这个指纹兜住：
    指纹变了就整体重新生成（全部重画一遍约几十秒）。
    """
    import hashlib
    import inspect
    h = hashlib.sha256()
    for name in sorted(SPECS):
        h.update(name.encode('utf-8'))
        try:
            h.update(inspect.getsource(SPECS[name]).encode('utf-8'))
        except Exception:
            pass
    for tbl in (DRUG, RINGS, ABBREV, LEGIT, COMPLEX, METAL):
        h.update(repr(tbl).encode('utf-8'))
    try:
        h.update(Chem.rdBase.rdkitVersion.encode('utf-8'))
    except Exception:
        pass
    return h.hexdigest()[:16]


def _check_image_cache(regen):
    """返回 (regen, note)：指纹变了就强制重生成。"""
    key_file = BENCH_DIR / '.cache_key'
    fp = _specs_fingerprint()
    old = None
    if key_file.exists():
        try:
            old = key_file.read_text(encoding='utf-8').strip()
        except Exception:
            old = None
    if old == fp:
        return regen, ''
    if old and not regen:
        return True, '（规格/参考结构/RDKit 版本变了，测试图整体重新生成）'
    return regen, ''


def _write_image_cache_key():
    try:
        BENCH_DIR.mkdir(parents=True, exist_ok=True)
        (BENCH_DIR / '.cache_key').write_text(_specs_fingerprint(), encoding='utf-8')
    except Exception:
        pass


def _read_ref_smi(path):
    """读 user 组的 .smi 参考答案。返回 (ref_or_None, note)。

    三种坏输入都要明确说出来，而不是静默当成"模型全错"：
      - 空文件 / 全是空白 -> 当没有参考答案
      - 编码不是 UTF-8（Windows 记事本常存 GBK）-> 依次尝试 utf-8-sig / gbk
      - 内容不是合法 SMILES -> 当没有参考答案并提示
    """
    raw = None
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            raw = path.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
        except Exception as e:
            return None, '（读 .smi 失败：%s）' % e
    if raw is None:
        return None, '（.smi 编码无法识别，已忽略参考答案）'
    parts = raw.split()
    if not parts:
        return None, '（.smi 是空的，已忽略参考答案）'
    ref = parts[0]
    if Chem.MolFromSmiles(ref) is None:
        return None, '（.smi 内容不是合法 SMILES：%r，已忽略）' % ref[:40]
    return ref, ''


def build_cases(groups, specs, limit, regen, hard_uses_specs=False):
    """产出 [(case_id, group, image_path_or_PIL, ref_smiles_or_None, note)]

    case_id 是 results 字典的键，**必须全局唯一**：LEGIT 和 ABBREV 里都有名为
    'Bpin' 的条目，旧版直接用 `<名字>__<spec>` 当键，后写的会静默覆盖先写的
    （图还在磁盘上，但那个案例从未被测量，组内 n 和均值都失真）。这里检测到
    重名就把组名加进键里。
    """
    cases = []
    seen = {}

    def add(group, cid, spec, base, ref, regen_):
        key = cid
        if key in seen:
            key = '%s/%s' % (group, cid)
            print('[benchmark] 注意：案例名 %s 在组 %s/%s 里重名，'
                  '本例的键改为 %s（旧版会静默丢案例）'
                  % (cid, seen[cid], group, key))
        seen[key] = group
        cases.append(_materialize(group, key, spec, base, ref, regen_))

    for g in groups:
        if g not in GROUP_MOLECULES:
            continue
        for name, smi in GROUP_MOLECULES[g][:limit or None]:
            base = render_ref(smi)
            for sp in specs:
                add(g, '%s__%s' % (name, sp), sp, base, smi, regen)

    if 'abbrev' in groups:
        for alias, star, full in (ABBREV[:limit or None]):
            base = render_abbrev(star, alias)
            for sp in specs:
                add('abbrev', '%s__%s' % (alias, sp), sp, base, full, regen)

    if 'complex' in groups:
        for name, star, aliases, full in (COMPLEX[:limit or None]):
            base = render_abbrev_multi(star, aliases)
            for sp in specs:
                add('complex', '%s__%s' % (name, sp), sp, base, full, regen)
        for name, smi in (METAL[:limit or None]):
            base = render_ref(smi)
            for sp in specs:
                add('complex', '%s__%s' % (name, sp), sp, base, smi, regen)

    if 'hard' in groups:
        # hard 组的意义是"更狠的退化"（大图/图注/图框/最难档），所以默认用 HEAVY_SPECS；
        # 但用户显式给了 --specs 时就该听用户的，否则参数被静默忽略。
        hard_specs = specs if hard_uses_specs else HEAVY_SPECS
        for name, smi in DRUG[:limit or None]:
            base = render_ref(smi, style='thick')
            for sp in hard_specs:
                add('hard', '%s__%s' % (name, sp), sp, base, smi, regen)

    if 'user' in groups:
        if not USER_DIR.exists():
            print('[benchmark] 提示：%s 不存在，跳过 user 组' % USER_DIR)
        else:
            for p in sorted(USER_DIR.glob('*'))[:limit or None]:
                if p.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.bmp', '.webp'):
                    continue
                ref, note = None, '（无 .smi 参考答案，只看输出）'
                smi_side = p.with_suffix('.smi')
                if smi_side.exists():
                    ref, why = _read_ref_smi(smi_side)
                    note = why or ''
                cases.append((p.stem, 'user', p, ref, note))
    return cases


def _materialize(group, case_id, spec, base, ref, regen):
    d = BENCH_DIR / group
    d.mkdir(parents=True, exist_ok=True)
    # 案例键里可能带组前缀（`legit/Bpin__orig`）用于消歧义，落盘名要把 / 换掉
    fname = case_id.replace('/', '_')
    path = d / ('%s.png' % fname)
    if regen or not path.exists():
        SPECS[spec](base).save(path)
    return (case_id, group, path, ref, spec)


# ====================================================================
# 五、打分
# ====================================================================

def _fp(smi):
    m = Chem.MolFromSmiles(smi) if smi else None
    if m is None:
        return None
    try:
        return AllChem.GetMorganFingerprintAsBitVect(m, 2, 2048)
    except Exception:
        return None


def _canon(smi):
    m = Chem.MolFromSmiles(smi) if smi else None
    return Chem.MolToSmiles(m) if m else None


def score(ref, pred):
    """返回 (tanimoto, exact)。ref/pred 为 SMILES 字符串。"""
    if not ref:
        return None, None
    if not pred:
        return 0.0, False
    rc, pc = _canon(ref), _canon(pred)
    exact = bool(rc and pc and rc == pc)
    rf, pf = _fp(ref), _fp(pred)
    if rf is None or pf is None:
        return 0.0, exact
    return DataStructs.TanimotoSimilarity(rf, pf), exact


# ====================================================================
# 六、跑

def run_cases(cases, quiet=False):
    import app
    ok, err = app._load_decimer()
    if not ok:
        print('识别引擎加载失败：%s' % err)
        sys.exit(1)

    # HandDrawn 第二模型是主模型就绪后才后台加载的。基准必须等它到位再开跑，
    # 否则前几十秒的案例少一票、和后面的案例条件不一致，A/B 结论就不可信。
    if getattr(app, 'USE_HANDDRAWN', False):
        t = time.time()
        while not app._handdrawn_ready() and time.time() - t < 180:
            time.sleep(1)
        if app._handdrawn_ready():
            print('[benchmark] HandDrawn 第二模型就绪（等待 %.0f 秒）' % (time.time() - t))
        else:
            print('[benchmark] 警告：等了 180 秒 HandDrawn 仍未就绪，本次只用主模型')

    results = {}
    t_start = time.time()
    for i, (cid, group, img_path, ref, note) in enumerate(cases, 1):
        # 这里不需要清缓存：_RECOG_CACHE 只被 /api/recognize 路由读取，
        # _recognize_best 全程不碰它，走的是纯计算路径。
        try:
            pil = Image.open(img_path).convert('RGB')
        except Exception as e:
            results[cid] = {'group': group, 'error': 'open: %s' % e}
            continue
        t0 = time.time()
        try:
            best = app._recognize_best(pil)
            pred = (best.get('smiles') or '').strip()
            tani, exact = score(ref, pred)
            rec = {'group': group, 'pred': pred, 'raw': best.get('smiles'),
                   'tani': tani, 'exact': exact,
                   'conf': round(float(best.get('confidence') or 0), 4),
                   'n_tokens': best.get('n_tokens'),
                   'variant': best.get('variant'),
                   'fast': bool(best.get('fast')), 'consensus': best.get('consensus'),
                   'elapsed': round(time.time() - t0, 2), 'ref': ref}
        except Exception as e:
            # 引擎异常 ≠ 识别错误：把 tani/exact 留空（而不是记成 0.0/False），
            # 否则 summarize/--diff 会把"引擎抖动"算进识别准确率，显示成硬回归，
            # 排查方向会被彻底带偏。
            rec = {'group': group, 'pred': '', 'tani': None, 'exact': None,
                   'elapsed': round(time.time() - t0, 2), 'ref': ref,
                   'error': '%s: %s' % (type(e).__name__, e)}
        results[cid] = rec
        if not quiet:
            # tani 必须从 rec 里取：异常分支里它可能是 None，
            # 旧版直接用裸变量会抛 UnboundLocalError（第一个案例就崩）
            # 或打印上一个案例的残留值（看上去像是本案例的结论）。
            tani = rec.get('tani')
            mark = '·' if tani is None else ('OK ' if rec.get('exact') else
                                            ('~  ' if tani >= 0.99 else 'BAD'))
            print('  [%3d/%3d] %-28s %s tani=%-6s %5.2fs %s' % (
                i, len(cases), cid, mark,
                ('  n/a' if tani is None else '%.3f' % tani),
                rec['elapsed'], rec.get('pred', '')[:70]), flush=True)

    return results, time.time() - t_start


def summarize(results, wall):
    groups = {}
    for cid, r in results.items():
        groups.setdefault(r['group'], []).append(r)
    print('\n' + '=' * 74)
    print('%-10s %4s %8s %8s %7s %7s %8s' % ('组', 'n', 'Tanimoto', 'exact', '快速路径', 'p50秒', 'p95秒'))
    print('-' * 74)
    for g in sorted(groups):
        rs = groups[g]
        scored = [r for r in rs if r.get('tani') is not None]
        t = [r['tani'] for r in scored]
        ex = [r for r in scored if r.get('exact')]
        el = sorted(r['elapsed'] for r in rs if 'elapsed' in r)
        p50 = el[len(el) // 2] if el else 0
        p95 = el[min(len(el) - 1, int(len(el) * 0.95))] if el else 0
        fast = sum(1 for r in rs if r.get('fast'))
        print('%-10s %4d %8s %8s %7s %8.2f %8.2f' % (
            g, len(rs),
            ('  n/a' if not t else '%.3f' % (sum(t) / len(t))),
            ('  n/a' if not scored else '%d/%d' % (len(ex), len(scored))),
            '%d' % fast, p50, p95))
    errs = [c for c, r in results.items() if r.get('error')]
    print('-' * 74)
    print('总耗时 %.1f 秒，%d 个案例，%d 个异常' % (wall, len(results), len(errs)))
    for c in errs[:10]:
        print('  异常 %s: %s' % (c, results[c]['error']))
    return groups


def save(results, tag, wall):
    out = BENCH_DIR / 'results'
    out.mkdir(parents=True, exist_ok=True)
    p = out / ('%s.json' % tag)
    if p.exists():
        # 同名会静默覆盖基线。CLAUDE.md 要求"保留 JSON"当回归门，
        # 覆盖掉唯一基线等于把门拆了，所以至少要说一声。
        print('注意：%s 已存在，本次会覆盖它（要留基线请换一个 --tag）' % p)
    p.write_text(json.dumps({'tag': tag, 'wall': round(wall, 1),
                             'when': time.strftime('%Y-%m-%d %H:%M:%S'),
                             'cases': results}, ensure_ascii=False, indent=1),
                 encoding='utf-8')
    print('结果已存: %s' % p)
    return p


# ====================================================================
# 七、--diff
# ====================================================================

def do_diff(tag_a, tag_b):
    out = BENCH_DIR / 'results'
    pa, pb = out / ('%s.json' % tag_a), out / ('%s.json' % tag_b)
    for p in (pa, pb):
        if not p.exists():
            print('找不到结果文件: %s' % p)
            sys.exit(1)
    A = json.loads(pa.read_text(encoding='utf-8'))['cases']
    B = json.loads(pb.read_text(encoding='utf-8'))['cases']
    common = sorted(set(A) & set(B))
    if not common:
        print('两组案例没有交集，无法比较（这是刻意的：避免拿苹果比橘子）')
        sys.exit(1)
    if set(A) != set(B):
        print('注意：案例集不完全一致（A %d 个，B %d 个），只比较交集 %d 个\n'
              % (len(A), len(B), len(common)))

    regress, improve, timing, noise = [], [], [], []
    for c in common:
        a, b = A[c], B[c]
        ta, tb = a.get('tani'), b.get('tani')
        if ta is None or tb is None:
            continue
        da = (b.get('elapsed', 0) or 0) - (a.get('elapsed', 0) or 0)
        timing.append(da)
        # 分两类，别混在一起：
        #   硬回归 = 本来对、现在错。这是唯一的 blocker。
        #   软变化 = 本来错、现在换个方式错。Tanimoto 会动，但正确性没有变化，
        #            尤其是缩写基团这种模型硬伤，答案本来就飘——把它算作回归
        #            会让回归清单永远非空，反而掩盖真正的 blocker。
        hard = bool(a.get('exact')) and not b.get('exact')
        soft = (not a.get('exact')) and (not b.get('exact')) and (tb < ta - 1e-6)
        better = (tb > ta + 1e-6) or (not a.get('exact') and b.get('exact'))
        if hard:
            regress.append((c, ta, tb, a.get('exact'), b.get('exact'), a.get('pred'), b.get('pred')))
        elif soft:
            noise.append((c, ta, tb))
        elif better:
            improve.append((c, ta, tb))

    print('=' * 74)
    print('对比 %s → %s   （交集 %d 个案例）' % (tag_a, tag_b, len(common)))
    print('=' * 74)

    # 按组汇总
    ga, gb = {}, {}
    for c in common:
        g = A[c]['group']
        for src, dst in ((A, ga), (B, gb)):
            r = src[c]
            if r.get('tani') is None:
                continue
            dst.setdefault(g, []).append(r)
    print('%-10s %8s %8s %8s %8s %8s' % ('组', 'Tani A', 'Tani B', 'exact A', 'exact B', '变化'))
    print('-' * 74)
    for g in sorted(ga):
        ra, rb = ga[g], gb.get(g, [])
        if not rb:
            continue
        ta = sum(r['tani'] for r in ra) / len(ra)
        tb = sum(r['tani'] for r in rb) / len(rb)
        ea = sum(1 for r in ra if r.get('exact'))
        eb = sum(1 for r in rb if r.get('exact'))
        flag = '  <<< 回归' if (tb < ta - 1e-6 or eb < ea) else ('  ↑' if tb > ta + 1e-6 or eb > ea else '')
        print('%-10s %8.3f %8.3f %5d/%d %5d/%d%s' % (g, ta, tb, ea, len(ra), eb, len(rb), flag))
    print('-' * 74)

    if regress:
        print('\n★ 硬回归（%d 个）：本来识别对、现在识别错 —— 这是 blocker' % len(regress))
        for c, ta, tb, ea, eb, pa, pb in regress:
            print('  %-28s tani %.3f→%.3f  exact %s→%s' % (c, ta, tb, ea, eb))
            print('      A: %s' % (pa or '')[:100])
            print('      B: %s' % (pb or '')[:100])
    else:
        print('\n无硬回归（没有任何"本来对、现在错"的案例）。')
    if noise:
        print('\n软变化（%d 个）：本来就错、只是错法不同，不构成回归 —— %s'
              % (len(noise), ', '.join(c for c, _, _ in noise[:12])))
    if improve:
        print('\n改善清单（%d 个）：%s' % (len(improve), ', '.join(c for c, _, _ in improve[:20])))
    if timing:
        import statistics
        # 只看中位数和 p95，且**真的把离群值排除在统计量之外**（旧版文案说
        # "未计入"，实际 timing 里含全部案例，p95 在样本少时直接取到离群值本身）。
        # 平均值会被单个病理案例彻底带偏（实测基线里有两个 1800s+/3200s+ 的离群值，
        # 平均值算出 -55 秒，完全掩盖了真实的性能变化）。
        outs = sorted(((abs(x), x) for x in timing if abs(x) > 30), reverse=True)[:5]
        core = [x for x in timing if abs(x) <= 30]
        used = core if core else timing
        med = statistics.median(used)
        p95 = sorted(used)[min(len(used) - 1, int(len(used) * 0.95))]
        print('\n单案例耗时变化：中位 %+.2f 秒，p95 %+.2f 秒（%d 个案例参与统计）'
              % (med, p95, len(used)))
        if outs:
            print('  离群案例（|变化|>30 秒，已排除在上面的统计量之外）：%s'
                  % ', '.join('%+.0fs' % v for _, v in outs))
    return len(regress)


# ====================================================================
# 八、--threadtest：并发确定性（改并行后必跑）
# ====================================================================

def do_threadtest(n, rss, workers=8):
    import app
    import threading
    ok, err = app._load_decimer()
    if not ok:
        print('引擎加载失败：%s' % err)
        sys.exit(1)
    from concurrent.futures import ThreadPoolExecutor

    def peak_rss_mb(track):
        if not track:
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                            ('PeakWorkingSetSize', ctypes.c_size_t),
                            ('WorkingSetSize', ctypes.c_size_t),
                            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                            ('QuotaPagedPoolUsage', ctypes.c_size_t),
                            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                            ('PagefileUsage', ctypes.c_size_t),
                            ('PeakPagefileUsage', ctypes.c_size_t)]
            p = PMC(); p.cb = ctypes.sizeof(PMC)
            ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(p), p.cb)
            return p.PeakWorkingSetSize / 1048576.0
        except Exception:
            return None

    # 三张代表图：小图 / 大图 / 带标签图
    imgs = [np.asarray(render_ref(DRUG[1][1])),
            np.asarray(_resize_long(render_ref(DRUG[9][1]), 2000)),
            np.asarray(render_abbrev(ABBREV[11][1], ABBREV[11][0]))]
    names = ['aspirin', 'warfarin@2000px', 'Boc-label']

    def snap(arr):
        s, c = app._predictor.predict(arr, confidence=True)
        return s, tuple((t, round(float(v), 10)) for t, v in c)

    print('串行基线…', flush=True)
    base = [snap(a) for a in imgs]
    for nm, b in zip(names, base):
        print('  %-16s tokens=%d' % (nm, len(b[1])), flush=True)

    print('\n并发 %d 线程 × %d 次…' % (workers, n), flush=True)
    bad, done = 0, 0
    lock = threading.Lock()

    def job(i):
        k = i % len(imgs)
        return k, snap(imgs[k])

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for k, got in ex.map(job, range(n)):
            with lock:
                done += 1
            if got[0] != base[k][0]:
                bad += 1
                print('  !! SMILES 不一致 [%s]\n     基: %s\n     并: %s' % (names[k], base[k][0], got[0]), flush=True)
            elif got[1] != base[k][1]:
                bad += 1
                d = [(i, x, y) for i, (x, y) in enumerate(zip(base[k][1], got[1])) if x != y][:3]
                print('  !! 置信度不一致 [%s] 差异 %s' % (names[k], d), flush=True)
    dt = time.time() - t0
    print('\n并发耗时 %.1f 秒，%d 次，不一致 %d 次，吞吐 %.2f 秒/次'
          % (dt, done, bad, dt / max(1, done)))
    if rss:
        print('峰值内存 %.0f MB' % (peak_rss_mb(True) or 0))
    if done == 0:
        # 0 次采样时"不一致 0 次"是零样本通过，不能当结论
        print('结论: 未执行任何并发采样（--n 0），无法判断并发安全性')
        return 1
    print('结论: %s' % ('并发安全（逐位一致）' if bad == 0
                      else '并发不安全 —— 需钉死 ConcreteFunction 或改独立引擎池'))
    return bad


# ====================================================================
# 九、--explain：手里某张真实截图，逐变体打印
# ====================================================================

def do_explain(path, ref=None):
    import app
    ok, err = app._load_decimer()
    if not ok:
        print('引擎加载失败：%s' % err)
        sys.exit(1)
    pil = Image.open(path).convert('RGB')
    try:
        pil = app._prepare_base(pil)      # 与生产路径一致（降采样/反相/空图闸门）
    except Exception as e:
        # 之前只 return（退出码 0），脚本化调用会以为"跑过了、没问题"
        print('底图准备失败: %s' % e)
        return False
    print('图片: %s  %s（底图，已过生产的 _prepare_base）' % (path, pil.size))
    from rdkit.Chem import Descriptors
    print('%-10s %6s %6s %8s  %s' % ('变体', 'tokens', '置信度', '耗时秒', 'SMILES'))
    print('-' * 90)
    outs = []
    for name, make in app.VARIANTS:
        t0 = time.time()
        try:
            arr = make(pil)
            s, c = app._predictor.predict(arr, confidence=True)
            s = (s or '').strip()
            conf = float(np.mean([x for _, x in c])) if c else 0.0
            outs.append(s)
            extra = ''
            if ref:
                tani, exact = score(ref, s)
                extra = '  tani=%.3f%s' % (tani, ' EXACT' if exact else '')
            print('%-10s %6d %6.3f %8.2f  %s%s' % (name, len(c or []), conf,
                                                   time.time() - t0, s, extra))
        except Exception as e:
            print('%-10s   失败: %s' % (name, e))
    try:
        best = app._recognize_best(pil)
        print('-' * 90)
        print('择优结果: %s' % best.get('smiles'))
        print('  变体=%s 置信度=%.3f 一致=%s 快速=%s 耗时=%.1fs'
              % (best.get('variant'), best.get('confidence') or 0,
                 best.get('consensus'), best.get('fast'), best.get('elapsed') or 0))
    except Exception as e:
        print('择优失败: %s' % e)
        return False
    return True


# ====================================================================
# 十、--pre-only：只测预处理耗时
# ====================================================================

def do_pre_only(cases):
    """只测预处理耗时。

    刻意**不加载识别引擎**：预处理（变体函数 + _prepare_base）根本不碰模型。
    旧版在这里先 _load_decimer()（含两次真实推理预热，1-2 分钟），跟帮助里
    "不推理"完全相反；权重缺失时还会直接 exit 1，让本可以跑的测量跑不了。
    """
    import app
    print('%-34s %10s %10s' % ('案例', '边长', '预处理毫秒'))
    print('-' * 60)
    tot = {}
    failed = 0
    for cid, group, img_path, ref, spec in cases:
        try:
            pil = Image.open(img_path).convert('RGB')
            pil = app._prepare_base(pil)   # 与生产路径一致，否则报的耗时不包含降采样
        except Exception as e:
            # 旧版 except: pass 会拿未过闸门的底图继续计时，报出无意义的数字
            print('%-34s   跳过：底图准备失败（%s）' % (cid, e))
            failed += 1
            continue
        row = []
        for name, make in app.VARIANTS:
            t0 = time.time()
            try:
                make(pil)
            except Exception as e:
                print('%-34s   变体 %s 出错：%s' % (cid, name, e))
            row.append((time.time() - t0) * 1000)
        tot.setdefault(spec, []).append(sum(row))
        print('%-34s %10d %10s' % (cid, max(pil.size),
                                   ' '.join('%.0f' % v for v in row)))
    print('-' * 60)
    for spec, v in sorted(tot.items()):
        print('%-10s 平均合计 %.0f ms' % (spec, sum(v) / len(v)))
    if failed:
        print('注意：%d 个案例因底图准备失败被跳过' % failed)
        return False
    return True


# ====================================================================

def parse_args():
    ap = argparse.ArgumentParser(
        description='图片转 SMILES 识别基准（开发用）',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--cases', default='drug,abbrev',
                    help='组：drug,rings,abbrev,legit,complex,hard,user,all（默认 drug,abbrev）')
    ap.add_argument('--specs', default=None,
                    help='退化规格：orig,small,jpeg,tiny,big,caption,frame,paper；'
                         '默认 light（orig,small,jpeg）。给了就同样作用于 hard 组')
    ap.add_argument('--limit', type=int, default=0, help='每组只取前 N 个分子/截图（0=全部）')
    ap.add_argument('--tag', default=None, help='结果文件名（存 test_images/bench/results/<tag>.json）')
    ap.add_argument('--regen', action='store_true', help='强制重新生成测试图')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--no-write', action='store_true', help='不写结果 JSON')
    ap.add_argument('--no-downscale', action='store_true',
                    help='关掉底图降采样（用于同一次运行内对比新老路径）')
    ap.add_argument('--diff', nargs=2, metavar=('A', 'B'), help='对比两份已存结果')
    ap.add_argument('--threadtest', action='store_true', help='并发确定性测试')
    ap.add_argument('--n', type=int, default=120, help='--threadtest 的并发次数')
    ap.add_argument('--workers', type=int, default=8, help='--threadtest 的线程数')
    ap.add_argument('--rss', action='store_true', help='报告峰值内存（仅 --threadtest 有效）')
    ap.add_argument('--explain', metavar='IMAGE', help='对单张图逐变体打印')
    ap.add_argument('--ref', default=None, help='--explain 时提供参考答案 SMILES')
    ap.add_argument('--pre-only', action='store_true', help='只测预处理耗时，不推理、不加载引擎')
    return ap.parse_args()


def main():
    a = parse_args()
    # 必须放在最前面：--threadtest / --explain 会提前 return，
    # 放在后面它们加 --no-downscale 会被静默忽略（而 MAX_INPUT_SIDE 是
    # import 期读取的模块常量，只能在 import app 之前设进环境）。
    if a.no_downscale:
        os.environ['IOSM_MAX_INPUT_SIDE'] = '0'

    if a.diff:
        n = do_diff(a.diff[0], a.diff[1])
        sys.exit(1 if n else 0)
    if a.threadtest:
        sys.exit(1 if do_threadtest(a.n, a.rss, a.workers) else 0)
    if a.explain:
        sys.exit(0 if do_explain(a.explain, a.ref) else 1)

    if a.cases == 'all':
        groups = ['drug', 'rings', 'abbrev', 'legit', 'complex', 'hard', 'user']
    else:
        groups = [g.strip() for g in a.cases.split(',') if g.strip()]
    valid = set(GROUP_MOLECULES) | {'abbrev', 'complex', 'hard', 'user'}
    unknown = [g for g in groups if g not in valid]
    if unknown:
        # 旧版对拼错的组名直接 continue，最后 0 案例也返回 0，
        # 于是 `--cases drgu` 这种手滑会让回归门静默放行。
        print('未知的组：%s\n可选：%s' % (','.join(unknown), ','.join(sorted(valid))))
        sys.exit(2)
    specs = (a.specs.split(',') if a.specs else LIGHT_SPECS)
    for s in specs:
        if s not in SPECS:
            print('未知规格 %s，可选：%s' % (s, ','.join(SPECS)))
            sys.exit(1)

    print('生成/复用测试图 → %s' % BENCH_DIR)
    regen, note = _check_image_cache(a.regen)
    if note:
        print('[benchmark] ' + note)
    cases = build_cases(groups, specs, a.limit, regen,
                        hard_uses_specs=bool(a.specs))
    _write_image_cache_key()
    print('共 %d 个案例（组=%s 规格=%s）\n' % (len(cases), ','.join(groups), ','.join(specs)))
    if not cases:
        print('没有案例可跑。')
        sys.exit(2)

    if a.pre_only:
        sys.exit(0 if do_pre_only(cases) else 1)

    results, wall = run_cases(cases, a.quiet)
    summarize(results, wall)
    if not a.no_write:
        tag = a.tag or time.strftime('run_%Y%m%d_%H%M%S')
        save(results, tag, wall)
        print('提示：改动前后各跑一次，然后 --diff <前> <后> 看回归清单。')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\n中断。')
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
