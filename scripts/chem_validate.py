# -*- coding: utf-8 -*-
"""识别结果的化学合理性与保守修复。

三层，从强到弱：

  1. hard_reject()  —— **硬否决**。极少数"几乎不可能是正确答案"的情况：
     解析失败、空分子、哑原子 *、自由基、非天然同位素。
     只有这些能让一个候选直接出局。

  2. plausibility() —— **软扣分**。金属、多片段、净电荷这些在合成论文里
     全是正常现象（Bpin / TBS 醚 / 芳基碘 / 钠盐满地都是），所以只扣分、
     绝不否决。硬否决这些会精准摧毁最该赢的"缩写基团"场景。

  3. repair()       —— **保连通性修复**。只在原串根本过不了 RDKit 时尝试，
     且只允许改电荷/价键的**表示**，绝不允许增删原子或改变连接关系。
     修复前后会比对重原子图，一旦发现连通性变了就拒绝采用。

设计纪律（踩过坑的人写下来的）：
  把错识别"修"成一个化学上合理、看起来不坏的分子，比留一个解析失败的乱码
  危害大得多——因为用户的工作流假设是"能解析 ≈ 对"。
  所以 repair 的默认答案永远是"拒绝"，只有白名单里的模式才动手。
"""
import re

from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem, DataStructs

RDLogger.DisableLog('rdApp.*')

# 金属：在有机结构式截图里出现通常意味着模型读串了，但盐/试剂里确实会有，
# 所以只扣分
_METALS = {
    'Li', 'Na', 'K', 'Rb', 'Cs', 'Be', 'Mg', 'Ca', 'Sr', 'Ba',
    'Sc', 'Ti', 'V', 'Cr', 'Mn', 'Fe', 'Co', 'Ni', 'Cu', 'Zn',
    'Zr', 'Mo', 'Ru', 'Rh', 'Pd', 'Ag', 'Cd', 'Sn', 'Ir', 'Pt', 'Au', 'Hg', 'Pb',
}

# ---- 修复白名单：只做"同一个分子换一种写法"的替换 ----
# 这些模式改的是形式电荷的落点，不动任何一个重原子或键。
_STR_FIXES = [
    # 硝基：中性五价氮是非法写法，标准写法是电荷分离式
    ('N(=O)=O', '[N+](=O)[O-]'),
    ('[N](=O)=O', '[N+](=O)[O-]'),
    # 四价中性氮带 =O（比如 C[N](=O)c1ccccc1）——N 的价键超了，补成 N+-O-
    ('[N](=O)', '[N+]([O-])'),
    # 叠氮：N=[N+]=[N-] 合法，但模型偶尔写成中性
    ('N=[N]=[N]', '[N-]=[N+]=N'),
]
# 刻意**没有** N-氧化物规则（`[n](=O)` → `[n+][O-]`）：实测 RDKit 不接受
# `[n+][O-]c1ccccc1` 这种写法，芳香氮氧化物必须写成 `[O-][n+]1ccccc1`，
# 字符串级替换放不对位置。留着只会把报错从"无法解析"变成"sanitize 无法通过"，
# 制造"有这条规则在兜底"的假象。


def _graph_key(mol):
    """重原子连通性指纹：原子序数序列 + **键的邻接关系**（不含键级）。

    刻意不含键级与形式电荷：修复允许改这两样——芳香性重感知会把 Kekulé 式
    （C1=CC=CC=C1 的单双键）改写成芳香键，那是合法的表示变化，把它算作
    "变了"会导致大量误拒绝。真正必须禁止的是**增删原子、改接原子**，
    那才是把一个分子悄悄换成另一个分子。原子顺序由解析器决定、修复不重排，
    所以这个序列可比。
    """
    return (
        tuple(a.GetAtomicNum() for a in mol.GetAtoms()),
        tuple(sorted((min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
                      max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()))
                     for b in mol.GetBonds())),
    )


