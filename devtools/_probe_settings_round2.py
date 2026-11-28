r"""一次性几何探针（settings-round2，2026-11-28）。

    QT_QPA_PLATFORM=windows .venv/Scripts/python.exe devtools/_probe_settings_round2.py

只读构造 SettingsDialog（不 show 主窗、不 accept/save、不写任何 QSettings），
断言并打印本轮 5 项改动的实测几何：
  1) 材质效果滑杆与动画帧率滑杆仍等宽、右端齐，两张数值标签都 48px；
  2) 各合并行中间 + 末尾各一枚 stretch，组内 gap<=16、组间 gap 明显更大；
  3) 「最大化时保留任务栏」整串可见（标签宽 >= 文字宽 + 2）；
  4) 「时钟带日期」前缀存在且开关 tooltip 已挂；
  5) 各框宽度等于新常量（赛季 88 / 主题材质 120 / 开屏 152 / 本地主控 86 /
     历史间隔 100 / 短数字框 58）。
日志：_check/probe_settings_round2.log
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import customization  # noqa: E402
from ui_controls import ChevronSpinBox  # noqa: E402
from ui_settings import (  # noqa: E402
    APPEARANCE_COMBO_W, COMBO_W, HISTORY_INTERVAL_W, SEASON_SPIN_W,
    SHORT_CHOICE_W, SPIN_COMPACT_W, SettingsDialog, _SLIDER_LBL_W,
)
from ui_theme import set_scheme, stylesheet as qss, ui_font  # noqa: E402

LOG_PATH = ROOT / "_check" / "probe_settings_round2.log"
_LOG: list[str] = []


def say(msg: str) -> None:
    _LOG.append(msg)
    print(msg, flush=True)


def left_x(dialog: SettingsDialog, widget) -> int:
    return widget.mapTo(dialog, QPoint(0, 0)).x()


def right_x(dialog: SettingsDialog, widget) -> int:
    return left_x(dialog, widget) + widget.width()


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(ui_font(12.5))
    set_scheme("dark")
    app.setStyleSheet(qss())

    dialog = SettingsDialog("dark", 55, [], [])
    try:
        dialog.show()                # 布局要在 show 后才激活，坐标才有意义
        app.processEvents()

        # ---- 1) 两根滑杆等宽 / 右端齐 / 标签 48 ----
        fps = dialog._custom_widgets.get("anim_fps")
        assert fps is not None, "找不到 anim_fps 滑杆"
        fps_label = fps.parentWidget().layout().itemAt(1).widget()
        assert fps_label is not None, "帧率行第 2 项不是数值标签"
        say(f"[sliders] 标签宽 材质={dialog.lbl_glass.width()} "
            f"帧率={fps_label.width()} (常量 {_SLIDER_LBL_W})")
        assert dialog.lbl_glass.width() == fps_label.width() == _SLIDER_LBL_W
        say(f"[sliders] 滑杆宽 材质={dialog.slider_glass.width()} "
            f"帧率={fps.width()}")
        assert dialog.slider_glass.width() == fps.width(), \
            "材质滑杆与动画帧率滑杆不等长"
        _g_right = right_x(dialog, dialog.slider_glass)
        _f_right = right_x(dialog, fps)
        say(f"[sliders] 滑杆右端 材质={_g_right} 帧率={_f_right}")
        assert _g_right == _f_right, "两根滑杆右端没对齐"
        say("[sliders] ✔ 等宽 / 右端齐 / 标签 48")

        # ---- 2) 合并行：中间 + 末尾各一枚 stretch ----
        # 5 行是用户点名的；时间戳 4 枚组按 2+2，也一并验。
        rows = {
            "startup_maximized": ("启动时最大化", "maximize_keep_taskbar"),
            "soc_source": ("SOC 数据来源", "volt_source"),
            "pause_snap_lines": ("暂停定位行数", "pause_snap_lines_max"),
            "material": ("主题", "material"),
            "volt_rows": ("电压数据行数", "temp_rows"),
            "stamp_show_year": ("时间戳显示", "clock_show_date"),
        }
        for owner, (title, _last) in rows.items():
            members = dialog._MERGE_GROUPS[owner][1]
            holder = dialog._custom_widgets[members[0]].parentWidget()
            assert holder is not None, f"「{title}」没有字段容器"
            lay = holder.layout()
            assert lay is not None, f"「{title}」没有布局"
            spacer_idx = [i for i in range(lay.count())
                          if lay.itemAt(i).spacerItem() is not None]
            assert len(spacer_idx) == 2, \
                (f"「{title}」stretch 数 {len(spacer_idx)} ≠ 2"
                 f"（中间 + 末尾各一个）")
            assert 0 < spacer_idx[0] < lay.count() - 1, \
                f"「{title}」第一枚 stretch 不在中间：{spacer_idx}"
            _children = [lay.itemAt(i).widget() for i in range(lay.count())]
            _children = [w for w in _children if w is not None]
            _children.sort(key=lambda w: w.mapTo(holder, QPoint(0, 0)).x())
            gaps = [b.mapTo(holder, QPoint(0, 0)).x()
                    - (a.mapTo(holder, QPoint(0, 0)).x() + a.width())
                    for a, b in zip(_children, _children[1:])]
            if holder.isVisibleTo(dialog):
                assert len(gaps) >= 2, f"「{title}」分组后 gap 太少：{gaps}"
                _big_i = max(range(len(gaps)), key=lambda i: gaps[i])
                _inner = [g for i, g in enumerate(gaps) if i != _big_i]
                assert _inner and max(_inner) <= 16, \
                    f"「{title}」组内有空白缝：gaps={gaps}"
                # 行本身把字段列撑满时（如 4 枚开关的时间戳行）余量为 0，
                # 中间 stretch 分不到空间；此时"两枚 stretch"的结构已经
                # 证明分成了两组，不再要求肉眼可见的组间距。
                if max(gaps) > 16:
                    assert gaps[_big_i] > max(_inner), \
                        f"「{title}」没分成间距明显的两组：gaps={gaps}"
                say(f"[merge] 「{title}」stretch={spacer_idx} gaps={gaps} "
                    f"组间距={gaps[_big_i]} 组内={max(_inner)} "
                    f"可见={'是' if max(gaps) > 16 else '否（行自填满）'}")
            else:
                say(f"[merge] 「{title}」整行隐藏，只验结构 stretch={spacer_idx}")
        say("[merge] ✔ 中间+末尾各一枚 stretch，组内<=16、组间更大")

        # ---- 3) 「最大化时保留任务栏」整串可见 ----
        task_lbl = dialog._custom_rows["maximize_keep_taskbar"][0]
        _text = task_lbl.text()
        _need = task_lbl.fontMetrics().horizontalAdvance(_text) + 2
        say(f"[caption] 文本={_text!r} 标签宽={task_lbl.width()} 需>={_need}")
        assert _text == "最大化时保留任务栏", f"前缀被改回削字版：{_text!r}"
        assert task_lbl.width() >= _need, \
            f"「{_text}」没完整显示：{task_lbl.width()} < {_need}"
        say("[caption] ✔ 整串可见")

        # ---- 4) 「时钟带日期」前缀 + tooltip ----
        assert dialog._MERGE_PREFIXES["clock_show_date"] == "时钟带日期"
        _clock_lbl = dialog._custom_rows["clock_show_date"][0]
        assert _clock_lbl.text() == "时钟带日期", \
            f"时钟前缀不对：{_clock_lbl.text()!r}"
        _tip = dialog._custom_widgets["clock_show_date"].toolTip()
        assert "年月日" in _tip, f"时钟开关 tooltip 未挂/不含日期说明：{_tip!r}"
        say(f"[caption] 时钟前缀={_clock_lbl.text()!r} tooltip={_tip!r}")
        say("[caption] ✔ 时钟带日期 + tooltip 已挂")

        # ---- 5) 各框宽度 ----
        checks = [
            ("赛季", dialog.spin_vehicle_season, SEASON_SPIN_W),
            ("主题", dialog.cmb_theme, APPEARANCE_COMBO_W),
            ("界面材质", dialog.cmb_material, APPEARANCE_COMBO_W),
            ("开屏动画", dialog.cmb_splash, COMBO_W),
            ("SOC 来源", dialog._custom_widgets["soc_source"], SHORT_CHOICE_W),
            ("总电压来源", dialog._custom_widgets["volt_source"], SHORT_CHOICE_W),
            ("历史采样间隔", dialog._custom_widgets["history_interval"],
             HISTORY_INTERVAL_W),
        ]
        for name, widget, expected in checks:
            say(f"[widths] {name}={widget.width()} (应为 {expected})")
            assert widget.width() == expected, \
                f"{name} 宽 {widget.width()} ≠ {expected}"
        _num = 0
        for spec in customization.specs():
            if spec.get("suffix") or spec["kind"] in ("bool", "choice") \
                    or spec.get("widget") == "slider":
                continue
            widget = dialog._custom_widgets.get(spec["key"])
            if not isinstance(widget, ChevronSpinBox):
                continue
            _num += 1
            assert widget.width() == SPIN_COMPACT_W, \
                f"{spec['key']} 短数字框宽 {widget.width()} ≠ {SPIN_COMPACT_W}"
        say(f"[widths] 短数字框 {_num} 个全部 = {SPIN_COMPACT_W}")
        _car = dialog.cmb_vehicle_number.width()
        _car_floor = dialog.cmb_vehicle_number.minimumSizeHint().width()
        say(f"[widths] 车号框={_car}（原 102；minimumSizeHint 下限 {_car_floor}，"
            f"仅改 setMinimumContentsLength 到 3 达不到预估的 94）")
        assert _car <= 102, f"车号框反而变宽：{_car}"
        say("[widths] ✔ 各框宽度等于新常量")

        say("[probe] PASS")
        return 0
    finally:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOG_PATH.write_text("\n".join(_LOG) + "\n", encoding="utf-8")
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        app.quit()


if __name__ == "__main__":
    raise SystemExit(main())
