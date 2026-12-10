# -*- coding: utf-8 -*-
"""星布谷地 · 钓鱼悬浮窗（贴在游戏上的半透明 HUD）

用户要的四点：
  1. YOYO 自动框选鱼（不用手拖）
  2. 自动抛竿
  3. 红线切换成点按（不是一直长按）
  4. 界面半透明挂在游戏里，可收起

实现要点：本机 Python 没有任何 GUI 库（tkinter/PyQt 全无），所以用 ctypes 直接
建 Win32 窗口 + GDI 绘制 + LWA_COLORKEY 抠色做透明，不需要任何依赖。

运行：必须以管理员启动（游戏是提权进程）。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import subprocess
import threading
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# 程序已自包含：同目录即模块目录

import chop_bot_v2 as core
from chop_bot_v2 import (grab, stop_requested, is_admin, foreground_exe,
                         focus_game, user32)
from bite_detector import BiteDetector
from bite_state import BiteTracker
import fishing_full as ff

user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

# RoundRect 等函数必须声明 argtypes：不声明时 ctypes 按 C int 传参，
# 64 位 HDC 会被截断并抛 OverflowError，整块面板一行都画不出来（实测）。
gdi32.RoundRect.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.RoundRect.restype = wt.BOOL
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.CreatePen.restype = ctypes.c_void_p
gdi32.CreateSolidBrush.argtypes = [wt.DWORD]
gdi32.CreateSolidBrush.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                         ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.BitBlt.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.restype = wt.BOOL

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
SRCCOPY = 0x00CC0020
LWA_COLORKEY = 0x1
LWA_ALPHA = 0x2
WM_ERASEBKGND = 0x0014
WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_TIMER = 0x0113
WM_MOUSEWHEEL = 0x020A
WM_NCHITTEST = 0x0084
HTCAPTION = 2
HTCLIENT = 1
SW_SHOW = 5
DT_LEFT = 0x0
DT_SINGLELINE = 0x20
DT_VCENTER = 0x4
DT_END_ELLIPSIS = 0x8000
TRANSPARENT = 1
COLORKEY = 0xFF00FF          # 洋红抠掉当透明
PANEL_BG = 0x2B2118
TEXT_MAIN = 0xF0F0F0
TEXT_DIM = 0x9AA0A6
BTN_OK = 0x2E7D32
BTN_STOP = 0x1E1EB3
BTN_ALT = 0x4C4C4C

FONT_NAME = 'Microsoft YaHei'

TPL_DIR = os.path.join(HERE, 'templates')
RUN_DIR = os.path.join(HERE, '_runs')
from auto_pickup import AutoPickup
import auto_pickup as _ap
import stamina_detect as stamina
from jump_detect import jump_ready
import detect_actions as acts

PICKUP = {'th': None, 'worker': None}
import screen
import rarity_util as rar
import rarity_table as rtab

CORNER = screen.box((2300, 1230, 2500, 1400))
PAD = 40
# 实测：非钓鱼画面 0.390，真收线 0.88–1.00。原来 0.55 太松，
# 走路时右下角扫过场景会误判成"在收线"，于是按住鼠标打断玩家瞄准抛竿。
TPL_TH = 0.72
BITE_GOLD = 0.15      # 右下角金色占比 >= 这个值 = 咬钩提示（实测 0.004 vs 0.47）

CONFIG = {
    'target_exe': 'PetitPlanet.exe',
    'conf': 0.30,
    'cooldown': 1.5,
    'cast_hold': 0.9,
    'bite_timeout': 25.0,
    'reel_timeout': 25.0,
    'tap_interval': 0.09,     # 淡水：点按间隔
    'red_tap': 0.015,         # 海鱼红线：高频点按（频率已按要求翻倍）
    'hold_tick': 0.06,
    'catch_check_sec': 2.5,   # 收线结束后观察左下角图标的时长
}

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wt.HWND, wt.UINT,
                             wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wt.UINT), ('lpfnWndProc', WNDPROC),
                ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH),
                ('lpszMenuName', wt.LPCWSTR), ('lpszClassName', wt.LPCWSTR)]


class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


class PAINTSTRUCT(ctypes.Structure):
    """ctypes.wintypes 里没有 PAINTSTRUCT，必须自己定义。"""
    _fields_ = [('hdc', ctypes.c_void_p), ('fErase', wt.BOOL),
                ('rcPaint', RECT), ('fRestore', wt.BOOL),
                ('fIncUpdate', wt.BOOL), ('rgbReserved', ctypes.c_byte * 32)]


def u32(handle):
    """把 Win32 的 32 位句柄截断成干净整数。

    64 位下 GDI/USER 的句柄只写在 EAX，RAX 高 32 位是垃圾；ctypes 原样返回
    就会得到 18446744073575997168 这种值，句柄随即失效（实测：字体/DC 都会中招）。
    """
    return (handle or 0) & 0xFFFFFFFF


def _declare():
    """必须显式声明：64 位下句柄默认按 c_int 返回会被截断，
    LPARAM 不声明类型会 OverflowError（实测 DefWindowProcW 报 int too long）。"""
    LRESULT = ctypes.c_longlong
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.restype = wt.HWND
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wt.ATOM
    user32.LoadCursorW.restype = ctypes.c_void_p
    user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    user32.BeginPaint.restype = ctypes.c_void_p
    user32.BeginPaint.argtypes = [wt.HWND, ctypes.c_void_p]
    user32.EndPaint.argtypes = [wt.HWND, ctypes.c_void_p]
    user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, ctypes.c_uint,
                                                 ctypes.c_ubyte, ctypes.c_uint]
    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, ctypes.c_uint,
                                ctypes.c_void_p]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.FillRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_void_p]
    user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
    user32.UpdateWindow.argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.FindWindowW.restype = wt.HWND
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    gdi32.CreateSolidBrush.restype = ctypes.c_void_p
    gdi32.CreateSolidBrush.argtypes = [ctypes.c_uint]
    gdi32.CreateFontW.restype = ctypes.c_void_p
    # 必须把 14 个参数都声明：只写 restype 时 wchar 参数传不进去，
    # 返回的 HFONT 是垃圾值（实测 18446744072317705095），文字因此画不出来。
    gdi32.CreateFontW.argtypes = (
        [ctypes.c_int] * 5 + [ctypes.c_uint] * 8 + [ctypes.c_wchar_p]
    )
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.SetBkMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.SetTextColor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.FillRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT),
                               ctypes.c_void_p]
    gdi32.TextOutW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_wchar_p, ctypes.c_int]
    user32.DrawTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int,
                                 ctypes.POINTER(RECT), ctypes.c_uint]
    user32.DrawTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
    user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.SendMessageW.restype = ctypes.c_longlong


_declare()


# ---------- 判据 ----------

POS_FILE = os.path.join(HERE, '窗口位置.json')
DEFAULT_POS = (437, 2)          # 用户截图里的固定位置


def load_pos():
    try:
        with open(POS_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return int(d['x']), int(d['y'])
    except Exception:
        return DEFAULT_POS



def is_self_foreground():
    """前台窗口是不是我们自己的 HUD/日志窗（同一个进程）。"""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) == os.getpid()
    except Exception:
        return False


_TRACE = os.path.join(HERE, '_runs', 'paint_trace.log')


def _trace(msg):
    try:
        with open(_TRACE, 'a', encoding='utf-8') as f:
            f.write('%s %s\n' % (time.strftime('%H:%M:%S'), msg))
    except Exception:
        pass

def save_pos(x, y):
    try:
        with open(POS_FILE, 'w', encoding='utf-8') as f:
            json.dump({'x': int(x), 'y': int(y)}, f)
    except Exception:
        pass



def load_tpl(name):
    p = os.path.join(TPL_DIR, name)
    if not os.path.exists(p):
        return None
    return screen.load(p, cv2.IMREAD_COLOR)


TPL_REEL = load_tpl('tpl_reel.png')
TPL_ROD = load_tpl('tpl_rod_icon.png')
TPL_HOOK = load_tpl('tpl_bite_hook.png')     # 右下角金圈鱼钩 = 鱼咬钩了


def corner_score(img, tpl):
    x1, y1, x2, y2 = CORNER
    s = img[max(y1 - PAD, 0):y2 + PAD, max(x1 - PAD, 0):x2 + PAD]
    if s.shape[0] < tpl.shape[0] or s.shape[1] < tpl.shape[1]:
        return 0.0
    return float(cv2.matchTemplate(s, tpl, cv2.TM_CCOEFF_NORMED).max())


def fish_state(img):
    """返回 (kind, conf)。kind ∈ {'sea','fresh',None}。

    图标模板在不同场景会失效（实测同一处待机帧两种模板都 <0.55），
    所以把置信度一起返回，收线策略只在**高置信度**时才信鱼种。
    """
    if TPL_REEL is None or TPL_ROD is None:
        return None, 0.0
    sr = corner_score(img, TPL_REEL)
    sd = corner_score(img, TPL_ROD)
    conf = max(sr, sd)
    if conf < TPL_TH:
        return None, conf
    return ('sea' if sr >= sd else 'fresh'), conf


# 上鱼判定区域：钓上来后**左侧会弹出鱼名卡片**（鱼图标 + 名字，实测 y≈780-880、
# x≈30-480）。原来取 y1140-1440 是错的，那块只有 Q/C/Enter 提示。
BL = screen.box((0, 600, 900, 1120))
# 阈值按实测 catch.log 标定：真上鱼 0.43-0.78，没上鱼 0.098 —— 中间取 0.25
CATCH_TH = 0.25


def bl_crop(img):
    x1, y1, x2, y2 = BL
    g = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, (320, 150))



def text_pixels(region):
    """区域里"接近纯白"的像素数——游戏卡片的字是白字，沙地/水面几乎没有。"""
    if region is None or region.size == 0:
        return 0
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    m = (hsv[:, :, 2] > 200) & (hsv[:, :, 1] < 55)
    return int(m.sum())

def bl_ratio(a, b, th=25):
    d = cv2.absdiff(a, b)
    return float((d > th).mean())


def red_line(img):
    """自适应红线判据：用当帧自身的红色优势度，不写死色相。

    收紧要点（都是现场会误判的来源）：
      - 排除贴边/HUD 区域：屏幕左上角是我方悬浮窗（有红色"停止"按钮）
      - 面积上限：鱼线 656 长 × ~4 宽 ≈ 2600，超过 6000 的是色块不是线
      - 细长度：area/长边 ≤ 4.0（原来 6.0 会把细长色带也算进来）
      - 颜色纯度：连通域内平均 redness ≥ 90
    """
    h, w = img.shape[:2]
    b, g, r = cv2.split(img.astype(np.int16))
    redness = r - np.maximum(g, b)
    hi = redness > 60
    if hi.sum() < 200:
        return False, 0.0
    m = (hi.astype(np.uint8)) * 255
    # 抹掉左上角的悬浮窗区域，别把自己的红色按钮当鱼线
    m[:int(h * 0.16), :int(w * 0.22)] = 0
    m[:int(h * 0.12), int(w * 0.66):] = 0      # 右上功能键
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    num, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best = 0.0
    for i in range(1, num):
        area = float(stats[i, cv2.CC_STAT_AREA])
        bw = float(stats[i, cv2.CC_STAT_WIDTH])
        bh = float(stats[i, cv2.CC_STAT_HEIGHT])
        L = max(bw, bh)
        if area < 100 or L < 200 or area > 8000:
            continue
        if area / L > 6.0:            # 太"厚"的不是线（角色红身是 87~120）
            continue
        # 颜色纯度：真鱼线是亮红，傍晚水面是暗红棕，靠这一条分开
        sel = labels[stats[i, cv2.CC_STAT_TOP]:stats[i, cv2.CC_STAT_TOP] + int(bh),
                     stats[i, cv2.CC_STAT_LEFT]:stats[i, cv2.CC_STAT_LEFT] + int(bw)] == i
        if not sel.any():
            continue
        px = img[stats[i, cv2.CC_STAT_TOP]:stats[i, cv2.CC_STAT_TOP] + int(bh),
                 stats[i, cv2.CC_STAT_LEFT]:stats[i, cv2.CC_STAT_LEFT] + int(bw)][sel]
        r_mean = float(px[:, 2].mean())
        red_mean = float((px[:, 2].astype(np.int16) - np.maximum(px[:, 1], px[:, 0])).mean())
        if r_mean < 165 or red_mean < 80:
            continue
        best = max(best, L)
    return best >= 200, best


def find_fish(img):
    """YOYO 自动框选：在水面里找暗色鱼影，返回 (x,y,w,h) 或 None。

    鱼影特征：比周围水暗、面积适中、宽大于高（鱼是横着的）。
    """
    h, w = img.shape[:2]
    roi = img[int(h * 0.25):int(h * 0.72), int(w * 0.10):int(w * 0.90)]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    bg = cv2.medianBlur(gray, 31)
    diff = cv2.subtract(bg, gray)          # 比背景暗多少
    _, m = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    num, labels, stats, cents = cv2.connectedComponentsWithStats(m, 8)
    rh, rw = m.shape[:2]
    best = None
    best_area = 0
    for i in range(1, num):
        area = stats[i, cv2.CC_STAT_AREA]
        bw = stats[i, cv2.CC_STAT_WIDTH]
        bh = stats[i, cv2.CC_STAT_HEIGHT]
        left = stats[i, cv2.CC_STAT_LEFT]
        top = stats[i, cv2.CC_STAT_TOP]
        # 贴着 ROI 边缘的连通域是边界伪影，不是鱼（实测三个不同场景都会返回同一个框）
        if left <= 1 or top <= 1 or left + bw >= rw - 1 or top + bh >= rh - 1:
            continue
        if area < 260 or area > 26000:
            continue
        if bw < 18 or bh < 6:
            continue
        if bw / max(bh, 1) < 1.3:          # 鱼是横的
            continue
        if area > best_area:
            best_area = area
            best = (int(left + w * 0.10), int(top + h * 0.25), int(bw), int(bh))
    return best


# ---------- 动作与键位 ----------

ACTIONS = [
    ('fishing', '钓鱼', True),      # 第三项：已实现
    ('chop', '砍树', True),
    ('catch', '捕捉/赶海', True),      # 金色徽标一套判据，不再分两个按钮
    ('water', '浇水', True),
    ('pickup', '拾取', True),
    ('feed', '进食', True),
    ('walk', '行走', True),
    ('jump', '跳跃', True),
]
ACTION_LABEL = {k: v for k, v, _ in ACTIONS}
BIND_H = 56 + 30 * len(ACTIONS) + 46
NORMAL_H = 168

GROUPS = [
    ('钓鱼', ['fishing']),
    ('采集', ['chop', 'catch', 'water', 'pickup']),
    ('辅助', ['feed', 'walk', 'jump', 'keys']),
]

BTN_ROW_W = 92
BTN_ROW_H = 28
BTN_GAP = 4
BTN_X0 = 72
ROW_Y0 = 58
ROW_H = 36
GROUP_LABEL_W = 58


def round_fill(hdc, x, y, w, h, r, color):
    """圆角填充。GDI 的 RoundRect 需要画笔，这里用同色画笔避免描边。"""
    br = u32(gdi32.CreateSolidBrush(color))
    pen = u32(gdi32.CreatePen(0, 1, color))
    old_b = u32(gdi32.SelectObject(hdc, br))
    old_p = u32(gdi32.SelectObject(hdc, pen))
    gdi32.RoundRect(hdc, int(x), int(y), int(x + w), int(y + h), int(r * 2), int(r * 2))
    gdi32.SelectObject(hdc, old_b)
    gdi32.SelectObject(hdc, old_p)
    gdi32.DeleteObject(br)
    gdi32.DeleteObject(pen)

      # 键位面板高度：动作行 + 恢复默认行
DEFAULT_KEYS = {'fishing': 0x71, 'chop': 0x72, 'catch': 0x73,
                'pickup': 0x74, 'feed': 0x75,
                'walk': 0x76, 'jump': 0x77, 'water': 0x78}   # F2..F9
KEY_PATH = os.path.join(HERE, 'keybinds.json')

KEYNAMES = {0x70: 'F1', 0x71: 'F2', 0x72: 'F3', 0x73: 'F4', 0x74: 'F5',
            0x75: 'F6', 0x76: 'F7', 0x77: 'F8', 0x78: 'F9', 0x79: 'F10',
            0x7A: 'F11', 0x7B: 'F12', 0x20: 'Space', 0x09: 'Tab',
            0x04: '中键', 0x05: '侧键1', 0x06: '侧键2',
            # 方向键：实测用户绑上去显示成了 VK25/VK26/VK28，就是这三个
            0x25: '←', 0x26: '↑', 0x27: '→', 0x28: '↓',
            0x0D: 'Enter', 0x1B: 'Esc', 0x08: 'Backspace',
            0x10: 'Shift', 0x11: 'Ctrl', 0x12: 'Alt',
            0x2D: 'Ins', 0x2E: 'Del', 0x24: 'Home', 0x23: 'End',
            0x21: 'PgUp', 0x22: 'PgDn',
            0x31: '1', 0x32: '2', 0x33: '3', 0x34: '4', 0x35: '5',
            0x36: '6', 0x37: '7', 0x38: '8', 0x39: '9', 0x30: '0'}

# 可绑定范围：中键/侧键 + 键盘。排除左右键(0x01/0x02)，
# 否则绑到左键后任何一次点击都会触发，纯属自找麻烦。
def bindable(vk):
    """能不能绑给动作。

    排除修饰键：Alt / Ctrl / Shift / Win 是"按住不放"的键，游戏里 Alt 还是
    "显示鼠标"用的，绑上就等于废了（玩家一直按着 Alt，每次点键位行就被绑成 Alt）。
    """
    if vk in (0x10, 0x11, 0x12, 0x5B, 0x5C):        # Shift / Ctrl / Alt / Win
        return False
    return vk in (0x04, 0x05, 0x06) or 0x08 <= vk <= 0xFE


GAME_KEYS = {0x57, 0x41, 0x53, 0x44,          # W A S D 走路
             0x25, 0x26, 0x27, 0x28,                    # 方向键
             0x09, 0x20, 0x46, 0x5A}                    # Tab / Space / F / Z


def key_name(vk):
    if vk in KEYNAMES:
        return KEYNAMES[vk]
    if 0x41 <= vk <= 0x5A:
        return chr(vk)
    return f'VK{vk:02X}'


def load_keys():
    keys = dict(DEFAULT_KEYS)
    try:
        with open(KEY_PATH, encoding='utf-8') as f:
            data = json.load(f)
        for k, v in data.items():
            if k in keys and isinstance(v, int):
                keys[k] = v
    except Exception:
        pass
    return keys


def save_keys(keys):
    try:
        with open(KEY_PATH, 'w', encoding='utf-8') as f:
            json.dump(keys, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


class Hotkeys(threading.Thread):
    """轮询自定义键位，按下就切换对应动作。绑定模式下改为捕获按键。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self.prev = {}
        self._was_waiting = False

    def run(self):
        while not self.stop_evt.is_set():
            keys = self.hud.keys
            # 只有"点了某一行在等按键"时才全量扫描；平时只轮询已绑定的键，
            # 省掉每秒上万次 GetAsyncKeyState（原来 250 键 × 33 次/秒）
            waiting = bool(self.hud.bind_mode and getattr(self.hud, 'bind_wait', False))
            scan = set(range(0x04, 0xFE)) if waiting else set(keys.values())

            # 刚进入"等待按键"时，把当前已经按住的键全部标记为"已按下"。
            # 否则：玩家按住 Alt（游戏里用来看鼠标）或 W 时点一下键位行，
            # 那个键会被当成"刚按下"，立刻被绑上去 —— 绑到 Alt 就是这么来的。
            if waiting and not self._was_waiting:
                self.prev = {vk: True for vk in scan
                             if user32.GetAsyncKeyState(vk) & 0x8000}
            self._was_waiting = waiting

            for vk in scan:
                down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                was = self.prev.get(vk, False)
                self.prev[vk] = down
                if not down or was:
                    continue
                if waiting:
                    # 3 秒内没按键就自动取消：否则你点完行去走路，
                    # 下一个 W 就被当成绑定目标绑上去（"乱换键"就是这么来的）
                    if time.time() - self.hud.bind_since > 3.0:
                        self.hud.bind_wait = False
                        self.hud.set(detail='已取消（3 秒没按键）')
                        continue
                    # 宽限 0.35s：避免"点行"那一下的鼠标/键盘动作被当成绑定
                    if time.time() - self.hud.bind_since < 0.35:
                        continue
                    if bindable(vk):
                        self.hud.apply_bind(vk)
                    else:
                        self.hud.set(detail=f'这个键不能绑定（VK{vk:02X}）')
                    self.prev = {k: True for k in self.prev}
                    break
                for act, kv in keys.items():
                    if kv == vk:
                        self.hud.toggle_action(act)
                        break
            time.sleep(0.03)


