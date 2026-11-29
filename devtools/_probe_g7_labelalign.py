"""验证「行标签→框 gap 统一」的可行方案（只读，不写 QSettings）。

用户图 4/图 5：主题 / 界面材质 那行的「文字→框」距离与前面的行不统一。

实测现状（_probe_g7_gaps.log）：
    行标签控件都定宽 122，文字左对齐 → 文字右缘→框 = 122 − 文字宽 + 10
        主题(34)       → 98px  ★
        电压数据行数(102) → 30px
        模组温度采集数(119) → 13px
    最大差 87px

历史证伪（2026-11-28.md:250）：setLabelAlignment / FieldGrowthPolicy /
setMaximumWidth 都改变不了字段的 x。唯一有效是 setFixedWidth + setWordWrap，
但标签会折行。→ 换思路：**让文字在定宽控件里靠右**。

方案 A：label.setAlignment(AlignRight|AlignVCenter)
    → gap 恒等于 form hspacing(10)，与文字长短无关。零结构改动。
方案 B：给标签右侧加 1 个 stretch（要动 addRow 结构，风险大）
方案 C：不改（现状）

本探针只替换对齐方式后重量，证明 A 是否真的让 gap 恒等。

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g7_labelalign.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, Qt                            # noqa: E402
from PySide6.QtTest import QTest                                 # noqa: E402
from PySide6.QtWidgets import QApplication, QFormLayout, QLabel  # noqa: E402

import ui_settings                                               # noqa: E402
import ui_theme                                                  # noqa: E402
from ui_theme import ui_font                                     # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                                # noqa: BLE001
    BUTTON_SPECS = ()


def settle(app, ms=500):
    QTest.qWait(ms)
    for _ in range(30):
        app.processEvents()


def measure(dlg, form, tag):
    """量「标签文字右缘 → 字段左缘」的视觉 gap。"""
    host = form.parentWidget()
    out = []
    for row in range(form.rowCount()):
        lab_it = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        fld_it = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
        if lab_it is None or fld_it is None:
            continue
        lab, fld = lab_it.widget(), fld_it.widget()
        if not isinstance(lab, QLabel) or fld is None:
            continue
        txt = lab.text()
        if not txt:
            continue
        tw = lab.fontMetrics().horizontalAdvance(txt)
        lx = lab.mapTo(host, QPoint(0, 0)).x()
        fx = fld.mapTo(host, QPoint(0, 0)).x()
        # 靠右对齐时，文字右缘 = 标签控件右缘
        align = lab.alignment()
        right_aligned = bool(align & Qt.AlignmentFlag.AlignRight)
        text_right = lx + lab.width() if right_aligned else lx + tw
        out.append((txt, lab.width(), tw, fx - text_right,
                    fld.__class__.__name__, right_aligned))
    gaps = [o[3] for o in out]
    print(f"\n--- {tag} ---")
    for txt, lw, tw, g, cls, ra in out:
        flag = "★" if g > 20 else ""
        print(f"  {txt:<16} 标签w={lw:<4} 文字w={tw:<4} gap={g:<4} "
              f"{'右对齐' if ra else '左对齐'} {cls} {flag}")
    if gaps:
        print(f"  ▸ gap min={min(gaps)} max={max(gaps)} "
              f"差={max(gaps) - min(gaps)}")
    return gaps


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    settle(app)
    form = dlg.form

    g0 = measure(dlg, form, "现状（标签文字左对齐）")

    # ---- 方案 A：文字靠右 ----
    for row in range(form.rowCount()):
        it = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        if it is None:
            continue
        w = it.widget()
        if isinstance(w, QLabel):
            w.setAlignment(Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignVCenter)
    settle(app, 400)
    g1 = measure(dlg, form, "方案 A：标签文字右对齐")

    print("\n===== 结论 =====")
    if g0 and g1:
        print(f"  左对齐：差 {max(g0) - min(g0)}px  （最大 {max(g0)}）")
        print(f"  右对齐：差 {max(g1) - min(g1)}px  （最大 {max(g1)}）")
        ok = (max(g1) - min(g1)) <= 2
        print(f"  → 右对齐{'能' if ok else '不能'}让 gap 恒等")
    return 0


if __name__ == "__main__":
    sys.exit(main())