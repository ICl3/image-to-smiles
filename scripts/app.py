# -*- coding: utf-8 -*-
"""
图片转 SMILES 网页应用（Flask）。

启动: venv\\Scripts\\python.exe scripts\\app.py  ->  浏览器自动打开 http://127.0.0.1:5000
流程: 粘贴/拖入结构式截图 -> DECIMER 识别 SMILES -> RDKit 校验规范化
      -> 前端 JSME 画框展示/微调（与 SMILES 文本框实时双向同步）-> 导出

注意: decimer 包在 import 时就会加载全部模型（30-120 秒），所以本文件
      顶层绝不 import decimer/tensorflow，只在后台预热线程里通过
      decimer_loader（fast loader，只加载主模型，失败自动降级回原厂路径）加载。
"""
import os
import sys
import time

# 必须在任何 TF 相关代码前设置，压掉 TF 启动日志刷屏
os.environ.setdefault('TF_CPP_MIN_LOG_LEVEL', '2')

import base64
import concurrent.futures
import glob
import hashlib
import ipaddress
import json
import math
import queue
import re
import secrets
import subprocess
import tempfile
import threading
from collections import OrderedDict
from urllib.parse import urlsplit

import cv2
import numpy as np
from flask import Flask, jsonify, redirect, request, send_from_directory, Response
from rdkit import Chem, RDLogger, rdBase
from rdkit.Chem import Descriptors, QED, rdMolDescriptors
from rdkit.Chem.Draw import rdMolDraw2D
from PIL import Image, ImageFilter, ImageOps
from io import BytesIO

# 识别结果缓存：sha256(图片原始字节) -> 结果 dict。识别是确定性函数，
# 同字节同结果。每条结果约 10-30KB（含 svg/molfile），128 条上限 <4MB。
# 加锁的理由：Flask 是多线程的，get+move_to_end 与 put+evict 都是**组合**操作，
# 单个 dict 操作原子不代表组合序列原子（evict 循环中可能被另一个线程改了顺序）。
_RECOG_CACHE = OrderedDict()
_CACHE_MAX = 128
_cache_lock = threading.Lock()


def _cache_get(key):
    with _cache_lock:
        val = _RECOG_CACHE.get(key)
        if val is not None:
            _RECOG_CACHE.move_to_end(key)
        return val


def _cache_put(key, val):
    with _cache_lock:
        _RECOG_CACHE[key] = val
        while len(_RECOG_CACHE) > _CACHE_MAX:
            _RECOG_CACHE.popitem(last=False)


# ---- 数据留存（本地，用于做难例集 / 以后微调）----
# 项目此前一行都不写盘：识别结果用完即弃，想改进模型时一份数据都没有。这里把
# 「用户上传的图 + 当时的识别结果 + 用户最终确认/修正后的结构」留成本地文件：
#   data/collected/samples.jsonl  每次识别一条（图 sha256、原始输出、规范化结果、警告）
#   data/collected/labels.jsonl   用户点「正确/有错」的记录（含用户改后的结构 = 标注）
#   data/collected/exports.jsonl  用户最终导出的结构（另一种"确认"信号）
#   data/collected/images/<sha>.png  原图（同图只存一份）
# **只写本机、不上传**；不记录 IP、不记录任何身份信息。服务器上是否开启由
# IOSM_COLLECT 控制（默认开；公开站点如不想留数据，编排层设 IOSM_COLLECT=0）。
COLLECT_ENABLED = os.environ.get('IOSM_COLLECT', '1') != '0'
COLLECT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'collected')
COLLECT_MAX_MB = int(os.environ.get('IOSM_COLLECT_MAX_MB', '2048') or 0)
# JSONL（labels/samples/exports + 轮转文件）总量上限；超过时删最旧的轮转文件，
# 活跃文件不删。默认 256MB，0 表示不限制（老行为）。
COLLECT_JSONL_MAX_MB = int(os.environ.get('IOSM_COLLECT_JSONL_MAX_MB', '256') or 0)
_collect_lock = threading.Lock()
_collect_bytes = [None]     # 已存图片总字节，惰性统计（避免每次都遍历目录）


def _collect_trim_jsonl():
    """JSONL 总量封顶：只删轮转出来的旧文件（*.jsonl.<时间>），不删活跃文件。"""
    if not COLLECT_JSONL_MAX_MB:
        return
    try:
        names = os.listdir(COLLECT_DIR)
    except OSError:
        return
    entries = []
    total = 0
    for n in names:
        p = os.path.join(COLLECT_DIR, n)
        try:
            if not os.path.isfile(p) or '.jsonl' not in n:
                continue
            sz = os.path.getsize(p)
            total += sz
            if '.jsonl.' in n:          # 轮转文件
                entries.append((os.path.getmtime(p), p, sz))
        except OSError:
            continue
    limit = COLLECT_JSONL_MAX_MB * 1024 * 1024
    if total <= limit:
        return
    entries.sort()                       # 最旧在前
    for _, p, sz in entries:
        if total <= limit:
            break
        try:
            os.remove(p)
            total -= sz
        except OSError:
            pass


def _collect_append(name, obj):
    """追加一行 JSONL。任何异常都只打印、绝不影响识别主流程。"""
    if not COLLECT_ENABLED:
        return
    try:
        os.makedirs(COLLECT_DIR, exist_ok=True)
        path = os.path.join(COLLECT_DIR, name)
        with _collect_lock:
            # 单文件超过 50MB 轮转一次（保留数据，不覆盖）
            try:
                if os.path.getsize(path) > 50 * 1024 * 1024:
                    os.replace(path, path + '.' + time.strftime('%Y%m%d_%H%M%S'))
            except OSError:
                pass
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(obj, ensure_ascii=False) + '\n')
            _collect_trim_jsonl()
    except Exception as e:
        print(f'[app] 数据留存写入失败（不影响识别）: {e}')


def _collect_image(img, sha):
    """保存原图（同 sha256 只存一份）。超过总量上限就只记日志、不再存图。"""
    if not COLLECT_ENABLED or not sha:
        return
    if COLLECT_MAX_MB and _collect_bytes[0] is not None \
            and _collect_bytes[0] > COLLECT_MAX_MB * 1024 * 1024:
        return
    try:
        d = os.path.join(COLLECT_DIR, 'images')
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, sha + '.png')
        if os.path.exists(path):
            return
        buf = BytesIO()
        img.convert('RGB').save(buf, format='PNG')     # 统一转 PNG，便于以后做数据集
        data = buf.getvalue()
        with open(path, 'wb') as f:
            f.write(data)
        if _collect_bytes[0] is None:
            _collect_bytes[0] = sum(os.path.getsize(os.path.join(d, n))
                                    for n in os.listdir(d))
        else:
            _collect_bytes[0] += len(data)
    except Exception as e:
        print(f'[app] 原图留存失败（不影响识别）: {e}')


def _log_export(kind, data):
    """记录用户最终导出的结构（导出 = 用户认可的成品，天然是标注数据）。"""
    if not COLLECT_ENABLED:
        return
    try:
        s = ''
        if data.get('molfile'):
            m = Chem.MolFromMolBlock(data['molfile'])
            s = Chem.MolToSmiles(m) if m is not None else ''
        elif data.get('smiles'):
            s = data['smiles'].strip()
        if not s:
            return
        _collect_append('exports.jsonl', {
            'ts': int(time.time()),
            'time': time.strftime('%Y-%m-%d %H:%M:%S'),
            'sha256': str(data.get('image_sha256') or '')[:64],
            'kind': kind,
            'smiles': chem_validate.canonical(s) or s,
        })
    except Exception:
        pass


# ---- 图内文字标签 OCR（缩写基团）----
# DECIMER 除了"把标签字母当元素符号"（Ph→Pb），还会**整个漏读**标签（OMe 消失、
# NMe2 只剩一个 N）。后者从 SMILES 本身完全看不出来，只能用 OCR 读出图上的标签
# 再跟结果比对。RapidOCR 是纯 CPU、可选依赖；没装/关闭就跳过，不影响识别。
# 服务器 2G 内存上默认关闭（IOSM_LABEL_OCR=0），本地默认开。
LABEL_OCR_ENABLED = os.environ.get('IOSM_LABEL_OCR', '1') != '0'
_ocr_engine = None
_ocr_lock = threading.Lock()
_ocr_failed = False


def _label_ocr(img):
    """读图里的文字标签，返回标签文本列表（已过滤成已知缩写）。失败返回 []。"""
    global _ocr_engine, _ocr_failed
    if not LABEL_OCR_ENABLED or _ocr_failed:
        return []
    try:
        with _ocr_lock:
            if _ocr_engine is None:
                from rapidocr_onnxruntime import RapidOCR
                # 关掉方向分类（结构式不会倒着拍，省一次推理）；线程限 2：
                # 默认 -1 会吃满所有核，和 TF 推理抢 CPU（实测 1.2s → 0.25s）
                _ocr_engine = RapidOCR(use_cls=False, intra_op_num_threads=2,
                                       inter_op_num_threads=1)
        arr = np.asarray(img.convert('RGB'))
        # 大图先缩到 1200：OCR 的检测模型本来就会把最小边放大到 736，
        # 2000px 的原图直接喂进去要 1.5s+；缩到 1200 后标签依然清楚（实测）。
        if max(arr.shape[:2]) > 1200:
            scale = 1200.0 / max(arr.shape[:2])
            small = img.convert('RGB').resize(
                (max(1, int(img.width * scale)), max(1, int(img.height * scale))))
            arr = np.asarray(small)
        with _ocr_lock:
            res, _ = _ocr_engine(arr)
        out = []
        for item in (res or []):
            try:
                text = str(item[1]).strip()
            except Exception:
                continue
            key = chem_validate.canon_label(text)
            if key:
                out.append(key)
        return out
    except Exception as e:
        # 只失败一次：OCR 依赖有问题时不要每张图都重试、拖慢识别
        _ocr_failed = True
        print(f'[app] 标签 OCR 不可用（{e}），之后跳过；识别不受影响。')
        return []


# ---- 统一控制台编码修复：任何语言区域 / 代码页下中文都能正常显示，且不因编码问题崩溃 ----
if sys.platform == 'win32' and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
        sys.stderr.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    except Exception:
        pass

# RDKit 的解析告警对用户是噪音，静音
RDLogger.DisableLog('rdApp.*')

# fast loader（本目录内模块）。顶层只 import 标准库、不触发 TF/模型加载，
# 真正的模型加载延迟到 _load_decimer() 的预热线程里。
import decimer_loader
# 化学合理性与保守修复。只依赖 rdkit，同样不碰 TF。
import chem_validate
# 桌面端共享状态（stdlib；浏览器/云端模式下为空壳，不影响启动）
import desktop_bridge
import desktop_settings

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根（含 test_images/）

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 20 * 1024 * 1024  # 截图 + base64 膨胀，20MB 兜底

# ---- 版本号（根目录 VERSION 是唯一来源；读不到时回退）----
try:
    with open(os.path.join(PROJECT_ROOT, 'VERSION'), 'r', encoding='utf-8') as _vf:
        APP_VERSION = _vf.read().strip() or '1.3.0'
except OSError:
    APP_VERSION = '1.3.0'

# ---- 本地 / 服务器模式、来源校验与本地 token ----
# 本地单机（浏览器直接开 app.py、或桌面壳）：只绑 127.0.0.1，允许的 Host 只有回环地址。
# 服务器模式：显式设置 IOSM_PORT（Docker/云主机），允许的 Host 由 IOSM_ALLOWED_HOSTS 指定；
# 未配置时只放行回环 + IP 字面量（覆盖公网 IP 访问与 SSH 隧道），域名访问必须显式配置。
SERVER_MODE = bool(os.environ.get('IOSM_PORT', '').strip())
ALLOWED_HOSTS = [h.strip().lower() for h in os.environ.get('IOSM_ALLOWED_HOSTS', '').split(',') if h.strip()]
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
# 本地模式随机 token：只注入本机页面，所有状态变更请求和截图待取接口都必须带。
# 云端不启用（仍走原有口令 / OPEN 模式），避免破坏已有部署。
LOCAL_TOKEN = '' if SERVER_MODE else secrets.token_urlsafe(32)
LOCAL_TOKEN_HEADER = 'X-IOSM-Token'
# 识别图上限：原始字节 & 解码后像素数（防压缩炸弹 / 2G 云主机被拖死）
MAX_IMAGE_BYTES = max(1, int(os.environ.get('IOSM_MAX_IMAGE_MB', '12') or 12)) * 1024 * 1024
MAX_IMAGE_PIXELS = max(1_000_000, int(os.environ.get('IOSM_MAX_IMAGE_PIXELS', '40000000') or 40000000))
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
# 重导出端点并发上限（PNG / SVG / CDXML / 性质），公开模式像素上限更低
_EXPORT_CONCURRENCY = max(1, int(os.environ.get('IOSM_EXPORT_CONCURRENCY', '2') or 2))
_EXPORT_WAIT = float(os.environ.get('IOSM_EXPORT_WAIT', '5') or 5)
_EXPORT_SEM = threading.Semaphore(_EXPORT_CONCURRENCY)
PUBLIC_MAX_PX = max(800, int(os.environ.get('IOSM_PUBLIC_MAX_PX', '3000') or 3000))


