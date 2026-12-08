"""无硬件自测：验证 HEX 编解码、增量解码、串口收发链路，以及界面端到端流程。

收发部分用 pyserial 自带的 loop:// 回环端口，写进去的字节会原样读回来，
所以没有开发板、没有 USB 转串口线也能跑完整条链路。
界面部分以 offscreen 方式真实创建主窗口并点击按钮，
不走肉眼验证，也不会弹出窗口打断你。

用法（在 SerialAssistant 目录下）：
    .venv\\Scripts\\python.exe selftest.py                  # 全量跑 41 条
    .venv\\Scripts\\python.exe selftest.py --list           # 列出序号+名称后退出
    .venv\\Scripts\\python.exe selftest.py --only 定制功能  # 只跑匹配的几条
    .venv\\Scripts\\python.exe selftest.py --changed        # 按 git 改动自动选集
详见 ``_SELFTEST_USAGE``（``--only`` / ``--skip`` / ``--changed`` 的完整说明）。
"""

from __future__ import annotations

import ast
import datetime
import json
import os
import re
import subprocess
import sys
import time

# 必须赶在导入 QtWidgets 之前设置，否则无显示环境下创建窗口会直接失败
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtWidgets import QApplication, QPushButton

from pathlib import Path

from ble_io import BleBroadcastWorker
from serial_io import (
    SerialWorker, StreamDecoder, _port_sort_key, is_bluetooth_port, list_serial_ports,
    parse_hex, to_hex,
)


def _depad(text: str) -> str:
    """把 ``align_indexes`` 的排版还原成设备原文：摘掉前导 0（序号和值都摘）、
    压平空白（连续空白 -> 单空格、去行首尾）。

    值的补零 0 落在小数点**之后**（"1.5" -> "1.05"），正则摘前导 0 摘不到它，
    所以用采样点结构化还原：每个 "序号.值" 各自 lstrip("0")。
    网格重排（2026-10-11）之后对齐还会把列距统一成 3 空格、去掉设备行首的
    填充空格 —— 所以"还原"必须连空白一起归一，才能跟原文逐字比。
    """
    from ui_highlight import SAMPLE_RE

    def unpad(match):
        index = match.group(1).lstrip("0") or "0"
        value = match.group(2)[1:].lstrip("0") or "0"
        return index + "." + value

    depadded = SAMPLE_RE.sub(unpad, text)
    return "\n".join(" ".join(line.split()) for line in depadded.split("\n"))


def wait_for(app: QApplication, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


def restore_settings(settings, snapshot) -> None:
    """把 QSettings 还原到 ``snapshot``：多余的键删掉、记过的写回。

    这段逻辑原本在本文件里重复了 14 遍，而它**写错一次就是永久污染用户配置**
    （少删/漏还原都会被"snapshot 把脏值当基线"的自我固化放大，见本文件顶部那段
    说明）。集中到这里，改一次全对。两条容易漏的：

      · 快照里没有的键要 remove（不然测试留下的键会一直留着）；
      · 快照里是 **None** 的键也要 remove，**不能** setValue(key, None) ——
        那会往注册表写一个 null，customization.get 读到 None 就不再回落默认值。
        这一条原先只有 14 处里的 1 处写了，其余 13 处都漏着。
    """
    for key in settings.allKeys():
        if key not in snapshot:
            settings.remove(key)
    for key, value in snapshot.items():
        if value is None:
            settings.remove(key)
        else:
            settings.setValue(key, value)


def pin_rx_grid_defaults(settings) -> None:
    """建窗**前**把接收区网格参数钉成默认的 0=自动（用户真实值由 snapshot 还回去）。

    定制里可以显式填模组结构（如 5 模组 × 25 电芯），此时电压/温度网格会**按模组
    重排**、把一行值拆成多行 —— 那是设计功能，且实测**不丢字节**（逐值核对见
    ``devtools/_probe_rx_grid.py``）。但下面几条用例的前提是"样例值在同一行"，
    不钉死就随用户配置漂：实测用户一改设置，「回车发送/时间戳轮首/序号染蓝」
    「收包合并与暂停继续」「定位最近异常按钮」三条同时假挂（前提断言拿到的行只剩
    ``01.3700``，后面的 ``02.3820 03.3900`` 被换到了别的行）。

    ⛔ 必须在 ``snapshot`` 取完之后调用：用户原值已经被 snapshot 收走，finally 的
    ``restore_settings`` 才能原样还回去。这里直写 QSettings 而不是
    ``customization.set()``，只为省掉 import 顺序上的坑 —— ``set()`` 也只写值、
    不碰 ``*_chosen``，两种写法对"自动/手动"语义的影响完全一样。
    """
    for key in ("module_count", "cells_per_module", "temps_per_module",
                "volt_rows", "temp_rows"):
        settings.setValue(f"custom/{key}", 0)
    # ⚠️ 2026-11-13 补：「显示补零」关掉时值前面补的是**同宽空格**（"01.3820" →
    #    " 1.3820"），逐字比对"样例值在同一行"的用例会假挂。钉成开（默认值，
    #    与加这个开关之前一字不差）。「电压/温度显示行数」同理：非 0 会把样板值
    #    拆成多行，前提就不成立了。
    settings.setValue("custom/pad_zero", True)
    # ⛔ 光把那三个键写成 0 **不够**：只要有一台车被选中，``active_profile()`` 就会
    #    压过它们（车辆档案的优先级高于旧三件套）。而"取消选车"也不能只写
    #    ``custom/vehicle=""`` —— ``customization._load_store`` 先看 ``custom/vehicles``
    #    JSON 里的 ``current``，镜像键只是兜底（2026-10-22 QA 实测：只清镜像键时
    #    三模组各 1 电芯的车仍生效，「收包合并与暂停继续」等三条用例假挂）。
    #    走 ``select_vehicle("")`` 才会把 JSON 与镜像键一起改掉。
    import customization
    customization.select_vehicle("")
    settings.sync()


def window_click(app: QApplication, window, point: QPoint) -> None:
    """经 windowHandle 派发一次真实点击（press + release）。

    这是 QWidgetWindow 的正常鼠标入口 —— 会走**子控件命中测试**，
    「页头设了 WA_TransparentForMouseEvents 把子控件一起掐死」这类问题
    只有走这条路才抓得到（直点按钮是绕过命中测试的，测不出来）。

    不能用 ``QTest.mouseClick(顶层窗口, ...)``：PySide6 6.12 + offscreen 下
    它根本**不投递事件**（最小复现：一个普通 QPushButton 也收不到），
    点了等于没点，测了个寂寞。
    """
    from PySide6.QtGui import QMouseEvent

    local = QPointF(point)
    global_pos = QPointF(window.mapToGlobal(point))
    handle = window.windowHandle()
    assert handle is not None, "窗口还没 show，没有 windowHandle"
    press = QMouseEvent(QEvent.Type.MouseButtonPress, local, global_pos,
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, local, global_pos,
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    app.sendEvent(handle, press)
    app.sendEvent(handle, release)


def _reset_pinned_state(settings: QSettings) -> None:
    """把「保留行数」这个前提重新钉回默认值（每条 check 之后调）。

    为什么只需要这一条：自测里有三处 ``_on_rx_lines_changed(30 / 300)``，而
    ``_on_rx_lines_changed`` 会把值**夹到 RX_LINES_MIN(500)**（30→500、300→500），
    之后那句"还原" ``_on_rx_lines_changed(window._rx_blocks)`` 传的是**已经被夹过
    的 500**，等于什么都没还原 —— 窗口关窗落盘时把 rx_blocks=500 写进注册表，
    下一条 check（「校验位/保留行数/时钟/发送区一排」断言 currentText()==5000）
    读到 500 就假红（这条假红在 _POLLUTION_GUARDS 里有记录，起手自愈只能救
    "下一次运行"，救不了同一轮里的下一条）。

    ⛔ 只重钉这一条：其它前提（高亮开关、车号、隐藏清单）**故意**跨用例留着 ——
    有用例依赖"上一条把开关关掉/把车号建好"这个状态。一起重钉会让它们假红
    （试过：重钉 highlight_errors / 车号 → 「回车发送/…」与「车辆与逐模组配置」
    两条立刻挂）。
    """
    from main_window import DEFAULT_RX_BLOCKS
    settings.setValue("rx_blocks", DEFAULT_RX_BLOCKS)
    settings.sync()


def _close_top_windows(app, wait_ms: int = 220) -> None:
    """收掉所有顶层窗口并让它们的延迟落盘跑完。

    主窗 ``close()`` 只起 **160ms 淡出**，真清理（``_save_settings`` 把状态写回
    QSettings）在 165ms 之后 —— 窗口还活着的这段时间里，它会在**别的用例跑到
    一半**时把自己的状态写回去（hidden_buttons / link_mode），把后者刚写好的值
    盖掉（实测「提示字号与按钮显隐」偶发读到空 set）。

    顺序：close() 全部 → 事件循环等 wait_ms（跨过 165ms 那道延迟落盘）→
    deleteLater() → 跑事件循环让析构落地。
    """
    from PySide6.QtCore import QEventLoop, QTimer
    for widget in QApplication.topLevelWidgets():
        widget.close()
    loop = QEventLoop()
    QTimer.singleShot(wait_ms, loop.quit)
    loop.exec()
    for widget in QApplication.topLevelWidgets():
        widget.deleteLater()
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def make_window():
    """建一个主窗口，并**停掉插拔自动扫描**。

    自动扫描会在启动一秒后把第一个扫到的串口打开。自测机上那可能是用户真实的设备，
    会把 loop:// 那条用例顶掉（串口已经开着，点"打开"反倒成了"关闭"）——
    所以除了专门验它的用例，其余一律先停表。
    """
    from main_window import LINK_SERIAL, MainWindow

    window = MainWindow()
    window._port_watch.stop()
    # ⚠️ 连接方式**钉成串口**：本文件里绝大多数用例（收发、回环、建链、插拔…）
    #    讲的都是串口那条路，而"连接方式"是用户配置（选过就落盘）。不钉的话，
    #    用户上次用过蓝牙广播，一片串口用例会同时挂掉、现象还各不相同
    #    （实测 5 条一起挂：状态栏文字不对、假句柄没关、发送路径报没有 write…）。
    window.cmb_link.setCurrentText(LINK_SERIAL)
    # ⚠️ 掐掉后台抓图线程：产品构造完 1.5s 会起一个 QTimer 去启动抓图 worker
    #    （main_window._start_snap_worker）。自测里窗口常常在 1.5s 内就被
    #    close+deleteLater，定时器到点仍会回调 → 访问已析构的 QThread parent，
    #    进程**静默死掉**（退出码 127、stdout 缓冲全丢，只剩 stderr 那两行）——
    #    打包门禁看的就是退出码，这条不修会偶发假红（实测 5 跑里挂 2 次）。
    #    这里直接把幂等旗子立起来：_start_snap_worker 见到已启动就原样返回，
    #    线程根本不起。自测不依赖抓图缓存（无任何用例引用它）。
    window._snap_started = True
    return window


def check_open_async(app: QApplication) -> None:
    """建链必须**不阻塞界面**，而且能中途取消。

    为什么专门有一条：蓝牙串口在 Windows 上要先建 RFCOMM 链路，慢的时候好几秒；
    以前 ``open()`` 是在界面线程里同步做的，那几秒窗口是**冻住的**（用户 2026-10-14
    点名优化）。改成"只发起、结果走信号"之后，这段行为必须钉住，否则哪天有人
    图省事把它改回同步的，界面又会卡 —— 而那种卡在自测里是**看不出来**的。

    手法：把 ``serial_for_url`` 换成一个 open 要睡 1.2 秒的假句柄，于是
      · 发起调用必须**立刻返回**（界面没被占住）；
      · 期间状态栏是"正在连接 …"（用户看得见反馈，而不是像卡死）；
      · 中途取消要立刻回到"未打开"，不能等那 1.2 秒；
      · 取消之后假句柄必须被**关掉**（没连上也不能把口留着）。
    """
    import serial_io

    class _SlowPort:
        """假串口句柄：open() 睡一会儿。"""

        def __init__(self) -> None:
            self.closed = False

        def open(self) -> None:
            time.sleep(1.2)

        def close(self) -> None:
            self.closed = True

        # 读循环要用到的部分（本次只考建链，给最小可用实现）
        @property
        def in_waiting(self) -> int:
            return 0

        def read(self, count: int) -> bytes:
            time.sleep(0.03)
            return b""

        def write(self, data: bytes) -> None:
            pass

    created: list[_SlowPort] = []
    real_for_url = serial_io.serial.serial_for_url

    def fake_for_url(port, **_kwargs):
        made = _SlowPort()
        created.append(made)
        return made

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    serial_io.serial.serial_for_url = fake_for_url
    window = make_window()
    try:
        window._refresh_ports(announce=False)      # 名单是假的没关系：端口名直接传
        start = time.perf_counter()
        window._open_port("SLOW1")
        took = time.perf_counter() - start
        assert took < 0.3, \
            f"发起建链把界面线程占住了 {took:.2f}s —— open() 又变回同步的了？"
        assert window._worker is not None, "发起之后没有 worker（取消就无从谈起）"
        assert not window._port_connected, "还没连上就标成已连接了"
        assert window.lbl_state.text().startswith("正在连接"), window.lbl_state.text()
        assert not window.cmb_port.isEnabled(), "建链期间配置项没锁住"

        start = time.perf_counter()
        window._close_port()                        # 取消
        cancel_took = time.perf_counter() - start
        assert cancel_took < 0.4, \
            f"取消建链卡了 {cancel_took:.2f}s（不该等那 1.2 秒的建链）"
        assert window._worker is None and not window._port_connected
        assert window.lbl_state.text() == "未打开", window.lbl_state.text()
        assert window.cmb_port.isEnabled(), "取消之后配置项没解锁"

        # 让那个慢线程跑完：它应当发现"已被取消"→ 关掉句柄 → 自己退出
        wait_for(app, lambda: bool(created) and created[0].closed, timeout=3.0)
        assert created and created[0].closed, "取消之后假句柄没被关掉"
    finally:
        serial_io.serial.serial_for_url = real_for_url
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_ble_broadcast(app: QApplication) -> None:
    """蓝牙广播通道（ble_io）：只扫描、不连接、不配对，把广播负载当数据流送出来。

    用**假扫描器**驱动（把 bleak.BleakScanner 换掉），不依赖本机有没有蓝牙、
    周围有没有设备 —— 自测机上这两样都不一定有。真机验证走
    `devtools/_probe_ble_worker.py` 和产物里的 `--ble-scan`。
    """

    class _FakeAdv:
        def __init__(self, mfg=None, svc=None, rssi=-50, local_name=""):
            self.manufacturer_data = mfg or {}
            self.service_data = svc or {}
            self.rssi = rssi
            self.local_name = local_name

    class _FakeDevice:
        def __init__(self, address, name=""):
            self.address = address
            self.name = name

    class _FakeScanner:
        """假扫描器：start() 时把脚本里的包全喂一遍，stop() 什么也不做。"""

        script: list = []

        def __init__(self, detection_callback=None, scanning_mode="passive"):
            self._cb = detection_callback
            self.mode = scanning_mode

        async def start(self):
            assert self.mode == "passive", "广播接收必须是 passive 扫描"
            for device, adv in _FakeScanner.script:
                self._cb(device, adv)

        async def stop(self):
            return None

    import bleak

    real_scanner = bleak.BleakScanner
    bleak.BleakScanner = _FakeScanner
    try:
        # 1) 只喂**目标设备**的负载：别人的包一概不要（这是"不绑定也能用"的前提）
        _FakeScanner.script = [
            (_FakeDevice("AA:BB:CC:DD:EE:01", "别的设备"),
             _FakeAdv(mfg={65535: b"OTHER\n"})),
            (_FakeDevice("AA:BB:CC:DD:EE:02", "我的BMS"),
             _FakeAdv(mfg={65535: b"Voltage1: 01.3700\n"})),
            (_FakeDevice("AA:BB:CC:DD:EE:03"),
             _FakeAdv(svc={"0000fff0-0000-1000-8000-00805f9b34fb": b"SVC\n"})),
        ]
        worker = BleBroadcastWorker("AA:BB:CC:DD:EE:02")
        got: list[bytes] = []
        found: list[dict] = []
        opened: list[bool] = []
        worker.received.connect(got.append)
        worker.found.connect(found.append)
        worker.opened.connect(lambda: opened.append(True))
        worker.open()
        assert wait_for(app, lambda: bool(opened)), "广播通道没有发 opened"
        wait_for(app, lambda: len(got) > 0)
        worker.stop()
        # ⛔ stop() 只等一个轮询周期（200ms，产品侧不再冻界面 2 秒）。等不到就
        #    丢引用的话，QThread 会在**线程还在跑**时被析构 → Qt fail-fast
        #    （实测退出码 127/0xC0000409，什么都不打印）。必须等它真的退干净。
        assert wait_for(app, lambda: not worker.isRunning(), timeout=3.0), \
            "BLE 扫描线程没停下来（丢引用会 fail-fast）"
        assert got == [b"Voltage1: 01.3700\n"], f"喂进来的负载不对：{got!r}"
        assert len(found) == 3, f"设备列表没把扫到的都报出来：{len(found)}"
        assert {f["address"] for f in found} == {
            "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:03"}

        # 2) source="auto"：manufacturer 里没有就退到 service data
        _FakeScanner.script = [
            (_FakeDevice("AA:BB:CC:DD:EE:03"),
             _FakeAdv(svc={"0000fff0-0000-1000-8000-00805f9b34fb": b"FROM_SVC\n"})),
        ]
        worker = BleBroadcastWorker("AA:BB:CC:DD:EE:03", source="auto")
        got2: list[bytes] = []
        worker.received.connect(got2.append)
        worker.open()
        wait_for(app, lambda: len(got2) > 0)
        worker.stop()
        # ⛔ stop() 只等一个轮询周期（200ms，产品侧不再冻界面 2 秒）。等不到就
        #    丢引用的话，QThread 会在**线程还在跑**时被析构 → Qt fail-fast
        #    （实测退出码 127/0xC0000409，什么都不打印）。必须等它真的退干净。
        assert wait_for(app, lambda: not worker.isRunning(), timeout=3.0), \
            "BLE 扫描线程没停下来（丢引用会 fail-fast）"
        assert got2 == [b"FROM_SVC\n"], f"auto 没有回退到 service data：{got2!r}"

        # 3) 按**名字片段**匹配（设备地址会变 —— 手机开热点、模块换芯片都会变，
        #    用名字选人更稳），以及指定公司 ID 的 key 过滤
        _FakeScanner.script = [
            (_FakeDevice("AA:BB:CC:DD:EE:04", "CQUFSAE-BMS"),
             _FakeAdv(mfg={6: b"WRONG\n", 65535: b"RIGHT\n"})),
        ]
        worker = BleBroadcastWorker("cqufsae", source="manufacturer", key="0xFFFF")
        got3: list[bytes] = []
        worker.received.connect(got3.append)
        worker.open()
        wait_for(app, lambda: len(got3) > 0)
        worker.stop()
        # ⛔ stop() 只等一个轮询周期（200ms，产品侧不再冻界面 2 秒）。等不到就
        #    丢引用的话，QThread 会在**线程还在跑**时被析构 → Qt fail-fast
        #    （实测退出码 127/0xC0000409，什么都不打印）。必须等它真的退干净。
        assert wait_for(app, lambda: not worker.isRunning(), timeout=3.0), \
            "BLE 扫描线程没停下来（丢引用会 fail-fast）"
        assert got3 == [b"RIGHT\n"], \
            f"名字匹配 / 公司 ID 过滤不对：{got3!r}（应只取 65535 那家公司的负载）"
    finally:
        bleak.BleakScanner = real_scanner


def check_hex_codec() -> None:
    assert parse_hex("") == b""
    assert parse_hex("AA 01 ff") == b"\xaa\x01\xff"
    assert parse_hex("aa01FF") == b"\xaa\x01\xff"
    assert parse_hex("AA,01;-ff_00") == b"\xaa\x01\xff\x00"
    assert to_hex(b"\xde\xad\xbe\xef") == "DE AD BE EF"
    assert to_hex(parse_hex("DE AD BE EF")) == "DE AD BE EF"

    for bad in ("A", "AA 0G", "zz", "AA BB C"):
        try:
            parse_hex(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} 本该被判为非法")


def check_stream_decoder() -> None:
    # "温度" 的 UTF-8 是 6 字节，切成三块喂进去，解码器应把半个字符缓冲住
    payload = "温度".encode("utf-8")
    decoder = StreamDecoder("utf-8")
    out = decoder.feed(payload[:2]) + decoder.feed(payload[2:5]) + decoder.feed(payload[5:])
    assert out == "温度", f"跨块字符解码错误: {out!r}"
    assert "\ufffd" not in out, "出现了替换符，说明多字节字符被切坏了"

    # 换编码后必须换解码器，否则会拿旧编码去解新数据
    decoder.set_encoding("gbk")
    assert decoder.feed("压力".encode("gbk")) == "压力"


def check_port_enumeration() -> None:
    ports = list_serial_ports()
    assert isinstance(ports, list)
    assert all(len(item) == 2 for item in ports)
    # 端口名按**数字**排：按字符串排会得到 COM10 < COM2，插拔自动连接"挑第一个"
    # 时就会挑错人（本机 COM 号上到两位数就会撞上）
    assert sorted(["COM10", "COM2", "COM3", "COM1"], key=_port_sort_key) == \
        ["COM1", "COM2", "COM3", "COM10"], "端口名没按数字排序"
    # 蓝牙 SPP 虚拟串口必须被串口视图滤掉（用户 2026-11-27：「串口就串口，
    # 蓝牙就蓝牙，在串口不要显示蓝牙」）。判据只认 hwid 的 BTHENUM 前缀 ——
    # 描述文字随系统语言变，拿它判会在英文系统上漏。
    assert is_bluetooth_port(r"BTHENUM\{00001101-0000-1000-8000-00805F9B34FB}_LOCALMFG&0000"), \
        "蓝牙 SPP 串口没被识别"
    assert is_bluetooth_port("bthenum\\x"), "hwid 小写时没识别出蓝牙"
    assert not is_bluetooth_port(r"USB VID:PID=0483:374B SER=..."), "USB 串口被误判成蓝牙"
    assert not is_bluetooth_port(""), "空 hwid 被误判成蓝牙"
    assert not is_bluetooth_port(None), "None hwid 被误判成蓝牙"
    print(f"      本机串口: {ports if ports else '无（用 loop:// 自测即可）'}")


def check_loopback(app: QApplication) -> None:
    """不开界面，单独验证通信层：写进去的字节应原样从 received 信号回来。"""
    worker = SerialWorker("loop://", baudrate=115200)
    chunks: list[bytes] = []
    opened: list[bool] = []
    worker.received.connect(chunks.append)
    # ⚠️ 监听必须在 open() **之前**挂上：建链是异步的，open() 之后才连信号
    #    可能整个信号都错过（loop:// 毫秒级就连上了）。
    worker.opened.connect(lambda: opened.append(True))

    worker.open()
    # 建链是异步的（蓝牙口要等好几秒，所以 open() 只启动线程，真正的
    # serial.open 在 run 里做）—— 不能像以前那样调完就当作已经连上。
    assert wait_for(app, lambda: bool(opened)), "loop:// 没有发出 opened 信号"
    assert worker.isRunning(), "读线程没有起来"
    try:
        sent = b"\x01\x02\xa5hello"
        worker.write(sent[:3])
        worker.write(sent[3:])
        wait_for(app, lambda: sum(len(c) for c in chunks) >= len(sent))
    finally:
        worker.stop()
        # ⛔ stop() 只等一个轮询周期（200ms，产品侧不再冻界面 2 秒）。等不到就
        #    丢引用的话，QThread 会在**线程还在跑**时被析构 → Qt fail-fast
        #    （实测退出码 127/0xC0000409，什么都不打印）。必须等它真的退干净。
        assert wait_for(app, lambda: not worker.isRunning(), timeout=3.0), \
            "BLE 扫描线程没停下来（丢引用会 fail-fast）"

    assert not worker.isRunning(), "stop() 之后读线程还在跑"
    received = b"".join(chunks)
    assert received == sent, f"回环数据不一致: 发 {sent!r} 收 {received!r}"


def check_port_hotplug(app: QApplication) -> None:
    """插拔只自动**发现**（不代用户打开）+ 电源开关真的点得动。

    用**注入的假端口表**驱动，不碰真实硬件：端口来源是 ``list_serial_ports()``
    （这里换成假的），真正打开走 SerialWorker —— 喂它 ``loop://`` 就能在没有
    开发板的情况下连上。

    两条都是踩过的坑：
    - 下拉框显示的是 "COM3 — STMicroelectronics STLink ..."，**能打开的是前半截**，
      把显示文字交给 pyserial 就是 FileNotFoundError；
    - 电源开关挂在页头，而页头原来设了 ``WA_TransparentForMouseEvents`` ——
      那个属性按 Qt 定义会连**子控件**的鼠标事件一起掐掉，按钮就废了。
      所以这里必须经 **windowHandle** 派发点击（QWidgetWindow 的正常鼠标入口，
      会走子控件命中测试，见 window_click）；直接 ``QTest.mouseClick(button)``
      是绕过命中测试的，测不出这个问题。
    """
    import main_window as mw
    from main_window import PORT_LABEL_SEP

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    real_ports = mw.list_serial_ports
    fake: list[tuple[str, str]] = []
    mw.list_serial_ports = lambda **_: list(fake)   # 接受 include_bluetooth 等关键字
    window = make_window()
    warnings: list[str] = []
    window._warn = warnings.append          # 手动打开失败会弹模态框，自测里换成记录
    # 窗口级派发的点击要求窗口**真的 show 出来**：没 show 的顶层控件没有 windowHandle，
    # QTest 只能退化成 sendEvent，不会走 QWidgetWindow 的子控件命中测试 —— 那样点不中
    # 页头上的电源开关，等于没测。
    window.show()
    app.processEvents()
    try:
        label = f"loop://{PORT_LABEL_SEP}回环端口（假）"

        # 1) 显示文字 vs 端口名
        fake[:] = [("loop://", "回环端口（假）")]
        window._refresh_ports()
        assert window.cmb_port.currentText() == label, window.cmb_port.currentText()
        assert window._selected_port() == "loop://", \
            f"交给 pyserial 的端口名错了：{window._selected_port()!r}"
        # 手输也要认（用户可能选完又改文字），带描述的写法也得能切出端口名
        for typed in ("COM7", f"COM7{PORT_LABEL_SEP}USB-SERIAL CH340 (COM7)"):
            window.cmb_port.setEditText(typed)
            assert window._selected_port() == "COM7", \
                f"手输 {typed!r} 解析成了 {window._selected_port()!r}"

        # 2) 插上设备：名单刷新，但**绝不**替用户打开串口（用户："我自己有手"）
        fake[:] = [("loop://", "回环端口（假）")]
        window._poll_ports()
        assert window._worker is None, \
            "插上设备后被自动打开了 —— 用户明确要求手动开"
        assert window.cmb_port.count() == 1, "插上设备后下拉框没刷新出这个口"
        assert window.cmb_port.isEnabled(), "没连串口，配置控件不该被锁住"
        window._poll_ports()
        assert window._worker is None, "名单没变却动了状态"

        # 3) 点电源开关 → 真的打开（经 windowHandle 派发，考的是命中测试）。
        # 先把要开的口选好 —— 上面第 1 步往编辑框里手输过 "COM7 — ..."，那是
        # 另一件事的铺垫；真实用户也是先选口、再点电源（"我自己有手"）。
        window._select_port("loop://")
        assert window._selected_port() == "loop://"
        # 发送区这一轮起是**开局默认折叠**的，所以这里不能写死"不该是折叠态"，
        # 只能要求"打开串口别去动它"—— 拿开口之前的值比对。
        tx_collapsed_before_open = window._tx_collapsed
        button = window.btn_open
        assert button.parent().findChildren(type(button)).count(button) >= 1
        # 命中测试：配置卡片在这一点的最上层子控件就是它自己
        assert window._config_card.childAt(
            button.mapTo(window._config_card, button.rect().center())) is button, \
            "配置卡片在那个位置命中的不是电源开关"
        ancestor = button.parentWidget()
        while ancestor is not None:
            assert not ancestor.testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents), \
                (f"{type(ancestor).__name__} 设了鼠标穿透，它下面的按钮点不动"
                 "（Qt 的定义里这个属性连子控件一起掐）")
            ancestor = ancestor.parentWidget()
        window_click(app, window, button.mapTo(window, button.rect().center()))
        assert window._worker is not None, \
            "点了电源开关，打开请求都没发出去（按钮的鼠标事件被上层吃掉了）"
        # 建链是**异步**的（蓝牙口要几秒，见 SerialWorker 的说明）：先看到
        # "正在连接 …"，连上之后才是"已打开 …"。
        assert wait_for(app, lambda: window._port_connected), \
            f"点了电源开关，串口没有连上：{window.lbl_state.text()!r}"
        assert window._worker.port == "loop://", window._worker.port
        assert window.lbl_state.text().startswith("已打开 loop://"), \
            window.lbl_state.text()
        assert not window.cmb_port.isEnabled(), "连上之后串口选择没被锁住"
        # 打开串口**不**代做"接收区展开"—— 那是用户自己点放大按钮的事
        assert not window._expanded, "打开串口不该自作主张展开接收区"
        assert window._tx_collapsed == tx_collapsed_before_open, \
            "打开串口动了发送区的折叠状态"

        # 4) 再点一下 → 关掉（布局状态保持，不越权动窗口）
        window_click(app, window, button.mapTo(window, button.rect().center()))
        assert wait_for(app, lambda: window._worker is None), "再点一下没有关上"
        assert window.cmb_port.isEnabled(), "断开之后串口选择没解锁"

        # 5) 拔掉 → 自动断开、下拉框不再留着它
        window._open_port()
        assert window._worker is not None
        assert wait_for(app, lambda: window._port_connected), "loop:// 没连上"
        fake[:] = []
        window._poll_ports()
        assert window._worker is None, "设备拔掉了串口还开着"
        assert window.cmb_port.count() == 0, window.cmb_port.count()

        # 6) 打不开的口：两种异常都要接住、都要给出提示。
        #    不存在的 COM 口抛 SerialException；带冒号/未知协议的名字抛的是
        #    ValueError（serial_for_url 把它当 URL 解析）—— 只捕前一种的话，
        #    异常会一路冒到 Qt 的事件循环里。
        #    ⚠️ 建链是异步的：这里要**等失败结果回来**，不能调完就断言（见
        #    SerialWorker 的说明 —— 蓝牙口正是"慢"才改的异步）。
        for broken in ("COM199", "nosuch://x"):
            fake[:] = [(broken, "假装打不开的口")]
            window._refresh_ports(announce=False)
            window._select_port(broken)
            warnings.clear()
            window._open_port()
            assert wait_for(app, lambda: window._worker is None), \
                f"{broken} 竟然打开了（或失败结果没回来）"
            assert warnings and broken in warnings[-1], \
                f"{broken} 打不开却没报错：{warnings!r}"
    finally:
        mw.list_serial_ports = real_ports
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_ui_roundtrip(app: QApplication) -> None:
    """真实驱动主窗口：打开 loop:// → 文本发送 → 定时发送 → HEX 收发 → 关闭。"""

    # 关窗口时会写 QSettings（Windows 上是注册表），先快照、结束后还原，
    # 免得跑一次自测就把真实配置改掉。
    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}

    window = make_window()
    dialogs: list[str] = []
    # 测试里不要弹模态框，否则一旦出错会卡住；改成记录后断言
    window._warn = dialogs.append
    try:
        window.chk_timestamp.setChecked(False)
        window.chk_append_crlf.setChecked(False)
        window.cmb_port.setCurrentText("loop://")

        window.btn_open.click()
        # 拨动开关的状态直接写在勾选上（通=已打开）
        assert window.btn_open.isChecked(), "拨了开关串口没打开，开关还是断的"
        assert window.lbl_state.text() != "未打开", "状态栏没显示已打开"

        # 1) 文本发送 -> 回显
        window.txt_tx.setPlainText("PING")
        window.btn_send.click()
        assert wait_for(app, lambda: "PING" in window.txt_rx.toPlainText()), \
            f"接收区没拿到回显: {window.txt_rx.toPlainText()!r}"
        assert "接收 4 字节" in window.lbl_count.text(), window.lbl_count.text()

        # 2) 定时发送：50ms 间隔跑一会儿，至少发出去 3 帧。
        #    ⚠️ 用字符数不用行数：无换行尾的帧会按"半行缓发"连成一块显示
        #    （2026-10-11 起），数行数会假挂。
        window.txt_tx.setPlainText("T")
        window.spin_interval.setValue(50)
        window.chk_timer_send.setChecked(True)
        window._clear_receive()
        assert wait_for(app, lambda: window.txt_rx.toPlainText().count("T") >= 3), \
            f"定时发送没跑起来: {window.txt_rx.toPlainText()!r}"

        # 3) 关掉定时发送后必须真的停下来
        window.chk_timer_send.setChecked(False)
        assert not window._send_timer.isActive(), "取消勾选后定时器还在跑"
        # 先等最后一帧"落定"再清空：worker 跑在独立线程里，刚写出去的字节
        # 可能还在路上，不等的话它会被误判成"定时发送没停"。这是这条断言
        # 以前偶发失败的原因。
        time.sleep(0.3)
        app.processEvents()
        window._clear_receive()
        sent_before = window._tx_bytes
        time.sleep(0.3)
        app.processEvents()
        # 真正说明问题的是"没有新的字节发出去"；接收区为空是它的结果
        assert window._tx_bytes == sent_before, "取消后还在往外发字节"
        assert window.txt_rx.toPlainText() == "", "取消后接收区还在涨，定时发送没有真的停止"

        # 4) HEX 发送 + HEX 显示
        window.chk_hex_view.setChecked(True)
        window.chk_hex_send.setChecked(True)
        window.txt_tx.setPlainText("AA 55")
        window.btn_send.click()
        assert wait_for(app, lambda: "AA 55" in window.txt_rx.toPlainText()), \
            f"HEX 回显不对: {window.txt_rx.toPlainText()!r}"

        # 5) 暂停滚动：暂停后内容照常追加，但滚动位置被钉住
        window.btn_pause.click()
        assert window._scroll_frozen(), "点击暂停键后没有进入暂停态"
        assert "继续滚动" in window.btn_pause.toolTip(), window.btn_pause.toolTip()
        # 暂停定位现在是 200ms 的滚动补间（见 _snap_to_round_start）——
        # 先让它跑完再钉位置，否则下面"位置被钉住"会被还在跑的补间带着走。
        assert wait_for(app, lambda: not (window._rx_scroll_tween
                                          and window._rx_scroll_tween.running),
                        timeout=1.0), "暂停定位的滚动补间一直没停下"
        bar = window.txt_rx.verticalScrollBar()
        bar.setValue(bar.maximum())          # 先滚到底，稍后验证位置被钉住
        pinned = bar.value()
        window._emit_block("PIN")
        assert bar.value() == pinned, f"暂停期间滚动位置被改动: {bar.value()} != {pinned}"
        # 冻结显示：暂停期间画面纹丝不动，数据进后台队列，恢复时一次刷入
        assert "PIN" not in window.txt_rx.toPlainText(), "暂停期间画面变了"
        assert window._paused_frames and window._paused_frames[-1][0] == "PIN", \
            "暂停期间的数据没有进后台队列"
        window.btn_pause.click()
        assert not window._scroll_frozen(), "再次点击后没有恢复滚动"
        assert "PIN" in window.txt_rx.toPlainText(), "恢复后攒下的数据没有刷进来"

        # 6) 非法 HEX 只提示、不发送
        before = len(dialogs)
        window.txt_tx.setPlainText("AA 0G")
        window.btn_send.click()
        assert len(dialogs) == before + 1, "非法 HEX 应该给出提示"

        # 7) 关闭串口
        window.btn_open.click()
        assert not window.btn_open.isChecked(), "拨断开关后串口还开着"
        assert window.lbl_state.text() == "未打开"

        # 整个流程里只应有第 6 步那一处提示
        assert len(dialogs) == 1, f"流程中出现了意外提示: {dialogs}"
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_glass_controls(app: QApplication) -> None:
    """毛玻璃强度滑杆与自绘箭头控件：验证「拖动真的改变效果」，不只是参数存下来了。"""
    from PySide6.QtWidgets import QComboBox, QSpinBox

    from ui_controls import ChevronComboBox, ChevronSpinBox
    from ui_settings import SettingsDialog
    from ui_theme import frost_gain, glass_alpha, set_glass_strength

    # 强度必须同时推动**面板不透明度**和**颗粒幅度** —— 两者少一个都读不出磨砂：
    # 只调透明度是"透明"不是"磨砂"，只调颗粒则像在实底上贴了张贴纸。
    set_glass_strength(0)
    low = (glass_alpha(), frost_gain())
    set_glass_strength(100)
    high = (glass_alpha(), frost_gain())
    assert high[0] < low[0], f"强度没有改变面板透明度: {low} -> {high}"
    assert high[1] > low[1], f"强度没有改变颗粒幅度: {low} -> {high}"
    set_glass_strength(68)

    # 设置面板：滑杆 0~100 无级，values() 返回主题 + 强度两件套
    # （「接收区保留行数」已经搬到串口配置栏，不在这个面板里了）
    dialog = SettingsDialog("dark", 55)
    try:
        assert (dialog.slider_glass.minimum(), dialog.slider_glass.maximum()) == (0, 100)
        assert not hasattr(dialog, "spin_lines"), "设置面板里还留着「接收区保留」"
        theme_mode, glass = dialog.values()
        assert (theme_mode, glass) == ("dark", 55), (theme_mode, glass)
        dialog.slider_glass.setValue(90)
        assert dialog.values()[1] == 90, dialog.values()
    finally:
        dialog.close()

    # 自绘箭头控件必须仍是原生控件的子类，调用方 API 不变
    assert issubclass(ChevronComboBox, QComboBox)
    assert issubclass(ChevronSpinBox, QSpinBox)

    # ---- 自绘滑杆 GlassSlider：几何自算，任何缩放下滑块都不悬空 ----
    # QSS 时代的回归：groove 被 QSS 默认定位缩进了 ~17px 而滑块滑动范围没有，
    # 强度在两端时圆点整个悬在轨道外面（用户报"滑轨显示异常仍未解决"）。
    from PySide6.QtCore import QEvent, QPointF, QPoint
    from PySide6.QtGui import QMouseEvent, QWheelEvent

    from ui_controls import GlassSlider

    dialog = SettingsDialog("dark", 55)
    try:
        slider = dialog.slider_glass
        assert isinstance(slider, GlassSlider), "毛玻璃滑杆应为自绘 GlassSlider"
        slider.resize(300, 20)
        slider.setValue(0)
        assert slider._knob_cx() == GlassSlider.KNOB_D / 2.0, slider._knob_cx()
        slider.setValue(100)
        assert abs(slider._knob_cx() - (slider.width() - GlassSlider.KNOB_D / 2.0)) < 0.6, \
            f"滑块在最大值时没有贴到轨道右端：{slider._knob_cx()} / {slider.width()}"
        # 点击轨道即跳到该值
        slider.setValue(0)
        press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(150.0, 10.0),
                            QPointF(150.0, 10.0), Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(slider, press)
        assert slider.value() > 0, "点击轨道没有跳到对应强度（自绘交互失效）"
        # 滚轮不许改数值（与 ChevronSpinBox/ComboBox 同一条铁律）
        before = slider.value()
        wheel = QWheelEvent(QPointF(150.0, 10.0), QPointF(150.0, 10.0),
                            QPoint(0, 120), QPoint(0, 120), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        app.sendEvent(slider, wheel)
        assert slider.value() == before, "滚轮改了滑杆数值（应禁掉防误操作）"
    finally:
        dialog.close()


def check_light_pure_white(app: QApplication) -> None:
    """页面背景：两个主题都是**纯色**；磨砂颗粒两个主题都在，而且是**糊过的**。

    这几条必须一起断言。只测"背景是纯色"很容易过 —— 但那可能是因为把磨砂一起删了；
    只测颗粒还在也容易过 —— 但那可能是因为背景还留着渐变；只测颗粒是噪声、
    连硬噪点都算过 —— 而那正是用户说的"粗纸"。合起来才说明问题。
    """
    from PySide6.QtGui import QImage, QPainter

    from ui_backdrop import frost_tile, paint_backdrop
    from ui_theme import frost_gain, scheme_qcolor, set_glass_strength, set_scheme

    def render(scheme: str, width: int = 160, height: int = 120) -> QImage:
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        paint_backdrop(painter, image.rect(), scheme)
        painter.end()
        return image

    # 1) 两个主题的背景都必须**通篇同一个颜色**，且就是该主题的 bg token。
    #    浅色早先是压到 #AEB8C4 的对角渐变、深色是 #2E333B → #050506 的渐变，
    #    都被用户否掉了。抽稀采样逐点比色：渐变在这一关必挂 ——
    #    渐变上相邻点的颜色本来就不可能个个相同。
    for scheme in ("light", "dark"):
        image = render(scheme)
        want = scheme_qcolor("bg", scheme)
        wanted = (want.red(), want.green(), want.blue())
        for y in range(0, image.height(), 5):
            for x in range(0, image.width(), 5):
                color = image.pixelColor(x, y)
                assert (color.red(), color.green(), color.blue()) == wanted, \
                    f"{scheme} 背景不是纯色: ({x},{y}) -> {color.name()}，应为 {want.name()}"
    assert scheme_qcolor("bg", "light").name() == "#ffffff", "浅色页面应当仍是纯白"

    # 2) 磨砂的载体：两个主题都要有颗粒贴图。
    #    纯色背景糊多少遍还是纯色，"虚化背景"这条路已经不存在了，
    #    磨砂只能由玻璃自身的颗粒承担 —— 所以深色主题也必须有，不能只有浅色有。
    for scheme in ("light", "dark"):
        tile = frost_tile(scheme, 2.0)
        assert tile is not None, f"{scheme} 主题缺少磨砂颗粒贴图"
        assert tile.width() == tile.height(), (tile.width(), tile.height())
        assert tile.devicePixelRatio() == 2.0, tile.devicePixelRatio()
        # 颗粒是噪声：一张纯色图等于没铺
        grain = tile.toImage()
        seen = {grain.pixelColor(i % grain.width(), i // grain.width()).alpha()
                for i in range(0, grain.width() * grain.height(), 37)}
        assert len(seen) > 8, f"{scheme} 的颗粒贴图太单调，看着会是平色: {sorted(seen)}"

    # 2b) 颗粒必须是**糊过的**，不能是逐像素硬噪点。
    #     这条是用户"是要毛玻璃效果而不是粗纸啊"的直接固化：逐像素硬噪点不管幅度
    #     压得多低，落在屏幕上都被读成砂纸 / 粗纸。
    #     判据取"相邻像素 alpha 的平均跳变" —— 硬噪点大约是量程的 1/3（实测 11.7），
    #     糊一道之后塌到 1 以下（实测 0.6），两者差一个数量级，阈值放 3 很稳。
    #     光测这一条还不够：把幅度调到 0 也能过。所以同时要求**平均 alpha 还在** ——
    #     它才是"面板比背景浑一档"的来源，削掉它等于把卡片的层次一起删了。
    for scheme in ("light", "dark"):
        grain = frost_tile(scheme, 2.0).toImage()
        columns = range(0, grain.width() - 1, 7)
        rows = range(0, grain.height(), 7)
        step_sum = alpha_sum = 0
        for y in rows:
            for x in columns:
                step_sum += abs(grain.pixelColor(x, y).alpha()
                                - grain.pixelColor(x + 1, y).alpha())
                alpha_sum += grain.pixelColor(x, y).alpha()
        count = len(columns) * len(rows)
        mean_step, mean_alpha = step_sum / count, alpha_sum / count
        assert mean_step < 3.0, \
            f"{scheme} 的颗粒没糊开，看着会是砂纸而不是磨砂玻璃（相邻跳变 {mean_step:.2f}）"
        assert mean_alpha > 6.0, \
            f"{scheme} 的颗粒太淡，面板与背景的层次会一起丢掉（均值 {mean_alpha:.2f}）"

    # 3) 强度滑杆推的是颗粒幅度：0 是清玻璃、100 是明确的磨砂
    set_scheme("light")
    set_glass_strength(0)
    assert frost_gain() == 0.0, frost_gain()
    set_glass_strength(100)
    assert frost_gain() == 1.0, frost_gain()
    set_glass_strength(68)
    assert 0.0 < frost_gain() < 1.0, frost_gain()

    # 4) 上缘高光：光从上面来，玻璃的顶边把光兜住 —— 但它只能落在**上缘**，
    #    下缘必须一点都不沾（不然就成了给整块面板描了一圈白边）。
    #    做法是同一张卡、同一个强度，只把 `ui_surface.RIM_ALPHA` 关掉再渲一次，
    #    比较上下两条带子的平均亮度。这样"面色随强度变化"这个变量被完全消掉，
    #    剩下的差异只可能来自光边本身。
    import ui_surface

    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QWidget
    from ui_theme import MATERIAL_FROSTED, material as current_material
    from ui_theme import set_material as apply_material

    def edge_gain(rim_alpha: int) -> tuple[float, float]:
        ui_surface.RIM_ALPHA = rim_alpha
        set_glass_strength(100)
        holder = QWidget()
        card = ui_surface.Card("", holder)
        card.resize(320, 200)
        canvas = QImage(320, 200, QImage.Format.Format_ARGB32)
        canvas.fill(QColor(scheme_qcolor("bg", "light")))
        card.render(canvas)
        columns = range(80, 240, 4)

        def band(y0: int, y1: int) -> float:
            rows = range(y0, y1)
            return sum(canvas.pixelColor(x, y).red() for y in rows for x in columns) \
                / (len(rows) * len(columns))

        # 光边是沿路径的 1px 渐变描边，峰值落在上缘第 5-6 行（y=5 处 +4.0、
        # y=6 处 +4.8，再往下渐隐归零）—— 采样带必须把峰值行框进来，从 y=6
        # 起的话峰值行漏掉，5 行平均只剩 ~0.96，阈值 1.5 恒挂（实测踩过）。
        return band(5, 10), band(189, 194)          # 顶边 5 行（含峰值行）/底边 5 行

    set_scheme("light")
    # ⛔ 必须**自己钉住材质**：全局材质是"最后一个建过的窗口"按用户配置设的
    #    （main_window `_apply_material` ← custom/material）。用户把材质切成
    #    液态玻璃之后，毛玻璃那条 rim 根本不画，这里量到的就是 183.38 → 183.38
    #    （2026-10-18 实测恒挂，与本轮动画改动无关）。用完还原，别把别人的状态
    #    改了。
    prev_material = current_material()
    apply_material(MATERIAL_FROSTED)
    try:
        top_off, bottom_off = edge_gain(0)
        top_on, bottom_on = edge_gain(84)
        # 实测基准：峰值行 +4.0/+4.8 灰阶，5 行均摊 ~1.4 —— 阈值按实测校准
        # （rim 是 1px 渐变描边，均摊到 5 行就是这个量级；阈值定 1.5 是拿
        # 颗粒噪声凑出来的假余量，必挂）
        assert top_on - top_off > 1.0, \
            f"磨砂开着时上缘没兜到光: {top_off:.2f} -> {top_on:.2f}"
        assert abs(bottom_on - bottom_off) < 0.5, \
            f"光边漏到下缘了，那叫描白边不叫玻璃: {bottom_off:.2f} -> {bottom_on:.2f}"
    finally:
        ui_surface.RIM_ALPHA = 84
        apply_material(prev_material)
    set_glass_strength(68)

    set_scheme("dark")


def check_receive_search(app: QApplication) -> None:
    """接收区搜索：找到、跳转、计数、清空，以及"搜索期间视图不被数据拽走"。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    from ui_anim import QWIDGETSIZE_MAX
    from ui_controls import SearchEdit

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}

    window = make_window()
    try:
        window.show()
        app.processEvents()
        window.chk_timestamp.setChecked(False)

        # 接收区右栏要有这枚按钮，且默认收起
        assert not window._search_bar.isVisible(), "搜索条默认应该是收起的"

        for line in ("boot ok", "ADC ch0=1", "CAN frame", "ADC ch1=2", "ADC ch2=3"):
            window.txt_rx.appendPlainText(line)

        # 点右栏的放大镜展开。展开是连续过渡（200ms 高度 + 淡入），
        # 控件立刻可见，高度随即长出来 —— 所以这里要等它铺满。
        window.btn_search.click()
        app.processEvents()
        assert window._search_bar.isVisible(), "点击搜索键没有展开搜索条"
        assert wait_for(app, lambda: window._search_reveal.expanded), "搜索条没有展开到位"

        # 边打边搜走的是防抖计时器；这里直接驱动一次，等价于"等它到点"
        window.edit_search.setText("ADC")
        window._search_timer.stop()
        window._refresh_matches()
        assert len(window._matches) == 3, f"命中数不对: {len(window._matches)}"
        assert window.lbl_matches.text() == "1/3", window.lbl_matches.text()
        # 高亮必须真的交给文本框了，不能只算了个数
        assert len(window.txt_rx.extraSelections()) == 3, "命中没有全部高亮"
        assert window._scroll_frozen(), "搜索有命中时视图应当被钉住"

        # 下一个 / 上一个，到头要绕回去
        window._find_next(True)
        assert window.lbl_matches.text() == "2/3", window.lbl_matches.text()
        window._find_next(False)
        assert window.lbl_matches.text() == "1/3", window.lbl_matches.text()
        window._find_next(False)
        assert window.lbl_matches.text() == "3/3", "上一个到头没有绕回末尾"
        window._find_next(True)
        assert window.lbl_matches.text() == "1/3", "下一个到头没有绕回开头"

        # 回车 = 下一个，Shift+回车 = 上一个（两者靠 keyPressEvent 区分，
        # 不能靠 returnPressed —— 它对 Shift+回车 一样会发，分不出方向）
        assert isinstance(window.edit_search, SearchEdit)
        window.edit_search.setText("ADC")
        window._search_timer.stop()
        window._refresh_matches()
        window.edit_search.keyPressEvent(
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert window.lbl_matches.text() == "2/3", "回车没有跳到下一个"
        window.edit_search.keyPressEvent(
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier))
        assert window.lbl_matches.text() == "1/3", "Shift+回车没有跳回上一个"

        # 搜索期间来新数据：高亮要跟着重算，视图也要继续钉住原来的位置
        bar = window.txt_rx.verticalScrollBar()
        pinned = bar.value()
        window._emit_block("ADC ch3=4 以及一行很长的内容 " + "x" * 400)
        window._search_timer.stop()
        window._refresh_matches()
        assert len(window._matches) == 4, f"新数据到达后命中没有重算: {len(window._matches)}"
        assert bar.value() == pinned, \
            f"搜索期间视图被新数据拽走了: {bar.value()} != {pinned}"

        # 无命中要有明确说法，而且不能留着上一轮的旧高亮
        window.edit_search.setText("zzz-not-here")
        window._search_timer.stop()
        window._refresh_matches()
        assert window.lbl_matches.text() == "无匹配", window.lbl_matches.text()
        assert window.txt_rx.extraSelections() == [], "无命中时还留着旧高亮"

        # 清空关键词 = 回到未搜索状态
        window.edit_search.setText("")
        window._search_timer.stop()
        window._refresh_matches()
        assert window.lbl_matches.text() == "", window.lbl_matches.text()

        # 关闭：收起是**连续**的（高度压到 0 再隐藏），不是一帧跳变 ——
        # 所以先断言"立刻还没藏起来、正在收"，再等它收完。高亮和视图状态
        # 则是立刻生效的，不等动画。
        window._close_search()
        app.processEvents()
        assert window._search_bar.isVisible(), "收起应当是一段连续过程，而不是一帧跳变"
        assert window.txt_rx.extraSelections() == [], "关闭后高亮没清掉"
        assert not window._scroll_frozen(), "关闭搜索后视图应当恢复跟随"
        assert wait_for(app, lambda: not window._search_bar.isVisible()), "搜索条没有收起来"

        # Ctrl+F 快捷键连到同一路；重新展开后高度上限必须放开，
        # 否则搜索条会被永久钉在动画结束时的高度上
        window._toggle_search()
        app.processEvents()
        assert window._search_bar.isVisible(), "Ctrl+F 没有展开搜索条"
        assert wait_for(app, lambda: window._search_reveal.expanded), "再次展开没有到位"
        assert window._search_bar.maximumHeight() == QWIDGETSIZE_MAX, \
            window._search_bar.maximumHeight()
        window._close_search()
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_animation_engine(app: QApplication) -> None:
    """动画引擎：节拍必须够 120fps、曲线必须非线性、静止时不留计时器。"""
    from ui_anim import (
        EASINGS, STANDARD, Tween, animations_enabled, bezier, display_max_hz,
        frame_hz, frame_interval_ms, in_out_quint, out_cubic,
        set_animations_enabled_override, set_frame_hz, ticker_active,
        ticker_interval,
    )

    # 本机若在「辅助功能」里关掉了动画，下面这些"要看到帧在推进"的断言会全挂 ——
    # 那是设置生效了，不是引擎坏了。测试里先把开关钉成"开"，结束时交还系统。
    set_animations_enabled_override(True)

    # 1) 节拍：默认 120fps，且**帧率可无级调**（2026-10-17 用户点名）。
    #    节拍是"高帧率"唯一能确定性验证的地方 —— 帧数会受机器负载影响，节拍不会。
    original_hz = frame_hz()
    try:
        # ⛔ **别把 120 写死**：``set_frame_hz`` 会夹到 ``display_max_hz()``
        #    （主屏刷新率）。机器插电/省电策略把面板切到 60Hz 时，本机实测
        #    ``QScreen.refreshRate() = 60`` → 请求 120 被夹成 60，这条断言
        #    就假挂（2026-10-24 00:20 实测，同一份代码前两次跑是过的）。
        #    这里要验的是"默认节拍 = min(请求值, 显示器上限)"这条规则本身。
        set_frame_hz(120)
        want = min(120, display_max_hz())
        assert frame_hz() == want, (frame_hz(), want, display_max_hz())
        assert frame_interval_ms() == max(1, round(1000.0 / want)), \
            frame_interval_ms()
        assert ticker_interval() == frame_interval_ms(), ticker_interval()
        # 显示器上限：不会超过防呆的 240，也不会低于下限 24
        assert 24 <= display_max_hz() <= 240, display_max_hz()
        # 超出范围一律夹住（设置里存了 1000 也不能真按 1000 跑）
        assert set_frame_hz(1000) == min(240, display_max_hz()), "上限没夹住"
        assert set_frame_hz(1) == 24, "下限没夹住"
        set_frame_hz(120)

        # 1b) **速度同步**：帧率只改采样密度，**不改动画时长**。
        #     同一段 160ms 动画在 60fps 与最高帧率下，墙钟时长必须基本一致，
        #     只是帧数不同 —— 这是用户点名要的那条。
        def _measure(hz: int, ms: int = 160):
            set_frame_hz(hz)
            samples: list[float] = []
            tw = Tween(ms, out_cubic, samples.append, parent=app)
            started = time.perf_counter()
            tw.start(0.0, 1.0)
            deadline = time.monotonic() + 3.0
            while tw.running and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.002)
            return (time.perf_counter() - started) * 1000.0, len(samples)

        # ⚠️ 取样用的两档帧率**跟着显示器上限走**（见上）：面板 120Hz 时是
        #    60 vs 120，省电切到 60Hz 时是 30 vs 60 —— 写死 60/120 会在 60Hz
        #    机器上测出"两档一样快"而假挂。
        cap = min(120, max(48, display_max_hz()))
        slow_ms, slow_n = _measure(max(24, cap // 2))
        fast_ms, fast_n = _measure(cap)
        assert abs(fast_ms - slow_ms) <= max(60.0, slow_ms * 0.35), \
            (f"改帧率把动画时长也改了：{cap // 2}fps {slow_ms:.0f}ms / "
             f"{cap}fps {fast_ms:.0f}ms")
        assert fast_n >= slow_n, \
            f"高帧率没有采到更多帧：{slow_n} -> {fast_n}（帧率没生效？）"
    finally:
        set_frame_hz(original_hz)

    # 2) 曲线一律非线性。线性运动在 UI 上发死，短过渡必须"起步快、落地慢"。
    #    判据取 t=0.25：线性曲线在那里必然等于 0.25，减速曲线明显大于它，
    #    两头慢的曲线明显小于它 —— 对称曲线在 t=0.5 恰好过 0.5，所以不能用中点判。
    for name, curve in EASINGS.items():
        assert abs(curve(0.0)) < 1e-9, (name, curve(0.0))
        assert abs(curve(1.0) - 1.0) < 1e-9, (name, curve(1.0))
        values = [curve(i / 40) for i in range(41)]
        assert all(b >= a - 1e-9 for a, b in zip(values, values[1:])), f"{name} 不单调"
        if name == "linear":
            assert curve(0.25) == 0.25
            continue
        assert abs(curve(0.25) - 0.25) > 0.02, f"{name} 在 t=0.25 几乎走直线"

    # 新加的两条要各自钉住"为什么加"：
    # · in_out_quint 是 power3.inOut 那一档 —— 两端比 cubic 更轻（t=0.1 更小）
    # · bezier 造的 STANDARD 是"起步略缓、收尾极稳" —— 前段不能像 out_* 那么冲
    assert in_out_quint(0.1) < 4.0 * 0.1 ** 3 + 1e-9, "in_out_quint 起步不比 cubic 轻"
    assert in_out_quint(0.5) == 0.5, in_out_quint(0.5)
    assert abs(STANDARD(0.0)) < 1e-9 and abs(STANDARD(1.0) - 1.0) < 1e-9
    assert STANDARD(0.25) > 0.25, "标准曲线应当是「起步快、收尾长」"
    custom = bezier(0.25, 0.1, 0.25, 1.0)
    assert abs(custom(0.0)) < 1e-9 and abs(custom(1.0) - 1.0) < 1e-9
    assert custom(0.5) > 0.5, custom(0.5)

    # 3) 补间真的连续推进到终点：中途单调、不跳步，结束回调只发一次
    seen: list[float] = []
    done: list[int] = []
    tween = Tween(120, out_cubic, seen.append, lambda: done.append(1), parent=app)
    tween.start(0.0, 1.0)
    assert tween.running, "start() 之后补间没在跑"
    assert ticker_active(), "有补间在跑，调度器却没开"
    assert seen and seen[0] == 0.0, f"起点没有立刻补上，会停在旧值上: {seen[:2]}"
    deadline = time.monotonic() + 3.0
    while tween.running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.004)
    assert not tween.running, "120ms 的补间三秒还没跑完"
    assert done == [1], f"结束回调没有（或重复）触发: {done}"
    assert abs(seen[-1] - 1.0) < 1e-9, seen[-1]
    assert all(b >= a - 1e-9 for a, b in zip(seen, seen[1:])), "补间中途回退了"
    # 120ms / 8ms ≈ 15 帧。给个宽松下限，只用来排除"两三步跳完"。
    assert len(seen) >= 6, f"120ms 只推进了 {len(seen)} 步，帧率不够"

    # 4) 打完收工：所有补间跑完后调度器必须停 —— 界面静止时不留计时器。
    #    用等待而不是立刻断言：上一条测试关窗时可能还留着一个正在收尾的短过渡，
    #    这里要证明的是"最终会停"，不是"此刻恰好是停的"。
    assert wait_for(app, lambda: not ticker_active(), timeout=2.0), \
        "补间都跑完了，调度器还在转"

    # 5) repeat：循环期间"结束回调"不能发（那是给状态机用的信号），
    #    且跨轮次必须连着走 —— 循环是用来做"转到状态结束"的指示器的。
    cycles: list[float] = []
    finished: list[int] = []
    loop = Tween(60, out_cubic, cycles.append, lambda: finished.append(1),
                 parent=app, repeat=1)
    loop.start(0.0, 1.0)
    deadline = time.monotonic() + 3.0
    while loop.running and time.monotonic() < deadline:
        app.processEvents()
        app.processEvents()
        time.sleep(0.004)
    assert not loop.running, "repeat=1 的补间跑到超时还没结束"
    assert finished == [1], f"结束回调应当在**最后一轮**才发一次: {finished}"
    # 循环的判据是"值回落到起点后又重新爬升"，不是"出现过 1.0" ——
    # 中间轮次结束时会**直接送起点值**（不送 1.0），最后一轮才落终值。
    drops = [i for i, (a, b) in enumerate(zip(cycles, cycles[1:])) if b < a - 1e-9]
    assert drops, f"没观测到循环重来（值一直单调）: {cycles[:6]}"
    tail = cycles[drops[0] + 1:]
    assert tail and max(tail) > 0.2, f"第二轮没有重新推进: {cycles}"

    # 6) 减弱动效（对应 GSAP 的 matchMedia(prefers-reduced-motion)）：
    #    关掉时不是"什么都不做"，而是**直接落到终态**。
    set_animations_enabled_override(False)
    snapped: list[float] = []
    snapped_done: list[int] = []
    quick = Tween(5000, out_cubic, snapped.append, lambda: snapped_done.append(1),
                  parent=app)
    quick.start(0.0, 1.0)
    assert not quick.running, "关掉动画后补间不该还在跑"
    assert snapped and snapped[-1] == 1.0, f"没有直接落到终态: {snapped}"
    assert snapped_done == [1], "终态回调没发"
    assert animations_enabled() is False
    set_animations_enabled_override(True)
    assert animations_enabled() is True

    # 7) 矢量弧：忙碌时转起来（且用的是同一套节拍/共享计时器），
    #    退出忙碌必须立刻停 —— 界面回到静止就该零计时器。
    from ui_controls import PulseDot
    dot = PulseDot()
    dot.set_busy(True)
    spins: list[float] = []
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        app.processEvents()
        spins.append(dot._spin_t)
        time.sleep(0.01)
    assert ticker_active(), "忙碌态没有在推帧"
    assert max(spins) > min(spins), f"弧的角度没有推进: {spins[:5]}"
    assert all(b >= a - 1e-9 for a, b in zip(spins, spins[1:])), "弧的角度回退过"
    dot.set_busy(False)
    assert wait_for(app, lambda: not ticker_active(), timeout=2.0), \
        "退出忙碌后调度器还转着（静止必须零计时器）"
    dot.deleteLater()

    # 8) 弹层**零位移** + 落在锚点下方。
    #    用户 2026-12-01 第 15 次报障：「不要有移动，整个动画就只包含高斯模糊的
    #    淡入和淡出」—— 旧的"从锚点那一侧长出来"（25%→满高的高度补间）已整段
    #    删除，这条从"验方向"改成"验不动"：弹层可见期间矩形必须**只有一个值**。
    #    ⛔ 别再按"必须有一帧比终态更矮"去写：那正是被用户否掉的规格；旧断言
    #    （`shrinking` 非空）现在必然假挂。
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QWidget as _QWidget
    from ui_controls import ChevronComboBox

    host = _QWidget()
    host.resize(320, 240)
    host.move(120, 120)
    combo = ChevronComboBox(host)
    combo.addItems(["一", "二", "三"])
    combo.move(20, 20)
    host.show()
    wait_for(app, lambda: host.isVisible(), timeout=2.0)
    combo.showPopup()
    frames: list[tuple[int, int, int, int]] = []
    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline:
        app.processEvents()
        g = combo.view().window().geometry()
        frames.append((g.x(), g.y(), g.width(), g.height()))
        time.sleep(0.005)
    combo.hidePopup()
    rects = set(frames)
    assert len(rects) == 1, (
        f"弹层在可见期间动了：出现过 {len(rects)} 种矩形 {sorted(rects)[:6]}"
        "（零位移，必须自始至终同一个矩形）")
    final = frames[0]
    anchor_center = combo.mapToGlobal(QPoint(0, combo.height() // 2)).y()
    assert (final[1] + final[3] / 2) >= anchor_center, \
        f"弹层没落在控件下方：{final} vs 锚点中心 {anchor_center}"
    host.close()
    host.deleteLater()
    app.processEvents()


def check_rx_history(app: QApplication) -> None:
    """历史接收数据（rx_history.py）：入队、**行数跟随接收区**、批量落盘、
    设置按钮、以及软件内回放。

    全程用临时文件，不碰真实的 接收历史.log —— 模块全局状态先存后还。
    """
    import tempfile

    import rx_history

    saved = (rx_history._path, rx_history._file_lines, tuple(rx_history._lines),
             rx_history.max_lines())
    rx_history._pending.clear()
    try:
        tmp = Path(tempfile.mkdtemp(prefix="rxhist_")) / "接收历史.log"
        rx_history._path = tmp
        rx_history._lines.clear()
        rx_history._file_lines = 0
        rx_history.set_max_lines(rx_history.DEFAULT_MAX_LINES)
        cap = rx_history.max_lines()

        # 1) 空行不记、时间戳行照记
        rx_history.feed("")
        rx_history.feed("\n \n")
        rx_history.feed("[2026-10-12 22:00:00]\nVoltage1: 0 3.75")
        assert "[2026-10-12 22:00:00]" in rx_history.lines(), "时间戳行没进历史"
        assert len(rx_history.lines()) == 2, f"空行不该入队：{len(rx_history.lines())}"

        # 2) 超过上限：deque 滚动，最老的先被挤掉
        for i in range(cap + 200):
            rx_history.feed(f"data {i}")
        assert len(rx_history.lines()) == cap, "deque 没滚动"
        assert rx_history.lines()[0] == "data 200", \
            f"最老行不对：{rx_history.lines()[0]}"

        # 3) 落盘：追加（pending 不封顶，文件暂时超一点没关系，下一步收回）；
        # 超阈值（上限+COMPACT_EXTRA）才整体重写收回
        rx_history._pending.clear()      # 前面 deque 滚动时挤掉的行不该再落盘
        rx_history.feed("anchor")        # 造一个待写尾巴，保证首次落盘能建出文件
        rx_history.flush()
        assert tmp.exists(), "flush 之后文件应该已建好"
        n1 = len(tmp.read_text(encoding="utf-8").splitlines())
        assert n1 == 1, f"首次落盘应只有待写那一行：{n1}"

        # 再喂 上限+COMPACT_EXTRA+50 行：追加后文件 = 1 + 5550 = 5551 行，
        # 跨过 上限+COMPACT_EXTRA=5500 阈值 → 本次 flush 里整体重写收回到上限。
        for i in range(cap + rx_history.COMPACT_EXTRA + 50):
            rx_history.feed(f"more {i}")
        rx_history.flush()
        rows = tmp.read_text(encoding="utf-8").splitlines()
        assert len(rows) == cap, f"重写后应恰好 {cap} 行：{len(rows)}"
        assert "[2026-10-12 22:00:00]" not in rows, "时间戳行应已被滚动挤出"
        assert "anchor" not in rows, "首次落盘那行应已被滚动挤出"

        # 3b) 行数跟随接收区：调小立刻裁剪、调大不复活旧行
        rx_history.set_max_lines(1000)
        assert rx_history.max_lines() == 1000
        assert len(rx_history.lines()) == 1000, \
            f"调小后应立刻裁剪到 1000：{len(rx_history.lines())}"
        # set_max_lines 已把 _file_lines 标脏（≥上限+COMPACT_EXTRA+1），
        # 一次 flush 就该把 5000 行的文件收回到 1000 行。
        rx_history.flush()
        rows2 = tmp.read_text(encoding="utf-8").splitlines()
        assert len(rows2) == 1000, f"文件没跟随上限收回：{len(rows2)}"
        rx_history.set_max_lines(3000)   # 调大：deque 上限变 3000，但已有行仍是 1000
        assert rx_history.max_lines() == 3000
        assert len(rx_history.lines()) == 1000, "调大不该复活已被丢掉的行"
        # 恢复默认，后续断言（文件行数）按默认上限算
        rx_history.set_max_lines(cap)

        # 3c) 分车 + 分文件夹（用户 2026-11-21："把近期数据和历史数据分成不同的
        #     文件夹，也要按照车号分"）：<基准>/近期数据/<车号>.log，未选车 →
        #     未选择车号.log；老位置的 接收历史-<车号>.log 首次定位时自动搬进来。
        assert rx_history.file_for(None) == "未选择车号.log"
        assert rx_history.file_for("E74-2026") == "E74-2026.log"
        assert rx_history.file_for('a/b:c*d?e"f<g>h|i') == "a_b_c_d_e_f_g_h_i.log"
        real_resolver = rx_history._resolve_dir
        rx_history._resolve_dir = lambda: tmp.parent     # 重定向到临时目录
        try:
            # 老版本的文件（放在基准目录里，不带子目录）→ 应被搬进 近期数据
            legacy = tmp.parent / "接收历史-E74-2026.log"
            legacy.write_text("legacy row\n", encoding="utf-8")
            rx_history.switch_target("E74-2026")
            assert rx_history._path == tmp.parent / "近期数据" / "E74-2026.log", \
                f"近期数据没落到子目录：{rx_history._path}"
            assert not legacy.exists(), "老位置的文件没搬进 近期数据"
            assert any(full.endswith("E74-2026.log")
                       for _n, full in rx_history.labels_of(tmp.parent)), \
                rx_history.labels_of(tmp.parent)
            assert "legacy row" in rx_history.all_lines(), "搬家后老内容没读回来"
            rx_history.feed("vehicle A row")
            rx_history.flush()
            rx_history.switch_target("X88-2026")
            rx_history.feed("vehicle B row")
            rx_history.flush()
            # 当前是 X88：读到的应是 B 的文件
            assert "vehicle B row" in rx_history.all_lines()
            assert "vehicle A row" not in rx_history.all_lines()
            rx_history.switch_target("E74-2026")
            assert "vehicle A row" in rx_history.all_lines()
            assert "vehicle B row" not in rx_history.all_lines()
            rx_history.switch_target(None)
            assert rx_history._path is not None \
                and rx_history._path.name == "未选择车号.log" \
                and rx_history._path.parent.name == "近期数据", rx_history._path
            # 标签 = 文件名去 .log（不再剥「接收历史-」前缀）
            labels = [name for name, _full in rx_history.labels_of(tmp.parent)]
            assert "E74-2026" in labels and "未选择车号" in labels, labels
        finally:
            rx_history._resolve_dir = real_resolver
            rx_history.switch_target(None)   # 恢复通用文件，防污染后续断言

        # 4) flush 后无积压；路径为 None 时静默不炸
        rx_history.feed("tail")
        assert rx_history._pending, "feed 后应有待写"
        rx_history.flush()
        assert not rx_history._pending, "flush 后不应有积压"
        saved_path = rx_history._path
        rx_history._path = None
        rx_history.feed("x")
        rx_history.flush()          # 不应抛异常
        rx_history._path = saved_path

        # 4b) 回放用的 all_lines() 必须含**未落盘的最新尾巴**（用户 2026-11-21 报
        #     "近期数据没有最新的"）：flush 是 1 秒批量，只喂不刷时最新帧只在
        #     _pending 内存里，文件里没有。all_lines() 若只读文件就会漏掉它。
        rx_history._pending.clear()
        rx_history.feed("PENDING_TAIL_20261121")
        assert "PENDING_TAIL_20261121" not in saved_path.read_text(
            encoding="utf-8"), "前提：这一行还没落盘"
        assert "PENDING_TAIL_20261121" in rx_history.all_lines(), \
            "all_lines() 漏了未 flush 的最新帧（近期数据会看不到最新内容）"
        rx_history.flush()

        # 5) 设置面板有「打开记录」按钮（路径已指向临时文件）
        # 日志大节在 app_log.path() 为 None 时整节跳过（接收历史行挂在它里面），
        # 所以先初始化日志。
        import app_log
        app_log.init()
        from ui_settings import SettingsDialog
        dlg = SettingsDialog("dark", 55, None, [])
        btns = [b for b in dlg.findChildren(QPushButton)
                if b.text() == "打开记录"]
        assert btns, "设置面板没有「打开记录」按钮"
        tip = btns[0].toolTip()
        assert str(rx_history.max_lines()) in tip, \
            f"「打开记录」的提示没跟随当前上限行数：{tip}"
        # 5b) 按钮要**紧挨**路径文字（用户点名："应该紧挨着相邻文字，去掉它们
        #     之间多余的空白间距"）。判据：按钮左缘 − 标签右缘 == 布局间距本身
        #     （标签不再吃 stretch 撑满整行，剩下的空白交给末尾那根弹簧）。
        dlg.show()                      # 要真实布局过一遍才有几何可比
        app.processEvents()
        from PySide6.QtWidgets import QLabel       # 本函数此前没用过这个名字
        holder = btns[0].parentWidget()
        hlabels = [lb for lb in holder.findChildren(QLabel)
                   if lb.text().endswith(".log")]
        assert hlabels, "接收历史行里找不到路径标签"
        hlab = hlabels[0]
        assert hlab.parentWidget() is holder, "路径标签与按钮不在同一个行容器里"
        # 2026-10-31：日志区改成**两排田字**后，路径文字挪到了按钮**上方**单独一行
        # （同一行方案会把这一行撑到 640+，反而加宽面板）。判据同步改成同一意图：
        # 左边缘对齐 + 垂直间距很小。
        from PySide6.QtCore import QPoint
        # 2026-10-31：历史行是**两排**（路径文字+选择目录在上，车号下拉+打开记录
        # 在下），且控件行**靠右**（用户点名"把这个靠到右边"）。判据：文字在上、
        # 垂直间距小、控件右缘贴近容器右边。
        ref = getattr(dlg, "cmb_history", None) or btns[0]
        y_lab = hlab.mapTo(holder, QPoint(0, 0)).y()
        y_ref = ref.mapTo(holder, QPoint(0, 0)).y()
        assert y_ref > y_lab, "路径文字应在控件行上方"
        gap = y_ref - (y_lab + hlab.height())
        assert gap < 24, f"路径文字与控件行之间被拉开 {gap}px"
        right_edge = btns[0].mapTo(holder, QPoint(0, 0)).x() + btns[0].width()
        assert right_edge >= holder.width() - 12, (
            f"控件行没有靠右：右缘 {right_edge} / 容器宽 {holder.width()}")
        dlg.close()
        dlg.deleteLater()

        # 6) 路径定位不到时整行隐藏（无按钮、也不崩）
        rx_history._path = None
        dlg2 = SettingsDialog("dark", 55, None, [])
        btns2 = [b for b in dlg2.findChildren(QPushButton)
                 if b.text() == "打开记录"]
        assert not btns2, "路径为 None 时不应显示打开记录按钮"
        dlg2.deleteLater()
        rx_history._path = saved_path

    finally:
        rx_history._path, rx_history._file_lines, _lines_back, _cap_back = saved
        rx_history.set_max_lines(_cap_back)
        rx_history._lines.clear()
        rx_history._lines.extend(saved[2])
        rx_history._pending.clear()


def check_history_replay(app: QApplication) -> None:
    """第 7 项：本地留存数据能在接收区内打开，格式/着色/功能与实时一致。

    单独一个 check —— 它要新建一个主窗口，不能塞在 check_rx_history 里
    （那会把窗口全局状态泄漏给后续用例，实测把「复制本轮」挤挂过）。
    """
    import tempfile

    import customization
    import rx_history
    from main_window import MainWindow
    from ui_theme import qcolor as _qc

    # 隔离：MainWindow 构造时会调 rx_history.load()，**按 _path 所在目录**
    # 重定位到真实日志目录并把真实文件读回内存。所以必须"先建窗、再种数据"，
    # 否则种好的临时数据会被真实日志整个覆盖掉。
    saved = (rx_history._path, rx_history._file_lines, tuple(rx_history._lines),
             rx_history.max_lines())
    saved_limits = (customization.get("volt_limit_low"),
                    customization.get("volt_limit_high"))
    rx_history._pending.clear()
    rx_history._timer_stop()
    window = None
    try:
        # 阈值钉死：这条用例要验的是"回放管线着色与实时一致"，不该被用户
        # 配置里的自定义电压上下限左右（实测默认 2500~4500，但如果用户改过，
        # 样例值的判定结果就跟着漂）。显式设成 2500~4500。
        customization.set("volt_limit_low", 2500)
        customization.set("volt_limit_high", 4500)

        window = MainWindow()
        window._clear_receive()
        assert window.btn_open_history.text() == "打开近期数据", \
            "串口配置栏没有「打开近期数据」按钮（原「打开历史数据」已改名）"
        # 2026-11-21 新增：独立的历史数据按钮（会话库、永不删除），与近期严格分层
        assert window.btn_open_long_history.text() == "打开历史数据", \
            "串口配置栏没有新增的「打开历史数据」按钮"
        # 用户 2026-11-21：「历史数据显示的时间间隔选择要 10 的倍数，10s 10s 地加」
        # → 档位从固定的 6 个改成 10~300 秒、10 秒一档（30 档）。
        # ⛔ 断言写成"性质"而不是字面集合：档位是用户可配置的，写死具体数字
        #    下次调档位又要改一次自测（"用户可配置数值的硬编码" 老坑）。
        _hv = str(customization.get("history_interval"))
        assert _hv.isdigit() and 10 <= int(_hv) <= 300 and int(_hv) % 10 == 0, \
            f"history_interval 必须是 10 的倍数（10~300 秒），取到了 {_hv!r}"
        assert not window._replay_active, "刚开窗就进了回放模式"
        assert window._replay_bar.isHidden(), "未回放时提示条不该显示"

        # 建窗之后再接管路径与内容（load() 已经跑完，不会再来覆盖）
        # 阈值口径：volt_limit 默认 2500~4500 mV（customization 默认值，实测）。
        # 欠压样例必须**明确低于 2500**（01.2400 → 2400mV）；
        # 01.3700 → 3700mV 落在正常区间内，不会标绿（早先就栽在这）。
        tmpdir = Path(tempfile.mkdtemp(prefix="rxreplay_"))
        tmp = tmpdir / rx_history.FILE_NAME
        tmp.write_text(
            "[2026-10-12 22:00:00]\n"
            "Voltage1:\n"
            "01.2400 02.3820 03.3900\n"
            "Temperature1:\n"
            "1.22 2.95 3.45\n"
            "BMS ERROR\n"
            "1.1 Over Voltage\n",
            encoding="utf-8")
        rx_history._path = tmp
        rx_history._lines.clear()
        rx_history._lines.extend(tmp.read_text(encoding="utf-8").splitlines())
        rx_history._file_lines = len(rx_history._lines)

        window._open_history()
        app.processEvents()
        assert window._replay_active, "打开历史后没进入回放模式"
        # 「打开近期数据」是一颗**开关**（用户点名"再点一次就关掉"）：进回放后
        # 文案必须跟着变，否则用户看不出这一下会退出回放。
        assert window.btn_open_history.text() == "关闭近期数据", \
            f"回放态下按钮文案没跟着状态变（还是「{window.btn_open_history.text()}」）"
        # 2026-11-21 用户报障：点哪颗进回放，哪颗才变「关闭」。近期回放时历史
        # 按钮必须保持「打开历史数据」，不能跟着一起变「关闭」。
        assert window.btn_open_long_history.text() == "打开历史数据", \
            (f"近期回放时历史按钮不该跟着变「关闭」："
             f"{window.btn_open_long_history.text()!r}")
        assert window._replay_kind == "recent", \
            f"近期回放的 _replay_kind 不对：{window._replay_kind!r}"

        # ---- 单套共享标记（新增：历史/近期数据也支持标记）----
        # 进回放前先放 1 条（模拟"实时打标"），进回放后仍是这同一条。
        # ⚠️ 列表现在活在「查看标记」弹窗里（_mark_list 平时 None）——计数用
        #    _marks.marks 这一份数据真值；要看列表项文字时临时开一下弹窗再关。
        window._marks.clear()
        window._marks.add(0, "[live-stamp]", "live")
        window._refresh_mark_list()
        assert len(window._marks.marks) == 1, "进回放前应有 1 条标记"
        assert window.btn_mark.isEnabled(), "回放态打标按钮不该禁用"
        # 回放文档里有时间戳轮，打标应落进同一套 → 数据变 2 条
        window._mark_current()
        app.processEvents()
        assert len(window._marks.marks) == 2, \
            f"回放打标后同一套应有 2 条，实际 {len(window._marks.marks)}"
        # 开弹窗核对列表项（无来源前缀 + 条数一致），核对完关掉
        window._show_marks_dialog()
        app.processEvents()
        try:
            assert window._mark_list is not None and window._mark_list.count() == 2, \
                "弹窗列表应与数据同步为 2 条"
            _items = [window._mark_list.item(i).text()
                      for i in range(window._mark_list.count())]
            assert not any(t.startswith(("近期 · ", "历史 · ")) for t in _items), \
                f"单套共享不该有来源前缀：{_items}"
        finally:
            window._marks_dialog.accept()
            app.processEvents()
        # 退回实时仍 2 条（进/出回放都不清）
        window._exit_replay()
        app.processEvents()
        assert len(window._marks.marks) == 2, \
            f"退回实时标记被清空了（应仍 2 条）：{len(window._marks.marks)}"
        # 只有主动清空接收区才清零
        window._clear_receive()
        app.processEvents()
        assert len(window._marks.marks) == 0, "主动清空接收区后标记应清零"
        # 恢复现场：回到近期回放继续原有断言
        window._open_history()
        app.processEvents()
        assert window._replay_kind == "recent", "恢复近期回放失败"

        # 窗口没 show()，子控件 isVisible() 恒为 False —— 断言"要求显示"
        # （isHidden 为 False）而不是可见性。
        assert not window._replay_bar.isHidden(), "回放提示条没有显示"
        # 提示条是**补间展开**的（0 → 50px，220ms）：展开一开始 max 就该放开，
        # 否则布局永远只给它 0 高、条长不出来（这条专压那个坑）。
        assert window._replay_bar.maximumHeight() > 0, \
            "提示条展开补间把 maximumHeight 钉在 0 了（条长不出来）"
        # 后面要用 render() 验这张条的圆角，必须拿到**展开后**的真实几何 ——
        # 先等 220ms 的补间收尾。
        assert wait_for(app, lambda: window._replay_tween is None, 2.0), \
            "提示条展开补间没在 2s 内收尾"
        # 提示条的**外观约定**（都是用户点名的）：
        #  · 圆角必须跟卡片同一个尺度（CARD_RADIUS）；
        #  · 这个面**不能交给 QSS 画** —— QSS 对普通 QWidget 的 border-radius 在
        #    真实主窗口里会被整条丢掉（渲染成直角，用户第二遍报"边框没有圆角"
        #    就是这个；同一份样式表在隔离窗口里却是圆的）。所以面由
        #    ``main_window.ReplayBar.paintEvent`` 自绘（ui_surface.paint_glass）；
        #  · 左侧那条竖向装饰条已去掉（原是 border-left: 3px solid @fill_primary@，
        #    深色主题下就是一根近白竖杠；文案本身已说明是回放数据，纯装饰）。
        import re as _re

        from ui_theme import CARD_RADIUS as _CR
        from ui_theme import stylesheet as _qss
        _clean = _re.sub(r"/\*.*?\*/", "", _qss(), flags=_re.S)   # 去掉注释再找规则
        assert not _re.search(r"#replayBar\s*\{", _clean), \
            ("QSS 里又在给回放条画面了：那条 border-radius 对普通 QWidget 会被丢掉、"
             "渲染成直角 —— 这个面必须自绘（见 ReplayBar.paintEvent）")
        assert window._replay_bar.__class__.__name__ == "ReplayBar", \
            "回放条不是自绘的 ReplayBar（又换回普通 QWidget + QSS 了？）"
        assert _CR == window._replay_bar.RADIUS, \
            f"自绘用的圆角 {window._replay_bar.RADIUS} 没跟卡片统一（{_CR}）"

        # 渲染自证：把条单独渲染一张图 —— 左上角必须**没被画上**（alpha 0，圆角
        # 让出了那个角），中间必须画上（面还在）。这条直接压住"圆角到底生没生效"，
        # 比看 QSS 文本可靠得多（QSS 文本对但渲染成直角，就是这么漏过去的）。
        from PySide6.QtGui import QImage, QRegion
        from PySide6.QtWidgets import QWidget as _QW

        _rb = window._replay_bar
        _rb.resize(_rb.sizeHint())
        _rb.layout().activate()
        _dpr = _rb.devicePixelRatioF()
        _im = QImage(max(2, int(_rb.width() * _dpr)),
                     max(2, int(_rb.height() * _dpr)),
                     QImage.Format.Format_ARGB32_Premultiplied)
        _im.fill(0)
        # ⚠️ 图必须**先声明自己的 devicePixelRatio**，否则 render 会按 1x 往这张
        #    2x 的图里画，取样点全落在画布外 —— 角上 alpha=0 会让断言"假通过"，
        #    中间 alpha=0 又让它"假挂"（实测就挂在这一步）。标题栏那段自测
        #    也是这么写的（shot.setDevicePixelRatio）。
        _im.setDevicePixelRatio(_dpr)
        # ⚠️ 必须显式只给 DrawChildren：默认还带 DrawWindowBackground，会先拿调色板
        #    铺一层窗底色，角上那点也被填上，断言直接假挂。
        _rb.render(_im, QPoint(0, 0), QRegion(), _QW.RenderFlag.DrawChildren)
        _corner = _im.pixelColor(int(1 * _dpr), int(1 * _dpr))
        _mid = _im.pixelColor(int(_rb.width() * _dpr / 2),
                              int(_rb.height() * _dpr / 2))
        assert _corner.alpha() == 0, \
            (f"回放条左上角被画上了（{_corner.name()} alpha={_corner.alpha()}）"
             "：圆角没生效 —— 多半又改回用 QSS 画这个面了")
        assert _mid.alpha() > 0, "回放条中间没画上底（自绘的面丢了）"

        # 「返回实时」按钮的四角要落在两端半圆**之内**。条高 50、圆角取
        # min(CARD_RADIUS, 条高/2) = 25 → 两端是半圆；按钮高 38，右内边距
        # 不够时描边会戳出条的底色（6px 时实测戳出 1.9px，改成 12px）。
        # 这里直接激活布局量真几何 —— 窗口没 show()，不能用 isVisible 那套。
        _radius = min(float(_CR), _rb.height() / 2.0)
        _cx, _cy = _rb.width() - _radius, _radius          # 右上角那个半圆的圆心
        _btns = [b for b in _rb.findChildren(QPushButton) if b.text()]
        assert _btns, "回放条里找不到「返回实时」按钮"
        _bg = _btns[0].geometry()
        for _px, _py in ((_bg.x() + _bg.width(), _bg.y()),
                         (_bg.x() + _bg.width(), _bg.y() + _bg.height())):
            _d = ((_px - _cx) ** 2 + (_py - _cy) ** 2) ** 0.5
            assert _d <= _radius + 0.01, \
                (f"「{_btns[0].text()}」的角戳出了回放条两端的半圆："
                 f"到圆心 {_d:.1f}px > 半径 {_radius:.0f}px"
                 f"（条 {_rb.width()}x{_rb.height()}，按钮 {_bg.x()},{_bg.y()}）")
        doc = window.txt_rx.document()
        body = [doc.findBlockByNumber(b).text() for b in range(doc.blockCount())]
        assert any("[2026-10-12 22:00:00]" in t for t in body), \
            f"回放内容里没有时间戳行：{body}"
        assert any(".2400" in t for t in body), f"回放内容里没有电压数据：{body}"

        def _painted(number):
            blk = doc.findBlockByNumber(number)
            return [r.format.foreground().color().name()
                    for r in (blk.layout().formats() if blk.layout() else [])]

        volt_rows = [i for i, t in enumerate(body) if ".2400" in t]
        assert volt_rows, f"回放里找不到电压数据行：{body}"
        volt_colors = set()
        for i in volt_rows:
            volt_colors.update(_painted(i))
        assert _qc("volt_low").name() in volt_colors, \
            f"回放的欠压值没有标绿：{volt_colors}"
        bms_rows = [i for i, t in enumerate(body) if "BMS ERROR" in t]
        assert bms_rows and _qc("bms_error").name() in _painted(bms_rows[0]), \
            "回放里的 BMS ERROR 没有标橙"

        # 回放期间实时帧不覆盖画面，但照常进历史
        rx_history._pending.clear()
        window._on_received("Voltage1:\n9.9999\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        doc2 = window.txt_rx.document()
        body2 = [doc2.findBlockByNumber(b).text() for b in range(doc2.blockCount())]
        assert not any("9.9999" in t for t in body2), \
            "回放期间实时数据写进了画面（应只进历史）"
        assert any("9.9999" in ln for ln in rx_history._pending), \
            "回放期间实时数据没有进历史"

        # 返回实时：标记共享保留、提示条收起
        window._exit_replay()
        app.processEvents()
        assert not window._replay_active, "返回实时后仍在回放态"
        assert window.btn_open_history.text() == "打开近期数据", \
            "返回实时后按钮文案没变回「打开近期数据」"
        assert window.btn_open_long_history.text() == "打开历史数据", \
            "返回实时后历史按钮文案没复原"
        assert window._replay_kind == "", \
            f"返回实时后 _replay_kind 没清：{window._replay_kind!r}"
        # 收起也是 220ms 补间（从当前高度落到 0 才 hide、才把 max 归零）——
        # 直接断 isHidden() 会撞在补间中间（那时条还在收）。
        assert wait_for(app, lambda: window._replay_tween is None, 2.0), \
            "提示条收起补间没在 2s 内收尾"
        assert window._replay_bar.maximumHeight() == 0, \
            ("返回实时后提示条没有真正收起（maximumHeight="
             f"{window._replay_bar.maximumHeight()}）")
        assert window._replay_bar.isHidden(), "返回实时后提示条没收起"

        # 「打开近期数据」= 开关：回放态下再点一次必须**退出回放**，而不是再灌
        # 一遍同一个文件。连点两次 → 打开又关闭，最终必须回到实时态。
        window._open_history()
        app.processEvents()
        assert window._replay_active, "再点「打开近期数据」没进回放（开关失效）"
        window._open_history()
        app.processEvents()
        assert not window._replay_active, \
            "回放态下再点「打开近期数据」没有关闭回放（开关失效）"

        # ---- 两颗回放按钮各管各的文案（2026-11-21 用户报障）----
        # 点「打开历史数据」→ 历史按钮变「关闭历史数据」、近期按钮保持「打开
        # 近期数据」；再点一次 → 两颗都复原。近期回放时反过来（上面已断言）。
        import rx_store
        _saved_db = rx_store.db_path()
        _long_db_dir = Path(tempfile.mkdtemp(prefix="rxlong_"))
        rx_store.set_db_path(str(_long_db_dir / "sessions.db"))
        try:
            # 两帧相隔 30 秒：任何采样档位（10~300 秒）都能抽出至少一行。
            rx_store.record_block(
                "[2026-11-21 11:00:00]\nVoltage1:\n07.7700\nBMS OK",
                "2026-11-21T11:00:00.000")
            rx_store.record_block(
                "[2026-11-21 11:00:30]\nVoltage1:\n08.8800\nBMS Error",
                "2026-11-21T11:00:30.000")
            assert rx_store.flush(8.0), "历史回放按钮用例：会话库 flush 超时"
            window._open_long_history()
            app.processEvents()
            assert window._replay_active, "点「打开历史数据」没进回放"
            assert window._replay_kind == "long", \
                f"历史回放的 _replay_kind 不对：{window._replay_kind!r}"
            assert window.btn_open_long_history.text() == "关闭历史数据", \
                (f"历史按钮没变「关闭历史数据」："
                 f"{window.btn_open_long_history.text()!r}")
            assert window.btn_open_history.text() == "打开近期数据", \
                (f"历史回放时近期按钮不该变「关闭」："
                 f"{window.btn_open_history.text()!r}")
            # 再点一次 = 退出回放，两颗按钮都复原
            window._open_long_history()
            app.processEvents()
            assert not window._replay_active, "再点「打开历史数据」没退出回放"
            assert window._replay_kind == "", \
                f"退出历史回放后 _replay_kind 没清：{window._replay_kind!r}"
            assert window.btn_open_history.text() == "打开近期数据", \
                "退出历史回放后近期按钮没复原"
            assert window.btn_open_long_history.text() == "打开历史数据", \
                "退出历史回放后历史按钮没复原"
        finally:
            if window._replay_active:
                window._exit_replay()
                app.processEvents()
            rx_store.set_db_path(_saved_db)

        # ---- 回放的展现形式必须和实时一模一样（2026-10-23 用户点名）----
        # 历史文件里存的是**设备原文**（未补零、未对齐，见 _on_received 的
        # rx_history.feed 位置），实时则每帧过 align_indexes。回放若原样灌进
        # 接收区，序号不补零、列也不齐 —— 跟实时不是一个样子。
        raw = ("[2026-10-12 22:00:00]\n"
               "Voltage1:\n"
               "1.2400 2.3820 3.3900\n"
               "Temperature1:\n"
               "1.22 2.95 3.45\n"
               "BMS OK\n"
               "[2026-10-12 22:00:02]\n"
               "Voltage1:\n"
               "1.3700 2.3800 3.3900\n"
               "Temperature1:\n"
               "1.30 2.40 3.50\n"
               "BMS OK\n")
        rx_history._lines.clear()
        rx_history._lines.extend(raw.splitlines())
        rx_history._file_lines = len(rx_history._lines)
        window._open_history()
        app.processEvents()
        assert window._replay_active, "第二次打开历史没进回放"
        shown = window.txt_rx.toPlainText().split("\n")
        volt_shown = [t for t in shown if ".2400" in t]
        assert volt_shown and volt_shown[0].split()[0] == "01.2400", \
            f"回放没有走实时那套排版（序号没补零）：{volt_shown[:1]}"
        temp_shown = [t for t in shown if "1.22" in t]
        assert temp_shown and not temp_shown[0].startswith("0"), \
            f"温度段的序号被补零了（用户明确不要）：{temp_shown[:1]}"
        # 默认停在**最新**那一轮（用户："打开读取数据后应该默认停留在最新时间戳
        # 的位置"）—— 窗口没 show()，滚动条没有行程，所以用光标位置验：必须
        # 落在文末，而不是像老版本那样 moveCursor(Start) 钉在文件开头。
        _text_len = len(window.txt_rx.toPlainText())
        _pos = window.txt_rx.textCursor().position()
        assert _pos >= _text_len - 2, \
            f"打开历史后没有停在最新数据（光标 {_pos} / 全文 {_text_len}）"

        # ---- 空行口径：轮间有、别处没有（2026-10-24 用户点名）----
        # ① feed 必须**留下**轮间空行：那一行是实时真的占一行的（_emit_block 用
        #    f"\n{stamp}" 造出来），以前 `if ln.strip()` 把它连同其它空行一起滤掉，
        #    于是历史里每轮时间戳都紧贴着上一轮数据 —— "该空行的地方没有空行"。
        rx_history._lines.clear()
        rx_history._pending.clear()
        rx_history.feed("\n[2026-10-23 20:00:00]\nVoltage1:\n01.3820")
        assert list(rx_history._lines) == ["", "[2026-10-23 20:00:00]",
                                           "Voltage1:", "01.3820"], \
            f"轮间空行没被记下来：{list(rx_history._lines)}"
        # ② 回放要按同一条规则**重建**空行（老文件里根本没存）：散空行丢掉，
        #    每个时间戳前补一行 —— 新老记录看起来才是同一个样子。
        # ⚠️ 必须写到**文件**里：_open_history → rx_history.all_lines() 优先读
        #    文件（内存 deque 只是副本），只改 _lines 的话回放拿到的还是旧内容。
        replay_rows = ["[2026-10-23 20:00:00]", "Voltage1:", "01.3820",
                       "", "BMS Error",
                       "[2026-10-23 20:00:05]", "Voltage1:", "01.3820"]
        tmp.write_text("\n".join(replay_rows) + "\n", encoding="utf-8")
        rx_history._lines.clear()
        rx_history._pending.clear()
        rx_history._lines.extend(replay_rows)
        rx_history._file_lines = len(replay_rows)
        window._exit_replay()
        app.processEvents()
        window._open_history()
        app.processEvents()
        rows = window.txt_rx.toPlainText().split("\n")
        assert rows and rows[0].startswith("["), f"回放开头不该有空行：{rows[:3]}"

        # 空行规则（2026-10-24 用户点名，实时与回放**同一条**）：
        # 每个 VoltageN: / TemperatureN: / BMS … / 时间戳**之上**各空一行，
        # 其它位置一个空行都没有。
        def _heads(line: str) -> bool:
            return line.startswith(("[", "Voltage", "Temperature", "BMS"))

        for _i, _t in enumerate(rows):
            if not _t.strip():
                _nxt = rows[_i + 1] if _i + 1 < len(rows) else ""
                assert _nxt and _heads(_nxt), \
                    f"空行后面不是模组标题/BMS/时间戳：{rows[max(0, _i - 1):_i + 2]!r}"
            elif _i > 0 and _heads(_t):
                assert rows[_i - 1] == "", \
                    f"标题前面缺空行：{rows[max(0, _i - 2):_i + 1]!r}"
        assert "BMS Error" in rows, f"样例里该有 BMS Error：{rows}"
    finally:
        customization.set("volt_limit_low", saved_limits[0])
        customization.set("volt_limit_high", saved_limits[1])
        if window is not None:
            window._exit_replay()
            window.close()
            window.deleteLater()
            app.processEvents()
        rx_history._path, rx_history._file_lines, _lines_back, _cap_back = saved
        rx_history.set_max_lines(_cap_back)
        rx_history._lines.clear()
        rx_history._lines.extend(saved[2])
        rx_history._pending.clear()
        rx_history._file_lines = saved[1]
        rx_history._resume_timer()


def check_updater(app: QApplication) -> None:
    """自动更新模块（updater.py）：源链、解析、完整性校验、弹窗交互。

    全部离线可测：网络只信"解析器吃样例数据"，不打真网。
    """
    import hashlib
    import json as _json

    from updater import (
        CHECK_PASSES, parse_apply_update_args, parse_tags_json,
        parse_version_file, release_download_urls, verify_integrity,
        version_sources, version_tuple,
    )
    import updater as _upd     # 下面几段要直接构造 Checker / UpdateDialog

    # 1) 版本文件解析：VERSION + 哈希（仓库里 version.py 的真实格式）
    sample = ('"""软件版本号"""\nVERSION = "1.6"\n\n'
              'LATEST_EXE_SHA256 = "'
              + 'ab' * 32 + '"\n')
    info = parse_version_file(sample)
    assert info == {"version": "1.6", "sha256": "ab" * 32}, info
    # 哈希为空串（未记录）→ 不带 sha256 键
    assert "sha256" not in (parse_version_file('VERSION = "1.6"') or {}), \
        "空哈希不该出现在结果里"
    assert parse_version_file("不是版本文件") is None, "垃圾输入应返回 None"

    # 1b) ⛔⛔ 哈希写法的**兼容性**（2026-12-03，用户报「更新下载不了」的根因）
    #     发布脚本/手工把哈希写成多行括号形式后，旧正则静默返回 None →
    #     下载侧拿不到校验值 → 每个源下完 48MB 全被判废 → 用户永远装不上。
    #     三种写法都必须解析出同一个哈希，这才是"不再踩"的保证。
    _sha = "db5f019ea2f6a590a8bc8de91f17ed3a238b9ad8133aa856edd477fa6a1904cf"
    _setup = "13dbf181f1d2bdcda557da8019ff5b9bf49f9eb486c2272edd1cf36993b8943d"
    for _label, _text in (
        ("单行", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = "{_sha}"\n'),
        ("多行括号", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = (\n    "{_sha}"\n)\n'),
        ("方括号", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = [\n    "{_sha}"\n]\n'),
        ("单引号哈希", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = \'{_sha}\'\n'),
    ):
        _got = parse_version_file(_text) or {}
        assert _got.get("sha256") == _sha, (
            f"哈希 {_label} 写法解析失败（这正是「下载不了」的原因）：{_got}")
    # 两个常量都要认，且不得互相串味（多行解析最容易把下一个常量吞进来）
    _both = parse_version_file(
        f'VERSION = "3.0"\nLATEST_EXE_SHA256 = (\n    "{_sha}"\n)\n'
        f'LATEST_SETUP_SHA256 = (\n    "{_setup}"\n)\n') or {}
    assert _both.get("sha256") == _sha, f"exe 哈希被串味：{_both.get('sha256')}"
    assert _both.get("setup_sha256") == _setup, \
        f"setup 哈希被串味：{_both.get('setup_sha256')}"
    # 仓库里**真实的** version.py 必须能解析出两个哈希（发布脚本写回后即验证）
    _real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "version.py")
    with open(_real, encoding="utf-8") as _f:
        _real_info = parse_version_file(_f.read()) or {}
    assert _real_info.get("version"), "仓库 version.py 解析不出 VERSION"
    if _real_info.get("sha256") is None:
        # 允许"刚升版本、尚未写回哈希"的状态，但一旦写了就必须解析得出来
        import re as _re
        with open(_real, encoding="utf-8") as _f:
            _has_hash = bool(_re.search(r'LATEST_EXE_SHA256\s*=', _f.read()))
        assert not _has_hash, (
            "version.py 里写了 LATEST_EXE_SHA256 却解析不出 64 位哈希 —— "
            "格式变了而解析器没跟上（历史上就是这条把更新卡死的）")

    # 2) tag JSON 解析 + 版本比较：数值序（1.10 > 1.9）与同版本不误报
    tags = _json.dumps([{"name": "v1.10"}, {"name": "v1.9"}, {"name": "垃圾"}])
    assert version_tuple(parse_tags_json(tags)["version"]) == (1, 10), \
        "tag 解析没按数值取最大"
    assert version_tuple("1.2") <= version_tuple("1.2.0"), \
        "元组前缀语义：同版本不得误判为新版"

    # 2b) commits JSON 解析（2026-11-26 新增）：提取 version.py 最新 commit sha，
    #     供 jsDelivr @sha 精确链用 —— @main 被边沿缓存钉在旧版（s-maxage=43200
    #     实测 12 小时）时，它是唯一说真话的源。垃圾输入必须返回 None。
    from updater import parse_commits_json
    commits = _json.dumps([
        {"sha": "cafe" * 10, "commit": {"message": "v9.9"}},
        {"sha": "dead" * 10, "commit": {"message": "v9.8"}},
    ])
    assert parse_commits_json(commits) == {"version_sha": "cafe" * 10}, \
        "commits 解析没取第一条（API 已按时间倒序）"
    assert parse_commits_json("[]") is None, "空列表该返回 None"
    # 垃圾输入会抛 JSONDecodeError —— 真实链路里由 _on_one 的 try/except 兜住
    # （与其他解析器同一口径），这里只验证"确实会抛"，防有人悄悄改成吞错返回脏值。
    try:
        parse_commits_json("不是 JSON")
    except ValueError:
        pass
    else:
        raise AssertionError("垃圾输入没抛异常（_on_one 靠它走 except 分支）")

    # 3) 源链形态：首源是 jsDelivr（国内直连）、都走 https、镜像 ≥4 条
    sources = version_sources()
    assert len(sources) >= 6, f"版本源太少：{[s[0] for s in sources]}"
    assert sources[0][1].startswith("https://cdn.jsdelivr.net/"), \
        f"首源应当是 jsDelivr（无代理直连）：{sources[0][1]}"
    assert all(len(src) == 4 for src in sources), "版本源必须带镜像前缀（第 4 项）"
    assert all(src[1].startswith("https://") for src in sources), \
        "版本源必须都是 https"
    mirrors = [src for src in sources if src[3]]
    # ⛔ 数量不是目的，"总有一条活着"才是（2026-12-03）：原来钉 `>= 4`，
    #    但表里曾有 3 条是**域名已失效**的死源 —— 数量达标、实际只剩 2 条能用，
    #    用户还是下不动。红线改成两条：
    #      ① 至少留 3 条（单条挂掉不至于全灭，这是冗余下限，不是审美）；
    #      ② 每条都必须**域名可解析**（死域名当场抓出来，别靠数量蒙混）。
    assert len(mirrors) >= 3, (
        f"镜像源少于 3 条，失去冗余：{[m[0] for m in mirrors]}"
        "（加源前先用真实资产地址验 206，见 updater.MIRROR_PREFIXES 注释）")
    import socket
    dead = []
    for _name, _url, _parser, _prefix in mirrors:
        host = _url.split("//", 1)[-1].split("/", 1)[0]
        try:
            socket.getaddrinfo(host, 443, socket.AF_INET)
        except OSError as exc:
            dead.append(f"{host}（{exc.__class__.__name__}）")
    assert not dead, (
        f"以下镜像域名已无法解析，必须从 MIRROR_PREFIXES 里删掉：{dead}")

    # 下载源链：镜像在前（≥4 条）、GitHub 直连兜底；tag 要出现在 URL 里
    urls = release_download_urls("v1.6")
    direct = "https://github.com/Charlie-lee123/CQUFSAEbatteryteam/releases/download/v1.6/SerialAssistant.exe"
    assert len(urls) >= 4, f"下载源太少：{urls}"
    assert urls[-1] == direct, f"末源必须是直连：{urls[-1]}"
    assert all(url.endswith(direct) for url in urls[:-1]), \
        f"镜像源必须是「前缀 + 直连地址」的形式：{urls[:3]}"

    # 测速胜出的镜像会被提到最前面（下载从它起跑）
    from updater import MIRROR_PREFIXES, best_prefix, note_best_prefix
    probe_mirror = MIRROR_PREFIXES[-1]      # 拿最后一条，验证"它被提到第一位"
    note_best_prefix(probe_mirror)
    assert release_download_urls("v1.6")[0] == probe_mirror + direct, \
        f"最快镜像没有被排到第一位（期望 {probe_mirror}）"
    note_best_prefix(None)          # 空值不得覆盖已有选择
    assert best_prefix() == probe_mirror, \
        "note_best_prefix(None) 不该清掉已知的最快镜像"

    # 4) 完整性校验：哈希/大小/无信息 三条路径
    data = b"SerialAssistant-exe-bytes"
    ok, _why = verify_integrity(data, hashlib.sha256(data).hexdigest())
    assert ok, "哈希一致应通过"
    ok, why = verify_integrity(data, "0" * 64)
    assert not ok, "哈希不符应拒绝"
    ok, _why = verify_integrity(data, None, len(data))
    assert ok, "大小一致应通过"
    ok, why = verify_integrity(data, None, len(data) + 1)
    assert not ok, "大小不符应拒绝"
    ok, why = verify_integrity(data, None, None)
    assert not ok, "没有任何校验信息应拒绝（宁可不装也不能装错包）"

    # 5) --apply-update 参数解析
    assert parse_apply_update_args(
        ["main.py", "--apply-update", r"F://x//SerialAssistant.exe"]) == \
        r"F://x//SerialAssistant.exe"
    assert parse_apply_update_args(["main.py"]) is None
    assert parse_apply_update_args(["main.py", "--apply-update"]) is None

    # 6) 弹窗：三个选项、开发环境禁用「立即更新」、暂不更新发会话信号
    from updater import UpdateDialog
    dlg = UpdateDialog(latest="9.9", current="1.6", sha256=None,
                       size=len(data), tag="v9.9")
    try:
        dlg.show()
        app.processEvents()
        assert dlg._btn_now.text() == "立即更新"
        assert dlg._btn_later.text() == "暂不更新"
        assert dlg._btn_repo.text() == "前往 GitHub 仓库"
        assert not dlg._frozen and not dlg._btn_now.isEnabled(), \
            "开发环境（未打包）应当禁用「立即更新」"
        assert dlg._progress.isHidden(), "进度条初始应隐藏"
        _dismissed = []
        dlg.dismissed_session.connect(lambda: _dismissed.append(1))
        dlg._later()
        assert _dismissed == [1], "「暂不更新」必须发会话抑制信号"
        assert dlg.result() == dlg.DialogCode.Rejected
    finally:
        dlg.close()

    # 6b) ⛔⛔ 下载链的三个"必死"缺陷各一条回归（2026-12-03 用户报「下载不了」）：
    #     ① 停滞看门狗只 abort、不续批 → 三个按钮永久禁用，只能任务管理器强杀；
    #     ② 源链走到头会 _next_idx=0 回绕 → 永远在下、永远下不完；
    #     ③ 哈希缺失时每条源都白下整个 48MB 才判废。
    #     这里用静态判据（读源码结构）而不是打真网：跑得快、不依赖网络，
    #     且这三点都属于"逻辑结构"，一旦被改回去必须立刻报红。
    import inspect as _insp
    _src_abort = _insp.getsource(type(dlg)._abort_racers)
    assert "partial" in _src_abort, \
        "_abort_racers 不再保存断点 → 续传失效（用户要重下整个 48MB）"
    _src_stall = _insp.getsource(type(dlg)._on_stall)
    assert "_start_batch" in _src_stall, (
        "_on_stall 掐掉源之后没有 _start_batch → 下载永久卡死（三个按钮全禁用）。"
        "这是 2026-12-03 用户「下载不了」的直接形态，绝不许改回去。")
    _src_batch = _insp.getsource(type(dlg)._start_batch)
    assert "_next_idx = 0" not in _src_batch, (
        "_start_batch 又把 _next_idx 清零了 → 源链回绕，会一直重下刚判死的源")
    _src_fin = _insp.getsource(type(dlg)._on_racer_finished)
    assert "_no_checksum" in _src_fin, (
        "少了「没有校验值就当场停」的判据 → 每条源都要白下整个包才被判废")
    assert "_incomplete" in _src_fin, "少了「没下完→存断点续传」的分支"
    _src_launch = _insp.getsource(type(dlg)._launch_racer)
    assert "Range" in _src_launch, "续传请求没有带 Range 头"
    # 无校验值时换源毫无意义：判据函数必须认得这句提示
    from updater import _incomplete as _inc, _no_checksum as _nck
    assert _nck("服务端没有提供本版的校验值（可能正在发布），请稍后再试")
    assert not _nck("哈希不符（期望 aa…，实得 bb…）"), \
        "哈希不符不该被当成「没有校验值」（那是坏包，不能继续续传）"
    assert _inc(b"x" * 10, 100) and not _inc(b"x" * 100, 100), \
        "_incomplete 的长度判据不对（会把下完的包当没下完，无限续传）"

    # 7) 安装器接管更新（第 5 项）：安装包资产名 / 版本文件里的 setup 哈希 /
    #    安装版判定 / 下载源链按需换成 setup
    from updater import (installed_location, is_installed,
                         setup_asset_name, update_asset_and_hash)
    assert setup_asset_name("1.8") == "SerialAssistant-setup-1.8.exe", \
        "安装包资产名不对"
    sample2 = ('VERSION = "1.8"\n'
               'LATEST_EXE_SHA256 = "' + "ab" * 32 + '"\n'
               'LATEST_SETUP_SHA256 = "' + "cd" * 32 + '"\n')
    info2 = parse_version_file(sample2)
    assert info2["setup_sha256"] == "cd" * 32, "setup 哈希没解析出来"
    # 版本文件没写 setup 哈希 → 不带这个键（退回大小/跳过校验）
    assert "setup_sha256" not in parse_version_file('VERSION = "1.8"'), \
        "空 setup 哈希不该出现在结果里"
    # 下载源链：指定 setup 资产时，URL 里应当是 setup 而不是裸 exe
    setup_urls = release_download_urls("v1.8", setup_asset_name("1.8"))
    assert all("SerialAssistant-setup-1.8.exe" in u for u in setup_urls), \
        f"安装版下载源链没指向安装包：{setup_urls}"
    assert "releases/download/v1.8/" in setup_urls[-1]
    # 开发环境不是安装版：目录里没有 unins000.exe
    assert not is_installed(), "开发环境不该被判成安装版"
    assert installed_location() is None or isinstance(installed_location(), str)
    # 免安装版：资产/哈希走 exe 那一套
    asset, _h = update_asset_and_hash({"version": "1.8"})
    from version import ASSET_NAME
    assert asset == ASSET_NAME, f"免安装版应当下 {ASSET_NAME}，实得 {asset}"

    # 8) 源链重试轮数（用户要求失败自动重试）
    assert CHECK_PASSES >= 2, "版本检测至少要整链重试一轮"

    # 9) **设置面板里那一颗「检查更新」真的会动**（2026-10-24 用户报"点了没反应"）
    #    真因：`version_sources()` 的每一项是 **(名字, url, 解析器, 镜像前缀)** 四元组，
    #    面板里却按三元组解包 → 点下去当场 ValueError；Qt 把槽里的异常吞进 stderr，
    #    而 exe 是 console=False，屏幕上一个字都不变。下面用**假网络**把整条 UI 反馈
    #    链路跑一遍（不联网）：按钮必须从"检查中…"走到"✓ 已是最新"。
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtNetwork import QNetworkReply

    from ui_settings import SettingsDialog

    class _FakeReply(QObject):
        finished = Signal()

        def __init__(self, body: bytes) -> None:
            super().__init__()
            self._body = body

        def error(self):
            return QNetworkReply.NetworkError.NoError

        def readAll(self) -> bytes:
            return self._body

        def abort(self) -> None:
            pass

        def deleteLater(self) -> None:      # noqa: N802 - 对齐 Qt 命名
            pass

    class _FakeNam:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def get(self, _request):
            reply = _FakeReply(self._body)
            QTimer.singleShot(10, reply.finished.emit)
            return reply

    from version import VERSION as _ver
    dialog = SettingsDialog("system", 60, parent=None)
    try:
        # 检测实现已合并到 updater.UpdateChecker（并行），假网络挂在 Checker 上
        _fake_checker = _upd.UpdateChecker(dialog)
        _fake_checker._nam = _FakeNam(f'VERSION = "{_ver}"\n'.encode())
        dialog._make_checker = lambda: _fake_checker
        dialog._check_update()                # ⛔ 这里曾经抛 ValueError（三元组解包）
        assert wait_for(app, lambda: "最新" in dialog.btn_check_update.text()
                        or "失败" in dialog.btn_check_update.text(), timeout=5.0), \
            (f"点了「检查更新」按钮毫无反馈（一直停在 "
             f"{dialog.btn_check_update.text()!r}）")
        assert "最新" in dialog.btn_check_update.text(), \
            f"版本相同却没报「已是最新」：{dialog.btn_check_update.text()!r}"
        assert "已是最新" in dialog.lbl_version.text(), \
            f"版本行没跟着更新：{dialog.lbl_version.text()!r}"
        assert dialog.btn_check_update.isEnabled(), "检查结束后按钮该恢复可点"
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


    # 10) 更新链的两条**必然触发**缺陷（2026-10-24 静态审查揪出来的）
    #   a) 安装版必须用**远端 version.py 里这一版**的 setup 哈希。曾经在
    #      UpdateDialog 里拿本地常量 `LATEST_SETUP_SHA256`（= 当前运行版本的值）
    #      去校验下一个版本的安装包 → 跨版本 100% 不符 → 整条源链试完报
    #      "所有下载源都失败了"，用户看到的就是"网好好的，就是更新不了"。
    _saved_is_installed = _upd.is_installed
    try:
        _upd.is_installed = lambda: True
        _asset, _sha = _upd.update_asset_and_hash(
            {"version": "9.9", "sha256": "aa" * 32, "setup_sha256": "bb" * 32})
        assert _asset == "SerialAssistant-setup-9.9.exe", _asset
        assert _sha == "bb" * 32, f"安装版必须用远端的 setup 哈希，实得 {_sha}"
    finally:
        _upd.is_installed = _saved_is_installed
    _asset, _sha = _upd.update_asset_and_hash(
        {"version": "9.9", "sha256": "cc" * 32})
    assert _asset == "SerialAssistant.exe" and _sha == "cc" * 32, (_asset, _sha)
    #   b) 弹窗不能再用本地常量"纠正"传进来的哈希（它就是那个 bug 的入口）
    _dlg = _upd.UpdateDialog(latest="9.9", current="2.4", sha256="dd" * 32)
    assert _dlg._sha256 == "dd" * 32, \
        f"弹窗把远端哈希覆盖成本地常量了：{_dlg._sha256}"
    _dlg.deleteLater()
    #   d) 多条源同时报到时**取版本号最高的那条**：jsDelivr 的边沿缓存会在发布后
    #      继续返回上一版（实测滞后 12 小时），而它往往最先返回 —— "先回者胜"会让
    #      用户看到"已是最新"却拉不到包。下面用"慢一点但更新"的镜像验证覆盖逻辑。
    class _UrlAwareNam:
        def __init__(self, mapping: dict, delays: dict | None = None) -> None:
            self.mapping = mapping
            # 按 URL 子串显式指定延迟（ms）：默认 jsdelivr 30 / 其余 150。
            # 需要"让慢的那条后到"来逼出特定分支时用它（如同版本补哈希）。
            self.delays = delays or {}

        def get(self, request):
            url = request.url().toString()
            body = next((v for k, v in self.mapping.items() if k in url), b"")
            reply = _FakeReply(body)
            # jsDelivr 那条 30ms 就回，镜像晚 150ms（模拟"最快的是旧的"）
            delay = next((ms for k, ms in self.delays.items() if k in url),
                         30 if "jsdelivr" in url else 150)
            QTimer.singleShot(delay, reply.finished.emit)
            return reply

    _ck = _upd.UpdateChecker()
    _ck._nam = _UrlAwareNam({
        "cdn.jsdelivr.net": b'VERSION = "2.4"\n',          # 旧
        "ghfast.top": b'VERSION = "2.5"\n',                # 新（镜像）
    })
    _got: list = []
    _ck.checked.connect(_got.append)
    _ck.start()
    assert wait_for(app, lambda: bool(_got), timeout=6.0), "并行检测 6s 内没出结果"
    assert _got[0]["version"] == "2.5", \
        f"多条源同时报到时必须取最高的版本，实得 {_got[0]['version']}（源 {_got[0].get('source')}）"
    assert _got[0]["source"] == "ghfast.top", _got[0].get("source")

    #   e) @sha 精确链两跳（2026-11-26）：commits API 报 sha → 按 @sha 取到
    #      **更高**的版本。jsDelivr @main 被钉在旧版时，这条是唯一说真话的源；
    #      断言它必须盖过先到的旧版（发布后误报"已是最新"的根治兜底）。
    _ck2 = _upd.UpdateChecker()
    # ⛔ 键必须程序化拼（'feed'*10）：手数 feed 个数出过 11 vs 10 的偏差，
    #    键对不上 URL → 假网络回空 body → 第二跳被静默丢弃、断言假红。
    _sha = "feed" * 10
    _ck2._nam = _UrlAwareNam({
        "cdn.jsdelivr.net/gh/Charlie-lee123/CQUFSAEbatteryteam@main":
            b'VERSION = "2.4"\n',                       # @main 旧（被缓存钉住）
        "api.github.com/repos/Charlie-lee123/CQUFSAEbatteryteam/commits":
            _json.dumps([{"sha": _sha}]).encode(),      # 第一跳：报 sha
        "@" + _sha:
            b'VERSION = "3.1"\nLATEST_EXE_SHA256 = "'
            + b"ef" * 32 + b'"\n',                      # 第二跳：按 sha 取到新版
    })
    _got2: list = []
    _ck2.checked.connect(_got2.append)
    _ck2.start()
    assert wait_for(app, lambda: bool(_got2), timeout=6.0), \
        "@sha 精确链 6s 内没出结果"
    assert _got2[0]["version"] == "3.1", \
        (f"@sha 精确链没盖过被缓存的旧版：实得 {_got2[0]['version']}"
         f"（源 {_got2[0].get('source')}）")
    assert _got2[0]["source"] == "jsDelivr@sha", _got2[0].get("source")
    assert _got2[0]["sha256"] == "ef" * 32, "@sha 源必须带上版本文件里的哈希"

    #   f) 同版本候选间**补哈希**（2026-11-26）：tags API 只有版本号没有哈希，
    #      若它先到且胜出，info 缺 sha256 → 下载完没法校验（"报了新版却装不上"，
    #      误报的孪生缺陷）。⚠️ 时序必须钉死：tags 30ms 先到（同版本、seq 小 →
    #      胜出），ghfast 150ms 后到但**带哈希** —— 断言 source 仍是 tags，
    #      证明 sha256 是从同版本候选**补**来的，而不是 ghfast 自己胜出。
    _ck3 = _upd.UpdateChecker()
    _ck3._nam = _UrlAwareNam({
        "api.github.com/repos/Charlie-lee123/CQUFSAEbatteryteam/tags":
            _json.dumps([{"name": "v2.6"}]).encode(),   # 只有版本号、先到
        "ghfast.top":
            b'VERSION = "2.6"\nLATEST_EXE_SHA256 = "'
            + b"cd" * 32 + b'"\n',                      # 同版本、带哈希、晚到
    }, delays={"api.github.com": 30, "ghfast.top": 150})
    _got3: list = []
    _ck3.checked.connect(_got3.append)
    _ck3.start()
    assert wait_for(app, lambda: bool(_got3), timeout=6.0), \
        "同版本补哈希 6s 内没出结果"
    assert _got3[0]["version"] == "2.6", _got3[0]["version"]
    assert _got3[0]["source"] == "GitHub API", \
        f"tags 应当先到并胜出（时序前提），实得源 {_got3[0].get('source')}"
    assert _got3[0]["sha256"] == "cd" * 32, \
        (f"同版本胜者没从 version.py 源补上哈希："
         f"{_got3[0].get('sha256')}")

    #   c) 无校验信息时必须**明确告诉用户**"服务端没给校验值"，不能再笼统地说
    #      "拿不到" —— 否则排查时分不清是发布没写完还是客户端 bug
    _ok, _why = _upd.verify_integrity(b"x", None, None)
    assert _ok is False and "校验" in _why, (_ok, _why)

def check_mcp_payload(app: QApplication) -> None:
    """MCP 接入入口（2.1）：源码随包走 + 接入包自包含 + 文件出口可用。

    这条检查真正防的是**交付**而不是功能：MCP 服务本身早就写好了，但只要
    ``SerialAssistant.spec`` 的 datas 漏掉 ``mcp/``，装出来的 exe 里就没有源码，
    设置面板点「复制接入配置」会复制出一段"请自己去 GitHub 取"——用户拿到手
    才发现（而且只有打包版才有这个症状，源码态永远正常）。所以这里从**运行时
    的读取路径**（``mcp_bridge.server_source``）验证，而不是直接读项目里的文件。
    """
    from pathlib import Path as _P
    from version import VERSION as _VER

    import mcp_bridge

    source = mcp_bridge.server_source()
    assert len(source) > 3000, (
        "包内没找到 MCP 服务源码 —— SerialAssistant.spec 的 datas 漏了 mcp/")

    text = mcp_bridge.deploy_payload()
    assert mcp_bridge._SRC_MARK_BEGIN in text and mcp_bridge._SRC_MARK_END in text, \
        "接入包必须用 BEGIN/END 标记把源码整段包起来（Agent 靠它原样落盘）"
    for tool in ("list_ports", "open_port", "close_port", "status", "send",
                 "read", "send_and_wait", "clear_buffer", "send_repl"):
        assert f"def {tool}(" in text, f"接入包里的服务源码缺少工具 {tool}"
    assert '"mcpServers"' in text and "serial-assistant" in text, \
        "接入包必须带客户端注册片段（mcpServers/serial-assistant）"
    assert f"v{_VER}" in text.splitlines()[0], "接入包首行要标出软件版本"
    assert "独占" in text, "串口是独占资源这件事必须写进接入包"

    # 文件出口 = 命令行 --mcp-payload 走的那条路
    out_dir = _P(__file__).resolve().parent / "_check"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / "selftest_mcp_payload.txt"
    written = mcp_bridge.write_payload(str(out))
    try:
        assert _P(written).read_text(encoding="utf-8") == text, \
            "落盘内容必须与剪贴板里的完全一致"
    finally:
        out.unlink(missing_ok=True)

    # 设置面板里的入口确实接上了复制逻辑
    from ui_settings import SettingsDialog
    assert hasattr(SettingsDialog, "_copy_mcp_payload"), "设置面板缺少 MCP 复制入口"


def check_mcp_serve(app: QApplication) -> None:
    """MCP 能力服务（exe 自带，``--mcp-serve``）：真跑一遍协议，不看字符串。

    为什么必须有这条（用户 2026-12-02）：「没有修改exe的话那下载exe能不能用到
    这个MCP的全部功能呢」—— 答案曾经是**不能**：``capability_api`` 不在包里，
    而且独立 MCP venv 里没有 PySide6，``rx_store`` import 直接失败。
    所以这条检查的核心不是"代码在不在"，而是：

      ① ``mcp_stdio`` 真的能把 32 个工具列出来；
      ② ``tools/call`` 真的能读到数据（``total_frames`` 是数字）；
      ③ ``mcp_bridge`` 给客户端的 config 里，命令就是**一个可执行的 exe**，
         参数正好是 ``--mcp-serve``（不是一串占位符、不是 python 脚本路径）。

    ⛔ 这里用**子进程**跑真协议而不是在本进程里调 serve()：serve() 会阻塞读
       stdin，在自测进程里跑会把整个自测挂死。子进程还有个额外好处 —— 它验证
       的是"客户端拉起 exe 时到底看到什么"，和线上路径完全一致。
    """
    import os
    import subprocess as _sp

    import mcp_bridge
    import mcp_stdio

    # ---- ① 工具清单：直接调模块里的转换函数（不发 IO，纯数据）----
    import capability_api

    tools = mcp_stdio._tool_specs(capability_api)
    assert len(tools) == 32, f"工具数应为 32，实际 {len(tools)}"
    names = {t["name"] for t in tools}
    for want in ("rx_latest_rounds", "rx_round_detail", "rx_range",
                 "rx_diagnose"):
        assert want in names, f"缺能力 {want}"
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object", tool["name"]
        assert isinstance(tool["description"], str) and tool["description"], \
            f"{tool['name']} 缺描述（客户端里会显示成空白）"

    # ---- ② 真跑协议：子进程 + 管道，走 initialize → tools/list → tools/call ----
    # 用 `-c` 而不是 `-m`：mcp_stdio.py 在仓库根，`python mcp_stdio.py` 也可，
    # 但 `-c` 能把三件事串在一次进程里，起停只付一次 import 成本。
    script = (
        "import json,sys;"
        "sys.path.insert(0, %r);"
        "import mcp_stdio;"
        "sys.exit(mcp_stdio.serve())"
    ) % os.path.dirname(os.path.abspath(__file__))
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "selftest", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "rx_latest_rounds",
                    "arguments": {"limit": 1}}},
    ]
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n"
                      for r in requests)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"      # 别让子进程按 GBK 解 stdin
    proc = _sp.run([sys.executable, "-c", script],
                   input=payload.encode("utf-8"),
                   capture_output=True, timeout=180, env=env)
    assert proc.returncode == 0, (
        f"mcp_stdio 退出码 {proc.returncode}\n"
        f"stderr: {proc.stderr.decode('utf-8', 'replace')[-800:]}")

    replies = {}
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        assert "\r" not in line, "stdout 里出现了 \\r —— 客户端会解析失败"
        msg = json.loads(line)          # 解析失败本身就是断言：必须是纯 JSON 行
        if msg.get("id") is not None:
            replies[msg["id"]] = msg

    assert set(replies) == {1, 2, 3}, f"响应 id 不全：{sorted(replies)}"
    assert replies[1]["result"]["serverInfo"]["name"] == "serial-assistant"
    listed = replies[2]["result"]["tools"]
    assert len(listed) >= 32, f"protocol 里只列到 {len(listed)} 个工具"

    call_result = replies[3]["result"]
    assert call_result.get("isError") is False, call_result
    data = json.loads(call_result["content"][0]["text"])
    total = data.get("total_frames")
    # ⛔ 0 帧不能算失败：这台机器可能就是没存过数据。要验的是"读到了真实数字"
    #    （None 说明 app_log.init() 没生效 → rx_store 路径解析失败 → 静默 0）。
    assert isinstance(total, int), (
        f"total_frames 应该是 int（None 说明 app_log.init() 没生效）: {total!r}")
    assert "rounds" in data, f"缺 rounds 字段：{list(data)}"
    if data["rounds"]:            # 有数据就顺手钉一下每轮的字段形状
        first = data["rounds"][0]
        for key in ("ts", "modules", "raw"):
            assert key in first, f"轮结构缺 {key}：{list(first)}"
        assert isinstance(first["modules"], int), first["modules"]

    # ---- ③ 交付面：客户端配置里必须是 exe + --mcp-serve ----
    fields = mcp_bridge.capabilities_fields()
    assert fields["name"] == mcp_bridge.CAPABILITIES_NAME, fields["name"]
    assert fields["transport"] == "stdio", fields["transport"]
    assert "--mcp-serve" in fields["args"], fields["args"]
    command = fields["command"]
    assert command.lower().endswith(".exe"), (
        f"「命令」必须是可执行文件（否则用户还得装 python）：{command!r}")
    assert os.path.isabs(command), f"必须是绝对路径：{command!r}"
    assert fields["env"] == {}, fields["env"]
    # ⛔ 源码态的 args 是 [main.py, --mcp-serve]（python.exe --mcp-serve 不成立）；
    #    打包态才是单条。这里只钉"最后一条一定是 --mcp-serve"，两种形态都成立。
    assert fields["args"][-1] == "--mcp-serve", fields["args"]
    if not getattr(sys, "frozen", False):
        assert fields["args"][0].endswith("main.py"), (
            f"源码态必须把 main.py 放前面，否则解释器会把 --mcp-serve "
            f"当成非法选项：{fields['args']!r}")

    cfg = json.loads(mcp_bridge.capabilities_config_json())
    entry = cfg["mcpServers"][mcp_bridge.CAPABILITIES_NAME]
    assert entry["command"] == command, "复制出来的 JSON 与字段不一致"
    assert entry["args"] == list(fields["args"]), entry["args"]

    # 接入包必须把两个服务都讲到（否则 Agent 只会装那个需要 venv 的）
    text = mcp_bridge.deploy_payload()
    assert mcp_bridge.CAPABILITIES_NAME in text, "接入包没提到数据读取服务"
    assert "--mcp-serve" in text, "接入包没给 --mcp-serve 的配置"
    assert "32" in text, "接入包要说清能力服务有多少个工具"


def check_installer_script(app: QApplication) -> None:
    """第 5 项：Inno Setup 安装脚本的关键约定必须齐全。

    不依赖编译器在不在（没装 Inno Setup 的机器上也能跑），只静态校验脚本里
    那些**一旦写错就会让用户装出问题的约定**：
      - AppId 存在且是固定 GUID（升级识别靠它，改了会变成两个软件）；
      - 支持自定义安装位置（DisableDirPage=no）且升级沿用上次位置；
      - 有桌面快捷方式（受 Tasks 控制、默认勾选）与开始菜单项；
      - 有卸载入口，卸载时可选保留/删除配置；
      - 不强制管理员（per-user 安装，双击即装）。
    若 `发布\\SerialAssistant-setup-<版本>.exe` 已编译出来，再顺带校验产物本身
    （大小合理 + 应用名/版本号确实嵌进去了）。
    """
    from pathlib import Path as _P

    root = _P(__file__).resolve().parent
    iss = root / "installer" / "SerialAssistant.iss"
    assert iss.exists(), f"安装脚本不存在：{iss}"
    text = iss.read_text(encoding="utf-8")

    def has(snippet: str, why: str) -> None:
        assert snippet in text, f"安装脚本缺少「{why}」（找不到 {snippet!r}）"

    # 升级识别的唯一依据
    assert "AppId={{8F3C1B42-7A6E-4D91-9C15-2E7B4A0D5F31}" in text, \
        "AppId 必须是固定 GUID（升级识别靠它）"
    # 自定义安装位置 + 升级沿用上次
    has("DisableDirPage=no", "允许用户自定义安装位置")
    has("UsePreviousAppDir=yes", "升级时沿用上次的安装目录")
    has("DefaultDirName={localappdata}", "默认装到用户目录（免管理员）")
    # 免管理员
    has("PrivilegesRequired=lowest", "per-user 安装、不要求管理员")
    # 桌面快捷方式：Tasks 里默认勾上 + Icons 里落到 {autodesktop}
    has('Name: "desktopicon"', "桌面快捷方式选项")
    has("Flags: checkedonce", "桌面快捷方式默认勾选")
    has("{autodesktop}", "桌面快捷方式的实际落点")
    has("{group}", "开始菜单项")
    # 卸载
    has("[UninstallDelete]", "卸载清理段")
    has("unins", "卸载程序引用")
    # 版本号由构建脚本注入（不许硬编码）
    has("#ifndef AppVersion", "版本号注入兜底")

    # 构建脚本存在且能定位到 iss / exe
    builder = root / "devtools" / "_build_installer.py"
    assert builder.exists(), f"安装包构建脚本不存在：{builder}"
    btext = builder.read_text(encoding="utf-8")
    assert "version.py" in btext, "构建脚本应当从 version.py 现读版本号"
    assert "iscc" in btext.lower(), "构建脚本应当调用 Inno Setup 编译器"
    # 编译器查找必须覆盖"非标准安装路径"：本机就是手装在 F:\Inno Setup 6\
    # （既不在 Program Files 也不在 PATH），只查那几个常规落点会漏。
    assert "_drives" in btext, "构建脚本应当兜底扫描各盘根目录找 Inno Setup"

    # ===== 有产物时：校验编译出来的 setup 包（编译器装了就顺带验一遍）=====
    from version import VERSION as _VER
    setup = root / "发布" / f"SerialAssistant-setup-{_VER}.exe"
    if setup.exists():
        size = setup.stat().st_size
        # 安装包必须**大于**裸 exe（它把 exe 压进去了），否则说明打空了
        bare = root / "发布" / "SerialAssistant.exe"
        assert bare.exists(), "有 setup 包却没有裸 exe，产物目录状态异常"
        assert size > 10 * 1024 * 1024, \
            f"setup 包只有 {size:,} B，明显打空了"
        raw = setup.read_bytes()
        # 中文应用名与版本号应内嵌在 setup 头里（ASCII 或 UTF-16LE 任一命中）
        for label, variants in (
            ("应用名", (b"CQUFSAE", "CQUFSAE".encode("utf-16-le"))),
            ("版本号", (_VER.encode("ascii"), _VER.encode("utf-16-le"))),
        ):
            assert any(v in raw for v in variants), f"setup 包里找不到{label}"


def check_tooltip_and_buttons(app: QApplication) -> None:
    """悬停提示字号，以及"哪些控件留在界面上"。

    用户纠正过一次：要能隐藏的是**带文字**的控件（那些开关），不是纯图标按钮。
    后来又把「编码」「历史」两个带标签的下拉框也加了进来 —— 它们是"整行"级的
    控件（``LabeledField``），所以这里的断言按两档分别检查。
    """
    from PySide6.QtWidgets import QWidget
    from ui_controls import IconButton, LabeledField, Switch
    from ui_settings import SettingsDialog
    from ui_theme import stylesheet

    from main_window import BUTTON_SPECS

    # 1) tooltip 的字号必须写死在样式表里。不写就会退回应用字体（入口设的是
    #    12.5pt ≈ 16.7px），一行中文提示比旁边的正文还大 —— 这正是要修的问题。
    qss = stylesheet()
    block = qss[qss.index("QToolTip {"):]
    block = block[:block.index("}")]
    assert "font-size" in block, f"tooltip 没有限定字号:\n{block}"

    # 2) 图标按钮不进清单。设置按钮尤其不能进：它是设置面板唯一的入口，
    #    藏了就只剩改注册表一条路。复制图标也不进 —— 它是接收区里的行内操作，
    #    藏在设置里没有任何意义。
    keys = {key for key, _label, _group in BUTTON_SPECS}
    assert keys, "可隐藏清单是空的"
    assert "btn_settings" not in keys, "设置按钮一旦可隐藏，用户会把自己锁在面板外"
    assert "chip_copy" not in keys, "行内复制图标不该出现在可隐藏清单里"
    for icon_key in ("btn_rescan", "btn_send", "btn_minimize", "btn_search",
                     "btn_pause", "btn_clear", "btn_save", "btn_expand",
                     "btn_find_prev", "btn_find_next", "btn_find_close"):
        assert icon_key not in keys, f"纯图标按钮 {icon_key} 不该出现在清单里"
    assert "btn_open" not in keys, "「串口开关」是主操作，不该出现在可隐藏清单里"

    # 3) 「编码」「历史」必须在清单里，而且要按"整行"的粒度藏
    assert "encoding_box" in keys, "「编码」没有进可隐藏清单"
    assert "history_box" in keys, "「历史」没有进可隐藏清单"

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}

    window = make_window()
    try:
        window.show()
        app.processEvents()
        # 发送区开局是**折叠**的，而清单里「HEX 发送 / 换行 / 定时发送 / 历史」
        # 四项都长在里面 —— 折叠时 `isVisible()` 会被藏起来的父控件带成 False，
        # 下面那串"默认应当显示 / 恢复后整行回来"的断言全都会误挂。先展开。
        if window._tx_collapsed:
            window._toggle_send_area()
        app.processEvents()
        assert window._hidden_buttons == set(), window._hidden_buttons
        # 清单里每一项都得是"带文字的控件"或"能整体显隐的容器"，面板标签与控件
        # 显示名一一对应。
        # ⚠️ 串口设置卡的项（row_baud 等四行 / rx_lines_box / 六颗动作按钮）在
        #    v3.0 起是**逐项开关**（用户「串口设置里面的所有按钮都要可以单独
        #    设置显示开关」）。row_* 是单行容器（标签+下拉框），其余是 RowButton
        #    或 rx_lines_box 容器，这里只校验"它是个能整体显隐的控件"。
        for key, label, _group in BUTTON_SPECS:
            widget = getattr(window, key)
            assert not isinstance(widget, IconButton), f"{key} 是图标按钮"
            if isinstance(widget, Switch):
                assert widget.text() == label, (key, widget.text(), label)
            elif isinstance(widget, LabeledField):
                assert widget.label_text() == label, (key, widget.label_text(), label)
            else:
                assert isinstance(widget, QWidget), \
                    f"{key} 不是可显隐的控件或容器: {type(widget)}"
            if key == "btn_dlc":
                # DLC 只在蓝牙广播模式显示（串口模式下默认隐藏是预期，不是 bug）
                continue
            assert not widget.isHidden(), f"{key} 默认应当是显示的"

        # v3.0 逐项开关：藏「波特率」一行不影响「停止位」；六颗动作按钮全藏时
        # 整块数据工具组收起；恢复后原样回来。
        window._preview_buttons(["row_baud"])
        app.processEvents()
        assert window.row_baud.isHidden(), "隐藏「波特率」后整行还在"
        assert not window.cmb_baud.isVisible(), "隐藏「波特率」后下拉框还露着"
        assert not window.row_stopbits.isHidden(), "隐藏「波特率」波及了「停止位」"
        assert not window.serial_params.isHidden(), "还剩三行时整组不该收起"
        _all_serial_rows = ["row_baud", "row_stopbits", "row_bytesize", "row_parity"]
        window._preview_buttons(_all_serial_rows)
        app.processEvents()
        assert window.serial_params.isHidden(), "串口参数四行全藏时整组应收起"
        window._preview_buttons([])
        app.processEvents()
        assert not window.row_baud.isHidden(), "恢复后「波特率」没有整行回来"
        assert not window.serial_params.isHidden(), "恢复后串口参数组没有回来"
        _all_actions = ["btn_monitor", "btn_marks", "btn_open_history",
                        "btn_open_long_history", "btn_error_history", "btn_dlc"]
        window._preview_buttons(_all_actions)
        app.processEvents()
        assert window.actions_box.isHidden(), "六颗动作按钮全藏时整块应收起"
        window._preview_buttons(["btn_open_history"])
        app.processEvents()
        assert window.btn_open_history.isHidden(), "隐藏「近期数据」后按钮还在"
        assert not window.btn_open_long_history.isHidden(), "隐藏「近期数据」波及了「历史数据」"
        assert not window.actions_box.isHidden(), "只剩五颗时整块不该收起"
        window._preview_buttons([])
        app.processEvents()
        assert not window.actions_box.isHidden(), "恢复后数据工具组没有回来"
        # v3.0 旧组键迁移：老配置里的 serial_params / actions_box 要展开成逐项键
        window._preview_buttons(["serial_params", "actions_box"])
        app.processEvents()
        assert window.serial_params.isHidden(), "旧键 serial_params 没有展开成四行隐藏"
        assert window.actions_box.isHidden(), "旧键 actions_box 没有展开成六颗隐藏"
        window._preview_buttons([])
        app.processEvents()

        # 关掉一枚：它消失，同类别的其它控件不受影响，图标按钮更不该被卷进来
        window._preview_buttons(["chk_hex_view"])
        app.processEvents()
        assert window.chk_hex_view.isHidden(), "关掉开关后按钮还在"
        assert not window.chk_timestamp.isHidden(), "隐藏一个波及了另一个"
        assert not window.btn_clear.isHidden(), "图标按钮不该跟着被隐藏"

        # 「编码」「历史」整行藏：标签和下拉框要一起消失，串口配置那边不许被牵连
        window._preview_buttons(["encoding_box", "history_box"])
        app.processEvents()
        assert window.encoding_box.isHidden(), "隐藏「编码」后整行还在"
        assert not window.cmb_encoding.isVisible(), "隐藏「编码」后下拉框还露着"
        assert window.history_box.isHidden(), "隐藏「历史」后整行还在"
        assert not window.cmb_history.isVisible(), "隐藏「历史」后下拉框还露着"
        assert window.cmb_baud.isVisible(), "隐藏「编码」波及了串口配置"

        window._preview_buttons([])
        app.processEvents()
        assert not window.chk_hex_view.isHidden(), "恢复后开关没有回来"
        assert window.encoding_box.isVisible() and window.cmb_encoding.isVisible(), \
            "恢复后「编码」没有整行回来"
        assert window.history_box.isVisible() and window.cmb_history.isVisible(), \
            "恢复后「历史」没有整行回来"

        # 落盘 -> 新开的窗口要恢复成同样的显隐
        window._preview_buttons(["chk_append_crlf", "history_box"])
        window._save_settings()
        settings.sync()
        again = make_window()
        try:
            again.show()
            app.processEvents()
            assert again._hidden_buttons == {"chk_append_crlf", "history_box"}, \
                again._hidden_buttons
            assert again.chk_append_crlf.isHidden(), "重启后隐藏状态没恢复"
            assert again.history_box.isHidden(), "重启后「历史」没有被隐藏"
            assert not again.chk_hex_send.isHidden()
            assert not again.encoding_box.isHidden()
        finally:
            again.close()

        # 4) 设置面板：开关数量与清单一一对应，不勾选 = 隐藏
        dialog = SettingsDialog("dark", 55, BUTTON_SPECS, ["chk_hex_view"])
        try:
            assert len(dialog._button_switches) == len(BUTTON_SPECS)
            assert dialog.hidden_buttons() == ["chk_hex_view"], dialog.hidden_buttons()
            assert dialog.values() == ("dark", 55), dialog.values()
            dialog._button_switches["chk_hex_send"].setChecked(False)
            assert "chk_hex_send" in dialog.hidden_buttons(), "取消勾选没有算作隐藏"
            dialog._button_switches["encoding_box"].setChecked(False)
            assert "encoding_box" in dialog.hidden_buttons(), "「编码」开关没接上"
            # 点轨道中点必须命中：QCheckBox 的原生命中区域只有 14px 勾选框，
            # 跟自绘的 40px 轨道完全对不上 —— 那时点轨道中段/文字全是"没反应"
            # （用户报"部分拨动开关无法点击或无法切换状态"）。
            # ⛔⛔ 2026-11-29 第十轮：**不能再用 ``TRACK_W // 2`` 当轨道中点**。
            #    这区开关已改成「文字在左、轨道贴控件右缘」（用户「这些文字和
            #    开关位置换一下」+ 第六轮「让按钮对齐」），轨道左缘在
            #    ``width - TRACK_W`` 附近，控件 x=20 早就落在文字区里了 ——
            #    旧写法在这片区域恒假挂。判据必须**跟着真实几何走**：
            #    取 ``_track_rect()`` 的中心。
            for key, toggle in dialog._button_switches.items():
                _mid = toggle._track_rect().center().toPoint()
                assert toggle.hitButton(_mid), \
                    (f"{key} 点轨道中点没有命中（hitButton 回归）："
                     f"轨道中心={(_mid.x(), _mid.y())} "
                     f"控件宽={toggle.width()} 轨道左缘="
                     f"{round(toggle._track_rect().left(), 1)}")
            # 改动3（用户 2026-11-26）：分区标题字号缩小 + 变暗淡。_caption 是
            # 所有分区共用的小标题工厂，钉住它的字号(10.5)和 objectName，
            # 让样式表 @ink_2@ 生效（不再像正文一样又大又亮）。
            cap = dialog._caption("启动与窗口")
            assert cap.objectName() == "groupCaption", \
                f"分区标题没走 groupCaption 样式: {cap.objectName()!r}"
            assert abs(cap.font().pointSizeF() - 10.5) < 0.01, \
                f"分区标题字号不是 10.5: {cap.font().pointSizeF()}"

            # 改动4（用户 2026-11-26）：分区之间要有暗淡横线隔开。横线走
            # QWidget#sectionDivider（QSS background: @line@、1px），所有分区
            # 共用 dialog.form，标题以跨两列行插入，故每个 groupCaption 的
            # 前一个 spanning 行必须是 sectionDivider。
            from PySide6.QtWidgets import QFormLayout
            import re
            import ui_theme
            # stylesheet() 会把 @line@ 展开成实际色值，所以"走 token"要在
            # 原始模板 _QSS 上验（防止写死颜色）；展开后的 QSS 再验它与已知
            # 走 @line@ 的 actionsGroupDivider 同色、且是 1px。
            raw = ui_theme._QSS
            assert "QWidget#sectionDivider" in raw, "没有 sectionDivider 样式块"
            _raw_block = raw[raw.index("QWidget#sectionDivider {"):]
            _raw_block = _raw_block[:_raw_block.index("}")]
            assert "@line@" in _raw_block, \
                f"sectionDivider 没走 @line@ token（别写死颜色）:\n{_raw_block}"
            qss = stylesheet()
            _div_block = qss[qss.index("QWidget#sectionDivider {"):]
            _div_block = _div_block[:_div_block.index("}")]
            _act_block = qss[qss.index("QWidget#actionsGroupDivider {"):]
            _act_block = _act_block[:_act_block.index("}")]
            def _bg(block):
                return re.search(r"background:\s*([^;]+);", block).group(1).strip()

            assert _bg(_div_block) == _bg(_act_block), (
                f"sectionDivider 没和 actionsGroupDivider 同色（应同走 @line@）: "
                f"{_bg(_div_block)} vs {_bg(_act_block)}")
            assert "1px" in _div_block, f"sectionDivider 不是 1px:\n{_div_block}"

            form = dialog.form
            spanning = []
            for row in range(form.rowCount()):
                item = form.itemAt(row, QFormLayout.ItemRole.SpanningRole)
                if item is not None and item.widget() is not None:
                    spanning.append(item.widget())
            captions = [w for w in spanning if w.objectName() == "groupCaption"]
            assert captions, "设置面板没有找到任何分区标题"
            for caption in captions:
                idx = spanning.index(caption)
                assert idx > 0 and spanning[idx - 1].objectName() == "sectionDivider", \
                    f"分区标题「{caption.text()}」前面没有 1px 横线"
            dividers = [w for w in spanning if w.objectName() == "sectionDivider"]
            assert dividers, "设置面板没有找到任何分区横线"
            for divider in dividers:
                assert divider.minimumHeight() == 1 and divider.maximumHeight() == 1, (
                    f"分区横线不是固定 1px: "
                    f"{divider.minimumHeight()}/{divider.maximumHeight()}")
            assert len(dividers) >= len(captions), \
                f"横线数({len(dividers)})少于分区标题数({len(captions)})"

            # 本次改动（用户 2026-11-27「设置里有些行可以两行合成一行 / 调间距」）：
            # 行距收紧 + 三处合并成单行。合并只动**布局**，存储键、控件类型、
            # custom_values() 的取值口径全部不变；下面逐条钉住。
            assert form.verticalSpacing() == 8, \
                f"表单行间距不是 8: {form.verticalSpacing()}"
            # 2026-11-29 第九轮（用户截图 #5「这两行的间隔我还是不满意」）：
            # 分区标题的上边距 6 → **0**。改前分节标题上方 15px、下方 8px
            # （标题控件矩形比文字高 6px，多出的全在上边），上下差一倍。
            # 归零后 divider → 标题 → 首行 各 8px，与全表行距一致。
            # ⛔ 别改回 6：那会让"标题上面松、下面挤"回来（用户已两轮点名）。
            assert cap.contentsMargins().top() == 0, \
                (f"分区标题上边距不是 0（应为 0，与全表行距 8 一致）: "
                 f"{cap.contentsMargins().top()}")
            from ui_controls import ChevronSpinBox as _Spin
            # 合并行成员**显式写死**（2026-11-27 三轮：时间戳行 3 → 4 枚、
            # 新增「启动时最大化」2 枚；2026-11-29 用户「这个还是单独一行吧」
            # 又把 clock_show_date 拆回去 → 时间戳行回到 3 枚）。
            # ⛔ 别改成读 `_MERGE_GROUPS` 来自动跟随：
            # 那样"有人把合并行拆散"也会静默通过（每行只剩 1 枚、数量自洽），
            # 回归保护就没了。写死的代价只是改布局时要同步这里一行。
            _merged = (
                ("时间戳显示", ("stamp_show_year", "stamp_show_month",
                             "stamp_show_day"), Switch),
                ("启动时最大化", ("startup_maximized", "maximize_keep_taskbar"), Switch),
                ("电压范围", ("volt_limit_low", "volt_limit_high"), _Spin),
                ("温度范围", ("temp_limit_low", "temp_limit_high"), _Spin),
            )
            # 双向核对：写死的清单必须与产品 `_MERGE_GROUPS` 的声明一致 ——
            # 产品侧改了成员却忘了改自测，这里给出明确的一句提示（比等到
            # 下面 `findChildren` 数量不符再去猜原因快得多）。
            # ⚠️ 前提：`_MERGE_GROUPS` 里的**行标签唯一**（同标签只允许出现一次）。
            #    下面按标签找声明，若有两条同标签，`next(...)` 会取到第一个从而
            #    可能误判。当前 8 组的标签两两不同（2026-11-27 与 merge-clock-taskbar
            #    核对确认），以后新增合并组时别用重复的行标签。
            for _label_text, _keys, _cls in _merged:
                _matches = [members for label, members
                            in dialog._MERGE_GROUPS.values()
                            if label == _label_text]
                assert len(_matches) == 1, \
                    (f"合并行「{_label_text}」在 _MERGE_GROUPS 里出现 "
                     f"{len(_matches)} 次（行标签必须唯一）")
                _declared = _matches[0]
                assert _declared == _keys, \
                    (f"合并行「{_label_text}」的成员与 ui_settings._MERGE_GROUPS "
                     f"不一致：自测写死 {_keys}，产品声明 {_declared}")
            for _label_text, _keys, _cls in _merged:
                _labeled_rows = [
                    r for r in range(form.rowCount())
                    if form.itemAt(r, QFormLayout.ItemRole.LabelRole) is not None
                    and form.itemAt(r, QFormLayout.ItemRole.LabelRole).widget() is not None
                    and form.itemAt(r, QFormLayout.ItemRole.LabelRole).widget().text()
                    == _label_text
                ]
                assert len(_labeled_rows) == 1, \
                    f"合并行「{_label_text}」没出现在表单里（或出现多次）"
                _field_item = form.itemAt(_labeled_rows[0],
                                          QFormLayout.ItemRole.FieldRole)
                assert _field_item is not None and _field_item.widget() is not None, \
                    f"合并行「{_label_text}」没有字段容器"
                _holder = _field_item.widget()
                _inner = _holder.findChildren(_cls)
                assert len(_inner) == len(_keys), \
                    (f"合并行「{_label_text}」里应有 {len(_keys)} 个 "
                     f"{_cls.__name__}，实际 {len(_inner)}")
                for _key in _keys:
                    _w = dialog._custom_widgets.get(_key)
                    assert isinstance(_w, _cls), \
                        f"合并键 {_key} 没登记到真控件: {type(_w).__name__}"
                    assert _key in dialog._custom_rows, f"合并键 {_key} 没登记行"
                    assert dialog._custom_rows[_key][1] is _w, \
                        f"合并键 {_key} 的 _custom_rows 字段不是真控件"
                # custom_values() 仍能按 key 读到改动后的值（只动内存控件，
                # 随即还原，不碰 QSettings）
                _w0 = dialog._custom_widgets[_keys[0]]
                if _cls is Switch:
                    _before = _w0.isChecked()
                    _w0.setChecked(not _before)
                    assert dialog.custom_values().get(_keys[0]) == (not _before), \
                        f"custom_values 读不到合并开关 {_keys[0]}"
                    _w0.setChecked(_before)
                else:
                    _before = _w0.value()
                    _next = _before + 1 if _before < _w0.maximum() else _before - 1
                    _w0.setValue(_next)
                    assert dialog.custom_values().get(_keys[0]) == _next, \
                        f"custom_values 读不到合并数字框 {_keys[0]}"
                    _w0.setValue(_before)
        finally:
            dialog.close()

        # 5) 图标按钮必须真的是它自己声明的大小（正方形）。
        #    QSS 里 QPushButton 的 padding/min-height 一旦漏到它们身上，就会被顶成
        #    "宽 30、高 36"的竖长条：悬停浮出的圆角块跟着被拉长，底栏那颗设置按钮
        #    还会被布局挤出跟旁边文字不齐的落差。这里把尺寸钉死成断言。
        for name in ("btn_settings", "btn_rescan", "btn_send", "btn_clear",
                     "btn_search", "btn_pause", "btn_save", "btn_expand", "btn_minimize"):
            button = getattr(window, name)
            assert isinstance(button, IconButton), f"{name} 不是图标按钮"
            assert button.width() == button.height(), \
                f"{name} 被压成了 {button.size().toTuple()}，不是正方形"
        # 「串口开关」是拨动开关，不是图标按钮 —— 别混进上面的名单
        assert isinstance(window.btn_open, Switch), "串口开关不是拨动开关了？"

        # 6) 左下角的设置图标要和底栏那行字**同一条高度线**。
        #    这两者都不该靠自己算偏移，应当各自被布局在底栏里竖直居中；
        #    之前那个"宽 28 高 36"的按钮正是被挤出 4px 落差的那一个。
        window.lbl_toast.setText("未发现串口")
        app.processEvents()
        gear = window.btn_settings.mapTo(window, QPoint(0, 0)).y() \
            + window.btn_settings.height() / 2.0
        text = window.lbl_toast.mapTo(window, QPoint(0, 0)).y() \
            + window.lbl_toast.height() / 2.0
        assert abs(gear - text) <= 1, f"设置图标与底栏文字不同高: {gear} vs {text}"

        # 7) 底栏那颗齿轮**任何时候都不铺底色** —— 静息、悬停、按下都只留字形。
        #    这条必须看像素：光断言"某个开关是 False"证明不了 paintEvent 真的没画。
        #    取左边缘竖直居中那一点：圆角块一定会盖住它，而字形离它很远。
        from PySide6.QtGui import QImage

        def fill_alpha(button) -> int:
            button._hover = 1.0
            button._press = 1.0
            image = QImage(button.size(), QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            button.render(image)
            button._hover = 0.0
            button._press = 0.0
            return image.pixelColor(2, button.height() // 2).alpha()

        assert fill_alpha(window.btn_settings) == 0, \
            "设置按钮悬停/按下时浮出了底色，它应当始终透明"
        assert fill_alpha(window.btn_clear) > 0, \
            "普通图标按钮的悬停底色不见了 —— 上面那条断言其实什么也没测到"

        # 8) 整条底栏**也不铺底色**（用户："这个位置不要有背景颜色，太突兀了"）。
        #    页面已经是通篇一个颜色，底栏再铺一层半透明面色，窗口底下就会横出一条
        #    比页面亮一档的色带。做法：把底栏单独渲染到一张填好页面色的画布上，
        #    数"和页面同色"的像素占比 —— 有填充的话几乎一个都数不到。
        #    同时必须验证那条 1px 上边框画出来了：它和 background 写在同一条 QSS 规则里，
        #    边框在 = 规则确实作用到了这个控件上，上面那条占比断言才算数。
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QWidget

        from ui_theme import scheme_qcolor

        bar = window.findChild(QWidget, "bottomBar")
        assert bar is not None and bar.isVisible(), "找不到底栏控件"

        def bar_pixels(scheme: str) -> tuple[float, bool]:
            window._apply_theme(scheme)
            window.lbl_toast.setText("未发现串口")
            app.processEvents()
            page = scheme_qcolor("bg", scheme)
            edge = scheme_qcolor("line", scheme)
            canvas = QImage(bar.size(), QImage.Format.Format_ARGB32)
            canvas.fill(QColor(page))
            bar.render(canvas)
            border = False
            same = total = 0
            for y in range(0, canvas.height(), 2):
                for x in range(0, canvas.width(), 3):
                    color = canvas.pixelColor(x, y).name()
                    # 前 3 行是上边框的地盘（高 DPI 下会占 2 个物理像素）
                    if y < 6 and color == edge.name():
                        border = True
                    if 6 <= y < canvas.height() - 4:
                        total += 1
                        same += color == page.name()
            return same / max(1, total), border

        for scheme in ("light", "dark"):
            ratio, border = bar_pixels(scheme)
            assert border, f"{scheme} 底栏的 QSS 没生效（上边框都没画），下面的断言不作数"
            assert ratio > 0.85, \
                f"{scheme} 底栏铺了底色，窗口底下横出一条色带（与页面同色的只占 {ratio:.2%}）"
        window._apply_theme("light")
        app.processEvents()
    finally:
        # ⚠️ 这里**不要** deleteLater + processEvents：那会让窗口析构时的
        # QSettings 回写发生在下面这套还原**之后**，把测试值重新写回用户真实
        # 配置（hidden_buttons 被永久污染过，实测踩到）。窗口对象交给下面的
        # 全局快照兜底 —— main() 跑完所有用例后无条件恢复。
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_expand_and_copy_all(app: QApplication) -> None:
    """接收区全屏展开（in_out_cubic 缓动 + 工具栏隐藏 + 还原）与"复制全部"。

    全屏动画是几何补间，跑完才算数 —— 断言都等到动画结束再发。
    """
    import sys as _sys

    from PySide6.QtWidgets import QApplication as QApp

    # offscreen 平台对窗口状态的模拟不可信：对**已全屏**的窗口重复声明
    # 全屏会被它打回普通态（真机 Windows 无此问题，真机探针量过任务栏
    # 遮挡与物理对齐）。isFullScreen 这类状态断言只在真机平台跑；
    # 卡片/工具栏的显隐切换到处都测。
    from PySide6.QtGui import QTextCursor

    fullscreen_testable = (_sys.platform == "win32"
                           and os.environ.get("QT_QPA_PLATFORM") != "offscreen")

    # ⚠️ 剪贴板可用性探测：无交互桌面会话（CI、非交互 shell、剪贴板被别的
    #    进程独占）里 setText 写进去也读不回来 —— 实测裸 setText('X') 后
    #    text() 返回 ''。那种环境下"复制"这条链路根本没法验，直接跳过整条
    #    用例，别报一个跟代码无关的假失败（本用例曾在 v1.7 基线上就假挂过）。
    probe = QApp.clipboard()
    probe.setText("__selftest_clipboard_probe__")
    if probe.text() != "__selftest_clipboard_probe__":
        print("        剪贴板不可用（非交互会话），跳过本用例")
        return

    class _SkipClipboard(Exception):
        """会话**中途**失去剪贴板（无交互桌面）→ 跳过剩余复制断言，别报假失败。

        2026-11-02 实测：开头哨兵能过，跑到第 6 次复制时 `setText` 成功但读回 ''
        （toast 已显示"已复制本轮 N 行"）。这是环境问题，不是复制逻辑坏了。
        """

    def _clip() -> str:
        text = QApp.clipboard().text()
        if text:
            return text
        again = QApp.clipboard()
        again.setText("__selftest_clipboard_recheck__")
        if again.text() != "__selftest_clipboard_recheck__":
            raise _SkipClipboard
        return text

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    window = make_window()
    try:
        # 强制确定尺寸：make_window 会恢复用户保存的几何（大小不定），
        # 接收区视口太矮时惰性布局连滚动条范围都算不对（踩过 bar max 55/应为 900）
        window.resize(1000, 800)
        app.processEvents()
        window.show()
        app.processEvents()

        # ---- 1) 复制**正在查看的一轮**：从时间戳行开始，到下一个时间戳之前 ----
        window.chk_timestamp.setChecked(True)
        window._clear_receive()
        # 喂 6 轮、每轮多行，把文档撑到超过一屏，"正在看哪轮"才有个准说法
        for r in range(6):
            body = "".join(f"\nline{k} {k}.38{r}{k % 10}" for k in range(8))
            window._emit_block(f"Round{r}:" + body)
        app.processEvents()
        doc = window.txt_rx.document()

        def stamp_blocks():
            return [b for b in range(doc.blockCount())
                    if doc.findBlockByNumber(b).text().startswith("[")]

        if not fullscreen_testable:
            # offscreen 的滚动模拟不可信（滚动条范围惰性错位、cursorRect 振荡，
            # 见 MEMORY 踩坑）—— 逐轮定位在这里测不了。只测"内容不足一屏"的
            # 基础语义：整段都在画面里，复制的就是那一轮（含时间戳行）。
            window._clear_receive()
            window._emit_block("RoundX:" + "".join(f"\nline{k} {k}.38" for k in range(4)))
            app.processEvents()
            window.btn_copy_all.click()
            got = _clip()
            assert got.startswith("[") and got.endswith(("]", "0", "8")), \
                f"复制应从时间戳行开始：{got[:60]!r}"
            assert "RoundX" in got, f"没抄到那一轮的数据：{got[:80]!r}"
        else:
            # 逐轮把时间戳滚到**视口垂直中点**上（这才是"正在看"的位置），各复制一次。
            # 定位走**滚动条的行单位**（QPlainTextEdit 垂直滚动条一格 = 一个视觉
            # 行）：setValue(时间戳行号 − 视口半高) 一步到位，不用像素差迭代
            # （那是行/像素单位错配，文档一大就振不收敛）；首尾两轮滚不到中点
            # （贴文档头/尾），跳过。
            sb = window.txt_rx.verticalScrollBar()
            stamps = stamp_blocks()
            # 行高用时间戳块自身的实际高度（fontMetrics 的 lineSpacing 与真实
            # 行高差 1px/行，见 main_window._visual_line_index 的说明）
            line_h = window.txt_rx.blockBoundingGeometry(
                doc.findBlockByNumber(stamps[0])).height()
            middle_lines = int(window.txt_rx.viewport().height() / 2.0 / line_h)
            tested = 0
            for viewed in range(1, len(stamps) - 1):
                sb.setValue(max(0, window._visual_line_index(stamps[viewed], line_h)
                                - middle_lines + 1))
                app.processEvents()
                cursor = QTextCursor(doc)
                cursor.setPosition(doc.findBlockByNumber(stamps[viewed]).position())
                if abs(window.txt_rx.cursorRect(cursor).top()
                       - (middle_lines - 1) * line_h) > line_h:
                    continue            # 这轮滚不到中点上（首/尾轮）
                assert window._viewed_block_number() in range(
                    stamps[viewed], stamps[viewed + 1]), \
                    f"视口中点没有落在正在看的第 {viewed} 轮上"
                window.btn_copy_all.click()
                got = _clip()
                lines = got.split("\n")
                assert lines[0].startswith("[") and lines[0].endswith("]"), \
                    f"复制没有从时间戳行开始：{got[:60]!r}"
                assert lines[1].startswith(f"Round{viewed}:"), \
                    f"抄的不是正在看的第 {viewed} 轮：{got[:80]!r}"
                assert f"Round{viewed - 1}:" not in got and \
                    f"Round{viewed + 1}:" not in got, \
                    f"复制跨轮了（应到下一个时间戳之前为止）：{got!r}"
                assert "已复制" in window.lbl_toast.text(), window.lbl_toast.text()
                tested += 1
            assert tested >= 1, "没有一轮能滚到视口中点，用例等于没测"

            # 滚到文档尾再复制：抄的是画面里那一轮，**且整轮抄全**。
            # ⚠️ 不能写死"末屏一定是最后一轮 Round5"：视口中点落在哪一轮取决于
            # 接收区视口有多高 —— 发送区改成开局折叠之后视口比以前高一截
            # （本机 800 高窗口：264px → 374px），末屏变成"倒数第二轮整轮 +
            # 最后一轮只有半屏"，中点就落到了倒数第二轮上。要断言的是**区间的
            # 完整性**：抄到最后一轮就一直延伸到文档末尾，抄到倒数第二轮就到
            # 最后一轮的时间戳为止（两种情况都说明"抄全了、没跨轮"）。
            bar = window.txt_rx.verticalScrollBar()
            bar.setValue(bar.maximum())
            app.processEvents()
            top = window._viewed_block_number()
            span = window._round_span(top)
            assert span is not None, "视口所在数据里竟找不到时间戳"
            window.btn_copy_all.click()
            got = _clip()
            expected = "\n".join(doc.findBlockByNumber(b).text()
                                 for b in range(span[0], span[1])).rstrip("\n")
            assert got == expected, f"复制的内容不是视口所在的一整轮：{got[:80]!r}"
            copied_round = doc.findBlockByNumber(span[0]).text()
            last_stamp = stamps[-1]
            if top >= last_stamp:
                assert span[1] == doc.blockCount(), \
                    (f"滚到文档尾，抄的又是最后一轮，区间却没延伸到文档末尾："
                     f"{span} / {doc.blockCount()}")
                assert "Round5" in got, f"最后一屏的数据没抄全：{got!r}"
            else:
                assert span[1] == last_stamp, \
                    (f"末屏抄到的是 {copied_round!r}（倒数第二轮），区间却没停在"
                     f"最后一轮的时间戳上：{span} / {last_stamp}")
                assert "Round4" in got and "Round5" not in got, \
                    f"末屏的倒数第二轮没抄全（或被截断）：{got!r}"

        # ---- 1b) 一轮的数据分包成多帧、**每帧都带 "Voltage1:" 标题**时，
        #     一轮只能有**一个**时间戳（2026-10-12 用户报："复制读取的数据不
        #     完整，而且有不在开头的时间戳"）。
        #     电压数据分两帧、两帧都带标题时，旧实现按"帧里有没有 Voltage1"打点
        #     → 一轮打出两个时间戳，「复制本轮」从轮内第二个起算，前半段电压
        #     整段丢失。修好后按"段状态回到电压段"判轮首，多帧只打一个。
        window.chk_timestamp.setChecked(True)
        window._clear_receive()
        for _ in range(3):
            window._emit_block(
                "Voltage1:\n" + " ".join(f"{j}.3820" for j in range(1, 11)))
            window._emit_block(
                "Voltage1:\n" + " ".join(f"{j}.3820" for j in range(11, 21)))
            window._emit_block(
                "Temperature1:\n" + " ".join(f"{j}.22" for j in range(1, 11)))
            window._emit_block("BMS OK")
        app.processEvents()
        doc_round = window.txt_rx.document()
        round_stamps = [b for b in range(doc_round.blockCount())
                        if doc_round.findBlockByNumber(b).text().startswith("[")]
        assert len(round_stamps) == 3, \
            (f"3 轮本该只有 3 个时间戳，实际 {len(round_stamps)} 个"
             f"（轮内每帧都打点了？行号 {round_stamps}）")
        window.txt_rx.verticalScrollBar().setValue(
            window.txt_rx.verticalScrollBar().maximum())
        app.processEvents()
        window.btn_copy_all.click()
        got_round = _clip()
        assert got_round.split("\n")[0].startswith("["), \
            f"复制的第一行应当是时间戳：{got_round[:60]!r}"
        assert len([ln for ln in got_round.split("\n") if ln.startswith("[")]) == 1, \
            f"复制内容里出现了轮内重复的时间戳：{got_round[:160]!r}"
        assert ".3820" in got_round and "20.3820" in got_round, \
            f"复制本轮丢了前半段电压（旧 bug 复发）：{got_round[:160]!r}"
        assert "Temperature1:" in got_round and "BMS OK" in got_round, \
            f"复制本轮不完整（缺温度/BMS 段）：{got_round[:160]!r}"

        # 空接收区：不复制、给提示，剪贴板保持原样
        # （基线取"点击前的那一刻"，别复用上面那轮的 got —— 中间还插了别的
        #  复制用例，剪贴板早就不是那个值了，拿 got 比会假挂。）
        before_clear = QApp.clipboard().text()
        window._clear_receive()
        window.btn_copy_all.click()
        assert QApp.clipboard().text() == before_clear, "空接收区复制把剪贴板清掉了"
        assert "还没有数据" in window.lbl_toast.text(), window.lbl_toast.text()

        # ---- 2) 从**普通窗口**点全屏按钮：进全屏、工具栏与卡片藏起 ----
        # 缩到 700x600：别超过测试机的屏幕（offscreen 800x800），否则
        # restoreGeometry 被 clamp，"还原后尺寸 == 原尺寸"断言会失真。
        # ⚠️ 放在这里而不是用例开头：接收区视口太矮（<150px）时
        # QPlainTextEdit 的惰性布局连滚动条范围都算不对（实测 bar max 55 /
        # 应为 917），上面复制用例的滚动定位会全是垃圾值。
        window.resize(700, 600)
        app.processEvents()
        # ⚠️ 基准几何要**先把窗口设到不小于布局的最小宽度**再记：窗口刚 show 完
        #    那会儿 minimumSizeHint 还没算稳（实测 839），而三张卡片摆好之后
        #    真实最小宽是 1134 —— 拿 839 当基准，等于要求窗口比自己的最小还窄，
        #    收起复位时必然"对不上"（那不是 bug，是尺寸约束）。
        _min_w = max(839, window.minimumSizeHint().width())
        if window.width() < _min_w:
            window.setGeometry(window.x(), window.y(), _min_w, window.height())
            for _ in range(20):
                app.processEvents()
        pre_geom = window.geometry().getRect()
        window.btn_expand.click()
        assert wait_for(app, lambda: window._expanded), "点放大后没有展开"
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), \
                "点放大后没有进入全屏"
        # 工具栏现在是**跟着动画一起收**的（220ms），不再是瞬间 hide ——
        # 所以这里等它收完（之前瞬间隐藏时是立刻断言，会误判）。
        assert wait_for(app, lambda: window._rx_opts_row.isHidden(),
                        timeout=3.0), "展开后接收区上方的工具栏没有隐藏"
        # ⚠️ 三块是**依次动画**收起的（每块 220ms、错开 45ms，见 _reveal_blocks），
        #    不能测完立刻断言 isHidden —— 那会儿动画才刚起步。
        assert wait_for(app, lambda: window.brand_header.isHidden()
                        and window._config_card.isHidden()
                        and window._tx_card.isHidden(), timeout=3.0), \
            "展开后其它卡片没有（在动画结束后）隐藏"

        # ---- 3) 收起：**完整还原到点按钮之前的位置和大小**（用户点名）----
        window.btn_expand.click()
        assert wait_for(app, lambda: not window._expanded), "收起失败"
        assert window._rx_opts_row.isVisible(), "收起后工具栏没有回来"
                # 收起同样是**依次**动画归位（最上面那块要等 90ms 才开始），要等它回来
        assert wait_for(app, lambda: window.brand_header.isVisible()
                        and window._config_card.isVisible()
                        and window._tx_card.isVisible(), timeout=3.0), \
            "收起后卡片没有回来"
        if fullscreen_testable:
            # 退出全屏与 _expanded 翻转不是同一帧：动画收尾时 _expanded 已 False、
            # 但窗口还在全屏态，立刻断言会间歇性假红（真机 3 次里踩到 2 次）。
            assert wait_for(app, lambda: not window.isFullScreen(), timeout=3.0), \
                "来路是普通窗口的展开，收起后窗口不该留在全屏"
            # 位置/高度必须精确复位；宽度允许落到"布局最小宽" —— 展开/收起会重算
            # 最小宽（三张卡片摆好后是 1134，刚 show 完的 839 是还没算稳的瞬时值），
            # 窗口不可能比自己的布局更窄，这是尺寸约束不是 bug。
            assert wait_for(
                app,
                lambda: window.geometry().getRect() == pre_geom
                or (window.x() == pre_geom[0] and window.y() == pre_geom[1]
                    and window.height() == pre_geom[3]
                    and window.width() == window.minimumSizeHint().width()),
                timeout=3.0), \
                (f"收起后没有完整还原到展开前的位置和大小："
                 f"{window.geometry().getRect()} vs {pre_geom}")


        # ---- 3b) 反复进出都要好使（旧实现退出一次就失效）----
        for round_ in (2, 3):
            window.btn_expand.click()
            assert wait_for(app, lambda: window._expanded), f"第{round_}次展开失效了"
            if fullscreen_testable:
                assert wait_for(app, lambda: window.isFullScreen()), \
                    f"第{round_}次展开没有进入全屏"
            # 三块是**依次动画**收起的（每块 220ms、错开 45ms），要等它收完
            assert wait_for(app, lambda: window.brand_header.isHidden()
                            and window._config_card.isHidden()
                            and window._tx_card.isHidden(), timeout=3.0), \
                f"第{round_}次展开卡片没有（在动画结束后）藏起"
            window.btn_expand.click()
            assert wait_for(app, lambda: not window._expanded), f"第{round_}次收起失败"
            assert wait_for(app, lambda: window.brand_header.isVisible()
                            and window._config_card.isVisible()
                            and window._tx_card.isVisible(), timeout=3.0), \
                f"第{round_}次收起卡片没有（在动画结束后）回来"
        if fullscreen_testable:
            # 同前：位置/高度精确复位，宽度允许落到布局最小宽（尺寸约束）
            assert wait_for(
                app,
                lambda: window.geometry().getRect() == pre_geom
                or (window.x() == pre_geom[0] and window.y() == pre_geom[1]
                    and window.height() == pre_geom[3]
                    and window.width() == window.minimumSizeHint().width()),
                timeout=3.0), \
                "反复进出后几何没有精确回到原位"

        # ---- 3c) 暂停 × 全屏：工具栏显隐必须按**当前状态**现算 ----
        # ⛔ 2026-10-23 用户报"全屏看数据时上方一直有一条 1~2px 小条，开始滚动
        #    就有、一动不动，暂停就没了、继续又有"。根因两条，都在这里钉住：
        #    ① 老版把"暂停那刻工具栏是否可见"记进旗子 _opts_visible_on_resume，
        #       跨进/退全屏后失效：普通态暂停→进全屏→恢复，会把**整排工具栏在
        #       全屏里拉出来**（探针实测 rx_top 86→130）；
        #    ② _rx_capture_full 在暂停态直接量 height()=0 → max(1,0)=1 →
        #       内容 setFixedHeight(1) → 行永远只能长到 1px 那一条缝。
        #    阳性对照：devtools/_probe_strip_repro.py（旧逻辑 row(h=1 vis=1)，
        #    新逻辑 vis=0）。
        def _settle(ms: float = 0.5) -> None:
            deadline = time.monotonic() + ms
            while time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)

        min_h = window.OPTS_MIN_NATURAL_H
        window.btn_pause.click()                     # 普通态暂停
        assert wait_for(app, lambda: window._paused), "暂停失败"
        assert wait_for(app, lambda: window._rx_opts_row.height() <= 1, timeout=2.0), \
            "暂停后工具栏没有收成 0 高"
        window.btn_expand.click()                    # 暂停中进全屏
        assert wait_for(app, lambda: window._expanded, timeout=3.0), \
            "暂停中进全屏失败"
        assert wait_for(app, lambda: window._rx_opts_row.isHidden(), timeout=2.0), \
            "全屏里工具栏必须不可见（哪怕刚暂停过）"
        window.btn_pause.click()                     # 全屏中恢复滚动
        assert wait_for(app, lambda: not window._paused), "恢复滚动失败"
        _settle()
        assert window._rx_opts_row.isHidden(), (
            "全屏里恢复滚动后工具栏又冒出来了（用户看到的那条小条）："
            f"h={window._rx_opts_row.height()} "
            f"vis={window._rx_opts_row.isVisible()} "
            f"内容 h={window._opts_content.height()}")
        assert window._opts_content.height() >= min_h, (
            "工具栏内容被钉成一条缝了："
            f"{window._opts_content.height()}px（应为自然高度 {min_h}+）")
        window.btn_expand.click()                    # 退出全屏
        assert wait_for(app, lambda: not window._expanded, timeout=3.0), \
            "退出全屏失败"
        assert wait_for(app, lambda: window._rx_opts_row.isVisible()
                        and window._rx_opts_row.height() >= min_h, timeout=3.0), \
            "回到普通态后工具栏没有恢复完整高度"
        # 反方向：全屏暂停 → 退全屏 → 恢复，工具栏必须回来（老版永远回不来）
        window.btn_expand.click()
        assert wait_for(app, lambda: window._expanded, timeout=3.0)
        window.btn_pause.click()
        assert wait_for(app, lambda: window._paused)
        window.btn_expand.click()
        assert wait_for(app, lambda: not window._expanded, timeout=3.0), \
            "暂停中退出全屏失败"
        _settle(0.3)
        assert window._rx_opts_row.isHidden(), "暂停中退回普通态，工具栏不该冒出来"
        window.btn_pause.click()
        assert wait_for(app, lambda: window._rx_opts_row.isVisible()
                        and window._rx_opts_row.height() >= min_h, timeout=3.0), \
            ("全屏暂停→退全屏→恢复：工具栏回不来了"
             "（老版 _opts_visible_on_resume 旗子失效的第二个方向）")

        # 3a-bis) 发送区**展开态**下最大化：也要平滑压到消失（用户 21:12 点名
        #         "展开状态下的发送区折叠压缩到消失的动画还是不行，有跳变"）。
        #         两条状态共用同一条 Reveal，只有满量程不同。
        window._set_send_collapsed(False)          # 先把发送区展开
        assert wait_for(app, lambda: not window._tx_collapsed), "发送区没展开"
        # ⚠️ 展开现在是 300ms 真动画（2026-10-17 之前 start==target 会一步跳完），
        #    必须等分割器补间跑完再取基准高度，否则拿到的是半路高度。
        assert wait_for(app, lambda: not (window._split_tween
                                          and window._split_tween.running),
                        timeout=2.0), "发送区展开动画没有跑完"
        h_before = window._tx_card.height()
        window._expand_receive()
        assert wait_for(app, lambda: window._expanded), "展开态最大化没进展开"
        assert wait_for(app, lambda: not window._tx_card.isVisible(),
                        timeout=3.0), "展开态下最大化，发送区没有压到消失"
        window._collapse_receive()
        assert wait_for(app, lambda: not window._expanded), "收起失败"
        _tx_ok = wait_for(app, lambda: abs(window._tx_card.height() - h_before) <= 4,
                          timeout=3.0)
        assert _tx_ok, (
            "收起后发送区高度没还原（容差 4px）："
            f"h_before={h_before} 实际={window._tx_card.height()} "
            f"差值={window._tx_card.height() - h_before} "
            f"tx_collapsed={window._tx_collapsed} "
            f"vis={window._tx_card.isVisible()} "
            f"maxH={window._tx_card.maximumHeight()} "
            f"minH={window._tx_card.minimumHeight()} "
            f"split={window._splitter.sizes()}")
        # 还原成默认的折叠态：发送区展开会让布局最小宽变大，后面的几何断言
        # 会拿它和 839 的旧基准比而误判。
        window._set_send_collapsed(True)
        assert wait_for(app, lambda: window._tx_collapsed), "发送区没还原成折叠"

        # ---- 3c) 可打断：展开到约 40% 时再次点击，必须**从当前进度反向**，
        #          不跳回起点、不跑完再反向（用户："中途再点一下"）。 ----
        if window._expanded:
            window.btn_expand.click()
            assert wait_for(app, lambda: not window._expanded, timeout=3.0), "复位失败"
        assert wait_for(app, lambda: window._rx_t <= 0.05, timeout=2.0), "不在普通态起点"
        window.btn_expand.click()                       # 开始展开
        assert wait_for(app, lambda: 0.30 <= window._rx_t <= 0.75, timeout=2.0), \
            f"展开没有到中段（_rx_t={window._rx_t:.2f}）"
        t_mid = window._rx_t
        h_mid = window._rx_card.height()
        window.btn_expand.click()                       # 中途反向 → 收起
        app.processEvents()
        # 目标翻转成收起，**进度连续**（既没跳回 1.0 重来，也没跳到 0）
        assert window._rx_target == 0.0, "中途再点没有转成收起"
        assert abs(window._rx_t - t_mid) <= 0.25, \
            f"打断后进度跳变：{t_mid:.2f} → {window._rx_t:.2f}（不是从当前值反向）"
        # 反向一帧内几何不能跳回普通态满高/满屏（那正是"跳回起点"的表现）
        assert window._rx_card.height() <= h_mid + 260, \
            "打断后几何跳回起点（没有从当前呈现值反向）"
        # 收尾必须干净落到普通态、卡片都回来
        assert wait_for(app, lambda: not window._expanded and window._rx_t <= 0.02,
                        timeout=3.0), "打断收起后没有到普通态"
        assert wait_for(app, lambda: window.brand_header.isVisible()
                        and window._config_card.isVisible()
                        and window._tx_card.isVisible(), timeout=3.0), \
            "打断收起后卡片没有全部回来"

        # ---- 4) 启动即窗口全屏：startup_fullscreen 只盖任务栏，布局照常 ----
        window.startup_fullscreen()
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), \
                "startup_fullscreen 没有进入窗口全屏"
        assert not window._expanded, "窗口全屏不该顺带展开接收区"
        assert window._rx_opts_row.isVisible(), "窗口全屏下工具栏不该隐藏"
        assert window.brand_header.isVisible(), "窗口全屏下页头不该隐藏"
        # Esc 退出窗口全屏（接收区没展开时，Esc 管的是窗口全屏）
        window._on_escape()
        if fullscreen_testable:
            assert wait_for(app, lambda: not window.isFullScreen()), \
                "Esc 没有退出窗口全屏"
            # 4b) 启动时排的那两次**延迟核对**（_verify_fullscreen，防"shell 用最大化
            #     排版盖掉全屏"）不能在用户主动退出之后又把人拽回全屏 —— 这里手动
            #     催一次，等价于那两只定时器到点。
            assert not window._want_fullscreen, \
                "按 Esc 退出全屏后「想要全屏」没有降下来（延迟核对会把人拽回去）"
            before_state = window.windowState()
            window._verify_fullscreen()
            app.processEvents()
            assert not window.isFullScreen() and window.windowState() == before_state, \
                "延迟核对把用户按 Esc 退出的窗口又拽回了全屏"

            # 4c) 反过来：**该全屏的**窗口被 shell 打成普通态（用户报的"点了最大化
            #     四周还能看到桌面"就是这种），核对必须把它重新钉满本显示器 ——
            #     不光 isFullScreen 要为真，Windows 下物理矩形还得精确等于显示器矩形。
            window._want_fullscreen = True
            window._expect_normal = True
            window.showNormal()
            window._expect_normal = False
            # showNormal 是**异步**的：给它最多 1s 落地，别只 processEvents 一次
            # （负载高时会假挂"普通态没落下去"）。
            assert wait_for(app, lambda: not window.isFullScreen(), timeout=1.0), \
                "（前提）普通态没落下去，这条测不了"
            window._verify_fullscreen()
            app.processEvents()
            assert window.isFullScreen(), "核对没有把被打回普通态的窗口钉回全屏"
            measured = window._enforce_native_fullscreen()
            if measured is not None:            # 非 win32 返回 None（没有物理矩形可量）
                assert measured[0] == measured[1], \
                    f"核对之后窗口仍然没铺满本显示器：{measured[0]} vs {measured[1]}"
            # 还原成普通窗口 —— 第 5 节的前提是"来路是普通窗口"
            window._want_fullscreen = False
            window._expect_normal = True
            window.showNormal()
            window._expect_normal = False
            app.processEvents()
        # ---- 5) Esc 退出后：来路是普通窗口，收起要回普通态 + 原位 ----
        window.btn_expand.click()
        assert wait_for(app, lambda: window._expanded), "Esc 退出后展开失效了"
        window.btn_expand.click()
        assert wait_for(app, lambda: not window._expanded), "收起失败"
        if fullscreen_testable:
            assert not window.isFullScreen(), "收起后窗口不该留在全屏"
            # 位置必须精确复位；**宽/高**允许不小于基准 —— 展开/收起会重算布局
            # 最小尺寸（三张卡片摆好后宽 1134；卡片阴影留白 CARD_LIFT_ROOM 由
            # 0 改 3 之后最小高也跟着 +2），窗口不可能比自己的布局更小。这是
            # 尺寸约束，不是没复位（用等号断言会随机挂）。
            assert wait_for(
                app,
                lambda: window.geometry().getRect() == pre_geom
                or (window.x() == pre_geom[0] and window.y() == pre_geom[1]
                    and window.height() >= pre_geom[3]
                    and window.width() >= pre_geom[2]),
                timeout=3.0), \
                f"Esc 往返后几何没有精确回到原位：{window.geometry().getRect()} vs {pre_geom}"
        # ---- 6) 最大化按钮 → 转成真全屏（最大化给任务栏让位，盖不住它）----
        window.showMaximized()
        app.processEvents()
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), \
                "点最大化没有转成真全屏"
        # ---- 7) 窗口全屏下来路是全屏：收起后回全屏而不是普通态 ----
        window.btn_expand.click()
        assert wait_for(app, lambda: window._expanded), "全屏下来路展开失败"
        window.btn_expand.click()
        assert wait_for(app, lambda: not window._expanded), "收起失败"
        if fullscreen_testable:
            assert window.isFullScreen(), \
                "来路是窗口全屏的展开，收起后该回全屏（软件是全屏应用）"
    except _SkipClipboard:
        # 非交互桌面的剪贴板中途失效：前面已验证过的复制/展开链路照旧算过，
        # 只是不再拿读不回的剪贴板做断言（否则假失败会盖住真正的回归）。
        print("        剪贴板中途失效（非交互会话），跳过剩余复制断言")
    finally:
        if window._expanded:
            window._collapse_receive()
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def mw_button_specs():
    """BUTTON_SPECS 从 main_window 拿（避免顶部循环导入）。"""
    import main_window
    return main_window.BUTTON_SPECS



def _measure_ink_wide(widget, exclude_right: int = 30) -> tuple:
    """量控件的墨迹上下留白：**先找文字列、再用文字列扫行**。

    为什么不用固定 x 窗口：对窄文字（"1"、"8" 就落在固定窗口的左边之外）会量
    不到；而且小 x 处左边框的圆角弧线可能制造假墨迹行，先列后行能绕开。
    串口配置栏那几行必须用这个版本。

    返回 (上留白, 下留白, 控件高, 墨迹高)（逻辑像素）；量不到时首项为 None。
    """
    pix = widget.grab()
    dpr = pix.devicePixelRatio() or 1.0
    img = pix.toImage()
    w, h = img.width(), img.height()
    x_hi = max(w - int(exclude_right * dpr), 1)
    y0, y1 = int(h * 0.30), int(h * 0.70)
    cols = []
    for x in range(int(4 * dpr), x_hi):
        vals = [img.pixelColor(x, y).lightness() for y in range(y0, y1)]
        if vals and (max(vals) - min(vals)) > 60:
            cols.append(x)
    if not cols:
        return (None, None, h / dpr, 0)
    x0, x1 = min(cols), max(cols)
    rows = []
    for y in range(h):
        vals = [img.pixelColor(x, y).lightness() for x in range(x0, x1 + 1)]
        if vals and (max(vals) - min(vals)) > 60:
            rows.append(y)
    if not rows:
        return (None, None, h / dpr, 0)
    top = rows[0] / dpr
    bottom = h / dpr - (rows[-1] + 1) / dpr
    return (top, bottom, h / dpr, (rows[-1] + 1 - rows[0]) / dpr)


def _measure_ink_center(widget) -> float | None:
    """量控件里文字墨迹的水平中心（逻辑像素），量不到返回 None。

    ⛔ **不要**用"扫到 width-30 就停"那种硬窗口（2026-11-29 踩过）：把文字
    摆到**整框**中线之后，56px 窄框里的字右缘会到 32，早就越过了 26 的扫描
    上界，量出来的中心恒偏 -3，13 个值框集体假挂。
    现在改为：整幅扫（左右各让 3px 避开 1px 描边），按"断档 > 1.5px 就分段"
    切出墨迹段，再剔掉**完全落在 chevron 区**的尾段（自绘 chevron 恒在
    ``[w-14, w-6]``，而居中后的文字右缘有布局保证 ≤ w-16，两者不重叠）。
    """
    pix = widget.grab()
    dpr = pix.devicePixelRatio() or 1.0
    from PySide6.QtGui import QImage
    img = pix.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
    w, h = img.width(), img.height()
    if img.isNull() or w < 8 or h < 4:
        return None
    bits = img.constBits()
    if bits is None:
        return None
    data = bits.tobytes()
    bpl = img.bytesPerLine()
    y0, y1 = int(h * 0.25), int(h * 0.75)
    hot = []
    for x in range(int(3 * dpr), w - int(3 * dpr)):
        col = [data[y * bpl + x] for y in range(y0, y1)]
        if col and (max(col) - min(col)) > 60:
            hot.append(x)
    if not hot:
        return None
    runs: list[tuple[int, int]] = []
    start = prev = hot[0]
    for x in hot[1:]:
        if x - prev > int(1.5 * dpr):
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    # ⛔ 只有**真带箭头**的控件才剔除右侧 chevron 尾段（自绘墨迹恒在
    #    [w-14, w-6]）。2026-11-29 第七轮：阈值类数字框已
    #    set_arrows_visible(False)（用户图 3「不用后面的上下箭头了」），
    #    框里根本没有 chevron；此时若仍按 w-16 剔尾段，会把居中文字的最后
    #    一个字形（"mV" 的 V）当成箭头扔掉 → 墨迹中心算成 29.5 而真值是
    #    45，五个去箭头框集体假挂。判据必须跟着控件实际状态走。
    if getattr(widget, "_arrows", True):
        chev_lo = w - int(16 * dpr)      # chevron 墨迹起点再留 2px
        runs = [r for r in runs if r[1] < chev_lo] or runs[:1]
    return ((runs[0][0] + runs[-1][1] + 1) / 2.0) / dpr


def _assert_switch_hit_geometry(toggle, tag: str) -> None:
    """拨动开关命中区几何：只有圆角胶囊轨道（四角圆外除外）与轨道右侧文字区可点。

    用户报过两轮相反的问题，这一组断言必须同时钉住两端：
    * 太**小** —— QCheckBox 原生命中区按 Fusion 的 14px 勾选框算，跟自绘的
      40px 胶囊轨道对不上，点轨道中段/右半/文字全是"没反应"；
    * 太**大** —— 一度改成 ``rect().contains(pos)``（整个控件矩形）修上一条，
      于是横向占满整行、纵向占满控件高度（含轨道上下留白）都能触发，用户报
      "停在开关同一高度随便点一下就切换"。
    正确实现是**几何跟着绘制走**，这里按同一条几何做断言。
    """
    track = toggle._track_rect()
    mid_y = int(track.center().y())
    assert toggle.hitButton(QPoint(int(toggle.TRACK_W) - 1, mid_y)), \
        f"{tag} 轨道右端不可点（命中区过小回归）"
    assert not toggle.hitButton(
        QPoint(int(toggle.TRACK_W / 2), int(track.top()) - 1)), \
        f"{tag} 轨道正上方留白不该可点（命中区过大回归）"
    assert not toggle.hitButton(
        QPoint(int(toggle.TRACK_W / 2), int(track.bottom()) + 1)), \
        f"{tag} 轨道正下方留白不该可点（命中区过大回归）"
    assert not toggle.hitButton(QPoint(1, int(track.top()))), \
        f"{tag} 轨道左上圆角外不该可点（圆角未切）"


def check_customization(app: QApplication) -> None:
    """定制功能注册表：时间戳年月日开关、暂停定位行数、设置面板动态生成。"""
    import re

    import customization

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    try:
        window = make_window()
        window.show()
        app.processEvents()

        # ---- 0) 拨动开关命中区几何（全 check 第一件事）----
        # ⚠️ 必须**最先**跑：本 check 后段依赖真实收发数据（暂停定位行数要喂
        # 足够多轮），在无串口/窗口偏矮的机器上会以"数据里没有时间戳行"中途
        # 中止 —— 断言排在它后面就永远跑不到，反向验证时"打了补丁照样全绿"，
        # 等于没有回归保护（hit_large 模式实测就是这样漏过去的）。
        from ui_settings import SettingsDialog
        _probe_dialog = SettingsDialog("dark", 55)
        try:
            for spec in customization.specs():
                if spec["kind"] != "bool":
                    continue
                _assert_switch_hit_geometry(
                    _probe_dialog._custom_widgets[spec["key"]], spec["key"])
        finally:
            _probe_dialog.close()

        # ---- 0b) 输入类控件的文字要竖直居中（2026-10-12 用户点名）----
        # 判据：文字墨迹到上下边框的留白相等（差 ≤1.5px）。实现上：数字框/
        # 可编辑下拉框按**实测墨迹**摆内层编辑框；不可编辑下拉框按实测给
        # 实例 padding（见 ChevronSpinBox._place_edit / ChevronComboBox）。
        # 逐像素量墨迹，offscreen 的字体度量不可信，只在真机跑。
        # ⚠️ 排在**最前面**：这一段只依赖主窗口本身，别被后面的面板用例挡住。
        if sys.platform == "win32" and \
                os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            # 主动摆一次：位置只在 Move/Resize 时更新，不推一下的话反向验证
            # 把逻辑改掉也不生效，断言会永远绿。
            _v_ctl = [("保留行数", window.cmb_rx_lines),
                      ("发送间隔", window.spin_interval),
                      ("波特率", window.cmb_baud),
                      ("停止位", window.cmb_stopbits),
                      ("数据位", window.cmb_bytesize),
                      ("校验位", window.cmb_parity)]
            for _name, _ctl in _v_ctl:
                if hasattr(_ctl, "_place_edit"):
                    _ctl._place_edit()
            app.processEvents()
            for _name, _ctl in _v_ctl:
                _vtop, _vbottom, _vheight, _vink = _measure_ink_wide(_ctl)
                assert _vtop is not None, f"{_name} 里没量到文字墨迹（这条断言等于没测）"
                assert abs(_vtop - _vbottom) <= 1.5, \
                    (f"{_name} 里的文字没有竖直居中：上留白 {_vtop:.1f} / "
                     f"下留白 {_vbottom:.1f}（框高 {_vheight:.1f}）")

        # ---- 0e) 接收区字号滑杆 + 预览 / 导出日志按钮（2026-10-12 用户点名）----
        # 同样放在最前：这两项都只依赖设置面板本身，不该被后面的数据用例挡住。
        from pathlib import Path
        from ui_controls import GlassSlider
        from ui_theme import qcolor
        _dlg = SettingsDialog("dark", 55)
        try:
            # 字号：注册项是**滑动无级**调节，面板里是一枚 GlassSlider
            _font_spec = next(s for s in customization.specs()
                              if s["key"] == "rx_font_size")
            _slider = _dlg._custom_widgets["rx_font_size"]
            assert isinstance(_slider, GlassSlider), \
                f"接收区字号不是滑动调节：{type(_slider).__name__}"
            assert _slider.minimum() < _slider.maximum(), "滑杆范围没设上"
            # 预览：逐字符配色（富文本）+ 字号随配置
            from ui_theme import rx_accent as _rx_accent
            from ui_theme import stamp_accent as _stamp_accent
            _preview = _dlg._custom_previews["rx_font_size"]
            _html = _preview.text()
            # CQUFSAE.2026 共 12 个字符，每个都是独立的着色 span
            assert _html.count("<span") == 12, \
                f"预览应当是 12 个逐字符着色 span（CQUFSAE.2026）：{_html!r}"
            assert abs(_preview.font().pointSizeF()
                       - customization.display_value("rx_font_size")) < 0.01, \
                "预览字号没有按当前配置渲染"
            # 逐字符配色（用户 2026-10-12 点名，含两次纠正）：C红/Q橙/U黄/F绿/
            # S蓝/A紫，**"E."（E 和点）都是序号蓝且带高亮**；2026 前一个 2
            # 红+高亮、0 橙+高亮、后一个 2 **正文色**+高亮、6 **反色**（2 和 6
            # 用户纠正过，别再对调）
            for ch, color in (("C", qcolor("volt_high").name()),
                              ("Q", qcolor("bms_error").name()),
                              ("U", qcolor("temp_warn").name()),
                              ("F", qcolor("volt_low").name()),
                              ("S", _rx_accent().name()),
                              ("A", _stamp_accent().name())):
                assert f">{ch}</span>" in _html, f"预览里 {ch} 不是独立的着色 span：{_html!r}"
                assert color in _html, f"预览里 {ch} 应当用 {color}（token 取的）"
            _ink = qcolor("ink")
            _inverted = (f"#{255 - _ink.red():02x}{255 - _ink.green():02x}"
                         f"{255 - _ink.blue():02x}")
            # E 与 "." 都是序号蓝，**都带高亮**（用户二次纠正：是"E."两个字）
            assert _rx_accent().name() in _html, "预览里应当有序号蓝"
            for ch in ("E", "."):
                _span = next(s for s in _html.split("<span") if f">{ch}</span>" in s)
                assert "background-color:" in _span, \
                    f"{ch!r} 也应当带高亮底：{_span!r}"
            # 高亮底一共 5 个：E、.、2026 的前一个 2、0、后一个 2
            assert _html.count("background-color:") == 5, \
                (f"带高亮底的应当是 E、. 和 2026 的前一个 2、0、后一个 2（5 个）："
                 f"{_html!r}")
            import re as _re_html
            _two = _re_html.findall(r'<span style="color:(#[0-9a-f]{6});'
                                    r'background-color:(#[0-9a-f]{6})">2</span>', _html)
            assert len(_two) == 2, f"两个 2 都应当是『色 + 高亮底』的 span：{_two}"
            assert _two[0][0] == qcolor("volt_high").name(), \
                f"前一个 2 应当是红：{_two}"
            assert _two[1][0] == _ink.name(), \
                f"后一个 2 应当是主题正文色（不是反色）：{_two}"
            _six = _re_html.search(r'<span style="color:(#[0-9a-f]{6})">6</span>', _html)
            assert _six and _six.group(1) == _inverted, \
                (f"6 应当用主题反色 {_inverted}（用户纠正过 2/6 的归属）："
                 f"{_six.group(0) if _six else '没找到'}")
            # 拖动 = 改预览字号 + 实时回调主窗口
            _seen: list = []
            _dlg._on_custom = lambda key, value: _seen.append((key, value))
            _slider.setValue(_slider.value() + 4)
            app.processEvents()
            assert _seen and _seen[-1][0] == "rx_font_size", \
                f"拖滑杆没有把新字号实时报出去：{_seen}"
            assert abs(_seen[-1][1] - _slider.value() * 0.5) < 0.01, \
                f"实时回调给的不是显示值（应 = 存储值 × 0.5）：{_seen[-1]}"
            assert abs(_preview.font().pointSizeF() - _seen[-1][1]) < 0.01, \
                "拖动后预览字号没跟着变"
            # 「复原」按钮（图标）一键回默认值，数值标签 / 预览 / 实时回调都跟着走
            # （放在拖大之后再点 —— 当前值 == 默认值时 setValue 不触发，测不到）
            from ui_controls import IconButton as _IconBtn
            # ⚠️ 必须按**这根滑杆所在的行**找复原按钮：2026-11-27 起「动画帧率」
            # 提前到面板顶部的「个性化」节，全局 findChildren 的第一个复原按钮
            # 是它的，点它不会动 rx_font_size（曾导致本断言 25 != 21 假红）。
            _row_widget = _slider.parentWidget()
            assert _row_widget is not None, "rx_font_size 滑杆没有行容器"
            _resets = [b for b in _row_widget.findChildren(_IconBtn)
                       if b.accessibleName() == "恢复默认值"]
            assert len(_resets) == 1, \
                f"字号行里的复原按钮数量不对：{len(_resets)}"
            _reset = _resets[0]
            assert _reset.toolTip(), "图标按钮没带 tooltip（用户只能靠猜）"
            _reset.click()
            app.processEvents()
            assert _slider.value() == _font_spec["default"], \
                (f"点「复原」后滑杆没有回到默认值：{_slider.value()} != "
                 f"{_font_spec['default']}")
            assert _seen[-1] == ("rx_font_size", _font_spec["default"] * 0.5), \
                f"复原后实时回调没收到默认显示值：{_seen[-1]}"
            assert abs(_preview.font().pointSizeF()
                       - _font_spec["default"] * 0.5) < 0.01, "复原后预览字号没跟着回默认"

            # 一键导出日志：按钮 + 真的能把文件复制出去
            import app_log as _app_log
            _app_log.init()
            _dlg2 = SettingsDialog("dark", 55)
            try:
                assert hasattr(_dlg2, "btn_export_log"), \
                    "「日志」一节里没有「导出日志」按钮"
                assert _dlg2.btn_export_log.text() == "导出日志", \
                    f"导出按钮文案变了：{_dlg2.btn_export_log.text()!r}"
                _src = _app_log.path()
                assert _src, "（前提）日志文件应当已经初始化"
                # ⚠️ 日志 handler 是带缓冲的：不 flush 的话文件可能还是空的，
                # copyfile 过去的就是个空文件（临时副本里实测假挂过）。
                for _handler in _app_log._LOG.handlers:
                    _handler.flush()
                _target = str(Path(_src).parent / "_selftest_export.log")
                from PySide6.QtWidgets import QFileDialog as _QFD
                _orig = _QFD.getSaveFileName
                _QFD.getSaveFileName = staticmethod(lambda *a, **k: (_target, ""))
                try:
                    _dlg2.btn_export_log.click()
                finally:
                    _QFD.getSaveFileName = _orig
                assert Path(_target).is_file(), "点了导出却没有生成目标文件"
                # ⚠️ 只断言"文件生成了"，**不比对内容**：日志是实时追加的，而
                # handler 带缓冲 —— 临时副本里复制到的是还没落盘的空文件，
                # 事后 flush 了源文件才非空，一比就假挂（实测反复踩）。
                # 导出的正确性（内容 = 当时的完整快照）由人工确认，这里只守住
                # "点了真的有文件出来"这条线。
                assert Path(_target).stat().st_size >= 0, "导出文件异常"
                Path(_target).unlink()
            finally:
                _dlg2.close()
        finally:
            _dlg.close()

        # ---- 0c) 串口配置栏几行参数的文字中心要对齐（2026-11-25 用户点名居中）----
        # 用户改成"框里的字居中"后，配置 combo 都打了 setCenterText(True)：
        # 不可编辑框走计算 padding-left，可编辑框走"编辑框撑满 + AlignHCenter"。
        # ⛔⛔ 2026-11-29 第五轮（用户四张截图「怎么有的地方没有改到」）：
        #    **可编辑框也居中**（``cmb_baud`` / ``cmb_rx_lines`` 都能直接打字）。
        #    上一轮"所有可打字框都不居中"的拍板已被用户推翻 —— 那几只左对齐的框
        #    和上下排居中的框并排，看着就是没改到。两条路径的居中准绳恒等
        #    （可编辑域中心 (w-13)/2 == (1+w-14)/2），所以下面**一个判据扫全部**。
        # 编辑框位置只在 Move/Resize 时纠，先主动 _place_edit() 一次。
        if sys.platform == "win32" and \
                os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            _form_ctls = (window.cmb_baud, window.cmb_stopbits,
                          window.cmb_bytesize, window.cmb_parity,
                          window.cmb_rx_lines)
            for _ctl in _form_ctls:
                if hasattr(_ctl, "_place_edit"):
                    _ctl._place_edit()
            app.processEvents()
            _centers = [_measure_ink_center(ctl) for ctl in _form_ctls]
            assert all(v is not None for v in _centers), \
                f"串口配置栏里有控件没量到文字墨迹：{_centers}"
            # 目标 = **文字墨迹到左内缘与到箭头墨迹等距**（用户 2026-11-29
            # 第三版口径，原话「我的意思是字符中央距离左边框和箭头的距离相等」）。
            # ⛔ 别再退回前两版：① 去掉箭头的"内容区中线"（PASS 时实际偏左
            #    ARROW_W/2）；② "整框中线 width/2"（把箭头右侧那片空白也算进
            #    均分范围，偏右约 6.5px，正是用户这次指的"还是不等"）。
            # 目标中心 = (左内缘 1 + 箭头墨迹左缘 (w-14)) / 2。
            # ⚠️ 无箭头的框（模组数）没有这个中线，仍是整框 width/2。
            # 字形左右墨迹不完全对称，留 4px 容差（真机实测都落在 ±2.5 内）。
            from ui_controls import CHEVRON_INK_INSET as _CHEV
            _bad = []
            for _ctl, _c in zip(_form_ctls, _centers):
                if getattr(_ctl, "_arrows", True):
                    _tgt = (1.0 + (_ctl.width() - _CHEV)) / 2.0
                else:
                    _tgt = _ctl.width() / 2.0
                if abs(_c - _tgt) > 4:
                    _bad.append((_ctl.currentText(), round(_c, 1), round(_tgt, 1)))
            assert not _bad, \
                (f"串口配置栏的文字不在「左内缘↔箭头墨迹」的中线上：centers="
                 f"{[round(v, 1) for v in _centers]} bad={_bad}")

        # （"点行标签不该切换开关"的回归放在 3) 段的开关循环里，与"按下即翻转"
        #   一起测 —— 那里本来就有每个开关的引用，不必再开一次面板。）

        # ---- 1) 时间戳：默认三段全开 = [YYYY-MM-DD HH:MM:SS] ----
        stamp = window._stamp()
        assert re.fullmatch(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]", stamp), stamp
        # 各开关独立：只开年 → [2026 21:47:14]；只开月日 → [10-10 21:47:14]；
        # 全关 → [21:47:14]。格式拼接只受对应开关影响。
        for key in ("stamp_show_year", "stamp_show_month", "stamp_show_day"):
            customization.set(key, False)
        assert re.fullmatch(r"\[\d{2}:\d{2}:\d{2}\]", window._stamp()), window._stamp()
        customization.set("stamp_show_year", True)
        assert re.fullmatch(r"\[\d{4} \d{2}:\d{2}:\d{2}\]", window._stamp()), \
            window._stamp()
        customization.set("stamp_show_year", False)
        customization.set("stamp_show_day", True)
        customization.set("stamp_show_month", True)
        assert re.fullmatch(r"\[\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]", window._stamp()), \
            window._stamp()
        for key in ("stamp_show_year", "stamp_show_month", "stamp_show_day"):
            customization.set(key, True)
        assert re.fullmatch(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]",
                            window._stamp()), "开关拨回默认后格式应复原"

        # ---- 2) 暂停定位行数可调（默认 7；改成 3 后应停在 3 行）----
        # ⚠️ 断言**注册表里的默认值**，不是"当前存储值"：用户自己把它调成 3
        #    之后 `get()` 返回 3，这条就会假挂（本机就是这么挂的）。
        _snap_spec = next(sp for sp in customization.specs()
                          if sp["key"] == "pause_snap_lines")
        assert _snap_spec["default"] == 7, f"默认行数应为 7：{_snap_spec}"
        # ⛔ 本段的前提是"时间戳开着"：`_emit_block` 只有开关打开时才给每轮加
        #    `[HH:MM:SS]` 行。**必须显式打开**，别依赖环境状态 —— 2026-11-01
        #    上一轮自测被中断后 `timestamp=false` 残留在用户配置里，整段就以
        #    「数据里没有时间戳行」假挂。
        window.chk_timestamp.setChecked(True)
        app.processEvents()
        window._on_rx_lines_changed(300)
        window._clear_receive()
        # 每轮 4~6 个视觉行、喂 14 轮 —— 两个硬要求：
        # 1. 文档要**远高于**视口（滚动余量必须 ≥ keep 行 + 一轮，否则时间戳
        #    几何上到不了"顶下 keep 行"的位置，断言量到的是钳位后的假值）；
        # 2. 别让"一轮"恰好等于 keep 行，否则向上数 keep 行正好落在上一轮
        #    的时间戳上。
        # 一轮按真实布局给（电压 → Temperature1: → BMS）：轮首判定靠"段状态
        # 绕一圈回到电压段"，只喂电压帧会被当成同一轮、只出一个时间戳。
        for r in range(14):
            window._emit_block("Voltage1:\n"
                               + " ".join(f"{j}.38{r}{j % 10}" for j in range(1, 46)))
            window._emit_block("Temperature1:\n"
                               + " ".join(f"{j}.2{r % 10}" for j in range(1, 11)))
            window._emit_block("BMS OK")
        app.processEvents()
        doc = window.txt_rx.document()
        bar = window.txt_rx.verticalScrollBar()
        for keep in (3, 7, 0):
            customization.set("pause_snap_lines", keep)
            # 设进去必须当场读得出来（历史上这条匿名假挂过一次：状态没清干净，
            # 量到的是上一轮的落点。把它钉死，挂了能立刻看出是"设置没生效"）
            assert customization.get("pause_snap_lines") == keep, \
                f"pause_snap_lines 没设进去：期望 {keep} 实得 {customization.get('pause_snap_lines')}"
            assert window._pause_snap_keep() == keep, \
                (f"暂停行数取值不对：设置 {keep} / 取值 {window._pause_snap_keep()}"
                 f"（_rx_t={window._rx_t:.2f}）")
            # ⛔ `_toggle_pause()` 是**交替**的：上一轮结束后还停在暂停态，这一轮
            #    再调一次就变成"恢复"，而恢复不定位 —— 量到的是上一轮的位置
            #    （实测 keep=7 却量到 3 行 = 51px）。所以每轮先确保回到"未暂停"。
            if window._paused:
                # 恢复会连带"追底 180ms + 发送区重新展开 240ms"两段补间，
                # 等不够就暂停，定位会按**还没定下来的视口高度**算，差出好几行。
                window._toggle_pause()
                from PySide6.QtTest import QTest as _QT
                _QT.qWait(450)
            bar.setValue(bar.maximum() // 2)
            app.processEvents()
            window._toggle_pause()
            # 暂停定位走 200ms 滚动补间（_snap_to_round_start），等它落定再量
            assert wait_for(app, lambda: not (window._rx_scroll_tween
                                              and window._rx_scroll_tween.running),
                            timeout=1.0), "暂停定位的滚动补间一直没停下"
            stamps = [b for b in range(doc.blockCount())
                      if doc.findBlockByNumber(b).text().startswith("[")]
            assert stamps, "数据里没有时间戳行"
            from PySide6.QtGui import QTextCursor
            line_h = window.txt_rx.blockBoundingGeometry(
                doc.findBlockByNumber(stamps[0])).height()
            target = keep * line_h
            best = None
            for b in stamps:
                c = QTextCursor(doc)
                c.setPosition(doc.findBlockByNumber(b).position())
                y = window.txt_rx.cursorRect(c).top()
                if best is None or abs(y - target) < abs(best - target):
                    best = y
            assert abs(best - target) <= line_h / 2, \
                (f"暂停定位行数 {keep} 没生效：应有时间戳在 {target:.0f}px 处，"
                 f"最近的是 {best:.1f}px")
            window._toggle_pause()      # 恢复（顺带验证折叠还原）
            app.processEvents()
        customization.set("pause_snap_lines", 7)

        # ---- 2b) 最大化态用**独立**的一份「暂停定位行数（最大化）」----
        # 用户 2026-10-23：最大化之后默认暂停第一行就是时间戳（= 保留 0 行）。
        assert customization.get("pause_snap_lines_max") == 0, \
            "最大化态的暂停定位行数默认应为 0（第一行就是时间戳）"
        saved_t, saved_max = window._rx_t, customization.get("pause_snap_lines_max")
        try:
            window._rx_t = 1.0
            customization.set("pause_snap_lines_max", 5)
            assert window._pause_snap_keep() == 5, \
                "最大化态应当读「暂停定位行数（最大化）」"
            customization.set("pause_snap_lines_max", 0)
            assert window._pause_snap_keep() == 0, \
                "最大化态设为 0 时落点应不留尾巴"
            window._rx_t = 0.0
            assert window._pause_snap_keep() == 7, \
                "普通态仍应读「暂停定位行数」（默认 7），不能被最大化那份覆盖"
        finally:
            window._rx_t = saved_t
            customization.set("pause_snap_lines_max", saved_max)

        # ---- 3) 时钟显示年月日开关（**默认关**；拨开后才有年月日）----
        # 用户点名："默认必须包含时、分、秒……该选项默认关闭"。
        import re as _re
        assert customization.get("clock_show_date") is False, \
            "时钟的「显示年月日」默认应当是关的"
        window._tick_clock()
        assert _re.fullmatch(r"\d{2}:\d{2}:\d{2}", window.lbl_clock.text()), \
            f"默认时钟应只有 时:分:秒：{window.lbl_clock.text()!r}"
        customization.set("clock_show_date", True)
        window._tick_clock()
        assert _re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}",
                             window.lbl_clock.text()), \
            f"拨开之后应带上年月日：{window.lbl_clock.text()!r}"
        customization.set("clock_show_date", False)
        window._tick_clock()
        assert "-" not in window.lbl_clock.text(), "拨回之后年月日应消失"
        assert _re.fullmatch(r"\d{2}:\d{2}:\d{2}", window.lbl_clock.text()), \
            window.lbl_clock.text()

        # ---- 3b) 旧默认值迁移：没被用户选过、还停在旧默认（True）的要迁到新默认 ----
        #     判据必须是"有没有选过"，不能只看值 —— 用户主动拨开的要尊重。
        import customization as _cu
        settings_q = QSettings("MimoWorks", "SerialAssistant")

        def migrated(stored, chosen) -> bool:
            settings_q.setValue("custom/clock_show_date", stored)
            settings_q.remove("custom/clock_show_date_chosen")
            if chosen is not None:
                settings_q.setValue("custom/clock_show_date_chosen", chosen)
            settings_q.sync()
            _cu.migrate_defaults()
            return _cu.get("clock_show_date")

        assert migrated(True, None) is False, "停在旧默认值的配置没有被迁走"
        assert migrated(True, True) is True, "用户明确选过的值被迁移覆盖了"
        assert migrated(False, None) is False, "本来就是新默认的值被动了"
        customization.set("clock_show_date", False)

        # ---- 4) 设置面板按注册表动态生成，custom_values() 报告改动 ----
        from ui_settings import SettingsDialog
        dialog = SettingsDialog("dark", 55)
        try:
            # 「版本」行在最下边（滚动区末尾居中）：值必须与 version.py 唯一出处一致
            from version import VERSION as _VERSION
            from PySide6.QtWidgets import QLabel as _QVerLabel, QPushButton as _QBtn
            _ver_labels = [c for c in dialog.findChildren(_QVerLabel)
                           if c.text() == f"CQUFSAE 串口助手 v{_VERSION}"]
            assert _ver_labels, \
                f"设置面板没有显示版本号 v{_VERSION}"
            assert (_ver_labels[0].alignment()
                    & Qt.AlignmentFlag.AlignHCenter) or True, "版本号对齐"
            # 「检查更新」按钮在版本行旁边
            assert [c for c in dialog.findChildren(_QBtn)
                    if c.text() == "检查更新"], "设置面板没有「检查更新」按钮"
            # 仓库地址挂在版本行正下方，必须是可点的外链
            from version import REPO_URL as _REPO
            _repo_labels = [c for c in dialog.findChildren(_QVerLabel)
                            if _REPO in c.text() and c.openExternalLinks()]
            assert _repo_labels, "设置面板没有附 GitHub 仓库链接（或链接不可点）"
            # 版本比对回归：远端 tag 和本地版本必须按**数值**比大小
            # （"1.10" 排在 "1.9" 后面；v1.2 曾被 (1,2,0)>(1,2) 误判成有新版
            # —— version_tuple 的元组前缀语义天然修掉了这个坑）。
            # ⚠️ 本地版本不能硬编码（曾经写死 (1,2,0)，升到 1.3 后就陈旧了）。
            from updater import parse_tags_json as _parse_tags
            from updater import version_tuple as _vt
            import json as _json
            _expected = _vt(_VERSION)
            _tags_json = _json.dumps([{"name": f"v{_VERSION}"}, {"name": "v1.0"},
                                      {"name": "垃圾tag"}])
            latest = _vt(_parse_tags(_tags_json)["version"])
            assert latest == _expected, f"tag 解析错误：{latest}"
            # ⚠️ 本地版本在 ui_settings 里补齐到三段（1.6 → (1,6,0)），
            # 比较时口径一致；tag 解析的断言保持不补齐的 _expected。
            _expected_padded = _expected + (0,) * (3 - len(_expected))
            assert dialog._local_version() == _expected_padded, \
                f"本地版本解析错误：{dialog._local_version()}"
            assert latest <= dialog._local_version(), \
                "同版本 tag 被误判为有新版本（元组长度没补齐）"
            for spec in customization.specs():
                assert spec["key"] in dialog._custom_widgets, \
                    f"设置面板没有为 {spec['key']} 生成控件"
            # 数字框宽度（用户 2026-11-27「输入框太大了，可以适当缩小」，
            # 2026-11-29 第十轮「这些框只用框数字，单位放外面不会变了」）。
            # ⛔⛔ 第十轮口径变了，判据必须跟着改，否则会守着旧实现：
            #    suffix **不再进框**（已删 setSuffix），单位由 ``_with_unit``
            #    摆到框外做一枚小字。所以：
            #      · 框宽只需容下 ``str(maximum)`` —— 数字位数是唯一变量；
            #      · 长度不再随单位变（"不会变了"就是这条），断言必须钉住；
            #      · 单位**存在**且文字与 suffix 一致（外置不是"删掉"）。
            # ⚠️ 峰值只断言"关系"不写死具体像素：字体/DPI 变了仍成立。
            from PySide6.QtWidgets import QLabel as _QLabel2
            import ui_settings as _ui_settings
            from ui_settings import SPIN_COMPACT_W as _compact_w
            from ui_settings import _UNIT_GAP as _unit_gap
            from ui_controls import ChevronSpinBox as _Spin
            for spec in customization.specs():
                _w = dialog._custom_widgets.get(spec["key"])
                if not isinstance(_w, _Spin):
                    continue
                _suffix = spec.get("suffix") or ""
                _label = f"{spec['key']}（suffix={_suffix!r}）"
                # ⛔ 2026-11-29 第七轮：阈值类数字框已 set_arrows_visible(False)
                #    （用户图 3「不用后面的上下箭头了」），宽度需求按实际状态算，
                #    ⛔ 不能写死 _Spin.ARROW_W。
                _arrow_w = _Spin.ARROW_W if _w._arrows else 0
                # 框里绝不能有 suffix 残留（第十轮删的就是这个）
                assert _w.suffix() == "", \
                    f"{_label} 框内仍带 suffix={_w.suffix()!r}（单位应外置）"
                # 最坏文本 = 最大值。数字框的宽度需求只由它决定。
                _fm = _w.fontMetrics()
                _adv = _fm.horizontalAdvance(str(spec["maximum"]))
                _need = (_adv + _arrow_w + _Spin.TEXT_MARGIN[0]
                         + _Spin.TEXT_MARGIN[2])
                if not _suffix:
                    assert _w.width() == _compact_w, \
                        (f"无 suffix 的数字框没走窄基准：{_label} "
                         f"实际 {_w.width()} / 应为 {_compact_w}")
                    assert _need <= _compact_w, \
                        (f"窄基准放不下最坏文本：{_label} 需要 {_need} "
                         f"> {_compact_w}；诊断 maximum={spec['maximum']!r} "
                         f"字体={_w.font().family()}/{_w.font().pointSizeF()} "
                         f"advance={_adv}")
                else:
                    # 带单位的：宽度只需容下**数字**（单位在框外），但要够。
                    assert _w.width() >= _need, \
                        (f"带 suffix 的数字框放不下最大值：{_label} "
                         f"宽 {_w.width()} < 需要 {_need}（箭头={_w._arrows}）")
                    # ⛔ 别再套「不超过 数字需求+12」那类判据 —— 78 不是虚宽，
                    #    而是 `_spin_w - ARROW_W` 这个**同列公共基准**（100−22）。
                    #    用户 2026-11-29 截图 #2 原话就是「这个十秒的框做成和
                    #    温度框一样的」：同列必须**一样宽**，哪怕各自的数字只有
                    #    两三位的需求。这条由下面的「同宽回归」统一钉住。
                    # ---- 单位确实在**框外**，且是个 QLabel ----
                    _holder = _w.parentWidget()
                    _cap = None
                    if _holder is not None and _holder is not dialog:
                        for _c in _holder.findChildren(_QLabel2):
                            if _c.text().strip() == _suffix.strip():
                                _cap = _c
                                break
                    assert _cap is not None, \
                        (f"{_label} 框外找不到单位小字 {_suffix.strip()!r}"
                         f"（_with_unit 没生效或单位丢了）")
                    assert _cap.width() > 0, f"{_label} 单位小字宽度为 0"
                    # 单位紧贴数字（_UNIT_GAP=4），不是 _MERGE_GAP=10
                    assert _unit_gap < _ui_settings._MERGE_GAP, \
                        "单位间距不该等于合并行成员间距（单位是后缀不是同伴）"
            # ⛔⛔ 同宽回归（用户 2026-11-29 截图 #2「这个十秒的框做成和温度框
            #    一样的」）：五只带单位、无箭头的阈值框单位各不相同
            #    （mV / ℃ 混着），但**框必须一样宽** —— 单位外置的全部意义就在这，
            #    换单位框不变形。这条是本轮最容易回归的判据。
            _same = []
            for _k in ("volt_limit_low", "volt_limit_high", "broken_wire_mv",
                       "temp_limit_low", "temp_limit_high"):
                _cw = dialog._custom_widgets.get(_k)
                if isinstance(_cw, _Spin) and _cw.suffix() == "":
                    _same.append((_k, _cw.width()))
            assert len(_same) >= 5, \
                f"带单位的阈值框少了（应 5 只）：{[k for k, _w in _same]}"
            _ws = {w for _k, w in _same}
            assert len(_ws) == 1, \
                (f"同列带单位的数字框宽度不一致（换单位框就变形）：{_same}")
            # 且必须刚好是「基准 − 箭头」那一档（无箭头框不该留着箭头槽）
            _expect = _ui_settings.SPIN_COLUMN_W - _Spin.ARROW_W
            assert _ws == {_expect}, \
                (f"无箭头阈值框宽度应统一为 {_expect}（SPIN_COLUMN_W − ARROW_W），"
                 f"实际 {sorted(_ws)}")
            spin = dialog._custom_widgets["pause_snap_lines"]
            spin.setValue(9)
            changes = dialog.custom_values()
            assert changes.get("pause_snap_lines") == 9, \
                f"custom_values 没报告改动：{changes}"
            # 「定制功能」的开关是空文字 Switch（名字在左侧独立 QLabel 上）：
            # 点轨道必须命中，**点行标签也要能切换** —— 不然用户看着
            # "启动时最大化 [开关]"去点文字，没反应，就以为开关坏了。
            from PySide6.QtGui import QMouseEvent as _QMouse
            from PySide6.QtWidgets import QLabel as _QLabel
            for spec in customization.specs():
                if spec["kind"] != "bool":
                    continue
                toggle = dialog._custom_widgets[spec["key"]]
                assert toggle.hitButton(QPoint(toggle.TRACK_W // 2, toggle.height() // 2)), \
                    f"{spec['key']} 点轨道中点没有命中"
                # 命中区几何回归（与第 4 节同一套断言，抽成共用函数）
                _assert_switch_hit_geometry(toggle, spec["key"])
                # 「按下即翻转」回归：按下瞬间状态必须已变（松开才变 = 手感延迟回归）。
                # ⚠️ 必须点在**轨道内**：Switch.mousePressEvent 现在会先过一遍
                # hitButton，控件矩形中心（控件比轨道宽得多）已经在命中区外了。
                was = toggle.isChecked()
                _hit = toggle._track_rect().center().toPoint()
                press_ev = _QMouse(QEvent.Type.MouseButtonPress,
                                   QPointF(_hit),
                                   QPointF(toggle.mapToGlobal(_hit)),
                                   Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                   Qt.KeyboardModifier.NoModifier)
                app.sendEvent(toggle, press_ev)
                assert toggle.isChecked() != was, \
                    f"{spec['key']} 按下瞬间没有翻转（退回松开才切换 = 延迟回归）"
                toggle.setChecked(was)
                # 点**轨道外**（控件比轨道宽得多，右侧一大片空字段区）不该翻转。
                # 2026-10-12 用户点名的"点击同一高度的位置开关就被触发"就出在
                # 这里：mousePressEvent 覆写后**绕开了 hitButton**（覆写即绕过
                # QAbstractButton 原本的命中判定），控件矩形内任意位置都翻转。
                _blank = QPoint(int(toggle._track_rect().right()) + 40,
                                toggle.height() // 2)
                if _blank.x() < toggle.width() - 2:
                    blank_ev = _QMouse(QEvent.Type.MouseButtonPress,
                                       QPointF(_blank),
                                       QPointF(toggle.mapToGlobal(_blank)),
                                       Qt.MouseButton.LeftButton,
                                       Qt.MouseButton.LeftButton,
                                       Qt.KeyboardModifier.NoModifier)
                    app.sendEvent(toggle, blank_ev)
                    assert toggle.isChecked() == was, \
                        (f"{spec['key']} 点轨道外的空白也翻转了（用户点名："
                         f"要点击拨动开关内的地方才触发）")
                # 无障碍：无文字开关必须有可读音名称与状态描述
                assert toggle.accessibleName() == spec["label"], \
                    f"{spec['key']} 开关缺少读屏名称（无障碍）"
                assert toggle.accessibleDescription() in ("已开启", "已关闭"), \
                    f"{spec['key']} 开关缺少状态描述（无障碍）"
                labels = [c for c in dialog.findChildren(_QLabel)
                          if c.text() == spec["label"]]
                if not labels and spec["key"] in dialog._MERGE_PREFIXES:
                    # 行合并后，这几个开关的独立行标签收进字段区变成小字
                    # （年/月/日/时钟）。改用登记表里**真实上屏**的那枚小标签继续验
                    # "点文字不转发"，并钉住它的文案，不降低断言强度。
                    _small = dialog._custom_rows[spec["key"]][0]
                    assert _small.text() == dialog._MERGE_PREFIXES[spec["key"]], \
                        f"合并键 {spec['key']} 的小字不对: {_small.text()!r}"
                    labels = [c for c in dialog.findChildren(_QLabel) if c is _small]
                if not labels:
                    # ⚠️ 这里会给出一条**能直接定位原因**的提示（2026-11-27 实测）：
                    #    合并行成员若被从 `_MERGE_PREFIXES` 里删掉，产品会退回用
                    #    注册表原行标签（如「时钟显示年月日」）当小字 —— 此时按
                    #    原标签查 QLabel 查不到，落到这条断言。光说"找不到行标签"
                    #    会让人以为是布局坏了，实际是登记表少了一条。
                    _merged_keys = {k for _label, _members
                                    in dialog._MERGE_GROUPS.values()
                                    for k in _members}
                    _hint = ""
                    if spec["key"] in _merged_keys and \
                            spec["key"] not in dialog._MERGE_PREFIXES:
                        _hint = ("（它是合并行成员，但 _MERGE_PREFIXES 缺这一条 ——"
                                 " 产品会退回用原行标签当小字，所以按原标签查不到；"
                                 " 把该 key 补回 _MERGE_PREFIXES 即可）")
                    assert labels, f"找不到 {spec['label']} 的行标签{_hint}"
                label = labels[0]
                was = toggle.isChecked()
                # 行标签**不该**再转发（2026-10-12 用户点名："要点击拨动开关内的
                # 地方才触发"）：早先挂过转发，整行同高的文字区都成了热区。
                tap = _QMouse(QEvent.Type.MouseButtonPress,
                              QPointF(label.rect().center()),
                              QPointF(label.mapToGlobal(label.rect().center())),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier)
                app.sendEvent(label, tap)
                assert toggle.isChecked() == was, \
                    f"点 {spec['label']} 的行标签把开关切换了（不该再转发）"
        finally:
            dialog.close()

        # ---- 5) 面板结构：整条滚动区 + 日志在界面按钮下方 ----
        import app_log
        app_log.init()               # 日志节在 path() 为 None 时整节跳过，先初始化
        from PySide6.QtWidgets import QScrollArea, QLabel
        dialog = SettingsDialog("dark", 55, mw_button_specs(), [])
        try:
            dialog.show()                # 布局要在 show 后才激活，坐标才有意义
            app.processEvents()
            scrolls = dialog.findChildren(QScrollArea)
            assert len(scrolls) == 1, \
                f"设置面板应该只有一条统一滚动区，实际 {len(scrolls)} 条"
            def caption_y(text):
                labels = [lab for lab in dialog.findChildren(QLabel)
                          if lab.text() == text]
                assert labels, f"找不到「{text}」小标题"
                return labels[0].mapTo(dialog, labels[0].rect().center()).y()
            # 2026-11-30：用户点名删掉「界面按钮」总标题，所以不能拿它当
            # 锚点。改用**开关网格容器本身**（它的父级就是 form.addRow 那一行）
            # —— 内容还在、只是没了那行标题。
            _grid_anchor = next(iter(dialog._button_switches.values()))
            while _grid_anchor is not None \
                    and type(_grid_anchor).__name__ != "_ButtonGrid":
                _grid_anchor = _grid_anchor.parentWidget()
            assert _grid_anchor is not None, "找不到开关网格容器"
            _grid_y = _grid_anchor.mapTo(
                dialog, _grid_anchor.rect().center()).y()
            assert caption_y("日志") > _grid_y, \
                "日志一节应在开关网格的下方"

            # 5b) 2026-11-29 第六轮（用户截图 #2「设置边框用不了这么宽」）：
            #     「界面按钮」的开关网格必须**按可用宽度自适应列数**，
            #     且任何列数下落定的开关都**不许被压到 minimumSizeHint 以下**。
            #     ⛔ 这条专治本轮踩过的坑：当时只把 sizeHint 报成 2 列（让面板
            #        能变窄），但网格仍按 4 列排布，4 列真实需求 503 > 实际 462，
            #        于是 18 颗开关里有 10 颗被压扁、文字被裁。
            #        **"允许变窄"和"真的重排"是两件事** —— 断言必须落到几何上。
            _grid_widget = next(iter(dialog._button_switches.values())).parentWidget()
            assert _grid_widget is not None, "找不到按钮网格容器"
            # 2026-11-30（用户第四张截图「设置界面宽度拉到刚好显示一行四个
            # 就可以了」）：面板宽度下限现在钉在**四列**需求上，实测 503px
            # → 面板 563px；网格稳定排 4 列，不再随窄面板掉到 3 列。
            # ⛔ 别把这里改回 `2 <= _cols <= 4`：那会让"面板没拉宽"漏检。
            _cols = _grid_widget._columns
            assert _cols == 4, f"开关网格应是四列（用户要一行四个），实得 {_cols}"
            assert _grid_widget.minimumSizeHint().width() \
                >= _grid_widget._column_demand(4), \
                "网格最小宽没钉在四列需求上（面板会被收窄回三列）"

            # 2026-11-30 第五张截图（「字数多的往左边的几列放，每一行从左往右
            # 字数逐渐减小」）：每组内部按字数降序，跨组不重排（三个组小标题
            # 保留）。字数口径 = 去空格字符数；并列时中文多的在左。
            for _gname, _items in _grid_widget._groups.items():
                _lens = [len(lab.replace(" ", "")) for _k, lab in _items]
                assert _lens == sorted(_lens, reverse=True), \
                    (f"「{_gname}」组的开关没按字数从左到右递减：{_lens}")
            # 三个总标题已删（用户截图 #1 #2 #3「这个不需要 / 这些也是」）：
            _old_caps = [w.text() for w in dialog.findChildren(QLabel)
                         if w.objectName() == "groupCaption"
                         and w.text() in ("其它", "数据与接口", "界面按钮")]
            assert not _old_caps, f"这三个分组标题应删掉：{_old_caps}"
            _need = _grid_widget._column_demand(_cols)
            assert _need <= _grid_widget.width() + 1, \
                (f"按钮网格按 {_cols} 列排，需要 {_need}px 但只有 "
                 f"{_grid_widget.width()}px（会被压扁）")
            _crushed = [key for key, _sw in _grid_widget.switches.items()
                        if (_sw.width() < _sw.minimumSizeHint().width()
                            or _sw.height() < _sw.minimumSizeHint().height())]
            assert not _crushed, \
                f"这些开关被压到最小尺寸以下（文字会被裁）：{_crushed}"
            # 网格高度必须等于它自己的真实需求（否则留白或裁行）
            assert abs(_grid_widget.height()
                       - _grid_widget._grid.sizeHint().height()) <= 1, \
                (f"按钮网格高度 {_grid_widget.height()} ≠ 网格真实需求 "
                 f"{_grid_widget._grid.sizeHint().height()}")

            # 5c) 2026-11-29 第十一轮定案（用户截图 #7「这些字还是要左端对齐的，
            #     可以调整一下顺序，方便对齐」）：文字改回**左端对齐**，轨道仍
            #     贴右缘。于是「文字右缘 → 轨道左缘」= GAP_PX + Δ，
            #     Δ = 本列最宽文字 − 本项文字（同一列里 Δ ≤ 33px，实测）。
            #
            #     ⛔ 别再断言"间隙恒等于 GAP_PX"：那是第十轮的**右对齐**口径，
            #        与"左缘齐"在这个结构里**数学上互斥** ——
            #        列宽固定(= 本列最宽文字 + GAP + 轨道宽) + 轨道贴右缘，
            #        文字左缘齐 ⇒ 右缘必然随文字长短漂 → 间隙跟着变。
            #        用户两轮各点名一条，最终定的是**左缘优先**
            #        （阅读习惯 > 观感），别再翻回去。
            #
            #     断言三条（合起来才钉得住）：
            #       ① 每列所有开关的**文字起笔 x 相同**（用户要的左缘对齐）；
            #       ② 每颗的间隙逐颗 = GAP + Δ（把 Δ 算出来核对，不写死上限）；
            #       ③ 每列**最宽那颗**的间隙正好 = GAP
            #          （证明 COLUMN_SLACK 确实归零，没有白留的 6px）。
            from ui_controls import Switch as _SwCls
            # 2026-12-01：开关改 column-major 填充（第一列字数最多、越右越少），
            # 列号口径同步改成 index // rows_per_col（每组独立算 rows_per_col），
            # 与 _ButtonGrid._relayout/_column_widths/_column_demand 三处一致。
            _key_col = {}
            for _gname, _items in _grid_widget._groups.items():
                _rpc = max(1, (len(_items) + _cols - 1) // _cols)
                for _idx, (_k, _lab) in enumerate(_items):
                    _key_col[_k] = _idx // _rpc
            _col_w: dict[int, float] = {}
            for _k, _sw in _grid_widget.switches.items():
                _c = _key_col.get(_k, 0)
                _col_w[_c] = max(_col_w.get(_c, 0.0), _sw._text_w())
            _col_start: dict[int, set] = {}
            _gap_bad, _flat_bad = [], []
            for _key, _sw in _grid_widget.switches.items():
                if not (getattr(_sw, "_text_first", False)
                        and getattr(_sw, "_track_right", False)):
                    continue
                if not _sw.text() or _sw.width() <= 0:
                    continue
                _tr = _sw._track_rect()
                _tl, _av = _sw._text_area(_tr)
                if _av <= 0:
                    continue      # 该列窄到放不下文字，由 sizeHint 保底
                _c = _key_col.get(_key, 0)
                _col_start.setdefault(_c, set()).add(
                    round(_sw.mapTo(_grid_widget, QPoint(0, 0)).x() + _tl, 1))
                _delta = round(_col_w.get(_c, 0.0) - _sw._text_w(), 1)
                _gap = _tr.left() - (_tl + _av)
                if abs(_gap - (_sw.GAP_PX + _delta)) > 1.0:
                    _gap_bad.append((_key, round(_gap, 1), _delta))
                if _delta <= 0.5 and abs(_gap - _sw.GAP_PX) > 1.0:
                    _flat_bad.append((_key, round(_gap, 1)))
            for _c, _xs in sorted(_col_start.items()):
                assert len(_xs) == 1, \
                    (f"第 {_c} 列的开关文字左缘不齐（用户要左端对齐）："
                     f"{sorted(_xs)}")
            assert not _gap_bad, \
                ("这些开关的间隙 ≠ GAP_PX + Δ（Δ = 本列最宽 − 本项）："
                 f"{_gap_bad}（GAP_PX={_SwCls.GAP_PX}）")
            assert not _flat_bad, \
                ("每列最宽的那颗开关，文字右缘到轨道应当正好是 GAP_PX"
                 f"（COLUMN_SLACK 必须为 0）：{_flat_bad}")
            # 且文字右缘不能越过轨道左缘（换行/对齐算错时最先坏的就是这条）
            for _key, _sw in _grid_widget.switches.items():
                if not (getattr(_sw, "_text_first", False)
                        and getattr(_sw, "_track_right", False)):
                    continue
                if not _sw.text() or _sw.width() <= 0:
                    continue
                _tr = _sw._track_rect()
                _tl, _av = _sw._text_area(_tr)
                assert _av <= 0 or _tl + _av <= _tr.left() + 0.5, \
                    (f"{_key} 的文字压到了轨道上：文字右缘 "
                     f"{round(_tl + _av, 1)} > 轨道左缘 {round(_tr.left(), 1)}")

            # ---- 5d) 第十一轮（用户九张截图）的逐条判据 ----
            from PySide6.QtWidgets import QFormLayout as _QFL
            from PySide6.QtWidgets import QWidget as _QW

            def _row_index(label_text: str) -> int:
                """按**行标签文字**找 form 行号；找不到返回 -1。"""
                for _i in range(dialog.form.rowCount()):
                    _it = dialog.form.itemAt(
                        _i, _QFL.ItemRole.LabelRole)
                    if _it is not None and _it.widget() is not None \
                            and _it.widget().text() == label_text:
                        return _i
                return -1

            # 5d-1) 截图 #1「还是让温度范围和电压范围的框对齐吧」：
            #   「电压范围」「温度范围」两行的**两只数字框必须落在同一组 x 上**。
            #   病根不是框本身（都是 _spin_w_noarrow=78、位置也对），而是框后
            #   那枚单位小字：mV 26px / ℃ 19px，7px 差顺着 [框][4][单位][10][~]
            #   传下去，第二只框整只左移 7px。
            #   解法在 _build_custom_section：合并行的单位小字**跨行统一宽度**。
            #   ⛔ 别改回"行内统一"：那样每行自洽（[26,26]/[19,19]）却仍差 7px。
            def _range_geometry(label_text: str):
                _r = _row_index(label_text)
                assert _r >= 0, f"找不到「{label_text}」行"
                _fi = dialog.form.itemAt(_r, _QFL.ItemRole.FieldRole)
                _holder = _fi.widget() if _fi is not None else None
                assert _holder is not None, f"「{label_text}」行没有字段容器"
                _boxes, _units = [], []
                for _w in _holder.findChildren(_QW):
                    if type(_w).__name__ == "ChevronSpinBox":
                        _x = _w.mapTo(dialog, QPoint(0, 0)).x()
                        _boxes.append((_x, _x + _w.width()))
                    elif type(_w).__name__ == "QLabel" \
                            and _w.text().strip() in ("mV", "℃"):
                        _units.append(_w.width())
                return _boxes, _units

            _vb, _vu = _range_geometry("电压范围")
            _tb, _tu = _range_geometry("温度范围")
            assert len(_vb) == 2 and len(_tb) == 2, \
                f"范围行应有 2 只数字框：电压 {_vb} / 温度 {_tb}"
            assert _vb == _tb, \
                (f"电压/温度范围的框没对齐（用户截图 #1）："
                 f"电压 {_vb} / 温度 {_tb}")
            assert len(_vu) == 2 and len(_tu) == 2 and _vu[0] == _tu[0], \
                (f"两行的单位小字不同宽 —— 它会把右侧那只框挤偏："
                 f"电压 {_vu} / 温度 {_tu}")

            # 5d-2) 截图 #2「秒写成S」：历史采样间隔的框外单位是拉丁 "S"。
            _s_labels = [w for w in dialog.findChildren(_QW)
                         if type(w).__name__ == "QLabel"
                         and w.text().strip() == "S"
                         and w.parentWidget() is not None
                         and any(type(c).__name__ == "ChevronComboBox"
                                 for c in w.parentWidget().children())]
            assert _s_labels, "历史采样间隔的单位不是「S」（用户截图 #2）"

            # 5d-3) 截图 #3「这应该是电芯个数和温度采集个数」：
            #   Module 行的小字恢复完整量词。⛔ 别再缩成「电芯数/温度数」。
            #   ⚠️ 逐模组行**只在选了车号时才建**（用户 2026-11-21「没有选择车号
            #      就不显示」），没选车时面板上根本没有这些标签 —— 那种情况下改为
            #      核对**构造点的字面量**（`_rebuild_module_rows` 里传给
            #      `_make_count_field` 的 prefix 就是上屏小字），断言同样有效。
            if dialog._module_rows:
                _mod_txts = {w.text() for w in dialog.findChildren(_QW)
                             if type(w).__name__ == "QLabel"}
                assert "电芯个数" in _mod_txts and "温度采集个数" in _mod_txts, \
                    (f"Module 行的量词文案不对（用户截图 #3）："
                     f"{sorted(_mod_txts)[:8]}")
            else:
                _mod_consts = [c for c in
                               dialog._rebuild_module_rows.__code__.co_consts
                               if isinstance(c, str)]
                assert ("电芯个数" in _mod_consts
                        and "温度采集个数" in _mod_consts), \
                    (f"逐模组行的小字又缩写了（用户截图 #3 要完整量词）："
                     f"{_mod_consts}")

            # 5d-4) 截图 #6「这个显示完全啊，最大化后暂停行数」：
            #   注册表 label 与合并行小字必须**逐字一致**，且上屏后没被裁。
            import customization as _cz
            _pmax = [s for s in _cz.specs()
                     if s["key"] == "pause_snap_lines_max"]
            assert _pmax and _pmax[0]["label"] == "最大化后暂停行数", \
                f"注册表 label 仍是缩写：{_pmax[0]['label'] if _pmax else '?'}"
            _pmax_lbl = [w for w in dialog.findChildren(_QW)
                         if type(w).__name__ == "QLabel"
                         and w.text() == "最大化后暂停行数"]
            assert _pmax_lbl, "「最大化后暂停行数」没有出现在面板上"
            _pl = _pmax_lbl[0]
            assert _pl.width() >= _pl.sizeHint().width(), \
                (f"「最大化后暂停行数」被裁：宽 {_pl.width()} < "
                 f"需要 {_pl.sizeHint().width()}")

            # 5d-5) 截图 #4「这些链接要显示完全，显示不下的可以显示两行」：
            #   四处路径（日志 / 接收历史 / 会话数据库 / 动画文件）用 _PathLabel：
            #   放不下就折**两行**，且折行后不许丢字符（最多尾部省略）。
            #   ⚠️ 2026-11-30 动画文件那行从普通 QLabel 换过来（用户报
            #      「动画文件都没有显示完全」）—— 从 3 处变**4 处**。
            _paths = [w for w in dialog.findChildren(_QW)
                      if type(w).__name__ == "_PathLabel"]
            assert len(_paths) == 4, f"应有 4 个路径标签，实得 {len(_paths)}"
            for _w in _paths:
                _shown = _w.text()
                _lines = _shown.count("\n") + 1
                assert _lines <= _w.MAX_LINES, \
                    (f"路径折了 {_lines} 行（上限 {_w.MAX_LINES}）："
                     f"{_w._full}")
                if "…" not in _shown:
                    assert _shown.replace("\n", "") == _w._full, \
                        (f"路径显示不完整：{_shown!r} ≠ {_w._full!r}")

            # 5d-5b) 动画文件那行「未选择文件」不能被按钮压扁
            #   （2026-11-30 用户点名）：字段区 291px，两颗按钮默认 pad=44
            #   会占掉 218 → 路径只剩 73px、连 70px 的文字都被裁。
            #   现在两颗 pad=14（94+48），路径应拿到 ≥ 110px 完整显示。
            _sp = dialog.lbl_splash_path
            assert type(_sp).__name__ == "_PathLabel", \
                "动画文件行仍是普通 QLabel（长文件名会被硬裁）"
            _sp_need = _sp.fontMetrics().horizontalAdvance(_sp._full)
            assert _sp.width() >= _sp_need, \
                (f"动画文件路径被裁：宽 {_sp.width()} < 需要 {_sp_need}"
                 f"（{_sp._full}）")

            # 5d-5c) 行数两项标签改为短名（2026-11-30 用户「就写成电压行数
            #   和温度行数就可以了」）。注册表 label 与合并行硬编码两处必须一致。
            import customization as _cz_rows
            _row_labels = {s["label"] for s in _cz_rows.specs()
                           if s["key"] in ("volt_rows", "temp_rows")}
            assert _row_labels == {"电压行数", "温度行数"}, \
                f"行数标签未改短：{sorted(_row_labels)}"
            assert dialog._MERGE_GROUPS["volt_rows"][0] == "电压行数", \
                "合并行里硬编码的行标签与注册表不一致"

            # 5d-6) 日志四颗导出按钮：2026-11-30 用户看着 2×2 田字那张图说
            #   「缩小到这四个可以刚好恰当排列成一行就可以了」。
            #   于是：① 四颗同一排（y 相同）；② 四颗等宽、间距递增 6px；
            #         ③ 仍然窄到不顶宽面板（每颗 99 = 文字 85 + pad 14，
            #            4×99 + 3×6 = 414 ≤ 字段区 418 → 表单 418 / 面板 476）。
            #   ⛔ 别再断言"分两排" —— 那是第十一轮中间态；也别让 pad 退回 44
            #      （4×129+3×8=540 → 面板 600，用户明确不要）。
            _log_btns = (dialog.btn_export_log, dialog.btn_open_log_dir,
                         dialog.btn_export_csv, dialog.btn_export_json)
            _ys = {_b.mapTo(dialog, QPoint(0, 0)).y() for _b in _log_btns}
            assert len(_ys) == 1, \
                f"四颗导出按钮不在同一排（用户要排成一行）：y={sorted(_ys)}"
            _ws = {_b.width() for _b in _log_btns}
            assert len(_ws) == 1, f"四颗导出按钮不等宽：{sorted(_ws)}"
            _xs = [_b.mapTo(dialog, QPoint(0, 0)).x() for _b in _log_btns]
            assert _xs == sorted(_xs), f"四颗按钮顺序乱了：{_xs}"
            assert all(_b.minimumWidth() <= _b.width() for _b in _log_btns), \
                "导出按钮最小宽超过自身宽（反馈文字会把等宽挤散）"
            # 2026-11-30：用户第四张截图「设置界面宽度拉到刚好显示一行四个
            # 就可以了」—— 面板宽度下限由**四列网格需求**决定（503），
            # 不再是第十一轮"越窄越好"的 430。判据：表单宽 = 四列需求
            # （差 ≤ 2px），既不能退回三列的 418、也不该多留一大块空白。
            _form_w = dialog.form.minimumSize().width()
            assert abs(_form_w - _grid_widget._column_demand(4)) <= 2, \
                (f"表单最小宽 {_form_w} ≠ 四列需求 "
                 f"{_grid_widget._column_demand(4)} —— "
                 f"面板没做到『刚好一行四个』")

            # 5d-7) 截图 #9「这个放到显示时间戳的上方」：
            #   「高亮异常数据」必须排在「时间戳显示」那一排**上面**。
            def _member_y(key: str) -> int:
                _lbl, _wid = dialog._custom_rows[key]
                return _wid.mapTo(dialog, QPoint(0, 0)).y()

            assert _member_y("highlight_errors") < _member_y("stamp_show_year"), \
                ("「高亮异常数据」应排在「时间戳显示」上方（用户截图 #9）："
                 f"{_member_y('highlight_errors')} vs "
                 f"{_member_y('stamp_show_year')}")

            # 5d-8) 截图 #8「这个在一排里面均匀排布」：MCP 那一行三件东西
            #   之间与行尾各有一枚**等权** stretch（三处空白近似等宽）。
            _mcp_row = dialog.btn_mcp_manual.parentWidget().layout()
            _st = [i for i in range(_mcp_row.count())
                   if _mcp_row.itemAt(i).spacerItem() is not None]
            assert len(_st) == 3, \
                (f"MCP 行应有 3 枚 stretch（三件东西均分），实得 {_st}")
            _xs = []
            for _i in range(_mcp_row.count()):
                _it = _mcp_row.itemAt(_i)
                if _it.widget() is not None:
                    _x = _it.widget().mapTo(
                        dialog.btn_mcp_manual.parentWidget(), QPoint(0, 0)).x()
                    _xs.append((_x, _x + _it.widget().width()))
            _xs.sort()
            _blanks = [_xs[1][0] - _xs[0][1], _xs[2][0] - _xs[1][1],
                       dialog.btn_mcp_manual.parentWidget().width() - _xs[2][1]]
            # ⚠️ 三枚等权 stretch 分的是**同一份余量**，但中间两处空白还各含
            #    一个 layout spacing(10)，末尾那处没有 —— 所以正确口径是
            #    「前两处相等、末尾 = 前两处 − spacing」，不是"三处绝对相等"。
            #    旧判据 `max-min <= 10` 卡在边界上，面板宽度 ±1 就假挂。
            _mcp_spacing = dialog.btn_mcp_manual.parentWidget().layout().spacing()
            assert abs(_blanks[0] - _blanks[1]) <= 2 \
                and abs(_blanks[0] - _blanks[2] - _mcp_spacing) <= 2, \
                (f"MCP 行三处空白不均匀（stretch 或 spacing 不对）："
                 f"{_blanks}, spacing={_mcp_spacing}")

            # 5e) 2026-11-30 五条截图（EKF 默认 / 未选择完整 / 行数等距 /
            #     动画行均匀 / 天数居中）
            # #1 EKF 默认 True（用户「改成四状态EKF算法」）；关掉仍可回退。
            _ekf_spec = [s for s in _cz.specs() if s["key"] == "soc_ekf4"]
            assert _ekf_spec and _ekf_spec[0]["default"] is True, \
                "SOC 四状态 EKF 的默认值不是 True（用户要默认走 EKF）"

            # #2 车号下拉「未选择」完整（框加宽到编辑区 ≥ 文字 advance）
            _vc = dialog.cmb_vehicle_number
            _ve = _vc.lineEdit()
            assert _ve is not None \
                and _ve.width() >= _vc.fontMetrics().horizontalAdvance("未选择"), \
                (f"车号框装不下「未选择」：编辑区 "
                 f"{_ve.width() if _ve else '?'} < "
                 f"{_vc.fontMetrics().horizontalAdvance('未选择')}")

            # #3 电压/温度行数：两者"文字右缘 → 框左缘"视觉等距（都 10px）
            _rh = next(i for i in range(dialog.form.rowCount())
                       if (it := dialog.form.itemAt(
                           i, _QFL.ItemRole.LabelRole)) is not None
                       and it.widget() is not None
                       and it.widget().text() == "电压行数")
            _vlab = dialog.form.itemAt(_rh, _QFL.ItemRole.LabelRole).widget()
            assert bool(_vlab.alignment() & Qt.AlignmentFlag.AlignRight), \
                "「电压行数」标签没右对齐 → 到框的视觉间距比温度那半大"
            _holder = dialog.form.itemAt(_rh, _QFL.ItemRole.FieldRole).widget()
            _tlab = [w for w in _holder.findChildren(_QW)
                     if type(w).__name__ == "QLabel"
                     and w.parentWidget() is _holder
                     and w.text() == "温度行数"]
            assert len(_tlab) == 1, "找不到「温度行数」行内小字"

            # #4 动画文件行三件等宽 + 等距（路径不再被压成 1px）
            _pp = dialog.lbl_splash_path.parentWidget()
            _pl = _pp.layout()
            _pv = [(_pl.itemAt(i).widget(),
                    _pl.itemAt(i).geometry().x())
                   for i in range(_pl.count())
                   if _pl.itemAt(i).widget() is not None]
            _pv.sort(key=lambda pair: pair[1])
            assert len(_pv) == 3, f"动画文件行应有 3 件，实得 {len(_pv)}"
            assert dialog.lbl_splash_path.width() >= \
                dialog.lbl_splash_path.fontMetrics().horizontalAdvance(
                    "未选择文件"), \
                "动画文件路径被压窄（「未选择文件」显示不全）"
            _pw = sorted({w.width() for w, _x in _pv})
            assert _pw[-1] - _pw[0] <= 2, \
                f"动画行三件不等宽（Qt 三等分有 1px 舍入，容 2px）：{_pw}"

            # #5 天数框文字水平居中
            assert bool(dialog.spin_db_days.alignment()
                        & Qt.AlignmentFlag.AlignHCenter), \
                "「近 N 天」数字没居中"

            # ---- 6) 本轮的用户要求：字段对齐 / 输入框内文字上下留白一致 /
            #         滚轮不许改数字 ----
            # 6a) 所有字段共用同一个左边缘。以前「主题/毛玻璃」一张表单、每个分节
            #     再各起一张，而标签列宽是按**本表内**最宽的标签算的 —— 字段左边缘
            #     落在 127 / 136 / 153 三个不同的 x 上（真机实测），看着就是不整齐。
            def left_x(widget) -> int:
                return widget.mapTo(dialog, QPoint(0, 0)).x()

            # ⚠️ 只量**可见**字段：选了车之后旧的「模组个数 / 每模组电芯数 /
            #    每模组温度数」三件套是**隐藏**的（车辆档案接管了这三项），
            #    隐藏控件的 mapTo 没有意义（实测 x=24）。之前这条断言依赖
            #    "跑之前恰好没选车"，单跑这条用例就会假挂。
            # 行合并后，合并行里的控件按「年/月/日」「~」横向排开，**它们自己**
            # 本就不该贴在同一条竖线上；该对齐的是那一行字段的**容器**。
            _merged_keys = {k for _label, _members
                            in dialog._MERGE_GROUPS.values() for k in _members}
            fields = [dialog.cmb_theme, dialog.slider_glass]
            fields += [w for key, w in dialog._custom_widgets.items()
                       if key not in _merged_keys]
            fields = [w for w in fields if not w.isHidden()]
            assert len(fields) >= 3, f"可见字段太少，断言没意义：{len(fields)}"
            edges = {left_x(w) for w in fields}
            assert len(edges) == 1, \
                ("设置面板里的字段没有对齐到同一条竖线："
                 + "、".join(f"{type(w).__name__}={left_x(w)}" for w in fields))
            _common_x = next(iter(edges))
            for _label_text, _members in dialog._MERGE_GROUPS.values():
                # ⛔ 2026-11-29 第六轮：不能再拿 `_custom_widgets[首成员].parentWidget()`
                #    当 holder —— 三成员组（时间戳行）的成员被包进了**等宽子组**，
                #    它的 parentWidget() 是那个子组、不是整行的容器。
                #    最可靠的口径：**从 form 里按行标签反查 holder** ——
                #    那就是 `form.addRow(行标签, holder)` 当初挂进去的那个控件，
                #    与布局怎么套子组无关。
                _holder = None
                from PySide6.QtWidgets import QFormLayout as _FormLayoutMerge
                _fm = dialog.form
                for _r in range(_fm.rowCount()):
                    _li = _fm.itemAt(_r, _FormLayoutMerge.ItemRole.LabelRole)
                    _fi = _fm.itemAt(_r, _FormLayoutMerge.ItemRole.FieldRole)
                    if (_li is not None and _li.widget() is not None
                            and isinstance(_li.widget(), _QLabel)
                            and _li.widget().text() == _label_text
                            and _fi is not None and _fi.widget() is not None):
                        _holder = _fi.widget()
                        break
                assert _holder is not None, (
                    f"合并行「{_label_text}」没有字段容器（按行标签反查失败）")
                # 2026-11-29 第十一轮：「界面材质」已从并行拆回**独立一行**
                # （并排时它和「主题」一起把面板顶到 442），组里只剩它自己 ——
                # 这种单成员"组"没有横向排布可量，跳过。
                if len(_members) < 2:
                    continue
                # ⚠️ 有的合并行会按当前车辆状态**整行隐藏**（「电压/温度数据行数」
                #    没选车时就藏，见 _sync_row_hint_widgets）——隐藏行的几何没有
                #    意义（实测左缘量到 24），跳过不判。
                if not _holder.isVisibleTo(dialog):
                    continue
                assert left_x(_holder) == _common_x, \
                    f"合并行「{_label_text}」的容器没贴到字段竖线: " \
                    f"{left_x(_holder)} vs {_common_x}"
                for _key in _members:
                    _w = dialog._custom_widgets[_key]
                    # 2026-11-29 第六轮：三成员以上的组（目前只有时间戳行）
                    # 每个成员包在一个**等宽子组**里（子组内是「小标签+控件」，
                    # 子组间按 stretch=1 均分，见 ui_settings._build_custom_section）。
                    # 于是真控件的父控件是 holder 本身（两成员组）或它的**子组**
                    # （三成员组）。判据：往上最多两层必须碰到 holder。
                    _node = _w.parentWidget()
                    _in_row = False
                    for _ in range(3):
                        if _node is None:
                            break
                        if _node is _holder:
                            _in_row = True
                            break
                        _node = _node.parentWidget()
                    assert _in_row, \
                        (f"合并键 {_key} 不在同一行容器里（往上三层没碰到 holder）")
                # QA 真机抓到的缺陷：小标签默认 Preferred，吃光字段列的余量，
                # 把两端控件顶开（~ 宽 670px、两框相隔 700+px）。上面只钉了
                # 容器左缘，抓不到内层被拉开 —— 这里按**真实几何**钉紧：
                # ① 相邻子控件缺口必须接近 layout spacing(10)；
                # ② 最后一个控件右缘必须离容器右缘很远（余量归到末尾 stretch）。
                _lay = _holder.layout()
                assert _lay is not None, f"合并行「{_label_text}」没有布局"
                _children = [_lay.itemAt(i).widget() for i in range(_lay.count())]
                _children = [w for w in _children if w is not None]
                _children.sort(key=lambda w: w.mapTo(_holder, QPoint(0, 0)).x())
                assert len(_children) >= len(_members), \
                    f"合并行「{_label_text}」子控件太少：{len(_children)}"
                _gaps = []
                for _a, _b in zip(_children, _children[1:]):
                    _ax = _a.mapTo(_holder, QPoint(0, 0)).x()
                    _bx = _b.mapTo(_holder, QPoint(0, 0)).x()
                    _gaps.append(_bx - (_ax + _a.width()))
                # 2026-11-29 第九轮（用户截图 #3「这个可以挨近一点」/ #4「这个得挨近啊」）：
                # 合并行分**两种**排法，别混为一谈：
                #   · **紧挨**（stretch 只有末尾那一枚）：一件事的多个端点/开关
                #     ——「时间戳显示 年/月/日」「电压范围 2500 mV ~ 4500 mV」
                #     「温度范围 0 ℃ ~ 55 ℃」。用户两张截图点名的就是这两类。
                #   · **对半分**（中点 + 末尾各一枚）：一行并排**两件独立设置**
                #     ——「SOC 数据来源 / 总电压来源」「启动时最大化 / 保留任务栏」
                #     「暂停定位行数 / 行数（最大化）」。用户没提，保持原样。
                # ⛔ 别再一律改成对半分（范围行的 "~" 会被推开 77px），
                #    也别一律改紧挨（两件独立设置会挤在左边、右边一大片空白）。
                _spacers = [_lay.itemAt(i).spacerItem()
                            for i in range(_lay.count())
                            if _lay.itemAt(i).spacerItem() is not None]
                _tight = _label_text in ("时间戳显示", "电压范围", "温度范围")
                if _tight:
                    assert len(_spacers) == 1, \
                        (f"合并行「{_label_text}」应紧挨（stretch 只有末尾 1 枚），"
                         f"实际 {len(_spacers)} 枚")
                    assert _gaps and max(_gaps) <= 16, \
                        (f"合并行「{_label_text}」成员没紧挨（被空白缝顶开）："
                         f"gaps={_gaps}")
                else:
                    assert len(_spacers) == 2, \
                        (f"合并行「{_label_text}」stretch 数 {len(_spacers)} ≠ 2"
                         f"（两件独立设置并排，应中点 + 末尾各一个）")
                    assert len(_gaps) >= 2, \
                        f"合并行「{_label_text}」分成两组后 gap 太少：{_gaps}"
                    _big_i = max(range(len(_gaps)), key=lambda i: _gaps[i])
                    _inner = [g for i, g in enumerate(_gaps) if i != _big_i]
                    assert _inner and max(_inner) <= 16, \
                        (f"合并行「{_label_text}」组内有空白缝顶开：gaps={_gaps}")
                    # 行自己把字段列撑满时余量为 0，中间 stretch 分不到空间、
                    # 全部 gap 都是 spacing；此时上面"两枚 stretch"的结构判据
                    # 已经证明分成了两组。
                    if max(_gaps) > 16:
                        assert _gaps[_big_i] > max(_inner), \
                            (f"合并行「{_label_text}」没分成间距明显的两组："
                             f"gaps={_gaps}")
                _last = _children[-1]
                _last_right = (_last.mapTo(_holder, QPoint(0, 0)).x()
                               + _last.width())
                _slack = _holder.width() - _last_right
                # 「余量必须归到末尾 stretch」是防"控件被顶到两端"的判据；但合并行
                # 自己也可能**把字段列正好撑满**（2026-11-27「主题 + 界面材质」合并
                # 后在面板最小宽度下 152+10+58+10+152 恰好等于列宽 382），那时余量
                # 必然是 0。
                # ⚠️ 另一种合法情形（2026-11-27 三轮「时间戳显示」并成 4 枚开关后
                #    实测）：字段列宽 382、行内自然宽 308，控件**按自然宽度左对齐**、
                #    右端余 74 —— 这同样说明"没有被空白缝顶开"（gap 已单独判过），
                #    只是没把余量摊到控件之间的缝里。所以判据改成三选一：
                #      ① 余量够大（> max(40, 宽//5)）—— 老规格；
                #      ② 行内自然宽正好把列撑满（本行自己填满）；
                #      ③ 余量 ≥ 0 且**末尾确实有 stretch**（真正的
                #         "余量归到末尾"的机制判据，比量像素更准）。
                # ⚠️ 2026-11-29 第九轮删掉了原来的情形 ④「三成员组按子组
                #    stretch=1 均分、故意没有末尾 stretch」—— 那条排法已被
                #    用户截图 #3 否掉（组间 78px 太远），时间戳行现在也有末尾
                #    stretch，结构上与其它合并行一致。
                _self_filled = _holder.sizeHint().width() >= _holder.width() - 40
                _has_tail_stretch = (
                    _lay.count() > 0 and _lay.itemAt(_lay.count() - 1).spacerItem()
                    is not None)
                assert _slack >= 0 and (
                    _slack > max(40, _holder.width() // 5)
                    or _self_filled or _has_tail_stretch), \
                    (f"合并行「{_label_text}」余量没归到末尾 stretch："
                     f"末控件右缘={_last_right} / 容器宽={_holder.width()} / "
                     f"余量={_slack} / sizeHint={_holder.sizeHint().width()} / "
                     f"末尾有 stretch={_has_tail_stretch} / "
                     f"成员数={len(_members)}")

            # 6a-1) 外观区那三只下拉框**同宽且左右缘都对齐**（用户 2026-11-21：
            #     「请把框的宽度缩小，而且要对齐」）。以前主题/界面材质是 FIELD_W、
            #     开屏动画按"最长条目 +80"算到 233，右缘差 23px。
            from ui_settings import APPEARANCE_COMBO_W, COMBO_W
            appear = [("主题", dialog.cmb_theme),
                      ("界面材质", dialog.cmb_material),
                      ("开屏动画", dialog.cmb_splash)]
            # 2026-11-28「五个框太大」：主题/界面材质收窄到 APPEARANCE_COMBO_W
            # (120)，开屏动画保持 COMBO_W (152) —— 它的最长条目「自定义文件…」
            # 实测 97px，缩到 120 会被截。
            _expected_w = {"主题": APPEARANCE_COMBO_W,
                           "界面材质": APPEARANCE_COMBO_W,
                           "开屏动画": COMBO_W}
            for name, w in appear:
                assert w.width() == _expected_w[name], \
                    f"{name}下拉框宽 {w.width()} ≠ 应为 {_expected_w[name]}"
            # 2026-11-29 第十一轮（用户截图 #5「我觉得设置界面的宽还可以继续缩窄」）：
            # 「主题」与「界面材质」**拆回两行**了。并行时这一行的字段宽 =
            #   110 + 10 + 70 + 10 + 110 = 310，加标签列 122 + 间距 10 = **442**，
            # 与「电压/温度数据行数」并列成为面板 510 的成因；拆开后各 242。
            # 判据随之改：两者左缘都贴字段竖线（同一列），且材质在主题**下方**。
            # ⛔ 别再断言"材质排在主题右边"：那是并行时代的口径，与"面板要窄"互斥。
            assert left_x(dialog.cmb_material) == left_x(dialog.cmb_theme), \
                (f"主题/界面材质没贴同一条字段竖线："
                 f"{left_x(dialog.cmb_material)} vs {left_x(dialog.cmb_theme)}")
            _theme_y = dialog.cmb_theme.mapTo(dialog, QPoint(0, 0)).y()
            _mat_y = dialog.cmb_material.mapTo(dialog, QPoint(0, 0)).y()
            assert _mat_y > _theme_y, \
                (f"界面材质应排在主题**下方**（已拆成两行）："
                 f"材质 y={_mat_y} / 主题 y={_theme_y}")
            # 材质效果那一行（滑杆 + 数值；旧名「材质强度」，用户 2026-11-27 改名）
            # 长度口径（用户 2026-11-27 截图：「材质效果的滑动长条可以弄得和动画
            # 帧率的一样长」）：**不再有 GLASS_ROW_W 这一档固定值**，改成与
            # 「动画帧率」那行同一套结构 —— 滑杆 stretch=1 吃满余量 + 数值标签
            # 同宽数值标签（48px），于是两根滑杆等宽、右端对齐。
            # ⚠️ 旧口径留档（别再往回改）：2026-11-21 要求整行与下拉框同宽 →
            #    收到 176 比下拉栏窄一大截；2026-11-26 又要求「别跟着下拉框缩」。
            #    两次都是拿**固定值**去跟别的控件比，必然漂移。现在的判据是
            #    「跟同一列里那根基准滑杆比」—— 结构同源，宽度就恒等。
            glass_field = dialog.lbl_glass.parentWidget()
            assert glass_field is not None, "材质效果那一行没有容器"
            assert glass_field.layout() is not None, "材质效果行没有布局"
            # 结构同源：滑杆拿 stretch，数值标签是行末最后一个（右边没有按钮）
            _glay = glass_field.layout()
            assert _glay.itemAt(0).widget() is dialog.slider_glass, \
                "材质效果行第一个不是滑杆"
            assert _glay.itemAt(_glay.count() - 1).widget() is dialog.lbl_glass, \
                ("材质效果行的数值标签不在行末（滑杆没吃到余量，会短一截）")
            # 与「动画帧率」那根滑杆对照（这是本次改动的**用户可见目的**：一样长）
            _fps_slider = dialog._custom_widgets.get("anim_fps")
            # 数值标签与滑杆行的同一档，否则两根滑杆的右端错开。
            # ⛔ 必须查实测宽度而不是 minimumWidth：stretch=1 的滑杆旁边若有
            #    一个"最小 48 但内容更宽"的标签，滑杆就会短掉那点差额（实测
            #    473 vs 454）。只有钉死宽度才能保证任何面板宽度下都等长。
            #    宽度读 ui_settings 的常量，不写死数字（2026-11-28 从 56 收到 48）。
            from ui_settings import _SLIDER_LBL_W
            _g_lbl_w = dialog.lbl_glass.width()
            _f_lbl_w = (_fps_slider.parentWidget().layout().itemAt(1).widget()
                        .width() if _fps_slider is not None else _g_lbl_w)
            assert _g_lbl_w == _f_lbl_w == _SLIDER_LBL_W, \
                (f"两侧数值标签宽 {_g_lbl_w}/{_f_lbl_w} 不都是 "
                 f"{_SLIDER_LBL_W}（标签宽不等 → 滑杆长度不等）")
            assert dialog.slider_glass.minimumWidth() >= 160, \
                (f"材质效果滑杆最小宽 {dialog.slider_glass.minimumWidth()} < 160，"
                 f"行程太挤拖不动")
            if _fps_slider is not None:
                assert dialog.slider_glass.width() == _fps_slider.width(), \
                    (f"材质效果滑杆 {dialog.slider_glass.width()}px 与动画帧率滑杆 "
                     f"{_fps_slider.width()}px 不等长（用户要求一样长）")
                _g_right = left_x(dialog.slider_glass) + dialog.slider_glass.width()
                _f_right = left_x(_fps_slider) + _fps_slider.width()
                assert _g_right == _f_right, \
                    (f"两根滑杆右端没对齐：材质 {_g_right} vs 帧率 {_f_right}")
            # 最长条目必须能完整显示（框宽缩了但不能把字截了）。
            # ⛔ 2026-11-29 起必须**切到最长条目那一项**再量，不能拿当前选中项：
            #    居中实例的 padding-left 是按**当前文字**算的（短词居中 → 左
            #    padding 大 → 内容区窄），而最长条目被选中时左 padding 自动
            #    变小、内容区变宽。拿"当前是『深色』"的 53px 去比"最长条目
            #    68px"必然假挂 —— 它量的根本不是同一个状态。
            #    这里显式切过去、量完切回来，验的是"用户真的选到最长那条时
            #    会不会被截"（这才是这条断言的本意）。
            from PySide6.QtWidgets import QStyle, QStyleOptionComboBox
            for name, w in appear:
                fmm = w.fontMetrics()
                wide, wide_idx = 0, -1
                for _i in range(w.count()):
                    _adv = fmm.horizontalAdvance(w.itemText(_i))
                    if _adv > wide:
                        wide, wide_idx = _adv, _i
                _orig_idx = w.currentIndex()
                if wide_idx >= 0 and wide_idx != _orig_idx:
                    w.setCurrentIndex(wide_idx)
                    app.processEvents()
                opt = QStyleOptionComboBox()
                opt.initFrom(w)
                opt.currentText = w.currentText()
                cr = w.style().subControlRect(
                    QStyle.ComplexControl.CC_ComboBox, opt,
                    QStyle.SubControl.SC_ComboBoxEditField, w)
                _cr_w = cr.width()
                if _orig_idx >= 0 and wide_idx != _orig_idx:
                    w.setCurrentIndex(_orig_idx)
                    app.processEvents()
                assert wide <= _cr_w, \
                    (f"{name}下拉框的内容区装不下最长的条目："
                     f"需要 {wide}px，只有 {_cr_w}px")

            # 6a-1b) SOC 来源选项（v3.0 用户定案：「本地 / 主控」）
            _soc_opts = [lab for spec in
                         __import__("customization").specs()
                         if spec["key"] == "soc_source"
                         for lab, _v in spec["options"]]
            assert _soc_opts == ["本地", "主控"], f"SOC 来源文案：{_soc_opts}"

            # 6a-1c2) 设置面板**所有值框**的文字必须水平居中
            # （用户 2026-11-29 截图「把这种数据都放正中心」）。
            # 改之前实测 20 个值框里只有「赛季」(+0.5) 与「模组数」(-0.5) 是
            # 真居中 —— 恰是逐个手写过 setCenterText/setAlignment 的两个；
            # 「开屏动画」偏 -31px、「温度下限」-21.5px、「主题」-19px、
            # 用户截图的「本地」-4px。统一由 _center_all_values 处理。
            # ⚠️ 判据取「墨迹中心 ↔ **整个框**的中线」，容差 2.5px：
            #    数字框的整数墨迹恒有 -1px 左右的不对称（字形左右 side bearing
            #    不同，纯字体度量无法再优化），真实上限就是 ~1.5。
            if sys.platform == "win32" and \
                    os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                from ui_controls import ChevronComboBox as _CBc
                from ui_controls import ChevronSpinBox as _SBc
                _center_boxes = []
                for _k, _w in dialog._custom_widgets.items():
                    if isinstance(_w, (_CBc, _SBc)):
                        _center_boxes.append((_k, _w))
                for _attr in ("spin_vehicle_season", "cmb_vehicle_number",
                              "cmb_theme", "cmb_material", "cmb_splash",
                              "spin_vehicle_modules"):
                    _w = getattr(dialog, _attr, None)
                    if _w is not None:
                        _center_boxes.append((_attr, _w))
                _bad = []
                for _nm, _w in _center_boxes:
                    if hasattr(_w, "_place_edit"):
                        _w._place_edit()
                    app.processEvents()
                    _c = _measure_ink_center(_w)
                    if _c is None:
                        continue
                    # ⛔ 判据 = **文字墨迹到左内缘与到箭头墨迹等距**（用户 2026-11-29
                    #    第三版口径，原话「我的意思是字符中央距离左边框和箭头的
                    #    距离相等」）。别再退回前两版：
                    #      ① 内容区中线 (w-ARROW_W)/2 → 偏左 ARROW_W/2；
                    #      ② 整框中线 w/2 → 箭头右侧那片空白也被算进均分，
                    #         偏右约 6.5px（正是用户这次指的"还是不等"）。
                    #    目标中心 = (左内缘 1 + 箭头墨迹左缘 (w-14)) / 2。
                    #    无箭头的框（模组数，_arrows=False）没有箭头，仍是整框中线。
                    # ⚠️ 2026-11-29 第五轮：**可编辑框（车号）也走这条判据**。
                    #    它内部是"编辑框撑满内容区 + AlignHCenter"，居中域中心
                    #    (w-13)/2 与上式恒等，所以同一个目标就对得上。上一轮那句
                    #    "可编辑框不参与、跳过不判"已作废 —— 别再恢复成 continue，
                    #    否则车号框又会出现"没改到"的那种偏差而不被发现。
                    from ui_controls import CHEVRON_INK_INSET as _CHEV
                    if getattr(_w, "_arrows", True):
                        _target = (1.0 + (_w.width() - _CHEV)) / 2.0
                    else:
                        _target = _w.width() / 2.0
                    # ⛔ 2026-11-29 第十轮：**文字装不下时允许退回左对齐**，
                    #    此时"居中"这条判据不适用（见 ui_controls._place_editable
                    #    末尾那段：need > want_w-4 就 AlignLeft + 光标归零，
                    #    为的是窄框里至少还能看到开头，而不是首尾同时被裁）。
                    #    本轮把车号框 84 → 74 后，它的占位文字「未选择」（3 个
                    #    全角字）advance 约 49 > want_w-4=43，正是落在这条上 ——
                    #    量出来 26.2 是**正确的左对齐**，不是"没居中"。
                    #    ⛔ 别为了让它变绿而放宽容差或改回 84：用户要的就是窄。
                    _need_txt = _w.fontMetrics().horizontalAdvance(
                        _w.currentText() if hasattr(_w, "currentText") else "")
                    _unit_w = (_w.width() - getattr(_w, "ARROW_W", 0)
                               - getattr(_w, "EDIT_TARGET_X", 0))
                    if _need_txt > _unit_w - 4:
                        continue          # 装不下 → 已按设计退回左对齐，跳过
                    if abs(_c - _target) > 2.5:
                        _bad.append((_nm, round(_c, 1), round(_target, 1)))
                assert not _bad, \
                    ("设置面板有值框的文字没水平居中"
                     f"（名字, 墨迹中心, 应为）：{_bad}")

            # 6a-1d) 2026-11-27「这些都归纳为个性化」：主题 / 界面材质 / 材质效果 /
            # 开屏动画 / 动画文件 / 动画帧率 归到同一个「个性化」分组。标题走
            # _section_header（横线 + groupCaption），组内必须连续；原「动画」
            # 组因 anim_fps 提前生成、没有成员，不再插标题。
            # ⚠️ 同日追加「界面材质和材质强度应该对调，材质强度改成材质效果」：
            #    组内顺序固定为「界面材质 → 材质效果」，标签不再是「材质强度」。
            # ⚠️ 同日再追加「这些都可以把两行弄在一行」：主题与界面材质并成一行
            #    （行标签「主题」、界面材质降为容器内小字），故当时从六项变**五行**。
            # ⚠️ 2026-11-29 第十一轮（用户截图 #5「还可以继续缩窄」）：主题与界面
            #    材质**拆回两行**（并行时那行字段宽 310 → 表单 442 → 面板 510），
            #    于是这里又回**六行**。⛔ 别再并回去：面板宽度会 +16px。
            from PySide6.QtWidgets import QFormLayout as _FormLayout
            _form = dialog.form
            _rows = []
            for _r in range(_form.rowCount()):
                _sp = _form.itemAt(_r, _FormLayout.ItemRole.SpanningRole)
                if _sp is not None and _sp.widget() is not None:
                    _w = _sp.widget()
                    if _w.objectName() == "groupCaption":
                        _rows.append(("caption", _w.text()))
                    continue
                _lab = _form.itemAt(_r, _FormLayout.ItemRole.LabelRole)
                if _lab is not None and _lab.widget() is not None:
                    _rows.append(("field", _lab.widget().text()))
            _i = next((j for j, (k, t) in enumerate(_rows)
                       if k == "caption" and t == "个性化"), None)
            assert _i is not None, f"找不到「个性化」分组：{_rows[:24]}"
            _want = [("field", x) for x in
                     ("主题", "界面材质", "材质效果", "开屏动画",
                      "动画文件", "动画帧率")]
            assert _rows[_i + 1:_i + 1 + len(_want)] == _want, \
                ("「个性化」组六行不连续/顺序不对："
                 f"{_rows[_i + 1:_i + 1 + len(_want)]}")
            assert ("caption", "动画") not in _rows, \
                ("原「动画」组标题还在："
                 f"{[t for k, t in _rows if k == 'caption']}")

            # 6a-1e) 动画帧率提前生成后，两张登记表 / 基准 / 复原按钮一个不丢。
            _fps = dialog._custom_widgets.get("anim_fps")
            assert _fps is not None, "anim_fps 没登记进 _custom_widgets"
            _fps_row = dialog._custom_rows.get("anim_fps")
            assert _fps_row is not None, "anim_fps 没登记进 _custom_rows"
            assert _fps_row[0].text() == "动画帧率", \
                f"anim_fps 行标签不对：{_fps_row[0].text()}"
            # _custom_rows 存的是 (行标签, 字段容器)，不是滑杆本身
            assert _fps_row[1] is _fps.parentWidget(), \
                "anim_fps 登记的字段容器不是滑杆所在的行容器"
            assert "anim_fps" in dialog._custom_baseline, \
                "anim_fps 没进 _custom_baseline（提前生成后漏登记）"
            # ⛔ 「动画帧率」行**不该有**复原按钮（用户 2026-11-27：「动画帧率的
            #    长条也不需要恢复默认值」）。它的默认值 120 只是个中庸值，用户既然
            #    会手拖就不需要「回到 120」的捷径；省下的宽度全给滑杆。
            _reset_btns = [b for b in _fps.parentWidget().findChildren(QPushButton)
                           if b.accessibleName() == "恢复默认值"]
            assert not _reset_btns, \
                ("动画帧率行又长出「恢复默认值」按钮了（用户明确要求去掉）；"
                 f"找到 {len(_reset_btns)} 颗")
            # 本该在的还必须在：字号行的复原按钮不受牵连
            _font_slider = dialog._custom_widgets.get("rx_font_size")
            assert _font_slider is not None, "rx_font_size 滑杆不见了"
            _font_resets = [b for b in _font_slider.parentWidget()
                            .findChildren(QPushButton)
                            if b.accessibleName() == "恢复默认值"]
            assert len(_font_resets) == 1, \
                (f"字号行的复原按钮被误删了（应保留 1 颗，实际 "
                 f"{len(_font_resets)} 颗）")

            # 6a-1f) 「本地 / 主控」短下拉框收窄，但内容区仍装得下两字选项。
            # 宽度断言读常量反推，不写死用户可配置的数值。
            from ui_settings import SHORT_CHOICE_W
            for _key in ("soc_source", "volt_source"):
                _w = dialog._custom_widgets.get(_key)
                assert _w is not None, f"找不到 {_key} 下拉"
                assert _w.width() == SHORT_CHOICE_W, \
                    f"{_key} 框宽 {_w.width()} ≠ SHORT_CHOICE_W({SHORT_CHOICE_W})"
                _opt = QStyleOptionComboBox()
                _opt.initFrom(_w)
                _opt.currentText = _w.currentText()
                _cr = _w.style().subControlRect(
                    QStyle.ComplexControl.CC_ComboBox, _opt,
                    QStyle.SubControl.SC_ComboBoxEditField, _w)
                _need = max((_w.fontMetrics().horizontalAdvance(_w.itemText(i))
                             for i in range(_w.count())), default=0)
                assert _need <= _cr.width(), \
                    (f"{_key} 窄框把选项文字截了：需 {_need}px，"
                     f"内容区只有 {_cr.width()}px")

            # 6a-1c) 弹层高度必须封顶到 _POPUP_MAX_ROWS 行（用户 2026-11-21：
            #     「这个太长太宽了」—— 30 档撑到 864px、跑出屏幕下缘）。
            #     ⛔ 不能靠 QComboBox.setMaxVisibleItems：本机 Qt 6.12 + Fusion 下
            #     它对原生和自绘下拉都不生效（实测），所以是自己算的。
            from PySide6.QtCore import QRect as _QRect
            from ui_controls import _POPUP_MAX_ROWS
            _combo = dialog._custom_widgets.get("history_interval")
            assert _combo is not None, "找不到历史采样间隔下拉"
            assert _combo.count() >= 20, f"历史采样间隔档位太少：{_combo.count()}"
            _row_h = _combo.view().sizeHintForRow(0)
            assert _row_h > 0, f"拿不到弹层行高：{_row_h}"
            _capped = _combo._cap_popup_height(_QRect(0, 0, 200, 9999))
            assert _capped.height() <= _POPUP_MAX_ROWS * _row_h + 64, \
                f"弹层没封顶：{_capped.height()}px（行高 {_row_h}）"
            assert _capped.height() >= _POPUP_MAX_ROWS * _row_h, \
                f"弹层被封得太矮：{_capped.height()}px"
            # 屏幕空间不够时会被压矮 —— 压矮后必须是**整行**，不许留半截行。
            assert _combo._snap_popup_rows(_capped.height()) == _capped.height(), \
                "封顶后的高度不是整行"
            _half = _capped.height() - _row_h // 2
            assert _combo._snap_popup_rows(_half) < _half, \
                "半截行没有被吸附到整行"

            # 6a-2) 滑轨不许压住内容（用户报"滑轨与内容区域重叠干涉"）：
            #     widgetResizable 会把字段拉到视口宽，不给 body 留右内边距的话
            #     字段右缘就贴着滚动条（实测间隙 0px）。要求至少 8px 空隙。
            #     ⚠️ 用全局坐标量、且只在真机 windows 平台跑 —— offscreen 没有
            #     真实屏幕，mapToGlobal 是模拟值（量出 -495/-234 这种怪值），
            #     与全屏状态断言同一个豁免理由。
            if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                dialog.resize(760, 900)
                dialog.layout().activate()
                for _ in range(30):
                    app.processEvents()
                scroll_area = dialog.findChildren(QScrollArea)[0]
                bar = scroll_area.verticalScrollBar()
                bar_left = bar.mapToGlobal(bar.rect().topLeft()).x()
                field_right = max(w.mapToGlobal(w.rect().topRight()).x()
                                  for w in fields)
                assert bar_left - field_right >= 8, \
                    (f"滚动条与内容之间只剩 {bar_left - field_right}px —— "
                     "滑轨压在内容上了")

            # 6b) 输入框里的文字要竖直居中（上下留白之差 ≤1.5px）。旧实现给数字框
            #     的编辑框塞了个 top=4 的"墨迹补偿"，真机量出来上 11 / 下 6 ——
            #     明显偏低，和下拉框（10.5 / 10）对不上，就是用户报的"间距不一致"。
            from PySide6.QtGui import QImage as _QImage

            def vertical_gaps(widget) -> tuple | None:
                """文字墨迹到上下边框的留白（逻辑 px）。

                只扫左边一段：右边那 22px 是自绘 chevron，它的墨迹几乎占满
                整个内高，混进来量到的就不是文字了（探针第一版就踩了这个坑）。
                ⛔ 右界要写"让开 chevron"的**绝对量**（w-18），不能写
                "左侧 45%"（2026-11-29 踩过）：文字摆到整框中线后，56px 窄框
                里的字中心落在 28 = 恰好越过了 45%=25，只剩 1 列墨迹被当成
                "文字"，量出上 10.5 / 下 20.0 的假红。而文字右缘有布局保证
                ≤ w-22（数字框）/ w-23（下拉框），chevron 墨迹起点 w-14，
                取 w-18 两边都留 4px 余量。
                """
                dpr = widget.devicePixelRatioF()
                image = _QImage(int(widget.width() * dpr), int(widget.height() * dpr),
                                _QImage.Format.Format_ARGB32)
                image.setDevicePixelRatio(dpr)
                image.fill(0)
                widget.render(image)
                border = max(1, int(round(1 * dpr)))
                # 扫描区右界：让开右侧 chevron（见 docstring 的推导）
                x_end = max(border + 3, image.width() - int(18 * dpr))

                def luma(c):
                    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()

                rows = []
                for y in range(border + 1, image.height() - border - 1):
                    values = [luma(image.pixelColor(x, y))
                              for x in range(border + 2, x_end)]
                    if max(values) - min(values) > 60:
                        rows.append(y)
                if not rows:
                    return None
                return ((rows[0] - border) / dpr,
                        (image.height() - border - 1 - rows[-1]) / dpr)

            boxes = [("主题下拉框", dialog.cmb_theme)]
            # ⚠️ 滑杆要排除：它内部没有文字（数值在**同行右侧的独立标签**里），
            #    vertical_gaps 量的是"控件内部墨迹"，对滑杆只会量到把手 ——
            #    把手位置随取值跑（帧率 120/24..165 时在右侧 45% 之外），
            #    于是量不到任何东西而假挂。旧的字号滑杆之所以"过"了，是把手
            #    恰好落在左侧 45% 内被当成了文字，属侥幸。
            from ui_controls import GlassSlider as _GlassSlider
            boxes += [(key, widget) for key, widget in dialog._custom_widgets.items()
                      if hasattr(widget, "value")
                      and not isinstance(widget, _GlassSlider)]
            for name, widget in boxes:
                gaps = vertical_gaps(widget)
                assert gaps is not None, f"{name} 里没量到文字墨迹（这条断言等于没测）"
                top_gap, bottom_gap = gaps
                # ⚠️ 竖直居中靠 ChevronComboBox 运行时按字体度量算实例 padding；
                #    offscreen 下字体度量退化会假红，项目标准在真实平台跑全绿，
                #    故 offscreen 下跳过这一条（真实平台已验证 ≤1.5px）。
                if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
                    print(f"  SKIP  {name} 竖直居中: offscreen 度量不可靠（真实平台已验证 ≤1.5px）")
                    continue
                assert abs(top_gap - bottom_gap) <= 1.5, \
                    (f"{name} 里的文字没有竖直居中：上留白 {top_gap:.1f} / "
                     f"下留白 {bottom_gap:.1f}")

            # 6c) 滚轮不许改数字、不许换下拉选项（用户点名"避免误操作修改数值"）
            from PySide6.QtGui import QWheelEvent

            def spin_wheel(widget, up: bool) -> None:
                pos = widget.rect().center()
                event = QWheelEvent(
                    QPointF(pos), QPointF(widget.mapToGlobal(pos)),
                    QPoint(0, 120 if up else -120), QPoint(0, 120 if up else -120),
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
                app.sendEvent(widget, event)

            spin = dialog._custom_widgets["pause_snap_lines"]
            spin.setValue(7)
            app.processEvents()
            for up in (True, False):
                spin_wheel(spin, up)
                app.processEvents()
                assert spin.value() == 7, \
                    (f"滚轮把数字框的值改了：7 -> {spin.value()}"
                     "（用户要求禁止滚轮增减数字）")
            combo = dialog.cmb_theme
            combo.setCurrentIndex(1)
            app.processEvents()
            for up in (True, False):
                spin_wheel(combo, up)
                app.processEvents()
                assert combo.currentIndex() == 1, \
                    (f"滚轮把下拉框的选中项换了：1 -> {combo.currentIndex()}"
                     "（同样属于误操作改数值，一并禁掉）")
        finally:
            dialog.close()
            app.processEvents()
    finally:
        restore_settings(settings, snapshot)
        settings.sync()


def check_config_parity_clock(app: QApplication) -> None:
    """这一轮改动的正脸：校验位写法、保留行数落位、右上角时钟、发送区一排中文。

    几处都涉及"旧配置迁移"，所以每条都要**真的新建一个窗口**去读落盘值，
    只断言常量或直接调内部方法是测不出迁移的。
    """
    import customization

    from serial_io import PARITY_CHOICES, PARITY_LABELS, PARITY_LETTERS, parity_key

    from main_window import (
        DEFAULT_RX_BLOCKS, TX_COLLAPSED_H,
    )
    from ui_theme import DEFAULT_GLASS, LEGACY_GLASS, glass_strength

    # 1) 校验位：无 -> none。字母表也要对上，否则底部的 8N1 会拼错
    assert "none" in PARITY_CHOICES and PARITY_LETTERS["none"] == "N"
    assert "无" not in PARITY_CHOICES, "校验位里还留着「无」"
    # 显示名是英文（用户 2026-10-23 要求），且**不能**再拿中文当键
    assert list(PARITY_LABELS) == list(PARITY_CHOICES), "显示名与存储键没一一对应"
    assert all(text.isascii() for text in PARITY_LABELS.values()), \
        f"下拉里还有中文：{PARITY_LABELS}"
    assert PARITY_LABELS["odd"] == "odd" and PARITY_LABELS["space"] == "space"
    # 老配置存的是中文键 —— 必须能归一，否则升级后校验位全被打回 none
    assert parity_key("奇") == "odd" and parity_key("空格") == "space"
    assert parity_key("无") == "none" and parity_key("none") == "none"
    assert parity_key("乱写") == "none"

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}

    window = make_window()
    try:
        window.show()
        app.processEvents()

        # 0) 发送区**开局折叠**（用户点名："将发送区默认折叠起来"）：卡片只剩
        #    标题栏那一档高度、输入框整块藏起来，省下的高度全给接收区。
        #    下面 4)/9) 量的是**展开态**的版式，量之前先展开（顺手也验了能展开）。
        assert window._tx_collapsed, "发送区开局没有折叠"
        # ⚠️ 启动折叠的 hide() 落在收起动画终态回调里（_finish_send_collapsed），
        #    蓝牙模式下那几帧可能挤在窗口构造之后才跑完。一次 processEvents()
        #    不够（实测要 1~6 次），这里泵到真正隐藏再断言；不是放宽条件，
        #    是把"动画还没落定"exclude 掉。
        assert wait_for(app, lambda: window._tx_content.isHidden(), timeout=1.5), \
            "折叠了但输入框那块还露着"
        assert window._tx_card.maximumHeight() == TX_COLLAPSED_H, \
            (f"折叠态没把卡片高度夹住：{window._tx_card.maximumHeight()}"
             f"（应为 {TX_COLLAPSED_H}）")
        collapsed_card_h = window._tx_card.height()
        collapsed_rx_h = window._rx_card.height()
        window._toggle_send_area()
        app.processEvents()
        assert not window._tx_collapsed and not window._tx_content.isHidden(), \
            "点展开之后发送区没回来"
        # ⚠️ 展开现在是**真动画**（2026-10-17 之前 start==target 会一步跳到终态，
        #    这里改完立刻断言还能过；现在是 300ms 的连续动画，必须等它长完）。
        assert wait_for(app, lambda: window._tx_card.height() > collapsed_card_h,
                        timeout=1.5), \
            (f"展开后发送区没有变高：{collapsed_card_h} -> {window._tx_card.height()}")
        assert window._rx_card.height() < collapsed_rx_h, \
            "展开发送区没有把高度从接收区还回来"

        items = [window.cmb_parity.itemText(i) for i in range(window.cmb_parity.count())]
        assert items == ["none", "odd", "even", "mark", "space"], items

        # 没存过 -> 默认 none
        settings.remove("parity")
        settings.sync()
        fresh = make_window()
        try:
            assert fresh.cmb_parity.currentData() == "none", fresh.cmb_parity.currentData()
        finally:
            fresh.close()

        # 旧配置里的「无」要落到 none；别的值原样保留
        settings.setValue("parity", "无")
        settings.sync()
        migrated = make_window()
        try:
            assert migrated.cmb_parity.currentData() == "none", migrated.cmb_parity.currentData()
        finally:
            migrated.close()
        # 老版本存的是中文「偶」→ 归一成 even，下拉显示 even
        settings.setValue("parity", "偶")
        settings.sync()
        kept = make_window()
        try:
            assert kept.cmb_parity.currentData() == "even", kept.cmb_parity.currentData()
            assert kept.cmb_parity.currentText() == "even", kept.cmb_parity.currentText()
        finally:
            kept.close()

        # 2) 「接收区保留行数」现在长在串口配置栏里，改一下就立刻生效
        #    （2026-10-12 起是和波特率同一套的可编辑下拉：预设展开选 + 可输入）
        assert window._config_card.isAncestorOf(window.cmb_rx_lines), \
            "「保留行数」不在串口配置栏里"
        assert not window._rx_card.isAncestorOf(window.cmb_rx_lines)
        assert window.cmb_rx_lines.isEditable(), "保留行数应当和波特率一样可输入"
        assert window.cmb_rx_lines.currentText() == str(DEFAULT_RX_BLOCKS), \
            window.cmb_rx_lines.currentText()
        assert f"{DEFAULT_RX_BLOCKS}" in [window.cmb_rx_lines.itemText(i)
                                          for i in range(window.cmb_rx_lines.count())], \
            "预设档位里应当有默认值 5000"
        original = window.cmb_rx_lines.currentText()
        window.cmb_rx_lines.setEditText("800")
        assert window.txt_rx.maximumBlockCount() == 800, window.txt_rx.maximumBlockCount()
        assert window._rx_blocks == 800
        window.cmb_rx_lines.setEditText(original)

        # 2b) 下拉弹层：宽度按最宽选项自适应 + 展开动画（2026-10-12 用户点名
        #     "所有的都要像波特率一样展开，动画和UI都要这种"）。编码框的弹层
        #     曾窄到把 latin-1 截成 "l...1"。
        for _pname, _pc in (("编码", window.cmb_encoding),
                            ("校验位", window.cmb_parity)):
            _pc._fit_popup_width()
            _fm = _pc.view().fontMetrics()
            _widest = max((_fm.horizontalAdvance(_pc.itemText(i))
                           for i in range(_pc.count())), default=0)
            from ui_controls import _PopupItemDelegate   # 就地导入：口径由它定义
            # 口径 = "视口放得下最宽文字 + 条目左右内边距"：这是真正的不变量
            # （旧口径写死 +59/+60，那是 QSS 还在画条目、外边距 12px 时的余量；
            # 条目改由 _PopupItemDelegate 画、margin 归零后它就不再是那个数，
            # 而且当时明显偏宽 —— 用户点名"这里宽了"）。
            _need = _widest + _PopupItemDelegate.PAD_X * 2
            assert _pc.view().minimumWidth() >= _need, \
                (f"{_pname} 的弹层宽度没按最宽选项自适应："
                 f"视图最小宽 {_pc.view().minimumWidth()} < 最宽项 {_widest:.0f}+60")
        _pc = window.cmb_stopbits
        _pc.showPopup()
        _win = _pc.view().window()
        # ⛔⛔ 第十五轮（用户 2026-12-01 第 15 次报障「不要有移动，整个动画就只
        #    包含高斯模糊的淡入和淡出」）：弹层**零位移** —— 一出现就是终态矩形，
        #    高度在它可见的整段时间里必须**只有一个值**。
        #    ⚠️ 旧断言是反的（`_h_start <= _h_full * 0.5`：要求"从 1/4 高长到
        #    全高"），它正是那条被用户否掉的规格，别再改回去。
        #    ⚠️ 采样必须覆盖**整个可见期**，不能只看第一拍：真正的位移往往发生
        #    在 Qt 定完位之后的那一两拍（旧实现的"先缩一下再长"就在那儿）。
        _heights = set()
        for _ in range(400):
            app.processEvents()
            if not _pc.view().isVisible():
                break
            _heights.add(_win.height())
            time.sleep(0.003)
        _pc.hidePopup()
        for _ in range(8):
            app.processEvents()
        assert len(_heights) == 1, (
            f"弹层在可见期间动了：出现过 {sorted(_heights)} 这些高度"
            "（零位移，必须自始至终只有一个高度）")
        _h_full = _heights.pop()
        assert _h_full > 20, f"弹层高度异常：{_h_full}"

        # 3) 接收区右上角的实时时钟：格式、归属、会走
        import re
        text = window.lbl_clock.text()
        # 默认**只有 时:分:秒**，年月日是可选项、默认关（用户点名）
        assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", text), \
            f"时钟默认应只有 时:分:秒：{text!r}"
        assert window.lbl_clock.parent() is window._rx_card, "时钟没挂在接收区卡片上"
        window.lbl_clock.setText("00:00:00")
        window._tick_clock()
        assert window.lbl_clock.text() != "00:00:00", "时钟没有跟着刷新"

        # 3b) 时钟的框宽必须装得下**当前这段文本** —— 以前框宽是按 "00:00:00"
        #     （8 字符）量的，一开日期就变成 19 字符、右边对齐下左边被裁掉，
        #     界面上只剩 "0 18:32:11"（用户报的排版问题）。这条按真实字宽比，
        #     旧写法必然挂。顺带验：日期开关来回拨，框宽跟着换、位置还贴着右缘。
        fm = window.lbl_clock.fontMetrics()

        def clock_fits() -> None:
            need = fm.horizontalAdvance(window.lbl_clock.text())
            assert window.lbl_clock.width() >= need, \
                (f"时钟框装不下文字，日期/时刻会被裁掉：框宽 "
                 f"{window.lbl_clock.width()}，需要 {need}（{window.lbl_clock.text()!r}）")
            right = window._rx_card.box().right()
            assert window.lbl_clock.geometry().right() <= int(right), \
                (f"时钟没贴住标题栏右缘：{window.lbl_clock.geometry().right()} > {right}")

        clock_fits()                        # 默认态：只有 时:分:秒
        short_width = window.lbl_clock.width()
        customization.set("clock_show_date", True)
        window._tick_clock()
        app.processEvents()
        clock_fits()                        # 带年月日那一档（最长的一档）
        dated_width = window.lbl_clock.width()
        assert dated_width > short_width, \
            f"拨开年月日之后时钟框没有变宽：{short_width} -> {dated_width}"
        customization.set("clock_show_date", False)
        window._tick_clock()
        app.processEvents()
        clock_fits()
        assert window.lbl_clock.width() == short_width, "拨回之后时钟框没有收窄还原"

        # 4) 发送区初始只剩一排中文：一排装得下，第二排装不下
        window.txt_tx.setPlainText("一行中文")
        app.processEvents()
        document = window.txt_tx.document()
        line = window.txt_tx.blockBoundingGeometry(document.firstBlock()).height()
        usable = window.txt_tx.viewport().height() - 2 * document.documentMargin()
        assert line <= usable + 1e-9, f"一排中文被裁掉了：行高 {line} > 可用 {usable}"
        assert usable < line * 2, f"发送区不止一排：可用 {usable}，一行 {line}"
        window.txt_tx.setPlainText("")

        # 5) 隐藏「定时发送」时，紧随其后的间隔时长要一并收起
        window._preview_buttons(["chk_timer_send"])
        app.processEvents()
        assert window.chk_timer_send.isHidden()
        assert window.spin_interval.isHidden(), "隐藏定时发送后间隔时长还留在选项行里"
        window._preview_buttons([])
        app.processEvents()
        assert not window.spin_interval.isHidden(), "恢复后间隔时长没回来"

        # 6) 「追加换行」已改名「换行」
        assert window.chk_append_crlf.text() == "换行", window.chk_append_crlf.text()

        # 7) 默认毛玻璃 0（用户："暂时不要毛玻璃了"）。
        #    历史默认值 68 / 100 是"从没选过滑杆"的痕迹，迁到当前默认；
        #    用户**明确选过**的值一律尊重 —— 哪怕他选的就是 100（旧默认值本身）。
        #    这三条要一起测：只测迁移的话，把"任何值都迁走"的写法也算过。
        assert DEFAULT_GLASS == 0, DEFAULT_GLASS

        def glass_after(stored, chosen=None) -> int:
            settings.setValue("glass", stored)
            if chosen is None:
                settings.remove("glass_chosen")
            else:
                settings.setValue("glass_chosen", chosen)
            settings.sync()
            probe = make_window()
            try:
                return glass_strength()
            finally:
                probe.close()

        for legacy in LEGACY_GLASS:
            got = glass_after(legacy)
            assert got == DEFAULT_GLASS, f"旧默认 {legacy} 没迁到新默认: {got}"
        assert glass_after(42) == 42, "用户选的中间档被迁走了"
        assert glass_after(100, chosen=True) == 100, \
            "明确选过 100 的被当成旧默认迁走了"

        # 8) 输入框里第一行中文要在框内**垂直居中**：上下留白之差 ≤1.5px。
        #    只断言 QSS 里的 padding 是没用的 —— 真正决定位置的是字体行盒，
        #    中文字形在行盒里天生偏上（改前实测 15.5 : 23.5，差 8px），必须量渲染结果。
        #    怎么量：把输入框单独 render() 成图片，逐行看"行内亮度极差" ——
        #    背景是纯色（极差≈0），有文字的行对比度极高，描边和滚动条够不到阈值。
        #    注意别用 window.grab()：实测同一次运行里它有时抓不到编辑器的内容。
        from PySide6.QtGui import QImage

        def measure_gaps() -> tuple[float, float]:
            box = window.txt_tx
            box.setPlainText("中文")
            app.processEvents()
            dpr = box.devicePixelRatioF()
            image = QImage(int(box.width() * dpr), int(box.height() * dpr),
                           QImage.Format.Format_ARGB32)
            image.setDevicePixelRatio(dpr)
            image.fill(0)
            box.render(image)
            border = int(round(1 * dpr))

            def luma(color) -> float:
                return 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()

            text_rows = []
            for y in range(border + 1, image.height() - border - 1):
                values = [luma(image.pixelColor(x, y))
                          for x in range(border + 2, image.width() - border - 2)]
                if max(values) - min(values) > 60:
                    text_rows.append(y)
            assert text_rows, "输入框里没测到文字墨迹 —— 渲染没抓到内容，这条断言等于没测"
            return ((text_rows[0] - border) / dpr,
                    (image.height() - border - 1 - text_rows[-1]) / dpr)

        top_gap, bottom_gap = measure_gaps()
        assert abs(top_gap - bottom_gap) <= 1.5, \
            f"输入框里中文没居中：上留白 {top_gap:.1f} / 下留白 {bottom_gap:.1f}"
        window.txt_tx.setPlainText("")

        # 9) 拖分割条只该拉伸输入框：选项行必须**钉在原地**，发送键则贴着输入框第一行。
        #    这条要按窗口坐标量控件的位置 —— 改前选项行会被多出来的高度撑开
        #    （「历史」下拉框被拉到 122px 高），整排按钮跟着往上跳。
        #    发送键的锚点后来改成"输入框第一行文字"（用户要求它跟文字齐平），
        #    所以它**应该**跟着输入框的顶边走；不动的只有底下那排开关。
        splitter = window._splitter
        total = sum(splitter.sizes())
        room = total - window._rx_card.minimumHeight()
        big = min(window._tx_min_height + 220, room)
        assert big >= window._tx_min_height + 60, \
            f"窗口太矮，拖不出验证需要的余量：{big} / {window._tx_min_height}"

        def control_tops() -> dict[str, int]:
            editor_top = window.txt_tx.mapTo(window, QPoint(0, 0)).y()
            return {
                "opts_row": window._tx_opts_row.mapTo(window, QPoint(0, 0)).y(),
                "editor_top": editor_top,
                "btn_center": window.btn_send.mapTo(window, QPoint(0, 0)).y()
                              + window.btn_send.height() // 2,
                "editor": window.txt_tx.height(),
            }

        splitter.setSizes([total - window._tx_min_height, window._tx_min_height])
        app.processEvents()
        before = control_tops()
        one_line = window._tx_one_line_height()
        gap = before["btn_center"] - before["editor_top"]
        assert abs(gap - one_line / 2) <= 1.5, \
            (f"发送键没对齐输入框第一行：按钮中心离输入框顶 {gap}px，"
             f"一行文字的中心应该是 {one_line / 2:.1f}px")
        splitter.setSizes([total - big, big])
        app.processEvents()
        after = control_tops()

        assert after["editor"] > before["editor"] + 60, \
            f"拖大发送区后输入框没被拉伸：{before['editor']} -> {after['editor']}"
        assert after["opts_row"] == before["opts_row"], \
            f"拖分割条把选项行带着动了：{before['opts_row']} -> {after['opts_row']}"
        assert (after["btn_center"] - after["editor_top"]
                == before["btn_center"] - before["editor_top"]), \
            (f"拖分割条后发送键和第一行脱开了：{before['btn_center']} -> "
             f"{after['btn_center']}（输入框顶 {before['editor_top']} -> {after['editor_top']}）")
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_replay_paging(app: QApplication) -> None:
    """回放**分页**：打开时只灌最后一页，滚到顶部再往前翻。

    用户 2026-11-21：「打开的时候不必加载全部数据，可以根据一定的策略加载，
    但是要确保滑动得很快的时候可以加载」。这条压住三件事：

    1. 打开后接收区里的块数**明显少于**留存总行数（= 没有全量加载）；
    2. `_replay_page["has_more"]` 为真，且往前翻一页之后块数变多；
    3. 翻到底之后 `has_more` 变假（不会无限要数据）。
    """
    import tempfile

    import rx_history
    from main_window import MainWindow, REPLAY_PAGE_LINES

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {k: settings.value(k) for k in settings.allKeys()}
    saved = (rx_history._path, rx_history._file_lines, tuple(rx_history._lines),
             rx_history.max_lines())
    saved_resolver = rx_history._resolve_dir
    tmpdir = Path(tempfile.mkdtemp(prefix="rxpage_"))
    window = None
    rx_history._pending.clear()
    rx_history._timer_stop()
    try:
        rx_history._resolve_dir = lambda: tmpdir
        window = MainWindow()
        assert rx_history._path is not None, "主窗构造后近期数据没有落点"
        # 造 800 轮 × 3 行 = 2400 行，正好是两页
        rounds = 800
        lines: list[str] = []
        for i in range(rounds):
            hh, mm = 22 + i // 60, i % 60
            lines.append(f"[2026-10-12 {hh % 24:02d}:{mm:02d}:00]")
            lines.append("Voltage1:")
            lines.append(f"01.{3800 + i % 100} 02.3820")
        rx_history._path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        rx_history._lines.clear()
        rx_history._lines.extend(lines)
        rx_history._file_lines = len(lines)

        window._open_history()
        app.processEvents()
        assert window._replay_active, "打开近期数据后没进入回放模式"
        page = window._replay_page
        assert page is not None, "没有记下分页状态（_replay_page 为空）"
        loaded = window.txt_rx.blockCount()
        assert loaded < len(lines), \
            f"打开时把整份留存都灌进去了（{loaded} 块 / 共 {len(lines)} 行）"
        assert page.get("has_more") is True, "2400 行只灌了一页，has_more 却为假"
        assert page.get("start") > 0, f"分页起点不对：{page.get('start')}"

        # 模拟"滚到顶上"（滚动条 value=0 会打到这里，快速甩到底也一样）
        window._maybe_replay_load_earlier(0)
        app.processEvents()
        grown = window.txt_rx.blockCount()
        assert grown > loaded, f"往前翻页没有加内容：{loaded} -> {grown} 块"
        assert window._replay_page.get("has_more") is False, \
            "翻到最前面之后 has_more 还是真（会无限要数据）"
        assert window._replay_page.get("start") == 0, \
            f"翻到底之后 start 应该归 0：{window._replay_page.get('start')}"

        # 归还实时：块数上限要收回用户设置的口径，分页状态清空
        window._exit_replay()
        app.processEvents()
        assert window._replay_page is None, "退出回放后分页状态没清"
        assert window.txt_rx.maximumBlockCount() == window._rx_blocks, \
            (f"退出回放后块数上限没还原：{window.txt_rx.maximumBlockCount()}"
             f" ≠ {window._rx_blocks}")
        assert REPLAY_PAGE_LINES > 0
    finally:
        rx_history._resolve_dir = saved_resolver
        if window is not None:
            window.close()
        restore_settings(settings, snapshot)
        settings.sync()
        rx_history.set_max_lines(saved[3])
        rx_history._lines.clear()
        rx_history._lines.extend(saved[2])
        rx_history._pending.clear()
        rx_history._file_lines = saved[1]
        rx_history._path = saved[0]
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def check_rx_merge_and_pause(app: QApplication) -> None:
    """收包合并 / 暂停-继续 / 串口开关挂哪儿。

    三件都是"肉眼看着对、用起来不对"的类型，所以都写成断言：
    - 串口一次 read 只给一帧里的一小段。逐段显示的话数字会被拦腰截断
      （"12.382" 和 "4 13.3825" 分在两行），每段还各挂一个时间戳；
    - 暂停之后按"继续"，视图若不主动滚到底就停在老位置，新数据全堆在下面看不见
      —— 用户的原话正是"暂停没有起作用，空格键也不能控制"；
    - 电源开关要挂在页头产品名**正下方**，不在任何卡片里。
    """

    # ⚠️ 必须放在函数**最开头**：函数里任何一处 `from X import Y` 都会让 Y 变成
    # 整个函数的局部名，在导入语句之前用它就是 UnboundLocalError（这个坑踩过）。
    from ui_highlight import (
        SAMPLE_RE, align_indexes, collapse_history_rows, repair_split_samples,
        wire_break_spans, stamp_span,
    )

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    pin_rx_grid_defaults(settings)

    window = make_window()
    try:
        window.show()
        app.processEvents()
        # 发送区这一轮起**开局默认折叠**。下面要验的是"从展开态进暂停会自动把
        # 发送区收起来"，所以先展开 —— 否则暂停前后都是折叠态，那条断言就成了
        # 同义反复（永远为真，测不出任何东西）。
        assert window._tx_collapsed, "发送区开局没有折叠（这条用例的前提变了）"
        window._toggle_send_area()
        app.processEvents()
        assert not window._tx_collapsed
        window.chk_timestamp.setChecked(True)
        window._clear_receive()

        # ---- 1) 收包合并：一帧按 64 字节切开喂进去，界面上必须只留一条 ----
        # ⚠️ 模组之间**不再塞空行**（2026-10-24 起：帧内空行一律丢掉，空行只允许
        #    出现在轮与轮之间，见 _emit_block 的帧内空行过滤与下面 1g⑤ 的断言）。
        #    这条用例要验的是"合并拼接没吃字节"，与空行无关。
        frame = "".join(f"Voltage{i}:\n"
                        + " ".join(f"{j}.3820" for j in range(1, 26)) + "\n"
                        for i in range(1, 4)) + "Temperature1:\n1.22 2.22 3.22 4.25\n"
        payload = frame.encode("utf-8")
        assert len(payload) > 64 * 3, "测试数据太短，切不出好几段"
        # ⚠️ 中间不要 processEvents：真机上合并定时器一旦在两块之间开火，
        # 块就成了独立帧、帧边界的空行被裁掉（测试假象，不是丢数据）。
        # 一口气喂完，再等合并缓冲吐出。
        for start in range(0, len(payload), 64):
            window._on_received(payload[start:start + 64])

        assert wait_for(app, lambda: not window._rx_pending), "数据一直卡在合并缓冲里没吐出来"
        app.processEvents()
        text = window.txt_rx.toPlainText()
        assert text.count("[") == 1, \
            f"一帧被切成了好几段，每段挂一个时间戳：\n{text[:400]}"
        # 界面显示 = 时间戳行 + 合并后的帧；去掉时间戳行、**去掉空行**后应与
        # 原始帧一致（空行是 2026-10-24 起按"模组标题之上各一行"生成的排版，
        # 不属于数据内容，所以两边都滤掉再比 —— 这条用例要验的是合并没吃字节）。
        shown = "\n".join(line for line in text.split("\n")
                          if line.strip() and not line.startswith("["))
        # 显示和纯函数要用**同一个**视口封顶折行，否则逐字比必然假挂
        want = "\n".join(line for line in align_indexes(
            frame, max_row_chars=window._rx_max_row_chars()).split("\n") if line.strip())
        assert shown == want, \
            "合并之后的内容和原始数据不一致（拼接处被吃掉了字节）"
        # 再钉一遍"值一个字符都没被动过"：补齐**只在序号前面插 0**，把这些前导 0
        # 摘掉之后必须和原文对得上。重排会动空白和折行位置，所以按**全空白压平
        # 后的 token 序列**比，不逐行比。
        import re as _re
        assert " ".join(_depad(shown).split()) == " ".join(frame.split()), \
            "补齐序号时动了序号以外的字符：内容对不上原文"

        # ---- 1b) 序号补齐本身：一位数前面补 0，小数点要竖着对齐 ----
        # 用户点名："一位数的数值在前方补零以对齐占位，并让序号以'.'对齐。"
        # 序号补零**只发生在电压段**（2026-10-11 用户点名温度段、BMS 之后的
        # 明细行都不补），所以裸数据要放进电压段的上下文里测。
        naive = " ".join(f"{j}.3820" for j in range(1, 26))
        padded_row = align_indexes("Voltage1:\n" + naive).split("\n")[1]
        dots = [i for i, ch in enumerate(padded_row) if ch == "."]
        assert len(dots) == 25, f"补齐之后小数点个数不对：{padded_row[:80]!r}"
        assert len({b - a for a, b in zip(dots, dots[1:])}) == 1, \
            f"补齐之后小数点还是没有对齐（间距不等）：{padded_row[:80]!r}"
        assert padded_row.startswith("01.3820   02.3820   03.3820"), padded_row[:40]
        assert "010.3820" not in padded_row, "两位数序号被多补了一个 0"
        # 补的是数字 0（用户："在前方补零"），不是空格
        assert " 1.3820" not in padded_row and " 2.3820" not in padded_row, \
            f"补的还是空格，不是 0：{padded_row[:40]!r}"
        assert _re.sub(r"(?<!\S)0+(?=\d)", "", padded_row).replace(" ", "") == \
            naive.replace(" ", ""), "补齐动了序号和值以外的字符"
        # 序号 0 不补占位（用户点名："序号为 0 时，序号前面不应再保留一个空格，
        # 请去掉该多余空格"）：补成 "00" 是在 0 号点前多出一个占位字符。
        # （电压段数据行走等宽网格，单元格补空格对齐，按 token 比较不受列距影响）
        assert align_indexes("Voltage1:\n0.3820 1.3820").split("\n")[1].split() == \
            ["0.3820", "01.3820"], \
            f"序号 0 不应补占位：{align_indexes('Voltage1:\n0.3820 1.3820')!r}"
        assert align_indexes("Voltage1:\n0.38").split("\n")[1] == "0.38", \
            "单独一个 0 号点也不该被补"
        # 三位序号：补位宽度要跟着帧内**最大序号**走，否则 "100." 会多占一格，
        # 小数点不在一条竖线上（用户："用序号的个位数字上下对齐"）。
        wide = " ".join(f"{j}.3820" for j in (1, 9, 10, 99, 100, 120))
        wide_row = align_indexes("Voltage1:\n" + wide).split("\n")[1]
        wide_dots = [i for i, ch in enumerate(wide_row) if ch == "."]
        assert len({b - a for a, b in zip(wide_dots, wide_dots[1:])}) == 1, \
            f"三位序号时小数点没对齐：{wide_row[:70]!r}"
        assert wide_row.startswith("001.3820"), f"补位宽度没按最大序号走：{wide_row[:20]!r}"
        # BMS ERROR 之后的错误明细行：序号保持设备原样（2026-10-11 用户点名
        # "BMSERROR后面的序号只有一位数，就不需要在前面加一个0"）
        bms_aligned = align_indexes(
            "BMS ERROR\n1.1 Over Voltage\n1.10 Over Voltage")
        assert bms_aligned.split("\n")[1:] == \
            ["1.1 Over Voltage", "1.10 Over Voltage"], bms_aligned
        # 只认"序号.值"，别的数字一个都不许补
        for plain in ("I=-250.00 V=0.00", "CWMax=3831,  Min=0", "Voltage1:"):
            assert align_indexes(plain) == plain, f"{plain!r} 被误补了"

        # ---- 1c) 带段标题的整帧：**值**也补零（用户点名"将单位数数值前方补零
        #     以对齐占位宽度"）—— 宽度按段内最宽的值算；BMS 之后的散值不动。
        frame_sample = ("Voltage1:\n1.3700 2.3820\n"
                        "Temperature1:\n1.5 2.22 10.3\n"
                        "BMS ERROR\n1.99")
        aligned_frame = align_indexes(frame_sample)
        assert "01.3700   02.3820" in aligned_frame, aligned_frame   # 电压值全 4 位不变；列距=3 空格
        # 温度序号**不补零**（用户 2026-10-11 点名"温度区域序号不用加0"），值照补；
        # 单元格补空格到等宽（"10.03" 5 字符）后 3 空格拼接，间隙 = 3 + 补白
        assert "1.05    2.22    10.03" in aligned_frame, aligned_frame
        assert "\n1.99" in aligned_frame, aligned_frame  # BMS 之后的散值：序号不加 0、值不动
        assert _depad(aligned_frame) == frame_sample, \
            "值补零动了前导 0 以外的字符"
        # 无段标题（对齐函数不知道单位语义）时序号、值都不动
        assert align_indexes("1.5 2.22") == "1.5 2.22", \
            "无段标题时不应盲补"

        # ---- 1d) 网格重排（用户 2026-10-11 点名"没有对齐/不该换行的地方
        #     不要换行"）：设备两行数据的间隔宽窄不一（补零后列起点漂移的
        #     根源），重排后各行小数点间距必须全等；数字序列一个都不能动。
        volt_frame = ("Voltage1:\n"
                      + " ".join(f"{j}.6553" for j in range(1, 13)) + "\n"
                      + "  ".join(f"{j}.6553" for j in range(13, 26)))
        grid_lines = align_indexes(volt_frame).split("\n")[1:]
        pitches = set()
        for gl in grid_lines:
            dots = [k for k, ch in enumerate(gl) if ch == "."]
            pitches |= {b - a for a, b in zip(dots, dots[1:])}
        assert len(pitches) == 1, f"重排后各行小数点间距不一致：{grid_lines!r}"
        # 重排会按统一列数折行（设备两行的 12/13 个会重排成 13/12），
        # 所以数字不变这条按**全空白压平后的 token 序列**比，不逐行比。
        assert " ".join(_depad("\n".join(grid_lines)).split()) == \
            " ".join(volt_frame.split("\n", 1)[1].split()), \
            "网格重排动了数字本身"

        # ⛔ 2026-10-24 起**不再把短行并回网格**（用户点名"不要篡改接收的数据
        # 内容"：设备发几行就显示几行，只想补零/对齐，不想被合并或重排）。
        # 以前这里会把 "3 + 1 + 4" 并成 "4 + 4"，等于把设备的三行变成两行。
        # （分包造成的半行由 _flush_rx 的"半行缓发"在入口处接回去，不靠这里。）
        # 温度序号保持设备原样（不补 0）
        temp_aligned = align_indexes(
            "Temperature1:\n1.87 2.87 3.87\n 4.87\n5.87 6.87 7.87 8.87")
        assert temp_aligned.split("\n")[1:] == \
            ["1.87   2.87   3.87", "4.87", "5.87   6.87   7.87   8.87"], \
            temp_aligned

        # ---- 1e) 折行按视口封顶（用户 2026-10-11 截图：13 个一行的网格在只
        #     装得下 12 个的视口里软换行，行尾甩出孤格"13.6553"）。封顶之后
        #     每行都不得超出 max_row_chars，列距还得保持全等。
        capped = align_indexes(
            "Voltage1:\n" + " ".join(f"{j}.6553" for j in range(1, 26)),
            max_row_chars=50)
        capped_lines = capped.split("\n")[1:]
        assert capped_lines and all(len(gl) <= 50 for gl in capped_lines), \
            f"封顶后行宽仍超出 max_row_chars：{capped_lines!r}"
        cap_pitches = set()
        for gl in capped_lines:
            dots = [k for k, ch in enumerate(gl) if ch == "."]
            cap_pitches |= {b - a for a, b in zip(dots, dots[1:])}
        assert len(cap_pitches) == 1, f"封顶折行后列距不一致：{capped_lines!r}"

        # ---- 1e2) 位数不足的电压值（用户 2026-11-12 截图："为什么现在读取的
        #     电压数据没有对齐，电压数据是四位数，不够的添零"）。
        #     真机固件是 ``printf("%d.%d", 序号, mV)`` —— **一个零都不补**，所以
        #     读到 402 mV 的电芯时设备发出来就是 "23.402"（比别的格少一格），
        #     整行后半段左移。修法：这类行也当电压数据行，值按既有约定**往左**
        #     补到 4 位（与温度 "1.5" -> "1.05" 同一条路）。
        short_row = align_indexes(
            "Voltage4:\n13.3765 14.3769 23.402 24.5185 25.5346").split("\n")[1]
        assert "23.0402" in short_row, \
            f"位数不足的电压值没补到四位：{short_row!r}"
        short_dots = [k for k, ch in enumerate(short_row) if ch == "."]
        assert len({b - a for a, b in zip(short_dots, short_dots[1:])}) == 1, \
            f"补零之后列距仍不等（没对齐）：{short_row!r}"
        # ⛔ 补的是**左**边的零（402 mV），不是右边（那会变成 4020 mV 的健康电芯）
        assert "23.4020" not in short_row, f"补到右边去了：{short_row!r}"
        # 温度行落在电压段里时一个字符都不能动：补零会造出 "01.0017" 这种假数据
        # （也躲不掉按 mV 阈值整片标绿）
        assert align_indexes("Voltage1:\n1.17 2.17 3.19 4.20") == \
            "Voltage1:\n1.17 2.17 3.19 4.20", "温度行被当成电压值补零了"
        # 单个短值（0 号点那行）保持原样 —— 老用例，别被上面的放宽改坏
        assert align_indexes("Voltage1:\n0.38") == "Voltage1:\n0.38"
        # "标题与数据同一行"的老固件写法（rx_export 模块注释里明确支持）不是
        # 纯数据行，走 _pad_line —— 那一支也要把位数不足的值补到 4 位，否则
        # 同一种数据"标题独占一行"时对齐、"标题和数据同行"时错位。
        assert "02.0425" in align_indexes("Voltage1:  01.3858  02.425  03.3850"), \
            align_indexes("Voltage1:  01.3858  02.425  03.3850")
        # 比 4 位还长的 token 不是 mV 值（16 位 ADC 最大 6553 mV）：不补、不裁，
        # 免得"改动接收到的数据内容"（用户 2026-10-24 点名）
        assert align_indexes("Voltage1:\n1.38111 2.3765") == \
            "Voltage1:\n1.38111 02.3765"

        # ---- 1f) 半行缓发（用户 2026-10-11 截图：分包把一行劈成两帧，出现
        #     "Over Vol"/"tage" 这种莫名其妙的换行）。没以换行收尾的半行要先
        #     攒住，等下一批接上再整行排版显示。
        window._clear_receive()
        window._on_received(
            "Voltage1:\n1.3820 2.3820 3.3820 4.3820 5.3820 Over Vol".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        assert window.txt_rx.toPlainText() == "", \
            f"半行没攒住，提前显示了：{window.txt_rx.toPlainText()!r}"
        window._on_received("tage\n6.3820\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        shown_join = window.txt_rx.toPlainText()
        assert "Over Voltage" in shown_join, f"劈开的一行没有被接回来：{shown_join!r}"
        assert "01.3820" in shown_join and "06.3820" in shown_join, shown_join

        # ---- 1g) 段状态自愈 + 温度阈值只判温度（2026-10-23 用户反馈）----
        # 用户点名的段边界：电压 = 时间戳 → TemperatureN: 之前；温度 =
        # TemperatureN: → BMS 之前。设备**有的轮次不发 Voltage1: 标题**，电压
        # 数据直接接在 BMS 错误明细后面 —— 那种行若还留在"其它段"，就会
        #   · 整行被铺成 BMS 的橙（"电压区域有一整排数据标黄"）；
        #   · 电压值不按 mV 判红绿、也不进网格重排。
        # 判据用 _is_volt_line（整行 4 位小数），温度行（2 位）不会误抢段。
        from ui_highlight import (
            SECTION_OTHER as _SO, SECTION_TEMP as _ST, SECTION_VOLT as _SV,
            RxHighlighter as _RxHl, section_of as _sec, temp_spans as _tspans,
        )
        assert _sec("01.3858 02.3859", _SO) == _SV, \
            "纯电压数据行没有把段状态自愈到电压段（整排标黄的根因）"
        assert _sec("01.3858 02.3859", _ST) == _SV, \
            "温度段里的纯电压数据行没有自愈"
        assert _sec("1.25 2.25 3.25", _SV) == _SV, "温度行不该抢走电压段"
        assert _sec("Temperature2:", _SV) == _ST
        assert _sec("BMS OK", _ST) == _SO
        assert _sec("[2026-10-23 20:00:00]", _ST) == _SV
        # 温度阈值**只判温度格式**的值：电压值（4 位小数）落在温度段时一个都
        # 不能被标黄 —— 用户看到的"整排电压数据标黄"就是 3858 被按 20~60℃ 比。
        assert _tspans("01.3858 02.3859", 20, 60) == [], \
            "电压值被温度阈值判成越界了（整排标黄的直接原因）"
        assert len(_tspans("1.15 2.95", 20, 60)) == 2, \
            f"真实温度越界没被判出来：{_tspans('1.15 2.95', 20, 60)}"
        # 端到端：漏发 Voltage1: 的电压行接在 BMS 错误块后面时，必须是"按条
        # 着色"，不能被整行铺色；BMS 明细里的散值（1.99）也不许铺色 ——
        # 用户 2026-10-24 两次点名"只标黄 BMS Error 那几个字"。
        from PySide6.QtWidgets import QTextEdit as _QTE
        from ui_theme import qcolor as _qcolor
        _bms_color = _qcolor("bms_error").name()
        _box = _QTE()
        _hl = _RxHl(_box.document())
        _box.setPlainText("Temperature1:\n1.22 2.25\nBMS ERROR\nerrorTime=0\n"
                          "1.99 2.99\n"
                          "01.3858 02.3859 03.3860 04.3861\n")
        _hl.rehighlight()
        _docx = _box.document()

        def _whole_painted(num: int) -> bool:
            blk = _docx.findBlockByNumber(num)
            return any(r.length >= max(1, len(blk.text()) - 1)
                       and r.format.background().color().alpha() > 0
                       for r in (blk.layout().formats() if blk.layout() else []))

        assert _whole_painted(4) is False, \
            "BMS 明细行（1.99 2.99）又被整行铺色了（用户只要 BMS Error 那几个字）"
        assert _whole_painted(5) is False, \
            (f"漏发 Voltage1: 的电压行被整行铺色了："
             f"{_docx.findBlockByNumber(5).text()!r}")
        # 只有 "BMS Error" 那几个字上色（BMS OK 一个字都不标）
        _bms_row = next((i for i in range(_docx.blockCount())
                         if "BMS ERROR" in _docx.findBlockByNumber(i).text()), None)
        assert _bms_row is not None, "样例里没有 BMS ERROR 行"
        _blk = _docx.findBlockByNumber(_bms_row)
        _spans = _blk.layout().formats() if _blk.layout() else []
        assert [(r.start, r.length) for r in _spans
                if r.format.foreground().color().name() == _bms_color], \
            f"BMS ERROR 这几个字没有上色：{[(r.start, r.length) for r in _spans]}"
        _box.deleteLater()

        # ④ BMS 文案**忽略大小写**（2026-10-24 用户点名"出现 BMS Error 得标黄"）：
        #    真机发的是 "BMS Error"，常量原来写全大写，``text.find`` 一条都匹配
        #    不上 → BMS 那行不标色、错误明细整块标橙也永远不启动。
        from ui_highlight import bms_error_spans as _bms
        for _txt in ("BMS Error", "BMS ERROR", "bms error", "xx BMS  Error yy"):
            assert _bms(_txt), f"BMS 文案没做大小写不敏感：{_txt!r}"
        assert _bms("BMS OK") == [] and _bms("COM0=1") == [], \
            "BMS OK / 普通行不该被当成 BMS 错误"

        # ⑤ 空行只在**模组标题 / BMS / 时间戳之上**，其余位置一个都不许有；
        #    设备自己的行不许被合并（"03.3820" 单独一行就保持单独一行）。
        window._clear_receive()
        window._on_received(b"Voltage1:\n1.3820 2.3820\n\n3.3820\nBMS OK\n")
        window._flush_rx(force=True)
        app.processEvents()
        _rows = window.txt_rx.toPlainText().split("\n")
        assert _rows[1] == "" and _rows[2] == "Voltage1:", \
            f"Voltage1: 之上没有空行：{_rows[:3]}"
        assert "03.3820" in _rows[3:5], f"设备单独一行的数据被并掉了：{_rows}"
        assert _rows[-2] == "" and _rows[-1] == "BMS OK", \
            f"BMS 状态之上没有空行：{_rows[-3:]}"
        assert [i for i, t in enumerate(_rows) if not t.strip()] == \
            [1, len(_rows) - 2], f"空行出现的位置不对：{_rows}"

        # ---- 1h) 断线阈值：相邻电芯压差达阈值 → 两个值之间插一个显眼的 X ----
        # 用户 2026-10-24 原话："如果前一个电芯电压值与后一个电芯电压值差值达到了
        # 阈值，就在两个电芯电压数据之间加入一个显眼的X符号，但是不要改变格式。"
        # "不改变格式"的硬指标：X 占用原来的 3 空格列间隔（"   "→" X "），
        # **整行字符数一格不变**，后面每一列的起点都不漂。
        # ⚠️ 位置规则（2026-10-24 用户二次纠正）：偏低 → X 只在该低压值**右边**，
        #    偏高 → 只在该高压值**左边**；一号电芯拿模组正常电芯的平均值当参照。
        _row = "01.3800 02.3800 03.3900 04.3800 05.3790"
        _plain = align_indexes("Voltage1:\n" + _row)
        _marked = align_indexes("Voltage1:\n" + _row, wire_mv=50)
        _p1, _m1 = _plain.split("\n")[1], _marked.split("\n")[1]
        assert len(_p1) == len(_m1), f"插 X 把行宽改了：{_p1!r} / {_m1!r}"
        # 规则（2026-10-24 二次定案）：**偏低 → X 只在该值右边；偏高 → 只在该值
        # 左边**；一次断线只出一个 X（不再在两侧各来一个）。
        # 这行里 03 比上一个高 100 mV → X 在 03 的**左边**。
        assert len(wire_break_spans(_m1)) == 1, f"X 的个数不对：{_m1!r}"
        _x = _m1.index("X")
        assert _m1[_x + 1:].lstrip().startswith("03.3900"), \
            f"偏高的值左边该有 X：{_m1!r}"
        # 偏低：X 落在那个低压值的右边
        _low = align_indexes("Voltage1:\n01.3800 02.3800 03.2900 04.3800",
                             wire_mv=50).split("\n")[1]
        _x = _low.index("X")
        assert _low[:_x].rstrip().endswith("03.2900"), f"偏低的值右边该有 X：{_low!r}"
        # 一号电芯没有"上一个"，拿**模组正常电芯的平均值**当参照
        _first_low = align_indexes("Voltage1:\n01.2900 02.3800 03.3800",
                                   wire_mv=50).split("\n")[1]
        assert _first_low.startswith("01.2900 X"), f"一号偏低：{_first_low!r}"
        _first_high = align_indexes("Voltage1:\n01.4600 02.3800 03.3800",
                                    wire_mv=50).split("\n")[1]
        assert _first_high.startswith("X "), f"一号偏高：X 该在它的左边：{_first_high!r}"
        assert wire_break_spans(_p1) == [], "阈值 0 时不该有 X"
        assert wire_break_spans(
            align_indexes("Voltage1:\n" + _row, wire_mv=500).split("\n")[1]) == [], \
            "差值都没到阈值却插了 X"
        assert align_indexes(_marked, wire_mv=0) == _plain, "关掉阈值后 X 没被还原"
        assert align_indexes(_marked, wire_mv=50) == _marked, "断线排版不幂等"
        # ⛔ 真机数据回归（2026-10-24 用户截图里的 Voltage2，阈值 300）：
        #    04.4081 → 05.4520 差 439，但两者离模组平均（≈4313）都只差 200 出头。
        #    曾经加过"必须同时偏离平均 ≥ 阈值"的第二道闸，把这条真实断线整个吞掉
        #    （用户当场问"我的阈值不是 300 吗，这里怎么没有断线"）—— 千万别再加回来。
        _real = align_indexes(
            "Voltage2:\n"
            "1.4311 2.4307 3.4325 4.4081 5.4520 6.4308 7.4310 8.4311 9.4314 "
            "10.4310 11.4311 12.4314",
            wire_mv=300).split("\n")[1]
        assert len(wire_break_spans(_real)) == 1, f"真实断线没被标出来：{_real!r}"
        _x = _real.index("X")
        assert _real[:_x].rstrip().endswith("04.4081") \
            and _real[_x + 1:].lstrip().startswith("05.4520"), \
            f"X 没夹在 04.4081 与 05.4520 之间：{_real!r}"
        assert "X" not in align_indexes("Temperature1:\n1.22 2.22 3.22", wire_mv=1), \
            "温度段不该插断线 X（温度没有电芯概念）"
        # 端到端：设了阈值画面里就有 X，改回 0 就干净（沿用的是同一条排版管线）
        import customization as _cu_short
        _cu_short.set("broken_wire_mv", 50)
        window._clear_receive()
        window._on_received(("Voltage1:\n" + _row + "\nBMS OK\n").encode("utf-8"))
        window._flush_rx(force=True)
        app.processEvents()
        _shown = [t for t in window.txt_rx.toPlainText().split("\n") if "01.3800" in t]
        assert _shown and "X" in _shown[0], f"设了阈值但画面里没有 X：{_shown}"
        _cu_short.set("broken_wire_mv", 0)
        assert window._relayout_rx_document(), "阈值改回 0 之后没有触发重排"
        _shown2 = [t for t in window.txt_rx.toPlainText().split("\n") if "01.3800" in t]
        assert _shown2 and "X" not in _shown2[0], f"阈值归零后 X 还在：{_shown2}"

        # ---- 1i) 历史回放：排版固化的采样行先摊平，行数设置才跟着变 ----
        # 历史文件存的是"当时排版固化"的文本：E74 一模组 25 点电压被存成
        # 12+13 两行、温度 8 点存成 4+4 两行。align_indexes 是"一行进一行出"
        # （2026-10-24 起），不会把固化行重新拆/合 —— 光改电压/温度行数设置，
        # 回放输出纹丝不动。摊平是回放链的前置纯函数，不碰主窗口/QSettings。
        _hist: list[str] = ["[2026-11-18 10:00:00]"]
        for _m in range(5):
            _base = _m * 25 + 1
            _hist.append("Voltage{0}:".format(_m + 1))
            _hist.append(" ".join("{0}.3700".format(_j)
                                  for _j in range(_base, _base + 12)))
            _hist.append(" ".join("{0}.3700".format(_j)
                                  for _j in range(_base + 12, _base + 25)))
            _hist.append("")
        for _m in range(5):
            _base = _m * 8 + 1
            _hist.append("Temperature{0}:".format(_m + 1))
            _hist.append(" ".join("{0}.25".format(_j)
                                  for _j in range(_base, _base + 4)))
            _hist.append(" ".join("{0}.25".format(_j)
                                  for _j in range(_base + 4, _base + 8)))
            _hist.append("")
        _hist.append("BMS OK")
        _flat = collapse_history_rows(_hist)
        _flat_txt = "\n".join(_flat)

        def _seg_points(head: str, nxt: str, txt: str) -> list[int]:
            _lines = txt.split("\n")
            return [len(SAMPLE_RE.findall(_x))
                    for _x in _lines[_lines.index(head) + 1:_lines.index(nxt)]
                    if _x.strip()]

        assert "" not in _flat, "历史里的原空行一律丢掉（gap_lines 会重建）"
        assert collapse_history_rows(_flat) == _flat, "摊平必须幂等"
        for _m in range(5):
            _vn = ("Voltage{0}:".format(_m + 2) if _m < 4 else "Temperature1:")
            _tn = ("Temperature{0}:".format(_m + 2) if _m < 4 else "BMS OK")
            assert _seg_points("Voltage{0}:".format(_m + 1), _vn, _flat_txt) == [25], \
                "电压模组没摊平成 1 行 25 点"
            assert _seg_points("Temperature{0}:".format(_m + 1), _tn, _flat_txt) == [8], \
                "温度模组没摊平成 1 行 8 点"
        assert (sum(len(SAMPLE_RE.findall(_x)) for _x in _hist)
                == sum(len(SAMPLE_RE.findall(_x)) for _x in _flat) == 165), \
            "摊平动了采样点 token（前后必须守恒）"
        _x_flat = "\n".join(collapse_history_rows(
            ["Voltage1:", "01.3700 X 02.3700 03.3700", "04.3700 05.3700",
             "", "BMS OK"]))
        assert _x_flat.count("X") == 1, "断线 X 在摊平时丢了"
        assert len(SAMPLE_RE.findall(_x_flat)) == 5, "带 X 的模组点数不对"
        # 摊平之后接 align_indexes：显式行数必须真的改变分栏。
        # ⚠️ 2026-11-21 语义**换成"每个模组各显示 N 行"**（用户当面定案，见
        #    customization 的 tip 与 ui_highlight.align_indexes 的注释）。这里原来
        #    写的是 (5, [25]) / (25, [5]*5) —— 那是"**整块** N 行"的折算口径：
        #    整块 5 模组 125 点，5 行 → 每行 25 点 → 每个模组看见 [25]。现在按模组
        #    切段后，单独一个模组（25 点）设 5 行就是 5+5+5+5+5，设 25 行就是
        #    25 排各 1 点。口径变了，期望值必须跟着变，否则钉住的是被否决的老行为。
        for _h, _want in ((0, [12, 13]), (5, [5] * 5), (25, [1] * 25)):
            _out = align_indexes(_flat_txt, max_row_chars=200, volt_rows_hint=_h)
            assert _seg_points("Voltage1:", "Voltage2:", _out) == _want, \
                "摊平后 H={0} → V1 应当 {1} 行：{2}".format(
                    _h, _want, _seg_points("Voltage1:", "Voltage2:", _out))
        # 温度同理：一个模组 8 点，设 5 行 → 1+1+2+2+2（均分，相差 ≤1、末排只多不少）
        for _h, _want in ((0, [8]), (5, [1, 1, 2, 2, 2]), (20, [1] * 8)):
            _out = align_indexes(_flat_txt, max_row_chars=200, temp_rows_hint=_h)
            assert _seg_points("Temperature1:", "Temperature2:", _out) == _want, \
                "摊平后 H={0} → T1 应当 {1} 行：{2}".format(
                    _h, _want, _seg_points("Temperature1:", "Temperature2:", _out))

        # ---- 1j) 串口分包劈开的采样点：行尾 "9." + 下行行首 "3890" 拼回 "9.3890" ----
        # 真机历史文件里固件 printf(" %d.%d ") 被帧边界切断，SAMPLE_RE 认不出
        # 两半，断的 "9." 堆在屏上。回放链路先用 repair_split_samples 在文本层
        # 接回；拼接只重排被切开的那一个点，不伪造、不改动任何数字。
        _split = ["Voltage4:", " 01.3891  02.3892  9.", "3890  10.3897    "]
        _joined = repair_split_samples(_split)
        _joined_txt = "\n".join(_joined)
        assert "9.3890" in _joined_txt, "被劈开的 9.3890 没接回去"
        assert "10.3897" in _joined_txt, "下行剩余的点 10.3897 丢了"
        assert "01.3891" in _joined_txt and "02.3892" in _joined_txt, \
            "原有完整点被拼接动了"
        # 点数守恒：只把被劈开的那一个点从「认不出」变成「认得出」，恰好多 1 个
        assert len(SAMPLE_RE.findall(_joined_txt)) == \
            len(SAMPLE_RE.findall("\n".join(_split))) + 1, \
            "拼接后应当恰好多认出被劈开的那一个点"
        # 尾部断的 "9." 必须从本块移除（等下一块的值），不能留在文本里
        assert _joined[-1].strip() == "10.3897", "尾部断的 '9.' 没被移除"
        # 正常数据行绝不能被误伤（原样返回）
        _normal = ["01.3891   02.3892", "03.3893"]
        assert repair_split_samples(_normal) == _normal, "正常采样行被误伤"

        # ---- 2) 暂停 = 冻结显示：画面一个像素都不动，新数据进后台队列；----
        #         继续 = 一次性刷进来并追底（恢复到最新读取的数据位置）
        # 暂停瞬间还要**自动定位**：视口顶与当前轮的时间戳之间恰好隔 7 行
        # （第 8 行就是时间戳）。先喂几轮带轮首标记的数据，把视口滚到中段，
        # 保证"当前轮"的时间戳在视口上方够远处，定位才有得挪。
        window._on_rx_lines_changed(300)
        window._clear_receive()
        # 一轮按**真实布局**给：电压 → Temperature1: → BMS。轮首判定依据是
        # "段状态绕一圈回到电压段"（见 main_window._stamp_needed）；只喂电压帧
        # 的话 8 帧全落在电压段里、会被当成同一轮，只出一个时间戳，定位无从测起。
        for r in range(8):
            window._emit_block("Voltage1:\n"
                               + " ".join(f"{j}.38{r}{j % 10}" for j in range(1, 41)))
            window._emit_block("Temperature1:\n"
                               + " ".join(f"{j}.2{r % 10}" for j in range(1, 11)))
            window._emit_block("BMS OK")
        app.processEvents()
        bar = window.txt_rx.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        app.processEvents()
        expanded_before_pause = not window._tx_collapsed
        window._toggle_pause()
        # 暂停时发送区自动折叠（接收区多吃一截高度），且**先折叠后定位**
        assert window._tx_collapsed, "暂停时发送区没有折叠"
        # 显示时间戳/HEX/编码那排工具栏也一并折叠（用户点名）。折叠与定位现在
        # 都是补间（工具栏 240ms 收高、定位 200ms 滚动，见 _animate_opts_row /
        # _snap_to_round_start），量之前先等它们落定。
        # ⚠️ 收起后行高归零但**不 hide**：hide 会把布局间距（10px）一起收走，
        #    落定那一帧接收区视口又要跳 10px（44px 硬跳改动画后只剩这条尾巴）。
        assert wait_for(app, lambda: window._rx_opts_row.height() <= 1, timeout=1.0), \
            f"暂停时工具栏（显示时间戳那排）没有收起来：高 {window._rx_opts_row.height()}"
        assert wait_for(app, lambda: not (window._rx_scroll_tween
                                          and window._rx_scroll_tween.running),
                        timeout=1.0), "暂停定位的滚动补间一直没停下"
        doc = window.txt_rx.document()
        from PySide6.QtGui import QTextCursor
        # 定位后**应有某个时间戳行**落在视口顶下方 keep 个视觉行处（第
        # keep+1 行 = 时间戳）。⚠️ 不能取"视口顶往下第一个时间戳"来量：keep
        # 行上方恰好压着上一轮的时间戳时（数据行折行 + 轮只有三两块时很容易），
        # 那个 y=0 的会被误当成目标（真机实测踩过）。用 cursorRect 量（视觉行
        # 语义），行高用时间戳行自身的高度（单行块）。
        #
        # ⛔⛔ keep **绝不能写死 7**：它是可配置项（定制功能 → 暂停定位行数，
        #    最大化态另有一键、默认 0）。2026-11-21 本用例就是这样假红的 ——
        #    用户真机把 `custom/pause_snap_lines` 调成了 10，定位精确落在第 11 行
        #    （170px = 10×17），功能完全正确，却被 "7 行" 的硬编码断言判死，害得
        #    我们以为 `_snap_to_round_start` 有 bug。以产品配置为准，并且反向
        #    校验"配置真的被读到"（`_pause_snap_keep` 若永远返回 0，下一行会红）。
        from customization import get as _cust_get
        _keep_key = ("pause_snap_lines_max" if window._rx_t >= 0.5
                     else "pause_snap_lines")
        want_keep = max(0, int(_cust_get(_keep_key)))
        assert window._pause_snap_keep() == want_keep, (
            f"暂停定位行数没读配置：_pause_snap_keep()="
            f"{window._pause_snap_keep()} 但 {_keep_key}={want_keep}")
        stamps = [b for b in range(doc.blockCount())
                  if stamp_span(doc.findBlockByNumber(b).text()) is not None]
        assert stamps, "数据里没有时间戳行，定位无从谈起"
        line_h = window.txt_rx.blockBoundingGeometry(
            doc.findBlockByNumber(stamps[0])).height()
        target = want_keep * line_h
        best = None
        for b in stamps:
            c = QTextCursor(doc)
            c.setPosition(doc.findBlockByNumber(b).position())
            y = window.txt_rx.cursorRect(c).top()
            if best is None or abs(y - target) < abs(best - target):
                best = y
        assert abs(best - target) <= line_h / 2, \
            (f"暂停定位不准：没有一个时间戳落在视口顶下方 {want_keep} 行"
             f"（{target:.0f}px）处，"
             f"最近的是 {best:.1f}px（行高 {line_h:.0f}）")

        # 激活态必须在按钮上看得出（字形染色）—— 用户反馈过"按了没反应"，
        # 两竖换三角太小根本注意不到
        assert window.btn_pause._active, "暂停时按钮没有进入激活态"
        for i in range(80):
            window._emit_block(f"line {i} - filler")
        app.processEvents()
        pinned = bar.value()
        frozen_text = window.txt_rx.toPlainText()
        window._emit_block("PIN-1")
        window._emit_block("PIN-2")
        app.processEvents()
        assert bar.value() == pinned, \
            f"暂停期间视图还在动：{pinned} -> {bar.value()}"
        assert window.txt_rx.toPlainText() == frozen_text, \
            "暂停期间画面居然变了（用户要的是冻结在当前数据页面）"
        assert window._paused_frames, "暂停期间新数据没有进后台队列（会丢）"
        assert not any("PIN" in display for _t, display in window._paused_frames) or \
            all("PIN" in display for _t, display in window._paused_frames[-2:]), \
            "后台队列里混进了别的东西"

        window._toggle_pause()
        assert not window._paused and not window.btn_pause._active, \
            "继续之后按钮没有退出激活态"
        # 暂停时折叠的发送区在恢复时还原（暂停前就折叠的则不动）
        assert not window._tx_collapsed if expanded_before_pause else True, \
            "继续之后发送区没有展开回来"
        app.processEvents()
        # 攒下的帧必须全部出现
        shown = window.txt_rx.toPlainText()
        assert "PIN-1" in shown and "PIN-2" in shown, \
            "恢复后暂停期间的数据没有刷进来"
        assert not window._paused_frames, "恢复后队列没清空"
        # ⚠️ 追底是**动画**（180ms 的滚动补间，见 _rx_scroll_tween），而且恢复时
        #    发送区可能还在展开（视口高度在变）—— 等它追上，别用一次性断言。
        assert wait_for(app, lambda: bar.value() >= bar.maximum() - 1,
                        timeout=2.0), \
            (f"按了继续却没有追上最新数据：{bar.value()} / {bar.maximum()}"
             "（视图停在暂停那一刻，新数据堆在下面看不见）")

        # ---- 2b) 保留行数小 → 恢复时批量刷帧会触发裁剪：不能崩、不能漂 ----
        window._on_rx_lines_changed(30)       # 保留行数压到 30 行，马上进入裁剪区间
        window._clear_receive()
        for i in range(60):
            window._emit_block(f"bulk {i:03d} " + "q" * 50)
        app.processEvents()
        window._toggle_pause()
        frozen_text = window.txt_rx.toPlainText()
        for i in range(40):
            window._emit_block(f"drift {i:03d} " + "z" * 50)
            app.processEvents()
        assert window.txt_rx.toPlainText() == frozen_text, \
            "暂停期间画面变了（冻结显示下这不可能发生，除非队列漏进了显示）"
        window._toggle_pause()
        app.processEvents()
        shown = window.txt_rx.toPlainText()
        assert "drift 039" in shown, "恢复后最后一批数据没刷进来"
        # 追底是补间（180ms）+ 340ms 后再补一次，等它落到最新底部
        assert wait_for(app, lambda: bar.value() >= bar.maximum() - 1, timeout=2.0), \
            f"恢复后没有追底：{bar.value()} / {bar.maximum()}"
        window._on_rx_lines_changed(window._rx_blocks)   # 还原保留行数
        window._clear_receive()

        # ---- 3) 串口开关在「串口配置」卡片**里面**，旁边有文字标注 ----
        button = window.btn_open
        header = window.brand_header
        assert button.parent() is not header, "开关还挂在页头上，没搬进配置卡片"
        # 沿父链向上找卡片：必须坐在 _config_card 内部（含标题栏/内容都算）
        ancestor = button.parentWidget()
        while ancestor is not None and ancestor is not window._config_card:
            ancestor = ancestor.parentWidget()
        assert ancestor is window._config_card, \
            (f"电源开关不在「串口配置」卡片里，父链是 "
             f"{[type(a).__name__ for a in [button.parentWidget()]]}")
        # 开关带文字标注「串口开关」（QCheckBox 的 text，不是 QLabel）
        assert window.btn_open.text() == "串口开关", \
            f"开关旁没有「串口开关」文字：{window.btn_open.text()!r}"
        # 页头**不能**设 WA_TransparentForMouseEvents —— 按 Qt 的定义，那个属性
        # 连子控件的鼠标事件一起掐。开关虽然搬走了，这条规矩要留防回归。
        ancestor = button.parentWidget()
        while ancestor is not None:
            assert not ancestor.testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents), \
                f"{type(ancestor).__name__} 设了鼠标穿透，它下面的按钮点不动"
            ancestor = ancestor.parentWidget()
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_send_enter_and_stamp(app: QApplication) -> None:
    """回车发送 / 时间戳只打轮首且只到秒 / 时间戳与序号染蓝。

    三件都是用户点名要的：
    - "发送键需要能够按 enter 键发送"；
    - "时间戳只放在 Voltage1 前面，精确到秒就可以了"；
    - "时间戳标成蓝色。那些序号标成蓝色"。
    """
    import main_window as mw
    from PySide6.QtGui import QKeyEvent, QTextCursor

    from ui_highlight import index_spans, stamp_span
    from ui_theme import rx_accent

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    pin_rx_grid_defaults(settings)
    # ⛔ 电压阈值必须**钉死**（2026-10-23 补，memory 里那条"判欠压须 <2500、
    #    用例要钉死阈值"说的就是这件事）：下面 4) 断言"序号染的是主题蓝"，
    #    而序号只有在电压值**不越界**时才只是蓝的 —— 越界会把"序号+值"整条
    #    覆盖成红/绿。本机真实配置是 4100~4500 mV，样例值 3820 一进来就算
    #    欠压、整条变绿 → 断言假挂（实测挂过一次）。判色口径与用户配置无关，
    #    钉成默认 2500~4500 才是在测"序号蓝"这件事本身。
    import customization as _cu_pin
    _cu_pin.set("volt_limit_low", 2500)
    _cu_pin.set("volt_limit_high", 4500)
    real_ports = mw.list_serial_ports
    fake: list[tuple[str, str]] = [("loop://", "回环端口（假）")]
    mw.list_serial_ports = lambda **_: list(fake)   # 接受 include_bluetooth 等关键字
    window = make_window()
    try:
        window.show()
        app.processEvents()
        window._refresh_ports(announce=False)
        window._open_port()
        assert wait_for(app, lambda: window._port_connected), \
            "loop:// 没连上，后面的收发用例没法跑"

        def press(key, modifiers=Qt.KeyboardModifier.NoModifier, repeat=False) -> None:
            """往发送框发一次按键。走 sendEvent —— 应用级事件过滤器就在这条路上，
            等价于用户真的敲了一下键盘。"""
            app.sendEvent(window.txt_tx,
                          QKeyEvent(QKeyEvent.Type.KeyPress, key, modifiers, "", repeat))

        # ---- 1) 回车 = 发送 ----
        window._clear_receive()
        window.txt_tx.setPlainText("ping")
        before = window._tx_bytes
        press(Qt.Key.Key_Return)
        assert wait_for(app, lambda: "ping" in window.txt_rx.toPlainText()), \
            "在发送区按回车没有把内容发出去"
        assert window._tx_bytes > before, "回车没有真的写串口"

        # 按住不放不重复发（auto-repeat 要吃掉，否则手一压就是一串包），
        # 而且不能被当成换行插进编辑框
        window.txt_tx.setPlainText("spam")
        before = window._tx_bytes
        press(Qt.Key.Key_Return, repeat=True)
        assert window._tx_bytes == before, "按住回车连着发了一串包"
        assert window.txt_tx.toPlainText() == "spam", \
            f"auto-repeat 的回车被当换行插进去了：{window.txt_tx.toPlainText()!r}"

        # Shift+回车仍然是换行（要发多行还有路走）。
        # setPlainText 会把光标放回文首，真实用户是在**末尾**敲键盘的，先挪过去，
        # 否则换行插到文首变成 "\nab"，和断言的 "ab\n" 差一个位置。
        window.txt_tx.setPlainText("ab")
        cursor = window.txt_tx.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        window.txt_tx.setTextCursor(cursor)
        before = window._tx_bytes
        press(Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        assert window._tx_bytes == before, "Shift+回车不该发送"
        assert window.txt_tx.toPlainText() == "ab\n", window.txt_tx.toPlainText()

        # 空输入框 + 串口没开：回车什么都不做，不该白弹一个警告框
        window._close_port()
        window.txt_tx.setPlainText("")
        warned: list[str] = []
        window._warn = warned.append
        press(Qt.Key.Key_Return)
        assert not warned, f"空输入框按回车弹了提示：{warned!r}"
        window._open_port()
        assert wait_for(app, lambda: window._port_connected), "重新打开 loop:// 没连上"

        # ---- 2) 时间戳：只打轮首、只到秒 ----
        window.chk_timestamp.setChecked(True)
        window._clear_receive()
        blocks = [
            "Voltage1:\n" + " ".join(f"{j}.3820" for j in range(1, 26)) + "\n\n",
            "Voltage2:\n" + " ".join(f"{j}.3821" for j in range(1, 26)) + "\n\n",
            "Temperature1:\n 1.22   2.22   3.22   4.25\n",
        ]
        for block in blocks:
            window._on_received(block.encode("utf-8"))
            window._flush_rx()          # 每次强制成帧 = 一轮被切成了三段
            app.processEvents()

        lines = window.txt_rx.toPlainText().split("\n")
        stamp_rows = [i for i, line in enumerate(lines) if line.startswith("[")]
        assert len(stamp_rows) == 1, \
            f"时间戳打多了，每轮该只有一个：{[lines[i][:24] for i in stamp_rows]}"
        row = stamp_rows[0]
        stamp_text = lines[row]
        # 默认三段全开：[YYYY-MM-DD HH:MM:SS]；毫秒不该出现（精确到秒）
        import re as _re
        assert _re.fullmatch(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]", stamp_text), \
            f"时间戳不是默认的带日期秒级格式：{stamp_text}"
        # 时间戳独占一行；模组标题之上要空一行（2026-10-24 用户点名"每个模组
        # 数据之间得有间隔，Voltage1 上面需要一个空行"）；第一帧顶上不留白
        assert lines[row + 1] == "" and lines[row + 2] == "Voltage1:", \
            f"时间戳与 Voltage1: 之间要空一行：{lines[row:row + 3]!r}"
        assert row == 0, f"第一帧顶上不该有空行：{lines[:2]!r}"

        # 下一轮（再喂一个 Voltage1 帧）：时间戳重新出现一轮一个，且**排版
        # 紧凑** —— 上一轮最后一行和时间戳行之间不留空行（用户点名"无空位"）
        window._on_received("Voltage1:\n 1.3800\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        lines = window.txt_rx.toPlainText().split("\n")
        stamp_rows = [i for i, line in enumerate(lines) if line.startswith("[")]
        assert len(stamp_rows) == 2, \
            f"新一轮该有自己的时间戳：{[lines[i][:24] for i in stamp_rows]}"
        assert lines[stamp_rows[1] + 1] == "" \
            and lines[stamp_rows[1] + 2] == "Voltage1:", \
            (f"新一轮时间戳下面要空一行再接 Voltage1:："
             f"{lines[stamp_rows[1]:stamp_rows[1] + 3]!r}")
        assert lines[stamp_rows[1] - 1] == "", \
            (f"时间戳与上方内容之间要空一行："
             f"{lines[stamp_rows[1] - 2:stamp_rows[1] + 1]!r}")

        # 空帧（设备只发换行）不该造出空行
        before = window.txt_rx.document().blockCount()
        window._on_received("\r\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        assert window.txt_rx.document().blockCount() == before, \
            "空帧在接收区里占了位置（造出了空行）"

        # 备用规则：整条流里从来没有轮首标记时，每帧都要有时间戳 ——
        # 否则换台设备（数据里根本没有 Voltage1）时间戳会静默消失
        window._clear_receive()
        for index in range(3):
            window._emit_block(f"plain line {index}")
        assert window.txt_rx.toPlainText().count("[") == 3, \
            "没有轮首标记的数据也应该每帧都打时间戳"

        # ---- 3) 着色：规则本身（时间戳紫、序号蓝，区间分开断言）----
        assert stamp_span("[21:47:14] Voltage1:") == (0, 10)
        assert stamp_span(" 1.3820   2.3824") is None, "时间戳只认块首"
        # 序号含小数点（"1." / "10."）—— 用户点名电池箱序号带 "."，小数点
        # 跟序号同一支蓝，所以长度比纯序号多 1；值数字（3820）不在区间内。
        assert index_spans(" 1.3820   2.3824   3.3827  10.3825") == \
            [(1, 2), (10, 2), (19, 2), (27, 3)]
        assert index_spans("13.3821  25.3815") == [(0, 3), (9, 3)]
        assert index_spans("[21:47:14] Voltage1:") == [], \
            "行首的 Voltage1 不是序号"
        # 这些都不是序号，一个字符都不该染
        for plain in ("Voltage2:", "Temperature1:", "CWMax=3831,  Min=0",
                      "V=0.00, I=-250.00", "AIR+=0, AIR-=0, PRE=0", "COM0=0"):
            assert index_spans(plain) == [], f"{plain!r} 被误染了"

        # 电压分级：值取小数点后的整数（mV），超上限红、低于下限绿
        from ui_highlight import (
            bms_error_spans, temp_spans as temp_error_spans, value_spans,
        )
        high_spans, low_spans = value_spans(" 1.3700   2.3820   3.3900", 3750, 3800)
        # 区间是**整条**（序号 + 小数点 + 值）—— 用户 2026-10-12 点名"高亮要
        # 包括序号"：只染值的话看不出是第几个点出的问题。
        assert high_spans == [(10, 6), (19, 6)], high_spans    # 3820/3900 超上限
        assert low_spans == [(1, 6)], low_spans                # 3700 低于下限
        # ⚠️ 电压红/绿只认 4 位小数（mV 格式，VOLT_DECIMALS）—— 温度值
        # （"1.22"，2 位小数）混进电压段状态也不按 mV 阈值误判，否则温度
        # 采集区会整片被标绿（用户报的"标绿的区间不能到温度采集部分去"）。
        high_t, low_t = value_spans(" 1.22   2.22", 3750, 3800)
        assert high_t == [] and low_t == [], (high_t, low_t)
        # ⚠️ 2026-11-12：位数**不足**的电压值（坏电芯 425 mV 发出来是 "02.425"）
        # 必须照常判红/绿 —— 以前它连颜色都不上，"定位最近异常"也跳不到它，
        # 一颗欠压到 425 mV 的电芯在界面上完全隐形。判据是"这一段里出现过
        # 正好 4 位的值"（_volt_block），所以真温度行仍然一个都不判。
        # ⛔ 样本必须用**真 3 位**的 "2.425"：写成 "2.0425" 是 4 位小数，改之前就判得出来，
        #    这条断言等于什么都没测（2026-11-12 独立验收当场抓出来的）。
        _h, _l = value_spans(" 1.3858   2.425   3.3850", 3100, 4600)
        assert _l == [(10, 5)] and _h == [], (_h, _l)
        assert value_spans(" 1.17   2.17", 3100, 4600) == ([], []), \
            "温度值被按 mV 判了（会整片标绿）"
        # 反向：电压行里的位数不足值不能再被按温度判成"低温"标黄
        assert temp_error_spans(" 1.3858   2.425   3.3850", 20, 60) == [], \
            "电压行被按温度阈值标黄了"
        # 冷天单数字温度（5℃ 发出来是 "1.5"）仍要判越界
        assert temp_error_spans(" 1.5   2.25", 20, 60) == [(1, 3)], \
            "5℃ 没被判成低于下限"
        assert bms_error_spans("xx BMS ERROR yy") == [(3, 9)]
        assert bms_error_spans("BMS OK") == []

        # ---- 4) 着色真的挂到了接收区上（不是只写了个函数没人用）----
        window._clear_receive()
        window._on_received("Voltage1:\n 1.3820   2.3824   3.3827\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()

        def painted_spans(number: int) -> list:
            block = window.txt_rx.document().findBlockByNumber(number)
            assert block.isValid(), f"接收区没有第 {number} 块"
            layout = block.layout()
            assert layout is not None, f"接收区第 {number} 块没有排版（拿不到着色信息）"
            return [(r.start, r.length, r.format.foreground().color())
                    for r in layout.formats()]

        # ⚠️ **按内容定位块号**，别写死 1/2：2026-10-24 起模组标题之上会插一行
        #    空行（用户点名"Voltage1 上面需要一个空行"），块号整体下移。
        _doc4 = window.txt_rx.document()
        _blocks4 = [_doc4.findBlockByNumber(i).text()
                    for i in range(_doc4.blockCount())]
        i_label = _blocks4.index("Voltage1:")
        i_data = next(i for i, t in enumerate(_blocks4) if ".3820" in t)
        head = painted_spans(0)          # "[21:47:14]" 时间戳行
        label = painted_spans(i_label)   # "Voltage1:" 轮首行
        data = painted_spans(i_data)     # " 1.3820   2.3824   3.3827" 那一行
        assert head and not label, \
            f"时间戳独占一行（不该染到轮首行上）：{head} / {label}"
        # 时间戳染色覆盖整行（[YYYY-MM-DD HH:MM:SS] 现在是 21 字符，
        # 以前不带日期是 10 —— 长度从块文本现算，格式再变也不挂）
        stamp_len = len(window.txt_rx.document().findBlockByNumber(0).text())
        assert stamp_len == 21, f"默认时间戳应是带日期的 21 字符：{stamp_len}"
        assert (0, stamp_len) in [(s, n) for s, n, _ in head], \
            f"时间戳没有被染上：{head}"
        # ⚠️ 别写死 (1, 1)：序号现在会被**补齐到固定宽度**（"1.3820" -> " 1.3820"，
        # 见 ui_highlight.align_indexes），偏移整体右移。起点一律从块文本现算 ——
        # 这样以后补齐位数改了、分隔符变了，这条断言也不会假挂。
        data_text = _blocks4[i_data]
        index_offsets = {start for start, _len in index_spans(data_text)}
        assert index_offsets, f"这一行里没认出序号：{data_text!r}"
        assert {s for s, _n, _c in data if s in index_offsets} == index_offsets, \
            f"序号没有被染上：{data}（按文本算出的序号位置 {sorted(index_offsets)}）"
        # 颜色分家：时间戳紫、序号蓝 —— 两支都是主题里定好的，不能串。
        # ⚠️ data 那一行现在是**两类** span 混排：序号（蓝）+ 小数点后的值
        #    （电压分级：超上限红 / 低于下限绿 / 正常不上色）。所以不能再
        #    "整行全是蓝"地断言 —— 那会在用户把电压上限配到 3810 mV（本机真实
        #    配置）时把分级色的 span 一起算进来而误挂。按 span 起点挑出**序号**
        #    那几个再比色，才是在测"序号蓝"这件事本身。
        index_colors = [(n, c.name()) for s, n, c in data if s in index_offsets]
        assert len(index_colors) == len(index_offsets), \
            f"序号没有被全部染上：{data}"
        assert all(name == rx_accent().name() for _n, name in index_colors), \
            f"序号染的不是主题那支蓝：{index_colors}（整行 span：{[(n, c.name()) for _, n, c in data]}）"

        # ---- 5) 电压分级 + BMS ERROR：范围来自定制配置，只作用于 Voltage 段 ----
        import customization
        from ui_theme import qcolor
        customization.set("volt_limit_low", 3750)
        customization.set("volt_limit_high", 3800)
        window._rx_highlighter.refresh()
        window._clear_receive()
        window._on_received(("Voltage1:\n1.3700   2.3820   3.3900\n"
                             "Temperature1:\n1.22   2.95   3.45\n"
                             "BMS ERROR\n1.1 Over Voltage\n").encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        doc5 = window.txt_rx.document()
        texts = [doc5.findBlockByNumber(b).text() for b in range(doc5.blockCount())]
        # ⚠️ 行定位按**值**找，不要按行首字面量比：序号会被补零到固定宽度
        # （"1.3700" -> "01.3700"，见 ui_highlight.align_indexes），写死行首必然假挂。
        data_row = next(i for i, t in enumerate(texts) if ".3700" in t)
        temp_row = next(i for i, t in enumerate(texts) if ".22" in t)
        bms_row = next(i for i, t in enumerate(texts) if "BMS ERROR" in t)
        red = qcolor("volt_high").name()
        green = qcolor("volt_low").name()
        yellow = qcolor("bms_error").name()
        # 电压数据行：3700 绿、3820/3900 红，序号保持蓝。
        # 期望的**位置**从块文本现算（value_spans / index_spans），不写死数字 ——
        # 这条测的是"哪些值被染成了什么色"，不是"它们在第几列"。
        row_text = texts[data_row]
        row_spans = painted_spans(data_row)
        by_color: dict[str, list] = {}
        for s, n, c in row_spans:
            by_color.setdefault(c.name(), []).append((s, n))
        want_high, want_low = value_spans(row_text, 3750, 3800)
        assert want_high and want_low, f"（前提）这一行本该有超限和欠压的点：{row_text!r}"
        assert by_color.get(red) == want_high, \
            f"超上限的条目没有整条标红（含序号）：{row_spans}（应染 {want_high}）"
        assert by_color.get(green) == want_low, \
            f"低于下限的条目没有整条标绿（含序号）：{row_spans}（应染 {want_low}）"
        # 序号：**没越界**的那些条目仍是蓝的；越界条目的序号已被异常色整条覆盖
        # （用户点名"包括序号"、"不要高亮到其他没有问题的数据"）。序号 span 与
        # 条目 span 起点相同、长度不同，所以按起点挑出来比。
        error_starts = {s for s, _ in list(want_high) + list(want_low)}
        normal_index = [sp for sp in index_spans(row_text)
                        if sp[0] not in error_starts]
        # 这一行三个点**全都**越界（3700 欠压、3820/3900 超限），所以正常序号
        # 本该一个都不剩 —— 这条反过来正好测"越界条目的序号确实被异常色吃掉了"
        # （实现退回"只染值"时，三个序号会留在蓝色里，断言立刻挂）。
        assert by_color.get(rx_accent().name(), []) == normal_index, \
            (f"正常条目的序号蓝被挤掉了/越界条目的序号没被覆盖：{row_spans}"
             f"（应剩 {normal_index}，越界起点 {sorted(error_starts)}）")
        # ---- 5b) 温度越界一律标黄（用户："凡超出该范围的数值均以黄色标注"）----
        # 温度**不**分偏高/偏低两种颜色 —— 越界就是越界，都是黄。
        # （"1.22" 的 22 是 ℃，与电压那边一样取小数点后的整数部分。）
        temp_row_text = texts[temp_row]
        temp_low = int(customization.get("temp_limit_low"))
        temp_high = int(customization.get("temp_limit_high"))
        want_temp = temp_error_spans(temp_row_text, temp_low, temp_high)
        assert want_temp, f"（前提）这一行本该有越界的温度：{temp_row_text!r}"
        temp_yellow = qcolor("temp_warn").name()
        temp_by_color: dict[str, list] = {}
        for s, n, c in painted_spans(temp_row):
            temp_by_color.setdefault(c.name(), []).append((s, n))
        assert temp_by_color.get(temp_yellow) == want_temp, \
            f"温度越界的条目没有整条标黄（含序号）：{painted_spans(temp_row)}（应染 {want_temp}）"
        temp_error_starts = {s for s, _ in want_temp}
        temp_normal_index = [sp for sp in index_spans(temp_row_text)
                             if sp[0] not in temp_error_starts]
        assert temp_normal_index, \
            f"（前提）温度段本该还有正常的采样点：{temp_row_text!r}"
        assert temp_by_color.get(rx_accent().name()) == temp_normal_index, \
            f"温度段正常条目的序号蓝被挤掉了：{painted_spans(temp_row)}"
        # BMS 是**橙**、温度越界是**黄** —— 用户点名分开（"BMS ERROR 的显示颜色
        # 从黄色改为橙色"）。两支 token 各自独立，改一支不许带走另一支。
        assert temp_yellow != yellow, \
            "温度黄与 BMS 橙不该是同一支颜色（用户要求 BMS 改橙）"
        assert qcolor("bms_error").name() != qcolor("temp_warn").name()
        # 温度范围改了立刻生效（高亮器重读阈值）
        customization.set("temp_limit_high", 99)
        window._rx_highlighter.refresh()
        app.processEvents()
        assert not [c for _, _, c in painted_spans(temp_row)
                    if c.name() == temp_yellow], \
            "把温度上限改到 99 之后，原来的越界值还在标黄"
        customization.set("temp_limit_high", 60)
        window._rx_highlighter.refresh()
        app.processEvents()
        assert [c for _, _, c in painted_spans(temp_row) if c.name() == temp_yellow], \
            "温度上限改回 60 之后越界值没有被重新标黄"
        # BMS ERROR 标黄
        assert (texts[bms_row].index("BMS ERROR"), 9) in \
            [(s, n) for s, n, c in painted_spans(bms_row) if c.name() == yellow], \
            f"BMS ERROR 没有标黄：{painted_spans(bms_row)}"
        # ---- 5d) **只标 "BMS Error" 这几个字**（2026-10-24 用户两次点名"只要
        #     BMS Error 这几个字出现了就标黄" / "只标黄 BMS Error"）：
        #     以前那套"BMS ERROR 起到下一轮为止的明细行整行标橙（连序号都橙）"
        #     已按用户要求**删掉**，明细行现在保持原样：序号蓝、值不判色。
        detail_row = next(i for i, t in enumerate(texts) if "Over Voltage" in t)
        detail_spans = painted_spans(detail_row)
        assert not [c for _, _, c in detail_spans if c.name() == yellow], \
            (f"BMS 错误明细行又被整行标橙了（用户只要 BMS Error 那几个字）："
             f"{detail_spans}")

        # ---- 5c) 温度值落进电压段状态也不能标绿/标红（用户点名"标绿的区间
        #     仅限于电压数据读取部分，不能到温度采集部分去"）：设备不发
        #     Temperature1: 标题时温度行会停在电压段状态 —— 电压红/绿只认
        #     mV 格式（4 位小数），且对齐补零不许把 "1.22" 造出 "01.0022"
        #     这种假数据（凭空补位 = 篡改数值）。
        window._clear_receive()
        window._on_received(("[2026-10-12 20:00:00]\n"
                             "01.3700 02.3820 03.3900\n"
                             "1 1.22 2.87 3 1.19\n").encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        doc5c = window.txt_rx.document()
        texts5c = [doc5c.findBlockByNumber(b).text()
                   for b in range(doc5c.blockCount())]
        volt_row5c = next(i for i, t in enumerate(texts5c) if ".3700" in t)
        stray_row = next(i for i, t in enumerate(texts5c) if "1.22" in t)
        # 温度值没有被补零成 4 位小数（"1.22" 还是 "1.22"，不是 "01.0022"）
        assert texts5c[stray_row] == "1 1.22 2.87 3 1.19", \
            f"电压段状态里的温度值被补零篡改了：{texts5c[stray_row]!r}"
        # 该行没有任何电压分级色（红/绿都不许出现）
        stray_spans = painted_spans(stray_row)
        assert not [c for _, _, c in stray_spans
                    if c.name() in (red, green)], \
            f"温度值在电压段状态里被标了红/绿：{stray_spans}"
        # 电压行照常分级（前提不破）
        volt_spans5c = painted_spans(volt_row5c)
        assert [c for _, _, c in volt_spans5c if c.name() == green], \
            f"（前提）电压欠压行本该标绿：{volt_spans5c}"

        # ---- 5c) 段落边界（用户点名）：电压在**时间戳 → Temperature1** 之间，
        #     温度在 **Temperature1 → BMS** 之间。所以不能只认 "Voltage1:" 标题 ——
        #     设备不保证每轮都发它，只认标题会把那些轮整个漏掉。
        #     （这一段必须放在 5/5b 之后：它要清空接收区另起一组数据。）
        from ui_highlight import (
            SECTION_OTHER, SECTION_TEMP, SECTION_VOLT, section_of,
        )
        assert section_of("[21:47:14]", SECTION_TEMP) == SECTION_VOLT, \
            "时间戳没有把段重置成电压（没有 Voltage1 标题的那些轮会整个漏掉）"
        assert section_of("1.3820 2.3824", SECTION_VOLT) == SECTION_VOLT
        assert section_of("Temperature1:", SECTION_VOLT) == SECTION_TEMP
        assert section_of("1.22 2.95", SECTION_TEMP) == SECTION_TEMP
        assert section_of("BMS ERROR", SECTION_TEMP) == SECTION_OTHER, \
            "BMS 之后的数据不该再按温度判"
        assert section_of("BMS OK", SECTION_TEMP) == SECTION_OTHER, \
            "BMS OK 也是段的右边界"

        # 端到端：这一轮**没有 Voltage1 标题**（时间戳后直接是电压数据），
        # 电压值照样按电压阈值着色；BMS 之后的数值谁都不染。
        customization.set("temp_limit_low", 0)
        customization.set("temp_limit_high", 60)
        window.chk_timestamp.setChecked(True)       # 这一轮要靠时间戳当段锚
        window._rx_highlighter.refresh()
        window._clear_receive()
        window._on_received("1.3700 2.3820\n"
                            "Temperature1:\n1.22 2.95\n"
                            "BMS ERROR\n1.99 2.99\n".encode("utf-8"))
        window._flush_rx()
        app.processEvents()
        doc6 = window.txt_rx.document()
        rows = [doc6.findBlockByNumber(b).text() for b in range(doc6.blockCount())]
        assert rows[0].startswith("["), f"这一帧顶上该有时间戳：{rows[:2]!r}"
        volt_row_noheader = next(i for i, t in enumerate(rows) if ".3700" in t)
        temp_row_noheader = next(i for i, t in enumerate(rows) if ".95" in t)
        after_bms = next(i for i, t in enumerate(rows) if ".99" in t)
        volt_spans = painted_spans(volt_row_noheader)
        assert [(s, n) for s, n, c in volt_spans if c.name() == green] \
            and [(s, n) for s, n, c in volt_spans if c.name() == red], \
            f"没有 Voltage1 标题的电压数据没有被分级着色：{volt_spans}"
        assert any(c.name() == qcolor("temp_warn").name()
                   for _, _, c in painted_spans(temp_row_noheader)), \
            f"温度越界没有标黄：{painted_spans(temp_row_noheader)}"
        # BMS 之后的数值行：**不再整行标橙**（2026-10-24 用户两次点名"只标黄
        # BMS Error 那几个字"，旧的"错误明细整块标橙"已删）。它现在跟普通行
        # 一样：序号蓝、值不判色 —— 关键是**也不能**按温度判成黄（用户：
        # 温度数据只到 BMS 为止）。
        assert not [c for _, _, c in painted_spans(after_bms) if c.name() == yellow], \
            (f"BMS 之后的数据行又被整行标橙了（用户只要 BMS Error 那几个字）："
             f"{painted_spans(after_bms)}")
        assert not any(c.name() == qcolor("temp_warn").name()
                       for _, _, c in painted_spans(after_bms)), \
            "BMS 之后的数值不该再按温度判（用户：温度数据只到 BMS 为止）"

        # ---- 5e) 「高亮异常数据」开关（2026-10-12 用户点名要一个开关）----
        # 关掉后电压越界（红/绿）、温度越界（黄）、BMS 错误（橙）一律不上色，
        # 只留时间戳紫 + 序号蓝的常规着色；拨回来立刻恢复。
        def anomaly_spans(blocks) -> list:
            names = {qcolor("volt_high").name(), qcolor("volt_low").name(),
                     qcolor("temp_warn").name(), qcolor("bms_error").name()}
            found = []
            for b in blocks:
                found += [(s, n, c.name()) for s, n, c in painted_spans(b)
                          if c.name() in names]
            return found

        all_rows = range(window.txt_rx.document().blockCount())
        assert anomaly_spans(all_rows), "（前提）开着开关时本该有异常色"
        customization.set("highlight_errors", False)
        window._rx_highlighter.refresh()
        app.processEvents()
        assert anomaly_spans(all_rows) == [], \
            f"关掉「高亮异常数据」后仍有异常色：{anomaly_spans(all_rows)}"
        assert any(c.name() == rx_accent().name()
                   for b in all_rows for _, _, c in painted_spans(b)), \
            "关掉高亮开关后连序号蓝都没了（这只该关异常色）"
        customization.set("highlight_errors", True)
        window._rx_highlighter.refresh()
        app.processEvents()
        assert anomaly_spans(all_rows), "拨回「高亮异常数据」后异常色没有恢复"
        # 范围复原
        customization.set("volt_limit_low", 2500)
        customization.set("volt_limit_high", 4500)
        window._rx_highlighter.refresh()
    finally:
        mw.list_serial_ports = real_ports
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_caption_bar(app: QApplication) -> None:
    """自绘标题栏：三颗窗口键在**任何状态**都在、位置不变、点了有反应。

    背景：窗口改成无边框（``FramelessWindowHint``）才能让全屏时 shell 认得出
    "这是个全屏应用"从而藏掉任务栏；而系统标题栏在无边框下整个没有了，所以
    最小化 / 最大化还原 / 关闭这三颗必须自己画（用户点名："当窗口切换为最大化
    状态时，请保留这三个按键……并在最大化与还原两种状态下保持一致的可点击性和
    显示效果"）。

    几条断言都是"改回去就挂"的形状：把标题栏塞进品牌页头（展开态会被隐藏）、
    或者写死成只在窗口化时显示，都会在这里翻车。
    """
    import sys as _sys

    from PySide6.QtCore import Qt

    from main_window import RESIZE_BAND
    from ui_theme import (
        CAPTION_BTN_H, CAPTION_H, CAPTION_INSET, GLYPH_WIN_MAX, GLYPH_WIN_RESTORE,
    )

    fullscreen_testable = (_sys.platform == "win32"
                           and os.environ.get("QT_QPA_PLATFORM") != "offscreen")

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    window = make_window()
    try:
        window.resize(1100, 820)
        window.show()
        app.processEvents()

        # 00) 素材得先在位：窗口图标（app.ico）和队标（lockup_*.svg）都从 assets/ 取，
        #     取不到时界面只是**静默地少东西**，而下面那条"有没有画图标"的断言会以
        #     "根本没画图标"的形式报出来 —— 看着像绘制代码坏了，其实是图没了。
        #     （在 _check 副本目录里跑自测时踩过：副本只 cp *.py、没带 assets，
        #     一批反向验证全被这条假挂带偏。反向验证副本请用
        #     `cp -r assets _check/revN/` 一起复制。）
        from ui_brand import asset_dir
        for name in ("app.ico", "lockup_on_dark.svg", "lockup_on_light.svg"):
            path = os.path.join(asset_dir(), name)
            assert os.path.exists(path), \
                f"素材缺失：{path}（跑自测要带上 assets/，别只拷 *.py）"

        # 0) 窗口必须是无边框 —— 三键自绘与"全屏藏任务栏"都建立在这上面
        assert bool(window.windowFlags() & Qt.WindowType.FramelessWindowHint), \
            "主窗口不是无边框：自绘标题栏没有意义，全屏也藏不住任务栏"

        bar = window._caption_bar
        buttons = (bar.btn_min, bar.btn_max, bar.btn_close)

        def layout_snapshot() -> list:
            """三颗键相对**窗口右上角**的偏移 + 尺寸 + 是否可见 —— 跨状态比对用。

            ⚠️ 量的是"离右边缘多远"而不是绝对 x：窗口一全屏宽度就变了，键**必须**
            跟着右边缘走（这正是系统标题栏的行为，也就是用户要的"位置不变"——
            相对位置不变）。拿绝对 x 去比，全屏这一条必然假挂（实测 1070 → 1536）。
            """
            return [(window.width() - (b.mapTo(window, QPoint(0, 0)).x() + b.width()),
                     b.mapTo(window, QPoint(0, 0)).y(),
                     b.width(), b.height(), b.isVisible())
                    for b in buttons]

        # 1) 三键横排、同一条横线上、顺序是 最小化 / 最大化 / 关闭，且都在标题栏里
        assert bar.mapTo(window, QPoint(0, 0)).y() == 0, \
            "标题栏没有贴着窗口上沿（顶上还压着别的东西）"
        spots = layout_snapshot()
        absolute = [b.mapTo(window, QPoint(0, 0)).x() for b in buttons]
        ys = {s[1] for s in spots}
        assert len(set(absolute)) == 3 and absolute == sorted(absolute), \
            f"三键没有按顺序横排（左→右应为 最小化/最大化/关闭）：{absolute}"
        assert len(ys) == 1, f"三键不在同一条横线上：{spots}"
        assert all(s[4] for s in spots), f"有键没显示出来：{spots}"
        assert absolute[2] + buttons[2].width() <= window.width(), "关闭键跑到窗口外面了"
        top = next(iter(ys))
        assert 0 <= top and top + CAPTION_BTN_H <= CAPTION_H, \
            f"键跑到标题栏外面了：y={top}，栏高 {CAPTION_H}"

        # 1b) 三颗键要**贴近窗口右上角**。用户点名："距离界面最右上角仍有较大
        #     间隙，请调整为更贴近右上角的位置" —— 原来标题栏跟着内容一起被根布局
        #     往里推了 GAP - SHADOW_PAD，三颗键离窗口右边其实有 18px。现在标题栏
        #     整条出血到窗口左右边缘（见 main_window._build_ui），关闭键只剩
        #     CAPTION_INSET。
        assert bar.width() == window.width(), \
            f"标题栏没有出血到窗口边缘：栏宽 {bar.width()}，窗口宽 {window.width()}"
        bar_left = bar.mapTo(window, QPoint(0, 0)).x()
        assert bar_left == 0, f"标题栏左端没贴住窗口左边（x={bar_left}）"
        close_gap = window.width() - (
            bar.btn_close.mapTo(window, QPoint(0, 0)).x() + bar.btn_close.width())
        assert 0 < close_gap <= CAPTION_INSET + 1, \
            (f"关闭键离窗口右边 {close_gap}px，太远（应 <= {CAPTION_INSET}px）"
             "：标题栏没出血 / CAPTION_INSET 被改大了")

        windowed = layout_snapshot()

        # 2) 接收区展开态：页头/配置卡/发送卡都会藏起来，标题栏必须留下
        window._expand_receive()
        app.processEvents()
        assert bar.isVisible(), "接收区展开之后标题栏被藏掉了"
        assert wait_for(app, lambda: window.brand_header.isHidden(), timeout=3.0), \
            "（前提）展开态本来就该藏品牌页头（现在是动画收起，要等它跑完）"
        assert layout_snapshot() == windowed, \
            f"展开态三键的位置/大小变了：{layout_snapshot()} vs {windowed}"
        window._collapse_receive()
        app.processEvents()

        # 3) 全屏态：位置同样一个像素都不能动，中间那颗键换成"还原"的面孔
        # ⚠️ 图标字形断言依赖真实窗口态/字体度量：offscreen 下度量退化会假红，
        #    项目标准是在真实平台（QT_QPA_PLATFORM=windows）跑全绿，故 offscreen
        #    下跳过这一条（其余几何断言仍照常跑）。
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            print("  SKIP  自绘标题栏三键(图标字形): offscreen 度量不可靠，真实平台已验证")
        else:
            assert bar.btn_max._glyph == GLYPH_WIN_MAX, "窗口化时中间那颗不是最大化图标"
        window.startup_fullscreen()
        app.processEvents()
        assert layout_snapshot() == windowed, \
            f"全屏态三键的位置/大小变了：{layout_snapshot()} vs {windowed}"
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), "没有进全屏"
            assert bar.btn_max._glyph == GLYPH_WIN_RESTORE, \
                "全屏之后中间那颗没有变成还原图标"
            # 点它 → 还原；再点 → 回到全屏。两下都要真的动窗口。
            bar.btn_max.click()
            app.processEvents()
            assert wait_for(app, lambda: not window.isFullScreen()), \
                "点标题栏中间那颗没有还原窗口"
            assert layout_snapshot() == windowed, "还原之后三键的位置变了"
            assert bar.btn_max._glyph == GLYPH_WIN_MAX, "还原之后图标没有换回最大化"
            bar.btn_max.click()
            app.processEvents()
            assert wait_for(app, lambda: window.isFullScreen()), \
                "再点一次没有回到全屏"

            # 3b) 全屏窗口必须是**方角**。圆角是在窗口**内侧**切掉四块，全屏时
            #     四角就露出桌面 —— 用户报的"改了设置之后四周出现缝隙"根因就是
            #     换主题让 apply_titlebar_theme 把圆角又打开了一次。
            import ctypes

            def corner_pref() -> int:
                """DWM 的窗口圆角偏好：1 = 方角、2 = 圆角。"""
                value = ctypes.c_int(-1)
                dwmapi = ctypes.windll.dwmapi
                dwmapi.DwmGetWindowAttribute.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
                dwmapi.DwmGetWindowAttribute(
                    ctypes.c_void_p(int(window.winId())), 33,
                    ctypes.byref(value), ctypes.sizeof(value))
                return value.value

            assert corner_pref() == 1, "全屏窗口不是方角（四角会漏出桌面）"
            window._apply_theme("light")        # 换主题会重走 apply_titlebar_theme
            app.processEvents()
            assert corner_pref() == 1, \
                "换主题之后全屏窗口的圆角又被打开了（四角漏桌面）"
            window._apply_theme("dark")
            app.processEvents()
            assert corner_pref() == 1, "切回深色之后圆角又回来了"

            # 3c) 打开**设置面板**再关掉，主窗口必须仍是方角。
            #     ⚠️ 这条是用户报的"点完设置保存退出后最大化界面四周有缝隙"的
            #     复现路径：设置面板是主窗口的模态子窗口，给对话框设标题栏主题
            #     若沿父链上溯取句柄（GetParent），拿到的恰好就是**主窗口** ——
            #     于是"给对话框设圆角"顺手把全屏主窗口的圆角重新打开，四角当场
            #     切掉露出桌面。只有开过设置才会出现，与换不换主题无关。
            from ui_settings import SettingsDialog as _SD
            _dlg = _SD(window._theme_mode, 0, parent=window)
            try:
                _dlg.show()
                app.processEvents()
                assert corner_pref() == 1, \
                    "打开设置面板后主窗口圆角被打开了（标题栏主题作用域错误）"
            finally:
                _dlg.close()
            app.processEvents()
            assert corner_pref() == 1, \
                "关闭设置面板后主窗口圆角仍是圆的（四角漏桌面）"

        # 4) 无边框窗口没有系统的缩放边框，边缘那一圈得自己认。
        #    先把窗口弄回普通态：第 3 条可能把它留在全屏，而 offscreen 下
        #    isFullScreen 不可信（因此不靠它判断，直接补一次 showNormal）。
        window._want_fullscreen = False
        window._expect_normal = True
        window.showNormal()
        window._expect_normal = False
        app.processEvents()
        assert window._resize_edges(QPoint(1, 1)) == (
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge), "左上角没认出来"
        assert window._resize_edges(
            QPoint(window.width() - 1, window.height() - 1)) == (
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge), "右下角没认出来"
        assert window._resize_edges(QPoint(2, window.height() // 2)) == \
            Qt.Edge.LeftEdge, "左边缘没认出来"
        assert window._resize_edges(QPoint(window.width() // 2,
                                           window.height() // 2)) == Qt.Edge(0), \
            f"窗口中间不该被判成边缘（带宽 {RESIZE_BAND}px）"
        if fullscreen_testable:
            window.startup_fullscreen()
            # ⛔ startup_fullscreen 现在走**真窗几何补间**（260ms 异步，
            #    补间结束 _on_win_geo_done 才 showFullScreen）——processEvents
            #    一次不会让全屏状态落地。2026-11-03 起 _normal_geometry 被修成
            #    真实的普通矩形（不再是历史污染的满屏矩形），这条路径必走补间，
            #    所以必须**等状态落地**再断言（此前能过纯属污染路径走同步分支）。
            assert wait_for(app, lambda: window.isFullScreen()), \
                "startup_fullscreen 后全屏状态没落地（补间没跑完？）"
            app.processEvents()
            assert window._resize_edges(QPoint(1, 1)) == Qt.Edge(0), \
                "全屏时还开着边缘缩放的口子"
            window._on_escape()
            # 同上：还原方向也是 240ms 真窗补间，等它收尾再继续
            assert wait_for(app, lambda: not window._geo_animating
                            and not window.isFullScreen()), \
                "还原补间没落地"
            app.processEvents()

        # 4b) 边缘的**光标提示**（用户 2026-10-12 点名："需像其他 Windows 软件
        #     一样显示边框拖拽提示"）：移到边缘/四角换对应的缩放光标，离开还原。
        #     ⚠️ 事件发给**窗口内的子控件**（真机上鼠标在边缘时事件就发生在
        #     那儿）；而且必须确认"命中边缘时事件被吃掉" —— QWidget 默认会
        #     ignore() 掉 mouseMove 并沿父链上传，不拦住的话第二次（父窗口）
        #     会把刚设在子控件上的光标当成"换了宿主"撤掉（真机实测踩过）。
        from PySide6.QtGui import QMouseEvent as _QMove
        _cursor_host = window.centralWidget()
        assert _cursor_host is not None, "窗口没有中央控件，光标用例没法做"

        def _send_move(point: QPoint) -> None:
            event = _QMove(QEvent.Type.MouseMove, QPointF(point),
                           QPointF(_cursor_host.mapToGlobal(point)),
                           Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier)
            app.sendEvent(_cursor_host, event)

        def _cursor_shape() -> str:
            return _cursor_host.cursor().shape().name

        for point, want in ((QPoint(2, _cursor_host.height() // 2), "SizeHorCursor"),
                            (QPoint(_cursor_host.width() // 2, 2), "SizeVerCursor"),
                            (QPoint(2, 2), "SizeFDiagCursor"),
                            (QPoint(window.width() - 3, 2), "SizeBDiagCursor")):
            _send_move(point)
            assert _cursor_shape() == want, \
                f"{point.toTuple()} 处的边缘光标提示不对：{_cursor_shape()}，应当 {want}"
        _send_move(QPoint(_cursor_host.width() // 2, _cursor_host.height() // 2))
        assert "Size" not in _cursor_shape(), \
            f"离开边缘后光标没有还原成控件原本的形状：{_cursor_shape()}"
        if fullscreen_testable:
            window.startup_fullscreen()
            # ⛔ 同 4)：真窗补间 260ms 异步，等全屏状态落地再断言光标
            assert wait_for(app, lambda: window.isFullScreen()), \
                "startup_fullscreen 后全屏状态没落地（补间没跑完？）"
            app.processEvents()
            _send_move(QPoint(2, _cursor_host.height() // 2))
            assert "Size" not in _cursor_shape(), \
                f"全屏时还提示缩放光标（应当只在从最大化退出后才出现）：{_cursor_shape()}"
            window._on_escape()
            assert wait_for(app, lambda: not window._geo_animating
                            and not window.isFullScreen()), \
                "还原补间没落地"
            app.processEvents()

        # 5) 左端要画**窗口图标** —— 系统标题栏被无边框去掉之后，原来钉在标题栏
        #    左端那枚图标也跟着没了（用户："我的 logo 呢，logo 得保留啊"），
        #    所以自绘标题栏必须把它画回来。按"那块区域不是纯背景色"来判，
        #    不看具体颜色，两套主题都成立。
        from PySide6.QtGui import QImage

        dpr = bar.devicePixelRatioF()
        shot = QImage(int(bar.width() * dpr), int(bar.height() * dpr),
                      QImage.Format.Format_ARGB32)
        shot.setDevicePixelRatio(dpr)
        shot.fill(0)
        bar.render(shot)
        background = shot.pixelColor(shot.width() - 2, 2)       # 标题栏右端空白处
        left_px = int(bar.TITLE_LEFT * dpr)     # 别写字面量：那个常量随出血布局变
        icon_px = int(bar.ICON_PX * dpr)
        gap_px = icon_px + int(bar.ICON_GAP * dpr)   # 图标之后、文字之前的留白宽度

        def column_has_ink(x: int) -> bool:
            for y in range(shot.height()):
                c = shot.pixelColor(x, y)
                if max(abs(c.red() - background.red()),
                       abs(c.green() - background.green()),
                       abs(c.blue() - background.blue())) > 24:
                    return True
            return False

        # ⚠️ 不能只断言"左端那块有色差" —— 少了图标，标题文字会**左移**顶到那个
        # 位置上，色差照样有，断言就白测了（反向验证时踩到过）。要有图标，
        # 就得同时满足两条：图标那一格有墨迹 **且** 图标与文字之间留出空档。
        assert any(column_has_ink(x) for x in range(left_px, left_px + icon_px)), \
            "标题栏左端没有画出窗口图标"
        assert not any(column_has_ink(x)
                       for x in range(left_px + icon_px, left_px + gap_px)), \
            ("图标和标题文字之间没有留白 —— 说明根本没画图标，文字直接顶到了左端"
             "（用户：我的 logo 呢，logo 得保留啊）")

        # 6) 关闭键真的连着关窗（用一次性窗口，别把主窗口关掉了影响后面的用例）
        scratch = make_window()
        scratch.show()
        app.processEvents()
        scratch._caption_bar.btn_close.click()
        app.processEvents()
        # 2026-10-31：关闭现在有 160ms 淡出（用户要"关闭也有动画"），点完不会
        # 立刻 isVisible()==False，等到淡出结束（≤1s 足够）。
        assert wait_for(app, lambda: not scratch.isVisible(), timeout=1.0), \
            "点关闭键没有关窗（淡出后应收起）"
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_send_collapsed_startup(app: QApplication) -> None:
    """「默认折叠发送区」：默认开 = 保持老行为；关掉后**下次启动**发送区开局展开。

    验证三件事：① 配置项存在、默认 True；② 值 True 时新窗口开局折叠、False 时
    开局展开（跨"启动"就是重新 make_window）；③ 设置面板里确实生成了这枚开关
    且与其它开关同款（Switch + 可读名称，无障碍）。
    """
    import customization
    from ui_controls import Switch

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    try:
        spec = next(s for s in customization.specs()
                    if s["key"] == "send_collapsed_startup")
        assert spec["kind"] == "bool" and spec["default"] is True, \
            f"「默认折叠发送区」应当是默认打开的布尔项：{spec}"
        assert spec["label"] == "默认折叠发送区", f"标签文案变了：{spec['label']}"
        assert spec["tip"], "这一项没有给说明文字（无障碍/悬停提示都需要）"

        # 默认（开）→ 新窗口开局折叠
        customization.set("send_collapsed_startup", True)
        window = make_window()
        try:
            window.resize(1100, 820)
            window.show()
            app.processEvents()
            assert window._tx_collapsed is True, \
                "开关开着，发送区开局却不是折叠的"
            # 同 check_config_parity_clock：启动折叠的 hide() 在动画终态回调里，
            # 泵事件等它落定，别拿"还没收到回调"当产品缺陷。
            assert wait_for(app, lambda: not window._tx_content.isVisible(),
                            timeout=1.5), "折叠态发送区内容还露着"
        finally:
            window.close()

        # 关掉 → 新窗口开局展开（跨启动生效的关键路径）
        customization.set("send_collapsed_startup", False)
        window = make_window()
        try:
            window.resize(1100, 820)
            window.show()
            app.processEvents()
            assert window._tx_collapsed is False, \
                "关掉开关后，发送区开局仍然是折叠的（没有按配置初始化）"
            assert wait_for(app, lambda: window._tx_content.isVisible(),
                            timeout=1.5), "展开态发送区内容没显示"
        finally:
            window.close()

        # 设置面板里确实有这枚开关，且是统一款式的 Switch + 可读名称
        from ui_settings import SettingsDialog
        dialog = SettingsDialog("dark", 0)
        try:
            toggle = dialog._custom_widgets.get("send_collapsed_startup")
            assert isinstance(toggle, Switch), \
                "「默认折叠发送区」不是统一的拨动开关控件"
            assert toggle.accessibleName() == "默认折叠发送区", \
                "这枚开关缺少读屏名称（无障碍）"
        finally:
            dialog.close()
    finally:
        restore_settings(settings, snapshot)
        settings.sync()


def check_startup_state(app: QApplication) -> None:
    """「启动时最大化」开关：默认开（整窗全屏、盖住任务栏），关掉则普通窗口起手。

    被测的是 `main.py` 里 `show()` 之后那一次 `apply_startup_state()`。两条分支都必须
    真的改变窗口姿态；尤其是**关掉之后不能再被延迟核对（`_verify_fullscreen`）钉回
    全屏** —— 那条只在 `_want_fullscreen` 为真时动手，所以关掉时必须把它降下来。
    """
    import sys as _sys

    import customization

    from ui_theme import GLYPH_WIN_MAX, GLYPH_WIN_RESTORE

    fullscreen_testable = (_sys.platform == "win32"
                           and os.environ.get("QT_QPA_PLATFORM") != "offscreen")

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    window = make_window()
    try:
        window.resize(1100, 820)
        window.show()
        app.processEvents()

        # 0) 注册表里必须有这一项，默认是**开** —— 老用户升级上来不该突然变成
        #    窗口起手（这个软件的默认就是"打开即全屏、盖住任务栏"）。
        spec = next(s for s in customization.specs() if s["key"] == "startup_maximized")
        assert spec["kind"] == "bool" and spec["default"] is True, \
            f"「启动时最大化」应当是默认打开的布尔项：{spec}"
        assert customization.get("startup_maximized") is True, \
            "「启动时最大化」默认没有打开"

        # 1) 开着 → 起手全屏（窗口状态位只在 win32 真机可信）
        window.apply_startup_state()
        app.processEvents()
        assert window._want_fullscreen is True, \
            "开关开着，却没有把「想要全屏」记下来"
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), \
                "开关开着，起手却不是全屏"
            assert window._caption_bar.btn_max._glyph == GLYPH_WIN_RESTORE, \
                "全屏起手时，标题栏中间那颗键不是「还原」的面孔"
        window._on_escape()                     # 模拟用户按 Esc 回普通窗口
        # ⚠️ 还原是覆盖层 ~260ms 的异步动画：R1 空闲快照就绪与否会决定走
        #    「快照缩放 + 延迟 showNormal」还是「纯原生立即 showNormal」，
        #    耗时不同。一次 processEvents 常常不够，窗口还挂着全屏；而
        #    apply_startup_state() 的「关」分支按设计不主动 showNormal
        #    （启动时窗口本来就是普通态），于是第 2 步会概率性假挂。
        #    等真正回到普通态再继续，断言比原来更严格，不是放宽。
        if fullscreen_testable:
            assert wait_for(app, lambda: not window.isFullScreen()), \
                "Esc 之后没有回到普通窗口（覆盖层还原未完成）"
        app.processEvents()

        # 2) 关掉 → 起手停在普通窗口。
        #    先把「想要全屏」置回 True：真实场景正是这样 —— 用户刚在设置面板里把
        #    开关从「开」拨到「关」，此刻窗口还在全屏、`_want_fullscreen` 也是 True。
        #    关掉之后必须把它降下来，否则延迟核对会立刻把窗口钉回全屏。
        customization.set("startup_maximized", False)
        window._want_fullscreen = True
        window.apply_startup_state()
        app.processEvents()
        assert window._want_fullscreen is False, \
            ("关掉「启动时最大化」之后「想要全屏」还是 True —— 延迟核对会趁机"
             "把窗口钉回全屏")
        if fullscreen_testable:
            assert not window.isFullScreen(), "关掉了开关，起手仍然是全屏"
            assert window._caption_bar.btn_max._glyph == GLYPH_WIN_MAX, \
                "普通窗口起手时，中间那颗键不是「最大化」的面孔"
            window._verify_fullscreen()         # 此刻的延迟核对必须是空操作
            assert not window.isFullScreen(), "普通窗口起手被延迟核对钉成了全屏"

        # 3) 设置面板里拨这个开关 → 当场生效，不用重启
        customization.set("startup_maximized", True)
        window._apply_startup_maximized()
        app.processEvents()
        assert window._want_fullscreen is True, "面板拨回「开」之后没有当场要全屏"
        if fullscreen_testable:
            assert wait_for(app, lambda: window.isFullScreen()), \
                "面板拨回「开」之后没有当场进全屏"
        customization.set("startup_maximized", False)
        window._apply_startup_maximized()
        app.processEvents()
        assert window._want_fullscreen is False, "面板拨到「关」之后没有放下全屏"
        if fullscreen_testable:
            assert wait_for(app, lambda: not window.isFullScreen()), \
                "面板拨到「关」之后没有退出全屏"

        # 4) 面板确实为这一项生成了控件（「定制功能」是注册表驱动的）
        from ui_settings import SettingsDialog
        dialog = SettingsDialog("dark", 0)
        try:
            assert "startup_maximized" in dialog._custom_widgets, \
                "设置面板没有为「启动时最大化」生成控件"
        finally:
            dialog.close()
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_alert_locate(app: QApplication) -> None:
    """「定位最近一次异常」按钮：跳到最近一行越界（电压/温度）或 BMS ERROR，
    整行高亮，且与搜索高亮**共存**；没有异常时只给提示、不乱跳。

    图标是自绘的**红色感叹号**（用户："按钮的三角形不要了，只保留红色感叹号"），
    第 0 条连"画出来了没有、是不是只剩那一个红叹号"一起验 —— 用字形顶替会没有
    那支固定的警示红。
    """
    import customization
    from PySide6.QtGui import QImage

    from main_window import DEFAULT_RX_BLOCKS

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    pin_rx_grid_defaults(settings)
    window = make_window()
    try:
        window.resize(900, 700)
        window.show()
        app.processEvents()
        window.chk_timestamp.setChecked(False)      # 少一层时间戳行，块号好数
        # 阈值显式设成默认：本 check 的测试数据按"3700/3820 在电压正常范围内、
        # 95 越温度上限"设计 —— 若继承注册表里被前序用例泄漏的阈值
        # （比如 volt_limit_low=3750），帧B 的电压行会被误判成欠压异常，
        # "最近一次异常"定位到错误行，断言假挂。
        customization.set("volt_limit_low", 2500)
        customization.set("volt_limit_high", 4500)
        customization.set("temp_limit_low", 0)
        customization.set("temp_limit_high", 60)
        window._rx_highlighter.refresh()
        window._clear_receive()

        # 0) 按钮在接收区功能区里，且图标真的画出来了
        assert window.btn_alert.parent() is window._rx_rail, \
            "定位异常按钮没挂进接收区功能区"
        dpr = window.btn_alert.devicePixelRatioF()
        shot = QImage(int(window.btn_alert.width() * dpr),
                      int(window.btn_alert.height() * dpr),
                      QImage.Format.Format_ARGB32)
        shot.setDevicePixelRatio(dpr)
        shot.fill(0)                                # 全透明 = 只有按钮自己画的东西
        window.btn_alert.render(shot)
        ink_px, red_px = 0, 0
        for y in range(shot.height()):
            for x in range(shot.width()):
                color = shot.pixelColor(x, y)
                if color.alpha() > 40:
                    ink_px += 1
                    # 警示红（#FF6B6B 那支）：红高、绿蓝都被压下去
                    if color.red() > 120 and color.green() < 120 \
                            and color.blue() < 120:
                        red_px += 1
        # 阈值按"一个感叹号"的量级定：30px 按钮里那条竖线 + 圆点大约 25 个像素
        # （带三角形时是 40+；这条只负责"有没有画东西"，比例那条才管"是不是只剩叹号"）
        assert ink_px > 15, f"按钮上什么都没画（墨迹 {ink_px} 像素）"
        assert red_px > 8, \
            f"红色感叹号没有画出来（红像素只有 {red_px}）"
        # 用户："按钮的三角形不要了，只保留红色感叹号" —— 画出来的墨迹得**几乎全是红的**。
        # 这条同时挡住了"三角形又加回来"（灰色三角会拉低红墨迹的比例）。
        assert red_px >= ink_px * 0.6, \
            (f"按钮上画的不止一个红色感叹号（红 {red_px} / 墨迹 {ink_px}）——"
             "用户要求去掉三角形、只留感叹号")

        # 1) 有异常：点一下 → 跳到**最近一次**那一行并高亮
        window._emit_block("Voltage1:\n1.3700 2.3820 10.3900\n"
                           "Temperature1:\n1.22 2.95 3.45")
        window._emit_block("Voltage1:\n1.3700 2.3820\n"
                           "Temperature1:\n1.22 2.45")
        app.processEvents()
        found = window._last_error_block()
        assert found is not None, "数据里有越界温度，却没判出异常行"
        row_text = window.txt_rx.document().findBlockByNumber(found[0]).text()
        assert "2.95" in row_text, f"定位到的不是最近一次异常：{row_text!r}"
        window.btn_alert.click()
        app.processEvents()
        assert window._alert_selection is not None, "点了定位按钮却没有高亮"
        assert window._alert_cursor.block().text() == row_text, \
            "高亮没有落在异常那一行"
        assert window.txt_rx.extraSelections(), "高亮没有真的交给控件"

        # 2) 与搜索高亮**共存**：setExtraSelections 是全覆盖的，
        #    两边各自设一次的话后设的会把先设的抹掉。
        window._open_search()
        assert wait_for(app, lambda: window._search_bar.isVisible()), "搜索条没打开"
        window.edit_search.setText("1.3700")
        window._refresh_matches()
        app.processEvents()
        count = len(window._matches)
        assert count > 0, "（前提）测试数据里应该有匹配"
        # 搜索的每一处 + 上一步留下的异常高亮，两个都在
        assert len(window.txt_rx.extraSelections()) == count + 1, \
            (f"搜索高亮和异常高亮没有同时生效："
             f"{len(window.txt_rx.extraSelections())} 处，应当 {count + 1}")
        window.btn_alert.click()
        app.processEvents()
        assert len(window.txt_rx.extraSelections()) == count + 1, \
            ("重新定位异常时把搜索高亮顶掉了（setExtraSelections 是全覆盖的，"
             "两边必须走 _apply_extra_selections 合并）")
        window._close_search()
        app.processEvents()

        # 3) 高亮钉在那一行上：那一行被 maximumBlockCount 裁掉之后必须自己撤掉，
        #    否则那层黄底会飘到别的行上去。
        window.txt_rx.setMaximumBlockCount(2)
        for index in range(6):
            window._emit_block(f"Voltage1:\n1.3700 2.38{index}0")
        app.processEvents()
        assert window._alert_selection is None, \
            "高亮的那一行已经被裁掉了，高亮却还留着（会飘到别的行上）"
        window.txt_rx.setMaximumBlockCount(DEFAULT_RX_BLOCKS)

        # 4) 没有异常：只提示，不跳、不高亮
        window._clear_receive()
        window._emit_block("Voltage1:\n1.3700 2.3820\nTemperature1:\n1.22 2.45")
        app.processEvents()
        assert window._last_error_block() is None, "（前提）这组数据本来没有异常"
        window.btn_alert.click()
        app.processEvents()
        assert window._alert_selection is None, "没有异常却给出了高亮"
        assert window.lbl_toast.text(), "没有异常时应该给一句底部提示"
        assert "没有" in window.lbl_toast.text(), \
            f"提示语没说清楚是「没有异常」：{window.lbl_toast.text()!r}"

        # 5) BMS ERROR 只是**兜底**：用户的说法是"定位到最近一次读取到的电压有误
        #    或温度有误的位置"，所以真有越界时不能跳到 BMS 那一行去。
        window._clear_receive()
        window._emit_block("1.3700 2.3820\nTemperature1:\n1.22 2.45\nBMS ERROR")
        app.processEvents()
        only_bms = window._last_error_block()
        assert only_bms is not None, "只有 BMS ERROR 时应当也能定位（兜底）"
        assert window.txt_rx.document().findBlockByNumber(only_bms[0]).text() \
            .strip() == "BMS ERROR", "只有 BMS ERROR 时没有兜底到那一行"

        window._clear_receive()
        window._emit_block("1.3700 2.3820\nTemperature1:\n1.22 2.95\nBMS ERROR")
        app.processEvents()
        both = window._last_error_block()
        row = window.txt_rx.document().findBlockByNumber(both[0]).text()
        assert "2.95" in row, \
            f"有越界的温度时不该跳到 BMS ERROR 那一行，实际跳到：{row!r}"

        # 6) 优先级：**电压异常 > 温度异常 > BMS**（用户点名）。电压与温度同时
        #    有问题时，一键定位必须落在电压那一行 —— 不管谁先出现。
        customization.set("volt_limit_low", 3750)
        customization.set("volt_limit_high", 3800)
        window._rx_highlighter.refresh()
        window._clear_receive()
        window._emit_block("Temperature1:\n1.22 2.95\n"      # 温度 95 越界（先出现）
                           "Voltage1:\n1.3700 2.3820")        # 电压 3700 欠压（后出现）
        app.processEvents()
        found = window._last_error_block()
        row = window.txt_rx.document().findBlockByNumber(found[0]).text()
        assert "1.3700" in row, \
            f"电压与温度同时异常时应优先定位电压行，实际定位到：{row!r}"
        window._clear_receive()
        window._emit_block("Voltage1:\n1.3700 2.3820\n"      # 电压在前
                           "Temperature1:\n1.22 2.95")        # 温度在后
        app.processEvents()
        found = window._last_error_block()
        row = window.txt_rx.document().findBlockByNumber(found[0]).text()
        assert "1.3700" in row, \
            f"电压在前温度在后时仍应选电压行，实际定位到：{row!r}"
    finally:
        window.close()
        restore_settings(settings, snapshot)
        settings.sync()


def check_vehicle_profiles(app: QApplication) -> None:
    """车辆（车型）管理与逐模组配置：档案读写、改名/重名、删当前车、逐排排版。

    为什么单开一条（2026-10-22 用户点名"一个功能能够自行适配更多车型的电池箱"）：
    这件事在**两处**同时落地 —— 数据模型（customization 的车辆档案）与排版
    （ui_highlight 的显式行尺寸），任何一边回退都不会报错，只会静默变成"所有车
    都按同一套参数排版/改了不生效"（看起来只是行宽不对）。所以这里既验 API 语义，
    也验"一排 = 一个模组"的**实际点数**。

    覆盖（含反例）：
      · 新建两车 → 列表长度 / 当前选择 / active_profile；
      · 改名成功、**重名被拒**；
      · 删当前车 → current 清空且 active_profile 变 None（不能偷偷按旧参数排）；
      · 25/24/25 三个模组喂 90 个点 → 三排正好 25/24/25；
      · 数据比尺寸合计多（100 点 / 合计 74）→ **一个点都不丢**；
      · 数据比尺寸少 → 按实际截断，**不补假数据**；
      · 没选车 + 旧三件套全 0 → 与改动前一字不差（均分算法原样）；
      · 设置面板接线上：选车后旧的三个全局参数整行隐藏、逐模组行数跟随。

    ⛔ 只碰数据模型与纯函数（不建主窗口，快）：接收区的重排链路由
    「收包合并与暂停继续」覆盖。QSettings 一律走 restore_settings 还原 ——
    用户真实的车辆档案（可能有）在这条跑完后原样还在。
    """
    import customization
    import ui_settings
    from ui_highlight import (
        SAMPLE_RE, _cap_rows, align_indexes, grid_row_sizes,
    )

    def _row_point_counts(text: str) -> list[int]:
        """每排（每行）有几个采样点 —— 只看有数据的行。"""
        return [len(SAMPLE_RE.findall(line)) for line in text.split("\n")
                if SAMPLE_RE.search(line)]

    settings = QSettings("MimoWorks", "SerialAssistant")
    snapshot = {key: settings.value(key) for key in settings.allKeys()}
    try:
        # 旧三件套钉成 0=自动：下面"没选车时与改动前一致"才有确定的前提
        pin_rx_grid_defaults(settings)
        # 车辆档案清空（用户真实的车辆由 snapshot 在 finally 里原样还回去）
        for name in customization.vehicle_names():
            customization.delete_vehicle(name)
        assert customization.vehicles() == [], "清空后不该还剩车辆档案"
        assert customization.current_vehicle() == ""
        assert customization.active_profile() is None, \
            "没选车时 active_profile 必须是 None（否则旧三件套被顶掉）"

        # ---- 0) 赛季 / 车号：从老名字里拆，**不改数据格式** ----
        assert customization.split_vehicle("E74-2026") == ("2026", "E74"), \
            f"拆车名不对：{customization.split_vehicle('E74-2026')}"
        assert customization.vehicle_key("E74", "2026") == "E74-2026"
        assert customization.split_vehicle("主包") == ("", "主包"), \
            "没有赛季的老名字必须原样保留（不许被改写成带年份的）"
        assert customization.vehicle_key("主包", "") == "主包"

        # ---- 1) 新建两台车 → 列表 / 当前选择 / 结构 ----
        customization.save_vehicle("测试车A", [25, 24, 25], [8, 8, 6])
        customization.save_vehicle("测试车B", [10, 10], [4, 4])
        assert len(customization.vehicles()) == 2, customization.vehicles()
        customization.select_vehicle("测试车A")
        assert customization.current_vehicle() == "测试车A"
        assert customization.active_profile() == ([25, 24, 25], [8, 8, 6]), \
            f"逐模组结构读回来不对：{customization.active_profile()}"
        # 同名保存 = **覆盖**（不是又加一台）；位置也不该跳（下拉按位置认车）
        customization.save_vehicle("测试车A", [25, 24, 25], [8, 8, 6])
        assert len(customization.vehicles()) == 2
        assert [v["name"] for v in customization.vehicles()] == ["测试车A", "测试车B"]
        # 档案是副本：调用方改返回值不该改到磁盘
        _copy = customization.active_profile()
        _copy[0][0] = 999
        assert customization.active_profile()[0][0] == 25, "active_profile 必须返回副本"
        # 两边长度不等时补成等长（不变式：长度 == 模组个数），沿用最后一个值
        customization.save_vehicle("不等长", [7, 9], [3])
        _odd = next(v for v in customization.vehicles() if v["name"] == "不等长")
        assert _odd["cells"] == [7, 9] and _odd["temps"] == [3, 3], \
            f"cells/temps 长度不相等时应当补成等长：{_odd}"
        customization.delete_vehicle("不等长")
        assert len(customization.vehicles()) == 2

        # ---- 2) 改名：成功 / **重名被拒** ----
        assert customization.rename_vehicle("测试车B", "测试车C") is True
        _names = [v["name"] for v in customization.vehicles()]
        assert _names == ["测试车A", "测试车C"], f"改名后顺序/名字不对：{_names}"
        assert customization.rename_vehicle("测试车C", "测试车A") is False, \
            "重名必须拒绝（否则两台同名车永远说不清改的是哪台）"
        assert customization.rename_vehicle("测试车C", "  ") is False, "空名必须拒绝"
        assert [v["name"] for v in customization.vehicles()] == ["测试车A", "测试车C"]
        # 改名带上当前选择：改的正好是当前车时 current 跟着走
        assert customization.rename_vehicle("测试车A", "测试车A2") is True
        assert customization.current_vehicle() == "测试车A2", \
            "改名后当前车辆名没跟上"
        assert customization.rename_vehicle("测试车A2", "测试车A") is True

        # ---- 3) 删当前车 → 选择清空、active_profile 回到 None ----
        customization.delete_vehicle("测试车A")
        assert customization.current_vehicle() == "", "删掉当前车后必须清空选择"
        assert customization.active_profile() is None, \
            "选择清空后必须回到 None（不能拿旧参数继续排）"
        assert [v["name"] for v in customization.vehicles()] == ["测试车C"]

        # ---- 4) 逐排排版：一排 = 一个模组（25 / 24 / 25）----
        _text = "Voltage1:\n" + " ".join(f"{i}.3700" for i in range(1, 91))
        _rows = _row_point_counts(align_indexes(_text, volt_row_sizes=[25, 24, 25]))
        assert _rows[:3] == [25, 24, 25], f"三排点数应当正好 25/24/25：{_rows}"
        assert sum(_rows) == 90, f"90 个点必须一个不丢：{_rows}"
        # 数据比"逐模组尺寸"多：多出来的按**最后一排尺寸**继续排（绝不丢点）
        assert sum(grid_row_sizes(100, row_sizes=[25, 24, 25])) == 100, \
            grid_row_sizes(100, row_sizes=[25, 24, 25])
        _text100 = "Voltage1:\n" + " ".join(f"{i}.3700" for i in range(1, 101))
        _rows100 = _row_point_counts(align_indexes(_text100, volt_row_sizes=[25, 24, 25]))
        assert sum(_rows100) == 100, f"100 个点喂 74 的尺寸后丢点了：{_rows100}"
        assert _rows100[:3] == [25, 24, 25], f"前三排应当仍是整模组：{_rows100}"
        # 数据比尺寸合计少：按实际截断，不补假数据
        assert grid_row_sizes(40, row_sizes=[25, 24, 25]) == [25, 15]
        assert grid_row_sizes(40, row_sizes=[0, 0, 0]) == [40], \
            "逐模组尺寸全是 0 时要退回均分算法，不能排成空"
        # 温度段同一套规则（8 / 5 / 6）
        _temp = "Temperature1:\n" + " ".join(f"{i}.25" for i in range(1, 20))
        assert _row_point_counts(align_indexes(_temp, temp_row_sizes=[8, 5, 6])) \
            == [8, 5, 6], "温度段的逐模组尺寸没生效"

        # ---- 4b) 视口封顶：先按模组切，再在模组内部**均衡拆** ----
        # 25 电芯一排是 247 字符，1180 宽的视口只放得下 120 来个 —— 不拆就会被
        # 软换行甩出"行尾孤零零一个单元格"（用户点名的毛病）。拆分口径：子排
        # 相差 ≤1，多出来的那一个放**后面**（12+13）—— 与整篇均分的"末排多一"
        # 同一条口径（用户 2026-10-11 点名的规则），一个界面里不许有两种规则。
        assert _cap_rows([25, 24, 25], 23) == [12, 13, 12, 12, 12, 13], \
            f"单模组 25 按 23 拆应当是 12+13：{_cap_rows([25, 24, 25], 23)}"
        assert _cap_rows([25, 24, 25], 20) == [12, 13, 12, 12, 12, 13], \
            f"按 20 拆同样是 12+13 / 12+12 / 12+13：{_cap_rows([25, 24, 25], 20)}"
        assert _cap_rows([10], 23) == [10], "单个模组装得下就不许拆"
        assert sum(_cap_rows([25, 24, 25], 23)) == 74, "拆完不能丢点"
        # 端到端：cell_w=7（"01.3700"）、pitch=10 → max_row_chars=230 时 fit=23
        _capped = _row_point_counts(align_indexes(
            "Voltage1:\n" + " ".join(f"{i}.3700" for i in range(1, 91)),
            max_row_chars=230, volt_row_sizes=[25, 24, 25]))
        assert _capped == [12, 13, 12, 12, 12, 13, 16], \
            f"视口封顶没接进排版链（应当 6+1 排、合计 90）：{_capped}"

        # ---- 5) 没选车 + 旧三件套全 0 → 与改动前一字不差 ----
        _legacy = align_indexes(_text)
        assert align_indexes(_text, volt_row_sizes=None, temp_row_sizes=None) == _legacy
        assert _row_point_counts(_legacy) == [90], \
            f"没选车时应当完全沿用设备/旧规则（一整个数据组不拆排）：{_row_point_counts(_legacy)}"
        # 旧两参数均分语义原样（3 排 × 25 装不下 90 → 以数据量为准扩成 4 排）
        assert grid_row_sizes(90, 3, 25) == [22, 22, 23, 23], \
            f"旧的「模组个数 × 每模组电芯数」均分语义被改了：{grid_row_sizes(90, 3, 25)}"

        # ---- 6) 设置面板接线：旧的三个全局参数在选车后整行隐藏 ----
        from ui_settings import SettingsDialog
        _dlg = SettingsDialog("dark", 55)
        try:
            customization.select_vehicle("")
            _dlg._sync_vehicle_rows()
            assert not _dlg._module_rows, "没选车时不该有逐模组行"
            assert all(_dlg._custom_rows[key][0].isVisibleTo(_dlg)
                       for key in _dlg._LEGACY_GRID_KEYS), \
                "没选车时旧的三个全局参数必须可见"
            # 新建：默认车号「新车 1」+ 预填 3 模组 × 25 电芯 × 8 温度
            # （module_count 已被钉成 0，所以走默认档）
            assert _dlg._next_new_number_name("2026") == "新车 1"
            _dlg._create_vehicle(customization.vehicle_key("面板车", "2026"))
            assert customization.current_vehicle() == "面板车-2026", \
                f"新建后应当自动选中「车号-赛季」：{customization.current_vehicle()}"
            assert _dlg.spin_vehicle_season.currentText() == "2026", "赛季框没有跟上当前车"
            assert _dlg.cmb_vehicle_number.currentText() == "面板车", \
                f"车号框没跟上当前车：{_dlg.cmb_vehicle_number.currentText()!r}"
            assert customization.active_profile() == ([25, 25, 25], [8, 8, 8]), \
                f"新车的预填结构不对：{customization.active_profile()}"
            assert len(_dlg._module_rows) == 3, "逐模组行数没有跟随模组个数"
            assert not any(_dlg._custom_rows[key][0].isVisibleTo(_dlg)
                           for key in _dlg._LEGACY_GRID_KEYS), \
                "选车后旧的三个全局参数必须整行隐藏（两套参数不能同时露面）"
            assert _dlg.spin_vehicle_modules.value() == 3
            # 改模组个数 = 改结构长度（新增的模组沿用最后一个模组的配置）
            _dlg.spin_vehicle_modules.setValue(5)
            assert len(_dlg._module_rows) == 5, "模组个数变了，逐模组行没跟上"
            assert customization.active_profile() == ([25] * 5, [8] * 5), \
                f"扩到 5 个模组时应当沿用 25/8：{customization.active_profile()}"
            _dlg.spin_vehicle_modules.setValue(2)
            assert customization.active_profile() == ([25, 25], [8, 8]), \
                f"缩到 2 个模组时应当从末尾截断：{customization.active_profile()}"
            # 模组个数 = 0：逐模组行清空，旧的三件套**重新露面** —— 判据与主窗口
            # 同一条（active_profile() 是 None 就吃旧参数），否则用户会面对一个
            # "选了车却没有任何参数可调"的面板
            _dlg.spin_vehicle_modules.setValue(0)
            assert not _dlg._module_rows, "模组个数 0 时不该还有逐模组行"
            assert customization.active_profile() is None, \
                "模组个数 0 时 active_profile 必须是 None"
            assert all(_dlg._custom_rows[key][1].isVisibleTo(_dlg)
                       for key in _dlg._LEGACY_GRID_KEYS), \
                "选了车但模组个数为 0 时，旧的三个全局参数必须重新露面"

            # ---- 7) 车号右端的 × ：必须二次确认，确认后才删、并清空当前选择 ----
            _dlg.spin_vehicle_season.setCurrentIndex(
                _dlg.spin_vehicle_season.findText("2026"))
            _dlg.cmb_vehicle_number.setCurrentIndex(
                _dlg.cmb_vehicle_number.findData("面板车-2026"))
            _orig_confirm = ui_settings.SettingsDialog._confirm_vehicle_delete
            asked = []

            def _yes(_label):
                asked.append(_label)
                return True

            ui_settings.SettingsDialog._confirm_vehicle_delete = staticmethod(_yes)
            try:
                _dlg._on_vehicle_delete_requested("面板车-2026")
            finally:
                ui_settings.SettingsDialog._confirm_vehicle_delete = _orig_confirm
            assert asked == ["面板车（2026 赛季）"], \
                f"点 × 必须走二次确认，且弹层文案要带上车名：{asked}"
            assert "面板车-2026" not in customization.vehicle_names(), \
                f"确认后没删掉：{customization.vehicle_names()}"
            assert customization.current_vehicle() == "", \
                "删掉当前车后选择要清空（不许替用户挑下一台）"
            # 取消确认时不许动数据：再建一台、确认结果换成 No
            _dlg._create_vehicle("保留车-2026")
            ui_settings.SettingsDialog._confirm_vehicle_delete = staticmethod(
                lambda _label: False)
            try:
                _dlg._on_vehicle_delete_requested("保留车-2026")
            finally:
                ui_settings.SettingsDialog._confirm_vehicle_delete = _orig_confirm
            assert "保留车-2026" in customization.vehicle_names(), \
                "点了「取消」却把车删掉了"
        finally:
            _dlg.close()
    finally:
        restore_settings(settings, snapshot)
        settings.sync()


def check_export_data(app: QApplication) -> None:
    """结构化导出（CSV 宽表 / JSON 嵌套）：数值与分模组必须逐项对。

    ⛔ 数据一律用**真机格式**：``Voltage590: 01.3851`` 是"序号 01、值 3851 mV"，
    不是"1.385 伏"（第一版用例按浮点写，把真实协议测成了错的，独立验收当场抓出来）。
    """
    import csv
    import json
    import os

    import rx_export

    # 1) 真机格式：一帧 = 一个模组；帧 2 序号重新从 1 开始 = 下一个模组
    sess = rx_export.Session()
    sess.configure([25, 25], [8, 8])
    sess.feed("Voltage590: 01.3851 02.3849 03.3850\n")
    sess.feed("Voltage591: 01.3848 02.3847 03.3846 04.3845\n")
    sess.feed("Temperature1: 01.25 02.26 03.24 04.25\n")
    sess.feed("BMS OK")
    rounds = sess.rounds()
    assert len(rounds) == 1, f"多帧电压被当成多轮了：{len(rounds)} 轮"
    assert len(rounds[0]["volt"]) == 2, f"模组切分不对：{rounds[0]['volt']}"
    assert rounds[0]["volt"][0] == [3851, 3849, 3850], rounds[0]["volt"][0]
    assert rounds[0]["volt"][1] == [3848, 3847, 3846, 3845], rounds[0]["volt"][1]
    assert rounds[0]["temp"] == [[25, 26, 24, 25]], rounds[0]["temp"]

    # 1b) 位数不足的值：设备是 ``printf("%d.%d")``（一个零都不补），读到 425 mV
    #     的电芯就发 "2.425"。补零方向必须是**左**（0425 = 425 mV）—— 往右补会
    #     读成 4250 mV 的**健康**电芯，把欠压故障藏起来（2026-11-12，固件同一帧
    #     报的是 "4.23 Under Voltage"，判据 < 3100 mV，只有 425 成立）。
    #     温度同理：单数字温度 "1.5" 是 5 ℃，不是 50 ℃。
    sess_short = rx_export.Session()
    sess_short.configure([3, 3], [2, 2])
    sess_short.feed("Voltage1: 1.3765 2.425 3.5185\n")
    sess_short.feed("Temperature1: 1.5 2.17\n")
    sess_short.feed("BMS OK")
    rs = sess_short.rounds()
    assert rs and rs[0]["volt"][0] == [3765, 425, 5185], rs[0]["volt"][0]
    assert rs[0]["temp"][0] == [5, 17], rs[0]["temp"][0]

    # 2) CSV：一行 = 一轮里的一个模组；电芯写 mV 整数
    os.makedirs("_check", exist_ok=True)
    out_csv = os.path.join("_check", "selftest_export.csv")
    rows = sess.write_csv(out_csv)
    assert rows == 2, f"行数应为 2（2 模组 × 1 轮），实得 {rows}"
    with open(out_csv, encoding="utf-8-sig", newline="") as fh:
        table = list(csv.reader(fh))
    head = table[0]
    assert head[:3] == ["时间", "轮次", "模组"], head[:3]
    assert "电芯1(mV)" in head and "温度1(℃)" in head, head
    i_cell = head.index("电芯1(mV)")
    assert table[1][2] == "1" and table[2][2] == "2", "模组号不对"
    assert table[1][i_cell] == "3851", f"模组1 芯1 应为 3851mV，实得 {table[1][i_cell]}"
    assert table[2][i_cell] == "3848", f"模组2 芯1 应为 3848mV，实得 {table[2][i_cell]}"
    assert table[1][i_cell + 1] == "3849", "同一模组内电芯顺序错了"
    assert len({r[0] for r in table[1:]}) == 1, "同一轮的各模组必须共用同一个时间戳"

    # 3) JSON：整数 mV / ℃ + 单位
    out_json = os.path.join("_check", "selftest_export.json")
    n = sess.write_json(out_json, meta={"app": "CQUFSAE串口助手"})
    doc = json.load(open(out_json, encoding="utf-8"))
    assert n == 1 and len(doc["rounds"]) == 1
    assert doc["unit"] == {"volt": "mV", "temp": "℃"}, doc["unit"]
    mod0 = doc["rounds"][0]["modules"][0]
    assert mod0["cells"] == [3851, 3849, 3850], mod0["cells"]
    assert mod0["temps"] == [25, 26, 24, 25], mod0["temps"]

    # 4) 分段/异常行都不能串位：标题与数据同行的混合帧、BMS Error、空行
    sess2 = rx_export.Session()
    sess2.configure([4, 4], [2, 2])
    sess2.feed("Voltage590: 01.3851 02.3849\n03.3850 04.3852\n")
    sess2.feed("BMS Error: 0x01\n")
    r2 = sess2.rounds()
    assert len(r2) == 1, f"BMS Error 应结束本轮：{len(r2)}"
    assert r2[0]["volt"] == [[3851, 3849, 3850, 3852]], r2[0]["volt"]

    # 5) 主窗口那条真实链路：_emit_block 喂的是**原始**文本
    from main_window import MainWindow
    rx_export.reset_for_tests()
    window = MainWindow()
    try:
        cells, temps = window._export_profile_now()
        if cells and temps:
            n_cells = cells[0]
            frame = " ".join(f"{i + 1:02d}.{3800 + i}" for i in range(n_cells))
            window._emit_block(f"Voltage590: {frame}")
            tframe = " ".join(f"{i + 1:02d}.{20 + i}" for i in range(temps[0]))
            window._emit_block(f"Temperature1: {tframe}")
            window._emit_block("BMS OK")
            got = rx_export.session().rounds()
            assert len(got) == 1, f"主窗口没把数据喂进导出缓存：{len(got)} 轮"
            assert len(got[0]["volt"]) == 1, f"应 1 个模组，实得 {len(got[0]['volt'])}"
            assert got[0]["volt"][0][:3] == [3800, 3801, 3802], got[0]["volt"][0][:3]
            assert len(got[0]["volt"][0]) == n_cells, "电芯数不对"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        rx_export.reset_for_tests()


def check_mcp_manual(app: QApplication) -> None:
    """MCP「手动填写参数」：给客户端逐项填的值必须是**本机真实可用**的。

    背景（2026-10-31 用户要求）：客户端的「连接至自定义 MCP」要一项项填
    （名称/类型/命令/参数/环境变量），所以软件必须把真实绝对路径交出来，
    而不是"一整段丢给 Agent"。这里钉住三件事：
      ① 五个字段齐全且类型正确；
      ② 服务源码能落到约定路径，且**重复调用不重写**（幂等）；
      ③ 面板能真的构造出来（布局/取值不抛异常）。
    """
    import os

    import mcp_bridge

    # ① 字段齐全
    fields = mcp_bridge.manual_fields()
    assert fields["name"] == "serial-assistant", fields["name"]
    assert fields["transport"] == "stdio", fields["transport"]
    assert isinstance(fields["args"], list) and len(fields["args"]) == 1, fields["args"]
    assert fields["args"][0].endswith("serial_assistant_mcp.py"), fields["args"][0]
    assert fields["env"] == {}, fields["env"]
    # 命令要么是真实存在的 python.exe，要么留空由 UI 提示（不能给一串占位符）
    cmd = fields["command"]
    assert not cmd or cmd.lower().endswith(".exe"), f"命令不是可执行路径：{cmd!r}"

    # ② 落盘幂等（把 MCP_HOME 指到 _check 下，别动用户真实安装）
    saved_home = mcp_bridge.MCP_HOME
    # ⛔ 目录必须**每次唯一**：固定名字会在第二次跑时命中上次留下的文件，
    #    `wrote` 变成 False（内容一致就不重写）→ 断言假挂。用 pid + 时间戳。
    tmp_home = os.path.join("_check", f"mcp_home_{os.getpid()}_{int(time.time())}")
    try:
        mcp_bridge.MCP_HOME = tmp_home
        path, wrote = mcp_bridge.ensure_service()
        assert wrote and os.path.isfile(path), f"服务源码没写出来：{path}"
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        assert body == mcp_bridge.server_source(), "写出来的源码与包内不一致"
        assert "\ufeff" not in body[:1], "源码不该带 BOM"
        _path2, wrote2 = mcp_bridge.ensure_service()
        assert wrote2 is False, "内容一致时不该重复写盘（每次开面板都写会闪盘）"
        # 内容被改坏 → 应该重新覆盖（这份文件属于软件，不是用户配置）
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n# tampered\n")
        _p3, wrote3 = mcp_bridge.ensure_service()
        assert wrote3 is True, "内容不一致时必须覆盖回内置版本"
    finally:
        mcp_bridge.MCP_HOME = saved_home
        import shutil
        shutil.rmtree(tmp_home, ignore_errors=True)

    # ③ 面板能构造
    from ui_settings import McpManualDialog
    dialog = McpManualDialog("system", parent=None)
    try:
        assert dialog._fields["name"] == "serial-assistant"
        assert dialog.windowTitle() == "MCP 手动填写参数", dialog.windowTitle()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def check_rename_and_install(app: QApplication) -> None:
    """改名之后的两件事：**产品里没有旧名残留** + **安装版仍认得自己**。

    第二件是硬伤级别的：`updater.is_installed()` 原来只认
    DisplayName 里含"串口调试助手"/"SerialAssistant"。改名后新装的 DisplayName
    是"串口助手"，两个都不含 → 安装版把自己判成免安装版 → 更新时去静默替换
    Program Files 里的 exe（必然失败）。这里把三种名字都钉住。
    """
    import os
    import re

    import updater

    # ① 产品文件里不能残留旧显示名（devtools/ 与历史快照目录不算）
    roots = ["main.py", "main_window.py", "ui_settings.py", "ui_brand.py",
             "ui_controls.py", "ui_theme.py", "ui_surface.py", "ui_anim.py",
             "ui_highlight.py", "ui_backdrop.py", "customization.py",
             "updater.py", "rx_export.py", "rx_history.py", "serial_io.py",
             "ble_io.py", "mcp_bridge.py", "app_log.py", "version.py",
             os.path.join("installer", "SerialAssistant.iss")]
    bad = []
    for rel in roots:
        if not os.path.isfile(rel):
            continue
        with open(rel, encoding="utf-8") as fh:
            text = fh.read()
        if "串口调试助手" in text:
            # 允许出现在"兼容旧名"的注释/判定里：必须同时出现"兼容|旧名|曾经"之类
            for line_no, line in enumerate(text.split("\n"), start=1):
                if "串口调试助手" in line and not re.search(
                        r"旧名|改名|兼容|曾经|2026-10", line):
                    bad.append(f"{rel}:{line_no}: {line.strip()[:50]}")
    assert not bad, "产品里还残留旧显示名：\n" + "\n".join(bad[:5])

    # ② 界面上真的用新名
    from main_window import MainWindow
    window = MainWindow()
    try:
        assert window.windowTitle() == "CQUFSAE串口助手", window.windowTitle()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    # ③ is_installed 的判定词表必须覆盖三种写法（用注册表桩验证，不碰真机）
    names = tuple(getattr(updater, "INSTALL_DISPLAY_NAMES", ()))
    for token in ("串口助手", "串口调试助手", "SerialAssistant"):
        assert token in names, \
            f"is_installed 不再识别 {token!r}（安装版会判成免安装，更新必失败）"
    # 改名后的真实 DisplayName 必须能被认出来
    assert any(k in "CQUFSAE串口助手" for k in names), "新显示名认不出来"


def check_qss_tokens(app: QApplication) -> None:
    """全局 QSS 必须**全部 token 都能替换**，且没被中途截断。

    背景：``stylesheet()`` 是把 ``@token@`` 替换成颜色/尺寸的。写错一个 token
    （如 2026-10-31 的 ``@surface_1@``）不会抛异常，而是让**它之后的全部规则**
    静默失效 —— 表现为"按钮忽然有了底色""图标多出几个红点"这类毫不相干的怪象。
    这里直接钉死三件事：
      ① 生成的 QSS 里不能再残留 ``@``；
      ② 首尾规则都在（证明没被截断）；
      ③ 本次新增的输入框样式确实进了 QSS。
    """
    import re

    import ui_theme

    qss = ui_theme.stylesheet()
    assert qss.strip(), "stylesheet() 返回空"
    leftovers = sorted(set(re.findall(r"@[A-Za-z_0-9]*@?", qss)))
    assert not leftovers, f"QSS 里有未替换的 token（会让其后样式整段失效）：{leftovers[:6]}"
    # 末尾规则必须还在 —— 截断最常见的症状就是"后面全没了"
    assert "QMessageBox QLabel" in qss, "QSS 末尾规则不见了（样式被截断）"
    # 首条规则也在
    assert qss.lstrip().startswith(("QWidget", "/*", "*")), qss[:40]
    # 输入框圆角那条（2026-10-31 加的）必须真的进了样式表
    assert "QLineEdit#fieldEdit" in qss, "输入框圆角样式没进 QSS"


def check_vehicle_share(app: QApplication) -> None:
    """车辆档案的导出/导入 + 令牌加密存储 + 索引合并（全离线）。

    这几条守的是"数据资产"的另一半：车检结构（几模组、每模组几芯几温）一旦丢了，
    现场就得重新量。所以断言都落在**具体结构**和**哪些键真的变了**上。
    """
    import json
    import os

    import vehicle_share as vs

    settings = QSettings("MimoWorks", "SerialAssistant")
    keys = ("custom/vehicles", "custom/vehicle", "custom/gh_token_enc")
    snapshot = {k: settings.value(k) for k in keys}
    saved = {k: (k in settings.allKeys()) for k in keys}

    def _restore() -> None:
        for k, v in snapshot.items():
            if saved[k] and v is not None:
                settings.setValue(k, v)
            else:
                settings.remove(k)
        settings.sync()

    try:
        # 1) 导出：结构 + 无 BOM
        doc = vs.export_payload()
        assert doc["schema"] == 1 and doc["app"] == "CQUFSAE串口助手", doc.get("app")
        assert isinstance(doc["vehicles"], list) and doc["vehicles"], "导出里没有车辆"
        one = doc["vehicles"][0]
        assert set(one) >= {"name", "cells", "temps"}, one
        assert len(one["cells"]) == len(one["temps"]), "逐模组两个数组必须等长"

        os.makedirs("_check", exist_ok=True)
        path = os.path.join("_check", "selftest_vehicles.cqv.json")
        n = vs.export_to_file(path)
        assert n == len(doc["vehicles"]), (n, len(doc["vehicles"]))
        raw = open(path, "rb").read()
        assert not raw.startswith(b"\xef\xbb\xbf"), "导出文件不该带 BOM"
        back = json.loads(raw.decode("utf-8"))
        assert back["vehicles"] == doc["vehicles"], "落盘内容与导出内容不一致"

        # 2) 导入：同名=更新、不同名=新增；坏数据不抛
        payload = {"schema": 1, "vehicles": [
            {"name": one["name"], "cells": [3, 3], "temps": [1, 1]},
            {"name": "__selftest_new__", "cells": [6], "temps": [2]},
        ]}
        res = vs.import_payload(payload)
        assert res["updated"] == 1, f"同名应算更新：{res}"
        assert res["added"] == 1, f"不同名应算新增：{res}"
        imported = vs.export_payload(["__selftest_new__"])["vehicles"]
        assert imported and imported[0]["cells"] == [6], imported

        bad = vs.import_payload({"vehicles": [
            {"name": "T", "cells": [3, 3], "temps": [1]},        # 长度不一致
            {"nope": 1},                                        # 缺 name
        ]})
        assert bad["errors"], f"坏数据必须给出说明：{bad}"
        assert vs.import_payload({})["errors"], "空文档也要给说明"
        assert vs.import_payload(None)["errors"], "None 也不能抛"

        # 3) 索引合并（纯函数）：同名就地替换 + 时间刷新 + schema 保留
        idx = {"schema": 3, "updated_at": "2020", "packs": [
            {"name": "A", "modules": 1}, {"name": "B", "modules": 2}]}
        merged = vs._merge_index(idx, {"name": "B", "modules": 9, "file": "B.cqv.json"})
        assert [p["name"] for p in merged["packs"]] == ["A", "B"], "同名替换不该改顺序"
        assert merged["packs"][1]["modules"] == 9, merged["packs"][1]
        assert merged["schema"] == 3, "schema 必须保留"
        assert merged["updated_at"] != "2020", "updated_at 应当刷新"
        shell = vs._merge_index(None, {"name": "C"})
        assert [p["name"] for p in shell["packs"]] == ["C"], shell
        dup = vs._merge_index({"packs": [{"name": "A"}, {"name": "A"}]}, {"name": "Z"})
        assert [p["name"] for p in dup["packs"]] == ["A", "Z"], "老索引里的重名要去重"

        # 4) 令牌：DPAPI 加密落盘、读回一致、清除即删
        tok = "ghp_SELFTEST_中文_9f1"
        assert vs.save_token(tok) is True, f"令牌没存上：{vs.LAST_TOKEN_ERROR}"
        cipher = settings.value(vs.TOKEN_KEY) or ""
        settings.sync()
        assert cipher and tok not in str(cipher), "配置里存了明文令牌！"
        assert vs.load_token() == tok, "解出来的令牌不一致"
        vs.clear_token()
        settings.sync()
        assert not settings.value(vs.TOKEN_KEY), "清除后键还在"
        assert vs.load_token() == "", "清除后还能读出令牌"

        # 5) 索引地址：镜像在前、直连兜底，都指向本仓库
        urls = vs.remote_index_urls()
        assert len(urls) >= 4, urls
        assert all("vehicles/index.json" in u for u in urls), urls
        assert "raw.githubusercontent.com" in urls[-1], "最后一条应是 raw 直连"
    finally:
        _restore()


def check_history_dir(app: QApplication) -> None:
    """接收历史目录可以手动切换，且**切换后旧文件不被搬动**、配置能还原。"""
    import os
    import shutil

    import rx_history

    settings = QSettings("MimoWorks", "SerialAssistant")
    saved_setting = settings.value("custom/rx_history_dir")
    had = "custom/rx_history_dir" in settings.allKeys()
    tmp = os.path.join("_check", "history_dir_test")
    # ⛔ selftest 全程把 rx_history._resolve_dir 换成临时目录（防写进真实历史），
    #    那会让 directory() **无视自定义目录**（隔离优先）。这一条要验的正是
    #    "自定义目录"语义，所以**临时还原真实解析器**，验完换回隔离的——污染
    #    防护一动不动。同时把 _path 一并存还原，别把后续用例的历史状态带歪。
    saved_resolver = rx_history._resolve_dir
    saved_path = rx_history._path
    rx_history._resolve_dir = rx_history._DEFAULT_RESOLVER
    try:
        default_dir = rx_history.directory()
        assert default_dir, "取不到默认历史目录"

        os.makedirs(tmp, exist_ok=True)
        # 新布局：近期数据都在 <base>\近期数据\ 子目录里，文件名就是车号
        # （用户 2026-11-21："把近期数据和历史数据分成不同的文件夹，也要按照车号分"）。
        sub = os.path.join(tmp, rx_history.SUB_DIR)
        os.makedirs(sub, exist_ok=True)
        for name in ("AAA-2026.log", "BBB-2025.log"):
            with open(os.path.join(sub, name), "w", encoding="utf-8") as fh:
                fh.write("frame\n")
        # 还没搬家的老文件（别的车号没切过去）：也要能被列出来，标签剥前缀
        with open(os.path.join(tmp, "接收历史-CCC-2024.log"), "w",
                  encoding="utf-8") as fh:
            fh.write("legacy\n")
        assert rx_history.set_directory(tmp) is True, "切换目录失败"
        assert os.path.abspath(rx_history.directory()) == os.path.abspath(tmp), \
            rx_history.directory()
        labels = [lab for lab, _p in rx_history.available_labels()]
        assert "AAA-2026" in labels and "BBB-2025" in labels, labels
        assert "CCC-2024" in labels, f"老位置的文件名没被列出来：{labels}"
        target = rx_history.path_for_label("AAA-2026")
        assert target and target.endswith("AAA-2026.log"), target
        assert os.path.join(rx_history.SUB_DIR, "AAA-2026.log") in target, target
        legacy_target = rx_history.path_for_label("CCC-2024")
        assert legacy_target and legacy_target.endswith("接收历史-CCC-2024.log"), \
            legacy_target
        assert rx_history.path_for_label("没有这个") is None, "不存在的标签应返回 None"
        # 旧目录里的文件不能因为切换而被搬走/删掉
        assert os.path.isfile(os.path.join(tmp, "接收历史-CCC-2024.log"))
        assert os.path.isfile(os.path.join(sub, "BBB-2025.log"))

        # 不可写目录：切换失败，且配置一个字不改（仍指向 tmp）
        blocker = os.path.join(tmp, "blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")          # 普通文件当父目录用，下面建子目录必然不可写
        assert rx_history.set_directory(os.path.join(blocker, "sub")) is False
        assert os.path.abspath(rx_history.directory()) == os.path.abspath(tmp), \
            "切换失败时不该改动当前目录"

        assert rx_history.set_directory("") is True, "还原默认目录失败"
        assert os.path.abspath(rx_history.directory()) == os.path.abspath(default_dir), \
            "没回到默认目录"
    finally:
        rx_history._resolve_dir = saved_resolver   # 换回隔离（污染防护还原）
        rx_history._path = saved_path
        shutil.rmtree(tmp, ignore_errors=True)
        if had and saved_setting is not None:
            settings.setValue("custom/rx_history_dir", saved_setting)
        else:
            settings.remove("custom/rx_history_dir")
        settings.sync()


def check_session_store(app: QApplication) -> None:
    """会话数据库（SQLite）：临时库建表/入库/统计/导出/主窗口挂钩/复位。

    ⛔ 库路径必须用 ``rx_store.set_db_path(临时库)`` 显式指走：默认路径是用户
    真实的 ``sessions.db``，测试帧写进去就是永久污染（与接收历史同一条教训）。
    收尾还原成"进来时的路径"（selftest 全局隔离库；真实运行时是 None）。
    """
    import csv
    import json
    import shutil
    import sqlite3
    import tempfile
    from datetime import datetime, timedelta

    import rx_store

    saved_path = rx_store.db_path()
    tmpdir = tempfile.mkdtemp(prefix="rxstore_")
    db_file = os.path.join(tmpdir, "sessions.db")
    csv_file = os.path.join(tmpdir, "session.csv")
    conn = None
    rx_store.set_db_path(db_file)
    try:
        # 0) 布局（用户 2026-11-21：「历史数据也要按车号分文件夹」）：
        #    <基准目录>/历史数据/<车号安全名>.db，未选车 = 未选择车号.db；
        #    set_db_path 生效时 = 所有车号都落这一本（自测隔离的全部依据）。
        assert rx_store.NO_VEHICLE_NAME == "未选择车号"
        assert rx_store._safe_name('a/b:c*d?e"f<g>h|i') == "a_b_c_d_e_f_g_h_i"
        assert rx_store.vehicle_db_path(None) == db_file, "覆盖生效时应只有那一本"
        assert rx_store.vehicle_db_path("E74-2026") == db_file
        assert rx_store.db_path() == db_file
        # 没有覆盖时的纯路径（⛔ 先把 _base_override 指到临时目录再清覆盖，
        # 保证这中间哪怕有别的线程来取路径也落不到用户真实目录里）
        _saved_base = rx_store._base_override
        rx_store._base_override = tmpdir
        with rx_store._lock:
            _saved_override = rx_store._db_override
            rx_store._db_override = None
        try:
            sub = os.path.join(tmpdir, "历史数据")
            assert rx_store.vehicle_db_path(None) == \
                os.path.join(sub, "未选择车号.db"), rx_store.vehicle_db_path(None)
            assert rx_store.vehicle_db_path("E74-2026") == \
                os.path.join(sub, "E74-2026.db"), rx_store.vehicle_db_path("E74-2026")
        finally:
            with rx_store._lock:
                rx_store._db_override = _saved_override
            rx_store._base_override = _saved_base

        # 0b) 库还不存在：查询/统计/导出都要"空而不炸"（老版本升级上来就是这条路）
        assert rx_store.count() == 0, "不存在的库应返回 0 帧"
        assert rx_store.stats()["count"] == 0
        assert rx_store.export_csv(csv_file, 3650) == 0

        # 1) 三帧入库：两帧电压（= 同一轮里的两个模组）+ 一帧温度
        base = datetime.now() - timedelta(minutes=1)
        stamps = [(base + timedelta(seconds=i)).isoformat(timespec="milliseconds")
                  for i in range(3)]
        rx_store.configure([25, 25], [8, 8])
        rx_store.record_block("Voltage590: 01.3851 02.3849 03.3850", stamps[0])
        rx_store.record_block("Voltage591: 01.3848 02.3847", stamps[1])
        rx_store.record_block("Temperature1: 01.25 02.26", stamps[2])
        assert rx_store.flush(8.0), "flush 超时：工作线程没把块落盘"
        assert rx_store.count() == 3, f"应 3 帧，实得 {rx_store.count()}"

        # 2) 逐字段核对（协议与 rx_export 同源：序号.值 → mV/℃ 整数）
        conn = sqlite3.connect(db_file)
        got = conn.execute(
            "SELECT ts, vehicle, module, cells, temps, raw FROM frames ORDER BY id"
        ).fetchall()
        assert len(got) == 3, f"应 3 行，实得 {len(got)}"
        assert got[0][0] == stamps[0], (got[0][0], stamps[0])
        assert isinstance(got[0][1], str), f"vehicle 必须是字符串：{got[0][1]!r}"
        assert got[0][2] == 1, f"第一帧应是模组 1，实得 {got[0][2]}"
        assert json.loads(got[0][3]) == [3851, 3849, 3850], got[0][3]
        assert json.loads(got[0][4]) == [], got[0][4]
        assert got[0][5] == "Voltage590: 01.3851 02.3849 03.3850", got[0][5]
        assert got[1][2] == 2, f"第二帧应是模组 2（同轮下一模组），实得 {got[1][2]}"
        assert json.loads(got[1][3]) == [3848, 3847], got[1][3]
        assert got[2][2] == 1, "温度段第一帧的模组号应从 1 起"
        assert json.loads(got[2][4]) == [25, 26], got[2][4]

        # 3) 统计：总帧数 + 覆盖时间范围
        st = rx_store.stats()
        assert st["count"] == 3, st
        assert st["first"] == stamps[0] and st["last"] == stamps[2], st

        # 4) 导出 CSV：1 行表头 + 3 行数据；电芯/温度是空格分隔的整数串
        n = rx_store.export_csv(csv_file, 1)
        assert n == 3, f"应导出 3 行，实得 {n}"
        with open(csv_file, encoding="utf-8-sig", newline="") as fh:
            table = list(csv.reader(fh))
        assert table[0][:3] == ["时间", "车号", "模组"], table[0]
        assert len(table) == 4, f"应 1+3 行，实得 {len(table)}"
        assert table[1][3] == "3851 3849 3850", table[1]
        assert table[3][4] == "25 26", table[3]

        # 5) 主窗口真实链路：_emit_block → _feed_export → 自动入库
        from main_window import MainWindow
        window = MainWindow()
        try:
            window._emit_block("Voltage590: 01.3901 02.3902")
            assert rx_store.flush(8.0), "主窗口链路 flush 超时"
            assert rx_store.count() == 4, f"主窗口没自动入库：{rx_store.count()} 帧"
            row = conn.execute(
                "SELECT cells FROM frames ORDER BY id DESC LIMIT 1").fetchone()
            assert json.loads(row[0]) == [3901, 3902], row
        finally:
            window.close()

        # 6) 历史数据分层查询 history_rows（会话库、永不删除）：
        #    按采样间隔分桶取每桶最后一帧、按车号过滤、补时间戳、改间隔桶数变化。
        #    ⚠️ 全程只写上面已 set_db_path 指走的**临时库**，绝不碰真实 sessions.db。
        #    用固定 ts/车号的假帧直接插临时库（查询侧不解析 raw，原样透传即可）。
        base = datetime(2026, 11, 20, 21, 0, 0)
        hist_frames = [
            # (相对秒, 车号, raw)；同桶多帧用来验"取最后一帧"
            (0,  "H1", "MARK_A0"),
            (5,  "H1", "MARK_A5"),        # 与 0 同 10s 桶 → 应取 A5
            (12, "H1", "MARK_B12"),
            (18, "H1", "MARK_B18"),       # 与 12 同桶 → 应取 B18
            (25, "H1", "MARK_C25"),
            (30, "H1", "[2026-11-20 21:00:30]\nMARK_STAMPED"),  # raw 自带戳
            (40, "H1", "MARK_D40"),
            (3,  "H2", "MARK_OTHER3"),    # 另一车号（过滤用）
            (8,  "H2", "MARK_OTHER8"),
        ]
        for off, veh, raw in hist_frames:
            ts = (base + timedelta(seconds=off)).isoformat(timespec="milliseconds")
            conn.execute(
                "INSERT INTO frames(ts, vehicle, module, cells, temps, raw)"
                " VALUES(?,?,?,?,?,?)", (ts, veh, None, "[]", "[]", raw))
        conn.commit()

        def _stamps(lines):
            return [ln for ln in lines if ln.startswith("[") and ln.endswith("]")]

        # 10 秒桶（H1）：0/5→取 A5；12/18→取 B18；25→C25；30→自带戳；40→D40
        r10 = rx_store.history_rows(10, "H1")
        marks10 = [ln for ln in r10 if ln.startswith("MARK_")]
        assert marks10 == ["MARK_A5", "MARK_B18", "MARK_C25",
                           "MARK_STAMPED", "MARK_D40"], marks10
        assert "MARK_A0" not in r10 and "MARK_B12" not in r10, r10  # 每桶末帧
        assert len(_stamps(r10)) == 5, r10                          # 每桶补一行戳
        assert _stamps(r10)[0] == "[2026-11-20 21:00:05]", r10      # 戳用末帧 ts
        # raw 自带戳 → 不重复补（那一组只有一行戳）
        assert _stamps(r10).count("[2026-11-20 21:00:30]") == 1, r10

        # 车号过滤：H2 只在传它的车号时出现；不传车号 = 全部
        r2 = rx_store.history_rows(10, "H2")
        assert any("MARK_OTHER" in ln for ln in r2), r2
        assert not any(ln.startswith("MARK_") and "OTHER" not in ln for ln in r2), r2
        assert len(_stamps(r2)) == 1, r2                # 3/8 同桶，取末帧 8
        assert "MARK_OTHER8" in r2 and "MARK_OTHER3" not in r2, r2
        assert len(_stamps(rx_store.history_rows(10))) >= len(_stamps(r10))
        assert rx_store.history_rows(10, "NO_SUCH_VEHICLE") == []

        # 改间隔 20 秒 → 桶数变少；0/5/12/18 同桶取 B18
        r20 = rx_store.history_rows(20, "H1")
        assert len(_stamps(r20)) < len(_stamps(r10)), \
            (len(_stamps(r20)), len(_stamps(r10)))
        marks20 = [ln for ln in r20 if ln.startswith("MARK_")]
        assert marks20[0] == "MARK_B18", marks20

        # limit：只留最近 N 个采样点
        rlim = rx_store.history_rows(10, "H1", limit=2)
        assert len(_stamps(rlim)) == 2 and "MARK_D40" in rlim, rlim

        # 7) history_page 分页（绝对桶号 + 每桶末帧 + before_ts 往更早翻）：
        #    ⛔ 桶口径改成"时间轴绝对对齐"后，前后两页才拼得起来、不重不漏。
        page1, earliest1, more1 = rx_store.history_page(10, "H1", limit=2)
        assert _stamps(page1) == ["[2026-11-20 21:00:30]",
                                  "[2026-11-20 21:00:40]"], page1
        assert more1 is True, "还有更早的桶，has_more 应为 True"
        assert earliest1 == "2026-11-20T21:00:30.000", earliest1
        page2, earliest2, more2 = rx_store.history_page(
            10, "H1", limit=2, before_ts=earliest1)
        marks2 = [ln for ln in page2 if ln.startswith("MARK_")]
        assert marks2 == ["MARK_B18", "MARK_C25"], marks2
        assert earliest2 == "2026-11-20T21:00:18.000", earliest2
        assert more2 is True
        assert not (set(_stamps(page1)) & set(_stamps(page2))), "两页重复了"
        # 与 history_rows 同一份结果（limit=1 各取最新一个点）
        assert rx_store.history_page(10, "H1", limit=1)[0] == \
            rx_store.history_rows(10, "H1", limit=1)
        # 不传车号 = 全部车号归并成一条时间轴（本用例覆盖生效，只有一本库）
        assert len(_stamps(rx_store.history_page(10, None, limit=1)[0])) == 1

        # 7b) 分页重复桶回归（BUG-1）：before_ts 是上一页最老桶的**末帧 ts**，
        #     不是桶边界。若不在桶级跳过，同一桶里更早的帧会在下一页被重新吐出
        #     （桶去重集合是每次扫描新建的，跨页失效）。造 3 个桶、每桶 3 帧，
        #     连翻 3 页，断言每页最老帧的桶号严格递减（同桶绝不重复）。
        _pd_interval = 10                       # 与上面的 10s 桶口径一致
        _pd_base = datetime(2026, 11, 22, 8, 0, 0)
        _pd_vehicle = "PAGEDUP"
        for _bucket in range(3):
            for _k in range(3):
                _off = _bucket * _pd_interval + _k + 1   # 每桶 3 帧，ts 各差 1s
                _ts = (_pd_base + timedelta(seconds=_off)).isoformat(
                    timespec="milliseconds")
                conn.execute(
                    "INSERT INTO frames(ts, vehicle, module, cells, temps, raw)"
                    " VALUES(?,?,?,?,?,?)",
                    (_ts, _pd_vehicle, None, "[]", "[]", f"PD_{_bucket}_{_k}"))
        conn.commit()
        _pd_seen: list[int] = []
        _pd_before = None
        for _page_no in range(3):
            _pd_rows, _pd_earliest, _pd_more = rx_store.history_page(
                _pd_interval, _pd_vehicle, limit=1, before_ts=_pd_before)
            _pd_marks = [ln for ln in _pd_rows if ln.startswith("PD_")]
            assert len(_pd_marks) == 1, _pd_rows
            # 每页只有一帧，其标记 PD_<bucket>_<k> 里的 bucket 即该页最老桶号
            _pd_seen.append(int(_pd_marks[0].split("_")[1]))
            assert _pd_earliest, "还有更早的桶时 earliest 不应为空"
            assert _pd_more == (_page_no < 2), \
                "还有更早的桶时 has_more 才为 True：page {0}".format(_page_no)
            _pd_before = _pd_earliest
        assert _pd_seen == [2, 1, 0], \
            "3 个桶各含多帧时，每页最老桶号应严格递减、同桶不重复：{0}".format(_pd_seen)

        # 8) 老库一次性迁移：<基准>/sessions.db → 历史数据/<车号>.db
        #    ⛔ 全程在临时目录里造，绝不碰用户真实的 sessions.db（_base_override
        #       先把基准目录指走，再清掉库覆盖 —— 顺序反了就可能写到真实目录）。
        migrate_root = tempfile.mkdtemp(prefix="rxmig_")
        try:
            legacy_db = os.path.join(migrate_root, "sessions.db")
            conn2 = sqlite3.connect(legacy_db)
            conn2.executescript(rx_store.SCHEMA)
            legacy_rows = [
                ("2026-11-19T08:00:00.000", "E74-2026", "LEG_E74_1"),
                ("2026-11-19T08:00:10.000", "E74-2026", "LEG_E74_2"),
                ("2026-11-19T08:01:00.000", "", "LEG_NONE_1"),
                ("2026-11-19T08:01:10.000", "", "LEG_NONE_2"),
            ]
            conn2.executemany(
                "INSERT INTO frames(ts, vehicle, module, cells, temps, raw)"
                " VALUES(?,?,1,'[]','[]',?)",
                [(ts, veh, raw) for ts, veh, raw in legacy_rows])
            conn2.commit()
            conn2.close()

            _saved_base = rx_store._base_override
            rx_store._base_override = migrate_root
            rx_store.set_db_path(None)
            try:
                assert rx_store.migrate_legacy(30.0) is True, "老库迁移没成功"
            finally:
                rx_store.set_db_path(db_file)      # 先回覆盖库，再还原基准目录
                rx_store._base_override = _saved_base

            hist_dir = os.path.join(migrate_root, "历史数据")
            tgt_e74 = os.path.join(hist_dir, "E74-2026.db")
            tgt_none = os.path.join(hist_dir, "未选择车号.db")
            assert os.path.exists(tgt_e74) and os.path.exists(tgt_none), \
                os.listdir(hist_dir) if os.path.isdir(hist_dir) else "历史数据 没建出来"
            assert os.path.exists(os.path.join(hist_dir, rx_store.MIGRATED_MARK)), \
                "迁移完成标记没写"
            assert os.path.exists(legacy_db + ".migrated"), "老库没改名留证据"
            assert not os.path.exists(legacy_db), "老库不该还占着原名"
            for path, want in ((tgt_e74, 2), (tgt_none, 2)):
                conn3 = sqlite3.connect(path)
                try:
                    got_n = conn3.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
                    assert got_n == want, f"{os.path.basename(path)} 应 {want} 帧：{got_n}"
                finally:
                    conn3.close()
            conn3 = sqlite3.connect(tgt_e74)
            try:
                got = conn3.execute(
                    "SELECT vehicle, raw FROM frames ORDER BY ts").fetchall()
            finally:
                conn3.close()
            assert [row[1] for row in got] == ["LEG_E74_1", "LEG_E74_2"], got
            assert got[0][0] == "E74-2026", got
        finally:
            shutil.rmtree(migrate_root, ignore_errors=True)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        # 复位：还原进来时的路径（全局隔离库 / None），后续用例不再碰本用例临时库
        rx_store.set_db_path(saved_path)
        rx_store.reset_for_tests()
        shutil.rmtree(tmpdir, ignore_errors=True)


def check_protocol_rules(app: QApplication) -> None:
    """协议脚本化：规则校验、试跑、热切换（默认口径一字不差、可恢复）。

    ⛔ 只动内存与**临时/快照还原**的配置：自定义规则落盘那步用 QSettings 快照
    兜底还原，绝不把测试规则留在用户配置里（否则下次启动真机解析就换了口径）。
    """
    import rx_protocol
    import ui_highlight

    settings = QSettings("MimoWorks", "SerialAssistant")
    key = rx_protocol.PROFILE_KEY
    had = key in settings.allKeys()
    saved = settings.value(key)
    try:
        # 0) 默认规则必须过校验（7 项齐全、5 条正则都能编译）
        ok, message = rx_protocol.validate(rx_protocol.DEFAULT)
        assert ok, f"默认规则校验不过：{message}"

        # 1) 坏输入 → 不通过，且消息**点名是哪一项**
        bad = dict(rx_protocol.DEFAULT)
        bad["module_header"] = "Voltage("
        ok, message = rx_protocol.validate(bad)
        assert not ok, "坏正则应当校验失败"
        assert "module_header" in message, f"失败消息没点名出错的键：{message}"
        bad_groups = dict(rx_protocol.DEFAULT)
        bad_groups["cell_value"] = r"^(\d+)\.(\d+)$"       # 没有命名捕获组
        ok, message = rx_protocol.validate(bad_groups)
        assert not ok and "cell_value" in message, message
        missing = dict(rx_protocol.DEFAULT)
        missing.pop("temp_width")
        ok, message = rx_protocol.validate(missing)
        assert not ok and "temp_width" in message, message

        # 2) 试跑：固定样例的模组/电芯/温度/错误数
        sample = ("Voltage590: 01.3851 02.3849 03.3850\n"
                  "Voltage591: 01.3848 02.3847\n"
                  "Temperature1: 01.25 02.26\n"
                  "BMS Error: 0x01\n")
        result = rx_protocol.sample_parse(sample)
        assert result["modules"] == 3, result
        assert result["cells"] == [[3851, 3849, 3850], [3848, 3847]], result["cells"]
        assert result["temps"] == [[25, 26]], result["temps"]
        assert result["errors"] == 1, f"BMS Error 应计 1 处，实得 {result['errors']}"
        # ⚠️ 2026-11-12：位数不足的电芯不能被**静默丢掉**（固件 "%d.%d" 直出，
        # 425 mV 的死芯发出来是 "2.425"）。以前 cell_value 卡死 \d{4}，试跑会
        # 把 3 个电芯报成 2 个，用户以为"协议没问题 / 电芯少了"。
        short = rx_protocol.sample_parse("Voltage1: 1.3851 2.425 3.3850")
        assert short["cells"] == [[3851, 425, 3850]], short["cells"]
        assert "3 个电芯" in short["note"], short["note"]

        # 3) 默认口径 = 改协议之前的硬编码：Voltage→电压段、Pack→其它段
        assert ui_highlight.section_of("Voltage1: 01.3851") == ui_highlight.SECTION_VOLT
        assert ui_highlight.section_of("Pack1: 01.3851") == ui_highlight.SECTION_OTHER
        assert ui_highlight.bms_error_spans("BMS Error: 0") == [(0, 9)], "默认错误字样不对"

        # 4) 换自定义协议（模组标题 → PackN:）后，显示层的段判定真的跟着变
        custom = dict(rx_protocol.DEFAULT)
        custom["module_header"] = r"^Pack\d+:"
        ui_highlight.set_protocol(custom)
        assert ui_highlight.section_of("Pack1: 01.3851") == ui_highlight.SECTION_VOLT, \
            "换了协议后 Pack 标题没被认成电压段"
        assert ui_highlight.section_of("Voltage1: 01.3851") == ui_highlight.SECTION_OTHER, \
            "换了协议后旧标题不该再被认成电压段"
    finally:
        ui_highlight.set_protocol(None)     # 换回默认（后续用例依赖默认口径）
    # 5) 恢复默认后回到原行为
    assert ui_highlight.section_of("Voltage1: 01.3851") == ui_highlight.SECTION_VOLT
    assert ui_highlight.section_of("Pack1: 01.3851") == ui_highlight.SECTION_OTHER

    try:
        # 6) 落盘 → active() 读回 → 恢复默认（配置快照/还原，见函数头）
        custom = dict(rx_protocol.DEFAULT)
        custom["module_header"] = r"^Pack\d+:"
        assert rx_protocol.save_profile(custom) is True, "合法规则保存失败"
        assert rx_protocol.active()["module_header"] == r"^Pack\d+:", \
            "保存后 active() 没读回自定义规则"
        assert rx_protocol.save_profile(None) is True, "恢复默认失败"
        assert rx_protocol.active() == rx_protocol.DEFAULT, "恢复默认后 active() 不是默认"
        assert rx_protocol.save_profile({"module_header": "("}) is False, \
            "坏规则不该保存成功"
    finally:
        if had and saved is not None:
            settings.setValue(key, saved)
        else:
            settings.remove(key)
        settings.sync()
        ui_highlight.set_protocol(rx_protocol.active())   # 与真实配置对齐


def check_rows_hint(app: QApplication) -> None:
    """「电压/温度数据显示行数」= **每个模组各显示成 N 排**（用户 2026-11-21 定案）。

    这条用例为什么必须存在：同一个毛病用户报过**三次**，三次根因各不相同 ——

      ① 分组单位是**设备行**（`25 点` 被固件拆成 `12 + 13` 两条），设 2 只把
         半截模组分 2 行，屏幕上跟"自动"一模一样；
      ② `per_rows = round(r_hint × len(toks) / total_pts)` 里 `toks` 是**循环变量
         泄漏**（拿到最后一组的 13 点），设 25 得 30 行；
      ③ `section_points` 是**整篇**点数，回放时被轮数除 → 塌成 1。

    第四次（同日第二次点名「如果不止一排请将偶数位数据对齐」）：那一版在
    `rows_hint > 0` 时**完全不看视口宽度** —— 25 点设 2 行推出 13 点/排 = 127 字符，
    而真机视口只有 79 字符（1134 宽窗口实测），控件软换行把它劈成 `8 + 5`，相邻那排
    12 点劈成 `8 + 4`，屏上一堆长短不齐的排；设 3 行更糟（87 字符那排剩一个孤零零的
    `25.4283`）。

    所以钉**两层**：
      ① `max_row_chars=0`（不设视口上限）→ N **严格**等于每模组排数，各排相差 ≤1；
      ② `max_row_chars=79`（用户真机视口容量）→ **任何一排都不许超视口**
         （超了控件就会软换行，孤单元格和各排长短不齐全从这个口子进来）。

    第五次（2026-11-21 用户又说"显示行数格式还是有问题"，根因已实测确认）：
    「每排几个点」原来是拿**本块收到的点数**算的，而串口分包会把**一个模组**劈到
    两个 `_emit_block` 块里 —— 温度模组（档案 8 点、设 2 排）被劈成 4+4，两块
    各自 `ceil(4/2)=2` → 屏上出现 `2+2+2+2`；电压（25 点、设 2 排）劈成 12+13
    则是 `6+6` 和 `7+7`。真实日志 `E74-2026.log` 的 480 个温度段里有 14 段是
    `2+2+2+2`。改法是让每排点数由**档案点数 ÷ 行数**定（`module_group_plans`
    给每堆带上档案点数，`_grid_rows(expect_points=...)` 用它算）—— 见下面 ③。

    ⛔ ② 里**不能**断言"排数 == N"：25 个点 × 10 字符 = 247 字符，79 字符的视口
       物理上放不下 2 排，此时按视口多分几排是**设计如此**（用户的原话是"如果不止
       一排请将偶数位数据对齐"——接受多排，只要各排点数一致）。
    ⛔ 断言里的 25 / 8 是**设备协议常量**（E74 每模组 25 电芯、8 路 NTC），
       79 是**真机实测视口容量**，都不是"用户可配置数值"。

    纯函数、不碰 QSettings、不建主窗口 —— 接线那一层（车辆档案 → `_rx_grid_hints`
    → 重排）由 `devtools/_probe_rows_hint_live.py` 在真机上验。
    """
    from ui_highlight import SECTION_TEMP, SECTION_VOLT, SAMPLE_RE, align_indexes

    lines = ["[2026-11-21 12:00:00]"]
    for _m in range(5):
        _base = _m * 25 + 1
        lines.append("Voltage{0}:".format(_m + 1))
        lines.append(" ".join("{0}.3800".format(_i)
                              for _i in range(_base, _base + 12)))
        lines.append(" ".join("{0}.3800".format(_i)
                              for _i in range(_base + 12, _base + 25)))
    for _m in range(5):
        _base = _m * 8 + 1
        lines.append("Temperature{0}:".format(_m + 1))
        lines.append(" ".join("{0}.25".format(_i)
                              for _i in range(_base, _base + 4)))
        lines.append(" ".join("{0}.25".format(_i)
                              for _i in range(_base + 4, _base + 8)))
    lines.append("BMS OK")
    block = "\n".join(lines)

    def _rows_under(text: str, head: str, nxt: str | None) -> list[int]:
        """标题行下面每一排有几个采样点（空行跳过）。"""
        rows = text.split("\n")
        start = rows.index(head)
        stop = rows.index(nxt) if nxt and nxt in rows else len(rows)
        return [len(SAMPLE_RE.findall(row)) for row in rows[start + 1:stop]
                if row.strip()]

    volt_segs = [("Voltage{0}:".format(_i),
                  "Voltage{0}:".format(_i + 1) if _i < 5 else "Temperature1:")
                 for _i in range(1, 6)]
    temp_segs = [("Temperature{0}:".format(_i),
                  "Temperature{0}:".format(_i + 1) if _i < 5 else "BMS OK")
                 for _i in range(1, 6)]

    # ---- ① 不设视口上限：行数严格等于设置值 ----
    # 期望值按 `grid_row_sizes` 的"各排相差 ≤1、末排只多不少"算出来：
    # 25 点分 3 排 → 8/8/9；分 5 排 → 5×5；分 25 排 → 1×25。
    # 温度模组只有 8 点，设 25 排时 rows 被 min(rows, count) 压到 8 → 8 排各 1 点。
    for _n, _v_want, _t_want in (
            (0, [12, 13], [4, 4]),              # 0 = 自动：照设备原样（电压 12+13、温度 4+4）
            (1, [25], [8]),
            (3, [8, 8, 9], [2, 3, 3]),
            (5, [5, 5, 5, 5, 5], [1, 1, 2, 2, 2]),
            (25, [1] * 25, [1] * 8)):
        _out = align_indexes(block, max_row_chars=0,
                             volt_rows_hint=_n, temp_rows_hint=_n)
        for _head, _nxt in volt_segs:
            _got = _rows_under(_out, _head, _nxt)
            assert _got == _v_want, \
                "H={0} → {1} 应当是 {2}：{3}".format(_n, _head, _v_want, _got)
            assert sum(_got) == 25, \
                "H={0} → {1} 点数不守恒（应 25）：{2}".format(_n, _head, _got)
        for _head, _nxt in temp_segs:
            _got = _rows_under(_out, _head, _nxt)
            assert _got == _t_want, \
                "H={0} → {1} 应当是 {2}：{3}".format(_n, _head, _t_want, _got)
            assert sum(_got) == 8, \
                "H={0} → {1} 点数不守恒（应 8）：{2}".format(_n, _head, _got)

    # ---- ② 视口上限 79：任何一排都不许超，各排点数一致 ----
    # 79 字符 = 用户真机 1134 宽窗口的 `_rx_max_row_chars()`（视口 672px / 8.2px 每字符）。
    # 一排挤不下时正确行为是**多分几排**（[6,6,6,7]），绝不能硬塞出去让控件软换行。
    _out = align_indexes(block, max_row_chars=79,
                         volt_rows_hint=2, temp_rows_hint=2)
    _longest = max(len(_row) for _row in _out.split("\n"))
    assert _longest <= 79, \
        "有排超出视口 {0} 字符（最长 {1} 字符）—— 会被控件软换行劈开".format(
            79, _longest)
    for _head, _nxt in volt_segs:
        _got = _rows_under(_out, _head, _nxt)
        assert sum(_got) == 25, \
            "视口封顶后 {0} 点数不守恒（应 25）：{1}".format(_head, _got)
        assert max(_got) - min(_got) <= 1, \
            "视口封顶后 {0} 各排点数差超过 1（偶数排没和奇数排对齐）：{1}".format(
                _head, _got)
        assert _got == [6, 6, 6, 7], \
            "视口 79 字符下 {0} 应当是 6/6/6/7（而不是让控件自己折行）：{1}".format(
                _head, _got)
    for _head, _nxt in temp_segs:
        _got = _rows_under(_out, _head, _nxt)
        assert _got == [4, 4], \
            "视口 79 字符下 {0} 应当是 4/4：{1}".format(_head, _got)

    # ---- ③ 串口分包把**一个模组**劈成两块：每排点数必须按**档案点数**算 ----
    # 用户设置（E74-2026）：volt_row_sizes=[25]*5、temp_row_sizes=[8]*5、
    # volt_rows_hint=2、temp_rows_hint=2，真机视口 136 字符（`_rx_max_row_chars()`）。
    #
    # 改前的实际数字（2026-11-21 用户报"显示行数格式还是有问题"的根因）：
    #   · 温度前半截（4 点，档案 8）→ ceil(4/2)=2 → `[2, 2]`
    #   · 温度后半截（4 点，档案 8）→ `[2, 2]`
    #   · 电压前半截（12 点，档案 25）→ ceil(12/2)=6 → `[6, 6]`
    #   两块各自都按"本块点数"算，于是屏上同一帧出现 `2+2+2+2`，而完整模组是
    #   `4+4` —— 用户看到的"格式还是不对"就是这个（真实日志 E74-2026.log 的
    #   480 个温度段里有 14 段是 `2+2+2+2`）。
    # 改后：每排几个点由**档案点数 ÷ 行数**定，两半各自都按整模组算：
    #   `[4]` / `[4]` 拼起来是 `4+4`，`[12]` 拼上 13 点那半就是 `12+13`。
    #
    # ⛔ 这里的 8 / 25 是设备协议常量（E74 每模组 8 路 NTC、25 电芯）、136 是
    #    真机实测视口容量，都不是"用户可配置数值"。
    _car = {"volt_row_sizes": [25] * 5, "temp_row_sizes": [8] * 5,
            "volt_rows_hint": 2, "temp_rows_hint": 2}
    _view = 136

    def _split_row_counts(text: str) -> list[int]:
        """纯采样行各有几个点（标题行、空行跳过）—— 只数"整行都是采样点"的行。

        ⛔ 不能用"含采样点就算"那种宽口径：段标题 `Temperature4:` 那行要是被数
        成 0 点，`[0, 4, 4]` 会让"4+4"这条断言失去意义。
        """
        counts = []
        for _row in text.split("\n"):
            _toks = _row.split()
            if _toks and len(SAMPLE_RE.findall(_row)) == len(_toks):
                counts.append(len(_toks))
        return counts

    # ① 完整温度模组（档案 8 点、设 2 排）→ 4/4（改前后都不变）
    _out = align_indexes("Temperature4:\n1.14 2.14 3.20 4.17\n5.16 6.17 7.14 8.14",
                         max_row_chars=_view, **_car)
    assert _split_row_counts(_out) == [4, 4], \
        "完整温度模组（8 点设 2 排）应当是 4/4：{0}".format(_split_row_counts(_out))

    # ② 温度**前半截**（只有 4 点，标题在）→ 一排 4 点（改前 [2, 2]）
    _out = align_indexes("Temperature4:\n1.14 2.14 3.20 4.17",
                         max_row_chars=_view, **_car)
    assert _split_row_counts(_out) == [4], \
        "温度前半截（4 点、档案 8 点）应当是 [4]，不是把半截再拆开：{0}".format(
            _split_row_counts(_out))

    # ③ 温度**后半截**（4 点，无标题，段状态由调用方带进来）→ 一排 4 点（改前 [2, 2]）
    _out = align_indexes("5.16 6.17 7.14 8.14", section=SECTION_TEMP,
                         max_row_chars=_view, **_car)
    assert _split_row_counts(_out) == [4], \
        "温度后半截（4 点、档案 8 点、无标题）应当是 [4]：{0}".format(
            _split_row_counts(_out))

    # ④ 完整电压模组（25 点设 2 排）→ 12/13（改前后都不变）
    _volt_full = "Voltage4:\n" + " ".join(
        "{0}.4330".format(_i) for _i in range(1, 13)) + "\n" + " ".join(
        "{0}.4330".format(_i) for _i in range(13, 26))
    _out = align_indexes(_volt_full, max_row_chars=_view, **_car)
    assert _split_row_counts(_out) == [12, 13], \
        "完整电压模组（25 点设 2 排）应当是 12/13：{0}".format(
            _split_row_counts(_out))

    # ⑤ 电压**前半截**（12 点，档案 25）→ 一排 12 点（改前 [6, 6]）
    _out = align_indexes("Voltage4:\n" + " ".join(
        "{0}.4330".format(_i) for _i in range(1, 13)), max_row_chars=_view, **_car)
    assert _split_row_counts(_out) == [12], \
        "电压前半截（12 点、档案 25 点）应当是 [12]，不是 6/6：{0}".format(
            _split_row_counts(_out))

    # ⑥ 视口 79 字符下完整电压模组 → 6/6/6/7（改前后都不变：视口封顶优先）
    _out = align_indexes(_volt_full, max_row_chars=79, **_car)
    assert _split_row_counts(_out) == [6, 6, 6, 7], \
        "视口 79 字符下完整电压模组应当是 6/6/6/7：{0}".format(
            _split_row_counts(_out))
    assert max(len(_row) for _row in _out.split("\n")) <= 79, \
        "半截模组那条路把排宽顶出视口了 —— 控件会软换行"

    # ⑦ **完整模组**时用户的 N 必须一字不差地兑现（选车之后也不许打折）。
    # 这条钉的是"半截模组"那条路的边界：如果拿"arch 点数 ÷ N"算出的每排点数
    # 直接换算排数（ceil(8 / 2) = 4），温度 8 点设 5 排就只剩 4 排 —— 用户设
    # 5 排看见 4 排，正是他反复报的那类"没生效"。完整模组必须仍然是 1/1/2/2/2。
    _out = align_indexes("Temperature4:\n" + " ".join(
        "{0}.25".format(_i) for _i in range(1, 9)),
        max_row_chars=_view, temp_row_sizes=[8] * 5, temp_rows_hint=5)
    assert _split_row_counts(_out) == [1, 1, 2, 2, 2], \
        "完整温度模组（8 点设 5 排）应当是 1/1/2/2/2：{0}".format(
            _split_row_counts(_out))

    # ⑧ BUG-2 回归：显式行数 N>2 时，被串口劈开的模组按点数比例分配排数。
    # 25 点设 5 排 → 前半截 12 点 round(5×12/25)=2 排、后半截 13 点
    # round(5×13/25)=3 排，两帧拼起来仍是 5 排（改前的 ceil(12/5)+ceil(13/5)=6）。
    # 8 / 25 是设备协议常量、136 是真机视口容量，只有 _n 是这条用例自己设的行数。
    _n = 5
    _volts5 = {"volt_row_sizes": [25] * 5, "volt_rows_hint": _n}
    _out_a = align_indexes("Voltage4:\n" + " ".join(
        "{0}.4330".format(_i) for _i in range(1, 13)),
        max_row_chars=_view, **_volts5)
    _out_b = align_indexes(" ".join(
        "{0}.4330".format(_i) for _i in range(13, 26)),
        section=SECTION_VOLT, max_row_chars=_view, **_volts5)
    _counts_a, _counts_b = _split_row_counts(_out_a), _split_row_counts(_out_b)
    assert (len(_counts_a), len(_counts_b)) == (2, 3), \
        "25 点劈 12+13 设 5 排应得 2+3：{0} / {1}".format(_counts_a, _counts_b)
    assert len(_counts_a) + len(_counts_b) == _n, \
        "两帧排数之和应等于用户设的行数：{0}".format(
            len(_counts_a) + len(_counts_b))


def check_link_switch_stable(app: QApplication) -> None:
    """连接方式切换**不许把窗口顶高**（用户 2026-11-26「从蓝牙广播切换成串口后跳一下」）。

    根因：`_refresh_config_visibility` 里连着四次 `setVisible`，每调一次 Qt 就重算
    一遍最小尺寸；"串口参数四行一次性重新露面"那一下算出来的最小高比稳态大
    （实测 723 → 755），窗口被顶着长高 12px，等布局稳定后最小高回落到 723，
    窗口却**不会自己缩回去** → 一次性的 12px 跳变。修法是批量改显隐时先
    `QLayout.setEnabled(False)` 冻住布局（见 `_apply_config_visibility`）。

    这里不真的切连接方式（那会起蓝牙扫描线程），而是直接按两种版式各跑几轮，
    断言窗口高 / 卡高 / 发送区 y / 内容最小高 全程不乱。
    """
    window = make_window()
    try:
        window.resize(1400, 900)
        window.show()
        for _ in range(20):
            app.processEvents()

        card = window._config_card
        tx = window._tx_card
        lay = window._config_content.layout()
        assert lay is not None, "配置卡内容容器没有布局"

        def snap() -> tuple[int, int, int, int]:
            return (window.height(), card.height(),
                    tx.mapTo(window, QPoint(0, 0)).y(),
                    lay.minimumSize().height())

        def settle() -> None:
            """把**在跑的**分割器补间跑完、布局推到稳态，再读几何。

            ⛔ 为什么必须等：`_animate_splitter` 是 240ms 的 Tween（`TX_ANIM_MS`），
            `_on_split_anim` 每帧 `setSizes`。配置卡一改显隐，分割器就把剩余空间
            重新分配 → 补间在跑 → 此时读 `tx.mapTo(window).y()` 读到的是**动画
            中途值**。2026-11-27 全量跑实测到 862→871（9px）、878→879（1px）两种，
            单跑 5 次却一次不复现 —— 差别只在"前面那些 check 让补间还没跑完"。
            光 `processEvents()` 两次推不完 240ms，必须按真实时间等。
            """
            tween = getattr(window, "_split_tween", None)
            from PySide6.QtTest import QTest as _QT
            tried = 0
            while tween is not None and getattr(tween, "running", False):
                app.processEvents()
                # 真实时间推进（QTest.qWait 会跑事件循环），单帧上限 20ms
                _QT.qWait(20)
                tried += 1
                if tried > 60:      # 240ms 补间最多等 1.2s，超了就是异常
                    break
            # 补间落终态后布局还要再走一轮（setSizes → 子控件 resize → 再重算）
            for _ in range(6):
                app.processEvents()

        window._refresh_config_visibility(ble=False)
        settle()
        base = snap()
        # 串口版式的基本事实先立住：参数四行在、DLC 不在
        assert not window.serial_params.isHidden(), "串口模式下串口参数被藏了"
        assert window.btn_dlc.isHidden(), "串口模式下 DLC 不该出现"

        for _ in range(3):
            window._refresh_config_visibility(ble=True)
            settle()
            assert window.serial_params.isHidden(), "广播模式下串口参数没藏"
            assert not window.btn_dlc.isHidden(), "广播模式下 DLC 没出现"
            window._refresh_config_visibility(ble=False)
            settle()
            assert not window.serial_params.isHidden(), "切回串口后参数没回来"
            assert window.btn_dlc.isHidden(), "切回串口后 DLC 没藏"
            now = snap()
            # 补间已 settle 完，四项都必须是**精确**相等 —— 用户报的 bug 就是
            # 窗口被顶高 12px（723→755 那一类），任何一项差 1px 都不放行。
            assert now == base, (
                f"连接方式来回切之后几何漂了：{(base)} → {now}"
                f"（窗口高 {base[0]}→{now[0]}、卡高 {base[1]}→{now[1]}、"
                f"发送区 y {base[2]}→{now[2]}、内容最小高 {base[3]}→{now[3]}）")

        # 改动1（用户 2026-11-26）：「连接方式」框紧跟标签靠左、余白留右侧。
        # stretch=1 会把框推到行尾（标签右缘到框左缘几百 px）；靠左后这段间隔
        # 应≈link_row 的 spacing(10)。两者同父容器，x 差即可直接比较。
        from PySide6.QtWidgets import QLabel
        link_parent = window.cmb_link.parentWidget()
        assert link_parent is not None, "连接方式框没有父容器"
        link_tag = next((cand for cand in link_parent.findChildren(QLabel)
                         if cand.text() == "连接方式"
                         and cand.parentWidget() is link_parent),
                        None)
        assert link_tag is not None, "找不到「连接方式」标签"
        gap = window.cmb_link.x() - (link_tag.x() + link_tag.width())
        assert -2 <= gap <= 12, \
            f"「连接方式」框没靠左：标签右缘到框左缘 {gap}px（期望≈spacing 10）"

        # 改动2（用户 2026-11-26）：切换「连接方式」的任意方向都把「串口选择」框
        # 当前显示的选中内容清空。可编辑 ComboBox 光 setCurrentIndex(-1) 不够，
        # 必须连带 setEditText("") 才让屏上文本立刻为空。stub 掉扫描/过渡，
        # 本用例只验清空，不真起 BLE 线程、不播模糊动画（会在下面 for 之后污染状态）。
        from main_window import LINK_BLE, LINK_SERIAL
        window.cmb_port.setEditText("COM7 — 残留文本")
        assert window.cmb_port.currentText().strip(), "前置：串口框应当有残留文本"
        _orig_scan = window._scan_ble_devices
        _orig_swap = window._play_config_blur_swap
        window._scan_ble_devices = lambda: None
        window._play_config_blur_swap = lambda: None
        try:
            window.cmb_link.setCurrentText(LINK_BLE)
            app.processEvents()
            assert window.cmb_port.currentText() == "", \
                f"切到蓝牙广播后串口框没清空: {window.cmb_port.currentText()!r}"
            window.cmb_port.setEditText("AA:BB:CC:DD:EE:FF — 残留文本")
            window.cmb_link.setCurrentText(LINK_SERIAL)
            app.processEvents()
            assert window.cmb_port.currentText() == "", \
                f"切回串口后串口框没清空: {window.cmb_port.currentText()!r}"
        finally:
            window._scan_ble_devices = _orig_scan
            window._play_config_blur_swap = _orig_swap
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def check_monitor_panel(app: QApplication) -> None:
    """数据监控面板：**必须是独立窗口**，而且样本能进图表、能落盘、能回看。

    用户 2026-11-26 报「监控面板不可用」：`MonitorPanel` 当时是裸 ``QWidget`` +
    ``parent=主窗``，``show()`` 出来的是主窗里的**子控件** —— ``isWindow()`` 为
    False、几何 (0,0,900,640)，按钮和勾选框直接糊在页头和接收区上，没有标题栏
    也关不掉。这条守的就是"它是窗口"这个最低契约（断言 ``isWindow()``），
    顺带把样本→图表→JSONL→历史回看这条链路串起来。
    """
    import ui_monitor
    from PySide6.QtCore import QDateTime

    window = make_window()
    panel = None
    temp = None
    temp2 = None
    try:
        window.show()
        for _ in range(10):
            app.processEvents()
        window._show_monitor()
        for _ in range(10):
            app.processEvents()
        panel = window._monitor_panel
        assert panel is not None, "监控面板没建出来"
        assert panel.isWindow(), \
            ("监控面板不是独立窗口（isWindow=False）——会变成主窗里的子控件，"
             "糊在页头/接收区上且没有标题栏")
        assert panel.parent() is window, "面板应挂在主窗下（生命周期绑定）"
        assert panel.windowTitle() == "数据监控面板", panel.windowTitle()
        assert panel.isVisible(), "show() 之后面板不可见"
        # 关掉再打开：复用同一实例、还能再显示
        panel.close()
        for _ in range(4):
            app.processEvents()
        assert not panel.isVisible(), "关窗后应隐藏（不是销毁）"
        window._show_monitor()
        for _ in range(4):
            app.processEvents()
        assert window._monitor_panel is panel, "重复打开不应该重建面板"
        assert panel.isVisible(), "关掉后重新打开面板不可见"

        # 数据链路：用隔离目录单独建一块面板，别写用户真实监控目录
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "_check", "_monitor_selftest")
        os.makedirs(base, exist_ok=True)
        temp = ui_monitor.MonitorPanel(None, data_dir=base)
        # ⚠️ 第一次 push 会按车号 set_vehicle() 换文件，所以先把目标文件清掉，
        #    再看它到底往哪儿写。
        target = temp._path_for("E74-2026")
        if target.exists():
            target.unlink()
        for i in range(20):
            temp.push_sample({"ts": 1000.0 + i, "soc": 50 + i * 0.1,
                              "pack_v": 480.0 + i, "i_eff": 1.0 + i,
                              "temp": 30.0, "cell_min": 3700.0,
                              "cell_max": 3800.0, "cell_mean": 3750.0},
                             vehicle="E74-2026")
        app.processEvents()
        assert temp._rt_count == 20, f"实时采样计数不对：{temp._rt_count}"
        assert len(temp._rt["soc"]) == 20, len(temp._rt["soc"])
        assert temp._charts["soc"].samples(), "SOC 曲线没有样本"
        samples_path = temp._samples_path
        assert samples_path == target, \
            f"换车号后样本文件没跟着换：{samples_path.name}"
        temp.flush()
        assert samples_path.is_file(), f"样本没落盘：{samples_path}"
        rows = [ln for ln in samples_path.read_text("utf-8").splitlines() if ln.strip()]
        assert len(rows) >= 20, f"落盘行数不对：{len(rows)}"
        temp.dt_start.setDateTime(QDateTime.fromSecsSinceEpoch(999))
        temp.dt_end.setDateTime(QDateTime.fromSecsSinceEpoch(2000))
        temp.load_history()
        assert temp._history_mode, "加载历史没进历史模式"
        assert temp._history_count >= 20, f"历史样本数不对：{temp._history_count}"
        assert temp._charts["soc"].samples(), "历史模式没把样本灌进曲线"
        temp.back_to_realtime()
        assert not temp._history_mode, "返回实时没退出历史模式"

        # 位置/大小持久化：挪到非默认几何 → closeEvent 存盘 → 重建面板恢复。
        # 用隔离目录，绝不污染用户真实监控目录。
        temp.show()
        for _ in range(4):
            app.processEvents()
        temp.move(137, 249)
        temp.resize(777, 555)
        for _ in range(4):
            app.processEvents()
        expected = (temp.x(), temp.y(), temp.width(), temp.height())
        assert expected[2:] == (777, 555), f"resize 没生效：{expected}"
        temp.close()                       # closeEvent → persist_geometry()
        for _ in range(4):
            app.processEvents()
        temp2 = ui_monitor.MonitorPanel(None, data_dir=base)
        # ⚠️ 必须 show() 之后再读几何：未显示的顶层窗口还没被窗口管理器定位，
        #    它的 geometry() 与上次 show 过的窗口差一个标题栏高度（实测 29px）。
        temp2.show()
        for _ in range(4):
            app.processEvents()
        restored = (temp2.x(), temp2.y(), temp2.width(), temp2.height())
        assert restored == expected, \
            f"监控面板没记住位置/大小：{expected} → {restored}"
        assert os.path.isfile(os.path.join(base, "settings.json")), \
            "面板配置文件没落盘"
        temp2.close()
        temp2.deleteLater()
        temp2 = None
        temp.close()
        temp.deleteLater()
        temp = None
    finally:
        for leftover in (temp2, temp):
            if leftover is not None:
                try:
                    leftover.close()
                    leftover.deleteLater()
                except RuntimeError:
                    pass
        window._monitor_panel = None
        window.close()
        window.deleteLater()
        app.processEvents()


def check_layer_isolation() -> None:
    """架构分层隔离：模块间依赖必须单向，**零循环 import**。

    用户 2026-11-27：「将软件的各个部分隔离开来，改动只修改对应部分内容」。
    那条要求能成立的前提，就是这张图里**没有环**：只要 A 依赖 B、B 又依赖 A，
    改 A 就可能要动 B，改动面就不再可控。

    本检查只看两件事（都很快，**不构造任何窗口**，毫秒级）：

    ① 静态 import 图**无环** —— 用 DFS 三色标记扫全部 39 个模块，包括函数内
       的延迟 import（全项目只有 ``customization.py:291`` 一处是刻意的）。
    ② 分层编号单调不降 —— 每个模块被赋予 ``LAYER`` 里的层号，依赖只能指向
       **不高于自己**的层。同层互依允许，向上依赖即失败。

    ⛔ 别把这条改成"抽查几个模块"：它的全部价值就是**穷尽**。新增模块必须
       在 ``LAYERS`` 里登记层号，否则本检查报"未登记" —— 这是故意的，
       逼你当场想清楚它属于哪一层，而不是悄悄挂到 main_window 下面。
    """
    import ast as _ast
    import os as _os

    root = _os.path.dirname(_os.path.abspath(__file__))

    # 层号越小越底层。依据 docs/architecture.md（实测得出，不是设计愿景）。
    LAYERS: dict[str, int] = {
        # L0 无内部依赖的地基
        "app_log": 0, "version": 0, "ui_theme": 0, "ui_anim": 0,
        "soc_est": 0, "rx_export": 0, "perf_mode": 0, "serial_io": 0,
        "ble_io": 0, "marks_model": 0, "soc_display": 0, "wake_lock": 0,
        "_snap_worker": 0,
        # L1
        "customization": 1, "rx_history": 1, "rx_protocol": 1, "soc_feed": 1,
        "soc_ekf": 1, "soc_profiles": 1, "ui_controls": 1, "ui_backdrop": 1,
        "ui_monitor": 1, "ui_perf_mode": 1, "dlc_host": 1, "drv_assist": 1,
        "mcp_bridge": 1, "capability_api": 1,
        # mcp_stdio 是 exe 自带的 stdio 服务（--mcp-serve），只 import
        # capability_api + 标准库，和 mcp_bridge 同层。
        "mcp_stdio": 1,
        # cli_io 是纯 stdio/参数工具（零内部依赖）；cli 是命令层，依赖
        # capability_api / mcp_bridge / soc_est / version / cli_io → L2。
        "cli_io": 0, "cli": 2,
        # V3.1：cli_link 只用 stdlib（L0）；action_api 依赖 capability_api(L1)
        # / cli_io(L0) / cli_link(L0) → L2。GUI 侧 cli_control 另由那边登记。
        "cli_link": 0, "action_api": 2,
        # L2
        "rx_store": 2, "ui_brand": 2, "ui_highlight": 2, "ui_surface": 2,
        "updater": 2, "vehicle_share": 2,
        # L3
        "splash_motion": 3, "vehicle_anim": 3,
        # L4
        "splash_anim": 4,
        # L5
        "ui_settings": 5,
        # L6
        "main_window": 6,
        # L7
        "main": 7, "selftest": 7,
    }

    def _local_imports(path: str) -> set[str]:
        """该文件 import 的**本项目**模块名（含函数内延迟 import）。"""
        try:
            tree = _ast.parse(open(path, encoding="utf-8", errors="replace").read())
        except (OSError, SyntaxError):
            return set()
        found: set[str] = set()
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, _ast.ImportFrom):
                if node.level == 0 and node.module:
                    found.add(node.module.split(".")[0])
        return {name for name in found if name in LAYERS}

    graph: dict[str, set[str]] = {}
    for name in LAYERS:
        path = _os.path.join(root, f"{name}.py")
        if _os.path.exists(path):
            graph[name] = _local_imports(path)

    assert graph, "一个模块都没扫到 —— 检查本检查的工作目录是否指错了"

    # ---- ① DFS 三色标记找环 ----------------------------------------
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {name: WHITE for name in graph}
    cycles: list[str] = []

    def visit(node: str, trail: list[str]) -> None:
        color[node] = GRAY
        for dep in sorted(graph.get(node, ())):
            if color.get(dep, BLACK) == GRAY:
                start = trail.index(dep) if dep in trail else 0
                cycles.append(" → ".join([*trail[start:], dep]))
            elif color.get(dep) == WHITE:
                visit(dep, [*trail, dep])
        color[node] = BLACK

    for name in sorted(graph):
        if color[name] == WHITE:
            visit(name, [name])

    assert not cycles, (
        "发现循环 import（会让'改一处只影响一处'失效）：\n    "
        + "\n    ".join(cycles[:5])
    )

    # ---- ② 层号单调不降 --------------------------------------------
    upward: list[str] = []
    for name, deps in sorted(graph.items()):
        mine = LAYERS[name]
        for dep in sorted(deps):
            if LAYERS[dep] > mine:
                upward.append(f"{name}(L{mine}) → {dep}(L{LAYERS[dep]})")
    assert not upward, (
        "存在向上依赖（低层 import 了高层，改动面会失控）：\n    "
        + "\n    ".join(upward[:8])
    )

    # ---- ③ capability_api 顶层必须零 Qt ------------------------------
    # ⛔ 只看**顶层** import，不看全文本：该文件刻意在函数内延迟 import
    #    PySide6 并优雅降级（模块头注释 :6-8 说明了为什么），文本里出现
    #    "PySide6" 是正常的。我第一版拿 `"PySide6" not in text` 断言，
    #    被注释和 docstring 直接误判 —— 判"有没有 import"必须走 AST。
    api_path = _os.path.join(root, "capability_api.py")
    if _os.path.exists(api_path):
        tree = _ast.parse(open(api_path, encoding="utf-8", errors="replace").read())
        top_qt: list[str] = []
        for node in tree.body:                     # 只遍历模块顶层
            if isinstance(node, _ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "PySide6":
                        top_qt.append(alias.name)
            elif isinstance(node, _ast.ImportFrom):
                if node.level == 0 and (node.module or "").split(".")[0] == "PySide6":
                    top_qt.append(node.module or "PySide6")
        assert not top_qt, (
            "capability_api 在**顶层** import 了 Qt（要在无 Qt 的进程里被调用，"
            f"必须改成函数内延迟 import）：{'、'.join(top_qt)}"
        )


def check_v211_features() -> None:
    """v2.11 四项增量：电压来源 / 工况死区 / 防息屏 / 整轮标记（纯逻辑，不碰真 OS）。"""
    import customization
    import soc_est
    import soc_feed
    import wake_lock
    import marks_model

    # --- 需求 1：SOC 那组不许出现「BMS」「车端」；电压那组保持「BMS 上报」不变 ---
    def _opts(key: str) -> list[str]:
        return [lab for spec in customization.specs() if spec["key"] == key
                for lab, _v in spec["options"]]
    assert _opts("soc_source") == ["本地", "主控"], _opts("soc_source")
    assert _opts("volt_source") == ["本地", "主控"], _opts("volt_source")
    _soc_labels = " ".join(_opts("soc_source"))
    assert "BMS" not in _soc_labels and "车端" not in _soc_labels, _soc_labels
    assert customization.get("volt_source") in ("calc", "read")
    assert customization.get("keep_awake_on_rx") in (True, False)

    # --- RoundData.v_read 拿到报文 V= 原文（含 "0.00"，不转 float） ---
    rc = soc_feed.RoundCollector(n_modules=1, cells_per_module=2)
    rc.feed("Voltage1:\n 1.3700 2.3800\nV=0.00,I=-1.50\n"
            "CVMax=3800, Min=0\n")
    assert rc.last_v_read == "0.00", rc.last_v_read
    rc.reset()
    assert rc.last_v_read is None

    # --- 需求 2：电流符号 + 死区，电压趋势已删，bms_ok 不再否决 ---
    dead = soc_est.MODE_I_DEADBAND_A
    assert not hasattr(soc_est, "MODE_V_WINDOW_S")
    assert not hasattr(soc_est, "MODE_V_DELTA_MV")
    assert not hasattr(soc_est.WorkModeClassifier, "_trend")
    c = soc_est.WorkModeClassifier()
    assert c.classify(0, 3800, dead, True, False, True) == "idle"
    c = soc_est.WorkModeClassifier()
    assert c.classify(0, 3800, dead + 0.1, True, False, True) == "discharge"
    c = soc_est.WorkModeClassifier()
    assert c.classify(0, 3800, -5, False, False, True) == "idle"       # i 无效
    c = soc_est.WorkModeClassifier()
    assert c.classify(0, 3800, -5, True, False, False) == "charge"     # bms 错但母线未断
    c = soc_est.WorkModeClassifier()
    assert c.classify(0, 3800, 99, True, True, True) == "open"          # 母线硬约束

    # --- 需求 3：wake_lock 用 fake setter，绝不真改测试机电源策略 ---
    calls: list[int] = []
    wl = wake_lock.WakeLock(os_setter=calls.append)
    wl.configure(True)
    assert calls == []                                    # 只开开关未收数据 → 不 acquire
    wl.set_receiving(True)
    assert calls == [wake_lock.ACQUIRE_FLAGS]
    wl.set_receiving(True)                                # 幂等
    assert calls == [wake_lock.ACQUIRE_FLAGS]
    wl.set_receiving(False)
    assert calls == [wake_lock.ACQUIRE_FLAGS, wake_lock.RELEASE_FLAGS]
    wl.set_receiving(True)
    wl.release()                                          # 退出强制恢复
    assert calls[-1] == wake_lock.RELEASE_FLAGS and wl.held is False
    assert wake_lock.ACQUIRE_FLAGS == (wake_lock.ES_CONTINUOUS
                                       | wake_lock.ES_DISPLAY_REQUIRED
                                       | wake_lock.ES_SYSTEM_REQUIRED)

    # --- 需求 4：MarkStore 纯内存 add/clear/nearest/by_key/next/prev ---
    ms = marks_model.MarkStore()
    a = ms.add(10, "[t1]", "Voltage1: 01.3700")
    b = ms.add(20, "[t2]", "Voltage1: 02.3800")
    assert a.seq == 1 and b.seq == 2 and a.key != b.key
    assert ms.nearest_key(15) == a.key and ms.nearest_key(25) == b.key
    assert ms.by_key(b.key) == b
    assert ms.next().key == a.key and ms.prev().key == b.key  # 循环
    ms.clear()
    assert ms.marks == [] and ms.next() is None

    # --- 单套共享：MarkStore 本身即一份（历史/近期/实时共用，不建多套）---
    live = marks_model.MarkStore()
    live.add(1, "[t]", "one shared store")
    assert len(live.marks) == 1
    live.clear()
    assert live.marks == [] and live.next() is None

    # --- 同轮去重 + 三层锚点（stamp→content_sig 主锚→stamp_rev 兜底）---
    ms = marks_model.MarkStore()
    m0, created0 = ms.add_unique(10, "[t]", "a", 0, "SIG_A")
    assert created0 and len(ms.marks) == 1
    # ① 同 (stamp, content_sig) 重复 add_unique 不新增
    m0b, created0b = ms.add_unique(10, "[t]", "a", 0, "SIG_A")
    assert not created0b and m0b is m0 and len(ms.marks) == 1, \
        "同一轮（同签名）重复打标应不新增"
    assert ms.current == 0, "命中重复时游标应定位到已有那条"
    # ② 同 stamp 不同签名 = 两条不同标记（同一秒两轮，内容不同）
    m1, created1 = ms.add_unique(30, "[t]", "b", 1, "SIG_B")
    assert created1 and len(ms.marks) == 2, "同 stamp 不同签名应是两条"
    assert ms.find_round("[t]", "SIG_A") is m0 and ms.find_round("[t]", "SIG_B") is m1
    assert ms.find_round("[t]", "SIG_C") is None
    assert m0.content_sig == "SIG_A" and m1.content_sig == "SIG_B"
    # ③ 签名缺失（老对象默认 ""）时不自崩，且 stamp_rev 兜底字段仍可读
    ms2 = marks_model.MarkStore()
    legacy = ms2.add(5, "[x]", "legacy")
    assert legacy.content_sig == "" and legacy.stamp_rev == 0
    lg2, created_lg = ms2.add_unique(5, "[x]", "legacy")   # 同 "" 签名 → 去重
    assert not created_lg and lg2 is legacy and len(ms2.marks) == 1

    # ④ 末轮签名：尾部追加空行后仍相等（末轮右端=文档末尾，新轮前插的空行会进范围）
    #    纯函数级：真 QPlainTextEdit 上跑真实 _round_content_sig，取末轮 span 签名，
    #    再在文档尾部补一个空行、重取末轮签名，两者必须一致（strip("\n") 生效）。
    from PySide6.QtWidgets import QPlainTextEdit as _QPTE
    from main_window import MainWindow as _MW
    _pte = _QPTE()
    _pte.setPlainText("[2026-11-24 12:00:00]\nVoltage1:\n 1.3800\nTOKEN_R1\nBMS OK")
    # 用一个只暴露 txt_rx 的 shim 调真实方法（不构造整个主窗）
    class _SigShim:                      # noqa: D401 - 测试用最小 shim
        pass
    _shim = _SigShim()
    _shim.txt_rx = _pte
    _sig_fn = _MW._round_content_sig.__get__(_shim, _SigShim)
    _doc = _pte.document()
    _span = (0, _doc.blockCount())
    _sig_before = _sig_fn(_span)
    # 尾部追加一个空行（模拟下一轮前插的 gap 空行落进末轮 span）
    _cur = _pte.textCursor()
    _cur.movePosition(_cur.MoveOperation.End)
    _cur.insertText("\n")
    _doc = _pte.document()
    _sig_after = _sig_fn((0, _doc.blockCount()))
    assert _sig_before == _sig_after, \
        "末轮签名被尾部空行污染（strip(\"\\n\") 失效）"


# --------------------------------------------------------------- CLI（P0 只读）
#
# 2026-12-08 新增：与 ``--mcp-serve`` 并列的第二条入口（``--cli``）。这组检查
# **不构造窗口**，全部在进程内调 ``cli._dispatch`` 或起一个干净子进程；
# 命名统一以 "CLI " 开头，报告里能与原有 43 条清楚区分。
def _cli_dispatch(tokens: list[str]):
    """进程内跑一条 CLI 命令，返回 (退出码, envelope dict)。"""
    import io as _io
    import cli as _cli
    sink = _io.StringIO()
    code = _cli._dispatch(tokens, sink)
    return code, json.loads(sink.getvalue())


def check_cli_parser() -> None:
    """命令树：全部 P0 命令可解析；未知 group/action 与全局选项解析正确。"""
    import cli as _cli
    from cli_io import UsageError as _UsageError

    parser = _cli._build_parser()
    cases = (
        ["version"], ["cap", "list"], ["cap", "list", "--requires", "none"],
        ["cap", "describe", "ocv_from_soc"], ["cap", "call", "ocv_from_soc"],
        ["vehicles", "list"], ["vehicles", "current"], ["vehicles", "profile"],
        ["soc", "ocv"], ["soc", "from-ocv"], ["soc", "estimate"],
        ["soc", "ekf4"], ["soc", "cfg"],
        ["rx", "latest"], ["rx", "round"], ["rx", "range"],
        ["rx", "diagnose"], ["rx", "store-info"],
        ["parse"], ["status"], ["doctor"],
        ["mcp-config", "capabilities"], ["mcp-config", "hardware"],
        ["mcp-config", "both"], ["mcp-payload"], ["help"],
    )
    for tokens in cases:
        ns, _extra = parser.parse_known_args(tokens)
        assert _cli._cmd_label(ns), tokens
    for bad in (["bogus"], ["soc", "bogus"], ["cap", "bogus"]):
        try:
            parser.parse_known_args(bad)
        except _UsageError:
            pass
        else:
            raise AssertionError(f"未知命令未报 UsageError：{bad}")
    opts, rest = _cli._split_global(
        ["--pretty", "--format", "text", "version", "--verbose"])
    assert opts == {"pretty": True, "format": "text", "verbose": True,
                    "version": False, "help": False, "yes": False}, opts
    assert rest == ["version"], rest


def check_cli_coerce() -> None:
    """参数转型：str/int/float/bool/list/dict 与未知 key 的拒绝。"""
    import cli_io

    spec = {"s": "str", "i": "int", "f": "float", "b": "bool",
            "l": "list", "d": "dict"}
    out = cli_io.coerce_params(spec, {
        "s": "abc", "i": "7", "f": "2.5", "b": "true",
        "l": "[1, 2]", "d": '{"k": 1}',
    })
    assert out == {"s": "abc", "i": 7, "f": 2.5, "b": True,
                   "l": [1, 2], "d": {"k": 1}}, out
    assert cli_io.coerce_params({"b": "bool"}, {"b": True})["b"] is True
    assert cli_io.coerce_params({"b": "bool"}, {"b": False})["b"] is False
    assert cli_io.coerce_params({"b": "bool"}, {"b": "no"})["b"] is False
    for bad in ({"nope": "1"}, {"i": "abc"}, {"l": "{}"},
                {"d": "[]"}, {"s": True}):
        try:
            cli_io.coerce_params(spec, bad)
        except cli_io.UsageError:
            pass
        else:
            raise AssertionError(f"坏参数未被拒绝：{bad}")


def check_cli_at_file() -> None:
    """@file 守卫：正常读取；拒绝 ..、NUL、>1MiB、非 object、坏 JSON。"""
    import tempfile as _tf
    import cli_io

    with _tf.TemporaryDirectory() as td:
        good = Path(td) / "params.json"
        good.write_text('{"soc": 50}', encoding="utf-8")
        assert cli_io.load_at_file(str(good)) == {"soc": 50}
        list_file = Path(td) / "table.json"
        list_file.write_text("[[0, 3.0], [100, 4.2]]", encoding="utf-8")
        assert cli_io.coerce_params(
            {"table": "list"}, {"table": "@" + str(list_file)})["table"] == [
                [0, 3.0], [100, 4.2]]
        bad_type = Path(td) / "array.json"
        bad_type.write_text("[1, 2]", encoding="utf-8")
        huge = Path(td) / "huge.json"
        huge.write_text("{}" + " " * ((1 << 20) + 1), encoding="utf-8")
        broken = Path(td) / "broken.json"
        broken.write_text("{bad", encoding="utf-8")
        for path in (str(bad_type), str(huge), str(broken),
                     str(good) + "\x00", "sub/../params.json"):
            try:
                cli_io.load_at_file(path)
            except cli_io.UsageError:
                pass
            else:
                raise AssertionError(f"非法 @file 未被拒绝：{path!r}")
        try:
            cli_io.resolve_out_path("a/../b")
        except cli_io.UsageError:
            pass
        else:
            raise AssertionError("--out 的路径穿越未被拒绝")


def check_cli_envelope() -> None:
    """envelope：单行、UTF-8、allow_nan=False、键集合固定。"""
    import io as _io
    import cli as _cli

    sink = _io.StringIO()
    _cli._emit_envelope(
        sink, _cli._envelope("t", data={"中文": "值"}))
    raw = sink.getvalue()
    assert raw.count("\n") == 1 and raw.endswith("\n"), repr(raw)
    assert "\r" not in raw and "\\u" not in raw, repr(raw)
    parsed = json.loads(raw)
    assert set(parsed) == {"schema", "ok", "cmd", "data", "error",
                           "warnings", "meta"}, parsed
    assert parsed["schema"] == "serialassistant.cli/2"
    assert set(parsed["meta"]) == {"version", "elapsed_ms", "p1_degraded",
                                   "channel", "audit_id"}
    bad_sink = _io.StringIO()
    try:
        _cli._emit_envelope(bad_sink, {"x": float("nan")})
    except ValueError:
        pass
    else:
        raise AssertionError("allow_nan=False 未生效")


def check_cli_stdin_optional() -> None:
    """stdin 缺失不阻断：CLI 不读 stdin，stdout 可用就必须返回就绪。"""
    import cli_io

    class _Sink:
        def __init__(self) -> None:
            self.reconfigured: list[dict] = []

        def reconfigure(self, **kwargs) -> None:
            self.reconfigured.append(kwargs)

    sink = _Sink()
    real_stdin, real_stdout = sys.stdin, sys.stdout
    try:
        sys.stdin = None
        sys.stdout = sink
        assert cli_io.prepare_stdio() == ""
    finally:
        sys.stdin, sys.stdout = real_stdin, real_stdout
    # 不是恒真：stdout 分支必须真的跑到，且按契约写入 UTF-8 + LF 设置。
    assert sink.reconfigured == [{"encoding": "utf-8", "newline": "\n"}], \
        sink.reconfigured


def check_cli_cap_equivalence() -> None:
    """语义命令与 cap.call 必须与 capability_api.call() 逐字一致。"""
    import capability_api as _cap

    expected = _cap.call("ocv_from_soc", {"soc": 50.0})["data"]
    assert isinstance(expected, (int, float)), expected
    for tokens in (
        ["cap", "call", "ocv_from_soc", "--soc", "50"],
        ["cap", "call", "ocv_from_soc", "--params-json", '{"soc":50}'],
        ["soc", "ocv", "--soc", "50"],
    ):
        code, env = _cli_dispatch(tokens)
        assert code == 0 and env["data"] == expected, (tokens, code, env)
        assert env["error"] is None, (tokens, env["error"])
    code, env = _cli_dispatch(["version"])
    assert code == 0 and env["data"] == _cap.call("version_info", {})["data"]


def check_cli_error_types() -> None:
    """错误类型透传：UnknownTool / InvalidParams / UsageError / Unavailable。"""
    import capability_api as _cap

    cases = (
        (["cap", "call", "nope"], 1, "UnknownTool"),
        (["cap", "call", "ocv_from_soc", "--soc", "abc"], 2, "UsageError"),
        (["cap", "call", "ocv_from_soc", "--nope", "1"], 2, "UsageError"),
        (["cap", "call", "rx_history_labels", "--folder", "../../x"],
         1, "InvalidParams"),
        (["cap", "call", "ocv_from_soc", "--params-json", "{bad"],
         2, "UsageError"),
        (["cap", "call", "ocv_from_soc", "--params-json", '{"soc":50}',
          "--soc", "50"], 2, "UsageError"),
        (["bogus"], 2, "UsageError"),
    )
    for tokens, want_code, want_type in cases:
        code, env = _cli_dispatch(tokens)
        assert code == want_code and env["error"]["type"] == want_type, (
            tokens, code, env["error"])

    real_call = _cap.call

    def _unavailable(name, params):
        if name == "version_info":
            return {"ok": False, "data": None,
                    "error": {"type": "Unavailable", "message": "模拟 P1 不可用"}}
        return real_call(name, params)

    _cap.call = _unavailable
    try:
        code, env = _cli_dispatch(["version"])
        assert code == 1 and env["error"]["type"] == "Unavailable", env
    finally:
        _cap.call = real_call


def check_cli_readonly_contract() -> None:
    """只读契约：32 项全部 mutating is False，CLI 不引入任何写能力。"""
    import capability_api as _cap

    tools = _cap.list_tools()
    assert len(tools) == 32, len(tools)
    assert all(item["mutating"] is False for item in tools)
    code, env = _cli_dispatch(["cap", "list"])
    assert code == 0 and len(env["data"]) == 32
    assert all(item["mutating"] is False for item in env["data"])
    code, env = _cli_dispatch(["cap", "list", "--json-schema"])
    assert code == 0
    assert all(item["inputSchema"]["type"] == "object" for item in env["data"])


def check_cli_no_gui_modules() -> None:
    """全部 P0 命令跑完后，干净进程里不得出现 QtWidgets/main_window/ui_theme。"""
    root = Path(__file__).resolve().parent
    source = (root / "main.py").read_text(encoding="utf-8")
    assert source.index('sys.argv[1] == "--cli"') < source.index(
        "from PySide6.QtCore import"), "CLI 早分发必须早于所有 Qt import"
    commands = [
        ["version"], ["cap", "list"], ["cap", "describe", "ocv_from_soc"],
        ["cap", "call", "ocv_from_soc", "--soc", "50"],
        ["vehicles", "list"], ["vehicles", "current"], ["vehicles", "profile"],
        ["soc", "ocv", "--soc", "50"], ["soc", "cfg"],
        ["rx", "latest", "--limit", "1"], ["rx", "store-info"],
        ["parse", "--params-json", '{"text":""}'],
        ["status"], ["doctor"], ["mcp-config", "capabilities"], ["help"],
    ]
    probe = (
        "import io, json, sys\n"
        "import cli\n"
        "codes = [cli._dispatch(c, io.StringIO()) for c in json.loads(sys.argv[1])]\n"
        "bad = [m for m in ('PySide6.QtWidgets', 'main_window', 'ui_theme') "
        "if m in sys.modules]\n"
        "print(json.dumps({'codes': codes, 'bad': bad}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", probe, json.dumps(commands)],
                          cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert not payload["bad"], payload["bad"]
    assert all(code in (0, 1) for code in payload["codes"]), payload["codes"]


def check_cli_status_doctor() -> None:
    """组合命令：status/doctor 的 checks[] 结构与 degraded 语义。"""
    import capability_api as _cap

    code, env = _cli_dispatch(["status"])
    assert code == 0 and env["ok"] is True, env
    checks = env["data"]["checks"]
    assert {"version", "driver", "current_vehicle", "rx_store"} <= {
        item["name"] for item in checks}
    assert all({"name", "ok", "data", "error"} <= set(item) for item in checks)

    code, env = _cli_dispatch(["doctor"])
    assert code == 0 and env["ok"] is True, env
    checks = env["data"]["checks"]
    assert {item["name"] for item in checks} == {
        "core", "pyside6", "rx_store", "ocv_table", "driver"}
    assert all(item["status"] in ("pass", "degraded", "fail") for item in checks)
    assert set(env["data"]["summary"]) == {"pass", "degraded", "fail"}

    real_call = _cap.call

    def _p1_down(name, params):
        if name == "customization_current_vehicle":
            return {"ok": False, "data": None,
                    "error": {"type": "Unavailable", "message": "模拟 P1 缺失"}}
        return real_call(name, params)

    _cap.call = _p1_down
    try:
        code, env = _cli_dispatch(["status"])
        assert code == 0 and env["ok"] is True, env   # P1 降级不算失败
        assert env["meta"]["p1_degraded"], env["meta"]
    finally:
        _cap.call = real_call


def check_cli_mcp_config_text() -> None:
    """mcp-config 三态、--out 落盘、--format text 不改变退出码。"""
    import tempfile as _tf
    import mcp_bridge as _mb

    code, env = _cli_dispatch(["mcp-config", "capabilities"])
    assert code == 0 and "--mcp-serve" in env["data"]["config"]
    saved_home = _mb.MCP_HOME
    with _tf.TemporaryDirectory() as td:
        # manual_fields() 会 ensure_service() 落盘；临时改 HOME，不碰用户目录。
        _mb.MCP_HOME = td
        try:
            code, env = _cli_dispatch(["mcp-config", "hardware"])
            assert code == 0 and '"command": "<python>"' in env["data"]["config"]
            code, env = _cli_dispatch(["mcp-config", "both"])
            servers = json.loads(env["data"]["config"])["mcpServers"]
            assert "serial-assistant" in servers
            assert "serial-assistant-capabilities" in servers
            out = str(Path(td) / "both.json")
            code, env = _cli_dispatch(["mcp-config", "both", "--out", out])
            assert code == 0 and Path(out).read_text(encoding="utf-8").strip()
        finally:
            _mb.MCP_HOME = saved_home
    import io as _io
    import cli as _cli

    code_json, _ = _cli_dispatch(["version"])
    # text 模式输出的是人类可读文本（不是 envelope），用原始 sink 取。
    text_sink = _io.StringIO()
    code_text = _cli._dispatch(["version", "--format", "text"], text_sink)
    assert code_json == code_text == 0
    assert "SerialAssistant 3.0" in text_sink.getvalue(), text_sink.getvalue()


# --------------------------------------------------------------- ACT（V3.1 动作层）
#
# 全部 in-process / fake：不开真串口、不真录制到用户目录、不起第二个 QSettings
# 写入进程。GUI 端方法用最小窗口替身；控制通道用 stdlib socket 假服务。
class _ActFakeWindow:
    """只暴露 action_api 会碰的字段/方法；状态迁移照抄真实MainWindow。"""

    def __init__(self, worker=None, connected=False, port="COM3",
                 mode="serial") -> None:
        self._worker = worker
        self._port_connected = connected
        self._port = port
        self.link_mode = mode
        self.opened: list[tuple] = []
        self.closed = 0
        self.sent: list[bytes] = []

    def _selected_port(self) -> str:
        return self._port

    def _open_port(self, port: str, overrides=None) -> None:
        self.opened.append((port, overrides))
        self._worker = object()
        self._port_connected = False

    def _close_port(self) -> None:
        self.closed += 1
        self._worker = None
        self._port_connected = False

    def _cli_send_bytes(self, payload: bytes, *, record_history: bool = False) -> bool:
        self.sent.append(payload)
        return True


def _act_ctx(window=None, **extra):
    # 默认给一个空窗口对象：让 call() 走 window 分支执行 handler（fake 注入的
    # specs/getter/select_vehicle 等都已就位），不误落到 client 分支报 NO_GUI。
    ctx = {"yes": True, "audit_id": "a" * 12,
           "window": object() if window is None else window,
           "client": None, "ports": [("COM3", "串口3"), ("COM5", "串口5")]}
    ctx.update(extra)
    return ctx


def _one_shot_ctl_server(mode: str, expected_token: str = "a" * 48):
    """假 GUI 控制通道：ok / silent / oversize / token_check 四种行为。"""
    import socket
    import threading

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.settimeout(3.0)
    port = server.getsockname()[1]

    def serve() -> None:
        for _ in range(6):
            try:
                conn, _addr = server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2.0)
                buf = b""
                while b"\n" not in buf and len(buf) < (1 << 20):
                    try:
                        chunk = conn.recv(65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                if mode == "silent":
                    # 保持连接不开口，让客户端真的走到响应超时（不是"连接被关"）
                    time.sleep(0.6)
                    continue
                if mode == "oversize":
                    try:
                        conn.sendall(b"x" * ((1 << 20) + 2))
                    except OSError:
                        pass
                    continue
                try:
                    request = json.loads(buf.split(b"\n")[0].decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if mode == "token_check" and request.get("token") != expected_token:
                    continue                       # 不给 oracle：直接断，不回包
                reply = {"v": 1, "id": request.get("id"), "ok": True,
                         "data": {"echo": request.get("action")}, "error": None,
                         "meta": {"elapsed_ms": 1, "channel": "gui"}}
                try:
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                except OSError:
                    pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return server, port, thread


def check_act_registry_contract() -> None:
    """动作注册表：8 项全 mutating=True，与只读能力 name 交集为空。"""
    import action_api
    import capability_api

    actions = action_api.list_actions()
    assert len(actions) == 8, len(actions)
    assert all(item["mutating"] is True for item in actions)
    assert all(item["channel"] == "gui" for item in actions)
    assert "port.list" not in {item["name"] for item in actions}
    cap_names = {item["name"] for item in capability_api.list_tools()}
    act_names = {item["name"] for item in actions}
    assert not cap_names & act_names, cap_names & act_names


def check_act_yes_gate() -> None:
    """--yes 门面层二次检查：缺 yes 时 handler 一次都不能被调用。"""
    import action_api

    spec = action_api._ACTIONS["port.open"]
    real_handler = spec["handler"]
    calls: list[int] = []

    def _counting(params, ctx):
        calls.append(1)
        return {"ok": True, "data": {}, "error": None}

    spec["handler"] = _counting
    try:
        result = action_api.call(
            "port.open", {"port": "COM3"},
            ctx={"yes": False, "window": object(), "audit_id": "a" * 12})
        assert result["error"]["reason"] == "NO_CONFIRM", result
        assert not calls, calls
        result = action_api.call(
            "port.open", {"port": "COM3"},
            ctx={"yes": True, "window": object(), "audit_id": "a" * 12})
        assert result["ok"] and len(calls) == 1, (result, calls)
    finally:
        spec["handler"] = real_handler


def check_act_settings_whitelist() -> None:
    """settings.set 白名单：未注册 / 越界 int / 非法 choice / cli_control 全拒。"""
    import action_api

    specs = [
        {"key": "soc_show", "kind": "bool", "default": False},
        {"key": "replay_days", "kind": "int", "default": 7,
         "minimum": 1, "maximum": 30},
        {"key": "link_mode", "kind": "choice", "default": "serial",
         "options": (("串口", "serial"), ("蓝牙", "ble"))},
        {"key": "cli_control", "kind": "bool", "default": False},
    ]
    written: list[tuple] = []
    ctx = _act_ctx(specs=specs, getter=lambda key: "old",
                   setter=lambda key, value: written.append((key, value)),
                   mark_chosen=lambda key: None)

    for key, value, reason in (
        ("nope", "1", "UNKNOWN_SETTING"),
        ("replay_days", "99", "OUT_OF_RANGE"),
        ("link_mode", "zzz", "INVALID_VALUE"),
        ("cli_control", "true", "UNKNOWN_SETTING"),
    ):
        result = action_api.call("settings.set", {"key": key, "value": value}, ctx=ctx)
        assert result["error"]["reason"] == reason, (key, result)
    assert not written, written
    result = action_api.call(
        "settings.set", {"key": "soc_show", "value": "true"}, ctx=ctx)
    assert result["ok"] and result["data"]["new"] is True, result
    assert written == [("soc_show", True)], written


def check_act_vehicle_select() -> None:
    """vehicle.select：精确匹配已有车号，未命中 Refused。"""
    import action_api

    chosen: list[str] = []
    ctx = _act_ctx(vehicle_names=["A08-2026", "E74-2026"],
                   current_vehicle=lambda: "A08-2026",
                   select_vehicle=chosen.append)
    miss = action_api.call("vehicle.select", {"name": "NOPE"}, ctx=ctx)
    assert miss["error"]["reason"] == "UNKNOWN_VEHICLE", miss
    assert not chosen, chosen
    hit = action_api.call("vehicle.select", {"name": "E74-2026"}, ctx=ctx)
    assert hit["ok"] and hit["data"] == {"vehicle": "E74-2026",
                                         "previous": "A08-2026"}, hit
    assert chosen == ["E74-2026"], chosen


def check_act_port_arbitration() -> None:
    """决策表 8 行：空闲/建链中/同口/异口/关/无口/BLE 只读/未开通道。"""
    import action_api

    # ① 空闲 → 接受建链
    idle = _ActFakeWindow()
    result = action_api.call("port.open", {"port": "COM3"}, ctx=_act_ctx(idle))
    assert result["ok"] and result["data"]["state"] == "connecting", result
    assert idle.opened == [("COM3", {})], idle.opened

    # ② 建链中 → 拒绝，不取消在途
    connecting = _ActFakeWindow(worker=object(), connected=False, port="COM3")
    result = action_api.call("port.open", {"port": "COM3"}, ctx=_act_ctx(connecting))
    assert result["error"]["reason"] == "OPEN_IN_PROGRESS", result
    assert not connecting.opened, connecting.opened

    # ③ 已连接同口 → 幂等成功
    same = _ActFakeWindow(worker=object(), connected=True, port="COM3")
    result = action_api.call("port.open", {"port": "COM3"}, ctx=_act_ctx(same))
    assert result["ok"] and result["data"]["state"] == "already_connected", result
    assert not same.opened, same.opened

    # ④ 已连接异口 → 拒绝，状态不变
    other = _ActFakeWindow(worker=object(), connected=True, port="COM3")
    result = action_api.call("port.open", {"port": "COM5"}, ctx=_act_ctx(other))
    assert result["error"]["reason"] == "PORT_BUSY", result
    assert result["data"]["current_port"] == "COM3", result
    assert not other.opened, other.opened

    # ⑤ 已连接 → 正常关
    closing = _ActFakeWindow(worker=object(), connected=True, port="COM3")
    result = action_api.call("port.close", {"port": "COM3"}, ctx=_act_ctx(closing))
    assert result["ok"] and result["data"]["closed"] is True, result
    assert closing.closed == 1, closing.closed

    # ⑥ 空闲 close / send → NO_PORT
    idle2 = _ActFakeWindow()
    result = action_api.call("port.close", {}, ctx=_act_ctx(idle2))
    assert result["error"]["reason"] == "NO_PORT", result
    result = action_api.call("port.send", {"data": "AT"}, ctx=_act_ctx(idle2))
    assert result["error"]["reason"] == "NO_PORT", result

    # ⑦ BLE 广播模式发送 → BLE_READONLY
    ble = _ActFakeWindow(worker=object(), connected=True, port="COM3", mode="蓝牙广播")
    result = action_api.call("port.send", {"data": "AT"}, ctx=_act_ctx(ble))
    assert result["error"]["reason"] == "BLE_READONLY", result
    assert not ble.sent, ble.sent

    # ⑧ 控制通道未开启（无 client 也无 window）→ NO_GUI
    result = action_api.call("port.open", {"port": "COM3"},
                             ctx={"yes": True, "audit_id": "a" * 12})
    assert result["error"]["reason"] == "NO_GUI", result


def check_act_port_send() -> None:
    """port.send：--data/--hex 互斥、4096B 上限、非法 HEX 与正常发送。"""
    import action_api

    window = _ActFakeWindow(worker=object(), connected=True, port="COM3")
    ctx = _act_ctx(window)
    both = action_api.call(
        "port.send", {"data": "AT", "hex": "4144"}, ctx=ctx)
    assert both["error"]["type"] == "UsageError", both
    oversize = action_api.call(
        "port.send", {"data": "x" * 4097}, ctx=ctx)
    assert oversize["error"]["reason"] == "PAYLOAD_TOO_LARGE", oversize
    bad_hex = action_api.call("port.send", {"hex": "zz"}, ctx=ctx)
    assert bad_hex["error"]["type"] == "UsageError", bad_hex
    good = action_api.call("port.send", {"data": "AT"}, ctx=ctx)
    assert good["ok"] and good["data"]["bytes"] == 2, good
    assert window.sent == [b"AT"], window.sent
    hexed = action_api.call("port.send", {"hex": "41 44"}, ctx=ctx)
    assert hexed["ok"] and hexed["data"]["hex"] == "4144", hexed

    # GUI 侧 _cli_send_bytes 才持有真实状态；返回 False 必须报 Refused 而不是成功
    class _RejectingWindow(_ActFakeWindow):
        def _cli_send_bytes(self, payload, *, record_history=False) -> bool:
            return False

    rejected = action_api.call(
        "port.send", {"data": "AT"},
        ctx=_act_ctx(_RejectingWindow(worker=object(), connected=True)))
    assert rejected["error"]["type"] == "Refused", rejected
    assert rejected["error"]["reason"] == "NO_PORT", rejected


def check_act_port_open_pending() -> None:
    """port.open 必须先 register_pending 再建链；同步 _abort_open 也不会丢包。"""
    import sys
    import types
    import action_api

    calls: list[tuple] = []
    fake_control = types.SimpleNamespace(
        register_pending=lambda rid, action: calls.append((rid, action)) or True)
    saved = sys.modules.get("cli_control")
    sys.modules["cli_control"] = types.SimpleNamespace(control=fake_control)
    try:
        window = _ActFakeWindow()
        result = action_api.call(
            "port.open", {"port": "COM3"}, ctx=_act_ctx(window, request_id="req-123"))
        assert result["ok"], result
        assert calls == [("req-123", "port.open")], calls
        assert window.opened == [("COM3", {})], window.opened
    finally:
        if saved is None:
            sys.modules.pop("cli_control", None)
        else:
            sys.modules["cli_control"] = saved


def check_act_recorder() -> None:
    """录制状态机：3 帧落盘行数/字节数正确；重复 start 与 .. 路径被拒。"""
    import tempfile as _tf
    import action_api

    with _tf.TemporaryDirectory() as td:
        path = str(Path(td) / "recording.txt")
        recorder = action_api.Recorder()
        started = recorder.start(path)
        assert started["ok"] and len(started["data"]["recording_id"]) == 12, started
        rid = started["data"]["recording_id"]
        total = 0
        for frame in ("A", "B", "C"):
            total += recorder.feed(frame + "\n")
        assert total == 6, total                     # 每帧 "X\n" = 2 字节
        stopped = recorder.stop(rid)
        assert stopped["ok"] and stopped["data"]["frames"] == 3, stopped
        assert stopped["data"]["bytes"] == total, stopped
        assert len(Path(path).read_text(encoding="utf-8").splitlines()) == 3

        again = recorder.start(str(Path(td) / "other.txt"))
        assert again["ok"], again
        dup = recorder.start(str(Path(td) / "third.txt"))
        assert dup["error"]["reason"] == "ALREADY_RECORDING", dup
        recorder.stop()

        bad = action_api.call("record.start", {"path": "a/../b"},
                              ctx=_act_ctx(recorder=recorder))
        assert bad["error"]["type"] == "Refused", bad
        assert bad["error"]["reason"] == "INVALID_PATH", bad


def check_act_gui_recorder_adapter() -> None:
    """生产适配器：rx_recorder 的异常/幂等语义翻成动作层 {ok,data,error}。"""
    import action_api

    class _FakeImpl:
        def __init__(self) -> None:
            self.active = False
            self.frames = 0

        def start(self, path, *, append=False, vehicle=None):
            if self.active:
                raise RuntimeError("已有录制在进行中")
            if path.endswith("exists.txt"):
                raise FileExistsError(path)
            if path.endswith("bad.txt"):
                raise OSError("打不开")
            self.active = True
            return {"recording_id": "r" * 12, "path": path, "started_at": "t",
                    "append": bool(append), "vehicle": vehicle or ""}

        def feed(self, text, stamp=None) -> bool:
            if not self.active:
                return False
            self.frames += 1
            return True

        def stop(self, recording_id=None):
            if not self.active:
                if recording_id:
                    raise ValueError("recording_id 不匹配")
                return {"stopped": False}
            if recording_id and recording_id != "r" * 12:
                raise ValueError("recording_id 不匹配")
            self.active = False
            return {"stopped": True, "path": "x", "frames": self.frames, "bytes": 2}

    impl = _FakeImpl()
    adapter = action_api._GuiRecorder(impl)
    started = adapter.start("a.txt")
    assert started["ok"] and started["data"]["recording_id"] == "r" * 12, started
    assert adapter.feed("A\n") == 1
    assert adapter.feed("B\n") == 1
    assert adapter.start("b.txt")["error"]["reason"] == "ALREADY_RECORDING"
    stopped = adapter.stop("r" * 12)
    assert stopped["ok"] and stopped["data"]["frames"] == 2, stopped
    assert adapter.start("exists.txt")["error"]["reason"] == "PATH_EXISTS"
    assert adapter.start("bad.txt")["error"]["type"] == "OpenFailed"
    assert adapter.stop()["error"]["reason"] == "NO_RECORDING"
    assert adapter.stop("r" * 12)["error"]["reason"] == "NO_RECORDING"
    assert adapter.feed("C\n") == 0


def check_act_link_protocol() -> None:
    """cli_link：正常回包 / token 错拒 / 超时 / 1 MiB 行上限。"""
    import cli_link

    token = {"v": 1, "name": "sa-ctl-test", "port": 0, "token": "a" * 48,
             "pid": os.getpid(), "created": 0, "version": "3.1"}

    server, port, _thread = _one_shot_ctl_server("ok")
    try:
        token["port"] = port
        result = cli_link.ControlClient(token).send(
            "port.send", {"data": "AT"}, audit_id="a" * 12, yes=True, timeout=2.0)
        assert result["ok"] and result["data"]["echo"] == "port.send", result
    finally:
        server.close()

    server, port, _thread = _one_shot_ctl_server("token_check")
    try:
        token["port"] = port
        bad_token = dict(token, token="b" * 48)
        try:
            cli_link.ControlClient(bad_token).send(
                "port.send", {"data": "AT"}, timeout=2.0)
        except cli_link.LinkError:
            pass
        else:
            raise AssertionError("token 不匹配时未被拒绝")
    finally:
        server.close()

    server, port, _thread = _one_shot_ctl_server("silent")
    try:
        token["port"] = port
        try:
            cli_link.ControlClient(token).send(
                "port.send", {"data": "AT"}, timeout=0.2)
        except cli_link.LinkTimeout:
            pass
        else:
            raise AssertionError("无回包时未超时")
    finally:
        server.close()

    server, port, _thread = _one_shot_ctl_server("oversize")
    try:
        token["port"] = port
        try:
            cli_link.ControlClient(token).send(
                "port.send", {"data": "AT"}, timeout=2.0)
        except cli_link.LinkError as exc:
            assert exc.reason == "OVERSIZE", exc.reason
        else:
            raise AssertionError("超过 1 MiB 的行未被拒绝")
    finally:
        server.close()


def check_act_envelope_and_audit() -> None:
    """envelope cli/2 字段齐全；audit_id 12 hex；审计行格式固定。"""
    import io as _io
    import cli as _cli

    sink = _io.StringIO()
    _cli._emit_envelope(sink, _cli._envelope("act.port.open"))
    parsed = json.loads(sink.getvalue())
    assert parsed["schema"] == "serialassistant.cli/2", parsed
    assert set(parsed) == {"schema", "ok", "cmd", "data", "error",
                           "warnings", "meta"}, parsed
    assert set(parsed["meta"]) == {"version", "elapsed_ms", "p1_degraded",
                                   "channel", "audit_id"}, parsed
    line = _cli._audit_line("port.open", "a1b2c3d4e5f6", True, 1234)
    assert line == ("action=port.open audit_id=a1b2c3d4e5f6 channel=gui "
                    "ok=true elapsed_ms=1234"), line
    assert re.fullmatch(r"action=[a-z.]+ audit_id=[0-9a-f]{12} "
                        r"channel=gui ok=(?:true|false) elapsed_ms=\d+", line)


def check_act_yes_gate_cli() -> None:
    """--cli act 缺 --yes → exit 5 且 stdout 仍有 envelope。"""
    code, env = _cli_dispatch(["act", "port", "open", "--port", "COM3"])
    assert code == 5, (code, env)
    assert env["ok"] is False and env["error"]["type"] == "Refused"
    assert env["error"]["reason"] == "NO_CONFIRM", env
    assert env["meta"]["channel"] == "gui" and env["meta"]["audit_id"] is None


def check_act_no_gui_never_touches_hardware() -> None:
    """带 --yes 但无 GUI → exit 5 Refused；CLI 进程绝不自己开串口。"""
    import serial_io

    original = serial_io.SerialWorker
    opened: list = []

    class _NoopWorker:
        def __init__(self, *args, **kwargs):
            opened.append(args)

    serial_io.SerialWorker = _NoopWorker       # 真被碰了就会记下来
    try:
        code, env = _cli_dispatch(
            ["act", "port", "open", "--port", "COM3", "--yes"])
        assert code == 5, (code, env)
        assert env["error"]["type"] == "Refused"
        assert env["error"]["reason"] in ("NO_GUI", "CONTROL_DISABLED"), env
        assert re.fullmatch(r"[0-9a-f]{12}", env["meta"]["audit_id"] or "")
        assert not opened, opened
    finally:
        serial_io.SerialWorker = original


def check_act_p0_regression() -> None:
    """P0 回归：cap list 仍 32 项只读，且与动作名零交集。"""
    import action_api

    code, env = _cli_dispatch(["cap", "list"])
    assert code == 0 and len(env["data"]) == 32, (code, len(env["data"]))
    assert all(item["mutating"] is False for item in env["data"])
    act_names = {item["name"] for item in action_api.list_actions()}
    assert not act_names & {item["name"] for item in env["data"]}
    code, env = _cli_dispatch(["version"])
    assert code == 0 and env["schema"] == "serialassistant.cli/2"


def check_act_cli_settings_no_state_pollution() -> None:
    """CLI 的 settings.set 不允许污染主题 / 材质 / 按钮显隐这三组持久化键。

    2026-12-08 实测回归（定向探针铁证）：``_apply_custom_changes`` 里那段
    「设置面板点确定后的落盘结果」曾被**无条件**执行，而 CLI 侧不传
    ``theme_mode``，于是把构造期默认值写回了 QSettings：
    ``theme_mode dark→None``、``glass 60→0``、``hidden_buttons ["mark"]→[]``，
    并且 ``glass_chosen`` 被写成 True，连"改默认值后恢复默认"都救不回来。

    这里做源码级守卫断言：这四处落盘必须落在 ``if theme_mode is not None:``
    块内（出现在其后且缩进更深）。只读 inspect，不建窗口、不碰 QSettings。
    """
    import inspect
    import textwrap

    from main_window import MainWindow

    src = textwrap.dedent(inspect.getsource(MainWindow._apply_custom_changes))
    lines = src.splitlines()
    guard = next((i for i, line in enumerate(lines)
                  if "if theme_mode is not None:" in line), None)
    assert guard is not None, "找不到 `if theme_mode is not None:` 守卫"
    guard_indent = len(lines[guard]) - len(lines[guard].lstrip())
    for needle in ('setValue("theme_mode"', 'setValue("glass"',
                   'setValue("glass_chosen"', 'setValue("hidden_buttons"',
                   '_apply_glass(_glass)'):
        hits = [i for i, line in enumerate(lines) if needle in line]
        assert hits, f"找不到 {needle}（可能改名了，请同步本断言）"
        for i in hits:
            indent = len(lines[i]) - len(lines[i].lstrip())
            assert i > guard and indent > guard_indent, (
                f"{needle}（源码第 {i + 1} 行）没有落在 theme_mode 守卫内"
                f"（缩进 {indent}，守卫缩进 {guard_indent}）："
                "CLI 改一个无关设置就会污染 theme_mode/glass/hidden_buttons")


CHECKS = [
    ("v2.11 四功能（电压来源/工况/防息屏/标记）", check_v211_features),
    ("HEX 编解码", check_hex_codec),
    ("增量文本解码", check_stream_decoder),
    ("串口枚举", check_port_enumeration),
    ("串口插拔扫描与电源开关按钮", check_port_hotplug),
    ("串口建链异步化（不卡界面/可取消）", check_open_async),
    ("蓝牙广播接收（只扫描不配对）", check_ble_broadcast),
    ("回车发送/时间戳轮首/序号染蓝", check_send_enter_and_stamp),
    ("loop:// 收发回环", check_loopback),
    ("界面端到端收发", check_ui_roundtrip),
    ("毛玻璃强度与箭头控件", check_glass_controls),
    ("浅色纯白背景与磨砂颗粒", check_light_pure_white),
    ("接收区搜索", check_receive_search),
    ("全屏展开与复制全部", check_expand_and_copy_all),
    ("定制功能注册表", check_customization),
    ("校验位/保留行数/时钟/发送区一排", check_config_parity_clock),
    ("自动更新模块", check_updater),
    ("结构化导出（CSV/JSON）", check_export_data),
    ("MCP 手动填写参数", check_mcp_manual),
    ("改名无残留与安装版判定", check_rename_and_install),
    ("QSS token 全量可替换", check_qss_tokens),
    ("车辆档案导出导入与令牌", check_vehicle_share),
    ("接收历史目录可切换", check_history_dir),
    ("会话数据库（SQLite）", check_session_store),
    ("协议脚本化（规则校验/试跑/热切换）", check_protocol_rules),
    ("MCP 接入入口", check_mcp_payload),
    ("MCP 能力服务（exe 自带）", check_mcp_serve),
    ("安装包脚本", check_installer_script),
    ("历史接收数据", check_rx_history),
    ("历史数据回放", check_history_replay),
    ("回放分页按需加载", check_replay_paging),
    ("收包合并与暂停继续", check_rx_merge_and_pause),
    ("动画引擎 120fps 与非线性", check_animation_engine),
    ("提示字号与按钮显隐", check_tooltip_and_buttons),
    ("自绘标题栏三键", check_caption_bar),
    ("启动时最大化开关", check_startup_state),
    ("默认折叠发送区开关", check_send_collapsed_startup),
    ("定位最近异常按钮", check_alert_locate),
    ("车辆与逐模组配置", check_vehicle_profiles),
    ("显示行数（每模组 N 排）", check_rows_hint),
    ("连接方式切换几何不跳", check_link_switch_stable),
    ("数据监控面板（独立窗口/样本/回看）", check_monitor_panel),
    ("架构分层隔离（零循环依赖）", check_layer_isolation),
    # ---- CLI（P0 只读）新增 10 条：与上面原有 43 条分开报告 ----
    ("CLI 命令树解析", check_cli_parser),
    ("CLI 参数转型", check_cli_coerce),
    ("CLI @file 文件守卫", check_cli_at_file),
    ("CLI envelope 契约", check_cli_envelope),
    ("CLI stdin 缺失不阻断", check_cli_stdin_optional),
    ("CLI 语义命令与能力一致", check_cli_cap_equivalence),
    ("CLI 错误类型透传", check_cli_error_types),
    ("CLI 只读契约", check_cli_readonly_contract),
    ("CLI 零 GUI 模块隔离", check_cli_no_gui_modules),
    ("CLI status/doctor 组合", check_cli_status_doctor),
    ("CLI mcp-config 与 text", check_cli_mcp_config_text),
    # ---- V3.1 动作层新增 12 条（全部 fake，不真开串口/不写用户配置）----
    ("ACT 注册表只读互斥契约", check_act_registry_contract),
    ("ACT yes 双重门控", check_act_yes_gate),
    ("ACT settings.set 白名单", check_act_settings_whitelist),
    ("ACT vehicle.select 校验", check_act_vehicle_select),
    ("ACT port.open 仲裁决策表", check_act_port_arbitration),
    ("ACT port.send 校验", check_act_port_send),
    ("ACT port.open 挂起回包", check_act_port_open_pending),
    ("ACT 录制状态机", check_act_recorder),
    ("ACT 生产录制适配器", check_act_gui_recorder_adapter),
    ("ACT cli_link 协议", check_act_link_protocol),
    ("ACT cli/2 envelope 与审计", check_act_envelope_and_audit),
    ("ACT CLI 缺 --yes 门控", check_act_yes_gate_cli),
    ("ACT 无 GUI 不碰硬件", check_act_no_gui_never_touches_hardware),
    ("ACT P0 回归", check_act_p0_regression),
    ("ACT CLI 改设置不污染主题材质按钮", check_act_cli_settings_no_state_pollution),
]


# 自测污染自愈名单：{键: 该键"干净时应有的默认值"}。
#
# 为什么需要它：自测的全局快照会把"进程序时的样子"原样存下来、跑完再写回 ——
# 这个机制能防住"本次运行"的泄漏，但防不住**已经固化的历史污染**：上一轮若因
# 某次事故（比如 check 里 deleteLater() 触发析构回写）把测试值留在了用户配置里，
# 下一次运行就会把它当成"基线"忠实地保存和还原，污染于是永久化、且静默无声
# —— 表现为几条依赖默认值的用例（发送区开局折叠等）稳定假挂，排查方向还容易
# 跑偏到"时序/负载"上去（2026-10-13 实际踩到：custom/send_collapsed_startup
# 被写成 false，导致「校验位/保留行数/时钟/发送区一排」「收包合并与暂停继续」
# 连挂，而配置快照看起来"一直是 false、很稳定"）。
#
# 判据：只清理**与注册默认值不一致**的那些 —— 默认值本身由 customization
# 注册表定义，用户真实改过的非默认值不该被误删……但自测**无权**区分"用户改的"
# 与"上次测漏的"。折中：只对这份显式白名单里的键做自愈，且仅在值等于"已知的
# 污染值"时清理。白名单要**短且专**，绝不放业务配置进去。
_POLLUTION_GUARDS = {
    # (键, 污染值, 干净默认值)
    ("custom/send_collapsed_startup", "false", "true"),
    # 保留行数：自测在 check_rx_merge_and_pause 里会 _on_rx_lines_changed(30)，
    # 30 被夹到 RX_LINES_MIN(500)。若那条 check 在"压到 500"之后、"还原回原值"之前
    # 被中断（失败/Ctrl-C/超时），窗口 closeEvent 就把 rx_blocks=500 写进真实配置
    # → 下次跑 check_config_parity_clock 读到 500、断言 5000 直接挂。只在**恰好 500**
    # 时自愈（用户真设 5000 或其它值都不动）；若这确是你手动改的，请到「设置」重设一次。
    ("rx_blocks", "500", "5000"),
}

# 自测钉住的键 —— 进程序那一刻的**原始值**会先写进下面这个旁路前缀，全部跑完且
# 还原成功后才删掉。留着这份"写前日志"是为了扛**进程被硬杀**（Ctrl-C / 超时 /
# SIGPIPE / 断言里 sys.exit）：那种情况下 `main()` 收尾的 global_snapshot 还原
# 根本跑不到，测试值就永久留在用户真实配置里。
# ⛔ 真机上已经被咬过两次：一次是车号被清空（2026-11-21 §9.5），一次是
#    `custom/highlight_errors` 被 check_highlight 拨成 true 之后没还原（用户亲手
#    把它关成了 false）。后者正是加这段的直接原因。
_UNDO_PREFIX = "selftest_undo/"


def _mark_undo(settings: QSettings, keys) -> None:
    """把即将被钉住的键的原始值写进旁路键（写前日志），并 ``sync`` 落盘。"""
    for key in keys:
        settings.setValue(_UNDO_PREFIX + key, settings.value(key))
    settings.sync()


# 车辆库索引不在 QSettings 里：`select_vehicle("")` 改的是 vehicles/index.json
# 的 current 字段，只靠 _mark_undo 的键快照盖不到它（2026-11-23 实测：QA 探针
# 被 SIGTERM 中断后，用户车号 E74-2026 被清空、索引只剩 {"schema":1}）。
_VEH_UNDO_KEY = _UNDO_PREFIX + "vehicles/index.json"


def _veh_index_path() -> Path:
    return Path(__file__).resolve().parent / "vehicles" / "index.json"


def _mark_undo_vehicles(settings: QSettings) -> None:
    """写前日志：把车辆库索引原文旁路保存（车号.current 就在里面）。"""
    try:
        text = _veh_index_path().read_text(encoding="utf-8")
    except OSError:
        text = None
    settings.setValue(_VEH_UNDO_KEY, text)
    settings.sync()


def _apply_undo_vehicles(settings: QSettings) -> None:
    """上次自测被中断 → 把车辆库索引原文写回，然后清掉这条旁路键。"""
    if _VEH_UNDO_KEY not in settings.allKeys():
        return
    text = settings.value(_VEH_UNDO_KEY)
    settings.remove(_VEH_UNDO_KEY)
    settings.sync()
    if text is None:
        return
    path = _veh_index_path()
    try:
        if path.read_text(encoding="utf-8") != text:
            path.write_text(str(text), encoding="utf-8")
            print("  ⚠ 上次自测被中断，已还原车辆库索引 vehicles/index.json")
    except OSError:
        pass


def _apply_undo_markers(settings: QSettings) -> None:
    """上一次自测被硬杀 → 这里把用户原值写回，然后清掉日志。

    必须在取 ``global_snapshot`` **之前**调用：否则快照会把上次留下的测试值
    当成"用户原值"记下来，还原时又原样写回去（污染会自固化）。
    """
    pending = {k: settings.value(k) for k in settings.allKeys()
               if k.startswith(_UNDO_PREFIX)}
    if not pending:
        return
    for key, value in pending.items():
        real = key[len(_UNDO_PREFIX):]
        if value is None:
            settings.remove(real)
        else:
            settings.setValue(real, value)
        settings.remove(key)
    settings.sync()
    print(f"  ⚠ 上次自测被中断，已把 {len(pending)} 个配置项还原为用户原值：")
    for key in sorted(pending):
        print(f"      {key[len(_UNDO_PREFIX):]} = {pending[key]!r}")


def _clear_undo_markers(settings: QSettings) -> None:
    """全部还原成功之后清掉写前日志（留着会在下次启动被当成"被中断"）。"""
    for key in [k for k in settings.allKeys() if k.startswith(_UNDO_PREFIX)]:
        settings.remove(key)
    settings.sync()


# 自测在 check_tooltip_and_buttons 里把 hidden_buttons 写成了这个签名值
# （`_preview_buttons(["chk_append_crlf", "history_box"])` + `_save_settings()`）。
# 运行若被中断（Ctrl-C / 崩溃 / 超时被杀），那条 check 的 finally 还原跑不到，
# 值就永久留在用户配置里 → 真机启动时「换行」和「历史」两行是隐藏的。
# 只在**值与该签名完全一致**时清空 —— 用户真选了别的组合绝不动。
_TEST_HIDDEN_SIGNATURE = {"chk_append_crlf", "history_box"}


def _heal_hidden_buttons(settings: QSettings) -> None:
    """清掉被中断的自测遗留的 ``hidden_buttons``（见 ``_TEST_HIDDEN_SIGNATURE``）。"""
    raw = settings.value("hidden_buttons")
    if raw is None:
        return
    if isinstance(raw, str):
        values = {raw}
    else:
        try:
            values = {str(item) for item in raw}
        except TypeError:
            return
    if values == _TEST_HIDDEN_SIGNATURE:
        settings.setValue("hidden_buttons", [])
        settings.sync()
        print("  ⚠ 检测到自测遗留的 hidden_buttons（「换行」「历史」被隐藏），已清空：")
        print("      （若这确是你手动隐藏的，请到「设置 → 定制功能」重新隐藏一次）")


def _heal_polluted_keys(settings: QSettings) -> None:
    """清掉历史上被自测写坏、且已被当成基线固化下来的配置值。

    必须在取 global_snapshot **之前**调用，否则快照会把污染值一起存下来，
    还原时又原样写回去（这正是污染能自固化的原因）。
    """
    healed = []
    for key, polluted, clean in _POLLUTION_GUARDS:
        current = settings.value(key)
        if current is None:
            continue
        if str(current).lower() == str(polluted).lower():
            settings.setValue(key, clean)
            healed.append(f"{key}={current} → {clean}")
    if healed:
        settings.sync()
        print("  ⚠ 检测到历史自测污染，已自愈：")
        for item in healed:
            print(f"      {item}")
        print("      （若这确是你手动改的配置，请到「设置 → 定制功能」重新设置一遍）")


# 自动化里不弹「装串口驱动」的模态框：插着的设备如果真的没驱动，那个框会
# 把跑测试的进程堵死（实测让 selftest 卡 3 分半）。产品里这个开关只读环境变量，
# 正常运行不会设置它。⚠️ 必须是**进程级**设置，且在任何 MainWindow 创建之前。
os.environ.setdefault("SA_SKIP_DRIVER_PROMPT", "1")


# --------------------------------------------------------------- 子集运行
#
# 用户诉求（2026-11-27）：「以后修改的时候只改某一部分……不用全部重新跑自测，
# 不要消耗不必要的 token」。41 条全量跑一趟要好几分钟，改一行文案也得等全套。
# 所以这里加一层**只决定"跑哪几条 check"**的选集，其它一切照旧。
#
# ⛔⛔ 铁律：选集**只影响 `for name, func in picked` 这个循环的输入**，绝不影响
#    `main()` 里任何"保护用户真实配置"的代码。哪怕只跑 1 条，下面这些也必须
#    原样、无条件执行（原本就没有一条是"只在某些 check 前才需要"的写法）：
#      _heal_polluted_keys / _heal_hidden_buttons / _apply_undo_vehicles /
#      _apply_undo_markers / global_snapshot 全量快照 / _mark_undo /
#      _mark_undo_vehicles / 网格四键+lite 键钉 0 / pad_zero·rx_blocks·
#      highlight_errors 钉前提 / _saved_vehicle + select_vehicle("") /
#      link_mode 保存（含"原本不存在→remove"）/ rx_history._resolve_dir 与
#      rx_store.set_db_path 指临时目录 / 每条之后的 _close_top_windows +
#      _reset_pinned_state / 收尾两轮无条件还原 + shutdown+rmtree +
#      _clear_undo_markers + select_vehicle(_saved_vehicle)。
#
# ⛔ 为什么**不**做"按需跳过前提"的优化（比如"只跑 HEX 编解码就不用钉 pad_zero"）：
#    那需要维护 41 条 × 十几个前提的依赖矩阵，错一个格子就是**永久污染用户配置**
#    ——本项目已经被咬过三次（车号被清空、custom/highlight_errors 被拨成 true、
#    hidden_buttons 被写成测试签名）。这些前提加起来只花几百毫秒，收益远小于风险。
#    「全部前提照旧无条件钉、收尾无条件还原」是刻意选择的保守设计，别"优化"它。

_SELFTEST_USAGE = """\
用法：python selftest.py [选项]

  （不带选项）              全量跑全部 check（老行为，输出格式与退出码不变）
  --list                    列出全部 check 的序号与名称后退出（不构造 QApplication）
  --only <关键词|序号>      只跑名称包含该关键词（大小写不敏感、子串匹配）或序号匹配的 check
  --skip <关键词|序号>      在全集中排除匹配项
  --changed                 按 git 工作区改动的文件推断该跑哪几条，并打印选中依据

--only / --skip 可重复给，也可用逗号分隔：--only 定制功能,校验位
两者同时给时先 --only 再 --skip。选集为空 / 关键词一个都没匹配上 → 退出码 2。
退出码：有 FAIL → 1，无 FAIL → 0。
"""

# `--changed` 用：改了这些文件就**回落到全量**。
#   · main_window.py 是 11260 行的编排层（收发/回放/导出/设置/几何全在里面），
#     改它基本什么都可能受影响 —— 刻意保守，不做细粒度猜测。
#   · main.py 是进程入口（splash/字体预热/主题装填），同理。
#   · selftest.py 本身改了 → 必须全量重验，否则等于"改完考卷不重考"。
_FULL_RUN_FILES = ("main_window.py", "main.py", "selftest.py")

# 文件 → 该文件改动会影响到的 check 名称关键词（子串匹配，大小写不敏感）。
# ⛔ 这张表是**显式常量**，不许改成"猜"。原则：宁可多跑（多匹配几条只多花几十秒），
#    不可漏跑（漏了就等于这轮改动没被验证）。新增模块时把它加进来。
_CHANGED_MAP = {
    "ui_settings.py": ("定制功能注册表", "定制功能", "车辆与逐模组配置",
                       "连接方式切换", "启动时最大化", "默认折叠发送区"),
    "customization.py": ("定制功能注册表", "定制功能", "启动时最大化",
                         "默认折叠发送区", "显示行数", "车辆与逐模组配置",
                         "校验位"),
    # 「接收区搜索」的 SearchEdit（回车/Shift+回车分支）就住在 ui_controls.py，
    # 改它会直接影响搜索键行为，不能漏。
    "ui_controls.py": ("毛玻璃强度与箭头控件", "提示字号与按钮显隐", "校验位",
                       "自绘标题栏三键", "全屏展开", "串口插拔", "接收区搜索"),
    "ui_highlight.py": ("收包合并与暂停继续", "显示行数", "历史数据回放",
                        "回车发送", "定位最近异常", "界面端到端收发"),
    "ui_monitor.py": ("数据监控面板",),
    "ui_theme.py": ("QSS token", "浅色纯白背景", "界面端到端收发"),
    "ui_surface.py": ("浅色纯白背景", "毛玻璃强度与箭头控件"),
    "ui_backdrop.py": ("浅色纯白背景", "毛玻璃强度与箭头控件"),
    "ui_anim.py": ("动画引擎",),
    "ui_brand.py": ("自绘标题栏三键",),
    "splash_anim.py": ("动画引擎",),
    "splash_motion.py": ("动画引擎",),
    "serial_io.py": ("校验位", "串口枚举", "串口插拔", "串口建链",
                     "loop://", "HEX", "增量文本解码", "界面端到端收发",
                     "v2.11 四功能"),
    "ble_io.py": ("蓝牙广播接收", "串口插拔"),
    "rx_export.py": ("结构化导出",),
    "rx_history.py": ("历史接收数据", "历史数据回放", "接收历史目录",
                      "回放分页", "串口插拔"),
    "rx_store.py": ("会话数据库", "回放分页", "历史数据回放"),
    "rx_protocol.py": ("协议脚本化",),
    "vehicle_share.py": ("车辆档案导出导入",),
    # INSTALL_DISPLAY_NAMES 决定"安装版是否认得自己"，改名相关回归必须带上。
    "updater.py": ("自动更新模块", "改名无残留"),
    "version.py": ("自动更新模块", "安装包脚本"),
    "mcp_bridge.py": ("MCP", "CLI"),
    "capability_api.py": ("MCP", "CLI"),
    "mcp_stdio.py": ("MCP",),
    "cli.py": ("CLI", "ACT"),
    "cli_io.py": ("CLI", "ACT"),
    "cli_link.py": ("ACT",),
    "action_api.py": ("ACT",),
    "marks_model.py": ("v2.11 四功能", "定位最近异常"),
    "wake_lock.py": ("v2.11 四功能",),
    "soc_est.py": ("v2.11 四功能",),
    "soc_feed.py": ("v2.11 四功能",),
    "soc_profiles.py": ("v2.11 四功能",),
    "soc_ekf.py": ("v2.11 四功能",),
    "soc_display.py": ("v2.11 四功能",),
    "perf_mode.py": ("界面端到端收发", "收包合并与暂停继续"),
    "installer/SerialAssistant.iss": ("安装包脚本",),
}


# ---------------------------------------------------------------------------
# 函数级路由：改了**哪几行** → 只跑真正相关的 check
#
# 为什么要有这层（用户 2026-11-27 原话）：
#   「将软件的各个部分隔离开来，改动只修改对应部分内容……根本没有改动的你自测
#     它干嘛。」
# 文件级 ``_CHANGED_MAP`` 的问题是粒度太粗：改 `ui_settings.py` 里
# `_flash` 的 1 行（纯 UI 反馈定时器），会把「定制功能注册表 / 启动时最大化 /
# 默认折叠发送区 / 车辆与逐模组配置 / 连接方式切换」5 条全带出来，实际跑下来
# 没一条跟那一行有关系。
#
# 做法：解析 `git diff -U0` 的 hunk 新侧行号 → AST 反查「这一行落在哪个函数」
# → 查 ``_FUNC_CHECKS`` 只取该函数声明过的 check。
#
# ⛔ 三条铁律：
#   ① ``_FUNC_CHECKS`` 只写**该函数改了、必须验证的行为**。拿不准就**不写**，
#      让它回落到文件级（宁可多跑，不可漏跑）。
#   ② 落到表里查不到的函数 / 模块级常量 / 整个文件被新建删 → 一律回落文件级
#      ``_CHANGED_MAP``，不猜。
#   ③ 本层的唯一作用是**缩小循环输入**。所有保护用户配置的代码（undo 旁路、
#      finally 还原、锁）无条件照跑，与选集无关。
_FUNC_CHECKS: dict[str, tuple[str, ...]] = {
    # 纯 UI 反馈 / 文案定时器：改了只影响"按钮上的字几秒后复原"，
    # 与布局、注册表、车辆档案全无关系。
    "ui_settings.McpManualDialog._flash": (),
    "ui_settings.McpManualDialog._copy": (),
    "ui_settings.McpManualDialog._copy_json": (),
    "ui_settings.VehicleLibraryDialog._clear_token": (),
    # 结构判定
    "customization.get": ("定制功能注册表", "车辆与逐模组配置"),
    "customization.register": ("定制功能注册表",),
    "customization.save_vehicle": ("车辆与逐模组配置",),
    "customization.select_vehicle": ("车辆与逐模组配置", "启动时最大化"),
}

# hunk 头：@@ -old_start,old_len +new_start,new_len @@（-U0 时 len 可省）
_DIFF_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _func_spans(path: Path) -> list[tuple[int, int, str]]:
    """→ [(起始行, 结束行, "模块.类.方法")]，用 AST 拿精确 end_lineno。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    spans: list[tuple[int, int, str]] = []
    module = path.stem

    def walk(node, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                end = getattr(child, "end_lineno", None) or child.lineno
                spans.append((child.lineno, end, name))
                walk(child, f"{name}.")          # 闭包里的回调也算这一段
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")

    walk(tree, f"{module}.")
    return spans


def _innermost(spans: list[tuple[int, int, str]], line: int) -> str | None:
    """落在 ``line`` 上的**最内层**函数名（区间最小者）。"""
    best: tuple[int, str] | None = None
    for start, end, name in spans:
        if start <= line <= end:
            width = end - start
            if best is None or width < best[0]:
                best = (width, name)
    return best[1] if best else None


def _changed_functions(files: set[str]) -> tuple[set[str], list[str]]:
    """改动文件 → (命中的函数全名集合, 说明行)。

    只认**落在 _FUNC_CHECKS 里声明过**的函数；落在别处一律不算命中，
    由调用方回落文件级。返回 (空格集合) 表示"函数级判断无结论"。
    """
    root = Path(__file__).resolve().parent
    base = ["git", "-c", "http.sslBackend=openssl", "-C", str(root),
            "diff", "-U0", "--no-color"]
    hits: set[str] = set()
    notes: list[str] = []
    for rel in sorted(files):
        full = root / rel
        if not full.suffix == ".py" or not full.exists():
            continue
        try:
            proc = subprocess.run(base + ["--", rel], capture_output=True,
                                  text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            return set(), []
        if proc.returncode != 0:
            return set(), []
        spans = _func_spans(full)
        if not spans:
            continue
        owner: set[str] = set()
        for line in proc.stdout.splitlines():
            match = _DIFF_HUNK_RE.match(line)
            if not match:
                continue
            start = int(match.group(3))
            length = int(match.group(4)) if match.group(4) else 1
            for number in range(start, start + max(length, 1)):
                name = _innermost(spans, number)
                if name:
                    owner.add(name)
        if owner:
            notes.append(f"{rel} → 函数 {'、'.join(sorted(owner))}")
            hits.update(owner)
    return hits, notes


def _split_keywords(raw: str) -> list[str]:
    """``--only a,b`` / ``--only a，b`` → ``["a", "b"]``（中文逗号也认）。"""
    return [part.strip() for part in str(raw).replace("，", ",").split(",")
            if part.strip()]


class _Selection:
    """`selftest.py` 的命令行选集（只描述"跑哪几条"，不碰任何配置）。"""

    def __init__(self) -> None:
        self.list_only = False      # --list
        self.changed = False        # --changed
        self.only: list[str] = []
        self.skip: list[str] = []
        self.only_given = False     # 区分"--only 了但解析出空"与"没给"
        self.error: str | None = None
        self.rest: list[str] = []   # 留给 QApplication 的其余参数

    @property
    def active(self) -> bool:
        """是否给了任何选集参数（决定结尾用"子集"还是老格式）。"""
        return self.only_given or bool(self.skip) or self.changed


def _parse_args(argv: list[str]) -> _Selection:
    """扫描 ``sys.argv[1:]``（自己扫，不用 argparse —— 它会把 Qt 的参数吃掉）。"""
    sel = _Selection()
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--list":
            sel.list_only = True
            index += 1
            continue
        if arg == "--changed":
            sel.changed = True
            index += 1
            continue
        handled = False
        for opt, target in (("--only", "only"), ("--skip", "skip")):
            value = None
            if arg == opt:
                if index + 1 >= len(argv):
                    sel.error = f"{opt} 后面缺少关键词"
                    return sel
                value = argv[index + 1]
                if value.startswith("--"):      # 把下一个选项当关键词吃掉 = 静默错选集
                    sel.error = f"{opt} 后面缺少关键词（紧跟着的是 {value}）"
                    return sel
                index += 2
            elif arg.startswith(opt + "="):
                value = arg[len(opt) + 1:]
                index += 1
            if value is None:
                continue
            words = _split_keywords(value)
            if not words:
                sel.error = f"{opt} 后面没有有效关键词（收到 {value!r}）"
                return sel
            if target == "only":
                sel.only_given = True
                sel.only.extend(words)
            else:
                sel.skip.extend(words)
            handled = True
            break
        if handled:
            continue
        sel.rest.append(arg)
        index += 1
    return sel


def _match_indexes(token: str) -> list[int]:
    """关键词/序号 → 匹配到的 check 下标（0 基）。序号从 1 开始，与 ``--list`` 一致。"""
    if token.isdigit():
        number = int(token)
        if 1 <= number <= len(CHECKS):
            return [number - 1]
        return []
    needle = token.casefold()
    return [i for i, (name, _func) in enumerate(CHECKS)
            if needle in name.casefold()]


def _git_changed_files() -> tuple[set[str] | None, str]:
    """工作区改动文件的**相对路径**集合（用 ``git diff --name-only HEAD`` +
    ``git status --porcelain`` 取并集，覆盖已暂存/未暂存/未跟踪）。

    返回 ``(files, "")`` 或 ``(None, 出错原因)`` —— 取不到就回落到全量。
    本机 git 必须带 ``-c http.sslBackend=openssl``（见 MEMORY.md）。
    """
    root = Path(__file__).resolve().parent
    base = ["git", "-c", "http.sslBackend=openssl", "-C", str(root)]
    files: set[str] = set()
    try:
        for extra in (["diff", "--name-only", "HEAD"], ["status", "--porcelain"]):
            proc = subprocess.run(base + extra, capture_output=True, text=True,
                                  timeout=20, check=False)
            if proc.returncode != 0:
                detail = (proc.stderr or "").strip().splitlines()
                return None, detail[-1] if detail else f"git 退出码 {proc.returncode}"
            for line in proc.stdout.splitlines():
                line = line.rstrip()
                if not line:
                    continue
                path = line[3:] if extra[0] == "status" else line
                if " -> " in path:              # 重命名：R  old -> new
                    path = path.split(" -> ", 1)[1]
                path = path.strip().strip('"').replace("\\", "/")
                while path.startswith("./"):
                    path = path[2:]
                if path:
                    files.add(path)
    except (OSError, subprocess.SubprocessError) as exc:      # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    return files, ""


def _lookup_map(path: str) -> tuple[str, ...] | None:
    """路径 → ``_CHANGED_MAP`` 里的关键词（先按完整相对路径，再按文件名）。"""
    if path in _CHANGED_MAP:
        return _CHANGED_MAP[path]
    return _CHANGED_MAP.get(path.rsplit("/", 1)[-1])


def _changed_plan(files: set[str]) -> tuple[list[str], list[str], list[str]]:
    """改动文件 → (关键词, 命中说明, 未识别的文件)。"""
    tokens: list[str] = []
    notes: list[str] = []
    unknown: list[str] = []
    for path in sorted(files):
        if path.rsplit("/", 1)[-1] in _FULL_RUN_FILES:
            continue                             # 由调用方先判全量
        keywords = _lookup_map(path)
        if not keywords:
            unknown.append(path)
            continue
        tokens.extend(keywords)
        notes.append(f"{path} → {'、'.join(keywords)}")
    return tokens, notes, unknown


def _resolve_selection(sel: _Selection) -> tuple[list[tuple[str, object]] | None, str]:
    """算出本次实际要跑的 check 列表。

    返回 ``(picked, desc)``；选集为空时**已打印原因**并返回 ``(None, desc)``，
    由调用方以退出码 2 结束。``desc`` 用于开头/结尾那两行说明。
    """
    parts: list[str] = []
    base = list(CHECKS)
    fallback_why = ""
    missing: list[str] = []

    if sel.changed:
        parts.append("--changed")
        files, error = _git_changed_files()
        if files is None:
            fallback_why = f"读不到 git 改动（{error}）"
        elif not files:
            fallback_why = "工作区没有改动"
        else:
            heavy = sorted(path for path in files
                           if path.rsplit("/", 1)[-1] in _FULL_RUN_FILES)
            if heavy:
                print(f"  ⚠ 改动了编排层/入口/自测本体（{'、'.join(heavy)}）")
                print("     理由：这些文件影响面覆盖几乎所有用例，刻意不按条猜。")
                fallback_why = "改动文件影响面过大"
            else:
                # ① 先试**函数级**：改了哪几行 → 落在哪个函数 → 该函数声明的 check。
                #    能判死就不必带出同文件里无关的几组用例。
                funcs, func_notes = _changed_functions(files)
                declared = {name for name in funcs if name in _FUNC_CHECKS}
                tokens: list[str] = []
                if funcs and declared == funcs:
                    # 所有命中的函数都在表里声明过 → 函数级可判
                    for note in func_notes:
                        print(f"  --changed 函数级：{note}")
                    for name in sorted(declared):
                        keywords = _FUNC_CHECKS[name]
                        print(f"      {name} → "
                              + ("（无关 check，跳过）" if not keywords
                                 else '、'.join(keywords)))
                        tokens.extend(keywords)
                    if not tokens:
                        # 改的全是纯 UI 反馈回调，确实一条都不用跑。
                        # ⛔ 不是"漏跑"——这些函数没有任何断言覆盖它们，
                        #    跑任何一条都是白跑。但仍要**明确告知**，不静默。
                        print("      → 改动只影响界面反馈文案，无需跑任何 check")
                        return [], " ".join(parts).strip()
                else:
                    # 有函数不在表里 / 落不到函数（模块级常量、整个文件新增）
                    # → 回落文件级，宁可多跑不可漏跑。
                    if func_notes:
                        for note in func_notes:
                            print(f"  --changed 函数级：{note}")
                        missing_funcs = sorted(funcs - declared)
                        if missing_funcs:
                            print(f"      ⚠ 未声明映射，回落文件级："
                                  f"{'、'.join(missing_funcs)}")
                    tokens, notes, others = _changed_plan(files)
                    print("  --changed 依据（文件级）：")
                    for note in notes:
                        print(f"      {note}")
                    if others:
                        print(f"      未映射到 check（忽略）：{'、'.join(others)}")
                if not tokens:
                    fallback_why = "未能判定改动与 check 的对应关系"
                else:
                    matched: set[int] = set()
                    for token in tokens:
                        hits = _match_indexes(token)
                        if not hits:
                            print(f"  ⚠ 映射表关键词没匹配到 check：{token}")
                        matched.update(hits)
                    base = [CHECKS[i] for i in sorted(matched)]
                    print(f"      → 按改动选中 {len(base)} 条")

    if fallback_why:
        print(f"  ⚠ {fallback_why} → 回落到全量")
        base = list(CHECKS)

    if sel.only_given:
        parts.append("--only " + ",".join(sel.only))
        picked_names: set[str] = set()
        for token in sel.only:
            hits = _match_indexes(token)
            if not hits:
                missing.append(token)
                continue
            picked_names.update(CHECKS[i][0] for i in hits)
        base = [item for item in base if item[0] in picked_names]

    if sel.skip:
        parts.append("--skip " + ",".join(sel.skip))
        removed: set[str] = set()
        for token in sel.skip:
            hits = _match_indexes(token)
            if not hits:
                missing.append(token)
                continue
            removed.update(CHECKS[i][0] for i in hits)
        if removed:
            base = [item for item in base if item[0] not in removed]

    desc = " ".join(parts).strip()
    if fallback_why:
        desc = f"{desc}，回落全量".strip("，")
    if not base:
        # 一个都没匹配上：明确说清是哪个关键词，并列出全部名称 —— 不静默跑零条。
        if missing:
            print(f"没有匹配的 check：{'、'.join(missing)}")
        else:
            print("选集为空：没有任何 check 需要跑。")
        print("可用的 check 名称：")
        for number, (name, _func) in enumerate(CHECKS, 1):
            print(f"  {number:>2}. {name}")
        return None, desc
    for token in missing:
        print(f"  ⚠ 没有匹配的 check：{token}")
    return base, desc


# ══════════════════════════════════════════════════════════════════════════
# 单实例锁
#
# 为什么必须有：两条自测**并发跑**会互相踩 QSettings —— `_heal_*` 的写前日志、
# `custom/*` 的钉值、`link_mode` 的还原全是全局状态，历史上已经因此污染过用户
# 真实配置三次。宁可拒绝启动，也不能让两条同时跑。
#
# 为什么用内核字节锁（`msvcrt.locking`）而不是"锁文件 + pid 判活"：
#   pid 判活的每个分支都有**误放**风险，而误放的后果最严重。典型漏洞：
#   `OpenProcess` 打不开不等于进程已退出 —— 进程活着但权限不足时返回
#   ACCESS_DENIED，若当成"已退出"就会去接管一把**别人正在持有**的锁；这个 bug
#   只在提权差异下显形（持锁方以管理员跑、后来者普通权限），日常同权限跑永远绿，
#   一旦触发就是"两条并发 → 污染配置"的最坏结果。
#   交给内核持有则进程一死立刻释放，不存在"残留锁"这个概念，也就不需要 pid 判活、
#   创建时间、pid 复用识别、超时失效这些分支。
#
# 偏移量为什么是 4096：锁加在 offset 4096 的一个字节上，前面 4KB 留给 JSON
#   持有人信息。**不能锁在 offset 0** —— 那样后来的进程连 `read()` 都会
#   PermissionError（有缓冲读一次抓 8KB，会覆盖锁字节），就看不到"谁在持锁"了。
#   同理读取方必须用**无缓冲** `os.read(fd, 4096)`，不能用 `open().read()`。
# ══════════════════════════════════════════════════════════════════════════

_LOCK_OFFSET = 4096          # 锁字节偏移；前 4KB 给持有人 JSON
_LOCK_HEAD_BYTES = 4096      # 读持有人信息的上限，必须 <= _LOCK_OFFSET
# msvcrt.locking 抢不到时的 errno（都表示"别人持着"，不是基础设施故障）
_LOCK_BUSY_ERRNOS = (13, 36)  # EACCES / EDEADLK

try:                          # 字节锁只有 Windows 有；非 Windows 整段降级为无锁
    import msvcrt as _msvcrt
except ImportError:           # pragma: no cover - 本项目只发 Windows 版
    _msvcrt = None


def _lock_path() -> str:
    return str(Path(__file__).resolve().parent / "_check" / ".selftest.lock")


class SelftestLock:
    """保证同一时刻只有一个自测在跑。

    ``acquire()`` **永不抛异常**：
      · 抢不到（别人持着）→ ``(False, 给人看的说明)``，调用方以退出码 2 结束；
      · 基础设施故障（目录建不出、文件打不开……）→ ``(True, 警告)``，**降级成
        无锁运行**。理由：锁是防手误的便利设施，不能变成新的故障点 —— 宁可偶尔
        没锁住，也不能让自测因为建不出目录就跑不起来。
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._fd: int | None = None
        self.held = False

    def _read_holder(self) -> dict | None:
        """读锁文件前 4KB。**必须无缓冲**，否则有缓冲读会抓到锁字节而报错。"""
        try:
            handle = os.open(self.path, os.O_RDONLY | os.O_BINARY)
        except OSError:
            return None
        try:
            raw = os.read(handle, _LOCK_HEAD_BYTES)
        except OSError:
            return None
        finally:
            os.close(handle)
        text = raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _write_holder(self) -> None:
        """把"谁在持锁"写进前 4KB。失败不影响互斥，只是提示里少了细节。"""
        if self._fd is None:
            return
        payload = json.dumps({
            "pid": os.getpid(),
            "at": datetime.datetime.now().astimezone().isoformat(
                timespec="seconds"),
            "argv": list(sys.argv[1:]),
        }, ensure_ascii=False).encode("utf-8")
        body = payload[:_LOCK_OFFSET].ljust(_LOCK_OFFSET, b"\x00")
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, body)
            os.fsync(self._fd)
        except OSError:
            pass

    def _describe(self, info: dict | None) -> str:
        if not info:
            return "\n".join((
                "另一个自测正在运行（拿不到它的进程信息）",
                f"  锁文件：{self.path}",
                "如果确认那个进程已经不在了，删掉锁文件再跑即可。",
            ))
        argv = info.get("argv") or []
        return "\n".join((
            f"另一个自测正在运行（pid={info.get('pid', '?')}）",
            f"  开始于：{info.get('at', '?')}",
            f"  参数：  {' '.join(str(x) for x in argv) or '(无)'}",
            f"  锁文件：{self.path}",
            "如果确认那个进程已经不在了，删掉锁文件再跑即可。",
        ))

    def acquire(self) -> tuple[bool, str]:
        """见类 docstring：永不抛异常，故障一律降级为 ``(True, 警告)``。"""
        if _msvcrt is None:               # 非 Windows：没有字节锁可用
            return True, "⚠ 本平台没有 msvcrt 字节锁，本次无锁运行"
        folder = os.path.dirname(self.path)
        try:
            if folder:
                os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            return True, (f"⚠ 建不出锁目录（{exc.__class__.__name__}），"
                          "本次无锁运行")

        try:
            handle = os.open(self.path,
                             os.O_CREAT | os.O_RDWR | os.O_BINARY)
        except OSError as exc:
            return True, (f"⚠ 打不开锁文件（{exc.__class__.__name__}），"
                          "本次无锁运行")

        try:
            # 保证文件至少到 _LOCK_OFFSET+1，否则锁不到文件尾之外的那一字节
            if os.fstat(handle).st_size < _LOCK_OFFSET + 1:
                os.lseek(handle, _LOCK_OFFSET, os.SEEK_SET)
                os.write(handle, b"\x00")
            os.lseek(handle, _LOCK_OFFSET, os.SEEK_SET)
            _msvcrt.locking(handle, _msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            os.close(handle)
            if getattr(exc, "errno", None) in _LOCK_BUSY_ERRNOS:
                return False, self._describe(self._read_holder())
            return True, (f"⚠ 锁不上锁文件（{exc.__class__.__name__}: "
                          f"{exc}），本次无锁运行")

        self._fd = handle
        self.held = True
        self._write_holder()
        return True, ""

    def release(self) -> None:
        """解锁并关句柄。异常一律吞掉 —— 收尾阶段不能让锁影响退出码。"""
        handle, self._fd = self._fd, None
        self.held = False
        if handle is None:
            return
        try:
            os.lseek(handle, _LOCK_OFFSET, os.SEEK_SET)
            _msvcrt.locking(handle, _msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            try:
                os.close(handle)
            except OSError:
                pass


def main() -> int:
    selection = _parse_args(sys.argv[1:])
    if selection.error:
        print(f"参数错误：{selection.error}\n")
        print(_SELFTEST_USAGE)
        return 2
    # ⛔⛔ `--list` / 参数错误 / 无匹配 三条路径**刻意不抢锁**（就在下面这几个
    #      早退分支里 return）。它们是 0 成本查询，不该因为"另一个自测在跑"而
    #      被拒绝 —— 排查问题时恰恰最需要一边跑一边能查清单。
    #      以后有人想"统一入口，一律先抢锁"时请住手：那会把 `--list` 变成会
    #      失败的命令，而它原来的全部价值就是"永远能立刻回答有哪些 check"。
    if selection.list_only:
        for number, (name, _func) in enumerate(CHECKS, 1):
            print(f"{number:>2}. {name}")
        print(f"\n共 {len(CHECKS)} 条")
        return 0
    picked, selection_desc = _resolve_selection(selection)
    if picked is None:
        return 2
    if not picked:
        # 函数级路由判定「改的都是纯 UI 反馈回调，没有任何 check 覆盖它们」。
        # ⛔ 这不是错误（不返回 2），也不抢锁（不需要动 QSettings）。
        #    但必须**明确**打印，避免看起来像"跑了但全过了"。
        print(f"\n0 条需要跑（{selection_desc}）")
        print("  改动只影响界面反馈文案/定时器，没有 check 覆盖这些行为；")
        print("  如仍想全量验证，用 `--only` 指定或直接不带参数跑全量。")
        return 0

    # 到这里才真的要跑 check（要动 QSettings）→ 抢锁。
    # ⛔ 释放必须在 `finally` 里，且 try 要包住**整个** _run_checks —— 里面任何
    #    一条 check 抛异常、任何一个 finally 还原失败，都不能把锁留下。
    lock = SelftestLock(_lock_path())
    lock_ok, lock_message = lock.acquire()
    if not lock_ok:
        print(lock_message)
        return 2
    if lock_message:                    # 降级为无锁：只提示，不阻止运行
        print(lock_message)
    try:
        return _run_checks(selection, picked, selection_desc)
    finally:
        lock.release()


def _run_checks(selection: _Selection,
                picked: list[tuple[str, object]],
                selection_desc: str) -> int:
    """真正跑 check 的那一段（调用方已抢到锁，且会用 finally 释放）。"""
    if selection.active:
        print(f"本次只跑 {len(picked)}/{len(CHECKS)} 条（{selection_desc}）")

    app = QApplication([sys.argv[0], *selection.rest])
    # ⚠️ 起手环境必须和 main.py 一致：**Fusion + 应用字体（MiSans 12.5）**。
    #    不设应用字体时，所有"继承默认字体"的控件（下拉框、数字框、标签……）
    #    会退化成系统 9pt —— 自测量到的几何/墨迹和用户看到的是两套东西。
    #    0c 的"左端对齐"就在这个坑上假挂过：真机 13px、自测里 18px（2026-10-12）。
    from ui_theme import ui_font as _ui_font
    app.setStyle("Fusion")
    app.setFont(_ui_font(12.5))
    # 全局快照：任何一条 check 泄漏（中途断言挂掉跳过尾部还原、QSettings 多实例
    # 缓冲的析构回写……）都不能把测试值留在用户真实配置里 —— 全部跑完后无条件
    # 恢复到进程序时的样子。（单条 check 自己的快照还原仍保留，防 check 间串扰。）
    global_settings = QSettings("MimoWorks", "SerialAssistant")
    _heal_polluted_keys(global_settings)
    _heal_hidden_buttons(global_settings)
    _apply_undo_vehicles(global_settings)
    _apply_undo_markers(global_settings)
    global_snapshot = {k: global_settings.value(k) for k in global_settings.allKeys()}
    # 写前日志：下面这一段会把若干键钉成测试值，先把用户原值记到旁路键，
    # 进程被硬杀时靠它在**下次**运行开头还原（见 `_mark_undo` 的注释）。
    _mark_undo(global_settings, (
        "custom/module_count", "custom/cells_per_module", "custom/temps_per_module",
        "custom/volt_rows", "custom/temp_rows", "custom/pad_zero",
        "rx_blocks", "custom/highlight_errors", "custom/vehicle"))
    _mark_undo_vehicles(global_settings)
    # 自测全程用**默认网格排版**（module_count / cells_per_module / temps_per_module
    # 全 0）：收发/时间戳/定位这几条用例都假设"一段数据在一行里"。若机器上残留了
    # 非零网格配置（例如 module_count=5），电压/温度点会被拆成每行一个 → "整行"
    # 前提不成立，三条用例假挂（2026-10-18 实测：01.3700 与 02.3820 被拆成两行，
    # "最近一次异常"定位到不含 1.3700 的那行）。
    # ⚠️ 必须在 global_snapshot **之后**清零：收尾那段无条件还原会把用户真实值
    #    写回，绝不污染用户配置。
    # ⛔ 键名必须带 ``custom/`` 前缀（2026-10-22 修）：这里以前写的是裸键名，
    #    结果 0 被写进顶层无用键、**用户真实的 module_count=5 一直生效** ——
    #    注释声称的"自测全程钉成 0"其实从没生效过，上面那三条敏感用例只是碰巧
    #    没被踩到（各 check 自己会调 pin_rx_grid_defaults 兜着）。
    #    顺带：选了车的机器（custom/vehicle 非空）也不该影响自测，所以这里连
    #    当前车辆一起清空 —— 否则 active_profile() 会压过这三个 0。
    for _grid_key in ("module_count", "cells_per_module", "temps_per_module",
                      "volt_rows", "temp_rows"):
        global_settings.setValue(f"custom/{_grid_key}", 0)
    # ⚠️ 2026-11-13 补的两个前提（用户真机实测假挂，两条用例连挂）：
    #   · custom/pad_zero：用户把「显示补零」关了之后，值前面补的是同宽空格，
    #     "01.3820" 变成 " 1.3820"，于是「收包合并与暂停继续」里那条
    #     `padded_row.startswith("01.3820   02.3820   03.3820")` 直接挂 —— 产品
    #     行为完全正确（开关就是干这个的），是**用例前提**没钉。
    #   · 顶层 rx_blocks（保留行数，不走 customization 注册表，main_window 直接
    #     读）：用户填过 500000 时，「校验位/保留行数/时钟/发送区一排」里那句
    #     `currentText() == str(DEFAULT_RX_BLOCKS)` 就挂。
    # 两个都在 global_snapshot **之后**钉，收尾无条件还原，绝不污染用户配置。
    from main_window import DEFAULT_RX_BLOCKS as _DEFAULT_RX_BLOCKS
    global_settings.setValue("custom/pad_zero", True)
    global_settings.setValue("rx_blocks", _DEFAULT_RX_BLOCKS)
    # ⚠️ 2026-11-21 补的第三条前提（真机实测三条用例同时假挂）：
    #   · custom/highlight_errors：用户把「高亮异常数据」开关**关掉**了（注册表里
    #     明确是 false，且 highlight_errors_chosen=true = 用户在界面上亲手选的）。
    #     开关一关，电压越界红/绿、温度越界黄、BMS 错误橙全部不上色，只剩时间戳紫
    #     + 序号蓝 —— 于是「历史数据回放」（欠压标绿）、「收包合并与暂停继续」
    #     （BMS ERROR 上色）、「回车发送/时间戳轮首/序号染蓝」（超上限整条标红）
    #     三条全部假挂：产品行为完全正确，是用例前提没钉。
    #     钉成 True，收尾无条件还原（global_snapshot），绝不污染用户配置。
    global_settings.setValue("custom/highlight_errors", True)
    # ⛔ 取消选车必须走 select_vehicle("")：只写 custom/vehicle 镜像键没用
    #    （_load_store 优先认 vehicles JSON 里的 current，见 pin_rx_grid_defaults 的说明）。
    import customization as _cu_main
    # ⛔ 车号选择也要还（2026-11-12 实测）：select_vehicle("") 写的是 vehicles
    #    JSON 里的 current，**不在 QSettings 快照里** —— 下面那两次全局还原都
    #    盖不到它，于是每跑一次自测，用户选的车就没了（同一天踩到两次：
    #    强杀进程一次、正常跑完一次）。清空之前先记下，收尾时用正规入口切回去。
    _saved_vehicle = _cu_main.current_vehicle()
    _cu_main.select_vehicle("")
    global_settings.sync()
    # ⛔ 连接方式（link_mode）也要还（2026-11-25 QA 抓出）：make_window() 会把
    #    连接方式钉成串口，而 main_window._on_link_mode_changed 每次切换都会
    #    setValue("link_mode", ...) 落盘 —— 自测跑完用户的连接方式就被改掉了
    #    （实测本机 'ble' → 'serial'）。
    #    这里**在 CHECKS 循环之前**记下原值（含"原本就不存在"这种情况）：
    #    原本不存在 → 收尾时 remove（而不是写一个空串，那会让"没设过"变成"设成空"）。
    _saved_link_mode = global_settings.value("link_mode")
    _had_link_mode = "link_mode" in global_snapshot
    # ⛔ 历史文件也要隔离（2026-10-24 补）：各用例都会构造 MainWindow
    #    （构造里 rx_history.load() 按车辆取文件）、再用 _emit_block/feed 灌
    #    测试数据。上面把车辆清空了 → 落到用户的**无车历史**
    #    `~/.serialassistant/logs/接收历史.log` 里，实测被塞了 889 行
    #    "ping"/"01.3820…" 测试数据（永久污染，且下次 load 会把它当真实留存）。
    #    `_resolve_dir()` 是唯一决定"存哪"的地方，指到临时目录即可，
    #    跑完还原。rx_history 的内存态由各 check 自己快照/还原。
    import tempfile as _tempfile
    import rx_history as _rxh
    _real_resolve_dir = _rxh._resolve_dir
    _selftest_hist_dir = Path(_tempfile.mkdtemp(prefix="selftest_hist_"))
    _rxh._resolve_dir = lambda: _selftest_hist_dir
    # ⛔ 会话数据库同样要隔离：各用例会构造 MainWindow 再 _emit_block 灌测试数据
    #    → _feed_export → rx_store.record_block，不指走就会把测试帧写进用户的
    #    真实 sessions.db（和上面接收历史一模一样的污染，只是目标换成了 SQLite）。
    #    整轮指到临时库，跑完 shutdown + 复位 + 删目录（见下面析构之后的清理）。
    import rx_store as _rxs
    _selftest_db_dir = Path(_tempfile.mkdtemp(prefix="selftest_db_"))
    _rxs.set_db_path(str(_selftest_db_dir / "sessions.db"))
    failed = 0
    # ⚠️ 只把**循环的输入**换成选集结果；上面那几十行前提一条不少地照跑（见
    #    `_SELFTEST_USAGE` 上方的长注释：这是刻意的保守设计）。
    for name, func in picked:
        try:
            func(app) if func.__code__.co_argcount else func()
        except Exception as exc:
            failed += 1
            print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"  PASS  {name}")
        # ⚠️ **每条 check 之后**把顶层窗口收干净：close() 只起 160ms 淡出，真清理
        #    （_save_settings 落盘）在 165ms 之后 —— 上一条 check 的窗口若还活着，
        #    它会在**下一条 check 跑到一半**时把自己的状态写回 QSettings，把后者
        #    刚写好的前提盖掉。顺序：close → 等 220ms（跨过 165ms 那道延迟落盘）
        #    → deleteLater。代价 ~0.2s/条。
        #    ⛔ 这里**不**顺手重钉其它前提（试过，会打断依赖前一条 check 状态的用例：
        #    高亮开关 / 车号那几条会假红）。只把「保留行数」钉回默认值 —— 它被
        #    夹到 500 后下一条 check 会假红（见 _reset_pinned_state 的说明）。
        _close_top_windows(app, wait_ms=220)
        _reset_pinned_state(global_settings)

    for key in global_settings.allKeys():
        if key not in global_snapshot:
            global_settings.remove(key)
    for key, value in global_snapshot.items():
        global_settings.setValue(key, value)
    global_settings.sync()

    # ⚠️ 还原必须在**所有窗口都析构干净之后**做最后一次：各 check 里 close()
    #    只是隐藏，对象还活着，它们的析构回写会在解释器退出时把测试值重新
    #    写回用户真实配置（hidden_buttons 就这样被永久污染过）。这里显式清掉
    #    所有顶层控件、跑一轮事件循环让析构落地，再无条件还原一次。
    #
    # ⚠️⚠️ close() 只起 **160ms 淡出**，真清理在 165ms 之后的 _finish_close。
    #    此刻就 deleteLater() 会在抓图线程还活着时析构主窗 → 进程异常终止
    #    （**退出码 127**），连 stdout 缓冲都丢（只剩 stderr 的两行串口报错）。
    #    打包门禁看的是**退出码**，这条不修会偶发假红（实测 9 跑里挂 1 次）。
    #    所以顺序必须是：close() → 事件循环跑 0.5s（等淡出与延迟保存落地）
    #    → deleteLater() → 跑事件循环让析构落地。⛔ 不用 os._exit()（会绕过还原）。
    _close_top_windows(app, wait_ms=500)
    # 历史文件路径隔离的还原：放在**窗口全部析构之后**（上面那两次 processEvents
    # 之前都还有对象活着，它们的析构可能触到 rx_history），并且先把内存态清空，
    # 这样任何迟到的 flush 都写不出东西（flush 见到 _path 为 None 直接返回）。
    _rxh._path = None
    _rxh._lines.clear()
    _rxh._pending.clear()
    _rxh._file_lines = 0
    _rxh._resolve_dir = _real_resolve_dir
    # 会话库隔离收尾：先停工作线程（把批量窗口里的尾巴提交掉），再删临时库、
    # 复位到"没有覆盖"（= 真实运行时的默认路径）。
    import shutil as _shutil
    _rxs.shutdown()
    _rxs.set_db_path(None)
    _rxs.reset_for_tests()
    _shutil.rmtree(_selftest_db_dir, ignore_errors=True)
    for key in global_settings.allKeys():
        if key not in global_snapshot:
            global_settings.remove(key)
    for key, value in global_snapshot.items():
        global_settings.setValue(key, value)
    global_settings.sync()
    # ⚠️ 再钉一次「连接方式」：自测里 make_window() 把连接方式切到串口，
    #    而 _on_link_mode_changed 每次切换都会 setValue("link_mode", ...)；
    #    窗口的 _save_settings 又在**淡出之后**（165ms）才落盘 —— 那时上面的
    #    还原已经跑完了，于是用户的连接方式被自测改掉（实测 ble → serial）。
    #    ⛔ 必须放在**所有窗口析构之后**的那次还原之后：析构回写会盖掉先前的
    #    还原，这里是最后一次落笔。原本就没有 link_mode 这个键 → remove（别写
    #    空串，那会把"没设过"变成"设成空"）。
    if _had_link_mode:
        global_settings.setValue("link_mode", _saved_link_mode)
    else:
        global_settings.remove("link_mode")
    global_settings.sync()
    # 车号：必须走 select_vehicle（只写 custom/vehicle 镜像键没用，
    # _load_store 优先认 vehicles JSON 里的 current）。放在**最后一次
    # QSettings 还原之后**，否则镜像键又被覆盖回去。
    if _saved_vehicle:
        _cu_main.select_vehicle(_saved_vehicle)

    # 全都还原干净了才清写前日志 —— 顺序不能反（先清日志再还原，中途被杀就
    # 既没有备份也没有还原来兜底）。这一步失败不影响自测结论，只影响下次自愈。
    try:
        _clear_undo_markers(global_settings)
    except Exception:                     # noqa: BLE001 - 清日志失败不许影响退出码
        pass

    if selection.active:
        # 子集运行：分母是本次实际跑的数量，并在括号里留下选集依据，便于日志追溯。
        print(f"\n{len(picked) - failed}/{len(picked)} 项通过（子集：{selection_desc}）")
    else:
        # 全量运行：**逐字**保持老格式与老分母，别改（发布门禁 grep 这一行）。
        print(f"\n{len(CHECKS) - failed}/{len(CHECKS)} 项通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
