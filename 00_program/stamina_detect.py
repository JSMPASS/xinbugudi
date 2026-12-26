# -*- coding: utf-8 -*-
"""读右下角 Z 食物槽左侧的体力：橙色数字 + 弧形槽。

实测（2560x1440，mate 2026-12-11 用 a0010.jpg / ref_stamina0.jpg 量的）：
  体力槽整块  x 2005..2260  y 1085..1245（数字 + 弧形槽 + Z 键徽标）
  数字         x 2018..2082  y 1120..1172
  弧形槽       x 2088..2138  y 1096..1206

2026-12-26 更新（截图反馈"自动进食失灵"：体力 0 但进食.log 无记录）：
  旧判据在深蓝背景/旧料理图标下调的，换到亮色地面后两条同时失效：
    - 字形模板把深蓝背景一起裁进去 → matchTemplate .976 掉到 .482；
    - 弧槽"米白"没滤色相，亮绿背景被当成米白 → 占比 0→.133，> .03 判成"槽满"。
  现在：
    1) 字形只看橙色掩码：取最大块 → 归一化 32x40 二值 → 与模板橙色形状 IoU >= TH；
       再要求中心孔（0 的孔在正中；6/9 偏上/下，8 两个孔；1~5 形状 IoU 低）→ 区分 0 与其它数字。
    2) 弧槽只数奶油色（H<=30），亮绿/蓝背景不计；ARC_EMPTY=0.06。
  实测：新截图 IoU .641 + 中心孔 + 弧槽 .017 → 0；旧 ref0 .854 → 0；
        a0010（体力 22）无橙字/弧槽 .285 → 非 0；a0156~a0166（体力 1~5 橙字）IoU .28~.44 → 非 0。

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

TH = 0.55             # "0" 橙色形状 IoU（旧模板含背景，不能再用整图 matchTemplate）
ARC_EMPTY = 0.06      # 弧形槽里奶油色(H<=30)占比低于此 = 槽空了
HOLE_MIN_AREA = 150   # 归一化 32x40 后中心孔面积下限（0 实测 294~459；6/9 约 120~142）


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
    """弧形槽里的奶油色像素占比（0=空，~0.3=满）。
    2026-12-26：只数奶油色（H<=30）；亮绿/亮蓝背景（实测新截图 H≈36 / 旧图 H≈120）不算，
    否则亮色地面会把空槽误判成"槽满"。"""
    roi = _slice(crop, ARC)
    if roi is None:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    return float(((v > 150) & (s < 110) & (h <= 30)).mean())


def _largest_orange(mask):
    """数字区里最大的橙色连通块（弧槽的橙色小碎块不在 NUM 区，忽略）。"""
    n, lab, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    if int(stats[k, cv2.CC_STAT_AREA]) < 100:
        return None
    return ((lab == k) * 255).astype(np.uint8)


def _norm_digit(mask, size=(32, 40)):
    """裁橙色块外接框并归一化成固定大小二值图（背景不参与比较）。"""
    m = (mask > 0).astype(np.uint8)
    ys, xs = np.where(m > 0)
    if len(xs) == 0:
        return None
    c = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return cv2.resize(c, size, interpolation=cv2.INTER_NEAREST)


def _center_hole(n):
    """归一化后的数字是否有"中心孔"：0 的孔在正中，6/9 偏上/下，8 有两个孔。"""
    if n is None:
        return False
    cnts, hier = cv2.findContours((n > 0).astype(np.uint8), cv2.RETR_CCOMP,
                                  cv2.CHAIN_APPROX_SIMPLE)
    if hier is None:
        return False
    h, w = n.shape
    for i, c in enumerate(cnts):
        if hier[0][i][3] == -1:      # 外轮廓
            continue
        if cv2.contourArea(c) < HOLE_MIN_AREA:
            continue
        m = cv2.moments(c)
        if m['m00'] == 0:
            continue
        cx = (m['m10'] / m['m00']) / w
        cy = (m['m01'] / m['m00']) / h
        if 0.35 <= cx <= 0.65 and 0.42 <= cy <= 0.58:
            return True
    return False


_TPL_SHAPE = None


def _tpl_shape(tpl):
    global _TPL_SHAPE
    if _TPL_SHAPE is None:
        _TPL_SHAPE = _norm_digit(orange_mask(tpl))
    return _TPL_SHAPE


def is_zero(crop, th=TH):
    """crop = BOX 区域的截图（不是整屏）。返回 (是否为零, 形状IoU)。"""
    tpl = _load_tpl()
    if tpl is None or crop is None:
        return None, 0.0
    num = _slice(crop, NUM)
    if num is None:
        return None, 0.0
    comp = _largest_orange(orange_mask(num))
    if comp is None:
        return False, 0.0
    n = _norm_digit(comp)
    t = _tpl_shape(tpl)
    if n is None or t is None:
        return False, 0.0
    inter = float(((n > 0) & (t > 0)).sum())
    union = float(((n > 0) | (t > 0)).sum())
    iou = inter / union if union else 0.0
    fill = arc_fill(crop)
    zero = (iou >= th and _center_hole(n) and fill is not None and fill < ARC_EMPTY)
    return zero, iou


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
