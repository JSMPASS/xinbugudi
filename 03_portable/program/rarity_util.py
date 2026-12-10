# -*- coding: utf-8 -*-
"""物品稀有度判定：从左侧卡片的颜色判断 白 / 紫 / 金。

判据（对卡片条本身取样，不看名字文字）：
  金：色相 20~55，饱和度高（S ≥ 90），亮度 V ≥ 120
  紫：色相 125~175（OpenCV H 0~180），S ≥ 60
  白：S < 45 且 V ≥ 170（灰白半透明条）
  其余归"未知"，同时把实测 HSV 写日志，方便后续按真数据校准。

返回值：('gold'|'purple'|'white'|'unknown', (B,G,R) 代表色)
"""
import cv2
import numpy as np

TIERS = {
    'gold':   {'name': '金', 'bgr': (0, 200, 255)},
    'purple': {'name': '紫', 'bgr': (230, 120, 200)},
    'white':  {'name': '白', 'bgr': (235, 238, 240)},
    'unknown': {'name': '?', 'bgr': (150, 150, 150)},
}


def _strip_roi(region):
    """在左侧区域里找那条卡片：横向暗色半透明长条。"""
    h, w = region.shape[:2]
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    # 卡片比背景暗且横向延伸；用行均值找最暗的连续带
    rows = gray.mean(axis=1)
    if rows.size == 0:
        return None
    idx = int(np.argmin(rows))
    y1 = max(0, idx - 18)
    y2 = min(h, idx + 18)
    return region[y1:y2, : int(w * 0.72)]


def classify(region):
    """region = 左侧卡片区域 (BL)。返回 (tier, bgr, hsvinfo)。"""
    if region is None or region.size == 0:
        return 'unknown', TIERS['unknown']['bgr'], {}
    roi = _strip_roi(region)
    if roi is None or roi.size == 0:
        return 'unknown', TIERS['unknown']['bgr'], {}

    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H = hsv[:, :, 0].astype(np.int32)
    S = hsv[:, :, 1].astype(np.int32)
    V = hsv[:, :, 2].astype(np.int32)

    # 只统计"有颜色"的像素（排除很深/很暗的底）
    bright = V > 90
    if bright.sum() < 50:
        return 'unknown', TIERS['unknown']['bgr'], {}

    hh, ss, vv = H[bright], S[bright], V[bright]
    gold = ((hh >= 15) & (hh <= 40) & (ss >= 90)).sum()
    purple = ((hh >= 120) & (hh <= 165) & (ss >= 60)).sum()
    white = ((ss < 45) & (vv >= 170)).sum()
    total = float(hh.size)

    info = {
        'gold': round(gold / total, 3),
        'purple': round(purple / total, 3),
        'white': round(white / total, 3),
        'h_mean': int(np.median(hh)), 's_mean': int(np.median(ss)),
        'v_mean': int(np.median(vv)),
    }

    if info['gold'] >= 0.12:
        tier = 'gold'
    elif info['purple'] >= 0.12:
        tier = 'purple'
    elif info['white'] >= 0.25:
        tier = 'white'
    else:
        tier = 'unknown'

    # 代表色：取该档占比最高的像素均值
    sel = None
    if tier == 'gold':
        sel = (hh >= 15) & (hh <= 40) & (ss >= 90)
    elif tier == 'purple':
        sel = (hh >= 120) & (hh <= 165) & (ss >= 60)
    elif tier == 'white':
        sel = (ss < 45) & (vv >= 170)
    if sel is not None and sel.sum() > 20:
        px = roi[bright][sel]
        bgr = tuple(int(v) for v in px.mean(axis=0))
    else:
        bgr = TIERS[tier]['bgr']
    return tier, bgr, info


def tier_name(tier):
    return TIERS.get(tier, TIERS['unknown'])['name']


def tier_bgr(tier):
    return TIERS.get(tier, TIERS['unknown'])['bgr']