def hard_reject(smiles, mol=None):
    """返回否决理由字符串；None 表示通过。

    只放**极少数**规则。每加一条都要先问：论文里会不会有正常分子踩中它？
    """
    if not smiles:
        return '空结果'
    if mol is None:
        mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return 'RDKit 无法解析'
    if mol.GetNumAtoms() == 0:
        return '空分子'
    for a in mol.GetAtoms():
        if a.GetAtomicNum() == 0:
            return '含哑原子 *'
        if a.GetNumRadicalElectrons():
            return '含自由基'
        iso = a.GetIsotope()
        # 氘/氚是模型困惑时的典型输出；13C 天然存在，放行
        if iso and not (iso == 13 and a.GetAtomicNum() == 6):
            return '含非天然同位素 %d%s' % (iso, a.GetSymbol())
    return None


# 这些元素在合成论文的产物结构里几乎不会作为取代基出现。一旦出现，
# 基本可以断定是**把图中的缩写标签文字读成了元素符号**——实测的典型例子：
#   Ph → [Pb]、TBS → [Sb]、Ts → [Tl]、Bpin → [77Br]、NH2 → [12CH3]
# 注意 I / B / Si / Se / Sn / Na / K 等**不在**这个表里：芳基碘、Bpin、TBS 醚、
# 钠盐在论文里满地都是，误报会把用户训练成忽略警告。
# 刻意**排除** Pt / Pd / Au / Ag / Ru / Ir / Os / Rh：顺铂、金诺芬这类金属药物
# 是真实存在的，把它们算进来会让"含铂抗癌药"这种正常结构被误报。
_LABEL_MISREAD_ELEMENTS = {
    'Pb', 'Tl', 'Sb', 'Bi', 'Hg', 'Cd', 'Po', 'At', 'Be',
    'Zr', 'Hf', 'Nb', 'Ta', 'W', 'Re', 'Mo', 'Tc',
    # 镧系 + 锕系
    'La', 'Ce', 'Pr', 'Nd', 'Pm', 'Sm', 'Eu', 'Gd', 'Tb', 'Dy', 'Ho', 'Er', 'Tm',
    'Yb', 'Lu', 'Ac', 'Th', 'Pa', 'U', 'Np', 'Pu', 'Am', 'Cm', 'Bk', 'Cf', 'Es',
}


def suspect_label_misread(smiles, mol=None):
    """怀疑"缩写标签被读成了元素符号"。返回理由字符串，None 表示无疑点。

    这是一个**提示**，不是否决——分子可能完全合法（`[Pb]` 是合法的 SMILES），
    只是几乎不可能是用户画的那个东西。用它来提醒用户去核对缩写位置。
    """
    if mol is None:
        mol = Chem.MolFromSmiles(smiles or '')
    if mol is None:
        return None
    hits = sorted({a.GetSymbol() for a in mol.GetAtoms() if a.GetSymbol() in _LABEL_MISREAD_ELEMENTS})
    if not hits:
        return None
    return ('结果里出现了 %s，这类元素几乎不会作为取代基出现在有机结构式里，'
            '很可能是把图中的缩写标签文字读成了元素符号（例如 Ph→Pb、TBS→Sb、Ts→Tl）。'
            '请重点核对带文字标签的位置。' % '/'.join(hits))


# ---- 缩写标签误读的「候选修复」----
# 模型把图里的文字标签读成元素符号时（Ph→[Pb]、TBS→[Sb]、Ts→[Tl]），分子本身是
# **合法**的，所以既不能否决、也没有"置信度"可用（实测这种情况置信度反而高）。
# 这里走的不是模型，是**确定性的化学知识**：认得出那是缩写 → 给一个展开后的候选结构，
# 由用户点一下才替换。刻意不自动改：把错识别"修"成一个看起来合理的分子，比留个错的好，
# 但把**对**的结构改错更糟，所以必须由人确认。
# 值里的 `*` 是连接点（接到那个被误读的原子的邻居上）。
_LABEL_EXPANSIONS = {
    'Pb': ('Ph', '苯基', '*c1ccccc1'),
    'Sb': ('TBS', '叔丁基二甲基硅基', '*[Si](C)(C)C(C)(C)C'),
    'Tl': ('Ts', '对甲苯磺酰基', '*S(=O)(=O)c1ccc(C)cc1'),
    'Bi': ('Boc', '叔丁氧羰基', '*C(=O)OC(C)(C)C'),
}