def _is_ip_literal(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _hostname_from_header():
    """Host 头里的主机名（小写，去掉 IPv6 方括号）。非法/缺失返回空串。"""
    raw = (request.headers.get('Host') or '').strip()
    if not raw or '@' in raw or any(c in raw for c in ' \t\r\n/\\'):
        return ''
    try:
        parsed = urlsplit('//' + raw)
        host = (parsed.hostname or '').strip().lower().rstrip('.')
    except ValueError:
        return ''
    return host


def _host_ok():
    """防 DNS rebinding：只接受本机回环 / 配置过的服务器 Host。"""
    host = _hostname_from_header()
    if not host:
        return False
    if SERVER_MODE:
        if host in ALLOWED_HOSTS:
            return True
        if ALLOWED_HOSTS:
            return False
        return host in LOOPBACK_HOSTS or _is_ip_literal(host)
    # 本地模式：额外拒绝代理改写的 Host 头
    if request.headers.get('X-Forwarded-Host'):
        return False
    return host in LOOPBACK_HOSTS


def _origin_ok():
    """状态变更请求的浏览器来源校验：同源或非浏览器（curl/桌面壳无 Origin）。"""
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return True
    host = (request.headers.get('Host') or '').strip().lower()
    origin = (request.headers.get('Origin') or '').strip()
    if origin:
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return False
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return False
        return parsed.netloc.lower() == host
    # Origin 缺失（部分同源 GET/旧浏览器/命令行）：用 Fetch Metadata 兜底；
    # 两者都没有时放行，本地仍有 token，云端仍有口令/限流。
    site = (request.headers.get('Sec-Fetch-Site') or '').strip().lower()
    return not site or site in ('same-origin', 'none')


def _requires_local_token():
    if SERVER_MODE:
        return False
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        return True
    # 截图待取接口是本地敏感数据，GET 也必须带 token，避免被别的本地页面抢先取走
    return request.path == '/api/desktop/pending'


def _local_token_ok():
    if SERVER_MODE:
        return True
    supplied = (request.headers.get(LOCAL_TOKEN_HEADER) or '').strip()
    return bool(LOCAL_TOKEN) and secrets.compare_digest(supplied, LOCAL_TOKEN)


def _local_request_ok():
    """真正的本机桌面请求：回环来源、无代理头、本地模式、Host/Origin/token 全过。"""
    if SERVER_MODE:
        return False
    remote = (request.remote_addr or '').strip()
    if remote not in ('127.0.0.1', '::1', '::ffff:127.0.0.1'):
        return False
    if request.headers.get('X-Forwarded-For') or request.headers.get('X-Real-IP'):
        return False
    if not _host_ok():
        return False
    if _requires_local_token() and not _local_token_ok():
        return False
    return True


# ---- 访问口令 / 公开模式 ----
# 默认要口令（ACCESS_TOKEN 非空时）。服务器上如果要「所有人直接能开」：
#   docker-compose.yml 里加 IOSM_OPEN: "1"（不改 .env，口令留着备用，随时能关掉公开模式）
# 公开模式下不校验口令，但**必须**保留限流与串行推理：这台机器只有 2 核，
# 被人刷几十张就会把整机拖死（2026-11-18 已经因为内存把整机搞挂过一次）。
ACCESS_TOKEN = os.environ.get('IOSM_TOKEN', '').strip()
OPEN_MODE = os.environ.get('IOSM_OPEN', '0') == '1'
_AUTH_COOKIE = 'iosm_key'

# 每个 IP 的滑动窗口限流 + 全局只允许一张图在算
_RATE_MAX = int(os.environ.get('IOSM_RATE_MAX', '40'))       # 窗口内最多几张
_RATE_WINDOW = float(os.environ.get('IOSM_RATE_WINDOW', '600'))  # 窗口长度（秒）
_INFER_WAIT = float(os.environ.get('IOSM_INFER_WAIT', '45'))     # 排队最多等多久
_infer_lock = threading.Semaphore(1)
_rate_hits = {}
_rate_guard_lock = threading.Lock()


def _trusted_proxy(remote):
    """只有直连方是回环/私网（本机 Caddy、容器网络）时才信任 X-Forwarded-For。"""
    remote = (remote or '').strip()
    if remote in ('127.0.0.1', '::1', '::ffff:127.0.0.1'):
        return True
    try:
        ip = ipaddress.ip_address(remote)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _client_ip():
    # Caddy 反代会把真实来源放在 X-Forwarded-For，取第一个。**仅当直连方是可信代理**
    # 时采用；公网客户端自己伪造的 XFF 一律忽略，避免绕过限流。
    remote = request.remote_addr or '?'
    fwd = request.headers.get('X-Forwarded-For', '')
    if fwd and _trusted_proxy(remote):
        return fwd.split(',')[0].strip() or remote
    return remote


def _rate_guard():
    """公开模式下的限流。超限返回 429 响应，未超限返回 None。"""
    if not OPEN_MODE:
        return None
    ip = _client_ip()
    now = time.time()
    with _rate_guard_lock:
        hits = [t for t in _rate_hits.get(ip, []) if now - t < _RATE_WINDOW]
        if len(hits) >= _RATE_MAX:
            _rate_hits[ip] = hits
            return jsonify({'status': 'error',
                            'message': '你这一段时间请求得太多了（限 %d 次 / %d 分钟），'
                                       '过一会儿再试。' % (_RATE_MAX, int(_RATE_WINDOW // 60))}), 429
        hits.append(now)
        _rate_hits[ip] = hits
        # 顺手清理长期不活跃的 IP，避免字典无限增长
        if len(_rate_hits) > 2000:
            for k in [k for k, v in _rate_hits.items() if not v or now - v[-1] > _RATE_WINDOW]:
                _rate_hits.pop(k, None)
    return None


def _forbidden(message='请求来源不被允许。'):
    return (message + '\n', 403, {'Content-Type': 'text/plain; charset=utf-8'})


@app.before_request
def _guard_request():
    """第一道闸：Host 白名单 → Origin/Fetch-Metadata → 本地 token 或云端口令。

    Host/Origin 校验独立于口令：本地默认无口令，但恶意网页仍可通过 DNS rebinding
    访问 127.0.0.1；云端公开模式同样需要挡住跨站请求。
    """
    if not _host_ok():
        return _forbidden('不允许的访问地址（Host 校验失败）。')
    if not _origin_ok():
        return _forbidden('不允许的跨站请求来源（Origin 校验失败）。')
    if not SERVER_MODE:
        if _requires_local_token() and not _local_token_ok():
            return _forbidden('需要有效的本地访问令牌，请刷新本机页面后重试。')
        return None
    if OPEN_MODE:
        return None
    if not ACCESS_TOKEN:
        return None
    # 静态资源必须放行，否则页面自己都加载不出来（口令在 HTML 里也没意义）
    if request.path.startswith('/static/'):
        return None
    # 状态探针放行：容器 healthcheck 和监控都打这个接口，它只回引擎状态、
    # 不含任何用户数据；拦掉它会让容器永远 unhealthy。
    if request.path == '/api/status':
        return None
    supplied = request.cookies.get(_AUTH_COOKIE) or ''
    if supplied and secrets.compare_digest(str(supplied), ACCESS_TOKEN):
        return None
    supplied = str(request.args.get('k') or '')
    if supplied and secrets.compare_digest(supplied, ACCESS_TOKEN):
        resp = redirect(request.path)
        resp.set_cookie(_AUTH_COOKIE, ACCESS_TOKEN, max_age=30 * 24 * 3600,
                        httponly=True, samesite='Lax', secure=request.is_secure)
        return resp
    return ('需要访问口令：请在地址后面加 ?k=你的口令。', 403,
            {'Content-Type': 'text/plain; charset=utf-8'})


@app.after_request
def _add_security_headers(resp):
    """低成本安全响应头。完整 CSP 暂缓：index.html 有内联脚本、Ketcher 需要
    WASM 与 module worker，需单独测试 nonce/hash 后再上。"""
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Content-Security-Policy', "frame-ancestors 'none'")
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'no-referrer')
    resp.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    return resp

# ---- DECIMER 懒加载状态机 ----
# 'unloaded' -> 'loading' -> 'ready' / 'failed'；/api/status 轮询此状态给前端徽章
_decimer_lock = threading.Lock()
_decimer_state = 'unloaded'
_predictor = None  # decimer_loader.DecimerEngine（fast 路径）或 _LegacyPredictor（降级路径）


class _LegacyPredictor:
    """降级适配层：把原厂 DECIMER.predict_SMILES 包成与 DecimerEngine 相同的 predict 接口。"""

    def __init__(self, predict_fn):
        self._fn = predict_fn
        self.handdrawn = None      # 原厂路径自己会选模型，这里只是占位

    def predict(self, image_array, confidence: bool = False, hand_drawn: bool = False):
        # 原厂 predict_SMILES 支持 hand_drawn=True（同一个 tokenizer，换 SavedModel）
        return self._fn(image_array, confidence=confidence, hand_drawn=hand_drawn)


# HandDrawn 第二模型开关（kill switch）。**默认关闭**，这是实测结论不是保守：
# 在 16 个缩写基团案例上，主模型 exact 7/16，HandDrawn 5/16，且它会新增错误
# （CF3→C([B])(F)F、CO2Me→C[13C](=O)、OBn→O[Ga]=O），净负分；只在 NO2 上救回一例。
# 它的设计目标是**手绘/拍照**，不是干净的电脑绘图——本应用的主要输入正好是后者。
# 想试自己的手绘图：设 IOSM_HANDDRAWN=1（只在主模型没把握的阶段 C 参与）。
USE_HANDDRAWN = os.environ.get('IOSM_HANDDRAWN', '0') != '0'


# ---- 可选的 MolScribe 第二引擎（PyTorch，CPU 或 GPU，独立 venv，常驻子进程）----
# 为什么用子进程而不是 import：MolScribe 要 torch + 一堆 2023 年的旧依赖，
# 和应用 venv 的 TF 2.18 是两套世界；它只通过「stdin/stdout 一行一个 JSON」
# 通信（和 dsh-chem 桥同一思路），进程边界让两边互不影响。
# 没有 trial 环境 / 没下权重时自动不可用，识别退回 DECIMER，不报错。
MOS_ENABLED = os.environ.get('IOSM_MOS', '1') != '0'
MOS_HOME = os.environ.get('IOSM_MOLSCRIBE_HOME') or os.path.join(PROJECT_ROOT, 'molscribe_trial')
MOS_CKPT = os.environ.get('IOSM_MOLSCRIBE_CKPT') or os.path.join(MOS_HOME, 'swin_base_char_aux_1m.pth')
MOS_PY = os.environ.get('IOSM_MOLSCRIBE_PY') or os.path.join(
    MOS_HOME, 'venv', *(['Scripts', 'python.exe'] if sys.platform == 'win32' else ['bin', 'python']))
MOS_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'molscribe_worker.py')
MOS_TIMEOUT = float(os.environ.get('IOSM_MOS_TIMEOUT', '20'))


class _MosWorker:
    """MolScribe 常驻 worker 的管理器（启动/请求/状态）。

    模型加载 3 秒 + 首次推理预热约 12 秒（CPU 更慢），所以必须常驻、且启动放在后台；
    启动期间识别走 DECIMER（并显式告诉前端"第二引擎启动中"），绝不静默假装
    双模型已经生效。
    """

    def __init__(self):
        self.state = 'idle' if (MOS_ENABLED and self.can_start()) else 'off'
        self.proc = None
        self._lines = queue.Queue()
        self._pending = {}
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._next_id = 0
        self._err = ''
        self.restart_count = 0
        self.device = ''

    def can_start(self):
        return (MOS_ENABLED and os.path.isfile(MOS_PY) and os.path.isfile(MOS_CKPT)
                and os.path.isfile(MOS_WORKER))

    def available(self):
        return self.state == 'ready'

    def start_async(self):
        if self.state in ('starting', 'ready') or not self.can_start():
            return
        self.state = 'starting'
        self._err = ''
        threading.Thread(target=self._boot, daemon=True, name='mos-boot').start()

    def restart_async(self, reason=''):
        """结束当前 worker 并在后台重启（超时/进程异常时调用）。

        只杀进程而不重启会让第二引擎永久卡在“已就绪但永远超时”的假状态，
        所以这里把进程清理和新一轮预热带放在同一个入口里。
        """
        if not self.can_start():
            self.state = 'off'
            return False
        with self._lock:
            old = self.proc
            self.proc = None
            pending = list(self._pending.values())
            self._pending.clear()
            self.state = 'starting'
            self._err = ''
        for q in pending:
            q.put(None)
        self._stop_proc(old)
        self.restart_count += 1
        print(f'[app] MolScribe worker 重启（{reason}）', flush=True)
        threading.Thread(target=self._boot, daemon=True, name='mos-boot').start()
        return True

    def wait_ready(self, timeout=200):
        """等待 worker 就绪；失败/未启用时返回 False。供批量脚本恢复超时后使用。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.state == 'ready':
                return True
            if self.state in ('off', 'failed'):
                return False
            time.sleep(0.2)
        return False

    @staticmethod
    def _stop_proc(proc):
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        pass
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except Exception:
                pass

    def _boot(self):
        proc = None
        try:
            cmd = [MOS_PY, MOS_WORKER, '--home', MOS_HOME, '--ckpt', MOS_CKPT,
                   '--warmup', os.path.join(PROJECT_ROOT, 'test_images', 'pyridine.png')]
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, cwd=MOS_HOME,
                                    creationflags=flags)
            with self._lock:
                self.proc = proc
            threading.Thread(target=self._read_loop, args=(proc,), daemon=True,
                             name='mos-read').start()
            t0 = time.time()
            while time.time() - t0 < 180:
                if proc.poll() is not None:
                    self._err = 'worker 退出（code %s）' % proc.returncode
                    break
                if self.state == 'ready':
                    break
                time.sleep(0.2)
            if self.proc is proc and self.state != 'ready':
                self.state = 'failed'
                print(f'[app] MolScribe worker 启动失败：{self._err or "超时"}（识别退回 DECIMER）')
            elif self.proc is proc:
                print(f'[app] MolScribe 第二引擎就绪（{self.device or "CPU/GPU"}，{time.time()-t0:.0f}s）')
        except Exception as e:
            if self.proc is proc or self.proc is None:
                self.state = 'failed'
            self._err = str(e)
            print(f'[app] MolScribe worker 启动异常：{e}（识别退回 DECIMER）')

    def _read_loop(self, proc):
        try:
            stream = proc.stdout
            for raw in iter(stream.readline, b''):
                line = raw.decode('utf-8', 'replace').strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get('event') == 'ready':
                    with self._lock:
                        if self.proc is proc:
                            self.state = 'ready'
                            self.device = str(obj.get('device') or '')
                    continue
                with self._lock:
                    q = self._pending.pop(obj.get('id'), None)
                if q is not None:
                    q.put(obj)
        finally:
            with self._lock:
                current = self.proc is proc
                pending = []
                if current:
                    if self.state != 'failed':
                        self.state = 'failed'
                        self._err = 'worker 已退出'
                    pending = list(self._pending.values())
                    self._pending.clear()
            for q in pending:
                q.put(None)
            if current:
                print('[app] MolScribe worker 已退出（识别退回 DECIMER）', flush=True)

    def shutdown(self):
        """应用退出时结束 worker（避免留下占用显存/CPU 的孤儿进程）。"""
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass

    def predict(self, img, timeout=None):
        """返回 {'smiles','confidence','atoms'} 或 None（不可用/超时/出错都返回 None）。"""
        if not self.available():
            return None
        try:
            buf = BytesIO()
            img.save(buf, format='PNG')
            b64 = base64.b64encode(buf.getvalue()).decode('ascii')
        except Exception:
            return None
        with self._req_lock:            # 单卡：请求串行
            with self._lock:
                self._next_id += 1
                rid = self._next_id
                q = queue.Queue()
                self._pending[rid] = q
            proc = self.proc
            try:
                if proc is None or proc.poll() is not None:
                    raise RuntimeError('worker 不在运行')
                proc.stdin.write((json.dumps({'id': rid, 'png_b64': b64}) + '\n')
                                 .encode('utf-8'))
                proc.stdin.flush()
            except Exception as e:
                with self._lock:
                    self._pending.pop(rid, None)
                print(f'[app] MolScribe 请求写入失败：{e}，重启 worker', flush=True)
                self.restart_async('请求写入失败')
                return None
            try:
                resp = q.get(timeout=timeout or MOS_TIMEOUT)
            except queue.Empty:
                with self._lock:
                    self._pending.pop(rid, None)
                print('[app] MolScribe 请求超时，重启 worker（不影响 DECIMER 结果）', flush=True)
                self.restart_async('请求超时')
                return None
        if not isinstance(resp, dict):
            return None
        if resp.get('status') != 'ok' or not resp.get('smiles'):
            print(f'[app] MolScribe 返回失败：{resp.get("message", "")[:200]}')
            return None
        return resp


_MOS = _MosWorker()
import atexit as _atexit
_atexit.register(_MOS.shutdown)


def _warmup_array():
    """预热/冒烟用的固定输入：内置吡啶测试图（PIL 读，支持 Unicode 路径）。"""
    path = os.path.join(PROJECT_ROOT, 'test_images', 'pyridine.png')
    try:
        return np.asarray(Image.open(path).convert('RGB'))
    except Exception:
        return np.full((512, 512, 3), 255, dtype=np.uint8)   # 测试图缺失兜底


def _load_handdrawn_async(engine):
    """主模型就绪后再后台补加载 HandDrawn 第二模型。

    为什么要异步：两个模型一起 load 实测 66 秒（主模型单独 32 秒），
    这 30 多秒会直接变成用户看到"引擎预热中"的时间。主模型就绪即开用，
    第二模型晚到一会儿只影响"难图多一票"，不影响任何已能做的识别。
    """
    try:
        t0 = time.time()
        hd = decimer_loader.load_handdrawn_model()
        engine.attach_handdrawn(hd)
        engine.predict(_warmup_array(), hand_drawn=True)   # 预热，别让第一个难图等冷启动
        print(f'[app] HandDrawn 第二模型就绪（{time.time() - t0:.0f} 秒），'
              f'难图会多一票独立结果。')
    except Exception as e:
        print(f'[app] HandDrawn 第二模型不可用（{e}），难图只用主模型集成。')


def _warmup(predictor):
    """两次真实推理：第 1 次承担 SavedModel 首次图执行/内存分配冷启动，
    第 2 次验证稳态。预热完成后徽章才变绿，保证"变绿即可秒级识别"的真实语义。"""
    arr = _warmup_array()
    t0 = time.time()
    predictor.predict(arr)
    t1 = time.time()
    predictor.predict(arr)
    t2 = time.time()
    # 并发突发：让多线程下的首次内存分配发生在这里，而不是第一个真实请求。
    # 顺带把 Keras backend 的惰性初始化做完——那是唯一的并发竞态面，
    # 必须在单线程阶段先热透（这也是"先串行预热再开并发"顺序不能动的原因）。
    burst = min(_WORKERS, 4)
    if PARALLEL:
        try:
            ex = _get_executor()
            list(ex.map(lambda _: predictor.predict(arr), range(burst)))
        except Exception as e:
            print(f'[app] 并发预热失败（不影响正确性）: {e}')
    t3 = time.time()
    print(f'[app] 预热推理完成：首次 {t1 - t0:.1f}s，稳态 {t2 - t1:.1f}s，'
          f'{burst} 路并发 {t3 - t2:.1f}s。')


def _load_decimer():
    """锁内加载识别引擎：优先 fast loader（单模型+向量化置信度，约快一半），
    任何异常自动降级回原厂完整加载路径（旧行为）。"""
    global _decimer_state, _predictor
    if _decimer_state == 'ready':
        return True, None
    with _decimer_lock:
        if _decimer_state == 'ready':
            return True, None
        _decimer_state = 'loading'
        print('[app] 正在加载识别引擎（首次约 20-60 秒，请稍候）…')
        t0 = time.time()
        try:
            try:
                engine = decimer_loader.load_engine()
                _warmup(engine)
                _predictor = engine
                print(f'[app] 识别引擎就绪（fast loader，总耗时 {time.time() - t0:.0f} 秒）。')
                if USE_HANDDRAWN:
                    # 主模型已可用 → 徽章变绿；第二模型在后台补，晚到只影响难图
                    threading.Thread(target=_load_handdrawn_async, args=(engine,),
                                     daemon=True).start()
            except Exception as e_fast:
                print(f'[app] fast loader 失败（{e_fast}），回退到完整 DECIMER 加载…')
                # 注意：PyPI 包名 decimer，但真实模块名是大写 DECIMER（Windows 上 import 区分大小写）
                # 原厂路径 load 时就把双模型都装进来，hand_drawn=True 直接可用
                from DECIMER import predict_SMILES as _p
                engine = _LegacyPredictor(_p)
                engine.has_handdrawn = USE_HANDDRAWN
                _warmup(engine)
                _predictor = engine
                print(f'[app] 识别引擎就绪（完整模式，总耗时 {time.time() - t0:.0f} 秒）。')
            _decimer_state = 'ready'  # 预热完成后才变绿
            return True, None
        except Exception as e:
            _decimer_state = 'failed'
            print(f'[app] 识别引擎加载失败: {e}')
            return False, str(e)


_weights_present_cache = None


def _weights_present():
    """权重是否已落盘。app 运行期间权重不会出现/消失，首算后缓存，
    避免前端每 2 秒轮询都触发 pystow import + 文件系统 glob。"""
    global _weights_present_cache
    if _weights_present_cache is None:
        try:
            import pystow
            from pathlib import Path
            base = Path(pystow.join('DECIMER-V2'))
            _weights_present_cache = any(base.glob('*/saved_model.pb'))
        except Exception:
            _weights_present_cache = False
    return _weights_present_cache


def _make_svg(mol, w=460, h=360):
    """RDKit 标准风格键线式 SVG。"""
    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    opts = d.drawOptions()
    opts.bondLineWidth = 2
    rdMolDraw2D.PrepareAndDrawMolecule(d, mol)
    d.FinishDrawing()
    return d.GetDrawingText()


# 期刊常见的图片宽度（mm）。ACS 单栏 82.6、双栏 177.8；再给一个 A4 正文宽度 160。
# 导出的 PNG 会按 dpi 换算出确切像素，并把 dpi 写进 PNG 的 pHYs 块——
# 这样直接插进 Word/PPT 时是按物理尺寸显示，而不是被 96dpi 撑成一页宽。
# 期刊常见的图片宽度（mm）。ACS 单栏 82.6、双栏 177.8。
# 导出的 PNG 按 dpi 换算出确切像素，并把 dpi 写进 PNG 的 pHYs 块——
# 这样插进 Word/PPT 时是按物理尺寸显示，而不是被当成 96dpi 撑成一页宽。
PNG_PRESETS = {
    'preview':   {'px_w': 1600, 'dpi': 96},     # 屏幕预览：按像素给
    'single300': {'w_mm': 82.6,  'dpi': 300},
    'single600': {'w_mm': 82.6,  'dpi': 600},
    'double300': {'w_mm': 177.8, 'dpi': 300},
    'double600': {'w_mm': 177.8, 'dpi': 600},
}
# 画布宽高比（与网页里的 SVG 一致），保证分子不被拉变形
PNG_ASPECT = 4.0 / 3.0


def _make_png(mol, px_w, px_h, dpi):
    """RDKit 直接渲染 PNG（走 Cairo，不经过浏览器），并把 dpi 写进元数据。"""
    d = rdMolDraw2D.MolDraw2DCairo(int(px_w), int(px_h))
    opts = d.drawOptions()
    opts.bondLineWidth = 2
    rdMolDraw2D.PrepareAndDrawMolecule(d, mol)
    d.FinishDrawing()
    raw = d.GetDrawingText()
    img = Image.open(BytesIO(raw)).convert('RGB')
    buf = BytesIO()
    # pillow 会写入 pHYs 块（单位像素/米），Word/WPS 都读这个值
    img.save(buf, format='PNG', dpi=(int(dpi), int(dpi)))
    return buf.getvalue()


def _mol_outputs(mol):
    return {
        'smiles': Chem.MolToSmiles(mol),
        'molfile': Chem.MolToMolBlock(mol),
        'svg': _make_svg(mol),
    }


# ---- CDXML：ChemDraw 的原生 XML 格式，双击就能在 ChemDraw 里继续编辑 ----
# 为什么要自己生成而不是让 ChemDraw 转：导出这条路上不该依赖本机装了 ChemDraw、
# 也不该在导出时被它的激活/更新弹窗卡住。生成结果用 ChemDraw 做一次往返校验
# （打开 cdxml -> 另存 mol -> 与 RDKit 规范化 SMILES 比对），见 scripts/verify_cdxml.py。
_CDXML_DEFAULT_BOND = 30.0      # CDXML 里的键长单位是 pt
_CDXML_MARGIN = 40.0
_CDXML_PAGE_W, _CDXML_PAGE_H = 540.0, 720.0


def _cdxml_bond_display(bond):
    """楔形键/虚楔键 -> CDXML 的 Display 值。"""
    d = bond.GetBondDir()
    if d == Chem.BondDir.BEGINWEDGE:
        return 'WedgeBegin'
    if d == Chem.BondDir.BEGINDASH:
        return 'WedgedHashBegin'
    return None


def mol_to_cdxml(mol, title='structure'):
    """RDKit 分子 -> CDXML 文本（ChemDraw 可直接打开、继续编辑）。

    只写必要属性：C 省略 Element（CDXML 默认碳）、杂原子写 Element + NumHydrogens、
    电荷/同位素按需写。芳环按 Kekulé 写（RDKit 默认就是 Kekulé）。
    """
    m = Chem.Mol(mol)
    if m.GetNumConformers() == 0:
        from rdkit.Chem import AllChem
        AllChem.Compute2DCoords(m)
    # 有手性中心但没有任何楔形键时，CDXML 里会丢立体信息（实测：丙氨酸的 @ 消失）。
    # 让 RDKit 按 2D 坐标反推楔形/虚楔——与它写 molblock 时做的是同一件事。
    # 注意判据是"有没有楔形键"而不是"有没有坐标"：前端从画板送来的 molfile
    # 自带楔形键，那种情况必须原样保留，不能重新推。
    has_stereo = any(a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for a in m.GetAtoms())
    has_wedge = any(b.GetBondDir() in (Chem.BondDir.BEGINWEDGE, Chem.BondDir.BEGINDASH)
                    for b in m.GetBonds())
    if has_stereo and not has_wedge:
        try:
            Chem.AssignStereochemistry(m, cleanIt=True, force=True)
            Chem.WedgeMolBonds(m, m.GetConformer())
        except Exception:
            pass
    conf = m.GetConformer()

    # RDKit 的 2D 坐标单位是"键长"（约 1.5 Å 记作 1），先量出中位键长再换算成 pt
    lens = []
    for b in m.GetBonds():
        p1 = conf.GetAtomPosition(b.GetBeginAtomIdx())
        p2 = conf.GetAtomPosition(b.GetEndAtomIdx())
        d = math.hypot(p1.x - p2.x, p1.y - p2.y)
        if d > 1e-6:
            lens.append(d)
    unit = sorted(lens)[len(lens) // 2] if lens else 1.5
    scale = _CDXML_DEFAULT_BOND / unit

    xs = [conf.GetAtomPosition(i).x for i in range(m.GetNumAtoms())]
    ys = [conf.GetAtomPosition(i).y for i in range(m.GetNumAtoms())]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    w = (maxx - minx) * scale
    h = (maxy - miny) * scale
    # 在 540x720 的页面里居中；CDXML 的 y 轴朝下，所以要翻转
    ox = (_CDXML_PAGE_W - w) / 2.0
    oy = (_CDXML_PAGE_H - h) / 2.0

    def px(i):
        return ox + (conf.GetAtomPosition(i).x - minx) * scale

    def py(i):
        return oy + (maxy - conf.GetAtomPosition(i).y) * scale

    def num(v):
        return ('%.2f' % v).rstrip('0').rstrip('.')

    # 芳香键必须换成 Kekulé 的单双键交替再写：CDXML 里没有"芳香键"这一说，
    # 把 AROMATIC 一律写成 Order="2" 会让苯环上六个键全是双键（非法 Kekulé），
    # ChemDraw 存回来的 mol 连 RDKit 都解析不了（实测踩过）。Kekulize 失败时
    # 才退回 CDXML 的 1.5 芳香键写法。
    aromatic_fallback = False
    try:
        Chem.Kekulize(m, clearAromaticFlags=True)
    except Exception:
        aromatic_fallback = True

    parts = []
    parts.append('<?xml version="1.0" encoding="UTF-8" ?>')
    parts.append('<!DOCTYPE CDXML SYSTEM "http://www.cambridgesoft.com/xml/cdxml.dtd" >')
    parts.append('<CDXML BondLength="%s" LabelFont="3" LabelSize="10" CaptionFont="3" '
                 'InterpretChemically="yes" Name="%s">'
                 % (num(_CDXML_DEFAULT_BOND), _xml_escape(title)))
    parts.append('<page id="1" BoundingBox="0 0 %s %s" Width="%s" Height="%s">'
                 % (num(_CDXML_PAGE_W), num(_CDXML_PAGE_H),
                    num(_CDXML_PAGE_W), num(_CDXML_PAGE_H)))
    parts.append('<fragment id="2">')

    for atoms in Chem.GetMolFrags(m):
        for idx in atoms:
            a = m.GetAtomWithIdx(idx)
            attrs = ['id="%d"' % (100 + idx), 'p="%s %s"' % (num(px(idx)), num(py(idx)))]
            sym = a.GetSymbol()
            if sym != 'C' or a.GetFormalCharge() or a.GetIsotope():
                attrs.append('Element="%d"' % a.GetAtomicNum())
                # 显式写氢数：不写的话 ChemDraw 会按价键自己补，羰基 O 可能被补成 OH
                attrs.append('NumHydrogens="%d"' % a.GetTotalNumHs())
            if a.GetFormalCharge():
                attrs.append('Charge="%d"' % a.GetFormalCharge())
            if a.GetIsotope():
                attrs.append('Isotope="%d"' % a.GetIsotope())
            parts.append('<n %s/>' % ' '.join(attrs))

    for b in m.GetBonds():
        attrs = ['id="%d"' % (200 + b.GetIdx()),
                 'B="%d"' % (100 + b.GetBeginAtomIdx()),
                 'E="%d"' % (100 + b.GetEndAtomIdx())]
        if b.GetBondType() == Chem.BondType.DOUBLE:
            attrs.append('Order="2"')
        elif b.GetBondType() == Chem.BondType.TRIPLE:
            attrs.append('Order="3"')
        elif b.GetBondType() == Chem.BondType.AROMATIC:
            # 只会在 Kekulize 失败时走到这里；CDXML 用 1.5 表示芳香键
            attrs.append('Order="1.5"' if aromatic_fallback else 'Order="1"')
        disp = _cdxml_bond_display(b)
        if disp:
            attrs.append('Display="%s"' % disp)
        parts.append('<b %s/>' % ' '.join(attrs))

    parts.append('</fragment></page></CDXML>')
    return '\n'.join(parts)


def _xml_escape(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


@app.route('/')
def index():
    """首页：本地模式把随机 token 注入 meta（页面所有 POST 都要带它）。"""
    try:
        with open(os.path.join(STATIC, 'index.html'), 'r', encoding='utf-8') as f:
            html = f.read()
        # 只替换 meta 中的占位符：全文替换会连页面脚本里的字面量守卫一起改掉，
        # 导致 localToken() 恒返回空、所有 POST 403（2026-12-28 实测踩坑）。
        placeholder = '<meta name="iosm-token" content="__IOSM_TOKEN__">'
        html = html.replace(placeholder, '<meta name="iosm-token" content="%s">' % LOCAL_TOKEN, 1)
        resp = Response(html, mimetype='text/html; charset=utf-8')
        resp.headers['Cache-Control'] = 'no-store'
        return resp
    except OSError:
        return send_from_directory(STATIC, 'index.html')


@app.route('/api/status')
def api_status():
    # 顺带把 MolScribe 第二引擎拉起来（模型加载 + 预热 ~15s，CPU 更慢，后台进行）。
    # 页面轮询 status 就能让它提前就绪，不占用户第一次识别的等待。
    _MOS.start_async()
    return jsonify({'engine': _decimer_state,
                    'weights_present': _weights_present(),
                    # 第二引擎状态：off / idle / starting / ready / failed
                    'molscribe': _MOS.state,
                    'molscribe_device': getattr(_MOS, 'device', ''),
                    # 前端据此隐藏「用 ChemDraw 打开」——那是 Windows + 本机装 ChemDraw 才有的能力
                    'platform': sys.platform,
                    'windows': sys.platform == 'win32',
                    'workers': _WORKERS,
                    'variants': len(VARIANTS),
                    'version': APP_VERSION})


@app.route('/autotest_image')
def autotest_image():
    """仅供前端 #autotest 自测流程使用：返回内置吡啶测试图（项目根 test_images/）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return send_from_directory(os.path.join(root, 'test_images'), 'pyridine.png')


class BlankImageError(Exception):
    """图里几乎没有线条（全白/纯色截图）。"""


# 底图长边上限。DECIMER 的 decode_image 对 ≥512px 的图**不做下采样**，
# 之后又按 1.2×max(边长) 做白色方形 padding，再 PNG 编码往返一次；
# 2500px 的图光预处理就要 0.43 秒，先缩到 ≤1600 再进去只要 0.15 秒。
# 设 0 可整体关闭（用于基准脚本同一次运行内对比新老路径）。
MAX_INPUT_SIDE = int(os.environ.get('IOSM_MAX_INPUT_SIDE', '1600'))

# 整图近似单色（灰度标准差低于此值）→ 判定为空图。
# 判据刻意用**绝对像素数 / 标准差**而不是"暗像素占全图的比例"：
# 论文整页截图里分子可能只占几个百分点，用比例会把「截图没裁干净」这种
# 本工具最该处理的输入直接拒掉（而 _variant_ink 正是为它准备的）。
MIN_INK_PIXELS = 30     # 400px 缩略图上的暗像素数下限（真结构至少几百）
FLAT_STD = 4.0          # 灰度标准差下限：纯色/渐变底


def _prepare_base(img):
    """所有变体共用的底图：过大先降采样、深色底反相、拦截空图。

    只做一次（而不是每个变体各做一次）——保证所有变体看到的是同一张图，
    否则择优时的「一致」就没有可比性。
    """
    if MAX_INPUT_SIDE > 0 and max(img.size) > MAX_INPUT_SIDE:
        s = MAX_INPUT_SIDE / float(max(img.size))
        img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))),
                         Image.LANCZOS)

    # 用缩略图判断，比在全尺寸上算快一个量级
    thumb = img.copy()
    thumb.thumbnail((400, 400))
    g = np.asarray(thumb.convert('L'))
    if g.size == 0:
        raise BlankImageError('图片是空的，请重新截图。')

    ink = g < 200
    # 深色底/负片：线条是亮的。与其报错，不如自适应反相——深色主题的
    # 绘图软件截图也能直接用。（不反相的话 DECIMER 内部会把整幅映射成纯白，
    # 最后抛出一句用户看不懂的"所有识别变体均失败"。）
    if float(ink.mean()) > 0.85:
        img = ImageOps.invert(img.convert('RGB'))
        g = 255 - g
        ink = g < 200

    if float(g.std()) < FLAT_STD or int(ink.sum()) < MIN_INK_PIXELS:
        raise BlankImageError('这张图里没有可识别的线条（几乎是纯色）。'
                              '请确认截图内容，或重新截取结构式部分。')
    return img


