r"""一次性几何探针（round3，2026-11-28）：量「标签↔控件」间距与各类框的实测宽。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_settings_round3.py

只读构造 SettingsDialog（不 show 主窗、不 accept/save、不写任何 QSettings），
打印每一项的：
  · 行标签宽 / 字段容器左缘 x / 标签右缘到字段左缘的**空隙**
  · 控件实际宽度、minimumSizeHint().width()、sizeHint().width()
  · 下拉框内容文字宽（算 chrome 用）

目的（用户 2026-11-28 七张截图）：
  A. 「SOC 数据来源」「主题」「暂停定位行数」这些行，标签到框之间隔了半个屏幕
     —— 要量出 gap 到底是多少、是 QFormLayout 的 horizontalSpacing 撑的还是
     FieldRole 列宽撑的（form 里最宽的那一项把整列拉宽，短控件靠左贴不动）。
  B. 「10 秒」「本地」「主控」「7」这几种框还是大 —— 要量出真实宽度、
     minimumSizeHint 硬下限、以及内容+chrome 的**理论最小宽**。
日志：_check/probe_settings_round3.log
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QFormLayout, QLabel, QWidget,
)

import customization  # noqa: E402
from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_settings_round3.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def left_x(dialog: QWidget, widget) -> int:
    return widget.mapTo(dialog, QPoint(0, 0)).x()


def right_x(dialog: QWidget, widget) -> int:
    p = widget.mapTo(dialog, QPoint(0, 0))
    return p.x() + widget.width()


def dump_form_rows(dlg: SettingsDialog) -> None:
    """遍历 QFormLayout 的每一行，量**真实**的标签列与字段列。

    ⛔ 不能用 ``_custom_rows[key][0]`` 量：合并行的 owner 标签是另一个
    ``self._label(...)`` 实例（见 `_build_custom_section` 里
    ``form.addRow(self._label(self._MERGE_GROUPS[_owner][0]), _holder)``），
    `_custom_rows` 里存的那个 row_label **从未加进任何布局**，它的
    width() 是 QWidget 未布局时的默认 640 —— 上一版探针就是这么量出
    「空隙 = -428px」这种假数据的。必须走 form.itemAt(i, LabelRole)。
    """
    form = dlg.form
    say(f"{'标签':<24} {'标签x':>5} {'标签w':>5} {'字段x':>5}"
        f" {'字段w':>5} {'空隙':>5}  控件类型")
    for i in range(form.rowCount()):
        it_l = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        it_f = form.itemAt(i, QFormLayout.ItemRole.FieldRole)
        if it_l is None or it_f is None:
            continue
        lw, fw = it_l.widget(), it_f.widget()
        if lw is None or fw is None:
            continue
        lx, lright = left_x(dlg, lw), right_x(dlg, lw)
        fx = left_x(dlg, fw)
        txt = lw.text() if isinstance(lw, QLabel) else "?"
        if not txt:
            continue
        say(f"{txt[:22]:<24} {lx:>5} {lw.width():>5} {fx:>5}"
            f" {fw.width():>5} {fx - lright:>5}  {fw.__class__.__name__}")


def dump_row(dlg: SettingsDialog, key: str, title: str) -> None:
    """打印某个定制项的 标签 / 控件 几何。"""
    row = dlg._custom_rows.get(key)
    if row is None:
        say(f"  [{key}] 未登记")
        return
    label, field = row
    lx, lrx = left_x(dlg, label), right_x(dlg, label)
    fx, frx = left_x(dlg, field), right_x(dlg, field)
    gap = fx - lrx
    hint_min = field.minimumSizeHint().width()
    hint = field.sizeHint().width()
    say(f"  [{key}] {title}")
    say(f"      标签 x={lx} 右缘={lrx} (w={label.width()})"
        f"   控件 x={fx} w={field.width()} 右缘={frx}")
    say(f"      → 标签右缘到控件左缘的空隙 = {gap}px")
    say(f"      控件 minimumSizeHint={hint_min}  sizeHint={hint}"
        f"  fixed={field.minimumWidth()}")
    # 控件内文字宽（下拉框/数字框的内容）
    txt = ""
    try:
        txt = field.currentText()
    except AttributeError:
        try:
            txt = field.text()
        except AttributeError:
            txt = ""
    if txt:
        adv = field.fontMetrics().horizontalAdvance(txt)
        say(f"      文本 {txt!r} advance={adv}px"
            f" → 理论最小总宽(内容+chrome48)={adv + 48}")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_scheme("dark")
    app.setStyleSheet(qss())



    dlg = SettingsDialog("dark")
    dlg.setAttribute(__import__("PySide6.QtCore", fromlist=["Qt"]).Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    app.processEvents()

    say(f"面板宽 = {dlg.width()}   body 宽 = {dlg.body.width() if hasattr(dlg, 'body') else '?'}")

    # ---- 表单本身的参数 ----
    say("\n=== QFormLayout 参数 ===")
    for name in dir(dlg):
        pass
    form = getattr(dlg, "form", None)
    if isinstance(form, QFormLayout):
        say(f"  horizontalSpacing = {form.horizontalSpacing()}")
        say(f"  verticalSpacing   = {form.verticalSpacing()}")
        say(f"  labelAlignment    = {form.labelAlignment()}")
        say(f"  fieldGrowthPolicy = {form.fieldGrowthPolicy()}")
        say(f"  rowWrapPolicy     = {form.rowWrapPolicy()}")
        # 最宽的标签有多宽
        widest = 0
        widest_txt = ""
        for i in range(form.rowCount()):
            it = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
            if it is None:
                continue
            w = it.widget()
            if w is None:
                continue
            sw = w.sizeHint().width()
            if sw > widest:
                widest = sw
                widest_txt = w.text() if isinstance(w, QLabel) else "?"
        say(f"  最宽标签 = {widest}px ({widest_txt!r})")

    # ---- A. 用户点名的三行（标签到框太远）----
    say("\n=== A. 全表逐行几何（用户：间隔太远了）===")
    dump_form_rows(dlg)

    say("\n=== A2. 点名项细节 ===")
    for key, title in (
        ("soc_source", "SOC 数据来源"),
        ("volt_source", "总电压来源"),
        ("material", "界面材质"),
        ("pause_snap_lines", "暂停定位行数"),
        ("history_interval", "历史数据采样间隔"),
    ):
        dump_row(dlg, key, title)

    # ---- B. 各类框的实测宽度 ----
    say("\n=== B. 框宽度实测（用户：这种还是大了）===")
    combo_keys = ("theme", "material", "soc_source", "volt_source",
                  "history_interval", "splash_anim")
    for key in combo_keys:
        row = dlg._custom_rows.get(key)
        if row is None:
            continue
        w = row[1]
        say(f"  [{key}] {w.__class__.__name__} width={w.width()}"
            f" minHint={w.minimumSizeHint().width()}"
            f" sizeHint={w.sizeHint().width()}"
            f" minWidth={w.minimumWidth()}")

    spin_keys = ("pause_snap_lines", "maximize_lines",
                 "volt_rows", "temp_rows", "season")
    for key in spin_keys:
        row = dlg._custom_rows.get(key)
        if row is None:
            continue
        w = row[1]
        say(f"  [{key}] {w.__class__.__name__} width={w.width()}"
            f" minHint={w.minimumSizeHint().width()}"
            f" sizeHint={w.sizeHint().width()}"
            f" minWidth={w.minimumWidth()}")

    say("\n=== 车辆区的赛季 / 模组个数 ===")
    for attr in ("cmb_season", "spin_module_count", "cmb_vehicle"):
        w = getattr(dlg, attr, None)
        if w is None:
            say(f"  [{attr}] 不存在")
            continue
        say(f"  [{attr}] {w.__class__.__name__} width={w.width()}"
            f" minHint={w.minimumSizeHint().width()}"
            f" sizeHint={w.sizeHint().width()}")

    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())