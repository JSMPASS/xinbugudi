# Petit Planet Helper / 星布谷地助手

A screen-reading automation overlay for **Petit Planet (星布谷地)** — it recognises game UI
states with template matching and drives keyboard/mouse input. It does not modify the game,
read its memory, or inject anything.

一个叠在游戏画面上的自动化面板：识别界面状态（咬钩、捕捉徽标、拾取提示、体力为零等），
再模拟键鼠操作。不修改游戏文件、不读写内存、不做注入。

---

## Features / 功能

| Module | What it does |
|---|---|
| Fishing 钓鱼 | Detects the bite (gold indicator), clicks to set the hook, then holds the reel — rapid-tapping while the line is red, holding while white/yellow |
| Chopping 砍树 | Tab → pick the axe/pickaxe glyph → 4 left clicks |
| Catch / Beachcomb 捕捉·赶海 | Clicks the gold badge where it appears on screen |
| Watering 浇水 | Tab → watering can → holds LMB in a loop |
| Pickup 拾取/采摘 | Presses F only for `拾取` / `采摘` prompts (`查看` etc. are ignored) |
| Feeding 进食 | Presses Z once when stamina hits zero |
| Auto-walk 行走 | Holds W |
| Auto-jump 跳跃 | Presses Space when the jump button lights up |

Detection uses template matching plus colour-ratio heuristics; coordinates and templates
scale automatically for **1080p / 1440p / 2160p**.

---

## Requirements

- Windows 10/11
- **Administrator privileges** — the game runs elevated and Windows UIPI silently drops
  input from a non-elevated sender. Without it the panel shows, but nothing happens.
- Display 16:9; tested at 1920×1080, 2560×1440, 3840×2160

## Run / 运行

### Portable (no Python needed) / 便携版

```
03_portable/start.bat      # right-click → Run as administrator, or accept the UAC prompt
```

### From source / 源码运行

```
pip install numpy opencv-python-headless onnxruntime mss rapidocr-onnxruntime ^
            pyclipper shapely pillow pyyaml six
python 00_program/fishing_hud.py
```

---

## Layout / 目录

```
00_program/     source + templates/ + models/
03_portable/    bundled Python 3.13 + dependencies + program
docs/           usage docs (Chinese)
```

## Notes / 注意

- Turn fishing off before switching windows.
- Catch / beachcomb only works while the matching tool is equipped and the target is close.
- Watering runs in a loop; the target is chosen by moving the character.
- Template matching breaks if the in-game **UI scale** setting changes — templates must be
  recaptured. Resolution alone is handled automatically.

See `docs/使用文档.md` for the full manual.

## License

No license has been chosen yet, so all rights are reserved by the author.
Third-party components keep their own licenses (see `03_portable/python/Lib/site-packages`).
