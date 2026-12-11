# Petit Planet Helper / 星布谷地助手

A screen-reading automation overlay for **Petit Planet (星布谷地)** — it recognises game UI
states with template matching and OCR, then drives keyboard/mouse input. It does not modify
the game, read its memory, or inject anything.

一个叠在游戏画面上的自动化面板：识别界面状态（咬钩、捕捉徽标、拾取提示、体力为零、卡片文字…），
再模拟键鼠操作。不修改游戏文件、不读写内存、不做注入。

当前版本：**v2026.12.11** ｜ [下载](https://github.com/JSMPASS/xinbugudi/releases/latest)

---

## Features / 功能

| Module | 键 | What it does |
|---|---|---|
| 钓鱼 Fishing | F2 | 咬钩＝金色指示 + 鱼钩模板双重判定；收线＝右下角“转轮”模板 + 转轮区白色像素占比，连续 2 帧才动。红线（比周围高 45 的红色细线）高频点按 0.0075 s（约 42 次/秒），白/黄线长按。**抛竿手动** |
| 砍树 Chop | F3 | Tab → 认斧镐图标 → 点选 → **长按左键 7.0 s** |
| 挖矿 Mine | F10 | 同一套，**长按左键 8.0 s** |
| 捕捉·赶海 Catch | F4 | 金色徽标出现即点击 |
| 拾取 Pickup | F5 | 只在「拾取 / 采摘」提示时**按住 F**，`查看` 等提示忽略 |
| 浇水 Water | F9 | Tab → 认洒水桶 → **一直按住左键**；再按一次 F9 停止 |
| 进食 Feed | F6 | 体力显示 0 时按一次 Z（收线中不按） |
| 行走 Walk | F7 | 持续按住 W |
| 跳跃 Jump | F8 | 右侧黄钮亮起时按空格 |
| **统计 Tally** | 按钮 | 读左侧卡片文字，按 **钓鱼 / 捕捉赶海 / 拾取** 三本账分开记 |

界面顶部按钮顺序：**更新 · 重启 · 日志 · 统计 · 键位 · 收起 · 退出**。

### 几条踩坑后定下的判据

- **玩家自己在按键/在走 WASD 时，脚本完全不碰输入设备**（防打断蓄力抛竿）
- **输入互斥**：砍树/挖矿/浇水/捕捉同一时刻只允许一个动作操作鼠标——否则长按 7 秒会被捕捉点击插一下而中断
- **卡片识别直接读文字区** `(140,745)-(510,895)`：模板匹配对不同外观的卡片（拾取卡/上鱼卡/捕捉卡/黄昏大图标卡）会漏，文字区 OCR 后 8 种卡片全中、空景全部为空
- **钓鱼用“判定到上鱼的那一帧”识别**，不另抓——等抢锁再抓，卡片已经消失了
- 每次动作最多 3 次 OCR（触发瞬间 / +0.9 s / +1.8 s），画面没变就跳过；**常态 0 占用**

Detection scales automatically for **1080p / 1440p / 2160p** (16:9).

---

## Requirements / 环境

- Windows 10/11
- **Administrator privileges** — the game runs elevated and Windows UIPI silently drops
  input from a non-elevated sender. Without it the panel shows, but nothing happens.
- Display 16:9; tested at 1920×1080, 2560×1440, 3840×2160

## Run / 运行

### Portable (no Python needed) / 便携版

Download `petitplanet-helper-portable-v2026.12.11.zip` from
[Releases](https://github.com/JSMPASS/xinbugudi/releases/latest), unzip anywhere, then
right-click `启动.bat` → **以管理员身份运行**.

### From source / 源码运行

```
pip install numpy opencv-python-headless onnxruntime mss rapidocr-onnxruntime ^
            pyclipper shapely pillow pyyaml six
python 00_program/fishing_hud.py
```

### 更新 / Update

点界面上的「更新」按钮即可：比对远端 commit，只下载变化的文件，然后自动重启。
也可直接换用新版 release 包。

---

## Layout / 目录

```
00_program/     source + templates/ + models/ + version.txt
03_portable/    bundled Python 3.13 + dependencies + program
docs/           usage docs (Chinese)
```

## Notes / 注意

- 切窗口前先把钓鱼关掉。
- 捕捉/赶海需要对应工具在身上、目标在近处才会出徽标。
- 浇水是持续按住；别忘了再按一次 F9 停。
- 模板匹配按分辨率自动缩放；但**改动游戏内 UI 缩放比**后模板需要重拍。
- 识别不准时先看 `00_program/_运行记录/`：`收获.log` 记每次认卡结果、`收获\try_*.png` 存失败的画面、
  `hud_crash.log` 记崩溃与子线程异常。

See `docs/使用文档.md` and `00_program/说明.md` for the full manual.

## Changelog

### v2026.12.11
- 卡片识别改为直接读文字区（单箱），8 种真卡片全部认出、11 张空景全部为空
- 钓鱼改用判定帧识别；动作后最多 3 次尝试，常态 0 占用
- 统计按 钓鱼 / 捕捉·赶海 / 拾取 分账；修复统计窗 `sum(r[2])` 崩溃
- 新增全局输入锁：砍矿/浇水/捕捉不再互相打断
- 收线加转轮白像素闸、咬钩加鱼钩模板闸、红线加环形对比判据（夕阳水面不再误报）
- 稀有度表补 碎贝壳/珊瑚枝，加编辑距离纠错（贝壳→碎贝壳）
- 顶部按钮顺序改为 更新·重启·日志·统计·键位·收起·退出；新增线程级 CPU 诊断

## License

No license has been chosen yet, so all rights are reserved by the author.
Third-party components keep their own licenses (see `03_portable/python/Lib/site-packages`).