def _variant_original(img):
    """变体 A：原图（走 DECIMER 标准预处理管线）。"""
    return np.asarray(img)


def _variant_otsu(img):
    """变体 B：Otsu 二值化——纯黑白线条，去压缩伪影/灰底/抗锯齿噪声。"""
    arr = np.asarray(img.convert('L'))
    _, bw = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return np.stack([bw, bw, bw], axis=-1)


def _variant_sharpen(img):
    """变体 C：小图 2x LANCZOS 放大 + 锐化；大图只锐化不放大。"""
    work = img
    if max(img.size) < 600:
        work = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)
    work = work.filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=2))
    return np.asarray(work)


def _variant_ink(img):
    """只保留分子本体（含紧邻的原子标签），剔除图注文字 / 图框 / 坐标轴。

    论文截图最常见的脏点就是结构旁边混进了图注和图框，而 DECIMER 自带的
    delete_empty_borders 只能裁掉"整行整列全白"，对这些无能为力。

    判据用**像素级邻近**而不是 bbox 相交：图框的 bbox 覆盖整幅图，用 bbox 相交
    会把图框也算成"贴着分子"而保留下来；膨胀主成分后取交集才能真正把
    "贴着但不属于分子"的东西甩掉，同时保留 OMe / Boc 这类与分子相邻、
    但本身是独立连通域的文字标签（它们丢了才是最糟的）。
    """
    g = np.asarray(img.convert('L'))
    _, ink = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    if n <= 2:
        return np.asarray(img)
    main = 1 + int(np.argmax(stats[1:, 4]))
    H, W = ink.shape
    k = max(5, min(15, int(0.02 * max(W, H))))
    near = cv2.dilate((labels == main).astype(np.uint8), np.ones((k, k), np.uint8)) > 0
    keep = (labels == main)
    for i in range(1, n):
        if i == main or stats[i, 4] < 4:      # 面积 <4 像素当噪点
            continue
        comp = (labels == i)
        if (comp & near).any():
            keep |= comp
    ys, xs = np.nonzero(keep)
    if ys.size == 0:
        return np.asarray(img)
    m = max(4, int(0.01 * max(W, H)))
    out = np.asarray(img)[max(0, ys.min() - m):min(H, ys.max() + 1 + m),
                          max(0, xs.min() - m):min(W, xs.max() + 1 + m)]
    return out if out.size else np.asarray(img)


