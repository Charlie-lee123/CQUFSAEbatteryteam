"""R112：证明「电压行数 / 温度行数」这一行在**模糊峰值随数据一起切换**。

用户第 25 次报障原话（决定性）：
    「电压行数和温度行数那一行也是要在切换数据的时候才显现，跟随数据同时切换」

被测链路（真实点选车号下拉 → 逐帧读控件属性，不抓图）：
    车号转场 1.5s：`_sync_vehicle_rows_impl()` → `_veh_start()` →
    QTimer 30 档 → `_veh_blur_tick()` 在 step==`_VEH_PEAK_STEP`(13, r=24)
    调 `_veh_flush_pending()` 落逐模组数据。修好后，「电压/温度行数」两个
    `ChevronComboBox` 的 `currentData()` 与 `_rows_hint_row` 整行显隐也必须
    在这一拍才变；淡入段（pending 非空、半径 <24）必须仍是旧车的值。

⛔ 反向假设（本探针要证伪的旧行为）：`_sync_row_hint_widgets()` 挂在
   `_sync_vehicle_rows_impl()` 开头 → 点选瞬间（半径还是 0 的第 0 帧）
   行数框就变成新值，比数据早 650ms —— 用户看到「行数先跳、数据后换」。

沿用 R110 / R108 的起手、事件泵、真实点选与清理方式。

判据（18 条，全部 PASS/FAIL + 关键数值，退出码 0/1）：
  P1~P3   前提：三台车行数不同且已落盘；下拉含这些值；起点显示 A
  M1~M8   真实点选 A→B：淡入段旧值 / 峰值帧一次切成 B / 淡出段保持 B /
          与逐模组数据同帧切换 / 半径序列定位峰值（不按 wall-clock）
  I1~I3   峰值前 `_veh_stop()`：行数框补落成 B（与逐模组数据一起）
  C1~C4   连点合并：淡入中改切 C，行数框不提前变 B/C，只在峰值变 C

⛔ 只读产品代码；结束时删三台测试车、还原原 current。
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit

import customization
import devtools._qa_anim_verdict as qa
import ui_settings as us

OK, BAD = [], []


def check(tag: str, cond: bool, detail: str = "") -> None:
    (OK if cond else BAD).append(tag)
    print(f"   {'PASS' if cond else 'FAIL'}  {tag}" + (f"   [{detail}]" if detail else ""))


def expect_texts(cells, temps) -> list[str]:
    """按 `field_texts` 的口径展开成交错文字：`cells0,temps0,cells1,temps1,…`。"""
    out = []
    for i in range(min(len(cells), len(temps))):
        out.append(str(int(cells[i])))
        out.append(str(int(temps[i])))
    return out


# ---------------------------------------------------------------- 起手
app, window, ctx = qa._boot_single()
window._open_settings()
qa.pump(app, 2.6)
dialog = window._settings_dialog
for _ in range(80):
    if not getattr(getattr(window, "_settings_geom_tween", None), "running", False):
        break
    qa.pump(app, 0.1)
# 面板可能被摆到屏幕外；R108/R110 的老坑：不在屏幕内点选会落空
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
orig = customization.current_vehicle()

# ------------------------------------------------------------ 三台测试车
# ⛔ 坑 1：`customization._CELL_RANGE=(0,32)` / `_ROWS_RANGE=(0,32)`，
#    写 33 会被静默夹成 32 —— 全部取值留在 1..32。
# ⛔ 坑 2：三台车模组数必须不同，否则 `_sync_vehicle_rows_impl` 走
#    "结构没变"分支、根本不调 `_veh_start`，没有转场可测。
# ⛔ 坑 3：`save_vehicle` 的第 4/5 个参数就是这台车的行数，别再另存一遍。
TAG = "R112"
a_name, b_name, c_name = f"{TAG}A-2026", f"{TAG}B-2026", f"{TAG}C-2026"
a_cells, a_temps = [11, 22, 31], [4, 5, 6]                       # 3 模组
b_cells, b_temps = [30, 29, 28, 27, 26], [17, 18, 19, 20, 21]     # 5 模组
c_cells, c_temps = [13, 14, 15, 16, 17, 18], [7, 8, 9, 10, 11, 12]  # 6 模组
a_rows, b_rows, c_rows = (2, 3), (5, 6), (8, 9)
for name, cells, temps, rows in (
    (a_name, a_cells, a_temps, a_rows),
    (b_name, b_cells, b_temps, b_rows),
    (c_name, c_cells, c_temps, c_rows),
):
    customization.save_vehicle(name, cells, temps, rows[0], rows[1])
a_texts = expect_texts(a_cells, a_temps)
b_texts = expect_texts(b_cells, b_temps)
c_texts = expect_texts(c_cells, c_temps)

customization.select_vehicle(a_name)
# ⛔ 坑 4：`save_vehicle()` / `select_vehicle()` 之后必须同步面板，
#    否则 `cmb.findData()` 返回 -1，点击落空、动画从未触发。
dialog._sync_vehicle_rows()
qa.pump(app, 2.4)

volt = dialog._custom_widgets["volt_rows"]
temp = dialog._custom_widgets["temp_rows"]
rh = dialog._rows_hint_row


def hint() -> tuple[int, int]:
    """行数框当前值（注释明确要求走 currentData，不是 currentText）。"""
    return (volt.currentData(), temp.currentData())


def field_texts() -> list[str]:
    out = []
    for _label, field in dialog._module_rows:
        for box in field.findChildren(QLineEdit):
            if box.objectName() == "countEdit":
                out.append(box.text())
    return out


def snap(t0: float) -> dict:
    """一帧的真相：step / 半径 / pending / 行数框 / 整行显隐 / 逐模组数据。"""
    pair = getattr(dialog, "_veh_overlay", None)
    r = None
    if pair and len(pair) == 2:
        try:
            r = float(pair[1].blurRadius())
        except RuntimeError:
            pass
    return {
        "t": (time.perf_counter() - t0) * 1000.0,
        "step": int(getattr(dialog, "_veh_step", -1)),
        "r": r,
        "pend": getattr(dialog, "_veh_pending", None) is not None,
        "hint": hint(),
        "vis": bool(rh.isVisible()) if rh is not None else False,
        "texts": field_texts(),
    }


def collect(t0: float, seconds: float = 2.2) -> list[dict]:
    out = []
    while (time.perf_counter() - t0) < seconds:
        out.append(snap(t0))            # 先取再 pump：首帧即点击后状态
        app.processEvents()
        # 不 sleep 会飙到 10 万+ 样本/2.2s：findChildren 吃满 CPU、日志爆量。
        # 0.5ms 仍有 ~11 个样本/档（档距 50ms），足够定位峰值。
        time.sleep(0.0005)
    return out


def swap_index(samples: list[dict]) -> int | None:
    """峰值帧 = `_veh_pending` 由「有」变「无」的那一个样本。

    ⛔⛔ 绝不用 wall-clock 定峰值：BitBlt/逐帧 processEvents 会把 50ms 档距
    挤成 60~90ms，R109 就是栽在这。pending + 半径序列才是可靠锚点。
    """
    prev = None
    for i, s in enumerate(samples):
        if prev and not s["pend"]:
            return i
        prev = s["pend"]
    return None


def click_vehicle(name: str) -> None:
    """真实点开车号下拉 → 点目标条目（R110/R108 的同款手法）。"""
    cmb.showPopup()
    qa.pump(app, 0.45)
    idx = cmb.findData(name)
    assert idx >= 0, f"下拉里找不到 {name}（findData={idx}）"
    rect = cmb.view().visualRect(cmb.model().index(idx, 0))
    QTest.mouseClick(cmb.view().viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, rect.center())


def settle_to(name: str) -> None:
    """以程序化点选回到某台车并等动画跑完（各段起点）。"""
    dialog._on_vehicle_picked(cmb.findData(name))
    qa.pump(app, 2.4)


print("=" * 74)
print("0. 环境 / 前提")
print("=" * 74)
print(f"   峰值档 = step {us._VEH_PEAK_STEP}"
      f"（{us._VEH_PEAK_STEP * us._VEH_BLUR_STEP_MS}ms, r=24）"
      f"  总档数={us._VEH_BLUR_STEPS}")
print(f"   A={a_name} 模组={len(a_cells)} 行数={a_rows} 文本={a_texts}")
print(f"   B={b_name} 模组={len(b_cells)} 行数={b_rows} 文本={b_texts}")
print(f"   C={c_name} 模组={len(c_cells)} 行数={c_rows} 文本={c_texts}")

check("P1 三台车的行数确实按设定落盘",
      (customization.active_row_hints() == a_rows
       and customization.current_vehicle() == a_name),
      f"current={customization.current_vehicle()} hints={customization.active_row_hints()}")
check("P2 行数下拉含 A/B/C 全部行数项",
      all(volt.findData(v) >= 0 and temp.findData(v) >= 0
          for rows in (a_rows, b_rows, c_rows) for v in rows),
      f"volt.count={volt.count()} temp.count={temp.count()}")
check("P3 起点行数框 = A 且整行可见",
      hint() == a_rows and (rh is not None and rh.isVisible()),
      f"hint={hint()} vis={rh.isVisible() if rh else None}")


# --------------------------------------------------------------- 主转场
print("\n" + "=" * 74)
print("M1~M8  真实点选 A→B：淡入旧值 / 峰值一次切成 B / 与数据同帧")
print("=" * 74)
click_vehicle(b_name)
t0 = time.perf_counter()
m = collect(t0)
si = swap_index(m)
check("M1 抓到 pending 有→无的峰值帧", si is not None,
      f"si={si} 样本数={len(m)}")
if si is not None:
    pre, post = m[:si], m[si:]

    fade = [s for s in pre if s["pend"] and s["r"] is not None and s["r"] < 24.0]
    check("M2 淡入段（pending 非空、半径<24）行数框始终是 A",
          bool(fade) and all(s["hint"] == a_rows for s in fade),
          f"{len(fade)} 帧，首={fade[0]['hint'] if fade else '?'} "
          f"末={fade[-1]['hint'] if fade else '?'}")
    check("M3 淡入段整行一直可见（不提前隐藏/闪烁）",
          bool(pre) and all(s["vis"] for s in pre),
          f"{sum(1 for s in pre if s['vis'])}/{len(pre)} 帧可见")
    rs = [s["r"] for s in m if s["r"] is not None]
    check("M4 峰值帧半径 ≥20（用半径序列定位，非墙钟）",
          bool(rs) and max(rs) >= 20.0 and m[si]["r"] is not None
          and m[si]["r"] >= 20.0,
          f"max_r={max(rs) if rs else '?'} swap_r={m[si]['r']} "
          f"swap_step={m[si]['step']}")
    check("M5 峰值帧行数框一次切成 B",
          m[si]["hint"] == b_rows,
          f"swap hint={m[si]['hint']} 期望={b_rows}")
    check("M6 淡出段行数框保持 B（无二次变化）",
          bool(post) and all(s["hint"] == b_rows for s in post),
          f"{len(post)} 帧，末={post[-1]['hint'] if post else '?'}")
    hs = [s["hint"] for s in m]
    trans = [i for i in range(1, len(hs)) if hs[i] != hs[i - 1]]
    check("M7 行数框全程只变一次，且就在峰值帧",
          hs[0] == a_rows and len(trans) == 1 and trans[0] == si,
          f"首={hs[0]} 变化帧={trans} swap={si}")
    ts = [s["texts"] for s in m]
    ttrans = [i for i in range(1, len(ts)) if ts[i] != ts[i - 1]]
    check("M8 逐模组数据与行数框同帧切换（跟随数据同时切换）",
          bool(ttrans) and len(ttrans) == 1 and ttrans[0] == si
          and m[si]["texts"] == b_texts,
          f"数据变化帧={ttrans} swap={si} 峰值数据={m[si]['texts']}")
else:
    for tag in ("M2 淡入段行数框始终是 A", "M3 淡入段整行一直可见",
                "M4 峰值帧半径 ≥20", "M5 峰值帧行数框一次切成 B",
                "M6 淡出段行数框保持 B", "M7 行数框只变一次且在峰值帧",
                "M8 行数框与逐模组数据同帧切换"):
        check(tag, False, "没抓到 swap 帧")
    post = []

print("\n   时间线（最多 18 行，按样本序号等距抽样）：")
for s in m[::max(1, len(m) // 18)]:
    print(f"     t={s['t']:6.0f}ms step={s['step']:2d} "
          f"r={format(s['r'], '.2f') if s['r'] is not None else '  - '} "
          f"pend={'Y' if s['pend'] else '.'} "
          f"hint={s['hint']} vis={'Y' if s['vis'] else '.'} "
          f"数据={'A' if s['texts'] == a_texts else ('B' if s['texts'] == b_texts else '??')}")


# --------------------------------------------------------------- 中途打断
print("\n" + "=" * 74)
print("I1~I3  峰值前强行 _veh_stop()：行数框必须补落成 B")
print("=" * 74)
settle_to(a_name)
click_vehicle(b_name)
qa.pump(app, 0.20)                      # 远早于峰值 650ms
before = snap(time.perf_counter())
check("I1 打断时确实在淡入段（pending 非空、step<峰值）",
      before["pend"] and before["step"] < us._VEH_PEAK_STEP,
      f"step={before['step']} r={before['r']} hint={before['hint']}")
dialog._veh_stop()
qa.pump(app, 0.4)
after = snap(time.perf_counter())
check("I2 _veh_stop() 后行数框补落成 B（与逐模组数据一起）",
      after["hint"] == b_rows and after["texts"] == b_texts
      and customization.active_profile() == (b_cells, b_temps),
      f"hint={after['hint']} 数据={after['texts']} "
      f"profile={customization.active_profile()}")
check("I3 打断后 effect 已拆、pending 已清",
      dialog._veh_overlay is None and dialog._veh_pending is None,
      f"overlay={dialog._veh_overlay} pending={dialog._veh_pending}")


# --------------------------------------------------------------- 连点合并
print("\n" + "=" * 74)
print("C1~C4  淡入中改切 C：行数框不提前变 B/C，只在峰值变 C")
print("=" * 74)
settle_to(a_name)
click_vehicle(b_name)
qa.pump(app, 0.15)                      # ~3 档，淡入中
mid = snap(time.perf_counter())
check("C1 第二次请求前 pending=B 且仍在淡入段",
      mid["pend"] and mid["step"] < us._VEH_PEAK_STEP,
      f"step={mid['step']} r={mid['r']} hint={mid['hint']}")
# 程序化点选 C：走真实 `_on_vehicle_picked` 链路，但不开弹层（弹层的
# showPopup 会先 _veh_stop 把 pending 落掉，那就不是"连点合并"了）
dialog._on_vehicle_picked(cmb.findData(c_name))
t0 = time.perf_counter()
c_samples = collect(t0)
si_c = swap_index(c_samples)
check("C2 连点后 pending 被换成 C（中间车 B 未落）",
      dialog._veh_pending is None and c_samples[0]["hint"] == a_rows,
      f"首帧 hint={c_samples[0]['hint']} pending={c_samples[0]['pend']}")
fade_c = [s for s in c_samples
          if s["pend"] and s["r"] is not None and s["r"] < 24.0]
check("C3 连点后淡入段行数框仍是 A（未提前变 B 或 C）",
      bool(fade_c) and all(s["hint"] == a_rows for s in fade_c),
      f"{len(fade_c)} 帧，首={fade_c[0]['hint'] if fade_c else '?'} "
      f"末={fade_c[-1]['hint'] if fade_c else '?'}")
if si_c is not None:
    check("C4 峰值帧行数框落成最后一台车 C，且全程没出现过 B",
          c_samples[si_c]["hint"] == c_rows
          and c_samples[si_c]["texts"] == c_texts
          and all(s["hint"] != b_rows for s in c_samples),
          f"swap hint={c_samples[si_c]['hint']} 期望={c_rows} "
          f"数据={c_samples[si_c]['texts']}")
else:
    check("C4 峰值帧行数框落成最后一台车 C，且全程没出现过 B",
          False, "没抓到第二次 swap 帧")


# ------------------------------------------------------------------- 汇总
print("\n" + "=" * 74)
print("汇总")
print("=" * 74)
print(f"   {len(OK)} 通过 / {len(BAD)} 失败  （共 {len(OK) + len(BAD)} 条断言）")
if BAD:
    print("   失败项：")
    for tag in BAD:
        print(f"     - {tag}")

for n in (a_name, b_name, c_name):
    try:
        customization.delete_vehicle(n)
    except Exception as exc:                       # noqa: BLE001
        print(f"   删除 {n} 失败（忽略）：{exc}")
customization.select_vehicle(orig)
print(f"\n还原 {customization.current_vehicle()!r}")
sys.stdout.flush()
os._exit(0 if not BAD else 1)
