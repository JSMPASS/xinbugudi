# -*- coding: utf-8 -*-
"""两个新动作的识别：
  find_catch_badge —— 捕捉标记（金黄圆 + 深色虫子图形）。出现即可点击捕捉。
  find_axe         —— 工具栏轮盘里的斧镐（深色字形，与底色无关）

实测：
  捕捉标记 全图 1.000 / 半分辨率 0.982，无关帧 0.27–0.29
  斧镐字形 0.921 @ (1544,860)
"""
import os

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TPL_DIR = next((p for p in (os.path.join(HERE, '模板'), os.path.join(HERE, 'templates'))
                if os.path.isdir(p)), os.path.join(HERE, '模板'))

_badge = None
_axe = None
_axes = []
_beach = None

CATCH_TH = 0.80
# 徽标只在角色附近出现：限定中心区域，排除左右边缘的金色 UI/物件
import screen

GOLD_BOX = screen.box((500, 180, 2150, 1150))
BEACH_TH = 0.80
AXE_TH = 0.60
SCALE = 0.5          # 半分辨率匹配：快 4 倍，得分只掉 ~0.02


def _load():
    global _badge, _axe, _axes
    if _badge is None:
        p = os.path.join(TPL_DIR, 'tpl_catch_badge.png')
        if os.path.exists(p):
            _badge = screen.load(p, cv2.IMREAD_COLOR)
    if not _axes:
        # 游戏里有两种砍树工具：「斧镐」和「镐斧」，字形不同，两个都认
        for name in ('tpl_axe_glyph.png', 'tpl_pick_glyph.png'):
            p = os.path.join(TPL_DIR, name)
            if os.path.exists(p):
                _axes.append(screen.load(p, cv2.IMREAD_GRAYSCALE))
        _axe = _axes[0] if _axes else None
    return _badge, _axe


def find_axe(img, th=AXE_TH, roi=None):
    """在工具栏轮盘里找砍树工具（斧镐/镐斧任一个），返回 (是否找到, 中心坐标, 得分)。"""
    _load()
    if not _axes or img is None:
        return False, None, 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mask = (gray < 90).astype(np.uint8) * 255
    x1, y1, x2, y2 = roi or (0, 0, mask.shape[1], mask.shape[0])
    sub = mask[y1:y2, x1:x2]
    best = (0.0, None)
    for tpl in _axes:
        if sub.shape[0] < tpl.shape[0] or sub.shape[1] < tpl.shape[1]:
            continue
        r = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx > best[0]:
            best = (float(mx), (int(x1 + loc[0] + tpl.shape[1] / 2),
                                int(y1 + loc[1] + tpl.shape[0] / 2)))
    if best[1] is None:
        return False, None, 0.0
    return best[0] >= th, best[1], best[0]


