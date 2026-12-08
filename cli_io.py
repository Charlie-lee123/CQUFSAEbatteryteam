# -*- coding: utf-8 -*-
r"""只读 CLI 的 stdio 与参数辅助（P0）。

职责边界
--------
本模块只做「管道 / 参数 / 文件」这类机械工作，**不含任何业务判断**：
业务一律由 ``capability_api.call()`` 完成，CLI 层不另写一份实现。

``prepare_stdio()`` 源自 ``mcp_stdio._prepare_stdio()``，但 stdin 策略已分叉
-----------------------------------------------------------------------------
⛔⛔ 为什么要复制而不是 import：``mcp_stdio`` 是**已发布**的 MCP 契约
（``--mcp-serve`` 的握手与工具表被验签脚本钉死），P0 明确不改它本体。
两条入口共用同一套 fd1 方案，但各自持有副本；将来若要统一，必须同时
跑 MCP 握手回归 + CLI 冒烟，不能只改一处。

⛔ **唯一的刻意差异**：MCP 服务要读 stdin（JSON-RPC 请求），所以那边
``sys.stdin is None`` 必须硬失败；CLI 的 P0 全部只读命令**都不读 stdin**，
PowerShell / CI / 定时任务常只重定向输出而不给 stdin —— 若照搬那道 gate，
会把 stdout 完全可用的场景误判成「stdout 不可用」并返回退出码 3。
因此这里 stdin 缺失直接跳过、不阻断；改回去前先跑真 exe 的 C1/C3 场景。

``UsageError`` 放在本模块而不是 ``cli.py``：``cli`` 依赖 ``cli_io``，
反向 import 会成环（``selftest.check_layer_isolation`` 会抓到）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import PurePosixPath

# @file 上限：1 MiB。参数炸弹的第一道闸；第二道闸是 capability_api._validate。
_MAX_AT_FILE = 1024 * 1024


class UsageError(ValueError):
    """命令行用法 / 参数错误 → 退出码 2（envelope 里 error.type=UsageError）。"""


# ---------------------------------------------------------------- stdio
def prepare_stdio() -> str:
    """把 stdin/stdout 调成 CLI 要的样子；返回错误说明（空串 = 就绪）。

    与 ``mcp_stdio._prepare_stdio()``（:53-83）的 stdout 三件事同源，
    都是真机坑，少一件管道侧就解析失败：
      ① windowed exe（``console=False``）在**没有控制台也没有管道**时
         ``sys.stdout is None``，任何写操作都会炸 —— 必须先判空；
      ② Python 文本模式在 Windows 上会把 ``\n`` 翻译成 ``\r\n``，
         严格消费者会因行尾多一个 ``\r`` 解析失败 → ``newline="\n"``；
      ③ 协议规定 UTF-8，但中文 Windows 默认代码页是 GBK/936，
         工具描述里有中文 → 不显式指定就会 UnicodeEncodeError。

    ⛔ **stdin 与 mcp_stdio 刻意不同**：MCP 读 stdin，那边必须判空硬失败；
    CLI 的 P0 全部只读命令都不读 stdin，``sys.stdin is None`` 直接跳过，
    否则 PowerShell / CI 只重定向输出不给 stdin 时会被误判退出码 3。
    两边不再逐行同步 —— 改这里不要顺手改 mcp_stdio（或反过来）。

    实测结论（已用真实 exe 验证）：管道/重定向下 fd1 有效，本函数就绪；
    真正交互控制台（无重定向、sys.stdout is None、fd1 OSError(9)）救不回来，
    P0 明确不支持交互终端手敲 —— 帮助用户用 ``> out.json`` 或管道捕获。
    """
    out = sys.stdout
    if out is None:
        # 没有管道 = 没人读。尝试接管 fd 1 再试一次。
        try:
            out = os.fdopen(1, "w", encoding="utf-8", newline="\n")
            sys.stdout = out
        except OSError:
            return "stdout 不可用（没有控制台也没有管道）"
    try:
        out.reconfigure(encoding="utf-8", newline="\n")   # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        pass                     # 已经不是 TextIOWrapper 了，后面按原样写

    # ⛔ stdin 缺失不阻断：CLI 不读 stdin（与 mcp_stdio 的刻意差异）。
    if sys.stdin is not None:
        try:
            sys.stdin.reconfigure(encoding="utf-8")       # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    return ""


def emit_envelope(sink, obj: dict) -> None:
    """写一个 envelope：单行、UTF-8（不转义中文）、无 NaN/Inf、LF 结尾、flush。

    ``sink`` 是任意带 ``write(str)`` / ``flush()`` 的对象，测试里传
    ``io.StringIO`` 即可，不依赖真实 stdout。
    """
    sink.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")
    sink.flush()


# ---------------------------------------------------------------- 路径守卫
def _check_path(path: str) -> str:
    """CLI 自有路径守卫：拒 NUL 与 ``..`` 穿越；相对路径按 cwd 解释。

    ⛔ 这是给 ``@file`` / ``--out`` 用的，**不是** capability 的 ``folder``
    参数守卫 —— 后者一律走 ``capability_api._safe_folder``，CLI 不另立
    宽松副本，也不在这里重复校验。
    """
    if not isinstance(path, str) or not path:
        raise UsageError("路径不能为空")
    if "\x00" in path:
        raise UsageError("路径含 NUL 字节")
    if any(part == ".." for part in PurePosixPath(path.replace("\\", "/")).parts):
        raise UsageError("路径不允许 .. 目录穿越")
    return path


def resolve_out_path(path: str) -> str:
    """校验 ``--out`` 路径并返回原字符串（相对 cwd）；不主动创建目录。"""
    return _check_path(path)


def check_exclusive(pairs: dict, *names: str) -> None:
    """互斥参数守卫（``--data`` / ``--hex`` 之类）：多给一个即 UsageError(2)。"""
    present = [name for name in names if name in pairs and pairs[name] not in (None, "")]
    if len(present) > 1:
        shown = " 与 ".join("--" + name for name in present)
        raise UsageError(f"参数互斥：{shown} 只能给一个")


# ---------------------------------------------------------------- @file
def _read_at_file(path: str) -> object:
    """读 ``@file``：UTF-8、≤1 MiB、合法 JSON，返回任意顶层类型。"""
    checked = _check_path(path)
    try:
        size = os.path.getsize(checked)
    except OSError as exc:
        raise UsageError(f"读不到 @file：{checked}（{exc}）") from exc
    if size > _MAX_AT_FILE:
        raise UsageError(f"@file 超过 {_MAX_AT_FILE} 字节（{size}）：{checked}")
    try:
        with open(checked, "rb") as handle:
            raw = handle.read(_MAX_AT_FILE + 1)
    except OSError as exc:
        raise UsageError(f"读不到 @file：{checked}（{exc}）") from exc
    if len(raw) > _MAX_AT_FILE:
        raise UsageError(f"@file 超过 {_MAX_AT_FILE} 字节：{checked}")
    try:
        text = raw.decode("utf-8-sig")     # 容忍 BOM；仍是 UTF-8
    except UnicodeDecodeError as exc:
        raise UsageError(f"@file 不是 UTF-8：{checked}（{exc}）") from exc
    try:
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        raise UsageError(f"@file 不是合法 JSON：{checked}（{exc}）") from exc


def load_at_file(path: str) -> dict:
    """``--params-json @file``：顶层必须是 JSON object。

    顶层是数组 / 标量一律 UsageError；嵌套元素的尺寸由
    ``capability_api._validate`` 继续把关，这里不重复实现。
    """
    value = _read_at_file(path)
    if not isinstance(value, dict):
        raise UsageError(f"@file 顶层必须是 JSON object（收到 {type(value).__name__}）")
    return value


# ---------------------------------------------------------------- 参数转型
_BOOL_TRUE = ("true", "1", "yes", "on")
_BOOL_FALSE = ("false", "0", "no", "off")


def _coerce_bool(key: str, raw: object) -> bool:
    """``--flag`` / ``--no-flag`` / ``--flag=true|false`` 三种写法。"""
    if isinstance(raw, bool):
        return raw                         # 裸 --flag / --no-flag
    if isinstance(raw, str):
        token = raw.strip().lower()
        if token in _BOOL_TRUE:
            return True
        if token in _BOOL_FALSE:
            return False
    raise UsageError(f"参数 --{key} 必须是布尔（true/false/yes/no/1/0），收到 {raw!r}")


def _coerce_container(key: str, raw: object, expected: type, label: str):
    """list/dict：接受 JSON 串或 ``@file``；顶层类型不符即 UsageError。"""
    if isinstance(raw, str) and raw.startswith("@"):
        value = _read_at_file(raw[1:])
    elif isinstance(raw, str):
        try:
            value = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise UsageError(
                f"参数 --{key} 必须是 JSON {label}串或 @file（{exc}）") from exc
    else:
        raise UsageError(f"参数 --{key} 缺少值（需要 JSON {label}串或 @file）")
    if not isinstance(value, expected):
        raise UsageError(
            f"参数 --{key} 需要 {label}（收到 {type(value).__name__}）")
    return value


def coerce_params(spec_params: dict[str, str], argv_pairs: dict[str, object]) -> dict:
    """按 ``list_tools()[i]['params']`` 的类型名把 CLI 参数转成 Python 值。

    Args:
        spec_params: 能力声明的 ``{参数名: 类型名}``，来自 ``list_tools()``。
        argv_pairs: ``--key value`` 解析后的映射；裸布尔 flag 用 bool 表示。

    Returns:
        可直接传给 ``capability_api.call(name, params)`` 的 dict。

    Raises:
        UsageError: 未知 key、缺值、转型失败、容器顶层类型不符。
    """
    out: dict = {}
    for key, raw in argv_pairs.items():
        if key not in spec_params:
            available = ", ".join(f"--{item}" for item in sorted(spec_params)) or "（无）"
            raise UsageError(f"未知参数 --{key}；该能力可用参数：{available}")
        py_type = spec_params[key]
        if py_type == "str":
            if isinstance(raw, bool):
                raise UsageError(f"参数 --{key} 缺少字符串值")
            out[key] = str(raw)
        elif py_type == "int":
            if isinstance(raw, bool):
                raise UsageError(f"参数 --{key} 缺少整数值")
            try:
                out[key] = int(str(raw))
            except (ValueError, TypeError) as exc:
                raise UsageError(f"参数 --{key} 必须是整数（收到 {raw!r}）") from exc
        elif py_type == "float":
            if isinstance(raw, bool):
                raise UsageError(f"参数 --{key} 缺少数值")
            try:
                out[key] = float(str(raw))
            except (ValueError, TypeError) as exc:
                raise UsageError(f"参数 --{key} 必须是数值（收到 {raw!r}）") from exc
        elif py_type == "bool":
            out[key] = _coerce_bool(key, raw)
        elif py_type == "list":
            out[key] = _coerce_container(key, raw, list, "数组")
        elif py_type == "dict":
            out[key] = _coerce_container(key, raw, dict, "对象")
        else:
            raise UsageError(f"能力声明了未知类型 {py_type!r}（参数 --{key}）")
    return out
