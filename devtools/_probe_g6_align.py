"""量第六轮遗留两处：① 2 成员合并行的成员分布；② 按钮网格各列轨道是否对齐。

只读：构造 SettingsDialog 量几何，不保存、不写 QSettings。

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g6_align.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint                             # noqa: E402
from PySide6.QtTest import QTest                              # noqa: E402
from PySide6.QtWidgets import QApplication                    # noqa: E402

import ui_settings                                             # noqa: E402
import ui_theme                                                # noqa: E402
from ui_theme import ui_font                                   # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                              # noqa: BLE001
    BUTTON_SPECS = ()


def settle(app, ms=600):
    QTest.qWait(ms)
    for _ in range(30):
        app.processEvents()


def track_box(sw):
    """开关轨道在本控件坐标系里的矩形（与 _track_rect 同口径）。"""
    r = sw._track_rect()
    return r.left(), r.right()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    settle(app)

    print(f"面板宽 = {dlg.width()}  最小宽 = {dlg.minimumWidth()}")

    # ---------- ① 合并行：全部成员的水平分布 ----------
    print("\n================ ① 合并行成员分布 ================")
    for owner, (title, members) in ui_settings.SettingsDialog._MERGE_GROUPS.items():
        holder = None
        row_label = None
        for key in members:
            widget = dlg._custom_widgets.get(key)
            if widget is None:
                continue
            if holder is None:
                holder = widget.parentWidget()
                # 行标签：拿 holder 的 form 布局找
            break
        if holder is None:
            continue
        # 找行标签：遍历 form 的 row，看哪一行的字段是 holder
        form = None
        w = holder
        while w is not None:
            lay = w.layout()
            if lay is not None and lay.__class__.__name__ == "QFormLayout":
                form = lay
                break
            w = w.parentWidget()
        if form is not None:
            for row in range(form.rowCount()):
                it = form.itemAt(row, form.ItemRole.FieldRole)
                if it is not None and it.widget() is holder:
                    lab_it = form.itemAt(row, form.ItemRole.LabelRole)
                    if lab_it is not None:
                        row_label = lab_it.widget()
                    break

        # holder 内所有直接子控件（子组容器或开关本身）
        hlay = holder.layout()
        cells = []
        for i in range(hlay.count()):
            it = hlay.itemAt(i)
            if it is None:
                continue
            wid = it.widget()
            if wid is None:
                cells.append(("stretch", it.spacerItem() is not None, 0, 0))
                continue
            geo = wid.geometry()
            cells.append((wid.__class__.__name__, False, geo.left(), geo.width()))

        holder_w = holder.width()
        lab_w = row_label.width() if row_label is not None else -1
        lab_txt = row_label.text() if row_label is not None else ""
        print(f"\n[{title}] 成员 {len(members)} 个  holder_w={holder_w} "
              f"行标签'{lab_txt}' w={lab_w}")
        for name, is_sp, left, width in cells:
            if is_sp:
                print(f"    stretch")
            else:
                right_gap = holder_w - (left + width)
                print(f"    {name:<10} left={left:<4} w={width:<4} "
                      f"右余={right_gap}")

    # ---------- ② 按钮网格：每列轨道左/右边缘 ----------
    print("\n================ ② 按钮网格轨道对齐 ================")
    grid_w = None
    for sw in dlg._button_switches.values():
        grid_w = sw.parentWidget()
        break
    if grid_w is None:
        print("没找到按钮网格")
        return 0

    print(f"网格宽={grid_w.width()}  列数={grid_w._columns}  "
          f"水平间距={grid_w._grid.horizontalSpacing()}")
    # 按 QGridLayout 实际位置收集
    g = grid_w._grid
    rows = {}
    for row in range(g.rowCount()):
        for col in range(g.columnCount()):
            it = g.itemAtPosition(row, col)
            if it is None or it.widget() is None:
                continue
            wid = it.widget()
            if not isinstance(wid, ui_controls_switch()):
                continue
            rows.setdefault(col, []).append((row, wid))

    import ui_controls
    for col in sorted(rows):
        print(f"\n  第 {col} 列:")
        for row, sw in sorted(rows[col]):
            tl, tr = track_box(sw)
            gx = sw.mapTo(grid_w, QPoint(0, 0)).x()
            print(f"    r{row:<2} '{sw.text()}'".ljust(46)
                  + f" x={gx:<4} w={sw.width():<4} "
                  f"轨道=[{gx + tl:.0f},{gx + tr:.0f}]")
        # 该列各控件右缘是否一致
        rights = {round(sw.mapTo(grid_w, QPoint(0, 0)).x() + sw.width(), 1)
                  for _r, sw in rows[col]}
        print(f"    → 控件右缘集合: {sorted(rights)}   "
              f"{'对齐' if len(rights) == 1 else '★不对齐★'}")
    return 0


def ui_controls_switch():
    import ui_controls
    return ui_controls.Switch


if __name__ == "__main__":
    sys.exit(main())