_BADGE_LAST = [0.0]      # 捕捉/赶海共用冷却，同一次徽标只点一下

class CatchMonitor(threading.Thread):
    """金色标记出现时自动点一下左键。捕捉与赶海共用一套逻辑，只是模板不同。"""

    def __init__(self, hud, action='catch', finder=None, name='捕捉'):
        super().__init__(daemon=True)
        self.hud = hud
        self.action = action
        self.finder = finder or acts.find_catch_badge
        self.name = name
        self.stop_evt = threading.Event()
        self.last = 0.0

    def run(self):
        while not self.stop_evt.is_set() and not stop_requested():
            if not self.hud.on.get(self.action):
                time.sleep(0.25)
                continue
            if user_busy():
                time.sleep(0.1)
                continue
            try:
                img = grab()
            except Exception:
                time.sleep(0.3)
                continue
            # 只在中段找徽标：实测出现位置 y≈520/664，都落在 15%~85% 内，
            # 面积减到 70%，模板匹配从 106ms 降到约 70ms
            _y0 = int(img.shape[0] * 0.15)
            _y1 = int(img.shape[0] * 0.85)
            ok, pos, score = self.finder(img[_y0:_y1])
            if ok and pos:
                pos = (pos[0], pos[1] + _y0)
            now = time.time()
            if not ok:
                # 每 2 秒记一次当前最高分，判断是"没认出来"还是"根本没在跑"
                if now - getattr(self, '_diag', 0) > 2.0:
                    self._diag = now
                    try:
                        log_event(self.name, '未识别，当前最高分 %.2f（阈值 %.2f）'
                                  % (score, acts.GOLD_TH if hasattr(acts, 'GOLD_TH') else 0.75))
                    except Exception:
                        pass
            if ok and pos and (now - _BADGE_LAST[0]) > 0.5:
                # 先排除"堆肥完成"那枚金圆（内含对勾）——它长得像捕捉/赶海标记，
                # 实测会被误点，点完什么都不发生还占掉冷却。
                try:
                    bad, _, bad_s = acts.find_compost_badge(img, roi=(pos[0], pos[1], 90, 90))
                    if bad and bad_s >= score - 0.02:
                        if now - getattr(self, '_skip_log', 0) > 3.0:
                            self._skip_log = now
                            log_event(self.name, '跳过堆肥徽标（%.2f）' % bad_s)
                        continue
                except Exception:
                    pass
                # 左键点徽标（不是 F）：点到图标上才会触发捕捉/赶海
                core.click_at(pos[0], pos[1])
                _BADGE_LAST[0] = now
                # 抓到的生物也会弹名字卡片，等一下再 OCR 并记入统计
                threading.Thread(
                    target=read_harvest_async,
                    args=(None, 'catch_%s' % self.name, self.hud),
                    daemon=True).start()
                log_event(self.name, '标记出现（%.2f）已左键点击 @%d,%d' % (score, pos[0], pos[1]))
                self.hud.set(status=self.name, detail=f'标记出现（{score:.2f}）→ 点击')
            time.sleep(0.15)


class WaterRoutine(threading.Thread):
    """浇水：Tab 打开工具环 -> 认出洒水桶图标并点选 -> 每 0.2s 点一次左键。"""

    TPL_NAME = 'tpl_water.png'
    WATER_TH = 0.70
    INTERVAL = 0.2

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self._tpl = None

    def _tpl_get(self):
        if self._tpl is None:
            self._tpl = load_tpl(self.TPL_NAME)
        return self._tpl

    def _find_can(self, img):
        tpl = self._tpl_get()
        if tpl is None or img is None:
            return None
        # 工具环在屏幕中部，缩小范围又省时
        x1, y1, x2, y2 = 600, 250, 2000, 1250
        roi = img[y1:min(y2, img.shape[0]), x1:min(x2, img.shape[1])]
        if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
            return None
        r = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx < self.WATER_TH:
            return None, float(mx)
        return (x1 + loc[0] + tpl.shape[1] // 2,
                y1 + loc[1] + tpl.shape[0] // 2), float(mx)

    def run(self):
        log_event('浇水', '开启：按 Tab 打开工具环')
        self.hud.set(status='浇水', detail='按 Tab 打开工具环…')
        core.tap(0x09, 0.05)             # Tab
        time.sleep(0.45)

        img = grab()
        found = self._find_can(img)
        if not found:
            log_event('浇水', '工具环里没认出洒水桶，已停止')
            self.hud.set(status='浇水失败', detail='没认出洒水桶图标')
            self.hud.on['water'] = False
            self.hud.invalidate()
            return
        pos, score = found
        core.click_at(pos[0], pos[1])
        log_event('浇水', '已点选洒水桶（%.2f）@%d,%d' % (score, pos[0], pos[1]))
        time.sleep(0.35)

        n = 0
        core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)     # 浇水是按住不放
        SELF_HELD['lmb'] = True
        try:
            while not self.stop_evt.is_set() and not stop_requested():
                if not self.hud.on.get('water'):
                    break
                n += 1
                if n % 50 == 0:          # 每 5 秒记一条，别刷屏
                    log_event('浇水', '已持续按住 %d 秒' % int(n * 0.1))
                    self.hud.set(status='浇水', detail='按住左键浇水 %d 秒' % int(n * 0.1))
                time.sleep(0.1)
        finally:
            core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)   # 无论怎么退出都要松开
            SELF_HELD['lmb'] = False
        secs = int(n * 0.1)
        log_event('浇水', '结束，共按住 %d 秒' % secs)
        self.hud.set(status='浇水结束', detail='共浇水 %d 秒' % secs)


