# -*- coding: utf-8 -*-
"""MCP 接入 —— 生成「丢给 Agent 就能自动部署」的自包含接入包。

背景
----
``mcp/serial_assistant_mcp.py`` 是给 Agent 用的串口 MCP 服务（9 个工具）。
它本身早就能跑，但只存在于作者的机器上：没进安装包、没有文档入口，别人拿不到。
这个模块解决"交付"：

* **源码随包走**：``SerialAssistant.spec`` 把 ``mcp/serial_assistant_mcp.py``
  作为 data 打进 exe，运行时用 :func:`server_source` 读出来。
* **接入包自包含**：:func:`deploy_payload` 生成一整段中文指令 —— 装依赖、写服务、
  注册 MCP、自检，四步加**完整源码**。复制走发给任意 Agent（WorkBuddy / Claude
  Desktop / Cursor…）即可，不需要联网、不需要 clone 仓库。
* **两条出口**：设置面板的按钮（剪贴板）、以及命令行
  ``SerialAssistant.exe --mcp-payload [输出路径]``（写文件，给无 GUI 的自动化用）。

⚠️ 串口是独占资源：MCP 打开端口期间，GUI 不能同时占用同一个口 —— 这一条写进了
接入包，Agent 读完就知道要先确认端口空闲。
"""

from __future__ import annotations

import json
import os
import sys

from version import REPO_URL, VERSION

# 接入包里的默认安装目录（Agent 可以整体替换成别的盘）。
DEFAULT_DIR = r"%USERPROFILE%\.serialassistant\mcp"

# 服务端源码在包内的相对路径（spec 的 datas 与之对应）。
SERVER_REL = os.path.join("mcp", "serial_assistant_mcp.py")

_SRC_MARK_BEGIN = "-----BEGIN serial_assistant_mcp.py-----"
_SRC_MARK_END = "-----END serial_assistant_mcp.py-----"


