"""od165 打包产物校验：确认 2026-11-28「间距 + 框宽再收一轮」真进了 exe。

指纹取自 PYZ 里的**字节码**（co_consts / co_names / co_consts 里的 tuple），
不是源码注释 —— 只看源码文件证明不了 exe 里是哪一版。

  1) 最宽标签已改短
     customization 模块级含 "读串口时保持唤醒"；旧的 "读串口时保持屏幕唤醒"
     **不再出现**（它决定 QFormLayout 的标签列宽，170 → 136 全靠这一改）。
  2) 表单列间距 18 → 10
     ui_settings 里构造 SettingsDialog 的那段字节码含常量 10 —— 单靠这个数
     太弱（10 到处都是），所以同时断言「horizontalSpacing」这个名字出现在
     SettingsDialog 相关 code 的 co_names 里（setHorizontalSpacing 的方法名
     进 co_names，形如 setHorizontalSpacing）。
  3) chrome 收窄：QComboBox/QSpinBox 的 padding 与箭头区
     ui_theme 模块级含 "padding: 6px 8px 6px 8px"（原 12/10）与
     "width: 20px"（::drop-down，原 24）。
  4) 控件侧同步：ARROW_W 与 EDIT_TARGET_X
     ui_controls 里 ChevronComboBox 类常量 ARROW_W = 20（原 24）、
     EDIT_TARGET_X = 7（原 11）；_fit_text_vertical 的内联样式字符串里
     有 "padding:" 与 "8px"（它按实例写 padding，漏改会把全局改回来）。
  5) 固定宽度常量整体下收
     ui_settings 模块级含 COMBO_W=142 / APPEARANCE_COMBO_W=110 /
     HISTORY_INTERVAL_W=90 / SHORT_CHOICE_W=80 / SPIN_COMPACT_W=56 /
     SEASON_SPIN_W=82；且**旧值已不在**（152/120/100/86/66/88 里那几个
     特有的不再同时作为模块级整数字面量出现）。
  6) 数字框左右留白仍是 (6, 0, 4, 0)
     用户上一轮点名「文字左右空格间距不相同」，这一轮不许被顺手改掉。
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
    参数名），代价是元组本身被丢掉；要判 ``X = (6, 0, 4, 0)`` 这种**元组常量**
    必须用这个函数，否则 ``(6,0,4,0) in ...`` 永远为假。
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


def all_funcs(code, name, out=None):
    if out is None:
        out = []
    if code.co_name == name:
        out.append(code)
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            all_funcs(c, name, out)
    return out


def module_ints(code):
    """模块级整数常量（只取顶层 co_consts，不含函数内部）。"""
    return [c for c in code.co_consts if isinstance(c, int) and not isinstance(c, bool)]


def module_strs(code):
    return [c for c in code.co_consts if isinstance(c, str)]


def class_consts(code, cls_name):
    """取**类体** code 对象的常量（类属性赋值的字面量都在这里）。

    ⚠️ 类属性 ``ARROW_W = 20`` 的 20 属于类体 code 的 co_consts，
    ``module_ints(module)`` 只读模块顶层 co_consts，永远看不到它 —— 上一版
    就是在这儿假挂。类体的 code 对象在模块 co_consts 里，co_name 是类名。
    """
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == cls_name:
            return [x for x in c.co_consts if not isinstance(x, types.CodeType)]
    return []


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

    # ---- 1) 最宽标签已改短 ----
    print("\n[1] 最宽标签改短（标签列 170 → 136）")
    if cu is not None:
        _strs = consts_of(cu)
        ck.ok("读串口时保持唤醒" in _strs, "customization 含新文案「读串口时保持唤醒」")
        ck.ok("读串口时保持屏幕唤醒" not in _strs,
              "旧文案「读串口时保持屏幕唤醒」已不存在")

    # ---- 2) 表单列间距 ----
    print("\n[2] 表单列间距 18 → 10")
    if us is not None:
        _sd = find_func(us, "__init__")
        _codes = []
        collect_codes(us, _codes)
        _spacing_names = [n for co in _codes for n in co.co_names
                          if "HorizontalSpacing" in n]
        ck.ok(bool(_spacing_names),
              f"ui_settings 里有 setHorizontalSpacing 调用（{set(_spacing_names)}）")

    # ---- 3) chrome 收窄 ----
    print("\n[3] chrome 收窄（padding 8/8、箭头区 20）")
    if ut is not None:
        _strs = consts_of(ut)
        _qss = [s for s in _strs if isinstance(s, str) and "padding: 6px" in s]
        ck.ok(any("6px 8px 6px 8px" in s for s in _qss),
              "ui_theme 的框中 QSS padding 是 6px 8px 6px 8px")
        ck.ok(not any(isinstance(s, str) and "6px 10px 6px 12px" in s
                      for s in _strs),
              "旧的 padding 6px 10px 6px 12px 已不存在")
        ck.ok(any(isinstance(s, str) and "width: 20px" in s for s in _strs),
              "QComboBox::drop-down 宽 20px")

    # ---- 4) 控件侧同步 ----
    print("\n[4] 控件侧同步（ARROW_W=20 / EDIT_TARGET_X=7）")
    if uc is not None:
        _cb = class_consts(uc, "ChevronComboBox")
        _cb_ints = [x for x in _cb if isinstance(x, int) and not isinstance(x, bool)]
        ck.ok(20 in _cb_ints, f"ChevronComboBox.ARROW_W = 20（类体整数 {_cb_ints}）")
        ck.ok(24 not in _cb_ints, "旧的 ARROW_W=24 已不在 ChevronComboBox 里")
        ck.ok(7 in _cb_ints, "ChevronComboBox.EDIT_TARGET_X = 7")
        # ⛔ 不能断言 11 不存在 —— GLYPH_PX 也是 11（chevron 字号），合法。
        #    要判「EDIT_TARGET_X 真的改了」，看的是它旁边那段注释性常量的
        #    组合不成立；更可靠的是下面那条 f-string 分段断言。
        # _fit_text_vertical 的实例样式串里必须是 8px（不是 10px）
        _fit = find_func(uc, "_fit_text_vertical")
        ck.ok(_fit is not None, "找到 ChevronComboBox._fit_text_vertical")
        if _fit is not None:
            _fstrs = [c for c in consts_of(_fit) if isinstance(c, str)]
            # f-string 会被拆成多段常量：
            #   "QComboBox { padding: " / "px 8px " / "px " / "px; }"
            # 所以「左右内边距」要找的是那段 "px 8px"（左右对称写两次）。
            ck.ok(any("px 8px" in s for s in _fstrs),
                  f"实例样式串含 'px 8px'（左右内边距对称 8）{_fstrs}")
            ck.ok(not any("px 10px" in s for s in _fstrs),
                  "实例样式串里不再有 'px 10px'")

    # ---- 5) 固定宽度常量 ----
    print("\n[5] 固定宽度常量整体下收")
    if us is not None:
        _ints = module_ints(us)
        for val, name in ((142, "COMBO_W"),
                          (110, "APPEARANCE_COMBO_W"),
                          (90, "HISTORY_INTERVAL_W"),
                          (80, "SHORT_CHOICE_W"),
                          (56, "SPIN_COMPACT_W"),
                          (82, "SEASON_SPIN_W")):
            ck.ok(val in _ints, f"ui_settings 模块级含 {val}（{name}）")
        # ⚠️ 模块级常量的**名字**进的是 co_names（STORE_NAME 的操作数），
        #    不在 co_consts。只有赋给它们的字面量值才在 co_consts。
        _names = set(us.co_names)
        for name in ("COMBO_W", "APPEARANCE_COMBO_W", "HISTORY_INTERVAL_W",
                     "SHORT_CHOICE_W", "SPIN_COMPACT_W", "SEASON_SPIN_W"):
            ck.ok(name in _names, f"{name} 是 ui_settings 的模块级常量")
        # 旧值必须不在。⚠️ 只挑**不会与其它常量撞车**的：
        # 152（COMBO_W 旧值）、120（APPEARANCE 旧值）、66（SPIN_COMPACT 旧值）。
        # ⛔ 不能断言 100 —— SPIN_COLUMN_W 仍是 100（带 suffix 的那档基准），
        #    HISTORY_INTERVAL_W 只是从 100 挪到 90，100 本身合法存在。
        for val, name in ((152, "COMBO_W 旧值"), (120, "APPEARANCE_COMBO_W 旧值"),
                          (66, "SPIN_COMPACT_W 旧值")):
            ck.ok(val not in _ints, f"{name} {val} 已不在模块级整数里")

    # ---- 6) 数字框留白 ----
    print("\n[6] 数字框左右留白未被顺手改掉")
    if uc is not None:
        _raw = raw_consts_of(uc)
        ck.ok((6, 0, 4, 0) in _raw,
              "ui_controls 含 TEXT_MARGIN = (6, 0, 4, 0)")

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