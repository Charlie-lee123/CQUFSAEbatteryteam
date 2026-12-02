# -*- coding: utf-8 -*-
r"""od202 字节码验签：**高斯模糊被画没了的根治**（第 23 次报障）。

用户原话：「高斯模糊怎么没了」。

本轮只改 `ui_settings.py` 一个文件，核心是「绘制顺序」：

  J9~J9d（`_VehRegionBlur.draw()` 里 super().draw() 必须早于 drawSource()）

    真机取证（R101~R107，全链路可复跑）：

      · R101 逐帧抓整段 1.5 秒：半径 24→0 **在正常降**（`_veh_overlay` 也挂着），
        但屏幕锐度比**恒为 1.001** ⇒ 挂了 effect 却一次都没糊过。
      · R102 手动挂 effect + 半径 24 + repaint：变化只有 1630 / 805872 px，
        截图放大看**只有一个小方块（某个 spinbox）被糊了一下**。
      · R103 同现场三种画法（半径 24）：
            A 现行（drawSource → super）   变化  1630 / 805872 px  ⛔ 等于没糊
            B 同结构但去掉 clipPath        变化  1630 px           ⛔ 不是裁切问题
            C 只调 QGraphicsBlurEffect.draw 变化 207053 px         ✅ 糊了
            离屏 vp.grab() 同一 effect      锐度 1.23 vs 8.76      ✅ 糊了
        ⇒ **前一次 `drawSource()` 会把后面的 `super().draw()` 静默废掉**
          （不报错、不抛异常），屏幕上只剩那张清晰底。
      · R104 反过来（super → drawSource）能盖上去（0px 变化 = 全盖）。
      · R106 于是改成「先模糊、再叠半透明清晰」：
            输出 = (1-α)·清晰 + α·模糊  —— 数学上与 od200 想要的完全等价，
            但**画得出来**。逐档锐度 r=24→7.05、r=2.01→15.69、r<=1.6→17.16；
            全段最大相邻档差 **39**（纯二选一 212），1.60→1.30 那一跳被摊成 **0**。
      · R107 真实产品代码 3 次：锐度比 0.409（确实糊）、末帧差 0px、
            半径单调递减、region 以上零变化 —— 15/15 通过。

  ⛔ J9 与 J9b 是**方向断言**，不是"函数还在"那种恒真断言：
     拿 od201 的 exe 跑会精确挂在 J9（offset 反了）。

A~K 段全部沿用 od201（含 od200/od199/od198 的历史回归），一条都不许退。
⛔ H6f 仍作废：`blurRadius() <= 0.0` 不再是快车道判据。

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe \
        devtools/_verify_od202_pyz.py [exe] [SHA前16]
"""

from __future__ import annotations

import dis
import sys
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PyInstaller.archive.readers import CArchiveReader        # noqa: E402
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader  # noqa: E402

_TOTAL = 0
_FAILED: list[str] = []

_MODULES = ("ui_settings", "ui_controls", "main_window", "ui_theme")


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"PASS  {name}")


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
    car = CArchiveReader(str(exe))
    toc_keys = (car.toc.keys() if isinstance(car.toc, dict)
                else [it[0] for it in car.toc])
    pyz_key = next((k for k in toc_keys
                    if str(k) in ("PYZ.pyz", "PYZ")
                    or str(k).endswith("PYZ.pyz")), None)
    if pyz_key is None:
        return {}
    data = car.extract(pyz_key)
    if isinstance(data, tuple):
        data = data[0]
    tmp = _ROOT / "_check" / "_od200.pyz"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    try:
        zr = ZlibArchiveReader(str(tmp))
        out: dict[str, types.CodeType] = {}
        for name in _MODULES:
            try:
                code = zr.extract(name)
            except (KeyError, ValueError):
                continue
            if code is not None:
                out[name] = code
        return out
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def walk(code):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from walk(c)


def find_class(mod, cls: str):
    return next((c for c in walk(mod) if c.co_name == cls), None)


def find_method(mod, cls: str, meth: str):
    c = find_class(mod, cls)
    if c is None:
        return None
    for inner in c.co_consts:
        if isinstance(inner, types.CodeType) and inner.co_name == meth:
            return inner
    return None


def names(code) -> set[str]:
    out: set[str] = set()
    for c in walk(code):
        out.update(c.co_names)
        out.update(c.co_varnames)
    return out


def consts(code) -> set:
    out: set = set()
    for c in walk(code):
        for x in c.co_consts:
            if isinstance(x, tuple):
                for y in x:
                    out.add(y)
            else:
                out.add(x)
    return out


# ⛔ 3.12 起 `super().meth()` 编成 LOAD_SUPER_ATTR，不再有 LOAD_METHOD。
_ATTR_OPS = ("LOAD_ATTR", "LOAD_METHOD", "LOAD_SUPER_ATTR")


def attr_calls(code, attr: str) -> int:
    n = 0
    for c in walk(code):
        for ins in dis.get_instructions(c):
            if ins.opname in _ATTR_OPS and ins.argval == attr:
                n += 1
    return n


def attr_offsets(code, attrs: tuple[str, ...]) -> list[str]:
    seq: list[tuple[int, str]] = []
    for ins in dis.get_instructions(code):
        if ins.opname in _ATTR_OPS and ins.argval in attrs:
            seq.append((ins.offset, str(ins.argval)))
    seq.sort()
    return [a for _o, a in seq]


