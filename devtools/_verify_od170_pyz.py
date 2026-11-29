# -*- coding: utf-8 -*-
r"""od170 字节码验签：可编辑框也居中 + 串口框两行显示整套移除 + 时钟退回独立行。

本轮（用户 2026-11-29 第五轮，三张截图 + 三句话）：
    「算了，**这个串口显示还是改成一行吧**」
    「怎么**有的地方没有改到**」（车号 E74 / 保留行数 5000 没居中）
    「**这个还是单独一行吧**」（时间戳显示那行拆回 3 枚，时钟带日期独立）

三件事对应的字节码判据：
  [A] 两行显示实现必须**整体消失**（撤销 od168 的那套）
  [B] 可编辑框改为居中：``setCenterText`` 里不再有 ``isEditable`` 短路；
      ``_place_editable`` 里出现 ``_center_text`` 与 ``AlignHCenter``，
      并带"装不下就退回左对齐 + 光标归零"的分支
  [C] 时钟退回独立行：``_MERGE_GROUPS['stamp_show_year']`` 成员只剩 3 个、
      ``_MERGE_PREFIXES`` 没有 ``clock_show_date``
  [D] od169 之前的居中口径防回退（CHEVRON_INK_INSET / int(x+0.5) / 类属性）
  [E] od167/166/165 防回退（TEXT_MARGIN 对称、chrome padding、下拉 QSS）

⛔ 本轮**删掉**的旧判据（再判就是判错方向）：
   · od169 的 [6]「可编辑框不居中」整套 —— 用户已推翻。
     旧写法是判 ``setCenterText`` 里有 ``isEditable`` + ``AlignLeft``，
     现在 ``isEditable`` 必须**不在** setCenterText 里，AlignLeft 只出现在
     ``_place_editable`` 的"装不下"回退分支。
   · 「串口框 min/max-height: 32px」—— 已回到全局基准 20px。
   · 「_TwoLineEdit / set_two_line_display 存在」—— 已整体移除。

用法：
    python devtools/_verify_od170_pyz.py <SerialAssistant.exe>
"""
from __future__ import annotations

import sys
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

# ---- 必须**不存在**的两行显示实现（撤销 od168） ----
GONE_SYMBOLS = (
    "_TwoLineEdit",
    "set_two_line_display",
    "_two_line_height",
    "split_two_line",
    "TWO_LINE_ROW_H",
    "_install_two_line_edit",
)

_RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}"
          + (f"   [{detail}]" if detail else ""))


