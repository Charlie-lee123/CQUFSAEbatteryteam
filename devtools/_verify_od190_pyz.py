# -*- coding: utf-8 -*-
r"""od190 字节码验签：车号下拉「和别的下拉一模一样」+ 模糊区贴满。

用户第 13 次报障原话：
    「更换车号动画这么难看，很不符合逻辑，不高斯模糊的地方就不要动，
      高斯模糊的范围也控制的不好。下拉车号选择的动画和框都做得不好，
      请严格参照别的下拉动画和逻辑。」

三轮真机取证（R36 / R36b / R36c / R36d）定位到的两条硬事实：

  ① **可编辑 QComboBox 的弹层要 163~169ms 才上屏**，非编辑只要 12~22ms。
     裸 Qt 的 `QComboBox(setEditable(True))` 一样慢 ⇒ 不是本项目代码的问题，
     是 Qt 把「映射弹层窗口」这个动作自己推迟了 147ms（主线程全程空闲、
     弹层 hwnd 上 0 条原生消息、WA_WState_Created 已为 1、effectiveWinId 不变）。
     ✅ 解法：super().showPopup() 之后对容器补一次 hide(); show()，把
        WA_WState_Hidden 置回去、重新走 map 路径。实测 164ms → 17ms。
     ⛔ 只在 isEditable() 时做，非编辑下拉不该白跑这一趟。

  ② **弹层比控件宽 43px**：`_fit_popup_width` 为 × 列整加了 DELETE_W(30)，
     而 `_PopupItemDelegate.paint` 的 right_pad 又按 PAD_X + DELETE_W(40) 缩文字
     —— 白吃 10px。两处一起收，弹层 129 → 111（+43 → +25）。
     ⛔ +25 是硬下限：0 台车时的占位「未选择」51px 是用户 2026-11-30 明确要求
        「这个未选择也给我显示完全啊」的产物（框宽 74→86 就是为它），
        弹层文字区必须 ≥ 51 ⇒ 容器 ≥ 111。

  ③ 模糊区左右原来内缩 4px，而真机 56 个标签的**墨迹左缘全是 x=0**
     ⇒ 每一行第一个字左边剥出一条未模糊的清晰竖条。改成贴满 viewport。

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
    tmp = _ROOT / "_check" / "_od190.pyz"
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


def attr_calls(code, attr: str) -> int:
    """数 `LOAD_ATTR attr`（含 LOAD_METHOD）出现次数。"""
    n = 0
    for c in walk(code):
        for ins in dis.get_instructions(c):
            if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and ins.argval == attr:
                n += 1
    return n


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    print(f"[od190] 验签 {exe}")
    mods = load_pyz(exe)
    us = mods.get("ui_settings")
    uc = mods.get("ui_controls")
    check("[A0] ui_settings 进包", us is not None)
    check("[A0] ui_controls 进包", uc is not None)
    if us is None or uc is None:
        print("\n[od190] 模块缺失，验签中止")
        return 1

    usn = names(us)
    usc = consts(us)
    ucn = names(uc)
    ucc = consts(uc)

    # ── A 段：可编辑弹层必须补 hide/show（I6）────────────────────
    sp = find_method(uc, "ChevronComboBox", "showPopup")
    check("[A1] 找到 ChevronComboBox.showPopup", sp is not None)
    if sp is not None:
        spn = names(sp)
        check("[A2] showPopup 里调 container.hide()", "hide" in spn,
              "没有 hide")
        check("[A3] showPopup 里调 container.show()", "show" in spn,
              "没有 show")
        check("[A4] 只在可编辑时做（isEditable 守卫）",
              "isEditable" in spn, "没找到 isEditable")
        # ⛔ hide 必须在 show 之前：只 show 是幂等的不驱动平台窗口，
        #    必须先 hide 把 WA_WState_Hidden 置回去。
        seq = []
        for ins in dis.get_instructions(sp):
            if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and ins.argval in (
                    "hide", "show"):
                seq.append((ins.offset, ins.argval))
        seq.sort()
        names_seq = [a for _o, a in seq]
        first_hide = names_seq.index("hide") if "hide" in names_seq else -1
        first_show = names_seq.index("show") if "show" in names_seq else -1
        check("[A5] hide 在 show 之前",
              first_hide >= 0 and first_show > first_hide,
              f"序列={names_seq[:6]}")
    # 旧的"只靠 winId 预建"路线必须已经不在了
    check("[A6] effectiveWinId 仍在（不强制建 HWND）",
          "effectiveWinId" in ucn)
    check("[A7] 裸 winId 仍未出现", "winId" not in ucn,
          "裸 winId 回来了")

    # ── B 段：弹层宽度（× 列不再整加 30）────────────────────────
    fp = find_method(uc, "ChevronComboBox", "_fit_popup_width")
    check("[B1] 找到 _fit_popup_width", fp is not None)
    if fp is not None:
        fpc = consts(fp)
        check("[B2] × 列补偿是 12（不再是 DELETE_W=30）", 12 in fpc,
              "12 不在常量表")
        check("[B3] 滚动条补偿 10 在包里", 10 in fpc, "10 不在常量表")
        check("[B4] 用 _POPUP_MAX_ROWS 判是否出滚动条",
              "_POPUP_MAX_ROWS" in names(fp))
    # right_pad 也必须收到 DELETE_W-8
    pd = find_method(uc, "_PopupItemDelegate", "paint")
    check("[B5] 找到 _PopupItemDelegate.paint", pd is not None)
    if pd is not None:
        pdn = names(pd)
        pdc = consts(pd)
        check("[B6] right_pad 用了 DELETE_W", "DELETE_W" in pdn)
        check("[B7] right_pad 减了 8（对齐绘制区宽 22）", 8 in pdc,
              "8 不在常量表")
    # × 命中门限同样要按 DELETE_W-8 算
    ef = find_method(uc, "ChevronComboBox", "eventFilter")
    check("[B8] 找到 eventFilter", ef is not None)
    if ef is not None:
        check("[B9] 命中门限用 DELETE_W", "DELETE_W" in names(ef))
        check("[B10] 命中门限减 8", 8 in consts(ef), "8 不在常量表")
        check("[B11] 命中门限再 +2", 2 in consts(ef), "2 不在常量表")

    # ── C 段：模糊区贴满 viewport ───────────────────────────────
    # ⛔ 别在常量表里找 0.0 判"内缩归零" —— 0.0 到处都是。
    #    判据是 `_VEH_SIDE_INSET` 这个名字还在、且 `_veh_effect_region`
    #    仍用它算 left/right（改动只改了它的值，公式没变）。
    check("[C1] _VEH_SIDE_INSET 仍在包里", "_VEH_SIDE_INSET" in usn)
    reg = find_method(us, "SettingsDialog", "_veh_effect_region")
    check("[C2] 找到 _veh_effect_region", reg is not None)
    if reg is not None:
        regn = names(reg)
        check("[C3] region 左右仍由 _VEH_SIDE_INSET 推导",
              "_VEH_SIDE_INSET" in regn)
        check("[C4] region 用 vp.width() 定右界", "width" in regn)
    check("[C5] 圆角 14.0 仍在", 14.0 in usc)
    check("[C6] 起始半径 24.0 仍在", 24.0 in usc)
    check("[C7] 总时长 1000ms 仍在", 1000 in usc)
    check("[C8] 档位 20 仍在", 20 in usc)
    # 上一轮的成果不许退回去
    check("[C9] _VehRegionBlur 仍在（圆角局部模糊）",
          find_class(us, "_VehRegionBlur") is not None)
    check("[C10] 旧 _VehFade 仍未回来", find_class(us, "_VehFade") is None)

    print(f"\n[od190] {_TOTAL - len(_FAILED)}/{_TOTAL} PASS")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
