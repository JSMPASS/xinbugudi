# -*- coding: utf-8 -*-
"""屏幕自适应：所有坐标与模板都按 2560x1440 标定，运行时按实际分辨率等比换算。

为什么必须同时缩放模板：
  模板是"像素图"，1920x1080 下游戏 UI 会整体缩到 0.75 倍，
  原尺寸的模板匹配不上（实测得分从 1.0 掉到 0.5 以下）。
所以坐标乘比例、模板也乘比例。

DPI 感知：不声明的话，Windows 在 125%/150% 缩放下会把分辨率"虚拟"成更小值，
拿到的坐标和实际像素对不上，点击会整体偏移。必须先声明再读分辨率。
"""
import ctypes

REF_W, REF_H = 2560, 1440


def find_dir(base, *names):
    """按顺序找第一个存在的目录，都没有就返回第一个名字拼出来的路径。

    发布包用 ASCII 目录名（templates / models），开发目录用中文名（模板 / 模型）。
    2026-12-11 实测：发布包里 stamina_detect / pickup_detect 还写死 '模板'，
    结果自动进食、自动拾取在别的电脑上完全不触发 —— 统一走这里。
    """
    import os
    for n in names:
        p = os.path.join(base, n)
        if os.path.isdir(p):
            return p
    return os.path.join(base, names[0])



def _set_dpi_aware():
    # 2 = PROCESS_PER_MONITOR_DPI_AWARE
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:
        return False


DPI_OK = _set_dpi_aware()

W = ctypes.windll.user32.GetSystemMetrics(0)
H = ctypes.windll.user32.GetSystemMetrics(1)
# 测试用：PP_FORCE_WH=1920x1080 可强制按目标分辨率计算（不影响真实运行）
import os as _os
_force = _os.environ.get('PP_FORCE_WH')
if _force:
    try:
        W, H = [int(v) for v in _force.lower().split('x')]
    except Exception:
        pass
SX = W / float(REF_W)
SY = H / float(REF_H)
S = min(SX, SY)          # 模板等比缩放（保持宽高比）


def box(b):
    """把 2560x1440 标定的矩形 (x1,y1,x2,y2) 换算到当前分辨率。"""
    return (int(round(b[0] * SX)), int(round(b[1] * SY)),
            int(round(b[2] * SX)), int(round(b[3] * SY)))


def px(x, y):
    """把一个点换算到当前分辨率。"""
    return int(round(x * SX)), int(round(y * SY))


def tpl_size(w, h):
    """模板缩放后的尺寸（至少 8 像素）。"""
    return max(8, int(round(w * S))), max(8, int(round(h * S)))


def describe():
    return '屏幕 %dx%d｜缩放 %.2f / %.2f｜DPI感知=%s' % (W, H, SX, SY, DPI_OK)


def scale_img(img):
    """把按 2560x1440 截的模板缩放到当前分辨率。"""
    if img is None or abs(S - 1.0) < 0.01:
        return img
    import cv2
    h, w = img.shape[:2]
    nw, nh = tpl_size(w, h)
    return cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)


def load(path, flags):
    """读图并按当前分辨率缩放（模板统一走这里）。"""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.fromfile(path, np.uint8), flags)
    return scale_img(img)
