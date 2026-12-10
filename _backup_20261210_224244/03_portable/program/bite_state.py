# -*- coding: utf-8 -*-
"""咬钩状态机（唯一实现）。

Bot 与回放校验共用这一个类，避免"测试测的是复制品"。
规则来自开源项目实测参数：确认帧数、1.5 秒冷却、连续 3 帧无框才复位。
"""


class BiteTracker:
    def __init__(self, confirm=1, cooldown=1.5, reset_absent=3):
        self.confirm = confirm
        self.cooldown = cooldown
        self.reset_absent = reset_absent
        self.streak = 0
        self.handled = False
        self.absent = 0
        self.next_at = 0.0

    def update(self, boxes, now):
        """boxes = 本帧的上钩框列表；now = 秒。返回 True 表示这一刻应当单击收杆。"""
        if boxes:
            self.streak += 1
            self.absent = 0
        else:
            self.streak = 0
            self.absent += 1
            if self.absent >= self.reset_absent:
                self.handled = False

        if (boxes and self.streak >= self.confirm
                and not self.handled and now >= self.next_at):
            self.handled = True
            self.next_at = now + self.cooldown
            return True
        return False
