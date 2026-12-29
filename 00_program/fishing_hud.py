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
import re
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
                         focus_game, user32, low_priority)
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

RUN_DIR = os.path.join(HERE, '_运行记录')
# 发布包用 ASCII 目录名（templates/models）——两种名字都认，开发目录继续用中文名。
# 注意：这一行必须在 import screen 之后（2026-12-11 踩过，导入即 NameError）。
from auto_pickup import AutoPickup
import auto_pickup as _ap
import stamina_detect as stamina
import jump_detect as jump
import detect_actions as acts

PICKUP = {'th': None, 'worker': None}
import screen
import rarity_util as rar
import rarity_table as rtab
from fish_names import FISH_NAMES

TPL_DIR = screen.find_dir(HERE, '模板', 'templates')

CORNER = screen.box((2300, 1230, 2500, 1400))

CORNER_PAD_BOX = None        # 右下角（含 PAD）的绝对坐标，首次用时算出来
_CORNER_CANVAS = None        # 复用的整帧画布：只把右下角贴进去，其余保持黑色


def corner_canvas():
    """抓右下角一小块，贴进一块复用的整帧画布里返回。

    为什么要这层：咬钩提示只出现在右下角，抓整屏 47ms、抓这一块 10ms；
    但上层判定（is_reel/is_hook/corner_score…）都按整帧绝对坐标写，
    所以给它一块"整帧大小、只有角部有内容"的画布，函数一行都不用改。
    画布其余区域保持黑色 —— 只能用于角部判定，不能当整屏门禁用（那个另抓整帧）。
    """
    global CORNER_PAD_BOX, _CORNER_CANVAS
    if CORNER_PAD_BOX is None:
        _x1, _y1, _x2, _y2 = CORNER
        CORNER_PAD_BOX = (max(0, _x1 - PAD), max(0, _y1 - PAD),
                          min(screen.W, _x2 + PAD), min(screen.H, _y2 + PAD))
    if _CORNER_CANVAS is None:
        _CORNER_CANVAS = np.zeros((screen.H, screen.W, 3), np.uint8)
    _bx1, _by1, _bx2, _by2 = CORNER_PAD_BOX
    _CORNER_CANVAS[_by1:_by2, _bx1:_bx2] = core.grab_rect(_bx1, _by1, _bx2, _by2)
    return _CORNER_CANVAS
JUMP_BOX = screen.box(jump.BOX)      # 右侧黄色跳跃钮：只抓这一块
PAD = 40
# 实测：非钓鱼画面 0.390，真收线 0.88–1.00。原来 0.55 太松，
# 走路时右下角扫过场景会误判成"在收线"，于是按住鼠标打断玩家瞄准抛竿。
TPL_TH = 0.72
# 收线轮单独一条阈值。2026-12-11 用两段录像逐帧量过（2560x1440）：
#   待机（右下角是鱼竿）      0.21~0.38
#   收线中（右下角是收线轮）  0.45~0.79，而且**经常掉到 0.67/0.69**
# 原来共用一个 0.72：真收线轮一半的帧过不了阈值 → 掉到 0.69 就算"信号消失"，
# 连续 12 帧（1.6 秒）超时后退出收线，红线刚亮起来时已经在待命里干等 ——
# 表现就是"按了一下长按就再也没有操作"。
CORNER_WHITE = 0.13      # 转轮区白像素占比（大图标时 0.17~0.19）
# 小鱼收线：图标小一圈，白占比只有 0.05，老判据（白 >=0.13）直接否掉 -> 断线。
# 但单靠"金色"会和沙滩右下角 Tab 图标撞车（实测 00-06 那段视频）：
#   真收线   reel 0.70~0.74  白 0.050~0.057  金 0.043~0.059
#   Tab 图标 reel 0.55~0.61  白 0.094        金 0.027~0.032
# 所以兜底要求"模板分也够高"（>=0.65）+ 金色 >=0.04，两条同时满足才算。
REEL_GOLD = 0.02         # 走黄色兜底时的金色下限（实测光晕收线 0.037~0.060）
REEL_WHITE_MIN = 0.04    # 走黄色兜底时的白占比下限
REEL_STRONG = 0.65       # 走兜底时要求的模板分（普通路径仍是 0.55）
REEL_GOLD_MAX = 0.07     # 兜底还要求金色**不高于**这个值：空闲的鱼竿图标带黄色光晕，
                         # 金色 0.099~0.124（比收线盘还高），不加上限就会把空闲当收线
                         # （2026-12-13 实测：误进收线后按住左键，真咬钩来了也不点 → 跑鱼）     # 转轮区白像素占比下限（沙滩最高 0.11 / 真收线 0.17~0.19）
REEL_TH = 0.55
HOOK_TPL = 0.50      # 咬钩的模板分下限（沙滩 0.42 / 真咬钩 0.59~0.67 之间）
BITE_GOLD = 0.15      # 右下角金色占比 >= 这个值 = 咬钩提示（实测 0.004 vs 0.47）
# 2026-12-26：高稀有"鱼王/鳇鱼"的咬钩只闪 ~0.08s，金圈来不及铺满：
#   金色只到 0.014~0.043（正常 0.25~0.31），鱼钩模板分 0.53~0.58（正常 0.59~0.68）。
#   弱闪也算咬钩，且必须立刻按（见 is_hook / run 里的 hot 轮询）。
BITE_GOLD_WEAK = 0.008
BITE_GOLD_WEAK_MAX = 0.08
HOOK_TPL_WEAK = 0.53

CONFIG = {
    'target_exe': 'PetitPlanet.exe',
    'conf': 0.30,
    'cooldown': 1.5,
    'cast_hold': 0.9,
    'bite_timeout': 25.0,
    'reel_timeout': 25.0,
    'tap_interval': 0.09,     # 淡水：点按间隔
    'red_tap': 0.0075,        # 海鱼红线：高频点按（2026-12-11 再翻一倍，0.015 -> 0.0075）
    'hold_tick': 0.06,
    'catch_check_sec': 2.5,   # 收线结束后观察左下角图标的时长
}

# 砍树/挖矿：一次动作里按住左键的总时长（不是挥一下的时长）。
# 砍树按实测 8 秒会多挥一下，创作者要求减一秒 → 7 秒；挖矿保持 8 秒。
HOLD_SEC_CHOP = 7.0
HOLD_SEC_MINE = 8.0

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


def foreground_state():
    """前台三态：'game' 游戏 / 'self' 自己的 HUD / 'away' 别的窗口。

    切屏暂停靠这个分：'self' 只把游戏抢回前台，'away' 一律停手不抢
    —— 抢前台等于把用户 alt-tab 出去的游戏又拽回来，表现就是"暂停没生效"。
    """
    if foreground_exe().lower() == CONFIG['target_exe'].lower():
        return 'game'
    return 'self' if is_self_foreground() else 'away'


def ensure_game_foreground():
    """输入前的前台边界：游戏在前台 → True；前台是我们自己的面板 → 把游戏唤回前台再 True；
    别的窗口在前台 → False（不抢前台）。"""
    st = foreground_state()
    if st == 'self':
        focus_game()
        st = foreground_state()
    return st == 'game'


_TRACE = os.path.join(HERE, '_运行记录', 'paint_trace.log')


_TRACE_ON = os.environ.get('HUD_TRACE') == '1'


def _trace(msg):
    """排障开关：设 HUD_TRACE=1 才写。

    以前每次都写：每次重绘开/写/关一次文件，8 次/秒，一天刷出 10MB
    （paint_trace.log 实测 26 万行），纯属自己耗自己。
    """
    if not _TRACE_ON:
        return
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
TPL_HOOK_BADGE = load_tpl('tpl_hook_badge.png')  # 浮标上方鱼钩金圆标（与捕捉徽标同外形，靠中心字形区分）
# 左侧"获得物品"卡片：拾取卡、上鱼卡各一张，匹配取最高分。
# 之前是用"白像素数"选帧，海面白浪比卡片白得多（卡片 1.5k / 浪花 14k~25k），
# 结果经常把浪花送进 OCR —— 60% 的"没认出文字"都是这么来的。
# 卡片认文字那一块（2026-12-27 起含图标区：图标无字，OCR 不受影响）。
# 2026-12-11 实测：卡片外观有四五种（拾取卡、上鱼卡、捕捉卡、黄昏大图标卡……），
# 模板匹配每加一种就要加一张模板、还要试多个尺度，仍然会漏；而直接对文字区做 OCR：
#   3 张真卡片全部认出（碎贝壳 / 心鸟蛤 / 裸掌盾牌蟹），11 张空景**一次都没出字**。
# 卡片文字箱：高度取 136~236 这一档，实测 8 种真卡片（珊瑚枝/黄脚立/裸掌盾牌蟹/
# 碎贝壳/心鸟蛤/银鲳/遮目鱼/沙丁鱼）全部一次认出，11 张空景全空。
# 2026-12-27：旧框 x 从 110 起，但名字实际从 BL x≈4~78 开始（樱鳟/青鱼/马口鱼…首字被切，
# OCR 读空或读残）→ 改为整条 BL 宽度；实测 195048「樱鳟」旧框 ''、新框 0.58。
CARD_TEXT_BOX = (0, 136, 490, 236)
# OCR 固定误读修正：识别器把「鲳」读成「鱼」。历史 收货日志里 银鲳 出现 5 次、银鱼 0 次，
# 所以这条映射是安全的；以后发现别的固定误读往这里加。
OCR_FIX = {"银鱼": "银鲳", "彩石劈皱": "彩石鳑鲏", "彩石皱": "彩石鳑鲏",
           "赤惠": "赤魟", "赤虹": "赤魟", "赤紅": "赤魟", "赤魚": "赤魟"}
CARD_TRIES = 3                          # 最多认 3 帧（触发后先连拍，再逐帧 OCR）
CARD_GAP = 0.2                          # （保留常量，实际间隔由下面的 0.1 秒轮询控制）
CARD_CAPTURE_DELAYS = (0.35, 0.35, 0.40)  # 触发后 0.35s/0.70s/1.10s 连拍：等滑入动画走完再认
# 收线途中判断"鱼是不是已经上来了"看整条名字带（BL x0..320、y150..215）。
# 2026-12-27：旧框 x=100..270 切掉第一个字；且"白块≥2 + 白像素≥350"会被角色白衣/雪地误触发
# （19:48 连续 3 次假上鱼、无卡可 OCR → 统计漏记）。新判据只数紧凑字形块，见下。
CARD_NAME_BOX = screen.box((20, 795, 340, 860))


def _name_glyph_stats(region):
    """名字带里"像字"的紧凑白块：6<=w<=36, 16<=h<=36, 45<=area<=700 → (块数, 总面积)。

    2026-12-28：只数尺寸不够——草地高光/雪地/石板路也能凑出 2 个白块，害得
    card_name_present 误报上鱼（105747/105807/105956/110915/111551 都没卡）。
    再加两条：字块不贴上下边（真字 y≈16~47）；字块周围的底色必须是暗色
    （真卡名字带底色 V 中位数 55~125；草地/雪地/白衣 127~188）。
    """
    if region is None or region.size == 0:
        return 0, 0
    H, W = region.shape[:2]
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    v, sat = hsv[:, :, 2].astype(np.float32), hsv[:, :, 1].astype(np.float32)
    mask = ((v > 185) & (sat < 95)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    cnt = 0
    area = 0
    for i in range(1, n):
        x = int(stats[i, cv2.CC_STAT_LEFT])
        y = int(stats[i, cv2.CC_STAT_TOP])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        h = int(stats[i, cv2.CC_STAT_HEIGHT])
        a = int(stats[i, cv2.CC_STAT_AREA])
        if not (6 <= w <= 36 and 16 <= h <= 36 and 45 <= a <= 700):
            continue
        if y <= 4 or y + h >= H - 4:
            continue
        rx1, ry1 = max(0, x - 6), max(0, y - 6)
        rx2, ry2 = min(W, x + w + 6), min(H, y + h + 6)
        sub_v = v[ry1:ry2, rx1:rx2]
        sub_m = mask[ry1:ry2, rx1:rx2] > 0
        ring = sub_v[~sub_m]
        if ring.size == 0 or float(np.median(ring)) > 145:
            continue
        cnt += 1
        area += a
    return cnt, area


def card_name_present(img):
    """收线途中左侧是否已经出现名字卡片。
    只认"字大小"的紧凑白块：6<=w<=36, 16<=h<=36, 45<=area<=700；不贴上下边；
    字块周围是暗色卡片底（V 中位数 <=145）；≥2 块且合计面积≥450。"""
    try:
        x1, y1, x2, y2 = CARD_NAME_BOX
        cnt, area = _name_glyph_stats(img[y1:y2, x1:x2])
        return cnt >= 2 and area >= 450
    except Exception:
        return False


def card_in_bl(bl):
    """从 grab_rect(*BL) 的 490x405 裁图判断是否有名字卡片（CardWatcher 用）。"""
    try:
        x1 = CARD_NAME_BOX[0] - BL[0]
        y1 = CARD_NAME_BOX[1] - BL[1]
        x2 = CARD_NAME_BOX[2] - BL[0]
        y2 = CARD_NAME_BOX[3] - BL[1]
        if bl is None or bl.shape[0] < y2 or bl.shape[1] < x2 or x1 < 0 or y1 < 0:
            return False
        cnt, area = _name_glyph_stats(bl[y1:y2, x1:x2])
        return cnt >= 2 and area >= 450
    except Exception:
        return False


# 2026-12-28：RapidOCR 对少数名字（鳀鱼/赤魟/蟋蟀/虹鳟）稳定读空或读残；
# 这 4 个名字用真实卡片的白色字形掩膜做模板兜底（阈值 0.80；实测真卡 ≥0.89，其它 ≤0.60）。
_NAME_TPL_FILES = (
    ('鳀鱼', 'tpl_name_anchovy.png'),
    ('赤魟', 'tpl_name_stingray.png'),
    ('蟋蟀', 'tpl_name_cricket.png'),
    ('虹鳟', 'tpl_name_rainbowtrout.png'),
)
_NAME_TPLS = [None]


def match_name_template(crop):
    """在 BL 裁图的名字带里匹配稀有字形模板，返回 (名字, 分数)；低于 0.80 返回空。"""
    try:
        if crop is None or crop.shape[0] < 236 or crop.shape[1] < 320:
            return '', 0.0
        if _NAME_TPLS[0] is None:
            arr = []
            for nm, fn in _NAME_TPL_FILES:
                p = os.path.join(TPL_DIR, fn)
                if not os.path.exists(p):
                    continue
                tpl = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
                if tpl is not None and tpl.size:
                    arr.append((nm, tpl))
            _NAME_TPLS[0] = arr
        if not _NAME_TPLS[0]:
            return '', 0.0
        band = crop[136:236, 0:320]
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        mask = ((hsv[:, :, 2] > 185) & (hsv[:, :, 1] < 95)).astype(np.uint8) * 255
        best_nm, best_sc = '', 0.0
        for nm, tpl in _NAME_TPLS[0]:
            if mask.shape[0] < tpl.shape[0] or mask.shape[1] < tpl.shape[1]:
                continue
            res = cv2.matchTemplate(mask, tpl, cv2.TM_CCOEFF_NORMED)
            _mn, mx, _mnl, _ml = cv2.minMaxLoc(res)
            if mx > best_sc:
                best_sc, best_nm = float(mx), nm
        return (best_nm, best_sc) if best_sc >= 0.80 else ('', best_sc)
    except Exception:
        return '', 0.0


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


# 上鱼判定区域：钓上来后**左侧会弹出鱼名卡片**（鱼图标 + 名字，实测 y≈760-840、
# x≈120-420）。2026-12-11 创作者在截图上圈了这块：只认框里的字，别整块大区域乱认。
BL = screen.box((20, 645, 510, 1050))
# 阈值按实测 catch.log 标定：真上鱼 0.43-0.78，没上鱼 0.098 —— 中间取 0.25
CATCH_TH = 0.55          # 变化比只作辅助，且要求同时有白字（0.25 太松：夜里水面 46% 变化、白字 0 也判成上鱼）


def bl_crop(img):
    x1, y1, x2, y2 = BL
    g = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, (320, 150))