def _replace_with_group(mol, bad_idx, group_smiles):
    """把 bad_idx 这个（被误读的）终端原子换成 group_smiles 代表的基团。

    三个必须按顺序做对的地方，否则会得到"断成两半"的分子（实测踩过）：
      1. 基团模板里的 `*` 只是连接点标记，**不能指望 RemoveAtom 把它接到目标上**：
         RemoveAtom 会把该原子身上的键一起删掉，包括刚接上去的那根。
         正确做法是把 `*` 的邻居直接键到目标原子上，再删 `*`。
      2. 基团片段是**追加**在末尾的，偏移量 = 原分子原子数。
      3. 误读原子要**最后**删：它删完之后后面的索引会整体前移，
         先删再算邻居下标就会算错（实测把 Ts 接成了两个同样的片段）。
    """
    frag = Chem.MolFromSmiles(group_smiles)
    if frag is None:
        return None
    dummies = [a.GetIdx() for a in frag.GetAtoms() if a.GetAtomicNum() == 0]
    if len(dummies) != 1:
        return None
    dummy = dummies[0]
    ring = frag.GetAtomWithIdx(dummy).GetNeighbors()[0].GetIdx()

    offset = mol.GetNumAtoms()
    combo = Chem.RWMol(Chem.CombineMols(mol, frag))
    attach = mol.GetAtomWithIdx(bad_idx).GetNeighbors()[0].GetIdx()
    combo.AddBond(attach, ring + offset, Chem.BondType.SINGLE)
    combo.RemoveAtom(dummy + offset)      # 只删 * 自己的键，刚接的那根不动
    combo.RemoveAtom(bad_idx)             # 最后删误读原子
    out = combo.GetMol()
    Chem.SanitizeMol(out)
    return out