def _variant_close(img):
    """形态学闭运算：接上因低分辨率/抗锯齿而断开的键线。"""
    g = np.asarray(img.convert('L'))
    _, ink = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8), iterations=1)
    bw = 255 - ink
    return np.stack([bw, bw, bw], axis=-1)


def _variant_adaptive(img):
    """高斯自适应阈值：应对截图里不均匀的底色/阴影与 JPEG 块效应。"""
    g = np.asarray(img.convert('L'))
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                               cv2.THRESH_BINARY, 31, 10)
    return np.stack([bw, bw, bw], axis=-1)


def _variant_clahe(img):
    """CLAHE 局部对比度增强：救浅色/发灰的键线。"""
    g = np.asarray(img.convert('L'))
    cl = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(g)
    return np.stack([cl, cl, cl], axis=-1)


def _variant_up2(img):
    """2x LANCZOS 放大 + 轻锐化，让线宽在模型输入的 512 分辨率下更接近训练分布。

    只对长边 ≤800 的小图启用：大图放大到 3000+ 会让 DECIMER 内部的
    PNG 编码/解码往返成本翻好几倍，而信息量为零（模型输入恒为 512×512）。
    返回 None 表示"这个案例跳过本变体"。
    """
    if max(img.size) > 800:
        return None
    work = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)
    work = work.filter(ImageFilter.UnsharpMask(radius=2, percent=100, threshold=3))
    return np.asarray(work)


# 预处理变体。**顺序有语义**，不要随意调整：
#   第 1 个 original —— 阶段 A 的高置信短路只看它
#   第 2 个 otsu     —— 阶段 B 的"双变体一致"看前两个
# 其余变体只在阶段 C（模型没把握的难图）才真正参与择优，所以多加几个
# 对简单图的开销为零，对难图则是"多花时间换准确率"——正是想要的方向。
VARIANTS = [('original', _variant_original),
            ('otsu',     _variant_otsu),
            ('ink',      _variant_ink),
            ('sharpen',  _variant_sharpen),
            ('close',    _variant_close),
            ('adaptive', _variant_adaptive),
            ('clahe',    _variant_clahe),
            ('up2',      _variant_up2)]

# 变体数量上限（低配机器的省时开关）。只截尾、不动前两个——阶段 A/B 依赖它们的顺序。
# 云服务器 2 核上跑满 8 个变体太慢，用 IOSM_VARIANT_LIMIT=4 只跑前四个。
# 代价是难图的候选变少；改这个值必须跑 benchmark --diff 看准确率，别凭感觉设。
_VARIANT_LIMIT = int(os.environ.get('IOSM_VARIANT_LIMIT', '0') or 0)
if _VARIANT_LIMIT >= 2:
    VARIANTS = VARIANTS[:_VARIANT_LIMIT]

# 阶段 C 的总等待预算（秒）。个别变体在简单小分子上会**退化成长串乱码**
# （实测 EtZnBr 的 ink 变体输出了 301 个 token 的 CC#CC#…，单次推理 24 秒），
# 把 1.5 秒的图硬拖到 30 秒。超预算的变体不参与择优——它们本来也基本是
# 要被 pick_best 淘汰的垃圾结果。0 = 不限（回滚到旧行为）。
STAGE_C_WAIT = float(os.environ.get('IOSM_STAGE_C_WAIT', '8') or 0)

# 阶段 A/B 的等待上限（秒）。退化图（论文 caption/paper、带图框）上 **original
# 变体本身**也可能输出 300+ token 的乱码，单次 30–40 秒（实测）。不设上限的话，
# 一张坏图会把请求拖死，并且它占着全局线程池的 worker，**后续请求也要排队**。
# 0 = 不限（回滚到旧行为）。
STAGE_A_WAIT = float(os.environ.get('IOSM_STAGE_A_WAIT', '12') or 0)
STAGE_B_WAIT = float(os.environ.get('IOSM_STAGE_B_WAIT', '8') or 0)

# 整个识别的总预算（秒）。上面三个阶段各有上限，但**加起来**仍可能到 28 秒
# （实测一张 caption 图正好 12+8+8=28s）。给一个总预算后，各阶段等待都取
# min(自己的上限, 剩余预算)，最坏情况下总耗时也不超过这个数。正常图 1–5 秒，
# 不受影响；0 = 不限。
RECOG_BUDGET = float(os.environ.get('IOSM_RECOG_BUDGET', '15') or 0)

# 单个变体输出的 token 数上限：超过就认为它退化成长串乱码，不参与择优。
# 正常单分子一般 <60 token；200 是"肯定不正常"的安全线。
MAX_OUTPUT_TOKENS = int(os.environ.get('IOSM_MAX_OUT_TOKENS', '200') or 0)

# 高置信短路阈值：original 变体结果同时满足（RDKit 可解析 + 置信度达标 +
# token 数达标 + 单片段）时直接返回，不再等其余变体。置为 1.01 可整体关闭
# 短路（kill switch）。token 数下限防止"单字符退化输出"假阳性；
# 含 "." 的盐/多片段一律走完整集成确认。
#
# 实测提醒：模型置信度**校准很差**——输出完全乱码时也有 ~0.92，把 tBu 读成碘
# 时是 0.859。所以这个短路只当"省时间"用，真正的可信度信号是「多变体一致性」
# （见 _agree_pair）。不要试图靠调这个阈值来提高准确率。
CONF_SHORTCUT = 0.97
MIN_TOKENS = 5

# 并行开关（kill switch）。PARALLEL=0 退回逐个串行；FAST_AGREE=0 只关分级返回、
# 保留并行。两个开关可独立回滚，不必恢复整个文件。
PARALLEL = os.environ.get('IOSM_PARALLEL', '1') != '0'
FAST_AGREE = os.environ.get('IOSM_FAST_AGREE', '1') != '0'

# 并发度：实测 8 核机上 3 并发约 1.9-2.0x（单次推理已经吃掉大部分可用并行度），
# 再往上收益递减。但**低核机器上并发是负收益**：2 核跑 3 路只会互相抢线程。
# 所以默认按核数折半：2 核→1（串行，让 TF 独占两核）、4 核→2、8 核→4。
# IOSM_WORKERS 可显式覆盖（服务器上先用 1 跑通，再试 2 对比）。
_WORKERS = int(os.environ.get('IOSM_WORKERS', '0') or 0)
if _WORKERS <= 0:
    _WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))
_WORKERS = min(_WORKERS, len(VARIANTS))
_executor = None
_executor_lock = threading.Lock()
_retired_executors = []   # 已脱离全局池、但旧任务仍在跑的线程池（批量收尾/等待用）


def _get_executor():
    """惰性创建共享线程池。

    刻意**每个请求复用同一个池**，绝不每请求新建：被提前返回丢弃的变体还会在
    池里跑完，如果每请求建池，这些"幽灵任务"会以独立线程的形式无限堆积。
    同理也绝不 shutdown()（会毁掉后续请求）也绝不 cancel()（跑起来的取消不掉）。
    """
    global _executor
    if _executor is None:
        with _executor_lock:
            if _executor is None:
                _executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=_WORKERS, thread_name_prefix='iosm')
    return _executor


def _reset_executor():
    """丢弃当前线程池、换一个新的。

    被超时放弃的变体线程**杀不掉**（Python 线程不能强制终止）。如果继续复用同一个
    全局池，这些"幽灵线程"会占着 worker，把后续请求也拖慢（实测：一张 caption 图
    之后，每一张都要多等 20 秒）。换池 + 旧池 shutdown(wait=False) 把幽灵线程隔离，
    后续请求立刻恢复；旧线程跑完自然结束。
    """
    global _executor
    old = None
    with _executor_lock:
        old, _executor = _executor, None
        if old is not None:
            _retired_executors.append(old)
    if old is not None:
        try:
            old.shutdown(wait=False)
        except Exception:
            pass


