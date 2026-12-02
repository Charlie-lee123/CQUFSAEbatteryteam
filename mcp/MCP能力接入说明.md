# SerialAssistant「内部能力」MCP 接入说明

与已发布的 **`serial-assistant`（9 个工具、直连硬件串口）并列** 的第二个 stdio
服务：**`serial-assistant-capabilities`**。它只暴露软件内部的**只读**计算与查询
能力，不碰串口、不碰硬件，两者可同时配置、互不干扰。

---

## 1. 正式用法：让 exe 自己当宿主（零依赖，**推荐**）

```json
{
  "mcpServers": {
    "serial-assistant-capabilities": {
      "command": "C:\\Program Files\\CQUFSAE串口助手\\SerialAssistant.exe",
      "args": ["--mcp-serve"],
      "env": {}
    }
  }
}
```

就这样，不用装 Python、不用 pip、不用 venv。

**为什么这条路成立**：exe 里本来就打包了 PySide6 和全部产品模块（`rx_store` /
`customization` / `capability_api`），所以它自己就能回答这些查询；
`--mcp-serve` 只是让它**改走 stdio 服务模式**——在 Qt 初始化之前就返回，
不建窗口、不读主题、不初始化开屏。协议层是 `mcp_stdio.py`，纯标准库手写的
JSON-RPC 2.0（MCP 的 stdio 传输就是「一行一个 JSON 对象」），所以不需要 `mcp` SDK。

> 设置面板 →「MCP Service」→ 手动填写参数，第一组就是它，
> 路径已填成本机真实值，点「复制数据服务 JSON」直接得到上面这段。

⛔ **别再用"跨 venv 借 PySide6"那种做法**（把 `.venv\Lib\site-packages` 写进
`PYTHONPATH`）：那是开发机上的临时手段，用户机器上不存在那个 `.venv`，
而且升级 Python 就会失效。它现在只作为"排查问题时手动跑一下"的备选，
见文末附录。

---

## 1.1 备选（仅开发者排障）：源码 + 双 venv 拼依赖

本机两个 venv 各带「一半」依赖，用 `PYTHONPATH` 跨 venv 借 PySide6 即可跑通：

| venv | Python | 自带 | 缺 |
|---|---|---|---|
| `C:\Users\Lenovo\.serialassistant\mcp\venv` | 3.13 | `mcp` 2.x SDK（`MCPServer`） | PySide6 |
| `F:\MimoCodeworks\SerialAssistant\.venv` | 3.12 | PySide6 | `mcp` SDK |

用**独立 MCP venv 的 python** 启动服务脚本，并把「项目根 + 项目 `.venv` 的
site-packages」写进 `PYTHONPATH`：前者让 `capability_api.py` 及纯逻辑模块可导入，
后者让 P1 能力跨 venv 借到 `PySide6.QtCore.QSettings`（实测读到 56 键真实配置）。

```json
{
  "mcpServers": {
    "serial-assistant-capabilities": {
      "command": "C:\\Users\\Lenovo\\.serialassistant\\mcp\\venv\\Scripts\\python.exe",
      "args": ["F:\\MimoCodeworks\\SerialAssistant\\mcp\\serial_assistant_capabilities.py"],
      "env": {
        "PYTHONPATH": "F:\\MimoCodeworks\\SerialAssistant;F:\\MimoCodeworks\\SerialAssistant\\.venv\\Lib\\site-packages"
      }
    }
  }
}
```

> ⚠️ 这条只对**开发机**有意义（依赖那两个 venv 同时存在）。
> 交付给用户一律用 1 节那条 `--mcp-serve`。
> 服务对 mcp 1.x（FastMCP）与 2.x（MCPServer）都兼容（本机走 2.x 分支）。

---

## 2. 暴露的能力：32 个，全部只读

工具从 `capability_api.list_tools()` **动态注册**；每个工具转调
`capability_api.call(name, params)`，`ok=False` 时以工具错误形式返回。
所有能力的 `mutating` 均为 `False`。

### P0（16 个，零 Qt，顶层直接 import）

纯计算 / 纯常量，无 PySide6 依赖，任何 Python 都能跑：

| 分组 | 能力 |
|---|---|
| 常量/版本 | `version_info` |
| OCV 查表 | `ocv_from_soc`、`soc_from_ocv`、`slope_at`、`kappa_at`、`table_ok` |
| 清洗/格式化 | `clean_cells`、`format_soc_parts`、`format_soc` |
| 配置 | `soc_cfg_to_dict`、`soc_cfg_from_dict` |
| 估算器 | `soc_estimator_update`、`soc_estimator_reset` |
| 报文解析 | `parse_text` |
| EKF | `soc_ekf4_step` |
| 结构化缓存 | `rx_export_session`（每次新建 `Session`，不碰模块级单例、不落盘） |

### P1（16 个，需 PySide6，函数内延迟 import）

只读查询，模块顶层依赖 `PySide6.QtCore.QSettings`；缺失时该能力返回
`ok=False / error.type=Unavailable`（门面本身不受影响）：