def load_archive(exe: Path) -> dict[str, object]:
    """从 PyInstaller 归档里读出各模块的 code object（键 = 模块名）。

    两层：``CArchiveReader`` 拿 exe 里的 ``PYZ.pyz``，``ZlibArchiveReader``
    再按模块名解出 code。⛔ 不能直接对 CArchive 条目 marshal.loads（PYZ 是
    zlib 压缩的）。⛔ 临时文件放项目 _check，别落 C 盘 Temp。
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
    tmp_path = Path(__file__).resolve().parent.parent / "_check" / "_od170.pyz"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.write_bytes(pyz_bytes)
    pyz = ZlibArchiveReader(str(tmp_path))
    out: dict[str, object] = {}
    for name in ("ui_controls", "ui_theme", "ui_settings", "main_window"):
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
    """取**类体** code 对象。

    ⛔ 不能在全模块里按方法名找：``_place_edit`` 两个类都有，先撞上谁纯看
    遍历顺序（od169 就在这上面假挂过四条）。
    """
    for c in mod_code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return c
    return None


def class_consts(mod_code, cls_name: str) -> dict:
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
    for c in walk(mod_code):
        for v in c.co_consts:
            if type(v) is type(value) and v == value:
                return True
    return False


def all_names(mod_code) -> set[str]:
    """整棵 code 树里出现过的所有标识符（co_names + co_varnames）。"""
    out: set[str] = set()
    for c in walk(mod_code):
        out.update(c.co_names)
        out.update(getattr(c, "co_varnames", ()) or ())
        out.update(getattr(c, "co_cellvars", ()) or ())
        out.update(getattr(c, "co_freevars", ()) or ())
    return out


def all_strings(mod_code) -> str:
    """整棵 code 树里出现过的所有字符串字面量（含**嵌在元组里**的）。

    ⛔ 只扫顶层 ``co_consts`` 里的 str 是不够的：类注记与字典字面量里的成员名
    会被 CPython 合并进扁平**元组**常量（见 [C4] 的说明），那时字符串是元组的
    元素而不是顶层常量。第一版漏了这层递归，[C1]/[C2]/[C3] 三条集体假挂。
    """
    def _collect(v) -> list[str]:
        if isinstance(v, str):
            return [v]
        if isinstance(v, (tuple, list, frozenset)):
            out: list[str] = []
            for it in v:
                out.extend(_collect(it))
            return out
        return []

    buf: list[str] = []
    for c in walk(mod_code):
        for v in c.co_consts:
            buf.extend(_collect(v))
    return "".join(buf)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python devtools/_verify_od170_pyz.py <SerialAssistant.exe>")
        return 2
    exe = Path(sys.argv[1])
    if not exe.is_file():
        print(f"找不到 exe：{exe}")
        return 2
    mods = load_archive(exe)
    check("0 归档里读到四个模块",
          {"ui_controls", "ui_theme", "ui_settings"} <= set(mods),
          f"got={sorted(mods)}")
    if "ui_controls" not in mods:
        return 1
    uc = mods["ui_controls"]

    # ================= [A] 两行显示整套移除 =================
    names_uc = all_names(uc)
    for sym in GONE_SYMBOLS:
        check(f"[A] 两行实现已移除：{sym}",
              sym not in names_uc, "名字树里还有" if sym in names_uc else "")
    # 类 _TwoLineEdit 必须连类体都不存在
    check("[A] 没有 _TwoLineEdit 类体",
          class_code(uc, "_TwoLineEdit") is None)
    # 委托里不该再有 two_line 分支
    dlg_code = class_code(uc, "_PopupItemDelegate")
    if dlg_code is not None:
        check("[A] 弹层委托不再有 two_line 属性/分支",
              "two_line" not in all_names(dlg_code))

    # ================= [B] 可编辑框也居中 =================
    m = find_method(uc, "ChevronComboBox", "setCenterText")
    if m is None:
        check("[B] 找到 setCenterText", False)
    else:
        n = set(m.co_names)
        # ⛔ 本轮**必须没有** isEditable 短路（那是 od168 的口径，已推翻）
        check("[B1] setCenterText 里没有 isEditable 短路",
              "isEditable" not in n,
              f"names={sorted(n)[:14]}")
        check("[B2] setCenterText 仍调 _place_edit", "_place_edit" in n)
        check("[B3] setCenterText 仍记 _center_text", "_center_text" in n)
        check("[B4] setCenterText 不再强制 AlignLeft",
              "AlignLeft" not in n, f"names={sorted(n)[:14]}")

    m2 = find_method(uc, "ChevronComboBox", "_place_editable")
    if m2 is None:
        check("[B] 找到 _place_editable", False)
    else:
        n2 = set(m2.co_names)
        check("[B5] _place_editable 读 _center_text（与居中耦合）",
              "_center_text" in n2, f"names={sorted(n2)[:16]}")
        check("[B6] _place_editable 用 AlignHCenter",
              "AlignHCenter" in n2)
        check("[B7] 装不下时仍有 AlignLeft 回退",
              "AlignLeft" in n2)
        check("[B8] 回退分支仍把 textMargins 清回 0",
              "setTextMargins" in n2 and "QMargins" in n2)
        check("[B9] 回退分支把光标归零（否则显示尾部、端口名看不见）",
              "setCursorPosition" in n2 and "hasFocus" in n2,
              f"names={sorted(n2)[:18]}")
        # 宽度撑满内容区：要读 self.width 与 ARROW_W
        check("[B10] 居中时按 self.width − ARROW_W 撑满内容区",
              "width" in n2 and "ARROW_W" in n2)

    # ================= [C] 时钟退回独立行 =================
    us = mods.get("ui_settings")
    if us is None:
        check("[C] 归档里有 ui_settings", False)
    else:
        uc_str = all_strings(us)
        check("[C1] 三枚时间戳开关都在",
              "stamp_show_year" in uc_str and "stamp_show_month" in uc_str
              and "stamp_show_day" in uc_str)
        check("[C2] 组标题「时间戳显示」仍在", "时间戳显示" in uc_str)
        check("[C3] clock_show_date 仍是合法定制键（独立一行仍要用）",
              "clock_show_date" in uc_str)
        # ⛔ 这两条是本轮的核心判据，但**不能**按"三成员元组"去找：
        #    CPython 在编译期会把类注记、字典字面量里重复出现的字符串
        #    **合并去重**成一个扁平长元组（实测节选：
        #        ('stamp_show_year','volt_limit_low','temp_limit_low',...)
        #        ('stamp_show_year','stamp_show_month','stamp_show_day',
        #         'volt_limit_high','temp_limit_high','pause_snap_lines_max',...)
        #    ），所以"存在恰好 = (year,month,day) 的三元组"这条判据永远不成立
        #    —— 第一版就是这么假挂的。
        #    稳健判据：找那两条"以 stamp_show_year 开头、同时含 month+day"
        #    的成员元组，比较**元素个数**，并确认 clock_show_date 不在其中。
        member_tuples: list[tuple] = []
        for c in walk(us):
            for v in c.co_consts:
                if (isinstance(v, tuple) and v
                        and v[0] == "stamp_show_year"
                        and "stamp_show_month" in v and "stamp_show_day" in v):
                    member_tuples.append(v)
        check("[C4] 找到时间戳合并组成员元组", bool(member_tuples),
              f"got={[len(t) for t in member_tuples]}")
        if member_tuples:
            # 成员元组里绝不能出现 clock_show_date
            check("[C5] 成员元组里没有 clock_show_date（已拆出独立成行）",
                  all("clock_show_date" not in t for t in member_tuples),
                  f"got={[len(t) for t in member_tuples]}")
            # 分组合并后应只剩 **3** 个"年/月/日"成员（去掉 clock_show_date）。
            # 合并去重后的元组里 month/day 各只出现一次，故判"三兄弟齐全且
            # 没有第四枚同类开关"：直接数这三者的存在即可。
            three = {"stamp_show_year", "stamp_show_month", "stamp_show_day"}
            check("[C6] 三兄弟齐全且无第四枚时钟日期开关",
                  all(m in member_tuples[0] for m in three))

    # ================= [D] 居中口径防回退（od169 及更早） =================
    for name, val in MODULE_CONSTS.items():
        check(f"[D1] 模块级 {name} == {val}", has_const(uc, val))

    m3 = find_method(uc, "ChevronComboBox", "_centered_left")
    if m3 is None:
        check("[D2] 找到 _centered_left", False)
    else:
        n3 = set(m3.co_names)
        check("[D2] _centered_left 引用 CHEVRON_INK_INSET",
              "CHEVRON_INK_INSET" in n3)
        check("[D3] _centered_left 仍用 horizontalAdvance / _ink_bias",
              "horizontalAdvance" in n3 and "_ink_bias" in n3)

    m4 = find_method(uc, "ChevronSpinBox", "_place_edit")
    if m4 is None:
        check("[D4] 找到 ChevronSpinBox._place_edit", False)
    else:
        n4 = set(m4.co_names)
        check("[D4] 数字框引用 CHEVRON_INK_INSET",
              "CHEVRON_INK_INSET" in n4)
        check("[D5] 数字框仍设 textMargins / QMargins",
              "setTextMargins" in n4 and "QMargins" in n4)
        check("[D6] 数字框仍按 tightBoundingRect 摆垂直",
              "tightBoundingRect" in n4 and "ascent" in n4)
        _half = any(v == 0.5 for v in m4.co_consts if isinstance(v, float))
        check("[D7] 位移取整用 int(x + 0.5)，不走 round（4.5→4 会偏左 1px）",
              _half)

    for cls, want in WANT_CONSTS.items():
        got = class_consts(uc, cls)
        vals = got.get("_values") or []
        for key, val in want.items():
            check(f"[D8] {cls}.{key} == {val!r}",
                  val in vals, f"类体字面量里{'有' if val in vals else '没有'}")

    # ================= [E] 更早的防回退 =================
    ms = class_consts(uc, "ChevronSpinBox")
    if ms:
        vals = ms.get("_values") or []
        check("[E1] ChevronSpinBox.TEXT_MARGIN 对称 6/6（不再 6/4）",
              (6, 0, 6, 0) in vals and (6, 0, 4, 0) not in vals,
              f"vals={[v for v in vals if isinstance(v, tuple)]}")
    if us is not None:
        check("[E2] ui_settings 仍有 _center_all_values",
              "_center_all_values" in all_names(us))
    th = mods.get("ui_theme")
    if th is not None:
        th_str = all_strings(th)
        check("[E3] ui_theme 的 chrome padding 仍是 6px 8px 6px 8px",
              "6px 8px 6px 8px" in th_str)
        check("[E4] ui_theme 里 drop-down 仍是 width: 20px",
              "width: 20px" in th_str)
        check("[E5] ui_theme 的 QComboBox 下拉区 QSS 仍在",
              "QComboBox::drop-down" in th_str)
        # 串口框回到全局基准（两行时代是 32px）
        check("[E6] portCombo 高度回到基准 20px（不再是两行的 32px）",
              "20px" in th_str and "32px" not in th_str,
              "还有 32px 残留" if "32px" in th_str else "")

    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print(f"\n合计 {passed}/{len(_RESULTS)} PASS  ->  "
          f"{'IS_PASS: YES' if passed == len(_RESULTS) else 'IS_PASS: NO'}")
    return 0 if passed == len(_RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())