def tier_from_text(img, rect):
    """按"名字文字"的颜色判稀有度。rect 是 OCR 给出的文字框。

    文字像素取法：框内亮度前 25% 的像素（文字比半透明底亮）。
    """
    x1, y1, x2, y2 = rect
    h, w = img.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return 'unknown', TIERS['unknown']['bgr'], {}
    roi = img[y1:y2, x1:x2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    thr = np.percentile(gray, 75)
    mask = gray >= thr
    if mask.sum() < 8:
        return 'unknown', TIERS['unknown']['bgr'], {}
    px = roi[mask]
    hsv = cv2.cvtColor(px.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
    hh = np.median(hsv[:, 0]).astype(int)
    ss = np.median(hsv[:, 1]).astype(int)
    vv = np.median(hsv[:, 2]).astype(int)
    bgr = tuple(int(v) for v in np.median(px, axis=0))
    info = {'h': hh, 's': ss, 'v': vv, 'n': int(mask.sum())}

    # 金/紫要求"有色且够亮"；白是低饱和高亮
    if 10 <= hh <= 40 and ss >= 70 and vv >= 140:
        tier = 'gold'
    elif 115 <= hh <= 170 and ss >= 55 and vv >= 120:
        tier = 'purple'
    elif ss < 60 and vv >= 140:
        tier = 'white'
    else:
        tier = 'unknown'
    return tier, bgr, info

def tier_colorref(tier):
    """GDI 用的 COLORREF 整数（0x00BBGGRR）。"""
    b, g, rr = tier_bgr(tier)
    return (int(rr)) | (int(g) << 8) | (int(b) << 16)


def tier_from_disc(img, rect):
    """按图标圆形底色判稀有度。

    实测标定（用户样本）：
      金 H 15~28, S>=130, V 140~215
      紫 H 128~158, S 30~100, V 120~205
      白 S<30, V>=190（近白圆）
    rect：图标所在的矩形；不传就看整图。
    """
    if img is None:
        return 'unknown', TIERS['unknown']['bgr'], {}
    if rect:
        x1, y1, x2, y2 = [int(v) for v in rect]
        h, w = img.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 6 or y2 - y1 < 6:
            return 'unknown', TIERS['unknown']['bgr'], {}
        roi = img[y1:y2, x1:x2]
    else:
        roi = img

    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H = hsv[:, :, 0].astype(np.int32)
    S = hsv[:, :, 1].astype(np.int32)
    V = hsv[:, :, 2].astype(np.int32)

    # 圆底色：不能太暗（描边），不能太透（背景）
    m = (V > 60) & (V < 240)
    if m.sum() < 60:
        return 'unknown', TIERS['unknown']['bgr'], {}

    hh, ss, vv = H[m], S[m], V[m]
    h_med = int(np.median(hh))
    s_med = int(np.median(ss))
    v_med = int(np.median(vv))
    info = {'h': h_med, 's': s_med, 'v': v_med, 'n': int(m.sum())}

    gold = ((hh >= 15) & (hh <= 28) & (ss >= 130)).sum() / float(hh.size)
    purple = ((hh >= 128) & (hh <= 158) & (ss >= 30) & (ss <= 110)).sum() / float(hh.size)
    white = ((ss < 30) & (vv >= 190)).sum() / float(hh.size)
    info.update({'gold_r': round(gold, 3), 'purple_r': round(purple, 3),
                 'white_r': round(white, 3)})

    if gold >= 0.10:
        tier = 'gold'
    elif purple >= 0.10:
        tier = 'purple'
    elif white >= 0.10:
        tier = 'white'
    else:
        tier = 'unknown'

    sel = None
    if tier == 'gold':
        sel = (hh >= 15) & (hh <= 28) & (ss >= 130)
    elif tier == 'purple':
        sel = (hh >= 128) & (hh <= 158) & (ss >= 30) & (ss <= 110)
    elif tier == 'white':
        sel = (ss < 30) & (vv >= 190)
    if sel is not None and sel.sum() > 20:
        px = roi[m][sel]
        bgr = tuple(int(v) for v in np.median(px, axis=0))
    else:
        bgr = TIERS[tier]['bgr']
    return tier, bgr, info
