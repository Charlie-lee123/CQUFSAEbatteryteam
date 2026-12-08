# CQUFSAE 串口助手 v3.1

> Windows 10 / 11（64 位）

## 本次重点

**一句话：软件的能力和动作现在都能从命令行调。** 新增 `--cli`，提供 **32 个只读能力**，
另加 **8 个写动作**（开 / 关串口、发送、录制起停、切车号、改单项设置、导出 CSV）。
每次调用输出**恰好一个单行 JSON** 并带退出码——专门给 AI 工具调用、脚本和 CI 用。

MCP 没被替代：原来的两个服务（零依赖数据服务 + 9 工具串口服务）一行没改，两者读的是
同一批 32 个能力，可以同时用。

## 新增：只读 CLI（32 个能力）

入口是 `SerialAssistant.exe --cli <命令> [选项]`，在 Qt 初始化之前就早分发——不建窗口、
不读主题、不初始化开屏。语义化命令：

| 命令 | 作用 |
| --- | --- |
| `version` | 版本号与仓库地址 |
| `vehicles list` / `current` / `profile` | 车辆档案：赛季 / 车号 / 逐模组结构 |
| `soc ocv` / `from-ocv` / `estimate` / `ekf4` / `cfg` | SOC / OCV / EKF 纯计算（不碰硬件） |
| `rx latest` / `round` / `range` / `diagnose` / `store-info` | 读接收内容与判读 |
| `parse` | 解析一段 BMS 报文文本 |
| `status` | 一键只读状态快照 |
| `doctor` | 体检：核心 / PySide6 / 库 / OCV / 驱动 |
| `mcp-config capabilities` / `hardware` / `both` | 生成 MCP 接入配置 |
| `mcp-payload` | 导出硬件 MCP 接入包 |
| `port list` | 串口枚举（附带占用提示） |
| `cap list` / `cap describe NAME` / `cap call NAME` | 32 个只读能力的通用入口（逃生舱） |

参数三种写法等价：`--params-json '{"soc": 50}'`、简写 `--soc 50`、`@file.json`
（`@file` 上限 1 MiB，必须 UTF-8 合法 JSON）。

**输出契约**：stdout 恰好一个 JSON 对象，单行、UTF-8（中文不转义）、以 `\n` 结尾。

```json
{"schema":"serialassistant.cli/2","ok":true,"cmd":"cap.call","data":{...},"error":null,"warnings":[],"meta":{"version":"3.1","elapsed_ms":12,"p1_degraded":[],"channel":null,"audit_id":null}}
```

- `--pretty`：缩进多行（给人看，机器解析别加）。
- `--format text`：人类可读的纯文本（仍走 stdout）。
- `error` 非空时 `ok = false`，`error.reason` 是稳定的机读原因码。

**退出码**

| 码 | 含义 |
| --- | --- |
| `0` | 成功 |
| `1` | 能力执行失败（请求合法，数据 / 参数不满足） |
| `2` | 用法错误（命令名或参数不认识） |
| `3` | stdout 不可用（拿不到可写句柄） |
| `4` | 依赖失败（缺模块等启动期依赖） |
| `5` | 动作被拒（缺 `--yes` / 控制开关没开 / 串口忙 / 没有界面在跑） |
| `6` | 超时（界面没在时限内回包） |
| `99` | 内部异常 |

## 新增：动作能力（8 个）

全部有副作用，全部要 `--yes`：

| 命令 | 说明 |
| --- | --- |
| `--cli act port open --port COM3 [--baudrate 115200] --yes` | 让界面开串口（异步，等建链结果） |
| `--cli act port close [--port COM3] --yes` | 关串口 |
| `--cli act port send --data "AT" --yes` | 发文本（单次 ≤ 4096 B；HEX 用 `--hex 4144`） |
| `--cli act record start --path out.raw [--append] --yes` | 录制接收原文到文件 |
| `--cli act record stop [--recording-id ID] --yes` | 停止录制并汇总 |
| `--cli act vehicle select --name "1号车" --yes` | 切车号（同步刷新徽标 / SOC / 历史目标） |
| `--cli act settings set --key <键> --value <值> --yes` | 改**一个**设置项（白名单校验） |
| `--cli act export csv --path out.csv [--days 7] --yes` | 导出会话数据 CSV |

- `act list` 列出全部动作（`mutating` 恒为 `true`），`act describe NAME` 看参数；
  它们与 32 个只读能力的 `mutating = false` 严格互斥。
- 缺 `--yes` → 退出码 `5`，`error.reason = NO_CONFIRM`，动作**不执行**。
- CI 里可以设环境变量 `SERIALASSISTANT_CLI_YES=1` 免写 `--yes`——但**仍必须显式设置**，
  默认绝不隐式确认。

**动作必须由正在运行的界面执行**：CLI 进程自己不开串口、不写设置，只把请求转给界面。
界面没开 → 退出码 `5`（`NO_GUI` 或 `CONTROL_DISABLED`）。

**串口仲裁（行为承诺）**