def card_glyphs(region):
    """数"像字"的白色块：卡片白字高 20~40px，草地小花/水面白点只有个位数像素。

    返回 (块数, 字形总面积, 包围盒)。实测（2026-12-12 同一批存档帧）：
      银鲳卡 3 块 / 面积 764   罗非鱼卡 4 块 / 1359   马口鱼卡 3 块 / 1129
      草地    1 块 / 341       沙滩   0 块          夜间水面 0 块

    为什么不能只看白像素总量：草地上那三朵小白花有 420 个白像素，
    和"银鲳"这种两字卡（约 430）几乎一样多，旧判据全靠总量，于是把草地当成了上鱼。
    """
    if region is None or region.size == 0:
        return 0, 0, None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    mask = ((v > 185) & (s < 95)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    cnt, area = 0, 0
    x0 = y0 = 10 ** 6
    x1 = y1 = -1
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if h >= 16 and a >= 45 and w >= 6:
            cnt += 1
            area += int(a)
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, x + w), max(y1, y + h)
    if cnt == 0:
        return 0, 0, None
    return cnt, area, (x0, y0, x1, y1)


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


def yellow_line(img, band=(0.30, 0.65)):
    """黄线判据：收线过程中鱼线会从白变**黄**（2026-12-11 创作者确认：金黄=黄线，不是金线）。

    游戏里的三态是 白 / 红 / 黄：
      白、黄 → 长按（原代码 "线白/黄，保持长按" 就是这个意思）
      红     → 高频点按
    所以这个函数**不参与动作判定**，只用来记状态、给排障日志提供依据
    （"某一段到底是没红、还是根本没线"一眼能分清）。

    黄 = 亮、B 明显低于 G/R，且是 2~3px 细长连通域。
    """
    h, w = img.shape[:2]
    y1, y2 = int(h * band[0]), int(h * band[1])
    sub = img[y1:y2]
    # 同 red_line：饱和减法替代 int16 拷贝
    b, g, r = cv2.split(sub)
    hi = ((r > 140) & (g > 100) & (b < 120)
          & (cv2.subtract(g, b) > 45) & (g < cv2.add(r, 40)))
    if hi.sum() < 150:
        return False, 0.0
    m = hi.astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    num, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best = 0.0
    for i in range(1, num):
        area = float(stats[i, cv2.CC_STAT_AREA])
        L = float(max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]))
        if L < 200 or area / L > 8.0 or area < 200:
            continue
        best = max(best, L)
    return best >= 200, best


RED_CONTRAST = 45.0     # 线的红度要比周围背景高这么多（夕阳水面 6~15，真红线 86~87）


def _contrast_ok(redness, labels, i, top, left, bh, bw, red_mean, need=RED_CONTRAST):
    """线的红色必须明显高出周围一圈背景。

    2026-12-11 夕阳录像：整片水面被染红，红度 50~60、饱和度 115，"红度/粗细"这些
    老条件全部满足 → 收线时满屏都是"红线"，判据乱跳。真红线红度 103~130、
    比周围高 86~87，加这一条就能把水面挡掉。
    """
    pad = 25
    h, w = redness.shape
    t0, l0 = max(0, top - pad), max(0, left - pad)
    t1, l1 = min(h, top + bh + pad), min(w, left + bw + pad)
    patch = redness[t0:t1, l0:l1].astype(np.float32)
    comp = (labels[t0:t1, l0:l1] == i)
    n_comp = int(comp.sum())
    n_ring = patch.size - n_comp
    if n_ring < 50:
        return True
    # 用"整块和 - 组件和"算周围平均，避免每次都做 25x25 膨胀（那样每次调用多 12ms）
    ring_mean = (float(patch.sum()) - red_mean * n_comp) / n_ring
    return (red_mean - ring_mean) >= need


def red_line(img, band=(0.18, 0.70)):
    """红线判据：当帧自身的红色优势度，不写死色相。

    2026-12-11 用录像逐帧量过（1920x1080 录制 → 放大到 2560x1440 再判）：
      红线帧  长边 840~1050，粗细 area/L 3.4~4.2，R 216~223，平均 redness 67~100
      白线帧  同阈值下**没有任何细长红色连通域**
    红线是 2~3px 的细线，被水面/抗锯齿打断成一截截：原来只做 OPEN 没有 CLOSE，
    最长的一段只有几十像素，L>=200 永远过不了 —— 这就是"红线没识别、不点按"的原因。

    只扫画面中段（默认 18%~70% 高）：鱼线只会出现在这段，全屏扫一次 59ms，
    裁掉上下两块后约 30ms，收线时每秒能多点十几次。上方两块 HUD 也因此自动排除。

    收紧要点（都是现场会误判的来源）：
      - 粗细上限：area/长边 <= 8（角色红身是 30000/330 ≈ 90，早被这一条挡掉）
      - 颜色纯度：平均 R >= 150 且平均 redness >= 60（白线 redness ≈ 0）
    """
    h, w = img.shape[:2]
    y1, y2 = int(h * band[0]), int(h * band[1])
    sub = img[y1:y2]
    # 2026-12-12 提速：原来是 sub.astype(np.int16) 整块再 split（5.7M 元素拷贝），
    # 改成 uint8 饱和减法 —— 结果完全等价（255 帧录像逐帧比对 0 处不同），37.8ms -> 20.4ms。
    b, g, r = cv2.split(sub)
    hi = (cv2.subtract(r, g) > 45) & (cv2.subtract(r, b) > 45) & (r > 150)
    redness = cv2.subtract(r, np.maximum(g, b)).astype(np.int16)
    if hi.sum() < 200:
        return False, 0.0
    m = (hi.astype(np.uint8)) * 255
    # 先接断点再除杂点：反了的话 2px 细线会被 OPEN 直接啃没
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    num, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best = 0.0
    for i in range(1, num):
        area = float(stats[i, cv2.CC_STAT_AREA])
        bw = float(stats[i, cv2.CC_STAT_WIDTH])
        bh = float(stats[i, cv2.CC_STAT_HEIGHT])
        L = max(bw, bh)
        if area < 60 or L < 200:
            continue
        # 太"厚"的不是线。角色红身 ≈ 90；原来卡在 8.0，但**夕阳/粉紫天空下真红线会被
        # 泛光和抗锯齿撑到 13~15**（2026-12-13 16:30 录像实测 area/L=14.7，于是整条红线判不出来，
        # 脚本一直长按、不点按 → 跑鱼）。放到 22 仍能挡住红身（90）这类实心块。
        if area / L > 22.0:
            continue
        top, left = stats[i, cv2.CC_STAT_TOP], stats[i, cv2.CC_STAT_LEFT]
        bh_i, bw_i = int(bh), int(bw)
        sel = labels[top:top + bh_i, left:left + bw_i] == i
        if not sel.any():
            continue
        # 只统计**真过了红色阈值**的像素：CLOSE 会把断点之间的背景补进来，
        # 直接统计整块会把平均 redness 稀释掉（实测 78 → 44），红线又判没了
        sel = sel & hi[top:top + bh_i, left:left + bw_i]
        if sel.sum() < 40:
            continue
        px = sub[top:top + bh_i, left:left + bw_i][sel]
        r_mean = float(px[:, 2].mean())
        red_mean = float((px[:, 2].astype(np.int16) - np.maximum(px[:, 1], px[:, 0])).mean())
        # 2026-12-27：11:48 视频里同伴的橙色衣边（x≈0..230, 宽 217~230、area/L≈11~14、
        # redness 仅 60~61）被当成红线 → 整场只点按不扛杆，鱼跑了。真红线实测
        # redness 65~123（短红线 65~67，长线 66~110），把下限从 60 抬到 64。
        if r_mean < 150 or red_mean < 64:
            continue
        if not _contrast_ok(redness, labels, i, top, left, bh_i, bw_i, red_mean):
            continue
        best = max(best, L)

    if best >= 200:
        return True, best

    # 第二遍：红线**连在红色物体上**时（红沙滩、角色红身、红珊瑚），
    # 整块会被上面那条"粗细 <= 8"挡掉 —— 2026-12-11 的 13-39-21 录像就是这样：
    # 最大红块 26 万像素、粗细 300+，而线只有 566 像素长，判据全灭。
    # 做法：把"厚块"用形态学开运算拿掉，剩下的细残差就是线。
    thick = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    thin = cv2.subtract(m, thick)
    num2, lab2, st2, _ = cv2.connectedComponentsWithStats(thin, 8)
    for i in range(1, num2):
        area = float(st2[i, cv2.CC_STAT_AREA])
        L = float(max(st2[i, cv2.CC_STAT_WIDTH], st2[i, cv2.CC_STAT_HEIGHT]))
        # 2026-12-14 岸边实测：红线连在红水/红沙的边缘上时，那条"细残差"是一根
        # **扁平的横条**（高 10~20px），被当成红线 → 线还是白的却在高频点按，鱼跑了。
        # 真鱼线是斜的：实测 bbox 宽 218~294、高 80~108（高/长 ≈ 0.3~0.44）。
        # 所以这里再要一条"竖着也得有 45px"，横条（实测高只有 16px）直接排除。
        if L < 120 or area < 60 or area / L > 6.0:
            continue
        if float(st2[i, cv2.CC_STAT_HEIGHT]) < 45:
            continue
        top, left = st2[i, cv2.CC_STAT_TOP], st2[i, cv2.CC_STAT_LEFT]
        bh_i, bw_i = int(st2[i, cv2.CC_STAT_HEIGHT]), int(st2[i, cv2.CC_STAT_WIDTH])
        sel = ((lab2[top:top + bh_i, left:left + bw_i] == i)
               & hi[top:top + bh_i, left:left + bw_i])
        if sel.sum() < 30:
            continue
        px = sub[top:top + bh_i, left:left + bw_i][sel]
        if float(px[:, 2].mean()) < 140:
            continue
        red_mean2 = float((px[:, 2].astype(np.int16)
                           - np.maximum(px[:, 1], px[:, 0])).mean())
        if red_mean2 < 50:
            continue
        if not _contrast_ok(redness, lab2, i, top, left, bh_i, bw_i, red_mean2):
            continue
        best = max(best, L)
    return best >= 120, best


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
    ('mine', '挖矿', True),         # 和砍树同一套：Tab 切镐斧 → 左键 5 下
    ('water', '浇水', True),
    ('catch', '捕捉/赶海', True),      # 金色徽标一套判据，不再分两个按钮
    ('pickup', '拾取', True),
    ('feed', '进食', True),
    ('walk', '行走', True),
    ('jump', '跳跃', True),
]
ACTION_LABEL = {k: v for k, v, _ in ACTIONS}
BIND_H = 56 + 30 * len(ACTIONS) + 46
NORMAL_H = 210          # 四组按钮：58 + 4*36 + 8

GROUPS = [
    ('钓鱼', ['fishing']),
    ('采集', ['chop', 'mine', 'catch', 'pickup']),
    ('种植', ['water']),
    ('辅助', ['feed', 'walk', 'jump']),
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
                'walk': 0x76, 'jump': 0x77, 'water': 0x78,
                'mine': 0x79}   # F2..F10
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
        self.name = 'Hotkeys'
        self.hud = hud
        self.stop_evt = threading.Event()
        self.prev = {}
        self._was_waiting = False
        self._last_toggle = {}     # 2026-12-27：同动作 0.5s 防抖（同秒 4 次 → 1 次）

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
                        _now = time.time()
                        if _now - self._last_toggle.get(act, 0.0) < 0.5:
                            break
                        self._last_toggle[act] = _now
                        # 记一条：以后"按了没反应"能立刻分出是键没收到，还是动作自己失败了
                        log_event('系统', '热键 %s → %s' % (key_name(vk), ACTION_LABEL.get(act, act)))
                        self.hud.toggle_action(act)
                        break
            time.sleep(0.03)


_BADGE_LAST = [0.0]      # 捕捉/赶海共用冷却，同一次徽标只点一下

