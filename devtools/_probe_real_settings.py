"""在**真实主窗口**里打开设置面板并截图，取得用户视角的真实尺寸。

⛔ 只 reject 不 accept：不写任何设置（QSettings 不许污染）。
⛔ 不调 select_vehicle / 不改任何配置。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, QRect                      # noqa: E402
from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea        # noqa: E402

import ui_theme                                                # noqa: E402
from ui_theme import ui_font                                   # noqa: E402

OUT = os.path.join(_ROOT, "_check")
os.makedirs(OUT, exist_ok=True)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))

    import main_window
    win = main_window.MainWindow()
    win.resize(1100, 900)
    win.show()
    QTest.qWait(700)
    for _ in range(30):
        app.processEvents()
    QTest.qWait(400)

    win.btn_settings.click()
    QTest.qWait(900)          # 等入场补间落定
    for _ in range(30):
        app.processEvents()
    QTest.qWait(400)

    dlg = win._settings_dialog
    if dlg is None:
        print("settings dialog is None")
        return 1

    fg = dlg.frameGeometry()
    geo = dlg.geometry()
    print("FRAME  %d x %d  at (%d,%d)" % (fg.width(), fg.height(), fg.x(), fg.y()))
    print("CLIENT %d x %d" % (geo.width(), geo.height()))
    print("minW=%d minH=%d" % (dlg.minimumWidth(), dlg.minimumHeight()))
    print("sizeHint=%s" % (dlg.sizeHint(),))

    form = dlg.form
    body = form.parentWidget()
    print("BODY   minHint=%s  w=%d" % (body.minimumSizeHint(), body.width()))
    print("FORM   minSizeW=%d  w=%d" % (form.minimumSize().width(),
                                        body.width()))
    print("FORM   hspace=%d  rows=%d" % (form.horizontalSpacing(), form.rowCount()))

    # 标签列 / 字段列 实际宽度
    from PySide6.QtWidgets import QFormLayout, QLabel
    labs = []
    flds = []
    for r in range(form.rowCount()):
        li = form.itemAt(r, QFormLayout.ItemRole.LabelRole)
        fi = form.itemAt(r, QFormLayout.ItemRole.FieldRole)
        if li and li.widget() is not None:
            labs.append((li.widget().width(),
                         li.widget().text() if isinstance(li.widget(), QLabel)
                         else "?"))
        if fi and fi.widget() is not None:
            flds.append(fi.widget().width())
    labs.sort(reverse=True)
    print("标签列 top5:", [(w, t[:16]) for w, t in labs[:5]])
    print("字段列 max:", max(flds) if flds else 0)

    # 为什么这么宽：找最宽的 3 个字段 / 跨列行
    print("--- 最宽的跨列行 ---")
    wide = []
    for r in range(form.rowCount()):
        sp = form.itemAt(r, QFormLayout.ItemRole.SpanningRole)
        if sp and sp.widget() is not None:
            w = sp.widget()
            wide.append((w.minimumSizeHint().width(), w.width(),
                         type(w).__name__, w.objectName()))
    wide.sort(reverse=True)
    for mw, w, cls, on in wide[:6]:
        print("   spanning %-14s min=%4d w=%4d  %r" % (cls, mw, w, on))

    # 截图（滚动区视口，逐屏）
    shot = dlg.grab()
    shot.save(os.path.join(OUT, "real_panel.png"))
    print("saved real_panel.png %dx%d" % (shot.width(), shot.height()))

    # 整面板 + 每屏
    area = dlg.findChild(QScrollArea)
    if area is not None:
        sb = area.verticalScrollBar()
        print("scroll range 0..%d  page=%d" % (sb.maximum(), sb.pageStep()))
        n = 0
        y = 0
        while y <= sb.maximum() and n < 6:
            sb.setValue(y)
            QTest.qWait(180)
            for _ in range(8):
                app.processEvents()
            p = os.path.join(OUT, "real_scr%d.png" % n)
            area.viewport().grab().save(p)
            print("  saved real_scr%d.png (y=%d)" % (n, y))
            y += sb.pageStep() - 30
            n += 1

    # 只 reject，绝不 accept
    dlg.reject()
    QTest.qWait(300)
    win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())