def _bundle_base() -> str:
    """资源根目录：打包后是解包临时目录，开发时是项目根。

    与 ``ui_brand._asset_dir`` 同一套判断（``sys._MEIPASS`` 只有 onefile 才有）。
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return base
    return os.path.dirname(os.path.abspath(__file__))


def server_source() -> str:
    """打进包里的 MCP 服务源码；读不到时返回空串（调用方负责降级）。"""
    path = os.path.join(_bundle_base(), SERVER_REL)
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


# ---------------------------------------------------------------- 能力服务
# 「能力服务」= 32 个只读工具（读接收到的串口内容、SOC/EKF 计算、车辆配置…），
# 与上面那个 9 工具**硬件**服务是两件事：
#   · 硬件服务（serial_assistant_mcp.py）：碰串口，需要 mcp SDK + pyserial，
#     用户得自建 venv → 所以要把**源码交付出去**。
#   · 能力服务（exe 自带）：只读软件内部数据，**宿主就是本 exe**，
#     用户什么都不用装 → 不需要交付源码，只交付一段 config。
CAPABILITIES_ARGS = ["--mcp-serve"]
# 客户端里显示的名字。⛔ 沿用 v3.0 已有的 ``serial-assistant-capabilities``
# （README 与 mcp/MCP能力接入说明.md 都这么写），且和硬件服务的
# ``serial-assistant`` 区分得开 —— 老用户升级时只需要改 command/args 两行。
CAPABILITIES_NAME = "serial-assistant-capabilities"


def capabilities_command() -> str:
    """能力服务的「命令」。

    打包态 = 本 exe 自己（``SerialAssistant.exe --mcp-serve`` 直接成立）；
    源码态 = 当前 Python 解释器 —— 但那样光给 ``--mcp-serve`` 是不成立的
    （``python.exe --mcp-serve`` 会被当成给解释器的非法选项），必须把
    ``main.py`` 放在参数前面。见 :func:`capabilities_args`。
    """
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return sys.executable or ""


def capabilities_args() -> list[str]:
    """能力服务的「参数」。

    ⛔ 两种形态的参数**不一样**，别图省事共用一份：
      · 打包态：exe 自己就是入口 → ``["--mcp-serve"]``
      · 源码态：要显式给入口脚本 → ``["<项目>/main.py", "--mcp-serve"]``
        （实测 ``python.exe --mcp-serve`` 会以 "Unknown option" 退出码 2 结束）
    """
    if getattr(sys, "frozen", False):
        return list(CAPABILITIES_ARGS)
    entry = os.path.join(_bundle_base(), "main.py")
    return [entry, *CAPABILITIES_ARGS]


def capabilities_fields() -> dict:
    """「连接至自定义 MCP」对话框里**能力服务**那五项的真实取值。

    ⛔ 这里刻意不写 notes 里的"要装什么"——它什么都不用装，这是它存在的
       全部意义。写了反而让用户以为还要 pip。
    ⛔ notes 是纯文本 QLabel 显示的（不渲染 markdown），**别写 ``**加粗**``**
       —— 那会原样显示成星号（第一版就是这样）。
    """
    command = capabilities_command()
    notes = []
    if not command:
        notes.append("取不到 exe 路径：请手动填 SerialAssistant.exe 的绝对路径。")
    notes.append(
        "这个服务不需要装 Python、也不需要 pip：它就是本程序自己，"
        "32 个只读工具全部来自你机器上已有的数据。")
    notes.append(
        "它只读不写，也不碰串口 —— 可以和「9 工具硬件服务」同时配置，互不干扰。")
    return {
        "name": CAPABILITIES_NAME,
        "transport": "stdio",
        "command": command,
        "args": capabilities_args(),
        "env": {},
        "notes": notes,
    }


def capabilities_config_json() -> str:
    """能力服务那段 ``mcpServers`` 条目（路径已填成真实值，可直接用）。"""
    command = capabilities_command() or "<SerialAssistant.exe 的绝对路径>"
    # JSON 里反斜杠必须转义；正斜杠 Windows 也认，但保持原生更好读
    escaped = command.replace("\\", "\\\\")
    args = json.dumps(capabilities_args())
    return (
        '{\n'
        '  "mcpServers": {\n'
        f'    "{CAPABILITIES_NAME}": {{\n'
        f'      "command": "{escaped}",\n'
        f'      "args": {args},\n'
        '      "env": {}\n'
        '    }\n'
        '  }\n'
        '}'
    )


# ---------------------------------------------------------------- 手动填写

# 服务文件的落盘位置（与「复制接入配置」里给 Agent 的指令保持一致）
MCP_HOME = os.path.join(os.path.expanduser("~"), ".serialassistant", "mcp")
SERVICE_NAME = "serial_assistant_mcp.py"


def service_path() -> str:
    """服务源码应该存在的绝对路径（不保证已存在，见 ``ensure_service()``）。"""
    return os.path.join(MCP_HOME, SERVICE_NAME)


def ensure_service() -> tuple[str, bool]:
    """把服务源码写到 ``service_path()``；返回 (路径, 是否本次新写/更新)。

        内容与内置源码**逐字节比对**：一致就不动（别每次开面板都写盘），
        不一致（版本升级）才覆盖 —— 用户手改过也会被覆盖，这是刻意的：
        这份文件是"软件的一部分"，不是用户配置。
    """
    target = service_path()
    source = server_source()
    if not source:
        return (target, False)
    try:
        if os.path.isfile(target):
            with open(target, encoding="utf-8") as handle:
                if handle.read() == source:
                    return (target, False)
        os.makedirs(MCP_HOME, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source)
        return (target, True)
    except OSError:
        return (target, False)


def _venv_python() -> str:
    """优先指向本机安装时建的那个 venv（它里面一定有 mcp + pyserial）。"""
    candidate = os.path.join(MCP_HOME, "venv", "Scripts", "python.exe")
    return candidate if os.path.isfile(candidate) else ""


def _current_python() -> str:
    """没装 venv 时给一个"大概率能用"的 python。

    打包后 ``sys.executable`` 就是 SerialAssistant.exe 自己（不能用）；开发环境
    下它就是 venv 里的 python（装了 mcp 吗？不一定）—— 所以只是兜底，UI 里会
    写清楚"这个 python 得先 pip install mcp pyserial"。
    """
    if getattr(sys, "frozen", False):
        return ""
    return sys.executable or ""


def manual_fields() -> dict:
    """「连接至自定义 MCP」对话框**逐项要填的值**（本机真实路径，可直接复制）。

    返回：
        name      名称        serial-assistant
        transport 类型        stdio
        command   命令        venv 里的 python.exe（没有 venv 就退回当前 python）
        args      参数        [服务 .py 的绝对路径]
        env       环境变量    {}（本服务不需要）
        notes     说明        给 UI 的提示（命令是否已就绪、缺依赖怎么办）
    """
    path, _wrote = ensure_service()
    command = _venv_python() or _current_python()
    notes = []
    if not _venv_python():
        notes.append(
            "「命令」指向的是普通 Python：请先执行 "
            "`python -m pip install mcp pyserial`（或在设置里用「复制接入配置」"
            "让 Agent 建一个独立 venv）")
    if not server_source():
        notes.append("包内没找到服务源码，请从仓库 mcp/ 目录取。")
    return {
        "name": "serial-assistant",
        "transport": "stdio",
        "command": command,
        "args": [path],
        "env": {},
        "notes": notes,
    }


def _config_json() -> str:
    """客户端要的那段 ``mcpServers`` 条目（路径留成占位符，由 Agent 替换）。"""
    return (
        '{\n'
        '  "mcpServers": {\n'
        '    "serial-assistant": {\n'
        '      "command": "<第1步的 venv 里的 python.exe 绝对路径>",\n'
        '      "args": ["<第2步写出的 serial_assistant_mcp.py 绝对路径>"],\n'
        '      "env": {}\n'
        '    }\n'
        '  }\n'
        '}'
    )


def deploy_payload() -> str:
    """整段接入指令（含完整源码）—— 复制走直接发给 Agent。"""
    source = server_source()
    if source.strip():
        source_block = f"{_SRC_MARK_BEGIN}\n{source.rstrip()}\n{_SRC_MARK_END}"
        source_hint = "下面这段就是服务端全部源码，**原样**写进文件即可。"
    else:
        # 只在"有人手工拷走了 exe 之外的东西"时出现；给一条能自己救回来的路。
        source_block = (f"（本机包里没找到源码，请从 {REPO_URL}/blob/main/mcp/"
                        "serial_assistant_mcp.py 取）")
        source_hint = "源码缺失，需要联网取一次。"

    return f"""【任务】把「CQUFSAE 串口助手 v{VERSION}」的 MCP 服务装到本机，并注册到你自己的 MCP 配置里。

