"""量四项诉求的当前几何（只读，不写 QSettings）。

① 行标签文字右缘 → 字段左缘的**视觉** gap（逐行）
   —— 用户图 4/图 5 说「后面一个文字和框的距离和前面一个不统一」
② 合并行内小标签 → 框的 gap（对照 ①）
③ 滚动条 handle 到面板右缘 / 视口右缘的距离（用户图 2）
④ 带 suffix 的数字框宽（为隐藏箭头后的收窄定基准）

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g7_gaps.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, Qt                            # noqa: E402
from PySide6.QtTest import QTest                                # noqa: E402
from PySide6.QtWidgets import (QApplication, QFormLayout,       # noqa: E402
                               QLabel, QScrollArea)

import ui_settings                                              # noqa: E402
import ui_theme                                                 # noqa: E402
from ui_theme import ui_font                                    # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                               # noqa: BLE001
    BUTTON_SPECS = ()


def settle(app, ms=600):
    QTest.qWait(ms)
    for _ in range(30):
        app.processEvents()


def text_fm(w):
    return w.fontMetrics()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    ui_theme.apply_scheme("dark")
    dlg = ui_settings.SettingsDialog("dark", 60, BUTTON_SPECS, ())
    dlg.resize(dlg.sizeHint())
    dlg.show()
    settle(app)

    form: QFormLayout = dlg.form
    print(f"面板 {dlg.width()}x{dlg.height()}  "
          f"_label_w={getattr(dlg, '_label_w', None)}  "
          f"form hspacing={form.horizontalSpacing()}")

    # ---------- ① 每行：行标签文字右缘 → 字段左缘 ----------
    print("\n===== ① 行标签 → 字段 的视觉 gap（只看单控件字段行）=====")
    print(f"{'行标签':<16}{'标签控件w':>9}{'文字w':>7}{'尾空白':>8}"
          f"{'字段x':>8}{'视觉gap':>9}  字段类型")
    rows = []
    for row in range(form.rowCount()):
        lab_it = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        fld_it = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
        if lab_it is None or fld_it is None:
            continue
        lab = lab_it.widget()
        fld = fld_it.widget()
        if not isinstance(lab, QLabel) or fld is None:
            continue
        txt = lab.text()
        if not txt:
            continue
        tw = lab.fontMetrics().horizontalAdvance(txt)
        lw = lab.width()
        # 字段左缘（相对 form）
        fx = fld.mapTo(form.parentWidget(), QPoint(0, 0)).x()
        lx = lab.mapTo(form.parentWidget(), QPoint(0, 0)).x()
        tail = lw - tw                     # 标签控件里文字右侧的空白
        # ⛔ 2026-11-29 第七轮：标签改成**右对齐**后，文字右缘 = 控件右缘。
        #    这里必须跟着判 alignment，否则算出来的 gap 恒等于旧口径（踩过：
        #    改完对齐后探针仍报 87px 差，误判成"没生效"）。
        ra = bool(lab.alignment() & Qt.AlignmentFlag.AlignRight)
        text_right = (lx + lw) if ra else (lx + tw)
        visual_gap = fx - text_right       # 文字右缘 → 字段左缘
        rows.append((txt, lw, tw, tail, fx, visual_gap))
        print(f"{txt:<16}{lw:>9}{tw:>7}{tail:>8}{fx:>8}{visual_gap:>9}  "
              f"{'右' if ra else '左'} {fld.__class__.__name__}")

    if rows:
        gaps = [r[5] for r in rows]
        print(f"\n视觉 gap: min={min(gaps)} max={max(gaps)} "
              f"差={max(gaps) - min(gaps)}")

    # ---------- ② 合并行内小标签 → 框 ----------
    print("\n===== ② 合并行内小标签 → 框 的 gap =====")
    for owner, (title, members) in ui_settings.SettingsDialog._MERGE_GROUPS.items():
        if len(members) < 2:
            continue
        first = dlg._custom_widgets.get(members[0])
        second = dlg._custom_widgets.get(members[1])
        if first is None or second is None:
            continue
        holder = first.parentWidget()
        if holder is None or holder.layout() is None:
            continue
        gx = holder.mapTo(form.parentWidget(), QPoint(0, 0)).x()
        f_right = first.mapTo(form.parentWidget(), QPoint(0, 0)).x() + first.width()
        # 第二成员的小标签 = second 左边最近的 QLabel
        h = holder.layout()
        small = None
        for i in range(h.count()):
            it = h.itemAt(i)
            w = it.widget() if it is not None else None
            if isinstance(w, QLabel) and w.parentWidget() is holder:
                small = w
        if small is None:
            # 可能包在子组里
            cell = second.parentWidget()
            if cell is not None and cell is not holder and cell.layout() is not None:
                cl = cell.layout()
                for i in range(cl.count()):
                    it = cl.itemAt(i)
                    w = it.widget() if it is not None else None
                    if isinstance(w, QLabel):
                        small = w
        if small is None:
            print(f"  [{title}] 第二成员无小标签")
            continue
        sw_txt = small.text()
        sw_tw = small.fontMetrics().horizontalAdvance(sw_txt) if sw_txt else 0
        sx = small.mapTo(form.parentWidget(), QPoint(0, 0)).x()
        s_w = small.width()
        secx = second.mapTo(form.parentWidget(), QPoint(0, 0)).x()
        print(f"  [{title}]")
        print(f"      首成员 {first.__class__.__name__:<16} "
              f"x={first.mapTo(form.parentWidget(), QPoint(0, 0)).x()} w={first.width()}")
        print(f"      小标签 '{sw_txt}' x={sx} w={s_w} 文字w={sw_tw} "
              f"尾空白={s_w - sw_tw}")
        print(f"      → 小标签文字右缘→框 gap = {secx - (sx + sw_tw)}   "
              f"(控件级 {secx - (sx + s_w)})")

    # ---------- ③ 滚动条几何 ----------
    print("\n===== ③ 滚动条到右缘的距离 =====")
    sa = dlg.findChild(QScrollArea)
    if sa is not None:
        bar = sa.verticalScrollBar()
        panel_w = dlg.width()
        vp = sa.viewport()
        bar_x_in_panel = bar.mapTo(dlg, QPoint(0, 0)).x()
        vp_right_in_panel = vp.mapTo(dlg, QPoint(0, 0)).x() + vp.width()
        print(f"面板宽={panel_w}")
        print(f"  scrollarea 几何={sa.geometry()}  x={sa.mapTo(dlg, QPoint(0,0)).x()}"
              f" w={sa.width()}")
        print(f"  viewport 右缘(面板坐标)={vp_right_in_panel}")
        print(f"  bar x={bar_x_in_panel} w={bar.width()} → bar 右缘={bar_x_in_panel + bar.width()}")
        print(f"  ▸ bar 右缘 → 面板右缘 = {panel_w - (bar_x_in_panel + bar.width())}")
        print(f"  ▸ handle 绘制区（QSS margin 3px 2px）= "
              f"[{bar.x() + 2}, {bar.x() + bar.width() - 2}] 相对 scrollarea")
        body = sa.widget()
        if body is not None:
            print(f"  body 几何={body.geometry()} w={body.width()}"
                  f"  (viewport w={vp.width()})")
            print(f"  ▸ body 右边距 = {body.width()} - 内容右缘?"
                  f"  body_layout margins={body.layout().contentsMargins()}")
    else:
        print("没找到 QScrollArea")

    # ---------- ④ 带 suffix 的数字框 ----------
    print("\n===== ④ 数字框宽度 / 箭头状态 =====")
    for key, w in sorted(dlg._custom_widgets.items()):
        if w.__class__.__name__ != "ChevronSpinBox":
            continue
        arrows = getattr(w, "_arrows", "?")
        print(f"  {key:<24} w={w.width():<4} arrows={arrows} "
              f"suffix='{w.suffix()}' range={w.minimum()}~{w.maximum()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())