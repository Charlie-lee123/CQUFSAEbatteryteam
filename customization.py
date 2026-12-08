"""BMS 定制功能配置注册表 —— 定制化配置的统一管理入口。

背景：这是给重庆大学方程式赛车队电池组定制的 BMS 串口读取工具，后续会持续
加定制功能（协议特定解析、数据后处理、专用面板……）。如果每加一个功能就
改一遍设置面板，面板很快就会失控 —— 所以把"定制功能有哪些开关/参数"集中
**注册**在这里：

- 设置面板按 ``specs()`` 动态生成「定制功能」一节，新配置自动出现，面板代码零改动；
- 功能代码用 ``get(key)`` 取值（QSettings 持久化，按注册类型归一）；
- 修改用 ``set(key, value)``（设置面板确定时统一落盘）。

加一个定制配置的完整步骤：这里 ``register_*`` 一行 + 功能代码 ``get(key)``
—— 完事，设置界面自动多出对应控件。
"""

from __future__ import annotations

import json
import re

from PySide6.QtCore import QSettings

_ORG, _APP = "MimoWorks", "SerialAssistant"
_SPECS: list[dict] = []
# key → spec 的**索引**：get/set/display_value 每次都要按 key 找 spec，
# 线性扫 _SPECS 是 O(n)。用一张表建索引后是 O(1)（接收路径每个时间戳都要
# 取 3 个开关，省下来的是每秒几十次的无谓扫描）。
_BY_KEY: dict[str, dict] = {}

# 改过默认值的配置：{key: 旧默认值}。迁移时只动"没被用户选过、且还停在旧默认值"
# 的那些（见 migrate_defaults）；新默认值直接取注册表里那一条。
_LEGACY_DEFAULTS: dict[str, object] = {}


def _add(spec: dict) -> None:
    """登记一条配置，同时建 key 索引（保持注册顺序，供面板生成）。"""
    _SPECS.append(spec)
    # setdefault：与旧实现 ``next(s for s in _SPECS if ...)`` 的"取第一条"语义
    # 完全一致 —— 万一哪天重复注册同一个 key，也不会偷偷切到后一条。
    _BY_KEY.setdefault(spec["key"], spec)


def register_bool(key: str, label: str, default: bool = False, tip: str = "") -> None:
    """注册一个布尔型定制配置（设置面板里是一枚拨动开关）。"""
    _add({"key": key, "kind": "bool", "label": label,
          "default": default, "tip": tip})


def register_int(key: str, label: str, default: int, minimum: int, maximum: int,
                 tip: str = "", suffix: str = "") -> None:
    """注册一个整数型定制配置（设置面板里是一个数字框）。"""
    _add({"key": key, "kind": "int", "label": label, "default": default,
          "minimum": minimum, "maximum": maximum, "tip": tip,
          "suffix": suffix})


def register_slider(key: str, label: str, default: int, minimum: int,
                    maximum: int, tip: str = "", suffix: str = "",
                    scale: float = 1.0, preview: str = "",
                    maximum_fn=None) -> None:
    """注册一个**滑动无级调节**的整数配置（设置面板里是一根滑杆）。

    取值类型与 ``register_int`` 完全一样（``kind`` 仍是 ``"int"``），只是面板
    上换成一枚 ``GlassSlider`` —— 所以 ``get``/``set``/``custom_values`` 都不用
    为它分情况。

    ``scale``：滑块是整数控件，要表达小数时用"整数存储 × scale = 显示值"。
    字号用它存**半磅**（21 → 10.5pt），既能保持原有观感又足够细腻；
    面板上的数值标签与预览都按 scale 换算。

    ``preview``：非空时在这一行**下方**再挂一行等宽字的预览（用当前字号渲染、
    用接收区正文的颜色），拖滑块当场能看到字号变化。
    """
    # ``maximum_fn``：右端要按**运行环境**现算时用（比如"动画帧率"的上限是
    # 当前显示器的刷新率）。面板每次打开都会重新调它，换显示器不用重启。
    _add({"key": key, "kind": "int", "widget": "slider", "label": label,
          "default": default, "minimum": minimum, "maximum": maximum,
          "tip": tip, "suffix": suffix, "scale": scale,
          "preview": preview, "maximum_fn": maximum_fn})


def register_choice(key: str, label: str, default: str, options, tip: str = "",
                    suffix: str = "") -> None:
    """注册一个**枚举**型定制配置（设置面板里是一个下拉框，二选一起步）。

    ``options``：``((显示名, 存储值), ...)``。存储值必须是字符串 —— 它进 QSettings
    之后要能原样读回来（见 ``get`` 的归一：不在 options 里的值一律退回默认）。
    取值类型与其它类型一样走 ``get``/``set``，所以面板/主窗口都无需为它分情况。

    ``suffix``：单位（2026-11-29 第十轮新增）。与 ``register_int`` 同一个口径 ——
    **不画进框里**，由面板摆到框外做一枚小字（见 ui_settings._with_unit）。
    给「历史采样间隔」用：选项文案是纯数字（"10"/"300"），"秒"由框外那枚
    标签说一次 —— 省下每个选项重复的 20px，也让框和上面的温度框一样窄。
    """
    _add({"key": key, "kind": "choice", "label": label,
          "default": default, "options": tuple(options), "tip": tip,
          "suffix": suffix})


def specs() -> tuple[dict, ...]:
    """全部注册项（设置面板按它生成界面，顺序即注册顺序）。"""
    return tuple(_SPECS)


def get(key: str):
    """取一个定制配置的当前值。未注册的 key 直接抛 KeyError（写错了要炸出来）。"""
    spec = _BY_KEY[key]
    value = QSettings(_ORG, _APP).value(f"custom/{key}", spec["default"])
    if value is None:
        # 键被显式写成过 null（快照恢复 setValue(key, None) 会这样写）——
        # 按默认值算，别让 None 掉进类型归一里变成 False
        return spec["default"]
    if spec["kind"] == "bool":
        # QSettings 在 Windows 注册表里可能把 bool 存成 str —— 按注册类型归一
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("1", "true", "yes")
    if spec["kind"] == "choice":
        # 不在选项里的值（老配置 / 手改注册表 / 版本回退）一律退回默认 ——
        # 下拉框拿到一个不存在的值会一片空白，宁可回默认。
        valid = {stored for _label, stored in spec["options"]}
        return str(value) if str(value) in valid else spec["default"]
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(spec["default"])


