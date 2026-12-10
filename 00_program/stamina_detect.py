# -*- coding: utf-8 -*-
"""读右下角 Z 食物槽左侧的橙色体力数字，判断是否为零。

实测（2560x1440）：数字在 (2050,1125)-(2085,1165) 一带，橙色、粗体；
槽里是食物图标（彩色），右边还有个小数字是**数量**（别混淆）。

判据：用"0"的字形模板匹配。数字是 0 时得分高；换成其它数字形状不同、得分低。
"""
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TPL_PATH = os.path.join(HERE, 'templates', 'tpl_stamina_0.png')

# 数字可能出现的搜索窗（比单个字形大，容忍图标位置微动）
import screen

SEARCH = screen.box((2030, 1110, 2120, 1200))
TH = 0.70


def _load_tpl():
    if not os.path.exists(TPL_PATH):
        return None
    return screen.load(TPL_PATH, cv2.IMREAD_COLOR)


def orange_mask(img):
    """橙色像素：H 8-30，S>120，V>140。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    return (((h > 8) & (h < 30) & (s > 120) & (v > 140)).astype(np.uint8)) * 255


def is_zero(img, th=TH):
    """返回 (是否为零, 得分)。模板缺失时返回 (None, 0)。"""
    tpl = _load_tpl()
    if tpl is None:
        return None, 0.0
    x1, y1, x2, y2 = SEARCH
    roi = img[y1:y2, x1:x2]
    if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
        return None, 0.0
    score = float(cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED).max())
    return score >= th, score


def has_orange_digit(img):
    """该区域是否存在橙色数字（用来判断槽位是否可见）。"""
    x1, y1, x2, y2 = SEARCH
    m = orange_mask(img[y1:y2, x1:x2])
    return float((m > 0).mean())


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


def main():
    p = os.path.join(HERE, 'ui', 'ref_stamina0.jpg')
    if not os.path.exists(p):
        print('缺样本', p)
        return 1
    build_template(p)
    img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
    big = cv2.resize(img, (2560, 1440))
    zero, score = is_zero(big)
    frac = has_orange_digit(big)
    print(f'模板 -> {TPL_PATH}')
    print(f'体力为零判定 = {zero}  得分 = {score:.3f}')
    print(f'橙色像素占比 = {frac:.4f}')
    ok = bool(zero) and frac > 0.001
    print('STAMINA', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
