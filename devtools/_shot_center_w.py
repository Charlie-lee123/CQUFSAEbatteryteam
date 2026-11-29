r"""一次性微探针（2026-11-29）：把用户点名的两个框按 **2 倍**抓下来，
存成 PNG 供人工判读「字符到今天两侧的距离是否相等」。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_shot_center_w.py

用户两张截图（clipboard-2026-11-29T04-17-51-*）实测就是 dpr=2 的
「赛季」下拉框与「温度行数」数字框，所以这里也用 2 倍渲染，方便逐像素对比。
产物：_check/shot_center/{tag}_new2x.png（原尺寸）+ {tag}_new4x.png（放大 4 倍）
日志：_check/shot_center_w.log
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
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

OUT = ROOT / "_check" / "shot_center"
LOG_PATH = ROOT / "_check" / "shot_center_w.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def shoot(widget, tag: str) -> None:
    """按控件原生 dpr 抓图，另存一份 4 倍放大图。"""
    pix = widget.grab()
    dpr = pix.devicePixelRatioF()
    dst = OUT / f"{tag}_new2x.png"
    pix.save(str(dst))
    img = pix.toImage()
    # 放大 4 倍（NEAREST 保持像素边界清晰，方便看留白）
    big = img.scaled(img.width() * 4, img.height() * 4,
                     Qt.AspectRatioMode.IgnoreAspectRatio,
                     Qt.TransformationMode.FastTransformation)
    big.save(str(OUT / f"{tag}_new4x.png"))
    say(f"  [{tag:<16}] 逻辑 {widget.width()}x{widget.height()}"
        f"  dpr={dpr}  原图 {img.width()}x{img.height()}  → {dst.name}")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_scheme("dark")
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    app.setStyleSheet(qss())

    dlg = SettingsDialog("dark")
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    for _ in range(6):
        app.processEvents()

    say("=== 用户点名 / 代表性值框（2 倍抓图）===")
    shoot(dlg.spin_vehicle_season, "season")      # 用户截图 #1
    shoot(dlg._custom_widgets.get("temp_rows"), "temp_rows")   # 用户截图 #2
    shoot(dlg.cmb_theme, "theme")
    shoot(dlg._custom_widgets.get("volt_limit_low"), "volt_low")

    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