def display_value(key: str) -> float:
    """取配置的**显示值**（滑杆型按 ``scale`` 换算，其它类型原样返回）。

    字号这类小数用整数存储（半磅：21 → 10.5pt），面板上的标签与预览、以及
    主窗口应用字号时都走这里，免得 scale 的知识散落在各处。
    """
    spec = _BY_KEY[key]
    return get(key) * float(spec.get("scale", 1.0))


def set(key: str, value) -> None:
    """写入一个定制配置（由设置面板确定时统一调用）。

    写完立刻 ``sync()``：QSettings 的写入按实例缓冲，不同步的话紧接着
    另一个实例去读会拿到旧值（自测里 set(7) 后 snap 读到的还是 3，实测踩过）。
    """
    _BY_KEY[key]                                    # 未注册的 key 照样炸出来
    settings = QSettings(_ORG, _APP)
    settings.setValue(f"custom/{key}", value)
    settings.sync()


def mark_chosen(key: str) -> None:
    """记下"用户在设置面板里明确改过这个键"。

    迁移默认值时的判据必须是**有没有选过**，不能只看当前值 —— 否则用户主动
    拨到旧默认值那一侧的选择会被当成"没动过"覆盖掉（毛玻璃强度那边踩过同一个
    坑，见 MEMORY.md 的 ``glass_chosen``）。
    """
    _BY_KEY[key]                                    # 未注册的 key 照样炸出来
    settings = QSettings(_ORG, _APP)
    settings.setValue(f"custom/{key}_chosen", True)
    settings.sync()


def migrate_defaults() -> None:
    """把"用户没选过、且还停在旧默认值"的配置迁到新默认值。主窗口启动时调一次。

    ``clock_show_date`` 的默认值从 True 改成了 False（用户要求"默认不显示
    年、月、日"）。老版本没存过这个键的人本来就取新默认；存过 True 的多半是被
    旧默认值落盘的，但**也可能是用户自己拨开的** —— 所以只迁没有 ``*_chosen``
    标记的那些，用户明确选过的一律尊重。
    """
    settings = QSettings(_ORG, _APP)
    changed = False
    for key, legacy in _LEGACY_DEFAULTS.items():
        if settings.value(f"custom/{key}_chosen", False, type=bool):
            continue                                # 用户明确选过
        spec = _BY_KEY[key]
        raw = settings.value(f"custom/{key}", None)
        if raw is None or spec["default"] == legacy:
            continue                                # 没存过 / 默认值没变
        current = (raw if isinstance(raw, bool)
                   else str(raw).lower() in ("1", "true", "yes"))
        if current == legacy:
            settings.setValue(f"custom/{key}", spec["default"])
            changed = True
    if changed:
        settings.sync()


# ---------------------------------------------------------------- 现有定制功能
# 界面材质：**二选一**（毛玻璃 / 液态玻璃）。两者**共用同一根强度滑杆**
# （设置面板顶部那根「材质强度」），强度 0~100 无级、拖动实时预览。
# 存储值是字符串（"frosted" / "liquid"），见 register_choice 的说明。
register_choice("material", "界面材质", "frosted",
                (("毛玻璃", "frosted"), ("液态玻璃", "liquid")),
                tip="毛玻璃：磨砂颗粒 + 玻璃底色（现有表现）；"
                    "液态玻璃：半透明主体 + 镜面双色调描边 + 边缘内发光 + 中心提亮"
                    "（苹果 Liquid Glass 的桌面近似）。两者共用下面的强度滑杆")

# 打开软件时的起手姿态。
# ⚠️ 本软件里的"最大化"是**整窗全屏**：铺满整台显示器并把任务栏一起盖掉
# （见 main_window.startup_fullscreen）。默认**开** = 保持老行为，用户升级
# 上来不会突然变成窗口起手；关掉之后软件先以普通窗口打开，想全屏随时点
# 标题栏中间那颗键（或把窗口拖到屏幕顶端）。
register_bool("startup_maximized", "启动时最大化", True,
              tip="打开软件时直接整窗全屏（铺满屏幕并盖住任务栏）；"
                  "关掉则先以普通窗口打开，之后可随时点标题栏中间那颗键全屏")

# 最大化时是否保留 Windows 任务栏。默认**关** = 保持老行为（最大化=整窗全屏
# 盖任务栏）。打开后所有"最大化"场景（启动最大化 / 点标题栏最大化键 / Win+↑ /
# 从任务栏还原）都改用标准 showMaximized，铺满工作区并留出任务栏。
# 作用机制见 main_window._keep_taskbar / startup_fullscreen 的分叉。
register_bool("maximize_keep_taskbar", "最大化时保留任务栏", False,
              tip="最大化时保留 Windows 任务栏（用标准最大化代替整窗全屏）；"
                  "关掉则最大化铺满整屏并盖住任务栏")

# V3.1 动作层：默认**关闭**。打开后 GUI 在 127.0.0.1 上开一个带 48hex token
# 的本地回路，只允许 --cli act 动作控制本窗口（串口 / 录制 / 设置 / 选车…）。
# ⛔ 必须用户在设置面板里手动拨一次：CLI 的 settings.set 白名单显式排除此键，
#    脚本不能自己给自己开权限。关闭通道只影响动作 CLI，P0 只读命令不受影响。
register_bool("cli_control", "允许命令行控制（CLI/AI）", False,
              tip="打开后允许本机 --cli act 动作控制串口、录制、设置与选车；"
                  "默认关闭，需手动开启；仅监听 127.0.0.1 且需令牌校验")

