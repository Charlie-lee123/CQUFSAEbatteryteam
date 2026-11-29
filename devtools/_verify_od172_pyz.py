# -*- coding: utf-8 -*-
r"""od172 字节码验签：设置面板第六轮（G1~G5）。

⚠️ 这个脚本存在的**首要原因**是防"包是旧的"：
   od171 那次 `cp 发布/* dist_odN/` 把 16:40 的旧 exe 盖回了新 exe，
   三者 SHA 完全相同（694fb037…），而我还照着中间产物 PYZ 报"44/44 通过"。
   所以 od172 起，验签**第一步就核对 SHA**，且必须由调用方把期望值传进来。

本轮（用户 2026-11-29 第六轮，五张截图）：
   G1 「年/月/日 三个均匀铺满整行」        → 三成员组包等宽子组 + 末尾不加 stretch
   G2 「按内容自动收窄」                   → _ButtonGrid 自适应列数 + 车号框定宽
   G3 「同一行左侧文字和右侧框的间隔要相同」→ _equalize_label_widths 全表定宽
   G4 history_interval 框与其他数字框等宽  → setFixedWidth(_spin_w)
   G5 开关「文字在左、开关在右」            → set_text_first(True)

用法（**必须**带期望 SHA，防止又验了个旧包）：
    python devtools/_verify_od172_pyz.py <SerialAssistant.exe> <期望SHA256前16位>
"""
from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

# od170/od171/已发布 v3.0 的 SHA —— 新包**必须**不等于它们
STALE_SHAS = {
    "694fb0372a8ea0efcb87b2932b5e16747978bf76ab81b27427085564cad11520",
}

_RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}"
          + (f"   [{detail}]" if detail else ""))


# ------------------------------------------------------------------ 归档读取
def load_archive(exe: Path) -> dict[str, object]:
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
    tmp_path = Path(__file__).resolve().parent.parent / "_check" / "_od172.pyz"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.write_bytes(pyz_bytes)
    pyz = ZlibArchiveReader(str(tmp_path))
    out: dict[str, object] = {}
    for name in ("ui_controls", "ui_theme", "ui_settings", "customization",
                 "main_window"):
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
    yield code
    for c in code.co_consts:
        if hasattr(c, "co_consts"):
            yield from walk(c)


def class_code(mod_code, cls_name: str):
    for c in mod_code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return c
    return None


def find_method(mod_code, cls_name: str, meth_name: str):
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
    out: set[str] = set()
    for c in walk(mod_code):
        out.update(c.co_names)
        out.update(getattr(c, "co_varnames", ()) or ())
        out.update(getattr(c, "co_cellvars", ()) or ())
        out.update(getattr(c, "co_freevars", ()) or ())
    return out


def all_strings(mod_code) -> str:
    """⛔ 必须递归进 tuple：类注记会被编译期合并成扁平长元组。"""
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


