"""查「去箭头」数字框为什么没水平居中（只读）。

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g7_noarrow_center.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import Qt                                        # noqa: E402
from PySide6.QtTest import QTest                                     # noqa: E402
from PySide6.QtWidgets import QApplication                           # noqa: E402

import ui_settings                                                   # noqa: E402
import ui_theme                                                      # noqa: E402
from ui_theme import ui_font                                         # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                                    # noqa: BLE001
    BUTTON_SPECS = ()


def dump(tag, w):
    ed = w._edit
    print(f"  [{tag}] {type(w).__name__} w={w.width()}")
    print(f"      _arrows={w._arrows} _center_text={w._center_text}")
    print(f"      self.alignment()={w.alignment()}")
    print(f"      edit.geometry()={ed.geometry()}  edit.alignment()={ed.alignment()}")
    print(f"      edit.textMargins()={ed.textMargins()}")
    print(f"      edit.width()={ed.width()} text={ed.text()!r}")
    if ed.text():
        fm = ed.fontMetrics()
        tw = fm.horizontalAdvance(ed.text())
        geo = ed.geometry()
        m = ed.textMargins()
        inner_l = geo.x() + m.left()
        inner_r = geo.x() + geo.width() - m.right()
        print(f"      advance={tw} 内容区=[{inner_l},{inner_r}] "
              f"中心={(inner_l + inner_r) / 2:.1f}")
        # 若真 AlignHCenter，墨迹左缘应为
        print(f"      若居中 预期墨迹区间≈[{(inner_l + inner_r) / 2 - tw / 2:.1f}, "
              f"{(inner_l + inner_r) / 2 + tw / 2:.1f}]")
        print(f"      若左对齐 预期墨迹区间≈[{inner_l}, {inner_l + tw}]")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    QTest.qWait(600)
    for _ in range(30):
        app.processEvents()

    print("去箭头框：")
    for key in ("volt_limit_low", "volt_limit_high", "broken_wire_mv",
                "temp_limit_low", "temp_limit_high"):
        w = dlg._custom_widgets.get(key)
        if w is None:
            continue
        w._place_edit()
        app.processEvents()
        dump(key, w)

    print("\n对照（有箭头）：")
    for key in ("volt_limit_low",):
        pass
    w = dlg._custom_widgets.get("history_interval")
    if w is not None:
        w._place_edit()
        app.processEvents()
        dump("history_interval", w)

    print("\n手写实例（应仍居中）：")
    for attr in ("cmb_theme", "spin_vehicle_modules"):
        w = getattr(dlg, attr, None)
        if w is not None and hasattr(w, "_place_edit"):
            w._place_edit()
            app.processEvents()
            dump(attr, w)
    return 0


if __name__ == "__main__":
    sys.exit(main())