class ChopRoutine(threading.Thread):
    """砍树：按 Tab 开工具栏 → 点斧镐 → 挥砍三下。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud

    def run(self):
        try:
            self.hud.set(status='砍树', detail='按 Tab 打开工具栏')
            core.tap(0x09, 0.05)          # Tab
            # 工具环有展开动画，抓早了只有 0.5 分；重试到认出来为止
            ok, pos, score = False, None, 0.0
            for attempt in range(6):
                time.sleep(0.25 if attempt else 0.45)
                ok, pos, score = acts.find_axe(grab())
                if ok:
                    break
            if not ok:
                log_event('砍树', '工具栏里没找到斧镐/镐斧（最好 %.2f）' % score)
                self.hud.set(status='砍树', detail=f'没找到斧镐/镐斧（{score:.2f}）')
                return
            core.click_at(pos[0], pos[1])
            time.sleep(0.6)
            # 确认工具环已关闭；没关说明这一下没选中，再点一次
            for _ in range(2):
                nxt = acts.find_axe(grab())
                if not nxt[0]:
                    break
                core.click_at(pos[0], pos[1])
                time.sleep(0.5)
            log_event('砍树', 'Tab 切到斧镐（%.2f），开始挥砍' % score)
            self.hud.set(status='砍树', detail=f'已切到斧镐（{score:.2f}），左键砍 4 次')
            # 点击前把游戏唤到前台，否则前几下只用于激活窗口、不会挥砍
            try:
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    focus_game()
                    time.sleep(0.2)
            except Exception:
                pass
            for i in range(4):
                if self.hud.stop_evt_check():
                    break
                core.click_at(*screen.px(1280, 800))   # 左键点按（按分辨率换算）
                time.sleep(1.2)               # 挥砍动画约 1 秒，间隔太短会被吞掉
            log_event('砍树', '左键挥砍 4 次完成')
            self.hud.set(status='砍树', detail='四次挥砍完成')
        finally:
            self.hud.on['chop'] = False


class GameWatchdog(threading.Thread):
    """游戏一关掉就自己收尾退出，不留一个看不见的进程在后台。

    用户口径：退出游戏后要能确定脚本没了 —— 所以窗口直接消失，
    并且先松开可能按住的 W/F/鼠标，避免影响别的程序。
    """

    GONE_LIMIT = 3        # 连续 3 次（约 6 秒）看不到游戏窗口就退出

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()

    def run(self):
        gone = 0
        time.sleep(4)                 # 启动初期给游戏窗口一点时间
        while not self.stop_evt.is_set():
            try:
                alive = core.find_game_hwnd() is not None
            except Exception:
                alive = True
            if alive:
                gone = 0
            else:
                gone += 1
                if gone >= self.GONE_LIMIT:
                    # 收尾必须"一定能走完"：重绘（UpdateWindow）在没有消息循环的
                    # 线程里会同步派发 WM_PAINT 卡住，实测因此退出不了 —— 所以
                    # 这里只改文字、不重绘，然后直接结束进程。
                    self.hud.status = '游戏已退出'
                    self.hud.detail = '脚本自动结束'
                    try:
                        core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
                        for vk in (0x46, 0x57, 0x41, 0x53, 0x44):
                            core.key_up(vk)
                    except Exception:
                        pass
                    time.sleep(2.0)
                    os._exit(0)
            time.sleep(2.0)


class FeedMonitor(threading.Thread):
    """体力为 0 时按 Z 进食。

    用户口径：**只按一次**。多按会白吃食物、浪费资源。
    所以按完就等恢复（最多等 RECOVER_WAIT 秒），期间绝不再按；
    等不到恢复就只提示"Z 里没食物"，不重试。
    """

    RECOVER_WAIT = 8.0      # 按完后等体力恢复的最长时间
    COOLDOWN = 15.0         # 两次进食之间的最小间隔（防抖）

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self.last_press = 0.0

    def run(self):
        while not self.stop_evt.is_set() and not stop_requested():
            if not self.hud.feed_on or not is_admin():
                time.sleep(0.5)
                continue
            worker = PICKUP.get('worker')
            if worker is not None and getattr(worker, 'reeling', False):
                time.sleep(0.5)          # 正在搏鱼，别按 Z 打断
                continue
            try:
                zero, score = stamina.is_zero(grab())
            except Exception:
                time.sleep(0.5)
                continue
            if zero is None:            # 模板缺失/槽位不可见
                time.sleep(0.3)
                continue

            if not zero:
                self.zeros = 0
                time.sleep(0.06)          # 快速轮询：0.12→0.06，反应快一倍
                continue

            # 连续 2 次判定为 0 才按（约 0.25 秒确认），避免一帧误判就吃
            self.zeros = getattr(self, 'zeros', 0) + 1
            if self.zeros < 2:
                time.sleep(0.06)
                continue
            self.zeros = 0
            # 体力为 0：冷却期内不再按
            now = time.time()
            if now - self.last_press < self.COOLDOWN:
                time.sleep(0.5)
                continue

            # 先确认游戏在前台，否则合成按键会被丢（"按了 Z 体力不变"）
            try:
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    focus_game()
                    time.sleep(0.08)      # 已在前台就不走这里；需要切回时缩短等待
            except Exception:
                pass
            core.tap(0x5A, 0.012)       # Z —— 只按一下，别长按（长按会连吃/进动画）
            self.last_press = now
            log_event('进食', '体力为 0，按 Z 进食（只按一次）')
            self.hud.set(detail='体力为 0，已按 Z 进食（只按一次）')

            # 等恢复；期间不再按 Z
            t0 = time.time()
            recovered = False
            while time.time() - t0 < self.RECOVER_WAIT:
                if not self.hud.feed_on or self.stop_evt.is_set():
                    break
                time.sleep(0.5)
                try:
                    z2, _ = stamina.is_zero(grab())
                except Exception:
                    continue
                if z2 is False:
                    recovered = True
                    break
            log_event('进食', '体力已恢复' if recovered else '按了 Z 仍为 0，可能没有食物')
            self.hud.set(detail=('体力已恢复' if recovered else
                                 '按了 Z 但体力仍是 0：快捷栏 Z 里可能没有食物，请补充'))


class JumpMonitor(threading.Thread):
    """看到右侧黄色跳跃按钮亮起就按空格（带冷却，避免连跳）。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self.last = 0.0

    JUMP_TH = 0.25      # 实测按钮亮起只有 0.31；0.72 是我设错了，永远不会触发

    def run(self):
        while not self.stop_evt.is_set() and not stop_requested():
            if not self.hud.on.get('jump'):
                time.sleep(0.2)
                continue
            try:
                img = grab()
                # 有对话框/输入框时绝对不能按空格：空格会被当成打字，
                # 这正是"一直在输入空格"的来源（2026-12-10 实测）。
                if ff.ui_blocked(img):
                    time.sleep(0.3)
                    continue
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    time.sleep(0.3)
                    continue
                ready, ratio = jump_ready(img)
            except Exception:
                time.sleep(0.3)
                continue
            now = time.time()
            if ready and ratio >= self.JUMP_TH:
                self.hits = getattr(self, 'hits', 0) + 1
            else:
                self.hits = 0
            # 连续 2 帧确认，避免一闪而过的黄色物误触发
            if self.hits >= 2 and now - self.last > 0.6:
                core.tap(0x20, 0.06)        # Space
                self.last = now
                log_event('跳跃', '按钮亮起（%.2f）已按空格' % ratio)
                self.hud.set(detail=f'跳跃按钮亮起（{ratio:.2f}）→ 空格')
            time.sleep(0.06)


