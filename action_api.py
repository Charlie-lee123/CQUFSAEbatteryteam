# -*- coding: utf-8 -*-
r"""V3.1 动作门面：**只放 mutating 动作**，与 ``capability_api`` 严格互斥。

架构红线
--------
**串口和 GUI 状态只有一个所有者——正在运行的 GUI 进程。** 本模块给两条路径共用：

* CLI 进程：``ctx={"client": ControlClient, ...}`` → 只发 socket 请求，
  不碰硬件、不写 QSettings（见 :func:`call` 的 client 分支）；
* GUI 进程（``cli_control`` 收到请求后）：``ctx={"window": MainWindow, ...}``
  → 在 GUI 线程内调用 MainWindow 既有方法，状态与界面天然一致。

因此 ``action_api.call()`` 是**同一个**入口、同一套校验、同一个 ``{ok,data,error}``
返回；两侧不可能漂移。``port.list`` 是只读例外，不进本注册表（见 ``cli.py``）。

⛔ 不 import ``capability_api`` 的 handler，只复用它的 ``_validate`` 长度/深度守卫；
⛔ 顶层不 import 任何 Qt；``customization`` / ``serial_io`` / ``rx_store`` 全在函数内。
"""
from __future__ import annotations

import datetime
import os
import secrets
import time

import capability_api
import cli_io
import cli_link

MAX_PAYLOAD = 4096
MAX_RECORD_BYTES = 256 * 1024 * 1024

_REFUSED_REASONS = frozenset({
    "PORT_BUSY", "OPEN_IN_PROGRESS", "NO_GUI", "CONTROL_DISABLED",
    "NO_CONFIRM", "SERVER_BUSY", "NO_PORT", "BLE_READONLY",
    "UNKNOWN_SETTING", "OPENTIMEOUT", "PORT_MISMATCH", "NO_RECORDING",
    "ALREADY_RECORDING", "PATH_EXISTS", "UNKNOWN_VEHICLE",
    "INVALID_VALUE", "OUT_OF_RANGE", "PAYLOAD_TOO_LARGE", "OVERSIZE",
    "BAD_REPLY", "INVALID_PATH",
})

_ACTIONS: dict[str, dict] = {}


def _register_action(name: str, description: str, params: dict, fn,
                     *, channel: str = "gui") -> None:
    """登记一个动作；``mutating`` 恒 True（可机器校验的不变量）。"""
    _ACTIONS[name] = {
        "name": name, "description": description, "params": dict(params),
        "mutating": True, "channel": channel, "requires": "PySide6",
        "handler": fn,
    }


def _ok(data: dict) -> dict:
    return {"ok": True, "data": data, "error": None}


def _error(kind: str, message: str, data=None) -> dict:
    return {"ok": False, "data": data,
            "error": {"type": kind, "message": str(message)}}


def _refused(reason: str, message: str, data=None) -> dict:
    return {"ok": False, "data": data,
            "error": {"type": "Refused", "reason": reason, "message": str(message)}}


# ---------------------------------------------------------------- 串口仲裁
def _port_state(window) -> dict:
    """从MainWindow 的现有字段取端口状态（不新建状态源，避免双份真相）。"""
    worker = getattr(window, "_worker", None)
    connected = bool(getattr(window, "_port_connected", False))
    if worker is None:
        status = "idle"
    elif connected:
        status = "connected"
    else:
        status = "connecting"
    selected = getattr(window, "_selected_port", None)
    port = ""
    if callable(selected):
        try:
            port = str(selected() or "")
        except Exception:                                 # noqa: BLE001 - fake 也可能没有
            port = ""
    if not port:
        port = str(getattr(window, "_port", "") or
                   getattr(window, "_current_port", "") or "")
    mode = (getattr(window, "link_mode", "") or
            getattr(window, "_link_mode", "") or "serial")
    combo = getattr(window, "cmb_link", None)
    if combo is not None and hasattr(combo, "currentText"):
        try:
            mode = combo.currentText()
        except Exception:                                 # noqa: BLE001 - 同上
            pass
    return {"status": status, "port": str(port), "link_mode": str(mode),
            "worker": worker}


