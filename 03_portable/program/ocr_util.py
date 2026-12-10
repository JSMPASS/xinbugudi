# -*- coding: utf-8 -*-
"""OCR 封装：只读指定区域，返回 (文本, 置信度, 行列表)。

用 RapidOCR（onnxruntime 后端，复用现有环境，不需要 paddle）。
"""
import os

import cv2
import numpy as np

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR()
    return _ENGINE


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