| 分组 | 能力 |
|---|---|
| SOC 参数表 | `builtin_packs`、`cfg_for` |
| 车辆/配置档案 | `customization_vehicles`、`customization_vehicle_names`、`customization_current_vehicle`、`customization_active_profile`、`customization_get`、`customization_specs` |
| DLC | `dlc_discover` |
| 会话库 | `rx_store_info`（`count`/`stats` 只读查询） |
| 接收历史 | `rx_history_labels` |
| **接收内容正文**（2026-12-02） | `rx_latest_rounds` / `rx_round_detail` / `rx_range` / `rx_diagnose` —— 见下节 |
| 串口驱动（2026-11-12） | `driver_status`：随包带了哪些芯片驱动、本机驱动库缺哪些、当前插着哪些设备没驱动（**只读，不安装**；安装要走界面里用户点 UAC） |

### 读接收内容正文（2026-12-02，4 个）

让 Agent **直接读"串口收到了什么"**，而不是只知道"收了多少帧"。数据源是本地会话库
`<日志目录>\历史数据\<车号>.db`（SQLite），所以**不碰串口、不抢设备**——用户界面
照常连着口收数据，两边互不干扰。

| 能力 | 参数 | 返回 |
|---|---|---|
| `rx_latest_rounds` | `vehicle` / `limit`(1~200) / `include_raw` | 最近 N 轮：`ts`、`modules`、`raw`（可关）、`raw_truncated` |
| `rx_round_detail` | `ts` / `vehicle` | 该轮逐模组 `cells_mv` / `temps_c` + 整块原文 |
| `rx_range` | `start` / `end` / `vehicle` / `limit`(1~1000) / `include_raw` | 区间内各轮（升序） |
| `rx_diagnose` | `limit`(1~1000) / `vehicle` | 越界/断线/BMS 错误清单 + `summary` + `cell_stats` + `notes` |

⛔ 三条必须知道的实现事实（改写前先读 `capability_api.py` 里那段注释）：

1. **必须先 `app_log.init()`**。`rx_store` 的路径解析走 `app_log.path()`；MCP 是
   独立进程，没 init 过 → 路径为 `None` → 查询**静默返回 0**（不抛异常）。实测：
   不 init = 0 帧，init 后 = 174511 帧。这是本层最早的假阴性。
2. **`raw` 按 `ts` 去重**。同一轮里 5 个模组的电压帧与温度帧共用同一份整块报文
   （174511 帧 → 24154 份不同 raw、24585 个 ts）。按帧返回等于让 AI 把同一段
   2KB 文本读 10 遍。
3. **"有 BMS 字样" ≠ "BMS 报错"**。真机正常报文写的就是 `BMS OK`，只有
   `BMS Error` 才算错；且 `[BOOT] USART1 ready: 115200 8N1` 这种开机日志会被
   解析器硬套成 `cells=[115200, 8000]`，这种量程外读数要剔除并单列
   （`outlier_cells`），否则 `max_mv` 会被抬到 115200。

深度判据见 `devtools/_verify_rx_read.py`（65 条断言 + `--negative` 证伪对照）。

---

## 3. 只读保证（硬约束）

- 门面**不暴露任何写函数**：`customization.set/select_vehicle/save_vehicle/...`、
  `soc_profiles.save_pack/delete_pack`、`rx_store.record_block/set_db_path/flush`、
  `rx_history.set_directory/feed/flush`、`dlc_host.install_zip/uninstall/set_enabled/load`、
  `rx_export.write_csv/write_json` 全部不在接口内。
- 顶层禁止导入 `QtWidgets` / `main_window` / `ui_*` / `updater`，保证「门面 import 不失败」。
- 每个能力独立异常隔离（单个失败只返回结构化 error，不拖垮服务）；输出统一
  转 dict 并 `json.dumps(allow_nan=False)` 硬保证可序列化。
- 入参有字符串长度/列表长度/NaN·Inf/soc 范围/路径穿越校验；未知能力返回
  `ok=False` 而不抛异常。
- **QSettings 零污染**：验证脚本全量快照（含所有 `allKeys()`）+ `finally` 无条件
  还原，实测前后完全一致（56 键 → 56 键，新增/丢失键均为空）；全程不
  `setValue/sync/remove` 写真实配置。

---

## 4. 与 9 工具服务并存

| | `serial-assistant`（已发布） | `serial-assistant-capabilities`（本服务） |
|---|---|---|
| 工具数 | 正好 9 个 | 32 个 |
| 作用 | 开关串口、收发字节、直连 pyserial 硬件 | 软件内部只读计算/查询 |
| venv | 独立 MCP venv | 独立 MCP venv（+ PYTHONPATH 借 PySide6） |
| 触碰硬件 | 是 | **否** |

`mcp_bridge.py` 只引用 `mcp/serial_assistant_mcp.py`，不枚举 `mcp/` 目录，
新增本服务**不改变已发布的 9 工具契约**（`README.md` 与 `mcp_bridge.py` 均未改）。

---

## 5. 自检 / 验证命令

```bash
# 只读契约验证（35 条断言，含数值回归、异常隔离、QSettings 零污染）
.venv/Scripts/python.exe devtools/_verify_capability_api.py

# 静态检查
/f/WorkBuddyTools/venv/Scripts/ruff.exe check --select F,E7,E9,W6 capability_api.py mcp/serial_assistant_capabilities.py devtools/_verify_capability_api.py
/f/WorkBuddyTools/venv/Scripts/vulture.exe capability_api.py devtools/_verify_capability_api.py --min-confidence 60

# 门面 CLI（源码态，不接 main.py）
.venv/Scripts/python.exe capability_api.py --list
.venv/Scripts/python.exe capability_api.py --call ocv_from_soc --params-json "{\"soc\": 50}"
```