# 打开软件时发送区是否默认折叠。
# 默认**开** = 保持老行为（这台软件是"只看不发"的 BMS 读取工具，输入框常年
# 闲着，把高度让给接收区）。关掉则开局就展开发送区。用户随时可点发送区标题栏
# 那颗键手动折叠/展开，本项只决定**开局姿态**。
register_bool("send_collapsed_startup", "默认折叠发送区", True,
              tip="打开软件时把发送区收起到只剩标题栏，把高度让给接收区；"
                  "关掉则开局展开。随时可点发送区标题栏的按钮手动折叠/展开")

# 「暂停定位行数」：暂停时视口顶部与当前时间戳行之间保留的行数（此前固定 7 行）
register_int("pause_snap_lines", "暂停定位行数", 7, 0, 20,
             tip="暂停时数据停留位置顶部与当前时间戳行之间保留的行数")

# 「暂停定位行数（最大化）」：接收区**最大化**时单独一份（用户 2026-10-23：
# 最大化之后默认暂停第一行就是时间戳）。默认 0 = 时间戳就停在视口第一行，
# 不再顶着上一轮的 7 行尾巴 —— 最大化态视口高、能看到更多，留白没意义。
# 标签历史：2026-10-31 为了压面板宽（当时标签列按全表最宽算），把 12 字的
# 「暂停定位行数（最大化）」缩成 7 字的「行数（最大化）」。
# 2026-11-29 第十一轮（用户截图 #6「这个显示完全啊，最大化后暂停行数」）：
# 缩过的名字**读不成一句话**（"行数（最大化）"到底泛指哪一份行数？），
# 改回**完整的 8 字**「最大化后暂停行数」—— 只比原来宽 1 个字（约 17px），
# 而它只是合并行里的**小字**（不占行标签列），不会顶面板宽度。
# ⛔ 别再退回「行数（最大化）」：它已经不是省宽的必要手段了。
register_int("pause_snap_lines_max", "最大化后暂停行数", 0, 0, 20,
             tip="接收区最大化时：暂停落点顶部与当前时间戳行之间保留的行数；"
                 "0 = 暂停后第一行就是本轮时间戳")

# 时间戳里年 / 月 / 日的独立显示开关（用户点名要"分别提供独立的开关"）
register_bool("stamp_show_year", "时间戳显示年份", True)
register_bool("stamp_show_month", "时间戳显示月份", True)
register_bool("stamp_show_day", "时间戳显示日期", True)

# 接收区右上角实时时钟是否带年月日。
# 时刻（时:分:秒）**永远显示**，年月日是可选的那一段 —— 默认关（用户点名：
# "默认必须包含时、分、秒……该选项默认关闭"）。默认值从 True 改成 False 的
# 迁移见 _LEGACY_DEFAULTS。
register_bool("clock_show_date", "时钟显示年月日", False,
              tip="接收区右上角实时时钟是否包含年月日（时刻始终显示）")
_LEGACY_DEFAULTS["clock_show_date"] = True

# 电压正常值范围（mV）：采样点超出上限标红、低于下限标绿，范围内用默认字符色
register_int("volt_limit_low", "电压下限", 2500, 0, 10000, suffix=" mV",
             tip="低于该值（毫伏）的电压采样点显示为绿色")
register_int("volt_limit_high", "电压上限", 4500, 0, 10000, suffix=" mV",
             tip="高于该值（毫伏）的电压采样点显示为红色")

# 断线阈值（mV）：**相邻两个电芯**压差达到这个值，多半是那根采样线断了 —— 就在
# 两者之间插一个显眼的 X（用户 2026-10-24 原话："如果前一个电芯电压值与后一个
# 电芯电压值差值达到了阈值，就在两个电芯电压数据之间加入一个显眼的X符号，
# 但是不要改变格式"；当天又纠正："不是短线，是断线"）。
# 0 = 关闭（默认）。"不改变格式"的实现：X 占用的正是原来 3 个空格的列间隔
# （"   " → " X "），整行字符宽度一格不变，列起点也不会被推着漂。
register_int("broken_wire_mv", "断线阈值", 0, 0, 2000, suffix=" mV",
             tip="相邻两个电芯压差 ≥ 该值时（多半是采样线断了），"
                 "在两者之间插入一个红色 X；0 = 关闭")

# 温度正常值范围（℃）：**超出上下限的一律标黄**（用户点名"以黄色标注" —— 温度
# 不分"偏高/偏低"两种颜色，越界就是越界）。温度段里的值是"序号.值"，
# 值取整数部分（"1.22" = 第 1 点 22 ℃），与电压那边的取值口径一致。
register_int("temp_limit_low", "温度下限", 0, -50, 200, suffix=" ℃",
             tip="低于该值（摄氏度）的温度采样点显示为黄色")
register_int("temp_limit_high", "温度上限", 60, -50, 200, suffix=" ℃",
             tip="高于该值（摄氏度）的温度采样点显示为黄色")

# 是否高亮异常数据（用户点名要一个开关）。
# 默认**开** = 保持现行为：电压越界标红/绿、温度越界标黄、BMS 错误标橙。
# 关掉后异常一律不上色，只留时间戳紫、序号蓝的常规着色 —— 看榜单/截图给
# 别人看时不想让满屏红绿时用。
register_bool("highlight_errors", "高亮异常数据", True,
              tip="电压/温度越界与 BMS 错误是否用红/绿/黄/橙色标出；"
                  "关掉后所有数据都用普通字符色显示（时间戳与序号照常着色）")

# 接收区字体大小（用户点名：滑动**无级**调节 + 实时预览）。
# 存的是**半磅**（21 = 10.5pt）—— 滑杆是整数控件，用 0.5pt 步进既能保住现在
# 10.5pt 的观感，又足够细腻。面板上的数值标签与预览文字都按 scale 换算。
register_slider("rx_font_size", "接收区字体大小", 21, 16, 48, scale=0.5,
                suffix=" pt", preview="CQUFSAE.2026",
                tip="接收区数据显示的字号；拖动滑块即时预览，确定后生效")