def _available_ports(ctx: dict) -> list[tuple[str, str]]:
    given = ctx.get("ports")
    if given is not None:
        return [tuple(item) for item in given]
    import serial_io
    return serial_io.list_serial_ports()


def _h_port_open(p: dict, ctx: dict) -> dict:
    window = ctx["window"]
    port = str(p.get("port") or "").strip()
    if not port:
        return _error("InvalidParams", "缺少参数 port")
    state = _port_state(window)
    if state["status"] == "connecting":
        return _refused("OPEN_IN_PROGRESS",
                        f"GUI 正在建链 {state['port']}；不会取消在途连接",
                        {"current_port": state["port"]})
    if state["status"] == "connected":
        if state["port"] != port:
            return _refused("PORT_BUSY",
                            f"GUI 已打开 {state['port']}；请先 port close --yes",
                            {"current_port": state["port"]})
        return _ok({"port": port, "link_mode": state["link_mode"],
                    "baudrate": p.get("baudrate", 0),
                    "state": "already_connected"})
    names = {item[0] for item in _available_ports(ctx)}
    if port not in names:
        return _refused("NO_PORT", f"找不到串口 {port}",
                        {"available": sorted(names)[:20]})
    overrides = {key: p[key] for key in
                 ("baudrate", "bytesize", "parity", "stopbits") if key in p}
    # ⛔ 必须先挂起回包再发起建链：_open_port() 里的 _abort_open()（例如串口参数
    # 不合法）会同步走 open_failed 信号；晚注册就会把真实失败吞掉，退化成
    # 15 秒 OPENTIMEOUT。没有 request_id（selftest / 直调）时跳过，走兜底即可。
    request_id = str(ctx.get("request_id") or "")
    if request_id:
        try:
            from cli_control import control
            control.register_pending(request_id, "port.open")
        except Exception:                                 # noqa: BLE001 - 通道缺席时兜底
            pass
    window._open_port(port, overrides=overrides)
    return _ok({"port": port, "link_mode": state["link_mode"],
                "baudrate": p.get("baudrate", 0), "state": "connecting"})


def _h_port_close(p: dict, ctx: dict) -> dict:
    window = ctx["window"]
    state = _port_state(window)
    if state["status"] == "idle":
        return _refused("NO_PORT", "当前没有已打开的串口")
    target = str(p.get("port") or "").strip()
    if target and target != state["port"]:
        return _refused("PORT_MISMATCH",
                        f"当前打开的是 {state['port']}，与 {target} 不符",
                        {"current_port": state["port"]})
    window._close_port()
    return _ok({"port": state["port"], "closed": True,
                "had_worker": state["worker"] is not None})


