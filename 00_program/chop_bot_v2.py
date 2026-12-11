# -*- coding: utf-8 -*-
"""星布谷地 · 自动砍树 v0.3

新增：自动切「镐斧」、屏幕内找树、转向对准、走过去、砍、批量拾取。
v0.3 补上通用导航：撞墙检测（画面零位移）、横移绕行、丢目标环视 + 盲走探索。
全部不依赖地图、不依赖录制，换任何星球都能跑（检测精度另说）。

必须：以管理员身份运行（游戏是提权进程，UIPI 会丢弃普通进程的模拟输入）。

运行：
    run_v2.bat            正常循环
    run_v2.bat --debug    每步存标注图到 01_探路/debug/，不便于盲调时用
急停：F12
"""

import contextlib
import ctypes
import threading
import ctypes.wintypes as wt
import time
import sys
import os
import math

import numpy as np
import cv2
import mss

# pythonw 下 sys.stdout 是 None，直接取 .encoding 会在 import 阶段把进程带崩
if getattr(sys.stdout, 'encoding', None) and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TPL_DIR = os.path.join(ROOT, "03_模板")
DEBUG_DIR = os.path.join(ROOT, "01_探路", "debug")

# ---------------- 参数 ----------------
CONFIG = {
    "target_exe": "PetitPlanet.exe",
    # 树检测（ponytail: 只针对雪原这种高对比环境；换生态要重标阈值）
    "tree_min_area": 28000,
    "tree_min_aspect": 0.65,    # 高/宽。贴树站立时树冠会变宽（实测 0.86），灌木 0.45
    "tree_max_area": 900000,
    # 瞄准 / 靠近
    "aim_tol_px": 70,
    "aim_gain": 0.28,           # 实测灵敏度：500px 鼠标位移 ≈ 1800px 画面位移
    "aim_iters": 26,
    "close_h": 700,
    "close_bottom": 0.88,       # 树根落到画面 88% 高度 = 已到跟前             # 树框高度达到这个值视为"到跟前"
    "walk_burst": 0.35,
    "approach_iters": 45,
    "stuck_patience": 6,
    # 通用导航（不依赖地图/录制，任何星球都适用）
    "block_diff": 2.2,          # 走一段后画面变化小于此值 = 被挡住
    "strafe_time": 0.75,        # 绕行时横移时长
    "scan_steps": 12,           # 丢目标时环视的分段数
    "scan_step_px": 250,        # 每段转动多少鼠标像素（实测 1px 鼠标 ≈ 3.6px 画面）
    "wander_time": 1.2,         # 环视无果后盲走时长
    # 动作
    "hits_per_tree": 3,
    "hit_interval": 0.85,
    "pickup_hold": 1.20,
    "pickup_taps": 2,
    "trees_per_run": 0,         # 0 = 无限
    "sprint": True,             # 接近时用 Shift 冲刺跑（离得近自动降为走）
    "sprint_until_h": 420,      # 树框高度小于此值才冲刺
    "min_chop_diff": 6.0,       # 砍前砍后画面差异低于此值 = 砍不动
    "turn_after_tree": 620,     # 砍完一棵后强制转身多少鼠标 px（≈换目标）
    # 力气环（右下角，实机标定：环带橙占比 满≈0.25，空≈0.01）
    "stamina_cx": 2168,
    "stamina_cy": 1140,
    "stamina_r0": 48,
    "stamina_r1": 74,
    "stamina_low": 0.05,
    "food_key": 0x5A,           # Z = 快捷吃食物
}

VK_F12 = 0x7B
VK_TAB = 0x09
VK_ESC = 0x1B
VK_W = 0x57
VK_S = 0x53
VK_A = 0x41
VK_D = 0x44
VK_F = 0x46
VK_Z = 0x5A
VK_SHIFT = 0x10

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_MOVE = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_DEBUG = "--debug" in sys.argv


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------- 输入 ----------------
def _send(*inputs):
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    if user32.SendInput(n, ctypes.byref(arr), ctypes.sizeof(INPUT)) != n:
        raise OSError(f"SendInput failed, err={ctypes.get_last_error()}")