def _display_max_hz() -> int:
    """显示器最高刷新率（延迟 import：customization 别把 ui_anim/QtWidgets 拉进来）。

    每次面板打开都**先丢缓存再取** —— 换显示器/改刷新率之后滑杆右端要跟着变，
    不能吃上一次的缓存值。
    """
    from ui_anim import display_max_hz, forget_screen_hz
    forget_screen_hz()
    return display_max_hz()


# 动画帧率（用户 2026-10-17 点名）：无级调节，**上限 = 显示器最高刷新率**
# （他那台笔记本是 165Hz，默认 120 是为了省电；调满更顺滑）。
# ⛔ 改帧率**不改动画时长** —— 补间按真实时间算进度（见 ui_anim 的说明）。
register_slider("anim_fps", "动画帧率", 120, 24, 240, suffix=" Hz",
                maximum_fn=_display_max_hz,
                tip="动画每秒推进多少次。右端自动取当前显示器的最高刷新率；"
                    "调高更顺滑但更吃显卡，调低更省电 —— 动画的**时长不变**，"
                    "只是每秒画的张数不同")

# ---- 电池数据网格排版 ----
# 三者都用来决定"采样点网格该排成什么样"（展示层，解析逻辑不动）：
#   · 模组个数       → 网格**行数**（一排一个模组）
#   · 每模组电芯数   → 电压段每排的目标个数
#   · 每模组温度采集数 → 温度段每排的目标个数
# ⚠️ 如实说明：**默认 0 时"每排个数"跟随设备发来的每行点数**（这是 0 = 自动的含义），
#    但"**末排多一、其余各排一致**"的分配规则**始终生效**，不是缺陷、也不是只有
#    配了正数才生效 —— 用户点名要的就是这个（原话见 ui_highlight.grid_row_sizes）。
#    所以默认档下只要设备一行发不完（N 不是每行点数的整数倍），末排就会比别排多
#    一个；N 正好整除时各排全等，与旧行为一致。排不下时以**实际数据个数**为准
#    （绝不丢点）。
register_int("module_count", "模组个数", 0, 0, 64,
             tip="电池模组个数 → 数据网格的行数（一排一个模组）；"
                 "0 = 每排个数跟随设备发来的每行点数")
register_int("cells_per_module", "每模组电芯数", 0, 0, 32,
             tip="每个模组的电芯数 → 电压段每排放几个点；"
                 "0 = 跟随设备发来的每行点数")
register_int("temps_per_module", "模组温度采集数", 0, 0, 64,
             tip="每个模组的温度采集点数 → 温度段每排放几个点；"
                 "0 = 跟随设备发来的每行点数")

# 电压 / 温度区**独立**的显示行数（用户 2026-11-13 点名：与「模组个数」解耦）。
# 语义（用户 2026-11-21 当面定案）：**每个模组各显示成 N 行**，不是"整块几行"。
# 0 = 自动（保持设备原来的分行）。范围 0~32。
#
# ⚠️ **上限 32**（用户 2026-11-29 第九轮原话：「这两个的数据最多可以选择到32
#    就可以了」）。原先是 64，下拉里一长串用不到 —— E74 是 5 模组 ×25 芯，
#    把每个模组拆到 32 行已经是"一行不到一个点"，再多没有意义。
# ⛔ 这个上限**只在这里改**（外加下面的 _ROWS_RANGE）：设置面板的行数下拉是
#    `for _n in range(min, spec["maximum"] + 1)` 按注册表生成的，
#    ui_settings.py 里⛔ 不许写死 32（见那里的红线注释）。
# ⚠️ 老配置文件里存过 >32 的值会被 _clamp_int 夹到 32（不是静默失效，是收窄）。
#
# ⚠️ 这两个键是**双份**语义（用户同日后半句："这个要跟着车号走"）：
#   · 选了车 → 生效和落盘的真正是**车辆档案里那台车自己的** volt_rows/temp_rows
#     （见 _normalize_items / set_vehicle_rows / active_row_hints），面板里改一格
#     就写那台车；下面这两个全局键此时只当"没选车时的默认值"，不被改写。
#   · 没选车 → 就是下面这两个全局键，按「确定」落盘（老行为一字不差）。
register_int("volt_rows", "电压行数", 0, 0, 32,
             tip="**每个模组**显示成几行（E74 是 5 个模组：设 1 = 共 5 行、一行一个"
                 "模组；设 2 = 共 10 行；设 5 = 共 25 行、每行 5 个点）。"
                 "0 = 自动（跟随设备原来的分行）。⚠️ 一行放不下时**以窗口为准**："
                 "窗口窄到一排放不下这么多点，会自动多分几排（各排点数仍均分），"
                 "绝不把一排挤出视口去让控件软换行。"
                 "选了车号时这个值**跟着车号存**，每台车各自一份")
register_int("temp_rows", "温度行数", 0, 0, 32,
             tip="**每个模组**的温度显示成几行（E74 是 5 个模组、每模组 8 个点："
                 "设 1 = 共 5 行；设 2 = 共 10 行）。0 = 自动（跟随设备原来的分行）。"
                 "⚠️ 与电压同理：窗口窄到放不下时自动多分几排，各排点数均分。"
                 "选了车号时这个值**跟着车号存**，每台车各自一份")

# 显示补零开关（用户 2026-11-13 点名）：开 = 当前行为（位数不够时前方补零）；
# 关 = 把补的那些零换成**同宽空格**（等宽字体下宽度一致，列起点不动）。
# ⚠️ 默认 True = 与加这个开关之前一字不差。
register_bool("pad_zero", "显示补零", True,
              tip="电压/温度值位数不足时在前面补零；关闭则把补的零换成同宽空格（仍对齐）")

# SOC 读数开关（用户 2026-11-12 要求："在设置里做一个 SOC 显示开关"）。
# ⚠️ 默认 True = 与加这个开关之前**一字不差**（配了 SOC 参数的车就显示底栏读数）。
# 关掉只影响"看不看得见"：估算链路照常跑（见 main_window._apply_soc_visible），
# 重新打开立刻是连续读数 —— 不会因为关过一会儿就从头重新标定。
register_bool("soc_show", "显示 SOC 读数", True,
              tip="关闭后底栏正中的工况 / SOC min / SOC max / 总电压不再显示；"
                  "估算仍在后台按同一套算法进行，重新打开立即恢复")

