"""G2 稳定性：面板在不同宽度下，列数与高度是否自洽、会不会抖动/裁切。

模拟用户拖宽/拖窄窗口，检查：
  ① 每档宽度下落定列数；
  ② 该列数下所有开关是否完整（无越界/无压扁）；
  ③ 网格高度是否等于网格真实 sizeHint（不是被压扁或留白）。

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

    g = next(iter(dlg._button_switches.values())).parentWidget()
    print("面板最小宽 = %d" % dlg.minimumWidth())
    print("%-8s %-6s %-6s %-6s %-8s %s"
          % ("面板宽", "列数", "高度", "真实h", "被裁数", "状态"))
    for width in (532, 560, 580, 600, 620, 660, 700, 760, 820):
        dlg.resize(width, dlg.height())
        QTest.qWait(160)
        for _ in range(12):
            app.processEvents()
        QTest.qWait(120)
        cols = g._columns
        real_h = g._grid.sizeHint().height()
        bad = 0
        for sw in g.switches.values():
            geo = sw.geometry()
            if (geo.width() < sw.minimumSizeHint().width()
                    or geo.height() < sw.minimumSizeHint().height()):
                bad += 1
        ok = "OK" if (bad == 0 and abs(g.height() - real_h) <= 1) else "!!"
        print("%-8d %-6d %-6d %-6d %-8d %s"
              % (dlg.width(), cols, g.height(), real_h, bad, ok))
    dlg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())