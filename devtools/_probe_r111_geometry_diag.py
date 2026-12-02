"""R111（诊断，一次性）：为什么 R108 v2 逐帧像素一模一样。

R110 用同一套 `region_box()` + `DIBGrabber` 抓出了会变的帧（swap 锐度 7.05 vs
终态 17.62），R108 v2 却 79 帧 MD5 全同 —— 说明 R108 抓的那块区域根本不是
正在模糊的数据区。这里把几何、灰度和"手动设半径后的像素差"全打出来。
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint                                  # noqa: E402
from PySide6.QtWidgets import QScrollArea                           # noqa: E402

import devtools._qa_anim_verdict as qa                              # noqa: E402
import customization                                                # noqa: E402
from devtools._probe_r68_veh_lastframe import (                     # noqa: E402
    DIBGrabber, win_rect)

app, window, ctx = qa._boot_single()
window._open_settings()
qa.pump(app, 2.6)
dialog = window._settings_dialog
for _ in range(80):
    if not getattr(getattr(window, "_settings_geom_tween", None), "running", False):
        break
    qa.pump(app, 0.1)
scr = dialog.screen().availableGeometry()
fg = dialog.frameGeometry()
nx, ny = fg.x(), fg.y()
if fg.bottom() > scr.bottom():
    ny = max(scr.top(), scr.bottom() - fg.height() - 20)
if (nx, ny) != (fg.x(), fg.y()):
    dialog.move(nx, ny)
    qa.pump(app, 0.6)
dialog.raise_()
dialog.activateWindow()
qa.pump(app, 1.0)

sa = dialog.findChild(QScrollArea)
vp = sa.viewport()
dpr = float(dialog.devicePixelRatioF())
hwnd = int(dialog.winId())
wx, wy, ww, wh = win_rect(hwnd)
print(f"窗口 rect = ({wx},{wy}) {ww}x{wh}   dpr={dpr}")
print(f"dialog.geometry()={dialog.geometry()}  frameGeometry={dialog.frameGeometry()}")
print(f"vp 尺寸={vp.width()}x{vp.height()}  vp.mapTo(dialog,0,0)="
      f"{vp.mapTo(dialog, QPoint(0, 0))}")
region = dialog._veh_effect_region(vp)
print(f"effect_region={region}")
origin = vp.mapTo(dialog, QPoint(0, 0))
rx = int((origin.x() + region.left()) * dpr)
ry = int((origin.y() + region.top()) * dpr)
rw = int(region.width() * dpr)
rh = int(region.height() * dpr)
print(f"→ 抓 ({rx},{ry}) {rw}x{rh}   窗口内? "
      f"{0 <= rx and rx + rw <= ww and 0 <= ry and ry + rh <= wh}")

g = DIBGrabber(wx, wy, ww, wh)
full = g.grab()
print(f"整窗帧 shape={full.shape} 采样点 (0,0)={full[0, 0]} "
      f"(中间)={full[full.shape[0] // 2, full.shape[1] // 2]}")
sub = full[ry:ry + rh, rx:rx + rw]
print(f"子区 shape={sub.shape} 均值={sub.mean():.1f} 标准差={sub.std():.1f}")


def sharp(a):
    gray = a.astype(np.float32).mean(axis=2)
    gy, _gx = np.gradient(gray)
    return float(np.sqrt((gy ** 2).mean()))


print(f"子区锐度={sharp(sub):.4f}")

# 手动挂 effect、逐步设半径，每档抓一次，看像素到底动不动
import ui_settings as us                                          # noqa: E402
cells, temps = (12, 23, 30), (4, 5, 6)
eff = us._VehRegionBlur(region)
eff.setBlurRadius(0.0)
vp.setGraphicsEffect(eff)
qa.pump(app, 0.3)
frames = []
for r in (0.0, 8.0, 16.0, 24.0):
    eff.setBlurRadius(r)
    vp.repaint()
    qa.pump(app, 0.25)
    f = g.grab()[ry:ry + rh, rx:rx + rw]
    frames.append(f)
    extra = ""
    if len(frames) > 1:
        d = np.abs(f.astype(np.int16) - frames[0].astype(np.int16))
        extra = f"  vs r=0: max={int(d.max())} 变化px={int((d.max(axis=2) > 8).sum())}"
    print(f"   r={r:5.1f} 锐度={sharp(f):8.4f}{extra}")
vp.setGraphicsEffect(None)
print("\n对照：直接抓整窗（不做子区）在 r=24 时的锐度")
eff2 = us._VehRegionBlur(region)
eff2.setBlurRadius(24.0)
vp.setGraphicsEffect(eff2)
vp.repaint()
qa.pump(app, 0.3)
whole = g.grab()
print(f"   整窗锐度={sharp(whole):.4f}   子区锐度={sharp(whole[ry:ry + rh, rx:rx + rw]):.4f}")
vp.setGraphicsEffect(None)
g.close()
os._exit(0)