class WalkHold(threading.Thread):
    """自动行走：开启后持续按住 W，关掉就松开。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self.held = False

    def run(self):
        while not self.stop_evt.is_set() and not stop_requested():
            want = bool(self.hud.on.get('walk'))
            if want and not self.held:
                # 游戏不在前台时按 W 没用：先右键一次把游戏唤到前台/取得控制权
                try:
                    if foreground_exe().lower() != CONFIG['target_exe'].lower():
                        focus_game()
                        time.sleep(0.1)
                except Exception:
                    pass
                core._mouse(0, 0, 0x0008)        # 右键按下
                time.sleep(0.05)
                core._mouse(0, 0, 0x0010)        # 右键抬起
                time.sleep(0.2)
                core.key_down(0x57)          # W
                self.held = True
                SELF_HELD['w'] = True
                log_event('行走', '右键唤前台后开始按住 W')
            elif not want and self.held:
                core.key_up(0x57)
                self.held = False
                SELF_HELD['w'] = False
            time.sleep(0.05)
        if self.held:
            core.key_up(0x57)
            SELF_HELD['w'] = False


# ---------- 悬浮窗 ----------

class Hud:
    def __init__(self):
        self.w = 470
        self.h = 168
        self.collapsed = False
        self.status = '未开始'
        self.detail = '装备钓竿 → 点「钓鱼」'
        self.lock = None            # (x,y,w,h) 屏幕坐标
        self.regions = []           # [(name, rect)]
        self._dirty = True
        self.running = False
        self.worker = None
        self.hwnd = None
        self.keys = load_keys()
        self.bind_mode = False
        self.bind_wait = False       # 只有点过某一行才进入"等待按键"
        self.bind_since = 0.0
        self.bind_target = ACTIONS[0][0]
        self.on = {k: False for k, _, _ in ACTIONS}
        self.feed_on = True
        self.font = self._mkfont(16, 600)
        self.font_s = self._mkfont(13, 400)
        self._proc = WNDPROC(self._wndproc)
        self._create()

    @staticmethod
    def _mkfont(height, weight):
        """建字体并**把句柄截断到 32 位**。

        GDI 句柄是 32 位的，函数只写 EAX，64 位下 RAX 的高 32 位是垃圾；
        ctypes 用 c_void_p 原样返回就会拿到 18446744073575997168 这种值，
        于是 SelectObject 失败、文字画不出来（实测：两个字体里必有一个坏）。
        """
        h = gdi32.CreateFontW(-height, 0, 0, 0, weight, 0, 0, 0, 134,
                              0, 0, 0, 0, 'Microsoft YaHei')
        return u32(h)

    def _create(self):
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = 'FishingHud'
        cls.hCursor = user32.LoadCursorW(None, 32512)
        cls.hbrBackground = u32(gdi32.CreateSolidBrush(COLORKEY))
        user32.RegisterClassW(ctypes.byref(cls))

        x, y = load_pos()
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            'FishingHud', '钓鱼', WS_POPUP | WS_VISIBLE,
            x, y, self.w, self.h, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, COLORKEY, 215,
                                          LWA_COLORKEY | LWA_ALPHA)
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetTimer(self.hwnd, 1, 120, None)

    def _draw_bind(self, hdc):
        """键位面板：每个动作一行，点一行再按键即可改绑。"""
        self._text(hdc, 12, 6, 200, 24, '键位设置', self.font, TEXT_MAIN)

        # 标题栏按钮必须保留：不画它们，那片区域会被当成标题栏，
        # 点击变成拖动窗口 —— 面板一开就"点不动"（2026-12-10 实测）
        for name, label in (('update', '更新'), ('tally', '统计'), ('log', '日志'), ('quit', '退出'), ('fold', '收起')):
            _off = {'fold': 62, 'quit': 122, 'log': 182, 'tally': 242, 'update': 302}[name]
            rx = self.w - _off
            rect = (rx, 5, 56, 22)
            round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
            self._text(hdc, rect[0] + 10, rect[1] + 2, 44, 18, label, self.font_s, 0xFFFFFF)
            self.regions.append((name, rect))

        tip = self.detail if self.bind_wait else '点一行，然后按下要绑的键'
        self._text(hdc, 12, 32, self.w - 24, 20, tip, self.font_s,
                   0xFFD54F if self.bind_wait else TEXT_DIM)

        y = 56
        for key, label, _ in ACTIONS:
            rect = (12, y, self.w - 24, 26)
            active = (key == self.bind_target and self.bind_wait)
            round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6,
                       BTN_OK if active else 0x2E2E2E)
            self._text(hdc, rect[0] + 10, rect[1] + 3, 200, 20,
                       ACTION_LABEL.get(key, key), self.font_s, 0xFFFFFF)
            kv = self.keys.get(key, 0)
            kname = key_name(kv) + (' ⚠' if kv in GAME_KEYS else '')
            self._text(hdc, rect[0] + rect[2] - 120, rect[1] + 3, 110, 20,
                       kname, self.font_s,
                       0xFFB74D if kv in GAME_KEYS else 0xB9BEC7)
            self.regions.append(('bind:' + key, rect))
            y += 30

        bw = (self.w - 40) // 2
        rect = (12, y + 4, bw, 26)
        round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
        self._text(hdc, rect[0] + 10, rect[1] + 3, bw - 14, 20, '恢复默认', self.font_s, 0xFFFFFF)
        self.regions.append(('bind:__reset', rect))

        rect2 = (rect[0] + bw + 12, rect[1], bw, 26)
        round_fill(hdc, rect2[0], rect2[1], rect2[2], rect2[3], 6, BTN_OK)
        self._text(hdc, rect2[0] + 10, rect2[1] + 3, bw - 14, 20, '完成', self.font_s, 0xFFFFFF)
        self.regions.append(('bind:__done', rect2))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == 0x0232:                  # WM_EXITSIZEMOVE：拖动结束，记下位置
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            save_pos(r.left, r.top)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_TIMER:
            # 没变化就不重绘：减少重绘次数，闪烁概率随之下降
            self._dirty = False
            user32.InvalidateRect(hwnd, None, False)   # 双缓冲下重绘无闪烁，保证按钮区域始终是最新的
            return 0
        if msg == WM_LBUTTONDOWN:
            x = (lp & 0xFFFF)
            y = ((lp >> 16) & 0xFFFF)
            if x > 0x7FFF:
                x -= 0x10000
            if y > 0x7FFF:
                y -= 0x10000
            self._click(x, y)
            return 0
        if msg == WM_NCHITTEST:
            # 拖动只认**左上角那个握柄**（画出来的 ⠿ 区域），其余全部 HTCLIENT。
            # 以前用"按钮区域之外都算标题栏"，区域没画好时整窗变拖动区，
            # 点击全部失效；握柄是固定坐标，与绘制无关。
            sx = lp & 0xFFFF
            sy = (lp >> 16) & 0xFFFF
            if sx > 0x7FFF:
                sx -= 0x10000
            if sy > 0x7FFF:
                sy -= 0x10000
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            cx, cy = sx - r.left, sy - r.top
            if 6 <= cx <= 42 and 4 <= cy <= 30:
                return HTCAPTION        # 握柄：拖动窗口
            return HTCLIENT
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        user32.BeginPaint(hwnd, ctypes.byref(ps))
        # 双缓冲：全部画在内存 DC，最后一次 BitBlt 上屏（防分层窗口局部重绘闪烁）
        mem = u32(gdi32.CreateCompatibleDC(ps.hdc))
        bmp = u32(gdi32.CreateCompatibleBitmap(ps.hdc, self.w, self.h))
        old_bmp = u32(gdi32.SelectObject(mem, bmp))
        hdc = mem
        try:
            round_fill(hdc, 0, 0, self.w, self.h, 12, PANEL_BG)
            gdi32.SetBkMode(hdc, TRANSPARENT)

            if self.collapsed:
                self._text(hdc, 10, 6, self.w - 20, 22, f'🎣 {self.status}', self.font_s, TEXT_MAIN)
                self.regions = [('expand', (0, 0, self.w, self.h))]
                return

            # 拖动握柄（坐标与 WM_NCHITTEST 里一致：x 6..42, y 4..30）
            round_fill(hdc, 6, 4, 36, 26, 6, 0x2E2E2E)
            self._text(hdc, 10, 6, 30, 22, '⠿', self.font, 0x9AA3AD)

            self._text(hdc, 50, 6, self.w - 60, 24, self.status, self.font, TEXT_MAIN)
            self._text(hdc, 50, 32, self.w - 60, 20, self.detail, self.font_s, TEXT_DIM)
            if self.lock:
                lx, ly, lw, lh = self.lock
                self._text(hdc, 12, 52, self.w - 24, 20,
                           f'YOYO 锁定 ({lx},{ly}) {lw}x{lh}', self.font_s, 0x4FC3F7)

            self.regions = []

            if self.bind_mode:
                _trace('paint: bind_mode=True h=%d' % self.h)
                self._draw_bind(hdc)
                return
            _trace('paint: 普通 h=%d bind=%s' % (self.h, self.bind_mode))

            # 标题栏：统计 / 日志 / 退出 / 收起
            for name, label in (('update', '更新'), ('tally', '统计'), ('log', '日志'), ('quit', '退出'), ('fold', '收起')):
                rx = self.w - {'fold': 62, 'quit': 122, 'log': 182, 'tally': 242, 'update': 302}[name]
                rect = (rx, 5, 56, 22)
                round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
                self._text(hdc, rect[0] + 10, rect[1] + 2, 44, 18, label, self.font_s, 0xFFFFFF)
                self.regions.append((name, rect))

            # 三组按钮
            for gi, (gname, keys) in enumerate(GROUPS):
                gy = ROW_Y0 + gi * ROW_H
                self._text(hdc, 12, gy + 6, GROUP_LABEL_W, 18, gname + '|', self.font_s, 0x7F8A99)
                for ci, key in enumerate(keys):
                    label = ACTION_LABEL.get(key, '键位')
                    ready = True if key == 'keys' else dict((k, r) for k, _, r in ACTIONS)[key]
                    bx = BTN_X0 + ci * (BTN_ROW_W + BTN_GAP)
                    rect = (bx, gy, BTN_ROW_W, BTN_ROW_H)
                    on = self.on.get(key, False)
                    if key == 'keys':
                        color = BTN_ALT
                    else:
                        color = BTN_OK if on else (0x3A3A3A if ready else 0x282828)
                    round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 7, color)
                    text = label if key == 'keys' else '%s %s' % (label, key_name(self.keys.get(key, 0)))
                    self._text(hdc, rect[0] + 7, rect[1] + 4, BTN_ROW_W - 10, 20, text,
                               self.font_s, 0xFFFFFF if ready else 0x878D96)
                    self.regions.append((key, rect))

            gdi32.BitBlt(ps.hdc, 0, 0, self.w, self.h, mem, 0, 0, SRCCOPY)
        finally:
            gdi32.SelectObject(mem, old_bmp)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _hit_button(self, lp):
        if not self.regions:
            return True      # 还没画过：先当客户区，别让整窗变成拖动区
        """lParam 是屏幕坐标，换算成客户区后判断是否落在按钮上。"""
        sx = lp & 0xFFFF
        sy = (lp >> 16) & 0xFFFF
        if sx > 0x7FFF:
            sx -= 0x10000
        if sy > 0x7FFF:
            sy -= 0x10000
        r = RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        cx, cy = sx - r.left, sy - r.top
        if self.collapsed:
            return True
        for _, (rx, ry, rw, rh) in self.regions:
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                return True
        return False

    def _text(self, hdc, x, y, w, h, s, font, color):
        """用 DrawTextW 画字。

        实测：同一 DC 上 `TextOutW` 恒定返回 0（一个像素都不画），
        而 `DrawTextW` 返回文字高度、正常渲染 —— 所以统一走 DrawTextW。
        """
        gdi32.SelectObject(hdc, font)
        gdi32.SetTextColor(hdc, color)
        r = RECT(x, y, x + w, y + h)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(r),
                         DT_LEFT | DT_SINGLELINE | DT_VCENTER)

    def _click(self, x, y):
        if self.collapsed:
            self.collapsed = False
            user32.SetWindowPos(self.hwnd, -1, 0, 0, self.w, self.h, 0x0006)
            return
        for name, (rx, ry, rw, rh) in self.regions:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                if name == 'bind:__done':
                    self.set_bind_mode(False)
                    self.invalidate()
                    return
                if name == 'bind:__reset':
                    self.keys = dict(DEFAULT_KEYS)
                    save_keys(self.keys)
                    self.set(detail='键位已恢复默认 F2–F8')
                    self.invalidate()
                    return
                if name.startswith('bind:'):
                    self.bind_target = name.split(':', 1)[1]
                    self.bind_wait = True          # 必须点了行才等按键
                    self.bind_since = time.time()
                    self.set(detail='请按下要绑定的键…（Esc 取消）')
                    self.invalidate()
                    return
                if name == 'fold':
                    self.collapsed = True
                    user32.SetWindowPos(self.hwnd, -1, 0, 0, self.w, 34, 0x0006)
                elif name == 'quit':
                    log_event('系统', '点「退出」，脚本结束')
                    try:
                        with open(os.path.join(LOG_DIR, '统计.log'), 'a',
                                  encoding='utf-8') as f:
                            f.write(tally_digest() + '\n\n')
                    except Exception:
                        pass
                    try:
                        clear_stuck_input()
                    except Exception:
                        pass
                    os._exit(0)
                elif name == 'log':
                    try:
                        open_logs()
                    except Exception as e:
                        self.set(detail='打开日志失败: %s' % e)
                elif name == 'update':
                    try:
                        open_update(self)
                    except Exception as e:
                        self.set(detail='打开更新窗失败: %s' % e)
                elif name == 'tally':
                    log_event('系统', '统计: 命中按钮')
                    try:
                        open_tally(self)
                    except Exception as e:
                        self.set(detail='打开统计窗失败: %s' % e)
                elif name == 'keys':
                    try:
                        open_keys(self)
                    except Exception as e:
                        self.set(detail='打开键位窗失败: %s' % e)
                elif name in self.on:
                    self.toggle_action(name)
                return

    def invalidate(self):
        """请求重绘。

        绝对不能在非 UI 线程里调 UpdateWindow：它同步等待 WM_PAINT 处理完，
        而 UI 线程若正在等这个线程就会**互锁**，表现为界面卡死、点击无反应
        （2026-12-10 实测：接线热键线程调用后整个面板冻结）。
        只投递 InvalidateRect，由消息循环自己安排重绘。
        """
        self._dirty = True
        user32.InvalidateRect(self.hwnd, None, False)

    def stop_evt_check(self):
        """给一次性动作（砍树）用：停止条件。"""
        if stop_requested():
            return True
        return bool(self.worker and self.worker.stop_evt.is_set())

    def set_bind_mode(self, on):
        """进入键位面板时把窗口拉高，否则动作行会被裁掉。"""
        self.bind_mode = on
        self.bind_wait = False
        self.h = BIND_H if on else NORMAL_H      # 绘制和窗口尺寸必须同步改
        user32.SetWindowPos(self.hwnd, -1, 0, 0, self.w, self.h, 0x0006)
        # 改变尺寸后必须强制整窗重画：否则新出来的下半部分永远不被绘制，
        # 屏幕上只有旧的大小内容（实测：窗口 342 高，但只显示 168 那块）。
        user32.InvalidateRect(self.hwnd, None, True)
        user32.RedrawWindow(self.hwnd, None, None, 0x0185)   # INVALIDATE|ERASE|FRAME|ALLCHILDREN
        user32.UpdateWindow(self.hwnd)                       # 这里是 UI 线程，安全

    def toggle_action(self, act):
        """一个键/一次点击 = 开或关（开始与停止合并）。"""
        if act not in self.on:
            return
        if act == 'fishing':
            if self.on[act]:
                self.on[act] = False
                self.stop()
            else:
                self.start()
                self.on[act] = self.running
            return
        if act == 'pickup':
            self.on[act] = not self.on[act]
            if self.on[act]:
                pickup_on(self)
                self.set(detail='拾取：开')
            else:
                pickup_off()
                self.set(detail='拾取：关')
            return
        if act == 'feed':
            self.on[act] = not self.on[act]
            self.feed_on = self.on[act]
            self.set(detail=f'进食：{"开" if self.on[act] else "关"}')
            return
        if act == 'walk':
            self.on[act] = not self.on[act]
            log_event('行走', '开（持续按 W）' if self.on[act] else '关')
            self.set(detail=f'自动行走：{"开（持续 W）" if self.on[act] else "关"}')
            return
        if act == 'jump':
            self.on[act] = not self.on[act]
            log_event('跳跃', '自动跳跃：' + ('开' if self.on[act] else '关'))
            self.set(detail=f'自动跳跃：{"开" if self.on[act] else "关"}')
            return
        if act == 'catch':
            self.on[act] = not self.on[act]
            self.set(detail=f'自动捕捉：{"开（标记出现即点击）" if self.on[act] else "关"}')
            return
        if act == 'chop':
            if self.on.get(act):
                return
            self.on[act] = True
            self.set(detail='砍树：Tab 切斧镐 → 按 F 砍 4 下')
            ChopRoutine(self).start()
            return
        if act == 'water':
            if self.on.get(act):
                self.on[act] = False
                self.set(detail='浇水：关')
                self.invalidate()
                return
            self.on[act] = True
            self.set(detail='浇水：Tab 切洒水桶 → 每 0.2s 点一次')
            WaterRoutine(self).start()
            return
        # 砍树 / 捕捉：占位
        ready = dict((k, r) for k, _, r in ACTIONS)[act]
        if not ready:
            self.on[act] = False
            self.set(detail=f'{ACTION_LABEL[act]}：功能待完善')
            return
        self.on[act] = not self.on[act]

    def apply_bind(self, vk):
        if vk == 0x1B:                      # Esc 退出绑定
            self.bind_mode = False
            self.bind_wait = False
            self.invalidate()
            return
        # 冲突检查：同一个键不能绑给两个动作
        for other, kv in self.keys.items():
            if other != self.bind_target and kv == vk:
                self.set(detail='该键已被「%s」占用，请换一个'
                         % ACTION_LABEL.get(other, other))
                self.bind_wait = False
                self.invalidate()
                return
        self.bind_wait = False
        log_event('系统', '键位 %s: %s -> %s' % (
            ACTION_LABEL.get(self.bind_target, self.bind_target),
            key_name(self.keys.get(self.bind_target, 0)), key_name(vk)))
        self.keys[self.bind_target] = vk
        save_keys(self.keys)
        self.set(detail=f'{ACTION_LABEL[self.bind_target]} → {key_name(vk)}（已保存）')
        self.invalidate()

    def set(self, status=None, detail=None):
        if status is not None and status != self.status:
            self.status = status
            self._dirty = True
        if detail is not None and detail != self.detail:
            self.detail = detail
            self._dirty = True

    def start(self):
        if self.running:
            return
        if not is_admin():
            self.set(detail='不是管理员，键鼠会被游戏丢弃')
            return
        self.worker = Worker(self)
        PICKUP['worker'] = self.worker
        self.worker.start()
        self.running = True
        self.on['fishing'] = True
        pickup_on(self)
        self.set(status='钓鱼中')

    def stop(self):
        if self.worker:
            self.worker.stop_evt.set()
        self.running = False
        self.on['fishing'] = False
        pickup_off()
        clear_stuck_input()     # 停的时候也强制松一次，避免留下卡住的左键
        self.set(status='已停止')

    def toggle_pickup(self):
        if PICKUP['th'] is not None:
            pickup_off()
            self.set(detail='自动拾取已关闭')
        else:
            pickup_on(self)
            self.set(detail='自动拾取已开启')

    def auto_lock(self):
        img = grab()
        box = find_fish(img)
        if box:
            self.lock = box
            self.set(detail='已自动锁定鱼影')
        else:
            self.set(detail='没找到鱼影，靠近水面再试')


# ---------- 自动拾取 ----------


def pickup_on(hud):
    _ap._log = log_event        # 拾取线程也写同一个分类日志
    """启动自动拾取（按住 F 批量收）。幂等。"""
    if PICKUP['th'] is not None and PICKUP['th'].is_alive():
        return

    def on_event(n, box):
        hud.set(detail=f'自动拾取 {n} 次（框 {box}）')
        # 拾取/采摘也要计入统计：捡完等卡片出来再 OCR 一次
        # （海胆、贝壳这类赶海物都是走 F 拾取，不走金色徽标）
        def _grab_and_read():
            time.sleep(0.9)
            try:
                im = grab()
            except Exception:
                return
            read_harvest_async(im, 'pick_%d' % n, hud)
        threading.Thread(target=_grab_and_read, daemon=True).start()

    def busy():
        # 砍树整套动作期间（切工具 + 挥 4 下）也让路：
        # 树一倒就会掉东西，掉落物立刻触发拾取，结果变成一边砍一边捡。
        # 等砍完（on['chop'] 由 ChopRoutine 的 finally 复位）再恢复拾取。
        if hud.on.get('chop'):
            return True
        # 收线时也要让路
        return bool(getattr(PICKUP.get('worker'), 'reeling', False))

    PICKUP['th'] = AutoPickup(
        on_event=on_event,
        pause_when=busy,
    )
    PICKUP['th'].start()


def pickup_off():
    if PICKUP['th'] is not None:
        PICKUP['th'].stop_evt.set()
        PICKUP['th'] = None


def corner_gold(img):
    """右下角区域的金色像素占比（咬钩提示会整块变亮黄）。"""
    x1, y1, x2, y2 = CORNER
    roi = img[max(y1 - PAD, 0):y2 + PAD, max(x1 - PAD, 0):x2 + PAD]
    if roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    gold = (h > 20) & (h < 40) & (s > 120) & (v > 150)
    return float(gold.mean())


class Worker(threading.Thread):
    def __init__(self, hud):
        super().__init__(daemon=True)
        self.hud = hud
        self.stop_evt = threading.Event()
        self.det = BiteDetector(conf=CONFIG['conf'])
        self.reeling = False          # 收线时让自动拾取让路

    def hold(self, down):
        core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN if down else core.MOUSEEVENTF_LEFTUP)

    def click(self):
        self.hold(True)
        time.sleep(0.03)
        self.hold(False)

    def cast(self):
        box = self.hud.lock
        if not box:
            box = find_fish(grab())
            if box:
                self.hud.lock = box
        if box:
            px = box[0] + box[2] // 2
            py = box[1] + box[3] // 2
        else:
            px, py = 1280, 800
        user32.SetCursorPos(int(px), int(py))
        time.sleep(0.1)
        self.hold(True)
        time.sleep(CONFIG['cast_hold'])
        self.hold(False)
        return box is not None

    def watch_catch(self, base):
        """收线后盯左侧鱼名卡片，判断是否真的上鱼。"""
        sec = CONFIG['catch_check_sec']
        t0 = time.time()
        best = 0.0
        after = None
        best_frame = None
        self._best_text = 0
        global _LAST_FRAME
        while time.time() - t0 < sec:
            if self.stop_evt.is_set() or stop_requested():
                break
            im = grab()
            cur = bl_crop(im)
            r = bl_ratio(base, cur)
            # 卡片判据：左侧出现"白色文字量"最多的那一帧才是卡片帧。
            # 只按"变化最大"挑帧会挑到云/水波变化的帧（实测存下来是沙地）。
            _x1, _y1, _x2, _y2 = BL
            w = text_pixels(im[_y1:_y2, _x1:_x2])   # 必须用彩色原图区域，cur 是灰度
            if w > getattr(self, '_best_text', 0) or r > best:
                if w > getattr(self, '_best_text', 0):
                    self._best_text = w
                    best_frame = im
                best = max(best, r)
            after = im
            time.sleep(0.12)
        # 存"变化最大"的那一帧，不是最后一帧（最后一帧卡片早没了）
        _LAST_FRAME = best_frame if best_frame is not None else after
        try:
            d = os.path.join(RUN_DIR, 'reel_debug')
            os.makedirs(d, exist_ok=True)
            ts = time.strftime('%H%M%S')
            cv2.imencode('.jpg', base)[1].tofile(os.path.join(d, f'bl_{ts}_before.jpg'))
            if after is not None:
                cv2.imencode('.jpg', bl_crop(after))[1].tofile(
                    os.path.join(d, f'bl_{ts}_after.jpg'))
            with open(os.path.join(d, 'catch.log'), 'a', encoding='utf-8') as f:
                f.write(f'{ts} 变化={best:.4f} 白字={getattr(self, "_best_text", 0)}\n')
        except Exception:
            pass
        # 卡片白字量才是最可靠的"上鱼"证据：卡片一出现白字就上千，
        # 而"左侧变化比"会被云/水波干扰（实测真上鱼 0.18 被误判成没上鱼）。
        txt = getattr(self, '_best_text', 0)
        return (txt >= 350) or (best >= CATCH_TH), best, txt

    def is_reel(self, img):
        """右下角是否处于"收线轮"状态（即正在搏鱼）。"""
        if TPL_REEL is None:
            return False
        return corner_score(img, TPL_REEL) >= TPL_TH

    def is_hook(self, img):
        """右下角是否弹出"金圈鱼钩"——鱼咬钩了，必须点一下左键才能开始收线。

        为什么不用模板匹配：这个图标咬钩时会**点亮放大**（有动画），
        定尺寸模板只能给 0.71（阈值 0.72 差一点），实测直接漏判。
        改用金色占比，实拍分离度极大：
          待机 0.004 / 咬钩 0.474~0.498 / 咬钩结束 0.002
        """
        if img is None:
            return False
        return corner_gold(img) >= BITE_GOLD


    def run(self):
        """状态机：**只有右下角从"鱼竿"变成"收线轮"时才动作**，变回去立刻停手。

        用户口径：只在识别到那块变化时才执行操作，其余时候一次都不点。
        """
        caught_total = 0
        idle_frames = 0
        reel_hits = 0
        holding = False
        last_red = None
        seq_dir = None
        seq_last = 0.0
        seq_n = 0
        dbg_log = None
        base_bl = None
        last_clicks = 0
        diag_last = 0.0
        armed = True
        clear_frames = 0

        def release():
            nonlocal holding
            if holding:
                self.hold(False)
                holding = False

        while not self.stop_evt.is_set() and not stop_requested():
            img = grab()
            block = ff.ui_blocked(img)
            if block:
                release()
                self.hud.set(status='已停手', detail=f'{block}，不在这种界面按键')
                log_event('钓鱼', '停手：%s' % block)
                break
            if foreground_exe().lower() != CONFIG['target_exe'].lower():
                # 如果前台是**我们自己的 HUD**（点了按钮/日志窗），不能说"游戏不在前台"：
                # 那会把正在进行的收线直接打断（实测：进入收线当秒就停手）。
                # 这种情况只把前台抢回游戏，不中断状态。
                if is_self_foreground():
                    focus_game()
                elif not focus_game():
                    release()
                    self.hud.set(detail='已暂停：游戏不在前台，切回来自动继续')
                    if time.time() - getattr(self, '_pause_log', 0) > 5:
                        self._pause_log = time.time()
                        log_event('钓鱼', '暂停：游戏不在前台（切回自动继续）')
                    time.sleep(0.2)      # 0.5→0.2，切回来更快接上
                    continue

            # 玩家自己在按（按住左键瞄准蓄力、或在走 W/A/S/D）时，一律不碰输入设备
            # —— 否则会打断蓄力/误抛竿。等玩家松手再继续。
            if not holding and user_busy():
                reel_hits = 0
                self.hud.set(status='待命中（你在操作）',
                             detail='你按住/在走，脚本不插手')
                time.sleep(0.08)
                continue

            # 一帧同时算出两种状态，避免重复匹配
            reel = self.is_reel(img)
            hook = self.is_hook(img)
            # 收线轮或咬钩提示，连续 2 帧才算真的进入这一竿（防单帧误判）
            # 一次上钩结束后，必须连续 6 帧完全没有徽标才允许再开一轮，
            # 否则徽标残留的那几帧会被当成"新咬钩"重复点击 ——
            # 表现就是 12.5s 起竿后 14s / 15s 又甩了两次竿（实测 2026-12-10）。
            if not (reel or hook):
                clear_frames += 1
                if clear_frames >= 6:
                    armed = True
            else:
                clear_frames = 0
            reel_hits = reel_hits + 1 if ((reel or hook) and armed) else 0
            reeling = reel_hits >= 2

            if not reeling:
                if not self.reeling:
                    # 诊断：每 5 秒记一次"看到了什么分"，用来判断为什么没进收线
                    now3 = time.time()
                    if now3 - diag_last > 5.0:
                        diag_last = now3
                        try:
                            sc = corner_score(img, TPL_REEL) if TPL_REEL is not None else -1
                        except Exception:
                            sc = -1
                        log_event('钓鱼', '待命中：收线轮得分 %.2f（阈值 %.2f）' % (sc, TPL_TH))
                if self.reeling:
                    idle_frames += 1
                    # 收线轮图标只在进收线那一下闪一下，之后常常认不到（实测 0.36）。
                    # 原来 3 帧就判"本竿结束"，相当于只按了 0.3 秒就松手，鱼必跑。
                    # 改成 12 帧（约 1.6 秒）都没任何信号才算结束。
                    if idle_frames >= 12:
                        release()
                        self.reeling = False
                        armed = False
                        clear_frames = 0
                        self.hud.set(status='收线结束', detail='判断是否上鱼…')
                        if dbg_log:
                            dbg_log.close()
                            dbg_log = None
                        if base_bl is not None:
                            caught, ratio, txt = self.watch_catch(base_bl)
                            img_frame = _LAST_FRAME
                            if caught:
                                caught_total += 1
                                shot = save_harvest(img_frame)
                                read_harvest_async(img_frame, shot, self.hud)
                                log_event('钓鱼', '上鱼！累计 %d 条（变化 %.1f%%，白字 %d，卡片 %s）'
                                          % (caught_total, ratio * 100, txt, shot))
                                self.hud.set(status=f'上鱼！累计 {caught_total} 条',
                                             detail='正在识别获得物品…')
                            else:
                                log_event('钓鱼', '没上鱼（卡片变化 %.1f%%，白字 %d）' % (ratio * 100, txt))
                                self.hud.set(status='没上鱼',
                                             detail=f'左侧变化 {ratio:.1%}；等下一竿')
                        base_bl = None
                else:
                    self.hud.set(status='待命中（不点击）',
                                 detail='等你抛竿；右下角出现收线轮才开始')
                time.sleep(0.06)
                continue

            # ---- 进入收线状态 ----
            idle_frames = 0
            if not self.reeling:
                self.reeling = True
                log_event('钓鱼', '进入收线（%s）' % ('咬钩提示' if hook else '收线轮'))
                self.hud.set(status='收线中', detail='白/黄=长按，红=高频点按')
                base_bl = bl_crop(img)
                time.sleep(0.05)
                base_bl = bl_crop(grab()) if base_bl is None else base_bl
                if hook:
                    # 咬钩提示：必须先点一下左键才开始收线，点完再按住
                    self.click()
                    time.sleep(0.08)
                    self.click()
                else:
                    self.click()             # 起竿单击
                self.hold(True)              # 立刻按住
                holding = True
                seq_dir = os.path.join(RUN_DIR, 'reel_debug',
                                       f'seq_{time.strftime("%H%M%S")}')
                os.makedirs(seq_dir, exist_ok=True)
                dbg_log = open(os.path.join(RUN_DIR, 'reel_debug',
                                            'reel.log'), 'a', encoding='utf-8')
                dbg_log.write(f'--- {time.strftime("%H:%M:%S")} 进入收线 ---\n')
                last_red = None
                seq_last = 0.0
                seq_n = 0
                continue

            now = time.time()
            if now - seq_last >= 0.2:
                seq_last = now
                ok, buf = cv2.imencode('.jpg', cv2.resize(img, (960, 540)),
                                       [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                if ok and seq_dir:
                    buf.tofile(os.path.join(seq_dir, f'{seq_n:03d}.jpg'))
                seq_n += 1

            is_red, red_len = red_line(img)
            if is_red != last_red and dbg_log:
                dbg_log.write(f'{time.strftime("%H:%M:%S")} red={is_red} '
                              f'len={red_len:.0f} act={"tap" if is_red else "hold"}\n')
                dbg_log.flush()
                last_red = is_red

            if is_red:
                release()
                self.click()
                last_clicks += 1
                self.hud.set(status='收线：红线高频点按', detail=f'第 {last_clicks} 次')
                time.sleep(CONFIG['red_tap'])
            else:
                if not holding:
                    self.hold(True)
                    holding = True
                self.hud.set(status='收线：长按', detail='线白/黄，保持长按')
                time.sleep(CONFIG['hold_tick'])

        release()
        if dbg_log:
            dbg_log.close()
        self.reeling = False


SELF_HELD = {'w': False, 'lmb': False}   # 脚本自己按住的键/鼠标


def user_busy():
    """玩家自己正在按键/按鼠标 —— 这时候一眼都不要碰输入设备。

    实测踩过：玩家按住左键蓄力瞄准抛竿时，脚本以为在收线，发 LEFTUP 把
    蓄力打断了，抛出去位置不对，白费一次瞄准。
    """
    try:
        if user32.GetAsyncKeyState(0x01) & 0x8000:      # 左键
            return True
        if user32.GetAsyncKeyState(0x02) & 0x8000:      # 右键
            return True
        if not SELF_HELD.get('lmb', False):
            if user32.GetAsyncKeyState(0x01) & 0x8000:   # 左键
                return True
        for vk in (0x57, 0x41, 0x53, 0x44):             # W A S D
            if vk == 0x57 and SELF_HELD['w']:
                continue          # W 是我们自己按的（自动行走），不算玩家操作
            if user32.GetAsyncKeyState(vk) & 0x8000:
                return True
    except Exception:
        pass
    return False


# ---------- 分类日志 ----------

LOG_DIR = os.path.join(HERE, '_runs', 'logs')


def log_event(cat, text):
    """每个品类一个文件，另写一份汇总。查看：_运行记录\\日志\\<品类>.log"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(os.path.join(LOG_DIR, cat + '.log'), 'a', encoding='utf-8') as f:
            f.write('%s\t%s\n' % (ts, text))
        with open(os.path.join(LOG_DIR, '全部.log'), 'a', encoding='utf-8') as f:
            f.write('%s\t[%s] %s\n' % (ts, cat, text))
    except Exception:
        pass


