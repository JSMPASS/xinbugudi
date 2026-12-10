# -*- coding: utf-8 -*-
"""星布谷地 · 钓鱼 检测原型 v0.1

复用 chop_bot_v2 的输入/截图管道，只新增钓鱼相关的视觉判定：
  - 水域：青蓝色大面积区域
  - 鱼影：水域内比周围更暗的鱼形斑块
  - 红线：鱼线过紧时出现的细长红色线段（收线时要松开）
  - 水花：咬钩瞬间鱼漂附近白色像素骤增

用法（离线校验，用已录画面）：
    python fishing_bot.py --check <帧目录>
实机：
    python fishing_bot.py
"""
import os
import sys
import time
import numpy as np
import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '02_脚本'))

import chop_bot_v2 as core
from chop_bot_v2 import (grab, move_rel, click_at, key_down, key_up, tap,
                         stop_requested, is_admin, foreground_exe, focus_game, log)

CONFIG = {
    "target_exe": "PetitPlanet.exe",
    "water_min_area": 200000,   # 水域连通域最小面积
    "fish_min_area": 300,       # 鱼影最小面积
    "fish_max_area": 20000,
    "fish_dark_delta": 18,      # 比水域中位亮度暗多少算鱼影
    "red_min_len": 160,         # 红线最短长度（像素）
    "red_max_thickness": 6.0,   # 面积/长度 超过此值视为"红色块"而非"红色线"
    "splash_delta": 900,        # 咬钩水花：白色像素增量
    "cast_hold": 0.9,           # 抛竿长按秒数
    "bite_timeout": 25.0,       # 等咬钩最长等待
    "reel_timeout": 40.0,       # 收线最长时长
    "reel_poll": 0.06,          # 收线时检测红线的间隔
}


def water_mask(img):
    """水域：青蓝色、饱和度高，且比天空暗（天空 V 接近 200）。
    HUD 区域一律抹掉，否则底部/两侧的蓝色控件会混进来，水域框变成整屏。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    m = ((h > 85) & (h < 118) & (s > 90) & (v > 70) & (v < 186)).astype(np.uint8) * 255
    hh, ww = img.shape[:2]
    m[:int(hh * 0.22), :] = 0
    m[hh - 230:, :] = 0
    m[:270, :620] = 0
    m[:270, ww - 820:] = 0
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    return m


def find_water(img):
    """返回水域最大连通域的框 (x,y,w,h)，以及该连通域掩码。"""
    m = water_mask(img)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best, best_a = None, 0
    for c in cnts:
        a = cv2.contourArea(c)
        if a > best_a:
            best, best_a = c, a
    if best is None or best_a < CONFIG["water_min_area"]:
        return None, None
    x, y, w, h = cv2.boundingRect(best)
    mask = np.zeros_like(m)
    cv2.drawContours(mask, [best], -1, 255, -1)
    return (x, y, w, h), mask


def find_fish(img, water_box, water_area):
    """水域内比周围暗的鱼形斑块，返回 [(cx,cy,area)]。"""
    if water_box is None:
        return []
    x, y, w, h = water_box
    sub = img[y:y + h, x:x + w]
    sub_mask = water_area[y:y + h, x:x + w]
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    vals = gray[sub_mask > 0]
    if vals.size < 1000:
        return []
    med = float(np.median(vals))
    dark = ((gray < med - CONFIG["fish_dark_delta"]) & (sub_mask > 0)).astype(np.uint8) * 255
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    cnts, _ = cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < CONFIG["fish_min_area"] or a > CONFIG["fish_max_area"]:
            continue
        bx, by, bw, bh = cv2.boundingRect(c)
        if bw < 25 or bh < 10:
            continue
        out.append((x + bx + bw // 2, y + by + bh // 2, int(a)))
    out.sort(key=lambda t: -t[2])
    return out


def red_line_mask(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    red = (((h <= 10) | (h >= 170)) & (s > 120) & (v > 90)).astype(np.uint8) * 255
    return cv2.morphologyEx(red, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))


def red_line_present(img):
    """鱼线过紧时出现一条细长红线。

    判据不看颜色多少，看**形状细不细**：面积 ÷ 外接框长边 ≈ 线宽。
    真正的鱼线线宽 1-3px；角色套装那种大块红色会得到几十，这样就把
    "红色块"和"红色线"分开了（离线实测：这套判据能排除角色误报）。
    """
    m = red_line_mask(img)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best_len = 0.0
    for i in range(1, num):
        area = float(stats[i, cv2.CC_STAT_AREA])
        bw = float(stats[i, cv2.CC_STAT_WIDTH])
        bh = float(stats[i, cv2.CC_STAT_HEIGHT])
        L = max(bw, bh)
        if area < 120 or L < CONFIG["red_min_len"] * 0.6:
            continue
        if area / L > CONFIG["red_max_thickness"]:
            continue
        best_len = max(best_len, L)
    return best_len >= CONFIG["red_min_len"], best_len


def splash_score(img, around=None):
    """鱼漂附近白色（水花）像素数。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    white = ((s < 60) & (v > 190)).astype(np.uint8)
    if around is not None:
        x, y, w, hh = around
        white = white[max(y, 0):y + hh, max(x, 0):x + w]
    return int(white.sum())


# ---------------- 离线校验 ----------------
def check(frame_dir):
    def rd(name):
        p = os.path.join(frame_dir, name)
        return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)

    ok_all = True

    for name, want_red in (('a0060.jpg', False), ('a0086.jpg', False), ('a0092.jpg', True)):
        img = rd(name)
        if img is None:
            print(name, 'MISSING'); ok_all = False; continue
        present, ln = red_line_present(img)
        mark = 'OK' if present == want_red else 'FAIL'
        if present != want_red:
            ok_all = False
        print(f'{name}: 红线={present} 最长={ln:.0f}px 期望={want_red} {mark}')

    img = rd('a0060.jpg')
    wb, wa = find_water(img)
    fish = find_fish(img, wb, wa) if wb else []
    print(f'a0060: 水域框={wb} 鱼影={len(fish)} 个 -> {fish[:5]}')
    if wb is None:
        print('FAIL: 没找到水域'); ok_all = False
    else:
        x, y, w, h = wb
        ratio = (w * h) / float(img.shape[0] * img.shape[1])
        print(f'      水域覆盖 {ratio:.2f}，起点 y={y}')
        if ratio > 0.75 or y < img.shape[0] * 0.15:
            print('FAIL: 水域框不合理（天空或 UI 混进来了）'); ok_all = False
    if len(fish) < 1:
        print('FAIL: 没找到鱼影'); ok_all = False

    print('CHECK', 'PASS' if ok_all else 'FAIL')
    return 0 if ok_all else 1


def main():
    if '--check' in sys.argv:
        d = sys.argv[sys.argv.index('--check') + 1]
        return check(d)

    if not is_admin():
        log('!! 不是管理员，输入会被 UIPI 丢弃')
        return 1
    log('钓鱼 v0.1 启动；F12 急停')
    return 0


if __name__ == '__main__':
    sys.exit(main())
