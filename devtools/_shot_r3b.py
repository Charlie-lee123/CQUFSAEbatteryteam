r"""一次性截图探针：把设置面板的几行真实渲染出来，给判据看。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_shot_settings_r3.py

⛔ 只读：构造 SettingsDialog 截图，不 accept/save、不写 QSettings。
产物：_check/shot_r3/*.png（整面板 + 用户点名的几行放大）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QFormLayout, QLabel  # noqa: E402

from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

OUT = ROOT / "_check" / "shot_r3b"


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    set_scheme("dark")
    app.setStyleSheet(qss())

    dlg = SettingsDialog("dark")
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dlg.show()
    app.processEvents()
    app.processEvents()

    OUT.mkdir(parents=True, exist_ok=True)
    dlg.grab().save(str(OUT / "00_full.png"))
    print(f"整面板 {dlg.width()}x{dlg.height()} → 00_full.png")

    # 按标签文字抓单行（裁成「标签 + 框」的横向条带）
    want = {
        "主题": "01_theme",
        "SOC 数据来源": "02_soc_source",
        "总电压来源": "03_volt_source",
        "暂停定位行数": "04_pause",
        "历史数据采样间隔": "05_history",
        "材质效果": "06_glass",
        "开屏动画": "07_splash",
        "读串口时保持唤醒": "08_widest",
    }
    form = dlg.form
    for i in range(form.rowCount()):
        it_l = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        if it_l is None or it_l.widget() is None:
            continue
        lab = it_l.widget()
        if not isinstance(lab, QLabel):
            continue
        name = want.get(lab.text())
        if not name:
            continue
        y = lab.mapTo(dlg, QPoint(0, 0)).y()
        h = max(lab.height(), 40) + 12
        y0 = max(0, y - 6)
        pm = dlg.grab()
        rect = pm.rect().intersected(
            __import__("PySide6.QtCore", fromlist=["QRect"]).QRect(
                0, y0, pm.width(), min(h, pm.height() - y0)))
        pm.copy(rect).save(str(OUT / f"{name}.png"))
        print(f"{name}: y={y} h={h} → {name}.png")

    dlg.close()
    dlg.deleteLater()
    app.processEvents()
    print(f"\n产物目录：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())