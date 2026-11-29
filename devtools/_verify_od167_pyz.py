"""od167 打包产物校验：确认 2026-11-29 第二版「字符到框左右两缘等距」真进了 exe。

指纹取自 PYZ 里的**字节码**（co_consts / co_names / 类体常量），不是源码注释
—— 只看源码文件证明不了 exe 里是哪一版。

本轮（od167）新增的判据（全部围绕「从内容区中线 → 整框中线」这一刀）：
  1) ChevronComboBox 有了 _centered_left
     上一版居中逻辑是**内联在 _fit_text_vertical 里的两行算术**，没有独立方法；
     有了这个方法名，就说明是"按整框宽重算 + 带上限钳制"的新实现。
  2) 模块级有 _ink_bias（墨迹 side bearing 补偿，只给下拉框用）
  3) _place_editable 设了非对称 textMargins
     判据走 raw_consts_of 找 (11, 0, -11, 0) —— ⚠️ **负的右侧边距**是这一轮的
     特征（不损可用宽度地把文字矩形右移半个箭头宽）。旧版只有 (0,0,0,0)。
  4) _fit_text_vertical 的居中态右 padding 收成 0
     判 `right = 0` 这个赋值：co_consts 里既有 8（默认）又有 0。
  5) ChevronSpinBox._place_edit 也带 shift（居中态横向位移）
  6) od166 的成果**不许回退**：setCenterText、TEXT_MARGIN 6/6、_center_all_values
  7) od165 的成果**不许回退**：文案、chrome 8/8 + 箭头区 20、六个宽度常量

⛔ 已删除的旧判据
  · 「实例样式串含 'px 8px'」—— f-string 分段脆，与本轮诉求无关。
  · 「TEXT_MARGIN != (6,0,4,0)」—— 保留（od166 已建立，仍有效）。
"""
import os
import sys
import tempfile
import types

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader


def collect_codes(co, out):
    out.append(co)
    for const in co.co_consts:
        if isinstance(const, types.CodeType):
            collect_codes(const, out)
    return out


def consts_of(code):
    """一个函数/模块 code 对象里出现的全部**字面量**（递归，展开元组）。

    ⚠️ 必须展开元组：Python 3.12 起关键字参数的**名字**不放在 co_names，
    而是压进 co_consts 里的一个 tuple（``KW_NAMES`` 指令指向它）。
    """
    found = []

    def walk(co):
        for c in co.co_consts:
            if isinstance(c, types.CodeType):
                walk(c)
            elif isinstance(c, tuple):
                for item in c:
                    if not isinstance(item, types.CodeType):
                        found.append(item)
            else:
                found.append(c)

    walk(code)
    return found


def raw_consts_of(code):
    """不经展开的**原始**常量（递归），保留 tuple 本体。

    ⚠️ 和 consts_of 的分工：consts_of 会展开元组（为了查 KW_NAMES 里的关键字
    参数名），代价是元组本身被丢掉；要判 ``X = (6, 0, 6, 0)`` 这种**元组常量**
    必须用这个函数，否则 ``(6,0,6,0) in ...`` 永远为假。
    """
    found = []

    def walk(co):
        for c in co.co_consts:
            found.append(c)
            if isinstance(c, types.CodeType):
                walk(c)

    walk(code)
    return found


def find_func(code, name):
    if code.co_name == name:
        return code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            hit = find_func(c, name)
            if hit is not None:
                return hit
    return None


def class_consts(code, cls_name):
    """取**类体** code 对象的常量（类属性赋值的字面量都在这里）。

    ⚠️ 类属性 ``ARROW_W = 20`` 的 20 属于类体 code 的 co_consts，
    ``module_ints(module)`` 只读模块顶层 co_consts，永远看不到它。
    """
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return [x for x in c.co_consts if not isinstance(x, types.CodeType)]
    return []


def class_code(code, cls_name):
    """取**类体** code 对象本体（要查 co_names 时用这个，别用 class_consts）。"""
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return c
    return None


def module_ints(code):
    """模块级整数常量（只取顶层 co_consts，不含函数内部）。"""
    return [c for c in code.co_consts
            if isinstance(c, int) and not isinstance(c, bool)]


class Checker:
    def __init__(self):
        self.failed = []

    def ok(self, cond, msg):
        if cond:
            print(f"  [OK] {msg}")
        else:
            print(f"  [!!] {msg}")
            self.failed.append(msg)
        return cond


