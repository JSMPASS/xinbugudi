# -*- coding: utf-8 -*-
"""星布谷地 · 钓鱼全流程 v0.2（自动寻路 -> 抛竿 -> 咬钩 -> 三色收线 -> 体力）

分工：
  - 咬钩：开源项目的 YOLO 模型（class 0），离线验证 310 帧/512 帧各只报 3 帧
  - 三色收线：红线判据（离线验证 3/3），红=松开，白/黄=按住
  - 体力：右下角力气环橙色占比（满≈0.25，空≈0.01），不足按 Z
  - 地形：撞墙检测（画面零位移）+ 横移绕行 + 跳跃提示（模板可选）

模板（可选，缺了自动降级）：
  03_模板/tpl_rod_slot.png   工具环里"钓竿"槽位
  03_模板/tpl_jump_hint.png  空格跨越提示

必须：管理员运行。急停：F12
"""
import ctypes
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '02_脚本'))

import chop_bot_v2 as core
from chop_bot_v2 import (grab, move_rel, click_at, key_down, key_up, tap,
                         stop_requested, is_admin, foreground_exe, focus_game, log,
                         walk, scene_diff, load_tpl, match, TPL_DIR,
                         VK_TAB, VK_A, VK_D, VK_W)
from bite_detector import BiteDetector
import fishing_bot as fb

VK_SPACE = 0x20

CONFIG = {
    'target_exe': 'PetitPlanet.exe',
    'conf': 0.30,
    'bite_confirm': 1,
    'reel_cooldown': 1.5,
    'reset_absent': 3,
    # 抛竿
    'cast_hold': 0.9,
    # 收线
    'hold_after_click': True,    # 单击后再长按进入拉扯阶段
    'reel_timeout': 25.0,
    'red_release': 0.12,
    'reel_poll': 0.06,
    # 体力
    'stamina_low': 0.030,   # 实测读数 0.07-0.15；低于 0.03 视为空（环不可见返回 None，不进食）
    # 巡逻
    'walk_burst': 0.5,
    'stuck_patience': 4,
    'turn_px': 220,
    'jump_cooldown': 1.2,
}

W2 = H2 = 0
DRY = '--dry' in sys.argv
ONCE = '--once' in sys.argv
NO_STAMINA = '--no-stamina' in sys.argv


# ---------------- 体力 ----------------
# 实测：钓鱼界面里体力/饵料环在右下角钓竿图标旁 (2432,1358)，半径 14-26。
# 之前的 (2168,1140) 在钓鱼界面是水面，读出来恒为 0 —— 那是错的，已废弃。
# 该环橙色占比只有 5%-7%，区分"空"和"隐藏"很勉强，所以只做"低到离谱才吃"，
# 且吃不动就自动放弃，绝不让它把整场跑挂。
STAM_CX, STAM_CY, STAM_R0, STAM_R1 = 2432, 1358, 14, 26
STAM_MIN_VISIBLE = 0.015     # 低于此值认为环没显示/不可信
_eat_disabled = False
_eat_count = 0


def stamina_ratio(img=None):
    """返回环上橙色占比；None = 环不可见（不可信）。"""
    if img is None:
        img = grab()
    y0, y1 = max(STAM_CY - STAM_R1, 0), STAM_CY + STAM_R1
    x0, x1 = max(STAM_CX - STAM_R1, 0), STAM_CX + STAM_R1
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    hh, ss, vv = cv2.split(hsv)
    yy, xx = np.mgrid[0:y1 - y0, 0:x1 - x0]
    dist = np.sqrt((xx - (STAM_CX - x0)) ** 2 + (yy - (STAM_CY - y0)) ** 2)
    band = (dist >= STAM_R0) & (dist <= STAM_R1)
    total = int(band.sum())
    orange = (hh >= 8) & (hh <= 28) & (ss > 110) & (vv > 110)
    frac = int((orange & band).sum()) / max(total, 1)
    return None if frac < STAM_MIN_VISIBLE else frac