def label_candidates(smiles, ocr_labels=None):
    """检测"缩写被读成元素符号"，并给出**可一键替换**的候选结构。

    只处理**终端原子**（只连一个重原子的那种）：Ph/TBS/Ts/Boc 都是挂在骨架末端的
    取代基，误读出来的元素符号也就只连一根键。桥接两端的错误不猜，避免把结构改乱。

    ocr_labels（可选）是图内 OCR 读到的标签文本。DECIMER 不吐原子坐标，多个标签
    无法一一对应，所以只在"恰好一个标签 + 恰好一个断掉的终端原子"时给候选；
    典型是 Ph 被读成 [Pb] 或 [CH]（自由基）——图里明明写着 Ph，这种替换有据可依。

    返回 [{'atom_index', 'found', 'suggest', 'group_cn', 'smiles', 'note'}]，
    其中 smiles 是**替换之后**的完整 SMILES（已规范化）。没有候选就返回空列表。
    """
    mol = Chem.MolFromSmiles(smiles or '')
    if mol is None:
        return []
    out = []
    for atom in mol.GetAtoms():
        sym = atom.GetSymbol()
        if sym not in _LABEL_EXPANSIONS:
            continue
        if atom.GetDegree() != 1 or atom.GetIsotope():
            continue
        tag, cn, frag = _LABEL_EXPANSIONS[sym]
        try:
            fixed = _replace_with_group(mol, atom.GetIdx(), frag)
            new_smiles = Chem.MolToSmiles(fixed) if fixed is not None else None
        except Exception:
            new_smiles = None      # 接上去过不了价键检查就不给这个候选
        if not new_smiles or new_smiles == Chem.MolToSmiles(mol):
            continue
        out.append({
            'atom_index': atom.GetIdx(),
            'found': sym,
            'suggest': tag,
            'group_cn': cn,
            'smiles': new_smiles,
            'note': '图中的「%s」被读成了元素 %s（%s 几乎不会作为取代基出现）；'
                    '若原图写的是 %s（%s），可用这个结构'
                    % (tag, sym, sym, tag, cn),
        })

    # OCR 辅助：图里只读到一个明确标签时，允许把"断掉的终端原子"换成该基团。
    # 典型场景：Ph→[Pb]（上面已有映射，这里会去重）或 Ph→[CH]（自由基，
    # 不在 _LABEL_EXPANSIONS 里，但图里写着 Ph，替换有据可依）。
    # 多标签时不给候选：DECIMER 不吐坐标，没法确定哪个原子对哪个标签。
    if ocr_labels:
        keys = []
        for raw in ocr_labels:
            k = canon_label(raw)
            if k and k not in keys:
                keys.append(k)
        dangling = [a.GetIdx() for a in mol.GetAtoms()
                    if a.GetDegree() == 1
                    and (a.GetNumRadicalElectrons() > 0
                         or a.GetSymbol() in _LABEL_MISREAD_ELEMENTS)]
        if len(keys) == 1 and len(dangling) == 1:
            key = keys[0]
            cn, star = LABEL_ABBREVS[key][0], LABEL_ABBREVS[key][2]
            idx = dangling[0]
            try:
                fixed = _replace_with_group(mol, idx, star)
                new_smiles = Chem.MolToSmiles(fixed) if fixed is not None else None
            except Exception:
                new_smiles = None
            if new_smiles and new_smiles != Chem.MolToSmiles(mol) \
                    and not any(c['smiles'] == new_smiles for c in out):
                out.append({
                    'atom_index': idx,
                    'found': mol.GetAtomWithIdx(idx).GetSymbol(),
                    'suggest': key,
                    'group_cn': cn,
                    'smiles': new_smiles,
                    'note': '图里读到标签「%s」（%s），而结果这里是一个断掉的终端原子；'
                            '若原图确实是 %s，可用这个结构' % (key, cn, key),
                    'from_ocr': True,
                })
    return out


def plausibility(smiles, mol=None):
    """0~1 的软评分，越高越像"一张截图里那个分子"。**不用于否决**。

    注意它只是排序时的次要依据。实测最强信号是"多个预处理版本给出的结果
    一致"，置信度校准很差（乱码也有 0.92），所以这里的权重都很轻。
    """
    if mol is None:
        mol = Chem.MolFromSmiles(smiles or '')
    if mol is None:
        return 0.0
    score = 1.0
    n_frag = len(Chem.GetMolFrags(mol))
    if n_frag > 1:                       # 盐/溶剂合物：合法，但截单个分子时少见
        score -= 0.10 * min(n_frag - 1, 3)
    if abs(sum(a.GetFormalCharge() for a in mol.GetAtoms())) > 0:
        score -= 0.05                    # 净电荷不为零（两性离子净电荷为 0，不扣）
    if any(a.GetSymbol() in _METALS for a in mol.GetAtoms()):
        score -= 0.05
    return max(0.0, score)