def _h_port_send(p: dict, ctx: dict) -> dict:
    window = ctx["window"]
    state = _port_state(window)
    if state["status"] == "idle":
        return _refused("NO_PORT", "当前没有已打开的串口，无法发送")
    if "ble" in state["link_mode"].lower() or "蓝牙" in state["link_mode"]:
        return _refused("BLE_READONLY", "蓝牙广播模式是单向的，不能发送")
    if "hex" in p:
        import serial_io
        try:
            payload = serial_io.parse_hex(str(p["hex"]))
        except ValueError as exc:
            return _error("UsageError", f"--hex 非法：{exc}")
        encoding = "hex"
    else:
        text = str(p.get("data") or "")
        encoding = str(p.get("encoding") or "utf-8")
        try:
            payload = text.encode(encoding)
        except (LookupError, UnicodeEncodeError) as exc:
            return _error("UsageError", f"--data 编码失败：{exc}")
        if p.get("append_crlf") and not payload.endswith(b"\r\n"):
            payload += b"\r\n"
    if not payload:
        return _error("UsageError", "发送内容为空")
    if len(payload) > MAX_PAYLOAD:
        return _refused("PAYLOAD_TOO_LARGE",
                        f"单次最多 {MAX_PAYLOAD} 字节（收到 {len(payload)}）")
    sender = getattr(window, "_cli_send_bytes", None)
    if callable(sender):
        # 门面自己已经按 _port_state 挡过一轮，但 GUI 侧 _cli_send_bytes 才持有
        # 真实状态（worker 类型、空 payload）；它返回 False 必须原样报 Refused，
        # 不能假装发送成功。
        if not sender(payload, record_history=False):
            ble = ("ble" in state["link_mode"].lower()
                   or "蓝牙" in state["link_mode"])
            return _refused("BLE_READONLY" if ble else "NO_PORT",
                            "GUI 拒绝发送（串口未开或蓝牙广播只读）")
    else:
        worker = state["worker"]
        if worker is None:
            return _refused("NO_PORT", "没有可用的串口 worker")
        worker.write(payload)
    return _ok({"port": state["port"], "bytes": len(payload),
                "hex": payload.hex().upper(), "encoding": encoding})


# ---------------------------------------------------------------- 录制状态机
class Recorder:
    """进程内录制状态机，仅供 selftest 通过 ``ctx["recorder"]`` 注入。

    ⛔ 生产路径**不用**本类：``_RECORDER`` 是 :class:`_GuiRecorder`，状态归
    ``rx_recorder.recorder`` 单例所有。本类保留是因为 it 返回 ``{ok,data,error}``
    信封，是测 ``_h_record_start/_h_record_stop`` 分支的最小 fake；不要在 GUI
    代码里直接实例化它，否则会出现两套录制状态。
    """

    def __init__(self) -> None:
        self._session: dict | None = None

    @property
    def recording(self) -> bool:
        """当前是否在录。"""
        return self._session is not None

    def start(self, path: str, *, append: bool = False, vehicle: str = "") -> dict:
        """开始录制；重复 start 一律 Refused，不做静默重启。"""
        if self._session is not None:
            return _refused("ALREADY_RECORDING", "已经在录制中，请先 record stop")
        try:
            handle = open(path, "a" if append else "w",
                          encoding="utf-8", newline="\n")
        except OSError as exc:
            return _error("OpenFailed", f"打不开录制文件 {path}：{exc}")
        self._session = {
            "id": secrets.token_hex(6), "path": path, "fh": handle,
            "frames": 0, "bytes": 0, "started": time.monotonic(),
            "append": bool(append), "vehicle": str(vehicle or ""),
        }
        return _ok({
            "recording_id": self._session["id"], "path": path,
            "started_at": datetime.datetime.now().isoformat(timespec="milliseconds"),
            "append": bool(append),
        })

    def feed(self, text: str, stamp: str = "") -> int:
        """喂一帧接收原文；返回写入字节数，没在录时返回 0。"""
        session = self._session
        if session is None:
            return 0
        line = str(text).replace("\r\n", "\n").rstrip("\n")
        if not line:
            return 0
        chunk = (line + "\n").encode("utf-8")
        if session["bytes"] + len(chunk) > MAX_RECORD_BYTES:
            return 0
        session["fh"].write(line + "\n")
        session["fh"].flush()
        session["frames"] += 1
        session["bytes"] += len(chunk)
        return len(chunk)

    def stop(self, recording_id: str = "") -> dict:
        """停止并汇总；recording_id 不匹配时 Refused，不误停别人的录制。"""
        session = self._session
        if session is None:
            return _refused("NO_RECORDING", "当前没有在录制")
        if recording_id and recording_id != session["id"]:
            return _refused("NO_RECORDING", "recording_id 不匹配")
        try:
            session["fh"].close()
        except OSError:
            pass
        self._session = None
        return _ok({
            "recording_id": session["id"], "path": session["path"],
            "frames": session["frames"], "bytes": session["bytes"],
            "duration_ms": int((time.monotonic() - session["started"]) * 1000),
        })


