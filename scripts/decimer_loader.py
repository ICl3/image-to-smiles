# -*- coding: utf-8 -*-
"""DECIMER 快速加载器：只加载主模型（跳过从不使用的 HandDrawn 模型），
并提供等价的 predict 接口（置信度计算已向量化）。

为什么需要这个文件：
  `import DECIMER`（或其任何子模块）会执行 DECIMER/__init__.py -> decimer.py
  顶层 get_models()，同时 tf.saved_model.load 主模型 + HandDrawn 两个模型，
  而本应用从不使用 HandDrawn。这里用 find_spec（只定位、不执行 __init__）+
  spec_from_file_location 按文件路径单独加载 pre_process.py / utils.py
  （这两个模块顶层无 DECIMER 包内依赖、无模型加载副作用），再自行加载
  tokenizer 与主模型 SavedModel。

复刻来源（venv/Lib/site-packages/DECIMER/decimer.py，只抄写不改动包文件）：
  - KerasCompatibilityUnpickler / load_tokenizer：decimer.py:25-58
  - predict_SMILES / detokenize_output / detokenize_output_add_confidence：
    decimer.py:114-191（预处理直接复用原 pre_process.decode_image，零差异）
  - utils.decoder 复用原 utils.py:52-65

刻意不做的"优化"（防止后人手痒）：
  - 不绕开 decode_image 末尾的 PIL->PNG->decode_png 往返（收益 1-3%，
    但灰度 L 模式 -> channels=3 的等价替换引入新的输出一致性风险面）。
  - 不启用 XLA/jit_compile（CPU 收益小、重追踪 + 浮点漂移风险）。

注意：本模块顶层只 import 标准库；tensorflow/pystow 全部延迟到函数内 import，
保证 app.py 顶层 import 本文件不触发 TF 初始化或模型加载。
"""
import importlib.util
import os
import pickle
import sys
import time
from pathlib import Path

# 与 decimer.py:75 一致的主模型 Zenodo 地址（仅用于文档对照，本文件不下载）
DECIMER_MODEL_URL = 'https://zenodo.org/record/8300489/files/models.zip'

# 只加载主模型；HandDrawn 模型目录名见 utils.ensure_models 的 f"{name}_model" 规则
MODEL_SUBDIR = 'DECIMER_model'
# HandDrawn 模型（专治手绘/拍照/低质量图）。**它和主模型共用同一个 tokenizer**：
# 官方 decimer.py 的 predict_SMILES(hand_drawn=True) 只是换 SavedModel，
# tokenizer 仍取 DECIMER_model/assets/tokenizer_SMILES.pkl（HandDrawn 目录里那个
# tokenizer_pubchem.pkl 官方代码根本没用）。权重已经随主模型一起下到本机了。
HANDDRAWN_SUBDIR = 'DECIMER_HandDrawn_model'


class KerasCompatibilityUnpickler(pickle.Unpickler):
    """Keras 2.x tokenizer 在 Keras 3 环境下的兼容 unpickler。

    处理 keras.preprocessing.text -> tensorflow.keras.preprocessing.text 的
    模块路径迁移。逐行复刻自 decimer.py:25-36。
    """

    def find_class(self, module, name):
        if module.startswith("keras."):
            module = module.replace("keras.", "tensorflow.keras.")
        return super().find_class(module, name)


def _load_tokenizer(tokenizer_path: str):
    """带 Keras 2/3 兼容的 tokenizer 反序列化。逐行复刻自 decimer.py:39-58。"""
    try:
        with open(tokenizer_path, "rb") as f:
            return pickle.load(f)
    except ModuleNotFoundError as e:
        if "keras.preprocessing" in str(e):
            with open(tokenizer_path, "rb") as f:
                return KerasCompatibilityUnpickler(f).load()
        else:
            raise


def _spec_load(py_path: Path, mod_name: str):
    """按文件路径加载模块，绕过 DECIMER/__init__.py 的双模型顶层加载。"""
    spec = importlib.util.spec_from_file_location(mod_name, str(py_path))
    if spec is None or spec.loader is None:
        raise ImportError(f'无法加载模块文件: {py_path}')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def locate_model_dir(subdir: str = MODEL_SUBDIR) -> Path:
    """定位模型权重目录（pystow.join('DECIMER-V2') 即 ~/.data/DECIMER-V2）。"""
    import pystow
    model_dir = Path(pystow.join('DECIMER-V2')) / subdir
    if not (model_dir / 'saved_model.pb').exists():
        raise FileNotFoundError(
            '未找到 DECIMER 模型权重（%s），请先运行 setup.bat 或 scripts/download_models.py'
            % model_dir)
    return model_dir