# 全局输入闸：同一时刻只允许一个线程操作鼠标/键盘。
# 实测踩过：砍树正在长按左键 7 秒时，捕捉线程点了一下徽标（DOWN+UP），
# 长按被中途打断，挥砍只砍了一下；反方向也一样（收线时砍树会抢走左键）。
INPUT_LOCK = threading.RLock()


@contextlib.contextmanager
def input_guard():
    """包住"一整段输入动作"（按下→等待→松开），期间别的线程不许插进来。"""
    INPUT_LOCK.acquire()
    try:
        yield
    finally:
        INPUT_LOCK.release()


# 左键动作打点：谁点的、点在哪，写进 系统.log，方便追"走路时莫名点左键"
CLICK_HOOK = None          # fn(tag, x, y)；由 fishing_hud 在启动时挂上


def _mouse(dx, dy, flags, tag=''):
    if CLICK_HOOK is not None and flags & MOUSEEVENTF_LEFTDOWN:
        try:
            CLICK_HOOK(tag, dx, dy)
        except Exception:
            pass
    _send(INPUT(type=INPUT_MOUSE, u=INPUT._U(mi=MOUSEINPUT(int(dx), int(dy), 0, flags, 0, 0))))


def move_rel(dx, dy):
    _mouse(dx, dy, MOUSEEVENTF_MOVE)


def click_at(x, y, tag=''):
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    _mouse(x * 65535 // (sw - 1), y * 65535 // (sh - 1), MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE)
    time.sleep(0.03)
    # 坐标拼进 tag，日志里就能看到"哪个来源、点在哪"
    _mouse(0, 0, MOUSEEVENTF_LEFTDOWN, '%s@%d,%d' % (tag, x, y))
    time.sleep(0.05)
    _mouse(0, 0, MOUSEEVENTF_LEFTUP)


def key_down(vk):
    vsc = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    _send(INPUT(type=INPUT_KEYBOARD, u=INPUT._U(ki=KEYBDINPUT(0, vsc, KEYEVENTF_SCANCODE, 0, 0))))


def key_up(vk):
    vsc = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    _send(INPUT(type=INPUT_KEYBOARD, u=INPUT._U(ki=KEYBDINPUT(0, vsc, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0))))


def tap(vk, hold=0.06):
    key_down(vk)
    time.sleep(hold)
    key_up(vk)


def stop_requested():
    return bool(user32.GetAsyncKeyState(VK_F12) & 0x8000)


def find_game_hwnd():
    """按进程名找游戏主窗口，用来把游戏拉回前台。"""
    target = CONFIG["target_exe"].lower()
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    if os.path.basename(buf.value).lower() == target:
                        found.append(hwnd)
            finally:
                kernel32.CloseHandle(h)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def focus_game():
    hwnd = find_game_hwnd()
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    return foreground_exe().lower() == CONFIG["target_exe"].lower()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def foreground_exe():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        return os.path.basename(buf.value) if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(h)


# ---------------- 视觉 ----------------
_sct = mss.mss()


def low_priority():
    """把当前线程降到 BELOW_NORMAL。

    抓屏/匹配/OCR 都是"越勤快越吃 CPU"的活儿，跟游戏抢优先级没意义；
    降一级后游戏掉帧会明显少，量出来的总 CPU 不变但卡顿感减轻。
    """
    try:
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1)
    except Exception:
        pass


def grab():
    shot = _sct.grab(_sct.monitors[1])
    return cv2.cvtColor(np.array(shot), cv2.COLOR_BGRA2BGR)


def grab_rect(x1, y1, x2, y2):
    """只抓屏幕上的一块区域（全屏 47ms → 局部 3~5ms）。"""
    mon = _sct.monitors[1]
    box = {'left': mon['left'] + int(x1), 'top': mon['top'] + int(y1),
           'width': max(1, int(x2 - x1)), 'height': max(1, int(y2 - y1))}
    shot = _sct.grab(box)
    return cv2.cvtColor(np.array(shot), cv2.COLOR_BGRA2BGR)