def ensure_stamina():
    """体力低就吃；连吃两次没改善就关掉自动进食，继续钓鱼。"""
    global _eat_disabled, _eat_count
    if NO_STAMINA or _eat_disabled:
        return True

    samples = [stamina_ratio() for _ in range(3)]
    vals = [s for s in samples if s is not None]
    if not vals:
        log('体力环不可见，跳过体力检查')
        _eat_disabled = True
        return True
    low = CONFIG['stamina_low']
    if min(vals) >= low:
        return True

    log(f'体力低（{min(vals):.3f}），按 Z 进食')
    for _ in range(2):
        if _eat_count >= 6:
            log('本场已按 Z 6 次，关闭自动进食')
            _eat_disabled = True
            return True
        tap(0x5A, 0.08)
        _eat_count += 1
        time.sleep(0.95)
        r = stamina_ratio()
        if r is None or r >= low:
            return True
    log('进食没改善，关闭自动进食（也许环判据不适用），继续钓鱼')
    _eat_disabled = True
    return True


# ---------------- 地形 ----------------
def has_template(name):
    return os.path.exists(os.path.join(TPL_DIR, name))


def jump_hint_visible(img):
    if not has_template('tpl_jump_hint.png'):
        return False
    return match(img, load_tpl('tpl_jump_hint.png'), 0.78) is not None


def patrol_toward_water(steps=40):
    """朝前走，遇障碍绕行；看到跳跃提示就按空格。
    返回 True = 视野里出现了足够多的水面。"""
    if DRY:
        log('  (dry-run：不移动，巡逻跳过)')
        return False
    stuck = 0
    last_jump = 0.0
    side = 1
    for _ in range(steps):
        if stop_requested():
            return False
        img = grab()
        wb, wa = fb.find_water(img)
        if wb and wb[2] * wb[3] > 0.18 * W2 * 2 * H2 * 2:
            log('找到水面')
            return True

        if jump_hint_visible(img) and time.time() - last_jump > CONFIG['jump_cooldown']:
            log('出现跨越提示，按空格')
            tap(VK_SPACE, 0.06)
            last_jump = time.time()
            time.sleep(0.2)
            continue

        before = img
        walk(CONFIG['walk_burst'], sprint=True)
        time.sleep(0.08)
        if scene_diff(before, grab()) < 2.2:
            stuck += 1
            log(f'被挡住 ({stuck})，横移绕行 side={side:+d}')
            if not has_template('tpl_jump_hint.png'):
                # 没有跳跃提示模板时的兜底：卡住就先试着跳一下（悬崖边缘按空格可跨越）
                tap(VK_SPACE, 0.06)
                time.sleep(0.15)
            walk(0.6, VK_D if side > 0 else VK_A)
            if stuck >= CONFIG['stuck_patience']:
                move_rel(CONFIG['turn_px'], 0)
                side = -side
                stuck = 0
                time.sleep(0.25)
    return False


# ---------------- 钓鱼 ----------------
def cast():
    log(f'抛竿：长按左键 {CONFIG["cast_hold"]}s')
    if DRY:
        log('  (dry-run：不发键)')
        return
    core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)
    time.sleep(CONFIG['cast_hold'])
    core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
    time.sleep(0.4)


def wait_bite(det, timeout=25.0):
    from bite_state import BiteTracker
    trk = BiteTracker(confirm=CONFIG['bite_confirm'], cooldown=0.0,
                      reset_absent=CONFIG['reset_absent'])
    t0 = time.time()
    while time.time() - t0 < timeout:
        if stop_requested():
            return False
        boxes = det.detect(grab())
        now = time.time()
        if trk.update(boxes, now):
            log(f'咬钩！置信 {max(b[4] for b in boxes):.2f}')
            return True
        time.sleep(0.02)
    return False


