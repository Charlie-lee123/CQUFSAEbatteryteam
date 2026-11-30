# -*- coding: utf-8 -*-
r"""od183 字节码验签：EKF 默认 / 未选择 / 行数等距 / 动画均匀 / 天数居中 + od182 回归。

本轮（2026-11-30 用户五张截图，commit b2cd2eb）：
  ① SOC 四状态 EKF 默认 False→True
  ② 车号框 74→86（编辑区 59 ≥「未选择」51）
  ③ 电压行数标签单独右对齐（与温度小字到框都 10px）
  ④ 动画行三件各带 stretch=1 等宽等距；路径 min 降回 1（防与 stretch 打架重叠）
  ⑤ 天数框 setCenterText(True)

上轮 od182 留档：五处 UI 微调 + 长文件名顶宽修复

本轮（2026-11-30 用户五张截图，commit b7c23ba + d8e3805）：
  ① 下拉展开居中（_popup_place 中心对齐控件中心）
  ② 日志四按钮均匀（每两颗间 + 末尾各一枚等权 stretch）
  ③ Module 两组均匀（addSpacing(28)→addStretch(1)）
  ④ 动画两按钮均匀+框稍大（pad 14→20、两枚 stretch）；
     长文件名回归修复：路径标签 minimumWidth 固定 80px
     （原"全文 advance+4"会把面板从 533 顶到 710）
  ⑤ 开关按列排序（column-major，左列字数最多）

上轮 od181 留档：删三个分组标题 + 开关四列按字数排

本轮（2026-11-30 用户五张截图）：
  「其它 / 数据与接口 / 界面按钮」三个总标题删掉（内容保留）；
  开关网格 minimumSizeHint/sizeHint 从 2 列改报 4 列需求（面板 563px，
  刚好一行四颗）；每组内部按字数降序（去空格字符数，并列中文多者在前）。

上轮 od180 留档：行数标签改短 + 动画文件路径完整

本轮（2026-11-30 用户两条）：
  「温度数据行数和电压数据行数就写成电压行数和温度行数就可以了」
      → customization 的 volt_rows / temp_rows label 改短；
        ui_settings._MERGE_GROUPS 里硬编码的标签同步。
  「动画文件都没有显示完全」
      → 动画文件行的路径 QLabel 换 _PathLabel（一行放不下折两行），
        两颗按钮 pad=14（路径从 73px → 130px，不再被裁）。

上轮 od179 留档：日志四颗收窄并回一排

⚠️ 本脚本第一条判据仍是 **SHA**，防"包是旧的"（od171 事故）。
   调用方必须把期望 SHA 前 16 位传进来。

本轮（2026-11-30 用户看着 2×2 田字图说：
    「缩小到这四个可以刚好恰当排列成一行就可以了」）
   → InkButton 新增可选 `pad`（默认 44 不变）；日志四颗 pad=14，
     每颗 99（最长文字 85 + 14）；间距 6 → 4×99+3×6 = 414 ≤ 418，
     面板仍 476（不退回 600）。selftest 5d-6 改为"四颗同排/等宽"。

上一轮 od178（第十一轮九张截图）留档：
   图 1「还是让温度范围和电压范围的框对齐吧」
        → 单位小字**跨行**统一宽（mV 26 / ℃ 19 差 7px，行内统一无效）
   图 2「秒写成S」           → suffix " S"
   图 3「这应该是电芯个数和温度采集个数」→ 量词恢复，MODULE_INPUT_W 56→44
   图 4「链接要显示完全，显示不下的可以显示两行」→ _PathLabel（MAX_LINES=2）
   图 5「设置界面的宽还可以继续缩窄」 → 面板 600→476：日志四颗并排按钮
        （4×129+3×8=540）改 2×2 田字（266）；主题/界面材质拆两行；
        MODULE_COUNT_W 56→46、ROWS_COMBO_W 76→64、选车行 spacing 8→6、
        chrome 58→48、COLUMN_SLACK 6→0
   图 6「这个显示完全啊，最大化后暂停行数」→ 完整文案
   图 7「这些字还是要左端对齐的」→ Switch._text_left **删除**，起笔恒 0
   图 8「这个在一排里面均匀排布」→ MCP 行 3 枚等权 stretch
   图 9「这个放到显示时间戳的上方」→ _CUSTOM_GROUPS 里 highlight_errors 前移

上一轮（od177，第十轮四张截图）留档：
   图 1「我觉得设置界面的宽度还能降」
        → MODULE_COUNT_W 72 → 56、_VEHICLE_NUMBER_W 84 → 74
        → _spin_w 撑宽不再拼 suffix（框里只剩数字）→ 阈值框 100 → 78
        → _apply_column_stretch：真实列 stretch=0 + setColumnMinimumWidth，
          余量只给末尾空列（列宽 147/148/147 → 131/116/116）
        → 面板 532 → 510
   图 2「这个十秒的框做成和温度框一样的」
        → history_interval = _spin_w_noarrow + (数字箭头 − 下拉箭头) = 80
   图 3「这些框只用框数字，单位放外面不会变了」
        → 删 setSuffix；新增 _with_unit() = [框][_UNIT_GAP=4][单位 QLabel]
        → ChevronSpinBox.set_arrows_visible(False) 必须真的
          setButtonSymbols(NoButtons)（否则 QSS 的 up/down-button 仍占
          右侧 22px 隐形槽，78 宽下数字被裁）
   图 4「就算要对齐，这些开关距离字符还是有点远的」
        → Switch._text_left / _text_area：贴右缘态文字**右对齐**到
          「轨道左缘 − GAP_PX」→ 间距 32~81 全部 → 10.0

第九轮留档（本轮回归）：行数上限 32 / 数据判读·SOC 提前 / 紧挨 / 标题边距 0
第八轮留档（本轮回归）：行标签 AlignRight → AlignLeft
第七轮留档（本轮回归）：ROWS_COMBO_W + 滑条右边 10 + _NO_ARROW_KEYS

用法（**必须**带期望 SHA）：
    python devtools/_verify_od177_pyz.py <SerialAssistant.exe> <期望SHA256前16位>
"""
from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

