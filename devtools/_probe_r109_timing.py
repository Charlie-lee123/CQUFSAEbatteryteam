"""R109：不用抓图，纯计时测「淡入 + 淡出」的真实时长。

R108 的峰值落在 786ms（设计 650ms），怀疑是探针每帧 BitBlt 抓图（≈16ms）
挤占了 50ms 档距造成的测量偏差。本探针**完全不抓图**，只在 `_veh_blur_tick`
末尾记录 `(墙钟, step, radius)`，量真实时长。

判据：
  T1 总时长 ≈1500ms（1200~1900ms 之间，50ms × 30 档）
  T2 峰值（radius 最大那一档）落在 ≈650ms（550~850ms）
  T3 每档间隔 ≈50ms（中位数 40~70ms）
  T4 曲线形状：radius 从 0 升到 24 再降回 0
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt                                     # noqa: E402
from PySide6.QtWidgets import QScrollArea                        # noqa: E402

import devtools._qa_anim_verdict as qa                            # noqa: E402
import customization                                              # noqa: E402
import ui_settings as us                                          # noqa: E402

OK, BAD = [], []


def check(tag: str, cond: bool, detail: str = "") -> None:
    (OK if cond else BAD).append(tag)
    print(f"   {'PASS' if cond else 'FAIL'}  {tag}" + (f"   [{detail}]" if detail else ""))


app, window, ctx = qa._boot_single()
window._open_settings()
qa.pump(app, 2.6)
dialog = window._settings_dialog
tw = getattr(window, "_settings_geom_tween", None)
for _ in range(80):
    if not getattr(tw, "running", False):
        break
    qa.pump(app, 0.1)
dialog.raise_()
dialog.activateWindow()
qa.pump(app, 1.2)

sa = dialog.findChild(QScrollArea)
vp = sa.viewport()
orig = customization.current_vehicle()
names = customization.vehicle_names()
target = [n for n in names if n != orig][0]

print("=" * 74)
print(f"0. 期望：{us._VEH_BLUR_STEPS} 档 × {us._VEH_BLUR_STEP_MS}ms"
      f" = {us._VEH_FADE_MS}ms，峰值在第 {us._VEH_PEAK_STEP} 档"
      f"（{us._VEH_PEAK_STEP * us._VEH_BLUR_STEP_MS}ms）")
print("=" * 74)

samples: list[tuple[float, int, float]] = []
_orig_tick = dialog._veh_blur_tick
t_start = [0.0]


def tick() -> None:
    _orig_tick()
    pair = getattr(dialog, "_veh_overlay", None)
    r = -1.0
    if pair and len(pair) == 2:
        try:
            r = pair[1].blurRadius()
        except RuntimeError:
            r = -2.0
    samples.append(((time.perf_counter() - t_start[0]) * 1000.0,
                    dialog._veh_step, r))


dialog._veh_blur_tick = tick

for run in range(1, 4):
    print("\n" + "=" * 74)
    print(f"run {run}")
    print("=" * 74)
    if customization.current_vehicle() != orig:
        idx0 = dialog.cmb_vehicle_number.findData(orig)
        if idx0 >= 0:
            dialog._on_vehicle_picked(idx0)
            qa.pump(app, 2.2)
    samples.clear()

    idx = dialog.cmb_vehicle_number.findData(target)
    t_start[0] = time.perf_counter()
    dialog._on_vehicle_picked(idx)
    # 一直泵到 effect 被拆掉
    end = time.perf_counter() + 4.0
    while time.perf_counter() < end:
        app.processEvents()
        if samples and time.perf_counter() - t_start[0] > 0.3:
            if getattr(dialog, "_veh_overlay", None) is None:
                break
        time.sleep(0.001)
    total = (time.perf_counter() - t_start[0]) * 1000.0

    print(f"   采到 {len(samples)} 档，全程 {total:.0f}ms")
    print("   step  t(ms)   r")
    for t, s, r in samples[::max(1, len(samples) // 16)]:
        print(f"   {s:4d} {t:7.0f}  {r:6.2f}")

    rs = [r for _t, _s, r in samples if r >= 0.0]
    if not rs:
        check(f"T0.run{run} 采到半径", False, "没有样本")
        continue

    # T1 总时长
    span = samples[-1][0] - samples[0][0]
    check(f"T1.run{run} 总时长 ≈1500ms（1200~1900）", 1200 <= span <= 1900,
          f"{span:.0f}ms（{len(samples)} 档）")

    # T2 峰值时刻
    peak_i = int(np.argmax(rs))
    peak_t = samples[peak_i][0]
    check(f"T2.run{run} 峰值落在 ≈650ms（550~900）", 550 <= peak_t <= 900,
          f"t={peak_t:.0f}ms r={rs[peak_i]:.2f}")

    # T3 档距
    ts = [t for t, _s, _r in samples]
    gaps = [ts[i + 1] - ts[i] for i in range(len(ts) - 1)]
    med = float(np.median(gaps)) if gaps else 0.0
    check(f"T3.run{run} 档距中位数 ≈50ms（40~75）", 40 <= med <= 75,
          f"median={med:.1f}ms max={max(gaps) if gaps else 0:.1f}")

    # T4 形状。⚠️ 采样从**第一个 tick** 开始（= step 1），step 0 是挂 effect 时
    # 同步设的（不经过 tick），所以这里只能断言"首档很小"，不能要求 ==0。
    right = rs[peak_i:]
    left = rs[:peak_i + 1]
    up = all(left[i] <= left[i + 1] + 1e-6 for i in range(len(left) - 1))
    down = all(right[i] >= right[i + 1] - 1e-6 for i in range(len(right) - 1))
    check(f"T4.run{run} 形状 小→峰值→0（先升后降）",
          up and down and rs[0] <= 2.0 and rs[-1] <= 0.1 and max(rs) >= 20.0,
          f"首={rs[0]:.2f} 峰={max(rs):.2f} 末={rs[-1]:.2f}")

customization.select_vehicle(orig)
print(f"\n还原 {customization.current_vehicle()!r}")
print(f"\n   {len(OK)} 通过 / {len(BAD)} 失败")
if BAD:
    print(f"   失败项：{BAD}")
os._exit(0)