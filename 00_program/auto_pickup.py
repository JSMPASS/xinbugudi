# -*- coding: utf-8 -*-
"""自动拾取：看到「F 拾取」就**按住 F**，提示消失再松开。

为什么按住而不是连点：按住 F 游戏会连续拾取范围内的物品，可以批量收；
连点每次只能捡一个，而且每次都要等下一轮动画。

速度：提示框只在一块 ROI 里匹配（全屏 495 ms → ROI 58 ms），
轮询 50 ms；全屏兜底每 2 秒一次，防止提示出现在 ROI 外被漏掉。

用法：
    th = AutoPickup(on_event=lambda n, box: print(n, box))
    th.start(); ...; th.stop_evt.set()
"""
import os
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE, os.path.join(_HERE, '..', '01_探路')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chop_bot_v2 as core
from pickup_detect import find_pickup_roi, find_pickup_full, SEARCH as PICKUP_BOX

# 由 fishing_hud.pickup_on() 换上真正的分类日志写入函数
_log = lambda *a, **k: None

VK_F = 0x46
HOLD_MAX = 8.0          # 一直按着超过这么久就先松开，防止卡键
FULL_EVERY = 2.0        # 全屏兜底间隔（秒）


class AutoPickup(threading.Thread):
    def __init__(self, on_event=None, poll=0.05, pause_when=None):
        super().__init__(daemon=True)
        self.name = 'AutoPickup'
        self.stop_evt = threading.Event()
        self.on_event = on_event
        self.poll = poll
        self.pause_when = pause_when      # 返回 True 时让路（例如正在收线）
        self.count = 0

    def run(self):
        core.low_priority()
        holding = False
        held_since = 0.0
        last_full = 0.0
        while not self.stop_evt.is_set():
            if core.stop_requested():
                if holding:
                    core.key_up(VK_F)
                    holding = False
                time.sleep(0.1)
                continue
            if self.pause_when and self.pause_when():
                if holding:
                    core.key_up(VK_F)
                    holding = False
                time.sleep(0.1)
                continue

            try:
                # 只抓提示条那一块（全屏 27~57ms -> 局部 3~5ms）；
                # 这条线程是常开的，全屏抓屏是它 CPU 高的唯一原因。
                img = core.grab_rect(*PICKUP_BOX)
            except Exception:
                time.sleep(0.3)
                continue

            box = find_pickup_roi(img)
            if not box and (time.monotonic() - last_full) > FULL_EVERY:
                # 兜底：提示偶尔会出现在别处，2 秒整屏确认一次
                try:
                    box = find_pickup_full(core.grab())
                except Exception:
                    box = None
                last_full = time.monotonic()

            now = time.monotonic()
            if box:
                if not holding:
                    core.key_down(VK_F)
                    holding = True
                    held_since = now
                    self.count += 1
                    _log('拾取', '按住 F 拾取（第 %d 次）' % self.count)
                    if self.on_event:
                        self.on_event(self.count, box)
                elif now - held_since > HOLD_MAX:
                    # 按住太久：松开一下再按，避免长按被判成异常
                    core.key_up(VK_F)
                    time.sleep(0.05)
                    core.key_down(VK_F)
                    held_since = now
                time.sleep(self.poll)
            else:
                if holding:
                    core.key_up(VK_F)
                    holding = False
                time.sleep(self.poll * 2)

        if holding:
            core.key_up(VK_F)