本软件提供**两个互相独立**的 MCP 服务，可以只装一个，也可以都装：

  A. 「数据读取」服务（{CAPABILITIES_NAME}）—— **零依赖**，宿主就是软件自己。
     32 个只读工具：读接收到的串口原文、判读电压/温度越界与断线、SOC/EKF
     计算、车辆配置查询。**不用装 Python，不用 pip**，第 5 步做。

  B. 「串口收发」服务（serial-assistant）—— 能直接开关串口、发命令、等回包。
     需要 mcp SDK + pyserial，所以要建一个独立 venv，第 1~4 步做。
     ⚠️ 串口是独占资源：这个服务开着口时，软件界面不能同时连同一个口。

请直接执行，不要反问；路径可以按本机情况调整，做完把「装在哪、注册到哪个文件、
自检结果」三件事告我。只做 B 也要把第 5 步做掉——它不需要任何额外成本。

────────────────────────────────
第 1 步：装依赖（独立 venv，别污染系统 Python）
────────────────────────────────
目标目录默认 {DEFAULT_DIR}（想放别的盘就整体换掉它）。

Windows（PowerShell）：
  python -m venv "$env:USERPROFILE\\.serialassistant\\mcp\\venv"
  & "$env:USERPROFILE\\.serialassistant\\mcp\\venv\\Scripts\\python.exe" -m pip install -U mcp pyserial