def reel():
    """单击收杆，随后按住；线变红就松开再按。"""
    if DRY:
        log('  (dry-run：不发键)')
        return
    core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.05)
    core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)

    if not CONFIG['hold_after_click']:
        return
    time.sleep(0.15)
    core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)
    t0 = time.time()
    red_frames = 0
    held = True
    while time.time() - t0 < CONFIG['reel_timeout']:
        if stop_requested():
            break
        img = grab()
        red, _ = fb.red_line_present(img)
        if red:
            red_frames += 1
            if held:
                core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
                held = False
                time.sleep(CONFIG['red_release'])
        else:
            red_frames = 0
            if not held:
                core._mouse(0, 0, core.MOUSEEVENTF_LEFTDOWN)
                held = True
        time.sleep(CONFIG['reel_poll'])
    if held:
        core._mouse(0, 0, core.MOUSEEVENTF_LEFTUP)
    log(f'收线结束（红线帧 {red_frames}）')


def in_dialogue(img=None):
    """是否是对话/剧情界面（底部中央的大块奶油色圆角面板）。

    2026-12-21 重做：原来只看"亮且低饱和"的像素占比，雪地/白沙/亮地面同样满足
    → 雪地钓鱼被反复误判"对话/剧情界面"。真面板的特征是"同一块奶油色"：
    低饱和亮像素占 ROI ≥55%，且其中主色占比 ≥72%、亮度波动小。
    实测 now9 主色 0.95；ref_talk1~3 为 0.93~0.98；雪地 0.14；正常画面 0.14。
    V 下限从 215 放宽到 160：黄昏/夜晚对话面板实测 V≈197，旧阈值会漏判真对话。
    """
    if img is None:
        img = grab()
    h, w = img.shape[:2]
    x1, x2 = int(w * 0.27), int(w * 0.74)
    y1, y2 = int(h * 0.68), int(h * 0.95)
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    _, ss, vv = cv2.split(hsv)
    m = (ss < 70) & (vv > 160)
    frac = float(m.mean())
    if frac < 0.55:
        return False
    px = roi[m].astype(np.int32)
    q = (px[:, 0] // 8) * 1024 + (px[:, 1] // 8) * 32 + (px[:, 2] // 8)
    cnt = np.bincount(q)
    dom = float(cnt.max()) / float(m.sum())
    if dom < 0.72:
        return False
    return float(vv[m].astype(np.float32).std()) <= 10.0


def plant_bar_visible(img=None):
    """底部是不是「精准种植/建造」的种子·物品快捷栏（一排米色圆角方格）。

    2026-12-21 重做：原 bottom_pale_ratio 只量浅色像素（V>200,S<70），雪地/白沙
    也是浅色；且格子是半透明米色叠加，不同背景下亮度不同，但底色固定在
    BGR≈(182,204,210)（now11 白天、verify_now 夜晚实测都是它）。
    真工具栏：底部 ROI 内该米色占比 ≥12%，且连成 ≥3 个约 70px 宽的圆角方格
    （now11/verify_now 均为 7 个）。雪地该色占比 0.000；工具环是一整大块，不算。
    """
    if img is None:
        img = grab()
    h, w = img.shape[:2]
    x1, x2 = int(w * 0.27), int(w * 0.76)
    y1, y2 = int(h * 0.80), int(h * 0.94)
    roi = img[y1:y2, x1:x2].astype(np.int16)
    rh, rw = roi.shape[:2]
    dist = np.sqrt((roi[:, :, 0].astype(np.float32) - 182) ** 2 +
                   (roi[:, :, 1].astype(np.float32) - 204) ** 2 +
                   (roi[:, :, 2].astype(np.float32) - 210) ** 2)
    mask = (dist < 12)
    if float(mask.mean()) < 0.12:
        return False
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    cnt = 0
    for i in range(1, n):
        _x, _y, cw, ch, area = [int(v) for v in stats[i]]
        if (0.06 * rw <= cw <= 0.19 * rw and 0.35 * rh <= ch <= 1.1 * rh and
                0.5 <= cw / max(ch, 1) <= 2.0 and area >= 0.015 * rw * rh):
            cnt += 1
    return cnt >= 3


def ui_blocked(img=None):
    """返回挡住操作的原因；None = 可以正常操作。

    这是硬门禁：在对话/播种等界面里按键或点击会推进剧情、种下种子，
    都是不可逆的破坏。宁可不动，也不能乱动。
    """
    if img is None:
        img = grab()
    if in_dialogue(img):
        return '对话/剧情界面'
    if plant_bar_visible(img):
        return '底部工具栏（播种/建造等界面）'
    return None


def park_cursor():
    """点击用的是当前光标位置；停在底部提示条/右上功能键上会点进 UI。"""
    pt = core.wt.POINT()
    core.user32.GetCursorPos(ctypes.byref(pt))
    if not (700 <= pt.x <= 1800 and 380 <= pt.y <= 1150):
        core.user32.SetCursorPos(1280, 720)
        log(f'光标在 UI 区域 ({pt.x},{pt.y})，已挪到画面中央')


def main():
    global W2, H2
    if '--check' in sys.argv:
        img = grab()
        H2, W2 = img.shape[0] // 2, img.shape[1] // 2
        log(f'画面 {img.shape[1]}x{img.shape[0]}')
        r = stamina_ratio(img)
        log(f'体力环 = {"不可见" if r is None else f"{r:.3f}"}')
        wb, wa = fb.find_water(img)
        log(f'水域框 = {wb}')
        log(f'模板：钓竿槽位={"有" if has_template("tpl_rod_slot.png") else "缺"} '
            f'跳跃提示={"有" if has_template("tpl_jump_hint.png") else "缺"}')
        return 0

    if not DRY and not is_admin():
        log('!! 不是管理员，输入会被 UIPI 丢弃')
        return 1

    img = grab()
    H2, W2 = img.shape[0] // 2, img.shape[1] // 2
    log('加载模型…')
    det = BiteDetector(conf=CONFIG['conf'])
    park_cursor()
    log('就绪。F12 急停')

    catches = 0
    blind_tries = 0
    while not stop_requested():
        # dry-run 不发任何按键，所以不需要游戏在前台，也让前台门槛放行，
        # 否则干跑会一直卡在"等前台"上，什么逻辑都跑不到。
        if not DRY and foreground_exe().lower() != CONFIG['target_exe'].lower():
            if not focus_game():
                time.sleep(0.5)
                continue

        # 硬前置：对话/播种等界面里按键会推进剧情、种下种子（不可逆），一律不动作。
        _block = ui_blocked()
        if _block:
            log(f'当前是「{_block}」，停止操作以免破坏存档进度。请先回到自由游玩状态再运行。')
            return 4

        ensure_stamina()

        # 水面判据是"软"的：栈桥/码头这类场景水面只占画面 2-3%，永远过不了面积门槛，
        # 但那里恰恰是最好的钓点。所以水面不明确时先试抛，连试两次无咬钩再去巡逻。
        img = grab()
        wb, wa = fb.find_water(img)
        frame_area = W2 * 2 * H2 * 2
        water_ratio = (wb[2] * wb[3] / frame_area) if wb else 0.0
        if water_ratio < 0.18:
            if blind_tries >= 2:
                log(f'连续 {blind_tries} 次试抛无咬钩且水面不明确（{water_ratio:.1%}），去巡逻找水边')
                blind_tries = 0
                if not patrol_toward_water():
                    log('这一步没找到水面，继续')
                    continue
            else:
                log(f'水面不明确（{water_ratio:.1%}），先试抛一杆')
        cast()
        if wait_bite(det):
            blind_tries = 0
            reel()
            catches += 1
            log(f'第 {catches} 条完成')
            if ONCE:
                log('--once：完成一轮即退出')
                return 0
        else:
            blind_tries += 1
            log('等咬钩超时，重新抛竿')
            if ONCE:
                return 2
        time.sleep(0.6)
    return 0


if __name__ == '__main__':
    sys.exit(main())