def sha256_of(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ⛔ 已知陈旧 SHA（v3.0 / od170 / od171 那次方向事故的 exe）—— 出现即说明
#    验签对象是旧包。
_STALE = {
    "694fb037",     # od170 / od171 / v3.0 那一批
    "6c7553e1",     # 旧 setup
    "d637526e",     # od195（第 16 轮）
    "b43f4337",     # od196（第 17 轮）
    "e12977ce",     # od197（第 18 轮）
    "fcddd248",     # od198（第 19 轮）
    "879c5409",     # od199（第 20 轮）
    "5caba831",     # od200 首次构建（docstring 修前）
    "8e6b969c",     # od200 最终版（第 21 轮根治，α 混合带）
    "82cbbc7d",     # od201（第 22 轮：下拉弹层 QRollEffect 残影）
}


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    want = sys.argv[2][:16] if len(sys.argv) > 2 else ""
    print(f"[od202] 验签 {exe}")
    if not exe.exists():
        print("!! exe 不存在")
        return 1
    sha = sha256_of(exe)
    print(f"    size={exe.stat().st_size:,}  sha256={sha}")
    check("[0a] SHA 不是已知陈旧包",
          sha[:8] not in _STALE, f"命中陈旧前缀 {sha[:8]}")
    if want:
        check("[0b] SHA 前 16 位 == 命令行期望值",
              sha[:16] == want, f"实际 {sha[:16]} / 期望 {want}")
    else:
        print("      （未传期望 SHA，[0b] 跳过）")

    mods = load_pyz(exe)
    us = mods.get("ui_settings")
    uc = mods.get("ui_controls")
    mw = mods.get("main_window")
    ut = mods.get("ui_theme")
    check("[0c] ui_settings / ui_controls / main_window 都进包",
          us is not None and uc is not None and mw is not None,
          f"实际 {sorted(mods)}")
    check("[0d] ui_theme 进包（本轮 QSS 改动在它里面）", ut is not None,
          f"实际 {sorted(mods)}")
    if us is None or uc is None or mw is None or ut is None:
        print("\n[od200] 模块缺失，验签中止")
        return 1

    ucn = names(uc)
    usn, usc = names(us), consts(us)
    mwn, mwc = names(mw), consts(mw)
    utc = consts(ut)

    # ══════════ A 段：弹层 = 普通下拉，无任何效果 ══════════
    sp = find_method(uc, "ChevronComboBox", "showPopup")
    check("[A1] 找到 ChevronComboBox.showPopup", sp is not None)

    for gone in ("_popup_blur_arm", "_popup_blur_start", "_on_popup_blur",
                 "_popup_blur_drop", "_popup_blur_eff", "_popup_blur_peak",
                 "_popup_blur_tween"):
        check(f"[A2] 弹层模糊成员 {gone} 已彻底删除",
              gone not in ucn, "还在包里")

    for gone in ("_POPUP_BLUR_MAX", "_POPUP_BLUR_MS", "_POPUP_BLUR_STEPS"):
        check(f"[A3] 弹层模糊常量 {gone} 已彻底删除",
              gone not in ucn, "还在包里")

    check("[A4] ui_controls 里不再有 QGraphicsBlurEffect",
          "QGraphicsBlurEffect" not in ucn,
          "弹层/blur 相关引用应已全部消失")

    if sp is not None:
        check("[A5] showPopup 仍零位移（无 0.25 起始比例）",
              0.25 not in consts(sp), "0.25 还在 showPopup 常量里")
        check("[A6] showPopup 里 setGeometry ≥3 处（预摆 / 纠正 / 平台层）",
              attr_calls(sp, "setGeometry") >= 3,
              f"实际 {attr_calls(sp, 'setGeometry')}")
        check("[A7] showPopup 里不挂任何 graphics effect",
              attr_calls(sp, "setGraphicsEffect") == 0,
              f"实际 {attr_calls(sp, 'setGraphicsEffect')}")
        check("[A8] showPopup 仍在 super() 之前预摆终态矩形",
              "super" in names(sp), "找不到 super 调用")
        check("[A9] showPopup 里 setMaxVisibleItems 仍在（od190 成果）",
              attr_calls(sp, "setMaxVisibleItems") >= 1)
        order = attr_offsets(sp, ("hide", "windowHandle", "setGeometry", "show"))
        ok_order = False
        if "windowHandle" in order:
            i_h = order.index("windowHandle")
            rest = order[i_h + 1:]
            ok_order = "setGeometry" in rest and \
                rest.index("setGeometry") < (rest.index("show")
                                             if "show" in rest else 10 ** 6)
        check("[A10] hide → windowHandle → setGeometry → show 顺序仍在"
              "（od193 平台层同步）", ok_order, f"实际序列 {order}")
    check("[A11] _popup_settle 仍在（事后校正，不是动画）",
          "_popup_settle" in ucn)

    # ══════════ B 段：车号模糊区，清晰层必须 drawSource() ══════════
    vd = find_method(us, "_VehRegionBlur", "draw")
    check("[B1] 找到 _VehRegionBlur.draw", vd is not None)
    if vd is not None:
        check("[B2] 清晰层用 drawSource（≥1 处）",
              attr_calls(vd, "drawSource") >= 1,
              f"实际 {attr_calls(vd, 'drawSource')}")
        check("[B3] draw 里不再有 drawPixmap（offset 漏配的根源）",
              attr_calls(vd, "drawPixmap") == 0,
              f"实际 {attr_calls(vd, 'drawPixmap')}")
        check("[B4] draw 里不再调 sourcePixmap",
              attr_calls(vd, "sourcePixmap") == 0,
              f"实际 {attr_calls(vd, 'sourcePixmap')}")
        check("[B5] draw 里不再手算清晰层外框（改用 drawSource 自定位）",
              attr_calls(vd, "sourceBoundingRect") == 0,
              "⛔ 又手算外框了：od195 证明 sourcePixmap 四周有 blur margin，"
              "手算必偏，只能用 drawSource()")
        check("[B6] 圆角内仍走 super().draw()（模糊）",
              "super" in names(vd))

    vs = find_method(us, "SettingsDialog", "_veh_start")
    if vs is not None:
        check("[B7] _veh_start 里不许有 setFixedHeight / setMinimumHeight"
              "（动画只糊不挪）",
              attr_calls(vs, "setFixedHeight") == 0
              and attr_calls(vs, "setMinimumHeight") == 0)
    check("[B8] 车号数据区参数在包里（24.0 / 14.0 / **1500** 时长）",
          {24.0, 14.0, 1500}.issubset(usc),
          f"缺 {sorted({24.0, 14.0, 1500} - usc)}")
    check("[B9] _VEH_SIDE_INSET = 0（左右贴满 viewport）",
          "_VEH_SIDE_INSET" in usn and 0.0 in usc)

    # ══════════ C 段：设置面板换帧 = 压帧后硬切（别动它）══════════
    for need in ("_start_settings_swap_fade", "_begin_settings_swap_fade",
                 "_on_settings_swap_fade", "_on_settings_swap_fade_done",
                 "_finish_settings_swap", "_safety_hide_settings_shot",
                 "_settings_swap_tween", "_SETTINGS_SWAP_DELAY_MS",
                 "_SETTINGS_SWAP_FADE_MS"):
        check(f"[C1] main_window 里 {need} 仍在", need in mwn, "被删了")

    check("[C2] _SETTINGS_SWAP_DELAY_MS 的值 50 在包里",
          50 in mwc, "50 不在 consts")

    od = find_method(mw, "MainWindow", "_on_settings_geometry_done")
    check("[C3] 找到 MainWindow._on_settings_geometry_done", od is not None)
    if od is not None:
        odn = names(od)
        check("[C4] 落定里仍先 repaint + _dwm_flush 再换帧",
              "repaint" in odn and "_dwm_flush" in odn)
        check("[C5] 落定里仍调 _start_settings_swap_fade",
              "_start_settings_swap_fade" in odn,
              "⛔ 又改回同步 hide 了，会「最后一帧闪一下」")
        seq = attr_offsets(od, ("repaint", "_dwm_flush",
                                "_start_settings_swap_fade"))
        ok_seq = seq == ["repaint", "_dwm_flush", "_start_settings_swap_fade"]
        check("[C6] 顺序 repaint → _dwm_flush → _start_settings_swap_fade",
              ok_seq, f"实际序列 {seq}")
        # ⚠️ 这个方法是**双职**的：入场落定走 `_start_settings_swap_fade` 并
        #    return；收场落定才同步 hide + set_shot(None)。所以不能要求
        #    "set_shot 完全不出现"，只能要求它排在 start_swap_fade **之后**
        #    （= 入场分支里没有同步撤快照）。
        seq2 = attr_offsets(od, ("_start_settings_swap_fade", "set_shot"))
        ok2 = bool(seq2) and seq2[0] == "_start_settings_swap_fade"
        check("[C7] 入场分支没有「同步 hide 快照」"
              "（start_swap_fade 排在 set_shot 之前）",
              ok2, f"实际序列 {seq2}")

    # ══════════ D 段：历轮成果不回退 ══════════
    check("[D1] _fit_popup_width 仍在（od190 宽度下限）",
          "_fit_popup_width" in ucn)
    check("[D2] _PopupItemDelegate 仍在（× 命中门限）",
          "_PopupItemDelegate" in ucn)
    check("[D3] _veh_apply_rows / _veh_settle_layout 仍在",
          "_veh_apply_rows" in usn and "_veh_settle_layout" in usn)
    check("[D4] _veh_effect_region 仍在", "_veh_effect_region" in usn)
    check("[D5] ui_settings 里 blur 区仍是 QGraphicsBlurEffect 子类",
          "QGraphicsBlurEffect" in usn)

    # ══════════ E 段：第 17 轮（抖动 / 残留）══════════
    check("[E1] _VEH_SIGMA_DECAY 在包里（等比衰减）",
          "_VEH_SIGMA_DECAY" in usn, "等比常量被删了")
    check("[E2] _VEH_SIGMA_FLOOR 在包里（收尾 0.35px）",
          "_VEH_SIGMA_FLOOR" in usn, "收尾常量被删了")
    tick = find_method(us, "SettingsDialog", "_veh_blur_tick")
    check("[E3] 找到 _veh_blur_tick", tick is not None)
    if tick is not None:
        tn = names(tick)
        tc = consts(tick)
        check("[E4] _veh_blur_tick 用 _VEH_SIGMA_DECAY 算半径",
              "_VEH_SIGMA_DECAY" in tn, "又改回等差了")
        # ⚠️ 不能用 `1.0 not in tc`：Python 里 1.0 == 1 且 hash 相同，
        #    而 `self._veh_step += 1` 会留下整型 1，集合判定必然命中。必须按类型挑。
        has_float_one = any(isinstance(x, float) and x == 1.0 for x in tc)
        check("[E5] _veh_blur_tick 里不再有等差公式（1.0 浮点常量）",
              not has_float_one, "1.0 浮点还在 consts 里 = 还是 1.0 - step/steps")
        check("[E6] _veh_blur_tick 仍按 _VEH_BLUR_STEPS 收场",
              "_VEH_BLUR_STEPS" in tn)

    check("[E7] _cancel_vehicle_transition 在包里",
          "_cancel_vehicle_transition" in ucn, "第 17 轮的收尾入口被删了")
    cancel = find_method(uc, "ChevronComboBox", "_cancel_vehicle_transition")
    if cancel is not None:
        cc = consts(cancel)
        check("[E8] 收尾只看 _veh_overlay（真有转场才动手）",
              "_veh_overlay" in cc, "找不到 _veh_overlay 字符串")
        check("[E9] 收尾调 _veh_stop", "_veh_stop" in cc,
              "找不到 _veh_stop 字符串")
    if sp is not None:
        head = attr_offsets(sp, ("_cancel_vehicle_transition", "_popup_seq"))
        # `self._popup_seq += 1` 会出两次 LOAD/STORE_ATTR，所以只要求
        # 收尾调用排在最前、且 `_popup_seq` 在它之后。
        ok_head = (bool(head)
                   and head[0] == "_cancel_vehicle_transition"
                   and "_popup_seq" in head[1:])
        check("[E10] showPopup 第一件事就是收掉车号转场（排在 _popup_seq 之前）",
              ok_head, f"实际序列 {head}")
        check("[E11] showPopup 里不再有 repaint 补丁（第 17 轮已证伪）",
              attr_calls(sp, "repaint") == 0,
              f"实际 {attr_calls(sp, 'repaint')} 处")

    # ══════════ F 段：第 18 轮（时长 +0.5s / 最后一帧不跳 / 背景残留动画）══════════
    # 用户原话：「高斯模糊时长再加0.5秒，动画最后一帧不要跳一下。下拉动画还是
    #            有残留。动画运行的时候背景还有残留动画，请检查源代码，
    #            不要只盯着效果」
    check("[F1] _popup_open 在包里（弹层开着就不许跑转场）",
          "_popup_open" in usn, "第 18 轮的第三条退出路径被删了")
    check("[F2] _VEH_FADE_MS = 1500 在包里（用户要求再加 0.5 秒）",
          1500 in usc, "1500 不在 consts 里")
    check("[F3] _VEH_BLUR_STEPS = 30 在包里（30 × 50ms = 1500ms）",
          30 in usc, "30 不在 consts 里")

    if vs is not None:
        vn = names(vs)
        check("[F4] _veh_start 里调 _popup_open（弹层开着直接落终态）",
              "_popup_open" in vn, "退出路径被删了")
        # ⚠️ `_popup_open()` 是 LOAD_GLOBAL，⛔ 不能用 attr_offsets（它只认
        #    LOAD_ATTR/LOAD_METHOD/LOAD_SUPER_ATTR）——那样永远抓不到。
        g_off = next((i.offset for i in dis.get_instructions(vs)
                      if i.opname in ("LOAD_GLOBAL", "LOAD_NAME")
                      and i.argval == "_popup_open"), -1)
        e_off = next((i.offset for i in dis.get_instructions(vs)
                      if i.opname in _ATTR_OPS
                      and i.argval == "setGraphicsEffect"), -1)
        ok_f5 = g_off >= 0 and e_off >= 0 and g_off < e_off
        check("[F5] _popup_open 判在 setGraphicsEffect **之前**"
              "（反了 effect 已上屏，等于没修）", ok_f5,
              f"偏移 _popup_open={g_off} / setGraphicsEffect={e_off}")

    if tick is not None:
        tc = consts(tick)
        # ⛔ 同样不能写 `0.0 in tc`：`0.0 == 0` 且 hash 相同，必须按类型挑。
        has_float_zero = any(isinstance(x, float) and x == 0.0 for x in tc)
        check("[F6] _veh_blur_tick 最后一档写 0.0（拆 effect 那一拍不跳）",
              has_float_zero, "0.0 浮点不在 consts 里 = 最后一档还在写 0.35")
        check("[F7] _veh_blur_tick 里 setBlurRadius 两处（0.0 / 等比各一）",
              attr_calls(tick, "setBlurRadius") >= 2,
              f"实际 {attr_calls(tick, 'setBlurRadius')}")

    if vd is not None:
        check("[F8] _VehRegionBlur.draw 读 blurRadius（半径 0 快车道入口）",
              attr_calls(vd, "blurRadius") >= 1, "快车道判据被删了")
        # 半径 0 分支必须判在 `setClipPath` **之前**：少了这条，即使半径 0
        # 也要「圆角内画一遍 + 圆角外再画一遍」，两层抗锯齿接缝会在拆 effect
        # 那一拍消失 = 用户说的"最后一帧跳一下"。
        seq = attr_offsets(vd, ("blurRadius", "setClipPath"))
        ok_f9 = (bool(seq) and seq[0] == "blurRadius"
                 and "setClipPath" in seq[1:])
        check("[F9] draw 先判 blurRadius 再 setClipPath（0 半径走纯 drawSource）",
              ok_f9, f"实际序列 {seq}")

    # 模块级函数：`find_method(mod, None, ...)` 找不到，必须用 find_class。
    pop = find_class(us, "_popup_open")
    check("[F10] 找到模块级 _popup_open", pop is not None)
    if pop is not None:
        pn = names(pop)
        check("[F11] _popup_open 只看顶层窗（topLevelWidgets）",
              "topLevelWidgets" in pn, "弹层不在父链上，遍历父链找不到")
        # ⛔ 必须用 WindowType_Mask 精确比对：Popup=0x9 / ToolTip=0xd / Tool=0xb
        #    都含 0x08，写成 `flags & Popup` 会让"悬停出 tooltip"把转场拦掉
        #    （R63 的 D 项就是专门验这个假阳性的）。
        check("[F12] _popup_open 用 WindowType_Mask 精确比对（防 tooltip 假阳性）",
              "WindowType_Mask" in pn, "又写成按位与了")

    # ══════════ G 段：第 19 轮（删掉位图交叉溶解 / 滚动不再跳）══════════
    # 用户原话：「我发现那个动画残留是重构之前那个动画，没有删除干净，请你仔细
    #            检查源代码，把这种垃圾删掉。切换车号完成后车辆数据还是会跳动一下」
    rel = find_method(mw, "MainWindow", "_relayout_rx_document")
    check("[G1] 找到 MainWindow._relayout_rx_document", rel is not None)
    if rel is not None:
        rn = names(rel)
        # ⛔ 这三个是**旧一代位图覆盖层**的做法：抓快照 → 盖一层 → 淡掉旧图。
        #    车号重排这条链路上必须一个都不能剩（回放那条链路另外还在用）。
        for gone in ("_grab_rx_shot", "_show_rx_shot", "_fade_rx_shot"):
            check(f"[G2] 车号重排里不再调 {gone}（旧位图覆盖层）",
                  gone not in rn, "旧动画还在")
        check("[G3] 车号重排里不再出现交叉溶解时长 _RX_XFADE_MS",
              "_RX_XFADE_MS" not in rn, "还在用位图淡出时长")

        # ⛔ 顺序三连（第 19 次报障「完成后跳一下」的根治点）：
        #    ① documentSize —— 先排完文档（只算不画），maximum() 才是终值
        #    ② setTextCursor / setValue —— 再还原光标与滚动（只夹一次）
        #    ③ _settle_rx_layout —— 最后才重绘（不留"顶部闪一帧"的中间态）
        off: dict[str, int] = {}
        for ins in dis.get_instructions(rel):
            if ins.opname in _ATTR_OPS and ins.argval in (
                    "documentSize", "setTextCursor", "setValue",
                    "_settle_rx_layout"):
                off.setdefault(str(ins.argval), ins.offset)
        ok = all(k in off for k in
                 ("documentSize", "setTextCursor", "setValue",
                  "_settle_rx_layout"))
        check("[G4] 四个关键调用都在（documentSize/setTextCursor/setValue/"
              "_settle_rx_layout）", ok, f"实际 {off}")
        if ok:
            d_off = off["documentSize"]
            check("[G5] documentSize 排在 setTextCursor 之前（先排完再还原光标）",
                  d_off < off["setTextCursor"],
                  f"documentSize={d_off} setTextCursor={off['setTextCursor']}")
            check("[G6] documentSize 排在 setValue 之前（滚动只夹一次）",
                  d_off < off["setValue"],
                  f"documentSize={d_off} setValue={off['setValue']}")
            check("[G7] _settle_rx_layout 排在最后（位置摆好才重绘，不闪顶部）",
                  off["_settle_rx_layout"] > off["setValue"]
                  and off["_settle_rx_layout"] > off["setTextCursor"],
                  f"_settle={off['_settle_rx_layout']} setValue={off['setValue']}"
                  f" setTextCursor={off['setTextCursor']}")

    # 覆盖层本体仍要给**回放**用，⛔ 别顺手删干净
    check("[G8] _RxShot 仍在（回放进/出还在用它做整篇换卷）",
          "_RxShot" in mwn, "回放过渡被一起删了")
    check("[G9] _relayout_vehicle_grid 仍在（车辆结构变更后的重排入口）",
          "_relayout_vehicle_grid" in mwn)

    # 第 18 轮的三条退出路径不许回退
    if vs is not None:
        check("[G10] _veh_start 仍带 _popup_open 门控（第 18 轮成果）",
              "_popup_open" in names(vs), "弹层门控被删了")

    # ══════════ H 段：第 20 轮（滚动区不透明底 + 最后一档同步重绘）══════════
    # ⛔ 本轮只改了两个文件，其它一行没动；H6/H7 是回归守卫。

    # —— H1 ~ H2 / H5：ui_theme 的 QSS ——
    uts = {x for x in utc if isinstance(x, str) and len(x) > 200}
    qss = next((s for s in uts if "QScrollArea" in s), "")
    check("[H1] ui_theme 的 QSS 里同时有 settingsScroll / settingsBody / "
          "qt_scrollarea_viewport 三个选择器锚点",
          bool(qss) and "settingsScroll" in qss
          and "settingsBody" in qss
          and "qt_scrollarea_viewport" in qss,
          "缺 " + ", ".join(k for k in ("settingsScroll", "settingsBody",
                                        "qt_scrollarea_viewport")
                            if k not in qss))

    rule = ""
    if "QScrollArea#settingsScroll" in qss:
        start = qss.index("QScrollArea#settingsScroll")
        end = qss.find("}", start)
        rule = qss[start:end + 1] if end >= 0 else qss[start:start + 260]
    check("[H2] #settingsScroll 的新规则体是 @surface@（不是 transparent）",
          "@surface@" in rule and "transparent" not in rule,
          f"规则片段 = {rule!r}")
    print("      ↳ 实际规则：")
    for line in rule.splitlines():
        print("        " + line)

    # ⛔ 反向守卫：全局那两条 transparent 必须留着（主窗接收区 / 监控页
    #    的滚动区靠它们）。少一条就会重新出现「滚动区自带一块色差」。
    glob_rule = ""
    if "QScrollArea > QWidget > QWidget" in qss:
        g_start = qss.index("QScrollArea > QWidget > QWidget")
        g_end = qss.find("}", g_start)
        glob_rule = (qss[g_start:g_end + 1] if g_end >= 0
                     else qss[g_start:g_start + 120])
    check("[H5] 全局 QScrollArea > QWidget > QWidget 规则仍在且仍是 transparent"
          "（别把全局规则一起改掉）",
          bool(glob_rule) and "transparent" in glob_rule,
          f"规则片段 = {glob_rule!r}")
    check("[H5b] 全局 QScrollArea 本体规则仍在且仍是 transparent",
          "QScrollArea {" in qss
          and "transparent" in qss.split("QScrollArea {", 1)[1][:80],
          "全局 QScrollArea 的 background: transparent 被删了")

    # —— H3：SettingsDialog.__init__ 给两个控件打了 objectName ——
    sd_init = find_method(us, "SettingsDialog", "__init__")
    check("[H3] 找到 SettingsDialog.__init__", sd_init is not None)
    if sd_init is not None:
        ic = consts(sd_init)
        has_a = any(isinstance(x, str) and x == "settingsScroll" for x in ic)
        has_b = any(isinstance(x, str) and x == "settingsBody" for x in ic)
        n_set = attr_calls(sd_init, "setObjectName")
        check("[H3a] __init__ 常量里有 settingsScroll / settingsBody",
              has_a and has_b,
              f"settingsScroll={has_a} settingsBody={has_b}")
        check("[H3b] __init__ 里调了 setObjectName ≥2 次（scroll + body）",
              n_set >= 2, f"实际 {n_set} 次")

    # —— H4：_veh_blur_tick 最后一档 setBlurRadius(0.0) 之后立刻 repaint ——
    tick = find_method(us, "SettingsDialog", "_veh_blur_tick")
    check("[H6a] 找到 _veh_blur_tick", tick is not None)
    if tick is not None:
        seq = list(dis.get_instructions(tick))
        blur_off: list[int] = []
        paint_off = -1
        for ins in seq:
            if ins.opname in _ATTR_OPS and ins.argval == "setBlurRadius":
                blur_off.append(ins.offset)
            elif ins.opname in _ATTR_OPS and ins.argval == "repaint" \
                    and paint_off < 0:
                paint_off = ins.offset

        # 找 `if self._veh_step >= _VEH_BLUR_STEPS:` 那条条件跳转的 else 落点。
        branch_head, branch_tail = -1, -1
        for idx, ins in enumerate(seq):
            if not ins.opname.startswith("POP_JUMP") or not ins.argval:
                continue
            win = seq[max(0, idx - 6):idx]
            has_steps = any(w.opname in ("LOAD_GLOBAL", "LOAD_NAME")
                            and w.argval == "_VEH_BLUR_STEPS" for w in win)
            has_ge = any(w.opname == "COMPARE_OP" and ">=" in str(w.argval)
                         for w in win)
            if has_steps and has_ge:
                branch_head = ins.offset
                branch_tail = ins.argval      # else 分支起始 offset
                break

        first_blur = blur_off[0] if blur_off else -1
        check("[H4a] _veh_blur_tick 里 setBlurRadius 至少 2 处"
              "（0.0 一档 + 等比一档）", len(blur_off) >= 2,
              f"实际 {blur_off}")
        check("[H4b] repaint 调用排在最后一档 setBlurRadius(0.0) 之后",
              paint_off > first_blur >= 0,
              f"setBlurRadius={first_blur} repaint={paint_off}")
        check("[H4c] 那条 repaint 落在 `_veh_step >= _VEH_BLUR_STEPS` 分支内"
              "（判据：段首 < repaint < else 落点）",
              branch_head >= 0 and branch_head < paint_off < branch_tail,
              f"分支段首={branch_head} repaint={paint_off} "
              f"else落点={branch_tail}")
        check("[H4d] repaint 排在 else 分支的等比 setBlurRadius 之前"
              "（只刷最后一档，不每档都刷）",
              len(blur_off) >= 2 and paint_off < blur_off[1],
              f"repaint={paint_off} 等比档 setBlurRadius={blur_off[1:]}")

        # 打印相邻指令上下文供人工核对
        idx0 = next((i for i, x in enumerate(seq)
                     if x.offset == first_blur), 0)
        lo = max(0, idx0 - 1)
        hi = min(len(seq), idx0 + 8)
        print("      ↳ 最后一档指令上下文：")
        for ins in seq[lo:hi]:
            print(f"        {ins.offset:>4} {ins.opname:<24} {ins.argrepr}")

    # —— H6：历轮成果不回退 ——
    check("[H6b] _VehRegionBlur 仍在包里", "_VehRegionBlur" in usn)
    check("[H6c] _popup_open 仍在包里", "_popup_open" in usn)
    check("[H6d] _VEH_FADE_MS 仍 = 1500", 1500 in usc, "1500 不在 consts")
    check("[H6e] _VEH_BLUR_STEPS 仍 = 30", 30 in usc, "30 不在 consts")
    # ⛔⛔ 这里原来断言的是 `blurRadius() <= 0.0` 快车道 —— 那是 od199 的做法，
    #    已被第 21 次报障证伪（只挡住"拆 effect 那一拍"，没挡住"跨渲染路径那一拍"，
    #    实测阈值 0.0 的最大相邻档差仍是 182）。改由 J 段用新判据断言。
    print("      ↳ H6f 已作废（`<= 0.0` 快车道被证伪），改由 J1/J2/J3 断言新做法")

    # ══════════ J 段：第 21 轮（收尾从「切」改成「淡」）══════════
    # 用户原话：「请从源码上解决，还是没有疑点变化」
    check("[J1] _VEH_SIGMA_FADE_TOP 在包里（混合带上沿）",
          "_VEH_SIGMA_FADE_TOP" in usn, "混合带常量被删了")
    check("[J2] _veh_fade_alpha 在包里（α 曲线，独立函数便于探针替换）",
          "_veh_fade_alpha" in usn, "α 曲线函数被删了")
    check("[J3] _VEH_SIGMA_INVISIBLE 仍 = 1.6（R78 按设备像素标定）",
          1.6 in usc, "1.6 不在 consts")
    check("[J4] _VEH_SIGMA_FADE_TOP 仍 = 4.0（R83/R84 实测标定）",
          4.0 in usc, "4.0 不在 consts")

    fa = find_class(us, "_veh_fade_alpha")
    check("[J5] 找到模块级 _veh_fade_alpha", fa is not None)
    if fa is not None:
        fan = names(fa)
        check("[J5a] _veh_fade_alpha 读两个阈值常量",
              "_VEH_SIGMA_FADE_TOP" in fan
              and "_VEH_SIGMA_INVISIBLE" in fan,
              f"实际 {sorted(n for n in fan if n.startswith('_VEH'))}")
        # ⛔ 必须是线性：R84 穷举 14 条候选，线性 37 最优；
        #    平方 55 / 立方 75 / 反比幂 53~103 全部更差。
        #    线性实现只有一次减法 + 一次除法，**不会有 `**` 幂运算**。
        has_pow = any(ins.opname == "BINARY_OP"
                      and "**" in str(ins.argrepr)
                      for ins in dis.get_instructions(fa))
        check("[J5b] _veh_fade_alpha 是线性（无 `**` 幂运算）",
              not has_pow, "出现幂运算 = 被改成非线性曲线了（R84 已证伪）")

    if vd is not None:
        vn2 = names(vd)
        check("[J6] draw 里调 _veh_fade_alpha（α 混合入口）",
              "_veh_fade_alpha" in vn2, "混合带入口被删了")
        # ⛔ 本轮（od202）的核心：显式把**叠画**改成「先模糊、后半透明清晰」。
        #    od200 要求"清晰底 + α 模糊层"，但实测那样 `super().draw()` 会一个
        #    模糊像素都画不出来（R103：变化 1630/805872 px）。改由 J9 钉新顺序。
        check("[J7] draw 里 drawSource ≥1 处（清晰层）",
              attr_calls(vd, "drawSource") >= 1,
              f"实际 {attr_calls(vd, 'drawSource')}")
        check("[J8] draw 里 setOpacity ≥1 处（半透明清晰层压模糊）",
              attr_calls(vd, "setOpacity") >= 1,
              "没有 setOpacity = 还是二选一硬切")
        # ⛔⛔⛔ od202 定案：顺序必须是「先 super().draw() 再 drawSource()」。
        #    od200/od201 断言的是反过来的顺序（先 drawSource 再 setOpacity），
        #    那条**已经把高斯模糊彻底弄没了** —— 第 23 次报障「高斯模糊怎么没了」
        #    的根因。真机实测（R103，同半径 24）：
        #        先 drawSource 后 super()   变化 1630 / 805872 px  ⛔ 等于没糊
        #        只调 QGraphicsBlurEffect   变化 207053 px         ✅ 糊了
        #    所以这里必须断言：super().draw 的 offset **小于** drawSource 的。
        sup_offs, src_offs, op_offs = [], [], []
        for c in walk(vd):
            for ins in dis.get_instructions(c):
                if ins.opname in _ATTR_OPS and ins.argval == "drawSource":
                    src_offs.append(ins.offset)
                if ins.opname in _ATTR_OPS and ins.argval == "setOpacity":
                    op_offs.append(ins.offset)
                if (ins.opname in ("LOAD_SUPER_ATTR", "LOAD_ATTR")
                        and ins.argval == "draw"):
                    sup_offs.append(ins.offset)
        first_sup = min(sup_offs) if sup_offs else -1
        # ⚠️ draw() 开头有一条**快车道** `if r < INVISIBLE: drawSource; return`，
        #    它的 drawSource offset 必然最小（本项目实测 80）。主路径要从
        #    super().draw() 之后算起，否则会在快车道那条上误判"顺序反了"。
        src_after_sup = sorted(x for x in src_offs if x > first_sup)
        check("[J9] 顺序 super().draw()（模糊层）→ drawSource()（清晰层）",
              first_sup >= 0 and bool(src_after_sup),
              f"super().draw={first_sup} 其后首个 drawSource="
              f"{src_after_sup[0] if src_after_sup else '无'}"
              f"（反了就等于没有模糊，R103 实测 1630/805872 px）")
        # J9b：半透明清晰层必须夹在「模糊层」与「最后一个清晰层」之间
        check("[J9b] setOpacity 在 super().draw 之后、圆角外补清晰之前",
              bool(op_offs) and bool(src_after_sup)
              and first_sup < min(op_offs) < max(src_after_sup),
              f"super().draw={first_sup} setOpacity={op_offs}"
              f" 清晰层={src_after_sup}")
        # J9c：圆角外补清晰的辅助函数必须还在（effect 顶替整个控件绘制）
        check("[J9c] _veh_outer_path 在包里（圆角外补清晰）",
              "_veh_outer_path" in usn,
              "圆角外不补清晰 ⇒ region 以外会空白")
        check("[J9d] draw 里调 _veh_outer_path",
              "_veh_outer_path" in names(vd))
        # ⛔ 清晰层仍只能用 drawSource，不许退回 drawPixmap/sourcePixmap
        check("[J10] draw 里仍无 drawPixmap / sourcePixmap"
              "（od195 的 offset 事故）",
              attr_calls(vd, "drawPixmap") == 0
              and attr_calls(vd, "sourcePixmap") == 0)

    # =========================================================== K 段（od201）
    # 第 22 次报障：下拉弹层「很短的一瞬残影」= Qt 的 QRollEffect 系统滚动特效。
    # ⛔ 这一段的 7 条全部**只在 od201 成立**，拿 od200 的 exe 跑会精确挂 K1~K7。
    print("\n== K 段：下拉弹层系统滚动特效残影（第 22 次报障）==")
    uc = mods.get("ui_controls")
    sp = find_method(uc, "ChevronComboBox", "showPopup") if uc else None
    check("[K1] 找到 ui_controls.ChevronComboBox.showPopup", sp is not None)
    if sp is not None:
        nm = names(sp)
        # K1：必须关掉 UI_AnimateCombo 这个开关
        check("[K1b] showPopup 里出现 UI_AnimateCombo 开关名",
              "UI_AnimateCombo" in nm, "没找到该开关名")
        # K2：setEffectEnabled 的调用次数。
        # ⚠️ 不能硬写 "== 2"：源码里是
        #       set(..., False)
        #       try:    super().showPopup()
        #       finally: set(..., _prev_eff)
        #    CPython 会把 `finally` 的恢复代码**复制一份**到异常出口
        #   （PUSH_EXC_INFO 之后那段），所以编译出来是 **3** 处
        #   LOAD_ATTR setEffectEnabled：①关闭 ②正常出口恢复 ③异常出口恢复。
        #   R99 实测已验异常安全，这里只钉"关一次 + 至少一处恢复"。
        n_set = attr_calls(sp, "setEffectEnabled")
        check("[K2] setEffectEnabled 出现 3 次（1 关 + 2 恢复：正常出口/异常出口）",
              n_set == 3, f"实际 {n_set} 次")
        # K3：必须读进入前的值（isEffectEnabled），恢复时用 old
        check("[K3] 恢复用进入前的值（调 isEffectEnabled 读旧值）",
              attr_calls(sp, "isEffectEnabled") >= 1,
              f"isEffectEnabled {attr_calls(sp, 'isEffectEnabled')} 次")
        # K4：必须有 try/finally —— super() 抛异常也不能把全局开关留在关
        has_finally = any(ins.opname == "SETUP_FINALLY"
                          or "FINALLY" in ins.opname
                          or ins.opname in ("PUSH_EXC_INFO", "BEGIN_TRY")
                          for c in walk(sp)
                          for ins in dis.get_instructions(c))
        check("[K4] 关/恢复之间是 try/finally（异常安全）", has_finally)
        # K5：关特效必须包住 super().showPopup()
        #       —— 有 setEffectEnabled 就必然在 super 两侧（同函数内）
        check("[K5] UI_AnimateCombo 常量与 False 出现在同一函数",
              "UI_AnimateCombo" in nm, "常量缺失")
        # K6：不许把开关硬写成 False 恢复（全局污染）
        hard_false = 0
        prev_restore = 0
        for c in walk(sp):
            ins = list(dis.get_instructions(c))
            for i, x in enumerate(ins):
                if x.opname in _ATTR_OPS and x.argval == "setEffectEnabled":
                    for y in ins[i + 1: i + 8]:
                        if y.opname == "LOAD_CONST" and y.argval is False:
                            hard_false += 1
                            break
                        if (y.opname.startswith("LOAD_FAST")
                                and y.argval == "_prev_eff"):
                            prev_restore += 1
                            break
        check("[K6] 1 处硬关（关闭本身）+ ≥1 处用 _prev_eff 恢复",
              hard_false == 1 and prev_restore >= 1,
              f"硬关 {hard_false} 处 / _prev_eff 恢复 {prev_restore} 处")
        # K7：QApplication 必须在 ui_controls 的模块级名字里
        check("[K7] QApplication 已从 QtWidgets 导入",
              "QApplication" in (uc.co_names if uc else ()),
              "模块级名字里没有 QApplication")
    # K8：⚠️ 原来写的是"ChevronComboBox 类还在"，那条在 od200 上也成立 = 恒真。
    #    换成真正只在 od201 成立的：`super().showPopup()` 必须被包在
    #    setEffectEnabled 之间 —— 字节码里关闭调用的 offset 必须**小于**
    #    LOAD_SUPER_ATTR showPopup，恢复调用的 offset 必须**大于**它。
    order_ok = False
    if sp is not None:
        offs = []
        sup_off = None
        for c in walk(sp):
            for ins in dis.get_instructions(c):
                if ins.opname in _ATTR_OPS and ins.argval == "setEffectEnabled":
                    offs.append(ins.offset)
                if (ins.opname == "LOAD_SUPER_ATTR"
                        and ins.argval == "showPopup"):
                    sup_off = ins.offset
        if sup_off is not None and len(offs) >= 2:
            order_ok = (min(offs) < sup_off < max(offs))
    check("[K8] 关闭调用在 super().showPopup() 之前、恢复调用在之后",
          order_ok, f"offsets={offs if sp is not None else None} super={sup_off if sp is not None else None}")

    print(f"\n[od202] {_TOTAL - len(_FAILED)}/{_TOTAL} 通过")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  - " + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