_LAST_FRAME = None


def save_harvest(img):
    """把左侧收获卡片裁下来存盘，方便事后核对获得了什么。返回文件名。"""
    if img is None:
        return '(无帧)'
    try:
        d = os.path.join(HERE, '_runs', '收获')
        os.makedirs(d, exist_ok=True)
        name = time.strftime('%H%M%S') + '.png'
        crop = img[BL[1]:BL[3], BL[0]:BL[2]]
        cv2.imencode('.png', crop)[1].tofile(os.path.join(d, name))
        return name
    except Exception:
        return '(保存失败)'


def read_harvest_async(img, shot, hud):
    """OCR 读左侧卡片的物品名/数量。OCR 要 1–3 秒，放线程里做，不卡主循环。"""
    def work():
        try:
            import ocr_util
            # 卡片出现时间不定（实测常晚于收线 1~3 秒），所以先"等卡片"：
            # 每 0.12 秒抓一帧，看左侧白字像素，一超过 350 就认定卡片来了。
            best_img, best_w = img, 0
            if img is not None:
                x1, y1, x2, y2 = BL
                best_w = text_pixels(img[y1:y2, x1:x2])
            deadline = time.time() + 4.0
            while best_w < 350 and time.time() < deadline:
                time.sleep(0.12)
                try:
                    if foreground_exe().lower() != CONFIG['target_exe'].lower():
                        continue          # 游戏不在前台就别抓，否则会认到桌面文字
                    im2 = grab()
                except Exception:
                    break
                x1, y1, x2, y2 = BL
                w2 = text_pixels(im2[y1:y2, x1:x2])
                if w2 > best_w:
                    best_w, best_img = w2, im2
            text, score, _ = ocr_util.ocr_region(best_img, BL)
        except Exception as e:
            text, score = '', 0.0
            log_event('收获', 'OCR 失败: %s' % e)
            return
        text = (text or '').strip()
        if text:
            tier = rtab.tier_of(text)      # 按名字查品质表，不依赖卡片颜色
            bgr, info = (0, 0, 0), {}
            try:
                lines = ocr_util.ocr_lines(best_img, BL)
                # 品质由名字决定（卡片上看不出稀有度，实测确认）
            except Exception as e:
                log_event('收获', '判色失败: %s' % e)
            tally_add(tier, text)
            log_event('收获', '%s ［%s］（置信度 %.2f，卡片 %s）'
                      % (text, rtab.label(tier), score, shot))
            hud.detail = '获得：%s（%s）' % (text, rtab.label(tier))
        else:
            log_event('收获', '没认出文字（卡片 %s）' % shot)
            hud.detail = '获得物品（未识别），见卡片 %s' % shot

    threading.Thread(target=work, daemon=True).start()