def _drain_executor():
    """批处理专用：等所有被放弃的变体线程跑完，再换一个干净线程池。

    服务模式下为了不让下一张图等幽灵线程，换池后直接开新池；但一张接一张的
    坏图会让旧池线程（TF 推理 + 各自线程池）持续叠加，最后把 CPU 吃满、所有
    变体都超时（实测 121 张的批处理到第 45 张后连续 77 张全失败）。批量脚本在
    每张图结束后调用本函数，把已脱离线程池和当前池都 join 完，避免叠罗汉；
    这会让批处理单张图更慢，但不再越跑越坏。仅批量脚本调用，HTTP 请求不调用。
    """
    global _executor
    with _executor_lock:
        olds = list(_retired_executors)
        _retired_executors.clear()
        if _executor is not None:
            olds.append(_executor)
            _executor = None
    for ex in olds:
        try:
            ex.shutdown(wait=True)
        except Exception:
            pass


def _plausible(rec):
    """这个变体的结果是否可信到能参与"一致即返回"。

    判据是 chem_validate 的**硬否决表**——刻意只有极少数规则。
    金属、碘/硼/硅、多片段、电荷这些在合成论文里全是正常现象
    （Bpin / TBS 醚 / 芳基碘 / 钠盐满地都是），判成"可疑"会精准摧毁
    最该赢的缩写基团场景。那些只做软扣分，不参与这里的门控。
    """
    if rec.get('degenerate'):
        return False
    if not rec.get('smiles') or rec.get('canonical') is None:
        return False
    if rec.get('n_tokens', 0) < MIN_TOKENS:
        return False
    return chem_validate.hard_reject(rec['smiles']) is None


def _handdrawn_ready():
    """HandDrawn 第二模型是否真的可用（开关打开 + 引擎里确实加载到了）。"""
    return bool(USE_HANDDRAWN and getattr(_predictor, 'has_handdrawn', False))


def _run_variant(img, name, make, hand_drawn=False):
    """单个变体的识别。**任何异常都在这里吞掉并返回 dict**，
    绝不让异常逃出 callable——否则 Future 里挂着异常，后面处理起来更绕。

    hand_drawn=True 时用 HandDrawn 第二模型跑同一个预处理结果（只换 SavedModel）。
    """
    rec = {'variant': name, 'smiles': '', 'canonical': None, 'confidence': 0.0,
           'n_tokens': 0, 'pre_ms': 0, 'infer_ms': 0, 'skipped': False,
           'hand_drawn': bool(hand_drawn)}
    try:
        t0 = time.time()
        arr = make(img)
        if arr is None:            # 变体自己声明"这张图我不适用"
            rec['skipped'] = True
            return rec
        t1 = time.time()
        smiles, conf_pairs = _predictor.predict(arr, confidence=True, hand_drawn=hand_drawn)
        t2 = time.time()
        confs = [c for _, c in conf_pairs] if conf_pairs else []
        smi = (smiles or '').strip()
        mol = Chem.MolFromSmiles(smi)
        rec.update(smiles=smi,
                   canonical=Chem.MolToSmiles(mol) if mol else None,
                   confidence=float(np.mean(confs)) if confs else 0.0,
                   n_tokens=len(confs),
                   pre_ms=round((t1 - t0) * 1000), infer_ms=round((t2 - t1) * 1000))
        # 超长输出 = 退化（实测 300+ token 的 CCCC… / CC#CC#…）。标出来供择优排除：
        # 这类结果偶尔能"解析成功"，但全是垃圾，不能让它参与中位数投票。
        if MAX_OUTPUT_TOKENS and rec['n_tokens'] > MAX_OUTPUT_TOKENS:
            rec['degenerate'] = True
            print(f'[app] 变体 {name} 输出 {rec["n_tokens"]} tokens，判为退化，跳过择优。')
    except Exception as e:
        rec['error'] = '%s: %s' % (type(e).__name__, e)
        print(f'[app] 变体 {name} 识别失败: {e}')
    return rec


def _finish(rec, t0, fast, consensus):
    rec['fast'] = fast
    rec['consensus'] = consensus
    rec['elapsed'] = round(time.time() - t0, 1)
    return rec


def _recognize_best(img):
    """多变体集成识别：每个预处理变体各跑一次（带 token 置信度），择优返回。

    提速靠**分级返回**（而非单纯堆并行）：
      A. original 高置信短路            -> 单变体耗时
      B. original + otsu 规范化结果一致 -> 约 1.6-2.0 秒
      C. 全部到齐后完整择优             -> 完整路径
    并行只是让"等"变便宜：变体同时在跑，所以走得越深，边际成本越低。

    阶段 C 的择优规则见 chem_validate.pick_best（medoid + 化学合理性）。

    关于 MIN_TOKENS：它只出现在阶段 A/B 的门控里，作用是挡住"单字符退化输出"
    被当成高置信结果直接返回。副作用是甲烷这类极小分子永远走不到快速路径，
    只是慢一点、不影响正确性，所以刻意不为它放宽。
    """
    t0 = time.time()
    img = _prepare_base(img)   # 可能抛 BlankImageError
    hard_deadline = (t0 + RECOG_BUDGET) if RECOG_BUDGET > 0 else None

    def _budget(cap):
        """本阶段最多等多久：cap 与总预算剩余取小；返回 None 表示不限。"""
        if hard_deadline is None:
            return cap if cap > 0 else None
        rem = hard_deadline - time.time()
        if rem <= 0:
            return 0
        return min(cap, rem) if cap > 0 else rem

    if not PARALLEL:
        # 串行分支也必须**分级**，不能先把 8 个变体全跑完再判断。
        # 否则 IOSM_PARALLEL=0 这个回滚开关就不是"退回旧行为"，
        # 而是"8 个变体串行"——紧急回滚时用户会以为工具坏了。
        runs = []
        for i, (n, f) in enumerate(VARIANTS):
            runs.append(_run_variant(img, n, f))
            if i == 0 and _fast_accept(runs[0]):
                print(f'[app] 高置信短路（串行）：置信度 {runs[0]["confidence"]:.3f}')
                return _finish(runs[0], t0, True, None)
            if (i == 1 and FAST_AGREE and _agree(runs[0], runs[1])
                    and '.' not in runs[0]['smiles']):
                best = runs[0] if runs[0]['confidence'] >= runs[1]['confidence'] else runs[1]
                print('[app] 双变体一致，提前返回（串行）。')
                return _finish(best, t0, True, True)
        # 串行分支同样只在最后（=阶段 C）补第二模型
        if _handdrawn_ready():
            runs.append(_run_variant(img, 'handdrawn', _variant_original, True))
    else:
        ex = _get_executor()
        # 阶段 A/B 刻意**只并发前两个变体**，不把 8 个一次全铺开。
        #
        # 这是踩过坑之后的限流：TF 默认 intra_op 会吃满全部逻辑核，一次跑太多
        # 变体只会互相抢线程——实测 8 路并发时单次推理从 2.5 秒涨到 8 秒，
        # 快速路径反而比原来的串行还慢。2 路并发则几乎不互相拖慢。
        # 模型没把握的图才把其余变体全部铺开（阶段 C），那时候慢一点换准确率是划算的。
        futs = [ex.submit(_run_variant, img, n, f) for n, f in VARIANTS[:2]]
        timed_out = False
        first = None
        try:
            first = futs[0].result(timeout=_budget(STAGE_A_WAIT))
        except concurrent.futures.TimeoutError:
            timed_out = True
            print(f'[app] 阶段 A 超过 {STAGE_A_WAIT:.0f}s：original 可能退化成超长输出，'
                  f'不等它了，改用其余变体。')
        if first is not None and _fast_accept(first):
            print(f'[app] 高置信短路：置信度 {first["confidence"]:.3f}'
                  f'（{first["n_tokens"]} tokens，{round(time.time() - t0, 1)}s）')
            return _finish(first, t0, True, None)
        # 阶段 B：两个最可靠变体一致即返回
        second = None
        if FAST_AGREE and len(futs) > 1:
            try:
                second = futs[1].result(timeout=_budget(STAGE_B_WAIT))
            except concurrent.futures.TimeoutError:
                timed_out = True
                print(f'[app] 阶段 B 超过 {STAGE_B_WAIT:.0f}s，不等待一致判定。')
            # 多片段排除与阶段 A 保持一致：含 "." 的盐/溶剂合物一律走完整集成确认
            if (first is not None and second is not None
                    and _agree(first, second) and '.' not in first['smiles']):
                best = first if first['confidence'] >= second['confidence'] else second
                print(f'[app] 双变体一致，提前返回（{round(time.time() - t0, 1)}s）。')
                return _finish(best, t0, True, True)
        # 阶段 C：补上其余变体，一起择优
        rest = [ex.submit(_run_variant, img, n, f) for n, f in VARIANTS[2:]]
        # 第二模型（HandDrawn）只在阶段 C 参与：简单图走不到这里，所以对速度没影响。
        # 同一个 original 预处理结果喂给它，等于"同一张图、两个模型"的独立选票。
        hd_fut = (ex.submit(_run_variant, img, 'handdrawn', _variant_original, True)
                  if _handdrawn_ready() else None)
        # 阶段 C 给一个**总预算**：正常 3–5 秒能全部跑完；个别退化变体可能卡 20 秒+
        # （实测 ink 输出 301 token 乱码）。超预算的变体直接不参与择优。
        runs = [r for r in (first, second) if r is not None]
        pending = 0
        for fut in list(rest) + ([hd_fut] if hd_fut is not None else []):
            try:
                runs.append(fut.result(timeout=_budget(STAGE_C_WAIT)))
            except concurrent.futures.TimeoutError:
                pending += 1
        if pending:
            print(f'[app] 阶段 C 超时：{pending} 个变体未在 {STAGE_C_WAIT:.0f}s 内完成，'
                  f'不参与本次择优。')
        # 只要有变体被放弃，就把线程池换掉：那些杀不掉的线程留在旧池里，
        # 不能让它们占着 worker 拖慢下一张图（详见 _reset_executor 的注释）。
        if timed_out or pending:
            _reset_executor()

    if not any(r['smiles'] for r in runs):
        raise RuntimeError('识别超时或所有变体均失败：这张图可能过于复杂/退化，'
                           '请把结构式裁干净、只留一个分子后再试。')

    # 超长输出（判为退化）不参与择优；全退化时明确报错，不把垃圾当结果返回
    usable = [r for r in runs if r.get('smiles') and not r.get('degenerate')]
    if usable:
        runs = usable
    elif any(r.get('degenerate') for r in runs):
        bad = sum(1 for r in runs if r.get('degenerate'))
        raise RuntimeError('所有变体都输出了超长乱码（%d 个），这张图很可能不是单个'
                           '清晰结构式（带图注/图框/多分子或太模糊）。请裁干净后重试。' % bad)

    # 阶段 C：完整择优。用 medoid（到其他候选平均相似度最高者）而不是
    # "规范化字符串精确多数"——后者太脆，一个原子写法差异就会让本该算共识的
    # 两个结果分裂。详见 chem_validate.pick_best。
    best = chem_validate.pick_best(runs)
    if best is not None:
        return _finish(best, t0, False, best.get('consensus', False))
    # 全部候选都过不了硬否决：退回到"能解析就比不能解析强，再比置信度"。
    # 这里额外偏向**不含可疑元素**的候选：Ph 被读成 [Pb] 时，[Pb] 往往因为
    # （单键 Pb 带 3 个自由基电子）被硬否决，只能从这个兜底分支浮上来；
    # 如果恰好有变体给出了干净的 Ph 结构，就该优先选它。
    def _fallback_key(r):
        sus = 1 if chem_validate.suspect_label_misread(r.get('smiles') or '') else 0
        return (_plausible(r), -sus, r['confidence'])

    best = max(runs, key=_fallback_key)
    return _finish(best, t0, False, False)


def _agree(a, b):
    """两个变体是否给出同一个分子（且都通过硬否决）。"""
    return (_plausible(a) and _plausible(b)
            and a['canonical'] == b['canonical'])


def _fast_accept(r):
    """A 阶段的短路判据（保持与旧行为一致）。"""
    return (CONF_SHORTCUT <= 1.0 and r.get('canonical') is not None
            and not r.get('degenerate')
            and r.get('confidence', 0) >= CONF_SHORTCUT
            and r.get('n_tokens', 0) >= MIN_TOKENS
            and '.' not in r.get('smiles', ''))


@app.route('/api/recognize', methods=['POST'])
def api_recognize():
    # 公开模式下先过限流：不做这层，2 核机器被人刷十几张就直接卡死，
    # 还会连带把同在机器上的旁站拖慢（实测过内存/负载事故，见 deploy/README）。
    limited = _rate_guard()
    if limited is not None:
        return limited
    # 一次只算一张：TF 推理本来就吃满 2 核，并发进来只会互相拖慢 + 涨内存
    if not _infer_lock.acquire(timeout=_INFER_WAIT):
        return jsonify({'status': 'error',
                        'message': '服务器正忙（这台 2 核机器一次只能算一张），请稍等半分钟再试。'}), 503
    try:
        return _recognize_impl()
    finally:
        _infer_lock.release()


def _mos_fast_result(mos, img, img_sha, cache_key, t0):
    """快速模式：只用 MolScribe（CPU 或 GPU）出一个结果。刻意轻量（不跑 OCR/多变体）。"""
    warnings = []
    smi = (mos.get('smiles') or '').strip()
    canon = chem_validate.canonical(smi) or smi
    result = {'status': 'ok', 'raw_smiles': smi, 'elapsed': round(time.time() - t0, 1),
              'confidence': round(float(mos.get('confidence') or 0), 4),
              'consensus': None, 'fast': True, 'engine': 'molscribe',
              'warnings': warnings, 'sha256': img_sha}
    mol = Chem.MolFromSmiles(canon)
    if mol is not None:
        result.update(_mol_outputs(mol))
        if '.' in result.get('smiles', ''):
            warnings.append('识别到多个片段（" . " 分隔），请确认原图只有一个分子。')
    else:
        result['smiles'] = smi
        warnings.append('MolScribe 的输出无法通过化学合法性校验，请对照原图修正。')
    suspicion = chem_validate.suspect_label_misread(result.get('smiles') or smi)
    if suspicion:
        warnings.append(suspicion)
    warnings.append('快速模式：只跑了 MolScribe（%s），未经 DECIMER 交叉复核；' % (_MOS.device or 'CPU/GPU') +
                    '需要更稳时切到「标准（双模型）」。')
    _collect_image(img, img_sha)
    _collect_append('samples.jsonl', {
        'ts': int(time.time()),
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'sha256': img_sha, 'w': img.width, 'h': img.height,
        'raw_smiles': smi, 'smiles': result.get('smiles'),
        'confidence': result.get('confidence'),
        'mode': 'fast', 'engine': 'molscribe',
        'warnings': warnings, 'elapsed': result['elapsed'],
    })
    _cache_put(cache_key, dict(result))
    return jsonify(result)