class DecimerEngine:
    """等价于 DECIMER.predict_SMILES 的推理引擎，输出与原路径逐位一致。"""

    def __init__(self, tf_mod, pre_process, utils_mod, tokenizer, model,
                 handdrawn=None):
        self.tf = tf_mod
        self.pre_process = pre_process
        self.utils = utils_mod
        self.tokenizer = tokenizer
        self.model = model
        self.handdrawn = handdrawn      # 没有就退化成只用主模型

    @property
    def has_handdrawn(self) -> bool:
        return self.handdrawn is not None

    def attach_handdrawn(self, model):
        """主模型就绪后挂上第二模型（app 用后台线程补加载，避免启动多等 30 秒）。"""
        self.handdrawn = model

    def predict(self, image_array, confidence: bool = False, hand_drawn: bool = False):
        """等价 predict_SMILES(image_array, confidence=..., hand_drawn=...)。

        与 decimer.py:165-191 的差异只有一处：detokenize 与置信度配对由
        逐 token `.numpy()` 的 Python 循环改为整 tensor 各一次 `.numpy()`
        （元素语义逐位一致，长 SMILES 时明显更快）。
        """
        if hand_drawn and self.handdrawn is None:
            # 绝不能悄悄用主模型顶替：那会让"两个模型给出同样结果"变成假象，
            # 白白抬高一致性判断的把握程度。调用方要么先检查 has_handdrawn，要么接住这个异常。
            raise RuntimeError('HandDrawn 模型未加载，不能冒充第二模型')
        model = self.handdrawn if hand_drawn else self.model
        chemical_structure = self.pre_process.decode_image(image_array)
        predicted_tokens, confidence_values = model(self.tf.constant(chemical_structure))

        # detokenize_output（decimer.py:114-130）：整串拼接后去 <start>/<end>
        tokens_np = predicted_tokens[0].numpy()
        outputs = [str(self.tokenizer.index_word[i]) for i in tokens_np]
        prediction = ''.join(outputs).replace('<start>', '').replace('<end>', '')
        smiles = self.utils.decoder(prediction)

        if not confidence:
            return smiles

        # detokenize_output_add_confidence（decimer.py:133-162）的向量化版：
        # 原实现是"全量配对后切 [1:-1]"，这里"先切 [1:-1] 再配对"，元素一一相等。
        # confidence_array[0] 是 TensorArray 未写入的 0.0 占位，与 <start> 对应。
        confs_np = confidence_values.numpy()
        pairs = [(self.utils.decoder(self.tokenizer.index_word[tokens_np[i]]),
                  float(confs_np[i]))
                 for i in range(1, len(confs_np) - 1)]
        return smiles, pairs


def load_handdrawn_model():
    """单独加载 HandDrawn 模型（供 app 在主模型就绪后后台补加载）。

    与 load_engine 共用 tokenizer，所以这里只返回 SavedModel，调用方
    `engine.attach_handdrawn(hd)` 挂上去即可。
    """
    import tensorflow as tf
    return tf.saved_model.load(str(locate_model_dir(HANDDRAWN_SUBDIR)))


def load_engine(intra_ops: int = 0, inter_ops: int = 0, handdrawn: bool = False) -> DecimerEngine:
    """加载 fast 引擎。handdrawn=True 时额外加载手绘模型作为第二意见。

    必须在后台线程调用（首次 import tensorflow + saved_model.load 耗时约 15-60 秒）。

    线程参数说明：实测（caffeine，3 次稳态取均值）默认配置 / intra=核数 / inter=1
    的差异均在噪声内（1.93-2.13s），因此默认 0=不设置、沿用 TF 默认线程池；
    若未来在多请求并发下出现争抢，可显式传 intra_ops=核数-1、inter_ops=1 调节。
    线程配置必须发生在任何 TF op 执行之前；若上下文已初始化，set_* 会抛
    RuntimeError——吞掉即可，只影响性能不影响正确性。
    """
    import tensorflow as tf
    if intra_ops > 0:
        try:
            tf.config.threading.set_intra_op_parallelism_threads(intra_ops)
        except RuntimeError:
            pass
    if inter_ops > 0:
        try:
            tf.config.threading.set_inter_op_parallelism_threads(inter_ops)
        except RuntimeError:
            pass

    # find_spec 只定位顶层包、不执行 DECIMER/__init__.py，绝不触发 get_models()
    pkg_spec = importlib.util.find_spec('DECIMER')
    if pkg_spec is None or not pkg_spec.submodule_search_locations:
        raise ImportError('未找到 DECIMER 包，请检查 venv 是否完整。')
    pkg_dir = Path(list(pkg_spec.submodule_search_locations)[0])
    pre_process = _spec_load(pkg_dir / 'pre_process.py', '_decimer_fast_pre_process')
    utils_mod = _spec_load(pkg_dir / 'utils.py', '_decimer_fast_utils')

    model_dir = locate_model_dir()
    tokenizer = _load_tokenizer(str(model_dir / 'assets' / 'tokenizer_SMILES.pkl'))

    t0 = time.time()
    model = tf.saved_model.load(str(model_dir))  # 只加载主模型
    print(f'[decimer_loader] 主模型加载完成（{time.time() - t0:.0f} 秒）。')

    hd = None
    if handdrawn:
        try:
            t1 = time.time()
            hd_dir = locate_model_dir(HANDDRAWN_SUBDIR)
            # 共用主模型的 tokenizer（官方 predict_SMILES(hand_drawn=True) 就是这么干的）
            hd = tf.saved_model.load(str(hd_dir))
            print(f'[decimer_loader] HandDrawn 第二模型加载完成（{time.time() - t1:.0f} 秒）。')
        except Exception as e:
            # 第二模型是加分项，加载失败就只用主模型，但必须说出来
            print(f'[decimer_loader] HandDrawn 模型不可用（{e}），只用主模型。')
            hd = None
    return DecimerEngine(tf, pre_process, utils_mod, tokenizer, model, hd)