macOS / Linux：
  python3 -m venv ~/.serialassistant/mcp/venv
  ~/.serialassistant/mcp/venv/bin/python -m pip install -U mcp pyserial

────────────────────────────────
第 2 步：把服务写进文件
────────────────────────────────
写到哪里：{DEFAULT_DIR}\\serial_assistant_mcp.py（UTF-8，无 BOM）
{source_hint}

{source_block}

────────────────────────────────
第 3 步：注册到 MCP 客户端
────────────────────────────────
配置文件按客户端选一个（已存在就**合并**进 mcpServers，别覆盖别人）：
  · WorkBuddy      ~/.workbuddy/mcp.json
  · Claude Desktop %APPDATA%\\Claude\\claude_desktop_config.json
  · Cursor         %USERPROFILE%\\.cursor\\mcp.json

要加的内容（把两个 <…> 换成第 1、2 步的真实绝对路径；Windows 路径用正斜杠或双反斜杠）：
{_config_json()}

────────────────────────────────
第 4 步：自检（三条都要过）
────────────────────────────────
1) 依赖在：<venv python> -c "import mcp, serial; print('deps ok')"
2) 服务能起：<venv python> "<服务文件>" → 进程不报错退出即可（它是 stdio，等输入）
3) 客户端里列工具，应正好 9 个：
   list_ports / open_port / close_port / status / send / read /
   send_and_wait / clear_buffer / send_repl

────────────────────────────────
第 5 步：注册「数据读取」服务（零依赖，必做）
────────────────────────────────
它不需要 Python、不需要 pip：**命令行就是软件自己**，参数就一个 --mcp-serve。
把下面这段合并进同一个 mcpServers 里（键名 {CAPABILITIES_NAME}，别覆盖上面那个）：

{capabilities_config_json()}

⛔ 第 5 步的自检只有一条，但必须做：客户端里列工具，应看到 **32 个**，
   名字里有 rx_latest_rounds / rx_round_detail / rx_range / rx_diagnose 四个
   （它们读的是**真实接收到的数据**；返回 total_frames=0 说明软件还没存过数据，
   不是工具坏了）。

────────────────────────────────
两个服务怎么选（Agent 自己看）
────────────────────────────────
· 只想"看看数据有没有问题" → 只用第 5 步（零依赖、不碰硬件、零风险）。
· 要"代替人去点串口收发" → 第 1~4 步，需要串口空闲。
· 两者可以同时配置：能力服务只读软件内部数据库，硬件服务独占串口。

────────────────────────────────
上手约定（Agent 自己看）
────────────────────────────────
· 数据判读先用 rx_latest_rounds（limit=20 就够）：它按 ts 去重，一轮一条，
  不把同一份报文重复十遍。要整块原文用 rx_round_detail。
· rx_diagnose 直接给越界/断线/BMS 错误清单；阈值与界面同源（设置面板里改）。
· 硬件那侧：先 list_ports 看有哪些口、是否被占用（in_use 非空说明别的程序开着）。
· 波特率不确定就从 115200 起试；打不开常见原因是**端口被 GUI 占着**（串口是独占资源，
  本服务开着口时串口助手界面不能同时连同一个口）。
· 取数据用 read（非阻塞、增量、只返回"上次 read 之后"的新行）；
  要"发一条等回包"用 send_and_wait（给 expect_regex 更稳）；初始化寄存器用 send_repl。
· 收数据缓冲默认留最近 5000 行，长时间跑不会吃内存。

来源：{REPO_URL}（v{VERSION}，设置面板 →「MCP Service」可再次复制本段）
"""


def write_payload(path: str | None = None) -> str:
    """把接入包写到文件（默认 exe 同级 ``mcp-接入配置.txt``），返回落盘路径。

    命令行出口用它：``SerialAssistant.exe --mcp-payload [输出路径]``。
    console=False 的程序打不出字，写文件才是能验证的落地证据。
    """
    if not path:
        base = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
                else _bundle_base())
        path = os.path.join(base, "mcp-接入配置.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(deploy_payload())
    return path