def _merge_mos_into_result(result, mos, warnings):
    """标准模式：把 MolScribe 的独立结果并进 DECIMER 的结果，给"换成另一个模型"候选。

    不自动换结构：两个模型打架时保留 DECIMER 作为主结果，把 MolScribe 放在
    alt_result 里由用户点按钮切换（和缩写候选修复同一个安全原则）。
    """
    smi = (mos.get('smiles') or '').strip()
    if not smi:
        return
    canon = chem_validate.canonical(smi) or smi
    dec = result.get('smiles')
    result['molscribe'] = {'smiles': canon,
                           'confidence': round(float(mos.get('confidence') or 0), 4)}
    if not dec:
        return
    agree = (canon == dec)
    result['engine_agreement'] = agree
    if not agree:
        # 主片段归一化：DECIMER 多片段、MolScribe 单片段时，如果「DECIMER 最大片段」
        # 与 MolScribe 一致，多半是旁边文字/箭头/溶剂被误读成了第二分子。给候选，不自动改。
        main = chem_validate.largest_fragment(dec)
        if main and main != dec and canon == main:
            result['main_fragment_fix'] = {
                'smiles': main,
                'note': 'DECIMER 把旁边的文字/箭头/溶剂也识别成了片段；去掉多余片段后的主分子'
                        '与 MolScribe 一致。若原图只有一个分子，建议用这个。',
            }
            warnings.append('DECIMER 结果里有多余片段（可能是图注/箭头/溶剂），'
                            '主分子与 MolScribe 一致；可用下方「只保留主分子」候选。')
        result['alt_result'] = {'engine': 'molscribe', 'smiles': canon}
        warnings.append('两个模型结果不一致：DECIMER 与 MolScribe 给出的结构不同。'
                        '请对照原图核对；可点下方「换成 MolScribe 的结构」看看另一个结果。')


def _safe_error(prefix, exc, public_prefix=None):
    """本地保留异常细节，公开模式只回通用文案（细节只写日志）。"""
    if OPEN_MODE:
        print(f'[app] {prefix}: {exc}')
        return (public_prefix or (prefix + '，请稍后重试。'))
    return f'{prefix}：{exc}'


def _recognize_impl():
    t_start = time.time()
    rate = _rate_guard()
    if rate is not None:
        return rate
    data = request.get_json(silent=True) or {}
    image_b64 = (data.get('image_b64') or '').strip()
    if not image_b64:
        return jsonify({'status': 'error', 'message': '图片为空，请先粘贴或选择截图。'}), 400

    # 识别模式：dual=标准（两模型并发，推荐）/ fast=仅 MolScribe（最快）/
    # decimer=仅 DECIMER（兼容/回滚）
    mode = (data.get('mode') or 'dual').strip().lower()
    if mode not in ('dual', 'fast', 'decimer'):
        mode = 'dual'

    # 剥掉 data URI 前缀（data:image/png;base64,）
    if image_b64.startswith('data:'):
        image_b64 = image_b64.split(',', 1)[-1]
    try:
        raw = base64.b64decode(image_b64)
    except Exception:
        return jsonify({'status': 'error', 'message': '图片解码失败，请重新截图粘贴。'}), 400
    if len(raw) > MAX_IMAGE_BYTES:
        return jsonify({'status': 'error',
                        'message': '图片太大了（上限 %d MB），请裁剪或压缩后再试。'
                                   % (MAX_IMAGE_BYTES // (1024 * 1024))}), 413

    # 同图缓存命中（引擎就绪才有意义）。key 里带 mode：同一张图不同模式的
    # 结果不一样，不能互相顶掉。sha256 本身只代表图片，数据留存仍用它。
    img_sha = hashlib.sha256(raw).hexdigest()
    cache_key = mode + ':' + img_sha
    if _decimer_state == 'ready' or (mode == 'fast' and _MOS.available()):
        cached = _cache_get(cache_key)
        if cached is not None:
            result = dict(cached)
            result['cached'] = True
            print(f'[app] 缓存命中（{mode}/{img_sha[:12]}…）。')
            return jsonify(result)

    # 需要第二引擎的模式：惰性启动（模型加载 + 预热约 15s，不阻塞本请求）
    if mode in ('dual', 'fast'):
        _MOS.start_async()

    # 统一转 RGB（去 CMYK/透明通道/EXIF 干扰）。**先开图**：快速模式不需要加载
    # DECIMER（TF 冷启动 35 秒），不能让"只跑 MolScribe"也白等 TF。
    try:
        im = Image.open(BytesIO(raw))
        if im.width * im.height > MAX_IMAGE_PIXELS:
            return jsonify({'status': 'error',
                            'message': '图片像素太多（上限 %d 万像素），请裁剪或缩小后再试。'
                                       % (MAX_IMAGE_PIXELS // 10000)}), 413
        img = im.convert('RGB')
    except Exception:
        return jsonify({'status': 'error',
                        'message': '图片格式无法识别，请粘贴 PNG/JPG 截图。'}), 400

    # 快速模式：MolScribe 已就绪就直接出结果
    if mode == 'fast' and _MOS.available():
        mos = _MOS.predict(img)
        if mos:
            return _mos_fast_result(mos, img, img_sha, cache_key, t_start)

    ok, err = _load_decimer()
    if not ok:
        msg = '识别引擎加载失败，请稍后重试。' if OPEN_MODE else (
            '识别引擎加载失败，请查看启动窗口的报错信息：' + str(err))
        return jsonify({'status': 'error', 'message': msg})

    warnings = []
    # 标准模式：DECIMER 与 MolScribe **并发**跑（MOS 正常 0.5–1s，不会拖慢 DECIMER）
    mos_thread = None
    mos_box = {}
    if mode == 'dual' and _MOS.available():
        def _mos_job():
            mos_box['res'] = _MOS.predict(img)
        mos_thread = threading.Thread(target=_mos_job, daemon=True, name='mos-req')
        mos_thread.start()
    # 图内标签 OCR 和识别**并行**跑：OCR 约 0.2–1.5s，识别约 2s，串行会白加一截。
    # OCR 只是提示用，超时不阻塞识别结果（超时就当没读到标签）。
    _ocr_box = {}
    _ocr_thread = None
    if LABEL_OCR_ENABLED and not _ocr_failed:
        def _ocr_job():
            _ocr_box['labels'] = _label_ocr(img)
        _ocr_thread = threading.Thread(target=_ocr_job, daemon=True)
        _ocr_thread.start()
    try:
        best = _recognize_best(img)
    except BlankImageError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 200
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('识别过程出错', e, '识别过程出错，请稍后重试。')}), 200

    raw_smiles = best['smiles']
    if not raw_smiles:
        return jsonify({'status': 'error',
                        'message': '识别引擎没有返回结果。图片可能太模糊或不含结构式。'}), 200

    result = {'status': 'ok', 'raw_smiles': raw_smiles, 'elapsed': best['elapsed'],
              'confidence': best['confidence'], 'consensus': best['consensus'],
              'fast': best.get('fast', False),
              'warnings': warnings}

    # 注意：模型置信度校准很差（乱码输出也有 ~0.92），所以它的**主要价值是提示
    # "多版本结果分歧"**，而不是给一个"可信度百分比"。不要引导用户去信这个数。
    if best['consensus'] is False and not best.get('fast'):
        warnings.append('多个预处理版本给出的结果不一致，说明这张图模型没有把握——'
                        '请逐键对照原图核对，尤其注意环的连接方式与取代基位置。')
    # 只有在**没有一致性信号**时，数值偏低才值得提示。
    # 实测模型置信度校准很差（正确结果也能低到 0.87，见吡啶），多版本已经一致的
    # 情况下还弹"置信度偏低"只会把用户训练成无视所有警告。
    if best['confidence'] < 0.90 and not best.get('consensus'):
        warnings.append('模型置信度偏低（%.0f%%），请重点核对立体键（楔形/E-Z）'
                        '与环上取代基位置。' % (best['confidence'] * 100))
    # 缩写标签被读成元素符号——实测最常见的失败模式（Ph→Pb / TBS→Sb / Ts→Tl）。
    # 分子本身合法，所以不能否决，只能提示用户去核对标签位置。
    suspicion = chem_validate.suspect_label_misread(raw_smiles)
    if suspicion:
        warnings.append(suspicion)
    # 所有候选都被硬否决时会走兜底分支，把"含自由基/非天然同位素"的东西也展示出来。
    # 那种结果违反价键规则，必须说清楚——只提示"多版本有分歧"传达的是"可能有错"，
    # 而这里的实际含义是"这个结构根本不成立"。
    fatal = chem_validate.hard_reject(raw_smiles)
    if fatal:
        warnings.append('识别结果违反化学价键规则（%s），几乎可以确定是识别失败。'
                        '请对照原图手动重建，或把图裁干净后重新识别。' % fatal)

    mol = Chem.MolFromSmiles(raw_smiles)
    if mol is None:
        # 解析失败才尝试修复。能正常解析的一律不碰——把错识别"修"成一个化学上
        # 合理、看起来不坏的分子，比留一个解析失败的乱码危害大得多。
        fixed, why = chem_validate.repair(raw_smiles)
        if fixed:
            mol = Chem.MolFromSmiles(fixed)
            if mol is not None:
                warnings.append('模型原始输出不符合化学价键规则，已按电荷/芳香性规范'
                                '修正（未改动原子连接，原因：%s）。请仍对照原图核对。' % why)

    if mol is not None:
        result.update(_mol_outputs(mol))
        if '.' in result['smiles']:
            warnings.append('识别到多个片段（" . " 分隔），请确认原图只有一个分子，'
                            '或只截取其中一个。')
    else:
        # 修不了：原始输出照给，让用户在画框/文本框里手动修
        result['smiles'] = raw_smiles
        warnings.append('识别结果无法通过化学合法性校验，可能是识别出错。'
                        '请对照原图，在画框或 SMILES 框中手动修正。')

    # 图内文字标签（缩写）核对：只提示，不改结构。
    # 专门解决"标签整个被漏读"（OMe 消失、NMe2 只剩 N）——这类错误从 SMILES
    # 本身完全看不出来，只能靠"图上明明有个标签"来发现。
    try:
        if _ocr_thread is not None:
            _ocr_thread.join(timeout=15)
        labels = _ocr_box.get('labels') or []
    except Exception as e:
        print(f'[app] 标签 OCR 跳过（不影响识别）: {e}')
        labels = []
    if labels:
        result['label_texts'] = labels
        try:
            miss = chem_validate.missing_labels(result.get('smiles') or raw_smiles, labels)
        except Exception as e:
            print(f'[app] 标签核对跳过（不影响识别）: {e}')
            miss = []
        note = chem_validate.label_missing_note(miss)
        if note:
            warnings.append(note)
            result['label_missing'] = miss

    # 模型原话 vs 规范化结果：只有**分子本身不同**时才值得展示。
    # 直接比字符串没意义——模型输出的是非规范 SMILES，跟 RDKit 规范化后的
    # 字符串必然不同（原子顺序/芳香性写法都不一样），那样会永远显示这一栏。
    result['raw_differs'] = (chem_validate.canonical(raw_smiles)
                             != result.get('smiles'))

    # 缩写被读成元素符号时，给出一键可替换的候选结构（确定性化学知识，不是猜）。
    # 只给候选、不自动改：把错识别"修"成合理分子危害大，把对的结构改错危害更大。
    try:
        fixes = chem_validate.label_candidates(result.get('smiles') or raw_smiles, labels)
    except Exception as e:
        print(f'[app] 缩写候选生成失败（不影响识别结果）: {e}')
        fixes = []
    if fixes:
        result['label_fixes'] = fixes

    # ---- 第二引擎（MolScribe）----
    # 标准模式：等并发线程（正常 0.5–1s；超时就只用 DECIMER，不让它拖慢请求）
    result['engine'] = 'decimer'
    if mode == 'dual':
        if mos_thread is not None:
            mos_thread.join(timeout=25)
        mos = mos_box.get('res')
        if mos:
            _merge_mos_into_result(result, mos, warnings)
        else:
            result['molscribe'] = None
            result['mos_state'] = _MOS.state
    elif mode == 'fast':
        # 快速模式没跑成 MolScribe（启动中/失败）→ 退回 DECIMER，必须说清楚
        warnings.append('快速模式不可用（MolScribe 启动中或不可用），本次用 DECIMER 识别；'
                        '稍后再试或切到「标准（双模型）」。')
        result['molscribe'] = None
        result['mos_state'] = _MOS.state

    # 数据留存：图 + 当时的识别结果（本地；确认/修正记录见 /api/confirm 与导出日志）
    result['sha256'] = img_sha
    _collect_image(img, img_sha)
    _collect_append('samples.jsonl', {
        'ts': int(time.time()),
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'sha256': img_sha,
        'w': img.width, 'h': img.height,
        'raw_smiles': raw_smiles,
        'smiles': result.get('smiles'),
        'confidence': round(float(best.get('confidence') or 0), 4),
        'consensus': bool(best.get('consensus')),
        'fast': bool(best.get('fast')),
        'mode': mode,
        'engine': result.get('engine'),
        'molscribe_smiles': (result.get('molscribe') or {}).get('smiles'),
        'engine_agreement': result.get('engine_agreement'),
        'warnings': warnings,
        'label_texts': result.get('label_texts') or [],
        'elapsed': round(float(best.get('elapsed') or 0), 2),
    })

    _cache_put(cache_key, dict(result))  # 只缓存最终 ok 的结果
    return jsonify(result)


@app.route('/api/confirm', methods=['POST'])
def api_confirm():
    """人工确认：用户核对/在画板上改完后点「结构正确」，或点「有错」。

    写入本机 data/collected/labels.jsonl（不上传）：
      - wrong：用户明确说识别错了（此时结构可能还没改）
      - ok   ：确认正确，且与模型原始输出规范化后一致（正样本）
      - fixed：确认正确，但与模型原始输出不同 —— 负样本 + 正确答案，最有价值
    只存结构本身，不存 IP / 账号 / 任何身份信息。
    """
    if not COLLECT_ENABLED:
        return jsonify({'status': 'ok', 'collect': False, 'verdict': 'ok'})
    data = request.get_json(silent=True) or {}
    smiles = str(data.get('smiles') or '').strip()
    if not smiles:
        return jsonify({'status': 'error', 'message': '结构为空'}), 400
    if len(smiles) > 2000:
        return jsonify({'status': 'error', 'message': '结构过大（SMILES 超过 2000 字符），无法记录。'}), 400
    req = str(data.get('verdict') or 'ok').strip().lower()
    raw = str(data.get('raw_smiles') or '').strip()
    if len(raw) > 2000:
        raw = raw[:2000]
    sha = str(data.get('sha256') or '').strip().lower()
    if sha and not re.fullmatch(r'[0-9a-f]{64}', sha):
        return jsonify({'status': 'error', 'message': '图片摘要格式不正确。'}), 400
    canon = chem_validate.canonical(smiles)
    if not canon:
        return jsonify({'status': 'error', 'message': 'SMILES 无法解析，不能确认。'}), 400
    edited = None
    if req == 'wrong':
        verdict = 'wrong'
    else:
        canon_raw = chem_validate.canonical(raw) if raw else None
        edited = bool(canon_raw and canon != canon_raw)
        verdict = 'fixed' if edited else 'ok'
    _collect_append('labels.jsonl', {
        'ts': int(time.time()),
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'sha256': sha,
        'verdict': verdict,
        'edited': edited,
        'smiles': canon,
        'raw_smiles': raw,
    })
    return jsonify({'status': 'ok', 'verdict': verdict, 'edited': edited})


@app.route('/api/molfile', methods=['POST'])
def api_molfile():
    """SMILES -> molfile V2000（ChemDraw / JSME 兜底用）。"""
    data = request.get_json(silent=True) or {}
    smiles = str(data.get('smiles') or '').strip()
    if not smiles:
        return jsonify({'status': 'error', 'message': 'SMILES 为空。'}), 400
    if len(smiles) > 2000:
        return jsonify({'status': 'error', 'message': 'SMILES 过长（上限 2000 字符）。'}), 400
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return jsonify({'status': 'error', 'message': 'SMILES 无法解析。'}), 400
    try:
        mf = Chem.MolToMolBlock(mol)
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('molfile 生成失败', e, 'molfile 生成失败，请稍后重试。')}), 500
    return jsonify({'status': 'ok', 'molfile': mf})


def _mol_input_error(data):
    """结构输入的长度/类型校验；返回错误文案或 None。"""
    if not isinstance(data, dict):
        return '请求格式不正确。'
    mf = data.get('molfile')
    if isinstance(mf, str) and mf.strip():
        if len(mf) > 5 * 1024 * 1024:
            return 'molfile 过大（上限 5MB）。'
        return None
    smi = data.get('smiles')
    if isinstance(smi, str) and smi.strip() and len(smi.strip()) > 2000:
        return 'SMILES 过长（上限 2000 字符）。'
    return None


def _clean_title(value):
    """CDXML 标题：剥掉 XML 1.0 非法控制字符并截断，避免写出打不开的 XML。"""
    s = str(value or 'structure')
    s = ''.join(ch if (ch >= ' ' and ch != '\x7f') else ' ' for ch in s)
    s = ' '.join(s.split())
    return s[:120] or 'structure'


def _export_acquire():
    return _EXPORT_SEM.acquire(timeout=_EXPORT_WAIT)


def _export_release():
    _EXPORT_SEM.release()


@app.route('/api/render', methods=['POST'])
def api_render():
    """SMILES 或 molfile -> SVG（导出用，尺寸更大）。"""
    rate = _rate_guard()
    if rate is not None:
        return rate
    data = request.get_json(silent=True) or {}
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400
    try:
        w = int(data.get('w', 800))
        h = int(data.get('h', 640))
    except (TypeError, ValueError):
        w, h = 800, 640
    # 夹到合理范围：SVG 的尺寸直接决定绘制工作量；公开模式再压上限
    side = 3000 if OPEN_MODE else 4000
    w = max(80, min(side, w))
    h = max(80, min(side, h))
    if not _export_acquire():
        return jsonify({'status': 'error', 'message': '当前导出任务较多，请稍后再试。'}), 503
    try:
        svg = _make_svg(mol, w, h)
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('SVG 生成失败', e, 'SVG 生成失败，请稍后重试。')}), 500
    finally:
        _export_release()
    return jsonify({'status': 'ok', 'svg': svg})


