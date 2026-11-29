r"""一次性微探针（2026-11-29 第二版）：值框里**文字墨迹**与**箭头墨迹**的
实际列区间，用来判断"把文字摆到整框中线"会不会压到箭头。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_center_w.py

用户 2026-11-29 新口径：「像这样的框里面字符距离两侧的距离都要相等，这明显
不相等，别的框也一样」—— 要比的是**字符墨迹到框左右两缘**的距离，不是到
"去掉箭头的内容区"两缘。上一轮按内容区居中，赛季框实测左 14 / 右 33。

本探针把控件渲染出来，按列算"墨迹强度"（该列明暗差的最大值），再把连续的
墨迹列切成若干段，逐段打印 —— 这样一眼能看出：文字占哪几列、chevron 占哪
几列、中间还剩多少空隙。

⛔ 起手环境必须与 selftest 一字不差（Fusion + ui_font(12.5) + 全局 qss），
   少设一次 Fusion 字体就退化，量到的一切都不是真机的。
日志：_check/probe_center_w.log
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

LOG_PATH = ROOT / "_check" / "probe_center_w.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def ink_runs(widget: QWidget) -> list[tuple[int, int]]:
    """把控件渲染出来，按列判墨迹，切成连续段（**逻辑像素**，相对控件左缘）。

    判据同 _measure_ink_center：一列的明暗差 > 60 就算有内容。
    内部按设备像素扫，最后折成逻辑像素，避免 dpr=1.25/2 时边界反复。
    """
    dpr = widget.devicePixelRatioF() or 1.0
    img = widget.grab().toImage().convertToFormat(
        QImage.Format.Format_Grayscale8)
    if img.isNull() or img.width() < 8 or img.height() < 4:
        return []
    bits = img.constBits()
    if bits is None:
        return []
    data = bits.tobytes()
    bpl = img.bytesPerLine()
    pad = int(3 * dpr)
    y_lo, y_hi = pad, max(img.height() - pad, pad + 1)
    hot: list[int] = []
    for x in range(img.width()):
        col = data[y_lo * bpl + x: (y_hi - 1) * bpl + x + 1: bpl]
        if col and (max(col) - min(col)) > 60:
            hot.append(x)
    if not hot:
        return []
    runs: list[tuple[int, int]] = []
    start = prev = hot[0]
    for x in hot[1:]:
        if x - prev > int(1.5 * dpr):        # 断档 > 1.5 逻辑像素就分段
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    return [(int(round(a / dpr)), int(round((b + 1) / dpr))) for a, b in runs]


def report(name: str, widget: QWidget, arrow_w: int) -> None:
    if widget is None:
        say(f"  [{name:<20}] 不存在")
        return
    w = widget.width()
    text = (widget.currentText() if isinstance(widget, QComboBox)
            else widget.text())
    adv = widget.fontMetrics().horizontalAdvance(text)
    # ✅ 2026-11-29 第五轮：可编辑框（车号/波特率/保留行数）**也居中**，与
    #    不可编辑框共用一条准绳。上一轮「所有可打字框都不居中」已被用户推翻。
    #    原理：居中时内层 QLineEdit 撑满 [EDIT_TARGET_X, w−ARROW_W)，其中心
    #    (EDIT_TARGET_X + w − ARROW_W)/2 = (w−13)/2，代入 CHEVRON_INK_INSET=14
    #    后恒等于 (1 + w − 14)/2，所以下面这套"左内缘 ↔ 箭头墨迹"的判据对
    #    可编辑框同样成立，不必另开分支。
    #    ⚠️ 唯一例外是文字装不下时 _place_editable 退回左对齐（居中会裁掉首尾），
    #    那时这里会报"两边不等距"—— 量短文案不触发。
    editable = isinstance(widget, QComboBox) and widget.isEditable()
    runs = ink_runs(widget)
    runs_s = " ".join(f"{a}-{b}" for a, b in runs) if runs else "(无)"
    say(f"  [{name:<20}] w={w:>4} t={adv:>3} text={text!r:<11} 墨迹段: {runs_s}")

    if not runs:
        return
    # 文字段 = 最左那一段（arrow 在最右）；箭头段 = 最右那一段（若与文字分离）
    t_left, t_right = runs[0][0], runs[-1][1]
    if len(runs) >= 2:
        # 文字可能多位数字被断开，取"箭头之前"的并集
        gs = runs[-1]
        t_runs = runs[:-1]
        t_left = t_runs[0][0]
        t_right = t_runs[-1][1]
        glyph = f"chevron {gs[0]}-{gs[1]}"
        gap_to_glyph = gs[0] - t_right
    else:
        glyph = "(单段)"
        gap_to_glyph = -1
    # ⛔⛔ 2026-11-29 **第三版**口径（用户原话）：「我的意思是字符中央距离左边框
    #    和箭头的距离相等」。所以右界是**箭头墨迹左缘**，不是框的右缘 ——
    #    按框右缘算（第二版）会把箭头右侧那片空白也均分进去，文字偏右约 6.5px。
    ink_start = 1                                  # 左 1px 描边内缘
    if gap_to_glyph >= 0:
        ink_end = t_right + gap_to_glyph           # 箭头墨迹左缘
    else:
        ink_end = w - 1                            # 无箭头：退回整框内缘
    gap_l = t_left - ink_start
    gap_r = ink_end - t_right
    c = (t_left + t_right) / 2.0
    target = (ink_start + ink_end) / 2.0
    say(f"       左={gap_l:>3} 右={gap_r:>3} 差={gap_l - gap_r:>+4}"
        f" | 中心={c:>6.1f} 应={target:>5.1f} 偏={c - target:>+6.1f}"
        f" | {glyph} 文字→箭头={gap_to_glyph:>3}")
    if editable:
        say(f"       {'✅ 到左边框与到箭头等距（可编辑框也已居中）' if abs(gap_l - gap_r) <= 2 else '❌ 两边不等距'}")
    else:
        say(f"       {'✅ 到左边框与到箭头等距' if abs(gap_l - gap_r) <= 2 else '❌ 两边不等距'}")


def collect(dlg: SettingsDialog) -> None:
    say("=== 全部下拉框（ChevronComboBox，箭头 ARROW_W=20）===")
    combos: list[tuple[str, object]] = [
        ("主题", getattr(dlg, "cmb_theme", None)),
        ("界面材质", getattr(dlg, "cmb_material", None)),
        ("开屏动画", getattr(dlg, "cmb_splash", None)),
        ("赛季", getattr(dlg, "spin_vehicle_season", None)),
        ("车号", getattr(dlg, "cmb_vehicle_number", None)),
    ]
    for key in ("soc_source", "volt_source", "history_interval"):
        combos.append((key, dlg._custom_widgets.get(key)))
    for name, wdg in combos:
        report(name, wdg, 20)

    say("\n=== 全部数字框（ChevronSpinBox，箭头 ARROW_W=22）===")
    spins: list[tuple[str, object]] = [
        ("模组数", getattr(dlg, "spin_vehicle_modules", None)),
    ]
    for key, wdg in sorted(dlg._custom_widgets.items()):
        if isinstance(wdg, QSpinBox):
            spins.append((key, wdg))
    for name, wdg in spins:
        aw = 22 if getattr(wdg, "_arrows", True) else 0
        report(name, wdg, aw)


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

    say(f"面板宽={dlg.width()}  dpr={dlg.devicePixelRatioF()}")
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
