# -*- coding: utf-8 -*-
"""读右下角 Z 食物槽左侧的体力：橙色数字 + 弧形槽。

实测（2560x1440，mate 2026-12-11 用 a0010.jpg / ref_stamina0.jpg 量的）：
  体力槽整块  x 2005..2260  y 1085..1245（数字 + 弧形槽 + Z 键徽标）
  数字         x 2018..2082  y 1120..1172
  弧形槽       x 2088..2138  y 1096..1206
  体力 0（ref_stamina0）：弧形槽米白像素占比 0.000，"0" 字形得分 0.976
  体力 22（a0010）      ：弧形槽米白像素占比 0.374，"0" 字形得分 0.208

判据 = 两个条件同时成立：
  1) 弧形槽基本是空的（米白占比 < ARC_EMPTY）——满体力时 0.37，0 时 0.00，区分明显
  2) "0" 字形模板分数 >= TH
只认字号不认槽的话，"10/20/30" 里的那个 0 会被当成体力为 0，误吃食物；
只认槽不认字的话，槽位被挡/切屏时背景也会"像是空的"。两个一起用才稳。

抓屏：调用方只抓 BOX 这一块（grab_rect，约 2ms），不要再抓全屏。
"""
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import screen

TPL_PATH = os.path.join(screen.find_dir(HERE, '模板', 'templates'), 'tpl_stamina_0.png')

# 体力槽整块（按 2560x1440 标定，运行时按分辨率换算）
BOX = screen.box((2005, 1085, 2260, 1245))
NUM_ABS = (2010, 1115, 2100, 1185)
ARC_ABS = (2088, 1096, 2138, 1206)

TH = 0.70             # "0" 字形模板
ARC_EMPTY = 0.03      # 弧形槽里米白像素占比低于此 = 槽空了


def _rel(rect):
    """绝对坐标 -> 相对 BOX（随分辨率一起换算）。"""
    x1, y1, x2, y2 = screen.box(rect)
    return (x1 - BOX[0], y1 - BOX[1], x2 - BOX[0], y2 - BOX[1])


NUM = _rel(NUM_ABS)
ARC = _rel(ARC_ABS)


def _load_tpl():
    if not os.path.exists(TPL_PATH):
        return None
    return screen.load(TPL_PATH, cv2.IMREAD_COLOR)


def orange_mask(img):
    """橙色像素：H 8-30，S>120，V>140。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    return (((h > 8) & (h < 30) & (s > 120) & (v > 140)).astype(np.uint8)) * 255


def _slice(img, rel):
    x1, y1, x2, y2 = rel
    h, w = img.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    if x2 - x1 < 8 or y2 - y1 < 8:
        return None
    return img[y1:y2, x1:x2]


def arc_fill(crop):
    """弧形槽里的米白像素占比（0=空，~0.37=满）。"""
    roi = _slice(crop, ARC)
    if roi is None:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    s, v = cv2.split(hsv)[1], cv2.split(hsv)[2]
    return float(((v > 150) & (s < 110)).mean())


def is_zero(crop, th=TH):
    """crop = BOX 区域的截图（不是整屏）。返回 (是否为零, 得分)。"""
    tpl = _load_tpl()
    if tpl is None or crop is None:
        return None, 0.0
    num = _slice(crop, NUM)
    if num is None or num.shape[0] < tpl.shape[0] or num.shape[1] < tpl.shape[1]:
        return None, 0.0
    score = float(cv2.matchTemplate(num, tpl, cv2.TM_CCOEFF_NORMED).max())
    fill = arc_fill(crop)
    zero = score >= th and fill is not None and fill < ARC_EMPTY
    return zero, score


def has_orange_digit(crop):
    """数字区是否存在橙色字形（用来判断槽位是否可见）。"""
    roi = _slice(crop, NUM)
    if roi is None:
        return 0.0
    return float((orange_mask(roi) > 0).mean())


def build_template(source_path):
    """从一张"体力为 0"的截图里自动裁出橙色字形（靠颜色掩码取外接框，
    避免把截图上的标注框等杂物裁进去）。"""
    img = cv2.imdecode(np.fromfile(source_path, np.uint8), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    m = (h > 8) & (h < 30) & (s > 120) & (v > 140)
    # 只在数字所在的小范围里找（按截图比例换算，兼容任意分辨率）
    fx = img.shape[1] / 1234.0
    fy = img.shape[0] / 691.0
    sub = np.zeros_like(m)
    sub[int(535 * fy):int(575 * fy), int(975 * fx):int(1015 * fx)] = True
    ys, xs = np.where(m & sub)
    if len(xs) == 0:
        raise RuntimeError('没找到橙色数字')
    x1, x2, y1, y2 = xs.min(), xs.max(), ys.min(), ys.max()
    glyph = img[y1 - 1:y2 + 2, x1 - 1:x2 + 2]
    scale_x = 2560 / img.shape[1]
    scale_y = 1440 / img.shape[0]
    tpl = cv2.resize(glyph, (max(1, int(glyph.shape[1] * scale_x)),
                             max(1, int(glyph.shape[0] * scale_y))),
                     interpolation=cv2.INTER_CUBIC)
    os.makedirs(os.path.dirname(TPL_PATH), exist_ok=True)
    cv2.imencode('.png', tpl)[1].tofile(TPL_PATH)
    return tpl


def _crop_box(img):
    """从整张截图里裁出 BOX（自检用；运行时不走这里，直接 grab_rect）。"""
    x1, y1, x2, y2 = BOX
    return img[y1:y2, x1:x2]


def main():
    p = os.path.join(HERE, '..', '01_探路', 'ui', 'ref_stamina0.jpg')
    if not os.path.exists(p):
        print('缺样本', p)
        return 1
    build_template(p)
    cases = [(p, True), (os.path.join(HERE, '..', '04_数据集', 'raw', 'a0010.jpg'), False)]
    ok = True
    for path, want in cases:
        img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            print('缺', path)
            ok = False
            continue
        big = cv2.resize(img, (2560, 1440))
        crop = _crop_box(big)
        zero, score = is_zero(crop)
        fill = arc_fill(crop)
        print('%-14s 判定=%s 期望=%s 字形分=%.3f 弧形槽米白=%.3f'
              % (os.path.basename(path), zero, want, score, fill))
        ok = ok and (bool(zero) == want)
    print('STAMINA', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