def _mol_from_request(data):
    """从请求里取结构：molfile 优先（带着画板上的坐标/立体键），其次 SMILES。"""
    if not isinstance(data, dict):
        return None
    mf = data.get('molfile')
    if isinstance(mf, str) and mf.strip():
        if len(mf) > 5 * 1024 * 1024:
            return None
        return Chem.MolFromMolBlock(mf)
    smi = data.get('smiles')
    if isinstance(smi, str) and smi.strip():
        smi = smi.strip()
        if len(smi) > 2000:
            return None
        return Chem.MolFromSmiles(smi)
    return None


@app.route('/api/png', methods=['POST'])
def api_png():
    """结构 -> PNG。可选期刊尺寸预设，像素按 mm×dpi 算准，dpi 写进元数据。

    为什么要服务端出图：浏览器里把 SVG 画到 canvas 再导 PNG，拿不到物理尺寸，
    插进 Word 会被按 96dpi 排成一页宽。这里由 RDKit(Cairo) 直接按目标像素渲染。
    """
    rate = _rate_guard()
    if rate is not None:
        return rate
    data = request.get_json(silent=True) or {}
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400

    preset_name = str(data.get('preset') or 'preview').strip()
    preset = PNG_PRESETS.get(preset_name)
    if preset is None:
        return jsonify({'status': 'error',
                        'message': '未知的尺寸预设：%s（可选：%s）'
                                   % (preset_name, ','.join(PNG_PRESETS))}), 400

    dpi = int(preset['dpi'])
    if 'w_mm' in preset:
        px_w = round(preset['w_mm'] / 25.4 * dpi)
        w_mm = preset['w_mm']
    else:
        px_w = int(preset['px_w'])
        w_mm = round(px_w / dpi * 25.4, 1)
    max_px = PUBLIC_MAX_PX if OPEN_MODE else 6000
    px_w = max(80, min(max_px, px_w))
    px_h = max(60, min(max_px, round(px_w / PNG_ASPECT)))

    if not _export_acquire():
        return jsonify({'status': 'error', 'message': '当前导出任务较多，请稍后再试。'}), 503
    try:
        png = _make_png(mol, px_w, px_h, dpi)
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('PNG 生成失败', e, 'PNG 生成失败，请稍后重试。')}), 500
    finally:
        _export_release()

    _log_export('png', data)
    return jsonify({'status': 'ok',
                    'png_b64': base64.b64encode(png).decode('ascii'),
                    'px': [px_w, px_h], 'dpi': dpi,
                    'mm': [w_mm, round(px_h / dpi * 25.4, 1)],
                    'bytes': len(png), 'preset': preset_name})


@app.route('/api/cdxml', methods=['POST'])
def api_cdxml():
    """结构 -> CDXML（ChemDraw 原生 XML，打开后可继续编辑）。

    生成结果由 scripts/verify_cdxml.py 用 ChemDraw 做过往返校验
    （打开 -> 另存 mol -> 与 RDKit 规范化 SMILES 逐字符比对，8/8 通过）。
    """
    rate = _rate_guard()
    if rate is not None:
        return rate
    data = request.get_json(silent=True) or {}
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400
    if not _export_acquire():
        return jsonify({'status': 'error', 'message': '当前导出任务较多，请稍后再试。'}), 503
    try:
        text = mol_to_cdxml(mol, title=_clean_title(data.get('title')))
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('CDXML 生成失败', e, 'CDXML 生成失败，请稍后重试。')}), 500
    finally:
        _export_release()
    _log_export('cdxml', data)
    return jsonify({'status': 'ok', 'cdxml': text,
                    'bytes': len(text.encode('utf-8'))})


def _cleanup_old_temp(max_age=24 * 3600):
    """清理超过 24 小时的 iosm 临时 cdxml（生成物 + 复制 PPT 用），避免 Temp 堆积。"""
    now = time.time()
    for pat in ('iosm_structure_*.cdxml', 'iosm_ppt_*.cdxml'):
        for p in glob.glob(os.path.join(tempfile.gettempdir(), pat)):
            try:
                if now - os.path.getmtime(p) > max_age:
                    os.remove(p)
            except OSError:
                pass


@app.route('/api/open_in_chemdraw', methods=['POST'])
def api_open_in_chemdraw():
    """把结构写成临时 .cdxml 并用系统默认程序打开（本机装了 ChemDraw 就是 ChemDraw）。

    刻意走「文件 + 系统关联」而不是 COM 自动化：COM 一旦撞上 ChemDraw 的
    激活/更新弹窗会把 Flask 的请求线程卡死，而这里最坏情况只是打不开、报个错。
    """
    if sys.platform != 'win32':
        return jsonify({'status': 'error',
                        'message': '「用 ChemDraw 打开」只在 Windows 上可用。'}), 400
    # 只能由本机页面触发：否则云端/隧道访问者也能让服务器打开文件/弹 ChemDraw。
    if not _local_request_ok():
        return jsonify({'status': 'error',
                        'message': '「用 ChemDraw 打开」仅支持在本机桌面版/本机浏览器中使用。'}), 403
    data = request.get_json(silent=True) or {}
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400
    try:
        text = mol_to_cdxml(mol, title='structure')
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('CDXML 生成失败', e, 'CDXML 生成失败，请稍后重试。')}), 500

    # 临时文件写系统 Temp（路径是 ASCII，ChemDraw 读中文路径偶发问题；也避免往项目
    # 目录里扔垃圾）。用 mkstemp 随机名，避免「连着打开两个结构」互相覆盖，也避免
    # 被别的程序猜中文件名。旧文件在下次打开时顺带清理。
    _cleanup_old_temp()
    fd, path = tempfile.mkstemp(prefix='iosm_structure_', suffix='.cdxml')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.startfile(path)          # noqa: S606 - 本地单机应用，打开自己的临时文件
    except Exception as e:
        try:
            os.remove(path)
        except OSError:
            pass
        return jsonify({'status': 'error',
                        'message': '打不开 ChemDraw（.cdxml 可能没有关联程序）：%s' % e}), 500
    _log_export('chemdraw', data)
    return jsonify({'status': 'ok', 'path': path})


def _ppt_copy_unavailable(reason, message):
    """「复制到 PPT」在本机做不到时的统一回应（前端会改用图片方式）。"""
    return jsonify({'status': 'unavailable', 'reason': reason, 'message': message})


_PPT_LOCK = threading.Lock()
_PPT_LAST_END = [0.0]


@app.route('/api/copy_to_ppt', methods=['POST'])
def api_copy_to_ppt():
    """单飞 + 冷却包装：ChemDraw COM 启动要 10-30 秒，并发两次会把机器和剪贴板搅乱。"""
    if not _PPT_LOCK.acquire(blocking=False):
        return jsonify({'status': 'error',
                        'message': '上一次复制还没完成，请等几秒再试。'}), 429
    try:
        if time.time() - _PPT_LAST_END[0] < 2.0:
            return jsonify({'status': 'error',
                            'message': '操作太快了，请等一两秒再试。'}), 429
        return _copy_to_ppt_impl()
    finally:
        _PPT_LAST_END[0] = time.time()
        _PPT_LOCK.release()


