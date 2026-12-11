# -*- coding: utf-8 -*-
"""物品稀有度判定：蓝 / 紫 / 金（用户口径：最低是蓝）。

按用户提供的三张单件样本标定（圆底区域统计）：
  蓝：低饱和灰蓝，H≈26 S≈29 V≈182（几乎没有彩色信号 → 兜底）
  紫：H≈144 S≈50 V≈137
  金：H≈21 S≈184 V≈176
"""
import cv2
import numpy as np

TIERS = {
    'gold':   {'name': '金', 'bgr': (0, 200, 255)},
    'purple': {'name': '紫', 'bgr': (230, 120, 200)},
    'blue':   {'name': '蓝', 'bgr': (235, 175, 95)},
}

ORDER = ('gold', 'purple', 'blue')


def tier_name(tier):
    return TIERS.get(tier, TIERS['blue'])['name']


def tier_bgr(tier):
    return TIERS.get(tier, TIERS['blue'])['bgr']


def tier_colorref(tier):
    """GDI 用的 COLORREF（0x00BBGGRR）。"""
    b, g, r = tier_bgr(tier)
    return int(r) | (int(g) << 8) | (int(b) << 16)


def _region(img, rect):
    if img is None:
        return None
    if rect:
        x1, y1, x2, y2 = [int(v) for v in rect]
        h, w = img.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 6 or y2 - y1 < 6:
            return None
        return img[y1:y2, x1:x2]
    return img


def _rim_mask(shape):
    """只保留圆形外侧 0.72~0.98 的一圈——圆边才是稀有度底色，中间是物品本体。"""
    h, w = shape[:2]
    cy, cx = h / 2.0, w / 2.0
    yy, xx = np.mgrid[0:h, 0:w]
    rr = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
    rmax = min(h, w) / 2.0
    return (rr >= rmax * 0.72) & (rr <= rmax * 0.98)


def classify(region):
    """返回 (tier, 代表色 BGR, 统计信息)。region 是 BGR 图（图标区域）。"""
    if region is None or region.size == 0:
        return 'blue', TIERS['blue']['bgr'], {}
    h0, w0 = region.shape[:2]
    if abs(h0 - w0) <= max(h0, w0) * 0.35 and h0 >= 40:
        rim = _rim_mask(region.shape)
        if rim.sum() > 200:
            region = region[rim]      # 一变二：取圆环像素
            region = region.reshape(-1, 1, 3)
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    H = hsv[:, :, 0].astype(np.int32)
    S = hsv[:, :, 1].astype(np.int32)
    V = hsv[:, :, 2].astype(np.int32)
    total = float(H.size)

    gold = ((H >= 15) & (H <= 30) & (S >= 140) & (V >= 120))
    purple = ((H >= 130) & (H <= 160) & (S >= 35) & (S <= 120) & (V >= 90))

    info = {'gold': round(gold.sum() / total, 3),
            'purple': round(purple.sum() / total, 3),
            'h': int(np.median(H)), 's': int(np.median(S)), 'v': int(np.median(V))}

    if info['gold'] >= 0.12:
        tier, m = 'gold', gold
    elif info['purple'] >= 0.10:
        tier, m = 'purple', purple
    else:
        tier, m = 'blue', None          # 什么都没命中 = 蓝档（灰蓝几乎没有彩色信号）

    if m is not None and m.sum() > 50:
        bgr = tuple(int(v) for v in np.median(region[m], axis=0))
    else:
        bgr = TIERS[tier]['bgr']
    return tier, bgr, info


def tier_from_disc(img, rect=None):
    """按图标圆底色判稀有度。rect 为图标区域；None 表示整图。"""
    reg = _region(img, rect)
    if reg is None:
        return 'blue', TIERS['blue']['bgr'], {}
    return classify(reg)


def tier_from_text(img, rect):
    """兼容旧调用：按文字颜色判。现在只用来区分金/紫，其余算蓝。"""
    reg = _region(img, rect)
    if reg is None:
        return 'blue', TIERS['blue']['bgr'], {}
    return classify(reg)