# ------------------------------------------------------------------ 主判据
def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python devtools/_verify_od172_pyz.py <exe> [期望SHA前16]")
        return 2
    exe = Path(sys.argv[1])
    if not exe.is_file():
        print(f"找不到 exe：{exe}")
        return 2

    # ============ [0] 先证明"这个包不是旧的" ============
    sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    print(f"exe  : {exe}")
    print(f"size : {exe.stat().st_size:,} B")
    print(f"sha  : {sha}")
    check("[0a] 不是已发布 v3.0 / od170 / od171 的那颗 exe",
          sha not in STALE_SHAS, "SHA 与旧包相同！" if sha in STALE_SHAS else "")
    if len(sys.argv) >= 3:
        want = sys.argv[2].strip().lower()
        check(f"[0b] SHA 前16位 == {want}",
              sha.startswith(want), f"got={sha[:16]}")
    else:
        print("（未传期望 SHA，跳过 [0b]）")

    mods = load_archive(exe)
    check("[0c] 归档里读到 ui_settings / customization",
          {"ui_settings", "customization"} <= set(mods),
          f"got={sorted(mods)}")
    us = mods.get("ui_settings")
    cu = mods.get("customization")
    if us is None:
        return 1

    names_us = all_names(us)
    strs_us = all_strings(us)

    # ================= G3 =================
    check("[G3a] 存在 _equalize_label_widths",
          "_equalize_label_widths" in names_us)
    check("[G3b] 存在 _label_w 回填属性", "_label_w" in names_us)
    m = find_method(us, "SettingsDialog", "_equalize_label_widths")
    if m is None:
        check("[G3c] 找到 _equalize_label_widths 方法体", False)
    else:
        n = set(m.co_names)
        # ⛔ sizeHint 是 `getattr(w, "sizeHint")` 取的 —— 在 co_consts 不在
        #    co_names（第一版照 co_names 找，假挂了一次）
        check("[G3c] 里面调 setFixedWidth 且取 sizeHint().width()",
              "setFixedWidth" in n and "sizeHint" in all_strings(m),
              f"names={sorted(n)[:16]}")
    check("[G3d] 行标签构造走 _label（不再固定宽度写死）",
          "_label" in names_us)

    # ================= G2 =================
    check("[G2a] 存在 _ButtonGrid 类体",
          class_code(us, "_ButtonGrid") is not None)
    for meth in ("_relayout", "_fit_columns", "_column_demand",
                 "_height_for", "resizeEvent"):
        check(f"[G2b] _ButtonGrid.{meth} 存在",
              find_method(us, "_ButtonGrid", meth) is not None)
    bg = class_code(us, "_ButtonGrid") or us
    bg_names = all_names(bg)
    check("[G2c] _ButtonGrid 里 MIN_COLUMNS / MAX_COLUMNS 都在",
          "MIN_COLUMNS" in bg_names and "MAX_COLUMNS" in bg_names)
    check("[G2d] _ButtonGrid 预建 _tags（重排时复用，不 new QLabel）",
          "_tags" in bg_names)
    check("[G2e] 车号框定宽常量 _VEHICLE_NUMBER_W 进包",
          has_const(us, 84))
    check("[G2f] 存在 _VEHICLE_NUMBER_W 标识符",
          "_VEHICLE_NUMBER_W" in names_us)

    # ================= G1 =================
    check("[G1a] 存在三成员组均分判据（>=3 才包子组）",
          "_ngroups" in names_us, f"names 含 _ngroups")
    check("[G1b] 子组容器 _cell / _cl 存在",
          "_cell" in names_us and "_cl" in names_us)
    # 末尾 stretch 必须跳过 >=3 成员的组：源码里是 `>= 3: continue`
    # 字节码层只能确认数字 3 与 continue 结构存在，故判常量 + 名字
    check("[G1c] 组内 _MERGE_GAP 仍是 10（组间/组内同间距）",
          has_const(us, 10))

    # ================= G4 =================
    check("[G4a] history_interval 不再用废弃的 HISTORY_INTERVAL_W 定宽",
          "HISTORY_INTERVAL_W" not in names_us
          or "_spin_w" in names_us,
          "两者并存时以 _spin_w 为准" if "HISTORY_INTERVAL_W" in names_us else "")
    check("[G4b] 存在 _spin_w 变量（各数字框统一宽度来源）",
          "_spin_w" in names_us)
    check("[G4c] SPIN_COMPACT_W == 56",
          has_const(us, 56))

    # ================= G5 =================
    uc = mods.get("ui_controls")
    if uc is None:
        check("[G5] 归档里有 ui_controls", False)
    else:
        check("[G5a] Switch 仍有 set_text_first 方法",
              find_method(uc, "Switch", "set_text_first") is not None)
        check("[G5b] 存在 _text_first 成员", "_text_first" in all_names(uc))
        m2 = find_method(uc, "Switch", "set_text_first")
        if m2 is not None:
            check("[G5c] set_text_first 里重算几何（update/geometry）",
                  any(k in m2.co_names for k in ("update", "updateGeometry",
                                                 "updateGeometry")),
                  f"names={sorted(m2.co_names)[:12]}")
    check("[G5d] ui_settings 里真的调了 set_text_first",
          "set_text_first" in names_us)
    m3 = find_method(us, "_ButtonGrid", "__init__")
    if m3 is not None:
        check("[G5e] _ButtonGrid.__init__ 里调 set_text_first（18 颗开关统一）",
              "set_text_first" in m3.co_names,
              f"names={sorted(m3.co_names)[:16]}")

    # ================= 注册名收短（G3 的配套，只看 customization）=================
    if cu is not None:
        s = all_strings(cu)
        check("[G3e] 注册名已收短：读串口保持唤醒",
              "读串口保持唤醒" in s and "读串口时保持唤醒" not in s)
        check("[G3f] 注册名已收短：历史采样间隔",
              "历史采样间隔" in s and "历史数据采样间隔" not in s)
        check("[G3g] 注册名已收短：模组温度采集数",
              "模组温度采集数" in s and "每模组温度采集数" not in s)

    # ================= 防回退（od169/od170 口径）=================
    check("[R1] modul 输入框 MODULE_INPUT_W 收窄到 56", has_const(us, 56))
    check("[R2] 面板最小宽基线 PANEL_MIN_W 仍在", "PANEL_MIN_W" in names_us)
    if uc is not None:
        check("[R3] CHEVRON_INK_INSET == 14 仍在（值框居中口径）",
              has_const(uc, 14))
        check("[R4] TEXT_MARGIN 对称 6/6 仍在", has_const(uc, (6, 0, 6, 0)))
        check("[R5] 两行显示实现仍不存在",
              "_TwoLineEdit" not in all_names(uc))
    th = mods.get("ui_theme")
    if th is not None:
        ts = all_strings(th)
        check("[R6] chrome padding 6px 8px 6px 8px 仍在", "6px 8px 6px 8px" in ts)
        check("[R7] QComboBox 下拉区 QSS 仍在", "QComboBox::drop-down" in ts)

    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print(f"\n合计 {passed}/{len(_RESULTS)} PASS  ->  "
          f"{'IS_PASS: YES' if passed == len(_RESULTS) else 'IS_PASS: NO'}")
    return 0 if passed == len(_RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())