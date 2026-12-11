# -*- coding: utf-8 -*-
"""在桌面创建"星布谷地自动化"快捷方式，并打上 RunAsUser 标志。

为什么不用 .bat：实测 `Start-Process -Verb RunAs` 拉起自提权的 bat 会挂住。
快捷方式直接指向 pythonw.exe + 脚本参数，再置 LinkFlags 的 RunAsUser 位，
双击就是"UAC -> 直接跑"，没有中间层。
"""
import ctypes
import base64
import os
import struct
import subprocess
import sys

DESKTOP = os.path.join(os.path.expanduser('~'), 'Desktop')
LNK = os.path.join(DESKTOP, '星布谷地自动化.lnk')
PYW = r'F:\ComfyUI\python_embeded\pythonw.exe'
SCRIPT = r'F:\DSH\70_项目\星布谷地自动化\00_程序\fishing_hud.py'
WORKDIR = r'F:\DSH\70_项目\星布谷地自动化\00_程序'


def make_lnk():
    ps = f'''
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut("{LNK}")
$s.TargetPath = "{PYW}"
$s.Arguments = '"{SCRIPT}"'
$s.WorkingDirectory = "{WORKDIR}"
$s.IconLocation = "{PYW},0"
$s.Description = "星布谷地自动化悬浮窗（需要管理员）"
$s.Save()
'''
    r = subprocess.run(
        ['powershell', '-NoProfile', '-EncodedCommand',
         base64.b64encode(ps.encode('utf-16le')).decode('ascii')],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0


def set_runas(lnk):
    """LinkFlags(offset 0x14, 4 字节) 的 bit5 = RunAsUser。"""
    with open(lnk, 'rb') as f:
        data = bytearray(f.read())
    flags = struct.unpack_from('<I', data, 0x14)[0]
    if not flags & 0x20:
        struct.pack_into('<I', data, 0x14, flags | 0x20)
        with open(lnk, 'wb') as f:
            f.write(data)
    with open(lnk, 'rb') as f:
        now = struct.unpack_from('<I', f.read(0x18), 0x14)[0]
    return bool(now & 0x20)


def main():
    if not make_lnk():
        print('创建快捷方式失败')
        return 1
    ok = set_runas(LNK)
    print(f'快捷方式: {LNK}')
    print(f'存在={os.path.exists(LNK)}  RunAsUser={ok}')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
