"""渲染第七轮改动后的设置面板关键区域（只读，不写 QSettings）。

产出 _check/g7/shot_*.png：
    rows     电压/温度数据行数下拉 + 主题/界面材质行
    ranges   电压范围 / 断线阈值 / 温度范围（已去箭头）
    right    面板右缘 + 滚动条

用法：
    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_g7_shot.py
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, Qt, QRect                     # noqa: E402
from PySide6.QtTest import QTest                                 # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea          # noqa: E402

import ui_settings                                               # noqa: E402
import ui_theme                                                  # noqa: E402
from ui_theme import ui_font                                     # noqa: E402

try:
    from main_window import BUTTON_SPECS
except Exception:                                                # noqa: BLE001
    BUTTON_SPECS = ()

OUT = os.path.join(_ROOT, "_check", "g7")


def settle(app, ms=600):
    QTest.qWait(ms)
    for _ in range(30):
        app.processEvents()


def grab_row(dlg, keys, name, pad=10):
    """把 keys 里第一批控件所在那一行抓下来（整宽横带）。

    ⛔ 2026-11-29 第七轮：两个坑
       ① 不能直接 mapTo(dlg) —— 目标行若在滚动区视口外，y 会超出 dlg.height()，
          y1-y0 变负 → grab 出 0x0。先 ensureWidgetVisible 滚进视口。
       ② 不能往上找「视口子控件」当行容器 —— 那是整个表单容器，抓到整窗。
          改按控件自身 y/height 取横带（pad 放宽一点包住左侧标签）。
    """
    w = dlg._custom_widgets.get(keys[0])
    if w is None:
        print(f"  {name}: 找不到 {keys[0]}")
        return
    sa = dlg.findChild(QScrollArea)
    if sa is not None:
        sa.ensureWidgetVisible(w, 0, 80)
        settle(QApplication.instance(), 250)
    p = w.mapTo(dlg, QPoint(0, 0))
    h = w.height()
    y0 = max(0, p.y() - pad - 8)
    y1 = min(dlg.height(), p.y() + h + pad + 8)
    if y1 <= y0:
        print(f"  {name}: 目标行不在可视区（y={p.y()} h={h} dlg.h={dlg.height()}）")
        return
    rect = QRect(0, y0, dlg.width(), y1 - y0)
    pix = dlg.grab(rect)
    path = os.path.join(OUT, f"shot_{name}.png")
    pix.save(path)
    print(f"  {name} -> {path}  ({pix.width()}x{pix.height()})  y={p.y()} h={h}")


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

    print("抓图：")
    grab_row(dlg, ("volt_rows",), "rows")
    grab_row(dlg, ("volt_limit_low",), "ranges")
    grab_row(dlg, ("material",), "theme")

    # 右缘 + 滚动条：抓右下角一块
    sa = dlg.findChild(QScrollArea)
    if sa is not None:
        bar = sa.verticalScrollBar()
        bx = bar.mapTo(dlg, QPoint(0, 0)).x()
        rect = QRect(max(0, bx - 260), 0, dlg.width() - max(0, bx - 260),
                     min(dlg.height(), 420))
        pix = dlg.grab(rect)
        path = os.path.join(OUT, "shot_right.png")
        pix.save(path)
        print(f"  right -> {path}  ({pix.width()}x{pix.height()})")

    print(f"\n面板 {dlg.width()}x{dlg.height()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())