class _GuiRecorder:
    """生产录制适配器：把 ``rx_recorder.recorder`` 包成 ``{ok,data,error}``。

    ⛔ 惰性解析实现（顶层不 import rx_recorder）—— CLI 进程不许加载 GUI 依赖。
    本类**不持有状态**，唯一的录制状态在 rx_recorder 单例里；这里只把它的
    异常语义翻译成动作层的 Refused/UsageError，保持 ``call()`` 返回同构。
    """

    def __init__(self, impl=None) -> None:
        self._impl_obj = impl

    def _impl(self):
        if self._impl_obj is None:
            import rx_recorder
            self._impl_obj = rx_recorder.recorder
        return self._impl_obj

    def start(self, path: str, *, append: bool = False, vehicle: str = "") -> dict:
        """start 并返回信封；重复/已存在/IO 失败分别映射成 Refused/OpenFailed。"""
        try:
            summary = self._impl().start(path, append=append,
                                         vehicle=vehicle or None)
        except RuntimeError as exc:
            return _refused("ALREADY_RECORDING", str(exc))
        except FileExistsError as exc:                     # OSError 子类，必须先接
            return _refused("PATH_EXISTS", str(exc))
        except OSError as exc:
            return _error("OpenFailed", str(exc))
        return _ok(summary)

    def feed(self, text: str, stamp: str = "") -> int:
        """喂一帧；rx_recorder 的 bool 结果折算成字节计数语义（1/0）。"""
        try:
            return 1 if self._impl().feed(text, stamp or None) else 0
        except Exception:                                  # noqa: BLE001 - 热路径不抛
            return 0

    def stop(self, recording_id: str = "") -> dict:
        """stop 并返回信封；不匹配/未录制都映射成 Refused NO_RECORDING。"""
        try:
            summary = self._impl().stop(recording_id or None)
        except ValueError as exc:
            return _refused("NO_RECORDING", str(exc))
        except Exception as exc:                           # noqa: BLE001 - 异常隔离
            return _error(type(exc).__name__, str(exc))
        if not summary.get("stopped"):
            return _refused("NO_RECORDING", "当前没有在录制")
        return _ok(summary)


_RECORDER = _GuiRecorder()


def feed_recorder(text: str, stamp: str = "") -> int:
    """GUI 侧 ``_feed_export`` 的兼容钩子（现在直接落到 rx_recorder 单例）。"""
    return _RECORDER.feed(text, stamp)


def _recorder_of(ctx: dict) -> Recorder:
    return ctx.get("recorder") or _RECORDER


def _h_record_start(p: dict, ctx: dict) -> dict:
    path = str(p.get("path") or "").strip()
    if not path:
        return _error("InvalidParams", "缺少参数 path")
    append = bool(p.get("append", False))
    if os.path.exists(path) and not append:
        return _refused("PATH_EXISTS", f"文件已存在：{path}（要续写请加 --append）")
    return _recorder_of(ctx).start(path, append=append,
                                   vehicle=str(p.get("vehicle") or ""))


def _h_record_stop(p: dict, ctx: dict) -> dict:
    return _recorder_of(ctx).stop(str(p.get("recording_id") or ""))


# ---------------------------------------------------------------- 车辆 / 设置
def _h_vehicle_select(p: dict, ctx: dict) -> dict:
    name = str(p.get("name") or "").strip()
    names = ctx.get("vehicle_names")
    if names is None:
        import customization
        names = customization.vehicle_names()
    names = list(names)
    if name not in names:
        return _refused("UNKNOWN_VEHICLE", f"未找到车号 {name}",
                        {"available": names[:8]})
    get_current = ctx.get("current_vehicle")
    select = ctx.get("select_vehicle")
    if get_current is None or select is None:
        import customization
        get_current = get_current or customization.current_vehicle
        select = select or customization.select_vehicle
    previous = get_current() if callable(get_current) else str(get_current or "")
    select(name)
    window = ctx.get("window")
    if window is not None and hasattr(window, "_preview_custom"):
        window._preview_custom("vehicle", name)
    return _ok({"vehicle": name, "previous": previous})