def clear_stuck_input():
    """清掉可能卡住的按键状态。

    实测踩过：在"按住左键"的瞬间把进程 kill 掉，左键会**永久停在按下状态**；
    此后游戏认为左键一直按着，再发 LEFTDOWN 不产生任何新事件 —— 表现为
    "长按完全没反应"。所以每次启动/停止都强制松开一次。
    """
    try:
        core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
        for vk in (0x46, 0x57, 0x41, 0x53, 0x44):   # F W A S D
            core.key_up(vk)
    except Exception:
        pass



# ---------- 独立日志窗 ----------

LOG_CATS = ['全部', '钓鱼', '砍树', '捕捉', '赶海', '拾取', '进食', '行走', '跳跃']
LOG_LINES = 22
LOG_LINE_H = 20


class LogWindow:
    """独立日志窗口：左侧品类标签，右侧最近内容，滚轮翻页，每秒自动刷新。"""

    def __init__(self, x=520, y=200):
        self.w = 780
        self.h = 470
        self.x = x
        self.y = y
        self.cat = '全部'
        self.scroll = 0
        self.lines = []
        self.regions = []
        self.hwnd = None
        self.font = u32(gdi32.CreateFontW(-15, 0, 0, 0, 500, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self.font_s = u32(gdi32.CreateFontW(-13, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self._proc = WNDPROC(self._wndproc)
        self._create()
        self.reload()

    def _create(self):
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = 'FishingLog'
        cls.hCursor = user32.LoadCursorW(None, 32512)
        cls.hbrBackground = u32(gdi32.CreateSolidBrush(COLORKEY))
        user32.RegisterClassW(ctypes.byref(cls))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            'FishingLog', '日志', WS_POPUP | WS_VISIBLE,
            self.x, self.y, self.w, self.h, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, COLORKEY, 242,
                                          LWA_COLORKEY | LWA_ALPHA)
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetTimer(self.hwnd, 2, 800, None)

    def reload(self):
        name = '全部' if self.cat == '全部' else self.cat
        path = os.path.join(LOG_DIR, name + '.log')
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                all_lines = f.read().splitlines()
        except Exception:
            all_lines = ['（还没有日志：' + path + '）']
        self.lines = all_lines[-400:]
        self.scroll = max(0, len(self.lines) - LOG_LINES)

    def _text(self, hdc, x, y, w, h, s, font, color):
        r = RECT(x, y, x + w, y + h)
        gdi32.SetTextColor(hdc, color)
        gdi32.SelectObject(hdc, font)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(r), DT_LEFT | DT_VCENTER | DT_SINGLELINE)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        user32.BeginPaint(hwnd, ctypes.byref(ps))
        hdc = ps.hdc
        try:
            round_fill(hdc, 0, 0, self.w, self.h, 12, PANEL_BG)
            gdi32.SetBkMode(hdc, TRANSPARENT)
            self.regions = []

            self._text(hdc, 14, 6, 200, 22, '日志 · ' + self.cat, self.font, TEXT_MAIN)
            for name, label in (('__reload', '刷新'), ('__close', '关闭')):
                rx = self.w - 62 if name == '__close' else self.w - 122
                rect = (rx, 5, 56, 22)
                round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
                self._text(hdc, rect[0] + 10, rect[1] + 2, 44, 18, label, self.font_s, 0xFFFFFF)
                self.regions.append((name, rect))

            # 左侧品类
            y = 36
            for c in LOG_CATS:
                rect = (12, y, 108, 26)
                color = BTN_OK if c == self.cat else 0x333333
                round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, color)
                self._text(hdc, rect[0] + 12, rect[1] + 3, 90, 20, c, self.font_s,
                           0xFFFFFF if c == self.cat else 0xB9BEC7)
                self.regions.append(('cat:' + c, rect))
                y += 30

            # 右侧内容
            x0, y0, x1 = 132, 36, self.w - 12
            round_fill(hdc, x0 - 4, y0 - 4, x1 - x0 + 8, LOG_LINES * LOG_LINE_H + 8, 8, 0x141414)
            for i in range(LOG_LINES):
                idx = self.scroll + i
                if idx >= len(self.lines):
                    break
                line = self.lines[idx]
                color = TEXT_MAIN
                if '[捕捉]' in line or '捕捉' in line[:30]:
                    color = 0xFFD54F
                elif '上鱼' in line:
                    color = 0x81C784
                elif '没上鱼' in line or '没找到' in line:
                    color = 0xE57373
                self._text(hdc, x0, y0 + i * LOG_LINE_H, x1 - x0, LOG_LINE_H,
                           line[:120], self.font_s, color)

            total = len(self.lines)
            info = '第 %d/%d 行 · 滚轮翻页' % (min(self.scroll + LOG_LINES, total), total)
            self._text(hdc, x0, self.h - 26, x1 - x0, 20, info, self.font_s, TEXT_DIM)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_TIMER:
            self.reload()
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == 0x020A:                       # WM_MOUSEWHEEL
            delta = (wp >> 16) & 0xFFFF
            if delta > 0x7FFF:
                delta -= 0x10000
            self.scroll = max(0, min(self.scroll - (3 if delta > 0 else -3),
                                     max(0, len(self.lines) - LOG_LINES)))
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            if y > 0x7FFF:
                y -= 0x10000
            for name, (rx, ry, rw, rh) in self.regions:
                if rx <= x <= rx + rw and ry <= y <= ry + rh:
                    if name == '__close':
                        user32.ShowWindow(hwnd, 0)
                    elif name == '__reload':
                        self.reload()
                        user32.InvalidateRect(hwnd, None, False)
                    elif name.startswith('cat:'):
                        self.cat = name[4:]
                        self.reload()
                        user32.InvalidateRect(hwnd, None, False)
                    return 0
            return 0
        if msg == WM_NCHITTEST:
            # 注意：WM_NCHITTEST 的 lParam 是**屏幕坐标**，必须换成客户区，
            # 否则按钮矩形永远比不上，所有点击都被当成拖标题栏（实测：点关闭没反应）
            sx = lp & 0xFFFF
            sy = (lp >> 16) & 0xFFFF
            if sx > 0x7FFF:
                sx -= 0x10000
            if sy > 0x7FFF:
                sy -= 0x10000
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            cx, cy = sx - r.left, sy - r.top
            for _, (rx, ry, rw, rh) in self.regions:
                if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                    return HTCLIENT
            return HTCAPTION
        if msg == WM_DESTROY:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)