def repair(smiles):
    """尝试把解析不了的串修成合法表示。返回 (新 SMILES 或 None, 说明)。

    **只在原串过不了 RDKit 时调用。** 能正常解析的一律原样返回，
    所以"修复不会改动本来正确的分子"是构造上成立的，不靠测试来保证。
    """
    if not smiles:
        return None, '空结果'
    if Chem.MolFromSmiles(smiles) is not None:
        return smiles, '无需修复'

    # 第一步：字符串级白名单替换（只动形式电荷的写法）
    cand = smiles
    for bad, good in _STR_FIXES:
        if bad in cand:
            cand = cand.replace(bad, good)

    # 第二步：重新解析并 sanitize。先试完整 sanitize，失败再试"跳过 kekulize"
    # 的降级路径（能救回一部分芳香体系写坏的情况）。
    #
    # 连通性比对必须是**原串 vs 替换后**，不能拿替换后的串自己跟自己比：
    # SanitizeMol 按 RDKit 契约不会增删原子或键，自己跟自己比恒等，
    # 那道"防火墙"就永远不会响。真正能动连通性的是上面的字符串替换，
    # 所以基准必须是原串解析出来的图。
    orig = Chem.MolFromSmiles(smiles, sanitize=False)
    if orig is None:
        return None, '无法解析，没有可用的修复'
    before = _graph_key(orig)

    mol = None
    for sanitize_ops in (Chem.SanitizeFlags.SANITIZE_ALL,
                         Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_KEKULIZE):
        m = Chem.MolFromSmiles(cand, sanitize=False)
        if m is None:
            return None, '无法解析，没有可用的修复'
        if _graph_key(m) != before:
            return None, '修复会改变连通性，拒绝采用'
        try:
            m.UpdatePropertyCache(strict=False)
            Chem.SanitizeMol(m, sanitizeOps=sanitize_ops)
        except Exception:
            continue
        mol = m
        break
    if mol is None:
        return None, 'sanitize 无法通过'

    try:
        out = Chem.MolToSmiles(mol)
    except Exception:
        return None, '无法生成规范 SMILES'
    if out and out != smiles:
        return out, ('电荷规范化' if cand != smiles else '重感知')
    return None, '修复后与原串相同，无需采用'


# ---------------------------------------------------------------- 择优

def _fp(mol):
    try:
        return AllChem.GetMorganFingerprintAsBitVect(mol, 2, 2048)
    except Exception:
        return None


def pick_best(runs):
    """在多个变体的结果里择优。runs 是 _run_variant 返回的 dict 列表。

    用 **medoid（到其他候选的平均相似度最高者）** 而不是"字符串精确多数"：
    6 个变体要求规范化 SMILES 逐字符相同太脆弱，一个原子写法的差异就会
    让本该算作共识的两个结果分裂。容差投票更稳。

    排序键（依次）：
      1. 该候选到其他可解析候选的平均 Morgan-Tanimoto（越高越"中心"）
      2. 一致性票数（规范化 SMILES 完全相同的变体个数）
      3. 化学合理性软评分
      4. 模型置信度均值（只做最后的 tiebreak——校准太差，不能当主信号）
    """
    valid = []
    for r in runs:
        if r.get('skipped') or not r.get('smiles'):
            continue
        mol = Chem.MolFromSmiles(r['smiles'])
        if mol is None or hard_reject(r['smiles'], mol) is not None:
            continue
        valid.append((r, mol, _fp(mol)))
    if not valid:
        return None

    canon_count = {}
    for r, _, _ in valid:
        canon_count[r['canonical']] = canon_count.get(r['canonical'], 0) + 1

    def rank(item):
        r, mol, fp = item
        # fp 和 o 都要判空：_fp() 捕获异常后返回 None，直接把 None 喂给
        # TanimotoSimilarity 会抛 ArgumentError，一路冒到 api_recognize，
        # 用户看到的是"识别过程出错"——而 8 个变体其实都跑出了结果。
        sims = [DataStructs.TanimotoSimilarity(fp, o) for _, _, o in valid
                if fp is not None and o is not None]
        mean_sim = sum(sims) / len(sims) if sims else 0.0
        # 缩写被读成元素符号（Ph→[Pb]）的结果**降权**，但不否决：
        # 有另一个"没有可疑元素"的候选时优先选它；只有可疑候选时才照常选。
        # 惩罚刻意很小（0.15），只是 tiebreak 级别——真正的判断还是靠一致性。
        suspect = 0.15 if suspect_label_misread(r['smiles'], mol) else 0.0
        return (mean_sim, canon_count.get(r['canonical'], 0),
                plausibility(r['smiles'], mol) - suspect, r.get('confidence', 0.0))

    best, best_mol, _ = max(valid, key=rank)
    best = dict(best)
    n_same = canon_count.get(best['canonical'], 0)
    best['consensus'] = n_same >= 2
    best['n_agree'] = n_same
    best['n_valid'] = len(valid)
    return best


