r"""一次性微探针（2026-11-29）：设置面板里每个控件的**文字水平位置**。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_center_h.py

用户 2026-11-28 截图点名「把这种数据都放正中心」—— 截到的是「本地」这种
短选项下拉框，文字明显贴左。

本探针抓每个控件的渲染，按**列**扫明暗差找到文字墨迹的左右边缘，报：
  · 左留白 = 墨迹左缘 − 控件左缘
  · 右留白 = 控件右缘 − 墨迹右缘（⚠️ 有箭头区时分成"到箭头"和"到真实右缘"两说）
  · 偏差 = 左留白 − 右留白（0 = 真居中，正 = 偏右，负 = 偏左）

⛔ 起手环境必须与 selftest:9137-9140 一字不差（Fusion + ui_font(12.5) +
   全局 qss），否则字体退化、量到的一切都不是真机的。
日志：_check/probe_center_h.log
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
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QSpinBox, QWidget,
)

from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_center_h.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def ink_span(widget: QWidget, right_guard: int = 0
             ) -> tuple[int, int] | None:
    """扫出控件里文字墨迹的左右列（**逻辑像素**，相对控件左缘）。

    ``right_guard`` 是要排除的右侧像素数（箭头区），只在扫的时候跳过，
    返回的坐标仍是控件自身坐标系（所以"到真实右缘"由调用方算）。

    判据与 _combo_label_ink_offset 同源：一列里明暗差 > 60 就算有内容。
    """
    dpr = widget.devicePixelRatioF() or 1.0
    gray = widget.grab().toImage().convertToFormat(
        QImage.Format.Format_Grayscale8)
    width, height = gray.width(), gray.height()
    if gray.isNull() or width < 8 or height < 4:
        return None
    bits = gray.constBits()
    if bits is None:
        return None
    data = bits.tobytes()
    bpl = gray.bytesPerLine()
    # 竖直方向缩一点：上下各让开 3 逻辑像素，避开边框与圆角
    pad = int(3 * dpr)
    y_lo, y_hi = pad, max(height - pad, pad + 1)
    x_hi = max(width - int(right_guard * dpr), 1)
    cols = []
    for x in range(width):
        if x >= x_hi:
            break
        col = [data[y * bpl + x] for y in range(y_lo, y_hi)]
        if col and (max(col) - min(col)) > 60:
            cols.append(x)
    if not cols:
        return None
    return int(cols[0] / dpr), int((cols[-1] + 1) / dpr)


def report(name: str, widget: QWidget, arrow_w: int) -> None:
    """量一个控件并打印左右留白。"""
    if widget is None:
        say(f"  [{name:<18}] 不存在")
        return
    span = ink_span(widget, right_guard=arrow_w)
    w = widget.width()
    text = (widget.currentText() if isinstance(widget, QComboBox)
            else widget.text())
    if span is None:
        say(f"  [{name:<18}] w={w:>4} 量不到墨迹（text={text!r}）")
        return
    left, right = span
    # ⛔ 居中分母要区分有/无箭头：
    #    有箭头 → 文字该在"去掉右侧箭头区"的内容区里居中（用户看到的框
    #    右边界是箭头左边那一块，箭头本身是装饰）；
    #    无箭头 → 整个框宽。
    domain = w - arrow_w
    gap_l = left
    gap_r = domain - right
    center = (left + right) / 2.0
    off = center - domain / 2.0
    say(f"  [{name:<18}] w={w:>4} text={text!r:<10}"
        f" 墨迹=[{left:>3},{right:>3}] 左留白={gap_l:>3} 右留白={gap_r:>3}"
        f" 中心={center:>6.1f} 应={domain / 2.0:>5.1f} 偏={off:>+6.1f}")


def collect(dlg: SettingsDialog) -> None:
    say("=== A. ChevronComboBox（下拉框）===")
    say("  ⚠️「偏」= 墨迹中心 − 内容区中线；负=偏左，|偏| ≤1.5 才算居中")
    combos: list[tuple[str, object, int]] = [
        ("主题", getattr(dlg, "cmb_theme", None), 20),
        ("界面材质", getattr(dlg, "cmb_material", None), 20),
        ("开屏动画", getattr(dlg, "cmb_splash", None), 20),
        ("赛季", getattr(dlg, "spin_vehicle_season", None), 20),
        ("车号", getattr(dlg, "cmb_vehicle_number", None), 20),
        ("历史车号", getattr(dlg, "cmb_history", None), 20),
        ("上传车号", getattr(dlg, "cmb_upload", None), 20),
    ]
    for key in ("soc_source", "volt_source", "history_interval"):
        combos.append((key, dlg._custom_widgets.get(key), 20))
    for name, w, aw in combos:
        report(name, w, aw)

    say("\n=== B. ChevronSpinBox（数字框）===")
    spins: list[tuple[str, object, int]] = [
        ("模组数", getattr(dlg, "spin_vehicle_modules", None), 0),
        ("近 N 天", getattr(dlg, "spin_db_days", None), 0),
    ]
    for key in ("pause_snap_lines", "pause_snap_lines_max",
                "volt_limit_low", "volt_limit_high",
                "temp_limit_low", "temp_limit_high"):
        spins.append((key, dlg._custom_widgets.get(key), 0))
    for name, s, aw in spins:
        # 有箭头的框：文字该在 (w − ARROW_W) 里居中
        if s is not None and getattr(s, "_arrows", False):
            aw = 22
        report(name, s, aw)

    say("\n=== C. 车辆区逐模组数字框（电芯个数 / 温度采集个数）===")
    for key, wdg in sorted(dlg._custom_widgets.items()):
        if isinstance(wdg, QSpinBox) and key not in (
                "pause_snap_lines", "pause_snap_lines_max",
                "volt_limit_low", "volt_limit_high",
                "temp_limit_low", "temp_limit_high", "db_days"):
            aw = 22 if getattr(wdg, "_arrows", False) else 0
            report(key, wdg, aw)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_scheme("dark")
    # ⛔ 与 main.py / selftest 同一套起手环境（见 selftest:9137-9140）
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    app.setStyleSheet(qss())

    dlg = SettingsDialog("dark")
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    for _ in range(6):
        app.processEvents()

    say(f"面板宽={dlg.width()}")
    collect(dlg)

    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())