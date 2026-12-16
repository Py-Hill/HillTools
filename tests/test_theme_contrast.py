# -*- coding: utf-8 -*-
"""主题配色对比度审查：正文颜色对底色必须 >= 4.5:1（WCAG AA）。

这条不是审美问题 —— 之前用户报过两次「字体颜色看不清」，根因就是
某些灰色压在深色底上只有 2.6:1。配色一旦调整就跑一遍这个。

用法（在项目根目录执行）：
    venv/Scripts/python.exe tests/test_theme_contrast.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app_theme as T

PASS = []
FAIL = []


def lum(hexcolor):
    r, g, b = (int(hexcolor[i:i+2], 16) / 255 for i in (1, 3, 5))
    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = f(r), f(g), f(b)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b

def ratio(fg, bg):
    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)

# 每个文字色实际会压在哪个底上
ON_WINDOW = ["COLOR_TEXT", "COLOR_TEXT_LABEL", "COLOR_TEXT_DIM", "COLOR_TEXT_FAINT"]
ON_PANEL = ON_WINDOW + ["COLOR_ACCENT", "COLOR_SUCCESS", "COLOR_WARN", "COLOR_DANGER"]
ON_PANEL += ["COLOR_JSON_KEY", "COLOR_JSON_STRING", "COLOR_JSON_NUMBER",
             "COLOR_JSON_BOOL", "COLOR_JSON_NULL", "COLOR_JSON_BRACE",
             "COLOR_JSON_COUNT", "COLOR_JSON_INDEX",
             "COLOR_CODE_COMMENT", "COLOR_CODE_FUNCTION", "COLOR_CODE_TYPE"]

for theme, palette in (("深色", T.DARK_COLORS), ("浅色", T.LIGHT_COLORS)):
    bad = []
    for name in ON_WINDOW:
        r = ratio(palette[name], palette["COLOR_WINDOW"])
        if r >= 4.5:
            PASS.append("%s %s/window %.2f:1" % (theme, name, r))
        else:
            bad.append((name, "window", round(r, 2)))
            FAIL.append("%s %s/window %.2f:1" % (theme, name, r))
    for name in ON_PANEL:
        r = ratio(palette[name], palette["COLOR_PANEL"])
        if r >= 4.5:
            PASS.append("%s %s/panel %.2f:1" % (theme, name, r))
        else:
            bad.append((name, "panel", round(r, 2)))
            FAIL.append("%s %s/panel %.2f:1" % (theme, name, r))
    # 强调色当背景时，压在上面的文字
    r = ratio(palette["COLOR_TEXT"], palette["COLOR_ACCENT_DIM"])
    if r >= 4.5:
        PASS.append("%s COLOR_TEXT/accent_dim %.2f:1" % (theme, r))
    else:
        bad.append(("COLOR_TEXT", "accent_dim", round(r, 2)))
        FAIL.append("%s COLOR_TEXT/accent_dim %.2f:1" % (theme, r))


# 白天模式不允许出现纯白：用户明确要求「不要这种白，要 #f2f4f7」。
# 窗口底与面板（卡片/树/表格）都得是那个微冷灰，否则一大片纯白很刺眼。
WHITE = "#ffffff"
for key in ("COLOR_WINDOW", "COLOR_PANEL", "COLOR_SIDEBAR"):
    if T.LIGHT_COLORS[key].lower() == WHITE:
        FAIL.append("白天模式 %s 是纯白，应当改用 #f2f4f7" % key)
    else:
        PASS.append("白天模式 %s 非纯白（%s）" % (key, T.LIGHT_COLORS[key]))

# 卡片与底同色后只能靠边框区分，边框不能太淡
border = T.LIGHT_COLORS["COLOR_BORDER"]
panel = T.LIGHT_COLORS["COLOR_PANEL"]


def _lum(hexcolor):
    comps = [int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    comps = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
             for c in comps]
    return 0.2126 * comps[0] + 0.7152 * comps[1] + 0.0722 * comps[2]


_hi, _lo = sorted([_lum(border), _lum(panel)], reverse=True)
border_ratio = (_hi + 0.05) / (_lo + 0.05)
if border_ratio >= 1.8:
    PASS.append("白天边框够看出卡片边界（%.2f:1）" % border_ratio)
else:
    FAIL.append("白天边框太淡 %.2f:1，卡片会糊在底色里" % border_ratio)

# 两套调色板的键必须完全一致：少一个键，切主题时就会 KeyError
missing = set(T.DARK_COLORS) ^ set(T.LIGHT_COLORS)
if missing:
    FAIL.append("两套调色板键不一致: %s" % sorted(missing))
else:
    PASS.append("两套调色板键完全一致（%d 个）" % len(T.DARK_COLORS))

LINES = [
    "=" * 62,
    "主题配色对比度审查（阈值 4.5:1）",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
if FAIL:
    LINES.append("")
    LINES.append("不达标：")
    for name in FAIL:
        LINES.append("  [X] %s" % name)

report = "\n".join(LINES)
print(report)
with open(os.path.join(ROOT, "theme_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)

sys.exit(1 if FAIL else 0)
