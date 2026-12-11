# -*- coding: utf-8 -*-
"""CPU 自诊断：每 5 秒看一次自己，发现这段 CPU 高就把"是哪个线程"写进系统日志。

为什么要它：进程总 CPU 只能告诉你"高"，高在哪条线程要一条条试。
psutil 能读到自己进程每个线程的 CPU 时间，`threading.Thread.native_id`
又能把系统线程 id 对回 Python 线程名，两边一拼就是"谁在吃"。

只在某 5 秒窗口超过阈值（默认 40% 单核）时记一条，不刷日志。
关掉：环境变量 HUD_CPU=0。
"""
import os
import threading
import time

THRESHOLD = float(os.environ.get('HUD_CPU_TH', '40'))   # 单核百分比
WINDOW = 5.0
_disabled = os.environ.get('HUD_CPU') == '0'


def _names():
    """native_id -> Python 线程名。"""
    out = {}
    for t in threading.enumerate():
        nid = getattr(t, 'native_id', None)
        if nid:
            out[int(nid)] = t.name or 'Thread'
    return out


def _cpu(t):
    """psutil 的 pthread 字段名随版本变：user/system 或 user_time/system_time。"""
    return (getattr(t, 'user', getattr(t, 'user_time', 0.0)) +
            getattr(t, 'system', getattr(t, 'system_time', 0.0)))


def _loop(log):
    try:
        import psutil
        proc = psutil.Process()
    except Exception:
        return
    prev = {t.id: _cpu(t) for t in proc.threads()}
    while True:
        time.sleep(WINDOW)
        try:
            cur = {t.id: _cpu(t) for t in proc.threads()}
        except Exception:
            continue
        delta = [(tid, cur[tid] - prev.get(tid, 0.0)) for tid in cur]
        prev = cur
        total = sum(d for _, d in delta) / WINDOW * 100
        if total < THRESHOLD:
            continue
        names = _names()
        top = sorted(delta, key=lambda x: -x[1])[:5]
        parts = ['%s(%.0f%%)' % (names.get(tid, 'tid%d' % tid), d / WINDOW * 100)
                 for tid, d in top if d > 0.02]
        try:
            log('CPU %.0f%% ｜ %s' % (total, '  '.join(parts)))
        except Exception:
            pass


def start(log=None):
    """log: 写日志的函数（如 fishing_hud.log_event('系统', msg)）。"""
    if _disabled:
        return
    if log is None:
        return

    def _log(msg):
        log('系统', 'CPU诊断 ' + msg)

    threading.Thread(target=_loop, args=(_log,), name='CpuDiag', daemon=True).start()