def _h_settings_set(p: dict, ctx: dict) -> dict:
    key = str(p.get("key") or "").strip()
    specs = ctx.get("specs")
    if specs is None:
        import customization
        specs = customization.specs()
    specs = [item for item in specs if item.get("key") != "cli_control"]
    spec = next((item for item in specs if item.get("key") == key), None)
    if spec is None:
        available = [str(item.get("key")) for item in specs][:8]
        return _refused("UNKNOWN_SETTING",
                        f"未注册设置项 {key}；可用：{', '.join(available)}",
                        {"available": available})
    kind = str(spec.get("kind") or "str")
    raw = p.get("value")
    if kind == "bool":
        token = str(raw).strip().lower()
        if token in ("true", "1", "yes", "on"):
            new = True
        elif token in ("false", "0", "no", "off"):
            new = False
        else:
            return _refused("INVALID_VALUE", f"{key} 需要布尔值（收到 {raw!r}）")
    elif kind == "int":
        try:
            new = int(str(raw))
        except (ValueError, TypeError) as exc:
            return _refused("INVALID_VALUE", f"{key} 需要整数：{exc}")
        low, high = spec.get("minimum"), spec.get("maximum")
        if low is not None and new < int(low):
            return _refused("OUT_OF_RANGE", f"{key} 不能小于 {low}")
        if high is not None and new > int(high):
            return _refused("OUT_OF_RANGE", f"{key} 不能大于 {high}")
    elif kind == "choice":
        options = spec.get("options") or ()
        stored = [opt[1] if isinstance(opt, (tuple, list)) else opt
                  for opt in options]
        new = str(raw)
        if new not in stored:
            return _refused("INVALID_VALUE",
                            f"{key} 只能是 {', '.join(str(v) for v in stored[:8])}")
    else:
        new = str(raw)

    getter, setter, mark = ctx.get("getter"), ctx.get("setter"), ctx.get("mark_chosen")
    if getter is None or setter is None or mark is None:
        import customization
        getter = getter or customization.get
        setter = setter or customization.set
        mark = mark or customization.mark_chosen
    old = getter(key) if callable(getter) else None
    setter(key, new)
    mark(key)
    window = ctx.get("window")
    if window is not None and hasattr(window, "_apply_custom_changes"):
        window._apply_custom_changes({key: new})
    return _ok({"key": key, "old": old, "new": new, "kind": kind})


# ---------------------------------------------------------------- 导出
def _h_export_csv(p: dict, ctx: dict) -> dict:
    path = str(p.get("path") or "").strip()
    if not path:
        return _error("InvalidParams", "缺少参数 path")
    days = int(p.get("days") or 7)
    if not 1 <= days <= 3650:
        return _refused("INVALID_VALUE", f"days 必须在 [1,3650]（收到 {days}）")
    scope = str(p.get("scope") or "session")
    if scope != "session":
        return _refused("INVALID_VALUE", "scope 只支持 session")
    exporter = ctx.get("export_csv")
    if exporter is None:
        import rx_store
        rx_store.flush(1.0)
        exporter = rx_store.export_csv
    else:
        flush = ctx.get("flush")
        if callable(flush):
            flush(1.0)
    rows = int(exporter(path, days))
    return _ok({"path": path, "rows": rows, "days": days,
                "scope": scope, "flushed": True})


# ---------------------------------------------------------------- 注册表
_register_action(
    "port.open", "打开串口；异步建链，GUI 是唯一所有者",
    {"port": "str", "baudrate": "int", "bytesize": "int",
     "parity": "str", "stopbits": "str"}, _h_port_open)
_register_action(
    "port.close", "关闭当前串口（可指定端口名校验）",
    {"port": "str"}, _h_port_close)
