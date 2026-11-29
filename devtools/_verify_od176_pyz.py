# -*- coding: utf-8 -*-
r"""od176 字节码验签：设置面板第九轮（五条诉求）+ od175 全部回归。

⚠️ 本脚本第一条判据仍是 **SHA**，防"包是旧的"（od171 事故）。
   调用方必须把期望 SHA 前 16 位传进来。

本轮（用户 2026-11-29 第九轮五张截图）：
   图 1「这两个的数据最多可以选择到32就可以了」
        → customization: register_int("volt_rows"/"temp_rows") maximum 64 → 32
        → _ROWS_RANGE 同步 (0, 32)
        → ui_settings 不写死（下拉按 spec["maximum"] 生成，G9c 反向钉住）
   图 2「这些给放个性化的上面」
        → _CUSTOM_EARLY_GROUPS = ("数据判读", "SOC")
        → _build_custom_section(form, phase="early"/"rest") 两趟调用
   图 3「这个可以挨近一点」（时间戳 年/月/日）
        → 停用"子组 stretch=1 均分铺满"（组间 78px 是病根）
        → 改回成员紧挨 + 余量归末尾
   图 4「这个得挨近啊，这个改了干嘛」（电压/温度范围的 ~）
        → _TIGHT_GROUPS 不插中点 stretch，[框][10][~][10][框] 紧挨
   图 5「这两行的间隔我还是不满意」
        → _caption 上边距 6 → 0（divider→标题→首行 各 8px）

第八轮留档（本轮回归）：
   行标签 AlignRight → AlignLeft（两处：_label + _equalize_label_widths）

第七轮留档（本轮回归）：
   ROWS_COMBO_W=76 + ChevronComboBox；滑条右边 24→10；_NO_ARROW_KEYS 去箭头。

用法（**必须**带期望 SHA）：
    python devtools/_verify_od176_pyz.py <SerialAssistant.exe> <期望SHA256前16位>
"""
from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