# SOC 算法开关（用户 2026-11-11 要求：开了走四状态 EKF，关了走原固定增益融合）。
# 2026-11-30（用户截图 #1「改成四状态EKF算法」）：默认 False → **True**。
#   用户明确要求默认走四状态 EKF；关掉仍可回退原「安时积分 + κ 回拉 + 静置锚定」。
# ⚠️ E74 只有 1C 恒流放电曲线，没有 HPPC 脉冲工况数据，EKF 的 R1/R2/tau/
#    漂移电容是工程默认值、**未经参数辨识**，不能声称比原方法更准。静态/静置
#    工况两者几乎一致（物理上本该一致），只有带载动态工况才看得出差别。
#    ⛔ 真机若发现读数异常，在设置里关掉这个开关即可回退（不需要改代码）。
register_bool("soc_ekf4", "四状态EKF算法", True,
              tip="开启后用二阶 RC-PNGV 四状态扩展卡尔曼滤波估 SOC，"
                  "状态为 [SOC, 快极化电压, 慢极化电压, 漂移电压]；"
                  "关闭则用原来的「安时积分 + κ 加权电压回拉 + 静置锚定」。"
                  "EKF 参数未经 HPPC 脉冲工况辨识，带载动态工况差异明显，"
                  "静置时两者基本一致；滤波发散时会自动回退到 OCV 查表")

# SOC 数据来源（用户 2026-11-23 要求：「SOC 显示来源可选」）：
#   本地 = 现在这套本地估算（安时积分 + κ 回拉 + 静置锚定 / 可选 EKF）；
#   主控 = 串口报文里主控自己上报的那一行 ``SOC=80.40%``。
# ⛔ 不用 register_bool：这是**三态语义里的两态**（将来可能要加"两个都显示"），
#    bool 一升级就得改存储格式、老用户的选择全丢。
# ⚠️ 取的是 ``SOC=``（原始值），不是 ``SOCAdjusted=`` —— 后者是主控自己按别的
#    口径修过的值，用户要的是"主控到底报了多少"。
# ⚠️ 切来源**不影响估算链路**：``_soc_est.update()`` 每轮照常跑，切回来立刻是
#    连续读数（详见 main_window._soc_read_parts / _refresh_soc_now）。
# 用户 2026-11-24 定案：下拉只显示「本地 / 主控」，⛔ 不出现「车端」「BMS」。
register_choice("soc_source", "SOC 数据来源", "calc",
                (("本地", "calc"), ("主控", "read")),
                tip="SOC 显示：本地估算或主控报文值")

# 总电压来源（用户 2026-11-24 要求）：与 soc_source **各自独立** —— 两组选项措辞统一为
# 「本地 / 主控」。⛔ 不复用 soc_source 的值：SOC 与总压要能分别选来源。
# ⚠️ 「主控」= 报文 ``V=`` 行原文；本机该传感器恒报 0.00，界面**照实显示 0.00**，
#    ⛔ 不许贴心回退到清洗均值。要可用值请切「本地」。
register_choice("volt_source", "总电压来源", "calc",
                (("本地", "calc"), ("主控", "read")),
                tip="总电压显示：本地估算或主控报文值")

# 读串口期间保持屏幕唤醒（用户 2026-11-24 要求）：开且串口在收 → 主线程每帧notify
# 系统"正在用"；关 / 停收 / 退出 → 恢复电源默认。⛔ 默认 False = 与加此开关前一字不差。
# OS 在进程/线程结束时自动回收执行状态，不会永久改电源策略。
register_bool("keep_awake_on_rx", "读串口保持唤醒", False,
              tip="开启后，只要串口处于接收状态就阻止电脑息屏/睡眠；停止接收、关闭串口"
                  "或退出程序即恢复系统默认。进程结束时系统会自动回收，不会永久生效")

# 历史数据采样间隔（用户明确需求："历史数据间隔十秒采集一次……我需要可以自己
# 选择历史数据显示间隔时间，要是10秒的倍数"）：固定档位下拉，选不到非法值。
# 历史数据（会话库、永不删除）按此间隔抽帧回放、看长期电压变化；近期数据
# （rx_history 的接收历史文件）每个时间戳都记、按保留行数裁剪、看瞬时报错。
register_choice("history_interval", "历史采样间隔", "10",
                # 用户 2026-11-21：「历史数据显示的时间间隔选择要 10 的倍数，
                # 10s 10s 地加」。原来只有 10/20/30/60/120/300 六档，从 30 直接
                # 跳到 60、从 60 跳到 120，想取 40 秒没有档位 —— 现在 10 秒一档
                # 铺满 10~300（共 30 档）。
                # ⚠️ 30 档的弹层曾经撑到 864px 高、跑出屏幕下缘（同日用户点名
                #    「这个太长太宽了」）。⛔ 别指望 QComboBox.setMaxVisibleItems：
                #    本机 Qt 6.12 + Fusion 下它对原生和自绘下拉**都不生效**。
                #    真正的封顶在 ui_controls._cap_popup_height（8 行 + 滚动条）。
                #
                # ⛔ 2026-11-29 第十轮（用户截图 #2「这个十秒的框做成和温度框
                #    一样的」）：条目文案从「10 秒」改成**纯数字**，单位由框外
                #    那枚小字说一次（suffix，见下方）。
                #    理由与 #3 同源：单位进框就会把框撑宽 —— "300 秒" 比 "0 ℃"
                #    宽 20px，而这支下拉就排在温度范围正下方，一宽一窄非常扎眼。
                # ⛔ 存储值仍是字符串数字（"10"/"300"），别顺手改成 "10 秒"：
                #    main_window 里 `int(customization.get(...))` 直接转 int。
                #
                # 2026-11-29 第十一轮（用户截图 #2「秒写成S」）：框外那枚单位
                # 从「秒」改成「S」。与其它行统一用**拉丁符号**（mV / ℃ / pt /
                # Hz / 天是例外），且「秒」是唯一一个把单位写成中文的地方。
                # ⚠️ 只动显示，不动存储（仍是 "10".."300"）。
                tuple((str(sec), str(sec)) for sec in range(10, 301, 10)),
                suffix=" S",
                tip="历史数据（永不删除）按此间隔采样一次；近期数据每个时间戳都记")


