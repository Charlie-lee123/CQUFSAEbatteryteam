r"""一次性微探针：量 ChevronComboBox / ChevronSpinBox 的 chrome 与裸下限。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_chrome_r3.py

目的（用户 2026-11-28 图 4~7「这种还是大了」）：
  · 下拉框 (ChevronComboBox) **没有** minimumSizeHint 覆写 → setFixedWidth 设到
    内容下限之下，布局仍按 QComboBox 的 minHint 撑开（这正是车号框卡 91px 的根因）。
  · 要收窄就必须知道：chrome = minHint - 文字宽 到底是多少（边框+内边距+箭头区）。
  · 数字框 (ChevronSpinBox) 已有覆写（minimumWidth>0 时以它为准），但要知道
    **不设 fixedWidth 时** super() 报多少，才能判断还能不能再收。
日志：_check/probe_chrome_r3.log
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from ui_controls import ChevronComboBox, ChevronSpinBox  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_chrome_r3.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def combo_probe(app, texts) -> None:
    say("\n=== ChevronComboBox：chrome 实测 ===")
    for t in texts:
        c = ChevronComboBox()
        c.addItem(t)
        c.show()
        app.processEvents()
        fm = c.fontMetrics()
        adv = fm.horizontalAdvance(t)
        mn = c.minimumSizeHint().width()
        sh = c.sizeHint().width()
        say(f"  {t!r:<12} advance={adv:>3}  minimumSizeHint={mn:>3}"
            f"  sizeHint={sh:>3}  → chrome(minHint)={mn - adv:>3}"
            f"  chrome(sizeHint)={sh - adv:>3}")
        c.hide()
        c.deleteLater()
    app.processEvents()


def combo_fixed_probe(app, text, widths) -> None:
    say(f"\n=== ChevronComboBox setFixedWidth 是否真的能压到 {text!r} 之下 ===")
    for w in widths:
        c = ChevronComboBox()
        c.addItem(text)
        c.setFixedWidth(w)
        c.show()
        app.processEvents()
        say(f"  fixedWidth={w:>3} → 实际 width={c.width():>3}"
            f"  minHint={c.minimumSizeHint().width():>3}")
        c.hide()
        c.deleteLater()
    app.processEvents()


def spin_probe(app, texts) -> None:
    say("\n=== ChevronSpinBox：裸下限（不设 fixedWidth）===")
    for t in texts:
        s = ChevronSpinBox()
        s.setRange(0, 64)
        s.setValue(int(t))
        s.show()
        app.processEvents()
        fm = s.fontMetrics()
        adv = fm.horizontalAdvance(t)
        mn = s.minimumSizeHint().width()
        sh = s.sizeHint().width()
        say(f"  值 {t!r:<6} advance={adv:>3}  minimumSizeHint={mn:>3}"
            f"  sizeHint={sh:>3}  → chrome(minHint)={mn - adv:>3}")
        s.hide()
        s.deleteLater()
    app.processEvents()


def spin_fixed_probe(app, value, widths) -> None:
    say(f"\n=== ChevronSpinBox setFixedWidth（值 {value}）===")
    for w in widths:
        s = ChevronSpinBox()
        s.setRange(0, 64)
        s.setValue(value)
        s.setFixedWidth(w)
        s.show()
        app.processEvents()
        say(f"  fixedWidth={w:>3} → 实际 width={s.width():>3}"
            f"  minHint={s.minimumSizeHint().width():>3}"
            f"  sizeHint={s.sizeHint().width():>3}")
        s.hide()
        s.deleteLater()
    app.processEvents()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    set_scheme("dark")
    # ⛔ 必须 1:1 复刻自测/main.py 的起手环境（selftest.py:9137-9140）：
    #    `app.setStyle("Fusion")` + `app.setFont(ui_font(12.5))`。
    #    少设 Fusion 时 QComboBox/QSpinBox 的 minimumSizeHint 走另一套算法，
    #    量出的 chrome 与下限都和真机不是一回事。
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    app.setStyleSheet(qss())

    combo_probe(app, ("本地", "主控", "毛玻璃", "液态玻璃", "10 秒", "300 秒",
                      "utf-8", "自定义文件…"))
    combo_fixed_probe(app, "主控", (86, 80, 76, 72, 68, 64))
    spin_probe(app, ("7", "20", "64"))
    spin_fixed_probe(app, 7, (66, 60, 56, 52))

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())