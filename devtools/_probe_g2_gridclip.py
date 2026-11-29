"""G2 风险核实：_ButtonGrid 现在 sizeHint 报 2 列（251），但排布仍是 4 列。

若字段列宽度（462）小于 4 列真实需求（503），第 4 列开关会被裁切。
本探针直接量**每颗开关**的几何，看有没有越界/重叠。

用完可删。⛔ 只读。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import QApplication                    # noqa: E402

import ui_settings                                             # noqa: E402
import ui_theme                                                # noqa: E402
from ui_theme import ui_font                                   # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                              # noqa: BLE001
    BUTTON_SPECS = ()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    QTest.qWait(500)
    for _ in range(20):
        app.processEvents()
    QTest.qWait(300)

    if not dlg._button_switches:
        print("没有按钮开关")
        return 1
    first = next(iter(dlg._button_switches.values()))
    grid_widget = first.parentWidget()
    print("PANEL w=%d   网格容器 w=%d" % (dlg.width(), grid_widget.width()))
    print("grid minHint=%s  hint=%s"
          % (grid_widget.minimumSizeHint(), grid_widget.sizeHint()))
    grid = grid_widget.layout()
    print("列距=%d  列数=%d" % (grid.horizontalSpacing(), grid.columnCount()))
    for col in range(grid.columnCount()):
        item = grid.itemAtPosition(0, col) if grid.rowCount() else None
        widest = 0
        for row in range(grid.rowCount()):
            it = grid.itemAtPosition(row, col)
            if it is not None and it.widget() is not None:
                widest = max(widest, it.widget().width())
        print("  col %d  最宽控件=%d" % (col, widest))

    print("-" * 76)
    bad = 0
    limit = grid_widget.width()
    for key, sw in dlg._button_switches.items():
        g = sw.geometry()
        over = g.x() + g.width() - limit
        flag = ""
        if over > 0:
            flag = "  <<< 越界 %d" % over
            bad += 1
        elif g.width() < sw.minimumSizeHint().width():
            flag = "  <<< 被压 %d<%d" % (g.width(), sw.minimumSizeHint().width())
            bad += 1
        print("  %-22s x=%4d w=%4d 右=%4d  min=%4d%s"
              % (key, g.x(), g.width(), g.x() + g.width(),
                 sw.minimumSizeHint().width(), flag))
    print("-" * 76)
    print("越界/被压控件数 = %d / %d" % (bad, len(dlg._button_switches)))
    dlg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())