def load_tpl(name):
    p = os.path.join(TPL_DIR, name)
    img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(p)
    return img


def match(img, tpl, thresh=0.75):
    if img.shape[0] < tpl.shape[0] or img.shape[1] < tpl.shape[1]:
        return None
    res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(res)
    if mx < thresh:
        return None
    return (mx, loc[0] + tpl.shape[1] // 2, loc[1] + tpl.shape[0] // 2)


def find_trees(img):
    """返回 [(x,y,w,h,area)]，按面积从大到小。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = cv2.split(hsv)
    mask = ((V < 145) & (S > 45)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    # 抹掉 HUD 区域（右上角功能键、右下角工具、底部按键提示、左上角任务）
    h, w = mask.shape
    mask[0:260, w - 800:] = 0
    mask[h - 220:, :] = 0
    mask[0:260, 0:560] = 0
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < CONFIG["tree_min_area"] or a > CONFIG["tree_max_area"]:
            continue
        x, y, ww, hh = cv2.boundingRect(c)
        if hh / max(ww, 1) < CONFIG["tree_min_aspect"]:
            continue
        out.append((x, y, ww, hh, a))
    out.sort(key=lambda t: -t[4])
    return out


def annotate(img, boxes, path=None):
    vis = img.copy()
    for i, (x, y, w, h, a) in enumerate(boxes):
        cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 3)
        cv2.putText(vis, f"{i}:{int(a)}", (x, max(y - 8, 18)), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ok, buf = cv2.imencode(".png", cv2.resize(vis, (vis.shape[1] // 2, vis.shape[0] // 2)))
        if ok:
            buf.tofile(path)
    return vis


# ---------------- 动作 ----------------
def tool_equipped():
    """底栏当前工具是不是镐斧（多试几次，避开 HUD 淡入淡出）。"""
    tpl = load_tpl("tpl_tool_current.png")
    for _ in range(3):
        img = grab()
        h, w = img.shape[:2]
        if match(img[h - 450:h, w - 620:w], tpl, 0.70):
            return True
        time.sleep(0.12)
    return False


_tool_ok_until = 0.0


def ensure_tool():
    """确认手持镐斧。
    注意：绝不能盲按 ESC —— 工具环没打开时 ESC 打开的是暂停菜单，之后操作全废。
    统一用 Tab 开/关工具环；点完槽位直接认账。
    底栏图标匹配不稳定，所以切换成功后在 120 秒内不再复查，避免每个循环都开关一次环。"""
    global _tool_ok_until
    if time.time() < _tool_ok_until:
        return True
    if tool_equipped():
        _tool_ok_until = time.time() + 120
        return True

    log("工具不对，打开工具环")
    tap(VK_TAB, 0.05)
    time.sleep(0.50)

    tpl_axe = load_tpl("tpl_axe_slot.png")
    hit = match(grab(), tpl_axe, 0.72)
    if not hit:
        log("这轮没看到镐斧槽位，按 Tab 关掉工具环")
        tap(VK_TAB, 0.05)
        time.sleep(0.25)
        return False

    log(f"点击镐斧槽位 ({hit[1]},{hit[2]}) score={hit[0]:.2f}")
    click_at(hit[1], hit[2])
    time.sleep(0.40)

    # 若环还开着（点选后不一定自动关），用 Tab 关，绝不按 ESC
    if match(grab(), tpl_axe, 0.72):
        tap(VK_TAB, 0.05)
        time.sleep(0.30)

    _tool_ok_until = time.time() + 120
    return True


def snap(tag):
    """存一张当前画面 + 检测框，用于事后诊断。"""
    try:
        img = grab()
        boxes = find_trees(img)
        annotate(img, boxes, os.path.join(DEBUG_DIR, f"{tag}.png"))
        log(f"已存诊断图 debug/{tag}.png（{len(boxes)} 个候选）")
    except Exception as e:
        log(f"存诊断图失败: {e}")


_RATIO = 8.0   # 画面像素 / 鼠标像素；标定失败时靠 aim 在线自适应修正


def gray_half(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return g[::2, ::2]


def measure_shift(g1, g2):
    """相位相关测画面整体位移（半分辨率输入，返回全分辨率像素）。"""
    try:
        (dx, dy), resp = cv2.phaseCorrelate(g1, g2)
        if resp < 0.2:
            return None
        return abs(dx) * 2.0, abs(dy) * 2.0
    except Exception:
        return None


def turn_ratio():
    """只在游戏确实在前台时标定；失败返回 None（交给 aim 在线自适应）。"""
    tgt = CONFIG["target_exe"].lower()
    for attempt in range(3):
        if foreground_exe().lower() != tgt:
            focus_game()
            time.sleep(0.7)
            continue
        g1 = gray_half(grab())
        move_rel(150, 0)
        time.sleep(0.45)
        g2 = gray_half(grab())
        move_rel(-150, 0)
        time.sleep(0.30)
        sh = measure_shift(g1, g2)
        if sh and sh[0] > 20:
            r = sh[0] / 150.0
            log(f"转向标定：鼠标 150px → 画面 {sh[0]:.0f}px，比例 {r:.2f}")
            return r
        log(f"标定第 {attempt+1} 次失败（画面没动），重试")
        time.sleep(0.8)
    return None


def center_dist(b):
    cx = b[0] + b[2] / 2.0
    cy = b[1] + b[3] / 2.0
    return ((cx - W2) / max(W2, 1)) ** 2 + ((cy - H2) / max(H2, 1)) ** 2


def pick_target(boxes, prev=None):
    """选目标：没有历史时选**离准星最近**的（= 正对着的那棵），
    有历史时选离上一帧最近的（粘住目标，避免多树同屏时乱跳）。"""
    if not boxes:
        return None
    if prev is None:
        return min(boxes, key=center_dist)
    pcx = prev[0] + prev[2] // 2
    pcy = prev[1] + prev[3] // 2
    best, best_d = None, 1e18
    for b in boxes:
        cx = b[0] + b[2] // 2
        cy = b[1] + b[3] // 2
        d = (cx - pcx) ** 2 + (cy - pcy) ** 2
        if d < best_d:
            best, best_d = b, d
    if best_d > (W2 / 3) ** 2:
        return min(boxes, key=center_dist)
    return best


class NccTracker:
    """模板跟踪：把上一帧的目标块存成模板，在下一帧的局部搜索窗里做多尺度匹配。
    参考 Airtest / BetterGI 的做法——锁定靠模板，发现才靠检测。
    目标贴脸、变形、被裁边时，模板仍能给出位置，避免"每帧重检测→丢失→转圈"。"""

    def __init__(self):
        self.tpl = None
        self.box = None

    def reset(self, img, box):
        x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
        if w < 40 or h < 40:
            return
        H, W = img.shape[:2]
        x = max(0, min(x, W - w))
        y = max(0, min(y, H - h))
        patch = img[y:y + h, x:x + w]
        if patch.size == 0:
            return
        self.tpl = patch.copy()
        self.box = (x, y, w, h)

    def update(self, img):
        if self.tpl is None:
            return None
        x, y, w, h = self.box
        H, W = img.shape[:2]
        m = int(max(w, h) * 0.35)
        x0, y0 = max(x - m, 0), max(y - m, 0)
        x1, y1 = min(x + w + m, W), min(y + h + m, H)
        roi = img[y0:y1, x0:x1]
        best = None
        for scale in (0.85, 1.0, 1.15):
            tw, th = int(w * scale), int(h * scale)
            if tw < 20 or th < 20 or tw > roi.shape[1] or th > roi.shape[0]:
                continue
            tpl = cv2.resize(self.tpl, (tw, th))
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if best is None or mx > best[0]:
                best = (mx, x0 + loc[0], y0 + loc[1], tw, th)
        if best is None or best[0] < 0.45:
            return None
        _, nx, ny, nw, nh = best
        self.box = (nx, ny, nw, nh)
        return (nx, ny, nw, nh, best[0] * 1e5)


_TRK = NccTracker()


def detect_or_track(img, prev_box=None):
    """先全屏检测；检测不到就退回模板跟踪。返回框或 None。"""
    boxes = find_trees(img)
    if boxes:
        b = pick_target(boxes, prev_box)
        if b is not None:
            _TRK.reset(img, b)
        return b
    return _TRK.update(img)


def aim_at(box):
    """转向让树的中心靠近屏幕中心。
    每一步都实测画面位移来在线修正灵敏度比例（画面 px / 鼠标 px），
    所以即使启动标定失败也不会一步转过头。"""
    global _RATIO
    gain = 0.75
    prev_err = None
    for i in range(CONFIG["aim_iters"]):
        if stop_requested():
            return False
        x, y, w, h, _ = box
        cx = x + w // 2
        err = cx - W2
        if abs(err) < CONFIG["aim_tol_px"]:
            return True
        if prev_err is not None and err * prev_err < 0:
            gain *= 0.5
        step = int(err * gain / max(_RATIO, 0.5))
        step = max(-90, min(90, step))
        if step == 0:
            step = 1 if err > 0 else -1

        g1 = gray_half(grab())
        move_rel(step, 0)
        time.sleep(0.20)
        img2 = grab()
        g2 = gray_half(img2)

        sh = measure_shift(g1, g2)
        if sh and abs(step) >= 3 and sh[0] > 2:
            est = sh[0] / abs(step)
            if 0.3 < est < 80:
                _RATIO = 0.65 * _RATIO + 0.35 * est

        prev_err = err
        nb = detect_or_track(img2, box)
        if nb is None:
            move_rel(-step, 0)
            time.sleep(0.18)
            nb = detect_or_track(grab(), box)
            if nb is None:
                log("瞄准中丢失目标（检测+跟踪都失败）")
                return False
        box = nb
    return abs((box[0] + box[2] // 2) - W2) < CONFIG["aim_tol_px"] * 2


def scene_diff(a, b):
    """两帧的整体差异，用来判断"有没有真的走动"。"""
    ga = cv2.cvtColor(cv2.resize(a, (160, 90)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(cv2.resize(b, (160, 90)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    return float(np.abs(ga - gb).mean())


def walk(seconds, vk=VK_W, sprint=False):
    if sprint:
        key_down(VK_SHIFT)
    key_down(vk)
    time.sleep(seconds)
    key_up(vk)
    if sprint:
        key_up(VK_SHIFT)


def stamina_ratio(img=None):
    """右下角力气环里橙色（剩余力气）占环带的比例。满≈0.25，空≈0.01。"""
    if img is None:
        img = grab()
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    cx, cy = CONFIG["stamina_cx"], CONFIG["stamina_cy"]
    r0, r1 = CONFIG["stamina_r0"], CONFIG["stamina_r1"]
    y0, y1 = max(cy - r1, 0), cy + r1
    x0, x1 = max(cx - r1, 0), cx + r1
    sub = hsv[y0:y1, x0:x1]
    hh, ss, vv = cv2.split(sub)
    yy, xx = np.mgrid[0:sub.shape[0], 0:sub.shape[1]]
    dist = np.sqrt((xx - (cx - x0)) ** 2 + (yy - (cy - y0)) ** 2)
    band = (dist >= r0) & (dist <= r1)
    total = int(band.sum())
    orange = (hh >= 5) & (hh <= 25) & (ss > 110) & (vv > 110)
    return int((orange & band).sum()) / max(total, 1)


def auto_eat():
    """力气过低时按 Z 吃快捷食物。返回力气是否够用。"""
    r = stamina_ratio()
    if r >= CONFIG["stamina_low"]:
        return True
    log(f"力气低（{r:.3f}），按 Z 吃食物")
    for _ in range(3):
        tap(CONFIG["food_key"], 0.08)
        time.sleep(0.95)
        r2 = stamina_ratio()
        log(f"  进食后力气 {r2:.3f}")
        if r2 > CONFIG["stamina_low"]:
            return True
    log("连吃 3 次仍不足，可能没食物了")
    return False


def scan_for_tree():
    """原地环视一圈找树，找不到就盲走一段再找。"""
    for step in range(CONFIG["scan_steps"]):
        if stop_requested():
            return None
        boxes = find_trees(grab())
        if boxes:
            return boxes[0]
        move_rel(CONFIG["scan_step_px"], 0)
        time.sleep(0.18)
    log("环视一圈没找到树，往前挪一段")
    walk(CONFIG["wander_time"])
    time.sleep(0.1)
    boxes = find_trees(grab())
    return boxes[0] if boxes else None


def approach(box):
    """朝树走；被地形挡住就横移绕行。
    距离判据用「框底（树根）所在的高度比例」+ 框高，双条件。
    贴脸时树冠被裁、框高反而变小，但树根一定还在画面里。"""
    last_h = box[3]
    still = 0
    side = 1
    lost = 0
    for _ in range(CONFIG["approach_iters"]):
        if stop_requested():
            return False
        before = grab()
        nb = detect_or_track(before, box)
        if nb is None:
            lost += 1
            if lost <= 3:
                # 短暂丢失：继续往前走一点，靠 tracker/下一帧找回
                time.sleep(0.12)
                continue
            bottom_ratio = (box[1] + box[3]) / float(H2 * 2)
            if last_h >= 260 or bottom_ratio > 0.66:
                log(f"目标消失（框高 {last_h}px，框底 {bottom_ratio:.2f}），判断已到树前")
                return True
            log("前进中丢失目标")
            return False
        lost = 0
        box = nb
        x, y, w, h, _ = box
        bottom_ratio = (y + h) / float(H2 * 2)

        if h >= CONFIG["close_h"] or bottom_ratio >= CONFIG["close_bottom"]:
            return True

        if h - last_h < 8:
            still += 1
        else:
            still = 0
            last_h = h

        walk(CONFIG["walk_burst"], VK_W,
             sprint=CONFIG["sprint"] and h < CONFIG["sprint_until_h"])
        time.sleep(0.06)

        moved = scene_diff(before, grab())
        if moved < CONFIG["block_diff"]:
            log(f"被挡住（位移 {moved:.1f}），横移绕行 side={side:+d}")
            walk(CONFIG["strafe_time"], VK_D if side > 0 else VK_A)
            still += 2
            if still >= CONFIG["stuck_patience"]:
                log("绕不过去，后退 + 换边")
                walk(0.45, VK_S)
                side = -side
                move_rel(150, 0)
                still = 0
                last_h = 0
    return False


def chop_and_pick():
    """砍 + 拾取。返回砍前砍后的画面差异：差异很小说明这棵树砍不动（多半已砍过）。"""
    before = grab()
    for _ in range(CONFIG["hits_per_tree"]):
        if stop_requested():
            return 0.0
        click_at(W2, H2)
        time.sleep(CONFIG["hit_interval"])
    time.sleep(0.25)
    key_down(VK_F)
    time.sleep(CONFIG["pickup_hold"])
    key_up(VK_F)
    time.sleep(0.20)
    for _ in range(CONFIG["pickup_taps"]):
        tap(VK_F, 0.08)
        time.sleep(0.22)
    # 掉落物有时落地慢，隔半秒再补一次批量拾取
    time.sleep(0.45)
    key_down(VK_F)
    time.sleep(0.7)
    key_up(VK_F)
    return scene_diff(before, grab())


# ---------------- 主流程 ----------------
def main():
    global W2, H2, _RATIO
    if "--selftest" in sys.argv:
        img = grab()
        W2, H2 = img.shape[1] // 2, img.shape[0] // 2
        boxes = find_trees(img)
        annotate(img, boxes, os.path.join(DEBUG_DIR, "selftest.png"))
        log(f"selftest: 画面 {img.shape[1]}x{img.shape[0]}，管理员={is_admin()}")
        log(f"selftest: 检测到 {len(boxes)} 个候选树")
        for i, b in enumerate(boxes[:5]):
            log(f"  #{i} 面积={int(b[4])} 框={b[2]}x{b[3]} 位置=({b[0]},{b[1]})")
        hit = match(img[-400:, -500:], load_tpl("tpl_tool_current.png"), 0.80)
        log(f"selftest: 当前工具模板 {'命中' if hit else '未命中'}")
        log("selftest: 标注图已存 01_探路/debug/selftest.png")
        return 0 if boxes else 2

    if not is_admin():
        log("!! 不是管理员：游戏是提权进程，输入会被 UIPI 丢弃")
        return 1

    _img0 = grab()
    H2, W2 = _img0.shape[0] // 2, _img0.shape[1] // 2

    if "--probe-turn" in sys.argv:
        log("probe-turn: 3 秒后开始，保持游戏前台，不要碰鼠标")
        time.sleep(3)
        focus_game()

        def center(boxes):
            return (boxes[0][0] + boxes[0][2] // 2) if boxes else None

        a = grab(); ba = find_trees(a)
        move_rel(500, 0)
        time.sleep(0.5)
        b = grab(); bb = find_trees(b)
        log(f"[A 直接相对移动] 画面差异={scene_diff(a, b):.2f}  树中心 x: {center(ba)} -> {center(bb)}")

        a = grab(); ba = find_trees(a)
        click_at(W2, H2)
        time.sleep(0.2)
        move_rel(500, 0)
        time.sleep(0.5)
        b = grab(); bb = find_trees(b)
        log(f"[B 先点击再移动] 画面差异={scene_diff(a, b):.2f}  树中心 x: {center(ba)} -> {center(bb)}")
        log("判读：差异 > 5 或中心明显移动 = 转向有效；都为 0 = 注入的鼠标被游戏忽略")
        return 0

    img = grab()
    H2, W2 = img.shape[0] // 2, img.shape[1] // 2
    log(f"画面 {img.shape[1]}x{img.shape[0]}")
    log("3 秒后开始，F12 急停")

    _r = turn_ratio()
    if _r:
        _RATIO = _r
    else:
        log('转向标定失败，改用 aim 过程中的在线自适应（初始 8.0）')
    time.sleep(0.3)

    done = 0
    tool_fails = 0
    while CONFIG["trees_per_run"] == 0 or done < CONFIG["trees_per_run"]:
        if stop_requested():
            log("F12 急停"); return 0
        if foreground_exe().lower() != CONFIG["target_exe"].lower():
            log(f"前台不是游戏（{foreground_exe() or '未知'}），尝试拉回前台")
            if not focus_game():
                time.sleep(1)
                continue

        if not ensure_tool():
            tool_fails += 1
            if tool_fails >= 3:
                log("工具检测连续失败，按已切换继续（请手动确认手持镐斧）")
                tool_fails = 0
            else:
                time.sleep(0.8)
                continue
        else:
            tool_fails = 0

        img = grab()
        boxes = find_trees(img)
        if _DEBUG:
            annotate(img, boxes, os.path.join(DEBUG_DIR, f"find_{done:03d}.png"))
        if not boxes:
            log("视野内没有树，开始环视 + 盲走探索")
            target = scan_for_tree()
            if target is None:
                log("这一圈没找到，重来")
                continue
        else:
            target = boxes[0]

        log(f"目标 树 面积={int(target[4])} 框={target[2]}x{target[3]}")
        if not aim_at(target):
            log("瞄准失败，换方向")
            snap(f"aimfail_{done}")
            move_rel(120, 0)
            time.sleep(0.3)
            continue
        if not approach(target):
            log("靠近失败，换方向")
            snap(f"approachfail_{done}")
            move_rel(120, 0)
            time.sleep(0.3)
            continue

        if not auto_eat():
            log("力气不足且没有食物，停止")
            snap("out_of_stamina")
            return 3

        d = chop_and_pick()
        if d < CONFIG["min_chop_diff"]:
            log(f"这棵树砍不动（画面变化仅 {d:.1f}），按已砍过处理，换目标")
            snap("nochop")
            move_rel(CONFIG["turn_after_tree"], 0)
            time.sleep(0.35)
            continue

        done += 1
        log(f"完成第 {done} 棵（画面变化 {d:.1f}）")
        move_rel(CONFIG["turn_after_tree"], 0)   # 强制换目标，避免反复砍同一棵
        time.sleep(0.35)

    log("结束")
    return 0


if __name__ == "__main__":
    sys.exit(main())