class CatchMonitor(threading.Thread):
    """金色标记出现时自动点一下左键。捕捉与赶海共用一套逻辑，只是模板不同。"""

    def __init__(self, hud, action='catch', finder=None, name='捕捉'):
        super().__init__(daemon=True)
        self.name = 'CatchMonitor'
        self.hud = hud
        self.action = action
        self.finder = finder or acts.find_catch_badge
        self.name = name
        self.stop_evt = threading.Event()
        self.last = 0.0

    def run(self):
        low_priority()
        while not self.stop_evt.is_set():
            if stop_requested():
                time.sleep(0.1)
                continue
            if not self.hud.on.get(self.action):
                time.sleep(0.25)
                continue
            # 2026-12-27：钓鱼收线中不让捕捉插左键（同一个金徽标 / 同一只鼠标）
            worker = PICKUP.get('worker')
            if worker is not None and getattr(worker, 'reeling', False):
                time.sleep(0.06)
                continue
            fg = foreground_state()
            if fg == 'self':
                focus_game()
                fg = foreground_state()
            if fg != 'game':
                time.sleep(0.25)
                continue
            if user_busy():
                time.sleep(0.1)
                continue
            try:
                # 只抓角色附近那一块（grab_rect 约 3ms，全屏要 47ms）
                img = core.grab_rect(*acts.GOLD_BOX)
            except Exception:
                time.sleep(0.3)
                continue
            # 只在中段找徽标：实测出现位置 y≈520/664，都落在 15%~85% 内
            ok, pos, score = self.finder(
                img, offset=(acts.GOLD_BOX[0], acts.GOLD_BOX[1]))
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
                    roi = (pos[0] - acts.GOLD_BOX[0] - 45,
                           pos[1] - acts.GOLD_BOX[1] - 45, 90, 90)
                    bad, _, bad_s = acts.find_compost_badge(img, roi=roi)
                    # 容差从 0.02 放到 0.10：金徽标改半分辨率匹配后，堆肥场景的金分
                    # 从 ~1.00 掉到 0.783，堆肥分 0.728，原来那 0.02 的容差就不成立了。
                    # 实测：堆肥 0.783/0.728 会跳过；真捕捉 0.970/0.396、赶海 0.847/0.638 不跳过。
                    if bad and bad_s >= score - 0.10:
                        if now - getattr(self, '_skip_log', 0) > 3.0:
                            self._skip_log = now
                            log_event(self.name, '跳过堆肥徽标（%.2f）' % bad_s)
                        continue
                except Exception:
                    pass
                # 点击前过一遍硬门禁：对话/播种等界面里左键可能推进剧情/操作菜单
                try:
                    if ff.ui_blocked(grab()):
                        time.sleep(0.3)
                        continue
                except Exception:
                    pass
                # 2026-12-27：鱼钩金圆标与捕捉/赶海金徽标同外形（金圆 pin 90x97）；
                # find_gold_badge 对鱼钩标给 0.79，会误点出"碎贝壳/龙虾"卡片并把钓鱼带偏。
                # 用中心鱼钩字形排除：命中鱼钩标就不点。
                try:
                    _gx, _gy = acts.GOLD_BOX[0], acts.GOLD_BOX[1]
                    _cx = int(pos[0] - _gx); _cy = int(pos[1] - _gy)
                    _hc = img[max(0, _cy - 50):_cy + 50, max(0, _cx - 46):_cx + 46]
                    if is_hook_badge(_hc):
                        continue
                except Exception:
                    pass
                # 左键点徽标（不是 F）：点到图标上才会触发捕捉/赶海。
                # 2026-12-22：不用 with input_guard() 无限等锁（浇水/砍树占着时会等很久；
                # 等的时候用户把捕捉关了，拿到锁仍然会点一下）。拿不到锁就下一轮重新识别。
                if not core.INPUT_LOCK.acquire(blocking=False):
                    time.sleep(0.08)
                    continue
                try:
                    if not self.hud.on.get(self.action) or foreground_state() != 'game':
                        continue
                    _w = PICKUP.get('worker')
                    if _w is not None and getattr(_w, 'reeling', False):
                        continue
                    core.click_at(pos[0], pos[1], tag='捕捉徽标')
                finally:
                    core.INPUT_LOCK.release()
                _BADGE_LAST[0] = now
                # 抓到的生物也会弹名字卡片，等一下再 OCR 并记入统计
                threading.Thread(
                    target=read_harvest_async,
                    args=(None, 'catch_%s' % self.name, self.hud),
                    daemon=True).start()
                log_event(self.name, '标记出现（%.2f）已左键点击 @%d,%d' % (score, pos[0], pos[1]))
                self.hud.set(status=self.name, detail=f'标记出现（{score:.2f}）→ 点击')
            time.sleep(0.10)      # 0.15→0.10：抓屏降到 3ms 后，单轮约 140ms


class WaterRoutine(threading.Thread):
    """浇水：Tab 打开工具环 -> 认出洒水桶图标并点选 -> 每 0.2s 点一次左键。"""

    TPL_NAME = 'tpl_water.png'
    WATER_TH = 0.70
    INTERVAL = 0.2

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'WaterRoutine'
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
        core.INPUT_LOCK.acquire()
        try:
            if self.stop_evt.is_set() or not self.hud.on.get('water'):
                log_event('浇水', '取消：已关闭')
                return
            # 边界：游戏必须在前台；点面板按钮时前台是我们自己的 HUD → 唤回游戏；别的窗口 → 取消
            if not ensure_game_foreground():
                log_event('浇水', '取消：游戏不在前台，不发送按键')
                self.hud.set(status='浇水已取消', detail='游戏不在前台')
                return
            # 硬门禁：对话/剧情/播种建造界面里按 Tab、点左键都可能是不可逆操作
            try:
                if ff.ui_blocked(grab()):
                    log_event('浇水', '取消：对话/剧情界面，不在这种界面按键')
                    self.hud.set(status='浇水已取消', detail='当前界面不允许按键')
                    return
            except Exception:
                pass
            if self.stop_evt.is_set() or not self.hud.on.get('water'):
                log_event('浇水', '取消：已关闭')
                return
            log_event('浇水', '开启：按 Tab 打开工具环')
            self.hud.set(status='浇水', detail='按 Tab 打开工具环…')
            core.tap(0x09, 0.05)             # Tab
            time.sleep(0.45)
            if self.stop_evt.is_set() or not self.hud.on.get('water') or stop_requested():
                log_event('浇水', '已取消')
                return

            img = grab()
            found = self._find_can(img)
            if not found:
                log_event('浇水', '工具环里没认出洒水桶，已停止')
                self.hud.set(status='浇水失败', detail='没认出洒水桶图标')
                return
            pos, score = found
            if self.stop_evt.is_set() or not self.hud.on.get('water'):
                log_event('浇水', '已取消')
                return
            core.click_at(pos[0], pos[1])
            log_event('浇水', '已点选洒水桶（%.2f）@%d,%d' % (score, pos[0], pos[1]))
            time.sleep(0.35)
            if self.stop_evt.is_set() or not self.hud.on.get('water'):
                log_event('浇水', '已取消')
                return

            n = 0
            # 浇水要一直按住左键，整段独占输入：否则捕捉线程点一下徽标就会把它松开
            core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)     # 浇水是按住不放
            SELF_HELD['lmb'] = True
            try:
                while not self.stop_evt.is_set() and not stop_requested():
                    if not self.hud.on.get('water'):
                        break
                    if foreground_exe().lower() != CONFIG['target_exe'].lower():
                        log_event('浇水', '停止：游戏不在前台，已松开左键')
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
        finally:
            # 线程任何方式退出都要把开关同步成关；但已经关掉重开（新线程）时旧线程不许把它关掉
            try:
                cur = getattr(self.hud, 'routines', {}).get('water')
                if cur is None or cur is self:
                    self.hud.on['water'] = False
                    self.hud.invalidate()
            except Exception:
                pass
            core.INPUT_LOCK.release()


class ChopRoutine(threading.Thread):
    """Tab 开工具栏 → 点斧镐/镐斧 → **长按左键**固定时长（砍树/挖矿同一套）。

    2026-12-11 按创作者录像实测（14-01-07 砍树、14-01-31 挖矿）：
      按 Tab 开环 → 选斧镐（约 3 秒）→ 长按左键后角色连续挥动，
      约 3 秒一轮（砍树 3 下、挖矿 3~4 下），对象碎掉/倒下后松手即可。
    所以不再"点 N 下"，改成一次长按 3.0 秒。
    """

    def __init__(self, hud, key='chop', label='砍树', hold_sec=None):
        super().__init__(daemon=True)
        self.name = 'ChopRoutine' if key == 'chop' else 'MineRoutine'
        self.hud = hud
        self.key = key
        self.label = label
        self.hold_sec = hold_sec if hold_sec else (HOLD_SEC_CHOP if key == 'chop' else HOLD_SEC_MINE)
        self.stop_evt = threading.Event()

    def run(self):
        label = self.label
        # 整段（Tab→选工具→长按→松开）独占输入，期间捕捉/收线不许插一下左键，
        # 否则长按会被打断成"只挥了一下"（2026-12-11 实测过）
        core.INPUT_LOCK.acquire()
        try:
            if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                log_event(label, '取消：已关闭')
                return
            if not ensure_game_foreground():
                log_event(label, '取消：游戏不在前台，不发送按键')
                self.hud.set(status=label, detail='游戏不在前台，已取消')
                return
            try:
                if ff.ui_blocked(grab()):
                    log_event(label, '取消：对话/剧情界面，不在这种界面按键')
                    self.hud.set(status=label, detail='当前界面不允许按键')
                    return
            except Exception:
                pass
            if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                log_event(label, '取消：已关闭')
                return
            self.hud.set(status=label, detail='按 Tab 打开工具栏')
            core.tap(0x09, 0.05)          # Tab
            # 工具环有展开动画，抓早了只有 0.5 分；重试到认出来为止
            ok, pos, score = False, None, 0.0
            for attempt in range(6):
                time.sleep(0.25 if attempt else 0.45)
                if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                    log_event(label, '取消：已关闭')
                    return
                ok, pos, score = acts.find_axe(grab())
                if ok:
                    break
            if not ok:
                log_event(label, '工具栏里没找到斧镐/镐斧（最好 %.2f）' % score)
                self.hud.set(status=label, detail=f'没找到斧镐/镐斧（{score:.2f}）')
                return
            if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                log_event(label, '取消：已关闭')
                return
            core.click_at(pos[0], pos[1], tag=label + '选工具')
            time.sleep(0.6)
            # 确认工具环已关闭；没关说明这一下没选中，再点一次
            for _ in range(2):
                if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                    log_event(label, '取消：已关闭')
                    return
                nxt = acts.find_axe(grab())
                if not nxt[0]:
                    break
                core.click_at(pos[0], pos[1])
                time.sleep(0.5)
            log_event(label, 'Tab 切到斧镐（%.2f）' % score)
            self.hud.set(status=label, detail=f'已切到斧镐（{score:.2f}），长按左键 {self.hold_sec:.1f}s')
            # 长按前再确认游戏还在前台：中途被切走就取消，不把游戏硬拽回来
            try:
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    log_event(label, '取消：游戏不在前台，不抢前台')
                    self.hud.set(status=label, detail='游戏不在前台，已取消')
                    return
            except Exception:
                pass
            if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                log_event(label, '取消：已关闭')
                return
            px, py = screen.px(1280, 800)
            user32.SetCursorPos(int(px), int(py))
            time.sleep(0.05)
            t0 = time.time()
            was_cancelled = False
            core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)
            try:
                deadline = t0 + self.hold_sec
                while time.time() < deadline:
                    if self.stop_evt.is_set() or not self.hud.on.get(self.key):
                        was_cancelled = True
                        log_event(label, '取消：已关闭，松开左键')
                        break
                    if self.hud.stop_evt_check():
                        was_cancelled = True
                        log_event(label, '取消：急停/钓鱼停止，松开左键')
                        break
                    if foreground_exe().lower() != CONFIG['target_exe'].lower():
                        was_cancelled = True
                        log_event(label, '停止：游戏不在前台，提前松开左键')
                        break
                    time.sleep(0.05)
            finally:
                core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
            elapsed = time.time() - t0
            if was_cancelled:
                cur = getattr(self.hud, 'routines', {}).get(self.key)
                if cur is self:
                    self.hud.set(status=label + '已取消', detail='已松开左键')
            else:
                log_event(label, '长按左键 %.1fs（实际按住 %.1fs）' % (self.hold_sec, elapsed))
                self.hud.set(status=label, detail='长按 %.1fs 完成' % self.hold_sec)
        finally:
            core.INPUT_LOCK.release()
            # 旧线程不许把重新开启的新状态覆盖掉
            cur = getattr(self.hud, 'routines', {}).get(self.key)
            if cur is None or cur is self:
                self.hud.on[self.key] = False


class GameWatchdog(threading.Thread):
    """游戏一关掉就自己收尾退出，不留一个看不见的进程在后台。

    用户口径：退出游戏后要能确定脚本没了 —— 所以窗口直接消失，
    并且先松开可能按住的 W/F/鼠标，避免影响别的程序。
    """

    GONE_LIMIT = 3        # 连续 3 次（约 6 秒）看不到游戏窗口就退出

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'GameWatchdog'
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
                        log_event('系统', '游戏已退出，脚本自动结束')
                    except Exception:
                        pass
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

    RECOVER_WAIT = 3.0      # 按完后最多盯 3 秒（原来是 8 秒，那 8 秒里界面一直挂着"已按 Z"）
    COOLDOWN = 3.0          # 没吃上时多久重试一次（原来 15 秒，等得太久）

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'FeedMonitor'
        self.hud = hud
        self.stop_evt = threading.Event()
        self.last_press = 0.0

    def run(self):
        while not self.stop_evt.is_set():
            if stop_requested():
                time.sleep(0.1)
                continue
            if not self.hud.feed_on or not is_admin():
                time.sleep(0.5)
                continue
            # 收线中游戏不让吃（按了也没用，还会打断这一竿）——只有这一种情况让路
            worker = PICKUP.get('worker')
            if worker is not None and getattr(worker, 'reeling', False):
                time.sleep(0.2)
                continue
            # 用户口径（2026-12-11）：体力一旦显示 0，补体力是第一要务 ——
            # 边走边吃、可以打断普通操作；**只有正在收线时例外**：游戏不让吃，
            # 按了也白按，还会把这一竿打断（见上面的 reeling 检查）。
            try:
                # 只抓体力槽那一小块：全屏 47ms → 局部约 5ms
                zero, score = stamina.is_zero(core.grab_rect(*stamina.BOX))
            except Exception:
                time.sleep(0.3)
                continue
            if zero is None:            # 模板缺失/槽位不可见
                time.sleep(0.2)
                continue

            if not zero:
                self.zeros = 0
                time.sleep(0.06)          # 快速轮询：反应快
                continue

            # 连续 2 帧判定为 0 才按（约 0.13 秒确认），避免单帧误判
            self.zeros = getattr(self, 'zeros', 0) + 1
            if self.zeros < 2:
                time.sleep(0.06)
                continue
            self.zeros = 0

            now = time.time()
            if now - self.last_press < self.COOLDOWN:
                time.sleep(0.1)
                continue

            # 游戏不在前台按键会被丢；前台是我们自己的 HUD 时把前台还给游戏
            # （这不是抢用户的焦点：用户真切到别的程序时 'away' 直接跳过）
            fg = foreground_state()
            if fg == 'self':
                focus_game()
                time.sleep(0.08)
                fg = foreground_state()
            if fg != 'game':
                time.sleep(0.2)
                continue

            # 硬门禁：对话/输入框界面里 Z 可能被游戏当成确认/打字，不能按
            try:
                if ff.ui_blocked(grab()):
                    time.sleep(0.25)
                    continue
            except Exception:
                pass
            core.tap(0x5A, 0.012)       # Z —— 一下就好（长按会连吃/进动画）
            self.last_press = now
            log_event('进食', '体力为 0，立刻按 Z 进食（边走边吃，不等手头动作）')
            self.hud.set(detail='体力为 0，已按 Z 进食（边走边吃）')

            # 盯 3 秒看恢复；没恢复就回去继续轮询，冷却到了会再按一次
            t0 = time.time()
            recovered = False
            while time.time() - t0 < self.RECOVER_WAIT:
                if not self.hud.feed_on or self.stop_evt.is_set():
                    break
                time.sleep(0.2)
                try:
                    z2, _ = stamina.is_zero(core.grab_rect(*stamina.BOX))
                except Exception:
                    continue
                if z2 is False:
                    recovered = True
                    break
            log_event('进食', '体力已恢复' if recovered else '按了 Z 3 秒仍为 0，稍后重试')
            self.hud.set(detail=('体力已恢复' if recovered else
                                 '按了 Z 但体力仍是 0：没有食物就补充，稍后会自动重试'))


