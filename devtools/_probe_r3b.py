r"""一次性微探针（round3b，2026-11-28）：标签列宽排行 + 控件内容区几何。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_r3b.py

回答两个问题：
  A. 「读串口时保持唤醒」（原「读串口时保持屏幕唤醒」）改短之后，
     QFormLayout 的标签列到底降到多少？还有哪些标签最宽、各自多少？
     —— 标签列宽 = 全表**最宽**那一枚，所以只有榜首有意义。
  B. 下拉框 / 数字框的**内容区**（去掉边框+内边距+箭头区）有多宽、
     文字墨迹距左边缘多少 px —— 决定 chrome 还能不能收、收了会不会截字。
日志：_check/probe_r3b.log
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QFormLayout, QLabel, QSpinBox, QStyle,
    QStyleOptionComboBox, QStyleOptionSpinBox, QWidget,
)

from ui_settings import (  # noqa: E402
    APPEARANCE_COMBO_W, COMBO_W, HISTORY_INTERVAL_W, SEASON_SPIN_W,
    SHORT_CHOICE_W, SPIN_COMPACT_W, SettingsDialog,
)
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_r3b.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def left_x(dlg: QWidget, widget) -> int:
    return widget.mapTo(dlg, QPoint(0, 0)).x()


def combo_edit_field(combo: QComboBox) -> int:
    """下拉框内容区（文字能占的宽）—— 作者口径与 QStyle 一致。"""
    opt = QStyleOptionComboBox()
    opt.initFrom(combo)
    opt.currentText = combo.currentText()
    rect = combo.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, opt,
        QStyle.SubControl.SC_ComboBoxEditField, combo)
    return rect.width()


def spin_edit_field(spin: QSpinBox) -> int:
    """数字框行内编辑框占的宽（Qt 会自行扣掉右侧按钮区）。"""
    opt = QStyleOptionSpinBox()
    opt.initFrom(spin)
    opt.buttonSymbols = spin.buttonSymbols()
    opt.subControls = QStyle.SubControl.SC_All
    opt.frame = True
    rect = spin.style().subControlRect(
        QStyle.ComplexControl.CC_SpinBox, opt,
        QStyle.SubControl.SC_SpinBoxEditField, spin)
    return rect.width()


def label_ranking(dlg: SettingsDialog) -> None:
    form = dlg.form
    rows: list[tuple[int, str]] = []
    for i in range(form.rowCount()):
        it = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        if it is None or it.widget() is None:
            continue
        w = it.widget()
        txt = w.text() if isinstance(w, QLabel) else "?"
        rows.append((w.sizeHint().width(), txt))
    rows.sort(reverse=True)
    say("=== A. 标签宽度排行（前 12）===")
    say(f"  列宽上限（=最宽标签）= {rows[0][0]}px  {rows[0][1]!r}")
    for width, txt in rows[:12]:
        say(f"  {width:>4}  {txt}")


def row_geometry(dlg: SettingsDialog) -> None:
    form = dlg.form
    say("\n=== A2. 逐行：标签右缘 → 字段左缘 的空隙 ===")
    for i in range(form.rowCount()):
        it_l = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        it_f = form.itemAt(i, QFormLayout.ItemRole.FieldRole)
        if it_l is None or it_f is None:
            continue
        lw, fw = it_l.widget(), it_f.widget()
        if lw is None or fw is None or not lw.isVisibleTo(dlg):
            continue
        txt = lw.text() if isinstance(lw, QLabel) else "?"
        if not txt:
            continue
        gap = left_x(dlg, fw) - (left_x(dlg, lw) + lw.width())
        say(f"  {txt[:20]:<22} 标签w={lw.width():>4} 字段x={left_x(dlg, fw):>4}"
            f" 字段w={fw.width():>4}  空隙={gap:>4}")


def control_geometry(dlg: SettingsDialog) -> None:
    say("\n=== B. 控件内容区 vs 常量 ===")
    say(f"  常量：COMBO_W={COMBO_W} APPEARANCE_W={APPEARANCE_COMBO_W}"
        f" HISTORY_W={HISTORY_INTERVAL_W} SHORT_W={SHORT_CHOICE_W}"
        f" SPIN_COMPACT_W={SPIN_COMPACT_W} SEASON_SPIN_W={SEASON_SPIN_W}")

    combos = [("主题", getattr(dlg, "cmb_theme", None)),
              ("界面材质", getattr(dlg, "cmb_material", None)),
              ("开屏动画", getattr(dlg, "cmb_splash", None))]
    for key in ("soc_source", "volt_source", "history_interval"):
        combos.append((key, dlg._custom_widgets.get(key)))
    for name, w in combos:
        if w is None:
            say(f"  [{name}] 不存在")
            continue
        fm = w.fontMetrics()
        widest = max((fm.horizontalAdvance(w.itemText(i))
                      for i in range(w.count())), default=0)
        say(f"  [{name:<16}] w={w.width():>4} 内容区={combo_edit_field(w):>4}"
            f" 最长条目={widest:>4} 余量={combo_edit_field(w) - widest:>4}"
            f" minHint={w.minimumSizeHint().width():>4}")

    spins = [("暂停定位行数", dlg._custom_widgets.get("pause_snap_lines")),
             ("行数（最大化）", dlg._custom_widgets.get("pause_snap_lines_max")),
             ("赛季", getattr(dlg, "spin_vehicle_season", None)),
             ("模组个数", getattr(dlg, "spin_module_count", None))]
    for name, s in spins:
        if s is None:
            say(f"  [{name}] 不存在")
            continue
        _txt = s.currentText() if isinstance(s, QComboBox) else s.text()
        if not isinstance(s, QSpinBox):
            # 赛季 / 模组个数在部分档案状态下是下拉框，按内容区量法走
            widest = max((s.fontMetrics().horizontalAdvance(s.itemText(i))
                          for i in range(s.count())), default=0)
            say(f"  [{name:<16}] {s.__class__.__name__} w={s.width():>4}"
                f" 内容区={combo_edit_field(s):>4} 最长条目={widest:>4}"
                f" 当前={_txt!r} minHint={s.minimumSizeHint().width():>4}")
            continue
        say(f"  [{name:<16}] w={s.width():>4} 编辑区={spin_edit_field(s):>4}"
            f" 文本={_txt!r} adv={s.fontMetrics().horizontalAdvance(_txt)}"
            f" minHint={s.minimumSizeHint().width():>4}")


def selftest_need(dlg: SettingsDialog) -> None:
    """复算 selftest「定制功能注册表」那条宽度断言要的 _need。

    ⚠️ 这条**必须**在真实面板里算：selftest 用的是
    ``_fm.horizontalAdvance(str(spec["maximum"])) + ARROW_W + TEXT_MARGIN[0+2]``，
    字体/DPI 一变数值就变。上一轮 66 是拿 "advance=34" 定的，得复核。
    """
    from PySide6.QtWidgets import QSpinBox as _QSpinBox

    import customization
    from ui_controls import ChevronSpinBox as _Spin
    say("\n=== C. selftest 宽度断言复算（无 suffix 的短数字框）===")
    for spec in customization.specs():
        w = dlg._custom_widgets.get(spec["key"])
        if not isinstance(w, _QSpinBox) or spec.get("suffix"):
            continue
        fm = w.fontMetrics()
        adv = fm.horizontalAdvance(str(spec["maximum"]))
        need = adv + _Spin.ARROW_W + _Spin.TEXT_MARGIN[0] + _Spin.TEXT_MARGIN[2]
        say(f"  [{spec['key']:<22}] 字体={w.font().family()}/"
            f"{w.font().pointSizeF()} max={spec['maximum']!r} adv={adv:>3}"
            f" need={need:>3} 实宽={w.width():>3}")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_scheme("dark")
    # ⛔ 与 main.py / selftest 同一套起手环境，否则量到的字号与 chrome 都不是真机
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    app.setStyleSheet(qss())

    dlg = SettingsDialog("dark")
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    for _ in range(3):
        app.processEvents()

    say(f"面板宽={dlg.width()}  表单 horizontalSpacing={dlg.form.horizontalSpacing()}"
        f" verticalSpacing={dlg.form.verticalSpacing()}")
    label_ranking(dlg)
    row_geometry(dlg)
    control_geometry(dlg)
    selftest_need(dlg)

    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())