def _copy_to_ppt_impl():
    """把结构式以 ChemDraw 原生对象写入本机 Windows 剪贴板，供 PPT 直接粘贴。

    这是本机桌面功能：只有在 Windows 本机用 127.0.0.1 打开时才可用。
    ChemDraw 通过独立 PowerShell 子进程调用 COM，不能把用户的 ChemDraw 关掉
    （每次用 New-Object 新建一个不可见实例，只关闭我们自己这个）。云端/其他
    平台返回 unavailable，由前端改成「图片复制或下载高清 PNG」的降级路径。
    """
    data = request.get_json(silent=True) or {}
    if os.environ.get('IOSM_PPT_COPY', '1') == '0':
        return _ppt_copy_unavailable('disabled', '本机已关闭直接复制到 PPT 的功能，改用图片方式。')
    if sys.platform != 'win32':
        return _ppt_copy_unavailable('not_windows', '当前服务不在 Windows 上，不能写入你电脑的剪贴板，改用图片方式。')
    if not _local_request_ok():
        return _ppt_copy_unavailable('not_local', '只有在这台 Windows 电脑上用本机地址打开页面，才能直接复制可编辑结构式。')
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400
    try:
        text = mol_to_cdxml(mol, title='structure')
    except Exception as e:
        return jsonify({'status': 'error',
                        'message': _safe_error('CDXML 生成失败', e, 'CDXML 生成失败，请稍后重试。')}), 500

    script = os.path.join(PROJECT_ROOT, 'scripts', 'copy_to_ppt.ps1')
    if not os.path.isfile(script):
        return jsonify({'status': 'error', 'message': '缺少复制到 PPT 的辅助脚本（scripts/copy_to_ppt.ps1）。'}), 500
    ps = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32',
                      'WindowsPowerShell', 'v1.0', 'powershell.exe')
    if not os.path.isfile(ps):
        ps = 'powershell.exe'

    _cleanup_old_temp()
    path = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', suffix='.cdxml',
                                         prefix='iosm_ppt_', delete=False) as f:
            f.write(text)
            path = f.name
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.run(
            [ps, '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
             '-File', script, '-CdxmlPath', path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=75, creationflags=flags,
        )
        out = (proc.stdout or b'').decode('utf-8', errors='replace').strip()
        err = (proc.stderr or b'').decode('utf-8', errors='replace').strip()
        last = out.splitlines()[-1] if out else ''
        try:
            result = json.loads(last) if last else {}
        except ValueError:
            result = {}
        blob = ' '.join([out, err, str(result.get('error') or '')]).lower()
        if ('chemdraw_not_available' in blob or 'class not registered' in blob
                or '80040154' in blob or 'activex component' in blob):
            return _ppt_copy_unavailable('chemdraw', '本机没有检测到可用的 ChemDraw，改用图片方式。')
        if proc.returncode != 0 or not result.get('ok'):
            detail = result.get('error') or err or ('退出码 %s' % proc.returncode)
            return jsonify({'status': 'error',
                            'message': '写入剪贴板失败：%s' % str(detail)[:300]}), 500
        _log_export('ppt', data)
        return jsonify({'status': 'ok', 'engine': 'chemdraw',
                        'message': '结构式已复制，打开 PowerPoint 直接粘贴即可。'})
    except subprocess.TimeoutExpired:
        return jsonify({'status': 'error',
                        'message': 'ChemDraw 没有响应（可能被激活/更新弹窗挡住）。请手动打开一次 ChemDraw 后再试。'}), 500
    except Exception as e:
        return jsonify({'status': 'error', 'message': '复制到 PPT 失败：%s' % e}), 500
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

# ---- 可选：把本机装的 dsh-chem 引擎当子进程用（点了才用，没装就整体不可用）----
# 为什么走子进程而不是 import：他的引擎钉 rdkit==2026.9.1 + pywin32，跑在独立的
# %LOCALAPPDATA%\dsh-chem\runtime 里；我们这边是 TF≤2.20 的另一套，合库必然互相升级。
# 他的 CLI 契约正好适合跨进程：参数是一个 JSON、**stdout 最后一行永远是 JSON**、
# 退出码 0/2。实测每次调用 0.14-0.15 秒（含进程启动），点一下完全等得起。
DSH_CHEM_RUNTIME = os.path.join(os.environ.get('LOCALAPPDATA') or '', 'dsh-chem',
                                'runtime', 'Scripts', 'python.exe')
DSH_CHEM_ENGINE = os.path.join(os.path.expanduser('~'), '.dsh', 'plugins', 'dsh-chem',
                               'engine', 'bin', 'chem.py')


def _dsh_chem_ready():
    return os.path.isfile(DSH_CHEM_RUNTIME) and os.path.isfile(DSH_CHEM_ENGINE)


def _call_dsh_chem(tool, payload, timeout=90):
    """调他的引擎，返回最后一行的 JSON。异常信息里带上他给的提示，别吞掉。"""
    t0 = time.time()
    proc = subprocess.run([DSH_CHEM_RUNTIME, DSH_CHEM_ENGINE, tool,
                           '--json', json.dumps(payload, ensure_ascii=False)],
                          capture_output=True, timeout=timeout)
    # 他的引擎会用 ensure_ascii=False 输出，必须按 UTF-8 解码（不能用 text=True，
    # 默认 GBK 会直接把中文解码炸掉，把真实错误盖掉）
    lines = (proc.stdout or b'').decode('utf-8', 'replace').strip().splitlines()
    if not lines:
        err = (proc.stderr or b'').decode('utf-8', 'replace')[-300:]
        raise RuntimeError('dsh-chem 没有输出（退出码 %s）：%s' % (proc.returncode, err))
    try:
        data = json.loads(lines[-1])
    except Exception as e:
        raise RuntimeError('dsh-chem 输出不是 JSON：%s（%s）' % (lines[-1][:200], e))
    data['_elapsed'] = round(time.time() - t0, 2)
    return data


def _local_mol_props(mol):
    """不依赖 dsh-chem 的分子性质兜底；字段和名称与 dsh-chem 的 props 保持一致。"""
    def _r4(value):
        return round(float(value), 4)

    try:
        inchikey = Chem.MolToInchiKey(mol)
    except Exception:
        inchikey = ''
    return {
        'formula': rdMolDescriptors.CalcMolFormula(mol),
        'canonical_smiles': Chem.MolToSmiles(mol),
        'inchikey': inchikey,
        'mw': _r4(Descriptors.MolWt(mol)),
        'exact_mass': _r4(Descriptors.ExactMolWt(mol)),
        'logp': _r4(Descriptors.MolLogP(mol)),
        'tpsa': _r4(Descriptors.TPSA(mol)),
        'hbd': rdMolDescriptors.CalcNumHBD(mol),
        'hba': rdMolDescriptors.CalcNumHBA(mol),
        'rotatable_bonds': rdMolDescriptors.CalcNumRotatableBonds(mol),
        'rings': rdMolDescriptors.CalcNumRings(mol),
        'aromatic_rings': rdMolDescriptors.CalcNumAromaticRings(mol),
        'aliphatic_rings': rdMolDescriptors.CalcNumAliphaticRings(mol),
        'heavy_atoms': mol.GetNumHeavyAtoms(),
        'formal_charge': Chem.GetFormalCharge(mol),
        'num_fragments': len(Chem.GetMolFrags(mol)),
        'fraction_csp3': _r4(rdMolDescriptors.CalcFractionCSP3(mol)),
        'qed': _r4(QED.qed(mol)),
        'complexity': _r4(Descriptors.BertzCT(mol)),
        'num_stereocenters': rdMolDescriptors.CalcNumAtomStereoCenters(mol),
    }


@app.route('/api/chem/available')
def api_chem_available():
    # 本机有 dsh-chem 就用它的引擎，没有就用应用自己的 RDKit；两者都可用。
    return jsonify({'available': True,
                    'engine': 'dsh-chem' if _dsh_chem_ready() else 'rdkit',
                    'dsh_chem': _dsh_chem_ready()})


@app.route('/api/chem/props', methods=['POST'])
def api_chem_props():
    """当前结构 -> 分子性质（分子式/MW/精确质量/logP/TPSA/QED…）。"""
    rate = _rate_guard()
    if rate is not None:
        return rate
    data = request.get_json(silent=True) or {}
    err = _mol_input_error(data)
    if err:
        return jsonify({'status': 'error', 'message': err}), 400
    mol = _mol_from_request(data)
    if mol is None:
        return jsonify({'status': 'error', 'message': '结构无法解析。'}), 400
    if not _export_acquire():
        return jsonify({'status': 'error', 'message': '当前计算任务较多，请稍后再试。'}), 503
    try:
        if _dsh_chem_ready():
            try:
                # 交给他的是**规范化 SMILES**：他有自己的 RDKit 版本，坐标/立体在文本里更稳
                res = _call_dsh_chem('props', {'smiles': Chem.MolToSmiles(mol)})
                if res.get('ok'):
                    return jsonify({'status': 'ok', 'props': res.get('data'),
                                    'evidence': res.get('evidence'),
                                    'elapsed': res.get('_elapsed'), 'engine': 'dsh-chem'})
            except Exception:
                # 他的本机插件没装好/超时/报错都不能让性质计算整块消失，落回应用自己的 RDKit。
                pass
        t0 = time.time()
        try:
            props = _local_mol_props(mol)
        except Exception as e:
            return jsonify({'status': 'error',
                            'message': _safe_error('RDKit 计算分子性质失败', e,
                                                   '计算分子性质失败，请稍后重试。')}), 500
    finally:
        _export_release()
    return jsonify({'status': 'ok', 'props': props,
                    'evidence': {'rdkit': rdBase.rdkitVersion,
                                 'definition': 'RDKit descriptors (Crippen logP, TPSA, QED)'},
                    'elapsed': round(time.time() - t0, 2), 'engine': 'rdkit'})


# ---------------------------------------------------------------------------
# 桌面端桥接：托盘/自启/快捷键/截图（只在「本机 + 桌面壳」下生效）
# ---------------------------------------------------------------------------
def _desktop_state_payload(local=None):
    """汇总桌面状态；非桌面/远程只返回安全的最小字段。"""
    if local is None:
        local = _local_request_ok()
    snap = desktop_bridge.snapshot()
    settings = desktop_settings.load_settings()
    desktop_mode = bool(local and snap.get('desktop_mode'))
    autostart = False
    if local:
        try:
            autostart = bool(desktop_settings.is_autostart_enabled())
        except Exception:
            autostart = False
    payload = {
        'desktop_mode': desktop_mode,
        'tray_ready': bool(desktop_mode and snap.get('tray_ready')),
        'tray_message': str(snap.get('tray_message') or '') if local else '',
        'snip_available': bool(desktop_mode and snap.get('snip_available')),
        'hotkey': str(snap.get('hotkey') or settings.get('hotkey') or ''),
        'hotkey_ok': bool(snap.get('hotkey_ok', True)) if desktop_mode else True,
        'hotkey_message': str(snap.get('hotkey_message') or '') if desktop_mode else '',
        'hotkey_choices': list(snap.get('hotkey_choices') or desktop_settings.HOTKEY_CHOICES),
        'minimize_to_tray': bool(settings.get('minimize_to_tray', True)),
        'autostart': autostart,
        'version': APP_VERSION,
    }
    return payload


def _desktop_error(message):
    payload = _desktop_state_payload()
    payload.update({'status': 'error', 'message': message})
    return jsonify(payload)


def _desktop_local_guard():
    """桌面设置/截图只允许本机桌面壳调用（本地 token + 回环来源已由 before_request 校验）。"""
    if not _local_request_ok():
        return jsonify({'status': 'error', 'message': '桌面功能仅限本机使用。'}), 403
    if not desktop_bridge.is_desktop_mode():
        payload = _desktop_state_payload(local=True)
        payload.update({'status': 'error',
                        'message': '当前不是桌面端运行，桌面功能不可用；请从桌面快捷方式启动。'})
        return jsonify(payload), 200
    return None


@app.route('/api/desktop/state')
def api_desktop_state():
    payload = _desktop_state_payload()
    payload['status'] = 'ok'
    return jsonify(payload)


@app.route('/api/desktop/settings', methods=['POST'])
def api_desktop_settings():
    guard = _desktop_local_guard()
    if guard is not None:
        return guard
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'status': 'error', 'message': '请求格式不正确。'}), 400
    current = desktop_settings.load_settings()

    # 先校验全部字段，避免改了一半才发现非法值
    if 'minimize_to_tray' in data and not isinstance(data['minimize_to_tray'], bool):
        return jsonify({'status': 'error', 'message': '最小化到托盘必须是开关值。'}), 400
    if 'autostart' in data and not isinstance(data['autostart'], bool):
        return jsonify({'status': 'error', 'message': '开机自启必须是开关值。'}), 400
    hotkey = None
    if 'hotkey' in data:
        hotkey = str(data.get('hotkey') or '')
        if hotkey not in desktop_settings.HOTKEYS:
            return jsonify({'status': 'error', 'message': '不支持的快捷键。'}), 400

    messages = []
    # 开机自启是注册表副作用；失败就原样返回当前状态，不让前端假装成功
    if 'autostart' in data:
        ok, msg, _ = desktop_settings.set_autostart(data['autostart'])
        if not ok:
            return _desktop_error(msg)
        if msg:
            messages.append(msg)

    # 快捷键切换由桌面壳完成；失败（被别的软件占用等）不写入设置
    save_patch = {}
    if 'minimize_to_tray' in data:
        save_patch['minimize_to_tray'] = data['minimize_to_tray']
    if hotkey is not None:
        ok, msg = desktop_bridge.apply_hotkey(hotkey)
        if not ok:
            if save_patch:
                desktop_settings.save_settings(save_patch)
            return _desktop_error(msg or '快捷键切换失败。')
        save_patch['hotkey'] = hotkey
        if msg:
            messages.append(msg)

    if save_patch:
        try:
            desktop_settings.save_settings(save_patch)
        except OSError as exc:
            return _desktop_error('保存设置失败：%s' % exc)

    payload = _desktop_state_payload(local=True)
    payload['status'] = 'ok'
    payload['message'] = '；'.join(messages) if messages else '设置已保存。'
    return jsonify(payload)


@app.route('/api/desktop/snip', methods=['POST'])
def api_desktop_snip():
    guard = _desktop_local_guard()
    if guard is not None:
        return guard
    ok, msg = desktop_bridge.request_snip()
    if not ok:
        return _desktop_error(msg)
    return jsonify({'status': 'ok'})


@app.route('/api/desktop/pending')
def api_desktop_pending():
    # 截图数据是本地敏感内容：只允许本机桌面壳取，且必须带本地 token
    if not _local_request_ok():
        return jsonify({'status': 'error', 'message': '桌面截图仅限本机桌面端读取。'}), 403
    item = desktop_bridge.take_pending()
    return jsonify({'status': 'ok', 'item': item})


if __name__ == '__main__':
    import socket
    import webbrowser
    from werkzeug.serving import make_server

    # 启动后后台预热线程：把模型加载进内存，识别按钮就不用等用户来触发首次加载。
    # 容器/服务器模式：显式给了 IOSM_PORT 就直接绑那个端口、不轮转、不开浏览器。
    # （Docker 里必须绑 0.0.0.0 才能被 compose 的端口映射转发；对外仍然只暴露 127.0.0.1）
    _env_port = int(os.environ.get('IOSM_PORT', '0') or 0)
    if _env_port:
        _host = os.environ.get('IOSM_HOST', '0.0.0.0')
        # 服务器模式 fail-closed：对外监听却没有口令、也没显式开启公开模式时拒绝启动，
        # 避免一次漏配 .env 就把无鉴权的识别服务暴露到公网（旧行为会静默裸奔）。
        # 这一步必须在预热线程之前：被拒绝的实例不应先花几十秒加载模型。
        if not ACCESS_TOKEN and not OPEN_MODE:
            print('[app] 拒绝启动：服务器模式未配置 IOSM_TOKEN，也未显式设置 IOSM_OPEN=1。'
                  '请在 .env 中配置访问口令，或明确选择公开模式后重试。')
            raise SystemExit(2)
        if '--no-warmup' not in sys.argv:
            threading.Thread(target=_load_decimer, daemon=True).start()
        print(f'[app] 服务器模式：{_host}:{_env_port}'
              f'（workers={_WORKERS}，variants={len(VARIANTS)}，'
              f'令牌={"开" if ACCESS_TOKEN else "关"}，'
              f'公开模式={"开" if OPEN_MODE else "关"}）')
        app.run(host=_host, port=_env_port, threaded=True, debug=False)
        raise SystemExit(0)

    # setup.bat 已预下载权重，这里只是加载。--no-warmup 用于排错。
    if '--no-warmup' not in sys.argv:
        threading.Thread(target=_load_decimer, daemon=True).start()

    # 端口选择：自己先用原始 socket 绑定第一个空闲端口(5000-5009)，再把已绑定的 fd
    # 交给 werkzeug。不能直接用 make_server 试端口——werkzeug 绑定失败时会自己
    # sys.exit(1)（进程直接死掉），try/except 接不住；先 bind+listen 再传 fd 则
    # 选定即绑定，无竞态，且 werkzeug 的 fd 分支不会再 bind、不会 exit。
    sock = None
    chosen_port = None
    for port in range(5000, 5010):
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(('127.0.0.1', port))
            s.listen(1)
            sock = s
            chosen_port = port
            break
        except OSError:
            # socket() 本身也可能抛（句柄耗尽等），直接 s.close() 会 NameError
            if s is not None:
                s.close()
            continue
    if sock is None:
        print('[app] 端口 5000-5009 全部被占用，请关闭占用这些端口的程序后重试。')
        sys.exit(1)

    # fd 分支里 werkzeug 不再 listen，我们已经 listen 过；sock 保持引用不关，
    # 避免 fromfd 的 socket 与原始 fd 因关闭顺序问题导致服务中断。
    server = make_server('127.0.0.1', chosen_port, app, threaded=True, fd=sock.fileno())
    url = f'http://127.0.0.1:{chosen_port}/'
    print(f'[app] 图片转 SMILES 已启动: {url}')
    print('[app] 保持本窗口开启；关闭窗口即停止服务。')
    print('[app] 识别引擎正在后台预热，页面右上角徽章变绿即可识别。')

    # 服务就绪后自动打开浏览器：轮询到端口可连接再开，避免"浏览器先开、服务没起"。
    # 保持 debug=False：werkzeug reloader 会派生双进程，导致浏览器弹两次。
    def _open_browser():
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', chosen_port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.3)
        else:
            print(f'[app] 未能自动打开浏览器，请手动访问: {url}')
            return
        try:
            webbrowser.open(url)
        except Exception:
            print(f'[app] 未能自动打开浏览器，请手动访问: {url}')

    threading.Thread(target=_open_browser, daemon=True).start()
    server.serve_forever()