# ---------------------------------------------------------------- 车辆（车型）管理
# 为什么要"车辆"这一层（用户 2026-10-22 原话："我需要一个功能能够自行适配更多
# 车型的电池箱……这个车辆选择要和模组个数绑定"）：
# 上面那三个 register_int 是**全机唯一**的一套数字 —— 换一台车（模组个数、每个
# 模组的电芯/温度采集数都不一样）就得手改三遍、还会改错。把"一套电池箱结构"
# 整个存成一条**车辆档案**，选车就换结构，才是这件事该有的形状。
#
# ⚠️ 为什么不给 vehicles 走 register_* 注册表：注册表的取值类型只有
# bool / int / choice 三种标量，而这里是一条**结构体列表**。硬塞进去要么把它
# 压成字符串再让设置面板去解析（面板不该认识业务结构），要么给注册表加第五种
# 类型（面板得写一套它专属的生成代码）。两者都比"本模块内自己读写两个键"更绕
# —— 所以这两个键**不进 specs()**：它们不参与"确定时统一落盘"那套流程（改一行
# 模组数字就该立刻看到接收区重排，等按确定太迟钝，见 ui_settings 的说明）。
#
# 存储形状（两个键，`custom/` 前缀与其它定制配置一致）：
#   custom/vehicles = 一段 JSON：{"current": "<当前车辆名>",
#                                "items": [{"name": …, "cells": [...], "temps": [...]}]}
#   custom/vehicle  = 当前车辆名（纯字符串镜像）
# 为什么还要一个单独的 vehicle 键：JSON 是给"人改注册表/排查"看的整体，而
# "当前选了哪台车"是个**标量状态**，单独一个键改起来最不容易写坏整体结构；
# 两者由本模块唯一的写入口 ``_save_store`` 一起写，永远不会各说各话。
#
# 铁律（与旧三件套的兼容）：**没有选车 / 车辆没有模组结构时，本模块一个字都
# 不多说** —— ``active_profile()`` 返回 None，主窗口照旧读 module_count /
# cells_per_module / temps_per_module（0 = 自动）。所以这套新东西对老用户是
# 完全惰性的，selftest 全程把三个旧键钉成 0 也不会因为"存在一台车"而变行为。
_VEHICLES_KEY = "vehicles"
_VEHICLE_KEY = "vehicle"

# 新车辆的预填值（用户点名："否则默认 3 模组 × 25 电芯 × 8 温度"）
DEFAULT_MODULES = 3
DEFAULT_CELLS = 25
DEFAULT_TEMPS = 8
# 单模组取值范围：与 register_int 里那两个上限一致（超过设备协议就不合理）
_CELL_RANGE = (0, 32)
_TEMP_RANGE = (0, 64)
# 「电压数据行数 / 温度采集数据行数」按车号存（用户 2026-11-13 点名"跟着车号走"）：
# 范围与 customization.register_int("volt_rows"/"temp_rows") 的 0~32 一致。
# ⛔ 改上面注册表的 maximum 时必须同步这里（2026-11-29 第九轮 64→32）：
#    这里负责"读旧档案 / 写车辆档案"时的夹取，不同步会让 UI 只到 32、
#    档案里却能留 64，下次读回来又是一个 64 —— 下拉里找不到那个值。
_ROWS_RANGE = (0, 32)
_MAX_MODULES = 64


def _read_custom(key: str) -> str:
    """读一个 `custom/` 下的字符串配置（没存过 / 存过 null → 空串）。"""
    value = QSettings(_ORG, _APP).value(f"custom/{key}", "")
    if value is None:
        return ""                    # 显式写成 null（快照恢复会这样）→ 当没存过
    return str(value)


def _clamp_list(raw, limits: tuple[int, int]) -> list[int] | None:
    """把 JSON 里的一段数字列表归一成 int 列表；结构不对返回 None。

    单个值坏掉（"abc"、null）不当整条档案废掉 —— 归到下限（0 = 该排不参与
    分组），因为一台车丢几个模组数字，比整台车从列表里消失好排查得多。
    """
    if not isinstance(raw, (list, tuple)):
        return None
    low, high = limits
    out: list[int] = []
    for value in raw:
        try:
            out.append(max(low, min(high, int(value))))
        except (TypeError, ValueError):
            out.append(low)
    return out


def _clamp_int(raw, limits: tuple[int, int], fallback: int = 0) -> int:
    """把 JSON 里的单个数字归一成 int 并夹进量程；坏值/缺值 → ``fallback``。

    和 ``_clamp_list`` 同一条思路：一个字段坏了不该让整台车从列表里消失。
    """
    try:
        return max(limits[0], min(limits[1], int(raw)))
    except (TypeError, ValueError):
        return int(fallback)


def _equalize(cells: list[int], temps: list[int]) -> tuple[list[int], list[int]]:
    """让 cells / temps 长度相等（不变式：两者长度都等于模组个数）。

    短的一边用**自己最后一个值**补齐（新增模组沿用上一个模组的配置 —— 与设置
    面板"改模组个数时新增模组沿用最后一个模组的值"完全同一口径）；整边为空就
    用默认的 25 / 8。为什么不直接截断成 min：截断会**静默丢模组**，而这台车的
    模组个数是用户明确配过的，宁可补也不要少。
    """
    length = max(len(cells), len(temps))
    if length == 0:
        return [], []
    if len(cells) < length:
        cells = cells + [cells[-1] if cells else DEFAULT_CELLS] * (length - len(cells))
    if len(temps) < length:
        temps = temps + [temps[-1] if temps else DEFAULT_TEMPS] * (length - len(temps))
    return cells, temps


