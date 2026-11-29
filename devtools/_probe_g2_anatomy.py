"""G2 解剖：body 最小宽 494 到底是哪几行撑出来的。

输出两段：
  ① 每行（含跨列行）的 minimumSizeHint 宽，按宽度倒序 —— 前几名就是"瓶颈行"；
  ② 前三名瓶颈行的**内部**逐控件宽度，看清是哪个字/哪个框占的。

用完可删。⛔ 只读，不改任何东西。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import (QApplication, QFormLayout,     # noqa: E402
                               QLabel, QWidget)

import ui_settings                                             # noqa: E402
import ui_theme                                                # noqa: E402
from ui_theme import ui_font                                   # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                              # noqa: BLE001
    BUTTON_SPECS = ()


def boot():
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
    return app, dlg


def describe(w, depth=1):
    """把一个控件/布局的宽度构成打印出来（缩进 depth 级）。"""
    pad = "    " * depth
    kind = type(w).__name__
    try:
        mini = w.minimumSizeHint().width()
    except Exception:                                          # noqa: BLE001
        mini = -1
    text = ""
    if isinstance(w, QLabel):
        text = " text=%r" % w.text()
    print("%s%-22s min=%4d hint=%4d w=%4d%s"
          % (pad, kind, mini, w.sizeHint().width(), w.width(), text))
    lay = w.layout()
    if lay is None:
        return
    for i in range(lay.count()):
        item = lay.itemAt(i)
        if item is None:
            continue
        child = item.widget()
        if child is not None:
            describe(child, depth + 1)
            continue
        sp = item.spacerItem()
        if sp is not None:
            print("%sspacer              min=%4d hint=%4d"
                  % (pad, sp.minimumSize().width(), sp.sizeHint().width()))
        else:
            sub = item.layout()
            if sub is not None:
                print("%s<sub-layout %s>   min=%4d"
                      % (pad, type(sub).__name__, sub.minimumSize().width()))
                for j in range(sub.count()):
                    si = sub.itemAt(j)
                    if si is None:
                        continue
                    cw = si.widget()
                    if cw is not None:
                        describe(cw, depth + 2)


def main() -> int:
    _app, dlg = boot()
    form = dlg.form
    body = form.parentWidget()
    print("PANEL w=%d minW=%d hint=%d" % (dlg.width(), dlg.minimumWidth(),
                                          dlg.sizeHint().width()))
    print("BODY  min=%d hint=%d w=%d" % (body.minimumSizeHint().width(),
                                         body.sizeHint().width(), body.width()))
    print("FORM  min=%d hint=%d  label_w=%s"
          % (form.minimumSize().width(), form.sizeHint().width(),
             dlg._label_w))

    rows = []
    for r in range(form.rowCount()):
        li = form.itemAt(r, QFormLayout.ItemRole.LabelRole)
        fi = form.itemAt(r, QFormLayout.ItemRole.FieldRole)
        sp = form.itemAt(r, QFormLayout.ItemRole.SpanningRole)
        if sp is not None and sp.widget() is not None:
            w = sp.widget()
            rows.append((w.minimumSizeHint().width(), r,
                         "<span %s>" % type(w).__name__, w))
            continue
        if li is None or fi is None:
            continue
        lw, fw = li.widget(), fi.widget()
        if lw is None or fw is None:
            continue
        label = lw.text() if isinstance(lw, QLabel) else ""
        rows.append((fw.minimumSizeHint().width(), r, label, fw))

    rows.sort(key=lambda t: -t[0])
    print("=" * 92)
    print("%-4s %-26s %8s" % ("row", "label", "fldMin"))
    for mini, r, label, _w in rows[:14]:
        print("%-4d %-26s %8d" % (r, label[:26], mini))

    print("=" * 92)
    for mini, r, label, w in rows[:3]:
        print("---- row %d  %r  fldMin=%d ----" % (r, label, mini))
        describe(w)

    # 车号框 / 赛季框 / 模组数框的真实需求
    print("=" * 92)
    for name in ("spin_vehicle_season", "cmb_vehicle_number",
                 "spin_vehicle_modules", "btn_vehicle_new"):
        cw = getattr(dlg, name, None)
        if cw is None:
            continue
        print("%-22s min=%4d hint=%4d w=%4d"
              % (name, cw.minimumSizeHint().width(), cw.sizeHint().width(),
                 cw.width()))
    dlg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())