def canonical(smiles):
    m = Chem.MolFromSmiles(smiles or '')
    return Chem.MolToSmiles(m) if m else None


def largest_fragment(smiles):
    """多片段 SMILES 里重原子数最多的那个片段（单片段原样返回）。

    真实论文截图里 DECIMER 常把旁边的箭头/图注/溶剂读成第二个片段
    （实测 18/36 张实拍图有这问题：`.Br[Ru]`、`.CC`、`.C1=CC=C(C=C1)CC2=CC=CC=C2`）。
    主片段归一化后，其中 7/36 直接和 MolScribe 的结果完全一致。
    """
    if not smiles:
        return None
    if '.' not in smiles:
        return smiles
    best, best_n = None, -1
    for frag in smiles.split('.'):
        if not frag:
            continue
        m = Chem.MolFromSmiles(frag)
        if m is None:
            continue
        n = m.GetNumHeavyAtoms()
        if n > best_n:
            best, best_n = frag, n
    if best is None:
        return None
    m = Chem.MolFromSmiles(best)
    return Chem.MolToSmiles(m) if m else best


# ---------------------------------------------------------------- 图内标签核对
# 背景：DECIMER 对"图上的文字标签"有两类失败——
#   1. 把标签字母当元素符号（Ph→Pb、TBS→Sb、Ts→Tl）：已由 label_candidates 处理；
#   2. **整个标签被漏读**（OMe 整个甲氧基消失、NMe2 只剩一个 N）：这类错误从
#      SMILES 本身完全看不出来，只能靠"图上明明有个标签"来发现。
# 这里用本机 OCR 读出的标签列表，跟识别结果做子结构比对：图上标了 OMe、结果里
# 却找不到 O-CH3，就提示用户去核对。**只提示、不改结构**——把错结构"修"成
# 看起来合理的分子，和把对的结构改错一样糟。
#
# 值：(中文名, 子结构 SMARTS, 展开用的 `*`-SMILES)。SMARTS 用**具体环境**
# 而不是裸 `*`-SMILES，否则 `*OC` 会把羧酸的 C-O 也当成"甲氧基存在"，
# 该报的漏读就报不出来（实测）。第三项用于"OCR 确认了标签 → 给一键替换候选"。
LABEL_ABBREVS = {
    'OMe':   ('甲氧基',        '[*][O;X2][CH3]',              '*OC'),
    'OEt':   ('乙氧基',        '[*][O;X2][CH2][CH3]',         '*OCC'),
    'Et':    ('乙基',          '[*][CH2][CH3]',               '*CC'),
    'Ph':    ('苯基',          '[*]c1ccccc1',                 '*c1ccccc1'),
    'Ac':    ('乙酰基',        '[*]C(C)=O',                   '*C(C)=O'),
    'CF3':   ('三氟甲基',      '[*]C(F)(F)F',                 '*C(F)(F)F'),
    'NMe2':  ('二甲氨基',      '[*][N;X3]([CH3])[CH3]',       '*N(C)C'),
    'NH2':   ('氨基',          '[*][N;X3;H2]',                '*N'),
    'NO2':   ('硝基',          '[*][N+](=O)[O-]',             '*[N+](=O)[O-]'),
    'CN':    ('氰基',          '[*]C#N',                      '*C#N'),
    'Boc':   ('Boc',           '[*]C(=O)OC(C)(C)C',           '*C(=O)OC(C)(C)C'),
    'TBS':   ('TBS',           '[*][Si](C)(C)C(C)(C)C',       '*[Si](C)(C)C(C)(C)C'),
    'TMS':   ('TMS',           '[*][Si](C)(C)C',              '*[Si](C)(C)C'),
    'Ts':    ('Ts',            '[*]S(=O)(=O)c1ccc(C)cc1',     '*S(=O)(=O)c1ccc(C)cc1'),
    'Bpin':  ('Bpin',          '[*]B1OC(C)(C)C(C)(C)O1',      '*B1OC(C)(C)C(C)(C)O1'),
    'Cbz':   ('Cbz',           '[*]C(=O)OCc1ccccc1',          '*C(=O)OCc1ccccc1'),
    'Bn':    ('苄基',          '[*]Cc1ccccc1',                '*Cc1ccccc1'),
    'Tf':    ('Tf',            '[*]S(=O)(=O)C(F)(F)F',        '*S(=O)(=O)C(F)(F)F'),
    'Ms':    ('Ms',            '[*]S(=O)(=O)C',               '*S(=O)(=O)C'),
    'iPr':   ('异丙基',        '[*][CH1]([CH3])[CH3]',        '*C(C)C'),
    'tBu':   ('叔丁基',        '[*][C;X4]([CH3])([CH3])[CH3]', '*C(C)(C)C'),
    'CO2Me': ('甲酯',          '[*]C(=O)O[CH3]',              '*C(=O)OC'),
    'CO2Et': ('乙酯',          '[*]C(=O)O[CH2][CH3]',         '*C(=O)OCC'),
}

