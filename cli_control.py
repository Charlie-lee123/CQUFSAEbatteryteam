# -*- coding: utf-8 -*-
r"""V3.1 动作层：GUI 进程内的本地控制通道（QTcpServer 回路 + token）。

职责边界
--------
**串口与 GUI 状态的唯一所有者是运行中的 GUI 进程。** 本模块只做四件事：

1. 在 ``127.0.0.1`` 上开一个系统分配端口的 ``QTcpServer``，把带高熵 token 的
   连接信息原子写进 ``%LOCALAPPDATA%\MimoWorks\SerialAssistant\ctl.json``；
2. 校验请求的 token（常量时间比较）、协议版本、动作白名单、``yes`` 门控；
3. 单飞派发到 ``action_api.call()``（参数在 GUI 进程里**再校验一遍**）；
4. 同步动作立刻回包；``port.open`` 这类异步动作挂起回包，等主窗口的
   ``control.resolve()`` 或 15 秒超时。

⛔ 通道**默认关闭**：只有用户在设置里把 ``cli_control`` 打开，``MainWindow``
   才调用 ``control.start(self)``。CLI 永远不能自己开通道（``settings.set``
   白名单也显式排除该键）—— 防脚本给自己提权。

⛔ ``action_api`` 只在**函数内**惰性导入：一是避免 P0 ``--cli`` 早分发路径
   无谓加载 QtNetwork；二是 CLI 侧 ``action_api`` 可能顶层 ``from cli_control
   import control``，模块顶层互导会成环。
"""
from __future__ import annotations

import ctypes
import hmac
import json
import os
import secrets
import socket
import tempfile
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QHostAddress, QTcpServer, QTcpSocket

import app_log

_PROTOCOL_VERSION = 1
_MAX_LINE = 1024 * 1024
_OPEN_TIMEOUT_MS = 15_000
_TOKEN_BYTES = 24                      # 48 hex
_VERSION = "3.1"

_TOKEN_NAME = "ctl.json"


def _token_dir() -> Path:
    """token 放用户目录（不放 exe 目录 —— Program Files 可能只读）。"""
    local = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local:
        return Path(local) / "MimoWorks" / "SerialAssistant"
    return Path.home() / ".MimoWorks" / "SerialAssistant"


def _token_path() -> Path:
    return _token_dir() / _TOKEN_NAME


def _session_id() -> int:
    """Windows 会话号（跨用户撞名保护）；取不到退回 0。"""
    if os.name != "nt":
        return 0
    try:
        kernel32 = ctypes.windll.kernel32
        session = ctypes.c_ulong()
        if kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            return int(session.value)
    except Exception:                   # noqa: BLE001 - 只用于文件名去重
        pass
    return 0


