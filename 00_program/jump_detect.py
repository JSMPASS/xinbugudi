# -*- coding: utf-8 -*-
"""跳跃按钮判据：右侧那块黄色圆钮亮起 = 现在可以跳。

实测（2560x1440）：按钮在 (2340,760)-(2545,1030) 内，
点亮时黄色占比 0.311，其余场景 0.000 —— 用颜色占比就够，不必做模板。
"""
import cv2
import numpy as np

BOX = (2340, 760, 2545, 1030)
TH = 0.05


def jump_ready(img):
    """返回 (是否可跳, 黄色占比)。"""
    h, w = img.shape[:2]
    x1, y1, x2, y2 = BOX
    x2 = min(x2, w)
    y2 = min(y2, h)
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return False, 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hh, s, v = cv2.split(hsv)
    m = (hh > 18) & (hh < 40) & (s > 120) & (v > 120)
    ratio = float(m.mean())
    return ratio >= TH, ratio
