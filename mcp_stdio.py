# -*- coding: utf-8 -*-
r"""SerialAssistant 内置的 MCP stdio 服务（**零第三方依赖**）。

为什么要有这个文件
------------------
``capability_api.py`` 的 32 个只读能力只能被"主程序环境"调用（P1 能力要
PySide6 才 import 得动 ``rx_store`` / ``customization``）。而 ``mcp`` SDK 单独
就 3.1MB、带传递依赖约 30MB，打进 exe 不值当 —— 用户还得先装 Python 才能跑。

于是换个方向：**让 exe 自己当宿主**。exe 里已经有 PySide6 + 全部产品模块，
所以 ``SerialAssistant.exe --mcp-serve`` 直接以 stdio 跑本文件即可：

    {"mcpServers": {"serial-assistant": {
        "command": "<SerialAssistant.exe 的绝对路径>",
        "args": ["--mcp-serve"], "env": {}}}}

用户下载 exe → 把上面四行贴进客户端配置 → 32 个工具立刻可用。
**不需要 Python、不需要 pip、不需要 venv。**

⛔ 为什么不复用 ``mcp/serial_assistant_mcp.py``：那是 9 工具**硬件**服务
   （独占串口、需要 ``mcp`` SDK + pyserial），是已发布契约，一个字符都不动。
   本文件是另一件事：**只读软件内部数据**，不碰硬件，两者可同时配置。

⛔ 协议层为什么手写：MCP 的 stdio 传输就是「一行一个 JSON-RPC 2.0 对象」，
   标准库百来行就能实现，且不必随 SDK 升级。实现的子集：
   initialize / notifications/* / tools/list / tools/call / ping。

⛔⛔ stdout 是协议通道，**任何多余输出都会让客户端解析失败**：
   - 写 JSON 必须单行、UTF-8、`\n` 结尾（⛔ 不能被 Windows 换成 `\r\n`）；
   - 诊断信息一律走 stderr（客户端会把它当服务日志，不解析）。
"""
from __future__ import annotations

import json
import os
import sys
import traceback

SERVER_NAME = "serial-assistant"
SERVER_VERSION = "1.0"

# 我们认识且能正确实现的协议版本。客户端报别的版本时回落到最新已知版本。
_KNOWN_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_DEFAULT_VERSION = "2024-11-05"

# capability_api 用 Python 类型名描述参数（"str"/"int"/"bool"/"float"），
# 这里翻成 JSON Schema 的类型名。
_SCHEMA_TYPE = {"str": "string", "int": "integer", "bool": "boolean",
                "float": "number"}


# ---------------------------------------------------------------- stdio
def _prepare_stdio() -> str:
    """把 stdin/stdout 调成 MCP 要的样子；返回错误说明（空串 = 就绪）。

    ⛔⛔ 三件事都是真机坑，少一件客户端就"连上了但一个工具都看不到"：
      ① windowed exe（``console=False``）在**没有控制台也没有管道**时
         ``sys.stdout is None``，此时任何写操作都会炸 —— 必须先判空；
      ② Python 文本模式在 Windows 上会把 ``\n`` 翻译成 ``\r\n``，
         严格的客户端会因行尾多一个 ``\r`` 解析失败 → ``newline="\n"``；
      ③ 协议规定 UTF-8，但中文 Windows 的默认代码页是 GBK/936，
         工具描述里有中文 → 不显式指定就会 UnicodeEncodeError。
    """
    out = sys.stdout
    if out is None:
        # 没有管道 = 没人读，MCP 没法工作。尝试接管 fd 1 再试一次。
        try:
            out = os.fdopen(1, "w", encoding="utf-8", newline="\n")
            sys.stdout = out
        except OSError:
            return "stdout 不可用（没有控制台也没有管道）"
    try:
        out.reconfigure(encoding="utf-8", newline="\n")   # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        pass                     # 已经不是 TextIOWrapper 了，后面按原样写

    if sys.stdin is None:
        return "stdin 不可用（没有控制台也没有管道）"
    try:
        sys.stdin.reconfigure(encoding="utf-8")           # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        pass
    return ""