def _pid_alive(pid: object) -> bool:
    """pid 是否仍在运行（多实例判定第一道）。"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFO
            if not handle:
                return False
            kernel32.CloseHandle(handle)
            return True
        except Exception:               # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _port_responds(port: object) -> bool:
    """端口是否还能连上（多实例判定第二道，防陈旧 pid 被复用）。"""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), 0.25):
            return True
    except (OSError, TypeError, ValueError):
        return False


def _reject_json_constant(name: str) -> None:
    """``json.loads`` 默认接受 NaN/Infinity —— 协议明确禁止，一律拒收。"""
    raise ValueError(f"非法 JSON 常量：{name}")


def _refused(reason: str, message: str, **extra: object) -> dict:
    """构造统一的 Refused 结果（``error.reason`` 供脚本分支）。"""
    return {"ok": False, "data": dict(extra),
            "error": {"type": "Refused", "reason": reason, "message": message}}


def _brief(params: dict) -> str:
    """审计日志里的参数摘要（截断，不写大 payload）。"""
    try:
        return json.dumps(params, ensure_ascii=False, default=str)[:200]
    except (TypeError, ValueError):
        return "<unprintable>"


def _action_names() -> set[str]:
    """白名单只认 ``action_api.list_actions()`` 的名字（不传方法名/模块路径）。"""
    try:
        import action_api
        return {str(item["name"]) for item in action_api.list_actions()}
    except Exception as exc:            # noqa: BLE001 - 注册表坏了就别开通道
        app_log.error(f"CLI control 无法载入动作注册表：{exc}")
        return set()


def _call_action(name: str, params: dict, ctx: dict) -> dict:
    """惰性调用动作门面（参数由门面在 GUI 进程内二次校验）。"""
    import action_api
    return action_api.call(name, params, ctx=ctx)


class _Control(QObject):
    """控制通道单例实现（QObject 仅用于给超时定时器一个安全的父对象）。"""

    def __init__(self) -> None:
        super().__init__()
        self._server: QTcpServer | None = None
        self._window: Any = None
        self._token = ""
        self._payload: dict | None = None
        self._allowed: set[str] = set()
        self._inflight: dict | None = None
        self._clients: dict[QTcpSocket, bytearray] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    @property
    def active(self) -> bool:
        """通道是否正在监听。"""
        return self._server is not None and self._server.isListening()

    # ---------------------------------------------------------------- 生命周期
    def start(self, window: Any) -> bool:
        """启动通道并发布 token；已有活实例 / 监听失败时保持关闭并返回 False。"""
        if self.active:
            self._bind_window(window)
            return True
        if self._other_instance_alive():
            app_log.info("CLI control 未启动：另一个 GUI 实例已持有控制通道")
            return False
        allowed = _action_names()
        if not allowed:
            app_log.error("CLI control 未启动：动作注册表为空或载入失败")
            return False
        try:
            server = QTcpServer(self)
            if not server.listen(QHostAddress("127.0.0.1"), 0):
                app_log.error(f"CLI control 监听失败：{server.errorString()}")
                server.deleteLater()
                return False
            payload = {
                "v": _PROTOCOL_VERSION,
                "name": f"sa-ctl-{_session_id():08x}-{secrets.token_hex(4)}",
                "port": int(server.serverPort()),
                "token": secrets.token_hex(_TOKEN_BYTES),
                "pid": int(os.getpid()),
                "created": int(time.time()),
                "version": _VERSION,
            }
            self._write_token(payload)
        except Exception as exc:        # noqa: BLE001 - 通道失败绝不影响 GUI
            app_log.error(f"CLI control 启动失败：{exc}")
            try:
                server.close()          # type: ignore[possibly-undefined]
                server.deleteLater()    # type: ignore[possibly-undefined]
            except (RuntimeError, UnboundLocalError):
                pass
            return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        self._payload = payload
        self._token = str(payload["token"])
        self._allowed = allowed
        self._bind_window(window)
        app_log.info(f"CLI control 已启动 port={payload['port']} pid={payload['pid']}")
        return True

    def _bind_window(self, window: Any) -> None:
        self._window = window
        try:
            setattr(window, "_cli_control", self)
        except (AttributeError, RuntimeError):
            pass

    def _other_instance_alive(self) -> bool:
        try:
            data = json.loads(_token_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(data, dict) or data.get("v") != _PROTOCOL_VERSION:
            return False
        return (_pid_alive(data.get("pid"))
                and _port_responds(data.get("port")))

    @staticmethod
    def _write_token(payload: dict) -> None:
        """临时文件 + ``os.replace`` 原子落盘；不放配置哈希。"""
        directory = _token_dir()
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".ctl-", suffix=".tmp", dir=str(directory))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, directory / _TOKEN_NAME)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def stop(self) -> None:
        """关闭通道：在途请求回 WINDOW_CLOSED；**只删自己的 token**（幂等）。"""
        if self._server is None and not self._token and self._inflight is None:
            return
        self._timer.stop()
        entry, self._inflight = self._inflight, None
        if entry is not None:
            self._finish_to(entry, _refused("WINDOW_CLOSED", "GUI 窗口已关闭"))
        for sock in list(self._clients):
            self._drop(sock)
        self._clients.clear()
        server, self._server = self._server, None
        if server is not None:
            try:
                server.newConnection.disconnect()
                server.close()
                server.deleteLater()
            except (RuntimeError, TypeError):
                pass
        if self._token:
            try:
                data = json.loads(_token_path().read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("token") == self._token:
                    _token_path().unlink()
            except (OSError, ValueError, TypeError):
                pass
        self._token = ""
        self._payload = None
        self._allowed = set()
        window, self._window = self._window, None
        if window is not None:
            try:
                if getattr(window, "_cli_control", None) is self:
                    setattr(window, "_cli_control", None)
            except (AttributeError, RuntimeError):
                pass
        app_log.info("CLI control 已停止")

    # ---------------------------------------------------------------- 异步回包
    def register_pending(self, request_id: str, action: str) -> bool:
        """标记在途请求为"等待 GUI 信号"，并启动 15 秒看门狗。"""
        entry = self._inflight
        if entry is None or entry.get("id") != request_id:
            app_log.warning(f"CLI control register_pending 找不到在途请求 id={request_id}")
            return False
        entry["pending"] = True
        if action:
            entry["action"] = action
        self._timer.start(_OPEN_TIMEOUT_MS)
        return True

    def resolve(self, action: str, ok: bool, data: dict | None = None) -> None:
        """主窗口的 ``port.open`` 信号入口：按动作名找回在途请求并回包。

        没有匹配的在途请求时**静默忽略** —— 用户自己开关串口也会走同一对信号。
        """
        entry = self._inflight
        if entry is None or entry.get("action") != action or not entry.get("pending"):
            return
        self._finish(str(entry.get("id", "")), self._as_result(bool(ok), data))

    @staticmethod
    def _as_result(ok: bool, data: object) -> dict:
        if not isinstance(data, dict):
            data = {}
        if ok:
            return {"ok": True, "data": data, "error": None}
        error = data.get("error")
        if not isinstance(error, dict):
            if any(key in data for key in ("type", "reason", "message")):
                error = {"type": str(data.get("type", "Refused")),
                         "reason": str(data.get("reason", "")),
                         "message": str(data.get("message", ""))}
            else:
                error = {"type": "ActionFailed", "message": str(data)}
        return {"ok": False, "data": data, "error": error}

    def _finish(self, request_id: str, result: dict) -> None:
        entry = self._inflight
        if entry is None or entry.get("id") != request_id:
            return
        self._inflight = None
        self._timer.stop()
        self._finish_to(entry, result)

    def _on_timeout(self) -> None:
        entry = self._inflight
        if entry is None or not entry.get("pending"):
            return
        self._finish(str(entry.get("id", "")),
                     _refused("OPENTIMEOUT", "等待串口建链信号超时（15 秒）"))

    def _finish_to(self, entry: dict, result: dict) -> None:
        """写一个响应（一行 JSON + LF），无论 socket 是否还活着都不能抛。"""
        started = float(entry.get("start", time.monotonic()))
        elapsed = max(0, int((time.monotonic() - started) * 1000))
        response = {
            "v": _PROTOCOL_VERSION,
            "id": entry.get("id", ""),
            "ok": bool(result.get("ok", False)),
            "data": result.get("data") or {},
            "error": result.get("error"),
            "meta": {"elapsed_ms": elapsed, "channel": "gui"},
        }
        sock = entry.get("socket")
        try:
            line = json.dumps(response, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode("utf-8") + b"\n"
            if sock is not None and sock.state() == QTcpSocket.SocketState.ConnectedState:
                sock.write(line)
                sock.flush()
        except (RuntimeError, TypeError, ValueError, OSError) as exc:
            app_log.warning(f"CLI control 回包失败：{exc}")
        app_log.info(f"CLI control done action={entry.get('action', '')} "
                     f"id={entry.get('id', '')} ok={response['ok']} {elapsed}ms")

    # ---------------------------------------------------------------- 连接处理
    def _on_new_connection(self) -> None:
        server = self._server
        if server is None:
            return
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is None:
                break
            self._clients[sock] = bytearray()
            sock.readyRead.connect(lambda s=sock: self._on_ready_read(s))
            sock.disconnected.connect(lambda s=sock: self._on_disconnected(s))

    def _on_disconnected(self, sock: QTcpSocket) -> None:
        self._clients.pop(sock, None)
        try:
            sock.deleteLater()
        except RuntimeError:
            pass

    def _drop(self, sock: QTcpSocket) -> None:
        """断开一个连接（先 flush，别把已写好的拒绝包丢掉）。"""
        try:
            sock.flush()
            sock.disconnectFromHost()
        except (RuntimeError, TypeError):
            pass

    def _on_ready_read(self, sock: QTcpSocket) -> None:
        buf = self._clients.get(sock)
        if buf is None:
            return
        try:
            buf.extend(bytes(sock.readAll()))
        except (RuntimeError, TypeError) as exc:
            app_log.warning(f"CLI control 读包失败：{exc}")
            return
        if len(buf) > _MAX_LINE and b"\n" not in buf:
            app_log.warning("CLI control 请求超过 1 MiB，断开")
            self._drop(sock)
            return
        index = buf.find(b"\n")
        if index < 0:
            return
        line = bytes(buf[:index])
        del buf[:index + 1]
        self._handle_line(sock, line)

    def _handle_line(self, sock: QTcpSocket, raw: bytes) -> None:
        if not raw or len(raw) > _MAX_LINE:
            app_log.warning("CLI control 收到空请求 / 超长请求，断开")
            self._drop(sock)
            return
        try:
            request = json.loads(raw.decode("utf-8"),
                                 parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, ValueError, TypeError) as exc:
            app_log.warning(f"CLI control 请求不是合法 JSON：{exc}")
            self._reply(sock, "", _refused("BADREQUEST", "请求不是合法 JSON"))
            return
        if not isinstance(request, dict) or request.get("v") != _PROTOCOL_VERSION:
            self._reply(sock, "", _refused("BADREQUEST", "协议版本不支持"))
            return
        token = request.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token, self._token):
            app_log.warning("CLI control 令牌校验失败，断开（不回包，不给 oracle）")
            self._drop(sock)
            return
        request_id = str(request.get("id") or "")
        action = request.get("action")
        params = request.get("params")
        if not request_id or not isinstance(action, str) or not isinstance(params, dict):
            self._reply(sock, request_id, _refused("BADREQUEST", "请求字段不完整"))
            return
        audit_id = str(request.get("audit_id") or "")
        if action not in self._allowed:
            self._reply(sock, request_id,
                        _refused("UnknownAction", f"未知动作：{action}"))
            return
        if request.get("yes") is not True:
            self._reply(sock, request_id,
                        _refused("NO_CONFIRM", "需要 --yes 确认写操作"))
            return
        if self._inflight is not None:
            self._reply(sock, request_id,
                        _refused("SERVER_BUSY", "已有请求在途",
                                 current_action=self._inflight.get("action", "")))
            return
        entry = {"id": request_id, "action": action, "socket": sock,
                 "start": time.monotonic(), "pending": False, "audit_id": audit_id}
        self._inflight = entry
        app_log.info(f"CLI control action={action} id={request_id} "
                     f"audit_id={audit_id} params={_brief(params)}")
        try:
            result = _call_action(action, params, {
                "yes": True, "audit_id": audit_id, "window": self._window,
                "request_id": request_id, "client": None})
        except Exception as exc:        # noqa: BLE001 - 动作异常隔离，绝不崩 GUI
            app_log.error(f"CLI control 动作异常 {action}: {exc}")
            result = {"ok": False, "data": {},
                      "error": {"type": type(exc).__name__, "message": str(exc)}}
        if self._inflight is not entry:
            return
        data = result.get("data")
        pending = bool(entry["pending"]) or (
            action == "port.open" and isinstance(data, dict)
            and data.get("state") == "connecting")
        if result.get("ok") and pending:
            if not entry["pending"]:
                self.register_pending(request_id, action)
            return                      # 等 _on_port_opened / _on_open_failed
        self._finish(request_id, result)

    def _reply(self, sock: QTcpSocket, request_id: str, result: dict) -> None:
        self._finish_to({"id": request_id, "action": "", "socket": sock,
                         "start": time.monotonic()}, result)


control = _Control()