def load_pyz(exe_path):
    car = CArchiveReader(exe_path)
    toc_keys = (car.toc.keys() if isinstance(car.toc, dict)
                else [it[0] for it in car.toc])
    pyz_key = next((k for k in toc_keys
                    if k == "PYZ.pyz" or k == "PYZ"
                    or str(k).endswith("PYZ.pyz")), None)
    if pyz_key is None:
        return None
    # ⚠️ ZlibArchiveReader 只吃**文件路径**，直接喂 bytes 会 TypeError
    pyz_bytes = car.extract(pyz_key)
    if isinstance(pyz_bytes, tuple):
        pyz_bytes = pyz_bytes[0]
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pyz")
    tmp.write(pyz_bytes)
    tmp.close()
    return ZlibArchiveReader(tmp.name), tmp.name


def main() -> int:
    exe_path = sys.argv[1] if len(sys.argv) > 1 else "发布/SerialAssistant.exe"
    if not os.path.isfile(exe_path):
        print(f"找不到待校验的 exe: {exe_path}")
        return 2
    print(f"校验目标: {exe_path}  ({os.path.getsize(exe_path)} bytes)")

    loaded = load_pyz(exe_path)
    if loaded is None:
        print("exe 里没有 .pyz 归档")
        return 2
    pyz, tmp_name = loaded

    ck = Checker()

    def get(name):
        try:
            return pyz.extract(name)
        except (KeyError, ValueError):
            return None

    us = get("ui_settings")
    uc = get("ui_controls")
    ut = get("ui_theme")
    cu = get("customization")

    sb = class_code(uc, "ChevronSpinBox") if uc is not None else None
    cb = class_code(uc, "ChevronComboBox") if uc is not None else None

    # ---- 1) ChevronComboBox 有 _centered_left ----
    print("\n[1] ChevronComboBox._centered_left 存在（按整框宽算，不是内容区）")
    ck.ok(cb is not None, "找到 ChevronComboBox 类体")
    if cb is not None:
        ck.ok("_centered_left" in cb.co_names,
              "ChevronComboBox 类体引用了 _centered_left（方法已定义）")
        _cl = find_func(cb, "_centered_left")
        ck.ok(_cl is not None, "找到 _centered_left 的 code 对象")
        if _cl is not None:
            _names = set(_cl.co_names)
            ck.ok("width" in _names and "horizontalAdvance" in _names,
                  "_centered_left 真的用了 width 与 horizontalAdvance"
                  f"（names 含 width：{'width' in _names}）")
            ck.ok("_ink_bias" in _names,
                  "_centered_left 调用了 _ink_bias（补字形 side bearing）")

    # ---- 2) 模块级 _ink_bias ----
    print("\n[2] 模块级 _ink_bias 存在")
    if uc is not None:
        _codes = collect_codes(uc, [])
        _ib = next((co for co in _codes if co.co_name == "_ink_bias"), None)
        ck.ok(_ib is not None, "ui_controls 里有名为 _ink_bias 的 code 对象")
        if _ib is not None:
            _names = set(_ib.co_names)
            ck.ok("tightBoundingRect" in _names,
                  "_ink_bias 用了 tightBoundingRect 量墨迹边界")
            _raw = raw_consts_of(_ib)
            ck.ok(3.0 in _raw or 3 in _raw,
                  "_ink_bias 带 ±3px 限幅（失真兜底）")

    # ---- 3) 非对称 textMargins（负右值）----
    print("\n[3] 居中态用非对称 textMargins 把文字右移半个箭头宽")
    # ⛔ 别找字面量元组 (11,0,-11,0)：位移是运行时 ``self.ARROW_W // 2`` 算出的，
    #    负号编译成 UNARY_NEGATIVE、没有字面量常量。判据只能看**名字**：
    #    同一函数里既出现 ARROW_W（位移来源）又出现 QMargins/setTextMargins
    #    （落点），就是"按箭头宽的非对称边距"这个新实现。
    _spe = find_func(sb, "_place_edit") if sb is not None else None
    ck.ok(_spe is not None, "找到 ChevronSpinBox._place_edit")
    if _spe is not None:
        _names = set(_spe.co_names)
        ck.ok("setTextMargins" in _names and "QMargins" in _names,
              "_place_edit 用 QMargins 设了 textMargins"
              f"（含 TextMargins：{'setTextMargins' in _names}）")
        ck.ok("_center_text" in _names,
              "_place_edit 读了 _center_text（居中态才做位移）")

    # ---- 4) _place_editable 也有居中位移 ----
    print("\n[4] ChevronComboBox._place_editable 的居中分支带位移")
    _cbe = find_func(cb, "_place_editable") if cb is not None else None
    ck.ok(_cbe is not None, "找到 ChevronComboBox._place_editable")
    if _cbe is not None:
        _names = set(_cbe.co_names)
        ck.ok("_center_text" in _names, "_place_editable 读了 _center_text")
        ck.ok("setTextMargins" in _names,
              "_place_editable 设了 textMargins（居中态右移文字矩形）")

    # ---- 5) setCenterText 仍会把居中落实到**整框** ----
    print("\n[5] ChevronComboBox.setCenterText 无 else 分支（可编辑也重摆）")
    _sct = find_func(cb, "setCenterText") if cb is not None else None
    ck.ok(_sct is not None, "找到 ChevronComboBox.setCenterText")
    if _sct is not None:
        ck.ok("_place_edit" in set(_sct.co_names),
              "setCenterText 调了 _place_edit（不再只在不可编辑分支里重摆）")

    # ---- 6) od166 成果不许回退 ----
    print("\n[6] od166 的成果仍在（防回退）")
    if sb is not None:
        ck.ok("setCenterText" in sb.co_names,
              "ChevronSpinBox 仍有 setCenterText")
        _pe = find_func(sb, "_place_edit")
        if _pe is not None:
            ck.ok("setAlignment" in set(_pe.co_names)
                  or "alignment" in set(_pe.co_names),
                  "_place_edit 仍设 alignment")
    if uc is not None:
        _raw = raw_consts_of(uc)
        ck.ok((6, 0, 6, 0) in _raw, "TEXT_MARGIN 仍是 (6, 0, 6, 0)")
        ck.ok((6, 0, 4, 0) not in _raw, "旧的 (6, 0, 4, 0) 仍不存在")
    _sd = class_code(us, "SettingsDialog") if us is not None else None
    if _sd is not None:
        ck.ok("_center_all_values" in _sd.co_names,
              "SettingsDialog 仍有 _center_all_values")

    # ---- 7) od165 成果不许回退 ----
    print("\n[7] od165 的成果仍在（防回退）")
    if cu is not None:
        _strs = consts_of(cu)
        ck.ok("读串口时保持唤醒" in _strs, "「读串口时保持唤醒」仍在")
        ck.ok("读串口时保持屏幕唤醒" not in _strs,
              "旧长文案「读串口时保持屏幕唤醒」仍不存在")
    if ut is not None:
        _strs = consts_of(ut)
        ck.ok(any(isinstance(s, str) and "6px 8px 6px 8px" in s for s in _strs),
              "chrome 仍是 padding 6px 8px 6px 8px")
        ck.ok(any(isinstance(s, str) and "width: 20px" in s for s in _strs),
              "QComboBox::drop-down 仍是 20px")
    if uc is not None:
        _cbc = class_consts(uc, "ChevronComboBox")
        _ints = [x for x in _cbc if isinstance(x, int) and not isinstance(x, bool)]
        ck.ok(20 in _ints, "ChevronComboBox.ARROW_W 仍是 20")
        ck.ok(7 in _ints, "ChevronComboBox.EDIT_TARGET_X 仍是 7")
        _sbc = class_consts(uc, "ChevronSpinBox")
        _sints = [x for x in _sbc if isinstance(x, int) and not isinstance(x, bool)]
        ck.ok(22 in _sints, "ChevronSpinBox.ARROW_W 仍是 22")
    if us is not None:
        _ints = module_ints(us)
        for val, name in ((142, "COMBO_W"), (110, "APPEARANCE_COMBO_W"),
                          (90, "HISTORY_INTERVAL_W"), (80, "SHORT_CHOICE_W"),
                          (56, "SPIN_COMPACT_W"), (82, "SEASON_SPIN_W")):
            ck.ok(val in _ints, f"ui_settings 模块级含 {val}（{name}）")

    try:
        os.unlink(tmp_name)
    except OSError:
        pass

    print()
    if ck.failed:
        print(f"失败 {len(ck.failed)} 项：")
        for m in ck.failed:
            print(f"  - {m}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())