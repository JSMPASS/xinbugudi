# Petit Planet Helper / 星布谷地助手

A screen-reading automation overlay for **Petit Planet (星布谷地)** — it recognises game UI
states with template matching and OCR, then drives keyboard/mouse input. It does not modify
the game, read its memory, or inject anything.

一个叠在游戏画面上的自动化面板：识别界面状态（咬钩、捕捉徽标、拾取提示、体力为零、卡片文字…），
再模拟键鼠操作。不修改游戏文件，不读写内存，不做注入。

当前版本与下载：[Releases](https://github.com/JSMPASS/xinbugudi/releases/latest)

---

## Features / 功能

| Module | 键 | What it does |
|---|---|---|
| 钓鱼 Fishing | F2 | 咬钩＝金色指示 + 鱼钩模板；收线轮出现后按住/点按（红线高频点按 0.0075s，白/黄长按）。**收线途中左侧出现鱼名卡就立刻停手记上鱼**（淡水/普通海鱼约 1 秒就出卡）。**抛竿手动** |
| 砍树 Chop | F3 | Tab → 认斧镐图标 → 点选 → **长按左键 7.0 s**；**再按一次 = 取消** |
| 挖矿 Mine | F10 | 同一套，**长按左键 8.0 s**；再按一次取消 |
| 捕捉·赶海 Catch | F4 | 金色徽标出现即点击 |
| 拾取 Pickup | F5 | **默认关闭**；需要时按 F5 / 点「拾取」开启。只在「拾取 / 采摘」提示时**按住 F**，`查看` 等提示忽略 |
| 浇水 Water | F9 | Tab → 认洒水桶 → **一直按住左键**；再按一次 F9 停止（并通知正在跑的线程松手） |
| 进食 Feed | F6 | 体力显示 0 时按一次 Z（收线中不按）；默认开 |
| 行走 Walk | F7 | 持续按住 W |
| 跳跃 Jump | F8 | 右侧黄钮亮起时按空格 |
| **统计 Tally** | 按钮 | 读左侧卡片文字，按 **钓鱼 / 捕捉赶海 / 拾取** 三本账分开记 |

界面顶部按钮顺序：**更新 · 重启 · 日志 · 统计 · 键位 · 收起 · 退出**。

### 几条踩坑后定下的判据

- **玩家自己在按键/在走 WASD 时，脚本完全不碰输入设备**（防打断蓄力抛竿）
- **输入互斥**：砍树/挖矿/浇水/捕捉同一时刻只允许一个动作操作鼠标——否则长按 7 秒会被捕捉点击插一下而中断
- **卡片识别直接读文字区**：模板匹配对不同外观的卡片（拾取卡/上鱼卡/捕捉卡/黄昏大图标卡）会漏，文字区 OCR 后 8 种卡片全中、空景全部为空
- **钓鱼用“判定到上鱼的那一帧”识别**，不另抓——等抢锁再抓，卡片已经消失了
- 每次动作最多 3 次 OCR（触发瞬间 / +0.9 s / +1.8 s），画面没变就跳过；**常态 0 占用**
- **界面门禁**：对话/剧情界面 = 底部中央同色奶油大面板；底部工具栏 = 一排米色圆角种子格 —— 雪地/亮地面不再误触发暂停

Detection scales automatically for **1080p / 1440p / 2160p** (16:9).

---

## Requirements / 环境

- Windows 10/11
- **Administrator privileges** — the game runs elevated and Windows UIPI silently drops
  input from a non-elevated sender. Without it the panel shows, but nothing happens.
- Display 16:9; tested at 1920×1080, 2560×1440, 3840×2160

## Run / 运行

### Portable (no Python needed) / 便携版

从 [Releases](https://github.com/JSMPASS/xinbugudi/releases/latest) 下载
`petitplanet-helper-portable-2026-12-12.zip`，解压整个文件夹，然后右键 `start.bat` →
**以管理员身份运行**。

### From source / 源码运行

```
pip install numpy opencv-python-headless onnxruntime mss rapidocr-onnxruntime ^
            pyclipper shapely pillow pyyaml six
python 00_program/fishing_hud.py
```

### 更新 / Update

点 HUD 上的「更新」按钮：比对远端 commit，只下载变化的文件，**写进当前运行的程序目录**
（发布包 `program\`、源码 `00_program\`），下载后校验 SHA；全部写入成功才改版本号并重启，
写失败会报错退出、不会假装修好。已不在远端的旧 `.py` 会移到 `_更新淘汰_<时间>\`，
不会动 `keybinds.json` / `窗口位置.json` / `_运行记录` / `models`。
也可直接换用新版 release 包。

---

## Layout / 目录

```
00_program/     source + templates/ + models/ + version.txt
docs/           usage docs (Chinese)
```

发布 zip 内的布局是 `PetitPlanetHelper/program/`（源码在 `program/`，便携版另带 `python/`）。

## Notes / 注意

- 拾取默认关闭；启动时只有「进食」是开的。要拾取按 F5 / 点「拾取」。
- 砍树/挖矿/浇水可再按一次取消或停止；停钓鱼不会松掉行走/拾取正按着的键。
- 切窗口前先把钓鱼关掉；别的窗口在前台时脚本停手不抢焦点。
- 捕捉/赶海需要对应工具在身上、目标在近处才会出徽标。
- 模板匹配按分辨率自动缩放；但**改动游戏内 UI 缩放比**后模板需要重拍。
- 识别不准时先看 `00_program/_运行记录/`：`收获.log` 记每次认卡结果、`收获\try_*.png` 存失败的画面、
  `hud_crash.log` 记崩溃与子线程异常。

See `docs/usage.md` and `00_program/README.md` (原文说明) for more.

## Changelog

### 2026-12-22
- 自动拾取改为默认关闭，需要时 F5 / 点「拾取」开启
- 修复海钓/淡水钓：收线途中看到鱼名卡立刻停手结算；待机金色光晕不再被当收线
- 砍树/挖矿再按一次可取消；浇水关闭立即通知线程；旧线程不覆盖重开状态
- 修复应用内「更新」写错目录（发布包 `program/` 写不进去却更新版本号）并校验 SHA / 失败不重启 / 清理旧 py
- 删除仓库里遗留的旧 `03_portable` 旧程序与 20261210 备份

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
Third-party components keep their own licenses.
