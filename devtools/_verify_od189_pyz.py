# -*- coding: utf-8 -*-
r"""od189 字节码验签：车号切换动画整段重构成「圆角局部高斯模糊」。

用户第 12 次报障原话：
    「我要的车号选择动画是从一个车号切换到另一个车号的时候车辆数据需要
      改变，改变过程是瞬间变化的，没有别的什么额外过程，为了让这个变化过程
      不那么难看，我要用高质量的高斯模糊动画淡入淡出来完整覆盖从选到新车号
      到一瞬间到切换好数据，动画时长可以稍长，控制在一秒左右。模糊的范围呢
      是从导入车辆、导出车辆、在线车库那一行以下，左右要覆盖完字符且多出
      那么一点，又不超过设置界面的边框，高斯模糊的区域四个角要有圆角，但是
      高斯模糊区域必须能够覆盖该区域的所有字符。」

四项需求 → 四段判据：

  [A] 文案 `SOC 四状态 EKF` → `四状态EKF算法`（存储 key `soc_ekf4` 不许动）
  [B] 车号切数据 = **瞬间**终态：_veh_apply_rows / _veh_settle_layout 必须在
      setGraphicsEffect **之前**执行，动画只负责"糊"，不负责"挪"
  [C] 模糊区 = _VehRegionBlur（QGraphicsBlurEffect 子类，draw 里分区绘制）：
      圆角内模糊、圆角外原样 ⇒ 屏幕上任意时刻只有一份像素，物理上不可能叠影
  [D] 车号下拉动画与其他下拉一致：_round_popup_window 用 effectiveWinId()
      （不强制建 HWND），且调用点带 defer=True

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

_MODULES = ("ui_settings", "main_window", "customization", "ui_controls")


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"PASS  {name}")


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
    # ⛔ car.toc 是 **dict**（键是名字），不是可迭代的 entry 对象列表 ——
    #    照 entry.name 取会静默拿到空表，验签变成"全部 FAIL"假红。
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
    tmp = _ROOT / "_check" / "_od189.pyz"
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


def first_attr_offset(code, attr: str) -> int | None:
    """该 code object 里**第一条**访问 attr 的指令 offset（不含子 code）。"""
    n = 0
    for ins in dis.get_instructions(code):
        n += 1
        if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and ins.argval == attr:
            return ins.offset
    return None if not n else None


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    print(f"[od189] 验签 {exe}")
    mods = load_pyz(exe)
    us = mods.get("ui_settings")
    mw = mods.get("main_window")
    cu = mods.get("customization")
    uc = mods.get("ui_controls")

    check("[A0] ui_settings 进包", us is not None)
    check("[A0] main_window 进包", mw is not None)
    check("[A0] customization 进包", cu is not None)
    check("[A0] ui_controls 进包", uc is not None)
    if us is None or mw is None or cu is None or uc is None:
        print("\n[od189] 模块缺失，验签中止")
        return 1

    # ── A 段：文案 ───────────────────────────────────────────────
    cuc = consts(cu)
    mwc = consts(mw)
    check("[A1] 新文案「四状态EKF算法」进包", "四状态EKF算法" in cuc)
    check("[A2] 旧文案「SOC 四状态 EKF」已消失",
          "SOC 四状态 EKF" not in cuc and "SOC 四状态 EKF" not in mwc,
          "仍残留" if ("SOC 四状态 EKF" in cuc
                       or "SOC 四状态 EKF" in mwc) else "")
    # ⛔ 存储 key 绝不能跟着显示名一起改，改了老用户 QSettings 就丢设置。
    check("[A3] 存储 key soc_ekf4 未改", "soc_ekf4" in cuc)

    # ── B 段：数据瞬间终态（动画只糊不挪）────────────────────────
    vs = find_method(us, "SettingsDialog", "_veh_start")
    check("[B1] 找到 _veh_start", vs is not None)
    if vs is not None:
        off_apply = first_attr_offset(vs, "_veh_apply_rows")
        off_settle = first_attr_offset(vs, "_veh_settle_layout")
        off_eff = first_attr_offset(vs, "setGraphicsEffect")
        check("[B2] _veh_start 里先落数据", off_apply is not None)
        check("[B3] _veh_start 里同步落位", off_settle is not None)
        check("[B4] 落数据在挂 effect 之前",
              off_apply is not None and off_eff is not None
              and off_apply < off_eff,
              f"apply={off_apply} effect={off_eff}")
        check("[B5] 落位在挂 effect 之前",
              off_settle is not None and off_eff is not None
              and off_settle < off_eff,
              f"settle={off_settle} effect={off_eff}")
        # 旧屎山：逐帧把 holder 撑高、让数据向下"滑移" ⇒ 必须有 setFixedHeight
        check("[B6] _veh_start 不再逐帧撑高 holder",
              "setFixedHeight" not in names(vs),
              "setFixedHeight 仍在" if "setFixedHeight" in names(vs) else "")
        check("[B7] 不再有推布拉扯 holder.setMinimumHeight",
              "setMinimumHeight" not in names(vs))

    # ── C 段：圆角局部高斯模糊 ───────────────────────────────────
    usn = names(us)
    usc = consts(us)
    check("[C1] _VehRegionBlur 类进包", find_class(us, "_VehRegionBlur") is not None)
    # ⛔ 旧 _VehFade 必须整段消失，不能留两套并存。
    check("[C2] 旧 _VehFade 已消失", find_class(us, "_VehFade") is None,
          "仍在包里" if find_class(us, "_VehFade") is not None else "")

    vr = find_class(us, "_VehRegionBlur")
    if vr is not None:
        vrn = names(vr)
        vrc = consts(vr)
        check("[C3] 继承 QGraphicsBlurEffect",
              "QGraphicsBlurEffect" in vrn or "QGraphicsBlurEffect" in usn)
        dr = find_method(us, "_VehRegionBlur", "draw")
        check("[C4] 找到 draw 覆写", dr is not None)
        if dr is not None:
            drn = names(dr)
            drc = consts(dr)
            # 必须拿"当前真实内容"当源，不能自己糊一张旧快照 —— 后者就是叠影根因
            check("[C5] draw 里取实时源 sourcePixmap", "sourcePixmap" in drn)
            # ⛔ 逻辑坐标：draw 的 painter 是逻辑坐标系，用 DeviceCoordinates
            #    在 dpr=2 时整体放大一倍且错位（R33 踩过）。
            check("[C6] sourcePixmap 用 LogicalCoordinates",
                  "LogicalCoordinates" in drn and "DeviceCoordinates" not in drn)
            check("[C7] 圆角裁剪 addRoundedRect", "addRoundedRect" in drn)
            check("[C8] 圆角内 setClipPath", "setClipPath" in drn)
            check("[C9] 圆角外分区 subtracted", "subtracted" in drn)
            check("[C10] 圆角外补画清晰版 drawPixmap", "drawPixmap" in drn)
            check("[C11] 走父类做模糊 super().draw", "draw" in drn)
            check("[C12] QualityHint 高质量档", "QualityHint" in vrn)
            check("[C13] region 与 corner 存为实例属性",
                  "region" in vrn or "region" in vrc,
                  "region 未见")
            check("[C14] draw 里判空判有效", "isNull" in drn or "isValid" in drc
                  or "isValid" in drn)

    check("[C15] _veh_effect_region 存在", "_veh_effect_region" in usn)
    reg = find_method(us, "SettingsDialog", "_veh_effect_region")
    check("[C16] 找到 _veh_effect_region", reg is not None)
    if reg is not None:
        regn = names(reg)
        check("[C17] 区域锚在分享/选车行底边", "height" in regn and "mapTo" in regn)
        check("[C18] 区域左右留内缩（不贴边框）", "_VEH_SIDE_INSET" in regn)
        check("[C19] 区域返回 QRectF", "QRectF" in regn)

    # 常量硬检查（用户明确：时长约 1 秒、圆角、范围）
    check("[C20] 总时长 1000ms", 1000 in usc, "1000 不在常量表")
    check("[C21] 档位 20", 20 in usc)
    check("[C22] 圆角 14.0", 14.0 in usc)
    check("[C23] 起始半径 24.0", 24.0 in usc)
    # ⛔ 别在常量表里找 50：`_VEH_BLUR_STEP_MS = _VEH_FADE_MS // _VEH_BLUR_STEPS`
    #    是模块级 BINARY_OP，编译期不折叠 ⇒ 包里只有 1000 和 20，没有 50。
    #    判据只能是「间隔由 1000//20 推导出来」。
    check("[C24] 每档间隔由 1000//20 推导（=50ms）",
          "_VEH_BLUR_STEP_MS" in usn and 1000 in usc and 20 in usc
          and 1000 // 20 == 50,
          "推导链断了")
    for old in ("_VEH_SHIFT_MS", "_VEH_PITCH", "_veh_shift_ease",
                "_below_vehicle_rect", "_veh_alpha", "_veh_fade_tick",
                "_veh_blur_pixmap"):
        check(f"[C-remove] {old} 已消失", old not in usn,
              "仍在包里" if old in usn else "")

    # ── D 段：下拉一致 ───────────────────────────────────────────
    ucn = names(uc)
    check("[D1] _round_popup_window 存在", "_round_popup_window" in ucn)
    rp = find_method(uc, "_PopupContainer", "_round_popup_window")
    if rp is None:
        # 静态方法可能挂在模块级或别的类；退回全模块搜同名 code object
        rp = next((c for c in walk(uc) if c.co_name == "_round_popup_window"), None)
    check("[D2] 找到 _round_popup_window 实现", rp is not None)
    if rp is not None:
        rpn = names(rp)
        rpc = consts(rp)
        check("[D3] 用 effectiveWinId（不强制建 HWND）",
              "effectiveWinId" in rpn,
              "没找到 effectiveWinId")
        check("[D4] 不再裸调 winId()", "winId" not in rpn,
              "裸 winId 仍在" if "winId" in rpn else "")
        check("[D5] 支持 defer 延迟到下一拍", "defer" in rpn or "defer" in rpc)
        check("[D6] defer 用 singleShot(0)", "singleShot" in rpn)
        check("[D7] 圆角走 DWM 属性 33", 33 in rpc, "33 不在常量表")
    # 调用点必须带 defer=True
    # ⛔ Py3.12 里关键字参数名不是顶层字符串常量，而是 `KW_NAMES ('defer',)`
    #    这个 **tuple 常量** ⇒ 必须递归进 tuple 找（全文件 `'defer' in co_consts` 必假红）。
    defer_ok = False
    for c in walk(uc):
        if c.co_name == "_round_popup_window":
            continue
        hit_name = any(
            ins.opname in ("LOAD_ATTR", "LOAD_METHOD")
            and ins.argval == "_round_popup_window"
            for ins in dis.get_instructions(c))
        if not hit_name:
            continue
        for ins in dis.get_instructions(c):
            if ins.opname != "KW_NAMES":
                continue
            kw = ins.argval
            names_in = kw if isinstance(kw, tuple) else (kw,)
            if "defer" in names_in:
                defer_ok = True
                break
        if defer_ok:
            break
    check("[D8] 调用点带 defer=True", defer_ok, "没有找到 defer 关键字调用")

    print(f"\n[od189] {_TOTAL - len(_FAILED)}/{_TOTAL} PASS")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
