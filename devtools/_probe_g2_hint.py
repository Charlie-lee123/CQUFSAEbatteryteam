"""G2：sizeHint 才是上屏宽度（main_window 取 frameGeometry）。
把 form 每行的 sizeHint 拆出来，找出真正的"宽"来源。

用完可删。⛔ 只读。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import (QApplication, QFormLayout,     # noqa: E402
                               QLabel)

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

    form = dlg.form
    body = form.parentWidget()
    scroll = body.parentWidget()
    print("PANEL w=%d minW=%d hint=%d" % (dlg.width(), dlg.minimumWidth(),
                                          dlg.sizeHint().width()))
    print("BODY  min=%d hint=%d w=%d" % (body.minimumSizeHint().width(),
                                         body.sizeHint().width(), body.width()))
    print("FORM  min=%d hint=%d  label_w=%d  hspace=%d"
          % (form.minimumSize().width(), form.sizeHint().width(),
             dlg._label_w, form.horizontalSpacing()))
    print("SCROLL hint=%d  minHint=%d" % (scroll.sizeHint().width(),
                                          scroll.minimumSizeHint().width()))

    rows = []
    for r in range(form.rowCount()):
        sp = form.itemAt(r, QFormLayout.ItemRole.SpanningRole)
        fi = form.itemAt(r, QFormLayout.ItemRole.FieldRole)
        li = form.itemAt(r, QFormLayout.ItemRole.LabelRole)
        if sp is not None and sp.widget() is not None:
            w = sp.widget()
            rows.append((w.sizeHint().width(), r, "<span %s>" % type(w).__name__))
            continue
        if fi is None or fi.widget() is None:
            continue
        t = ""
        if li is not None and isinstance(li.widget(), QLabel):
            t = li.widget().text()
        rows.append((fi.widget().sizeHint().width(), r, t))
    rows.sort(key=lambda x: -x[0])
    print("-" * 70)
    print("按字段 sizeHint 倒序（前 10）：")
    for h, r, t in rows[:10]:
        print("  row %-3d %-24s %4d" % (r, t[:24], h))
    dlg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())