def open_logs():
    """打开（或重新显示）日志窗。"""
    global _LOGWIN
    if _LOGWIN is None or not user32.IsWindow(_LOGWIN.hwnd):
        _LOGWIN = LogWindow()
    else:
        user32.ShowWindow(_LOGWIN.hwnd, SW_SHOW)
        user32.SetForegroundWindow(_LOGWIN.hwnd)
    return _LOGWIN


_LOGWIN = None



class KeyWindow:
    """独立键位窗口：8 行动作，点一行再按键即可改绑。"""

    W = 520
    H = 60 + 30 * len(ACTIONS) + 52

    def __init__(self, hud, x=560, y=200):
        self.hud = hud
        self.w = self.W
        self.h = self.H
        self.x = x
        self.y = y
        self.regions = []
        self.hwnd = None
        self.font = u32(gdi32.CreateFontW(-15, 0, 0, 0, 500, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self.font_s = u32(gdi32.CreateFontW(-13, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self._proc = WNDPROC(self._wndproc)
        self._create()

    def _create(self):
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = 'FishingKeys'
        cls.hCursor = user32.LoadCursorW(None, 32512)
        cls.hbrBackground = u32(gdi32.CreateSolidBrush(COLORKEY))
        user32.RegisterClassW(ctypes.byref(cls))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            'FishingKeys', '键位', WS_POPUP | WS_VISIBLE,
            self.x, self.y, self.w, self.h, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, COLORKEY, 242,
                                          LWA_COLORKEY | LWA_ALPHA)
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetTimer(self.hwnd, 3, 150, None)

    def _text(self, hdc, x, y, w, h, s, font, color):
        r = RECT(x, y, x + w, y + h)
        gdi32.SetTextColor(hdc, color)
        gdi32.SelectObject(hdc, font)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(r), DT_LEFT | DT_VCENTER | DT_SINGLELINE)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        user32.BeginPaint(hwnd, ctypes.byref(ps))
        hdc = ps.hdc
        try:
            round_fill(hdc, 0, 0, self.w, self.h, 12, PANEL_BG)
            gdi32.SetBkMode(hdc, TRANSPARENT)
            self.regions = []

            round_fill(hdc, 6, 4, 36, 26, 6, 0x2E2E2E)
            self._text(hdc, 10, 6, 30, 22, '⠿', self.font, 0x9AA3AD)
            self._text(hdc, 50, 6, 260, 24, '键位设置', self.font, TEXT_MAIN)

            rect = (self.w - 62, 5, 56, 22)
            round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
            self._text(hdc, rect[0] + 10, rect[1] + 2, 44, 18, '关闭', self.font_s, 0xFFFFFF)
            self.regions.append(('__close', rect))

            tip = (self.hud.detail if self.hud.bind_wait
                   else '点一行，然后按下要绑定的键')
            self._text(hdc, 12, 34, self.w - 24, 20, tip, self.font_s,
                       0xFFD54F if self.hud.bind_wait else TEXT_DIM)

            y = 60
            for key, label, _ in ACTIONS:
                r = (12, y, self.w - 24, 26)
                active = (key == self.hud.bind_target and self.hud.bind_wait)
                round_fill(hdc, r[0], r[1], r[2], r[3], 6,
                           BTN_OK if active else 0x2E2E2E)
                self._text(hdc, r[0] + 10, r[1] + 3, 200, 20,
                           ACTION_LABEL.get(key, key), self.font_s, 0xFFFFFF)
                kv = self.hud.keys.get(key, 0)
                kn = key_name(kv) + (' ⚠' if kv in GAME_KEYS else '')
                self._text(hdc, r[0] + r[2] - 130, r[1] + 3, 120, 20, kn,
                           self.font_s, 0xFFB74D if kv in GAME_KEYS else 0xB9BEC7)
                self.regions.append(('row:' + key, r))
                y += 30

            bw = (self.w - 40) // 2
            r = (12, y + 4, bw, 28)
            round_fill(hdc, r[0], r[1], r[2], r[3], 6, BTN_ALT)
            self._text(hdc, r[0] + 12, r[1] + 4, bw - 16, 20, '恢复默认', self.font_s, 0xFFFFFF)
            self.regions.append(('__reset', r))

            r2 = (r[0] + bw + 12, r[1], bw, 28)
            round_fill(hdc, r2[0], r2[1], r2[2], r2[3], 6, 0x333333)
            self._text(hdc, r2[0] + 12, r2[1] + 4, bw - 16, 20,
                       'Esc 取消 / 关窗退出', self.font_s, 0xB9BEC7)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_TIMER:
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            if y > 0x7FFF:
                y -= 0x10000
            for name, (rx, ry, rw, rh) in self.regions:
                if rx <= x <= rx + rw and ry <= y <= ry + rh:
                    if name == '__close':
                        self.close()
                    elif name == '__reset':
                        self.hud.keys = dict(DEFAULT_KEYS)
                        save_keys(self.hud.keys)
                        self.hud.set(detail='键位已恢复默认')
                        user32.InvalidateRect(hwnd, None, False)
                    elif name.startswith('row:'):
                        self.hud.bind_target = name[4:]
                        self.hud.bind_wait = True
                        self.hud.bind_since = time.time()
                        self.hud.set(detail='请按下要绑定的键…')
                        user32.InvalidateRect(hwnd, None, False)
                    return 0
            return 0
        if msg == WM_NCHITTEST:
            sx = lp & 0xFFFF
            sy = (lp >> 16) & 0xFFFF
            if sx > 0x7FFF:
                sx -= 0x10000
            if sy > 0x7FFF:
                sy -= 0x10000
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            cx, cy = sx - r.left, sy - r.top
            if 6 <= cx <= 42 and 4 <= cy <= 30:
                return HTCAPTION
            return HTCLIENT
        if msg == WM_DESTROY:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def close(self):
        self.hud.bind_mode = False
        self.hud.bind_wait = False
        user32.ShowWindow(self.hwnd, 0)


_KEYWIN = None


def open_keys(hud):
    """打开（或重新显示）键位窗。"""
    global _KEYWIN
    hud.bind_mode = True          # Hotkeys 靠这个开关工作
    hud.bind_wait = False
    if _KEYWIN is None or not user32.IsWindow(_KEYWIN.hwnd):
        _KEYWIN = KeyWindow(hud)
    else:
        _KEYWIN.hud = hud
        user32.ShowWindow(_KEYWIN.hwnd, SW_SHOW)
        user32.SetForegroundWindow(_KEYWIN.hwnd)
    return _KEYWIN



# ==== 本次运行统计 ====
TALLY = {}            # {(tier, name): count}
TALLY_LOCK = threading.Lock()
SESSION_START = time.strftime('%Y-%m-%d %H:%M:%S')


def tally_add(tier, name):
    name = (name or '').strip()
    if not name:
        return
    with TALLY_LOCK:
        k = (tier, name)
        TALLY[k] = TALLY.get(k, 0) + 1
    if tier == 'unknown':
        # 品质表里没有的名字记下来，方便一次性补进 rarity_table.py
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            p = os.path.join(RUN_DIR, '品质待补.txt')
            seen = set()
            if os.path.exists(p):
                with open(p, encoding='utf-8') as f:
                    seen = set(x.strip() for x in f)
            if name not in seen:
                with open(p, 'a', encoding='utf-8') as f:
                    f.write(name + '\n')
        except Exception:
            pass


def tally_rows():
    """按 金 / 紫 / 白 / 未知 顺序排好返回 [(tier, name, count)]。"""
    order = {'gold': 0, 'purple': 1, 'white': 2, 'unknown': 3}
    with TALLY_LOCK:
        items = [(k[0], k[1], v) for k, v in TALLY.items()]
    items.sort(key=lambda x: (order.get(x[0], 9), -x[2], x[1]))
    return items


def tally_digest():
    """生成文本汇总（退出时写盘）。"""
    rows = tally_rows()
    lines = ['本次运行统计  开始于 %s' % SESSION_START, '']
    for tier in ('gold', 'purple', 'white', 'unknown'):
        grp = [r for r in rows if r[0] == tier]
        if not grp:
            continue
        lines.append('【%s】' % rtab.label(tier))
        for _, name, cnt in grp:
            lines.append('  %-16s x%d' % (name, cnt))
    lines.append('')
    lines.append('合计 %d 件' % sum(r[2] for r in rows))
    return '\n'.join(lines)


class TallyWindow:
    """本次运行统计窗。"""

    W = 460

    def __init__(self, hud, x=1000, y=220):
        self.hud = hud
        self.w = self.W
        self.h = 300
        self.x, self.y = x, y
        self.regions = []
        self.scroll = 0
        self.font = u32(gdi32.CreateFontW(-15, 0, 0, 0, 500, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self.font_s = u32(gdi32.CreateFontW(-13, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self._proc = WNDPROC(self._wndproc)
        self._create()

    def _create(self):
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = 'FishingTally'
        cls.hCursor = user32.LoadCursorW(None, 32512)
        cls.hbrBackground = u32(gdi32.CreateSolidBrush(COLORKEY))
        user32.RegisterClassW(ctypes.byref(cls))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            'FishingTally', '本次统计', WS_POPUP | WS_VISIBLE,
            self.x, self.y, self.w, self.h, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, COLORKEY, 242,
                                          LWA_COLORKEY | LWA_ALPHA)
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetTimer(self.hwnd, 5, 500, None)

    def _text(self, hdc, x, y, w, h, s, font, color):
        r = RECT(x, y, x + w, y + h)
        gdi32.SetTextColor(hdc, color)
        gdi32.SelectObject(hdc, font)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(r),
                         DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        user32.BeginPaint(hwnd, ctypes.byref(ps))
        # 双缓冲：先画到内存位图再一次性贴上去。直接画到 ps.hdc 时，
        # 分层窗口只有部分区域可见，内容会变成透明（实测）。
        mem = gdi32.CreateCompatibleDC(ps.hdc)
        bmp = gdi32.CreateCompatibleBitmap(ps.hdc, self.w, self.h)
        old = gdi32.SelectObject(mem, bmp)
        hdc = mem
        try:
            round_fill(hdc, 0, 0, self.w, self.h, 12, PANEL_BG)
            gdi32.SetBkMode(hdc, TRANSPARENT)
            self.regions = []

            self._text(hdc, 12, 6, 300, 26, '本次统计', self.font, TEXT_MAIN)
            round_fill(hdc, self.w - 62, 5, 56, 22, 6, BTN_ALT)
            self._text(hdc, self.w - 62 + 10, 7, 44, 18, '关闭', self.font_s, 0xFFFFFF)
            self.regions.append(('__close', (self.w - 62, 5, 56, 22)))

            rows = tally_rows()
            total = sum(r[2] for r in rows)
            self._text(hdc, 12, 34, self.w - 24, 20,
                       '开始 %s ｜ 合计 %d 件' % (SESSION_START[11:], total),
                       self.font_s, TEXT_DIM)

            y = 60
            last_tier = None
            for tier, name, cnt in rows[self.scroll:self.scroll + 9]:
                if tier != last_tier:
                    self._text(hdc, 12, y, 120, 18, '【%s】' % rtab.label(tier),
                               self.font_s, rtab.colorref(tier))
                    last_tier = tier
                    y += 22
                self._text(hdc, 26, y, self.w - 90, 22, name, self.font,
                           rtab.colorref(tier))
                self._text(hdc, self.w - 70, y, 50, 22, 'x%d' % cnt, self.font,
                           rtab.colorref(tier))
                y += 24
                if y > self.h - 40:
                    break

            if not rows:
                self._text(hdc, 20, 80, self.w - 40, 24,
                           '还没有记录。上鱼或采集后会自动统计。', self.font_s, TEXT_DIM)

            gdi32.BitBlt(ps.hdc, 0, 0, self.w, self.h, mem, 0, 0, SRCCOPY)
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_TIMER:
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSEWHEEL:
            d = (wp >> 16) & 0xFFFF
            if d > 0x7FFF:
                d -= 0x10000
            self.scroll = max(0, self.scroll + (-3 if d > 0 else 3))
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            if y > 0x7FFF:
                y -= 0x10000
            for name, (rx, ry, rw, rh) in self.regions:
                if rx <= x <= rx + rw and ry <= y <= ry + rh:
                    if name == '__close':
                        user32.ShowWindow(self.hwnd, 0)
                    return 0
            return 0
        if msg == WM_NCHITTEST:
            sx = lp & 0xFFFF
            sy = (lp >> 16) & 0xFFFF
            if sx > 0x7FFF:
                sx -= 0x10000
            if sy > 0x7FFF:
                sy -= 0x10000
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            cx, cy = sx - r.left, sy - r.top
            if 6 <= cx <= 42 and 4 <= cy <= 30:
                return HTCAPTION
            return HTCLIENT
        if msg == WM_DESTROY:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)


_TALLY_WIN = None


def open_tally(hud):
    global _TALLY_WIN
    if _TALLY_WIN is None or not user32.IsWindow(_TALLY_WIN.hwnd):
        _TALLY_WIN = TallyWindow(hud)
    else:
        user32.ShowWindow(_TALLY_WIN.hwnd, SW_SHOW)
        user32.SetForegroundWindow(_TALLY_WIN.hwnd)
    return _TALLY_WIN



# ================= 远程更新 =================
UPD = {'running': False, 'done': 0, 'total': 0, 'speed': 0.0,
       'msg': '点「检查更新」开始', 'state': 'idle', 'new_sha': ''}


def _gh_api(path):
    import urllib.request
    import json
    url = 'https://api.github.com/repos/JSMPASS/xinbugudi/%s' % path
    req = urllib.request.Request(url, headers={'User-Agent': 'pph-updater'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode('utf-8'))


def _blob_sha(data):
    import hashlib
    h = hashlib.sha1()
    h.update(b'blob %d\0' % len(data))
    h.update(data)
    return h.hexdigest()


def update_worker(hud):
    """后台线程：比对 SHA → 只下载变化的文件 → 重启。"""
    import shutil
    import urllib.request
    UPD.update({'running': True, 'done': 0, 'total': 0, 'speed': 0.0,
                'state': 'check', 'msg': '正在检查远端版本…'})
    try:
        head = _gh_api('commits/main')
        sha = head['sha']
        UPD['new_sha'] = sha
        nodes = _gh_api('git/trees/main?recursive=1').get('tree', [])
    except Exception as e:
        UPD.update({'running': False, 'state': 'error', 'msg': '连不上 GitHub：%s' % e})
        return

    ver_file = os.path.join(HERE, 'version.txt')
    cur = ''
    if os.path.exists(ver_file):
        cur = open(ver_file, encoding='utf-8').read().strip()
    if cur == sha:
        UPD.update({'running': False, 'state': 'latest',
                    'msg': '已经是最新版本（%s）' % sha[:8]})
        return

    root = os.path.dirname(HERE)
    todo = []
    for n in nodes:
        p = n.get('path', '')
        if n.get('type') != 'blob' or not p.startswith('00_program/'):
            continue
        if p.lower().endswith('.onnx') or n.get('size', 0) > 6 * 1048576:
            continue
        rel = p[len('00_program/'):]
        local = os.path.join(HERE, rel.replace('/', os.sep))
        if os.path.exists(local):
            with open(local, 'rb') as f:
                if _blob_sha(f.read()) == n['sha']:
                    continue
        todo.append((p, rel, n.get('size', 0)))

    if not todo:
        open(ver_file, 'w', encoding='utf-8').write(sha)
        UPD.update({'running': False, 'state': 'latest', 'msg': '已经是最新版本（%s）' % sha[:8]})
        return

    total = max(1, sum(sz for _, _, sz in todo))
    UPD.update({'total': total, 'done': 0, 'state': 'download',
                'msg': '下载 %d 个文件…' % len(todo)})
    t0 = time.time()
    got = 0
    for p, rel, sz in todo:
        try:
            url = 'https://raw.githubusercontent.com/JSMPASS/xinbugudi/main/' + p
            req = urllib.request.Request(url, headers={'User-Agent': 'pph-updater'})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except Exception:
            continue
        for d in ('00_program', os.path.join('03_portable', 'program')):
            dst_dir = os.path.join(root, d, os.path.dirname(rel))
            if not os.path.isdir(dst_dir):
                continue
            with open(os.path.join(dst_dir, os.path.basename(rel)), 'wb') as f:
                f.write(data)
        got += 1
        UPD['done'] = UPD.get('done', 0) + len(data)
        el = max(0.001, time.time() - t0)
        UPD['speed'] = UPD['done'] / el
        UPD['msg'] = '已更新 %d/%d：%s' % (got, len(todo), rel)
    open(ver_file, 'w', encoding='utf-8').write(sha)
    UPD.update({'done': total, 'running': False, 'state': 'done',
                'msg': '更新完成（%d 个文件），3 秒后自动重启' % got})
    time.sleep(3)
    # 重启：用当前解释器拉起脚本；失败再退回 pythonw.exe
    script = os.path.join(HERE, 'fishing_hud.py')
    started = False
    try:
        import subprocess as _sp
        _sp.Popen([sys.executable, script])
        started = True
    except Exception:
        try:
            import subprocess as _sp
            _d = os.path.dirname(sys.executable)
            cand = os.path.join(_d, 'pythonw.exe')
            if not os.path.exists(cand):
                cand = os.path.join(_d, 'python.exe')
            _sp.Popen([cand, script])
            started = True
        except Exception:
            pass
    UPD['msg'] = ('更新完成，正在重启…' if started
                  else '更新完成，请手动重新打开程序')
    time.sleep(1.5)
    os._exit(0)


class UpdateWindow:
    """更新进度窗：状态 + 进度条 + 速度。"""

    W, H = 430, 150

    def __init__(self, hud, x=1000, y=260):
        self.hud = hud
        self.w, self.h = self.W, self.H
        self.x, self.y = x, y
        self.font = u32(gdi32.CreateFontW(-15, 0, 0, 0, 500, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self.font_s = u32(gdi32.CreateFontW(-13, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 0, 0, 'Microsoft YaHei'))
        self._proc = WNDPROC(self._wndproc)
        self._create()

    def _create(self):
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = 'FishingUpdate'
        cls.hCursor = user32.LoadCursorW(None, 32512)
        cls.hbrBackground = u32(gdi32.CreateSolidBrush(COLORKEY))
        user32.RegisterClassW(ctypes.byref(cls))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
            'FishingUpdate', '更新', WS_POPUP | WS_VISIBLE,
            self.x, self.y, self.w, self.h, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, COLORKEY, 242,
                                          LWA_COLORKEY | LWA_ALPHA)
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetTimer(self.hwnd, 7, 150, None)

    def _text(self, hdc, x, y, w, h, s, font, color):
        r = RECT(x, y, x + w, y + h)
        gdi32.SetTextColor(hdc, color)
        gdi32.SelectObject(hdc, font)
        user32.DrawTextW(hdc, s, -1, ctypes.byref(r),
                         DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        user32.BeginPaint(hwnd, ctypes.byref(ps))
        mem = gdi32.CreateCompatibleDC(ps.hdc)
        bmp = gdi32.CreateCompatibleBitmap(ps.hdc, self.w, self.h)
        old = gdi32.SelectObject(mem, bmp)
        hdc = mem
        try:
            round_fill(hdc, 0, 0, self.w, self.h, 12, PANEL_BG)
            gdi32.SetBkMode(hdc, TRANSPARENT)
            self._text(hdc, 12, 6, 200, 26, '远程更新', self.font, TEXT_MAIN)
            round_fill(hdc, self.w - 62, 5, 56, 22, 6, BTN_ALT)
            self._text(hdc, self.w - 62 + 10, 7, 44, 18, '关闭', self.font_s, 0xFFFFFF)
            self.regions = [('__close', (self.w - 62, 5, 56, 22))]

            bar_x, bar_y, bar_w, bar_h = 14, 60, self.w - 28, 16
            round_fill(hdc, bar_x, bar_y, bar_w, bar_h, 8, 0x2A2A2A)
            total = max(1, UPD.get('total', 0))
            frac = min(1.0, UPD.get('done', 0) / float(total)) if total else 0.0
            if frac > 0:
                round_fill(hdc, bar_x, bar_y, max(4, int(bar_w * frac)), bar_h, 8, BTN_OK)
            pct = '%.0f%%' % (frac * 100)
            self._text(hdc, bar_x + bar_w - 54, bar_y - 2, 50, 20, pct,
                       self.font_s, TEXT_MAIN)

            if UPD.get('state') == 'latest':
                # 已经是最新版本：绿色大字，比进度条更醒目
                self._text(hdc, 14, 62, self.w - 28, 26,
                           '✔ ' + UPD.get('msg', ''), self.font, 0x7CD67C)
            else:
                self._text(hdc, 14, 82, self.w - 28, 20, UPD.get('msg', ''), self.font_s,
                           TEXT_DIM)
            sp = UPD.get('speed', 0)
            if sp > 0:
                s = ('%.1f MB/s' % (sp / 1048576.0)) if sp > 1048576 else ('%.0f KB/s' % (sp / 1024))
                self._text(hdc, 14, 104, self.w - 28, 20,
                           '速度 %s ｜ 已下载 %.1f KB' % (s, UPD.get('done', 0) / 1024.0),
                           self.font_s, TEXT_DIM)
            gdi32.BitBlt(ps.hdc, 0, 0, self.w, self.h, mem, 0, 0, SRCCOPY)
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_TIMER:
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            x, y = lp & 0xFFFF, (lp >> 16) & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            if y > 0x7FFF:
                y -= 0x10000
            for nm, (rx, ry, rw, rh) in getattr(self, 'regions', []):
                if rx <= x <= rx + rw and ry <= y <= ry + rh:
                    if nm == '__close':
                        user32.ShowWindow(hwnd, 0)
                    return 0
            return 0
        if msg == WM_NCHITTEST:
            sx, sy = lp & 0xFFFF, (lp >> 16) & 0xFFFF
            if sx > 0x7FFF:
                sx -= 0x10000
            if sy > 0x7FFF:
                sy -= 0x10000
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            cx, cy = sx - r.left, sy - r.top
            if 6 <= cx <= 42 and 4 <= cy <= 30:
                return HTCAPTION
            return HTCLIENT
        return user32.DefWindowProcW(hwnd, msg, wp, lp)


_UPD_WIN = None


def open_update(hud):
    """打开更新窗并开始检查（若已在跑就只显示）。"""
    global _UPD_WIN
    if _UPD_WIN is None or not user32.IsWindow(_UPD_WIN.hwnd):
        _UPD_WIN = UpdateWindow(hud)
    else:
        user32.ShowWindow(_UPD_WIN.hwnd, SW_SHOW)
    if not UPD.get('running'):
        threading.Thread(target=update_worker, args=(hud,), daemon=True).start()
    return _UPD_WIN


def say(msg):
    """pythonw 下 sys.stdout 是 None，直接 print 会抛错把进程带崩。"""
    try:
        print(msg)
    except Exception:
        pass


_MUTEX = None


def single_instance():
    """全局互斥体：已经有一个在跑就直接退出，避免开出好几个悬浮窗打架。

    多个实例同时发键鼠会互相打断（一个按住、另一个松开），实测过。
    """
    global _MUTEX
    _MUTEX = kernel32.CreateMutexW(None, False, 'Local\\PetitPlanetHudMutex')
    if kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        return False
    return True


def self_elevate():
    """没提权就自己用 runas 重启一份，然后退出。

    踩过的坑：非管理员实例能正常显示窗口，但发的键鼠全被 UIPI 丢弃，
    看起来"程序在跑却没反应"。所以宁可直接重启，不留这种半死状态。
    """
    try:
        exe = sys.executable
        args = f'"{os.path.abspath(__file__)}"'
        r = ctypes.windll.shell32.ShellExecuteW(None, 'runas', exe, args, None, 1)
        return int(r) > 32          # >32 表示成功拉起
    except Exception:
        return False


def startup_log(msg):
    try:
        d = os.path.join(HERE, '_runs')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, '启动.log'), 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} pid={os.getpid()} {msg}\n')
    except Exception:
        pass


def main():
    if not is_admin():
        say('未提权，正在以管理员身份重启…')
        if self_elevate():
            return 0
        say('提权失败：请右键 → 以管理员身份运行')
        return 1
    startup_log('启动 admin=True')
    if False and not single_instance():   # 临时旁路：排查启动即退出
        say('已经有一个悬浮窗在运行，本进程退出（避免多实例抢键鼠）')
        return 0
    # 提权启动会带出一个控制台窗口压在游戏上；让自己把它藏掉。
    # （pythonw.exe 在这套嵌入式 Python 上不起窗，实测不可用）
    try:
        hw = user32.GetConsoleWindow()
        if hw:
            user32.ShowWindow(hw, 0)     # SW_HIDE
    except Exception:
        pass
    if not is_admin():
        say('警告：非管理员，键鼠会被游戏丢弃')
    hud = Hud()
    clear_stuck_input()     # 先清掉上次异常退出留下的卡键状态
    hud.on['pickup'] = True
    hud.on['feed'] = True
    hud.set(detail='拾取/进食已开；点「键位」可改快捷键')
    pickup_on(hud)

    Hotkeys(hud).start()
    FeedMonitor(hud).start()
    WalkHold(hud).start()
    JumpMonitor(hud).start()
    CatchMonitor(hud, 'catch', acts.find_gold_badge, '捕捉').start()
        # GameWatchdog(hud).start()  # 临时停用：排查自动退出

    say('悬浮窗已创建；快捷键可在窗口里自定义。Ctrl+C 退出。')
    try:
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        import traceback
        try:
            with open(os.path.join(RUN_DIR, 'hud_crash.log'),
                      'a', encoding='utf-8') as f:
                f.write(f'\n=== {time.strftime("%Y-%m-%d %H:%M:%S")} ===\n')
                f.write(traceback.format_exc())
        except Exception:
            pass
        raise