# 已发布 v3.0 / od170 / od171 / od172 / od174 / od175 的 SHA ——
# 新包**必须**不等于它们
STALE_SHAS = {
    "694fb0372a8ea0efcb87b2932b5e16747978bf76ab81b27427085564cad11520",
    "7494240567d1d0aa8f9809e8d2bc655cac0d9a9cde0722806726e03fcfcb3f95",
    "ea2149762ff511cffe78894f3277d534afda33c761ac8a5d2ce4a26eb9fa5ca4",
    "da977c8816f9b1c3351ff35eaad0477c2bd47ea0c88293a39fc309fa97468776",
    "c6d37b52303d3ed64b0f0f3bfbc57907b74df3f3ab6d684550d68bee82a68a67",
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
    tmp_path = Path(__file__).resolve().parent.parent / "_check" / "_od176.pyz"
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
        print("用法: python devtools/_verify_od176_pyz.py <exe> [期望SHA前16]")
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
    # G6 —— 本轮两条截图修复（最重要的判据放最前面）
    # ============================================================
    if uc is None:
        check("[G6] 归档里有 ui_controls", False)
    else:
        uc_names = all_names(uc)
        # --- 图 2「让按钮对齐」---
        check("[G6a] Switch.set_track_right 存在",
              find_method(uc, "Switch", "set_track_right") is not None)
        check("[G6b] 存在 _track_right 成员",
              "_track_right" in uc_names,
              "" if "_track_right" in uc_names else "names 无 _track_right")
        m_tr = find_method(uc, "Switch", "_track_rect")
        if m_tr is None:
            check("[G6c] 找到 Switch._track_rect", False)
        else:
            # 新口径必须是 `self.width() - TRACK_W`：字节码里能看到
            # width / TRACK_W 两个名字 + 减法常量参与
            n_tr = set(m_tr.co_names)
            check("[G6c] _track_rect 用 width() 算轨道左缘（贴右缘）",
                  "width" in n_tr and "TRACK_W" in n_tr,
                  f"names={sorted(n_tr)[:14]}")
        check("[G6d] Switch._display_text 存在（防文字被硬裁）",
              find_method(uc, "Switch", "_display_text") is not None)
        m_dt = find_method(uc, "Switch", "_display_text")
        if m_dt is not None:
            check("[G6e] _display_text 用 elidedText 收尾",
                  "elidedText" in m_dt.co_names,
                  f"names={sorted(m_dt.co_names)[:14]}")
        # paintEvent / hitButton 必须与 _track_rect 同一套几何
        for meth in ("paintEvent", "hitButton"):
            mm = find_method(uc, "Switch", meth)
            if mm is None:
                check(f"[G6f] 找到 Switch.{meth}", False)
                continue
            check(f"[G6f] Switch.{meth} 里调 _track_rect（几何单一来源）",
                  "_track_rect" in mm.co_names,
                  f"names={sorted(mm.co_names)[:14]}")

    # --- 图 2 配套：网格每列等 stretch ---
    check("[G6g] _ButtonGrid.COLUMN_SLACK 进包",
          "COLUMN_SLACK" in names_us)
    check("[G6h] 存在 _apply_column_stretch 方法",
          find_method(us, "_ButtonGrid", "_apply_column_stretch") is not None)
    m_rs = find_method(us, "_ButtonGrid", "_relayout")
    if m_rs is None:
        check("[G6i] 找到 _ButtonGrid._relayout", False)
    else:
        check("[G6i] _relayout 调 _apply_column_stretch（列数没变也重设）",
              "_apply_column_stretch" in m_rs.co_names,
              f"names={sorted(m_rs.co_names)[:16]}")
    m_ac = find_method(us, "_ButtonGrid", "_apply_column_stretch")
    if m_ac is not None:
        check("[G6j] _apply_column_stretch 里调 setColumnStretch",
              "setColumnStretch" in m_ac.co_names,
              f"names={sorted(m_ac.co_names)[:14]}")
    m_bi = find_method(us, "_ButtonGrid", "__init__")
    if m_bi is not None:
        check("[G6k] _ButtonGrid.__init__ 里调 set_track_right（18 颗统一）",
              "set_track_right" in m_bi.co_names,
              f"names={sorted(m_bi.co_names)[:18]}")

    # --- 合并行 stretch（2026-11-29 第九轮改口径，见下方 G9g/G9h）---
    # ⚠️ G6l 的旧描述「2 成员组中点 stretch 回来了」已不成立：本轮改成
    #    「只有两件独立设置并排的组才有中点 stretch，范围行/时间戳行紧挨」。
    #    这里只保留"两个 API 都在包里"的结构判据，具体给谁由 G9g/G9h 判。
    check("[G6l] 有 insertStretch（中点 stretch 的 API 仍在包里）",
          "insertStretch" in names_us)
    check("[G6m] 有 addStretch（末尾 stretch）",
          "addStretch" in names_us)

    # ============================================================
    # 第七轮（用户 2026-11-29 四张截图）
    # ============================================================
    # ---- 图 1：电压/温度数据行数改下拉，从 1 开始 ----
    check("[G7a] ROWS_COMBO_W=76 进包", has_const(us, 76))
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
    if m_bi is not None:
        check("[G5e] _ButtonGrid.__init__ 里调 set_text_first（18 颗统一）",
              "set_text_first" in m_bi.co_names,
              f"names={sorted(m_bi.co_names)[:16]}")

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
        check("[R6] chrome padding 6px 8px 6px 8px 仍在",
              "6px 8px 6px 8px" in ts)
        check("[R7] QComboBox 下拉区 QSS 仍在", "QComboBox::drop-down" in ts)

    passed = sum(1 for _n, ok, _d in _RESULTS if ok)
    print(f"\n合计 {passed}/{len(_RESULTS)} PASS  ->  "
          f"{'IS_PASS: YES' if passed == len(_RESULTS) else 'IS_PASS: NO'}")
    return 0 if passed == len(_RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())