# OCR 出来的大小写不一定可靠（"ome"/"OMe"），做大小写不敏感映射；
# 但纯元素符号（N/O/S…）不参与——它们是正常原子标注，不是缩写。
_LABEL_LOOKUP = {k.lower(): k for k in LABEL_ABBREVS}
_label_query_cache = {}


def canon_label(text):
    """把 OCR 文本归一成 LABEL_ABBREVS 里的标准写法；不像缩写就返回 None。"""
    if not text:
        return None
    t = ''.join(str(text).split())
    if not (1 <= len(t) <= 8):
        return None
    return _LABEL_LOOKUP.get(t.lower())


def _label_query(label):
    if label in _label_query_cache:
        return _label_query_cache[label]
    q = None
    try:
        smarts = LABEL_ABBREVS[label][1]
        q = Chem.MolFromSmarts(smarts)
    except Exception:
        q = None
    _label_query_cache[label] = q
    return q


def missing_labels(smiles, labels):
    """图上 OCR 到的缩写标签 vs 识别结果里是否找得到对应基团。

    返回 [{'label','cn','seen','found'}]，只包含"seen > found"的标签。
    方向刻意保守：宁可漏报，也不要把对的结构说成错（误报会让用户无视所有警告）。
    """
    if not labels:
        return []
    mol = Chem.MolFromSmiles(smiles or '')
    if mol is None:
        return []
    seen = {}
    for raw in labels:
        key = canon_label(raw)
        if key is None:
            continue
        seen[key] = seen.get(key, 0) + 1
    if not seen:
        return []
    out = []
    for key, n in seen.items():
        q = _label_query(key)
        if q is None:
            continue
        try:
            found = len(mol.GetSubstructMatches(q, uniquify=True))
        except Exception:
            continue
        if found < n:
            out.append({'label': key, 'cn': LABEL_ABBREVS[key][0],
                        'seen': n, 'found': found})
    return out


def label_missing_note(missing):
    """把 missing_labels 的结果写成一句给用户看的提示。"""
    if not missing:
        return None
    parts = []
    for m in missing[:3]:
        if m['found'] == 0:
            parts.append('「%s」（%s）' % (m['label'], m['cn']))
        else:
            parts.append('「%s」%d 个里只对上了 %d 个'
                         % (m['label'], m['seen'], m['found']))
    extra = '等 %d 处' % len(missing) if len(missing) > 3 else ''
    return ('图里检测到缩写标签%s%s，但识别结果里对不上——'
            '这是把标签字母读错或整个漏读的典型情况，请重点核对这些位置。'
            % ('、'.join(parts), extra))
