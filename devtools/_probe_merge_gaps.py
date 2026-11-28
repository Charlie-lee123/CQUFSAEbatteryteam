r"""一次性微探针：把**合并行容器内部**每个控件的 x / 宽 / 间隙全打出来。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_merge_gaps.py

⛔ 只读：构造 SettingsDialog，不 show 主窗、不 accept/save、不写 QSettings。

用户 2026-11-28 三张截图（SOC 数据来源 / 主题 / 暂停定位行数）都指向合并行
—— 上一轮把余量"中点 + 末尾各一枚 stretch 对半分"改成左右两半。要判断到底是
"分半本身太散"还是"标签列 170px 把首控件推走"，必须逐控件量 x。
日志：_check/probe_merge_gaps.log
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
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QFormLayout, QLabel, QWidget,
)

from ui_settings import SettingsDialog  # noqa: E402
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_merge_gaps.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def dump_container(dlg, title: str, holder: QWidget) -> None:
    """逐个打印 holder 内子控件的 x（相对 holder）与宽，以及相邻间隙。"""
    kids = [w for w in holder.findChildren(QWidget)
            if w.parentWidget() is holder and w.isVisibleTo(holder)]
    if not kids:
        say(f"  [{title}] 容器里没有直接子控件")
        return
    say(f"  [{title}] 容器宽 = {holder.width()}")
    items = []
    for w in kids:
        p = w.mapTo(holder, QPoint(0, 0))
        txt = ""
        if isinstance(w, QLabel):
            txt = w.text()
        else:
            try:
                txt = w.currentText()
            except AttributeError:
                txt = ""
        items.append((p.x(), w.width(), w.__class__.__name__, txt))
    items.sort(key=lambda t: t[0])
    prev_end = None
    for x, w_, cls, txt in items:
        gap = "" if prev_end is None else f"  ← 间隙 {x - prev_end:>4}px"
        say(f"      x={x:>4} w={w_:>4}  {cls:<18} {txt!r}{gap}")
        prev_end = x + w_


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

    form = dlg.form
    say(f"面板宽 = {dlg.width()}   form hSpacing = {form.horizontalSpacing()}")

    # 每个 LabelRole 标签宽 + FieldRole 起点（这就是"标签到框"的空隙来源）
    say("\n=== 每行：标签右缘 → 字段左缘 ===")
    label_w = {}
    for i in range(form.rowCount()):
        it_l = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        it_f = form.itemAt(i, QFormLayout.ItemRole.FieldRole)
        if not (it_l and it_f and it_l.widget() and it_f.widget()):
            continue
        lw, fw = it_l.widget(), it_f.widget()
        if not isinstance(lw, QLabel) or not lw.text():
            continue
        lx = lw.mapTo(dlg, QPoint(0, 0)).x()
        fx = fw.mapTo(dlg, QPoint(0, 0)).x()
        label_w[lw.text()] = (lx, lw.width(), fx)
        say(f"  {lw.text()[:20]:<22} 标签x={lx:>3} w={lw.width():>3}"
            f"  字段x={fx:>3}  → 空隙 {fx - (lx + lw.width()):>3}px")

    # 三张截图对应的合并行：把容器内部拆开看
    say("\n=== 合并行容器内部（用户点名的三行）===")
    targets = {
        "主题": "主题 + 界面材质",
        "SOC 数据来源": "SOC 数据来源 + 总电压来源",
        "暂停定位行数": "暂停定位行数 + 行数（最大化）",
        "电压数据行数": "电压数据行数 + 温度采集数据行数",
        "时间戳显示": "年/月/日/时钟带日期",
        "启动时最大化": "启动时最大化 + 最大化时保留任务栏",
    }
    for i in range(form.rowCount()):
        it_l = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        it_f = form.itemAt(i, QFormLayout.ItemRole.FieldRole)
        if not (it_l and it_f and it_l.widget() and it_f.widget()):
            continue
        lw, fw = it_l.widget(), it_f.widget()
        if not isinstance(lw, QLabel):
            continue
        name = targets.get(lw.text())
        if name is None:
            continue
        say(f"\n[{name}]")
        dump_container(dlg, name, fw)

    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(_LOG), encoding="utf-8")
    print(f"\n日志：{LOG_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())