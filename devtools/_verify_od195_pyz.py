# -*- coding: utf-8 -*-
r"""od195 字节码验签：三条用户诉求同时钉死 + 历轮成果不回退。

用户第 16 次报障原话：
    「一直没有解决，不要移动。你动我设置打开动画干嘛，这么现在最后一帧要闪
      一下。为什么下拉车号的动画有多余的残影，我不是让你做成和别的下拉动画
      一样的吗」

三条诉求对应三段判据：

  A 段（残影 / 和别的下拉一样）
      车号弹层上的**全部模糊代码已删除**，弹层与普通 Qt 下拉完全一致：
      点开即终态、没有任何 effect / 补间 / 残留。同时保留 od190/od193 的
      平台层同步（hide → windowHandle.setGeometry → show）。

  B 段（不要移动）
      `_VehRegionBlur.draw()` 的清晰层**必须用 `drawSource()`**。
      旧写法 `painter.drawPixmap(0, 0, src)` 漏掉了 `sourcePixmap()` 的
      blur margin offset（实测 sigma 6→24 时 m = 16→61 逻辑px），会让圆角外
      那圈内容在淡出过程中斜向滑动，并越界画进 viewport 右边的滚动条沟槽
      —— 用户截图里右侧那一串圆角残影就是它。R47/R49 探针逐像素验证过。

  C 段（设置面板最后一帧闪一下）
      换帧收尾必须还是 HEAD 那套：`_start_settings_swap_fade()` 延迟
      `_SETTINGS_SWAP_DELAY_MS`(50ms) 压住**不透明**快照再撤。
      ⛔ 不许改回「落定那一拍同步 hide」。

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe \
        devtools/_verify_od195_pyz.py [exe] [SHA前16]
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

_MODULES = ("ui_settings", "ui_controls", "main_window")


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
    tmp = _ROOT / "_check" / "_od195.pyz"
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
}


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    want = sys.argv[2][:16] if len(sys.argv) > 2 else ""
    print(f"[od195] 验签 {exe}")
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
    check("[0c] ui_settings / ui_controls / main_window 都进包",
          us is not None and uc is not None and mw is not None,
          f"实际 {sorted(mods)}")
    if us is None or uc is None or mw is None:
        print("\n[od195] 模块缺失，验签中止")
        return 1

    ucn = names(uc)
    usn, usc = names(us), consts(us)
    mwn, mwc = names(mw), consts(mw)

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
        check("[B5] draw 里用 sourceBoundingRect 当清晰层外框",
              attr_calls(vd, "sourceBoundingRect") >= 1)
        check("[B6] 圆角内仍走 super().draw()（模糊）",
              "super" in names(vd))

    vs = find_method(us, "SettingsDialog", "_veh_start")
    if vs is not None:
        check("[B7] _veh_start 里不许有 setFixedHeight / setMinimumHeight"
              "（动画只糊不挪）",
              attr_calls(vs, "setFixedHeight") == 0
              and attr_calls(vs, "setMinimumHeight") == 0)
    check("[B8] 车号数据区参数在包里（24.0 / 14.0 / 1000）",
          {24.0, 14.0, 1000}.issubset(usc),
          f"缺 {sorted({24.0, 14.0, 1000} - usc)}")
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

    print(f"\n[od195] {_TOTAL - len(_FAILED)}/{_TOTAL} 通过")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  - " + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
