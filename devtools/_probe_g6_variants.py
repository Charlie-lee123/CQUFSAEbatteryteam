"""第六轮续：把「2 成员合并行」的三种排法渲染出来对比，并保存截图。

只读：构造 SettingsDialog 量几何 + 抓图，不写 QSettings、不保存设置。

用户诉求（2026-11-29 图1）：「改的不对啊，得均匀排布啊」——针对
「启动时最大化 / 最大化时保留任务栏」这一行。

方案 A：中点 stretch + 末尾 stretch（空白对半分）
方案 B：只在中点放 stretch（第二个成员贴右端，占满整行）
方案 C：现状（只有末尾 stretch，成员紧挨、右边留 75px）

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g6_variants.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, QRectF                     # noqa: E402
from PySide6.QtGui import QPixmap                             # noqa: E402
from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import QApplication                    # noqa: E402

import ui_settings                                             # noqa: E402
import ui_theme                                                # noqa: E402
from ui_theme import ui_font                                   # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                              # noqa: BLE001
    BUTTON_SPECS = ()

OUT = os.path.join(_ROOT, "_check", "g6")


def settle(app, ms=500):
    QTest.qWait(ms)
    for _ in range(30):
        app.processEvents()


def find_row(dlg, holder):
    """返回 (row_label, form_row) —— 按 holder 反查它在 QFormLayout 的哪一行。"""
    w = holder
    form = None
    while w is not None:
        lay = w.layout()
        if lay is not None and lay.__class__.__name__ == "QFormLayout":
            form = lay
            break
        w = w.parentWidget()
    if form is None:
        return None, -1
    for row in range(form.rowCount()):
        it = form.itemAt(row, form.ItemRole.FieldRole)
        if it is not None and it.widget() is holder:
            lab = form.itemAt(row, form.ItemRole.LabelRole)
            return (lab.widget() if lab is not None else None), row
    return None, -1


def dump(holder, tag):
    hlay = holder.layout()
    items = []
    for i in range(hlay.count()):
        it = hlay.itemAt(i)
        if it is None:
            continue
        wid = it.widget()
        if wid is None:
            items.append(("stretch", None))
        else:
            items.append((wid.__class__.__name__, wid))
    print(f"  [{tag}] holder_w={holder.width()}")
    prev_right = None
    for name, wid in items:
        if wid is None:
            print("      <stretch>")
            continue
        geo = wid.geometry()
        gap = "" if prev_right is None else f" gap={geo.left() - prev_right}"
        print(f"      {name:<16} left={geo.left():<4} w={geo.width():<4}{gap}")
        prev_right = geo.left() + geo.width()
    tail = holder.width() - prev_right if prev_right is not None else 0
    print(f"      末尾空白 = {tail}")


def grab(holder, path):
    pm = holder.grab()
    dpr = pm.devicePixelRatio() or 1.0
    print(f"      grab {pm.width()}x{pm.height()} dpr={dpr} -> {path}")
    pm.save(path, "PNG")


def clear_stretches(hlay):
    """摘掉布局里所有 stretch（从尾往前摘，保持子控件顺序不变）。"""
    for i in range(hlay.count() - 1, -1, -1):
        it = hlay.itemAt(i)
        if it is not None and it.widget() is None:
            hlay.takeAt(i)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    settle(app)

    key = "startup_maximized"
    holder = dlg._custom_widgets[key].parentWidget()
    label, _row = find_row(dlg, holder)
    print(f"面板宽={dlg.width()}  行标签='{label.text() if label else '?'}' "
          f"w={label.width() if label else -1}")

    # ---------- C：现状 ----------
    print("\n===== 方案 C（现状：只有末尾 stretch）=====")
    dump(holder, "C")
    grab(holder, os.path.join(OUT, "row_C_current.png"))

    hlay = holder.layout()

    # ---------- A：中点 + 末尾（空白对半分）----------
    clear_stretches(hlay)
    # 现状顺序：Switch, QLabel, Switch；在第一个 Switch 之后插中点
    hlay.insertStretch(1, 1)
    hlay.addStretch(1)
    holder.updateGeometry()
    settle(app, 400)
    print("\n===== 方案 A（中点 + 末尾，空白对半分）=====")
    dump(holder, "A")
    grab(holder, os.path.join(OUT, "row_A_half.png"))

    # ---------- B：只有中点（第二个成员贴右端）----------
    clear_stretches(hlay)
    hlay.insertStretch(1, 1)
    holder.updateGeometry()
    settle(app, 400)
    print("\n===== 方案 B（只有中点，占满整行）=====")
    dump(holder, "B")
    grab(holder, os.path.join(OUT, "row_B_full.png"))

    # ---------- 按钮网格现状 ----------
    print("\n===== 按钮网格现状 =====")
    gw = next(iter(dlg._button_switches.values())).parentWidget()
    print(f"  网格 {gw.width()}x{gw.height()} 列数={gw._columns}")
    grab(gw, os.path.join(OUT, "grid_current.png"))
    print(f"\n产物目录: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())