- 界面空闲 → 接受开串口，并等建链结果。
- 正在建链 → 拒绝 `OPEN_IN_PROGRESS`。
- 已连接**同口** → 幂等成功，不重开、不打断正在收的数据。
- 已连接**异口** → **拒绝 `PORT_BUSY`，绝不自动切换**（自动换口等于静默丢数据）。
  脚本要换口必须先 `port close` 再 `port open`。
- 未开串口时发送 → `NO_PORT`；蓝牙广播模式发送 → `BLE_READONLY`（广播是单向的）。
- V3.1 **不提供** `--force`。

串口仍是独占资源：界面占着某个口时，MCP 的 9 工具串口服务同样连不上同一个口
（这一条与 v3.0 一致，没有变化）。

## 新增：`cli_control` 安全开关（默认关闭）

它在设置面板里是**独立小节，标题就叫「本地控制通道」**，排在「数据与接口」大区的末尾
（日志 → 接收历史 → 会话数据库 → 协议 → MCP Service → **本地控制通道**）。打开路径：

> 设置 →「数据与接口」最下方的「本地控制通道」→ 打开「允许命令行控制（CLI/AI）」

**默认关闭**，必须人手动打开一次，动作才可用（开关行左端是短名，字段区小字写着
「允许命令行控制（CLI/AI）」）。

- 开启后：界面进程只在 `127.0.0.1` 的**随机端口**监听，凭据写在
  `%LOCALAPPDATA%\MimoWorks\SerialAssistant\ctl.json`（48 位十六进制 token）。
- 只接受本机连接、逐请求校验 token；同一时刻只处理一个请求，并发的第二个返回
  `SERVER_BUSY`。
- 界面退出时控制通道自动关闭、凭据文件一并删除；关闭状态下**不监听任何端口**，
  动作全部 `CONTROL_DISABLED`（退出码 `5`）。
- ⛔ CLI **不能自己打开这个开关**：`settings set --key cli_control` 被显式拒绝，
  防止脚本自我提权。

## 修复 / 变更

- **无破坏性变更**：原有命令行参数（`--mcp-serve`、`--mcp-payload`、`--check-splash`、
  `--check-net`、`--check-dlc`）行为不变。
- **老配置零迁移**：`cli_control` 是新键，默认关；其它设置键名与存储值一个没改，
  升级后所有设置按原样生效。
- **MCP 两个服务不变**：`serial-assistant-capabilities`（零依赖、32 能力）与
  `serial-assistant`（9 工具、需 venv）的配置与接入包格式均未改动，已部署的客户端
  不需要重新配置。
- 版本号：3.1。

## 使用示例

```bash
# 只读
SerialAssistant.exe --cli version > version.json
SerialAssistant.exe --cli cap call ocv_from_soc --soc 50 > ocv.json
SerialAssistant.exe --cli rx diagnose --limit 5 > diag.json
SerialAssistant.exe --cli cap list | jq ".data.capabilities"
SerialAssistant.exe --cli status --pretty > status.json

# 动作（需界面在跑，且已打开「数据与接口」最下方「本地控制通道」里的「允许命令行控制（CLI/AI）」）
SerialAssistant.exe --cli act port open --port COM3 --baudrate 115200 --yes > open.json
SerialAssistant.exe --cli act port send --data "AT" --yes > send.json
SerialAssistant.exe --cli act record start --path D:\cap.raw --yes > rec.json
SerialAssistant.exe --cli act record stop --yes > stop.json
SerialAssistant.exe --cli act export csv --path D:\today.csv --days 7 --yes > export.json
```

## 已知限制

- **不支持在交互终端里直接手敲**。exe 是无控制台（`console = False`）构建，既不重定向
  也不接管道时拿不到可写 stdout 句柄，会以退出码 `3` 结束且不弹窗。请用重定向
  （`> out.json`）、管道（`| jq`）或由脚本 / 程序捕获 stdout。
- 一次 `port send` 上限 4096 字节。
- 动作依赖界面存活，界面一关，后续动作立刻 `NO_GUI`。

## 升级说明

- **应用内更新**：设置 →「检查更新」→「立即更新」。下载走镜像源，SHA256 校验通过才
  静默替换并重启；配置、日志、接收历史都保留。
- **手动下载**：去 [Releases](https://github.com/Charlie-lee123/CQUFSAEbatteryteam/releases/latest)
  下载 `SerialAssistant-setup-3.1.exe` 重跑安装包（会自动移除旧版本），或直接用免安装的
  `SerialAssistant.exe` 覆盖旧文件（配置存在注册表里，不会丢）。
- 国内直连 GitHub 慢的话，把下载地址粘到加速站（如 `gh-proxy.com`）后面即可。

## 校验值（V3.1）

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `SerialAssistant.exe`（免安装） | 48,166,190 B | `29ecf3fa788cc5d6ca5f66c4c2ada29bf8e587cf1166e2ff3917d7ffb1042f5a` |
| `SerialAssistant-setup-3.1.exe`（安装版） | 49,554,862 B | `e886f1aee370f7d9a4c54f653b000590a936e10930dd8ddfe83cf686b1ab3ca5` |

软件内的自动更新会用上面的哈希校验下载内容；对不上会明确报错，不会静默装上坏包。
