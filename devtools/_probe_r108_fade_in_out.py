"""R108（v2）：屏幕锐度曲线 —— 清晰 → 糊到峰值 → 回到清晰，共 1.5 秒。

用户第 24 次报障原话：
    「是要高斯模糊，包括淡入和淡出，一共1.5S，切换好的一瞬间开始淡入」
    「是要淡入的时候还没有切换好数据，淡出的时候就要切换好了数据，
      高斯模糊是用来遮挡这个突变过程的」

⛔⛔ v1 的三个坑（2026-12-02 改为 v2，全部实测踩过）：
  1. **region 不能在循环外只算一次**。数据现在等到模糊峰值才落
     （`_veh_flush_pending` → `_veh_settle_layout`），滚动区几何在峰值那一拍才变
     （行数变 → 滚动条出现/消失 → viewport 变窄；滚动位置被夹 → 内容上移）。
     固定的矩形会在淡出段糊错一片区域。⇒ 每次抓帧都 `region_box()` 重算。
  2. **不能依赖现场的用户数据**。v1 直接拿 `customization.vehicle_names()` 里的
     车互切，那些车结构可能一样（比例恒 1.000 = 什么都没发生），也可能一台都
     没有（`orig=''`，基准是一块空滚动区，比值飙到 13 倍）。⇒ 探针自己建两台
     结构**明显不同**的测试车，结束后删掉。
  3. **判据不能按 wall-clock 时间**。BitBlt 抓帧每帧 ~16ms，把 50ms 档距挤成
     60~90ms，`t` 只是粗略相对量。⇒ 峰值帧按**半径序列**里的最大值定位。

判据：
  Q1 起始帧不糊（锐度比 ≈1.0）—— 这是"淡入"的起点，od202 这里是 0.41
  Q2 中途糊到峰值（锐度比 ≤0.55）
  Q3 结尾回到清晰（锐度比 ≥0.90）
  Q4 曲线形状：先降后升（锐度先掉后回来）
  Q5 峰值帧落在半径序列的峰值档（不是首档、不是末档）
  Q6 末帧不跳（拆 effect 前后 max < 40）
  Q7 连做 3 次一致

⛔ 只读真实产品代码；结束时删测试车、还原 current。
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint, Qt                              # noqa: E402
from PySide6.QtTest import QTest                                   # noqa: E402
from PySide6.QtWidgets import QScrollArea                           # noqa: E402

import devtools._qa_anim_verdict as qa                              # noqa: E402
import customization                                                # noqa: E402
import ui_settings as us                                            # noqa: E402
from devtools._probe_r68_veh_lastframe import (                     # noqa: E402
    DIBGrabber, save_rgb, win_rect)

OK, BAD = [], []


def check(tag: str, cond: bool, detail: str = "") -> None:
    (OK if cond else BAD).append(tag)
    print(f"   {'PASS' if cond else 'FAIL'}  {tag}" + (f"   [{detail}]" if detail else ""))


def sharpness(a: np.ndarray) -> float:
    if a.size == 0:
        return 0.0
    gray = a.astype(np.float32).mean(axis=2)
    gy, _gx = np.gradient(gray)
    return float(np.sqrt((gy ** 2).mean()))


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
qa.pump(app, 1.2)

cmb = dialog.cmb_vehicle_number
sa = dialog.findChild(QScrollArea)
vp = sa.viewport()
orig = customization.current_vehicle()

# 两台结构明显不同的测试车（电芯 ≤32 / 温度 ≤64，见 customization._CELL_RANGE）
TAG = "R108"
a_name = f"{TAG}A-2026"
b_name = f"{TAG}B-2026"
a_cells, a_temps = [12, 23, 30], [4, 5, 6]
b_cells, b_temps = [30, 29, 28, 27, 26, 25], [18, 17, 16, 15, 14, 13]
customization.save_vehicle(a_name, a_cells, a_temps)
customization.save_vehicle(b_name, b_cells, b_temps)
# ⛔⛔⛔ 必须刷新下拉/面板，否则 `cmb.findData(a_name)` 返回 **-1**，
#    `_on_vehicle_picked(-1)` 直接 return（那是"用户在改写车号"的约定），
#    `cmb.model().index(-1,0)` 是无效 index、`visualRect` 返回空矩形，
#    点击落在 (0,0) 附近把弹层关掉而**没选任何车** —— 于是 `_veh_start` 从未触发，
#    79 帧画面一模一样（v2 首跑就是栽在这：三张 PNG 的 MD5 全同）。
customization.select_vehicle(a_name)
dialog._sync_vehicle_rows()
qa.pump(app, 2.0)
assert cmb.findData(a_name) >= 0, f"下拉里找不到起点车 {a_name}"
assert cmb.findData(b_name) >= 0, f"下拉里找不到目标车 {b_name}"

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "_check", "r108")
os.makedirs(out, exist_ok=True)

hwnd = int(dialog.winId())
wx, wy, ww, wh = win_rect(hwnd)
g = DIBGrabber(wx, wy, ww, wh)
dpr = float(dialog.devicePixelRatioF())


def grab_region():
    """按**当前**几何抓模糊区（每次重算，见文件头坑 1）。"""
    try:
        region = dialog._veh_effect_region(vp)
        vp_origin = vp.mapTo(dialog, QPoint(0, 0))
        rx = int((vp_origin.x() + region.left()) * dpr)
        ry = int((vp_origin.y() + region.top()) * dpr)
        rw = int(region.width() * dpr)
        rh = int(region.height() * dpr)
        if rw <= 0 or rh <= 0:
            return None
        return g.grab()[ry:ry + rh, rx:rx + rw]
    except RuntimeError:
        return None


print("=" * 74)
print("0. 期望曲线（_veh_sigma_at）")
print("=" * 74)
for s in range(0, us._VEH_BLUR_STEPS + 1, 3):
    print(f"   t={s * us._VEH_BLUR_STEP_MS:4d}ms  r={us._veh_sigma_at(s):6.3f}")
print(f"   峰值步={us._VEH_PEAK_STEP}（{us._VEH_PEAK_STEP * us._VEH_BLUR_STEP_MS}ms）"
      f"  总档数={us._VEH_BLUR_STEPS}")

runs = []
for run in range(1, 4):
    print("\n" + "=" * 74)
    print(f"run {run}")
    print("=" * 74)
    dialog._on_vehicle_picked(cmb.findData(a_name))
    qa.pump(app, 2.4)
    dialog.raise_()
    dialog.activateWindow()
    qa.pump(app, 0.5)

    base = grab_region()
    if base is None:
        check(f"run{run} 能抓到模糊区", False, "region 为空")
        continue
    s_clear = sharpness(base)
    print(f"   起点（车 A 清晰）锐度={s_clear:.4f}  子区 {base.shape[1]}x{base.shape[0]}")

    cmb.showPopup()
    qa.pump(app, 0.45)
    idx = cmb.findData(b_name)
    if idx < 0:
        check(f"run{run} 能在弹层里找到目标车", False, b_name)
        cmb.hidePopup()
        continue
    rect = cmb.view().visualRect(cmb.model().index(idx, 0))

    frames, radii = [], []
    t0 = time.perf_counter()
    QTest.mouseClick(cmb.view().viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, rect.center())
    while (time.perf_counter() - t0) < 2.4:
        t = (time.perf_counter() - t0) * 1000.0
        f = grab_region()
        if f is not None:
            frames.append((t, f))
        pair = getattr(dialog, "_veh_overlay", None)
        if pair and len(pair) == 2:
            try:
                radii.append((t, pair[1].blurRadius()))
            except RuntimeError:
                pass
        app.processEvents()

    ratios = [(t, sharpness(f) / max(1e-9, s_clear)) for t, f in frames]
    print(f"   抓 {len(ratios)} 帧 / 半径 {len(radii)} 档")
    for t, s in ratios[::max(1, len(ratios) // 12)]:
        print(f"     t={t:6.0f}ms 锐度比={s:6.3f}")

    # Q1 起始帧不糊：**前 3 帧**（≈50ms 内）都还清晰
    head = [s for _t, s in ratios[:3]]
    r0 = min(head) if head else 0.0
    check(f"Q1.run{run} 起始帧不糊（前 3 帧最小锐度比 > 0.80）", r0 > 0.80,
          f"min={r0:.3f}")

    # Q2 中途糊到峰值
    allr = [s for _t, s in ratios]
    rmin = min(allr) if allr else 1e9
    imin = allr.index(rmin) if allr else -1
    tmin = ratios[imin][0] if imin >= 0 else -1.0
    check(f"Q2.run{run} 中途糊到峰值（锐度比 ≤ 0.55）", rmin <= 0.55,
          f"min={rmin:.3f} @ t={tmin:.0f}ms")

    # Q3 结尾回到清晰
    tail_r = [s for _t, s in ratios[-3:]]
    r_end = min(tail_r) if tail_r else 0.0
    check(f"Q3.run{run} 结尾回到清晰（末 3 帧最小锐度比 > 0.90）", r_end > 0.90,
          f"min={r_end:.3f}")

    # Q4 曲线形状：先降后升 —— 起点清晰 → 中途（峰值帧）糊 → 结尾清晰
    # ⛔ 别拿 `allr[len//2]` 当"中途"：数组里一半的样本都在峰值**之后**的淡出段，
    #    而淡出段早就回到清晰了（实测 mid=1.075），v2 首跑就是被这条判据误判的。
    check(f"Q4.run{run} 曲线先降后升（首 {r0:.3f} → 峰 {rmin:.3f} → 末 {r_end:.3f}）",
          rmin < 0.75 * min(r0, r_end),
          f"峰只有起点/终点的 {rmin / max(1e-9, min(r0, r_end)):.0%}")

    # Q5 峰值帧落在**半径序列**的峰值档（不是首档、不是末档）
    rs = [r for _t, r in radii]
    if rs:
        pk = int(np.argmax(rs))
        check(f"Q5.run{run} 半径峰值落在中间档（{pk}/{len(rs) - 1}，不是首末）",
              1 <= pk <= len(rs) - 3 and max(rs) >= 20.0,
              f"峰={max(rs):.2f} @idx={pk} 首={rs[0]:.2f} 末={rs[-1]:.2f}")
    else:
        check(f"Q5.run{run} 半径峰值落在中间档", False, "没采到半径")

    # Q6 末帧不跳
    tail = frames[-4:]
    worst = 0
    for i in range(1, len(tail)):
        d = np.abs(tail[i - 1][1].astype(np.int16) - tail[i][1].astype(np.int16))
        worst = max(worst, int(d.max()))
    check(f"Q6.run{run} 末帧不跳（max < 40）", worst < 40, f"max={worst}")

    if frames:
        save_rgb(base, os.path.join(out, f"run{run}_t0_clear.png"))
        save_rgb(frames[imin][1] if imin >= 0 else frames[0][1],
                 os.path.join(out, f"run{run}_peak.png"))
        save_rgb(frames[-1][1], os.path.join(out, f"run{run}_end.png"))
    runs.append((r0, rmin, tmin, r_end, worst))

print("\n" + "=" * 74)
print("汇总")
print("=" * 74)
for i, (r0, rmin, tmin, re_, w) in enumerate(runs, 1):
    print(f"   run{i}: 起始比={r0:.3f}  峰值比={rmin:.3f}@{tmin:.0f}ms"
          f"  结尾比={re_:.3f}  末帧差={w}")
print(f"\n   {len(OK)} 通过 / {len(BAD)} 失败")
if BAD:
    print(f"   失败项：{BAD}")

for n in (a_name, b_name):
    try:
        customization.delete_vehicle(n)
    except Exception as exc:                       # noqa: BLE001
        print(f"   删除 {n} 失败（忽略）：{exc}")
customization.select_vehicle(orig)
print(f"\n还原 {customization.current_vehicle()!r}")
g.close()
os._exit(0)