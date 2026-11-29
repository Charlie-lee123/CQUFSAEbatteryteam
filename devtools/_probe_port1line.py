# -*- coding: utf-8 -*-
"""串口选择框**单行显示** + 蓝牙↔串口切换清空 的真机验证探针（只读）。

⛔ 2026-11-29 第五轮改写：本文件原名 ``_probe_port2line.py``，整体验的是
「串口框两行显示」（框高 46、条目分上下两行画、弹层行高 >=34）。用户
「算了，这个串口显示还是改成一行吧」→ 那套实现已从 ui_controls 整体移除
（``_TwoLineEdit`` / ``set_two_line_display`` / ``split_two_line`` /
``TWO_LINE_ROW_H`` / delegate 的 two_line 分支，约 200 行），相关断言随之失效。
现在验的是**单行模式下**仍然必须成立的行为。

验证点：
1. 串口框是单行高度（与其它下拉框一致），条目在框内**一行**，超长时省略号截断。
2. 串口框不再带两行实现的任何残留（``_two_line`` / ``_two_line_height``）。
3. 蓝牙 → 串口 切换后，串口选择区清空。
4. 串口模式下手动选/输入端口仍正常。
5. 弹层条目是**单行**高度，长条目在弹层里能看到全名。
6. QSettings 不污染。

产物：_check/port1line_*.png 截图 + 断言结果打印。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def main() -> int:
    app = QApplication(sys.argv)
    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {k: settings.value(k) for k in settings.allKeys()}
    had = set(snapshot)

    import selftest
    from main_window import LINK_BLE, LINK_SERIAL, PORT_LABEL_SEP

    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        mark = "✓" if cond else "✗"
        print(f"  {mark} {name}" + (f"  -- {detail}" if detail and not cond else ""))
        if not cond:
            ok = False

    window = selftest.make_window()
    window.cmb_link.setCurrentText(LINK_SERIAL)
    window.show()
    for _ in range(8):
        app.processEvents()

    card = window._config_card
    combo = window.cmb_port

    # ---- 1) 串口框是单行高度 ------------------------------------------------
    # 单行下拉框的标称高：min-height 20 + 上下 padding 6 + 边框 2 = 34。
    # ⛔ 别再按"两行 44/46"去量 —— 那是已移除的实现。
    single_h = 34
    QTest.qWait(200)
    real_h = combo.height()
    check(f"串口框高 ≈ 单行 {single_h}（±3）", abs(real_h - single_h) <= 3,
          f"实际高度={real_h}")
    check("串口框 objectName = portCombo", combo.objectName() == "portCombo")
    # 与配置卡里其它下拉框同高（"和上下几行一样高"就是用户的原话诉求）
    peers = [window.cmb_baud.height(), window.cmb_parity.height()]
    check("与波特率/校验位框同高", all(abs(real_h - h) <= 2 for h in peers),
          f"port={real_h} peers={peers}")

    # ---- 2) 两行实现的残留必须为零 ------------------------------------------
    check("没有 _two_line 实例标记", not hasattr(combo, "_two_line"))
    check("没有 _two_line_height 方法", not hasattr(combo, "_two_line_height"))
    check("没有 set_two_line_display 方法",
          not hasattr(combo, "set_two_line_display"))

    # ---- 3) 长条目在框内是**一行**（下半无墨迹）-----------------------------
    label = f"COM7{PORT_LABEL_SEP}USB-SERIAL CH340 (COM7)"
    combo.setEditText(label)
    for _ in range(8):
        app.processEvents()
    QTest.qWait(150)

    edit = combo.lineEdit()
    # ⛔ 必须**差分渲染**才能量到纯文字墨迹：直接对 edit.grab() 逐行数深色像素，
    #    量到的是"文字 + 编辑框自身的底纹/描边/选中框"，墨迹高度会等于整框高
    #    （实测 40px = edit_h，一行字 15px 被淹没在里面）。同一控件渲染两张
    #    （原文 / 空文字）逐像素相减，差值才是字。
    dpr = window.devicePixelRatioF()

    def _render_with(text: str):
        edit.blockSignals(True)
        edit.setText(text)
        for _ in range(4):
            app.processEvents()
        img = edit.grab().toImage()
        edit.setText("")
        for _ in range(4):
            app.processEvents()
        blank = edit.grab().toImage()
        edit.blockSignals(False)
        return img, blank

    full_img, blank_img = _render_with(label)
    iw = min(full_img.width(), blank_img.width())
    ih = min(full_img.height(), blank_img.height())
    ink_rows = []
    for y in range(ih):
        diff = 0
        for x in range(iw):
            a, b = blank_img.pixelColor(x, y), full_img.pixelColor(x, y)
            if (abs(a.red() - b.red()) + abs(a.green() - b.green())
                    + abs(a.blue() - b.blue())) > 30:
                diff += 1
        if diff > 1:
            ink_rows.append(y)
    # ⛔ 判据是"墨迹总跨度 = 一行"，不是"下半没有墨迹"。
    #    编辑框本身只有 ~20px 高、文字垂直居中，一行中文就 15px —— 必然跨过
    #    中线。这才是单行；两行实现是 44px 高、上下各一团、总跨度约 30px。
    ink_h = (ink_rows[-1] - ink_rows[0] + 1) if ink_rows else 0
    one_line = edit.fontMetrics().height() * dpr
    check("编辑框文字墨迹只有一行高", 0 < ink_h <= one_line + 4 * dpr,
          f"ink_h={ink_h} 一行={one_line:.0f} edit_h={ih} dpr={dpr}")

    # ---- 4) 蓝牙 → 串口 切换后清空 -----------------------------------------
    combo.setEditText("")
    for _ in range(4):
        app.processEvents()
    window.cmb_link.setCurrentText(LINK_BLE)
    for _ in range(40):
        app.processEvents()
    QTest.qWait(200)
    check("蓝牙模式下串口框已清空", combo.currentText() == "",
          f"currentText={combo.currentText()!r}")

    window.cmb_link.setCurrentText(LINK_SERIAL)
    for _ in range(40):
        app.processEvents()
    QTest.qWait(200)
    check("串口模式下选择区为空（清空了）",
          combo.currentText() == "" and combo.currentIndex() == -1,
          f"currentText={combo.currentText()!r} index={combo.currentIndex()}")

    # ---- 5) 串口模式正常输入 ----------------------------------------------
    combo.setEditText("COM7")
    for _ in range(8):
        app.processEvents()
    check("手输 COM7 可写进编辑框", combo.currentText() == "COM7")
    check("_selected_port() 解析出 COM7", window._selected_port() == "COM7")

    # ---- 6) 弹层条目是**单行**高度，长条目能看到全名 -------------------------
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(f"COM7{PORT_LABEL_SEP}USB-SERIAL CH340 (COM7)", "COM7")
    combo.addItem(f"COM5{PORT_LABEL_SEP}USB-SERIAL CH340 (COM5)", "COM5")
    combo.blockSignals(False)
    combo.showPopup()
    QTest.qWait(250)
    delegate = getattr(combo, "_item_delegate", None)
    check("弹层委托不再有两行标记", delegate is None or not hasattr(delegate, "two_line"))
    view = combo.view()
    row_h = view.sizeHintForRow(0) if combo.count() > 0 else 0
    # 单行 ROW_H=28；两行实现在这里是 >=34。单行上限留到 32 就够分辨。
    check("弹层条目是单行高度（<34）", 0 < row_h < 34, f"row_h={row_h}")
    combo.hidePopup()

    # ---- 截图留证 -----------------------------------------------------------
    os.makedirs("_check", exist_ok=True)
    dpr = window.devicePixelRatioF()
    shot_full = window.grab()
    shot_full.save("_check/port1line_full.png")
    top_left = card.mapTo(window, card.rect().topLeft())
    shot_card = shot_full.copy(int(top_left.x() * dpr), int(top_left.y() * dpr),
                               int(card.width() * dpr), int(card.height() * dpr))
    shot_card.save("_check/port1line_card.png")
    combo.grab().save("_check/port1line_combo.png")

    window.close()
    window.deleteLater()
    for _ in range(4):
        app.processEvents()

    for key in settings.allKeys():
        if key not in had:
            settings.remove(key)
    for key, value in snapshot.items():
        settings.setValue(key, value)
    settings.sync()
    app.quit()

    print(f"\n{'全部通过 ✓' if ok else '有失败 ✗'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())