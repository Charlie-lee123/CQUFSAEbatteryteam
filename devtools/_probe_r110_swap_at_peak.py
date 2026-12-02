"""R110：验证「数据换在模糊峰值那一档」—— 淡入段旧数据、峰值后新数据。

用户第 24 次报障②原话（决定性）：
    「是要淡入的时候还没有切换好数据，淡出的时候就要切换好了数据，
      高斯模糊是用来遮挡这个突变过程的」

判据（全部走真实链路：设置面板 → 点开车号下拉 → 点条目 → 屏幕抓帧）：
  W1 淡入段（前 400ms）屏幕内容 = **旧数据**（逐模组框文字还没换）
  W2 峰值附近（650±120ms）发生切换（`_veh_pending` 在峰值档被消费）
  W3 淡出段（>800ms）屏幕内容 = **新数据**
  W4 切换**发生在最糊的时候**：切换前后一帧的半径 ≥ 20（不是 0）
  W5 数据最终一定落盘（结束后与 active_profile 一致）
  W6 无「中途打断丢数据」：转场跑到一半强行 `_veh_stop()` → 数据仍然生效
  W7 连点合并：淡入中来第二条请求 → 只换 pending，不动 overlay

⛔ 只读；结束时还原 current。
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
from PySide6.QtWidgets import QLineEdit, QScrollArea                # noqa: E402

import devtools._qa_anim_verdict as qa                              # noqa: E402
import customization                                                # noqa: E402
import ui_settings as us                                            # noqa: E402
from devtools._probe_r68_veh_lastframe import save_rgb, win_rect    # noqa: E402
from devtools._probe_r68_veh_lastframe import DIBGrabber            # noqa: E402

OK, BAD = [], []


def check(tag: str, cond: bool, detail: str = "") -> None:
    (OK if cond else BAD).append(tag)
    print(f"   {'PASS' if cond else 'FAIL'}  {tag}" + (f"   [{detail}]" if detail else ""))


def field_texts(dialog) -> list[str]:
    """屏幕上逐模组行里**所有数字框**的当前文字，按**行序交错**。

    ⚠️ 顺序是 `cells0, temps0, cells1, temps1, …`（每行一个 cells 框 + 一个
    temps 框，`findChildren` 按创建顺序返回），**不是** cells 全部接 temps。
    第一版探针按"两段拼接"写，被真实布局打了 7 个 FAIL —— 记在这里免得再踩。
    """
    out = []
    for _label, field in dialog._module_rows:
        for box in field.findChildren(QLineEdit):
            if box.objectName() == "countEdit":
                out.append(box.text())
    return out


def expect_texts(cells, temps) -> list[str]:
    """按 `field_texts` 的口径，把 (cells, temps) 展开成交错的期望文字。"""
    out = []
    for i in range(min(len(cells), len(temps))):
        out.append(str(int(cells[i])))
        out.append(str(int(temps[i])))
    return out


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
names = customization.vehicle_names()

# 造两台结构**明显不同**的车，好让"屏幕上是旧数据还是新数据"一眼可分：
#   车 A（起点）：3 模组，电芯/温度 = [11,22,31] / [4,5,6]
#   车 B（目标）：5 模组，电芯/温度 = [30,29,28,27,26] / [17,18,19,20,21]
# ⛔⛔ 电芯数上限是 **32**（`customization._CELL_RANGE = (0, 32)`），温度上限 64。
#    第一版用 33 / 41..45，`save_vehicle` 会**静默夹到 32** —— 于是"屏幕上
#    是旧数据"这条断言拿 33 去比屏幕上被夹过的 32，假 FAIL 了 7 条。
#    这里全部选 ≤32 且与默认 25/8 明显不同的值。
TAG = "R110"
a_name = f"{TAG}A-2026"
b_name = f"{TAG}B-2026"
a_cells, a_temps = [11, 22, 31], [4, 5, 6]
b_cells, b_temps = [30, 29, 28, 27, 26], [17, 18, 19, 20, 21]
customization.save_vehicle(a_name, a_cells, a_temps)
customization.save_vehicle(b_name, b_cells, b_temps)
customization.select_vehicle(a_name)
dialog._sync_vehicle_rows()
qa.pump(app, 2.4)

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "_check", "r110")
os.makedirs(out, exist_ok=True)

hwnd = int(dialog.winId())
wx, wy, ww, wh = win_rect(hwnd)
g = DIBGrabber(wx, wy, ww, wh)
dpr = float(dialog.devicePixelRatioF())


def region_box():
    region = dialog._veh_effect_region(vp)
    vp_origin = vp.mapTo(dialog, QPoint(0, 0))
    rx = int((vp_origin.x() + region.left()) * dpr)
    ry = int((vp_origin.y() + region.top()) * dpr)
    rw = int(region.width() * dpr)
    rh = int(region.height() * dpr)
    return rx, ry, rw, rh


def grab_region():
    rx, ry, rw, rh = region_box()
    return g.grab()[ry:ry + rh, rx:rx + rw]


def sharpness(a: np.ndarray) -> float:
    gray = a.astype(np.float32).mean(axis=2)
    gy, _gx = np.gradient(gray)
    return float(np.sqrt((gy ** 2).mean()))


print("=" * 74)
print("0. 环境")
print("=" * 74)
print(f"   车 A={a_name}  cells={a_cells} temps={a_temps}")
print(f"   车 B={b_name}  cells={b_cells} temps={b_temps}")
old_texts = expect_texts(a_cells, a_temps)
new_texts = expect_texts(b_cells, b_temps)
print(f"   期望终态（交错） = {new_texts}")
print(f"   峰值档 = step {us._VEH_PEAK_STEP}"
      f"（{us._VEH_PEAK_STEP * us._VEH_BLUR_STEP_MS}ms）")
print(f"   起点框文字 = {field_texts(dialog)}  期望 {old_texts}")

# ---------------------------------------------------------------- W1~W5
print("\n" + "=" * 74)
print("W1~W5  淡入段旧数据 / 峰值换数据 / 淡出段新数据")
print("=" * 74)

cmb.showPopup()
qa.pump(app, 0.45)
idx = cmb.findData(b_name)
rect = cmb.view().visualRect(cmb.model().index(idx, 0))

frames, samples = [], []
t0 = time.perf_counter()
QTest.mouseClick(cmb.view().viewport(), Qt.MouseButton.LeftButton,
                 Qt.KeyboardModifier.NoModifier, rect.center())
while (time.perf_counter() - t0) < 2.4:
    t = (time.perf_counter() - t0) * 1000.0
    frames.append((t, grab_region()))
    pair = getattr(dialog, "_veh_overlay", None)
    r = None
    if pair and len(pair) == 2:
        try:
            r = pair[1].blurRadius()
        except RuntimeError:
            pass
    samples.append((t, r, field_texts(dialog),
                    getattr(dialog, "_veh_pending", None) is not None))
    app.processEvents()

# ⛔⛔ 判定一律按**样本序号 / pending 变化**，不按 wall-clock 时间：
#    BitBlt 抓帧每帧 ~16ms，会把真实 50ms 档距挤成 60~90ms，`t` 只是个
#    粗略相对量。用 `t` 当阈值（第一版的 ≤400ms / 650±150ms）会误判 ——
#    R109 那次也是同一个坑（记在 REFERENCE 里）。

# 找出"换数据"那一拍：`_veh_pending` 从"有"变"无"的那一个样本
swap_idx = None
prev_pend = None
for i, (_t, _r, _texts, pend) in enumerate(samples):
    if prev_pend and not pend:
        swap_idx = i
        break
    prev_pend = pend

# W1 淡入段 = 旧数据：**从第一个样本到 swap_idx 之前的所有样本**都是旧值
#    （含首样本 —— 它就在 `setGraphicsEffect` 之后、半径还是 0 的那一帧）
pre = samples[:swap_idx] if swap_idx is not None else samples
w1_ok = bool(pre) and all(s[2] == old_texts for s in pre)
check("W1 淡入段（峰值前所有样本）屏幕上是**旧数据**", w1_ok,
      f"{len(pre)} 个样本，首个={pre[0][2] if pre else '?'}")

# W2 换数据那一刻半径是**峰值**（≥20），不是 0 —— 这是本轮的语义核心
rs_at_swap = []
if swap_idx is not None:
    rs_at_swap = [samples[i][1] for i in (swap_idx - 1, swap_idx)
                  if 0 <= i < len(samples) and samples[i][1] is not None]
check("W2 换数据时半径 ≥ 20（突变发生在最糊那一刻）",
      bool(rs_at_swap) and max(rs_at_swap) >= 20.0,
      f"跨 pending 变化的两帧半径={['%.2f' % r for r in rs_at_swap]}")

# W3 淡出段 = 新数据（swap 之后的所有样本）
post = samples[swap_idx:] if swap_idx is not None else []
w3_ok = bool(post) and all(s[2] == new_texts for s in post)
check("W3 淡出段（峰值后所有样本）屏幕上是**新数据**", w3_ok,
      f"{len(post)} 个样本，末个={post[-1][2] if post else '?'}")

# W4 换数据前后**屏幕上看得见的糊**：swap 那一帧的锐度要比终态低
if swap_idx is not None and swap_idx < len(frames):
    def _sharp(a):
        gray = a.astype(np.float32).mean(axis=2)
        gy, _gx = np.gradient(gray)
        return float(np.sqrt((gy ** 2).mean()))
    s_swap = _sharp(frames[swap_idx][1])
    s_end = _sharp(frames[-1][1])
    check("W4 换数据那一帧确实糊着（锐度 < 终态的 60%）",
          s_swap < 0.60 * max(1e-9, s_end),
          f"swap={s_swap:.4f} end={s_end:.4f} 比={s_swap / max(1e-9, s_end):.3f}")
else:
    check("W4 换数据那一帧确实糊着", False, "没抓到 swap 帧")

# W5 数据最终落盘
check("W5 结束后 active_profile = 车 B",
      customization.active_profile() == (b_cells, b_temps),
      f"{customization.active_profile()}")

print("\n   时间线（每 ~10 个样本）：")
for t, r, texts, pend in samples[::max(1, len(samples) // 16)]:
    print(f"     t={t:6.0f}ms r={('%.2f' % r) if r is not None else '  - '}"
          f"  pending={'Y' if pend else '.'}"
          f"  框数={len(texts)} 首框={texts[0] if texts else '?'}"
          f"  {'旧' if texts == old_texts else ('新' if texts == new_texts else '??')}")

for k, (t, f) in enumerate(frames):
    if k in (0, len(frames) // 6, len(frames) // 3, len(frames) // 2):
        save_rgb(f, os.path.join(out, f"w_{t:.0f}ms.png"))

# ---------------------------------------------------------------- W6
print("\n" + "=" * 74)
print("W6  中途打断（峰值前强行 _veh_stop）→ 数据不能丢")
print("=" * 74)
dialog._on_vehicle_picked(cmb.findData(a_name))
qa.pump(app, 2.4)
print(f"   起点已回到 A：{field_texts(dialog)}")
cmb.showPopup()
qa.pump(app, 0.45)
idx = cmb.findData(b_name)
rect = cmb.view().visualRect(cmb.model().index(idx, 0))
QTest.mouseClick(cmb.view().viewport(), Qt.MouseButton.LeftButton,
                 Qt.KeyboardModifier.NoModifier, rect.center())
# 等 200ms（远早于峰值 650ms）后强行收场 —— 模拟"立刻点开下拉 / 关面板"
qa.pump(app, 0.20)
step_now = dialog._veh_step
pend_now = dialog._veh_pending is not None
print(f"   打断时 step={step_now}（峰值 {us._VEH_PEAK_STEP}）"
      f"  pending={'有' if pend_now else '无'}")
dialog._veh_stop()
qa.pump(app, 0.4)
check("W6 峰值前打断 → 数据仍然落盘",
      customization.active_profile() == (b_cells, b_temps)
      and field_texts(dialog) == new_texts,
      f"{customization.active_profile()} / {field_texts(dialog)}")
check("W6b 打断后 effect 已拆、pending 已清",
      dialog._veh_overlay is None and dialog._veh_pending is None,
      f"overlay={dialog._veh_overlay} pending={dialog._veh_pending}")

# ---------------------------------------------------------------- W7
print("\n" + "=" * 74)
print("W7  连点合并：淡入中来第二条请求 → 只换 pending，不重开")
print("=" * 74)
dialog._on_vehicle_picked(cmb.findData(a_name))
qa.pump(app, 2.4)
cmb.showPopup()
qa.pump(app, 0.45)
idx = cmb.findData(b_name)
rect = cmb.view().visualRect(cmb.model().index(idx, 0))
QTest.mouseClick(cmb.view().viewport(), Qt.MouseButton.LeftButton,
                 Qt.KeyboardModifier.NoModifier, rect.center())
qa.pump(app, 0.15)
overlay_before = dialog._veh_overlay
step_before = dialog._veh_step
# 淡入中来第二条（直接调 _veh_start，模拟"改模组数"这种非下拉路径）
dialog._veh_start(a_cells, a_temps)
same_overlay = dialog._veh_overlay is overlay_before
check("W7 连点合并：未拆 overlay、未回到 step 0",
      same_overlay and dialog._veh_step >= step_before,
      f"same={same_overlay} step {step_before}→{dialog._veh_step}")
qa.pump(app, 2.4)
# ⚠️ `_veh_start` 只负责**显示**，不负责存盘（存盘是 `_on_vehicle_picked` /
#    `_on_vehicle_modules_changed` 早一步干的）。所以"最后一条是谁"要按
#    **屏幕内容**判，不能按 `active_profile()` 判 —— 第一版按 profile 判，
#    拿到的是上一次点选存下的 B，与合并无关。这里同时把两条都打出来。
check("W7b 合并后屏幕落的是**最后一条**请求（A 的结构）",
      field_texts(dialog) == old_texts,
      f"屏幕={field_texts(dialog)} 期望={old_texts}"
      f"  profile={customization.active_profile()}")

print("\n" + "=" * 74)
print("汇总")
print("=" * 74)
print(f"   {len(OK)} 通过 / {len(BAD)} 失败")
if BAD:
    print(f"   失败项：{BAD}")

# 清理测试车
for n in (a_name, b_name):
    try:
        customization.delete_vehicle(n)
    except Exception as exc:                       # noqa: BLE001
        print(f"   删除 {n} 失败（忽略）：{exc}")
customization.select_vehicle(orig)
print(f"\n还原 {customization.current_vehicle()!r}")
g.close()
os._exit(0)