_register_action(
    "port.send", "发送一次数据（--data 与 --hex 二选一，≤4096 字节）",
    {"data": "str", "hex": "str", "encoding": "str", "append_crlf": "bool"},
    _h_port_send)
_register_action(
    "record.start", "开始录制接收原文（文件已存在需 --append）",
    {"path": "str", "append": "bool", "vehicle": "str"}, _h_record_start)
_register_action(
    "record.stop", "停止录制并汇总帧数/字节数",
    {"recording_id": "str"}, _h_record_stop)
_register_action(
    "vehicle.select", "精确匹配已有车号并切换（GUI 同步刷新）",
    {"name": "str"}, _h_vehicle_select)
_register_action(
    "settings.set", "按 customization.specs() 白名单改一个设置项",
    {"key": "str", "value": "str"}, _h_settings_set)
_register_action(
    "export.csv", "flush 会话库后导出最近 N 天 CSV",
    {"path": "str", "days": "int", "scope": "str"}, _h_export_csv)


def list_actions() -> list[dict]:
    """返回全部动作规格（不含 handler）；每项 ``mutating`` 恒 True。"""
    return [
        {"name": spec["name"], "description": spec["description"],
         "params": dict(spec["params"]), "mutating": spec["mutating"],
         "channel": spec["channel"], "requires": spec["requires"]}
        for spec in _ACTIONS.values()
    ]


def call(name: str, params: dict, *, ctx: dict) -> dict:
    """执行一个动作，返回与 ``capability_api.call()`` 同构的 ``{ok,data,error}``。

    ⛔ ``ctx["yes"] is True`` 是**第二道**门（第一道在 cli.py）；任何绕过 CLI
    直接调本函数、且没带 yes 的调用者一律 Refused NO_CONFIRM，handler 不执行。
    """
    spec = _ACTIONS.get(name)
    if spec is None:
        return _error("UnknownAction",
                      f"未知动作：{name}（用 --cli act list 查看）")
    context = ctx if isinstance(ctx, dict) else {}
    if context.get("yes") is not True:
        return _refused("NO_CONFIRM", "需要 --yes 确认写操作")
    if not isinstance(params, dict):
        return _error("InvalidParams", "params 必须是 dict")
    try:
        coerced = cli_io.coerce_params(spec["params"], params)
        capability_api._validate(coerced)
        if name == "port.send":
            cli_io.check_exclusive(coerced, "data", "hex")
    except cli_io.UsageError as exc:
        return _error("UsageError", str(exc))
    except Exception as exc:                              # noqa: BLE001 - 异常隔离
        return _error(type(exc).__name__, str(exc))
    # 路径问题按写操作拒绝（Refused）而非用法错误，脚本可按 reason 分支。
    if "path" in coerced:
        try:
            coerced["path"] = cli_io.resolve_out_path(coerced["path"])
        except cli_io.UsageError as exc:
            return _refused("INVALID_PATH", str(exc))

    if spec["channel"] == "gui":
        if context.get("window") is not None:
            try:
                return spec["handler"](coerced, context)
            except Exception as exc:                      # noqa: BLE001 - 同上
                return _error(type(exc).__name__, str(exc))
        client = context.get("client")
        if client is None:
            return _refused("NO_GUI",
                            "GUI 未运行：动作需要正在运行的串口助手 gui 进程")
        try:
            return client.send(name, coerced,
                               audit_id=str(context.get("audit_id") or ""),
                               yes=True)
        except cli_link.LinkTimeout as exc:
            return _error("Timeout", str(exc))
        except cli_link.LinkError as exc:
            reason = exc.reason if exc.reason in _REFUSED_REASONS else "NO_GUI"
            return _refused(reason, str(exc))

    # 目前没有 local 通道动作；保留分支以便将来扩展而不动 call() 骨架。
    try:
        return spec["handler"](coerced, context)
    except Exception as exc:                              # noqa: BLE001 - 同上
        return _error(type(exc).__name__, str(exc))
