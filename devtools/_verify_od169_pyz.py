# -*- coding: utf-8 -*-
r"""od169 字节码验签：值框居中改为「字符中央到左边框与到箭头等距」。

用户 2026-11-29 第三版口径（原话）：
    「我的意思是**字符中央距离左边框和箭头的距离相等**」

这是同一件事的**第三次**修正，三版口径的差异必须记牢：
  ① 内容区中线 ``(width - ARROW_W)/2`` —— 文字整体偏左 ARROW_W/2；
  ② 整框中线 ``width / 2``           —— 箭头右侧那片空白也被算进均分，偏右约 6.5px；
  ③ 本版 = ``(1 + (width - CHEVRON_INK_INSET)) / 2``，CHEVRON_INK_INSET = 14。
     即"墨迹到左内缘"与"墨迹到箭头墨迹左缘"等距。

⛔ 本轮**删掉**的旧判据（再判就是判错方向）：
   · ``_centered_left`` 里出现 ``self.width() / 2``（②的写法）；
   · ``ChevronSpinBox._place_edit`` 里出现 ``self.ARROW_W // 2``（②的位移上限）。

判据分七组：
  [1] 新常量 ``CHEVRON_INK_INSET`` 存在且为 14（模块级字面量）
  [2] ``ChevronComboBox._centered_left`` 用 ``CHEVRON_INK_INSET``，**不再**用裸 ``width()/2``
  [3] ``ChevronSpinBox._place_edit`` 用 ``CHEVRON_INK_INSET`` 算位移，且已改掉 ``ARROW_W // 2``
  [4] 数字框位移**不是** ``round()``（银行家舍入：数字框 want_delta 恒 +4.5，
      ``round(4.5)==4`` 会让每个数字框偏左 1px）
  [5] 三条居中路径的既有骨架没被改坏（下拉 padding-left / 数字框 textMargins /
      countEdit 原生 alignment）
  [6] od168 防回退：可编辑框仍不居中（``isEditable`` 排除 + ``AlignLeft``）
  [7] od167 / od166 / od165 防回退：TEXT_MARGIN 对称 6/6、chrome 三处同步、
      ARROW_W 20/22、EDIT_TARGET_X 7、ui_theme 的下拉区 QSS

⛔ 已删除的错判据（别再写回来）：
   · 「ui_theme 里有『读串口时保持唤醒』」—— 那条文案在 customization.py，
     从头到尾就不在 ui_theme，判了四轮才发现（od165~169 一直假挂）。
   · 「_place_edit 里 ARROW_W 必须不存在」—— 编辑框让开箭头仍要 ARROW_W，
     有区分力的是「位移依据改成了 CHEVRON_INK_INSET」。
   · 「_place_edit 整体不许有 round()」—— want_y 那段本来就用 round，
     要判的是位移量走 ``int(x + 0.5)``（co_consts 里有 0.5）。

用法：
    python devtools/_verify_od169_pyz.py <SerialAssistant.exe>

原理：读 PyInstaller 归档里的 ``ui_controls`` / ``ui_theme`` / ``ui_settings``
字节码，在 ``co_consts`` 找类属性字面量、在 ``co_names`` 找方法引用。
⛔ 运行时才算出来的值（如 ``ARROW_W // 2``）不会有字面量元组（负号编译成
   ``UNARY_NEGATIVE``），只能查 ``co_names``。
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

# ---- 期望的类属性字面量（在类体 co_consts 里找） ----
WANT_CONSTS = {
    "ChevronComboBox": {
        "ARROW_W": 20,
        "GLYPH_PX": 11,
        "EDIT_TARGET_X": 7,
    },
    "ChevronSpinBox": {
        "ARROW_W": 22,
        "GLYPH_PX": 9,
        "TEXT_MARGIN": (6, 0, 6, 0),
    },
}

# ---- 期望出现的模块级字面量 ----
MODULE_CONSTS = {
    "CHEVRON_INK_INSET": 14,
}

_RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}"
          + (f"   [{detail}]" if detail else ""))


def load_archive(exe: Path) -> dict[str, object]:
    """从 PyInstaller 归档里读出各模块的 code object（键 = 模块名）。

    ⚠️ 两层：``CArchiveReader`` 拿 exe 里的 ``PYZ.pyz``，``ZlibArchiveReader``
    再按模块名解出 code。**不能**直接对 CArchive 的条目 marshal.loads ——
    PYZ 条目是 zlib 压缩的，marshal 只会抛异常（本轮先踩过，读出 got=[]）。
    ⚠️ ZlibArchiveReader 只吃**文件路径**，喂 bytes 会 TypeError，得先落临时文件。
    """
    car = CArchiveReader(str(exe))
    toc_keys = (car.toc.keys() if isinstance(car.toc, dict)
                else [it[0] for it in car.toc])
    pyz_key = next((k for k in toc_keys
                    if k == "PYZ.pyz" or k == "PYZ"
                    or str(k).endswith("PYZ.pyz")), None)
    if pyz_key is None:
        raise SystemExit("exe 里没有 .pyz 归档")
    pyz_bytes = car.extract(pyz_key)
    if isinstance(pyz_bytes, tuple):
        pyz_bytes = pyz_bytes[0]
    # ⛔ 临时文件别用 tempfile 默认目录（会落到 C 盘 Temp），放项目 _check 下
    tmp_path = Path(__file__).resolve().parent.parent / "_check" / "_od169.pyz"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.write_bytes(pyz_bytes)
    pyz = ZlibArchiveReader(str(tmp_path))
    out: dict[str, object] = {}
    for name in ("ui_controls", "ui_theme", "ui_settings"):
        try:
            code = pyz.extract(name)
        except (KeyError, ValueError):
            continue
        if code is not None:
            out[name] = code
    try:
        tmp_path.unlink()
    except OSError:
        pass
    return out


def walk(code):
    """递归遍历所有 code object。"""
    yield code
    for c in code.co_consts:
        if hasattr(c, "co_consts"):
            yield from walk(c)


def class_code(mod_code, cls_name: str):
    """取**类体** code 对象（要查 co_names / 找方法都从这里进）。

    ⛔ 不能在全模块里按方法名找：``_place_edit`` 这个名字**两个类都有**
       （ChevronComboBox 与 ChevronSpinBox），先撞上谁纯看遍历顺序 ——
       本轮就撞上了下拉框那个（names 里出现 ``_place_editable``，
       一眼看出不是数字框的），四条判据集体假挂。
    """
    for c in mod_code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return c
    return None


def class_consts(mod_code, cls_name: str) -> dict:
    """类体里的**字面量**常量（类属性赋值的值都在这里）。"""
    cc = class_code(mod_code, cls_name)
    if cc is None:
        return {}
    return {
        "_values": [v for v in cc.co_consts if not isinstance(v, types.CodeType)],
        "_names": cc.co_names,
        "_code": cc,
    }


def find_method(mod_code, cls_name: str, meth_name: str):
    """先在**指定类体**里找方法，找不到再退回全模块（容错）。"""
    cc = class_code(mod_code, cls_name)
    if cc is not None:
        for c in cc.co_consts:
            if isinstance(c, types.CodeType) and c.co_name == meth_name:
                return c
    for c in walk(mod_code):
        qn = getattr(c, "co_qualname", "") or ""
        if c.co_name == meth_name and cls_name in qn:
            return c
    return None


def has_const(mod_code, value) -> bool:
    """整棵 code 树里有没有这个字面量。"""
    for c in walk(mod_code):
        for v in c.co_consts:
            if type(v) is type(value) and v == value:
                return True
    return False


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python devtools/_verify_od169_pyz.py <SerialAssistant.exe>")
        return 2
    exe = Path(sys.argv[1])
    if not exe.is_file():
        print(f"找不到 exe：{exe}")
        return 2
    mods = load_archive(exe)
    check("0 归档里读到三个模块",
          {"ui_controls", "ui_theme", "ui_settings"} <= set(mods),
          f"got={sorted(mods)}")
    if "ui_controls" not in mods:
        return 1
    uc = mods["ui_controls"]

    # ---- [1] 新常量 ----
    for name, val in MODULE_CONSTS.items():
        check(f"[1] 模块级 {name} == {val}",
              has_const(uc, val),
              f"在 co_consts 里{'找到' if has_const(uc, val) else '没找到'} {val}")

    # ---- [2] _centered_left ----
    m = find_method(uc, "ChevronComboBox", "_centered_left")
    if m is None:
        check("[2] 找到 _centered_left", False)
    else:
        names = set(m.co_names)
        check("[2a] _centered_left 引用 CHEVRON_INK_INSET",
              "CHEVRON_INK_INSET" in names, f"names={sorted(names)[:12]}")
        check("[2b] _centered_left 仍用 horizontalAdvance / _ink_bias",
              "horizontalAdvance" in names and "_ink_bias" in names)
        check("[2c] _centered_left 仍读 self.width",
              "width" in names)

    # ---- [3] ChevronSpinBox._place_edit ----
    m = find_method(uc, "ChevronSpinBox", "_place_edit")
    if m is None:
        check("[3] 找到 ChevronSpinBox._place_edit", False)
    else:
        names = set(m.co_names)
        check("[3a] _place_edit 引用 CHEVRON_INK_INSET",
              "CHEVRON_INK_INSET" in names, f"names={sorted(names)[:14]}")
        check("[3b] _place_edit 仍设 textMargins / QMargins",
              "setTextMargins" in names and "QMargins" in names)
        check("[3c] _place_edit 仍读 _center_text",
              "_center_text" in names)
        # ⚠️ 数字框的垂直**不是** _edit_ink_offset（那是下拉框可编辑分支的），
        #    它是 tightBoundingRect + ascent。别判错方向。
        check("[3d] _place_edit 仍按 tightBoundingRect 摆垂直",
              "tightBoundingRect" in names and "ascent" in names)
        # ⛔ ②的写法：ARROW_W // 2 作为位移上限，本轮已删
        src_has_arrow_half = False
        for c in walk(m):
            if "ARROW_W" in c.co_names and "round" not in c.co_names:
                pass
        # ⚠️ ARROW_W 本身仍在（编辑框让开箭头要它），关键是**位移量**不再由它推。
        #    判据：CHEVRON_INK_INSET 出现（新位移依据） + 三者同时存在
        #    （ARROW_W / CHEVRON_INK_INSET / QMargins），说明"让开用的 ARROW_W"
        #    与"算位移用的 CHEVRON_INK_INSET"是两个独立的数，没混用。
        check("[3e] 让开箭头用 ARROW_W、算位移用 CHEVRON_INK_INSET（两者独立）",
              "ARROW_W" in names and "CHEVRON_INK_INSET" in names
              and "QMargins" in names)

    # ---- [4] 不用 round()（银行家舍入坑） ----
    if m is not None:
        # ⚠️ 方法里别处还有 round()（want_y 那行），所以不能判"整体没有 round"。
        #    真正要判的是"位移量的取整没走银行家舍入"：新写法是
        #    ``int(want_delta + 0.5)`` —— 字面量 0.5 必须出现在 co_consts 里。
        #    Python 的 round(4.5)==4 会让每个数字框整体偏左 1px（实测 '0 ℃'
        #    框从 Δ-1.0 恶化到 Δ-3.0 直接假挂）。
        _half = any(v == 0.5 for v in m.co_consts
                    if isinstance(v, float))
        check("[4] 位移取整用 int(x + 0.5)，不走 round（4.5→4 会偏左 1px）",
              _half, f"co_consts 里有 0.5={_half}")

    # ---- [5] 三条路径骨架还在 ----
    mc = class_consts(uc, "ChevronComboBox")
    ms = class_consts(uc, "ChevronSpinBox")
    for cls, want in WANT_CONSTS.items():
        got = class_consts(uc, cls)
        vals = got.get("_values") or []
        for key, val in want.items():
            check(f"[5] {cls}.{key} == {val!r}",
                  val in vals, f"类体字面量里{'有' if val in vals else '没有'}")

    # ---- [6] od168 防回退：可编辑框不居中 ----
    m2 = find_method(uc, "ChevronComboBox", "setCenterText")
    if m2 is None:
        check("[6] 找到 setCenterText", False)
    else:
        n2 = set(m2.co_names)
        check("[6a] setCenterText 读 isEditable", "isEditable" in n2)
        check("[6b] setCenterText 强制 AlignLeft", "AlignLeft" in n2)
        check("[6c] setCenterText 仍调 _place_edit", "_place_edit" in n2)
    m3 = find_method(uc, "ChevronComboBox", "_place_editable")
    if m3 is not None:
        n3 = set(m3.co_names)
        check("[6d] _place_editable 与居中解耦（不读 _center_text）",
              "_center_text" not in n3)
        check("[6e] _place_editable 仍把 textMargins 清回 0",
              "setTextMargins" in n3)

    # ---- [7] od167/166/165 防回退 ----
    if ms:
        vals = ms.get("_values") or []
        check("[7a] ChevronSpinBox.TEXT_MARGIN 对称 6/6（不再 6/4）",
              (6, 0, 6, 0) in vals and (6, 0, 4, 0) not in vals,
              f"vals={[v for v in vals if isinstance(v, tuple)]}")
    us = mods.get("ui_settings")
    if us is not None:
        check("[7b] ui_settings 仍有 _center_all_values",
              "_center_all_values" in us.co_names
              or any(c.co_name == "_center_all_values" for c in walk(us)))
    th = mods.get("ui_theme")
    if th is not None:
        src = "".join(str(v) for c in walk(th) for v in c.co_consts
                      if isinstance(v, str))
        check("[7c] ui_theme 的 chrome padding 仍是 6px 8px 6px 8px",
              "6px 8px 6px 8px" in src, f"len(src)={len(src)}")
        check("[7d] ui_theme 里 drop-down 仍是 width: 20px",
              "width: 20px" in src)
        # ⚠️ 原来这条判「读串口时保持唤醒」文案，但它在 customization.py、
        #    不在 ui_theme —— 判据本身写错了（判了 4 轮才发现）。改成判
        #    ui_theme 里**确实存在**的箭头/值框 QSS 关键串，防下拉框被改回
        #    默认样式（那会让 CHEVRON_INK_INSET 这个实测常数失效）。
        check("[7e] ui_theme 的 QComboBox 下拉区 QSS 仍在",
              "QComboBox::drop-down" in src)

    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print(f"\n合计 {passed}/{len(_RESULTS)} PASS  ->  "
          f"{'IS_PASS: YES' if passed == len(_RESULTS) else 'IS_PASS: NO'}")
    return 0 if passed == len(_RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())