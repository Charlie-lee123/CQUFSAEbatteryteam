"""od164 打包产物校验：确认 2026-11-28 那 14 张截图改动**真进了 exe**。

指纹取自 PYZ 里的**字节码**（co_consts / co_names / co_varnames / co_name），
不是源码注释 —— 只看源码文件证明不了 exe 里是哪一版。

  1) 接收区「编码」文字与同排 Switch 一致
     main_window 构建接收区的函数里 co_consts 含 "rxOptLabel"（setObjectName
     的字面量）；ui_theme 的 QSS 模板里含 "QLabel#rxOptLabel"。
  2) 滑杆紧贴数字
     ui_settings 模块级含 _SLIDER_LBL_W=48 / _SLIDER_GAP=4。
  3) 合并行文案补全
     ui_settings 含 "时钟带日期" 与 "最大化时保留任务栏"；
     旧的半截文案 "时保留任务栏" 不再单独出现。
  4) 5 组合并行左右分半
     ui_settings 模块级含 _SPLIT_MERGE_OWNERS。
  5) 各类控件宽度收窄
     ui_settings 模块级含 APPEARANCE_COMBO_W=120 / HISTORY_INTERVAL_W=100 /
     SHORT_CHOICE_W=86 / SPIN_COMPACT_W=66 / SEASON_SPIN_W=88。
  6) 数字框左右留白收紧
     ui_controls 里 ChevronSpinBox 类的 TEXT_MARGIN 值 =(6,0,4,0)。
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


def module_tuples(code):
    return [c for c in code.co_consts if isinstance(c, tuple)]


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


def main() -> int:
    exe_path = sys.argv[1] if len(sys.argv) > 1 else "发布/SerialAssistant.exe"
    if not os.path.isfile(exe_path):
        print(f"找不到待校验的 exe: {exe_path}")
        return 2
    print(f"校验目标: {exe_path}  ({os.path.getsize(exe_path)} bytes)")

    car = CArchiveReader(exe_path)
    toc_keys = (car.toc.keys() if isinstance(car.toc, dict)
                else [it[0] for it in car.toc])
    pyz_key = next((k for k in toc_keys
                    if k == "PYZ.pyz" or k == "PYZ"
                    or str(k).endswith("PYZ.pyz")), None)
    if pyz_key is None:
        print("exe 里没有 .pyz 归档")
        return 2
    # ⚠️ ZlibArchiveReader 只吃**文件路径**，直接喂 bytes 会 TypeError
    pyz_bytes = car.extract(pyz_key)
    if isinstance(pyz_bytes, tuple):
        pyz_bytes = pyz_bytes[0]
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pyz")
    tmp.write(pyz_bytes)
    tmp.close()
    try:
        pyz = ZlibArchiveReader(tmp.name)
        names = set(pyz.toc.keys()) if isinstance(pyz.toc, dict) else set(pyz.toc)
        return _run_checks(pyz, names)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def _run_checks(pyz, names):

    def module_code(mod):
        if mod not in names:
            return None
        try:
            raw = pyz.extract(mod)
        except Exception:                                  # noqa: BLE001
            return None
        if isinstance(raw, types.CodeType):
            return raw
        if hasattr(raw, "code"):
            return raw.code
        if isinstance(raw, (bytes, bytearray)):
            import marshal
            return marshal.loads(raw)
        return None

    ck = Checker()

    for mod in ("main_window", "ui_settings", "ui_controls", "ui_theme"):
        ck.ok(mod in names, f"{mod} 在 PYZ 里")

    mw = module_code("main_window")
    us = module_code("ui_settings")
    uc = module_code("ui_controls")
    ut = module_code("ui_theme")

    # ---- 1) 编码标签 ----
    print("\n[1] 接收区「编码」文字与同排 Switch 一致")
    if mw is not None:
        hits = [f for f in all_funcs(mw, "_build_receive_area")
                if "rxOptLabel" in consts_of(f)]
        if not hits:
            hits = [f for f in all_funcs(mw, "__init__")
                    if "rxOptLabel" in consts_of(f)]
        ck.ok(bool(hits), "main_window 构建接收区时 setObjectName('rxOptLabel')")
    if ut is not None:
        _qss = [s for s in consts_of(ut) if isinstance(s, str)]
        ck.ok(any("QLabel#rxOptLabel" in s for s in _qss),
              "ui_theme 的 QSS 里有 QLabel#rxOptLabel 定点规则")
        _rule = next((s for s in _qss if "QLabel#rxOptLabel" in s), "")
        ck.ok("@ink@" in _rule or "@ink_2@" in _rule,
              "该规则用 @token@ 取色（换主题能跟随，未写死十六进制）")

    # ---- 2) 滑杆紧贴数字 ----
    print("\n[2] 材质效果/帧率滑杆紧贴数值")
    if us is not None:
        _ints = module_ints(us)
        ck.ok(48 in _ints, "ui_settings 模块级含 48（_SLIDER_LBL_W）")
        ck.ok(4 in _ints, "ui_settings 模块级含 4（_SLIDER_GAP）")

    # ---- 3) 合并行文案补全 ----
    print("\n[3] 合并行文案补全（不再截断）")
    if us is not None:
        _strs = set(s for s in consts_of(us) if isinstance(s, str))
        ck.ok("时钟带日期" in _strs, "含新文案「时钟带日期」")
        ck.ok("最大化时保留任务栏" in _strs, "含新文案「最大化时保留任务栏」")
        ck.ok("时保留任务栏" not in _strs,
              "旧半截文案「时保留任务栏」已消失")

    # ---- 4) 左右分半 ----
    print("\n[4] 5 组合并行改为左右分半")
    if us is not None:
        _all = consts_of(us)
        ck.ok("_SPLIT_MERGE_OWNERS" in [c for c in _all if isinstance(c, str)],
              "ui_settings 含 _SPLIT_MERGE_OWNERS")
        _owners = ("stamp_show_year", "pause_snap_lines",
                   "soc_source", "startup_maximized")
        _hhits = [o for o in _owners if o in [c for c in _all if isinstance(c, str)]]
        ck.ok(len(_hhits) == 4,
              f"四个分半 owner 都登记了（命中 {len(_hhits)}/4）")
        # 找出同时用了 _SPLIT_MERGE_OWNERS 和 addStretch 的那个函数
        _codes = []
        collect_codes(us, _codes)
        _fk = [f for f in _codes if "_SPLIT_MERGE_OWNERS" in f.co_names]
        _hit = [f for f in _fk if "addStretch" in consts_of(f)
                or "addStretch" in f.co_names]
        ck.ok(bool(_hit),
              "使用 _SPLIT_MERGE_OWNERS 的那个函数里插了 addStretch（中点分半）")

    # ---- 5) 宽度收窄 ----
    print("\n[5] 各类控件宽度收窄")
    if us is not None:
        _ints = module_ints(us)
        for val, name in ((120, "APPEARANCE_COMBO_W"),
                          (100, "HISTORY_INTERVAL_W"),
                          (86, "SHORT_CHOICE_W"),
                          (66, "SPIN_COMPACT_W"),
                          (88, "SEASON_SPIN_W")):
            ck.ok(val in _ints, f"ui_settings 模块级含 {val}（{name}）")
        # ⚠️ 模块级常量的**名字**进的是 co_names（STORE_NAME 的操作数），
        #    不在 co_consts。只有赋给它们的字面量值才在 co_consts。
        _names = set(us.co_names)
        for name in ("APPEARANCE_COMBO_W", "HISTORY_INTERVAL_W",
                     "SHORT_CHOICE_W", "SPIN_COMPACT_W", "SEASON_SPIN_W"):
            ck.ok(name in _names, f"{name} 是 ui_settings 的模块级常量")

    # ---- 6) 数字框留白 ----
    print("\n[6] 数字框左右留白收紧")
    if uc is not None:
        _raw = raw_consts_of(uc)
        ck.ok((6, 0, 4, 0) in _raw,
              "ui_controls 含 TEXT_MARGIN = (6, 0, 4, 0)")
        ck.ok((10, 0, 6, 0) not in _raw,
              "旧 TEXT_MARGIN = (10, 0, 6, 0) 已消失")

    print()
    if ck.failed:
        print(f"✗ 有 {len(ck.failed)} 项没进包：")
        for m in ck.failed:
            print(f"   - {m}")
        return 1
    print("✓ 14 张截图的改动全部进入打包产物。")
    return 0


if __name__ == "__main__":
    sys.exit(main())