def find_catch_badge(img, th=CATCH_TH):
    """返回 (是否出现, (x, y) 屏幕坐标, 得分)。"""
    badge, _ = _load()
    if badge is None or img is None:
        return False, None, 0.0
    small = cv2.resize(img, None, fx=SCALE, fy=SCALE)
    tpl = cv2.resize(badge, None, fx=SCALE, fy=SCALE)
    if small.shape[0] < tpl.shape[0] or small.shape[1] < tpl.shape[1]:
        return False, None, 0.0
    r = cv2.matchTemplate(small, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    pos = (int((loc[0] + tpl.shape[1] / 2) / SCALE),
           int((loc[1] + tpl.shape[0] / 2) / SCALE))
    return float(mx) >= th, pos, float(mx)



_compost = None


def find_compost_badge(img, th=0.72, roi=None):
    """堆肥完成的金圆（内含对勾）——它不是捕捉/赶海标记，必须排除。

    实测这枚徽标与捕捉徽标同为金圆，模板匹配会互相命中，
    所以单独做一张负模板，命中即跳过本次点击。
    """
    global _compost
    if _compost is None:
        p = os.path.join(TPL_DIR, 'tpl_compost_badge.png')
        _compost = (cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_UNCHANGED)
                        if os.path.exists(p) else False)
    if _compost is False or _compost is None or img is None:
        return False, None, 0.0
    # 只在候选徽标附近的小窗口里比（整屏多点匹配太慢：实测 626ms）
    ox, oy = 0, 0
    if roi:
        rx, ry, rw, rh = [int(v) for v in roi]
        x0, y0 = max(0, rx - rw), max(0, ry - rh)
        x1 = min(img.shape[1], rx + rw)
        y1 = min(img.shape[0], ry + rh)
        if x1 - x0 < 40 or y1 - y0 < 40:
            return False, None, 0.0
        img = img[y0:y1, x0:x1]
        ox, oy = x0, y0
    small = cv2.resize(img, None, fx=SCALE, fy=SCALE)
    # 多尺度：徽标在画面上的大小会变（模板是 64px 基准）
    best, best_pos = 0.0, None
    for mul in (0.9, 1.1, 1.3, 1.5, 1.7, 1.9):
        tpl = cv2.resize(_compost, None, fx=SCALE * mul, fy=SCALE * mul)
        if small.shape[0] < tpl.shape[0] or small.shape[1] < tpl.shape[1]:
            continue
        r = cv2.matchTemplate(small, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx > best:
            best = float(mx)
            best_pos = (int((loc[0] + tpl.shape[1] / 2) / SCALE) + ox,
                        int((loc[1] + tpl.shape[0] / 2) / SCALE) + oy)
    return best >= th, best_pos, best

def find_beach_badge(img, th=BEACH_TH):
    """赶海标记（金圆 + 贝壳/螺形）。

    与捕捉标记同为金圆，实测交叉得分：
      赶海画面上 赶海 0.983 / 捕捉 0.670
      捕捉画面上 赶海 0.665 / 捕捉 0.982
    所以阈值取 0.80 才能把两者分开。
    """
    global _beach
    if _beach is None:
        p = os.path.join(TPL_DIR, 'tpl_beach_badge.png')
        if os.path.exists(p):
            _beach = screen.load(p, cv2.IMREAD_COLOR)
    if _beach is None or img is None:
        return False, None, 0.0
    small = cv2.resize(img, None, fx=SCALE, fy=SCALE)
    tpl = cv2.resize(_beach, None, fx=SCALE, fy=SCALE)
    if small.shape[0] < tpl.shape[0] or small.shape[1] < tpl.shape[1]:
        return False, None, 0.0
    r = cv2.matchTemplate(small, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    pos = (int((loc[0] + tpl.shape[1] / 2) / SCALE),
           int((loc[1] + tpl.shape[0] / 2) / SCALE))
    return float(mx) >= th, pos, float(mx)


import screen

GOLD_BOX = screen.box((500, 180, 2150, 1150))      # 徽标只出现在角色附近
GOLD_SCALE = 0.5        # 半分辨率匹配：90ms → 29ms，得分 1.00 → 0.93
_gold_tpl = None


def find_gold_badge(img, th=0.75, offset=(0, 0)):
    """金色圆钮徽标（捕捉/赶海共用）。

    历史教训：
      1) 用整块模板认图案 —— 图案随生物种类变化，第二种就认不出（实测 0.81）
      2) 只按面积/圆度找金色块 —— 世界里的金色花朵/金币会误报
    最终用**金色轮廓的形状模板**匹配：外形固定、与图案无关、还能排除其它金色物。

    img 允许只是 GOLD_BOX 那一块（调用方用 grab_rect 抓，省约 40ms 全屏抓取）；
    offset 是这块在屏幕上的左上角，返回坐标会加回去。
    """
    global _gold_tpl
    if _gold_tpl is None:
        p = os.path.join(TPL_DIR, 'tpl_gold_shape.png')
        if os.path.exists(p):
            _gold_tpl = screen.load(p, cv2.IMREAD_GRAYSCALE)
    if _gold_tpl is None or img is None:
        return False, None, 0.0
    if img.size == 0:
        return False, None, 0.0
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hh, s, v = cv2.split(hsv)
    mask = ((hh > 18) & (hh < 35) & (s > 140) & (v > 170)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    # 模板与画面同步降到半分辨率，尺度才对得上（重标定 2026-12-11）
    small = cv2.resize(mask, None, fx=GOLD_SCALE, fy=GOLD_SCALE)
    tpl = cv2.resize(_gold_tpl, None, fx=GOLD_SCALE, fy=GOLD_SCALE)
    if small.shape[0] < tpl.shape[0] or small.shape[1] < tpl.shape[1]:
        return False, None, 0.0
    r = cv2.matchTemplate(small, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    pos = (int(offset[0] + (loc[0] + tpl.shape[1] / 2) / GOLD_SCALE),
           int(offset[1] + (loc[1] + tpl.shape[0] / 2) / GOLD_SCALE))
    return float(mx) >= th, pos, float(mx)




CHOICE_REGION = screen.box((1500, 480, 2280, 1010))   # 对话选项出现的右侧区域


def find_choice(img):
    """找对话选项的黑色圆角框，返回最上面那个的中心（没有就 None）。

    与「F 拾取/查看」提示条的区别：提示条左边有一个白色 F 键徽标，选项框没有。
    靠这一点排除，避免对话里误点交互提示。
    """
    if img is None:
        return None
    x1, y1, x2, y2 = CHOICE_REGION
    h, w = img.shape[:2]
    roi = img[min(y1, h):min(y2, h), min(x1, w):min(x2, w)]
    if roi.size == 0:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    _, ss, vv = cv2.split(hsv)
    dark = ((vv < 75) & (ss < 90)).astype(np.uint8) * 255
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(dark, 8)
    cands = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if bw < 180 or bw > 470 or bh < 50 or bh > 110:
            continue
        if bw / max(bh, 1) < 2.2:
            continue
        bx1 = max(0, x - 80)
        strip = roi[max(0, y):min(roi.shape[0], y + bh), bx1:x]
        if strip.size:
            sv = cv2.split(cv2.cvtColor(strip, cv2.COLOR_BGR2HSV))[2]
            if float((sv > 200).mean()) > 0.06:      # 左边有白色 F 徽标 = 交互提示
                continue
        cands.append((y, x + bw // 2, bh))
    if not cands:
        return None
    cands.sort()
    cy = cands[0][0] + cands[0][2] // 2
    return (x1 + cands[0][1], y1 + cy)
