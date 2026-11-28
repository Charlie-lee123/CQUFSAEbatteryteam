r"""一次性截图探针（2026-11-29）：逐个值框**自身** grab，判读文字是否水平居中。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_shot_center_h.py

⛔ 只读：构造 SettingsDialog 截图，不 accept/save、不写 QSettings。
⛔ 为什么不截整面板再裁：设置面板比视口高，整面板 grab 只能拿到顶端一屏，
   按标签 y 坐标裁剪会裁到别的地方（上一版就裁到了「取消/确定」）。
   直接对控件 grab()，坐标天然正确。
产物：_check/shot_center/*.png（每个值框一张，4 倍放大便于判读）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

OUT = ROOT / "_check" / "shot_center"
SCALE = 3


def save(widget, name: str) -> None:
    pix = widget.grab()
    if pix.isNull():
        print(f"  {name}: grab 失败")
        return
    img = pix.toImage().convertToFormat(QImage.Format.Format_RGB32)
    big = img.scaled(img.width() * SCALE, img.height() * SCALE,
                     Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.FastTransformation)
    big.save(str(OUT / f"{name}.png"))
    print(f"  {name}: {img.width()}x{img.height()} → {name}.png")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    set_scheme("dark")
    app.setStyleSheet(qss())

    dlg = SettingsDialog("dark")
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dlg.show()
    for _ in range(6):
        app.processEvents()

    OUT.mkdir(parents=True, exist_ok=True)
    print("=== 用户截图里那一类（SOC / 总压来源）===")
    for key in ("soc_source", "volt_source", "history_interval"):
        w = dlg._custom_widgets.get(key)
        if w is not None:
            save(w, key)

    print("=== 设置面板其它值框 ===")
    for attr in ("cmb_theme", "cmb_material", "cmb_splash",
                 "spin_vehicle_season", "cmb_vehicle_number",
                 "spin_vehicle_modules"):
        w = getattr(dlg, attr, None)
        if w is not None:
            save(w, attr)

    print("=== 窄数字框（电芯个数 / 温度采集个数）===")
    for key in ("cells_per_module", "temps_per_module",
                "pause_snap_lines", "volt_limit_low", "temp_limit_low"):
        w = dlg._custom_widgets.get(key)
        if w is not None:
            save(w, key)

    dlg.close()
    dlg.deleteLater()
    app.processEvents()
    print(f"\n产物目录：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())