# -*- coding: utf-8 -*-
r"""od194 字节码验签：弹层「零位移 + 只有高斯模糊」+ 历轮成果不回退。

用户第 15 次报障原话：
    「没有解决啊，怎么回事，不要有移动，整个动画就只包含高斯模糊的淡入和淡出」

这是**规格改写**，不是又一次调参：从 od194 起，弹层不许有任何几何补间 ——
没有"25% 矮条长到满高"、没有"先缩一下再长"、没有滚动条插进来推字。
唯一允许动的只有视图上那颗 `QGraphicsBlurEffect` 的 radius（峰值 → 0，180ms）。

本轮同时修掉一个**从来没生效过**的 bug（R45 探针实测）：
    `QGraphicsBlurEffect()` 是 Python 包装对象，`view.setGraphicsEffect(eff)`
    之后函数一返回、包装对象被 GC，**C++ 对象跟着被删** ⇒
    `view.graphicsEffect()` 立刻回到 None，模糊一次都没上过屏，而且不报错。
    ✅ 解法：`self._popup_blur_eff = eff` 自己再 hold 一份。

本脚本对着打包后的 exe 验**实际进包的字节码**，不是读源码。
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

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

_TOTAL = 0
_FAILED: list[str] = []

_MODULES = ("ui_settings", "ui_controls")


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"PASS  {name}")


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
    # ⛔ car.toc 是 **dict**（键是名字），不是可迭代的 entry 对象列表。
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
    tmp = _ROOT / "_check" / "_od194.pyz"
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


# ⛔ CPython 3.12 把 `super().meth()` 编成 **LOAD_SUPER_ATTR**（不再有
#    `LOAD_ATTR`），所以三个 opcode 都要算，否则"super().showPopup()"永远
#    匹配不上（od194 验签第一次跑就栽在这）。
_ATTR_OPS = ("LOAD_ATTR", "LOAD_METHOD", "LOAD_SUPER_ATTR")


def attr_calls(code, attr: str) -> int:
    """数 `LOAD_ATTR attr` 出现次数（3.12 起不再有 LOAD_METHOD）。"""
    n = 0
    for c in walk(code):
        for ins in dis.get_instructions(c):
            if ins.opname in _ATTR_OPS and ins.argval == attr:
                n += 1
    return n


def attr_offsets(code, attrs: tuple[str, ...]) -> list[str]:
    """按字节码顺序返回命中的属性名序列（只扫**本层**，不进嵌套 code）。"""
    seq: list[tuple[int, str]] = []
    for ins in dis.get_instructions(code):
        if ins.opname in _ATTR_OPS and ins.argval in attrs:
            seq.append((ins.offset, str(ins.argval)))
    seq.sort()
    return [a for _o, a in seq]


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    print(f"[od194] 验签 {exe}")
    mods = load_pyz(exe)
    us = mods.get("ui_settings")
    uc = mods.get("ui_controls")
    check("[A0] ui_settings 进包", us is not None)
    check("[A0] ui_controls 进包", uc is not None)
    if us is None or uc is None:
        print("\n[od194] 模块缺失，验签中止")
        return 1

    usn = names(us)
    usc = consts(us)
    ucn = names(uc)
    ucc = consts(uc)

    sp = find_method(uc, "ChevronComboBox", "showPopup")
    check("[A1] 找到 ChevronComboBox.showPopup", sp is not None)

    # ── A 段：弹层零位移（本轮核心，旧机制必须全删）────────────
    if sp is not None:
        spc = consts(sp)
        check("[A2] showPopup 里不再有 0.25 起始比例（矮条补间的标志）",
              0.25 not in spc, "0.25 还在 showPopup 常量里")
        check("[A3] showPopup 里 setGeometry ≥3 处（预摆/纠正/平台层）",
              attr_calls(sp, "setGeometry") >= 3,
              f"实际 {attr_calls(sp, 'setGeometry')}")
        check("[A4] showPopup 里没有 _animate_popup_open",
              "_animate_popup_open" not in names(sp))
        check("[A5] showPopup 里没有 _popup_scrollbar",
              "_popup_scrollbar" not in names(sp))
        check("[A6] showPopup 里仍做平台层同步（windowHandle 在）",
              "windowHandle" in names(sp), "od193 成果回退")
        order = attr_offsets(sp, ("hide", "windowHandle", "setGeometry", "show"))
        ok_order = False
        if "windowHandle" in order:
            i_h = order.index("windowHandle")
            rest = order[i_h + 1:]
            ok_order = "setGeometry" in rest and \
                rest.index("setGeometry") < (rest.index("show")
                                             if "show" in rest else 10 ** 6)
        check("[A7] hide → windowHandle → setGeometry → show 顺序仍在",
              ok_order, f"实际序列 {order}")

    for gone in ("_animate_popup_open", "_start_popup_anim", "_on_popup_anim",
                 "_on_popup_anim_done", "_popup_scrollbar"):
        check(f"[A8] 旧方法 {gone} 已彻底删除",
              find_method(uc, "ChevronComboBox", gone) is None)
    for gone_name in ("_POPUP_ANIM_RETRY_MAX", "_POPUP_ANIM_RETRY_MS",
                      "_popup_retry", "_popup_below"):
        check(f"[A9] 旧名字 {gone_name} 已彻底删除", gone_name not in ucn)

    settle = find_method(uc, "ChevronComboBox", "_popup_settle")
    check("[A10] 找到 _popup_settle", settle is not None)
    if settle is not None:
        stn = names(settle)
        check("[A11] _popup_settle 只在偏了才改几何（比 geometry）",
              "geometry" in stn and "setGeometry" in stn)
        check("[A12] _popup_settle 带世代校验（_popup_seq）",
              "_popup_seq" in stn)

    # ── B 段：唯一允许动的 = 高斯模糊淡出 ───────────────────────
    for meth in ("_popup_blur_arm", "_popup_blur_start",
                 "_popup_blur_drop", "_on_popup_blur"):
        check(f"[B1] 找到 {meth}",
              find_method(uc, "ChevronComboBox", meth) is not None)
    check("[B2] QGraphicsBlurEffect 已进包", "QGraphicsBlurEffect" in ucn)
    check("[B3] 模糊峰值常量 16.0 在包里", 16.0 in ucc)
    check("[B4] 模糊时长常量 180 在包里", 180 in ucc)
    arm = find_method(uc, "ChevronComboBox", "_popup_blur_arm")
    if arm is not None:
        armn = names(arm)
        check("[B5] arm 里 self._popup_blur_eff 自己 hold 一份引用",
              "_popup_blur_eff" in armn,
              "没 hold ⇒ PySide6 GC 掉 effect，模糊不上屏")
        check("[B6] arm 用 QualityHint", "QualityHint" in armn)
        check("[B7] arm 里 setGraphicsEffect 只挂一次",
              attr_calls(arm, "setGraphicsEffect") == 1,
              f"实际 {attr_calls(arm, 'setGraphicsEffect')}")
        check("[B8] arm 按弹层高度算峰值（不是死 16）",
              0.10 in consts(arm), "没有 0.10 缩放")
    drop = find_method(uc, "ChevronComboBox", "_popup_blur_drop")
    if drop is not None:
        check("[B9] drop 真 setGraphicsEffect(None)",
              attr_calls(drop, "setGraphicsEffect") >= 1)
        check("[B10] drop 清掉 Python 引用", "_popup_blur_eff" in names(drop))
    bstart = find_method(uc, "ChevronComboBox", "_popup_blur_start")
    if bstart is not None:
        bsn = names(bstart)
        check("[B11] 系统关动效时直接落终态（animations_enabled）",
              "animations_enabled" in bsn)
        check("[B12] Tween 注册了 on_finished 收尾",
              "on_finished" in consts(bstart), "没找到 on_finished")
    if sp is not None:
        order2 = attr_offsets(sp, ("_popup_blur_arm", "_popup_blur_start",
                                   "showPopup"))
        check("[B13] blur_arm 在 super().showPopup() **之前**（首帧就糊）",
              order2[:2] == ["_popup_blur_arm", "showPopup"]
              if len(order2) >= 2 else False, f"实际 {order2}")
        check("[B14] showPopup 起模糊淡出", "_popup_blur_start" in names(sp))
        check("[B15] showPopup 里排了事后几何校正",
              "_popup_settle" in names(sp))
    hp = find_method(uc, "ChevronComboBox", "hidePopup")
    if hp is not None:
        check("[B16] hidePopup 卸掉模糊（Tween.stop 不发收尾）",
              "_popup_blur_drop" in names(hp))

    # ── C 段：od190/od193 成果 + 车号模糊区不回退 ──────────────
    fit = find_method(uc, "ChevronComboBox", "_fit_popup_width")
    if fit is not None:
        fitc = consts(fit)
        check("[C1] 弹层宽度 × 列补偿 12 仍在", 12 in fitc)
        check("[C2] 滚动条补偿 10 仍在", 10 in fitc)
    paint = find_method(uc, "_PopupItemDelegate", "paint")
    if paint is not None:
        pn = names(paint)
        check("[C3] 条目绘制仍按 DELETE_W-8 留右内边距",
              "DELETE_W" in pn and 8 in consts(paint))
    ef = find_method(uc, "ChevronComboBox", "eventFilter")
    if ef is not None:
        check("[C4] × 命中门限仍按 DELETE_W-8+2 算",
              "DELETE_W" in names(ef) and 2 in consts(ef))

    check("[C5] _VEH_SIDE_INSET 仍在包里", "_VEH_SIDE_INSET" in usn)
    check("[C6] 圆角 14.0 仍在", 14.0 in usc)
    check("[C7] 起始半径 24.0 仍在", 24.0 in usc)
    check("[C8] 总时长 1000ms 仍在", 1000 in usc)
    check("[C9] 档位 20 仍在", 20 in usc)
    check("[C10] _VehRegionBlur 仍在（圆角局部模糊）",
          find_class(us, "_VehRegionBlur") is not None)
    check("[C11] 旧 _VehFade 仍未回来", find_class(us, "_VehFade") is None)
    vstart = find_method(us, "SettingsDialog", "_veh_start")
    if vstart is not None:
        vsn = names(vstart)
        check("[C12] _veh_start 里不许出现 setFixedHeight（动画只糊不挪）",
              "setFixedHeight" not in vsn)
        check("[C13] _veh_start 里不许出现 setMinimumHeight",
              "setMinimumHeight" not in vsn)
        check("[C14] _veh_start 数据先落终态（_veh_apply_rows）",
              "_veh_apply_rows" in vsn and "_veh_settle_layout" in vsn)
    reg = find_method(us, "SettingsDialog", "_veh_effect_region")
    if reg is not None:
        check("[C15] region 左右仍由 _VEH_SIDE_INSET 推导",
              "_VEH_SIDE_INSET" in names(reg))
    check("[C16] 模糊源图仍用 LogicalCoordinates（dpr=2 不错位）",
          "LogicalCoordinates" in usn)

    print(f"\n[od194] {_TOTAL - len(_FAILED)}/{_TOTAL} PASS")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
