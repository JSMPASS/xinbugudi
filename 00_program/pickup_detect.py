# -*- coding: utf-8 -*-
"""检测「F 拾取」提示框。

**关键区分**：游戏里 F 后面的文字不一定是「拾取」，也常见「查看」「关闭」
等。用户口径：只有「拾取」才自动按 F，其它一律不碰。

所以判据从"深色药丸"升级为**文字级**：
  1) 先把提示条区域转成白色文字掩码
  2) 用「拾取」二字的字形掩码模板去匹配
实测（2560x1440）：
  真「拾取」1.000 ｜「查看」0.210 ｜ 其它画面 0.000   —— 阈值 0.75 余量很大
纯模板匹配是毫秒级；OCR 要 1–3 秒，不能放进 20Hz 的拾取循环。

用法： python pickup_detect.py            # 自检
      from pickup_detect import find_pickup
"""
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

TPL_TEXT = None
TPL_WORDS = []          # 多个可行动作：拾取 / 采摘
TEXT_TH = 0.75

# 提示条可能出现的范围（比整屏小很多，匹配只要几毫秒）
import screen

SEARCH = screen.box((1600, 800, 2350, 980))
# 兼容旧调用：粗定位用整块 ROI
ROI = (1300, 600, 2500, 1150)


def white_mask(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    _, s, v = cv2.split(hsv)
    return ((v > 190) & (s < 60)).astype(np.uint8) * 255


def _load_tpl():
    """加载所有可自动触发的动作词模板。

    用户口径：F 后面是「拾取」「采摘」才自动按 F；
    「查看」「关闭」等其它交互一律不碰。
    实测交叉得分：拾取图上 拾取 1.000 / 采摘 0.271；采摘图上 采摘 1.000 / 拾取 0.268；
    「查看」对两个词都只有 0.21。
    """
    global TPL_TEXT, TPL_WORDS
    if not TPL_WORDS:
        for name in ('tpl_pickup_text.png', 'tpl_pick_text.png'):
            p = os.path.join(screen.find_dir(HERE, '模板', 'templates'), name)
            if os.path.exists(p):
                TPL_WORDS.append(screen.load(p, cv2.IMREAD_GRAYSCALE))
        TPL_TEXT = TPL_WORDS[0] if TPL_WORDS else None
    return TPL_WORDS


def _find(img, box):
    tpls = _load_tpl()
    if not tpls or img is None:
        return None
    x0, y0, x1, y1 = box
    x1 = min(x1, img.shape[1])
    y1 = min(y1, img.shape[0])
    mask = white_mask(img[y0:y1, x0:x1])
    for tpl in tpls:
        if mask.shape[0] < tpl.shape[0] or mask.shape[1] < tpl.shape[1]:
            continue
        r = cv2.matchTemplate(mask, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx >= TEXT_TH:
            return (x0 + loc[0], y0 + loc[1],
                    x0 + loc[0] + tpl.shape[1], y0 + loc[1] + tpl.shape[0])
    return None


def find_pickup(img, th=None):
    """只在提示条范围内找（快，几毫秒）。"""
    return _find(img, SEARCH)


def find_pickup_roi(img):
    """img 就是 SEARCH 这一块的截图（用 grab_rect 抓的），返回**全屏坐标**。

    为什么单独开一个：抓全屏 2560x1440 要 27~57ms，抓 SEARCH 这块 750x180 只要 3~5ms；
    拾取是一直在轮询的线程，省下来的就是这一条线程的 CPU。
    """
    if img is None or img.size == 0:
        return None
    box = _find(img, (0, 0, img.shape[1], img.shape[0]))
    if box is None:
        return None
    ox, oy = SEARCH[0], SEARCH[1]
    return (box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy)


def find_pickup_full(img, th=None):
    """整屏兜底（慢一些，用于偶尔确认）。"""
    return _find(img, (0, 0, img.shape[1], img.shape[0]))


def draw(img, box):
    out = img.copy()
    if box:
        cv2.rectangle(out, (box[0], box[1]), (box[2], box[3]), (0, 0, 255), 6)
    return out


CASES = [
    ('ui/ref_pickup.jpg', True, '有拾取框'),
    ('ui/ref_F_pick.jpg', True, 'F 采摘（该触发）'),
    ('ui/ref_F_view.jpg', False, 'F 查看（不该触发）'),
    ('fishing02/a0060.jpg', False, '海滩钓鱼'),
    ('fishing03/a0074.jpg', False, '持竿待鱼'),
    ('ui/now11.png', False, '播种界面'),
    ('ui/now13.png', False, '雪地'),
]


def main():
    ok_all = True
    print(f'{"样本":22s} {"期望":>5s} {"实际":>5s}  框')
    for rel, want, label in CASES:
        p = os.path.join(HERE, '..', '01_探路', rel)
        if not os.path.exists(p):
            p = os.path.join(HERE, rel)
        if not os.path.exists(p):
            print(f'{label:22s} 缺文件')
            continue
        img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        if img.shape[1] != 2560:
            img = cv2.resize(img, (2560, 1440))
        box = find_pickup(img)
        got = box is not None
        if got != want:
            ok_all = False
        print(f'{label:22s} {str(want):>5s} {str(got):>5s}  {box}')
    print('PICKUP', 'PASS' if ok_all else 'FAIL')
    return 0 if ok_all else 1


if __name__ == '__main__':
    sys.exit(main())