def _normalize_items(raw) -> list[dict]:
    """把 JSON 里的 items 归一成
    ``[{"name", "cells", "temps", "volt_rows", "temp_rows"}, ...]``（只读，不改磁盘）。

    丢弃的只有"彻底没法用"的条目：不是字典、名字为空、名字重复（同名就认第一条
    —— 后面那条没有身份，留着会让"选中哪一台"变得不可预测）。

    ``volt_rows`` / ``temp_rows`` 是 2026-11-13 新加的**逐车**显示行数（用户点名
    "这个要跟着车号走"）。老档案没有这两个键 → 归一成 0（= 自动），行为与加它
    之前一字不差。
    """
    items: list[dict] = []
    # ⚠️ 本模块里 ``set`` 是被 register_int/set 那个**写配置函数**占用的名字，
    #    这里不能用内建 ``set()``（会 TypeError），用 list 判重就够（车辆数很少）。
    seen: list[str] = []
    for entry in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name or name in seen:
            continue
        cells = _clamp_list(entry.get("cells"), _CELL_RANGE) or []
        temps = _clamp_list(entry.get("temps"), _TEMP_RANGE) or []
        cells, temps = _equalize(cells[: _MAX_MODULES], temps[: _MAX_MODULES])
        seen.append(name)
        items.append({"name": name, "cells": cells, "temps": temps,
                      "volt_rows": _clamp_int(entry.get("volt_rows"), _ROWS_RANGE),
                      "temp_rows": _clamp_int(entry.get("temp_rows"), _ROWS_RANGE)})
    return items


def _load_store() -> dict:
    """读出 ``{"current": str, "items": [...]}``（**唯一读入口**）。

    只读一次 QSettings：主窗口每帧排版都会问一遍 ``active_profile()``，把
    "取 JSON + 取当前名"合并成一次读，热路径上少一次注册表往返。
    JSON 坏了（手改注册表、旧版本残留）就当成"没有车辆档案"——**不抛异常**：
    接收区排版不该因为一条坏配置就整段停摆。
    """
    data = None
    raw = _read_custom(_VEHICLES_KEY)
    if raw:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            data = None
    if not isinstance(data, dict):
        data = {}
    items = _normalize_items(data.get("items"))
    current = str(data.get("current") or "").strip()
    if current not in {item["name"] for item in items}:
        # JSON 里的 current 与 items 对不上（手改过）→ 退回单独的 vehicle 键
        current = _read_custom(_VEHICLE_KEY).strip()
    if current not in {item["name"] for item in items}:
        current = ""
    return {"current": current, "items": items}


def _save_store(items: list[dict], current: str) -> None:
    """**唯一写入口**：JSON 与 vehicle 镜像一起写、一起 sync（不会各说各话）。"""
    payload = json.dumps({"current": current, "items": items}, ensure_ascii=False)
    settings = QSettings(_ORG, _APP)
    settings.setValue(f"custom/{_VEHICLES_KEY}", payload)
    settings.setValue(f"custom/{_VEHICLE_KEY}", current)
    settings.sync()


def vehicles() -> list[dict]:
    """全部车辆档案（每条都带 name / cells / temps / volt_rows / temp_rows，结构已归一）。

    返回的是**副本**：调用方改了也不会悄悄改到磁盘上的档案（只在
    ``save_vehicle`` / ``set_vehicle_rows`` 里才落盘）。坏了的数据在这里就被
    丢掉了，上层不用再做防御。
    """
    return [{"name": item["name"],
             "cells": list(item["cells"]),
             "temps": list(item["temps"]),
             "volt_rows": int(item["volt_rows"]),
             "temp_rows": int(item["temp_rows"])}
            for item in _load_store()["items"]]


def vehicle_names() -> list[str]:
    """车辆名列表（下拉框按它生成，顺序 = 档案顺序 = 创建顺序）。"""
    return [item["name"] for item in _load_store()["items"]]


# ---- 赛季 / 车号：**不改数据格式**，从老名字里拆 -------------------------
# 车名一直是「车号-赛季」（"E74-2026"），所以「联赛季 + 车号」只需要拆字符串，
# 老档案（含用户手改过的）原样可用，不需要迁移、也不动磁盘上的键。

_SEASON_RE = re.compile(r"^(?P<number>.+)-(?P<season>\d{4})$")


def split_vehicle(name: str) -> tuple[str, str]:
    """车名 → ``(赛季, 车号)``。

    拆不出来（用户手改成了别的名字，如 "主包"）→ ``("", 原名)``：赛季留空、
    车号显示原名，面板照样能改；用户一旦改了赛季/车号才按新格式落盘。
    """
    text = str(name or "").strip()
    match = _SEASON_RE.match(text)
    if match:
        return match.group("season"), match.group("number").strip()
    return "", text


def vehicle_key(number: str, season: str) -> str:
    """``(车号, 赛季)`` → 车名。赛季为空就只用车号（老档案的兼容形状）。"""
    number = str(number or "").strip()
    season = str(season or "").strip()
    return f"{number}-{season}" if (number and season) else number


def vehicle_names_in_season(season: str) -> list[str]:
    """某个赛季下的车名（保持创建顺序，下拉框按它排）。

    **没有赛季的老档案（名字里没有 ``-年份``）出现在每一份列表里**：它们本来
    就不属于任何赛季，若只按赛季过滤就会"选不到"——那台车的结构还在磁盘上，
    却在界面上消失了（设置面板里试过，等于静默丢数据）。用户改一次赛季/车号，
    名字就会补成「车号-赛季」。
    """
    target = str(season or "").strip()
    return [name for name in vehicle_names()
            if split_vehicle(name)[0] in (target, "")]


def current_vehicle() -> str:
    """当前车辆名；没选车（或名已不存在）返回空串。

    ⚠️ 空串是**正常状态**，不是错误：那时整套旧的三件套参数继续生效，行为与
    加这个功能之前一字不差（见本段开头的铁律）。
    """
    return _load_store()["current"]