class JumpMonitor(threading.Thread):
    """看到右侧黄色跳跃按钮亮起就按空格（带冷却，避免连跳）。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'JumpMonitor'
        self.hud = hud
        self.stop_evt = threading.Event()
        self.last = 0.0

    JUMP_TH = 0.25      # 实测按钮亮起只有 0.31；0.72 是我设错了，永远不会触发

    def run(self):
        while not self.stop_evt.is_set():
            if stop_requested():
                time.sleep(0.1)
                continue
            if not self.hud.on.get('jump'):
                time.sleep(0.2)
                continue
            fg = foreground_state()
            if fg == 'self':
                focus_game()
                fg = foreground_state()
            if fg != 'game':
                time.sleep(0.2)
                continue
            if user_busy():
                time.sleep(0.1)
                continue
            try:
                # 只抓跳跃钮那一小块（全屏 27~57ms -> 局部 3ms）；这条线程 0.06s 一轮
                ratio = jump.jump_ratio(core.grab_rect(*JUMP_BOX))
            except Exception:
                time.sleep(0.3)
                continue
            if ratio < self.JUMP_TH:
                self.hits = 0
                time.sleep(0.06)
                continue
            self.hits = getattr(self, 'hits', 0) + 1
            now = time.time()
            # 连续 2 帧确认，避免一闪而过的黄色物误触发
            if self.hits >= 2 and now - self.last > 0.6:
                # 真要按空格了才抓整屏：有对话框/输入框时空格会被当成打字（2026-12-10 实测）
                try:
                    if ff.ui_blocked(grab()):
                        time.sleep(0.3)
                        continue
                except Exception:
                    pass
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    time.sleep(0.3)
                    continue
                core.tap(0x20, 0.06)        # Space
                self.last = now
                log_event('跳跃', '按钮亮起（%.2f）已按空格' % ratio)
                self.hud.set(detail=f'跳跃按钮亮起（{ratio:.2f}）→ 空格')
            time.sleep(0.06)


class WalkHold(threading.Thread):
    """自动行走：开启后持续按住 W，关掉就松开。"""

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'WalkHold'
        self.hud = hud
        self.stop_evt = threading.Event()
        self.held = False

    def run(self):
        paused = False
        while not self.stop_evt.is_set():
            if stop_requested():
                if self.held:
                    core.key_up(0x57)
                    self.held = False
                    SELF_HELD['w'] = False
                    paused = True
                time.sleep(0.1)
                continue
            want = bool(self.hud.on.get('walk'))
            if not want:
                paused = False
                if self.held:
                    core.key_up(0x57)
                    self.held = False
                    SELF_HELD['w'] = False
                time.sleep(0.05)
                continue
            try:
                game_fg = foreground_exe().lower() == CONFIG['target_exe'].lower()
            except Exception:
                game_fg = False
            if not self.held and not paused:
                # 刚开启：右键把前台唤回游戏，再按住 W（用户按 F7/点面板就是要在游戏里走）
                try:
                    if not game_fg:
                        focus_game()
                        time.sleep(0.1)
                        game_fg = foreground_exe().lower() == CONFIG['target_exe'].lower()
                except Exception:
                    pass
                if not game_fg:
                    paused = True
                    time.sleep(0.2)
                    continue
                core._mouse(0, 0, 0x0008)        # 右键按下
                time.sleep(0.05)
                core._mouse(0, 0, 0x0010)        # 右键抬起
                time.sleep(0.2)
                core.key_down(0x57)          # W
                self.held = True
                SELF_HELD['w'] = True
                log_event('行走', '右键唤前台后开始按住 W')
            elif not self.held and paused:
                if not game_fg:
                    time.sleep(0.15)
                    continue
                # 回到游戏自动继续按住 W（不抢前台：等游戏自己变回前台）
                core.key_down(0x57)
                self.held = True
                SELF_HELD['w'] = True
                paused = False
                log_event('行走', '恢复：游戏回到前台，继续按住 W')
            elif self.held and not game_fg:
                # 别的窗口在前台：松开 W，不要把 W 一直按进别的程序
                core.key_up(0x57)
                self.held = False
                SELF_HELD['w'] = False
                paused = True
                log_event('行走', '暂停：游戏不在前台，已松开 W')
            time.sleep(0.05)
        if self.held:
            core.key_up(0x57)
            SELF_HELD['w'] = False


# ---------- 悬浮窗 ----------

class Hud:
    def __init__(self):
        self.w = 540
        self.h = NORMAL_H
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
        self.routines = {}           # 正在跑的 砍树/挖矿/浇水 线程，用来支持"再按一次取消"
        self.feed_on = True
        self.font = self._mkfont(16, 600)
        self.font_s = self._mkfont(13, 400)
        # 双缓冲的内存 DC 复用（窗口尺寸不变就一直用同一块，换尺寸才重建）
        self._mem_dc = None
        self._mem_bmp = None
        self._mem_sz = (0, 0)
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
            # 只有内容变了才重绘：原来无条件 120ms 刷一次，空闲时也在画（8 次/秒）
            if self._dirty:
                self._dirty = False
                user32.InvalidateRect(hwnd, None, False)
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
        # 内存 DC/位图**复用**：原来每次重绘都 CreateCompatibleBitmap+DeleteObject，
        # 8 次/秒在 GDI 里反复申请/释放（实测这份进程 system time > user time）。
        if self._mem_dc is None or self._mem_sz != (self.w, self.h):
            if self._mem_dc:
                gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = u32(gdi32.CreateCompatibleDC(ps.hdc))
            self._mem_bmp = u32(gdi32.CreateCompatibleBitmap(ps.hdc, self.w, self.h))
            gdi32.SelectObject(self._mem_dc, self._mem_bmp)
            self._mem_sz = (self.w, self.h)
        mem = self._mem_dc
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

            self._text(hdc, 50, 6, self.w - 348 - 58, 24, self.status, self.font, TEXT_MAIN)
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

            # 标题栏：键位 / 重启 / 更新 / 统计 / 日志 / 退出 / 收起（右起，48 宽、52 步进）
            for name, label in (('update', '更新'), ('restart', '重启'), ('log', '日志'),
                                ('tally', '统计'), ('keys', '键位'), ('fold', '收起'),
                                ('quit', '退出')):
                rx = self.w - {'quit': 52, 'fold': 104, 'keys': 156, 'tally': 208,
                               'log': 260, 'restart': 312, 'update': 364}[name]
                rect = (rx, 5, 48, 22)
                round_fill(hdc, rect[0], rect[1], rect[2], rect[3], 6, BTN_ALT)
                self._text(hdc, rect[0] + 7, rect[1] + 2, 40, 18, label, self.font_s, 0xFFFFFF)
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
                elif name == 'restart':
                    log_event('系统', '点「重启」，换新代码重新启动')
                    try:
                        clear_stuck_input()
                    except Exception:
                        pass
                    self.restart()

                elif name == 'keys':
                    try:
                        open_keys(self)
                    except Exception as e:
                        self.set(detail='打开键位窗失败: %s' % e)
                elif name in self.on:
                    self.toggle_action(name)
                return

    def restart(self):
        """用同一个解释器/脚本重新拉起自己，让改过的代码生效。

        本进程是提权进程，外面（普通权限的终端）杀不掉也起不了，
        只有它自己能把继任者拉起来 —— 子进程继承管理员权限，不会再弹 UAC。
        """
        try:
            script = os.path.abspath(__file__)
            subprocess.Popen([sys.executable, script],
                             cwd=os.path.dirname(script),
                             env=_restart_child_env(),
                             close_fds=True,
                             creationflags=0x00000008)   # DETACHED_PROCESS
        except Exception as e:
            self.set(detail='重启失败：%s（请手动重开）' % e)
            self.invalidate()
            return
        time.sleep(0.4)
        os._exit(0)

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
        # 只认"当前正在运行的钓鱼 Worker"。以前只看 self.worker，
        # 钓鱼停过一次后旧 worker.stop_evt 一直 set，之后每次砍树长按都会立刻中断。
        return bool(self.running and self.worker and self.worker.stop_evt.is_set())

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
            log_event('系统', '自动拾取：%s' % ('开' if self.on[act] else '关'))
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
            log_event('系统', '捕捉/赶海：%s' % ('开' if self.on[act] else '关'))
            return
        if act in ('chop', 'mine'):
            label = '砍树' if act == 'chop' else '挖矿'
            if self.on.get(act):
                # 再按一次 = 取消（2026-12-22：以前直接 return，关不掉正在长按的动作）
                self.on[act] = False
                th = self.routines.pop(act, None)
                if th is not None:
                    th.stop_evt.set()
                self.set(status=label + '已取消', detail=f'{label}：已取消')
                self.invalidate()
                return
            self.on[act] = True
            hold_sec = HOLD_SEC_CHOP if act == 'chop' else HOLD_SEC_MINE
            tool = '斧镐' if act == 'chop' else '镐斧'
            self.set(detail=f'{label}：Tab 切{tool} → 长按左键 {hold_sec:.1f} 秒')
            th = ChopRoutine(self, key=act, label=label)
            self.routines[act] = th
            th.start()
            return
        if act == 'water':
            if self.on.get(act):
                self.on[act] = False
                th = self.routines.pop('water', None)
                if th is not None:
                    th.stop_evt.set()
                self.set(status='浇水已取消', detail='浇水：关')
                self.invalidate()
                return
            self.on[act] = True
            self.set(detail='浇水：Tab 切洒水桶 → 按住左键持续浇；再按一次停')
            th = WaterRoutine(self)
            self.routines['water'] = th
            th.start()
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
        # 2026-12-18：「拾取」是独立开关（只能由 拾取/F5 切换）。
        # 以前这里无条件 pickup_on(self)，用户把拾取关掉后再开钓鱼就会把拾取线程重新拉起来，
        # 而按钮还是灰的 → 表现为"拾取关了却还在拾取"。
        self.set(status='钓鱼中')

    def stop(self):
        if self.worker:
            self.worker.stop_evt.set()
        self.running = False
        self.on['fishing'] = False
        # 同理：停钓鱼不能顺手把拾取也停掉（拾取开着就该一直开着）。
        # 也不要在这里 clear_stuck_input()：它会松开 F/W，而 F/W 可能是开启中的
        # 拾取/行走正按着的键（会让它们的"按住中"状态和真实按键对不上）。
        # Worker 退出循环时会自己松开它按着的左键。
        self.set(status='已停止')

    def toggle_pickup(self):
        self.toggle_action('pickup')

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
        # 拾取/采摘也要计入统计：捡完立刻开始认字
        # （海胆、贝壳这类赶海物都是走 F 拾取，不走金色徽标）
        def _grab_and_read():
            read_harvest_async(None, 'pick_%d' % n, hud)
        threading.Thread(target=_grab_and_read, daemon=True).start()

    def busy():
        # 砍树/挖矿整套动作期间（切工具 + 长按）也让路：
        # 树一倒就会掉东西，掉落物立刻触发拾取，结果变成一边砍一边捡。
        # 等砍完（on['chop']/on['mine'] 由 ChopRoutine 的 finally 复位）再恢复拾取。
        if hud.on.get('chop') or hud.on.get('mine'):
            return True
        # 浇水按住左键期间也让路，避免 F 键交互打断浇水
        if hud.on.get('water'):
            return True
        # 收线时也要让路
        if getattr(PICKUP.get('worker'), 'reeling', False):
            return True
        # 玩家自己在按键/走 WASD 时不碰输入设备（SELF_HELD 的自动行走 W 不算）
        if user_busy():
            return True
        # 游戏不在前台（含我们自己的 HUD/日志窗在前台）时不要往别的窗口按 F
        try:
            return foreground_state() != 'game'
        except Exception:
            return True

    PICKUP['th'] = AutoPickup(
        on_event=on_event,
        pause_when=busy,
    )
    PICKUP['th'].start()


def pickup_off():
    th = PICKUP.get('th')
    if th is not None:
        th.stop_evt.set()
        try:
            th.join(timeout=0.5)     # 等旧线程松开 F 并退出，避免旧线程把新线程的 F 松掉
        except Exception:
            pass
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


def corner_white(img):
    """右下角区域的白像素占比——收线转轮是亮白的，沙滩上的 Tab 图标不是。"""
    x1, y1, x2, y2 = CORNER
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return 0.0
    g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    return float((g > 200).mean())


# 2026-12-26 晚（20:44 视频）：夜钓/暗色水面，右下角咬钩只亮「暗黄环」：
#   corner_gold 仅 0.001、tpl_bite_hook 0.39~0.52（<0.53）→ 旧 is_hook / 弱闪全认不到。
# 但浮标上方的黄色「鱼钩圆标」仍是亮黄：2560 下固定约 92x100、面积 ~6000 px。
# 待机每轮抓这块中央水面（约 10ms）找黄标；命中即当咬钩提示。
BADGE_ROI = screen.box((700, 230, 1750, 860))
BADGE_AREA = (4800, 7200)       # 2560x1440 实测；按 screen.S² 缩放
BADGE_W = (85, 100)
BADGE_H = (93, 108)
_BADGE_DS = 0.5                 # ROI 缩一半再找色块（约 3.8ms）；阈值一起缩
HOOK_BADGE_TH = 0.80            # 中心 52x52 鱼钩字形（鱼钩 0.99+；捕捉/赶海/堆肥 0.27~0.54）


def is_hook_badge(badge):
    """金圆徽标中心是不是「鱼钩」字形。
    捕捉/赶海/堆肥金徽标与钓鱼鱼钩标外形相同（金圆 pin ~90x97），整图/金色轮廓模板会互撞。
    取 90x100 灰度中心 52x52：鱼钩标 0.99+，捕捉/赶海/堆肥 0.27~0.54（2026-12-27 实测）。"""
    if badge is None or getattr(badge, 'size', 0) == 0 or TPL_HOOK_BADGE is None:
        return False
    try:
        g = cv2.cvtColor(cv2.resize(badge, (90, 100)), cv2.COLOR_BGR2GRAY)
        t = cv2.cvtColor(cv2.resize(TPL_HOOK_BADGE, (90, 100)), cv2.COLOR_BGR2GRAY)
        return float(cv2.matchTemplate(g[18:70, 18:70], t[18:70, 18:70],
                                       cv2.TM_CCOEFF_NORMED)[0][0]) >= HOOK_BADGE_TH
    except Exception:
        return False


def badge_present(roi):
    """roi = grab_rect(*BADGE_ROI) 的中央水面区（或从整屏按 BADGE_ROI 裁出）。
    黄色圆标尺寸固定（2560 基准 92x100 / 面积约 6000）；旧 4 段录像扫描 0 误报。"""
    if roi is None or getattr(roi, 'size', 0) == 0:
        return False
    s = screen.S * _BADGE_DS
    small = (cv2.resize(roi, (0, 0), fx=_BADGE_DS, fy=_BADGE_DS,
                        interpolation=cv2.INTER_AREA)
             if _BADGE_DS != 1.0 else roi)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h, sat, val = cv2.split(hsv)
    m = ((h > 15) & (h < 38) & (sat > 110) & (val > 160)).astype(np.uint8)
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(m, 8)
    for i in range(1, n):
        a = int(stats[i, cv2.CC_STAT_AREA])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        hh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if not (BADGE_AREA[0] * s * s <= a <= BADGE_AREA[1] * s * s
                and BADGE_W[0] * s <= w <= BADGE_W[1] * s
                and BADGE_H[0] * s <= hh <= BADGE_H[1] * s):
            continue
        # 尺寸对上还不够：捕捉/赶海金徽标也是 90x97 金圆 pin。
        # 2026-12-27：路之屿开了捕捉后，Worker 把蝴蝶徽标当鱼咬钩 → 假"上鱼"。
        x = int(stats[i, cv2.CC_STAT_LEFT] / _BADGE_DS)
        y = int(stats[i, cv2.CC_STAT_TOP] / _BADGE_DS)
        ww = int(w / _BADGE_DS)
        hhh = int(hh / _BADGE_DS)
        pad = 4
        x0 = max(0, x - pad); y0 = max(0, y - pad)
        x1 = min(roi.shape[1], x + ww + pad); y1 = min(roi.shape[0], y + hhh + pad)
        if is_hook_badge(roi[y0:y1, x0:x1]):
            return True
    return False




class Worker(threading.Thread):
    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'Worker'
        self.hud = hud
        self.stop_evt = threading.Event()
        self.det = BiteDetector(conf=CONFIG['conf'])
        self.reeling = False          # 收线时让自动拾取让路
        self._hook_gold = 0.0         # is_hook 最近一次看到的金色占比
        self._hook_weak = False       # 最近一次 is_hook 是否走"弱闪"分支

    def hold(self, down, tag='收线'):
        core._mouse(0, 0, (core.MOUSEEVENTF_LEFTDOWN if down else core.MOUSEEVENTF_LEFTUP), tag if down else '')

    CLICK_HOLD = 0.015      # 左键按住的时长（原 0.03；和 red_tap 一起减半才算真的翻倍）

    def click(self, tag='收线点按'):
        self.hold(True, tag)
        time.sleep(self.CLICK_HOLD)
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
        self.hold(True, '抛竿')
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
        self._best_glyph = 0
        global _LAST_FRAME
        while time.time() - t0 < sec:
            if self.stop_evt.is_set() or stop_requested():
                break
            im = grab()
            cur = bl_crop(im)
            r = bl_ratio(base, cur)
            # 卡片判据：左侧出现"白色文字量"最多的那一帧才是卡片帧。
            # 只按"变化最大"挑帧会挑到云/水波变化的帧（实测存下来是沙地）。
            # 2026-12-28：只盯名字带（CARD_NAME_BOX），不再看整块 BL ——
            # 钓鱼时左上角常驻「V 点击切换材料」提示，整块 BL 会把提示白字当成鱼名卡
            # （14:40:34 的 144034 就是这样误报上鱼，其实没有卡）。
            cx1, cy1, cx2, cy2 = CARD_NAME_BOX
            region = im[cy1:cy2, cx1:cx2]
            w = text_pixels(region)
            gcnt, garea = _name_glyph_stats(region)
            if w > getattr(self, '_best_text', 0) or r > best or gcnt > getattr(self, '_best_glyph', 0):
                if w > getattr(self, '_best_text', 0):
                    self._best_text = w
                    best_frame = im
                if gcnt > getattr(self, '_best_glyph', 0):
                    self._best_glyph = gcnt
                    if best_frame is None:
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
        glyph = getattr(self, '_best_glyph', 0)
        # 2026-12-12 实测：夜里水面晃动 46.3% 变化、白字 0，被旧判据（txt>=350 或 变化>=0.25）
        # 判成"上鱼"，接着去认一张根本没有卡片的图 → 统计漏记。
        # 真上鱼的白字量是 1779 / 2171，所以以白字为主；变化比只在白字也有一点时才作补充。
        # 卡片白字 = 20~40px 高的字块（卡片上通常 3~4 个）；草地小花/沙滩白点只有 0~1 个。
        # 实测草地三朵小花 421 个白像素、和两字卡几乎一样多，光看白像素总量分不开。
        try:
            cx1, cy1, cx2, cy2 = CARD_NAME_BOX
            gf, af = _name_glyph_stats(best_frame[cy1:cy2, cx1:cx2]) if best_frame is not None else (0, 0)
        except Exception:
            gf, af = 0, 0
        caught = gf >= 2 and af >= 450
        return caught, best, txt

    def reel_data(self, img):
        """返回 (模板分, 白占比, 金色占比, 咬钩模板分)——判定与日志共用。"""
        if img is None:
            return 0.0, 0.0, 0.0, 0.0
        try:
            rs = float(corner_score(img, TPL_REEL)) if TPL_REEL is not None else 0.0
        except Exception:
            rs = 0.0
        try:
            hs = float(corner_score(img, TPL_HOOK)) if TPL_HOOK is not None else 0.0
        except Exception:
            hs = 0.0
        try:
            g = corner_gold(img)
        except Exception:
            g = 0.0
        return rs, corner_white(img), g, hs

    def is_reel(self, img, allow_glow=False):
        """右下角是否处于"收线中"（正在搏鱼）。

        2026-12-11 收紧：只比模板分不够——**沙滩走路时右下角的 Tab 图标也能到 0.69**
        （阈值 0.50），于是走路时莫名进收线、按住/点左键。现在要求两件事同时成立：
          · 模板分 >= REEL_TH(0.55)
          · 转轮区"确实亮着"：右下角白像素占比 >= 0.13（沙滩最高 0.11，真收线 0.17~0.19）
        实测（0.2 秒/帧）：
          沙滩走路 255 帧：连续两帧命中 **0 处** → 二帧确认后一次都不会误触发
          钓鱼收线段：7.2~10.6 秒全程命中 → 正常进入
        """
        if TPL_REEL is None or img is None:
            return False
        rs, white, gold, hook = self.reel_data(img)
        if rs < REEL_TH:
            return False
        # 咬钩那一刻右下角是"大金圈"（金色 0.40~0.49、鱼钩模板 0.59~0.67），
        # 那不是收线，必须先点一下左键把钩定住，所以这里排除掉。
        if hook >= HOOK_TPL:
            return False
        if white >= CORNER_WHITE:
            return True
        # 2026-12-22：把"待机时进入收线"和"已经收线后的续航"分开（allow_glow）。
        # 12-17 抓到的"带黄色光晕的钩子"（轮 0.57~0.75、白 0.038~0.046、金 0.03~0.05）
        # 不只出现在搏鱼中：淡水上鱼后 / 海鱼收尾 / 夜晚待机都有同样的金色光晕。
        # 待机时拿它当进入条件会无故长按 15 秒（12-22 00:21:32 / 00:22:04 两段实测）。
        # 待机只认真转轮（白>=0.13）；进入收线后（allow_glow=True）才允许光晕算"还在收线"，
        # 这时靠每轮看鱼名卡片来判定结束（见 run() 里的 card_name_present）。
        if allow_glow and gold >= REEL_GOLD and 0.03 <= white <= 0.07:
            return True
        return False

    def is_hook(self, img):
        """右下角是否弹出"金圈鱼钩"——鱼咬钩了，必须点一下左键才能开始收线。

        两个条件都满足才算咬钩（2026-12-11 加第二道，因为**红沙滩上走路会误触发**）：
          · 金色占比 >= BITE_GOLD   —— 图标亮起来是金色
          · 鱼钩模板分 >= HOOK_TPL  —— 沙滩/石头只有 0.42，真咬钩 0.59~0.67
        实测（2560x1440）：
          真咬钩   金色 0.235~0.307，模板 0.59~0.67
          红沙滩   金色 0.001~0.015，模板 0.24~0.42
        """
        if img is None:
            return False
        gold = corner_gold(img)
        self._hook_gold = gold
        self._hook_weak = False
        if gold < BITE_GOLD:
            # 2026-12-26：弱闪咬钩（高稀有鱼）。金色 0.008~0.08 + 鱼钩模板 >=0.53。
            # 旧过渡帧 gold 0.09~0.14 / hook 0.53~0.57 仍不算（保持旧判据）。
            if TPL_HOOK is None:
                return False
            if gold < BITE_GOLD_WEAK or gold > BITE_GOLD_WEAK_MAX:
                return False
            if corner_score(img, TPL_HOOK) < HOOK_TPL_WEAK:
                return False
            self._hook_weak = True
            return True
        if TPL_HOOK is None:
            return True
        return corner_score(img, TPL_HOOK) >= HOOK_TPL


    def run(self):
        """状态机：**只有右下角从"鱼竿"变成"收线轮"时才动作**，变回去立刻停手。

        用户口径：只在识别到那块变化时才执行操作，其余时候一次都不点。
        """
        low_priority()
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
        last_catch_t = 0.0
        armed = True
        clear_frames = 0
        paused = False
        loop_i = 0
        idle_i = 0
        last_block = None
        last_reel = False
        last_yel = (False, 0.0)
        corner_sampled = True
        ui_paused = False
        ui_reason = ''
        hot_until = 0.0               # 看到金色开始变亮后的快速轮询截止时间

        def release():
            nonlocal holding
            if holding:
                self.hold(False)
                holding = False

        while not self.stop_evt.is_set() and not stop_requested():
            fg = foreground_state()
            if fg != 'game':
                if fg == 'self':
                    # 用户点的是我们自己的 HUD（按钮/日志窗）——不算"切走"，
                    # 把前台还给游戏，不中断收线。
                    focus_game()
                else:
                    # 别的窗口在前台：停手，**不抢前台**（抢了就等于把用户切走的游戏拽回来）
                    release()
                    self.reeling = False
                    if not paused:
                        paused = True
                        log_event('钓鱼', '暂停：游戏不在前台（切回自动继续）')
                    self.hud.set(status='已暂停', detail='游戏不在前台，切回来自动继续')
                    time.sleep(0.15)      # 暂停期间不抓屏，省 CPU
                    continue
            elif paused:
                paused = False
                log_event('钓鱼', '恢复：游戏回到前台，继续钓')
                self.hud.set(detail='游戏回到前台，继续')

            loop_i += 1
            # 2026-12-12 提速（咬钩响应）：待命时咬钩提示只出现在右下角，不再每帧抓整屏
            # （47ms），只抓那一小块（10ms）贴进复用的整帧画布，上层判定函数一行不用改。
            # 整屏每 4 帧抓一次，供"别在对话/播种界面乱按"的硬门禁使用。
            if self.reeling:
                img = grab()
                ui_frame = img
            else:
                idle_i += 1
                # 暂停中每帧都整屏复查：界面一消失就能立刻恢复（不用等 4 帧≈0.6s）
                # 热轮询（金色开始变亮）期间只抓角部，避免整屏 47ms 拖慢弱闪采样
                if (idle_i % 4 == 1 and time.time() >= hot_until) or ui_paused:
                    img = grab()
                    ui_frame = img
                else:
                    img = corner_canvas()
                    ui_frame = None
            if ui_frame is not None:
                block = ff.ui_blocked(ui_frame)
                last_block = block
            else:
                block = last_block
            if block:
                release()
                self.reeling = False
                if not ui_paused:
                    ui_paused = True
                    ui_reason = block
                    log_event('钓鱼', '暂停：%s（离开界面自动继续）' % block)
                self.hud.set(status='已暂停', detail=f'{block}，离开界面后自动继续')
                time.sleep(0.15)
                continue
            elif ui_paused:
                # 2026-12-18：原来这里 break 把 Worker 线程直接打死，
                # 但 hud.on['fishing']/running 还停在"开"（绿色）→ 界面显示开着却再也不触发，
                # 只能手动关一次再开一次。改成暂停，界面离开后自动恢复。
                ui_paused = False
                log_event('钓鱼', '恢复：已离开%s，继续钓' % (ui_reason or '阻挡界面'))
                ui_reason = ''

            # 玩家自己在按（按住左键瞄准蓄力、或在走 W/A/S/D）时，一律不碰输入设备
            # —— 否则会打断蓄力/误抛竿。等玩家松手再继续。
            if not holding and user_busy():
                reel_hits = 0
                self.hud.set(status='待命中（你在操作）',
                             detail='你按住/在走，脚本不插手')
                time.sleep(0.08)
                continue

            # 2026-12-26：夜钓暗色水面右下角只亮暗黄环（corner_gold 0.001）；浮标上方黄标仍亮。
            # 待机时每轮检测黄标；本轮有整屏帧就直接裁，没有就单独抓 BADGE_ROI（约 10ms）。
            badge = False
            if not self.reeling and not ui_paused:
                try:
                    if ui_frame is not None:
                        bx1, by1, bx2, by2 = BADGE_ROI
                        badge = badge_present(img[by1:by2, bx1:bx2])
                    else:
                        badge = badge_present(core.grab_rect(*BADGE_ROI))
                except Exception:
                    badge = False

            # 一帧同时算出两种状态，避免重复匹配。
            # 2026-12-12：收线中每 2 帧看一次（12.9ms -> 平均 6.5ms）——退出判定要连续
            # 12 帧没信号才成立，采样间隔翻倍只是让"结束"最多晚 0.1 秒。
            if self.reeling and loop_i % 2 == 1:
                reel = last_reel
                hook = False
                corner_sampled = False
            elif (not self.reeling) and loop_i % 2 == 1:
                # 待命时"收线轮图标"这条路本来就要连续 2 帧，隔帧看一眼不影响；
                # 咬钩提示必须每帧看（那是要立刻点的），它只花 0.4ms。
                reel = last_reel
                hook = self.is_hook(img)
                corner_sampled = True
            else:
                # 待机时只认"真转轮"；已经在收线中才允许金色光晕续航（见 is_reel）
                reel = self.is_reel(img, allow_glow=self.reeling)
                hook = self.is_hook(img)
                corner_sampled = True
                last_reel = reel
            if badge:
                hook = True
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
            # 2026-12-27：误把别的卡当“上鱼”后 armed=False；若右下角收线轮还亮着，
            # clear_frames 永远到不了 6 → 一直卡「待命中」（12:01:51~12:02:12 实测 .83~.87 不动）。
            # 2 秒后强制重新允许进入，不再永久卡死。
            if (not armed) and last_catch_t and time.time() - last_catch_t >= 2.0:
                armed = True
            reel_hits = reel_hits + 1 if ((reel or hook) and armed) else 0
            # 咬钩提示（金圈 + 鱼钩图标）本身很特异（沙滩金色只有 0.05、真咬钩 0.23~0.31），
            # 稀有鱼只闪零点几秒，**第一帧命中就直接点**，不再等第二帧确认；
            # 只有"收线轮图标"那条路仍需连续 2 帧（它会和沙滩 Tab 图标混）。
            reeling = reel_hits >= 2 or hook

            # 2026-12-22：鱼名卡片出现得比"收线图标消失"早得多 ——
            #   淡水/普通海鱼：咬钩点下后约 1 秒就出卡（旧流程按住不放 ~10s，等图标消失才找卡，早没了）；
            #   海鱼收尾：红/白线结束后、图标还在金色光晕时出卡（旧流程同样硬等到光晕消失）。
            # 所以只要还按着左键，就每轮看一次鱼名那一行；看到就立刻停手记上鱼。
            if self.reeling and card_name_present(img):
                _ratio = bl_ratio(base_bl, bl_crop(img)) if base_bl is not None else 0.0
                shot = save_harvest(img)
                release()
                self.reeling = False
                armed = False
                last_catch_t = time.time()
                clear_frames = 0
                idle_frames = 0
                last_reel = False
                if dbg_log:
                    dbg_log.close()
                    dbg_log = None
                caught_total += 1
                read_harvest_async(img, shot, self.hud)
                log_event('钓鱼', '上鱼！累计 %d 条（收线途中看到鱼名卡，变化 %.1f%%，卡片 %s）'
                          % (caught_total, _ratio * 100, shot))
                self.hud.set(status=f'上鱼！累计 {caught_total} 条',
                             detail='正在识别获得物品…')
                base_bl = None
                last_red = None
                time.sleep(0.05)
                continue

            if not reeling:
                if not self.reeling:
                    # 2026-12-26：金色刚开始变亮（哪怕还没到咬钩阈值）就进入 0.8s 快速轮询，
                    # 否则高稀有鱼 ~0.08s 的弱闪可能整个落在两次采样之间。
                    try:
                        if getattr(self, '_hook_gold', 0.0) >= 0.003:
                            hot_until = time.time() + 0.8
                    except Exception:
                        pass
                    # 诊断：每 5 秒记一次"看到了什么分"，用来判断为什么没进收线
                    now3 = time.time()
                    if now3 - diag_last > 5.0:
                        diag_last = now3
                        try:
                            sc = corner_score(img, TPL_REEL) if TPL_REEL is not None else -1
                        except Exception:
                            sc = -1
                        log_event('钓鱼', '待命中：收线轮得分 %.2f（阈值 %.2f）' % (sc, REEL_TH))
                if self.reeling:
                    if corner_sampled:
                        idle_frames += 1
                    # 收线轮图标只在进收线那一下闪一下，之后常常认不到（实测 0.36）。
                    # 原来 3 帧就判"本竿结束"，相当于只按了 0.3 秒就松手，鱼必跑。
                    # 改成 12 帧（约 1.6 秒）都没任何信号才算结束。
                    if idle_frames >= 12:
                        release()
                        self.reeling = False
                        armed = False
                        last_catch_t = time.time()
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
                time.sleep(0.015 if time.time() < hot_until else 0.04)
                continue

            # ---- 进入收线状态 ----
            idle_frames = 0
            if not self.reeling:
                self.reeling = True
                _rs, _w, _g, _hs = self.reel_data(img)
                _weak = bool(hook and getattr(self, '_hook_weak', False))
                if hook:
                    _kind = '咬钩提示·黄标' if badge else ('咬钩提示·弱闪' if _weak else '咬钩提示')
                else:
                    _kind = '收线轮'
                log_event('钓鱼', '进入收线（%s）reel=%.2f 白=%.3f 黄=%.3f hook=%.2f'
                          % (_kind, _rs, _w, _g, _hs))
                self.hud.set(status='收线中', detail='白/黄=长按，红=高频点按')
                base_bl = bl_crop(grab())     # 必须是整屏：这一帧可能只是角部画布
                if hook:
                    # 咬钩提示：必须先点一下左键才开始收线，点完再按住
                    self.click()
                    if _weak or badge:
                        # 2026-12-26：弱闪只有几十毫秒 / 黄标提示窗口短，不能等 0.08s 再点第二下
                        self.click()
                    else:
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
            if now - seq_last >= 1.0:
                seq_last = now
                ok, buf = cv2.imencode('.jpg', cv2.resize(img, (960, 540)),
                                       [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                if ok and seq_dir:
                    buf.tofile(os.path.join(seq_dir, f'{seq_n:03d}.jpg'))
                seq_n += 1

            is_red, red_len = red_line(img)
            # 黄线只记录不参与判定：游戏里 白/黄 = 长按，红 = 点按
            if is_red:
                is_yel, yel_len = False, 0.0
            elif loop_i % 3 == 0:
                is_yel, yel_len = yellow_line(img)
                last_yel = (is_yel, yel_len)
            else:
                # 黄线只用于日志/排障，不参与动作，沿用上一次结果（每帧 25ms 太贵）
                is_yel, yel_len = last_yel
            if is_red != last_red:
                if is_red:
                    # 记一条：下次复盘"红线上没上高频点按"直接看这里
                    log_event('钓鱼', '红线出现（长 %.0f），切高频点按' % red_len)
                else:
                    log_event('钓鱼', '红线消失（%s），转长按'
                              % ('黄线 %.0f' % yel_len if is_yel else '白线'))
                if dbg_log:
                    dbg_log.write(f'{time.strftime("%H:%M:%S")} red={red_len:.0f} '
                                  f'yellow={yel_len:.0f} act={"tap" if is_red else "hold"}\n')
                    dbg_log.flush()
                last_red = is_red

            if is_red:
                release()
                self.click()
                last_clicks += 1
                self.hud.set(status='收线：高频点按', detail=f'红线亮，第 {last_clicks} 次')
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
        if not self.stop_evt.is_set() and self.hud.worker is self:
            # 不是 stop() 叫停的（例如 F12 急停），而且是当前 Worker：把 HUD 状态同步为"已停止"，
            # 否则按钮一直亮着而线程已退出。已经重启了新 Worker 的话旧线程不许覆盖。
            self.hud.running = False
            self.hud.on['fishing'] = False
            self.hud.set(status='已停止', detail='已停止（急停）')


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

LOG_DIR = os.path.join(HERE, '_运行记录', '日志')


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
        d = os.path.join(HERE, '_运行记录', '收获')
        os.makedirs(d, exist_ok=True)
        name = time.strftime('%H%M%S') + '.png'
        crop = img[BL[1]:BL[3], BL[0]:BL[2]]
        cv2.imencode('.png', crop)[1].tofile(os.path.join(d, name))
        return name
    except Exception:
        return '(保存失败)'


_OCR_LOGGED = False
_HARVEST_LOCK = threading.Lock()   # 同一时刻只认一张卡，防止线程堆积抢 CPU
_HARVEST_EVENT_TS = [0.0]          # 最近一次触发路径在读卡（CardWatcher 据此让路/去重）
CARD_WAIT = 10.0                     # 等卡片的最长时间：捕捉要等动作演完才弹卡，5 秒会漏


_OCR_MOD = [None]


def read_card_text(crop):
    """从 BL 裁图里认物品名，返回 (文字, 置信度)。只认一个文字箱，一次 OCR。"""
    if _OCR_MOD[0] is None:
        import ocr_util
        _OCR_MOD[0] = ocr_util
    try:
        h, w = crop.shape[:2]
        x0, y0, x1, y1 = CARD_TEXT_BOX
        a = crop[min(y0, h):min(y1, h), min(x0, w):min(x1, w)]
        if a.size == 0 or a.shape[1] < 80 or a.shape[0] < 24:
            return '', 0.0
        t, sc, _ = _OCR_MOD[0].ocr_region(a)
        t = (t or '').strip()
        if not t:
            # 第一遍读不出来：卡片白字高 20~40px，两字名（银鲳）常常整条被判成"没有文字"。
            # 用字形包围盒裁紧 + 放大 2 倍再读一次（实测能把银鲳救回来）。
            cnt, _area, box = card_glyphs(a)
            if cnt >= 2 and box is not None:
                bx0, by0, bx1, by1 = box
                c = a[max(0, by0 - 2):min(a.shape[0], by1 + 2),
                      max(0, bx0 - 2):min(a.shape[1], bx1 + 2)]
                if c.size:
                    big = cv2.resize(c, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                    t2, sc2, _ = _OCR_MOD[0].ocr_region(big)
                    t = (t2 or '').strip()
                    sc = sc2 if t else sc
        t = OCR_FIX.get(t, t)
        # 少数名字 OCR 稳定读空/读残（鳀鱼/赤魟/蟋蟀/虹鳟）：用名字字形模板兜底。
        # 只在 OCR 为空或认出来是未知名字时兜底，避免覆盖正常识别结果。
        if not t or rtab.tier_of(normalize_harvest_name(t)) == 'unknown':
            mt, msc = match_name_template(crop)
            if mt:
                t, sc = mt, max(float(sc or 0.0), float(msc))
        return t, float(sc or 0.0)
    except Exception:
        return '', 0.0


def clamp_to_game(x1, y1, x2, y2):
    """把截图区域裁到游戏窗口内；窗口化时卡片那块可能露在游戏外面（会 OCR 到桌面文字）。

    返回裁剪后的 (x1,y1,x2,y2)，区域几乎不相交时返回 None。
    """
    try:
        hwnd = user32.GetForegroundWindow()
        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        gx1, gy1 = max(int(x1), int(r.left)), max(int(y1), int(r.top))
        gx2, gy2 = min(int(x2), int(r.right)), min(int(y2), int(r.bottom))
        if gx2 - gx1 < 120 or gy2 - gy1 < 40:
            return None
        return (gx1, gy1, gx2, gy2)
    except Exception:
        return None


def read_harvest_async(img, shot, hud):
    """OCR 读左侧卡片的物品名/数量。OCR 要 1–3 秒，放线程里做，不卡主循环。"""
    _HARVEST_EVENT_TS[0] = time.time()
    def work():
        low_priority()
        global _OCR_LOGGED
        # 之前是"抢不到就跳过"，连续拾取时后来的几次全被丢掉（日志里 16:26:32/35 两条）。
        # 改成最多等 3 秒：上一轮刚结束的还能接上，等太久才放弃。
        # 先在**触发这一瞬间**拍一张：上鱼时卡片已经在屏幕上（存档帧 174133.png 就是
        # 遮目鱼），可等抢到锁再抓，卡片早消失了 —— 这就是"钓鱼一直认不到"的原因。
        snap = None
        try:
            # 上鱼那一路会把"判定到上鱼的那一帧整屏"传进来，它一定含卡片 —— 直接用它，
            # 不受线程调度/抢锁影响（实测 180523.png 就是沙丁鱼那张）。
            if img is not None and getattr(img, 'shape', (0,))[0] >= 1080:
                _x1, _y1, _x2, _y2 = BL
                snap = np.ascontiguousarray(img[_y1:_y2, _x1:_x2])
        except Exception:
            snap = None
        if snap is None or snap.size == 0:
            try:
                _box = clamp_to_game(*BL)
                if _box is not None:
                    snap = core.grab_rect(*_box)
            except Exception:
                snap = None
        if not _HARVEST_LOCK.acquire(timeout=3.0):
            # 抢不到锁也别整个丢掉：拿手上这一帧认一次，认到就记（连锁捕捉时很常见）
            try:
                if snap is not None and snap.size:
                    t, sc = read_card_text(snap)
                    if t:
                        t = normalize_harvest_name(t)
                        name = rtab.canonical(t)
                        if is_non_item_name(name):
                            log_event('收获', '跳过非物品提示：%s' % name)
                            return
                        tally_add(rtab.tier_of(name), name,
                                  classify_item_source(name, shot))
                        log_event('收获', '%s ［%s］（顺手认出，卡片 %s）'
                                  % (name, rtab.label(rtab.tier_of(name)), shot))
                        return
            except Exception:
                pass
            log_event('收获', '跳过：上一次认字还没结束（卡片 %s）' % shot)
            return
        try:
            import ocr_util
            if not _OCR_LOGGED:
                _OCR_LOGGED = True
                log_event('系统', ocr_util.engine_info() or 'OCR 引擎已加载')
            text, score, tries = '', 0.0, 0
            seen = []            # [(第几次, 文字区图, OCR 结果)]，失败时存盘查因
            prev_band = None
            x1, y1, x2, y2 = BL
            bx1, by1, bx2, by2 = CARD_TEXT_BOX
            # 2026-12-28：触发瞬间的 snap 常是卡片滑入动画中的半张（首字被 BL 左边界切掉），
            # 而 OCR 一次约 1 秒；旧流程先认 snap 再 sleep 0.9/1.8，等真正重试时卡早没了
            # （105830/110946 两张真鱼卡就这么丢的）。现在触发后先连拍 3 帧，再逐帧认：
            # 第一帧通常是滑入完成后的完整卡；失败时后两帧已抓在手里，不再等 OCR 完再抓。
            frames = []
            for d in CARD_CAPTURE_DELAYS:
                time.sleep(d)
                if foreground_exe().lower() != CONFIG['target_exe'].lower():
                    continue            # 游戏不在前台就别抓，否则会认到桌面文字
                box = clamp_to_game(x1, y1, x2, y2)
                if box is None:
                    continue
                try:
                    frames.append(core.grab_rect(*box))
                except Exception:
                    break
            if not frames and snap is not None and snap.size:
                frames.append(snap)
            for crop in frames:
                if tries >= CARD_TRIES:
                    break
                band = crop[by1:by2, bx1:bx2]
                if prev_band is not None and prev_band.shape == band.shape:
                    if float(cv2.absdiff(band, prev_band).mean()) < 2.0:
                        continue
                prev_band = band.copy()
                t2, s2 = read_card_text(crop)
                tries += 1
                seen.append((tries, band.copy(), t2))
                if t2:
                    text, score = t2, s2
                    break
        except Exception as e:
            text, score, tries = '', 0.0, 0
            log_event('收获', 'OCR 失败: %s' % e)
            return
        finally:
            _HARVEST_LOCK.release()
        text = normalize_harvest_name(text)
        if text:
            # OCR 会把名字读错一两个字（实测：川黎明蟹→胜利黎明蟹、辛贝壳→碎贝壳），
            # 先用编辑距离纠回表里的写法，再查品质；纠错过程写进日志备查。
            fixed = rtab.canonical(text)
            if fixed != text:
                log_event('收获', '名字纠正：%s → %s' % (text, fixed))
                text = fixed
            text = normalize_harvest_name(text)
            if is_non_item_name(text):
                log_event('收获', '跳过非物品提示：%s' % text)
                hud.detail = '提示弹字（非物品）：%s' % text
                return
            tier = rtab.tier_of(text)      # 按名字查品质表，不依赖卡片颜色
            # 原来这里还会再跑一次 ocr_lines(best_img, BL)，结果根本没用到，
            # 等于每次拾取/上鱼都做两遍 OCR（一遍就 1.2 秒）—— 已删。
            tally_add(tier, text, classify_item_source(text, shot))
            log_event('收获', '%s ［%s］（置信度 %.2f，第 %d 次认出，卡片 %s）'
                      % (text, rtab.label(tier), score, tries, shot))
            hud.detail = '获得：%s（%s）' % (text, rtab.label(tier))
        else:
            # 把每次认的画面都存下来：只有这样才能事后判断是"卡片没弹"、
            # "文字区位置不对"还是"OCR 读不出这种字"。
            try:
                d = os.path.join(RUN_DIR, '收获')
                os.makedirs(d, exist_ok=True)
                ts = time.strftime('%H%M%S')
                for n, pic, _ in seen:
                    cv2.imencode('.png', pic)[1].tofile(
                        os.path.join(d, 'try_%s_%d.png' % (ts, n)))
            except Exception:
                pass
            log_event('收获', '没认出文字（试了 %d 次，卡片 %s，抓帧%s，首帧读到 %r）'
                      % (tries, shot, '有' if snap is not None else '无',
                         (seen[0][2] if seen else '')))
            hud.detail = '获得物品（未识别），见卡片 %s' % shot

    threading.Thread(target=work, daemon=True).start()


class CardWatcher(threading.Thread):
    """通用左侧卡片监听（2026-12-27）：手动 拾取/赶海（对应自动开关没开）也能入账。

    只处理"最近 2 秒没有任何触发路径在读卡"的卡片；触发路径（钓鱼/捕捉/拾取）照旧
    由 read_harvest_async 负责。鱼名卡不在这里记（留给 Worker / watch_catch），
    非鱼卡片按 classify_item_source 入 捕捉/赶海 或 拾取。
    """

    def __init__(self, hud):
        super().__init__(daemon=True)
        self.name = 'CardWatcher'
        self.hud = hud
        self.stop_evt = threading.Event()
        self._handled = True      # 启动时先不抢第一张（等卡片自然清空）
        self._absent = 0

    def run(self):
        low_priority()
        while not self.stop_evt.is_set():
            if stop_requested():
                time.sleep(0.5); continue
            try:
                if foreground_state() != 'game' or user_busy():
                    time.sleep(0.25); continue
            except Exception:
                time.sleep(0.4); continue
            try:
                bl = core.grab_rect(*BL)
            except Exception:
                time.sleep(0.35); continue
            now = time.time()
            if not card_in_bl(bl):
                self._absent += 1
                if self._absent >= 3:
                    self._handled = False
                time.sleep(0.25); continue
            self._absent = 0
            if self._handled:
                time.sleep(0.22); continue
            if now - _HARVEST_EVENT_TS[0] < 2.0:
                # 触发路径正在/刚刚认过这张卡 → 不重复，等卡片清空后再监听下一张
                self._handled = True
                time.sleep(0.22); continue
            time.sleep(0.30)          # 等卡片滑入稳定（0.22 时偶有半张）
            try:
                bl = core.grab_rect(*BL)
            except Exception:
                time.sleep(0.3); continue
            if time.time() - _HARVEST_EVENT_TS[0] < 2.0:
                self._handled = True; continue
            if not card_in_bl(bl):
                continue
            if not _HARVEST_LOCK.acquire(timeout=0.05):
                time.sleep(0.2); continue
            try:
                if time.time() - _HARVEST_EVENT_TS[0] < 2.0:
                    self._handled = True; continue
                t, sc = read_card_text(bl)
            finally:
                _HARVEST_LOCK.release()
            self._handled = True      # 每张卡最多尝试一次；消失 3 帧后复位
            if not t:
                # 不再静默漏掉：没认出字也把整张 BL 卡图存下来并写日志，方便复盘。
                ts = time.strftime('%H%M%S')
                try:
                    d = os.path.join(RUN_DIR, '收获')
                    os.makedirs(d, exist_ok=True)
                    cv2.imencode('.png', bl)[1].tofile(
                        os.path.join(d, 'watch_%s.png' % ts))
                except Exception:
                    pass
                log_event('收获', '卡片监听没认出文字（卡片 watch_%s.png）' % ts)
                time.sleep(0.25); continue
            name = rtab.canonical(normalize_harvest_name(t))
            if is_non_item_name(name):
                log_event('收获', '卡片监听跳过非物品提示：%s' % name)
                time.sleep(0.25); continue
            src = classify_item_source(name, 'watch')
            if src == 'fish':
                # 鱼卡由钓鱼路径记账；这里只做兜底，不重复
                continue
            tier = rtab.tier_of(name)
            tally_add(tier, name, src)
            log_event('收获', '%s ［%s］（卡片监听·%s，置信度 %.2f）'
                      % (name, rtab.label(tier), SRC_LABEL.get(src, src), sc))
            try:
                self.hud.detail = '获得：%s（%s）' % (name, rtab.label(tier))
            except Exception:
                pass
            time.sleep(0.25)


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


SRC_LABEL = {'fish': '钓鱼', 'catch': '捕捉/赶海', 'pick': '拾取'}


def src_of(shot):
    """按触发来源分组：钓鱼上鱼 / 捕捉赶海 / F 拾取，三本账分开记。"""
    s = (shot or '')
    if s.startswith('catch'):
        return 'catch'
    if s.startswith('pick'):
        return 'pick'
    return 'fish'


# 2026-12-28：按"实际物品"分账（用户：草莓蟹是赶海；卷心菜/石英/土豆/小麦/创想卡…是拾取）。
# 优先级：拾取特例 → 鱼 → 稀有度表里的生物 → 捕捉特例 → 生物关键词 → 拾取关键词 → 默认拾取。
_FISH_SET = set(FISH_NAMES)
# 鱼名不只来自 FISH_NAMES：品质表里还留着 OCR 旧写法/截断名（彩石劈皱、鲑鱼、赤惠…），
# 以及带「鱼/鲑/鳟/魟/鳅/鲆/鳎…」的鱼名。这些一律进钓鱼，不能被品质表判成捕捉/赶海。
_FISH_CHARS = ('鱼', '鲑', '鳟', '鲆', '鳅', '鳝', '鲀', '鲷', '鳐', '魟',
               '鳇', '鲟', '鲈', '鲤', '鲫', '鲢', '鳙', '鲨', '鳕', '鱂',
               '鲳', '鲮', '鲇', '鲶', '鳗', '鳎', '鰟', '鮍', '鳜', '鳊',
               '鲂', '鲻', '鲼', '鳡')
_FISH_ALIASES = frozenset({
    '彩石劈皱', '鲑鱼', '赤惠', '赤虹', '赤紅', '赤魚', '亚东鲑', '多鳞沙粒红',
    '孔雀鲆', '松毯鱼', '角扳机', '虎河', '花尾燕', '黑斑条尾', '豹纹',
    '角鳎', '豹鳎', '翻车', '黄金', '黑珍珠', '彩虹', '青竹鱼', '香拟花脂',
    '暴君银板', '鞭尾', '小盾鐘',
    '彩虹雷龙', '斑腰单孔', '电光毒药灯', '金球', '雪丽旗', '真多棘鳞',
})
# 稀有度表里混入了两种拾取物；它们在"生物表"之前先排除。
_PICK_EXACT = frozenset({'珊瑚枝', '碎贝壳'})
_CATCH_EXACT = frozenset({'飞流星', '蟋蟀'})  # 捕虫网抓的，名字里没有虫/蝶字样
# OCR 常把「枯萎」读成枯菱/枯葵/枝葵，把「卷心菜」读成卷心莱；先归一，同名才能合并。
_NAME_FIX = (('枯菱', '枯萎'), ('枯葵', '枯萎'), ('枝葵', '枯萎'),
             ('卷心莱', '卷心菜'), ('甜瓜茧', '甜瓜苗'),
             ('彩石皱', '彩石鳑鲏'), ('彩石劈皱', '彩石鳑鲏'),
             ('赤惠', '赤魟'), ('赤虹', '赤魟'), ('赤紅', '赤魟'), ('赤魚', '赤魟'))
_PICK_KW = ('枝', '木', '花', '菊', '苞', '果', '苹果', '草莓', '萝卜',
            '叶', '草', '种子', '蘑菇', '百合', '向日葵', '梅', '桃', '李',
            '杏', '梨', '葡萄', '莓', '菜', '麦', '豆', '苗', '瓜', '茄',
            '薯', '葱', '蒜', '椒', '菇', '笋', '玉米', '稻', '谷', '矿',
            '石', '晶', '钱', '卡', '肥', '果冻', '糖', '镜', '柜')
_CREATURE_KW = ('蟹', '虾', '海葵', '海星', '海胆', '蛤', '螺', '蛏', '鲍',
                '章鱼', '鱿', '水母', '虫', '蝶', '蛾', '蜂', '蚁', '甲',
                '蜻', '蜓', '蝉', '萤', '螳', '蝗', '蚊', '蝇', '虻', '蛛',
                '蝎', '蜈蚣', '蛙', '蛇', '蜥', '龟', '龙虾', '海菠萝',
                '海燕', '海菊蛤', '石鳖', '沙蚕', '藤壶', '牡蛎', '青口',
                '扇贝', '海参', '海马', '海龙', '鼠妇', '马陆', '蜗牛',
                '守宫', '壁虎', '海鞘', '螯虾', '寄居', '招潮', '梭子',
                '扇蛤', '贝壳', '贝', '鲎', '玫瑰', '豆娘', '天牛', '吉丁',
                '锹甲', '独角仙', '仙人掌')


def normalize_harvest_name(name):
    """把 OCR 名字归一到统计用的 key：去空白/零宽字符、去尾部数量、修固定误字。"""
    s = name or ''
    s = ''.join(ch for ch in s if ch not in '\u200b\u200c\u200d\ufeff')
    s = re.sub(r'\s+', '', s)
    s = re.sub(r'^\d+(?=[\u4e00-\u9fff])', '', s)   # OCR 偶发在名字前多带数字（333马口鱼）
    s = re.sub(r'[×xX]\d*$', '', s)
    for a, b in _NAME_FIX:
        s = s.replace(a, b)
    return s.strip()


def is_non_item_name(name):
    """「社交行为+50」「…称号：1满级」这类是提示弹字，不是收获物品，不进统计。"""
    n = normalize_harvest_name(name)
    return any(k in n for k in ('社交行为', '称号'))


def _is_fish_name(n):
    if not n:
        return False
    if any(k in n for k in ('章鱼', '鱿鱼', '墨鱼')):
        return False
    return (n in _FISH_SET or n in _FISH_ALIASES
            or any(ch in n for ch in _FISH_CHARS))


def classify_item_source(text, shot=''):
    """实际入账账本：fish=钓鱼，catch=捕捉/赶海，pick=拾取。
    按名字分，不看触发方式（钓鱼触发到拾取卡也必须进拾取）。
    ① 拾取特例（珊瑚枝/碎贝壳）→ pick；
    ② 鱼名表/品质纠错表命中 → fish；
    ③ 稀有度表里的生物（蟹/虾/虫/蝶/海葵/蛤…）→ catch；
    ④ 捕捉特例（飞流星）→ catch；
    ⑤ 生物关键词（海菊蛤/虫/蝶…）→ catch；
    ⑥ 拾取关键词（菜/麦/豆/苗/花/果/木/石/矿/晶/钱/卡…）→ pick；默认 pick。
    """
    n = normalize_harvest_name(text)
    if not n:
        return 'pick'
    canon = rtab.canonical(n)
    if n in _PICK_EXACT or canon in _PICK_EXACT:
        return 'pick'
    if _is_fish_name(n) or _is_fish_name(canon):
        return 'fish'
    if n in _CATCH_EXACT:
        return 'catch'
    if n in rtab.NAME2TIER or canon in rtab.NAME2TIER:
        return 'catch'
    if any(k in n for k in _CREATURE_KW):
        return 'catch'
    if any(k in n for k in _PICK_KW):
        return 'pick'
    return 'pick'


def tally_add(tier, name, src='fish'):
    name = normalize_harvest_name(name)
    if not name:
        return
    # 归一后用统一品质：名字含 丰硕/奇异 → 紫；同名不同写法不会再按 tier 拆成多行。
    tier = rtab.tier_of(name)
    with TALLY_LOCK:
        k = (src, tier, name)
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
    """返回 [(src, tier, name, count)]，先按来源（钓鱼/捕捉/拾取）再按品质排。"""
    order = {'gold': 0, 'purple': 1, 'white': 2, 'unknown': 3}
    src_order = {'fish': 0, 'catch': 1, 'pick': 2}
    with TALLY_LOCK:
        items = [(k[0], k[1], k[2], v) for k, v in TALLY.items()]
    items.sort(key=lambda x: (src_order.get(x[0], 9), order.get(x[1], 9), -x[3], x[2]))
    return items


def tally_digest():
    """生成文本汇总（退出时写盘）。"""
    rows = tally_rows()
    lines = ['本次运行统计  开始于 %s' % SESSION_START, '']
    for src in ('fish', 'catch', 'pick'):
        grp = [r for r in rows if r[0] == src]
        if not grp:
            continue
        lines.append('== %s（%d 件）==' % (SRC_LABEL[src], sum(r[3] for r in grp)))
        for tier in ('gold', 'purple', 'white', 'unknown'):
            sub = [r for r in grp if r[1] == tier]
            if not sub:
                continue
            lines.append('  【%s】' % rtab.label(tier))
            for _, _, name, cnt in sub:
                lines.append('    %-16s x%d' % (name, cnt))
    lines.append('')
    lines.append('合计 %d 件' % sum(r[3] for r in rows))
    return '\n'.join(lines)


class TallyWindow:
    """本次运行统计窗。"""

    W = 460

    def __init__(self, hud, x=1000, y=220):
        self.hud = hud
        self.w = self.W
        self.h = 460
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
            total = sum(r[3] for r in rows)
            self._text(hdc, 12, 34, self.w - 24, 20,
                       '开始 %s ｜ 合计 %d 件' % (SESSION_START[11:], total),
                       self.font_s, TEXT_DIM)

            y = 60
            last_src = last_tier = None
            for src, tier, name, cnt in rows[self.scroll:self.scroll + 14]:
                if src != last_src:
                    # 三本账分开：钓鱼 / 捕捉赶海 / 拾取
                    self._text(hdc, 10, y, self.w - 20, 22,
                               '── %s ──' % SRC_LABEL.get(src, src),
                               self.font, TEXT_MAIN)
                    last_src, last_tier = src, None
                    y += 26
                if tier != last_tier:
                    self._text(hdc, 22, y, 120, 18, '【%s】' % rtab.label(tier),
                               self.font_s, rtab.colorref(tier))
                    last_tier = tier
                    y += 22
                self._text(hdc, 34, y, self.w - 100, 22, name, self.font,
                           rtab.colorref(tier))
                self._text(hdc, self.w - 70, y, 50, 22, 'x%d' % cnt, self.font,
                           rtab.colorref(tier))
                y += 24
                if y > self.h - 40:
                    break

            if not rows:
                self._text(hdc, 20, 80, self.w - 40, 24,
                           '还没有记录。上鱼或采集后会自动统计。', self.font_s, TEXT_DIM)
            elif len(rows) > 14:
                self._text(hdc, 12, self.h - 26, self.w - 24, 20,
                           '共 %d 项，当前第 %d~%d 项（滚轮上下翻）'
                           % (len(rows), self.scroll + 1,
                              min(self.scroll + 14, len(rows))),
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


def _program_sync_dirs():
    """本次「更新」应该写哪些程序目录：永远是当前运行目录 HERE；
    再兼容旧布局里实际存在的 root/00_program、root/03_portable/program。
    2026-12-22：旧代码只遍历后两个目录，但发布包实际是 PetitPlanetHelper/program，
    两个都不存在 → 下载的文件一个都没写进去。"""
    root = os.path.dirname(HERE)
    # 旧仓库布局：<repo>/03_portable/program → 真正的根要再往上一层
    base = root
    if os.path.basename(root).lower() == '03_portable':
        base = os.path.dirname(root)
    out = [HERE]
    here_n = os.path.normcase(os.path.abspath(HERE))
    for d in ('00_program', os.path.join('03_portable', 'program')):
        p = os.path.join(base, d)
        try:
            if os.path.isdir(p) and os.path.normcase(os.path.abspath(p)) != here_n:
                out.append(p)
        except Exception:
            pass
    return out


def _cleanup_obsolete_py(target_dir, remote_rels, backup_dir):
    """把程序目录里已不在远端的旧 .py 移到隔离目录（不动配置/日志/模型）。
    返回搬走的文件名列表。"""
    moved = []
    try:
        names = os.listdir(target_dir)
    except Exception:
        return moved
    for name in names:
        if not name.lower().endswith('.py') or name in remote_rels:
            continue
        src = os.path.join(target_dir, name)
        if not os.path.isfile(src):
            continue
        try:
            os.makedirs(backup_dir, exist_ok=True)
            dst = os.path.join(backup_dir, name)
            if os.path.exists(dst):
                dst = os.path.join(backup_dir, time.strftime('%H%M%S_') + name)
            os.replace(src, dst)
            moved.append(name)
        except Exception:
            pass
    return moved


def update_worker(hud):
    """后台线程：比对 SHA → 只下载变化的文件 → 重启。"""
    import shutil
    import urllib.request
    import urllib.parse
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
    # 2026-12-22：发布包布局是 PetitPlanetHelper\program（HERE 就是程序目录）。
    # 旧 updater 写 root\00_program / root\03_portable\program —— 发布包里两个都不存在：
    # 文件下载了却一个没写，version.txt 却更新成新 SHA 并重启，于是「更新完还是老代码」。
    targets = _program_sync_dirs()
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
        todo.append((p, rel, n.get('size', 0), n['sha']))

    if not todo:
        open(ver_file, 'w', encoding='utf-8').write(sha)
        UPD.update({'running': False, 'state': 'latest', 'msg': '已经是最新版本（%s）' % sha[:8]})
        return

    total = max(1, sum(sz for _, _, sz, _ in todo))
    UPD.update({'total': total, 'done': 0, 'state': 'download',
                'msg': '下载 %d 个文件…' % len(todo)})
    t0 = time.time()
    got = 0
    failed = []
    for p, rel, sz, want_sha in todo:
        try:
            # 2026-12-27：00_program/说明.md 是中文文件名；直接拼进 URL 会抛
            # 'ascii' codec can't encode... → 每次含说明.md 的更新都失败。
            url = ('https://raw.githubusercontent.com/JSMPASS/xinbugudi/main/'
                   + urllib.parse.quote(p, safe='/'))
            req = urllib.request.Request(url, headers={'User-Agent': 'pph-updater'})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            if _blob_sha(data) != want_sha:
                raise ValueError('SHA 不一致')
        except Exception as e:
            failed.append('%s（%s）' % (rel, e))
            continue
        wrote = False
        if rel == 'version.txt':
            # 版本号最后统一写 main SHA；中途失败不能把旧版本号改掉
            wrote = True
        else:
            for td in targets:
                dst = os.path.join(td, rel.replace('/', os.sep))
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    with open(dst, 'wb') as f:
                        f.write(data)
                    wrote = True
                except Exception as e:
                    failed.append('%s 写 %s 失败：%s' % (rel, td, e))
        if not wrote:
            continue
        got += 1
        UPD['done'] = UPD.get('done', 0) + len(data)
        el = max(0.001, time.time() - t0)
        UPD['speed'] = UPD['done'] / el
        UPD['msg'] = '已更新 %d/%d：%s' % (got, len(todo), rel)

    if failed or got != len(todo):
        # 2026-12-22：没全写完就绝不能写新版本号/重启，否则就是「版本号新了、内容还是旧的」
        UPD.update({'running': False, 'state': 'error',
                    'msg': '更新失败：%d/%d 个文件未写入，版本号未改；请重试（%s）'
                           % (len(todo) - got, len(todo), '；'.join(failed[:2]))})
        return

    # 成功后才清理旧 .py（不再存在于远端的），搬到 root\_更新淘汰_<stamp>\
    remote_rels = {n.get('path', '')[len('00_program/'):] for n in nodes
                   if n.get('type') == 'blob' and n.get('path', '').startswith('00_program/')}
    stamp = time.strftime('%Y%m%d_%H%M%S')
    removed = []
    for td in targets:
        removed += _cleanup_obsolete_py(td, remote_rels,
                                        os.path.join(root, '_更新淘汰_%s' % stamp))
    for td in targets:
        try:
            open(os.path.join(td, 'version.txt'), 'w', encoding='utf-8').write(sha)
        except Exception:
            pass
    msg = '更新完成（%d 个文件），3 秒后自动重启' % got
    if removed:
        msg += '；清理旧 py：%s（移到 _更新淘汰_%s）' % (','.join(removed[:5]), stamp)
    UPD.update({'done': total, 'running': False, 'state': 'done', 'msg': msg})
    time.sleep(3)
    # 重启：用当前解释器拉起脚本；失败再退回 pythonw.exe
    script = os.path.join(HERE, 'fishing_hud.py')
    started = False
    _env = _restart_child_env()
    try:
        import subprocess as _sp
        _sp.Popen([sys.executable, script], env=_env)
        started = True
    except Exception:
        try:
            import subprocess as _sp
            _d = os.path.dirname(sys.executable)
            cand = os.path.join(_d, 'pythonw.exe')
            if not os.path.exists(cand):
                cand = os.path.join(_d, 'python.exe')
            _sp.Popen([cand, script], env=_env)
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
_PREV_ENV = 'PPH_SUCCEED_PID'      # 「重启/更新」的子进程：等旧进程退出后再接管互斥体


def _restart_child_env():
    """给「重启/更新」拉起的子进程带一个环境变量。不能直接跳过互斥体——
    旧进程还在的那几百毫秒里会同时有两个 HUD 抢键鼠。"""
    env = os.environ.copy()
    env[_PREV_ENV] = str(os.getpid())
    return env


def _wait_previous_exit(pid_s, timeout_ms=8000):
    """等「重启/更新」前的旧进程退出（最多 timeout_ms）。只给上面的子进程用。"""
    try:
        pid = int(pid_s)
    except Exception:
        return
    h = None
    try:
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        kernel32.WaitForSingleObject.restype = wt.DWORD
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        h = kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if h:
            kernel32.WaitForSingleObject(h, int(timeout_ms))
    except Exception:
        pass
    finally:
        if h:
            try:
                kernel32.CloseHandle(h)
            except Exception:
                pass


def single_instance():
    """全局互斥体：已经有一个在跑就直接退出，避免开出好几个悬浮窗打架。

    多个实例同时发键鼠会互相打断（一个按住、另一个松开），实测过。
    """
    global _MUTEX
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    _MUTEX = kernel32.CreateMutexW(None, False, 'Local\\PetitPlanetHudMutex')
    err = ctypes.get_last_error()
    if not _MUTEX:
        return True       # 互斥体建不出来就别把用户挡在门外
    if err == 183:        # ERROR_ALREADY_EXISTS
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
        d = os.path.join(HERE, '_运行记录')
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
    wait_pid = os.environ.pop(_PREV_ENV, None)
    if wait_pid:
        _wait_previous_exit(wait_pid)     # 「重启/更新」的子进程先等旧进程退干净
    startup_log('启动 admin=True')
    if not single_instance():
        startup_log('退出：已有实例在运行')
        say('已经有一个悬浮窗在运行，本进程退出（避免多实例抢键鼠）')
        return 0
    # 提权启动会带出一个控制台窗口压在游戏上；让自己把它藏掉。
    # **GetConsoleWindow 在 kernel32，不在 user32** —— 原来写成 user32 会抛
    # AttributeError，被下面的 except 吞掉，控制台就一直亮着（2026-12-11 实测）。
    try:
        kernel32.GetConsoleWindow.restype = wt.HWND
        hw = kernel32.GetConsoleWindow()
        if hw:
            user32.ShowWindow(hw, 0)     # SW_HIDE
    except Exception as e:
        say('隐藏控制台失败: %s' % e)
    if not is_admin():
        say('警告：非管理员，键鼠会被游戏丢弃')
    hud = Hud()
    clear_stuck_input()     # 先清掉上次异常退出留下的卡键状态
    hud.on['pickup'] = False          # 2026-12-22 起默认关闭；需要时按 F5 / 点「拾取」再开
    hud.on['feed'] = True
    hud.set(detail='进食已开；拾取默认关，需要时按 F5 或点「拾取」开启')

    Hotkeys(hud).start()
    FeedMonitor(hud).start()
    WalkHold(hud).start()
    JumpMonitor(hud).start()
    CatchMonitor(hud, 'catch', acts.find_gold_badge, '捕捉').start()
    CardWatcher(hud).start()
    GameWatchdog(hud).start()

    # CPU 自诊断：每 5 秒看一次，超过 40% 就把"哪个线程在吃"写进 系统.log
    try:
        import cpudiag
        cpudiag.start(log_event)
    except Exception as e:
        say('CPU 诊断未启用: %s' % e)

    # 左键打点：谁点的、点在哪，都记进 系统.log（查"走路时莫名点左键"用）
    core.CLICK_HOOK = (lambda tag, x, y:
                       log_event('系统', '左键 %s @%d,%d' % (tag or '未标注', x, y)))
    say('悬浮窗已创建；快捷键可在窗口里自定义。Ctrl+C 退出。')
    try:
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except KeyboardInterrupt:
        pass
    return 0


def _log_crash(tag, text):
    try:
        with open(os.path.join(RUN_DIR, 'hud_crash.log'), 'a', encoding='utf-8') as f:
            f.write('\n=== %s %s ===\n%s' % (tag, time.strftime('%Y-%m-%d %H:%M:%S'), text))
    except Exception:
        pass


def _thread_crash_hook(args):
    """子线程里没接住的异常记进 hud_crash.log。

    这些线程（热键/捕捉/喂食/跳跃/走路/Worker）的 run() 是死循环 + 具体异常处理，
    万一漏出一种异常，线程会静默退出——功能"突然不动了"却查不到原因。
    """
    import traceback
    _log_crash('thread:' + (args.thread.name if args.thread else '?'),
               ''.join(traceback.format_exception(args.exc_type, args.exc_value,
                                                 args.exc_traceback)))


if __name__ == '__main__':
    try:
        threading.excepthook = _thread_crash_hook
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