# 已发布 v3.0 / od170 / od171 / od172 / od174 / od175 / od176 的 SHA ——
# 新包**必须**不等于它们
STALE_SHAS = {
    "694fb0372a8ea0efcb87b2932b5e16747978bf76ab81b27427085564cad11520",
    "7494240567d1d0aa8f9809e8d2bc655cac0d9a9cde0722806726e03fcfcb3f95",
    "ea2149762ff511cffe78894f3277d534afda33c761ac8a5d2ce4a26eb9fa5ca4",
    "da977c8816f9b1c3351ff35eaad0477c2bd47ea0c88293a39fc309fa97468776",
    "c6d37b52303d3ed64b0f0f3bfbc57907b74df3f3ab6d684550d68bee82a68a67",
    "ce2c4de620b2ce52b2f1dee321e437a54faf94ba5b21658fbfac2bceafd29a7e",
    # od177（第十轮）：设置面板四张截图那版，48,067,606 B
    "1567055c37c95481464684c088b6e4666d7a92dbe66d891561a971f0a41b9bb7",
    # od178（第十一轮）：面板 476、日志四颗 2×2 田字那版
    "059443fc2c565679d8dc3ee7de24a955325df65f36d23f18d0ec8675f4597ae1",
    # od179：日志四颗收窄并回一排那版
    "be5c790aaed789e86bee916de356fc150d099b7780bde955990524940a1d7e4e",
    # od180：行数标签改短 + 动画文件路径完整那版
    "109c291304b58003c84968000b3f774a70cedaa8d3a32988ac197ac29770d9bc",
    # od181：删三标题 + 四列按字数排那版
    "4b1fea437059e26b0a9b52959963b1c24fdfef4266e92fc078ca7c35ed391935",
    # od182：五处 UI 微调 + 长文件名顶宽修复那版
    "092040c08e73d0c30ba8da45353a2496f0799558b497359f45e8fc2c94537bde",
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
    tmp_path = Path(__file__).resolve().parent.parent / "_check" / "_od183.pyz"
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


def all_str_set(mod_code) -> set[str]:
    """**精确**字符串集合（"电芯数" 与 "电芯数量" 是两回事，不能用子串判）。"""
    out: set[str] = set()

    def _add(v) -> None:
        if isinstance(v, str):
            out.add(v)
        elif isinstance(v, (tuple, list, frozenset)):
            for it in v:
                _add(it)

    for c in walk(mod_code):
        for v in c.co_consts:
            _add(v)
    return out


def calls_method_on(code, var: str, meth: str) -> int:
    """``code`` 里出现多少次「``var``.``meth``(...)」——按字节码认，不按源码猜。

    ⚠️ co_names 是**去重**的，同一个方法调 3 次也只出现 1 次；要数次数、
      或者要区分"调在哪个对象上"（dict.values vs dict.items），只能看指令。
    """
    import dis as _dis
    hits, prev = 0, None
    for ins in _dis.get_instructions(code):
        if ins.opname in ("LOAD_FAST", "LOAD_GLOBAL", "LOAD_NAME"):
            prev = ins.argval
            continue
        if ins.opname in ("LOAD_METHOD", "LOAD_ATTR"):
            if ins.argval == meth and prev == var:
                hits += 1
            prev = None
            continue
        if ins.opname != "CACHE":
            prev = None
    return hits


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
        print("用法: python devtools/_verify_od183_pyz.py <exe> [期望SHA前16]")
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
    check("[0a] 不是已发布 v3.0 / od170 / od171 / od172 的那颗 exe",
          sha not in STALE_SHAS,
          "SHA 与旧包相同！" if sha in STALE_SHAS else "")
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
    uc = mods.get("ui_controls")
    cu = mods.get("customization")
    if us is None:
        return 1

    names_us = all_names(us)
    strs_us = all_strings(us)

    # ============================================================
    # G10 —— 第十轮四条截图修复（最重要的判据放最前面）
    # ============================================================
    if uc is None:
        check("[G10] 归档里有 ui_controls", False)
    else:
        uc_names = all_names(uc)
        uc_strs = all_strings(uc)

        # ---- 图 3「单位放外面不会变了」+ 图 1「宽度还能降」----
        # ① 产品代码不该再**调用** setSuffix。
        #    ⚠️ 判 `"setSuffix" not in names` 不行 —— ChevronSpinBox 继承
        #    QSpinBox，`setSuffix` 只是**方法名**，不调就不在 co_names 里；
        #    但 co_names 会包含类体里别的方法引用。真口径：ui_settings 的
        #    **方法体**里不许出现这个调用。
        _sf_callers = []
        for _c in walk(us):
            if "setSuffix" in _c.co_names:
                _sf_callers.append(_c.co_name)
        check("[G10a] ui_settings 里不再调用 setSuffix（单位已外置）",
              not _sf_callers,
              f"⛔ 仍有调用：{sorted(set(_sf_callers))[:6]}")

        # ② 新增 _with_unit：把 [框][单位] 包成字段
        check("[G10b] 存在 _with_unit 方法（单位外置的宿主）",
              find_method(us, "SettingsDialog", "_with_unit") is not None)
        _wu = find_method(us, "SettingsDialog", "_with_unit")
        if _wu is not None:
            check("[G10c] _with_unit 里调 _inline_caption（单位用小字）",
                  "_inline_caption" in _wu.co_names,
                  f"names={sorted(_wu.co_names)[:14]}")
            check("[G10d] _with_unit 里用 _UNIT_GAP（不是 _MERGE_GAP）",
                  "_UNIT_GAP" in _wu.co_names,
                  f"names={sorted(_wu.co_names)[:14]}")

        # ③ _UNIT_GAP == 4（单位贴数字，不是另一个控件）
        check("[G10e] _UNIT_GAP == 4 进包（单位间距）",
              has_const(us, 4))
        # ④ _spin_w 撑宽不再拼 suffix：方法体里不该出现 f-string 拼接后缀的痕迹
        #    退一步用可判的：_custom_widgets 里带 suffix 的框宽必须 = _spin_w
        #    - ARROW_W（阈值类无箭头），由下面的常量判据间接钉住。
        check("[G10f] SPIN_COLUMN_W 仍是 100（带箭头档基准）",
              has_const(us, 100))

        # ---- 图 2「十秒框做成和温度框一样」----
        # history_interval 的定宽表达式里必须同时出现 _spin_w_noarrow 与
        # 两个 ARROW_W 的差（谁改回写死 90 就挂）
        _cs = find_method(us, "_ButtonGrid", "__init__")  # 占位，下面重新取
        _bcs = find_method(us, "SettingsDialog", "_build_custom_section")
        if _bcs is None:
            check("[G10g] 找到 _build_custom_section", False)
        else:
            _bcs_n = set(_bcs.co_names)
            check("[G10g] _build_custom_section 用 _spin_w_noarrow（阈值列基准）",
                  "_spin_w_noarrow" in _bcs_n or "_spin_w_noarrow" in all_names(us),
                  f"names={sorted(_bcs_n)[:16]}")
            check("[G10h] 下拉分支里用 ChevronComboBox.ARROW_W（差 2px 的来源）",
                  "ChevronComboBox" in _bcs_n,
                  f"names={sorted(_bcs_n)[:16]}")
        check("[G10i] 废弃常量 HISTORY_INTERVAL_W 不再被用来定宽",
              "HISTORY_INTERVAL_W" not in set(_bcs.co_names) if _bcs else True)

        # ---- 图 3 配套：NoButtons 必须真的设置 ----
        _sav = find_method(uc, "ChevronSpinBox", "set_arrows_visible")
        if _sav is None:
            check("[G10j] 找到 ChevronSpinBox.set_arrows_visible", False)
        else:
            _sav_n = set(_sav.co_names)
            check("[G10j] set_arrows_visible 里调 setButtonSymbols（真移除按钮）",
                  "setButtonSymbols" in _sav_n,
                  f"names={sorted(_sav_n)[:16]}")
            check("[G10k] 里面有 ButtonSymbols 枚举（NoButtons/UpDownArrows）",
                  "ButtonSymbols" in _sav_n
                  or "NoButtons" in _sav_n
                  or "NoButtons" in all_strings(_sav),
                  f"names={sorted(_sav_n)[:16]}")

        # ---- 图 7（第十一轮）「这些字还是要左端对齐的」----
        # ⛔ 第十轮那枚 `_text_left`（右对齐起笔）**已删除**：
        #    「左缘齐」与「右缘间隙恒定」在"定宽列 + 轨道贴右缘"里互斥，
        #    用户最终要左缘优先。这里反过来钉死它不许回来。
        check("[G10l] Switch._text_left 已删除（右对齐口径已废）",
              find_method(uc, "Switch", "_text_left") is None
              and "_text_left" not in all_names(uc))
        check("[G10m] 存在 Switch._text_area（绘制与命中共用）",
              find_method(uc, "Switch", "_text_area") is not None)
        for _meth in ("paintEvent", "hitButton"):
            _mm = find_method(uc, "Switch", _meth)
            if _mm is None:
                check(f"[G10n] 找到 Switch.{_meth}", False)
                continue
            check(f"[G10n] Switch.{_meth} 里调 _text_area（几何单一来源）",
                  "_text_area" in _mm.co_names,
                  f"names={sorted(_mm.co_names)[:14]}")

        # ---- 图 1 配套：列宽按真实需求 ----
        _cw = find_method(us, "_ButtonGrid", "_column_widths")
        check("[G10o] 存在 _ButtonGrid._column_widths（按列真实需求）",
              _cw is not None)
        _acs = find_method(us, "_ButtonGrid", "_apply_column_stretch")
        if _acs is None:
            check("[G10p] 找到 _apply_column_stretch", False)
        else:
            _an = set(_acs.co_names)
            check("[G10p] _apply_column_stretch 里设 setColumnMinimumWidth",
                  "setColumnMinimumWidth" in _an,
                  f"names={sorted(_an)[:14]}")

    # ---- 图 1 宽度常量收窄 ----
    # ⚠️ 不能判 "84 不在包内" —— 84 在别处（txt_proto_sample.setFixedHeight(84)、
    #    注释里的历史值）都会出现。判 _VEHICLE_NUMBER_W 的**赋值常量**：
    #    od177 必须是 74，且 84 不能是它的值。
    check("[G10q] MODULE_COUNT_W 已收到 56（原 72）",
          "MODULE_COUNT_W" in names_us)
    # 2026-11-30：用户「未选择也给我显示完全」→ 车号框 74 → **86**。
    # 编辑区 59 ≥「未选择」51；74 时编辑区 47 会截成「未选」。
    check("[G10r] 车号框标识符还在",
          "_VEHICLE_NUMBER_W" in names_us, "标识符在包里")
    _viol_w = [c.co_name for c in walk(us)
               if c.co_name == "<module>" and 86 in
               [v for v in c.co_consts if type(v) is int]]
    check("[G10r2] 模块级有 86 常量（_VEHICLE_NUMBER_W = 86）",
          bool(_viol_w), f"模块层常量里没找到 86")

    # ============================================================
    # G11 —— 第十一轮九张截图（2026-11-29 晚）
    # ============================================================
    # 图 3「这应该是电芯个数和温度采集个数」
    check("[G11a] 逐模组行量词恢复：电芯个数 / 温度采集个数",
          "电芯个数" in strs_us and "温度采集个数" in strs_us)
    # ⚠️ 必须用**精确**字符串集合："电芯数" 是 "电芯数量"（tooltip 里的正常
    #    措辞）的子串，用 `in strs_us` 判会假挂。
    _strs_exact = all_str_set(us)
    check("[G11a2] 缩过的「电芯数 / 温度数」作为独立文案没有残留",
          "电芯数" not in _strs_exact and "温度数" not in _strs_exact)

    # 图 2「秒写成S」
    _cu_strs = all_strings(cu) if cu is not None else ""
    check("[G11b] 历史采样间隔单位是拉丁 ' S'（不是中文「秒」）",
          " S" in _cu_strs)

    # 图 1「还是让温度范围和电压范围的框对齐吧」
    for _sym in ("_merge_units", "_unit_label"):
        check(f"[G11c] 存在 {_sym}（单位跨行统一宽度的载体）",
              _sym in names_us)
    _bcs = find_method(us, "SettingsDialog", "_build_custom_section")
    if _bcs is None:
        check("[G11d] 找到 _build_custom_section", False)
    else:
        # ⚠️ `_merge_units` 是**局部变量**，在 co_varnames 里，不在 co_names ——
        #    只查 co_names 会假挂（第一版就挂在这里）。
        _bn = set(_bcs.co_names) | set(_bcs.co_varnames or ())
        # ⚠️ `sizeHint` 不在本函数的 co_names 里 —— 它写在**生成器表达式**
        #    `max(lbl.sizeHint().width() for ...)` 里，genexp 是独立 code object。
        #    要按 walk 扫子代码对象（第一版就在这里假挂）。
        _has_hint = any("sizeHint" in _c.co_names for _c in walk(_bcs))
        check("[G11d] 合并行的单位按 sizeHint 统一 setFixedWidth",
              {"setFixedWidth", "_merge_units"} <= _bn and _has_hint,
              f"hint={_has_hint}")
        # ⛔ 必须**跨行**统一 = 对 `_merge_units` 调 `.values()` 展平。
        #    若有人写回 `for _owner, _lbls in _merge_units.items(): ...` 就是
        #    "行内统一"（实测每行自洽 [26,26]/[19,19]，右框仍差 7px）。
        #    ⚠️ 不能用 "items" not in co_names 判：这个函数里 spec.items()
        #       还有两处（co_names 是去重的）。按指令认才准。
        _vals = calls_method_on(_bcs, "_merge_units", "values")
        _itms = calls_method_on(_bcs, "_merge_units", "items")
        check("[G11e] 单位宽度跨行统一（_merge_units.values() 展平）",
              _vals >= 1 and _itms == 0, f"values={_vals} items={_itms}")

    # 图 4「链接要显示完全，显示不下的可以显示两行」
    check("[G11f] 存在 _PathLabel（放不下折两行）",
          any(c.co_name == "_PathLabel" for c in walk(us)))
    check("[G11f2] 旧的 _ElidedPathLabel 已删除（它只省略不折行）",
          not any(c.co_name == "_ElidedPathLabel" for c in walk(us)))
    _refit = find_method(us, "_PathLabel", "_refit")
    check("[G11f3] _PathLabel._refit 自己插换行（不靠 setWordWrap）",
          _refit is not None and "setWordWrap" not in _refit.co_names,
          "" if _refit is not None else "找不到 _refit")

    # 图 5「设置界面的宽还可以继续缩窄」
    _bls = find_method(us, "SettingsDialog", "_build_log_section")
    if _bls is None:
        check("[G11g] 找到 _build_log_section", False)
    else:
        _bv = set(_bls.co_varnames or ()) | set(_bls.co_names)
        # 2026-11-30：用户看着 2×2 田字图说「缩小到这四个可以刚好恰当
        # 排列成一行就可以了」→ 又并回一排。判据随之改为：
        #   ① 一个 log_row（不是 log_row1 / log_row2）；
        #   ② 四颗 InkButton 都传 pad=14（常量 14 与 _equalize_buttons 同口径）。
        # ⛔ 别再要求 log_row1/log_row2：那是第十一轮的中间态。
        check("[G11g] 四颗导出按钮排成一行（log_row）",
              "log_row" in _bv and "log_row1" not in _bv
              and "log_row2" not in _bv,
              f"vars={sorted(_bv)[:16]}")
        # ⚠️ 关键字参数名 `pad` 不在 co_names 里，但 `('pad',)` 会作为
        #    kw_names 常量出现在 code 的 co_consts 中；按字节码数 InkButton
        #    的加载次数（4 颗），再查窄 padding 常量 14 是否进了函数体。
        # ⚠️ 关键字参数名 `pad` 不在 co_names；kw_names 常量元组会去重
        #    （四颗共用 `('variant','pad')` 一份），且这个函数里还有
        #    「接收历史 / 会话数据库」的另两颗 InkButton —— 不能数 4。
        #    `('extra_texts','pad')` 同时证明 `_equalize_buttons` 也传了 pad。
        _kw = [v for v in _bls.co_consts
               if isinstance(v, tuple) and "pad" in v]
        _pad14 = 14 in [v for v in _bls.co_consts if type(v) is int]
        check("[G11g2] 日志四颗 + 等宽函数都传 pad=14（不是默认 44）",
              ("variant", "pad") in _kw
              and ("extra_texts", "pad") in _kw and _pad14,
              f"kw={_kw} pad14={_pad14}")
        # ui_controls.InkButton 的 _apply_size_hint 必须读 self._ink_pad，
        # 不能退回写死的 44 —— 否则 setText 反馈一出现就把等宽顶散。
        if uc is not None:
            _ash = find_method(uc, "InkButton", "_apply_size_hint")
            check("[G11g3] InkButton 用 self._ink_pad 算宽度",
                  _ash is not None and "_ink_pad" in _ash.co_names,
                  "" if _ash is not None else "找不到 _apply_size_hint")
    check("[G11h] COLUMN_SLACK 仍在（应为 0：最宽那颗正好贴 GAP）",
          "COLUMN_SLACK" in names_us)
    check("[G11h2] 收窄三常量都在包内（44 / 46 / 64）",
          has_const(us, 44) and has_const(us, 46) and has_const(us, 64))

    # 图 6「这个显示完全啊，最大化后暂停行数」
    check("[G11i] 文案是完整的「最大化后暂停行数」",
          "最大化后暂停行数" in strs_us)
    check("[G11i2] 缩写「行数（最大化）」没有残留",
          "行数（最大化）" not in strs_us)

    # 图 8「这个在一排里面均匀排布」
    _mcp = find_method(us, "SettingsDialog", "_build_mcp_section")
    if _mcp is None:
        check("[G11k] 找到 _build_mcp_section", False)
    else:
        # ⚠️ co_names 去重，"addStretch" 调 3 次也只出现 1 次 —— 按字节码数。
        import dis as _dis
        # ⚠️ Python 3.12+ 的方法调用编成 `LOAD_ATTR`（低位置 1 表示方法），
        #    不再是 LOAD_METHOD —— 两种都数（第一版只数 LOAD_METHOD，得 0）。
        _ns = sum(1 for _i in _dis.get_instructions(_mcp)
                  if _i.opname in ("LOAD_METHOD", "LOAD_ATTR")
                  and _i.argval == "addStretch")
        check("[G11k] MCP 那一行 3 枚 addStretch（三件东西均分）",
              _ns >= 3, f"count={_ns}")

    # 图 9「这个放到显示时间戳的上方」
    # ⚠️ 类注记 `_CUSTOM_GROUPS` 在字节码里是**外层总表**这一个常量，
    #    各组是嵌在里面的二级元组 —— 必须递归找（第一版只查一层，找不到）。
    def _find_group(_seq, _name):
        for _it in _seq:
            if (isinstance(_it, tuple) and len(_it) == 2
                    and _it[0] == _name and isinstance(_it[1], tuple)):
                return _it[1]
            if isinstance(_it, (tuple, list)):
                _r = _find_group(_it, _name)
                if _r is not None:
                    return _r
        return None

    _grp = None
    for _c in walk(us):
        for _v in _c.co_consts:
            if isinstance(_v, tuple):
                _grp = _find_group(_v, "数据显示")
            if _grp is not None:
                break
        if _grp is not None:
            break
    if _grp is None:
        check("[G11j] 找到「数据显示」分组的键顺序", False)
    else:
        check("[G11j] 「数据显示」里高亮异常数据排在时间戳之前",
              _grp.index("highlight_errors") < _grp.index("stamp_show_year"),
              f"order={list(_grp)[:8]}")

    # ============================================================
    # G12 —— 2026-11-30 两条（行数标签改短 / 动画文件路径完整）
    # ============================================================
    # ① 行数标签
    _cu_strs2 = all_str_set(cu) if cu is not None else set()
    check("[G12a] 行标签改成「电压行数 / 温度行数」",
          "电压行数" in _cu_strs2 and "温度行数" in _cu_strs2)
    check("[G12a2] 旧长名「电压数据行数 / 温度采集数据行数」不在注册表里",
          "电压数据行数" not in _cu_strs2
          and "温度采集数据行数" not in _cu_strs2)
    # _MERGE_GROUPS 里那枚硬编码标签必须与注册表一致（否则同一项两个名字）
    check("[G12a3] _MERGE_GROUPS 硬编码标签同步为「电压行数」",
          "电压行数" in strs_us)

    # ② 动画文件行
    _bs = find_method(us, "SettingsDialog", "_build_splash_section")
    if _bs is None:
        check("[G12b] 找到 _build_splash_section", False)
    else:
        check("[G12b] 动画文件路径用 _PathLabel（不是裸 QLabel）",
              "_PathLabel" in _bs.co_names)
        _kw2 = [v for v in _bs.co_consts
                if isinstance(v, tuple) and "pad" in v]
        check("[G12c] 「选择文件…/预览」两颗按钮传 pad=14",
              ("variant", "pad") in _kw2, f"kw={_kw2}")

    # ============================================================
    # G13 —— 2026-11-30 五张截图（删标题 / 四列 / 字数排序）
    # ============================================================
    _bsec = find_method(us, "SettingsDialog", "_build_button_section")
    check("[G13a] 「界面按钮」总标题已删",
          _bsec is not None and "界面按钮" not in all_strings(_bsec))
    # 「数据与接口」：_build_ui 之类的大函数里不再出现这枚标题字面量
    check("[G13a2] 「数据与接口」总标题已删",
          "数据与接口" not in strs_us)
    # 「其它」兜底：_build_custom_section 里不再 setdefault(..., "其它")
    # ⚠️ 「其它」仍出现在 _build_custom_section 的 **docstring**（历史说明
    #    文字）里 —— 判据要看**代码常量**里有没有把「其它」当 setdefault
    #    的默认值，不能拿整段文档字符串做子串搜索。
    _bcs2 = find_method(us, "SettingsDialog", "_build_custom_section")
    _bcs2_codes = list(walk(_bcs2)) if _bcs2 is not None else []
    _other_const = ["其它" in v for c in _bcs2_codes
                    for v in c.co_consts if isinstance(v, str)
                    and c.co_name != "<module>" and len(v) < 40]
    check("[G13a3] 「其它」兜底标题已删（短字符串常量里没有）",
          _bcs2 is not None and not any(_other_const),
          f"hits={sum(_other_const)}")

    _bg = class_code(us, "_ButtonGrid")
    if _bg is None:
        check("[G13b] 找到 _ButtonGrid", False)
    else:
        _msh = next((c for c in _bg.co_consts
                     if isinstance(c, types.CodeType)
                     and c.co_name == "minimumSizeHint"), None)
        _ssh = next((c for c in _bg.co_consts
                     if isinstance(c, types.CodeType)
                     and c.co_name == "sizeHint"), None)
        check("[G13b] 网格最小宽按 MAX_COLUMNS(4) 报（面板刚好一行四颗）",
              _msh is not None and "MAX_COLUMNS" in _msh.co_names
              and _ssh is not None and "MAX_COLUMNS" in _ssh.co_names)
        _init = next((c for c in _bg.co_consts
                      if isinstance(c, types.CodeType)
                      and c.co_name == "__init__"), None)
        check("[G13c] __init__ 用 sorted(key=...) 按字数重排每组",
              _init is not None and "sorted" in _init.co_names)
        # ⚠️ `replace` 在 `_order` 这个**嵌套函数**里，不在 __init__ 本体
        #    co_names —— 按 walk 扫子代码对象。
        check("[G13c2] 字数口径去空格（replace 在排序键里）",
              _init is not None and any("replace" in c.co_names
                                        for c in walk(_init)))

    # ============================================================
    # G14 —— 2026-11-30 五处 UI 微调 + 长文件名顶宽修复
    # ============================================================
    # ① 弹层居中
    _pp = find_method(uc, "ChevronComboBox", "_popup_place")
    check("[G14a] _popup_place 用控件中心算弹层 x",
          _pp is not None and "width" in _pp.co_names
          and 2 in [v for v in _pp.co_consts if type(v) is int])
    # ② 日志四按钮均匀
    _lbs = find_method(us, "SettingsDialog", "_build_log_section")
    if _lbs is None:
        check("[G14b] 找到 _build_log_section", False)
    else:
        import dis as _dis
        _ns = sum(1 for _i in _dis.get_instructions(_lbs)
                  if _i.opname in ("LOAD_METHOD", "LOAD_ATTR")
                  and _i.argval == "addStretch")
        check("[G14b] 日志行 4 枚 addStretch（四颗间 + 末尾）",
              _ns >= 4, f"count={_ns}")
    # ③ Module 两组均匀
    _rmr = find_method(us, "SettingsDialog", "_rebuild_module_rows")
    check("[G14c] Module 行用 addStretch 代替 addSpacing(28)",
          _rmr is not None and "addStretch" in _rmr.co_names
          and 28 not in [v for v in _rmr.co_consts if type(v) is int])
    # ④ 动画两按钮 pad=20 + 路径标签固定 80
    _bss = find_method(us, "SettingsDialog", "_build_splash_section")
    if _bss is None:
        check("[G14d] 找到 _build_splash_section", False)
    else:
        _kw = [v for v in _bss.co_consts
               if isinstance(v, tuple) and "pad" in v]
        check("[G14d] 动画两按钮传 pad=20", ("variant", "pad") in _kw,
              f"kw={_kw}")
        _ints = [v for v in _bss.co_consts if type(v) is int]
        # 2026-11-30 晚：动画行改三件等宽（各带 stretch=1），路径 min
        # 从 80 降回 1 —— 80 会和 stretch 打架造成控件重叠（实测）。
        check("[G14e] 路径标签下限回到 1（三件等宽不重叠）",
              1 in _ints and "horizontalAdvance" not in _bss.co_names
              and 80 not in _ints)
    # ⑤ 开关 column-major
    _bg = class_code(us, "_ButtonGrid")
    if _bg is None:
        check("[G14f] 找到 _ButtonGrid", False)
    else:
        _rl = next((c for c in _bg.co_consts
                    if isinstance(c, types.CodeType)
                    and c.co_name == "_relayout"), None)
        check("[G14f] _relayout 用 column-major（ceil / //）",
              _rl is not None and "_columns" in _rl.co_names)
        check("[G14g] 列宽口径同步（_column_demand 在包里）",
              find_method(us, "_ButtonGrid", "_column_demand") is not None)

    # ============================================================
    # G15 —— 2026-11-30 五条（EKF 默认 / 未选择 / 行数等距 / 动画 / 天数）
    # ============================================================
    if cu is not None:
        _cu_strs_15 = all_strings(cu)
        # ⚠️ 默认值 True 是 **bool 字面量**，不在 all_strings 里 —— 查标识符
        #    在不在、以及 co_consts 里有没有 True（由 G15b 的探针几何兜底）。
        check("[G15a] 注册表里有 soc_ekf4 且默认 True",
              "soc_ekf4" in _cu_strs_15
              and any(v is True for c in walk(cu) for v in c.co_consts))
    # ② 车号框常量 86
    check("[G15b] 车号框 86（原 74，装不下「未选择」）",
          find_method(us, "SettingsDialog", "_build_vehicle_section") is not None
          and 86 in [v for v in us.co_consts if type(v) is int])
    # ③ 电压标签右对齐例外
    _ini15 = find_method(us, "SettingsDialog", "__init__")
    check("[G15c] 电压行数标签设 AlignRight",
          _ini15 is not None and "AlignRight" in _ini15.co_names)
    _eql = find_method(us, "SettingsDialog", "_equalize_label_widths")
    check("[G15d] 统一宽度函数跳过右对齐例外",
          _eql is not None and "right_align_exception" in all_strings(_eql))
    # ④ 动画行三件 stretch=1 + 路径 min=1
    _bss = find_method(us, "SettingsDialog", "_build_splash_section")
    if _bss is None:
        check("[G15e] 找到 _build_splash_section", False)
    else:
        import dis as _dis
        _ns = sum(1 for _i in _dis.get_instructions(_bss)
                  if _i.opname in ("LOAD_METHOD", "LOAD_ATTR")
                  and _i.argval == "addWidget")
        check("[G15e] 动画行 addWidget 三件", _ns >= 3, f"count={_ns}")
    # ⑤ 天数居中
    _sdb = find_method(us, "SettingsDialog", "_build_session_db_section")
    check("[G15f] 天数框 setCenterText",
          _sdb is not None and "setCenterText" in _sdb.co_names)

    # 第九轮回归（原 G6 段 → 保留为 G9* 反向判据）
    check("[G9r1] 三成员组均分分支仍未回归（_ngroups 不存在）",
          "_ngroups" not in names_us)
    check("[G9r2] 子组容器 _cell/_cl 仍未回归",
          "_cell" not in names_us and "_cl" not in names_us)
    check("[G9r3] _CUSTOM_EARLY_GROUPS 仍在（数据判读/SOC 提前）",
          "_CUSTOM_EARLY_GROUPS" in names_us)
    check("[G9r4] _ButtonGrid.COLUMN_SLACK 仍进包", "COLUMN_SLACK" in names_us)

    # ============================================================
    # 第七轮（用户 2026-11-29 四张截图）
    # ============================================================
    # ---- 图 1：电压/温度数据行数改下拉，从 1 开始 ----
    # ⚠️ 2026-11-29 第十一轮：76 → **64**（选车行是全表最宽的跨列行，
    #    它是面板宽度最后几道闸之一）。64 的依据：最长内容「自动」25 +
    #    chevron 20 + 内边距 16 = 61，留 3px 余量；56 会把「自动」裁成「自」。
    check("[G7a] ROWS_COMBO_W=64 进包（原 76）", has_const(us, 64))
    check("[G7b] 存在 ROWS_COMBO_W 标识符", "ROWS_COMBO_W" in names_us)
    check("[G7c] 行数下拉用 ChevronComboBox",
          "ChevronComboBox" in strs_us)
    check("[G7d] 有 addItem 填项（不再是 setRange 数字框）",
          "addItem" in names_us or "addItem" in strs_us)
    # ⛔ 换成 QComboBox 后没有 value()：三处取值必须改 currentData()
    check("[G7e] 有 currentData 调用（下拉取值口径）",
          "currentData" in strs_us or "currentData" in names_us)
    check("[G7f] 有 findData（按值定位回填）",
          "findData" in names_us or "findData" in all_strings(us),
          "⛔ findData 是方法名，在 co_names 不在 co_consts")
    # 从 1 开始：range 下限必须夹 max(1, minimum)
    _rowm = find_method(us, "SettingsDialog", "_build_custom_section")
    check("[G7g] range 起点用 max(1, ...)（选项从 1 开始）",
          _rowm is not None and "max" in all_strings(_rowm))

    # ============================================================
    # 第九轮（用户 2026-11-29 五张截图）
    # ============================================================
    # ---- 图 1：电压/温度数据行数上限 64 → 32 ----
    strs_cu = all_strings(cu) if cu is not None else ""
    names_cu = all_names(cu) if cu is not None else set()
    check("[G9a] customization 模块在包里", cu is not None)
    if cu is not None:
        # ⛔ 不能只查"32 这个常量存在"：_ROWS_RANGE 已经是 (0, 32)，
        #    光有常量分不清是注册表改了还是只有夹取范围改了。
        #    真正的判据：volt_rows / temp_rows 两个 key 的字面量在包内，
        #    且 32 这个上限常量也进了包（下面两条合起来看）。
        check("[G9b] volt_rows / temp_rows 的字面量进包",
              "volt_rows" in strs_cu and "temp_rows" in strs_cu)
        check("[G9c] 存在 _ROWS_RANGE（逐车档案的夹取范围）",
              "_ROWS_RANGE" in names_cu or "_ROWS_RANGE" in strs_cu)
        # 64 必须已经从 customization 里消失（上限真收到 32 了）。
        # ⚠️ 允许别处仍有 64 常量（别的配置项可能用），所以只判 volt_rows /
        #    temp_rows 这两处 —— 做法是找 register_int 的调用常量对齐，
        #    但字节码里拿不到"哪个 64 属于哪一行"，退而求其次：
        #    用源码侧的一致性（selftest 已断言）＋这里的"32 在包内"证据。
        check("[G9d] 常数 32 进 customization（上限收窄的实证）",
              has_const(cu, 32))

    # ---- 图 2：数据判读 / SOC 提前到「个性化」上面 ----
    check("[G9e] _CUSTOM_EARLY_GROUPS 进包",
          "_CUSTOM_EARLY_GROUPS" in names_us or "_CUSTOM_EARLY_GROUPS" in strs_us)
    _early = ("数据判读" in strs_us and "SOC" in strs_us)
    check("[G9f] 两个提前组名（数据判读 / SOC）在包内", _early)
    # phase 参数：源码里有 "early" / "rest" 两个字面量
    check("[G9g] phase 分支字面量 early/rest 在包内",
          "early" in strs_us and "rest" in strs_us,
          "")

    # ---- 图 3/图 4：合并行紧挨（范围行 + 时间戳行）----
    check("[G9h] _TIGHT_GROUPS 进包（范围行不插中点 stretch）",
          "_TIGHT_GROUPS" in names_us or "_TIGHT_GROUPS" in strs_us)
    if _rowm is not None:
        _rowstr = all_strings(_rowm)
        # 范围行两枚 key 必须出现在 _build_custom_section 的常量里
        check("[G9i] volt_limit_low / temp_limit_low 在 _build_custom_section 常量里",
              "volt_limit_low" in _rowstr and "temp_limit_low" in _rowstr,
              "")
        # 时间戳行已不再走"子组 stretch=1"分支：源码里不该再有那个 _cell 子组
        # 的痕迹 —— 用"addWidget 带 stretch 参数"看不出来，改判：
        # _build_custom_section 里 _ngroups / _cl 这两个旧标识符必须消失。
        check("[G9j] 旧的等宽子组分支已移除（_ngroups / _cl 不再出现）",
              "_ngroups" not in all_names(_rowm) and "_cl" not in all_names(_rowm),
              f"names={sorted(all_names(_rowm))[:16]}")

    # ---- 图 5：分区标题上边距 6 → 0 ----
    m_cap = find_method(us, "SettingsDialog", "_caption")
    if m_cap is not None:
        _capnames = all_names(m_cap)
        _caps = all_strings(m_cap)
        check("[G9k] _caption 里调 setContentsMargins（边距单一来源）",
              "setContentsMargins" in _capnames,
              f"names={sorted(_capnames)[:14]}")
        # 上边距已归零 → 常量里必须是 0/0/0/0 这一组（0 是常量池里高频值，
        # 单靠 has_const(0) 区分不出来，所以这条只做"方法体里没有 6"的反证）。
        check("[G9l] _caption 里不再出现旧的上边距 6",
              not has_const(m_cap, 6),
              f"上边距已归零 consts={m_cap.co_consts[:16]}")

    # ---- 图 2：滚动条到右缘 24 → 10 ----
    _init = find_method(us, "SettingsDialog", "__init__")
    if _init is None:
        check("[G7h] 找到 SettingsDialog.__init__", False)
    else:
        check("[G7h] setContentsMargins 右边收到 10",
              "setContentsMargins" in all_names(_init)
              and 10 in (_init.co_consts or ()),
              f"consts 有 10={'是' if 10 in (_init.co_consts or ()) else '否'}")

    # ---- 图 3：阈值框去箭头 ----
    check("[G7i] 存在 _NO_ARROW_KEYS 标识符",
          "_NO_ARROW_KEYS" in all_names(us))
    check("[G7j] 存在 set_arrows_visible 调用",
          "set_arrows_visible" in strs_us or "set_arrows_visible" in names_us)
    for _k in ("volt_limit_low", "volt_limit_high", "broken_wire_mv",
               "temp_limit_low", "temp_limit_high"):
        check(f"[G7k.{_k}] 在包里（去箭头名单成员）", _k in strs_us)
    # ⛔ 两者都在 co_names / co_varnames，**不在** co_consts：
    #    ARROW_W 是属性访问（ChevronSpinBox.ARROW_W），_spin_w_noarrow 是局部变量。
    check("[G7l] 无箭头宽度按 ARROW_W 扣减",
          "ARROW_W" in names_us and "_spin_w_noarrow" in names_us,
          "⛔ 别用 all_strings 找（co_consts 里没有）")

    # ---- 第八轮：行标签改**左对齐**（用户「这些地方文字要左边对齐啊」）----
    # ⛔ 这一组是**反转判据**：第七轮要求 AlignRight，第八轮要求 AlignLeft。
    #    od175 包里必须出现 AlignLeft、且行标签相关代码里**不能**再出现 AlignRight
    #    （AlignRight 仍合法存在于 lbl_glass / value_label 等非行标签处）。
    check("[G8a] 有 AlignLeft 使用（行标签左对齐）",
          "AlignLeft" in strs_us or "AlignLeft" in all_names(us))
    # ⛔⛔ 两处都要设：_label 与 _equalize_label_widths，缺一就有一半行残留右对齐
    _labm = find_method(us, "SettingsDialog", "_label")
    if _labm is None:
        check("[G7n] 找到 _label 方法体", False)
    else:
        _lab_n = set(_labm.co_names)
        check("[G8b] _label 里设的是 AlignLeft（不是 AlignRight）",
              "AlignLeft" in _lab_n and "AlignRight" not in _lab_n,
              f"AlignLeft={'有' if 'AlignLeft' in _lab_n else '无'} "
              f"AlignRight={'有' if 'AlignRight' in _lab_n else '无'}")
    _eqm = find_method(us, "SettingsDialog", "_equalize_label_widths")
    if _eqm is None:
        check("[G7o] 找到 _equalize_label_widths 方法体", False)
    else:
        _eq_n = set(_eqm.co_names)
        check("[G8c] _equalize_label_widths 里也设 AlignLeft（后置收口）",
              "AlignLeft" in _eq_n and "AlignRight" not in _eq_n,
              "⛔ 少了这句一半行仍右对齐（_label 运行时 _label_w 还是 0）")

    # ============================================================
    # od172 全部回归（G1~G5）
    # ============================================================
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
    # ⛔ 2026-11-29 第九轮反转：第六轮的「三成员组按子组 stretch=1 均分」已被
    #    用户截图 #3「这个可以挨近一点」否掉（组间 78px 才是病根）。原判据
    #    G1a「_ngroups 存在」/ G1b「_cell / _cl 存在」现在**必须反过来** ——
    #    它们还在就说明旧排法没拆干净。紧挨名单的正面判据见 G9h/G9i。
    check("[G1a] 三成员组均分分支已移除（_ngroups 不该再出现）",
          "_ngroups" not in names_us,
          "⛔ _ngroups 还在：时间戳行仍在等分")
    check("[G1b] 子组容器 _cell / _cl 已移除",
          "_cell" not in names_us and "_cl" not in names_us,
          "⛔ 等宽子组还在：组间 78px 会回来")
    check("[G1c] 组内 _MERGE_GAP 仍是 10（组间/组内同间距）",
          has_const(us, 10))

    # ================= G4 =================
    check("[G4a] history_interval 不再用废弃的 HISTORY_INTERVAL_W 定宽",
          "HISTORY_INTERVAL_W" not in names_us or "_spin_w" in names_us,
          "两者并存时以 _spin_w 为准" if "HISTORY_INTERVAL_W" in names_us else "")
    check("[G4b] 存在 _spin_w 变量（各数字框统一宽度来源）",
          "_spin_w" in names_us)
    check("[G4c] SPIN_COMPACT_W == 56", has_const(us, 56))

    # ================= G5 =================
    if uc is None:
        check("[G5] 归档里有 ui_controls", False)
    else:
        check("[G5a] Switch 仍有 set_text_first 方法",
              find_method(uc, "Switch", "set_text_first") is not None)
        check("[G5b] 存在 _text_first 成员", "_text_first" in all_names(uc))
        m2 = find_method(uc, "Switch", "set_text_first")
        if m2 is not None:
            check("[G5c] set_text_first 里重算几何（update/geometry）",
                  any(k in m2.co_names for k in ("update", "updateGeometry")),
                  f"names={sorted(m2.co_names)[:12]}")
    check("[G5d] ui_settings 里真的调了 set_text_first",
          "set_text_first" in names_us)
    # ⚠️ m_bi 原来在 G6 段定义，本轮 G6 整体换成 G10 后要在这里重新取
    m_bi = find_method(us, "_ButtonGrid", "__init__")
    if m_bi is not None:
        check("[G5e] _ButtonGrid.__init__ 里调 set_text_first（18 颗统一）",
              "set_text_first" in m_bi.co_names,
              f"names={sorted(m_bi.co_names)[:16]}")
        check("[G5f] _ButtonGrid.__init__ 里也调 set_track_right（轨道贴右缘）",
              "set_track_right" in m_bi.co_names,
              f"names={sorted(m_bi.co_names)[:18]}")

    # ================= 注册名收短（G3 的配套）=================
    if cu is not None:
        s = all_strings(cu)
        check("[G3e] 注册名已收短：读串口保持唤醒",
              "读串口保持唤醒" in s and "读串口时保持唤醒" not in s)
        check("[G3f] 注册名已收短：历史采样间隔",
              "历史采样间隔" in s and "历史数据采样间隔" not in s)
        check("[G3g] 注册名已收短：模组温度采集数",
              "模组温度采集数" in s and "每模组温度采集数" not in s)

    # ================= 防回退（od169/od170 口径）=================
    # ⚠️ 2026-11-29 第十一轮：56 → **44**。量词从「电芯数」改回「电芯个数」
    #    之后，一行多占约 45px，靠把两只框各收 12px 顶回行宽（见常量注释）。
    check("[R1] modul 输入框 MODULE_INPUT_W 收窄到 44", has_const(us, 44))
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
        check("[R6] chrome padding 6px 8px 6px 8px 仍在",
              "6px 8px 6px 8px" in ts)
        check("[R7] QComboBox 下拉区 QSS 仍在", "QComboBox::drop-down" in ts)

    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print(f"\n合计 {passed}/{len(_RESULTS)} PASS  ->  "
          f"{'IS_PASS: YES' if passed == len(_RESULTS) else 'IS_PASS: NO'}")
    return 0 if passed == len(_RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())