def select_vehicle(name: str) -> None:
    """选中一台车。传空串 = 取消选择；传不存在的名字 = 不动（回调里少一层判断）。"""
    store = _load_store()
    target = str(name or "").strip()
    if target and target not in {item["name"] for item in store["items"]}:
        return
    _save_store(store["items"], target)


def save_vehicle(name: str, cells, temps,
                 volt_rows: int | None = None, temp_rows: int | None = None) -> None:
    """存一台车的模组结构（**同名覆盖**，否则追加到末尾）。

    ``cells[i]`` / ``temps[i]`` 是第 i 个模组的电芯数 / 温度采集数，两者长度都
    等于模组个数（不等的话按 ``_equalize`` 补齐）。名字为空直接忽略 —— 没有名字
    的档案没法被选中，存了也只是条垃圾。同一条档案的**位置不变**（覆盖而不是
    删了再追加）：下拉框的排列顺序是用户认位置的一部分，改名/改结构不该让它跳。

    ``volt_rows`` / ``temp_rows``：这台车自己的「电压数据行数 / 温度采集数据行数」
    （0 = 自动）。**None = 不动这一项**（老调用点只改结构，不该把用户配的行数
    抹成 0）；新建档案时 None 就存 0。要单独改行数用 ``set_vehicle_rows``。
    """
    target = str(name or "").strip()
    if not target:
        return
    cells_list = _clamp_list(list(cells or []), _CELL_RANGE) or []
    temps_list = _clamp_list(list(temps or []), _TEMP_RANGE) or []
    cells_list, temps_list = _equalize(cells_list[: _MAX_MODULES],
                                       temps_list[: _MAX_MODULES])
    store = _load_store()
    items = store["items"]
    rows = {}
    if volt_rows is not None:
        rows["volt_rows"] = _clamp_int(volt_rows, _ROWS_RANGE)
    if temp_rows is not None:
        rows["temp_rows"] = _clamp_int(temp_rows, _ROWS_RANGE)
    for item in items:
        if item["name"] == target:
            item["cells"], item["temps"] = cells_list, temps_list
            item.update(rows)
            break
    else:
        entry = {"name": target, "cells": cells_list, "temps": temps_list,
                 "volt_rows": 0, "temp_rows": 0}
        entry.update(rows)
        items.append(entry)
    _save_store(items, store["current"])


def set_vehicle_rows(name: str, volt_rows: int, temp_rows: int) -> None:
    """只改这台车的「电压 / 温度显示行数」，**不动模组结构**（0 = 自动）。

    为什么单独开一个写入口：设置面板里那两个数字框是**改一下立刻落盘**的
    （与逐模组行同一个口径），若复用 ``save_vehicle``，面板就得先把 cells/temps
    读出来再写回去 —— 多一次读、还多一个"读到的不是最新"的窗口。
    """
    target = str(name or "").strip()
    if not target:
        return
    store = _load_store()
    for item in store["items"]:
        if item["name"] == target:
            item["volt_rows"] = _clamp_int(volt_rows, _ROWS_RANGE)
            item["temp_rows"] = _clamp_int(temp_rows, _ROWS_RANGE)
            _save_store(store["items"], store["current"])
            return


def active_row_hints() -> tuple[int, int]:
    """当前车辆的 ``(volt_rows, temp_rows)``；没选车 → ``(0, 0)``（= 自动）。

    与 ``active_profile`` 分开取：主窗口排版时两个都要，但语义不同 —— 前者是
    **显示行数**（0 = 跟随逐模组尺寸），后者是**逐模组列数**。
    """
    store = _load_store()
    current = store["current"]
    if not current:
        return 0, 0
    for item in store["items"]:
        if item["name"] == current:
            return int(item["volt_rows"]), int(item["temp_rows"])
    return 0, 0


def delete_vehicle(name: str) -> None:
    """删掉一台车；删的正好是当前选中的那台 → 顺便把选择清空。

    为什么删当前车要清空而不是"自动选下一台"：选谁开哪台车的电池箱是用户的
    判断，替用户挑一台等于把数据按错误的模组结构排版（这是会看错电池的）。
    """
    target = str(name or "").strip()
    store = _load_store()
    items = [item for item in store["items"] if item["name"] != target]
    if len(items) == len(store["items"]):
        return                                  # 没有这台车，别白写一次注册表
    current = "" if store["current"] == target else store["current"]
    _save_store(items, current)


def rename_vehicle(old: str, new: str) -> bool:
    """改名：成功 True；**重名 / 老名字不存在 / 新名字为空 → False**（一个字不改）。

    重名必须拒绝而不是覆盖：两台同名车在下拉框里长得一样，"我改的是哪台"就
    永远说不清了（覆盖还会顺手毁掉另一台车的结构）。
    """
    source = str(old or "").strip()
    target = str(new or "").strip()
    if not target:
        return False
    store = _load_store()
    names = [item["name"] for item in store["items"]]
    if source not in names:
        return False
    if target != source and target in names:
        return False
    if target == source:
        return True                             # 没改，也算成功（别回滚输入框）
    for item in store["items"]:
        if item["name"] == source:
            item["name"] = target
            break
    current = target if store["current"] == source else store["current"]
    _save_store(store["items"], current)
    return True


def active_profile() -> tuple[list[int], list[int]] | None:
    """当前车辆的逐模组结构 ``(cells, temps)``；**没选车 / 结构为空 → None**。

    这个 None 就是兼容开关：主窗口拿到 None 就走旧的三件套（0 = 自动），
    拿到列表就按列表逐排排（一排 = 一个模组，见 ui_highlight 的
    ``volt_row_sizes`` / ``temp_row_sizes``）。返回副本，调用方随便改。
    """
    store = _load_store()
    current = store["current"]
    if not current:
        return None
    for item in store["items"]:
        if item["name"] == current:
            if not item["cells"]:
                return None                     # 选了车但还没配模组 → 等同没选
            return list(item["cells"]), list(item["temps"])
    return None
