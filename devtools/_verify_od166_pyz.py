"""od166 打包产物校验：确认 2026-11-29「值框文字水平居中」真进了 exe。

指纹取自 PYZ 里的**字节码**（co_consts / co_names / 类体常量），不是源码注释
—— 只看源码文件证明不了 exe 里是哪一版。

本轮（od166）新增的判据：
  1) ChevronSpinBox 有了 setCenterText
     旧版**完全没有**这个方法（_place_edit 只摆 geometry、从不设 alignment）。
     判据：类体 code 的 co_names 里出现 setCenterText。
  2) ChevronSpinBox._place_edit 会设对齐
     该函数 co_names 必须含 setAlignment/alignment。旧版一次都没有 ——
     这正是用户截图里「5」「8」偏左的直接原因。
  3) TEXT_MARGIN 从 (6,0,4,0) 改成 (6,0,6,0)
     ⚠️ 不对称的 textMargin 会让 AlignHCenter 的中心整体偏 (左-右)/2。
     判据走 raw_consts_of 的**原始元组**（consts_of 会展开元组、丢掉本体）。
  4) SettingsDialog 有 _center_all_values
  5) ChevronComboBox._place_editable 有居中分支（读 _center_text 且铺满）
  6) 上一轮（od165）的成果**不许回退**：最宽标签文案、chrome 8/8 + 箭头区 20、
     ARROW_W=20 / EDIT_TARGET_X=7 / SpinBox ARROW_W=22、六个宽度常量。

⛔ 已删除的旧判据：「实例样式串含 'px 8px'」。f-string 分段脆（改一个空格
   就变段数），且与本轮诉求无关 —— 改由 [3] TEXT_MARGIN 与 [2] setAlignment
   承担"居中真的接通了"这件事。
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

    # ---- 1) ChevronSpinBox 有了 setCenterText ----
    print("\n[1] ChevronSpinBox.setCenterText 存在")
    ck.ok(sb is not None, "找到 ChevronSpinBox 类体")
    if sb is not None:
        # 方法名在**类体 code 的 co_names**（STORE_NAME 的操作数）
        ck.ok("setCenterText" in sb.co_names,
              "ChevronSpinBox 类体引用了 setCenterText（方法已定义）")
        _all_names = [n for co in collect_codes(sb, []) for n in co.co_names]
        ck.ok("_center_text" in _all_names,
              "ChevronSpinBox 里有 _center_text 标记")

    # ---- 2) _place_edit 会设对齐 ----
    print("\n[2] ChevronSpinBox._place_edit 设了 alignment")
    _pe = find_func(sb, "_place_edit") if sb is not None else None
    ck.ok(_pe is not None, "找到 ChevronSpinBox._place_edit")
    if _pe is not None:
        _names = set(_pe.co_names)
        # ⛔ 旧版这里**一次 setAlignment 都没有** —— 用户截图里
        #    「模组数 5」「温度采集个数 8」偏左的直接原因。
        ck.ok("setAlignment" in _names or "alignment" in _names,
              "_place_edit 引用了 setAlignment/alignment"
              f"（含 'lign' 的 names：{sorted(n for n in _names if 'lign' in n)}）")

    # ---- 3) TEXT_MARGIN 6/6 ----
    print("\n[3] TEXT_MARGIN 对称（6, 0, 6, 0）")
    if uc is not None:
        _raw = raw_consts_of(uc)
        ck.ok((6, 0, 6, 0) in _raw,
              "ui_controls 含 TEXT_MARGIN = (6, 0, 6, 0)（左右对称）")
        ck.ok((6, 0, 4, 0) not in _raw,
              "旧的对称性不足的 (6, 0, 4, 0) 已不存在")

    # ---- 4) SettingsDialog._center_all_values ----
    print("\n[4] SettingsDialog._center_all_values 存在")
    _sd = class_code(us, "SettingsDialog") if us is not None else None
    ck.ok(_sd is not None, "找到 SettingsDialog 类体")
    if _sd is not None:
        ck.ok("_center_all_values" in _sd.co_names,
              "SettingsDialog 类体引用了 _center_all_values")
        _codes = collect_codes(us, [])
        ck.ok(any(co.co_name == "_center_all_values" for co in _codes),
              "ui_settings 里存在名为 _center_all_values 的 code 对象")

    # ---- 5) _place_editable 居中态铺满 ----
    print("\n[5] ChevronComboBox._place_editable 有居中分支")
    _cbe = find_func(cb, "_place_editable") if cb is not None else None
    ck.ok(_cbe is not None, "找到 ChevronComboBox._place_editable")
    if _cbe is not None:
        ck.ok("_center_text" in set(_cbe.co_names),
              "居中分支读了 _center_text（居中态把编辑框铺满内容区）")

    # ---- 6) 上一轮成果不许回退 ----
    print("\n[6] od165 的成果仍在（防回退）")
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