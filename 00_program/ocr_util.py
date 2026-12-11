# -*- coding: utf-8 -*-
"""OCR 封装：只读指定区域，返回 (文本, 置信度, 行列表)。

用 RapidOCR（onnxruntime 后端，复用现有环境，不需要 paddle）。

**必须限线程**：RapidOCR 自己建 SessionOptions 时不设线程数，ORT 默认按物理核数开
（这台 i5-14600KF 是 20 线程）。实测一次卡片 OCR 占 1.2 秒墙钟、吃掉 ~16 个核
（任务管理器里冒到 1600%），就是"瞬时很高"的来源。这里把 intra_op 限到 4、
inter_op 限到 1：总核秒差不多，但峰值从 16 核压到 4 核，游戏期间不卡。
可用环境变量 OCR_THREADS 覆盖。
"""
import os

import cv2
import numpy as np

OCR_THREADS = max(1, int(os.environ.get('OCR_THREADS', '4')))
_ENGINE = None
_ENGINE_INFO = ''


def _limit_threads():
    """把 onnxruntime 新建 session 的线程数压下来（RapidOCR 自己不改）。"""
    try:
        import onnxruntime as ort
    except Exception:
        return
    if getattr(ort.InferenceSession, '_dsh_limited', False):
        return
    orig = ort.InferenceSession.__init__

    def patched(self, *a, **kw):
        so = kw.get('sess_options')
        if so is None:
            so = ort.SessionOptions()
            kw['sess_options'] = so
        try:
            so.intra_op_num_threads = OCR_THREADS
            so.inter_op_num_threads = 1
        except Exception:
            pass
        return orig(self, *a, **kw)

    ort.InferenceSession.__init__ = patched
    ort.InferenceSession._dsh_limited = True


def _engine():
    global _ENGINE, _ENGINE_INFO
    if _ENGINE is None:
        _limit_threads()
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR()
        ep = '?'
        for attr in ('text_recognizer', 'text_detector', 'text_cls'):
            try:
                obj = getattr(_ENGINE, attr)
                sess = getattr(obj, 'session')
                # RapidOCR 的 *Recognize.session 是它自己的封装，里面才是 ORT Session
                sess = getattr(sess, 'session', sess)
                ep = sess.get_providers()[0]
                break
            except Exception:
                continue
        _ENGINE_INFO = 'OCR 引擎已加载：provider=%s intra_op=%d' % (ep, OCR_THREADS)
    return _ENGINE


def engine_info():
    """第一次建引擎后才有值，供启动日志打印。"""
    return _ENGINE_INFO


def ocr_region(img, box=None):
    """img: BGR 全图；box: (x1,y1,x2,y2)。返回 (合并文本, 平均置信度, [(文本,分)])。"""
    if img is None:
        return '', 0.0, []
    if box:
        x1, y1, x2, y2 = box
        h, w = img.shape[:2]
        crop = img[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
    else:
        crop = img
    if crop.size == 0:
        return '', 0.0, []
    # 放大 2 倍：游戏里字比较小，放大后识别率明显更好
    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    try:
        res, _ = _engine()(crop)
    except Exception:
        return '', 0.0, []
    if not res:
        return '', 0.0, []
    texts, scores = [], []
    for item in res:
        # item = [box, text, score]
        try:
            t = item[1]
            s = float(item[2])
        except Exception:
            continue
        texts.append(t)
        scores.append(s)
    if not texts:
        return '', 0.0, []
    return ''.join(texts), sum(scores) / len(scores), list(zip(texts, scores))


def has_text(img, box, keywords, th=0.55):
    """区域内是否出现了指定关键词（任一）。"""
    text, score, _ = ocr_region(img, box)
    if score < th:
        return False, text, score
    return any(k in text for k in keywords), text, score


def ocr_lines(img, box=None):
    """返回 [(文本, 置信度, (x1,y1,x2,y2))]，坐标已映射回原图。

    用于"认字之后还想看这个字是什么颜色"的场景（稀有度判定）。
    """
    if img is None:
        return []
    h, w = img.shape[:2]
    if box:
        bx1, by1, bx2, by2 = box
        bx1, by1 = max(0, bx1), max(0, by1)
        bx2, by2 = min(w, bx2), min(h, by2)
        crop = img[by1:by2, bx1:bx2]
    else:
        bx1 = by1 = 0
        crop = img
    if crop.size == 0:
        return []
    big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    try:
        res, _ = _engine()(big)
    except Exception:
        return []
    out = []
    for item in (res or []):
        try:
            pts, text, score = item[0], item[1], float(item[2])
            xs = [p[0] / 2.0 for p in pts]
            ys = [p[1] / 2.0 for p in pts]
        except Exception:
            continue
        out.append((text, score,
                    (int(bx1 + min(xs)), int(by1 + min(ys)),
                     int(bx1 + max(xs)), int(by1 + max(ys)))))
    return out