def _emit(obj: dict) -> None:
    """写一条 JSON-RPC 消息。⛔ 必须单行 —— stdio 传输按行切分。"""
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(msg_id, result: dict) -> None:
    _emit({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id, code: int, message: str) -> None:
    _emit({"jsonrpc": "2.0", "id": msg_id,
           "error": {"code": code, "message": message}})


# ---------------------------------------------------------------- 工具描述
def _tool_specs(capability_api) -> list[dict]:
    """``capability_api.list_tools()`` → MCP 的 tool 描述数组。"""
    out = []
    for spec in capability_api.list_tools():
        props: dict[str, dict] = {}
        required: list[str] = []
        for key, py_type in (spec.get("params") or {}).items():
            props[key] = {"type": _SCHEMA_TYPE.get(py_type, "string")}
            required.append(key)
        out.append({
            "name": spec["name"],
            "description": spec["description"],
            "inputSchema": {"type": "object", "properties": props,
                            "required": required},
        })
    return out


# ---------------------------------------------------------------- 主循环
def serve() -> int:
    """跑 stdio 主循环，直到 stdin 关闭（客户端退出）。返回进程退出码。"""
    problem = _prepare_stdio()
    if problem:
        # 没 stdout 就没法按协议报错，只能退非零让客户端显示"启动失败"
        sys.stderr.write(f"mcp-serve: {problem}\n")
        return 3

    try:
        import capability_api
    except Exception as exc:                             # noqa: BLE001
        sys.stderr.write(f"mcp-serve: 导入 capability_api 失败：{exc}\n")
        _error(None, -32603, f"服务端初始化失败：{type(exc).__name__}: {exc}")
        return 4

    try:
        tools = _tool_specs(capability_api)
    except Exception:                                    # noqa: BLE001
        sys.stderr.write(traceback.format_exc())
        return 4

    sys.stderr.write(f"mcp-serve: {len(tools)} 个工具就绪，等待客户端请求\n")
    sys.stderr.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            _error(None, -32700, "Parse error")
            continue
        if not isinstance(msg, dict):
            _error(None, -32600, "Invalid Request")
            continue

        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # 通知（无 id）不需要回包。initialized / cancelled 都是纯信号。
        if msg_id is None:
            continue

        try:
            if method == "initialize":
                # 客户端报的版本我们支持就照抄，否则回我们实现的默认版本。
                asked = str(params.get("protocolVersion") or "")
                _result(msg_id, {
                    "protocolVersion": (asked if asked in _KNOWN_VERSIONS
                                        else _DEFAULT_VERSION),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME,
                                   "version": SERVER_VERSION},
                })
            elif method == "tools/list":
                _result(msg_id, {"tools": tools})
            elif method == "tools/call":
                name = str(params.get("name") or "")
                args = params.get("arguments") or {}
                outcome = capability_api.call(name, args)
                if outcome.get("ok"):
                    _result(msg_id, {
                        "content": [{"type": "text", "text": json.dumps(
                            outcome.get("data"), ensure_ascii=False)}],
                        "isError": False,
                    })
                else:
                    err = outcome.get("error") or {}
                    _result(msg_id, {
                        "content": [{"type": "text", "text": (
                            f"Error executing tool {name}: "
                            f"{err.get('message') or '未知错误'}")}],
                        "isError": True,
                    })
            elif method == "ping":
                _result(msg_id, {})
            elif method in ("resources/list",):
                _result(msg_id, {"resources": []})
            elif method in ("prompts/list",):
                _result(msg_id, {"prompts": []})
            else:
                _error(msg_id, -32601, f"Method not found: {method}")
        except Exception as exc:                         # noqa: BLE001
            # 单个请求出错不能让整个服务死掉 —— 客户端会一直等这条响应。
            sys.stderr.write(traceback.format_exc())
            _error(msg_id, -32603, f"{type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(serve())
