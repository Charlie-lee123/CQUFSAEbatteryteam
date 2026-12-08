"""设置面板。

- **主题模式**：界面默认跟随 Windows，但有时需要固定成某一套（晚上用深色、
  录屏演示时固定浅色）。这是这里最有价值的一项，也是「设置」按钮该有的第一件事。
- **毛玻璃强度**：无级滑杆，同时改模糊半径和面板透明度 —— 往右越糊、越透。
- **界面按钮**：逐个决定哪些**带文字的**控件留在界面上（开关、以及"编码""历史"
  这类标签 + 下拉框的一整行）。

不加用不到的选项 —— 设置项一多，面板本身就成了负担。
「接收区保留行数」原本在这里，后来挪到了右侧「串口配置」栏：它和波特率、校验位
一样是"整机参数"，放在参数栏里跟其它配置挨着更顺手，设置面板只留和外观有关的项。

「界面按钮」这一项的清单由调用方给（``button_specs``），面板自己不认识主窗口。
这样面板能单独构造和测试，也不用跟着主窗口的控件增删一起改。
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QPoint, QRectF, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtNetwork import (
    QNetworkAccessManager,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog,
    QFormLayout, QFrame, QGraphicsBlurEffect, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

import app_log
import customization
from ui_theme import apply_titlebar_theme
from PySide6.QtGui import (
    QColor, QDesktopServices, QFontMetrics, QGuiApplication, QIntValidator,
    QPainterPath,
)
from PySide6.QtCore import QUrl
from ui_controls import (
    ChevronComboBox, ChevronSpinBox, GlassSlider, IconButton, InkButton, Switch,
)
from ui_theme import (
    DEFAULT_GLASS, GAP, GLYPH_ADD, GLYPH_REFRESH, detect_system_scheme, mono_font,
    qcolor, rx_accent, stamp_accent, ui_font,
)

# (显示名, 存进配置的值)
THEME_MODES = (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark"))
# 「定制功能」里那一列数字框的统一宽度。宽到装得下最长的一条（"10000 mV" +
# 左右内边距 + 右侧 chevron ≈ 95px），又不至于让 "7" 这种一位数拖出一大片空框。
# 108 → 100：一位数的"暂停定位行数/行数（最大化）/温度下限"等框不再空一大截
# （用户点名"这个框也大了"）。
SPIN_COLUMN_W = 100
# 无单位的短数字框（电压/温度数据行数、模组个数、暂停定位行数…）：
# 这些值最大 64、最长两位数字，100 的按 suffix 撑宽基准对它们明显过宽
# （用户 2026-11-27：「输入框太大了，可以适当缩小」）。
# ⚠️ 只给**无 suffix** 的 spec 用；有 suffix 的（mV / ℃ / pt / Hz）必须让
#    下面那套"按实测文本撑宽"的逻辑算，压窄会截断单位。
# 定宽依据（2026-11-28 在**真实设置面板**里实测，探针 devtools/_probe_r3b.py）：
# MiSans/12.5 下 "20"/"64" 的 advance = 18px（上一轮记的 34 是拿错环境量的，
# 那是没设 Fusion 时的退化字体），理论需求 = 18 + ARROW_W 22 + TEXT_MARGIN
# 左右 6+4 = 50。取 56 = 需求 + 6px 余量（内层编辑框实宽 34、文字区 24）。
# 用户 2026-11-28「这种还是大了」→ 74 → 66 → 56。
# ⚠️ 下限：selftest「定制功能注册表」按同款公式断言 advance+22+6+4 <= 本值。
SPIN_COMPACT_W = 56
# 「电压数据行数 / 温度采集数据行数」这两个**下拉**（2026-11-29 第七轮：
# 用户截图 #1「这个选择改成下拉的吧，从1开始」）。
# ⛔ 比 SPIN_COMPACT_W 宽一点：那一档是按"两位数 + 箭头"算的，而下拉里
#    「自动」是 2 个全角字（约 25px）+ 右侧 chevron(20) + 左右内边距(8+8)，
#    用 56 会把「自动」裁成「自」。取 76 实测两种内容都完整（见
#    devtools/_probe_g7_gaps.py 改完后的量测）。
# ⚠️ 仍比老的 SPIN_COLUMN_W(100) 窄 24px，不违背"框别太大"的历史口径。
# 2026-11-29 第十一轮（用户截图 #5「我觉得设置界面的宽度还可以继续缩窄」）：
# 76 → **64**。这条是「电压数据行数 / 温度采集数据行数」那一行，而那一行正是
# 全表最宽的两行之一（另一行是「主题 / 界面材质」）—— 两只框各收 12px。
# 64 的依据：最长内容「自动」25 + chevron 20 + 内边距 16 = 61，留 3px 余量；
# ⛔ 别再收：56 会把「自动」裁成「自」（2026-11-29 第七轮实测过）。
ROWS_COMBO_W = 64
# 按钮开关排几列。三列是为了"一屏放完"：
# 两列时最后一行会被滚动区截掉半颗开关，看着像画坏了。
BUTTON_COLUMNS = 4
# 「模组 i」里两个"数量"输入框的宽度。**手动输入**（用户 2026-10-22 明确），
# 所以只要装得下 3 位数 + 内边距。
# 2026-11-29 第六轮（G2「设置边框用不了这么宽」）：64 → 56。
# 2026-11-29 第十一轮：56 → 44 —— 小标签从「电芯数 / 温度数」改回完整的
# 「电芯个数 / 温度采集个数」（用户截图 #3），量词回来了，一行要多占约 45px；
# 这里把两只框各收 12px 顶回去，Module 行才没有变宽。
# 仍装得下 3 位数：12.5pt 下 "999" 实测 27px，44 的内层编辑框实宽约 32。
# ⛔ 别再往下收：40 以下 "999" 会贴住圆角描边。
MODULE_INPUT_W = 44
# 逐模组行三处缝隙的 stretch 权重（见 `_rebuild_module_rows`）：
#   余量 166 分给 (g−10) + g + g ⇒ g≈59；行首那枚要少 `_MERGE_GAP`(10) 份。
_ROW_GAP_WEIGHT = 59
# 独立下拉框（编码 / 蓝牙…）的宽度上限：**按内容定宽**，不再拉满整列。
# 这些框里的值都很短（"utf-8"），铺满整行只会让人觉得空。
FIELD_W = 210
# 设置面板里**所有下拉框**统一的宽度（主题 / 界面材质 / 开屏动画 / SOC 数据来源 /
# 历史数据采样间隔）。用户 2026-11-21 截图点名：「请把框的宽度缩小，而且要对齐」——
# 当时主题与界面材质是 FIELD_W(210)、开屏动画因为"按最长条目 +80"被撑到 233，
# 三只框右缘差 23px，材质强度那一行的滑杆更是一路顶到 490。
# 定宽依据（按**产品字号 ui_font(12.5)** 实测，2026-11-28 复核）：
# 下拉框自身 chrome=42（边框 2 + 左内边距 8 + 右内边距 8 + 箭头区 20），
# 最长条目是「自定义文件…」97px → 完整显示需 139，取 142 留 3.7px 余量。
# ⛔ 别再往小里调：更小的唯一办法是再改文案（「无（直接进入）」在 12.5pt 下
#    要 167px，2026-11-26 已按用户口径改成「无动画」=51px）。
# ⚠️ 别再改回"按最长条目算"：那套算法只要换一条文案整组框就跟着变宽变窄，
#    永远对不齐。
COMBO_W = 142
# 「主题 / 界面材质」两只下拉框的窄版宽度（用户 2026-11-28「五个框太大」）。
# ⛔ 不动 COMBO_W：开屏动画最长条目「自定义文件…」实测 97px（总宽需 ≥139），
#    跟主题/材质一起收窄会截断；开屏动画继续用 COMBO_W。
# 110：最长条目「液态玻璃」68px + chrome 42 = 110，内容区恰好 68（余量 0 会被
# 截在圆角里，取 110 时实测内容区 72、余量 4 —— 与上一轮同口径）。
APPEARANCE_COMBO_W = 110
# ⛔ 2026-11-29 第六轮**已废弃**：用户截图「这个十秒这个的框做得和上面这个
#    一样大吧」—— 它上方是「温度范围」的 "0 °C" 框（ChevronSpinBox，宽 = 运行时
#    实测的 _spin_w）。写死 90 与 112 差 22px，同列两支框一窄一宽太扎眼。
#    现在 history_interval 直接 `setFixedWidth(_spin_w)` —— **宽度同源**，
#    上面那排数字框随字体/缩放变化时这一支自动跟上，永不漂移。
# ⚠️ 本常量保留只为兼容老探针/验签脚本读它与 od165~od168 的历史值对比；
#    **产品代码不许再用它**（再写死就回到"同列不等宽"的老问题）。
HISTORY_INTERVAL_W = 90
# 「本地 / 主控」两字短选项下拉专用宽度（SOC 数据来源 / 总电压来源）。
# 用户 2026-11-27 截图点名「像这些地方框用不到那么大的就把框长度缩小」——
# 这两只框里只有「本地」「主控」两个字，铺满 COMBO_W(152) 空一大截。
# 12.5pt 下两字 ≈34px + chrome 42 = 76px，取 80 留 4px（用户 2026-11-28
# 又点名框太大，96 → 86 → 80）。
# ⛔ 只收窄这两只，**不动 COMBO_W**：开屏动画里最长条目
#    「自定义文件…」要 139px，缩了会被截（见上面 COMBO_W 的定宽依据）。
SHORT_CHOICE_W = 80
# ⛔ 这里**没有**「材质效果整行宽」常量（原 GLASS_ROW_W = 176，2026-11-27 废除）。
# 固定值一出现就必然跟别的控件漂移：2026-11-21 曾要求整行与下拉框同宽 → 收到 176
# 比下拉栏窄一大截；2026-11-26 又要求「别跟着下拉框缩」。现在的口径是**结构同源**：
# 材质效果行与「动画帧率」行都用 stretch=1 的滑杆 + 同宽数值标签，
# 于是两根滑杆宽度恒等、右端天然对齐（用户 2026-11-27：「弄得和动画帧率的一样长」）。
# 要调宽度请改那两行的**结构**，别再引入新的固定行宽。
# 2026-11-28 用户「这个长条还是不够长，离数字那么远」：标签 56→48、间距 10→4。
# 两行必须同源，因此抽成常量 —— 任何一处写死都会打破「两根滑杆等长」。
# 48 装得下最长的 "240 Hz"(45px)，留 3px。
_SLIDER_LBL_W = 48
_SLIDER_GAP = 4
# 「行标签 → 它右边第一个控件」的间距，**全表唯一口径**（2026-11-29 第六轮）。
#
# 用户截图 #3「像这样同一行左侧的文字和右侧的框之间的间隔要相同」量的是：
#   · SOC 数据来源（表单行标签）→ [主控]  = 80px
#   · 总电压来源（合并行内小标签）→ [本地] = 24px
# 差 3.3 倍。根因是合并行曾在成员中点插 stretch，把第一个框推到了容器中部。
#
# 现在两处**引用同一个常量**：
#   · `QFormLayout.setHorizontalSpacing(_MERGE_GAP)` —— 行标签到字段列
#   · 合并行的外层 `_h.setSpacing(_MERGE_GAP)` 与子组内 `_cl.setSpacing(...)`
# 于是"行标签→首控件"和"组内小标签→控件"恒等，改一处两处同时生效。
# ⛔ 别再给二者写两套数字：那正是这轮要修的病根。
_MERGE_GAP = 10
# 「数字框 → 它的单位小字」的间距（2026-11-29 第十轮）。
# ⛔ 与 `_MERGE_GAP` 分开：单位是贴在数字上的**后缀**，不是另一个控件。
#    用 10 会让「2500 mV」读成「2500    mV」；4 是"贴着但不粘连"的最小可读值
#    （实测 10.5pt 下 mV 的 m 左缘离框 4px 仍分得清）。
_UNIT_GAP = 4
# 面板整体的**兜底下限**（真正的宽度按内容算，见 __init__ 末尾那行）。
# ⚠️ 不能再往下调：body 的最小宽由"最宽标签 187 + 18 + 最宽字段 362"决定，
# 把下限设到 body 之下没用（内容仍然要那么宽），只会让面板在窄屏上被裁。
PANEL_MIN_W = 470
# 「赛季」年份下拉的宽度：4 位数 + 内边距 + 右侧 chevron。
# ⚠️ 78 是**截断**过的宽度（实测内容区只剩 36px，装 "2026" 的 37px 刚好差 1px，
#    用户 2026-11-27 截图「2026 要显示完全啊」）。按实测重算：
#    文字 37 + chrome 42 = 79 → 取 82 留 3px
#    （2026-11-28 用户「五个框太大」+ 收 chrome，从 92 → 88 → 82）。
SEASON_SPIN_W = 82
# 赛季下拉的年份候选范围（用户 2026-11-27：「这个赛季从2026开始，到2030就可以了」）。
# ⛔ 曾经是 2000~2100（101 项，弹层要滚很久）；现在只覆盖车队在用的年份区间。
#    老档案里若存着范围外的年份（如 E74-2019），_sync_vehicle_rows_impl 会按
#    SEASON_MIN/MAX 夹进来 —— 夹不进去就退回当前年份，不会崩。
SEASON_MIN_YEAR = 2026
SEASON_MAX_YEAR = 2030
# 车辆那一排里的「模组数」框宽：两颗数字（上限 64）+ 内边距。
# ⚠️ 上限 64 只有两位数的空间，chevron 已隐藏（set_arrows_visible(False)），
#    框里只有居中的数字 —— 86 对"5"整整空一大截，压到 72 刚好不挤（用户点名"框太大"）。
# 2026-11-29 第十轮（用户截图 #1「我觉得设置界面的宽度还能降」）：72 → **56**。
# ⚠️ 依据：注册表里这个值上限 64（两位），12.5pt 下 "64" 实测 advance=14，
#    无箭头框的宽度需求 = 14 + 左右内边距 12 + 边框 2 ≈ 28，56 有 28px 富余
#    （内层编辑框实宽 44，居中摆一个两位数绰绰有余）。
# ⚠️ 与 SPIN_COMPACT_W(56) 同档不是巧合：两者都是"无箭头 + 最多两位"的短数字框，
#    同档才能让选车行和下面那些计数框右缘观感一致。
# 2026-11-29 第十一轮（用户截图 #5「还可以继续缩窄」）：56 → **46**。
# 选车行（赛季/车号/模组数）是全表最宽的**跨列行**，它是面板宽度的最后一道闸；
# 这条框收 10px 直接让出来。46 内层编辑框实宽约 34，"64"（14px）居中绰绰有余。
MODULE_COUNT_W = 46
# 车辆那一排里的「车号」框宽（可编辑下拉）。2026-11-29 第六轮（G2）新引入。
#
# ⛔ 为什么要**定宽**而不是交给 sizeHint：可编辑 QComboBox 的 sizeHint 按
#    「最宽条目 + chrome」算 = 100，而 minimumSizeHint 只有 1（minWidth(1)），
#    **虚高 99px**。QHBoxLayout 的 sizeHint 是逐项相加，于是整个选车行虚报到
#    478，QDialog 打开时按 layout().sizeHint() 定宽 → 面板被撑到 538。
#    实测（devtools/_probe_g2_vehrow.py）证明这条虚账是当时面板最宽的来源。
# 真实需求 = 车号 3~4 字符（"E74"/"E74A"）+ chrome 42 ≈ 71，取 84 留余量
# （"（未选择）"这种最长条目在 84 宽下会省略号截断，但它只在没车时才出现，
#  且完整含义在同一行的 tooltip 和下面的下拉里 —— 用户已知情）。
# 2026-11-29 第十轮（用户截图 #1「我觉得设置界面的宽度还能降」）：84 → **74**。
# ⚠️ 依据：车号最长 4 字符（"E74A"）advance=29，可编辑下拉 chrome ≈ 45 →
#    需求 74，正好放下；再窄 "E74A" 会进省略号。
# ⛔ 别再往下压：它是**可编辑**框，用户要能看清自己打的车号。
# 2026-11-30（用户截图 #2「这个未选择也给我显示完全啊」）：74 → **86**。
#   车号框是可编辑下拉，编辑区实宽 = 框宽 − chrome(27)。74 时编辑区 47px，
#   而「未选择」3 个中文字 advance=51px → 被截成「未选」。86 时编辑区 59px，
#   完整放下。⛔ 面板最小宽由四列开关网格(503)决定，这一行加 12px 不顶宽。
_VEHICLE_NUMBER_W = 86
# InkButton 的宽度算法（见 ui_controls.InkButton._apply_size_hint）：文字宽 + 44。
# 这里要"几颗按钮同宽"，就照同一条公式取最大那张 —— 各按自己文字长短长宽的话，
# 一排放四颗就是四个不同宽度（用户点名的"等宽对齐"就没了）。
_INK_PAD = 44


def _equalize_buttons(buttons, extra_texts=(), pad: int | None = None) -> int:
    """把一排按钮锁成同一宽度（取最大者），返回该宽度。

    ``extra_texts`` 是**运行时会临时印在按钮上**的文字（"✓ 123 行" / "✓ +2 台"
    这类原地反馈）：必须一起算进来。否则反馈一长，``InkButton.setText`` 里的
    ``setMinimumSize`` 会把那一颗顶宽 —— 一排里瞬间不等宽，对齐当场破掉。

    ``pad`` 覆盖内边距：默认走 ``_INK_PAD``(44)；**日志那四颗**要在一排里
    塞进窄面板，单独收成 16（见 _build_log_section）。⚠️ 必须与每颗
    ``InkButton(pad=...)`` 一致，否则 setText 重算时会顶开等宽。
    """
    live = [button for button in buttons if button is not None]
    if not live:
        return 0
    metrics = QFontMetrics(live[0].font())
    texts = [button.text() for button in live] + [str(text) for text in extra_texts]
    width = max(metrics.horizontalAdvance(text) for text in texts) + (
        _INK_PAD if pad is None else pad)
    for button in live:
        button.setFixedWidth(width)
    return width


class _PathLabel(QLabel):
    """路径标签：**一行放得下就一行，放不下折成两行**，第二行再放不下才省略。

    三次口径（别再翻回去，每一条都是用户当面定的）：
      · 2026-11-01 一轮「设置里面的地址要显示完全」→ 完整路径 + 自动换行；
      · 2026-11-01 二轮「这个地址要显示成一排」→ 单行 + **中间**省略；
      · 2026-11-29 第十一轮「这些链接要显示完全，显示不下的可以显示两行」
        → **完整显示**，允许折到两行；只有连两行也放不下时，才在第二行尾部
        用「…」收口（免得路径长到三四行把面板撑高）。
    三处路径标签（日志 / 会话数据库 / 接收历史）统一用它，观感一致。
    文字可选中复制，完整路径另存在 tooltip 里。

    ⛔ 别改用 ``setWordWrap(True)``：
      1) QLabel 会折成 3 行以上（长路径没有空格，靠的是"整词放不下就断字"），
         面板高度跟着乱跳；
      2) 它的 ``minimumSizeHint`` 会变成"最长不可断片段"——对路径就是**整条**，
         反过来把面板顶宽（2026-11-01 踩过，横向滚动条是关的 → 右半边被裁）。
    这里自己按实测宽度切行：优先切在反斜杠后面（路径语义完整），
    高度固定 ≤ 2 行，``sizeHint`` 宽度恒为 240 不参与撑宽。
    """

    # 最多显示几行（用户口径"显示不下的可以显示两行"）
    MAX_LINES = 2
    # sizeHint 的占位宽度：只要是个"典型值"，别把整条路径带进布局
    HINT_W = 240

    def __init__(self, text: str, font=None) -> None:
        super().__init__(text)
        self._full = text
        if font is not None:
            self.setFont(font)
        self.setWordWrap(False)          # 换行由 _refit 自己插 "\n"
        self.setMinimumWidth(1)
        # 宽度完全交给布局：Ignored 让 sizeHint 不参与拉伸分配
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip(text)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)

    # -- 尺寸：别把整条路径的宽度带进布局 --------------------------------
    def sizeHint(self) -> QSize:                      # noqa: N802 (Qt 命名)
        # 高度取 QLabel 自己的（文本里带 "\n" 时会自动报两行高）
        return QSize(self.HINT_W, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:               # noqa: N802 (Qt 命名)
        # ⛔ 给 1px 允许压缩：不覆写的话 minimumSizeHint = 整条文本宽，
        #    布局压不窄它，超出部分被父容器**硬裁**（2026-11-01 用户截图：
        #    接收历史路径末尾 ".lo" 被切、且没有省略号）。
        return QSize(1, super().minimumSizeHint().height())

    # -- 文本：外部改文本（换车号 / 换目录）也要重新折行 ------------------
    def setText(self, text: str) -> None:
        self._full = text or ""
        self.setToolTip(self._full)
        self._refit()

    def _break_point(self, fm: QFontMetrics, text: str, avail: int) -> int:
        """返回第一行该切在哪个下标：能放下的最长前缀，且尽量落在 "\\" 之后。"""
        lo, hi = 1, len(text)
        while lo < hi:                       # 二分：最长的"宽度 <= avail"前缀
            mid = (lo + hi + 1) // 2
            if fm.horizontalAdvance(text[:mid]) <= avail:
                lo = mid
            else:
                hi = mid - 1
        cut = lo
        # 往前找一个反斜杠（目录边界），但最多回退到 55% 处 —— 退太多第一行太空。
        floor = max(1, int(cut * 0.55))
        slash = text.rfind("\\", floor, cut)
        if slash > 0:
            cut = slash + 1
        return cut

    def _refit(self) -> None:
        fm = QFontMetrics(self.font())
        avail = max(24, self.width())
        full = self._full
        if not full:
            text = ""
        elif fm.horizontalAdvance(full) <= avail:
            text = full
        else:
            cut = self._break_point(fm, full, avail)
            head = full[:cut]
            tail = full[cut:]
            # 第二行还放不下 → 尾部省略（此时是全路径的第 2 行，仍比中间省略好读）
            tail = fm.elidedText(tail, Qt.TextElideMode.ElideRight, avail)
            text = head + "\n" + tail
        # ⛔ 必须比对后再写：setText 会触发 updateGeometry → 父布局重排 →
        #    又回到 resizeEvent。文本没变就不碰，循环自然停下。
        if text != QLabel.text(self):
            QLabel.setText(self, text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refit()


class _ButtonGrid(QWidget):
    """「界面按钮」区的开关网格：**列数随可用宽度自适应**（4 → 3 → 2）。

    2026-11-29 第六轮（用户截图 #2「现在的设置边框也用不了这么宽吧」）：
    这张网格曾是**整张面板宽度的唯一决定者** —— 4 列 × 最宽开关(125/110/110/110)
    + 3 × 列距(16) = **503px**，而同一张表单里其它所有行只需要 480，
    ``body.minimumSizeHint()`` 因此被它顶到 515，面板最小宽 → 573，
    面板右侧于是出现大片空白（其余各列都够不着那么右）。

    ⛔ 只调列距治不了：实测 16→10 仅省 18px（503→485）。
    ⛔⛔ **只把 minimumSizeHint/sizeHint 改小更不行** —— 那是本轮踩过的坑：
       报 2 列的需求（251）之后面板确实变窄了，但网格仍按 **4 列**排布，
       4 列真实需求 503 > 实际拿到的 462，QGridLayout 只能把每列压到 103，
       于是在 18 颗开关里有 **10 颗被压得低于 minimumSizeHint**、文字被裁
       （实测 devtools/_probe_g2_gridclip.py）。**"允许变窄"和"真的重排"是两件事。**

    现在的做法：**按自己实际拿到的宽度决定列数**（``_fit_columns``），再照那个
    列数真正重排（``_relayout``）。于是
      · 面板够宽 → 4 列（与旧观感一致）
      · 面板被内容收窄 → 自动落成 3 列或 2 列，每列都按最多那一颗算宽，
        **不裁任何文字**（只是区域变长，可以滚）。
    ``minimumSizeHint`` / ``sizeHint`` 都按 MIN_COLUMNS(2) 报，所以网格不再
    反过来把面板顶宽；面板宽度由其余内容决定。

    ⛔ 别把下限压到 1 列：那会让面板窄到 300 出头时开关挤成一列，一屏滚很久
       —— 2 列是"还能读"的下限。
    ⛔ 分组标题（QGridLayout 里跨 BUTTON_COLUMNS 列那几条）不受列数变化影响：
       它们只是"这一组的名字"，跨几列都读得通，重排时整行跨满即可。
    """

    # 被压缩时仍然保证的列数（见上面的说明）
    MIN_COLUMNS = 2
    # 列数上限（= 原来的固定排布）
    MAX_COLUMNS = BUTTON_COLUMNS
    # 每列在"本列最宽那颗开关"的需求之外再补的余量。
    #
    # ⛔ 2026-11-29 第十一轮：6 → **0**。文字改回左对齐后，"最宽那颗"的
    #    「文字右缘 → 轨道左缘」= GAP_PX(10) + SLACK；SLACK=6 会让最宽的那颗
    #    也有 16px，短的一路涨到 16+Δ。归零之后最宽那颗正好 10px，
    #    整列只多出 Δ（本列最宽 − 本项，实测 ≤ 33px）。
    #    列与列之间的呼吸由 `grid.setHorizontalSpacing(16)` 负责，不靠这里。
    COLUMN_SLACK = 0

    def __init__(self, groups: dict[str, list[tuple[str, str]]]) -> None:
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(9)
        self._grid = grid
        self.switches: dict[str, Switch] = {}
        # 2026-11-30（用户第五张截图「字数多的往左边的几列放，每一行从左往右
        # 字数逐渐减小」）：**每组内部**按字数降序重排（保留三个组小标题，
        # 用户没要求删它们）。Python 的 sorted 稳定：同字数沿用 specs 原顺序。
        # ⚠️ 字数口径 = 去掉空格后的字符数（"HEX 显示"算 4 不是 6）——
        #    截图里首行「显示时间戳(5) / HEX 显示(4) / 编码(2)」正是这个口径；
        #    按 fontMetrics 的 advance 排会把「HEX 显示」排到「显示时间戳」
        #    后面（75 vs 60），与用户截图里的顺序反着。
        # ⛔ 不跨组全局重排：那样「接收区/发送区/串口设置」三个小标题就失去
        #    意义，用户只要求"每一行"递减，没要求拆散分组。
        # ⚠️ 字数相同时（"显示时间戳" / "HEX 显示" 都算 5 字）用文字实际
        #    宽度做**次级**排序 —— 中文每字比拉丁字母宽，"显示时间戳"的
        #    advance 75 > "HEX 显示" 的 60，按字数并列时长的该在左边。
        #    这里用字符数当主键、字面量长度当次序的替身（中文按字符 ≈ 等宽），
        #    精确宽度在下面用 QFontMetrics 补足。
        def _order(pair):
            label = pair[1]
            return (-len(label.replace(" ", "")),
                    -sum(2 if ord(c) > 127 else 1 for c in label))

        self._groups = {
            group: sorted(items, key=_order) for group, items in groups.items()
        }
        # 分组标题**预先建好并留住引用**：⛔ 别在 _relayout 里 new QLabel ——
        # 第一次重排时父控件已经 visible，新建的 QLabel 不会自动 show，
        # 结果是标题行占着高度却一片空白（本轮实测踩过）。
        self._tags: dict[str, QLabel] = {}
        for group in groups:
            tag = QLabel(group)
            tag.setObjectName("groupCaption")
            tag.setFont(ui_font(10.5))
            self._tags[group] = tag
        # 记住当前实际排了几列，避免 resize 时无谓重建
        self._columns = 0

        for group, items in groups.items():
            for key, label in items:
                toggle = Switch(label)
                toggle.setFont(ui_font(11.0))
                # 2026-11-29 用户「这些文字和开关位置换一下」：这一区的开关原本
                # 是**轨道在左、文字在右**（Switch 的默认口径），与上面「定制
                # 功能」各行的「文字在左、控件在右」正好相反，两片区域并排看
                # 就是两个方向。换成文字在左、轨道在右后，整张面板的"文字在前"
                # 读法才统一。
                # ⛔ sizeHint / paintEvent / hitButton 三处都按 _text_first 现算，
                #    这里只调开关、不另写几何（见 ui_controls.Switch 的说明）。
                toggle.set_text_first(True)
                # 2026-11-29 第六轮续（用户图 2「让按钮对齐」）：轨道贴控件右缘。
                # ⛔ 之前轨道跟在文字后面 → 同一列里「显示时间戳」轨道在 85、
                #    「HEX 发送」在 70、「历史」在 40，差 45px，看着就是没对齐。
                #    贴右缘后同一列（控件同宽）的轨道位置必然一致。
                toggle.set_track_right(True)
                self.switches[key] = toggle
        self._relayout(self.MAX_COLUMNS)
        # 初始列数按 MAX_COLUMNS 报高度，等第一次 resizeEvent 拿到真实宽度后再收敛
        self._columns = self.MAX_COLUMNS

    # ---------------------------------------------------------------- 排布
    def _relayout(self, columns: int) -> None:
        """按 ``columns`` 列把全部开关（含分组标题）重新排一遍。"""
        columns = max(self.MIN_COLUMNS, min(self.MAX_COLUMNS, columns))
        if columns == self._columns:
            self._apply_column_stretch(columns)
            return
        self._columns = columns
        grid = self._grid
        while grid.count():
            grid.takeAt(0)
        row = 0
        for group, items in self._groups.items():
            # 分组标题整行跨满（跨几列都读得通，见类注释）
            grid.addWidget(self._tags[group], row, 0, 1, columns)
            row += 1
            # 用户 2026-12-01（截图 5）：**按列优先**填充——每组 items 已按字数
            # 降序，令 rows_per_col = ceil(len(items)/columns)，再把 index 映射成
            # row = index % rows_per_col、col = index // rows_per_col。于是第一列
            # 收下字数最多的那批、最右列是字数最少的，符合"左边列字数最多、
            # 越往右越少"（原 row-major 逐行填会造成左右列字数交错）。
            # ⛔ 不跨组全局重排：每组独立算 rows_per_col，三个组小标题保留。
            rows_per_col = max(1, (len(items) + columns - 1) // columns)
            for index, (key, _label) in enumerate(items):
                grid.addWidget(self.switches[key],
                               row + index % rows_per_col,
                               index // rows_per_col)
            row += rows_per_col
        # 余量**全部丢给末尾空列**（真实列不吃 stretch），并给每列钉上它
        # **真正需要的**最小宽。
        #
        # ⛔⛔ 2026-11-29 第十轮（用户截图 #4「就算要对齐，这些开关距离字符还是
        #    有点远了」）：上一轮"每列都吃 stretch"会把列宽拉满可用宽
        #    （面板 532 时列宽 147），而列内最宽的那颗只要 125 —— 多出的 22px
        #    全变成「文字 → 轨道」的空白，文字越短越明显
        #    （实测「显示时间戳」32px、「历史」/「编码」77px、「DLC」81px）。
        #    现在列宽就是该列的**真实需求**（最宽那颗的 minimumSizeHint）。
        # ⚠️ 2026-11-29 第十一轮（用户截图 #7「这些字还是要左端对齐的」）：
        #    文字从"右对齐到轨道左缘"改回**左对齐到列左缘** —— 同列左缘成一条
        #    线；轨道仍贴右缘（列宽固定 ⇒ 轨道位置固定 ⇒ 列内对齐）。
        #    代价是「文字右缘 → 轨道左缘」= GAP + Δ（Δ = 本列最宽 − 本项），
        #    这是"左缘齐 + 轨道齐"的必然结果，见 Switch._text_area 的定案说明。
        # ⚠️ 网格本身仍铺满整行（form.addRow 跨列），所以余量必须有去处：
        #    末尾那个 `columns` 列 stretch=1 把它吃掉，真实列一律 0。
        self._apply_column_stretch(columns)

    def _apply_column_stretch(self, columns: int) -> None:
        """把真实列钉成"各自需要的宽度"，余量全部让给末尾空列。

        抽成独立方法是为了让"列数没变、只是宽度变了"这条路径也重设 ——
        ``_relayout`` 在列数相同时会提前返回，光把逻辑写在它里面会漏掉。

        ⛔ 2026-11-29 第十轮：这里从"每列等 stretch"改成"真实列全 0 +
        按需求定最小宽"（见 ``_relayout`` 里那段说明）。列宽一旦被拉满，
        同列里越短的文字离轨道就越远，正是用户截图 #4 抱怨的病。
        ⚠️ 末尾那一列（索引 = ``columns``）同时给 stretch=1 和最小宽 0：
           它是"空列"，专门吃网格铺满整行后剩下的余量。
        """
        grid = self._grid
        per_col = self._column_widths(columns)
        for col in range(self.MAX_COLUMNS + 1):
            grid.setColumnStretch(col, 1 if col == columns else 0)
            grid.setColumnMinimumWidth(col, per_col.get(col, 0))

    def _fit_columns(self, width: int) -> int:
        """在 ``width`` 宽度内最多能完整排下几列（不裁任何开关）。"""
        used = 0
        best = self.MIN_COLUMNS
        for columns in range(1, self.MAX_COLUMNS + 1):
            demand = self._column_demand(columns)
            if demand <= width:
                best = columns
            used = demand
        _ = used
        return best

    def _column_widths(self, columns: int) -> dict[int, int]:
        """每列**真正需要**的宽度 = 该列最宽那颗开关的 minimumSizeHint + SLACK。

        与 ``_column_demand`` 同一套口径（后者只是把它加起来），
        抽成方法是因为 ``_relayout`` 要按列钉 ``setColumnMinimumWidth``。
        """
        widths: dict[int, int] = {}
        groups = list(self._groups.values())
        for col in range(columns):
            widest = 0
            for items in groups:
                # 与 _relayout 同一套 column-major 口径：每组独立算 rows_per_col，
                # 列号 = index // rows_per_col（不再是 index % columns）。否则列宽
                # 按错列取最宽，短文字列会被撑宽/长文字列被裁。
                rows_per_col = max(1, (len(items) + columns - 1) // columns)
                for index, (key, _label) in enumerate(items):
                    if index // rows_per_col != col:
                        continue
                    toggle = self.switches.get(key)
                    if toggle is not None:
                        widest = max(widest,
                                     toggle.minimumSizeHint().width())
            if widest > 0:
                widest += self.COLUMN_SLACK
            widths[col] = widest
        return widths

    def _column_demand(self, columns: int) -> int:
        """``columns`` 列时需要的宽度：每列取最宽开关之和 + 列距。

        ⚠️ 2026-11-29 第六轮续：开关改成 `set_track_right(True)` 后，控件宽度
        必须**至少** = 文字自然宽 + GAP + 轨道宽，否则文字会被省略号裁掉
        （`Switch._display_text` 会 ElideRight）。所以这里用
        ``minimumSizeHint().width()`` —— 它正好是这个值（见 Switch.sizeHint）。
        """
        total = 0
        spacing = self._grid.horizontalSpacing()
        groups = list(self._groups.values())
        for col in range(columns):
            widest = 0
            for items in groups:
                # 同 _column_widths：column-major 列号 = index // rows_per_col，
                # 每组独立算 rows_per_col。三处口径必须一致，否则列宽算错裁字。
                rows_per_col = max(1, (len(items) + columns - 1) // columns)
                for index, (key, _label) in enumerate(items):
                    if index // rows_per_col != col:
                        continue
                    toggle = self.switches.get(key)
                    if toggle is not None:
                        widest = max(widest,
                                     toggle.minimumSizeHint().width())
            if widest > 0:
                widest += self.COLUMN_SLACK
            total += widest
        return total + spacing * max(0, columns - 1)

    # ---------------------------------------------------------------- 尺寸
    def minimumSizeHint(self) -> QSize:              # noqa: N802 (Qt 命名)
        # 2026-11-30（用户第四张截图「这个设置界面宽度拉到刚好显示一行四个
        # 就可以了」）：从 MIN_COLUMNS(2) 改为 **MAX_COLUMNS(4)** ——
        #   面板宽度下限 = 四颗一行的真实需求（实测 503px），网格不再被压到
        #   3 列。用户这次明确"一行四个"，覆盖了第十一轮"面板还能更窄"的口径。
        #   ⚠️ 只改这里不改 _fit_columns：面板拿到 503 → 自适应算出 4 列；
        #      用户拖窄窗口时仍会被 minimumSizeHint 钉在 4 列需求处（拖不窄）。
        # ⚠️ 高度按**当前实际列数**算：列数一变行数就变（4 列 6 行、
        #    3 列 8 行、2 列 11 行）。用基类高度会截掉后半截开关。
        width = self._column_demand(self.MAX_COLUMNS)
        return QSize(width, self._height_for(self._columns or self.MAX_COLUMNS))

    def sizeHint(self) -> QSize:                     # noqa: N802 (Qt 命名)
        """⛔⛔ **必须也覆写**，否则前面的 minimumSizeHint 白改。

        2026-11-29 第六轮实测：只覆写 minimumSizeHint 时，``sizeHint`` 仍是
        基类按**满 4 列**算出来的 503，而 ``QDialog`` 打开时用的正是
        ``layout().sizeHint()`` —— 面板照样被撑到 538，网格右边那一大片空白
        一点没少（用户截图 #2 抱怨的正是这个）。

        现在两处都报 MIN_COLUMNS(2) 列的需求（251）。面板由**其余内容**决定
        宽度，网格再按拿到的宽度用 ``_fit_columns`` 落成实际列数，
        高度按那个列数算。
        """
        width = self._column_demand(self.MAX_COLUMNS)   # 2026-11-30：同 minimumSizeHint
        return QSize(width, self._height_for(self._columns or self.MAX_COLUMNS))

    def _height_for(self, columns: int) -> int:
        """按 ``columns`` 列排下来，整个网格该有多高。

        ⛔ 不要自己按 ``行数 × 行高`` 估：分组标题是 10.5pt、开关是 11pt，
           两者行高不同（实测标题行 21、开关行 29），统一按最高行算会给每条
           标题下面白塞 8px，整块区域凭空长高 50+ px（本轮踩过）。
           直接问网格：``_relayout`` 之后 ``_grid`` 的排布就是 ``columns`` 列
           时的真实结构，它的 sizeHint 高度天然分毫不差。
        """
        if columns == self._columns:
            return self._grid.sizeHint().height()
        # 极少走这里（列数还没落定）：按分组结构粗算一个安全值，宁高不矮
        rows = 0
        for items in self._groups.values():
            rows += 1 + (len(items) + columns - 1) // columns
        return rows * self._row_height()

    def _row_height(self) -> int:
        """单行高度 = 最高那颗开关的 sizeHint 高（分组标题更矮，忽略）。"""
        tallest = 0
        for toggle in self.switches.values():
            tallest = max(tallest, toggle.sizeHint().height())
        if tallest <= 0:
            tallest = self._grid.verticalSpacing()
        return tallest

    def resizeEvent(self, event) -> None:            # noqa: N802 (Qt 命名)
        super().resizeEvent(event)
        # 宽度变了 → 重新决定列数（列数没变时 _relayout 直接返回，无开销）
        # ⛔ 只在**已经有宽度**时重排：构造期 resizeEvent 可能带着 0 宽进来，
        #    那会把列数误判成下限、并把 heightForWidth 一起带偏（本轮踩过）。
        if self.width() > 0:
            self._relayout(self._fit_columns(self.width()))


def _import_summary(result) -> tuple[int, str]:
    """``vehicle_share`` 的导入结果 → （变更台数, 一句话说明）。

    真实返回是 ``{"added", "updated", "skipped", "errors"}``（见
    ``vehicle_share.import_payload``）；同名 = 更新、不同名 = 新增，所以
    "动了多少台" = added + updated。**errors 里的那句人话**直接拿来当失败原因 ——
    那个模块把"文件读不了/JSON 坏了/包是空的"都翻译好了，这里不再自己判。
    """
    if not isinstance(result, dict):
        return 0, ""
    added = int(result.get("added") or 0)
    updated = int(result.get("updated") or 0)
    errors = [str(item) for item in (result.get("errors") or []) if str(item)]
    if added and updated:
        note = f"新增 {added}、更新 {updated}"
    elif updated:
        note = f"更新 {updated} 台"
    elif added:
        note = f"新增 {added} 台"
    else:
        note = errors[0] if errors else ""
    return added + updated, note


def _pack_text(entry) -> tuple[str, str]:
    """远程清单条目 → （一行文字「名称 · N 模组 · 备注」，tooltip）。

    条目形状由 ``vehicle_share._index_items`` 归一过：
    ``{"name", "file", "modules", "note"}``。这里仍然逐个键**软取**（缺字段就
    少一段，而不是整行变成 "（未命名）"）：索引是仓库里的 json，队友手改过也
    不该让清单变成一片空白。
    """
    if isinstance(entry, dict):
        name = str(entry.get("name") or entry.get("file") or "（未命名）")
        parts = [name]
        try:
            modules = int(entry.get("modules") or 0)
        except (TypeError, ValueError):
            modules = 0
        if modules > 0:
            parts.append(f"{modules} 模组")
        note = str(entry.get("note") or "").strip()
        if note:
            parts.append(note)          # 来源/说明：索引里能给的都摊在一行里
        tip_lines = []
        if entry.get("file"):
            tip_lines.append(f"文件：{entry.get('file')}")
        if note:
            tip_lines.append(f"说明：{note}")
        return " · ".join(parts), "\n".join(tip_lines) or " · ".join(parts)
    return str(entry), str(entry)


def _vehicle_doc(names) -> dict:
    """挑几台车 → 一个可上传的文档（结构由 ``vehicle_share.export_payload`` 定）。

    优先用模块自己的打包函数（它才知道远端认什么格式：schema / app /
    exported_at / vehicles）；没有就退回 ``{"vehicles": [...]}`` —— 与本机
    ``customization.vehicles()`` 同形。
    """
    share = _vehicle_share_module()
    builder = getattr(share, "export_payload", None) if share else None
    if callable(builder):
        return builder(list(names))
    wanted = set(names)
    items = [item for item in customization.vehicles() if item["name"] in wanted]
    return {"vehicles": items}


def _vehicle_share_module():
    """惰性取 ``vehicle_share``；没落地（ImportError）就返回 None。

    它是**新模块**，可能比本文件晚到 —— 面板不能因为"还没写完"就整块崩掉，
    所以调用方一律先拿到 None 检查，再给按钮置灰 + tooltip 说明。
    """
    try:
        import vehicle_share
    except ImportError:
        return None
    return vehicle_share


def _popup_open() -> bool:
    """当前有没有**下拉弹层**正开着（车号 / 赛季 / 编码…任何一个都算）。

    ⛔⛔⛔ 第 18 次报障「动画运行的时候背景还有残留动画」的根治点之一。

    弹层是**独立顶层窗**（``Qt.WindowType.Popup``），它不在数据区的父链上，
    ``_veh_start()`` 从 ``self.form.parentWidget()`` 往上找一辈子也看不见它。
    于是这条路径漏了：**弹层仍然开着**的时候用户在弹层里点 × 删车 / 改模组数 /
    点「刷新」重建档案 —— 这些都直接调 ``_veh_start()``，转场照常跑 1.5 秒，
    于是弹层下面的车号数据区还在糊着。屏幕上就是「下拉还没关，背景自己在动」。
    （不是「点选」那条路：点选会先关弹层，``showPopup`` 首句已把转场收掉。）

    ⛔ 只用 ``QApplication.topLevelWidgets()`` —— 弹层是顶层窗，**不在父链上**，
       遍历 parentWidget() 一定找不到。
    ⛔⛔ **必须用 `WindowType_Mask` 精确比对，⛔ 不能写 ``flags & Popup``**：
       Qt 的类型位是叠出来的 —— ``Popup=0x9``、``ToolTip=0xd``、``Tool=0xb``、
       ``SplashScreen=0xf`` —— 它们**都含 0x08**，`& Qt.Popup` 对 tooltip 也返回
       真（本项目 venv 实测 `Popup & ToolTip = True`）。写成按位与会让"鼠标悬停
       出一个 tooltip"就把转场拦掉，而且完全不报错、只在悬停时偶发。
       ⇒ 先 `& WindowType_Mask(0xff)` 剥掉 FramelessWindowHint 那类高位 hint，
         再 ``== Popup``。本项目弹层 container 是
         ``Popup | FramelessWindowHint | NoDropShadowWindowHint``，剥完正是 0x9。
    ⛔ 尺寸过滤不能省：还有别的小气泡是纯 Popup。本项目下拉最小也有 100×30，
       取 60×40 作下限。
    ⛔ 必须 try/except RuntimeError：遍历期间弹层可能正好被删（C++ 侧已析构）。
    """
    app = QApplication.instance()
    if app is None:
        return False
    for w in app.topLevelWidgets():
        try:
            flags = w.windowFlags()
            kind = int(flags) & int(Qt.WindowType.WindowType_Mask)
            if (kind == int(Qt.WindowType.Popup)
                    and w.isVisible()
                    and w.width() >= 60 and w.height() >= 40):
                return True
        except RuntimeError:
            continue
    return False


class _NameDialog(QDialog):
    """单行文本输入的小模态框（新建车辆 / 改名用）。

    为什么自己搭一个而不是 ``QInputDialog``：QInputDialog 在 Fusion 下出来是
    系统样式的白框，和这套黑白灰 + 自绘标题栏的面板放一起像另一个程序。这里
    沿用同一套积木（``InkButton`` 的 primary/ghost 两档、``GAP`` 边距、标题栏
    主题走 ``apply_titlebar_theme``），尺寸也与设置面板同源。
    """

    def __init__(self, title: str, value: str, scheme: str = "dark",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(380)
        self._scheme = scheme

        root = QVBoxLayout(self)
        root.setContentsMargins(GAP + 6, GAP + 6, GAP + 6, GAP + 6)
        root.setSpacing(GAP)

        self.edit = QLineEdit(value)
        self.edit.setObjectName("fieldEdit")  # 与设置面板其它输入框同一套外观
        self.edit.setFont(ui_font(12.5))
        self.edit.selectAll()               # 预填名整段选中：直接打字就是替换
        self.edit.returnPressed.connect(self.accept)
        root.addWidget(self.edit)

        row = QHBoxLayout()
        row.setSpacing(GAP)
        row.addStretch(1)
        cancel = InkButton("取消", variant="ghost")
        cancel.clicked.connect(self.reject)
        confirm = InkButton("确定", variant="primary")
        confirm.clicked.connect(self.accept)
        confirm.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(confirm)
        root.addLayout(row)

    def value(self) -> str:
        """去掉首尾空白后的输入（面板只认这个名字，空串由调用方忽略）。"""
        return self.edit.text().strip()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 与设置面板同一套 DWM 深色标题栏 / 圆角（否则深色面板配白标题栏撞色）
        apply_titlebar_theme(self, self._scheme)
        self.edit.setFocus()




class McpManualDialog(QDialog):
    """「连接至自定义 MCP」那种**逐项手填**的对话框，把本机真实值直接给出。

    用户 2026-10-31 的原话：客户端里那个「连接至自定义 MCP」要一项一项填
    （名称 / 类型 / 命令 / 参数 / 环境变量），而软件原来只给"一整段丢给 Agent"的
    接入包 —— 手填的人还得自己从那段文字里抠路径。这里把每一项**单独一行、
    单独一个复制按钮**，照着填即可。

    v3.0 起有**两个**服务（用户 2026-12-02：「下载 exe 能不能用到这个 MCP 的
    全部功能」）：串口收发服务要 venv，数据读取服务**零依赖**（宿主就是本 exe）。
    两者可同时配，所以各给一组字段、各给一个 JSON 复制按钮。
    """

    def __init__(self, scheme: str = "dark", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        import mcp_bridge

        self.setWindowTitle("MCP 手动填写参数")
        self.setModal(True)
        self.setMinimumWidth(660)
        self._scheme = scheme
        # ⛔ ``_fields`` 必须保持是**串口收发服务**那一组：selftest 与
        #    McpManualDialog 的既有断言都按它取值（见 check_mcp_manual ①）。
        self._fields = mcp_bridge.manual_fields()
        self._cap_fields = mcp_bridge.capabilities_fields()

        root = QVBoxLayout(self)
        root.setContentsMargins(GAP + 6, GAP + 6, GAP + 6, GAP + 6)
        root.setSpacing(GAP)

        tip = QLabel("本软件有两个互相独立的 MCP 服务，只配一个也行、都配也行；"
                     "每一项都能单独复制。")
        tip.setFont(ui_font(11))
        tip.setObjectName("groupCaption")
        tip.setWordWrap(True)
        root.addWidget(tip)

        # ⛔⛔ 内容必须可滚动、按钮必须固定在外面：两组字段加起来 1367px 高，
        #    而用户屏幕逻辑高度只有 1000 —— 不做滚动的话底部的「关闭」按钮
        #    直接被切到屏幕外，用户以为对话框卡死了（实测本机 1367px）。
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setObjectName("settingsScroll")
        body = QWidget()
        body.setObjectName("settingsBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 12, 0)   # 给滚动条留空隙
        body_layout.setSpacing(GAP)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # ---- ① 数据读取服务（零依赖，推荐先配它）----
        cap_title = QLabel("①  数据读取服务 —— 零依赖，不用装任何东西")
        cap_title.setFont(ui_font(11.5))
        cap_title.setObjectName("groupCaption")
        cap_title.setWordWrap(True)
        body_layout.addWidget(cap_title)

        body_layout.addLayout(self._form_for(self._cap_fields, (
            ("名称", self._cap_fields["name"], "客户端里显示的名字，建议保持默认"),
            ("类型", self._cap_fields["transport"], "stdio（由客户端拉起，不占端口）"),
            ("命令", self._cap_fields["command"] or "SerialAssistant.exe",
             "就填本程序自己的路径 —— 它同时充当 MCP 服务，不需要 python.exe"),
            ("参数", " ".join(self._cap_fields["args"]),
             "让本程序以 stdio 服务方式运行（源码态还会带一个 main.py 路径）"),
            ("环境变量", "", "不需要 —— 那个对话框里保持为空即可"),
        )))

        cap_note = QLabel("\n".join(self._cap_fields["notes"]))
        cap_note.setFont(ui_font(10.5))
        cap_note.setObjectName("groupCaption")
        cap_note.setWordWrap(True)
        body_layout.addWidget(cap_note)

        # ---- ② 串口收发服务（需要 venv）----
        hw_title = QLabel("②  串口收发服务 —— 需要 Python + mcp/pyserial（第 1~4 步）")
        hw_title.setFont(ui_font(11.5))
        hw_title.setObjectName("groupCaption")
        hw_title.setWordWrap(True)
        body_layout.addWidget(hw_title)

        body_layout.addLayout(self._form_for(self._fields, (
            ("名称", self._fields["name"], "客户端里显示的名字，随便改，但建议保持一致"),
            ("类型", self._fields["transport"], "本服务走 stdio（由客户端拉起，不占端口）"),
            ("命令", self._fields["command"] or "python",
             "装有 mcp + pyserial 的 python.exe 绝对路径"),
            ("参数", self._fields["args"][0], "服务脚本的绝对路径（点「+ 参数」逐条填，只有 1 条）"),
            ("环境变量", "", "本服务不需要环境变量 —— 那个对话框里保持为空即可"),
        )))

        if self._fields["notes"]:
            note = QLabel("\n".join(self._fields["notes"]))
            note.setFont(ui_font(10.5))
            note.setObjectName("groupCaption")
            note.setWordWrap(True)
            body_layout.addWidget(note)

        row = QHBoxLayout()
        row.setSpacing(GAP)
        # ⛔ 两个复制按钮都放在**滚动区之外**的固定栏里：内容可滚，但按钮永远
        #    看得见。第一版把「复制数据服务 JSON」放在滚动区里，实测被滚出
        #    可视范围 —— 用户根本找不到本页最重要的那个按钮。
        self.btn_cap_json = InkButton("复制数据服务 JSON", variant="primary")
        self.btn_cap_json.setToolTip(
            "零依赖那个服务（路径已填成本机真实值），粘进 mcp.json 即可")
        self.btn_cap_json.clicked.connect(self._copy_cap_json)
        row.addWidget(self.btn_cap_json)
        self.btn_json = InkButton("复制串口服务 JSON", variant="ghost")
        self.btn_json.setToolTip("给能直接读配置文件的客户端用（Claude / Cursor / WorkBuddy 的 mcp.json）")
        self.btn_json.clicked.connect(self._copy_json)
        row.addWidget(self.btn_json)
        self.btn_service = InkButton("重新导出服务文件", variant="ghost")
        self.btn_service.setToolTip(
            "把 MCP 服务源码重新写到「参数」那个路径（升级后代码可能变了）")
        self.btn_service.clicked.connect(self._re_export)
        row.addWidget(self.btn_service)
        row.addStretch(1)
        close = InkButton("关闭", variant="primary")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        root.addLayout(row)

    # -- 内部 ------------------------------------------------------------

    def _form_for(self, _fields: dict, rows) -> QFormLayout:
        """把「名称/类型/命令/参数/环境变量」五行做进一张 QFormLayout。

        抽出来的理由：v3.0 起有两个服务，两组的布局必须**完全一致**（否则用户
        填完一組再看另一組会以为字段不一样）。``_fields`` 只为可读性保留。
        """
        form = QFormLayout()
        form.setSpacing(GAP)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft
                               | Qt.AlignmentFlag.AlignVCenter)
        for label, value, tip_text in rows:
            # ⛔ 必须用两参数 addRow(标签, 控件)：单参数那版控件会横跨两列，
            #    标签列直接空掉（第一版就是这样，"名称/类型/命令"全没显示）。
            lab = QLabel(label)
            lab.setFont(ui_font(11.5))
            lab.setObjectName("groupCaption")
            lab.setMinimumWidth(58)
            form.addRow(lab, self._manual_row(value, tip_text))
        return form

    def _manual_row(self, value: str, tip_text: str):
        """一行：标签 + 只读取值框 + 复制按钮。值太长就中间省略，完整值在 tooltip。"""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        edit = QLineEdit(value)
        edit.setObjectName("fieldEdit")      # 圆角/描边走全局 QSS 那一族
        edit.setReadOnly(True)
        edit.setFont(ui_font(11.5))
        edit.setMinimumWidth(1)
        if not value:
            shown = "（留空）"
        elif len(value) <= 56:
            shown = value
        else:
            shown = value[:26] + "…" + value[-26:]
        edit.setText(shown)
        edit.setToolTip(value or "（留空）")
        edit.setCursorPosition(0)            # 别把光标甩到末尾（只显示尾巴）
        lay.addWidget(edit, 1)
        copy = InkButton("复制", variant="ghost")
        copy.setToolTip(tip_text)
        copy.clicked.connect(lambda _=False, v=value, b=copy: self._copy(v, b))
        lay.addWidget(copy)
        return box

    def _copy(self, value: str, button) -> None:
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(value)
        if value and clipboard.text() == value:
            self._flash(button, "✓")
        else:
            # 空值（环境变量那一行）也要给反馈，否则用户以为没点上
            self._flash(button, "✓ 空")

    def _flash(self, button, text: str) -> None:
        """把复制按钮的文案临时改成 ``text``，1.2 秒后复原成「复制」。

        ⛔⛔ 必须带 ``context``（第二个实参 = 按钮）：本对话框是
           ``McpManualDialog(self._scheme, parent=self)`` —— parent 就是
           ``SettingsDialog``，而设置面板收场时走
           ``dialog.close() + dialog.deleteLater()``。**Qt 删父对象会连带删子
           对象**，所以用户关掉设置面板的那一刻，本对话框已经跟着没了
           （实测 ``Shiboken.isValid`` 返回 False）。定时器若不带 context，
           1.2 秒后就会落到已删除的 ``InkButton`` 上抛
           ``RuntimeError: Internal C++ object (InkButton) already deleted``。
        ⛔ 别因为「用户通常在这个对话框里点完复制就关它」而觉得不会触发：
           关的是**外层设置面板**，路径短得多。
        """
        button.setText(text)
        QTimer.singleShot(1200, button, lambda b=button: b.setText("复制"))

    def _copy_json(self) -> None:
        import json

        from PySide6.QtGui import QGuiApplication as _QGui  # noqa: N814 - 局部别名
        cfg = {"mcpServers": {"serial-assistant": {
            "command": self._fields["command"] or "python",
            "args": list(self._fields["args"]),
            "env": dict(self._fields["env"]),
        }}}
        text = json.dumps(cfg, ensure_ascii=False, indent=2)
        _QGui.clipboard().setText(text)
        self._flash(self.btn_json, "✓ 已复制")

    def _copy_cap_json(self) -> None:
        """复制**数据读取服务**那段 JSON（路径已填成本机真实值，粘上就能用）。"""
        import mcp_bridge

        from PySide6.QtGui import QGuiApplication as _QGui  # noqa: N814 - 局部别名
        text = mcp_bridge.capabilities_config_json()
        _QGui.clipboard().setText(text)
        self._flash(self.btn_cap_json, "✓ 已复制")

    def _re_export(self) -> None:
        import mcp_bridge
        path, wrote = mcp_bridge.ensure_service()
        self._flash(self.btn_service, "✓ 已更新" if wrote else "✓ 已是最新")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_titlebar_theme(self, self._scheme)


class _TaskWorker(QThread):
    """把**一次阻塞调用**（网络 / 文件 IO）挪到后台线程，结果用信号送回 UI。

    为什么自己搓这一层：取清单、下载导入、上传都是"发一次请求拿一个结果"，
    用 QNetworkAccessManager 得写一整套状态机；而界面这边只需要"别卡"。所以最
    薄的一层封装:一个 callable 进、一个结果信号出、一个错误信号出。

    ⛔ 异常必须在这里吞掉转成 ``failed``：槽里抛出去的异常会被 Qt 打印到 stderr，
    而 exe 是 ``console=False`` —— 用户看到的就是"点了没反应"。
    """

    ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:          # 网络/文件/解析一视同仁，交给 UI 显示红字
            self.failed.emit(str(exc) or type(exc).__name__)
            return
        self.ok.emit(result)


class VehicleLibraryDialog(QDialog):
    """在线车辆库：从远端拉车辆包清单、导入到本机，或把自己的车传上去。

    四段式布局（自上而下）：刷新条 / 远程清单 / 导入动作 / 上传区。
    三个阻塞动作（取索引、下载导入、上传）全部走 ``_TaskWorker`` —— 一张"点了
    就定住"的对话框，用户只会以为软件卡死。
    """

    # 导入成功后通知设置面板：车辆下拉 / 逐模组行要重建（参数是新增台数）
    vehicles_changed = Signal(int)

    def __init__(self, scheme: str = "dark", parent: QWidget | None = None,
                 auto_refresh: bool = True) -> None:
        super().__init__(parent)
        self.setWindowTitle("在线车库")
        self.setModal(True)
        self.setMinimumWidth(620)
        self._scheme = scheme
        self._entries: list = []
        self._worker: _TaskWorker | None = None
        self._pending_close = False
        # "仓库里已有同名文件"的确认态：true 时「上传」按钮显示"确认覆盖？"，
        # 再点一次才带 overwrite=True 真写（换车/刷新清单会撤回这个态）。
        self._pending_overwrite = False

        root = QVBoxLayout(self)
        root.setContentsMargins(GAP + 6, GAP + 6, GAP + 6, GAP + 6)
        root.setSpacing(GAP)

        tip = QLabel("从在线库挑一台车导入，或把本机的车上传上去（只传车辆结构）。")
        tip.setFont(ui_font(11))
        tip.setObjectName("groupCaption")
        tip.setWordWrap(True)
        root.addWidget(tip)

        # ---- 刷新条 ----
        top = QHBoxLayout()
        top.setSpacing(10)
        self.btn_refresh = InkButton("刷新", variant="ghost")
        self.btn_refresh.setToolTip("重新从在线库拉一次车辆包清单")
        self.btn_refresh.clicked.connect(self._refresh_index)
        top.addWidget(self.btn_refresh)
        # 状态文字必须是**短**的（同 MCP 那行），长文案会被按钮裁掉；全句进 tooltip
        self.lbl_status = QLabel("")
        self.lbl_status.setFont(ui_font(10.5))
        self.lbl_status.setObjectName("groupCaption")
        self.lbl_status.setMinimumWidth(1)      # 0 等于没设（见日志行那条注释）
        top.addWidget(self.lbl_status, 1)
        root.addLayout(top)

        # ---- 远程清单 ----
        self.list_packs = QListWidget()
        self.list_packs.setObjectName("packList")
        self.list_packs.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_packs.setMinimumHeight(190)
        self.list_packs.setStyleSheet(self._list_qss())
        self.list_packs.setToolTip("单选或多选（Ctrl / Shift）后点下面的「导入选中」")
        root.addWidget(self.list_packs, 1)
        self._show_placeholder("点「刷新」从在线库拉取车辆包清单")

        # ---- 导入动作 ----
        import_row = QHBoxLayout()
        import_row.setSpacing(GAP)
        self.btn_import_selected = InkButton("导入选中", variant="primary")
        self.btn_import_selected.clicked.connect(self._import_selected)
        import_row.addWidget(self.btn_import_selected)
        self.btn_import_all = InkButton("导入全部", variant="ghost")
        self.btn_import_all.clicked.connect(self._import_all)
        import_row.addWidget(self.btn_import_all)
        import_row.addStretch(1)
        root.addLayout(import_row)

        # ---- 上传区 ----
        # 一条 1px 分隔线（用 QFrame 的横线形状，不加 QSS）
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setLineWidth(1)
        root.addWidget(line)

        upload_title = QLabel("上传到在线库")
        upload_title.setFont(ui_font(12.5))
        root.addWidget(upload_title)

        form = QFormLayout()
        form.setSpacing(GAP)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft
                               | Qt.AlignmentFlag.AlignVCenter)
        # ⛔ 两参数 addRow(标签, 控件)：单参数那版控件横跨两列、标签列全空
        self.cmb_upload = ChevronComboBox()
        self.cmb_upload.setMaximumWidth(FIELD_W)
        self._refresh_upload_combo()
        # 换车就等于换目标文件：上一次"确认覆盖"的待定态立刻作废
        self.cmb_upload.currentIndexChanged.connect(
            lambda _index: self._reset_overwrite())
        form.addRow(self._field_label("车辆："), self.cmb_upload)

        self.edit_token = QLineEdit()
        self.edit_token.setObjectName("fieldEdit")   # 与面板其它输入框同一族
        self.edit_token.setFont(ui_font(11.5))
        self.edit_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_token.setPlaceholderText("GitHub Token（点右侧「创建令牌」生成后粘贴）")
        # token 的存取**全交给 vehicle_share**：它用 Windows DPAPI 按当前用户加密
        # 落盘（不是明文，也不进注册表的明文值）。面板自己再存一份只会多出
        # 一个没人管的明文副本。
        share = _vehicle_share_module()
        load_token = getattr(share, "load_token", None) if share else None
        if callable(load_token):
            try:
                self.edit_token.setText(str(load_token() or ""))
            except Exception as exc:
                app_log.warning(f"读取车辆上传令牌失败：{exc}")
        self.edit_token.setToolTip(
            "上传需要一个有 contents:write 权限的 GitHub Token。\n"
            "令牌由 Windows DPAPI 按当前用户加密后存在本机（换账户/换机器都解不开），"
            "不会上传到别处。\n"
            "填一次之后，点「上传」就是**全自动**，不用再开浏览器拖文件。")
        # 「创建令牌」直链：GitHub 的经典 PAT 页面支持 URL 预填 scope，一键带好
        # repo 权限 —— 用户只要点一下、复制、粘贴回来，之后上传就全自动了。
        self.btn_new_token = InkButton("创建令牌", variant="ghost")
        self.btn_new_token.setToolTip(
            "打开 GitHub 创建令牌页面（已预填 repo 权限）；\n"
            "生成后复制粘贴到左边这一格，以后「上传」就全自动了")
        self.btn_new_token.clicked.connect(self._open_new_token_page)
        token_row = QHBoxLayout()
        token_row.setContentsMargins(0, 0, 0, 0)
        token_row.setSpacing(8)
        token_row.addWidget(self.edit_token, 1)
        token_row.addWidget(self.btn_new_token)
        token_holder = QWidget()
        token_holder.setLayout(token_row)
        token_row.setContentsMargins(0, 0, 0, 0)     # setLayout 会塞回样式默认 9px
        form.addRow(self._field_label("Token："), token_holder)
        root.addLayout(form)
        # 令牌状态小字：存不住 / 解不开 / 本次会话有效 —— 都写这一行（红字），
        # 不去挤上面那条总状态行（它还要报清单和导入的结果）。
        self.lbl_note = QLabel("")
        self.lbl_note.setFont(ui_font(10.5))
        self.lbl_note.setObjectName("groupCaption")
        self.lbl_note.setMinimumWidth(1)            # 0 等于没设（同日志行）
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setVisible(False)
        root.addWidget(self.lbl_note)
        self._report_token_state(loaded=bool(self.edit_token.text()))

        upload_row = QHBoxLayout()
        upload_row.setSpacing(GAP)
        self.btn_upload = InkButton("上传", variant="ghost")
        self.btn_upload.setToolTip(
            "把选中的车辆结构推到在线库（Token 由系统加密存在本机）")
        self.btn_upload.clicked.connect(lambda: self._upload())
        upload_row.addWidget(self.btn_upload)
        self.btn_upload_browser = InkButton("在浏览器里上传", variant="ghost")
        self.btn_upload_browser.setToolTip(
            "没有 Token 时的兜底：在浏览器里手动把打包好的文件拖上去\n"
            "（想要全自动，填一次 Token 即可）")
        self.btn_upload_browser.clicked.connect(self._open_browser_upload)
        upload_row.addWidget(self.btn_upload_browser)
        self.btn_clear_token = InkButton("清除令牌", variant="ghost")
        self.btn_clear_token.setToolTip(
            "把本机加密保存的 GitHub 令牌删掉（只影响这台机器，不动仓库）")
        self.btn_clear_token.clicked.connect(self._clear_token)
        upload_row.addWidget(self.btn_clear_token)
        upload_row.addStretch(1)
        close = InkButton("关闭", variant="primary")
        close.clicked.connect(self.accept)
        upload_row.addWidget(close)
        root.addLayout(upload_row)

        # 不认字也不该给个能点的上传按钮：模块没落地就整组置灰
        self._sync_availability()
        if auto_refresh:
            # 事件循环起来之后再发请求：exec() 之前 show 都没出，先拉也没有意义
            # ⛔⛔ 这里 ms=0 **也必须**带 context（第二个实参 = self）：
            #    0ms 定时器的事件在 ``singleShot()`` 调用瞬间就已经投递进事件
            #    队列，receiver 登记只撤得回「还没投递」的定时器，撤不回已投递
            #    的事件。所以「绑定方法自带 receiver 所以安全」这条**只在 ms>0
            #    时成立**（实测：150ms/1ms 静默，0ms 照崩）。
            #    本对话框 parent 是 ``SettingsDialog``，面板一关就被连带析构；
            #    崩溃点是 ``_refresh_index`` → ``_run_task`` → ``_set_status``
            #    → ``self.lbl_status.setText(...)``，实测抛
            #    ``RuntimeError: Internal C++ object (QLabel) already deleted``。
            QTimer.singleShot(0, self, self._refresh_index)

    # -- 外观 ------------------------------------------------------------

    @staticmethod
    def _list_qss() -> str:
        """清单的圆角浅描边底（与 fieldEdit 同一族观感）。

        ⛔ 不写进 ``ui_theme`` 的全局 QSS：那份一改就影响全程序的每个窗口，而且
        写错一个 token 会让后面的规则整段静默失效。这里只作用于本对话框的
        ``#packList``，颜色从主题 token **现取**，深浅色都跟得上。
        """
        surface_2 = qcolor("surface_2").name()
        line = qcolor("line").name()
        ink = qcolor("ink").name()
        sel = qcolor("sel").name()
        on_sel = qcolor("on_sel").name()
        return (
            f"QListWidget#packList {{ background: {surface_2};"
            f" border: 1px solid {line}; border-radius: 12px;"
            " padding: 4px; outline: none; }"
            f"QListWidget#packList::item {{ padding: 7px 8px;"
            f" border-radius: 8px; color: {ink}; }}"
            f"QListWidget#packList::item:selected {{ background: {sel};"
            f" color: {on_sel}; }}"
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_titlebar_theme(self, self._scheme)

    @staticmethod
    def _field_label(text: str) -> QLabel:
        """上传区的小标签（字号与设置面板里「赛季：」那一档一致）。

        ⚠️ 最小宽度钉住文字宽度：QFormLayout 的标签列不够宽时会把这个 min 小的
        标签压扁（"Token："被压成两个点，踩过）。
        """
        label = QLabel(text)
        label.setFont(ui_font(10.5))
        label.setObjectName("groupCaption")
        label.setMinimumWidth(label.fontMetrics().horizontalAdvance(text) + 2)
        return label

    # -- 状态 ------------------------------------------------------------

    def _set_status(self, text: str, error: bool = False) -> None:
        """状态行：正常是次要文字色，出错是主题里的警示红（就地显示，不弹框）。"""
        self.lbl_status.setText(text)
        self.lbl_status.setToolTip(text)
        color = qcolor("alert_red").name() if error else qcolor("ink_2").name()
        self.lbl_status.setStyleSheet(f"color: {color};")

    def _sync_availability(self) -> None:
        """按 `vehicle_share` 落了哪些入口决定按钮可用度（缺什么灰什么 + tooltip）。"""
        share = _vehicle_share_module()

        def has(name: str) -> bool:
            return share is not None and callable(getattr(share, name, None))

        if not has("fetch_remote_index"):
            self.btn_refresh.setEnabled(False)
            self.btn_refresh.setToolTip("当前版本还取不到在线清单（车辆共享模块未就绪）")
        # download_remote_pack 是"下载 + 导入"一步到位的入口（内部已调
        # import_payload），面板只需要它这一个。
        if not has("download_remote_pack"):
            for button in (self.btn_import_selected, self.btn_import_all):
                button.setEnabled(False)
                button.setToolTip("当前版本还不支持导入在线车辆")
        if not has("upload_pack"):
            self.btn_upload.setEnabled(False)
            self.btn_upload.setToolTip("当前版本还不支持上传")
        if not has("upload_url_for_web"):
            self.btn_upload_browser.setEnabled(False)
            self.btn_upload_browser.setToolTip("当前版本没有配置浏览器上传地址")
        if not has("clear_token"):
            self.btn_clear_token.setEnabled(False)
            self.btn_clear_token.setToolTip("当前版本没有令牌管理入口")

    # -- 后台任务 --------------------------------------------------------

    def _run_task(self, fn, on_ok, busy: str) -> None:
        """起一个后台任务；同一时刻只允许一个（避免连点刷新堆线程）。"""
        if self._worker is not None and self._worker.isRunning():
            self._set_status("上一个任务还在跑…")
            return
        self._set_status(busy)
        worker = _TaskWorker(fn, self)
        worker.ok.connect(on_ok)
        worker.failed.connect(self._on_task_failed)
        worker.finished.connect(self._on_task_done)
        self._worker = worker
        worker.start()

    def _on_task_failed(self, reason: str) -> None:
        self._set_status(f"✗ {reason}", error=True)

    def _on_task_done(self) -> None:
        """线程结束：放掉引用（不然 QThread 析构在跑着的时候会 fail-fast）。"""
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        if self._pending_close:
            self._pending_close = False
            self.accept()

    def closeEvent(self, event) -> None:
        """后台还在跑时**不许关窗**：析构一个运行中的 QThread 会让程序直接退出。

        不 ``wait()``（下载可能很久，界面就冻了），改成"关窗标记 + 跑完自动关"。
        """
        worker = self._worker
        if worker is not None and worker.isRunning():
            self._pending_close = True
            self._set_status("正在处理，完成后自动关闭…")
            event.ignore()
            return
        super().closeEvent(event)

    # -- 清单 ------------------------------------------------------------

    def _refresh_index(self) -> None:
        share = _vehicle_share_module()
        fetch = getattr(share, "fetch_remote_index", None) if share else None
        if not callable(fetch):
            self._set_status("✗ 当前版本取不到在线清单", error=True)
            return
        self._reset_overwrite()          # 重新拉清单 = 重新开始，覆盖待定态作废
        self._run_task(fetch, self._fill_index, "正在获取在线清单…")

    def _fill_index(self, result) -> None:
        """填表：``fetch_remote_index`` 返回 ``{"ok","items","error","source"}``。

        ``ok=False`` 只说明"这次没拉到"（网络/镜像全挂、索引结构不对），
        **不是异常** —— 所以错误文案直接印在状态行上，清单保持原样（上一次
        拉到的还在，别清空）。
        """
        if not isinstance(result, dict):
            self._set_status("✗ 清单格式不认识", error=True)
            return
        if not result.get("ok"):
            self._set_status(f"✗ {result.get('error') or '清单拉取失败'}", error=True)
            return
        items = [entry for entry in (result.get("items") or [])
                 if isinstance(entry, dict)]
        self._entries = items
        self.list_packs.clear()
        source = str(result.get("source") or "")
        if not items:
            self._show_placeholder("在线库里还没有车辆包")
            self._set_status("在线库还是空的")
            return
        for entry in items:
            text, tip = _pack_text(entry)
            item = QListWidgetItem(text)
            item.setToolTip(tip)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.list_packs.addItem(item)
        self._set_status(f"✓ {len(items)} 个车辆包（可多选后导入）")
        if source:
            self.lbl_status.setToolTip(f"清单来源：{source}")

    def _show_placeholder(self, text: str) -> None:
        """空清单时的一行灰字说明：不可选、不参与导入（data 为空会被过滤掉）。"""
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list_packs.addItem(item)

    def _selected_entries(self) -> list:
        entries = []
        for item in self.list_packs.selectedItems():
            entry = item.data(Qt.ItemDataRole.UserRole)
            if entry is not None:
                entries.append(entry)
        return entries

    def _import_selected(self) -> None:
        entries = self._selected_entries()
        if not entries:
            self._set_status("✗ 先在清单里选一个车辆包", error=True)
            return
        self._import_entries(entries)

    def _import_all(self) -> None:
        if not self._entries:
            self._set_status("✗ 清单是空的，先点「刷新」", error=True)
            return
        self._import_entries(self._entries)

    def _import_entries(self, entries) -> None:
        share = _vehicle_share_module()
        download = getattr(share, "download_remote_pack", None) if share else None
        if not callable(download):
            self._set_status("✗ 当前版本不支持导入在线车辆", error=True)
            return

        def job() -> tuple[int, list[str]]:
            # ``download_remote_pack`` **下载 + 导入一步到位**（内部已经调
            # import_payload），返回值是 {"ok","added","updated","errors",...}。
            # 所以这里只累加，别再自己 import 一次（会重复写盘）。
            total = 0
            problems: list[str] = []
            for entry in entries:
                result = download(entry)
                changed, note = _import_summary(result)
                total += changed
                if not changed:
                    problems.append(note or str(entry.get("name") or "?"))
            return total, problems

        self._run_task(job, self._on_imported, f"正在导入 {len(entries)} 个包…")

    def _on_imported(self, payload) -> None:
        total, problems = payload if isinstance(payload, tuple) else (0, [])
        total = int(total or 0)
        # 同一个错误在多个包上会重复（"下载失败：连接超时" × N）—— 去重再数，
        # 否则状态行会变成一句被复读的长文案，面板宽度放不下。
        unique = list(dict.fromkeys(str(item) for item in problems if str(item)))
        if total:
            tail = f"，{len(unique)} 个包没导入" if unique else ""
            self._set_status(f"✓ 已导入 {total} 台{tail}")
        else:
            short = unique[0] if unique else "包里没有可导入的车辆"
            extra = f"（共 {len(unique)} 个包失败）" if len(unique) > 1 else ""
            self._set_status(f"✗ {short}{extra}", error=True)
        if unique:
            self.lbl_status.setToolTip("没导入的包：\n" + "\n".join(unique[:6]))
        self._refresh_upload_combo()
        self.vehicles_changed.emit(total)

    # -- 上传 ------------------------------------------------------------

    def _refresh_upload_combo(self) -> None:
        """上传用的车辆下拉：跟着本机档案走（导入完要重建一次）。"""
        current = self.cmb_upload.currentData()
        self.cmb_upload.blockSignals(True)
        self.cmb_upload.clear()
        for name in customization.vehicle_names():
            self.cmb_upload.addItem(name, name)
        if self.cmb_upload.count() == 0:
            self.cmb_upload.addItem("（本机还没有车辆）", "")
            self.cmb_upload.setEnabled(False)
        else:
            self.cmb_upload.setEnabled(True)
            index = self.cmb_upload.findData(current)
            self.cmb_upload.setCurrentIndex(index if index >= 0 else 0)
        self.cmb_upload.blockSignals(False)

    def _show_note(self, text: str, error: bool = True) -> None:
        """上传区的小字提示（令牌状态 / 索引登记结果）：有问题才出现。

        跟顶上那条 ``lbl_status`` 分开：那条是"这次操作成功还是失败"，
        这条是"有个附带情况要你知道"，两条同时存在时不该互相盖掉。
        """
        self.lbl_note.setText(text)
        self.lbl_note.setToolTip(text)
        color = qcolor("alert_red") if error else qcolor("ink_2")
        self.lbl_note.setStyleSheet(f"color: {color.name()};")
        self.lbl_note.setVisible(True)

    def _report_token_state(self, loaded: bool) -> None:
        """令牌状态的**小字**提示（红字，只在有话说的时候出现）。

        两种要告诉用户的情况：
        - ``load_token()`` 拿回空串但 ``LAST_TOKEN_ERROR`` 非空 → 存过、但这台机器
          解不开（换账户 / 配置被拷走），得重新填；
        - ``save_token()`` 返回 False → 加密不可用，令牌只在本次运行有效。
        """
        share = _vehicle_share_module()
        hint = str(getattr(share, "LAST_TOKEN_ERROR", "") or "") if share else ""
        if not hint:
            self.lbl_note.setVisible(False)
            return
        text = (f"已存的令牌解不开，请重新填写（{hint}）" if not loaded
                else f"令牌只在本次运行有效（{hint}）")
        self._show_note(text)

    def _clear_token(self) -> None:
        """清掉本机保存的令牌（只动这台机器，不动仓库）。"""
        share = _vehicle_share_module()
        clear = getattr(share, "clear_token", None) if share else None
        if not callable(clear):
            self._set_status("✗ 当前版本不支持清除令牌", error=True)
            return
        try:
            clear()
        except Exception as exc:
            self._set_status(f"✗ 清除令牌失败：{exc}", error=True)
            return
        self.edit_token.clear()
        self.lbl_note.setVisible(False)
        self._set_status("✓ 已清除本机保存的令牌")
        self.btn_clear_token.setText("✓ 已清除")
        # ⛔⛔ 必须带 context（第二个实参 = 按钮）：本对话框是
        #    ``VehicleLibraryDialog(self._scheme, parent=self)``，parent 就是
        #    ``SettingsDialog``。设置面板收场走 ``deleteLater()``，**Qt 删父对象
        #    会连带删子对象** —— 用户关掉设置面板时本对话框已随之析构（实测
        #    ``Shiboken.isValid`` = False）。不带 context 的话这 1.8 秒后的
        #    回调会打到已删除的 ``InkButton``，抛 already deleted。
        QTimer.singleShot(1800, self.btn_clear_token,
                          lambda: self.btn_clear_token.setText("清除令牌"))

    def _reset_overwrite(self) -> None:
        """撤回"确认覆盖"的待定态（切换车辆 / 刷新清单 / 上一次成功之后）。"""
        if getattr(self, "_pending_overwrite", False):
            self._pending_overwrite = False
            self.btn_upload.setText("上传")
            self.btn_upload.setToolTip(
                "把选中的车辆结构推到在线库（Token 由系统加密存在本机）")

    def _upload(self, overwrite: bool = False) -> None:
        share = _vehicle_share_module()
        upload = getattr(share, "upload_pack", None) if share else None
        if not callable(upload):
            self._set_status("✗ 当前版本不支持上传", error=True)
            return
        name = self.cmb_upload.currentData()
        if not name:
            self._set_status("✗ 先选一台要上传的车", error=True)
            return
        token = self.edit_token.text().strip()
        if not token:
            self._set_status("✗ 先填 GitHub Token（需要 contents:write 权限）", error=True)
            self.edit_token.setFocus()
            return
        # 上一次点出来的"确认覆盖"：正常情形下用户再点一次「上传」就是确认。
        if getattr(self, "_pending_overwrite", False) and not overwrite:
            overwrite = True
        self._reset_overwrite()
        self.lbl_note.setVisible(False)       # 上一次的旧提示先撤掉
        try:
            doc = _vehicle_doc([name])
        except Exception as exc:
            self._set_status(f"✗ 打包失败：{exc}", error=True)
            return
        # token 交给 vehicle_share 存（DPAPI 加密）；存不住时它返回 False 并把
        # 原因放在 LAST_TOKEN_ERROR 里 —— 那种情况下只说"本次运行有效"，
        # **不降级成明文落盘**。
        save_token = getattr(share, "save_token", None)
        if callable(save_token):
            try:
                kept = bool(save_token(token))
            except Exception as exc:
                kept = False
                app_log.warning(f"保存车辆上传令牌失败：{exc}")
            if not kept:
                self._report_token_state(loaded=True)
        self._run_task(lambda: upload(doc, token, overwrite), self._on_uploaded,
                       f"正在上传「{name}」…")

    def _on_uploaded(self, result) -> None:
        """上传结果：同名文件已存在时**在按钮上就地确认**，再点一次才覆盖。

        为什么不用 QMessageBox：那是系统大问号框，跟这套黑白灰面板不是一路；
        而且"再点一次就是确认"这种就地确认不打断手（同「检查更新」那一套手感）。
        """
        if not isinstance(result, dict):
            self._set_status("✓ 已上传")
            return
        if result.get("need_confirm"):
            file = str(result.get("file") or "同名文件")
            self._pending_overwrite = True
            self.btn_upload.setText("确认覆盖？")
            self.btn_upload.setToolTip(
                f"{file} 在仓库里已经存在。再点一次「确认覆盖？」"
                f"就会替换服务器上的版本。\n{result.get('error') or ''}".strip())
            self._set_status(f"仓库里已有 {file}，再点一次即覆盖")
            return
        if not result.get("ok"):
            self._set_status(f"✗ {result.get('error') or '上传失败'}", error=True)
            return
        index = result.get("index")
        if isinstance(index, dict) and index.get("ok") is False:
            # 两条结论分开说：包确实传上去了，只是索引没登记（不影响下次导入？
            # 影响 —— 索引里没有它别人就看不到，所以红字单独一行）。
            self._set_status("✓ 包已上传")
            self._show_note(f"索引登记失败：{index.get('error') or '未知原因'}")
            return
        file = str(result.get("file") or "")
        self._set_status("✓ 已上传并登记到在线车库" + (f"（{file}）" if file else ""))

    def _open_browser_upload(self) -> None:
        share = _vehicle_share_module()
        url = ""
        builder = getattr(share, "upload_url_for_web", None) if share else None
        if callable(builder):
            try:
                url = str(builder() or "")
            except Exception as exc:
                app_log.warning(f"取浏览器上传地址失败：{exc}")
        if not url:
            self._set_status("✗ 没有配置浏览器上传地址", error=True)
            return
        QDesktopServices.openUrl(QUrl(url))

    def _open_new_token_page(self) -> None:
        """打开 GitHub 创建令牌页（经典 PAT，URL 预填 repo 权限）。

        为什么用经典 PAT 而不是 fine-grained：经典 PAT 的创建页支持 ``?scopes=``
        预填 —— 点开就已经勾好 ``repo``，用户只要 Generate → 复制 → 粘回来。
        fine-grained 没有官方 URL 预填，反而多好几步。
        """
        QDesktopServices.openUrl(QUrl(
            "https://github.com/settings/tokens/new"
            "?scopes=repo&description=CQUFSAE-SerialAssistant-vehicles"))


# ------------------------------------------------------------ 选车号切换转场
# 用户第 12 次报障（2026-12-01）原话规格：
#   「从一个车号切换到另一个车号的时候车辆数据需要改变，改变过程是**瞬间变化**的，
#     没有别的什么额外过程；为了让这个变化过程不那么难看，我要用**高质量的高斯
#     模糊动画淡入淡出**完整覆盖「从选到新车号 → 一瞬间 → 切换好数据」，动画时长
#     可以稍长，控制在**一秒左右**。模糊范围是**从导入车辆、导出车辆、在线车库那
#     一行以下**，左右要覆盖完字符且多出那么一点，又不超过设置界面的边框；高斯
#     模糊的区域**四个角要有圆角**，但必须能够覆盖该区域的所有字符。」
#
# ⛔⛔⛔ 实现红线（12 次报障换来的）：
#   1. **数据换在模糊峰值那一档**（2026-12-02 第 24 次报障②定案，用户原话：
#      「是要淡入的时候还没有切换好数据，淡出的时候就要切换好了数据，
#        高斯模糊是用来遮挡这个突变过程的」）。
#      淡入段屏幕上是**旧数据**，峰值那一帧（r=24 最糊）`_veh_flush_pending()`
#      一步落新数据，淡出段看到的就是新数据逐渐清晰。
#      「电压/温度数据行数」那一行同理（第 25 次报障，2026-12-02）：也在峰值这
#      一拍由数据落盘路径同步，不在 `_sync_vehicle_rows_impl` 里提前换。
#      ⛔ 别改回"data 先落终态、再从 24 往下糊"（od202 及以前）：那样突变发生在
#      半径还是 0 的第一帧，模糊一点遮挡作用都没起。
#      ⛔ 但"中途被打断必须补落"不能丢：见 `_veh_stop()` 里的 `_veh_flush_pending()`。
#   2. **只有一份内容**：模糊不是贴上去的第二张位图，而是 viewport 自己的
#      `QGraphicsEffect`。`draw()` 里从 `sourcePixmap()` 取当前真实控件内容，
#      圆角区内画模糊版、区外画清晰版 —— 任意时刻屏幕上都是同一份内容。
#      ⛔ 绝不能恢复 `grab()` → pixmap → 不透明垫底 + α 淡出的覆盖层方案。
#   3. **局部 + 圆角**：region 是 viewport 坐标系的圆角矩形，从「在线车库」行
#      底边往下到滚动区底，左右取 viewport 全宽（覆盖所有字符 + 余量）。
_VEH_SIGMA_MAX = 24.0          # 高斯峰值半径（逻辑像素）
_VEH_FADE_MS = 1500            # 整段总时长：淡入 + 淡出
_VEH_BLUR_STEPS = 30           # 30 档 × 50ms = 1500ms
_VEH_BLUR_STEP_MS = _VEH_FADE_MS // _VEH_BLUR_STEPS

# ⛔⛔⛔ **半径曲线 = 淡入爬升 → 峰值 → 淡出衰减**，不是一路衰减到底
#   （2026-12-02 第 24 次报障，用户原话：
#    「是要高斯模糊，包括淡入和淡出，一共1.5S，切换好的一瞬间开始淡入」）。
#
#   od202 及以前是 `24 → 0` **单调衰减** = 只有"淡出"，没有"淡入"：
#   数据换好那一瞬间屏幕上就已经是最糊的，用户看到的是"先糊再慢慢清晰"。
#   用户要的是：**切换好的一瞬间从清晰开始糊上去（淡入），糊到峰值再散开
#   （淡出）**，两段合计 1.5 秒。
#
#   曲线（`_veh_sigma_at(step)`，0 ≤ step ≤ 30）：
#
#       step 0   r=0.0     ┐  ← 起点：屏幕上是**旧数据**，完全清晰
#       step 1   r=1.8     │ 淡入：等差爬升（这 650ms 里数据没换）
#       ...      ...       │ 0 → 24 用 13 档 = 650ms
#       step 13  r=24.0    ┘ 峰值 ← **数据就在这一档换**（`_veh_flush_pending`）
#       step 14  r=20.74   ┐  ← 从这里起屏幕上是**新数据**
#       ...      ...       │ 淡出：等比衰减（沿用 od196 定案，每档 −13.6%）
#       step 30  r=0.0     ┘ 24 → 0.35 → 0 用 17 档 = 850ms
#
#   ⛔ **淡入用等差、淡出用等比**，两者刻意不同：
#     · 淡出的"观感强度"是相对的（24→22.8 肉眼看不出，1.2→0 是最猛的一下），
#       必须等比才能让整段变化率恒定 —— 这是第 17 次报障「背景在抖动」的定案
#       （见 `_VEH_SIGMA_DECAY`）。
#     · 淡入正好相反：从 0 开始时，等比的"每档同比例"意味着 **0 永远是 0**
#       （0 × k = 0），根本爬不起来。等差 0 → 1.846 → 3.69 … 每档 +1.85px，
#       观感上是"一点点糊上去"，符合用户要的"淡入"。
#   ⛔ 峰值必须落在 `_VEH_SIGMA_MAX`（24.0）：低于它用户会说"糊得不够"，
#     高于它（>28）在 489px 宽的 viewport 上会把整行文字糊成色块。
_VEH_FADE_IN_STEPS = 13        # 0 → 24 用 13 档（650ms）
_VEH_PEAK_STEP = _VEH_FADE_IN_STEPS
# ⛔⛔⛔ 半径必须按**等比**衰减，不能按等差（2026-12-01 第 17 次报障根治）。
#
#   原来写 `radius = MAX * (1 - step/steps)`（等差，24 → 22.8 → 21.6 …）。
#   模糊的"观感强度"是**相对**的：24→22.8 只降 5%，肉眼看不出；1.2→0 降 100%，
#   是整段里最猛的一下。真机逐帧量"锐度"（行方向梯度能量，R53/R60）：
#       0~600ms   1.117 → 1.276   （变化 14%，几乎静止）
#       600~1000ms 1.276 → 1.877  （变化 47%）
#       最后一档  1.877 → 3.915  （**一步翻 2.1 倍**）
#   也就是前面 700ms 几乎没动、最后 200ms 猛地清晰 —— 用户说的
#   「切换车号的时候为什么背景在抖动」就是这段"憋着不动然后一抖"。
#
#   ✅ 改成等比：每档降同一个百分比（下方 DECAY≈0.864，每档 −13.6%），
#      整段观感变化率恒定，收尾落在 0.35px（肉眼已是清晰）。
#
# ⛔⛔⛔ 最后一档必须把半径写成 **0.0**，而且 `_VehRegionBlur.draw()` 在半径
#   进入「肉眼无感区」时就整幅直画（`< _VEH_SIGMA_INVISIBLE`）。
#   第 18 次报障时这条还是 `<= 0.0`，只挡住了"拆 effect 那一拍"；
#   第 21 次报障发现真正的裂缝在**跨渲染路径那一拍**，于是补了 α 混合带。
#   完整推导见下面 `_VEH_SIGMA_FADE_TOP` 与 `draw()` 里的长注释。
_VEH_SIGMA_FLOOR = 0.35        # 收尾半径：小到看不出糊（下一档直接归零）
# 「肉眼已无模糊」的半径上界 = 快车道切换阈值。
#
# ⛔⛔⛔ 取 **1.6**，不是 1.0（2026-12-02 第 21 次报障定案，别改小）。
#
#   实测（`devtools/_probe_r79_sync_per_radius.py`，把 BitBlt 放进
#   `draw()` 里同步抓，半径↔画面**逐档精确对齐**）：
#
#       r=1.5039  vs 上一档 max=  9   （平滑）
#       r=1.2999  vs 上一档 **max=189 / 103476 px**   ← 整块重栅格化
#       r=1.1235  vs 上一档 max= 19
#       r=0.8394  vs 上一档 max= 36   （切进快车道，但幅度温和）
#       r<=0.7255 vs 上一档 max=  0   （此后到拆 effect 全程 0）
#
#   ⇒ 项目里那次「闪」发生在 **1.504 → 1.300**。
#
#   为什么这里会是 1.5 而不是 1.0：纯 Qt 扫描（`_probe_r78_dpr_boundary.py`）
#   在离屏画布上测到两个实现切换点 —— radius=1.0（max=204）与
#   radius=1.6（max=32~34）—— 两者都**按设备像素**算。本项目 dpr=2.0，
#   而真正跑到屏幕上那次是 1.504→1.300（逻辑），即设备像素 3.008→2.600；
#   离屏测到的 1.6 在这个画布上对应逻辑 1.6、设备 3.2。两个浮点实现边界
#   不完全重合，取 **1.6** 能同时盖住两边。
#
#   ⛔ 别为了"让模糊多留一会"把这个值调小：调到 1.0 就等于把那次
#      max=189 的塌陷原样留下（已经试过，探针立刻复现）。
#   ⛔ 也别调大到 >2.0：模糊会过早结束，用户要的是"一秒左右都能看到糊"。
_VEH_SIGMA_INVISIBLE = 1.6
# 模糊层 α 从 1 淡到 0 的**上沿**。`[INVISIBLE, FADE_TOP]` 就是混合带。
#
# ⛔⛔⛔ 为什么必须有这个混合带（2026-12-02 第 21 次报障的真正根治）：
#
#   前两轮（od199 的 `<=0.0`、本轮的 `<1.0`、`<1.6`）都是**改切换点的位置**，
#   结果每次都只是把跳变挪一格，没有消除 —— R79 连测两遍，`max` 从 36 变成
#   189、再从 189 挪到 222。原因很简单：**"切"这个动作本身就会跳**。
#
#   只要某一拍还在走「圆角内 super().draw()（离屏位图，灰度抗锯齿）+ 圆角外
#   drawSource()（直画，次像素抗锯齿）」，而下一拍整块改成纯 drawSource，
#   两者就必然差一整个抗锯齿体系。R80 逐档量化（BitBlt 抓真实窗口）：
#
#       r=1.5039   vs 终态 mean=3.5693  >8=88781  >32=60067   锐度比 0.724
#       r=1.2999   vs 终态 mean=0.0000  >8=    0  >32=    0   锐度比 1.000
#
#   ⇒ 一拍之内「比终态软 28%、6 万个像素差 >32」直接归零。这就是用户的
#      「最后一帧闪/跳」。
#
#   ✅ 根治办法：**不再切，改成淡**。
#      `draw()` 现在先整幅 `drawSource()` 作清晰底，再把模糊层以 α 叠在圆角区
#      内，α 随半径在混合带里线性从 1 降到 0。
#
#   ⛔⛔ 上沿为什么是 **4.0**、α 为什么走 **平方**（R82 实测标定，别凭感觉改）：
#
# 模糊层 α 从 1 淡到 0 的上沿。`[INVISIBLE, FADE_TOP]` 就是混合带。
#
# ⛔⛔⛔ 为什么必须有混合带（2026-12-02 第 21 次报障的真正根治）：
#
#   前三轮（od199 的 `<=0.0`、本轮的 `<1.0`、`<1.6`）改的都是**切换点位置**，
#   每次都只是把跳变挪一格，没有消除。原因很简单：**"切"这个动作本身就会跳**。
#
#   只要某一拍还走「圆角内 super().draw() + 圆角外 drawSource()」，
#   下一拍整块改成纯 drawSource，两者就必然差一整个渲染结果。
#
#   ✅ 根治办法：**不再切，改成淡**。`draw()` 先整幅 `drawSource()` 作清晰底，
#      再把模糊层以 α 叠在圆角区内，α 随半径在混合带里线性降到 0。
#
# ⛔⛔ 上沿为什么是 **4.0**、α 为什么是**线性**（R83/R84 实测标定，别凭感觉改）：
#
#   R83 在同一真实 viewport、逐档强制 repaint 的同口径下，三种策略的
#   整段最大相邻帧差：
#
#       策略 A0（od199，阈值 0.0）        最大 182 @ 1.7399→1.5039
#       策略 A （阈值 1.6）               最大 212 @ 1.7399→1.5039
#       策略 B （α 混合，线性 TOP=4）      最大  37 @ 3.6067→3.1174
#
#   ⛔⛔ A0 与 A 的突变**都在 1.7399→1.5039**，而 A0 全程两层叠画、
#      一档都没切 —— 说明那一处是 **Qt 自己在切换内部实现**（R82 用
#      `R82_FORCE_BLEND=1` 强制全程叠画也复现：max=123 / n=1142）。
#      前几轮一直以为"我们的快车道切换"是元凶，方向错了。
#      α 混合带的真正价值就是**在跨过这一处之前把模糊层淡到 0**，
#      让 Qt 那次换实现发生在 α=0 的画面上 ⇒ 对它彻底免疫。
#      实测收尾段 r≤1.5039 之后 15 档全部 **0 px**。
#
#   ⛔ 上沿不能太小：TOP=2.6 时混合带只有 3 档、每档 Δα≈0.27，
#      实测残余 max=63（跳变被推到混合带内部）。TOP=3.0 是 51。
#   ⛔ 也别太大：TOP≥7 时实测 32~35（只比 37 好一点点），但混合带伸到
#      r≈7 那种"还明显发糊"的半径上，清晰底会从模糊层底下透出来形成
#      「清晰字芯 + 模糊光晕」的重影 —— 那正是用户第 11 次报障的样子。
#      取 4.0：混合带只覆盖 r∈[1.6, 4]（约最后 6 档），高半径侧 α 恒为 1，
#      完全没有重影风险。
#   ⛔⛔ α 必须**线性**（α = t）。R84 在同一窗口上穷举了 14 条候选曲线：
#
#          二选一 212 | 线性 37 | 平方 55 | 立方 75
#          反比幂 k=2 53 | k=3 62 | k=4 68 | k=5 73 | k=6 83 | k=8 103
#          线性 TOP=3 51 | TOP=4 37 | TOP=5.5 35 | TOP=7 32 | TOP=9 33
#
#      直觉上"Δα 应与 |模糊−清晰| 成反比、所以 α 该是高次/反比曲线"是**错的**
#      —— 那是按单像素 channel 差推的，而人眼看到的是整块区域的边缘锐度。
#      实测结论就是简单线性最好。
_VEH_SIGMA_FADE_TOP = 4.0


def _veh_fade_alpha(r: float) -> float:
    """半径 → 模糊层不透明度。`[INVISIBLE, FADE_TOP]` 内**线性**衰减。

    ⛔ 必须线性：R84 在同一真实 viewport 上穷举 14 条候选曲线实测，
      线性 37（最优）< 平方 55 < 立方 75 < 反比幂 53~103 < 二选一 212。
      细节见 `_VEH_SIGMA_FADE_TOP` 上方那段注释。

    抽成独立函数是为了能被 `devtools/_probe_r84_alpha_search.py` 整体替换，
    在同一窗口上遍历候选曲线实测（改动这段逻辑请先重跑那个探针）。
    """
    if r >= _VEH_SIGMA_FADE_TOP:
        return 1.0
    if r <= _VEH_SIGMA_INVISIBLE:
        return 0.0
    return (r - _VEH_SIGMA_INVISIBLE) / (
        _VEH_SIGMA_FADE_TOP - _VEH_SIGMA_INVISIBLE)
_VEH_SIGMA_DECAY = ((_VEH_SIGMA_FLOOR / _VEH_SIGMA_MAX)
                    ** (1.0 / max(1, _VEH_BLUR_STEPS - _VEH_PEAK_STEP - 1)))


def _veh_sigma_at(step: int) -> float:
    """第 `step` 档的高斯半径：**淡入（0→峰值）→ 淡出（峰值→0）**。

    第 24 次报障用户原话：「是要高斯模糊，包括淡入和淡出，一共1.5S，
    切换好的一瞬间开始淡入」。`step` 取 0…`_VEH_BLUR_STEPS`。

        step 0                r = 0.0       ← 起点：完全清晰（这就是"淡入"的开头）
        step 1 … 13           r = 0 → 24    等差爬升，13 档 × 50ms = 650ms
        step 13（= PEAK）     r = 24.0      ← 峰值
        step 14 … 29          r = 24 → 0.35 等比衰减，17 档 × 50ms = 850ms
        step 30               r = 0.0       收尾（快车道，与无 effect 逐像素一致）

    ⛔ 淡入必须等差、淡出必须等比，两者**刻意不同**（完整推导见 `_VEH_FADE_IN_STEPS`
      上方那段）：等比从 0 出发永远停在 0，等差从 24 出发又会让"最后一下最猛"。

    抽成独立函数是为了能被探针整体替换 / 逐档断言（`devtools/_probe_r108_*`）。
    """
    s = max(0, min(int(step), _VEH_BLUR_STEPS))
    if s <= 0:
        return 0.0
    if s < _VEH_PEAK_STEP:
        return _VEH_SIGMA_MAX * s / _VEH_PEAK_STEP
    if s >= _VEH_BLUR_STEPS:
        return 0.0
    return _VEH_SIGMA_MAX * _VEH_SIGMA_DECAY ** (s - _VEH_PEAK_STEP)
_VEH_CORNER = 14.0             # 圆角半径（逻辑像素，四角都要）
# region 左右相对 viewport 的内缩量。**必须是 0**（2026-12-01 第十三轮定案）。
#
# ⛔⛔ 原来写 4.0，理由是"左右各留 4px 既不裁字也不贴边"——**这条理由是错的**。
#    真机逐标签量墨迹（devtools/_probe_r37_blur_region.py，56 个标签）：
#    「数据判读」「电压范围」「断线阈值」「温度范围」「历史采样间隔」「SOC」
#    「材质效果」「开屏动画」「动画文件」「动画帧率」「显示补零」「接收区字体大小」
#    …… 墨迹左缘**全部是 x=0**。region 从 x=4 起 ⇒ 每一行标签第一个字的左边
#    都被剥出一条 4px 的**未模糊清晰竖条**，用户第 13 次报障原话
#    「高斯模糊的范围也控制的不好」「不高斯模糊的地方就不要动」就是它：
#    该糊的没糊到，那条边看着就像"没动过的地方"混在模糊区里。
#
#    左右贴满 viewport(0 .. vp.width()) 之后，字符一条不漏，且**不越面板边框**
#    —— viewport 本身就在滚动区内壁，已经是边框之内。
#    圆角不会因此切字：region 顶在「导入/导出/在线车库」行的底边(y=116)，
#    圆角 14 只吃到 y=130，而 region 内第一个标签「数据判读」墨迹从 y=133
#    才开始（探针实测），楔形完全落在行间空白里。
_VEH_SIDE_INSET = 0.0


def _veh_outer_path(painter, inner: QPainterPath) -> QPainterPath:
    """「整个绘制目标 − 圆角矩形」= 圆角以外那一整片。

    effect 的 `draw()` 里 painter 已经绑到一张比控件更大的离屏图上
    （`device()` 实测 1066×1264，控件 viewport 是 489×528@dpr2 = 978×1056），
    所以直接取 `device().rect()` 作外框最稳 —— 用控件尺寸当外框会漏掉
    四周那圈 blur margin，那圈会露出上一层的残像。
    """
    outer = QPainterPath()
    try:
        rect = QRectF(painter.device().rect())
    except RuntimeError:
        rect = QRectF(0, 0, 4000, 4000)
    outer.addRect(rect)
    return outer.subtracted(inner)


class _VehRegionBlur(QGraphicsBlurEffect):
    """车号切换转场：viewport 的**局部圆角**高斯模糊，只有一份真实内容。

    ⛔ 这是 `QGraphicsEffect`（绘制过滤器），不是覆盖层控件。Qt 每帧把 viewport
    的真实内容交给父类渲染，本类在 `draw()` 里做一次合成：

        整幅           → `drawSource()` 画清晰源图（Qt 自己定位，不透明）
        圆角矩形内     → 再按 α 叠一层 `super().draw()` 的模糊源图

    所以屏幕上任何时候都只有**一份内容**，不是两份不同内容按 α 交叉溶解
    —— 物理上不可能出现重影/叠字。α 只作用于**同一份内容的模糊副本**，
    且在混合带内随半径线性归零（见 `_VEH_SIGMA_FADE_TOP`）。

    ⚠️ 历史上这里写过「⛔ 绝不碰 `painter.setOpacity()`」——**那条已作废**
    （第 21 次报障）。

    ⛔⛔ 清晰层**只能用 `drawSource()`**，不能用 `sourcePixmap()` + `drawPixmap(0,0)`：
    后者拿不到 Qt 内部的 blur margin offset（实测 sigma 6→24 时偏 16→61 逻辑px），
    会让内容在整个淡出过程中斜向滑动、并漏进控件右边的滚动条沟槽
    （用户第 16 次报障截图右侧那串圆角残影）。
    探针 `devtools/_probe_r47_offset_fix.py` 逐像素验证：修复后标记块零位移、
    沟槽零越界、region 以上与无 effect 基准逐像素一致。

    ⛔⛔⛔ **调用顺序 = 先 `super().draw()` 再 `drawSource()`**，别反
    （2026-12-02 第 23 次报障「高斯模糊怎么没了」，R102~R106 定案）。
    反过来会让 `super().draw()` 一个模糊像素都画不出来（实测变化 1630/805872 px，
    只有零星重绘过的小控件被糊了一下），屏幕上就只剩清晰层 —— 见 `draw()` 里的长注释。
    """

    def __init__(self, region: QRectF, corner: float = _VEH_CORNER,
                 parent=None) -> None:
        super().__init__(parent)
        self.region = QRectF(region)
        self.corner = float(corner)
        self.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
        self.setBlurRadius(_VEH_SIGMA_MAX)

    def draw(self, painter) -> None:
        region = self.region
        r = self.blurRadius()
        # ⛔⛔⛔ 半径进入「肉眼无感区」就整幅直画（快车道）。
        #
        #   （2026-12-02 第 21 次报障「从源码上解决，还是没有一点变化」定案）
        #
        #   阈值取 `_VEH_SIGMA_INVISIBLE`（=1.6）而不是 0.0：
        #
        #   一、**Qt 侧**：`QGraphicsBlurEffect` 的 blurRadius < 1.0 时**完全不
        #      产生模糊**（本机实测 0.97 / 0.90 / 0.72 / 0.542 / 0.35 / 0.10
        #      六档画面彼此逐像素完全相同）。半径一进 <1.0，圆角内糊图与清晰
        #      源图已经是同一张 —— 继续走叠画毫无收益。
        #
        #   二、**抗锯齿侧**：只要还走叠画，圆角 path 内那一层就来自
        #      `super().draw()`，即**离屏位图**；离屏目标上的文字抗锯齿与直画
        #      不是同一套（次像素 vs 灰度）。真机逐帧实测
        #      （devtools/_probe_r74_locate_collapse.py）：
        #        t=983ms  r=1.74  纯灰阶、略糊
        #        t=1044ms r=1.50  **整块塌陷** max=189、79973 px 同时变
        #      按 64 行条带求最佳补偿位移：恒为 (0,0)、残差比 1.00~1.30
        #      ⇒ **不是位移，是重栅格化**。
        #
        #   ⛔⛔ 但光有这个"切"完全不够 —— 它只保证进了快车道之后不再跳，
        #       **从上一档切进来的那一拍本身仍然是一次硬切**。R83 实测：
        #       阈值 1.6 的纯二选一，最大相邻档差 **212**（@1.74→1.50）；
        #       od199 的阈值 0.0 是 **182**（同在 1.74→1.50）；
        #       而全混合（下面那段）是 **37**。
        #       ⚠️ 注意 182 那次是**全程两层叠画、一档都没切**也一样有，
        #       说明 1.74→1.50 那处是 **Qt 自己换内部实现**，不是我们的路径切换。
        #       ⇒ 跨路径的硬边必须靠下面的 α 混合带摊薄，光调阈值治不好。
        if r < _VEH_SIGMA_INVISIBLE:
            self.drawSource(painter)
            return
        if not region.isValid() or region.isEmpty():
            self.drawSource(painter)
            return

        # ⛔⛔⛔ 混合带：[INVISIBLE, FADE_TOP] 内把模糊层的 α 从 1 **线性**降到 0。
        #
        #   为什么不是"两层叠画 or 直画"二选一（2026-12-02 第 21 次报障定案）：
        #   二选一必然在某个半径上发生**整块渲染结果切换**，跨路径那一拍
        #   的像素差 ≈ 整个区域（R80 实测 6 万个像素差 >32，锐度一步跳 28%）。
        #   换成 α 渐变后，同一档半径下输出是「清晰底 + α×模糊层」，
        #   α 连续 → 输出对半径连续。
        #
        #   ⛔⛔ α 曲线必须**线性**（R84 实测穷举 14 条候选，别改成"更聪明"的曲线）：
        #
        #      二选一 212 | 线性 37(最优) | 平方 55 | 立方 75
        #      反比幂 k=2 53 | k=3 62 | k=4 68 | k=5 73 | k=6 83 | k=8 103
        #
        #      直觉上"Δα 应与 |模糊−清晰| 成反比、所以 α 该走反比幂"是**错的**：
        #      那是按单像素 channel 差推的，而人眼感知的是整块区域的边缘锐度。
        #      形状（TOP=4.0, INV=1.6）：
        #          r>=4.00 α=1.000   r=3.61 α=0.836   r=3.12 α=0.632
        #          r=2.69 α=0.456    r=2.33 α=0.304   r=2.01 α=0.172
        #          r=1.74 α=0.058    r<=1.6 α=0
        #
        # ⛔⛔⛔ **绘制顺序：模糊层必须最先，清晰层永远在后**（2026-12-02 第 23 次报障
        #    「高斯模糊怎么没了」的根因，R102~R106 定案）。
        #
        #    od200 写的是「先 `drawSource()` 铺整幅清晰底，再在圆角内叠 α 模糊层」。
        #    那条注释当时写的是「顺序不能反，`drawSource()` 不透明会把模糊层盖掉」。
        #    **前半句对、后半句错** —— 真正的原因是**方向反了会双向失效**：
        #
        #      · 先 `drawSource()` 之后，`super().draw()`（QGraphicsBlurEffect）
        #        **一个模糊像素都画不出来**。真机实测（R103，同半径 24、同现场）：
        #            现行结构（drawSource → super）  变化 1630 / 805872 px  ⛔ 等于没糊
        #            去掉 clipPath 同结构             变化 1630 px           ⛔ 不是裁切问题
        #            只调 QGraphicsBlurEffect.draw() 变化 207053 px         ✅ 糊了
        #            离屏 vp.grab() 同一 effect       锐度 1.23 vs 8.76      ✅ 糊了
        #        也就是说**模糊层被前一次 drawSource 静默废掉**（不报错、不抛异常），
        #        屏幕上只剩那张清晰底 ⇒ 用户看到的正是「高斯模糊没了」。R101 逐帧
        #        抓整段 1.5 秒：半径 24→0 在正常降，但 screen 锐度比恒为 1.001。
        #
        #      · 反过来（super → drawSource）则**能盖上去**（R104-F：0px 变化 = 全盖）。
        #        所以只要让压在上面的清晰层**带 α**，就得到
        #            (1-α)·清晰 + α·模糊
        #        这跟 od200 想要的「清晰底 + α 模糊层」数学上完全等价，但**画得出来**。
        #        R106 实测 α 混合带（TOP=4.0, INV=1.6）逐档锐度：
        #            r=24.0 a=1.000 锐度 7.05   r=6.0  a=1.000 锐度 7.67
        #            r=3.61 a=0.837 锐度 9.57   r=2.01 a=0.171 锐度 15.69
        #            r=1.74 a=0.058 锐度16.69   r<=1.6 a=0    锐度 17.16（清晰）
        #        相邻档最大像素差 **39**（纯二选一 212、od199 阈值 0.0 是 182），
        #        且 1.60→1.30 那一跳（纯二选一时 max=222 / 54774px）被摊成 **0**。
        #
        #    ⛔ 别把这三步换回「先清晰后模糊」：那会立刻退回"屏幕上完全没糊"。
        #    ⛔ 也别删第 ③ 步（圆角外补清晰）：effect 会接管整个控件的绘制，
        #       region 以外不补就是空白。
        alpha = _veh_fade_alpha(r)

        path = QPainterPath()
        path.addRoundedRect(region, self.corner, self.corner)

        # ① 模糊层（圆角内，不透明）：全段最先画，之后任何 drawSource 都不会废掉它。
        painter.save()
        try:
            painter.setClipPath(path)
            super().draw(painter)      # 父类自带 blur margin offset 校正
        finally:
            painter.restore()

        # ② 半透明清晰层压在模糊上 ⇒ (1-alpha)·清晰 + alpha·模糊，alpha 连续。
        #    alpha=1.0（远段）时这一层完全透明，等价于纯模糊。
        if alpha < 1.0:
            painter.save()
            try:
                painter.setClipPath(path)
                painter.setOpacity(1.0 - alpha)
                self.drawSource(painter)
            finally:
                painter.restore()

        # ③ 圆角外补清晰：region 以外原本就没糊，但 effect 顶替了整个绘制。
        painter.save()
        try:
            painter.setClipPath(_veh_outer_path(painter, path))
            self.drawSource(painter)
        finally:
            painter.restore()


class SettingsDialog(QDialog):
    """应用设置。确定后由调用方读 values() / hidden_buttons() 落盘并生效。

    ``on_glass`` / ``on_buttons`` / ``on_custom`` 是拖动滑杆、拨动开关时的
    实时回调 —— 面板是模态的，但主窗口仍然能重绘，所以背后的界面会立刻跟着
    变，所见即所得。取消时调用方负责回退。
    ``on_custom(key, value)`` 是**注册表里滑杆**的通用实时回调（值已按 scale
    换算成显示值）；面板不认识任何具体配置项，要不要实时生效由主窗口决定。
    """

    def __init__(self, theme_mode: str, glass: int = DEFAULT_GLASS,
                 button_specs=(), hidden_buttons=(), on_glass=None, on_buttons=None,
                 parent: QWidget | None = None, on_custom=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setModal(True)
        # 先给个初值，真正的下限在本函数末尾按内容算出来（PANEL_MIN_W 兜底）
        self.setMinimumWidth(PANEL_MIN_W)
        self._on_glass = on_glass
        self._on_buttons = on_buttons
        self._on_custom = on_custom
        self._button_switches: dict[str, Switch] = {}
        # 构造期的首次 _sync_vehicle_rows **不许**跑过渡动画（面板还没上屏，
        # 动画只会让打开面板那一瞬间的行数是"长到一半"的样子）。
        self._veh_allow = False
        # 模糊过渡的四个实例字段：模糊器 + 定时器各复用一个实例，不再每次新建。
        # (viewport, effect) 二元组；effect 由 Qt 接管所有权，别缓存裸 effect
        self._veh_overlay: tuple | None = None
        self._veh_timer: QTimer | None = None
        self._veh_step = 0
        # 等到**模糊峰值**才落盘的数据（第 24 次报障②定案）：
        # (cells, temps)，None = 没有待落数据。见 `_veh_start` 第 ①⑤ 步。
        self._veh_pending: tuple[list[int], list[int]] | None = None
        # 标题栏主题跟着本次打开的方案走（跟随系统则当场解析），showEvent 里应用
        self._scheme = (detect_system_scheme() if theme_mode == "system"
                        else theme_mode)
        # G3（2026-11-29 第六轮）：行标签的目标宽度（0 = 还没量）。
        # 建完表后由 `_equalize_label_widths()` 统一回填 —— 那时才知道全表
        # 究竟哪一枚标签最宽（含车辆节/日志节/协议节这些手写标签）。
        self._label_w = 0

        root = QVBoxLayout(self)
        # 2026-11-29 第七轮（用户图 2「不能把滑条到边框的距离缩小一点吗，太大了」）：
        # 右侧原来是 GAP + 6 = 24px，滑条（QScrollBar 宽 10）整条浮在离面板右缘
        # 24px 的位置，看着像多留了一条空槽。
        # 改成**右 10**（其余三边不动）：滑条右缘→面板右缘 24 → 10。
        # ⛔ 别把四边一起收：左/上/下 24px 是内容呼吸区，一起收会让面板显得挤。
        # ⚠️ 滑条本身还带 QSS `margin: 3px 2px`（左右各 2），视觉间隙实际
        #    = 10 + 2 = 12px，仍看得出贴着边、又不压边框。
        root.setContentsMargins(GAP + 6, GAP + 6, 10, GAP + 6)
        root.setSpacing(GAP)

        # 整个设置内容放进**一条**滚动区：面板矮屏放不下时整体滚动，
        # 不再是只有按钮清单自己滚（用户点名"统一的滚动条"）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # ⛔⛔ objectName 是给 QSS 用的**不透明底**开关（见 ui_theme 里
        #    `QScrollArea#settingsScroll` 那段长注释）。别顺手改名字：上面两条
        #    全局规则把 QScrollArea 设成 transparent，而车号转场的
        #    `_VehRegionBlur` 挂在 viewport 上，透明 viewport 被离屏渲染时
        #    文字的抗锯齿会和直画不同 ⇒ 收尾那一拍整片跳、淡出期间区域上方
        #    那条静止带也跟着变（用户第 20 次报障的两条症状）。
        scroll.setObjectName("settingsScroll")
        body = QWidget()
        body.setObjectName("settingsBody")
        body_layout = QVBoxLayout(body)
        # ⚠️ 右侧必须给滚动条留出空隙（12px）：widgetResizable 会把 body 拉到
        # 视口宽，字段（开关/下拉框）跟着拉伸到最右 —— 滑轨就贴着内容边缘画，
        # 看起来是"滑轨压住内容"（用户报的"滑轨与内容区域重叠干涉"）。
        # 实测字段右缘与滚动条左缘间隙为 0，留出 12px 后各归其位。
        body_layout.setContentsMargins(0, 0, 12, 0)
        body_layout.setSpacing(GAP)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        # ⚠️ 整个面板**共用一张表单**。以前是「主题 / 毛玻璃」一张、下面每个分节
        # 再各起一张，而 QFormLayout 的标签列宽是按**本表内**最宽的标签算出来的
        # —— 几张表的字段左边缘于是落在几个不同的 x 上（真机实测 127 / 136 / 153），
        # 用户看到的"整体不整齐"就是它。合成一张之后所有字段共用同一个左边缘；
        # 分节只靠「跨两列的小标题」区分。
        form = QFormLayout()
        # ⛔ 标签左对齐（用户 2026-11-27 起的一贯口径）。
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # 2026-11-28 三张截图「像这种间隔太远了」：QFormLayout 是两列栅格，
        # 标签列宽 = **全表最宽标签**（原「读串口时保持屏幕唤醒」=170px），
        # 所以「主题」(34px) 这种短标签后面必然空出 154px、控件被推到 x=212。
        # 实测（devtools/_probe_merge_gaps.py）：空隙 52~154px，全表 29 行里
        # 只有 1 行是 18px。栅格改不动（getWidgetPosition/setRowVisible 依赖行
        # 结构），所以走两步：
        #   ① 把那枚最宽的标签改短（customization: 「读串口时保持屏幕唤醒」
        #      →「读串口时保持唤醒」），标签列 170 → 136，**每一行**白省 34px；
        #   ② 列间间距 18 → 10。实测（_probe_r3b.py）字段列 x 212 → 170，
        #      全表 29 行空隙各减 42px，且无一行折行。
        # 2026-11-29 第六轮：改用 `_MERGE_GAP`（同值 10），**与合并行的
        # 组内/组间间距引用同一个常量** —— 用户点名"同一行左右间隔要相同"，
        # 两处再各写一个 10 迟早会漂。见上方 _MERGE_GAP 的说明。
        form.setHorizontalSpacing(_MERGE_GAP)
        # 2026-11-27 用户「调整一下设置里面各行间距」：12 → 8。分组之间另有
        # _caption 的上边距撑开，这里只收紧**普通行**之间的空隙，不碰横向。
        form.setVerticalSpacing(8)
        # ⛔ **不要**改成 WrapLongRows：它确实把 body 最小宽从 579 压到 392
        #    （2026-10-31 实测），但 QFormLayout 只在**字段**放不下时才把标签挪到
        #    上方，标签自己放不下时是**直接截断**—— 面板一窄，"材质强度""暂停定位
        #    行数（最大化）"这些标签就被切掉左边（截图见汇报）。面板的最小宽度
        #    由"最宽标签 187 + 间距 18 + 最宽字段（模组行）362"决定，想真正变窄
        #    只能动这两项，见 _build_vehicle_section 里的说明。
        self.form = form
        body_layout.addLayout(form)

        # 控件登记表要**最前面**建好：下面「车辆节之后、主题之前」提前生成的
        # 逐车显示行数（volt_rows/temp_rows）以及「界面材质」都要先登记进这两张表，
        # 否则 _build_custom_section 会覆盖/漏登（见下方主题一节之前的说明）。
        self._custom_widgets: dict[str, QWidget] = {}
        self._custom_rows: dict[str, tuple[QLabel, QWidget]] = {}

        # V3.1：CLI 控制开关放在下面的「数据管理」区（和日志 / 会话库 /
        # 协议 / MCP 同区）。这里先建好并登记，等那一节再 addRow；
        # _build_custom_section 按 _prebuilt 跳过它，不会重复生成一行。
        _ctl_spec = next((s for s in customization.specs()
                          if s["key"] == "cli_control"), None)
        if _ctl_spec is not None:
            self._cli_toggle = Switch("")
            self._cli_toggle.setFont(ui_font(11.0))
            self._cli_toggle.setChecked(bool(customization.get("cli_control")))
            self._cli_toggle.set_accessible_label(_ctl_spec["label"],
                                                  _ctl_spec.get("tip", ""))
            if _ctl_spec.get("tip"):
                self._cli_toggle.setToolTip(_ctl_spec["tip"])
            self._custom_widgets["cli_control"] = self._cli_toggle

        # 2026-11-03 用户：「不要喧宾夺主，把车辆信息放在设置界面的最上面」——
        # 车辆（电池箱）是整个接收区排版的**前提**，放第一屏；主题/材质/开屏动画
        # 都排到它后面。
        self._build_vehicle_section(form)

        # 「电压数据行数」「温度采集数据行数」：从「定制功能」里提到**主题上面**
        # （用户 2026-11-14 截图点名："这两个放在主题的上面"）。这两个是逐车显示行数
        # （volt_rows / temp_rows，0~64，0=自动），和主题/材质是同一组"界面观感"前置项，
        # 不该沉到最底下的定制功能节里。
        # 存储/默认值仍在 customization 的 register_int("volt_rows"/"temp_rows")，
        # 这里只是把它们那两行提前生成（_build_custom_section 会跳过这两个 key）。
        # 2026-11-27 二轮用户「这些都可以把两行弄在一行」：这两项并成**一行** ——
        # 行标签「电压数据行数」+ 电压框，紧跟小字「温度采集数据行数」+ 温度框。
        # ⛔ 两个框仍是各自独立的控件、各自登记、各自接
        #    currentIndexChanged→_on_rows_hint_changed（逐车语义一个都不能少）。
        #    2026-11-29 第七轮起它们从 ChevronSpinBox 换成 ChevronComboBox
        #    （用户「改成下拉的吧」），因此**取值要走 currentData()**，
        #    同步值要走 findData + setCurrentIndex —— 详见
        #    _sync_row_hint_widgets / custom_values。
        _rh_holder = QWidget()
        _rh_layout = QHBoxLayout(_rh_holder)
        _rh_layout.setContentsMargins(0, 0, 0, 0)
        _rh_layout.setSpacing(10)
        _rh_label: QLabel | None = None
        _rh_count = 0
        for row_key in ("volt_rows", "temp_rows"):
            spec = next((s for s in customization.specs()
                         if s["key"] == row_key), None)
            if spec is None:
                continue
            # 2026-11-29 第七轮（用户截图 #1「这个选择改成下拉的吧，从1开始」）：
            # 两个「数据行数」从**数字框**改成**下拉**，选项从 1 开始。
            # ⛔ 只改控件形态，存储值语义不变（仍是 volt_rows/temp_rows 的 int，
            #    0 = 自动 依然合法 —— 老配置里 0 要能正常落到「自动」项上，
            #    否则用户的车会突然从"自动"变成"1 行"）。
            # ⛔ 不要写死 1..64：上限取 spec["maximum"]（注册表会变的）。
            combo = ChevronComboBox()
            combo.addItem("自动", 0)
            for _n in range(max(1, int(spec["minimum"])), int(spec["maximum"]) + 1):
                combo.addItem(str(_n), _n)
            _cur = int(customization.get(row_key) or 0)
            _idx = combo.findData(_cur)
            combo.setCurrentIndex(_idx if _idx >= 0 else 0)
            if spec["tip"]:
                combo.setToolTip(spec["tip"])
            # 宽度沿用这一列的窄基准：SPIN_COMPACT_W(56) 是按"两位数 + 箭头"
            # 算的，而这里是下拉 —— 「自动」两个全角字 + chevron + 左右内边距
            # 更宽，用 56 会把「自动」裁成一个字，所以取专用的 ROWS_COMBO_W。
            combo.setFixedWidth(ROWS_COMBO_W)
            # connect 在 setCurrentIndex 之后 —— 建面板时那一次赋值不该被
            # 当成"用户改了"（与 _build_custom_section 的 else 分支同一口径）。
            combo.currentIndexChanged.connect(
                lambda _i, k=row_key, c=combo:
                self._on_rows_hint_changed(k, int(c.currentData())))
            if _rh_count == 0:
                # 首项的行标签留在表单 LabelRole 上（合并行的行名就是它）。
                _rh_label = self._label(spec["label"])
                # 2026-11-30（用户截图 #3「温度行数到数据框的距离要和电压行数
                # 到数据框的距离相等」）：行标签列定宽 122、左对齐，本行文字
                # 只有约 50px → 文字右缘到框空出 ~72px；而右半「温度行数」是
                # 容器内紧贴文字的小字，到框只有 10px。把**这一枚**改成右对齐，
                # 两处「文字右缘→框」就都是 10px。
                # ⚠️ 只改这一枚实例，不动 `_label()` / `_equalize_label_widths()`
                #    的全表左对齐口径（第八轮定案）—— 这里用户点名的是这一行。
                _rh_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                       | Qt.AlignmentFlag.AlignVCenter)
                # 让 `_equalize_label_widths()` 的"全表统一左对齐"跳过这一枚，
                # 否则收口时又会被改回 AlignLeft（那条函数在末尾无条件重设）。
                _rh_label.setProperty("right_align_exception", True)
                _rh_layout.addWidget(combo)
                _custom_label = _rh_label
            else:
                # 第二项起把原行标签收进字段区当行内小字（文案不变）。
                # ⛔ 用 _merge_caption 不用 _inline_caption：这是**完整设置名**
                # （"温度采集数据行数"），必须与左边的"电压数据行数"同字体，
                # 否则右边又粗又小（用户 2026-11-27 截图点名）。
                _custom_label = self._merge_caption(spec["label"])
                # 同 _build_custom_section 的合并分支：小标签必须水平 Fixed，否则
                # 被拉满字段列，把两个框顶到两端（QA 真机截图实证过）。
                _custom_label.setSizePolicy(QSizePolicy.Policy.Fixed,
                                            QSizePolicy.Policy.Preferred)
                # 2026-11-28「就一排分为两个部分，两个部分中间间距合适，
                # 占满一排」：中间放一个 stretch，与末尾那个对半分余量。
                # 左半 = 电压框，右半 = 「温度采集数据行数」+ 温度框。
                _rh_layout.addStretch(1)
                _rh_layout.addWidget(_custom_label)
                _rh_layout.addWidget(combo)
            self._custom_widgets[row_key] = combo
            self._custom_rows[row_key] = (_custom_label, combo)
            _rh_count += 1
        # 末尾再留一个 stretch，与上面那枚中间的**对半分余量**：两组各自
        # 贴着自己的一侧，中间与右端间距相等（2026-11-28 用户口径）。
        self._rows_hint_row: QWidget | None = None
        if _rh_count and _rh_label is not None:
            _rh_layout.addStretch(1)
            form.addRow(_rh_label, _rh_holder)
            # 两行并成一行后整行显隐要按**容器**走（拿 spin 找行位置会得 -1，
            # 见 _sync_row_hint_widgets）。
            self._rows_hint_row = _rh_holder

        # 2026-11-29 第九轮（用户截图 #2「这些给放个性化的上面」）：
        # 「数据判读」「SOC」两节从「个性化」**下面**提前到**上面**。
        # ⛔ 别用"建完再挪行"实现：QFormLayout 没有安全的行搬移，且组标题是
        #    独立 addRow 的 SpanningRole 行，搬一半必错位。这里是**再调一次**
        #    _build_custom_section，只建这两组（phase="early"），真正的 addRow
        #    按当前表单游标顺序发生 —— 于是它们天然落在下面「个性化」标题之前。
        # ⚠️ 顺序要求：必须在 _build_vehicle_section 之后（车辆在最上面）、
        #    「个性化」标题之前；且**必须早于** _build_custom_section(phase=
        #    "rest")，否则行序反过来。
        # ⚠️ 三张登记表由这一趟建（_first_pass），后面的 rest 那趟只往里加。
        self._build_custom_section(form, phase="early")

        # 2026-11-27 用户「这些都归纳为个性化」：主题 / 界面材质 / 材质效果 /
        # 开屏动画 / 动画文件 / 动画帧率 六项归到同一个「个性化」分组。
        # 标题必须走 _section_header（横线 + groupCaption），否则自测的
        # "每个 groupCaption 前一个是 sectionDivider"断言会挂。
        self._section_header(form, "个性化")

        self.cmb_theme = ChevronComboBox()
        self.cmb_theme.setFixedWidth(APPEARANCE_COMBO_W)
        for label, value in THEME_MODES:
            self.cmb_theme.addItem(label, value)
        index = self.cmb_theme.findData(theme_mode)
        self.cmb_theme.setCurrentIndex(index if index >= 0 else 0)
        # 2026-11-27 二轮用户「这些都可以把两行弄在一行」：「主题 + 界面材质」曾并成
        # **一行**（行标签「主题」+ 主题框，紧跟小字「界面材质」+ 材质框）。
        #
        # ⛔⛔ 2026-11-29 第十一轮**拆回两行**（用户截图 #5「我觉得设置界面的宽度
        #    还可以继续缩窄」）：并排时这一行的字段宽 = 110 + 10 + 70 + 10 + 110
        #    = **310**，再加标签列 122 + 间距 10 = 442 —— 它和「电压/温度数据行数」
        #    一起把整张表单顶到 442，是面板 510 的**唯一**成因（其余行收完之后
        #    最宽的也只剩 426）。
        #    两只下拉各自需要 110（最长条目「液态玻璃」68 + chrome 42），
        #    谁都不能再窄，所以唯一的减法就是**不让它们并排**：拆开后两行各
        #    242，面板当场让出 16~24px。
        # ⚠️ 代价是「个性化」组多一行高度（面板本来就能上下滚）。
        # ⛔ 别再为了"少一行"并回去 —— 并排 = 面板宽度下限 +16px，用户明确要窄。
        form.addRow(self._label("主题"), self.cmb_theme)

        # 面板刚建好时每个控件的**显示值**（custom_values 的基准，见 _snapshot_custom_baseline）
        self._custom_baseline: dict[str, object] = {}
        # ⚠️ _custom_widgets / _custom_rows 两张登记表已在 form 建好之后立刻初始化
        #    （见上方）：逐车显示行数（volt_rows/temp_rows）与「界面材质」都会提前登记，
        #    这里不再重复初始化，避免把已登记的条目清空。

        # 「界面材质」：先选材质、再调它的效果强弱。**这一对现在的顺序是
        # 「界面材质 → 材质效果」**（用户 2026-11-27：「界面材质和材质强度
        # 应该对调，材质强度改成材质效果」）——2026-10-22 曾要求反过来
        # （强度在上），本次按新诉求对调，别再改回去。
        # 存储/默认值仍在 customization 的 register_choice("material")，
        # 这里只是把它的那一行提前生成（_build_custom_section 会跳过它）。
        material_spec = next((spec for spec in customization.specs()
                              if spec["key"] == "material"), None)
        if material_spec is not None:
            self.cmb_material = ChevronComboBox()
            for option_label, stored in material_spec["options"]:
                self.cmb_material.addItem(option_label, stored)
            material_index = self.cmb_material.findData(customization.get("material"))
            self.cmb_material.setCurrentIndex(material_index if material_index >= 0 else 0)
            if material_spec.get("tip"):
                self.cmb_material.setToolTip(material_spec["tip"])
            self.cmb_material.setFixedWidth(APPEARANCE_COMBO_W)
            self.cmb_material.currentIndexChanged.connect(
                lambda _idx, s=material_spec, c=self.cmb_material:
                self._on_choice_changed(s, c))
            # 2026-11-29 第十一轮：不再并进「主题」那一行，**独立成行**（见上方
            # 主题行的说明：并排会让面板宽度下限 +16px）。
            # 行标签仍是完整设置名「界面材质」，字体走 `_label`（12.5pt 常规），
            # 与「主题」那一行完全同款 —— 视觉上就是两行并列的设置项。
            # ⚠️ `_custom_rows["material"]` 的书签标签就用这枚**真行标签**
            #    （以前是挂在合并行里的 `_merge_caption` 小字）。别再另建一枚
            #    游离 QLabel 当书签 —— 那会留下一个永远不上屏的孤儿控件。
            material_row_label = self._label(material_spec["label"])
            form.addRow(material_row_label, self.cmb_material)
            self._custom_widgets["material"] = self.cmb_material
            self._custom_rows["material"] = (material_row_label, self.cmb_material)

        # 材质效果（旧名「材质强度」）：0~100 无级，**两种材质共用**这一根滑杆。
        # 0 = 清玻璃（几乎只剩一层很淡的底色），100 = 材质拉满（各自特征最明确）。
        # 毛玻璃动的是颗粒与透明度，液态玻璃动的是镜面高光 / 内发光 / 中心提亮。
        self.slider_glass = GlassSlider(Qt.Orientation.Horizontal)
        self.slider_glass.setRange(0, 100)
        self.slider_glass.setValue(max(0, min(100, int(glass))))
        # 长度口径（用户 2026-11-27 截图：「材质效果的滑动长条可以弄得和动画
        # 帧率的一样长」）：**不再固定 176**，改成与滑杆行同一套 —— 滑杆吃满
        # 字段列的余量（stretch=1）、数值标签同一档 48px（2026-11-28 从 56
        # 收窄，间距 10→4），于是两根滑杆右端天然对齐、长度恒等
        # （实测同一面板下都是 328px）。
        # ⚠️ 历史口径留档：2026-11-21 曾要求整行与下拉框同宽 → 收到 176 反而
        #    比 490 窄；2026-11-26 又要求"别跟着下拉框缩"。两次都是**固定值**
        #    在跟别的控件比，本次改成"跟同一列里最宽的滑杆比"，不再出现漂移。
        _GLASS_LBL_W = _SLIDER_LBL_W  # 与 _build_slider_row 的数值标签同宽（对齐右端）
        _GLASS_GAP = _SLIDER_GAP
        self.slider_glass.setMinimumWidth(160)
        self.slider_glass.setToolTip(
            "拖动即可实时调整界面材质的效果强弱（毛玻璃与液态玻璃共用）")
        self.lbl_glass = QLabel()
        self.lbl_glass.setFont(ui_font(11.5))
        # ⛔ 用 setFixedWidth 而不是 setMinimumWidth（2026-11-27 实测踩过）：
        #    两根滑杆都是 stretch=1，谁右侧的标签宽，谁的滑杆就短。标签宽由自己
        #    的文字决定 —— "100%" 比 "120" 宽约 19px，且随字号/DPI 变，于是面板
        #    一拉宽两行就分出 473 vs 454 的差（用户要的是"一样长"）。
        #    钉死同宽后，两根滑杆在**任何面板宽度**下都严格等长、右端齐平。
        self.lbl_glass.setFixedWidth(_GLASS_LBL_W)
        self.lbl_glass.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._refresh_glass_label(self.slider_glass.value())
        self.slider_glass.valueChanged.connect(self._on_glass_changed)

        glass_row = QHBoxLayout()
        glass_row.setSpacing(_GLASS_GAP)
        glass_row.addWidget(self.slider_glass, 1)
        glass_row.addWidget(self.lbl_glass)
        glass_field = self._row(glass_row)
        # ⛔ 不 setFixedWidth：字段列有多宽就多宽，和「动画帧率」那一行同源。
        form.addRow(self._label("材质效果"), glass_field)

        # 2026-11-27 用户「这些都归纳为个性化」：开屏动画 / 动画文件从这里接到
        # 主题 / 界面材质 / 材质效果后面，与下面提前生成的「动画帧率」同属
        # 「个性化」一节。预览按当前主题挑变体 —— cmb_theme 已在上面建好。
        self._build_splash_section(form)

        # 「动画帧率」同样归进「个性化」：从 _CUSTOM_GROUPS 的「动画」组提前到
        # 这里生成（_build_custom_section 因 _prebuilt 会跳过它，空组不再插标题）。
        # 滑杆行的生成抽成 _build_slider_row，与原定制节共用同一份实现，值初始化 /
        # maximum_fn 夹取 / 复原按钮 / 两张登记表一个不少。
        # ⚠️ 必须在 _snapshot_custom_baseline() 之前生成，否则基准里缺这个 key。
        _anim_fps_spec = next((s for s in customization.specs()
                               if s["key"] == "anim_fps"), None)
        if _anim_fps_spec is not None:
            self._build_slider_row(form, _anim_fps_spec)

        # 「车辆」一节已经在**最上面**建好（见本方法开头，用户 2026-11-03：
        # 「不要喧宾夺主，把车辆信息放在设置界面的最上面」）。
        #  ⚠️ 与 customize 的说明一致：车辆档案**不走 register_* 注册表**（它不是
        #     标量），所以这一节是手写的，其余定制项仍按 specs() 自动生成。

        # v3.0 重排（用户 2026-11-25：「逻辑关联的挨在一起」）+ 2026-11-27
        # 「这些都归纳为个性化」修订：
        # 车辆 → 显示行数 → 【个性化：主题/界面材质/材质效果/开屏动画/动画文件/
        # 动画帧率】→【数据显示】→【数据判读】→【SOC】→【启动与窗口】→【其它】
        # → 界面按钮 → 数据管理（日志/会话库/协议/MCP）→ 版本。
        # 「开屏动画」「动画帧率」挪进「个性化」—— 它们和主题/材质一样都是
        # "界面观感"；原「动画」组因成员被提前，成了空组，不再插标题。
        # 「定制功能」：BMS 专用配置的统一管理入口。控件**按注册表动态生成**
        # （customization.specs()），以后加定制配置这里一行都不用改。
        # 2026-11-29 第九轮：「数据判读 / SOC」已由上面 phase="early" 那趟提前
        # 建好（在「个性化」上面），这里建**其余**的组（数据显示 / 启动与窗口 /
        # 其它）。phase="rest" 不会重新初始化三张登记表。
        self._build_custom_section(form, phase="rest")
        # 控件全部建好 → 立刻把"显示值"记成基准（见 _snapshot_custom_baseline：
        # 滑杆被量程夹小时，不能让"确定"把夹后的值当成用户改动落盘）。
        self._snapshot_custom_baseline()
        # 车辆一节的**首次同步**必须等「定制功能」建完：选车后要隐藏旧的三件套
        # （module_count / cells_per_module / temps_per_module），那三颗控件是
        # 上面按注册表生成的（见 _build_custom_section 里的 _custom_rows）。
        self._sync_vehicle_rows()

        # 开屏动画 / 动画帧率已提前并入上面的「个性化」节（2026-11-27）。

        if button_specs:
            self._build_button_section(form, button_specs, set(hidden_buttons))

        # 2026-11-30（用户截图 #2「这些也是」）：删掉「数据与接口」这个
        # 分组标题（横线 + 标题那一行）。日志 / 会话库 / 协议 / MCP 四节
        # 本身照常生成，只是不再有一行总标题 —— 用户要面板更紧凑。
        # ⛔ 各节自己的标题（"日志" / "会话数据库" / "协议" / "MCP Service"）
        #    保留，那些是每节内的定位锚点，自测也按它们查行。
        # 日志一节放在**界面按钮的下方**（用户点名），整段一起随面板滚动
        self._build_log_section(form)

        # 「会话数据库」：SQLite 每帧落库的入口（路径 / 近 N 天导出 / 统计）
        self._build_session_db_section(form)

        # 「协议」：解析规则可编辑（换一台 BMS 不用改 Python、不用重启）
        self._build_protocol_section(form)

        # 「MCP Service」：把 MCP 服务交给 Agent 的入口（2.1 新增，2.2 起这么叫）
        self._build_mcp_section(form)

        # V3.1：本地控制通道开关（默认关，需用户手动打开）
        self._build_cli_control_section(form)

        # 所有值框的文字**水平居中**（用户 2026-11-29 截图「把这种数据都放正中心」）。
        # 放在这里而不是逐个控件调用：本节所有值框都该是同一个观感，逐处手写
        # 一定会漏（改之前实测：面板里 20 个值框只有「赛季」+0.5 / 「模组数」
        # -0.5 是真居中，其余全贴左，最狠的「开屏动画」偏 -31px）。
        # ⛔ 只对**设置面板**生效：主窗口的发送间隔（"1000 ms"）、编码框、
        #    串口选择（两行显示）都靠各自的原生对齐，不在这里。
        self._center_all_values()

        body_layout.addStretch(1)

        # 版本号：面板最底部**居中的一行小灰字**，右边跟「检查更新」按钮。
        # 取自 version.py（唯一出处）。不做成表单里的一节 —— 那样它会跟设置项
        # 抢视觉、看着像多了一个配置分类（用户反馈"显示位置有点奇怪"）；
        # 沉到滚动区末尾居中，是常见桌面软件的惯例位置。
        from version import VERSION
        version_row = QHBoxLayout()
        version_row.setSpacing(10)
        version_row.addStretch(1)
        self.lbl_version = QLabel(f"CQUFSAE 串口助手 v{VERSION}")
        self.lbl_version.setFont(ui_font(10.5))
        self.lbl_version.setObjectName("groupCaption")
        version_row.addWidget(self.lbl_version)
        self.btn_check_update = InkButton("检查更新", variant="ghost")
        self.btn_check_update.clicked.connect(self._check_update)
        version_row.addWidget(self.btn_check_update)
        version_row.addStretch(1)
        body_layout.addLayout(version_row)

        # 仓库地址就挂在版本行正下方：点一下进 GitHub（用户点名要附上）。
        from version import REPO_URL
        repo_label = QLabel(
            f'<a href="{REPO_URL}">github.com/Charlie-lee123/CQUFSAEbatteryteam</a>')
        repo_label.setFont(ui_font(10.5))
        repo_label.setObjectName("groupCaption")
        repo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 链接默认在 QLabel 里是"看着能点其实不动"——必须开 openExternalLinks
        # 才会交给系统浏览器打开。
        repo_label.setOpenExternalLinks(True)
        body_layout.addWidget(repo_label)

        # 检查更新的网络会话：复用同一个 manager（QNetworkAccessManager 应当
        # 常驻而不是每次现建）。并发/超时/代理分层统一交给 updater.UpdateChecker
        # （见 _check_update），这里不再自己维护一套计时器。
        self._nam = QNetworkAccessManager(self)
        self._checker = None

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = InkButton("取消", variant="ghost")
        # ⛔ 不直接接 reject/accept：QDialog.done() 会**当场 hide()**，收场动画
        #    （面板缩回设置按钮）就跑在已经隐藏的窗口上 —— 用户看到的是"面板突然
        #    消失"，根本没有"回按钮去"这一段。统一走 done()，由它决定是否延后
        #    真正关闭（见本类末尾的 done()）。
        cancel.clicked.connect(self._request_close)
        confirm = InkButton("确定", variant="primary")
        confirm.clicked.connect(self._request_close)
        confirm.setDefault(True)
        self.btn_confirm = confirm
        buttons.addWidget(cancel)
        buttons.addWidget(confirm)
        root.addLayout(buttons)

        # ⛔ 560 只是**下限**，不代表够用：模块行（Module N / 电芯数量 /
        #    温度采集数量）在 560 宽下右侧输入框会被裁掉 —— 实测内容最小宽度
        #    603，探针数出 38 个控件越界 31~43px（devtools/_probe_settings_clip.py）。
        #    滚动区是 widgetResizable + 横向滚动条常关，越界部分直接被切，
        #    用户看到的是"温度采集数量那个框只剩一半"。
        #    这里按 body 的最小宽度把面板撑到刚够，窄屏才由竖向滚动条接管。
        #    ⚠️ body 的最小宽 = 最宽标签(187) + 18 + 最宽字段(模组行 362) + 12，
        #    想再窄必须动这两项（见 _build_vehicle_section 末尾的说明）。
        # 实测「面板宽 − body 宽 = 58」：外层边距 48 + 竖向滚动条 12 − 边框重叠 2。
        # 少算这几十像素的后果就是右侧控件被裁（老坑，见上面那段说明）。
        self._veh_allow = True          # 构造完成：之后的切换才有过渡
        # G3：全部行都建完了，现在统一把行标签钉成"最宽那枚"的宽度 ——
        # 必须在 setMinimumWidth **之前**做：标签变宽会影响 body 的最小宽。
        self._equalize_label_widths()
        # 面板宽 = body 最小宽 + 外层 chrome。
        # ⚠️ 2026-11-29 第十一轮：58 → **48**。58 是旧边距（左右 24+24）时代的
        #    经验值；第十轮把根布局边距收成 (24, 24, 10, 24) 之后实测
        #    「面板宽 − body 宽 = 48」（510 − 462），58 一直多留 10px。
        #    多留的后果不是"安全"，而是面板永远比内容需要的宽 10px ——
        #    用户第十一轮截图 #5 说的"还能继续缩窄"里就有这 10px。
        # ⚠️ 改动边距就要回来重算这个数（左右边距 + 竖向滚动条 12 + 边框 2）。
        chrome = 48
        self.setMinimumWidth(max(PANEL_MIN_W,
                                 body.minimumSizeHint().width() + chrome))

    def _equalize_label_widths(self) -> None:
        """把**每一行的左侧标签**钉成同一宽度 = 全表最宽的那枚。

        2026-11-29 第六轮，用户截图 #3：「像这样同一行左侧的文字和右侧的框
        之间的间隔要相同」。修的是 QFormLayout 两列栅格的一个固有表现：

        ⛔ 标签列的**列宽**取表内最宽标签，但每个标签控件自己只占 sizeHint 宽
           （LabelAlignment=AlignLeft 靠左摆），于是
           「标签右缘 → 字段左缘」= 列宽 − 本标签宽，**逐行不同**。
           真面板实测（devtools/_probe_settings_r6c.py）：
               历史数据采样间隔(136) → 10px
               SOC 数据来源(107)     → 39px
               时间戳显示(85)        → 61px
               动画帧率(68)          → 78px
               主题(34)              → 112px
           最大差 102px —— 正是用户圈出来的那条"间隔不一样"。
        ⛔ 给标签换 SizePolicy **完全无效**（Expanding/Minimum/Preferred 三种
           实测结果一模一样，见 _check/g3_label.py）：栅格不把余量分给标签列。
        ⛔ 改成"标签 + 字段都塞进跨列 holder"能做到，但那要动 23 处 addRow、
           且自测大量断言依赖 LabelRole/FieldRole —— 风险远大于收益。

        本函数的做法：**把每个标签都钉成最宽标签的宽度**。列宽本来就是那个值，
        于是每个标签精确撑满自己的列，`gap` 在**所有行**恒等于
        `setHorizontalSpacing(_MERGE_GAP)` = 10px。

        ⚠️ 只处理 `LabelRole` 上真正的 QLabel 行标签；跨列行（分区标题、
           分区横线、合并行的容器）没有标签列，天然跳过。
        ⚠️ 合并行**内部**的小标签（年/月/日/总电压来源…）不归这里管：它们走
           `_inline_caption` / `_merge_caption`，本来就只有 sizeHint 宽，
           与框之间的间距由 holder 的 spacing 控制（同为 `_MERGE_GAP`）。
        """
        form = getattr(self, "form", None)
        if form is None:
            return
        labels: list[QLabel] = []
        for row in range(form.rowCount()):
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            if item is None:
                continue
            widget = item.widget()
            if isinstance(widget, QLabel):
                labels.append(widget)
        if not labels:
            return
        # ⛔ 用 sizeHint 而不是 width()：此刻布局可能还没跑过一次，width() 是
        #    构造期的默认值（640/100），量出来会把整列撑爆。
        # ⛔ 加 2px 余量：MiSans 在个别 DPI 下 advance 会差 1px，钉得死死的
        #    会把最后一笔裁掉（"醒"字右边一竖被切）。
        widest = max(label.sizeHint().width() for label in labels) + 2
        self._label_w = widest
        for label in labels:
            label.setFixedWidth(widest)
            # 2026-11-30：「电压行数」那枚按用户要求右对齐（与右半的温度小字
            # 到框的距离相等），跳过全表左对齐收口。只此一枚，其余照旧。
            if label.property("right_align_exception"):
                continue
            # ⛔⛔ 2026-11-29 第八轮：**左对齐必须在这里再设一次**。
            #    这条函数是"建完表后统一收口"的，而此刻 `_label` 运行时
            #    `self._label_w` 还是 0（见 __init__ 里 `self._label_w = 0`
            #    之后才建表），所以 `_label` 里那个 if 分支**根本没执行**，
            #    只靠它是无效的 —— 第六轮实测改完 gap 仍是 87px 就是这个原因。
            #    ⚠️ 两处都要设：`_label` 里那次服务"宽度已知后新建的标签"，
            #       这里服务"建表时生成的整批"。少任一处就有一半行对不齐。
            label.setAlignment(Qt.AlignmentFlag.AlignLeft
                               | Qt.AlignmentFlag.AlignVCenter)

    def _request_close(self) -> None:
        """按钮要求关闭：确定/取消按发起者区分，其余（Esc / 窗口 X）算取消。"""
        sender = self.sender()
        accepted = sender is self.btn_confirm
        self.done(self.DialogCode.Accepted if accepted
                  else self.DialogCode.Rejected)

    def done(self, result: int) -> None:
        """关闭钩子：``_finish_hook`` 在场时**延后**真正关闭。

        主窗口（``_close_settings_dialog``）要先把面板缩回设置按钮再关，所以这里
        不直接调 ``super().done()``（那会立刻 hide）；只把结果转交出去。
        没有钩子时（自测直接构造面板）照旧立刻关闭。
        """
        hook = getattr(self, "_finish_hook", None)
        if hook is not None and self.isVisible():
            # 收场：正在跑的"选车号过渡"必须先落到终态（停表 + 拆 effect），
            # 否则收场动画里会把模糊帧留在面板上。
            self._veh_stop()
            hook(bool(result))
            return
        super().done(result)

    # ------------------------------------------------------------ 车辆

    # 旧的全局网格三件套：选车后整行隐藏（一套参数说话，见 _sync_vehicle_rows）。
    # 名字与 customization 里那三条 register_int 一一对应。
    # ⚠️ 「电压数据行数 / 温度采集数据行数」（volt_rows / temp_rows）**不在**这里：
    #    用户 2026-11-13 点名"这个要跟着车号走" —— 它们选车后照样露面，只是值改
    #    成读/写这台车自己的（见 _VEHICLE_ROW_KEYS 与 _sync_row_hint_widgets）。
    _LEGACY_GRID_KEYS = ("module_count", "cells_per_module", "temps_per_module")
    # 跟着车号走的两个「显示行数」：选了车就落在车辆档案里，没选车才写全局键。
    _VEHICLE_ROW_KEYS = ("volt_rows", "temp_rows")

    # 2026-11-29 第七轮（用户图 3「这些不用后面的上下箭头了，直接输入框手动
    # 输入修改就可以了」）：这些 key 的数字框**不画上下 chevron**。
    # 圈的是三组阈值/容差 —— 点箭头 ±1mV 毫无意义，还容易误触。
    # ⛔ 只登记"阈值/容差"这类语义；整数计数（暂停定位行数、模组个数…）
    #    用户没提，箭头对它们有用（一次 +1 正好），别顺手关掉。
    _NO_ARROW_KEYS: frozenset[str] = frozenset({
        "volt_limit_low", "volt_limit_high",   # 电压范围 2500~4500 mV
        "broken_wire_mv",                      # 断线阈值 400 mV
        "temp_limit_low", "temp_limit_high",   # 温度范围 0~55 ℃
    })

    # 2026-11-29 第九轮（用户截图 #2「这些给放个性化的上面」）：
    # 这两组要**提前**到「个性化」标题之前生成（车辆 → 显示行数 → 数据判读
    # → SOC → 个性化 → 数据显示 → 启动与窗口 → 其它），因为它们属于
    # "读数准不准"的**功能性**设置，而「个性化」全是界面观感 —— 用户先把
    # 判读调对，再挑皮肤，读起来顺。
    # ⛔ 实现上不是"建完再挪行"（QFormLayout 没有安全的行搬移），而是
    #    `_build_custom_section` 分**两趟**调：第一趟 phase="early" 只建这里
    #    列出的组，第二趟 phase="rest" 建其余。两趟共用同一份分组/合并逻辑。
    _CUSTOM_EARLY_GROUPS: tuple[str, ...] = ("数据判读", "SOC")

    # v3.0 定制功能的分组与组内顺序（用户 2026-11-25：「逻辑关联的挨在一起」）。
    # ⚠️ 只影响**面板里的显示顺序**，注册表 / 存储 / custom_values() 一概不动。
    # ⚠️ material / volt_rows / temp_rows 已提前到「主题」一节，不在这里。
    # ⚠️ 布局注意：_caption 自带上 8px 留白，组间天然有呼吸，不需要再垫空行。
    _CUSTOM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("数据显示", (
            "pad_zero",              # 显示补零
            "rx_font_size",          # 接收区字体大小（带预览行）
            # 2026-11-29 第十一轮（用户截图 #9「这个放到显示时间戳的上方」）：
            # 「高亮异常数据」原来排在整组**末尾**（暂停定位行数之后）。用户要它
            # 紧挨在「时间戳显示」那一排**上面** —— 读起来是"先决定异常要不要
            # 上色，再决定时间戳长什么样"，两者都作用在接收区那一屏上。
            # ⚠️ 只改**显示顺序**：注册表 / 存储键 / custom_values() 一概不动，
            #    `form` 里的行位置由这一份元组决定（见 _build_custom_section）。
            "highlight_errors",      # 高亮异常数据（挪到时间戳显示上方）
            "stamp_show_year", "stamp_show_month", "stamp_show_day",
            # 2026-11-29 用户「这个还是单独一行吧」：clock_show_date 退回**独立
            # 成行**，不再并进「时间戳显示」那一排（2026-11-27 曾并入）。
            # ⚠️ 顺序仍保持在 stamp_show_* 之后：它与时间戳是同一件事的两面，
            #    挨着排读起来顺；但它现在不是任何合并组的成员，位置自由。
            "clock_show_date",        # 时钟显示年月日（独立一行）
            "pause_snap_lines", "pause_snap_lines_max",   # 暂停定位行数
        )),
        ("数据判读", (
            "volt_limit_low", "volt_limit_high",   # 电压上下限
            "broken_wire_mv",                       # 断线阈值
            "temp_limit_low", "temp_limit_high",    # 温度上下限
            "history_interval",                     # 历史数据采样间隔
        )),
        ("SOC", (
            "soc_show",              # 显示 SOC 读数
            "soc_source",            # SOC 数据来源
            "volt_source",           # 总电压来源
            "soc_ekf4",              # SOC 四状态 EKF
        )),
        ("启动与窗口", (
            "startup_maximized",     # 启动时最大化
            "maximize_keep_taskbar", # 最大化时保留任务栏
            "send_collapsed_startup",# 默认折叠发送区
            "keep_awake_on_rx",      # 读串口时保持唤醒
        )),
        ("动画", (
            "anim_fps",              # 动画帧率
        )),
    )

    # 2026-11-27 用户「有些地方其实可以两行合成一行，或者调成一行」：把逻辑上
    # 同一件事的相邻项并成**一行**。key = 组内首 key（决定行插在哪、组标题挂
    # 在谁前面），值 = (新行标签, 成员 key 顺序)。⛔ 只动**布局**：每个成员照旧
    # 用自己 spec 建真控件并登记进 _custom_widgets / _custom_rows，存储键与
    # custom_values() 一概不变。首 key 全都不是任何组的"第一个 rendered key"，
    # 除了 volt_limit_low —— 它本来就是「数据判读」组首行，合并后组标题位置不变。
    _MERGE_GROUPS: dict[str, tuple[str, tuple[str, ...]]] = {
        # 2026-11-27 三轮：用户「时钟显示年月日和「时间戳显示」并成一排」——
        # 三个开关同属"时间戳显示什么"，合成一行。
        # ⚠️ 2026-11-29 用户「这个还是单独一行吧」：原本并列第 4 枚的
        #    clock_show_date 已**拆出去独立成行**（四枚挤一排太密，且它管的是
        #    右上角实时时钟、和时间戳不是同一件事）。别再并回来。
        "stamp_show_year": ("时间戳显示",
                            ("stamp_show_year", "stamp_show_month",
                             "stamp_show_day")),
        "volt_limit_low": ("电压范围", ("volt_limit_low", "volt_limit_high")),
        "temp_limit_low": ("温度范围", ("temp_limit_low", "temp_limit_high")),
        # 2026-11-27 二轮（用户 5 张截图点名「这些都可以把两行弄在一行」）：
        # 「暂停定位行数」+「行数（最大化）」、「SOC 数据来源」+「总电压来源」。
        "pause_snap_lines": ("暂停定位行数",
                             ("pause_snap_lines", "pause_snap_lines_max")),
        "soc_source": ("SOC 数据来源", ("soc_source", "volt_source")),
        # 2026-11-27 三轮：用户截图点名「启动时最大化」+「最大化时保留任务栏」
        # 两个开关并成一排。⚠️ startup_maximized 是「启动与窗口」组的**第一个
        # rendered key**（_CUSTOM_GROUPS 里它排第一）—— 合并后组标题
        # （_caption_before 兜底 + _section_header）仍挂在它前面，位置不变。
        # 第二枚开关的小字取**完整**的「最大化时保留任务栏」（2026-11-28 用户
        # 「这几个字显示完全」：之前削成「时保留任务栏」看着像被裁剪 —— 其实
        # 注册表 label 本来就是全名）。它已进 _MERGE_PLAIN_NAMES，走 12.5pt
        # 的 _merge_caption 与行标签同款，不会"一半粗一半细"。
        "startup_maximized": ("启动时最大化",
                              ("startup_maximized", "maximize_keep_taskbar")),
        # ⚠️ 下面两组**不在** _build_custom_section 里拼行：成员要么不是注册表 key
        #    （主题没有 customization 项），要么已经提前生成（volt_rows/temp_rows
        #    在 _build_theme_section 上方的手写循环里并成一行）。登记在这里是为了
        #    让"哪些 key 属于合并行"只有一个口径 —— 显隐/对齐/探针都按它判断，
        #    不会把合并行里的第二只控件当成独立字段去比对左边缘。
        "volt_rows": ("电压行数", ("volt_rows", "temp_rows")),
        "material": ("主题", ("material",)),
    }
    # 合并行前缀里属于**完整设置名**的那几个（不是"年"/"~"这类辅助标注）——
    # 字体必须与行标签 _label 一致（12.5pt 常规），不能用 _inline_caption 的
    # 10.5pt+groupCaption 粗体。用户 2026-11-27 五张截图点名。
    _MERGE_PLAIN_NAMES: frozenset[str] = frozenset({
        "最大化后暂停行数", "总电压来源", "最大化时保留任务栏",
    })
    # 2026-11-28「就一排分为两个部分，两个部分中间间距合适，占满一排」：
    # 这些合并行**曾经**在成员中点再插一个 stretch，与末尾那个对半分余量。
    #
    # ⛔⛔ 2026-11-29 **第六轮已停用**（_build_custom_section 里不再读它）。
    #    用户拿两张截图同时否掉了这套排法：
    #      · 3 成员组（时间戳「年/月/日」）中点落在第 1 枚之后 →
    #        「年」贴左、「月」「日」挤中间，行尾空 200+px（「这个排版给我排好啊」）；
    #      · 2 成员组（SOC 数据来源）→ 行标签到第一个框被推到 80px，
    #        而组内小标签到框只有 24px（「同一行左侧的文字和右侧的框之间的
    #        间隔要相同」）。
    #    现在统一口径是「成员紧挨、余量全归末尾 stretch」，全表间距一致。
    # ⚠️ 这张表**保留**只为记录"哪些 key 曾经是分组行"（探针/自测按它识别
    #    合并行分组），别再拿它去插 stretch。要恢复分组排布请连同
    #    selftest「合并行间距」那组判据一起改，否则必红。
    _SPLIT_MERGE_OWNERS: frozenset[str] = frozenset({
        "stamp_show_year", "pause_snap_lines", "soc_source", "startup_maximized",
    })

    # 合并行里各控件前面的小字：三个开关要「年 / 月 / 日」；两个范围只在
    # 第二个框前放「~」；SOC 那两只只在第二个框前放「总电压来源」；最大化那一行
    # 第二只开关前放「最大化时保留任务栏」。没登记的成员用原来的行标签做 _custom_rows
    # 的书签（不上屏）。
    _MERGE_PREFIXES: dict[str, str] = {
        "stamp_show_year": "年",
        "stamp_show_month": "月",
        "stamp_show_day": "日",
        # ⚠️ clock_show_date 已于 2026-11-29 拆回独立成行（用户「这个还是单独
        #    一行吧」），它现在**不是**合并组成员，不再需要「时钟带日期」这个
        #    区分用小字 —— 独立行的行标签就是注册表里的「时钟显示年月日」。
        "volt_limit_high": "~",
        "temp_limit_high": "~",
        # 2026-11-29 第十一轮（用户截图 #6「这个显示完全啊」）：注册表 label
        # 已从「行数（最大化）」改回「最大化后暂停行数」，这里跟着改 —— 两处
        # 必须**逐字一致**，否则 `_MERGE_PLAIN_NAMES` 认不出来，会退回
        # `_inline_caption`（10.5pt 粗体），同一行两半粗细分家。
        "pause_snap_lines_max": "最大化后暂停行数",
        # 2026-11-28 补全为完整设置名（注册表 label 本来就是「最大化时保留
        # 任务栏」，原先削成「时保留任务栏」看着像被裁剪）。
        "maximize_keep_taskbar": "最大化时保留任务栏",
        "volt_source": "总电压来源",
    }

    # ------------------------------------------------------------ 开屏动画

    def _build_splash_section(self, form: QFormLayout) -> None:
        """开屏动画：预设 / 跟随主题 / 自定义文件 + 预览。

        预设是 **扫** ``assets/splash/`` 得来的（用户把新动画丢进去、重开面板就能
        看到）；真正的解析与播放全在 ``splash_anim.py``，这里只做选择与预览。
        """
        import splash_anim
        self._splash_anim = splash_anim
        # 2026-11-03 用户：「既然动画选择里面有无动画选项了那就不需要开屏动画
        # 开关了」—— 去掉总开关，只留下拉（第一项就是「无」）。
        self.cmb_splash = ChevronComboBox()
        # 「无动画」= 直接进主界面。文案在 12.5pt 下只有 51px（完整显示需 99），
        # 是整组下拉里最短的一条；旧文案「无（直接进入）」要 167px，会把统一
        # 框宽逼回 176（用户 2026-11-26 又要框更窄，所以按他"无动画"的说法收短）。
        self.cmb_splash.addItem("无动画", "none")
        # 只列**方案**（planA / planB）：同一方案的浅色/深色是变体，播放时按当前
        # 主题自动挑（用户 2026-11-03：「只保留 planA、planB 这些选项，然后系统
        # 自动选择当前主题相同的动画」）。
        for plan in splash_anim.plans():
            self.cmb_splash.addItem(plan["label"], plan["id"])
        self.cmb_splash.addItem("自定义文件…", "custom")
        # 2026-11-21 起**不再按最长条目放宽**（那套算法把它撑到 233，比旁边两只
        # 210 的框多出 23px，用户点名"要对齐"）：整组统一 COMBO_W，最长条目
        # 119px < 内容区 128px，不会被截。
        self.cmb_splash.setFixedWidth(COMBO_W)
        index = self.cmb_splash.findData(splash_anim.choice())
        self.cmb_splash.setCurrentIndex(index if index >= 0 else 1)
        self.cmb_splash.currentIndexChanged.connect(self._on_splash_changed)
        form.addRow(self._label("开屏动画"), self.cmb_splash)

        path = splash_anim.custom_path()
        # 2026-11-30（用户「动画文件都没有显示完全」）：
        #   病根 = 这一行字段区只有 291px，两颗按钮按默认 pad=44 占掉
        #   124 + 78 + 2×8 = 218，路径标签只剩 **73px** ——
        #   连「未选择文件」(85px) 都被硬裁成「未选择文」（真机截图实证）。
        #   两刀：① 路径换成 _PathLabel（一行放不下折两行，第二行仍放不下
        #          才尾部省略，完整文件名在 tooltip）；
        #        ② 两颗按钮 pad=14 → 94 + 48 + 16 = 158，路径拿到 133px，
        #          「未选择文件」完整显示，长文件名也能折两行读完。
        #   ⚠️ 别退回普通 QLabel + 默认 pad：那就是用户截图里被裁的样子。
        self.lbl_splash_path = _PathLabel(
            Path(path).name if path else "未选择文件", ui_font(10.5))
        self.lbl_splash_path.setObjectName("groupCaption")
        # 2026-11-30（用户截图 #4「给我均匀分布」）：这一行改成路径/选择文件/
        # 预览三件各占一份等权 stretch。路径标签若钉 minimumWidth=80，会跟
        # stretch 打架（实测路径 0..80 与按钮 66..166 **重叠**）—— 降回 1，
        # 三等分每份约 99px，足够放下「未选择文件」70px；长文件名由 _refit
        # 折两行 + 尾部省略（全文在 tooltip）。
        # ⛔ 也别钉成「全文 advance+4」—— 那会把面板从 533 顶到 710
        #    （独立 QA 实测），违反 _PathLabel「不顶宽面板」铁律。
        self.lbl_splash_path.setMinimumWidth(1)
        self.lbl_splash_path.setToolTip(path or "选「自定义文件…」后在这里显示文件名")
        # 用户 2026-12-01（截图 4）：两颗按钮**均匀排列**，且框稍大一点。
        # pad 14 → 20（按钮宽 94→100、48→54）；两颗之间与行尾各一枚等权
        # stretch，让按钮间距与行尾空白相等。⛔ 路径标签仍用 _PathLabel
        # （"未选择文件"必须完整显示），stretch=1 吃掉剩余宽度；tooltip 不动。
        btn_pick = InkButton("选择文件…", variant="ghost", pad=20)
        btn_pick.clicked.connect(self._on_splash_pick)
        btn_preview = InkButton("预览", variant="ghost", pad=20)
        btn_preview.clicked.connect(self._on_splash_preview)
        # 2026-11-30（用户截图 #4「给我均匀分布」）：路径 / 选择文件 / 预览
        # 三件在字段区里**等距铺开** —— 每两件之间、以及末尾各一枚等权 stretch。
        # 旧版 path 带 stretch=1（独占剩余宽度），按钮挤在右边，间距不匀。
        # ⛔ 路径标签的 minimumWidth=80 保底仍在，不会被 stretch 竞争挤没。
        row = QHBoxLayout()
        row.setSpacing(8)
        # ⚠️ 三件都带 stretch=1（**加在 widget 上**，不是中间的 spacer）：
        #    _PathLabel 的 sizePolicy 是 Ignored，只放中间 spacer 时它拿不到
        #    任何余量（实测被压到 1px、文字变「未\n…」）。带 stretch=1 后
        #    QBox 会按 factor 分给它一份，短文案完整、长文件名折两行。
        row.addWidget(self.lbl_splash_path, 1)
        row.addWidget(btn_pick, 1)
        row.addWidget(btn_preview, 1)
        form.addRow(self._label("动画文件"), self._row(row))

    def _on_splash_changed(self, index: int) -> None:
        value = str(self.cmb_splash.itemData(index) or "theme")
        self._splash_anim.save_choice(value)

    def _on_splash_pick(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "选择开屏动画", str(Path.home()),
            "动画文件 (*.mp4 *.mov *.mkv *.webm *.avi *.gif *.webp "
            "*.png *.jpg *.jpeg *.bmp)")
        if not path:
            return
        self._splash_anim.save_custom_path(path)
        self._splash_anim.save_choice("custom")
        index = self.cmb_splash.findData("custom")
        if index >= 0:
            self.cmb_splash.blockSignals(True)
            self.cmb_splash.setCurrentIndex(index)
            self.cmb_splash.blockSignals(False)
        self.lbl_splash_path.setText(Path(path).name)
        self.lbl_splash_path.setToolTip(path)

    def _on_splash_preview(self) -> None:
        # 预览按下拉里当前选中的主题挑变体（与系统/固定浅深一致），让用户在设置里
        # 切主题后能立刻看到对应的开屏，不用重启软件。
        mode = str(self.cmb_theme.currentData() or "system")
        scheme = detect_system_scheme() if mode == "system" else mode
        preset = self._splash_anim.configured(scheme)
        if preset is None:
            QMessageBox.information(
                self, "开屏动画",
                "当前没有可预览的动画：请选择一个预设，或先「选择文件…」。")
            return
        # 预览自己就是一条独立置顶窗口，点一下/按任意键可跳过；不动主窗口。
        self._splash_anim.play(preset)

    def _build_vehicle_section(self, form: QFormLayout) -> None:
        """「车辆」一节：选车 / 新建 / 删除 / 改名 + 逐模组的电芯与温度采集数。

        数据全在 ``customization`` 的两个键里（vehicles JSON + vehicle 当前名），
        面板只是它的编辑器。三条设计取舍：

        - **车辆档案是"改一下立刻落盘"的**，不像别的定制项那样攒到按确定：
          它同时驱动接收区重排（改一格就该看到效果），而"确定"是可取消的 ——
          让重排效果与磁盘状态在一个可取消的事务里，用户永远说不清自己看到的是
          哪一版。代价是取消面板也回不去（文档在 customization / 本节说明）。
        - **模组个数=0 或没选车时，逐模组行整段不生成**，退回「定制功能」里那三个
          全局参数；选车后那三行**整行隐藏**，避免两套参数同时存在互相打架。
        - 每一行都是"左侧行标签 + 右侧控件"，与上面几节共用同一张表单，左边缘
          因此严格对齐（QFormLayout 的标签列宽按全表最宽算）。
        """
        self._section_header(form, "车辆（电池箱）")

        # ---- 赛季 / 车号行（用户 2026-10-22 定案）----
        # 原来是「车辆 [E74-2026 ▾] [新建] [删除]」。现在拆成
        #     赛季：[2026]   车号：[E74 ▾]   [＋]
        # 删除挪进「车号」的弹层：每条右端一个 ×，点了要二次确认（见
        # ChevronComboBox.delete_requested / _PopupItemDelegate._paint_delete）。
        # 主行只留"选"和"加"两个正面动作，删除这种破坏性操作不放在手边。
        #
        # ⚠️ **数据格式不变**：车名仍是「车号-赛季」（如 E74-2026），老档案原样
        #    可用；赛季与车号只是从名字里拆出来分别编辑（customization.split_vehicle）。
        # v3.0（用户 2026-11-25）：赛季从 ChevronSpinBox 改成 **ChevronComboBox**
        # —— 用户原话「设置里面的赛季做成下拉选择」。条目 = 年份 2000..2100，
        # 与原数字框量程一致；弹层条目走 _POPUP_MAX_ROWS 封顶 + 整行吸附
        # （同主题/SOC 来源那些下拉的既有行为）。
        # ⚠️ 数据格式不变：车名仍是「车号-赛季」，_current_season() 从
        #    currentText() 取值，存档链路一行不用动。
        self.spin_vehicle_season = ChevronComboBox()
        for _year in range(SEASON_MIN_YEAR, SEASON_MAX_YEAR + 1):
            self.spin_vehicle_season.addItem(str(_year))
        # 默认当年（不是量程下限）：没有赛季的老档案也得显示一个像样的年份。
        # ⚠️ 夹一下：当年若不在候选区间（比如 2031 年还在跑这台车），
        #    `year - MIN` 会越界成 -1 或 count()，下拉框直接空白。
        _now_year = QDate.currentDate().year()
        self.spin_vehicle_season.setCurrentIndex(
            max(0, min(self.spin_vehicle_season.count() - 1,
                       _now_year - SEASON_MIN_YEAR)))
        self.spin_vehicle_season.setFixedWidth(SEASON_SPIN_W)
        # 年份居中（沿用数字框时代 2026-10-23 的口径），和下面的电芯/温度数量框同一观感
        self.spin_vehicle_season.setCenterText(True)
        self.spin_vehicle_season.setToolTip(
            "赛季 = 车名的后半段年份（E74-2026 的 2026）。\n"
            "改赛季只决定「车号」里列哪些车，不会自动改到别的车。")
        self.spin_vehicle_season.currentIndexChanged.connect(
            self._on_season_changed)

        self.cmb_vehicle_number = ChevronComboBox()
        # 就地改写车号 = 改名（沿用"选车与改名合一"的老口径，回车/失焦生效）
        self.cmb_vehicle_number.setEditable(True)
        self.cmb_vehicle_number.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # ⚠️ 最小宽度必须给 **1**（2026-10-31）：可编辑 QComboBox 的
        #    minimumSizeHint 会按**内容**算（实测 102，minWidth 84 也只是把它
        #    压到 84），它自己撑住整行，面板就再也窄不下去。给 1 = 允许布局把
        #    它压到很小，宽度由 stretch 吃剩余空间决定（面板宽时它照样展开）。
        #    ⛔ 别写 0（Qt 把 0 当"没设过"，会退回 minimumSizeHint）。
        self.cmb_vehicle_number.setMinimumWidth(1)
        # 上限让"赛季/车号"两个框看着是一套的：面板拉宽时余量留给右侧空白，
        # 而不是把车号框拉成一条长条（用户 2026-10-22："优化一下这些框的大小"）。
        # 同时**不给 stretch**（下面是 pick_row.addWidget(..., 1) 那处被去掉了）：
        # 车号是"E74"这种短内容，带 stretch 会把框撑到 180px、看着比内容大一圈
        # （用户点名"这个框不需要这么大"）。去掉 stretch 后它按内容定宽，多余
        # 空间统一交给行尾的 addStretch 推到右边。
        self.cmb_vehicle_number.setMaximumWidth(160)
        # ⛔⛔ 2026-11-29 第六轮（G2）**必须钉死 sizeHint**：
        #    可编辑 QComboBox 的 sizeHint 按**最宽条目 + chrome** 算 = 100px，
        #    而 minimumSizeHint 因为上面给了 minWidth(1) 只有 1px —— **虚高 99px**。
        #    QHBoxLayout 的 sizeHint 是把每个 item 的 sizeHint 相加，
        #    于是整行虚报到 478（实测 devtools/_probe_g2_vehrow.py），
        #    QDialog 打开时用 layout().sizeHint() 定宽 → 面板被这条虚账撑到 538。
        #    面板上「车号→＋」「＋→模组数」之间那两截空白就是这么来的
        #    （用户截图 #2 抱怨的"用不了这么宽"）。
        #    真实需求 = "E74" 这类 3~4 字符 + chrome 42 ≈ 71，给 84 留足余量
        #    （最小内容长度 4 个字的 sizeHint 也是这个量级）。
        self.cmb_vehicle_number.setFixedWidth(_VEHICLE_NUMBER_W)
        # 车号居中（用户 2026-10-23）：显示与输入都居中，和旁边两个框一致
        self.cmb_vehicle_number.lineEdit().setAlignment(Qt.AlignmentFlag.AlignHCenter)
        # ⛔ 不设这条，sizeHint 会按最宽条目（「（未选择）」）算，把整行顶宽、
        #    右侧「＋」被裁。按"最短 4 个字"算，宽度由剩余空间决定。
        # ⚠️ 2026-11-28 实测：宽度硬下限来自 QComboBox 继承的 minimumSizeHint
        #    （裸控件 91px，叠全局 QSS padding 后 100px），与 minimumContentsLength
        #    无关。曾把 4 收到 3，车号框只从 102 缩到 100（"改了等于没改"），
        #    恢复 4 让 sizeHint 与 minHint 一致、避免布局抖动。要真缩只能覆写
        #    minimumSizeHint，但那是 ChevronComboBox 全局类、波及全项目，本次不做。
        self.cmb_vehicle_number.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_vehicle_number.setMinimumContentsLength(4)
        self.cmb_vehicle_number.set_item_delete_enabled(True)
        self.cmb_vehicle_number.setToolTip(
            "车号 = 车名的前半段（E74-2026 的 E74）。\n"
            "直接改写框里的车号 = 改名（回车或点别处生效）；\n"
            "展开后每条右端的 × 删除该车号（会二次确认）")
        # ⛔⛔ 2026-11-08 根治「车号被反复取消选中（0↔5）」：用 `activated`（**只有用户
        #    真正从下拉里选一项才发**），而不是 `currentIndexChanged`（`_refresh_number_combo`
        #    重建下拉时 setCurrentIndex/clear 也会发，且 blockSignals 挡不住它自激）——
        #    旧连接让"程序化重建 → 误当成用户取消选车 → 又重建"形成死循环，把模组行
        #    反复塌陷成 0 行（用户截图：模组数 5 却没有 Module 行 + 陈旧帧残影）。
        self.cmb_vehicle_number.activated.connect(self._on_vehicle_picked)
        self.cmb_vehicle_number.delete_requested.connect(self._on_vehicle_delete_requested)
        _number_line = self.cmb_vehicle_number.lineEdit()
        if _number_line is not None:
            _number_line.editingFinished.connect(self._on_vehicle_number_typed)

        self.btn_vehicle_new = IconButton(
            GLYPH_ADD, "在当前赛季下新建车号", size=28, glyph_size=14,
            hover_fill=False)
        # ⛔ 用户 2026-10-22：「这个加号不需要有边框」—— 不要用 ghost 药丸按钮
        #    （浅底 + 描边），改成**无静息底、无悬停底**的图标按钮：反馈只靠
        #    字形由 ink_2 提亮到 ink（和底栏那颗齿轮同一档）。
        self.btn_vehicle_new.setToolTip(
            "在当前赛季下新建车号：默认「新车 N」，结构按当前配置预填"
            "（旧模组个数 >0 就用它，否则 3 模组 × 25 电芯 × 8 温度）")
        self.btn_vehicle_new.clicked.connect(self._on_vehicle_new)

        # 改名失败时的短提示：平时藏起来（不占宽度），出错那两秒才出现
        # ⚠️ 提示文字必须**短**（同 MCP 那行），长文案会被裁掉
        self.lbl_vehicle_hint = QLabel("")
        self.lbl_vehicle_hint.setFont(ui_font(10.5))
        self.lbl_vehicle_hint.setObjectName("groupCaption")
        self.lbl_vehicle_hint.setMinimumWidth(1)      # 不能是 0（同日志行，见上）
        self.lbl_vehicle_hint.setVisible(False)

        # 模组个数（用户 2026-10-22 第三轮：赛季 / 车号 / 模组个数**并到一排**；
        # 2026-10-31 又**拆出去**：它顶宽 144px，是选车行里最贵的一格，而它本质
        # 是"这台车有几个模组"，跟下面「逐模组」是同一件事 —— 挪到 Module 1
        # 上方那一行，选车行立刻窄一截（用户点名"减少设置界面的宽度"）。
        self.spin_vehicle_modules = ChevronSpinBox()
        self.spin_vehicle_modules.setRange(0, 64)
        self.spin_vehicle_modules.setFixedWidth(MODULE_COUNT_W)
        self.spin_vehicle_modules.set_arrows_visible(False)
        self.spin_vehicle_modules.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.spin_vehicle_modules.setToolTip(
            "模组个数 = 下面「Module i」的行数；新增的模组沿用最后一个模组的配置，"
            "缩短则从末尾截断")
        self.spin_vehicle_modules.valueChanged.connect(self._on_vehicle_modules_changed)

        # 行内顺序：赛季：[..]  车号：[..]  ＋
        # 另外**去掉左侧的「车辆」行标签** —— 这一排自己已经说清是什么，多一个
        # 行标签只会把整排往右推（它还占着表单的标签列宽）。
        # 模组数（用户 2026-11-01：放回「车号」这一行，与赛季/车号/＋同排均匀分布）
        pick_row = QHBoxLayout()
        # 2026-11-29 第十一轮（用户截图 #5「还可以继续缩窄」）：8 → **6**。
        # 这一行是全表最宽的**跨列行**（没有行标签，横跨两列），它和
        # 「Module N」「电压/温度数据行数」并列决定面板宽度下限。
        # 行里有 9 处间距，每处收 2px → 一行省 18px，肉眼几乎看不出差别
        # （两端都有 stretch，中间的间距本来就是富余量分出来的）。
        pick_row.setSpacing(6)
        pick_row.addStretch(1)
        pick_row.addWidget(self._inline_caption("赛季："))
        pick_row.addWidget(self.spin_vehicle_season)
        pick_row.addSpacing(2)
        pick_row.addWidget(self._inline_caption("车号："))
        # ⛔ 不给 stretch：车号内容短（"E74"），带 stretch 会把它撑到 160px 上限、
        # 看着比内容大一圈。去掉后按内容定宽。
        pick_row.addWidget(self.cmb_vehicle_number)
        pick_row.addWidget(self.btn_vehicle_new)
        pick_row.addWidget(self.lbl_vehicle_hint)
        # 用户 2026-11-01 第二轮：「模组数要写上」—— 挪进这一行时把行标签
        # 弄丢了，框里只剩数字；补回行内小标签（与"赛季：""车号："同款）。
        pick_row.addWidget(self._inline_caption("模组数："))
        pick_row.addWidget(self.spin_vehicle_modules)
        # 整行均匀分布（两端留白一致）：和下方「导出/导入/在线库」那一排
        # 的分布感对齐（用户 2026-11-01："把这两行均匀分布"）。
        pick_row.addStretch(1)

        # 无行标签：单参 addRow 让它**横跨两列**，左边缘与其它行的标签列对齐
        self._vehicle_field = self._row(pick_row)
        form.addRow(self._vehicle_field)

        # ---- 车辆共享：导出 / 导入 / 在线库（2026-10-31 用户要求）----
        # 摆在"选车行"下面、"模组 i"上面：上面是"我在编辑哪台车"，下面是那台车的
        # 结构；共享是把**整车档案**搬来搬去，夹在中间最顺，也不会把逐模组那一片
        # （长度随模组数变）挤到按钮后面去。
        self.btn_vehicle_export = InkButton("导出车辆", variant="ghost")
        self.btn_vehicle_export.setToolTip(
            "把车辆档案（全部）另存成一个 .cqv.json 包，方便发给队友导入")
        self.btn_vehicle_export.clicked.connect(self._export_vehicles)
        self.btn_vehicle_import = InkButton("导入车辆", variant="ghost")
        self.btn_vehicle_import.setToolTip(
            "从别人给你的 .cqv.json 包导入车辆；同名的车按包里的结构更新")
        self.btn_vehicle_import.clicked.connect(self._import_vehicles)
        self.btn_vehicle_library = InkButton("在线车库", variant="ghost")
        self.btn_vehicle_library.setToolTip(
            "打开在线车库：浏览/导入别人的车，或把自己的车传上去")
        self.btn_vehicle_library.clicked.connect(self._open_vehicle_library)
        # 三颗**并排同一行**（用户 2026-10-31 明确要求：把这三个弄到同一行），
        # 文案去掉省略号。反馈文案（"✓ N 台"/"导入失败"…）一起算进等宽 ——
        # 否则一显示反馈，那一颗就被 setMinimumSize 顶宽、三等宽当场破掉。
        cell_w = _equalize_buttons(
            (self.btn_vehicle_export, self.btn_vehicle_import,
             self.btn_vehicle_library),
            extra_texts=("✓ 00 台", "✓ +00 台", "导出失败", "导入失败"))
        # 用户 2026-11-01 第二轮：「这个分布要均匀啊」—— 之前三颗锁死等宽后
        # 靠左挤成一团、右侧留一大截空白。改成**三颗等伸长平分整行**：宽度
        # 天然一致、两处间距一致、整行铺满。
        for button in (self.btn_vehicle_export, self.btn_vehicle_import,
                       self.btn_vehicle_library):
            # 2026-11-03 用户：「注意新增的按钮大小问题」—— 不再拉满整行，
            # 按等宽基准给死（反馈文案也不会撑宽），左对齐紧凑排列。
            button.setFixedWidth(cell_w)
        share_row = QHBoxLayout()
        share_row.setContentsMargins(0, 0, 0, 0)
        share_row.setSpacing(10)
        # 2026-11-03 用户：「这个要均匀排布，不要挤到一起」—— 四个 stretch 把三颗
        # 按钮**等距铺开**（按钮本身仍是紧凑等宽，不拉满）。
        share_row.addStretch(1)
        share_row.addWidget(self.btn_vehicle_export)
        share_row.addStretch(1)
        share_row.addWidget(self.btn_vehicle_import)
        share_row.addStretch(1)
        share_row.addWidget(self.btn_vehicle_library)
        share_row.addStretch(1)
        # 单参 addRow：横跨两列（左边缘与本节其它行对齐）
        self._vehicle_share_field = self._row(share_row)
        form.addRow(self._vehicle_share_field)

        # 模块还没落地时按钮置灰 + 说清原因（别让用户点了没反应）
        share = _vehicle_share_module()
        for button, entry, label in (
                (self.btn_vehicle_export, "export_to_file", "导出"),
                (self.btn_vehicle_import, "import_from_file", "导入"),
                (self.btn_vehicle_library, "fetch_remote_index", "在线库")):
            if share is None or not callable(getattr(share, entry, None)):
                button.setEnabled(False)
                button.setToolTip(
                    f"车辆{label}功能还没就绪（vehicle_share.{entry} 未提供），"
                    "当前版本只能在本机使用车辆档案")

        # 「模组数」已挪回上方「车号」那一行（用户 2026-11-01），这里不再单独成行。

        # 逐模组行插在这个位置（= 本节之后、「定制功能」之前）。
        # ⚠️ 用 insertRow/removeRow 按**行号**增删，不用容器套布局：套一层容器的话
        #    里面的标签会落到字段列那一列上，跟本节其它行标签错开一大截。
        self._module_row_base = form.rowCount()
        self._module_rows: list[tuple[QLabel, QWidget]] = []
        # 当前**已经画在屏幕上**的逐模组结构（cells/temps 原样）。用来判断"选车后
        # 结构没变就不用重建"—— 否则每次选同一台/同结构车都会把下面整片重排一遍，
        # 模组数框下面的内容会"跳"一下（用户点名"我选择车辆之后模组数不要跳变"）。
        self._shown_cells: list[int] = []
        self._shown_temps: list[int] = []

    def _current_season(self) -> str:
        return self.spin_vehicle_season.currentText()

    def _refresh_number_combo(self) -> None:
        """按**当前赛季**重建车号下拉（当前项跟随 customization.current_vehicle）。

        第一项永远是「（未选择）」：少了它，下拉会自己停在第一台车上，用户会
        以为"已经选上了"，而实际排版用的是老的三件套参数（踩过）。
        """
        season = self._current_season()
        names = customization.vehicle_names_in_season(season)
        current = customization.current_vehicle()
        combo = self.cmb_vehicle_number
        # ⛔⛔⛔ 2026-12-01 第七轮（用户第 10 次报障「这个车号下拉动画就作成和
        #    别的下拉动画一样的呗，**为什么要跳**」）：
        #
        #    **真凶是这里**，不是弹层补间。R23 逐拍量过：车号下拉的弹层轨迹
        #    与普通下拉几乎重合（首次可见 167.7 vs 158.4ms、首帧高都是 15、
        #    负增量都是 0、高度序列都 15→60 单调）—— 补间代码没有问题。
        #
        #    R30 又量了可编辑框的 `textChanged`，抓到真实现场：
        #        _on_vehicle_picked(2) → textChanged = ['', '未选择', 'A08']
        #        _on_vehicle_picked(0) → textChanged = ['', '未选择']
        #    逐条拆开就是用户眼里的"跳两下"：
        #        ① `combo.clear()`           → 编辑框瞬间**变空白**（第一跳）
        #        ② `addItem("未选择")` 之后   → 被填成**未选择**（第二跳）
        #        ③ `setCurrentIndex(target)`  → 才落到真正该显示的车号（第三跳）
        #    其它下拉（波特率/编码/主题/材质）换值时**只改自己的索引**，
        #    从不 clear+重建，所以永远只有"一次"变化 —— 这就是"和别的不一样"。
        #
        #    ✅ 修法：重建期间把编辑框的文本**先摘出来**，建完再一次性写回。
        #       `setText()` 只在值真的变化时才发 textChanged，所以最终只会有
        #       "旧值 → 新值" 一次可见变化，与普通下拉完全同构。
        #    ⚠️ 不能改成"不重建"：赛季切换后条目集合真的变了，必须重建。
        line = combo.lineEdit()
        # ⛔⛔ 编辑框的信号**也必须一起挡**：
        #    `combo.blockSignals(True)` 只挡 combo 自己的信号，
        #    而 `combo.clear()` / `addItem()` 内部会直接改 lineEdit 的文本，
        #    那一串 textChanged('')→textChanged('未选择') 照样发出来。
        #    实测（改前的第一步尝试）：只挡 combo 时 textChanged 仍是
        #    ["''", "'未选择'", "'A08'"] 三段 —— 用户看到的"跳"一点没少。
        #    ⛔ 不能改用 `line.blockSignals(True)` 之后不管：这里必须**恢复原状态**，
        #    否则编辑框从此不再响应（改名功能就废了）。
        _line_block = line.blockSignals(True) if line is not None else False
        # ⛔ 保存并**恢复**原来的屏蔽状态（不是硬置 False）：外层 _on_vehicle_picked
        #    在整段同步期间把下拉信号挡住了，这里若硬置 False 会把外层的屏蔽提前解除，
        #    重建后这次 setCurrentIndex 立刻吐 currentIndexChanged → 自激 0↔5 反复。
        _prev_block = combo.blockSignals(True)
        combo.clear()
        # ⚠️ 占位文字要**短**：560 宽的面板里车号框只有 ~96px，编辑框 48px，
        #    "（未选择）"会被截成"（未选"。三个字刚好放得下。
        combo.addItem("未选择", "")
        for name in names:
            combo.addItem(customization.split_vehicle(name)[1], name)
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        # 写回：`combo.clear()` 已经把编辑框清空，setCurrentIndex 之后这里
        # **无条件**把目标文本写一次 —— 只在"不等于"时写会让用户看到框里空着。
        # ⚠️ 此刻 lineEdit 的信号还挡着，所以这次 setText 对用户不可见地设置好了值，
        #    恢复信号后 Qt 不会再补发一次 —— 屏幕上只有"旧值 → 新值"一步。
        if line is not None:
            line.setText(combo.currentText())
            line.blockSignals(_line_block)
        combo.blockSignals(_prev_block)
        # ⛔ 可编辑下拉 setCurrentIndex/setEditText 之后光标停在**末尾**，条目比框宽
        #    时显示的是尾巴（实测「（未选择）」只剩「择）」）—— 和老坑同一条。
        if line is not None:
            line.setCursorPosition(0)

    def _sync_vehicle_rows(self) -> None:
        """刷新车辆区（**带重入闸**）。

        ⛔⛔ 2026-11-08 根治「打开设置/切车号时 _veh_start 被连开 5 次」：
        多个信号（赛季 / 模组数 / 车号下拉 / 布局回调）在刷新过程中会互相触发，
        导致本方法**重入**（实测日志：47ms 内 5 次 START，nrows 3→5→2→0→3，
        h0 全为 0），每次都起一整段让位动画、互相打断，最后落在一个**错误的行数**
        上 —— 用户看到「模组数 5 却没有 Module 行 / 行错位 + 残影」。
        用一个重入闸把嵌套调用折叠成一次，彻底断掉这条链。
        """
        if getattr(self, "_veh_syncing", False):
            return
        self._veh_syncing = True
        try:
            self._sync_vehicle_rows_impl()
        finally:
            self._veh_syncing = False

    def _sync_vehicle_rows_impl(self) -> None:
        """按"当前有没有选车"整体摆一次：整行显隐 + 填值 + 重建逐模组行。

        这是本节**唯一**的刷新入口（选赛季 / 选车号 / 新建 / 删除 / 改名 /
        改模组个数之后都调它）：分散着各改一半，最容易出现"下拉是新名字、
        数字框还是旧结构"。
        """
        current = customization.current_vehicle()
        profile = customization.active_profile()
        has_vehicle = bool(current)
        cells, temps = profile if profile else ([], [])

        # 赛季框跟着当前车走；没选车（或那台车没有赛季）就保持用户当前选的年份
        season, _number = customization.split_vehicle(current)
        season_spin = self.spin_vehicle_season
        season_spin.blockSignals(True)
        if season.isdigit() and SEASON_MIN_YEAR <= int(season) <= SEASON_MAX_YEAR:
            season_spin.setCurrentIndex(int(season) - SEASON_MIN_YEAR)
        # ⚠️ 赛季在候选区间外（本功能只列 2026~2030，而老档案可能是 2019）：
        #    **不要**夹到边界值 —— 那会让面板显示 "2026" 而车名其实叫 "E74-2019"，
        #    用户以为赛季被悄悄改了。保持当前索引不动即可，改车号/新建车时才按
        #    当前选中的年份落盘（见 _on_season_changed / _on_add_vehicle）。
        season_spin.blockSignals(False)
        self._refresh_number_combo()

        # 这一排没有行标签，永远在；显隐只由 _sync_grid_params_visibility 管
        self._vehicle_field.setVisible(True)
        self._sync_grid_params_visibility()
        # 「电压/温度数据行数」是逐车的（用户 2026-11-13）：换车就换成这台车的值。
        # ⛔ 第 25 次报障（2026-12-02）：这一行必须跟逐模组数据在**同一拍**切换，
        #    不能在这里提前同步 —— 此刻 customization 已是新车状态，而数据还要等
        #    模糊峰值才落盘，在这里同步会让行数比数据早 650ms 变成新车值。
        #    改由数据落盘路径负责：峰值 / 三条直落分支（见 _veh_start）/ 下面
        #    "结构没变"的 else 分支。
        spin = self.spin_vehicle_modules
        spin.blockSignals(True)
        # 没选车时这颗框**绑旧的 module_count**（老用户在同一位置看到同一个数，
        # 不会出现"设置里有两个模组个数、数值还不一样"）
        spin.setValue(len(cells) if has_vehicle
                      else int(customization.get("module_count")))
        spin.blockSignals(False)
        # 结构没变就不重建逐模组行：选同一台车 / 同结构车时，重建会触发整表单重排，
        # 模组数框下面的内容"跳"一下（用户点名"选车后模组数不要跳变"）。只有真
        # 的 cell/temp 列表变了才动（改模组个数是另一条路径，不经这里）。
        if (tuple(cells) != tuple(self._shown_cells)
                or tuple(temps) != tuple(self._shown_temps)):
            # 结构变了：走一次高斯模糊淡出（观感与旧版一致）。机制见 _veh_start。
            self._veh_start(cells, temps)
        else:
            # 结构没变（选同结构车 / 取消选车）→ 不重播动画，但仍要同步落位 +
            # 整块重绘：`_sync_grid_params_visibility` 刚翻过旧三件套显隐，布局高度
            # 和滚动条夹位都变了，不推到终态就会留旧一帧行 = "显示行数没跟数据动"。
            # ⛔ 绝不许用 setUpdatesEnabled(False) 包住落位：半透明 top-level 面板
            #    关更新期间背板整块变透明（桌面壁纸），repaint() 补不回来。
            # 结构没变 = 没有数据突变要遮，row hints 这一行当场同步即可；但若
            # 恰好有转场在跑（pending 未落 / overlay 还在），仍要等峰值那条路径，
            # 避免在模糊中途提前变成新车值。
            if (self._veh_overlay is None
                    and getattr(self, "_veh_pending", None) is None):
                self._sync_row_hint_widgets()
            body = self.form.parentWidget()
            if body is not None:
                self._veh_settle_layout(body)
            self._veh_repaint_all()

    def _sync_grid_params_visibility(self) -> None:
        """网格参数二选一的**唯一判据**：接收区此刻真正吃哪一套，就只显示哪一套。

        判据直接取 ``customization.active_profile() is None`` —— 与主窗口
        ``_rx_grid_hints`` 完全同一条（不是"选没选车"）：选了车但模组个数还是 0
        时，主窗口走的就是旧的三件套，那面板也得把旧的三件套露出来，否则用户
        面对一个"选了车、却没有任何参数能调"的面板。
        ⚠️ 显隐要**连着行标签一起**设：只藏字段会在表单里留一个孤零零的文字。

        2026-12-01（用户「设置面板里叠字/残影」的真根因）：**两步都必须做**。
        ``widget.setVisible`` 只把控件藏起来，``QFormLayout`` 那一行的高度仍然
        占着（实测三行合计 118px 空白缝）—— 面板上看着就是"旧参数没了、但留下
        三条空行"，滚动条位置与后续行全部错位，重绘时上一条内容的残影正好落在
        这条缝里 = 用户说的"叠字"。``QFormLayout.setRowVisible`` 才是真正把行
        收起（行高归零、后续行上移）。
        ⛔ 不能只留 setRowVisible：一旦 Qt 版本不支持（try 失败）它会退回
        ``widget.setVisible``，那时第一步已经把控件藏好了，兜底才对得上。
        """
        legacy_on = customization.active_profile() is None
        for key in self._LEGACY_GRID_KEYS:
            pair = self._custom_rows.get(key)
            if pair is not None:
                for widget in pair:
                    widget.setVisible(legacy_on)
                # 第二步：连**行**一起收起。锚点取真控件（pair[1]），
                # 它才是 form.addRow(label, field) 挂在字段列上的那一个；
                # pair[0] 是标签（老布局里可能是游离占位标签，取不到行）。
                anchor = pair[1] if pair[1] is not None else pair[0]
                self._set_form_row_visible(anchor, legacy_on)

    def _set_form_row_visible(self, widget: QWidget, visible: bool) -> None:
        """按控件把**整行**（标签 + 字段）一起显隐。

        ⛔ 用 ``QFormLayout.setRowVisible`` 而不是 ``widget.setVisible``：后者只藏
        控件、行高仍占着，面板里会凭空多出一条空白缝（用户对空行很敏感）。
        ⛔ 也别用 ``form.removeRow``：删了再插会把顺序打乱，且控件会被重新 parent。
        """
        form = getattr(self, "form", None)
        if form is None or widget is None:
            return
        try:
            row, _role = form.getWidgetPosition(widget)
        except (RuntimeError, TypeError):
            return
        if row < 0:
            return
        try:
            form.setRowVisible(int(row), bool(visible))
        except (RuntimeError, TypeError):
            widget.setVisible(bool(visible))

    def _sync_row_hint_widgets(self) -> None:
        """把「电压/温度数据行数」两个数字框摆成**当前这套参数**的值。

        用户 2026-11-13：「不是让你在设置里面弄一个电压显示行数和温度显示行数吗，
        这个要跟着车号走」；2026-11-21 又补一句：「电压数据和温度数据都要跟着车号
        走，没有选择车号就不显示」—— 所以：

        - 有车号档案（``active_profile()`` 不是 None）→ 这一行（2026-11-27 起两项
          并成一行）**露出**，显示这台车存的两个行数
          （``customization.active_row_hints``）；
        - 没有车号（或那台车还没有逐模组档案）→ 这一行**整行隐藏**。判据与
          ``_sync_grid_params_visibility`` 同一条：同一时刻只让一套参数露面
          （没档案时主窗走的是旧三件套，这两项没有意义）。
        - 0 永远表示「自动」（= 一排一个模组）。

        ⛔ 这里必须 ``blockSignals``：``setValue`` 会触发 ``valueChanged`` →
        ``_on_rows_hint_changed`` 把刚读出来的值又写回去，换车时就会把 A 车的
        行数写进 B 车（"跟着车号走"直接失效）。
        """
        has_vehicle = customization.active_profile() is not None
        # ⚠️ 2026-11-27 二轮：这两项已并成**一行**（共用 _rows_hint_row 容器）。
        #    此时拿 spin 去 getWidgetPosition 会得到 -1（它不在表单里，在容器里），
        #    整行藏不掉 —— 有容器就按容器显隐，没有再退回逐键（老布局/兜底）。
        row_holder = getattr(self, "_rows_hint_row", None)
        if row_holder is not None:
            self._set_form_row_visible(row_holder, has_vehicle)
        else:
            for key in self._VEHICLE_ROW_KEYS:
                widget = self._custom_widgets.get(key)
                if widget is not None:
                    self._set_form_row_visible(widget, has_vehicle)
        if not has_vehicle:
            return
        volt, temp = customization.active_row_hints()
        for key, value in (("volt_rows", volt), ("temp_rows", temp)):
            widget = self._custom_widgets.get(key)
            if widget is None:
                continue
            # 2026-11-29 第七轮：这两个控件已从 ChevronSpinBox 换成
            # ChevronComboBox（用户「改成下拉的吧」）—— 同步值要用
            # findData + setCurrentIndex，别再 setValue（QComboBox 没这方法）。
            blocked = widget.blockSignals(True)
            try:
                _idx = widget.findData(int(value))
                if _idx >= 0:
                    widget.setCurrentIndex(_idx)
            finally:
                widget.blockSignals(blocked)

    def _on_rows_hint_changed(self, key: str, value: int) -> None:
        """「电压/温度数据行数」被改了：选了车就**立刻写进这台车**。

        与逐模组行同一个口径（改一格就落盘，不等「确定」）；没选车时什么都不做，
        仍由 ``custom_values`` 在按「确定」时统一写全局键（老行为）。
        写完请主窗口重排接收区（它自己合并 200ms，见 _schedule_vehicle_relayout）。
        """
        name = customization.current_vehicle()
        if not name or customization.active_profile() is None:
            return
        volt_rows, temp_rows = customization.active_row_hints()
        if key == "volt_rows":
            volt_rows = int(value)
        else:
            temp_rows = int(value)
        customization.set_vehicle_rows(name, volt_rows, temp_rows)
        self._notify_vehicle_changed()

    def _make_count_field(self, value: int, prefix: str, tip: str, on_apply) -> QWidget:
        """一个"数量"输入框：**手动输入**（文本框 + 整数校验，回车/失焦生效）。

        用户 2026-10-22 两轮口径：先要"可以自定义数量"，再说"数量都需要手动输入"
        —— 所以不用下拉预置值、也不用只能按箭头的数字框，就是一个能直接敲的输入框
        （0~999，非法输入自动回滚）。

        文案沿革：2026-10-22 定的是「电芯数量：〔可填〕」，2026-10-31 为了压面板宽
        把前缀收短，2026-11-29 第六轮又缩成「电芯数 / 温度数」——**都缩过头了**，
        用户第十一轮截图 (#3) 点名「这应该是电芯个数和温度采集个数」，现在就是
        完整量词。省宽改由 `MODULE_INPUT_W` 承担（56→44），别再把文案砍短。
        """
        box = QLineEdit()
        # 挂 objectName 走 ui_theme 里的 QSS（QLineEdit#countEdit）：和下拉框/
        # 数字框同族外观（surface_2 底 + line 描边 + CONTROL_RADIUS 圆角）。
        # ⛔ 不能用裸 QLineEdit 规则——可编辑下拉框内部也藏着 QLineEdit。
        box.setObjectName("countEdit")
        box.setValidator(QIntValidator(0, 999, box))
        box.setText(str(int(value)))
        # 数字**居中**（用户 2026-10-22："数据要居中啊"）：框很窄，右对齐的话
        # 一位数的"8"会贴在右壁、左边空一大块，看着像没对齐。
        box.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        box.setFixedWidth(MODULE_INPUT_W)
        box.setToolTip(tip)

        def caption(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setFont(ui_font(10.5))
            lab.setObjectName("groupCaption")
            # ⛔ 最小宽度必须钉住**文字宽度**：字段区不够宽时 QLayout 会从
            # min=1 的标签开始压，实测"个"被压到 2px（等于没画）、"："被挤没。
            # 钉住之后压不下去，行会反过来要求面板加宽（见 _build_vehicle_section
            # 里的面板最小宽），文字才完整。
            lab.setMinimumWidth(
                lab.fontMetrics().horizontalAdvance(text) + 2)
            return lab

        prefix_label = caption(prefix)

        # 回滚目标跟着"最近一次成功值"走：改了 24→30 之后又敲了非法内容，
        # 应当退回 30，而不是退回建行时的 24（否则用户会以为自己的修改丢了）。
        last_ok = [int(value)]
        # 原地改值（切车号但行数不变）时要把回滚目标一起更新，挂在框上最省事
        box._last_ok = last_ok

        def apply(box_widget: QLineEdit = box) -> None:
            raw = box_widget.text().strip()
            try:
                number = int(raw)
            except ValueError:
                box_widget.setText(str(last_ok[0]))      # 空/非法 → 回滚
                return
            number = max(0, min(999, number))
            if raw != str(number):
                box_widget.setText(str(number))          # "007" → "7"
            last_ok[0] = number
            on_apply(number)

        box.editingFinished.connect(apply)

        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(prefix_label)
        lay.addWidget(box)
        # ⛔⛔ 2026-12-01 第二轮：**删掉行尾的 addStretch(1)**。
        #    这枚 stretch 让"组"永远比内容宽，多出来的宽度全落在框的**右边**，
        #    于是右组里的「温度采集个数」框永远贴不到字段区右缘（实测组
        #    198..334，内容只到 334-2，组把余量留在了自己尾巴上）。
        #    去掉后组的 sizeHint == 内容宽，组宽由内容决定：
        #    左组紧贴字段区左边、右组紧贴右边（配合 _rebuild_module_rows
        #    删掉行尾 stretch）。
        #    ⚠️ 小标签的 setMinimumWidth 仍然钉着，不会被压缩。
        return holder

    def _rebuild_module_rows(self, cells: list[int],
                             temps: list[int]) -> None:
        """重建「模组 1..N」逐行控件（每行：电芯个数 + 温度采集个数）。

        只在数据落位时调用（切车号 / 改模组个数 / 未选车路径）；行数没变时
        `_veh_apply_rows` 会走原地改值，不重建。
        """
        while self._module_rows:
            self._module_rows.pop()
            # 先 pop 再按"剩下的行数"算最后一行的行号：删一行后后面的行号整体上移
            self.form.removeRow(self._module_row_base + len(self._module_rows))
        for index in range(min(len(cells), len(temps))):
            # 2026-11-29 第十一轮（用户截图 #3「这应该是电芯个数和温度采集个数」）：
            # 小标签从缩过的「电芯数 / 温度数」改回**完整量词**。第六轮为了压面板
            # 宽把量词砍掉（省 56px），可「电芯数」读着像"电芯的数量"的残句，
            # 用户看着以为被裁了。现在量词回来，宽度由 MODULE_INPUT_W 56→44 顶掉。
            field_cells = self._make_count_field(
                int(cells[index]), "电芯个数",
                f"第 {index + 1} 个模组的电芯数量 → 电压段这一排放几个点"
                "（0 = 这排不排）；直接输入数字，回车或点别处生效",
                lambda number, i=index: self._on_module_value(i, False, number))
            field_temps = self._make_count_field(
                int(temps[index]), "温度采集个数",
                f"第 {index + 1} 个模组的温度采集数量 → 温度段这一排放几个点"
                "（0 = 这排不排）；直接输入数字，回车或点别处生效",
                lambda number, i=index: self._on_module_value(i, True, number))

            row = QHBoxLayout()
            # ⛔⛔⛔ 2026-12-01 第六轮（用户第二次说「还是不均匀」，
            #        原话：「module、电芯个数、温度采集个数之间的距离要均匀」）：
            #
            #    **上一轮我理解错了**。上一轮把「均匀」读成"中间两处相等 +
            #    右边只留一点边"，于是做成 gap1=gap2=84 / gap3=**8**。
            #    R18 实测把三个数字摆出来：
            #        gap_mod  （Module 标签右缘 → 电芯个数小标签左缘）= 84
            #        gap_mid  （电芯个数框右缘 → 温度采集个数小标签左缘）= 84
            #        gap_right（温度采集个数框右缘 → 字段区右界）        = **8**
            #    极差 76px —— 右边那条缝几乎没有，左边两条各 84，一眼就不匀。
            #    用户要的是**三处一样宽**，包括最右边那条。
            #
            #    ✅ 正解：**三枚 stretch，按"补偿 QFormLayout 的 10px 列间距"配权**。
            #
            #    几何：字段区宽 410，左组 108，右组 136，剩 166 分给三处缝。
            #    但 gap_mod 里**天然包含 10px**（QFormLayout 的 horizontalSpacing，
            #    标签列↔字段列，全表统一、改不了），而 gap_mid / gap_right 不含。
            #    若三枚等权（各 49:49:49）会得
            #        10+49=59 / 49 / 49  → 又差 10px
            #    所以行首那枚要**少 10 份**：
            #        (g−10) + g + g = 166  →  g ≈ 59
            #        → 权重 49 : 59 : 59  ⇒ 实测 59 / 58 / 58（差 1px，肉眼不可分）
            #
            #    ⛔ spacing 必须 **0**：留着 spacing 会往每条缝里再各加一份，
            #       权重算好的比例立刻失效（上一轮 spacing=10 时 gap1=84/gap2=84
            #       就是因为这两条缝里各塞了一个 spacing，而 gap3 里一个都没塞）。
            #    ⛔ 别退回 `addSpacing(固定值)` 固定右边距 ——
            #       固定值永远追不上另外两条随面板宽度变化的缝。
            row.setSpacing(0)
            row.addStretch(_ROW_GAP_WEIGHT - _MERGE_GAP)   # 49 = 59 − 10（补列间距）
            row.addWidget(field_cells)
            row.addStretch(_ROW_GAP_WEIGHT)                # 59
            row.addWidget(field_temps)
            row.addStretch(_ROW_GAP_WEIGHT)                # 59
            label = self._label(f"Module {index + 1}")
            # ⛔⛔ 2026-12-01 第十一轮（用户第 11 次报障，原话「还是不均匀，
            #    右边那列不够靠右」+ 截图）：**只把 Module 这几枚标签右对齐**。
            #
            #    为什么全表左对齐在这里必然坏掉：标签列宽由全表最长的
            #    「SOC 四状态 EKF」(119px) 决定 = 122px，而「Module 1」只有
            #    68px —— 文字右缘后面还留着 54px 死区。用户眼睛量的"缝隙"
            #    是**文字右缘 → 小标签左缘**，不是控件框到框：
            #        真机 476 宽实测   93 / 29 / 24      （第一处约 3 倍）
            #    把这三处强行配成等权 stretch 没用 —— 那 54px 是标签列固有
            #    的，不在 stretch 的分配池里。
            #
            #    ✅ 文字右缘贴列右缘后，死区归零，三处缝才在同一口径上：
            #        右对齐后实测      25 / 19 / 18
            #    ⚠️ 只动这几枚，其余行标签仍左对齐（用户第八轮定的
            #       「文字要左边对齐」不推翻）。`right_align_exception` 是
            #       项目已有的例外机制，见 _equalize_label_widths。
            label.setProperty("right_align_exception", True)
            label.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
            field = self._row(row)
            self.form.insertRow(self._module_row_base + index, label, field)
            # ⛔⛔ 必须**当场 show()**：新建的控件默认是 hidden，而
            #    ``QWidgetItem::isEmpty()`` 对隐藏控件返回 true —— 布局会把这 5 行
            #    当成不存在**压成 0 高**，等事件循环里的 show 落地才长出来。
            #    那样用户在切车号的那一帧会先看到旧行数、再看到新行数往下长，
            #    正是"跳变"的观感。显式 show 之后布局当场按真实行高排。
            label.show()
            field.show()
            self._module_rows.append((label, field))
        # 记下这次真正画上去的结构，供 _sync_vehicle_rows 判断"下次是否要重建"
        # （结构相同就跳过重建，避免选车时的布局跳变）。
        self._shown_cells = list(cells)
        self._shown_temps = list(temps)

    # 2026-12-01 第十一轮：`_below_vehicle_rect()` 已整段删除。
    # 它是**位图覆盖层**专用的 —— 算「面板坐标里那块要盖住的区域」给
    # `self.grab(rect)` + 覆盖层 `setGeometry(rect)` 共用。现在模糊是
    # `viewport.setGraphicsEffect(QGraphicsBlurEffect)`，作用域就是 viewport
    # 自身，不再需要任何手算 rect。⛔ 别恢复。

    def _update_module_row_values(self, cells: list[int], temps: list[int]) -> None:
        """行数不变时**原地**改两列数字（不重建控件 → 布局不抖）。

        每行的 holder 里两个 QLineEdit（电芯、温度，创建顺序固定）；
        回滚目标 `_last_ok` 一起更新，否则用户改坏输入会退回建行时的旧值。
        """
        for index, (_label, field) in enumerate(self._module_rows):
            boxes = field.findChildren(QLineEdit)
            if len(boxes) < 2:
                continue
            for box, value in ((boxes[0], cells[index]), (boxes[1], temps[index])):
                number = int(value)
                box.blockSignals(True)
                box.setText(str(number))
                box.blockSignals(False)
                last = getattr(box, "_last_ok", None)
                if last is not None:
                    last[0] = number
        self._shown_cells = [int(v) for v in cells]
        self._shown_temps = [int(v) for v in temps]

    # -------------------------------------------- 选车号过渡（viewport 高斯模糊）
    # 顺序见 `_veh_start`：落新数据 → 同步落位 → 给 viewport 挂 QGraphicsBlurEffect
    # → 分档把半径 24 降到 0 → 拆 effect 恢复直画。全程只有一份真实内容。

    def _veh_apply_rows(self, cells: list[int], temps: list[int]) -> None:
        """把逐模组行换成新数据：**行数没变就原地改值**，变了才重建控件。

        为什么要分两条路：重建会删掉正在编辑的输入框（丢焦点、整张表单重排
        一次），行数没变时纯属白干。
        """
        same = (len(cells) == len(self._module_rows)
                and len(temps) == len(self._module_rows))
        if same:
            self._update_module_row_values(cells, temps)
        else:
            self._rebuild_module_rows(cells, temps)

    def _veh_settle_layout(self, body) -> None:
        """把「表单 → 滚动内容 → 滚动条」**同步**推到终态（全程不进事件循环）。

        为什么还要它：`_rebuild_module_rows` 增删行、`_sync_grid_params_visibility`
        显隐旧三件套之后，`QScrollArea` 只会在**事件循环**里按新 `sizeHint()` 重设
        内容控件尺寸、再把滚动条 range 与夹位算一遍。不同步落位，用户在切车号
        那一帧会看到行先出现在旧位置、再跳到新位置。

        只调 `form.activate()` **不够**：form 只重排自己，内容控件尺寸和滚动条
        不归它管。两遍循环是为了让滚动条出现/消失带来的宽度变化也落稳。
        """
        form = self.form
        sa = self.findChild(QScrollArea)
        vp = sa.viewport() if sa is not None else None
        outer = body.layout()
        # 两遍：第一遍把 body 撑到新高度，第二遍 form 才按新的可用宽度重排
        # （宽度会因滚动条出现/消失而变，行是居中排的，差一遍就会横向错开）。
        for _ in range(2):
            if outer is not None:
                outer.invalidate()
                outer.activate()
            form.invalidate()
            form.activate()
            if vp is None:
                continue
            hint = body.sizeHint()
            want = QSize(max(vp.width(), hint.width()),
                         max(vp.height(), hint.height()))
            if body.size() != want:
                body.resize(want)
            bar = sa.verticalScrollBar()
            span = max(0, body.height() - vp.height())
            if bar.maximum() != span:
                bar.setRange(0, span)
            if bar.value() > span:
                bar.setValue(span)
        if vp is not None:
            vp.update()

    def _veh_ensure_updates(self) -> None:
        """起过渡之前确认**控件更新是开着的**。

        ⛔ 为什么还要这一条（第七轮换成 `QGraphicsBlurEffect` 之后仍然需要）：
        `setGraphicsEffect()` 本身会强制重绘，但 `_veh_start` 后面紧跟的
        `vp.repaint()` 在 `WA_UpdatesDisabled` 状态下是**静默丢弃**的 ——
        于是"糊上"那一帧不会立刻出现，要等事件循环里某次偶然更新，
        中间就闪一帧完全清晰的新内容。

        ⛔ 这条守卫别顺手删：它防的就是上面那个"闪一帧清晰内容"。
        """
        try:
            if not self.updatesEnabled():
                self.setUpdatesEnabled(True)
        except RuntimeError:
            pass

    def _veh_effect_region(self, vp) -> QRectF:
        """算圆角模糊区，**viewport 坐标系**（effect 的 draw() 用的就是它）。

        规格：从「导入/导出/在线车库」那一行**以下**到滚动区底；左右**贴满**
        viewport（= 覆盖全部字符且不越面板边框，见 `_VEH_SIDE_INSET` 的注释）。

        ⛔ 不要再左右内缩：真机 56 个标签的墨迹左缘全是 x=0，内缩 4px 就会在
           每一行标签第一个字左边留一条未模糊的清晰竖条（第 13 次报障）。
        实测（R37 探针，463 宽 viewport）：region=(0,116,463,244)，
        圆角 14 止于 y=130，第一个标签墨迹从 y=133 起 ⇒ 楔形不碰字符。

        ⛔ 顶部用 `_vehicle_share_field` 的底边（不是 body/表单坐标）：它和
        viewport 都在滚动区里，mapTo(vp) 天然同坐标系，不受滚动偏移影响。
        """
        anchor = getattr(self, "_vehicle_share_field", None)
        if anchor is None:
            anchor = getattr(self, "_vehicle_field", None)
        try:
            top = anchor.mapTo(vp, QPoint(0, anchor.height())).y()
        except (RuntimeError, AttributeError):
            top = 0
        top = max(0.0, float(top))
        left = _VEH_SIDE_INSET
        right = float(vp.width()) - _VEH_SIDE_INSET
        bottom = float(vp.height())
        if right <= left or bottom <= top:
            return QRectF()
        return QRectF(left, top, right - left, bottom - top)

    def _veh_start(self, cells: list[int], temps: list[int]) -> None:
        """切车号 / 改模组数：**旧数据先糊上去 → 峰值换数据 → 新数据散开**。

        用户第 24 次报障②规格（原话，决定性）：
        「**是要淡入的时候还没有切换好数据，淡出的时候就要切换好了数据，
          高斯模糊是用来遮挡这个突变过程的**」

        这条把整个流程的方向定死了 —— 模糊的唯一目的是**遮住数据突变那一帧**，
        所以数据必须换在**最糊的那一刻**，而不是动画开头：

            ① 屏幕保持**旧数据**不动；给 viewport 挂 `_VehRegionBlur`，radius=0。
            ② 淡入：0 → 24（`_VEH_FADE_IN_STEPS`=13 档，650ms）。
               这 650ms 里行里显示的还是**旧车号的值**（用户要的"还没切换好数据"）。
            ③ **峰值档**（`_veh_step == _VEH_PEAK_STEP`，r=24）：此刻整片最糊，
               在 `_veh_blur_tick()` 里把 pending 数据 `_veh_apply_rows` +
               `_veh_settle_layout` 一步落终态 —— 突变被最大模糊完全盖住。
               「电压/温度数据行数」那一行也在这同一拍同步（第 25 次报障），
               不提前换；三条直落分支则当场同步（无模糊可遮）。
            ④ 淡出：24 → 0（17 档，850ms），这期间屏幕上是**新数据**逐渐清晰
               （用户要的"淡出的时候就要切换好了数据"）。
            ⑤ radius=0 → `setGraphicsEffect(None)` 真拆，恢复直画。

        ⛔⛔ **绝对不能退回"数据先落终态再挂 effect"**（od202 及以前）：那样数据
        突变发生在**第一帧**，而第一帧半径还是 0（完全清晰）—— 模糊一点遮挡作用
        都没起，随后 1.5 秒只是在糊一份早就换好的新数据。用户看到的正是
        「换的那一下闪一下，然后才开始糊」。

        ⛔ **数据必须仍然落得下去**：中途被打断（开下拉 / 关面板 / 连点）时
        `_veh_stop()` 会把 `_veh_pending` 补 apply 掉（见那里的注释），
        否则用户选的车型不生效。

        ⛔ 动画期间只有一份真实内容（effect 绘制过滤器），不可能叠影。
        """
        self._veh_ensure_updates()
        # ⛔⛔ **面板不可见就别指望这段淡入**（第 24 次报障②的连带守卫）。
        #    数据现在要等到峰值档才落（`_veh_step == _VEH_PEAK_STEP`，650ms 之后），
        #    而峰值档靠 QTimer 推进 —— 面板没上屏 / 没有事件循环在转时，
        #    这个定时器永远不会开火，数据就永远停在旧值。
        #    · 构造函数里（`_veh_allow=False`）本来就直落；
        #    · 自测里 `SettingsDialog(...)` 构造完不出事件循环 —— 必须直落，
        #      否则 `len(_dlg._module_rows)` 当场为 0（selftest 会挂）；
        #    · 真实场景里面板已经 hide（收场动画还在跑）时同理，用户看不到动画，
        #      却可能下一秒就退出程序 —— 数据必须已经落盘。
        if not self.isVisible():
            # 直落路径：没有模糊遮挡，row hints 这一行跟数据同一拍切换。
            self._sync_row_hint_widgets()
            self._veh_apply_rows(cells, temps)
            return
        # 连点合并：上一段转场还在**淡入**（没到峰值 ⇒ 数据还没换）时又来一条
        #    新请求，只把待落数据换成最新那条，让当前这段淡入继续跑到峰值再换。
        #    ⛔ 别在这里 `_veh_stop()` 重开一段：那会先把上一轮的 pending 落掉
        #        （数据当场突变，此刻半径才爬到一半），再回到 radius 0 重来 ——
        #        屏幕上就是"闪一下中间那个车号、再糊一遍"。
        #    （`showPopup()` → `_cancel_vehicle_transition()` → `_veh_stop()` 会把
        #      overlay 拆掉，所以"弹层开着"时这里进不来。）
        if (self._veh_overlay is not None and self._veh_allow
                and self._veh_step < _VEH_PEAK_STEP):
            self._veh_pending = (list(cells), list(temps))
            return
        # ② 已过峰值（数据已换成**另一台车**）：不能合并进当前 pending（它已空），
        #    也不能只在模糊里换 —— 那会在半糊状态下二次突变。老实拆掉重来一段：
        #    `_veh_stop()` 会刷屏（此刻半径还不小，会看到一下跳），但这是"连续
        #    切两台车"这种极端操作，宁可跳一次也不要把两台车的数据混着显示。
        self._veh_stop(repaint=False)          # 连点互斥（会先把上一轮的 pending 落掉）
        # ⛔ 只 apply 不糊的三条退出路径（都必须在挂 effect 之前）：
        #   ① 没有 body / 面板处于"不许动"状态；
        #   ② 用户关掉了动画；
        #   ③ **有下拉弹层正开着**（第 18 次报障：「动画运行的时候背景还有残留动画」）。
        body = self.form.parentWidget()
        if body is None or not self._veh_allow:
            # 直落路径：row hints 这一行跟数据同一拍切换（第 25 次报障）。
            self._sync_row_hint_widgets()
            self._veh_apply_rows(cells, temps)
            return
        from ui_anim import animations_enabled
        if not animations_enabled() or _popup_open():
            # ③ 这一条别删：车号弹层是**独立顶层窗**，弹层开着的这一秒里背景还在
            #   模糊淡出，用户看到的就是"下拉动画运行的时候背景有残留动画"。
            #   触发路径不是"点选"（那会先关弹层），而是**弹层里点 × 删车 /
            #   改模组数 / 档案重建**——这些都会在弹层仍然开着的时候调到这里。
            #   没有过渡 ⇒ 数据只能立刻落终态，不需要糊。
            #   直落路径：row hints 这一行跟数据同一拍切换（第 25 次报障）。
            self._sync_row_hint_widgets()
            self._veh_apply_rows(cells, temps)
            self._veh_repaint_all()
            return

        # ① 数据**先不落**：暂存到 `_veh_pending`，屏幕保持旧数据开始淡入。
        #    （od202 及以前这里是 `self._veh_apply_rows(cells, temps)` —— 正是
        #      用户指出的方向错误：突变暴露在半径还是 0 的第一帧。）
        self._veh_pending = (list(cells), list(temps))

        # ② 找 viewport 并挂局部圆角模糊（起始半径 0 = 完全清晰）
        try:
            sa = self.findChild(QScrollArea)
            vp = sa.viewport() if sa is not None else None
        except RuntimeError:
            vp = None
        if vp is None:
            self._veh_flush_pending()
            self._veh_repaint_all()
            return
        region = self._veh_effect_region(vp)
        if region.isEmpty():
            self._veh_flush_pending()
            self._veh_repaint_all()
            return
        try:
            eff = _VehRegionBlur(region)
            # ⛔ 起始半径必须是 **0.0**（淡入的起点），见方法注释第 ② 步。
            eff.setBlurRadius(0.0)
            vp.setGraphicsEffect(eff)          # Qt 接管 effect 所有权
            self._veh_overlay = (vp, eff)      # 记 (viewport, effect)，别缓存裸 effect
        except RuntimeError:
            self._veh_flush_pending()
            return
        # 同步画一帧：半径 0 这一帧的输出与"没有 effect"逐像素一致，
        # 先把**旧数据**的清晰画面钉上屏，下一拍才开始糊上去。
        try:
            vp.repaint()
        except RuntimeError:
            pass

        # ③ 起定时器，30 档：0 → 24 → 0（1.5 秒）
        self._veh_step = 0
        timer = self._veh_timer
        if timer is None:
            timer = QTimer(self)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.setInterval(_VEH_BLUR_STEP_MS)
            timer.timeout.connect(self._veh_blur_tick)
            self._veh_timer = timer
        timer.start()

    def _veh_flush_pending(self) -> None:
        """把 `_veh_pending` 里等峰值的数据**立刻**落终态（含同步落位）。

        第 25 次报障：「电压/温度数据行数」那一行也在这里跟数据同一拍切换；
        顺序必须 apply → sync_row_hints → settle → resync —— 显隐会改表单行高，
        settle / region 重算都要排在 sync 之后，否则 region 又按旧行高算偏。

        ⛔⛔ 这是"中途被打断时数据别丢"的唯一出口（第 24 次报障②）：
        数据不再是 `_veh_start` 开头就落盘，而是等到峰值。任何在峰值之前发生的
        停止 —— `_veh_stop()`（开下拉 / 关面板 / 连点 / 异常）、viewport 拿不到、
        region 为空、effect 构造失败 —— 都必须走这里补落，否则用户选的车型
        数字还停在旧值。幂等：没有 pending 时什么都不做。
        """
        pend = getattr(self, "_veh_pending", None)
        if pend is None:
            return
        self._veh_pending = None
        cells, temps = pend
        try:
            self._veh_apply_rows(list(cells), list(temps))
            # 第 25 次报障：row hints 这一行跟数据在峰值同一拍切换。必须夹在
            # apply 与 settle 之间 —— 显隐会改表单行高，settle / resync 要在其后，
            # 否则 region 又会按旧行高算偏。
            self._sync_row_hint_widgets()
            body = self.form.parentWidget()
            if body is not None:
                self._veh_settle_layout(body)
            self._veh_resync_region()
        except RuntimeError:
            pass

    def _veh_resync_region(self) -> None:
        """数据落位后**重算模糊 region**（滚动条出现/消失、滚动位置被夹都会移动它）。

        ⛔ 为什么必须重算（第 24 次报障②的连带项）：od202 及以前 `_veh_settle_layout`
          在挂 effect **之前**跑，region 天然是按终态几何算的。现在落位挪到了峰值档，
          而 region 是 `_veh_start` 里按**旧数据**几何算出来的一只 `QRectF`：
             · 模组数变多 → 竖向滚动条出现 → viewport 变窄 → region 右缘少一截；
             · 模组数变少 → 滚动位置被 `bar.setValue(span)` 夹小 → 内容上移 →
               region 顶边（`_vehicle_share_field` 底边 mapTo 后）跟着变。
          不重算的话，峰值之后的淡出段会糊错一片区域（该糊的地方清晰、
          或者清晰的地方被糊）—— 而淡出段正是用户**看清新数据**的那一段。
        """
        pair = self._veh_overlay
        if not pair or len(pair) != 2:
            return
        vp, eff = pair
        try:
            eff.region = self._veh_effect_region(vp)
        except RuntimeError:
            pass

    def _veh_blur_tick(self) -> None:
        """逐档推进半径：**先淡入（0→峰值）再淡出（峰值→0）**，到 0 收场。

        ⛔⛔ 曲线是 `_veh_sigma_at(step)`，**不是**单调衰减（2026-12-02 第 24 次
        报障，用户原话「是要高斯模糊，包括淡入和淡出，一共1.5S，切换好的一瞬间
        开始淡入」）。od202 及以前是 `24 → 0` 只有淡出，用户看到的是"数据一换
        就已经最糊，然后慢慢清晰"；现在第 0 档半径是 **0**，从清晰开始糊上去。

        ⛔⛔⛔ 峰值档（`_veh_step == _VEH_PEAK_STEP`）是**唯一换数据的时刻**：
        用户原话「是要淡入的时候还没有切换好数据，淡出的时候就要切换好了数据，
        高斯模糊是用来遮挡这个突变过程的」—— 换数据的动作必须在半径最大的那一帧
        做，让突变被整片最大模糊完全遮住。⛔ 别把 `_veh_apply_rows` 挪回
        `_veh_start`（那样突变发生在半径 0 的第一帧，模糊完全白做）。

        ⚠️ 换数据会改行数/行高（`_veh_settle_layout`），几何变化本身也会被这一帧
        的模糊盖住 —— 这正是要放在峰值做的原因之一。

        ⛔ 淡出段走**等比**衰减（`_VEH_SIGMA_DECAY`），不是等差。等差会让前 700ms
        几乎不动、最后 200ms 猛地变清晰，观感就是"背景抖一下"——
        详见 `_VEH_SIGMA_DECAY` 上方那段实测数据。淡入段则必须等差（等比从 0
        出发永远爬不起来），两者刻意不同，见 `_VEH_FADE_IN_STEPS`。

        ⛔⛔ 最后一档（`_veh_step == _VEH_BLUR_STEPS`）必须把半径设成 **0.0**，
        让 `_VehRegionBlur.draw()` 走「纯 drawSource」快车道 —— 这一帧在屏幕上
        与"没有 effect"一模一样，下一拍 `_veh_stop()` 拆 effect 才**不会跳**
        （第 18 次报障「动画最后一帧不要跳一下」）。
        """
        pair = self._veh_overlay
        if not pair or len(pair) != 2:
            self._veh_stop()
            return
        _vp, eff = pair
        self._veh_step += 1
        if self._veh_step > _VEH_BLUR_STEPS:
            self._veh_stop()
            return
        try:
            if self._veh_step == _VEH_PEAK_STEP:
                # ⛔⛔ 曲线是"先升后降"，峰值档必然在**中间**出现，所以这条
                #    判据只会命中一次（`_veh_step` 单调递增）。用 `==` 而不是
                #    `>=`：`>=` 会在每一档都尝试 flush，虽然 `_veh_pending`
                #    已被清空所以无害，但语义上会让人以为"峰值之后才换数据"。
                eff.setBlurRadius(_veh_sigma_at(self._veh_step))
                # 让"最糊的那一帧"**先真正上屏**，再在它上面换数据。
                try:
                    _vp.repaint()
                except RuntimeError:
                    pass
                self._veh_flush_pending()
                try:
                    _vp.repaint()
                except RuntimeError:
                    pass
            elif self._veh_step >= _VEH_BLUR_STEPS:
                eff.setBlurRadius(0.0)
                # ⛔⛔ 设完半径必须**同步把这一帧刷上屏**，再让下一拍去拆 effect
                #    （2026-12-02 第 20 次报障，真机逐帧取证定案）。
                #
                #    `setBlurRadius()` 只往事件循环里挂一个 update()，真正上屏要等
                #    下一拍；而 50ms 后 `_veh_stop()` 会 `setGraphicsEffect(None)`
                #    ＋强制 `repaint()`。两者一旦被合并成同一拍，屏幕就从**上一档**
                #    （≈0.4，肉眼还是糊的）直接跳到直画 —— 实测 1/3 概率整片变
                #    **25471 px / 最大通道差 50**，另外 2/3 因为 0.35px 那一档的
                #    重绘抢在前面才是 0 px。这种"看运气"的收尾必须钉死。
                #
                #    ⚠️ 这里只刷一次、且只在最后一档：单次 viewport.repaint()
                #    实测 ≤27.8ms（21 档最慢），不会把 50ms 的档距挤变形。
                try:
                    _vp.repaint()
                except RuntimeError:
                    pass
            else:
                eff.setBlurRadius(_veh_sigma_at(self._veh_step))
        except RuntimeError:
            self._veh_stop()

    def _veh_stop(self, repaint: bool = True) -> None:
        """停表 + 真拆 effect，落终态。幂等；连点/关面板/异常都走这里。

        ⛔⛔⛔ **必须先把 `_veh_pending` 补落掉**（第 24 次报障②）：
        数据不再在 `_veh_start` 开头就落盘，而是等到模糊峰值。任何在峰值之前
        发生的停止 —— 打开车号下拉（`ui_controls.ChevronComboBox.showPopup()`
        首句 `_cancel_vehicle_transition()`）、关面板（`done()`）、连点换车
        （`_veh_start` 首句）、异常 —— 都会走到这里。此时 pending 还没落，
        不补 apply 就等于"用户选了车但数字没变"。
        ⚠️ 顺序：先拆 effect 再落数据（落数据会改几何，必须在**没有** effect
           的情况下按清晰直画画到终态），最后统一刷一次。
        """
        timer = getattr(self, "_veh_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        pair = getattr(self, "_veh_overlay", None)
        was_active = False
        if pair and len(pair) == 2:
            vp, _eff = pair
            try:
                was_active = vp.graphicsEffect() is not None
                # ⛔ 只 setGraphicsEffect(None)：Qt 会 delete effect 对象，
                #    之后绝不能再碰它（R28 踩过的 "already deleted"）。
                vp.setGraphicsEffect(None)
            except RuntimeError:
                pass
        self._veh_overlay = None
        self._veh_step = 0
        had_pending = getattr(self, "_veh_pending", None) is not None
        if had_pending:
            self._veh_flush_pending()
            self._veh_repaint_all()
            return
        if repaint and was_active:
            self._veh_repaint_visible()

    def _veh_repaint_visible(self) -> None:
        """收场时同步刷可见的两层（viewport + 面板自身）。

        `QScrollArea` 的内容控件有 1936px 高，单独 `repaint()` 要 7.7ms，
        而 `viewport.repaint()` 会带着它一起刷 —— 纯属白花。面板自身那层
        （毛玻璃背板 / 滚动条轨道 / 滚动区外的兄弟控件）不在 viewport 里，
        必须自己刷一次。
        """
        try:
            sa = self.findChild(QScrollArea)
            if sa is not None:
                vp = sa.viewport()
                if vp is not None:
                    vp.repaint()
            self.repaint()
        except RuntimeError:
            pass

    def _veh_repaint_all(self) -> None:
        """无过渡的直落路径：同步刷 body + viewport + 面板自己。

        ⛔⛔ 三段一个都不能少（2026-11-19 第 7 次报障）：`QScrollArea` 的
        viewport 有独立 backing store，`self.repaint()` 只刷面板自己那一层，
        清不掉滚动区里残留的旧帧。
        · body.repaint()：滚动内容控件；
        · viewport.repaint()：真正显示文字的那层；
        · self.repaint()：面板自身背板 / 滚动条轨道 / 滚动区外兄弟控件。
        """
        try:
            body = self.form.parentWidget()
            if body is not None:
                body.repaint()
            sa = self.findChild(QScrollArea)
            if sa is not None:
                vp = sa.viewport()
                if vp is not None:
                    vp.repaint()
            self.repaint()
        except RuntimeError:
            pass

    def _on_module_value(self, index: int, is_temp: bool, value: int) -> None:
        """某个模组的电芯/温度数改了：**立刻写回这台车**，并请主窗口重排。"""
        name = customization.current_vehicle()
        profile = customization.active_profile()
        if not name or profile is None:
            return
        cells, temps = list(profile[0]), list(profile[1])
        if not (0 <= index < len(cells) and index < len(temps)):
            return
        if is_temp:
            temps[index] = int(value)
        else:
            cells[index] = int(value)
        customization.save_vehicle(name, cells, temps)
        self._notify_vehicle_changed()

    def _on_vehicle_modules_changed(self, value: int) -> None:
        """模组个数改了：改**当前车辆的结构长度**（没选车时绑旧的 module_count）。

        增删规则（用户按了才看得见，所以要有确定的语义）：新增的模组沿用**最后
        一个模组**的配置（没有就默认 25 电芯 / 8 温度）；缩短从末尾截断 —— 与
        "一排 = 一个模组"的下标语义一致，改第 1 个模组不会因为改了总数而错位。
        """
        count = max(0, min(64, int(value)))
        name = customization.current_vehicle()
        if not name:
            legacy = self._custom_widgets.get("module_count")
            if legacy is not None:
                legacy.setValue(count)
            return
        profile = customization.active_profile()
        cells, temps = (list(profile[0]), list(profile[1])) if profile else ([], [])
        last_cell = cells[-1] if cells else customization.DEFAULT_CELLS
        last_temp = temps[-1] if temps else customization.DEFAULT_TEMPS
        cells = cells[:count] + [last_cell] * max(0, count - len(cells))
        temps = temps[:count] + [last_temp] * max(0, count - len(temps))
        customization.save_vehicle(name, cells, temps)
        # ⚠️ 这里不能用 _sync_vehicle_rows：那会把下拉框重建一遍，正在编辑的
        #    数字框会丢焦点（用户连点箭头就被打断）。只重建逐模组行 + 重摆
        #    "网格参数显隐"（模组个数从 0 变 1 或反过来时，旧三件套要跟着让位/露面）。
        # 重建走和选车号同一条过渡（整片高斯模糊淡出），见 _veh_start。
        self._sync_grid_params_visibility()
        self._veh_start(cells, temps)
        self._notify_vehicle_changed()

    def _on_season_changed(self, index: int) -> None:
        """换赛季：只重排「车号」列表，**不自动选车**。

        为什么不自动选第一台：替用户挑一台 = 接着把模组结构按那台车改，
        一不留神就改错了车（这会影响接收区怎么排电池数据）。所以当前车不属于
        新赛季时就直接变成"未选车"，让用户自己点。
        """
        season = self.spin_vehicle_season.itemText(index)
        name = customization.current_vehicle()
        if name and customization.split_vehicle(name)[0] != season:
            customization.select_vehicle("")
            self._sync_vehicle_rows()
            self._notify_vehicle_changed()
            return
        self._refresh_number_combo()

    def _on_vehicle_picked(self, index: int) -> None:
        """车号下拉换了一台车（或换回「（未选择）」）。

        ⚠️ ``index < 0`` = 用户正在框里**改写车号**（可编辑下拉把 currentIndex
        打成 -1），那不是"换车"，改名交给 editingFinished 处理 —— 这里必须直接
        返回，否则输到一半就被当成"取消选车"，下拉内容会被清回（未选择）。
        """
        # `activated` 有 int/str 两个重载：若来的是文本，先反查下标
        if isinstance(index, str):
            found = self.cmb_vehicle_number.findData(index)
            if found < 0:
                found = self.cmb_vehicle_number.findText(index)
            index = found
        if index is None or index < 0:
            return
        name = str(self.cmb_vehicle_number.itemData(index) or "")
        if name == customization.current_vehicle():
            return
        # ⛔⛔ 2026-11-08 根治「打开设置时车号被 0↔5 反复切换」：整段同步期间屏蔽下拉信号。
        #    `_sync_vehicle_rows → _refresh_number_combo` 会 combo.clear()+setCurrentIndex()
        #    重建下拉，可编辑下拉在重建后可能回吐一次 currentIndexChanged(0/未选择)——若不在
        #    本次同步期间挡住，就会被当成"用户取消选车"→ 又 select → 又 sync，形成
        #    select→sync→(回吐0)→deselect→sync→(回吐5)→select 的自激环。
        #    用户真机日志实测：打开面板 5 秒内 4 段 218↔0 的动画反复。
        combo = self.cmb_vehicle_number
        _prev_block = combo.blockSignals(True)
        try:
            customization.select_vehicle(name)
            self._sync_vehicle_rows()
        finally:
            try:
                combo.blockSignals(_prev_block)
            except RuntimeError:
                pass
        self._notify_vehicle_changed()

    def _on_vehicle_new(self) -> None:
        """在当前赛季下新建车号：同风格单行输入框，确认后建好并自动选中。"""
        season = self._current_season()
        default = self._next_new_number_name(season)
        dialog = _NameDialog("新建车号", default, self._scheme, self)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            number = dialog.value()
        finally:
            dialog.deleteLater()
        if not accepted or not number:
            return
        self._create_vehicle(customization.vehicle_key(number, season))

    def _create_vehicle(self, name: str) -> None:
        """按当前配置预填一台新车并选中它（``_on_vehicle_new`` 的实际动作）。"""
        name = str(name or "").strip()
        if not name:
            return
        if name in customization.vehicle_names():
            self._flash_vehicle_hint("已存在同车号")
            return
        # 预填口径（用户点名）：旧 module_count > 0 就用它，否则默认 3 × 25 × 8。
        # 选车之后那三个旧键就不再参与排版了，但"接着上次的模组个数建新车"是
        # 顺手的事 —— 用户刚在这台车/旧配置上填过的数不该白填。
        count = int(customization.get("module_count"))
        total = count if count > 0 else customization.DEFAULT_MODULES
        total = max(1, min(64, total))
        cells = [customization.DEFAULT_CELLS] * total
        temps = [customization.DEFAULT_TEMPS] * total
        customization.save_vehicle(name, cells, temps)
        customization.select_vehicle(name)
        self._sync_vehicle_rows()
        self._notify_vehicle_changed()

    @staticmethod
    def _confirm_vehicle_delete(label: str) -> bool:
        """删除前的二次确认弹层。返回 True = 用户点了「删除」。

        ⛔ 不要 QMessageBox.question 的现成样式：左边一颗大问号、
        Yes/No 带助记下划线，用户 2026-10-23 点名"很难看"——
        改成无图标 + 纯文本按钮（没有 & 助记键，自然没有下划线）。
        拆成独立方法主要为了**可测**：selftest 把它整个换掉即可模拟
        确认/取消，不必去拦 QMessageBox 的模态 ``exec()``（实测一拦
        不到，模态框就会真的弹出来把自测卡死）。
        """
        box = QMessageBox(
            QMessageBox.Icon.NoIcon, "删除车号",
            f"确定删除「{label}」吗？\n\n只删这套模组结构，已接收的数据不受影响。",
            parent=None)
        yes_btn = box.addButton("Yes", QMessageBox.ButtonRole.YesRole)
        no_btn = box.addButton("No", QMessageBox.ButtonRole.NoRole)
        # 默认键给 No：回车不能顺手把一台车的模组结构删掉
        box.setDefaultButton(no_btn)
        box.exec()
        return box.clickedButton() is yes_btn

    def _on_vehicle_delete_requested(self, name: str) -> None:
        """弹层条目右端的 × 被点了：**二次确认**后才真删。

        用户 2026-10-22 明确要求"删除需要二次确认"—— 删除入口从主行挪进弹层，
        鼠标划过列表时误点的概率变高了，确认这一步不能省。删的正好是当前车时，
        选择会被清空（见 customization.delete_vehicle）。
        """
        target = str(name or "").strip()
        if not target:
            return
        season, number = customization.split_vehicle(target)
        label = f"{number}（{season} 赛季）" if season else number
        if not self._confirm_vehicle_delete(label):
            return
        customization.delete_vehicle(target)
        self._sync_vehicle_rows()
        self._notify_vehicle_changed()

    def _on_vehicle_number_typed(self) -> None:
        """在车号框里改写 = 给**当前车辆**改车号（赛季保持不动）。

        重名 / 空车号一律**拒绝并回滚文本**（不留一个假的成功态）；没有选中车时
        直接把文本还原成「（未选择）」，不凭空造一台车出来。
        """
        old = customization.current_vehicle()
        typed = self.cmb_vehicle_number.currentText().strip()
        if not old:
            self._refresh_number_combo()
            return
        if not typed:
            self._refresh_number_combo()
            self._flash_vehicle_hint("车号不能为空")
            return
        season = customization.split_vehicle(old)[0] or self._current_season()
        new = customization.vehicle_key(typed, season)
        if new == old:
            return
        if not customization.rename_vehicle(old, new):
            self._refresh_number_combo()
            self._flash_vehicle_hint("车号已存在")
            return
        self._sync_vehicle_rows()
        self._notify_vehicle_changed()

    @staticmethod
    def _next_new_number_name(season: str) -> str:
        """该赛季下一个可用的默认车号：新车 1、新车 2……（不撞同赛季已有车号）。"""
        used = {customization.split_vehicle(name)[1]
                for name in customization.vehicle_names_in_season(season)}
        index = 1
        while f"新车 {index}" in used:
            index += 1
        return f"新车 {index}"

    def _flash_vehicle_hint(self, text: str, ms: int = 2500) -> None:
        """在选车行右侧原位显示一句短提示，几秒后自己消失（平时不占宽度）。"""
        self.lbl_vehicle_hint.setText(text)
        self.lbl_vehicle_hint.setVisible(bool(text))

        def _clear() -> None:
            try:
                self.lbl_vehicle_hint.setText("")
                self.lbl_vehicle_hint.setVisible(False)
            except RuntimeError:          # 面板已析构，别再碰 C++ 对象
                pass

        QTimer.singleShot(ms, _clear)

    def _notify_vehicle_changed(self) -> None:
        """告诉主窗口"车辆结构变了"（它负责合并 200ms 后重排接收区）。

        复用既有的 ``on_custom`` 回调通道（不新造信号/事件总线）：面板认识的
        永远是"一个 key 一个值"，怎么生效由主窗口决定（见 _preview_custom）。
        """
        if self._on_custom is not None:
            self._on_custom("vehicle", customization.current_vehicle())

    # -------------------------------------------------------- 车辆共享

    def _export_vehicles(self) -> None:
        """把车辆档案导出成一个 .cqv.json 包（默认全部，用户挑路径）。

        ⚠️ ``names=None`` = 全部：单人维护的场景里"挑几台导出"是少数，默认
        整包出门才符合"发给队友"的意图。
        """
        share = _vehicle_share_module()
        if share is None:
            return
        stamp = datetime.now().strftime("%Y%m%d")
        default = Path.home() / f"vehicles-{stamp}.cqv.json"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出车辆", str(default),
            "车辆档案 (*.cqv.json *.json);;所有文件 (*)")
        if not path:
            return
        try:
            exported = share.export_to_file(path, names=None)
        except Exception as exc:      # 文件/格式问题一律就地反馈，别抛到控制台
            app_log.error(f"导出车辆失败：{exc}")
            self._flash_btn(self.btn_vehicle_export, "导出失败", 4000)
            self.btn_vehicle_export.setToolTip(f"导出失败：{exc}")
            return
        count = exported if isinstance(exported, int) else len(customization.vehicles())
        self._flash_btn(self.btn_vehicle_export, f"✓ {count} 台", 3200)
        self.btn_vehicle_export.setToolTip(f"已导出 {count} 台车辆到：\n{path}")
        app_log.info(f"车辆档案已导出（{count} 台）：{path}")

    def _import_vehicles(self) -> None:
        """从 .cqv.json 包导入车辆，导入后面板里的车辆列表当场刷新。

        反馈走按钮上的原地文字（``✓ +N 台``），**不弹模态框** —— 导入经常连着
        做几次，每来一个"确定"就断一次手。

        ``import_from_file`` 从不抛异常：读不了/JSON 坏了都会翻译成
        ``{"added":0,…,"errors":["读不了文件（…）"]}``，所以"0 台 + 有 errors"
        就是失败，那句人话直接进 tooltip。
        """
        share = _vehicle_share_module()
        if share is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入车辆", str(Path.home()),
            "车辆档案 (*.cqv.json *.json);;所有文件 (*)")
        if not path:
            return
        try:
            result = share.import_from_file(path)
        except Exception as exc:
            app_log.error(f"导入车辆失败：{exc}")
            self._flash_btn(self.btn_vehicle_import, "导入失败", 4000)
            self.btn_vehicle_import.setToolTip(f"导入失败：{exc}")
            return
        changed, note = _import_summary(result)
        self._sync_vehicle_rows()      # 车号下拉 / 逐模组行按新档案重建
        if changed:
            self._flash_btn(self.btn_vehicle_import, f"✓ +{changed} 台", 3600)
            self.btn_vehicle_import.setToolTip(f"{note}：\n{path}")
            app_log.info(f"车辆档案已导入（{note}）：{path}")
            return
        self._flash_btn(self.btn_vehicle_import, "导入失败", 4000)
        self.btn_vehicle_import.setToolTip(f"导入失败：{note or '包里没有可导入的车辆'}\n{path}")
        app_log.warning(f"导入车辆没有变更：{note}（{path}）")

    def _open_vehicle_library(self) -> None:
        """打开在线车辆库（模态；导入成功后回头刷新本面板的车辆列表）。"""
        dialog = VehicleLibraryDialog(self._scheme, parent=self)
        dialog.vehicles_changed.connect(self._on_library_imported)
        dialog.exec()

    def _on_library_imported(self, count: int) -> None:
        self._sync_vehicle_rows()
        if count:
            self._flash_btn(self.btn_vehicle_library, f"✓ +{count} 台", 3600)

    # ------------------------------------------------------------ 定制功能

    def _build_custom_section(self, form: QFormLayout,
                              phase: str = "all") -> None:
        """「定制功能」一节：控件全部按 customization 的注册表生成。

        面板本身不认识任何具体定制项 —— 加配置只要在注册表 register 一行。
        确定时的取值走 ``custom_values()``，由主窗口统一落盘。

        每一行都是同一个形状：**左边行标签 + 右边控件**，行的左边缘与前两节
        （主题 / 毛玻璃强度）严格对齐。

        v3.0（用户 2026-11-25：「优化设置界面里面的元素排布方式和顺序，逻辑
        关联的挨在一起」）：注册表序 = 写代码的顺序，不是逻辑顺序。这里按
        ``_CUSTOM_GROUPS`` 的归类**重排 + 插组标题**，让关联项相邻。未登记进
        任何组的 key 落到队尾的「其它」—— 新加配置忘了归组也不会凭空消失。

        2026-11-29 第九轮（用户截图 #2「这些给放个性化的上面」）：本方法改成
        **可分批调用**，``phase`` 决定这一趟建哪些组 ——

        * ``"early"`` —— 只建 ``_CUSTOM_EARLY_GROUPS``（数据判读 / SOC）。
          ``_build_ui`` 在「个性化」标题**之前**调它，于是这两节出现在
          主题/材质/开屏动画**上面**。
        * ``"rest"`` —— 建其余全部（数据显示 / 启动与窗口 / 其它）。
          「个性化」之后调。
        * ``"all"``（默认）—— 两趟合一，等价于老行为（备用，自测/探针直调
          单方法时不至于只拿到半个面板）。

        ⛔ ``_custom_widgets`` / ``_custom_rows`` / ``_custom_previews`` 三张
        登记表**只在 early 那趟（或 all）建**，且必须在任何 custom 行之前就位
        —— early 是整张表里最早的 custom 行，所以初始化点必须留在本方法内、
        在组循环之前。rest 那趟**绝不能**重新赋值，否则把 early 建好的登记冲掉
        （会把数据判读/SOC 的控件从 custom_values() 里抹掉 → 按确定写回默认值）。
        """
        specs = customization.specs()
        if not specs:
            return

        # ---- 分批：这一趟建哪些组 ----
        if phase == "early":
            _active_groups = tuple(
                g for g in self._CUSTOM_GROUPS
                if g[0] in self._CUSTOM_EARLY_GROUPS)
            _with_rest = False
        elif phase == "rest":
            _active_groups = tuple(
                g for g in self._CUSTOM_GROUPS
                if g[0] not in self._CUSTOM_EARLY_GROUPS)
            _with_rest = True
        else:
            _active_groups = self._CUSTOM_GROUPS
            _with_rest = True
        # 登记表：只有第一趟（early / all）建；rest 必须沿用已有的。
        _first_pass = phase in ("early", "all")
        if _first_pass:
            # ⚠️ _custom_widgets / _custom_rows 在「主题」一节之前就建好了（见
            #    _build_ui 上方）：「界面材质」与逐车行数会先登记进去，这里
            #    **不能重新赋值**，否则会被冲掉。
            # 滑杆型配置的预览标签（"拖动即时看效果"的那种），key -> QLabel
            self._custom_previews: dict[str, QLabel] = {}

        # ---- v3.0 分组重排：组标题 -> 组内 key 的显示顺序 ----
        # ⛔ 组标题**必须紧贴它自己那组的第一行**，所以这里只登记"哪一行之前该
        #    插标题"，真正的 addRow 放到下面行循环里（按 specs 的顺序现插）。
        #    老写法是先把五六个组标题一口气 addRow 完、再统一排控件 —— 面板上
        #    于是出现一坨"只有标题、下面空空"的分组（用户 2026-11-26 截图点名
        #    「这些地方怎么有空的啊」）。
        _known = {s["key"] for s in specs}
        # 已经提前到「主题」一节、这里不建行的 key（与下方循环里的 continue 一致）
        # 2026-11-27「个性化」：anim_fps 已提前到开屏节之后生成（见 _build_ui），
        # 这里跳过；原「动画」组因此没有 rendered key，不再插标题。
        # cli_control 的开关手建在「数据管理」区（见 _build_ui 的登记处）。
        _prebuilt = ("material", "volt_rows", "temp_rows", "anim_fps",
                     "cli_control")
        _ordered_keys: list[str] = []
        _caption_before: dict[str, str] = {}
        for _group_title, _keys in _active_groups:
            _rendered = [k for k in _keys if k in _known and k not in _prebuilt]
            if _rendered:
                _caption_before.setdefault(_rendered[0], _group_title)
            _ordered_keys.extend(_keys)
        # 没进任何组的 key → 兜底「其它」组（只在建全量那一趟做，否则 rest 里
        # 会重复建一遍；early 那趟也不该建它们 —— 否则「其它」会跑到最上面）。
        # ⛔⛔ 「未归组」必须按**全量 _CUSTOM_GROUPS** 判，不能按本趟的
        #    _active_groups：rest 那趟只跑四个组，若拿它算，数据判读/SOC 的 key
        #    全都"不在本趟清单里"→ 被当成未归组又建一遍（第一批实测踩到：
        #    「电压范围」在表单里出现两次、volt_limit_low 的控件被第二次覆盖，
        #    自测报"合并键不在同一行容器里"）。
        if _with_rest:
            _all_grouped = {k for _t, _keys in self._CUSTOM_GROUPS for k in _keys}
            _rest = [s["key"] for s in specs if s["key"] not in _all_grouped]
            # 2026-11-30（用户截图 #1「这个不需要」）：未归组项不再插「其它」
            # 标题（项本身照常生成，只是没有那行标题+横线）。⛔ 别把
            # `_ordered_keys.extend(_rest)` 一起删 —— 那些设置项还要上屏。
            _ordered_keys.extend(_rest)
        # 只保留注册表里实际存在的 key（防手写清单与注册表漂移），并重排 specs
        _by_key = {s["key"]: s for s in specs}
        specs = [_by_key[k] for k in _ordered_keys if k in _known]
        # 合并组：成员 key -> 首 key。首 key 那次迭代建好水平容器并**只** addRow
        # 一次；后续成员沿用各自 spec 的创建分支建真控件，直接塞进这个容器，
        # 不再各占表单一行。行序与组标题仍由首 key 决定，故标题位置不变。
        _merge_owner = {k: first for first, (_text, _members)
                        in self._MERGE_GROUPS.items() for k in _members}
        _merge_layouts: dict[str, QHBoxLayout] = {}
        # 合并行里各成员的**单位小字**（owner -> [QLabel, ...]）：一行建完之后
        # 要把它们统一成同一宽度，左右两只框才会真正对齐（见 #1 处说明）。
        _merge_units: dict[str, list[QLabel]] = {}

        # ⚠️ 这两张表在「主题」一节之前就建好了（见 _build_theme_section 上方）：
        #    「界面材质」会先登记进去，这里**不能重新赋值**，否则会被冲掉。
        #    每一行的（左侧行标签, 字段控件）。选车后要整行隐藏旧的三件套网格参数
        #    （module_count / cells_per_module / temps_per_module）—— 只藏字段不藏
        #    标签会在表单里留一个孤立文字，看着像坏了。
        # 滑杆型配置的预览标签（"拖动即时看效果"的那种），key -> QLabel。
        # ⚠️ 已在上面按 _first_pass 初始化（early/all 那一趟），rest 那趟沿用，
        #    绝不能在这里重新赋值 —— 那会把 early 建好的登记冲掉。
        # 数字框统一宽度 = max(基准, **本机字体实测**的最长文本)（用户
        # 2026-11-01 两轮点名"mV 的 V 没显示完全"）：固定 100 没把 suffix +
        # 右侧箭头(22) + 行内 textMargins(10+6) 算进去，"4500 mV" 必截。
        # 按实测自动定宽，字体/缩放变了也不会再截。
        #
        # ⛔⛔ 2026-11-29 第十轮（用户截图 #3「这些框只用框数字，单位放外面
        #    不会变了」）：suffix **不再进框**，所以撑宽也只按**数字**算 ——
        #    以前这里拼 `f"{maximum}{suffix}"`（"10000 mV" 约 95px）把整列
        #    数字框都撑到 112，而框里其实只剩数字。
        #    现在框里最多是「10000」这类 5 位（实测 35px）+ 箭头 22 + 边距 12
        #    ≈ 69 → 落回 SPIN_COLUMN_W(100) 的基准以内，整列不再虚宽。
        # ⚠️ 单位外置后**框宽不再因单位而变**，这正是用户要的"不会变了"：
        #    改 mV→℃ 或改上限位数都不再让框本身改宽（数字位数变了仍会撑，
        #    那是必要的最小需求）。
        _spin_w = SPIN_COLUMN_W
        _spin_fm = QFontMetrics(self.font())
        for spec in specs:
            if spec.get("kind") not in ("bool", "choice") \
                    and spec.get("widget") != "slider":
                need = (_spin_fm.horizontalAdvance(str(spec["maximum"]))
                        + ChevronSpinBox.ARROW_W
                        + ChevronSpinBox.TEXT_MARGIN[0]
                        + ChevronSpinBox.TEXT_MARGIN[2] + 6)
                _spin_w = max(_spin_w, int(need))
        # 2026-11-29 第七轮：阈值类框隐藏了 chevron（见 _NO_ARROW_KEYS），
        # 不再需要那 22px 的箭头槽 —— 它们自己的宽度 = _spin_w − ARROW_W。
        # ⚠️ 上面那次撑宽仍按**带箭头**算：_spin_w 是同列的公共基准，
        #    「历史采样间隔」下拉等还在用它（见 combo 分支），
        #    只让"无箭头"的那几个单独减掉箭头宽，别把基准一起改小。
        _spin_w_noarrow = _spin_w - ChevronSpinBox.ARROW_W
        for spec in specs:
            # 组标题：插在**本组第一行之前**（见上面 _caption_before 的说明）。
            _cap = _caption_before.get(spec["key"])
            if _cap is not None:
                self._section_header(form, _cap)
            if spec["key"] in ("material", "volt_rows", "temp_rows", "anim_fps",
                               "cli_control"):
                # cli_control 的开关手建在「数据管理」区；
                # 「动画帧率」已在「个性化」节里提前生成；
                # 「界面材质」已在「主题 / 界面材质 / 材质效果」那一组里生成；
                # 「电压/温度数据行数」已提到主题**上方**（见 _build_theme_section
                # 开头），_custom_widgets / _custom_rows 也已提前登记。
                continue
            preview = None
            if spec["kind"] == "bool":
                # 开关**自己不带文字**：名字交给左侧的行标签。以前开关带文字、
                # 左侧塞一个全角空格当占位，结果开关起点跟同一列里的数字框差
                # 9px（那是包装布局的样式默认边距，见 _row 的说明）——
                # 现在开关的轨道和数字框的左边缘落在同一条竖线上。
                toggle = Switch("")
                toggle.setFont(ui_font(11.0))
                toggle.setChecked(bool(customization.get(spec["key"])))
                # 无障碍：这枚开关自己不带文字（名字在左侧行标签上），读屏
                # 只看到一个无名开关 —— 显式把行标签与说明交给它。
                toggle.set_accessible_label(spec["label"], spec.get("tip", ""))
                if spec["tip"]:
                    toggle.setToolTip(spec["tip"])
                field: QWidget = toggle
                widget = toggle
                # ⚠️ 行标签**不再**转发点击（2026-10-12 用户点名："点击同一高度的
                # 位置拨动开关就会被触发，这样不行，要点击拨动开关内的地方才
                # 触发"）。早先为了让"顺手点文字"也有反应，给标签挂了转发 ——
                # 结果整行同高的文字区都成了热区，比轨道本身大好几倍，误触极多。
                # 现在只有开关自己的命中区（= 自绘轨道，见 Switch.hitButton）才算。
                row_label = self._label(spec["label"])
            elif spec.get("widget") == "slider":
                # 滑杆行抽成 helper：「个性化」节里提前生成的「动画帧率」也复用
                # 同一份实现。helper 自己完成 addRow + 两张登记表登记 + 预览行，
                # 所以这里 continue，跳过下面的统一 addRow（否则会重复插行）。
                self._build_slider_row(form, spec)
                continue
            elif spec["kind"] == "choice":
                # 枚举（二选一起步）：下拉框。选中即回调 on_custom 做实时预览 ——
                # 换材质要**当场**看到，不能等按确定（用户点名"实时生效"）。
                combo = ChevronComboBox()
                for label, stored in spec["options"]:
                    combo.addItem(label, stored)
                index = combo.findData(customization.get(spec["key"]))
                combo.setCurrentIndex(index if index >= 0 else 0)
                if spec.get("tip"):
                    combo.setToolTip(spec["tip"])
                if spec["key"] in ("soc_source", "volt_source"):
                    # 「本地 / 主控」两字短选项专用窄框（用户 2026-11-27 点名
                    # 「框用不到那么大的就把框长度缩小」）；2026-11-28 再收到 86。
                    combo.setFixedWidth(SHORT_CHOICE_W)
                elif spec["key"] == "history_interval":
                    # 历史采样间隔（用户 2026-11-28「五个框太大」时曾收到 90）。
                    # ⛔ 2026-11-29 第六轮：用户截图点名「这个十秒这个的框做得
                    #    和上面这个一样大吧」—— 它紧上方就是「温度范围」的
                    #    「0 °C」框（ChevronSpinBox，宽 = _spin_w）。
                    #    老写法写死 HISTORY_INTERVAL_W=90，与 _spin_w=112 差 22px，
                    #    同列两支框一窄一宽，一眼就看得出来。
                    #    改用**同一个宽度来源** _spin_w：只要上面那排数字框因
                    #    字体/缩放变宽变窄，这一支自动跟上，不会再漂移。
                    # ⛔ 别再写死常量（HISTORY_INTERVAL_W 已废弃，见上方注释）。
                    #
                    # ⛔⛔ 2026-11-29 第十轮（用户截图 #2「这个十秒的框做成和
                    #     温度框一样的」）：上一轮虽换成了 _spin_w，但**还差最后一
                    #     步** —— 温度范围那两个框走的是 `_spin_w_noarrow`
                    #     （阈值类无 chevron，见 _NO_ARROW_KEYS），比 _spin_w
                    #     窄 22px；这支下拉用的是 _spin_w，所以仍比温度框宽 22。
                    #     现在统一到 _spin_w_noarrow 这一档。
                    # ⚠️ 下拉不需要 chevron 槽位吗？需要 —— 它自己右侧那枚
                    #    chevron(20) 比数字框的 ARROW_W(22) 窄 2px，
                    #    所以下面再按"下拉的箭头比数字框窄 2"补回 2px。
                    combo.setFixedWidth(
                        _spin_w_noarrow + (ChevronSpinBox.ARROW_W
                                           - ChevronComboBox.ARROW_W))
                else:
                    combo.setFixedWidth(COMBO_W)
                combo.currentIndexChanged.connect(
                    lambda _idx, s=spec, c=combo: self._on_choice_changed(s, c))
                # 单位外置（同数字框那一支）：`[下拉][4px][秒]`。
                # ⚠️ 只有 history_interval 带 suffix，其余下拉走裸控件。
                if spec.get("suffix"):
                    field = self._with_unit(combo, spec["suffix"])
                else:
                    field = combo
                widget = combo
                row_label = self._label(spec["label"])
            else:
                spin = ChevronSpinBox()
                spin.setRange(spec["minimum"], spec["maximum"])
                spin.setValue(int(customization.get(spec["key"])))
                # ⛔⛔ 2026-11-29 第十轮（用户截图 #3「这些框只用框数字，单位
                #    放外面不会变了」）：**不再 setSuffix**。
                #    单位挪到框外做一枚独立小标签（见下方 _unit_caption）。
                #    用户的原话点出两件事：
                #      · "只用框数字" —— 框里只该有数字；
                #      · "不会变了" —— 带进框里时，单位宽窄会改变整个框的宽度
                #        （"2500 mV" 比 "0 ℃" 宽 20px），同列框一窄一宽还对不齐；
                #        单位独立成标签后框宽只由**数字位数**决定，换单位不再动。
                # ⚠️ `spec["suffix"]` 仍留在注册表里（存储/滑杆标签/自测都还用），
                #    只是不再交给 QSpinBox 绘制。
                if spec["tip"]:
                    spin.setToolTip(spec["tip"])
                # 一列数字框**共用一个宽度** —— 宽窄不一最显乱（"7" 与
                # "10000" 各占一块，右边缘参差不齐）。宽度按上面实测的 _spin_w 取。
                # 无 suffix 的短数字（0~64，最长两位）用窄基准：SPIN_COLUMN_W
                # 对 "2" 是六成空白（用户 2026-11-27「输入框太大了，可以适当缩小」）。
                spin.setFixedWidth(_spin_w if spec.get("suffix") else SPIN_COMPACT_W)
                # 2026-11-29 第七轮（用户图 3「这些不用后面的上下箭头了，
                # 直接输入框手动输入修改就可以了」）：
                # 带容差/阈值语义的框**去掉上下 chevron**，只留手动输入。
                # 用户圈的是「电压范围 2500~4500 mV」「断线阈值 400 mV」
                # 「温度范围 0~55 ℃」这三组 —— 都是**安全阈值**，
                # 点一下箭头改 1mV 毫无意义，还容易误触（滚轮早就禁了）。
                # ⛔ 只对**有 suffix 的阈值类**生效，别一把全关：
                #    「暂停定位行数」「模组个数」这类明明是整数计数，
                #    用户没提，且箭头对它们是有用的（一次 +1 正好）。
                # ⛔ set_arrows_visible 不只是不画：它还会把 Qt 内部给箭头留的
                #    22px 槽位一起释放（见该方法的说明），所以下面那个
                #    "按最长文本撑宽"的 _spin_w 也要跟着重算 —— 见改完后的
                #    _spin_w 计算处（那里已扣掉 ARROW_W）。
                if spec.get("suffix") and spec["key"] in self._NO_ARROW_KEYS:
                    spin.set_arrows_visible(False)
                    spin.setFixedWidth(_spin_w_noarrow)
                if spec["key"] in self._VEHICLE_ROW_KEYS:
                    # 这两个行数是**逐车**的（用户 2026-11-13）：改了立刻写进当前
                    # 那台车，不等「确定」（与逐模组行同一个口径，见
                    # _on_rows_hint_changed）。connect 在 setValue 之后 —— 建面板
                    # 时那一次赋值不该被当成"用户改了"。
                    spin.valueChanged.connect(
                        lambda val, k=spec["key"]: self._on_rows_hint_changed(k, int(val)))
                # 单位外置：`[框][4px][mV]` 包成一个子控件当 field 用。
                # 间距 4 是"贴着框但不粘连"（用户 2026-11-29 第十轮 #3 的同一诉求
                # 里 #4 也在喊"距离太远"，单位这里就取最小可读值）。
                # ⚠️ 子容器**只在这个框有 suffix 时**才包 —— 无单位的框保持裸控件，
                #    免得给它们凭空加一层布局影响既有几何断言。
                if spec.get("suffix"):
                    field = self._with_unit(spin, spec["suffix"])
                else:
                    field = spin
                widget = spin
                row_label = self._label(spec["label"])
            # 记**输入控件本身**（不是包装容器）：custom_values() 要在它身上取值
            self._custom_widgets[spec["key"]] = widget
            _owner = _merge_owner.get(spec["key"])
            if _owner is not None:
                if _owner == spec["key"]:
                    # 首 key：建水平容器，表单里**只占一行**（组标签 + 容器）。
                    _holder = QWidget()
                    _h = QHBoxLayout(_holder)
                    _h.setContentsMargins(0, 0, 0, 0)
                    # ⛔ 组间距**必须**与组内标签→控件的间距相等（= _MERGE_GAP），
                    #    否则用户量的"同一行左右间隔不同"又会以"组之间更宽"的形式
                    #    回来 —— 见下方 _MERGE_GAP 的说明。
                    _h.setSpacing(_MERGE_GAP)
                    _merge_layouts[_owner] = _h
                    form.addRow(self._label(self._MERGE_GROUPS[_owner][0]), _holder)
                else:
                    _h = _merge_layouts[_owner]
                _prefix = self._MERGE_PREFIXES.get(spec["key"])
                if _prefix is not None:
                    # ⛔ 分两类，别一律用 _inline_caption（用户 2026-11-27
                    # 五张截图点名"字体要和前面的保持一致"）：
                    #   · 辅助标注（"年"/"月"/"日"/"时钟带日期"/"~"）—— 小字 10.5pt
                    #   · 完整设置名（"行数（最大化）"/"总电压来源"/
                    #     "最大化时保留任务栏"）—— 与行标签同款 12.5pt 常规
                    # 不改 _inline_caption 本身：车辆区「赛季：」等还靠它。
                    if _prefix in self._MERGE_PLAIN_NAMES:
                        _small = self._merge_caption(_prefix)
                    else:
                        _small = self._inline_caption(_prefix)
                    # ⛔ 合并行的小标签必须水平 Fixed：_inline_caption 默认是
                    # Preferred，会被拉满字段列的 QHBoxLayout 抢走全部余量，把
                    # 「年/月/日」「~」撑成几百 px，控件被顶到两端（QA 真机截图
                    # 实证：电压行 ~ 宽 670px、两框相隔 700+px）。
                    _small.setSizePolicy(QSizePolicy.Policy.Fixed,
                                         QSizePolicy.Policy.Preferred)
                else:
                    # ⛔⛔ 这个成员**没有自己的小字**。两种情形都**不能**往容器里
                    #    塞任何标签（连空 QLabel 也不行 —— 它会白占一个 spacing，
                    #    把「行标签→首框」从 10px 顶成 20px）：
                    #      · 首成员：它的名字已经由 `form.addRow(行标签, _holder)`
                    #        挂在**标签列**上了，容器里再放一份就是重复
                    #        （老写法 `_small = row_label` + `addWidget` 会把
                    #        标签从标签列 reparent 走，实测面板上出现
                    #        「SOC 数据来源 SOC 数据来源 [主控]」两份同名标签）；
                    #      · 非首成员：本来就没名字可上屏（当前注册表里不存在
                    #        这种组合，留个兜底别让它崩）。
                    #    `_custom_rows` 需要一个 QLabel 型小字做登记，就用
                    #    **不挂进任何布局**的游离标签占位（不入布局 = 不占宽）。
                    _small = QLabel("")
                    _small.setFont(ui_font(12.5))
                    _small.setFixedWidth(0)
                    _small.setSizePolicy(QSizePolicy.Policy.Fixed,
                                         QSizePolicy.Policy.Preferred)

                # ------------------------------------------------------------
                # 2026-11-29 第九轮（用户截图 #3「这个可以挨近一点」）：
                # 「年/月/日」不再等分铺满整行，改回**成员紧挨**。
                # ⛔ 别再恢复"每个成员包成等宽子组、stretch=1 均分"的排法
                #    （2026-11-29 第六轮曾按「三个均匀铺满整行」这么做过）：
                #    用户拿真机截图否掉了它 —— 实测（dpr=2 换算成逻辑 px）
                #        [年 14][12][开关 40] …78… [月 13][12][开关 40] …79… [日 11][12][开关 40]
                #    组内 12px 是对的，**组间 78px** 才是"太远"。成因就是子组
                #    均分：三个子组各分到 1/3 行宽，多出来的余量全变成子组之间
                #    的空白，开关被推得离自己的「月」字有 78px。
                #    紧挨之后整行读作「时间戳显示 年·开关 月·开关 日·开关」一组，
                #    与「电压范围 2500 mV ~ 4500 mV」同一个口径（用户同日还点名
                #    「这个得挨近啊」）。
                # ⚠️ 代价：行尾会空出余量（实测约 135px）—— 这与全表其它
                #    「成员紧挨 + 余量归末尾」的行一致，不是缺陷。
                # ⛔ 没有小字就**别 addWidget** —— 空标签也会吃掉一个 spacing，
                #    把「行标签→首框」顶成 20px（第六轮实测踩过）。
                if _prefix is not None:
                    _h.addWidget(_small)
                # ⚠️ 合并行里塞的是**带单位子容器**时，成员之间仍按 _MERGE_GAP
                #    排列（子容器自己内部再是 4px）—— 于是
                #    「2500 mV ~ 4500 mV」读作 [框][4][mV][10][~][10][框][4][mV]，
                #    "~" 贴着两边单位而不是两边数字框，这正是用户要的读法。
                _h.addWidget(field)
                # 有单位的成员登记它的单位小字，供整行统一宽度（见下方 equalize）
                _unit_lbl = getattr(field, "_unit_label", None)
                if _unit_lbl is not None:
                    _merge_units.setdefault(_owner, []).append(_unit_lbl)
                # 每个成员都登记：值可以换成组内的那枚小标签，但不能缺 key。
                # ⛔ 第二个成员**必须记真控件**（不是单位容器）：自测断言
                #    `_custom_rows[key][1] is _custom_widgets[key]`，
                #    而显隐/取值也都作用在真控件上。
                self._custom_rows[spec["key"]] = (_small, widget)
            else:
                form.addRow(row_label, field)
                self._custom_rows[spec["key"]] = (row_label, field)
            if preview is not None:
                # 预览行整行跨两列，紧贴在它那根滑杆下面
                form.addRow(preview)
        # 末尾 stretch：余量**全部**归这里（见上面"已删除中点 stretch"的说明）。
        # ⛔ 必须在所有成员 addWidget 之后再加，否则后几个成员会被推到它右边。
        #
        # 2026-11-29 第九轮：**所有**组都补末尾 stretch（3 成员的时间戳行也在内）。
        #   第六轮那会儿 3 成员组靠子组 stretch=1 均分余量，所以特意跳过它；
        #   现在它已改回「成员紧挨」（用户截图 #3「这个可以挨近一点」），
        #   不补末尾 stretch 的话整行会**两端顶死、中间被拉开**——正是要修的病。
        #
        # 2026-11-29 第六轮续（用户图 1「改的不对啊，得均匀排布啊」）：
        #   2 成员组**中点 + 末尾各一枚 stretch**，余量对半分 ——
        #   实测 [开关][48][文字 开关][37]，两侧留白接近，视觉均衡。
        #   ⛔ 别改成"只有中点"（= 两端顶死、中间 85px 大缝），用户没要两端对齐。
        #
        # 2026-11-29 第九轮续（用户截图 #4「这个得挨近啊，这个改了干嘛」）：
        #   上面"中点 + 末尾各一枚 stretch"对**范围行**（[框][~][框]）是错的。
        #   用户要的是「2500 mV ~ 4500 mV」读成一个整体、三颗紧挨，不是左右两半分。
        #   ⛔ 别拿"上一轮刚改成对半分"当理由往回退：对半分只适合**两个带名字的
        #      设置项**并排（SOC 数据来源 / 总电压来源、启动时最大化 / 保留任务栏）
        #      —— 那是"一行两件事"；而范围行是**一件事的两个端点**，"~"夹在中间
        #      必须贴着两边，否则读起来像两个孤立数字。
        #   实测（改前，_check/_probe_r9.py）：box1 132..222 / ~ 299..310 / box2 320..410
        #      → ~ 距左框 77px、距右框 10px，两边严重不对称（用户截图里 117 vs 12）。
        #   改后（成员紧挨，余量全归末尾）：[框][10][~][10][框]…[行尾余量]。
        _TIGHT_GROUPS = ("volt_limit_low", "temp_limit_low")
        # ------------------------------------------------------------
        # 2026-11-29 第十一轮（用户截图 #1「还是让温度范围和电压范围的框对齐吧」）：
        # 同一合并行的单位小字**统一成同一宽度**。
        #
        # 病根：范围行读作 [框][4][单位][10][~][10][框][4][单位]。两只框本身
        # 都是 `_spin_w_noarrow`(78)、位置也对，但单位一个 " mV"(26px)、
        # 一个 " ℃"(19px) —— 差 7px 顺着布局传下去，**第二只框整只左移 7px**
        # （实测 电压 271..349 / 温度 264..342，正是用户截出来那 7px 错位）。
        #
        # 解法：把合并行里的单位小字钉成**全表最宽那枚**（左对齐，多出来的空白
        # 落在单位右侧），框、`~`、右单位的位置就与其它行逐像素一致。
        #
        # ⛔⛔ 必须是**跨行**统一，不是"行内统一"（2026-11-29 第十一轮实测验过两次）：
        #    行内统一只能让同一行那两枚相等 —— 实测 电压 [26,26] / 温度 [19,19]，
        #    两行各自自洽，右框仍然差 7px（271 vs 264）。因为错位是从**第一枚**
        #    单位（mV 26 vs ℃ 19）传下去的：右框 x = 左框右缘(210) + 4 + 单位宽
        #    + 10 + "~" + 10。所以统一的口径是"这两行共用一列单位"，必须跨行。
        #
        # ⚠️ 只有**合并行**的单位参与（`_merge_units` 只收 addWidget 进 _h 的那些）。
        #    " pt"/" Hz"/" S"/" 天" 是普通行里的单位，不进这张表 —— 它们后面
        #    没有第二只框，跟着变宽纯属白占地方。
        _all_units = [_lbl for _lbls in _merge_units.values() for _lbl in _lbls]
        if len(_all_units) >= 2:
            _uw = max(_lbl.sizeHint().width() for _lbl in _all_units)
            for _lbl in _all_units:
                _lbl.setFixedWidth(_uw)
        for _owner, _h in _merge_layouts.items():
            _n = len(self._MERGE_GROUPS[_owner][1])
            # 中点 stretch 只给「**两件独立设置**并排」的组；单成员组（主题那类）
            # 与范围行（_TIGHT_GROUPS）都不要 —— 前者只有末尾那一枚，多插一枚
            # 会让整行中间空出一个大缝；后者要的就是三颗紧挨。
            if _n == 2 and _owner not in _TIGHT_GROUPS:
                _h.insertStretch(1, 1)
            _h.addStretch(1)

    def _build_slider_row(self, form: QFormLayout, spec: dict) -> QLabel | None:
        """按注册表 spec 生成一根滑杆行（滑杆 + 数值 + 复原按钮）。

        2026-11-27「个性化」分组把「动画帧率」提前生成，与定制节里的其它滑杆
        （如 rx_font_size）共用这份实现：tooltip / 值初始化 / ``maximum_fn``
        夹取 / 复原按钮 / ``_custom_widgets`` 与 ``_custom_rows`` 登记一处定义，
        避免两处各写一遍慢慢漂移。行与预览行都在这里 addRow（调用方不要再插），
        返回预览标签供需要时引用。
        """
        # 滑动**无级**调节（用户点名）。取值类型仍是 int（见 customization
        # 的 register_slider），只是控件换成滑杆 + 右侧数值标签；要表达
        # 小数时按 spec["scale"] 换算（字号存的是半磅）。
        slider = GlassSlider(Qt.Orientation.Horizontal)
        # 右端可以按运行环境现算（``maximum_fn``）：动画帧率的上限就是
        # **当前显示器的最高刷新率** —— 每开一次面板都重算，换屏不用重启。
        maximum = int(spec["maximum"])
        maximum_fn = spec.get("maximum_fn")
        if callable(maximum_fn):
            try:
                maximum = int(maximum_fn())
            except Exception:      # noqa: BLE001 - 取不到就用注册表里的上限
                maximum = int(spec["maximum"])
        maximum = max(int(spec["minimum"]), min(int(spec["maximum"]), maximum))
        slider.setRange(int(spec["minimum"]), maximum)
        # 老配置里存过 240、而当前屏幕只有 165 → 夹进量程，别让滑杆
        # 显示一个够不着的值（真正生效值也会被 ui_anim 再夹一次）。
        slider.setValue(max(int(spec["minimum"]),
                            min(maximum, int(customization.get(spec["key"])))))
        # 160 而不是 190（2026-10-31）：滑杆行 = 滑杆 + 数值 + 复原图标
        # = 290，当时是全表最宽的一行，比模组行还宽、替面板定宽。
        # 160 仍然够拖（0~100 的滑杆，一像素约 0.6 格）。
        slider.setMinimumWidth(160)
        if spec["tip"]:
            slider.setToolTip(spec["tip"])
        value_label = QLabel()
        value_label.setFont(ui_font(11.5))
        # ⛔ setFixedWidth：滑杆是 stretch=1，标签宽一点滑杆就短一截。标签宽度
        #    若跟着文字走（"120" 与 "100%" 不等宽），「材质效果」那根滑杆就永远
        #    跟本行对不齐 —— 用户 2026-11-27 要的是"一样长"。
        value_label.setFixedWidth(_SLIDER_LBL_W)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                 | Qt.AlignmentFlag.AlignVCenter)
        self._refresh_slider_label(spec, slider.value(), value_label)
        slider.valueChanged.connect(
            lambda value, s=spec, lab=value_label:
            self._on_slider_changed(s, value, lab))
        slider_row = QHBoxLayout()
        slider_row.setSpacing(_SLIDER_GAP)
        slider_row.addWidget(slider, 1)
        slider_row.addWidget(value_label)
        # 「复原」：一键回到注册表里的默认值。setValue 会触发
        # valueChanged，数值标签 / 预览 / 主窗口的实时预览全部跟着走。
        # 用**图标**（环形箭头 = 重置的通用符号，用户点名"还原按键用图标"）
        # —— 图标按钮必须带 tooltip 与读屏名称，否则只能靠猜。
        # ⛔ 「动画帧率」**不放这颗按钮**（用户 2026-11-27：「动画帧率的长条也
        #    不需要恢复默认值」）—— 它的默认值就是个中庸的 120，用户既然会手动
        #    拖，就不需要一个"回到 120"的捷径；省下的宽度全给滑杆（实测 +34px）。
        if spec["key"] != "anim_fps":
            reset_btn = IconButton(GLYPH_REFRESH, "恢复默认值", size=24,
                                   glyph_size=13)
            reset_btn.setAccessibleName("恢复默认值")
            reset_btn.clicked.connect(
                lambda _=False, s=spec, sl=slider: sl.setValue(int(s["default"])))
            slider_row.addWidget(reset_btn)
        field = self._row(slider_row)
        widget = slider
        row_label = self._label(spec["label"])
        # 记**输入控件本身**（不是包装容器）：custom_values() 要在它身上取值。
        self._custom_widgets[spec["key"]] = widget
        form.addRow(row_label, field)
        self._custom_rows[spec["key"]] = (row_label, field)
        preview = None
        if spec.get("preview"):
            preview = self._build_slider_preview(spec, slider)
        if preview is not None:
            # 预览行整行跨两列，紧贴在它那根滑杆下面
            form.addRow(preview)
        return preview

    @staticmethod
    def _slider_display_value(spec: dict, raw: int) -> float:
        """滑杆的**显示值** = 存储值 × scale（字号是半磅存储 → 显示 pt）。"""
        return raw * float(spec.get("scale", 1.0))

    def _refresh_slider_label(self, spec: dict, raw: int, label: QLabel) -> None:
        value = self._slider_display_value(spec, raw)
        label.setText(f"{value:g}{spec.get('suffix', '')}")

    def _on_slider_changed(self, spec: dict, raw: int, label: QLabel) -> None:
        """滑杆动了：更新数值标签与预览字号，并把显示值交给主窗口做实时预览。"""
        self._refresh_slider_label(spec, raw, label)
        value = self._slider_display_value(spec, raw)
        preview = self._custom_previews.get(spec["key"])
        if preview is not None:
            preview.setFont(mono_font(value))
            # 预览的逐字符配色取主题 token，重设一遍确保换主题后颜色跟上
            preview.setText(self._preview_html())
        if self._on_custom is not None:
            self._on_custom(spec["key"], value)

    def _on_choice_changed(self, spec: dict, combo) -> None:
        """下拉框（枚举配置）改了：把**存储值**交给主窗口做实时预览。"""
        if self._on_custom is not None:
            self._on_custom(spec["key"], combo.currentData())

    @classmethod
    def _preview_mark_bg(cls, color: str) -> str:
        """高亮底色：把文字色与**面板底色**按 3:7 混出来的淡色。

        用不透明的混色而不是 CSS 的 rgba —— Qt 富文本对 alpha 的支持参差，
        混出来的实色任何渲染路径都是同一个样子。视觉上就是"这支笔的淡色荧光"。
        """
        ink_color = QColor(color)
        panel = qcolor("surface")
        mixed = QColor(
            round(ink_color.red() * 0.3 + panel.red() * 0.7),
            round(ink_color.green() * 0.3 + panel.green() * 0.7),
            round(ink_color.blue() * 0.3 + panel.blue() * 0.7),
        )
        return mixed.name()

    @classmethod
    def _preview_html(cls) -> str:
        """预览文字的**逐字符配色**（用户 2026-10-12 点名，含同日纠正）。

        CQUFSAE 六个字母 = 电压超限红 / BMS 橙 / 温度黄 / 欠压绿 / 序号蓝 /
        时间戳紫，全取**主题 token** —— 换主题时和接收区一起变；**"E."（E 和
        点）都是序号蓝且带高亮**（用户二次纠正：是这两个字）。".2026" 里
        前一个 2 标红、0 标橙、后一个 2 用**主题正文色**（都带高亮），6 用
        **主题反色**（正文字色的反转、不上底）—— 2 和 6 的归属是用户纠正过
        的，别再对调。
        """
        high = qcolor("volt_high").name()      # 红
        orange = qcolor("bms_error").name()    # 橙
        yellow = qcolor("temp_warn").name()    # 黄
        green = qcolor("volt_low").name()      # 绿
        blue = rx_accent().name()              # 蓝
        purple = stamp_accent().name()         # 紫
        body = qcolor("ink").name()            # 正文
        inverted = QColor(255 - qcolor("ink").red(),
                          255 - qcolor("ink").green(),
                          255 - qcolor("ink").blue()).name()

        def span(ch: str, color: str, mark: bool = False) -> str:
            if mark:
                return (f'<span style="color:{color};'
                        f'background-color:{cls._preview_mark_bg(color)}">{ch}</span>')
            return f'<span style="color:{color}">{ch}</span>'

        return "".join((
            span("C", high), span("Q", orange), span("U", yellow),
            span("F", green), span("S", blue), span("A", purple),
            # "E."（E 和点，用户 2026-10-12 二次纠正：是这两个字都要高亮）
            span("E", blue, mark=True),
            span(".", blue, mark=True),
            span("2", high, mark=True),      # 2026 的前一个 2：红 + 高亮
            span("0", orange, mark=True),    # 0：橙 + 高亮
            span("2", body, mark=True),      # 后一个 2：主题颜色 + 高亮
            span("6", inverted),             # 6：主题反色（2026-10-12 用户纠正：2 和 6 反了）
        ))

    def _build_slider_preview(self, spec: dict, slider: GlassSlider) -> QLabel:
        """滑杆下方的预览行。

        字号预览用**等宽字体**（跟接收区同一个 mono_font），字号随滑杆当场变；
        颜色走富文本逐字符配色（见 ``_preview_html``），换主题后重新拉一遍
        HTML 就能跟上（``_on_slider_changed`` 里做了）。
        """
        label = QLabel(self._preview_html())
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setFont(mono_font(self._slider_display_value(spec, slider.value())))
        # 上 1 下 1：这个标签的行高贴着文字，默认（上0下2）会把墨迹顶到上边缘、
        # 看着偏高 —— 上下各留 1px 缓冲，总高不变（布局不受影响）。
        label.setContentsMargins(2, 1, 0, 1)
        self._custom_previews[spec["key"]] = label
        return label

    def _snapshot_custom_baseline(self) -> None:
        """记下**面板刚建好时**每个控件的显示值，供 ``custom_values`` 判断"改没改"。

        ⛔ 不能拿 ``customization.get(key)`` 当基准：滑杆会被 ``maximum_fn`` 夹进
        量程（``anim_fps`` 存过 240、当前显示器只有 60Hz → 显示 60），拿存的值比
        就会判定"用户改过"—— 用户只是打开面板看了一眼、点了个确定，
        240 就被永久改成 60，还打了 chosen 标记（以后换回高刷屏也不恢复）。
        """
        self._custom_baseline = {}
        for spec in customization.specs():
            widget = self._custom_widgets.get(spec["key"])
            if widget is None:
                continue
            if spec["kind"] == "bool":
                self._custom_baseline[spec["key"]] = bool(widget.isChecked())
            elif spec["kind"] == "choice":
                self._custom_baseline[spec["key"]] = widget.currentData()
            elif hasattr(widget, "currentData"):
                # 2026-11-29 第七轮：volt_rows / temp_rows 已改下拉（见
                # _build_theme_section 上方那个手写循环）。QComboBox 没有
                # value()，取值走 currentData()，否则 __init__ 末尾这里直接炸
                # （AttributeError: 'ChevronComboBox' object has no attribute 'value'）。
                self._custom_baseline[spec["key"]] = widget.currentData()
            else:
                self._custom_baseline[spec["key"]] = int(widget.value())

    def custom_values(self) -> dict:
        """「定制功能」区里被**改动过**的项 {key: value}，由主窗口统一落盘。"""
        changes: dict = {}
        for spec in customization.specs():
            # 「电压/温度数据行数」**永远是逐车值**：改的时候已经由
            # ``_on_rows_hint_changed`` 落进车辆档案，没选车时这两行整行隐藏
            # （用户 2026-11-21：「没有选择车号就不显示」）→ 无从改动。
            # ⛔ 这里一律不当全局键报，否则"没选车时的默认行数"会被某台车的值
            #    悄悄覆盖。
            if spec["key"] in self._VEHICLE_ROW_KEYS:
                continue
            widget = self._custom_widgets.get(spec["key"])
            if widget is None:
                continue
            if spec["kind"] == "bool":
                value = widget.isChecked()
            elif spec["kind"] == "choice":
                value = widget.currentData()
            elif hasattr(widget, "currentData"):
                # 2026-11-29 第七轮：有些 int 型设置改用了**下拉**
                # （volt_rows / temp_rows），QComboBox 没有 value()。
                value = widget.currentData()
            else:
                value = int(widget.value())
            baseline = self._custom_baseline.get(spec["key"],
                                                 customization.get(spec["key"]))
            if value != baseline:
                changes[spec["key"]] = value
        return changes

    # ------------------------------------------------------------ 日志

    def _build_log_section(self, form: QFormLayout) -> None:
        """「日志」路径 + 2×2 田字按钮；「接收历史」车号下拉 + 打开记录 + 选择目录。

        2026-10-31 用户点名：原来「日志」一行挤四颗按钮（导出日志 / 打开文件夹 /
        数据 CSV / 数据 JSON），把面板撑宽了一大截。改成**两排田字**：

            导出日志     打开文件夹      ← 这一份文件
            数据 CSV     数据 JSON       ← 这份数据

        四颗同宽、两列左边缘对齐，整块只占原来两颗按钮的宽度 —— 面板最小宽度
        因此跟着降下来。路径文字挪到按钮上方单独一行：挤在左边的话两排按钮的
        左边缘就错开了（用户要的就是"左边缘对齐成两列"）。
        """
        log_path = app_log.path()
        if not log_path:
            return
        self._section_header(form, "日志")

        # 34 个字符（≈270px）：面板压到 470 宽之后，52 字符的省略版还是放不下，
        # 尾巴会被硬切（实测需 413px / 只有 282px）。完整路径在 tooltip 里。
        # 用户 2026-11-01：「设置里面的地址要显示完全」—— 不再做中间省略，改成
        # 完整路径 + 自动换行（面板窄就折成两行，tooltip 仍然是全路径）。
        # 用户 2026-11-01 第二轮：「这个地址要显示成一排」—— 完整路径在窄面板
        # 必然折成两行，改**单行中间省略**；完整路径在 tooltip，悬停可见。
        self.lbl_log_path = _PathLabel(log_path, ui_font(10.5))
        self.lbl_log_path.setObjectName("groupCaption")
        # ⚠️ 必须 setMinimumWidth(**1**)，不能是 0：Qt 布局算最小宽度时把 0 当成
        # "没设过"，会退回 minimumSizeHint —— 那正是整条绝对路径的宽度，会把面板
        # 撑得比视口还宽（横向滚动条是关着的 → 右半边连按钮一起被裁）。
        self.lbl_log_path.setMinimumWidth(1)
        self.lbl_log_path.setToolTip(log_path)      # 完整路径（显示的是省略版）
        self.lbl_log_path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)

        # 一键导出（用户点名）：把日志另存到用户挑的位置，方便发给别人排查。
        self.btn_export_log = InkButton("导出日志", variant="ghost", pad=14)
        self.btn_export_log.setToolTip("把日志文件另存为一份，方便发给别人排查问题")
        self.btn_export_log.clicked.connect(self._export_log)
        self.btn_open_log_dir = InkButton("打开文件夹", variant="ghost", pad=14)
        self.btn_open_log_dir.setToolTip("在资源管理器里打开日志所在的文件夹")
        self.btn_open_log_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(log_path).parent))))
        # 结构化导出（2026-10-30 用户要求："本轮数据 → CSV/JSON，而不是只有日志文本"）：
        # 日志是给人看的，这两颗按钮是给 Excel / pandas 用的 —— 数据从
        # rx_export 的采集缓存来（主窗口在 _emit_block 里喂原始文本）。
        self.btn_export_csv = InkButton("数据 CSV", variant="ghost", pad=14)
        self.btn_export_csv.setToolTip(
            "把已接收的数据导出成**宽表**：一行 = 某一轮的某个模组，"
            "电芯/温度各自展开成列，直接进 Excel 或 pandas")
        self.btn_export_csv.clicked.connect(lambda: self._export_data("csv"))
        self.btn_export_json = InkButton("数据 JSON", variant="ghost", pad=14)
        self.btn_export_json.setToolTip(
            "把已接收的数据导出成**嵌套结构**：rounds → modules → cells/temps，"
            "带单位，适合脚本二次处理")
        self.btn_export_json.clicked.connect(lambda: self._export_data("json"))

        # 四颗**统一等宽**（用户 2026-11-01「四颗边框一样大」）：
        # `extra_texts` 是按下后临时换上的反馈文字，必须提前算进宽度，
        # 否则「✓ 0000 行」会把按钮顶宽、一排当场错位。
        #
        # 2026-11-30（用户看着 2×2 田字那张图说：「缩小到这四个可以刚好
        # 恰当排列成一行就可以了」）—— **收窄后并回一排**：
        #   · 四颗的 `InkButton(pad=14)`（不是默认 44），宽度 =
        #     最长文字「打开文件夹」85 + 14 = **99**
        #     （运行时反馈「✓ 0000 行」79 + 14 = 93 < 99，撑不破）；
        #   · 行距 6 → 4×99 + 3×6 = **414**，正好塞进 418 的字段区，
        #     面板维持第十一轮的 476（不再退回 600）。
        # ⚠️ `pad=14` 必须同时传给 `_equalize_buttons` —— 那里算的是同一条
        #    「文字 advance + pad」公式；两边不一致，setText 反馈一出现
        #    就会顶宽、把这一排挤散。
        # ⛔ 别再把这四颗改回默认 pad=44：那会回到 4×129+3×8=540、面板 600。
        _equalize_buttons(
            (self.btn_export_log, self.btn_open_log_dir,
             self.btn_export_csv, self.btn_export_json),
            extra_texts=("✓ 已导出", "✓ 0000 行", "✓ 000 轮"), pad=14)
        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.setSpacing(6)
        # 用户 2026-12-01（截图 2）：四颗**均匀排列**，不再挤在左边、右边一大片空。
        # 每两颗之间各一枚等权 stretch + 末尾一枚（同 MCP 行的写法）：
        # btn · stretch · btn · stretch · btn · stretch · btn · stretch。
        # ⛔ pad=14 / 每颗 99px / 间距 6 / 一排四颗都不动（见上面那段红线）。
        log_row.addWidget(self.btn_export_log)
        log_row.addStretch(1)
        log_row.addWidget(self.btn_open_log_dir)
        log_row.addStretch(1)
        log_row.addWidget(self.btn_export_csv)
        log_row.addStretch(1)
        log_row.addWidget(self.btn_export_json)
        log_row.addStretch(1)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addWidget(self.lbl_log_path)      # 完整路径独占一行
        column.addLayout(log_row)                # 四颗等宽、同一排、靠左
        form.addRow(self._row(column))

        # ---- 接收历史 ----
        # 用户 2026-10-31："接收历史的文件夹不只是需要跟着车号改变，还需要能够
        # 手动选择，在打开记录前面加一个可以选择车号的功能。" 于是这一行变成
        # 下拉（已存在的历史文件，新的在前）+ 打开记录 + 选择目录。
        import rx_history
        history_path = rx_history.path() or ""
        can_pick_dir = callable(getattr(rx_history, "set_directory", None))
        if not history_path and not can_pick_dir:
            return          # 定位不到、又不能手动选：整段不显示（别给点不动的按钮）
        self._section_header(form, "接收历史")

        self.lbl_history_path = _PathLabel(
            history_path if history_path else "（还没有历史文件）", ui_font(10.5))
        self.lbl_history_path.setObjectName("groupCaption")
        self.lbl_history_path.setMinimumWidth(1)    # 同日志行的坑（见上）
        self.lbl_history_path.setToolTip(history_path)
        self.lbl_history_path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)

        # 车号下拉（同其它下拉的 ChevronComboBox）：条目 = 已存在的历史文件，
        # 新的在前；第一项永远是"当前车号那一份"（保持原来"跟着车号走"的行为）。
        self.cmb_history = ChevronComboBox()
        # 宽度交给**最长条目**决定（车号可能更长：E74-2025 / E75-2026，固定宽会裁字）。
        # 2026-11-02 用户第三次点名"不需要这么大的框 / 空太多"，前后实测（windows 平台、
        # 真实 12.5pt MiSans，见 devtools/_probe_cmb_contentrect.py）：
        #   · 之前 minContentsLength(10)+minWidth(96) → 顶到 max 150、右侧空一大片；
        #   · ⚠️ 不能用 `AdjustToMinimumContentsLengthWithIcon` + minimumContentsLength(1)：
        #     它是按"1 个字符"定宽（不是最长条目），实测框只剩 80px、真实字体下把
        #     "E74-2026" 裁成 "E74-"（放大截图确认）。
        #   · 改用 `AdjustToContents`（Qt 的"按内容/最长条目自适应"，正是这里要的）。
        # chrome（chevron+左右 padding+边框）实测 48px，这是"不裁字"的物理下限 ——
        # 空(w−文字) ≈ 48，正好是必需的外框占位，没有多余留白。
        self.cmb_history.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.cmb_history.setMinimumWidth(1)
        self.cmb_history.setMaximumWidth(150)
        self.cmb_history.setToolTip(
            "列出已存在的接收历史（每台车一个文件，新的在前）。\n"
            "选中后「打开记录」打开的就是那一个。")

        # 「打开记录」只在**真有文件**时才建：没文件可开就藏掉它（沿用老口径
        # "别给一个点不动的按钮"，自测也钉着这条）；此时「选择目录」仍是这一节
        # 唯一有意义的动作，所以整节照旧显示。
        self.btn_open_history = None
        if history_path:
            self.btn_open_history = InkButton("打开记录", variant="ghost")
            self.btn_open_history.setToolTip(
                f"打开选中的历史接收数据（自动保存最近 {rx_history.max_lines()} 行，"
                "含时间戳；行数与接收区「保留行数」一致，到量自动滚动覆盖最早的数据）")
            self.btn_open_history.clicked.connect(self._open_history_record)

        self.btn_history_dir = InkButton("选择目录", variant="ghost")
        self.btn_history_dir.setToolTip(
            "手动指定接收历史存到哪个文件夹（下次启动沿用）；\n"
            "换目录后上面的列表会立刻按新目录重建")
        self.btn_history_dir.clicked.connect(self._choose_history_dir)
        if not can_pick_dir:
            # rx_history 还没提供 set_directory：按钮别装成能点的样子
            self.btn_history_dir.setEnabled(False)
            self.btn_history_dir.setToolTip(
                "当前版本还改不了历史目录（rx_history.set_directory 未提供）")

        # 路径独占一行（地址显示完全、自动换行）；下方三颗控件**并成一排**
        # （用户 2026-11-01 点名「这几个按钮弄成一行」）：选择目录 / 当前记录 /
        # 打开记录。整排靠右，与「日志」节四颗按钮同一条右缘。
        # ⚠️ 之前为压窄面板把三颗拆成两排；用户明确要并一排，故放开（面板最窄宽
        #    已由「日志」四颗行定为 ~604px，三颗并排约 364px 不会比它更宽）。
        path_row = QHBoxLayout()
        path_row.setSpacing(10)
        path_row.addWidget(self.lbl_history_path, 1)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)
        ctrl_row.addStretch(1)         # 整排靠右
        ctrl_row.addWidget(self.btn_history_dir)
        ctrl_row.addWidget(self.cmb_history)
        if self.btn_open_history is not None:
            ctrl_row.addWidget(self.btn_open_history)

        hholder = QWidget()
        hcolumn = QVBoxLayout(hholder)
        hcolumn.setContentsMargins(0, 0, 0, 0)
        hcolumn.setSpacing(6)
        hcolumn.addLayout(path_row)
        hcolumn.addLayout(ctrl_row)
        form.addRow(self._row(hcolumn))

        self._refresh_history_labels()

    def _refresh_history_labels(self) -> None:
        """重建「接收历史」下拉 + 路径文字（车号/目录变化后唯一的刷新入口）。

        条目来自 ``rx_history.available_labels()`` —— ``[(显示标签, 绝对路径)]``，
        **新的在前**。这个函数是另一个模块新加的，还没落地时退化成"只有当前
        那一份"，并把下拉置灰：面板不能因为对方进度而整块崩掉。
        """
        combo = getattr(self, "cmb_history", None)
        if combo is None:
            return
        import rx_history
        current = rx_history.path() or ""
        entries: list[tuple[str, str]] = []
        getter = getattr(rx_history, "available_labels", None)
        if callable(getter):
            try:
                entries = list(getter())
            except Exception as exc:      # 目录读不了也不该炸面板
                app_log.warning(f"列出接收历史文件失败：{exc}")
                entries = []

        # 用户 2026-10-31：「这个选择车辆要我能够选择我配置过的所有车辆的数据」——
        # 下拉不能只列"已经有历史文件"的那几台，要把**所有已配置车辆**都放进去
        # （还没收到数据的车也给条目，打开时提示"文件不存在"，而不是干脆选不到）。
        try:
            vehicles = [str(name) for name in customization.vehicle_names()]
        except Exception as exc:          # 读不到车辆清单也不该炸面板
            app_log.warning(f"读取车辆清单失败：{exc}")
            vehicles = []
        base_dir = ""
        dir_getter = getattr(rx_history, "directory", None)
        if callable(dir_getter):
            try:
                base_dir = str(dir_getter() or "")
            except Exception:
                base_dir = ""
        file_for = getattr(rx_history, "file_for", None)
        by_label = {str(lab): str(p) for lab, p in entries}
        ordered: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name in vehicles:
            path = by_label.get(name)
            if not path and base_dir and callable(file_for):
                path = str(Path(base_dir) / file_for(name))
            if path:
                ordered.append((name, path))
                seen.add(name)
        for lab, path in entries:
            lab = str(lab)
            if lab not in seen:
                ordered.append((lab, str(path)))
                seen.add(lab)

        combo.blockSignals(True)
        combo.clear()
        # ⛔ 不再加一条带「●」的"当前记录"：它和下面的同名车辆重复，而且一条有点、
        #    其它没有，看着不一致（用户 2026-10-31 点名）。直接把所有车辆平铺，
        #    再把当前那份**选中**即可 —— 选中态本身就是"当前"。
        current_index = -1
        if current:
            try:
                vehicle = customization.current_vehicle()
            except Exception:
                vehicle = ""
            combo.addItem(str(vehicle) if vehicle else "当前记录", current)
            current_index = 0
        for label, path in ordered:
            if path == current:
                continue                  # 当前那份已经在第一项了
            combo.addItem(str(label), str(path))
        for index in range(combo.count()):
            combo.setItemData(index, str(combo.itemData(index) or ""),
                              Qt.ItemDataRole.ToolTipRole)
        if combo.count() == 0:
            combo.addItem("（还没有历史文件）", "")
            combo.setEnabled(False)
            combo.setToolTip("这个目录里还没有接收历史；先收一会儿数据再回来")
        else:
            combo.setEnabled(True)
            combo.setCurrentIndex(current_index if current_index >= 0 else 0)
        combo.blockSignals(False)
        # 条目换完后**立刻**把宽度收到"最长条目 + 右侧 chevron"（sizeHint，受 max 150 约束）：
        # 只改 sizeAdjustPolicy 时，控件在**首次布局激活之前**还停在旧宽度上（探针/未 show
        # 时实测仍是 150），这里 adjustSize 让几何当场到位，面板一建出来就是窄的。
        combo.updateGeometry()
        combo.adjustSize()

        if hasattr(self, "lbl_history_path"):
            shown = current if current else "（还没有历史文件）"
            self.lbl_history_path.setText(shown)
            self.lbl_history_path.setToolTip(current)
        open_button = getattr(self, "btn_open_history", None)
        if open_button is not None:
            open_button.setEnabled(bool(current or ordered))

    def _open_history_record(self) -> None:
        """打开下拉里选中的那一份历史；没选就打开当前车号的文件。"""
        import rx_history
        combo = getattr(self, "cmb_history", None)
        target = combo.currentData() if combo is not None else None
        if not target:
            # 兜底：条目只给了标签时走 rx_history.path_for_label(label)
            resolver = getattr(rx_history, "path_for_label", None)
            label = combo.currentText() if combo is not None else ""
            if callable(resolver) and label:
                try:
                    target = resolver(label)
                except Exception as exc:
                    app_log.warning(f"定位历史文件失败：{exc}")
                    target = None
        target = target or rx_history.path()
        if not target:
            self._flash_btn(self.btn_open_history, "没有文件", 2600)
            return
        if not Path(target).exists():
            self._flash_btn(self.btn_open_history, "文件不存在", 2600)
            self.btn_open_history.setToolTip(f"这个文件已经不在了：\n{target}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _choose_history_dir(self) -> None:
        """手动挑接收历史的存放目录（交 ``rx_history.set_directory`` 落地）。

        ⚠️ 只负责"问路 + 转交 + 刷新"，**不自己记配置**：目录要不要持久化、
        怎么迁移老文件，都是 ``rx_history`` 自己的事（它比面板更清楚那些细节）。
        """
        import rx_history
        setter = getattr(rx_history, "set_directory", None)
        if not callable(setter):
            return
        start = ""
        getter = getattr(rx_history, "directory", None)
        if callable(getter):
            try:
                start = str(getter() or "")
            except Exception:
                start = ""
        if not start:
            current = rx_history.path()
            start = str(Path(current).parent) if current else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择接收历史目录", start)
        if not chosen:
            return
        try:
            ok = bool(setter(chosen))
        except Exception as exc:
            ok = False
            app_log.warning(f"设置接收历史目录失败：{exc}")
        if not ok:
            self._flash_btn(self.btn_history_dir, "✗ 不可用", 3000)
            self.btn_history_dir.setToolTip(f"这个目录用不了：\n{chosen}")
            return
        self._flash_btn(self.btn_history_dir, "✓ 已切换", 2600)
        self.btn_history_dir.setToolTip(f"接收历史目录：{chosen}")
        self._refresh_history_labels()
        app_log.info(f"接收历史目录已切换到：{chosen}")

    # --------------------------------------------------- 值框文字水平居中

    def _center_all_values(self) -> None:
        """把本面板**所有值框**的文字摆到水平正中（用户 2026-11-29「把这种数据都放正中心」）。

        改动理由（真机实测，探针 devtools/_probe_center_h.py）：改之前 20 个值框
        里只有「赛季」(+0.5) 与「模组数」(-0.5) 是真居中 —— 它们恰好是**逐个
        手写**过 ``setCenterText`` / ``setAlignment`` 的两个；其余全贴左，
        偏差最大的是「开屏动画」-31px、「温度下限」-21.5px、「主题」-19px，
        用户截图里的「本地」（SOC/总压来源）是 -4px。

        为什么不是给每个控件加一行调用：本节值框本就该是同一观感，逐处手写
        必漏（这次漏了 18 个）。统一在这里扫一遍，新加的值框自动跟着居中。

        ⛔ 三类各有各的实现路径，别合并：
          · ``ChevronComboBox``（不可编辑）—— 文字由 QStyleSheetStyle 画，
            QSS 的 ``text-align`` 在 Qt 6.12+Fusion 下完全无效，只能算一条
            ``padding-left``（见 ui_controls._fit_text_vertical）；
          · ``ChevronComboBox``（可编辑：车号）—— 文字在内部 QLineEdit 里，
            把编辑框撑满内容区后吃原生 AlignHCenter（见 _place_editable）；
          · ``ChevronSpinBox`` —— 文字在内部 QLineEdit，吃原生 setAlignment；
          · ``countEdit``（电芯个数/温度采集个数）—— 本来就是居中的
            （见 _build_module_row），重复设不会出错但没必要。

        ⛔ **可编辑框也居中**（2026-11-29 第五轮，用户四张截图「怎么有的地方
            没有改到」）。上一轮"所有可打字框都不居中"的拍板已被推翻 ——
            那几只左对齐的框和上下排居中的框并排，看着就是没改到。两条路径
            的居中准绳由 ``ui_controls`` 保证恒等（可编辑域中心 ``(w-13)/2``
            == 不可编辑准绳 ``(1+w-14)/2``），这里无差别扫全部值框即可。
        """
        from ui_controls import ChevronComboBox as _CB
        from ui_controls import ChevronSpinBox as _SB

        seen: set[int] = set()

        def apply(widget) -> None:
            if widget is None or id(widget) in seen:
                return
            seen.add(id(widget))
            if isinstance(widget, (_CB, _SB)) and hasattr(widget, "setCenterText"):
                widget.setCenterText(True)

        # 1) 注册表生成的定制项（soc_source / volt_source / history_interval /
        #    pause_snap_lines / *limit_* ... 全在这一张表里）
        for widget in self._custom_widgets.values():
            apply(widget)
        # 2) 车辆区 / 外观区 / 开屏动画 等手写的实例（它们没进 _custom_widgets）
        for attr in ("spin_vehicle_season", "cmb_vehicle_number",
                     "cmb_theme", "cmb_material", "cmb_splash",
                     "spin_vehicle_modules"):
            apply(getattr(self, attr, None))

    # -------------------------------------------------------- 本地控制通道

    def _build_cli_control_section(self, form: QFormLayout) -> None:
        """数据管理区最后一节：V3.1 动作 CLI 的总开关（默认关闭）。

        控件在 ``_build_ui`` 开头就建好并登记进 ``_custom_widgets``，确定时的
        取值走统一的 ``custom_values()``；这里只负责把它摆到数据管理区。
        """
        toggle = getattr(self, "_cli_toggle", None)
        if toggle is None:
            return
        self._section_header(form, "本地控制通道")
        # ⛔ 完整名称必须是一枚真实 QLabel（自测按注册表 label 逐项查行标签，
        #    也便于无障碍读屏）。但 QFormLayout 的**标签列宽 = 全表最宽标签**，
        #    把这 14 个字直接放进 LabelRole 会把表单从 473 顶到 480，破坏
        #    「界面按钮网格刚好一行四个」的宽度契约 —— 所以短名占标签列，
        #    完整名做成字段区内的小字，开关排在它右边。
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        full_name = QLabel("允许命令行控制（CLI/AI）")
        full_name.setObjectName("groupCaption")
        full_name.setFont(ui_font(10.5))
        row.addWidget(toggle)
        row.addWidget(full_name)
        form.addRow(self._label("命令行"), holder)

    # -------------------------------------------------------- MCP Service

    def _build_mcp_section(self, form: QFormLayout) -> None:
        """「MCP Service」一行：一键复制自包含的 MCP 部署包。

        为什么是"复制一段话"而不是"帮我装好"：装 MCP 要在**用户自己的**机器上
        建 venv、写文件、改客户端的 mcp.json —— 这些都是 Agent 擅长且被沙箱授权的
        事，软件自己去改别人的配置文件反而是越界。所以这里只负责把**完整上下文**
        （依赖、源码、注册片段、自检三条）一次性交出去，复制 → 粘给 Agent 即可。
        """
        self._section_header(form, "MCP Service")
        row = QHBoxLayout()
        row.setSpacing(10)
        # ⚠️ 提示文字必须短：这行给按钮留位之后，剩余宽度有限，长文案会被
        #   裁在按钮底下（实测"直接读写串口"半个字压进按钮）。全句放 tooltip。
        hint = QLabel("AI 可直接读写串口")
        hint.setFont(ui_font(10.5))
        hint.setObjectName("groupCaption")
        # 同日志行：必须给 1 而不是 0，否则 minimumSizeHint 会把面板撑宽
        hint.setMinimumWidth(1)
        hint.setToolTip(
            "复制的内容自包含：装依赖的命令、MCP 服务全部源码、客户端注册片段、"
            "三条自检。粘给任意 Agent（WorkBuddy / Claude / Cursor…），"
            "它就能自动装好并把串口接到自己手上")
        # 2026-11-29 第十一轮（用户截图 #8「这个在一排里面均匀排布」）：
        # 原来三颗挤在左边、末尾一枚 stretch 把空白全推右边（截图里右侧一大块
        # 空地）。改成**每两颗之间都放一枚等权 stretch**，再加末尾一枚 ——
        # 于是「提示语 / 复制接入 / 手动填写」之间与**行尾**是四处等宽的空白，
        # 这一行读起来是三段均分。
        # ⛔ 不能只在首尾各放一枚：那样两颗按钮在中间**贴在一起**（只隔一个
        #    layout spacing），三件东西变成"1 件 + 1 组"，正是用户说的不匀。
        # ⛔ 也别改成"两端顶死"（首尾都不加）：最后一件会顶着右缘，
        #    与本节其它行的右缘留白不一致。
        row.addWidget(hint)
        row.addStretch(1)
        self.btn_mcp_copy = InkButton("复制接入", variant="ghost")
        self.btn_mcp_copy.setToolTip(
            "复制一整段（含 MCP 服务源码与注册片段）—— 直接粘给任意 Agent，"
            "它会自动装依赖、写服务、注册 MCP 并自检")
        self.btn_mcp_copy.clicked.connect(self._copy_mcp_payload)
        row.addWidget(self.btn_mcp_copy)
        row.addStretch(1)          # ← 本轮补的这枚：把两颗按钮也拉开
        # 手动填写（2026-10-31 用户要求）：客户端那个「连接至自定义 MCP」是
        # 逐项填的（名称/类型/命令/参数/环境变量），光给"一整段给 Agent"不够用。
        self.btn_mcp_manual = InkButton("手动填写", variant="ghost")
        self.btn_mcp_manual.setToolTip(
            "打开一张逐项参数表（名称/类型/命令/参数/环境变量），每项可单独复制，"
            "照着填进客户端的自定义 MCP 对话框")
        self.btn_mcp_manual.clicked.connect(self._open_mcp_manual)
        row.addWidget(self.btn_mcp_manual)
        row.addStretch(1)
        form.addRow(self._row(row))

    def _open_mcp_manual(self) -> None:
        """打开「MCP 手动填写参数」表（模态，与主面板同一套样式）。"""
        dialog = McpManualDialog(self._scheme, parent=self)
        dialog.exec()

    def _copy_mcp_payload(self) -> None:
        """把接入包塞进剪贴板；剪贴板不可用时落到文件并告诉用户路径。

        ⚠️ 非交互/远程会话里 ``clipboard().text()`` 会读回空串（写过再读一次是
        唯一可靠的探测方式）。这时不能假装"已复制"——用户粘出来是空的，
        所以退回"写文件 + 在按钮上显示文件名"。
        """
        import mcp_bridge
        text = mcp_bridge.deploy_payload()
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(text)
        if clipboard.text() == text:
            self._flash_button(self.btn_mcp_copy, "已复制，粘给 Agent 即可",
                               "复制接入", 4000)
            app_log.info("MCP 接入包已复制到剪贴板")
            return
        try:
            path = mcp_bridge.write_payload()
        except OSError as exc:
            app_log.warning(f"MCP 接入包保存失败：{exc}")
            self._flash_button(self.btn_mcp_copy, "复制失败", "复制接入", 4000)
            return
        self._flash_button(self.btn_mcp_copy, Path(path).name, "复制接入", 6000)
        app_log.info(f"MCP 接入包已保存：{path}")

    def _flash_button(self, button, text: str, restore: str, ms: int = 4000) -> None:
        """在按钮上原地显示结果，几秒后复原（同「检查更新」的反馈方式）。"""
        button.setText(text)

        def _restore() -> None:
            try:
                button.setText(restore)
            except RuntimeError:      # 面板已析构，别再碰 C++ 对象
                pass

        QTimer.singleShot(ms, _restore)

    # ---------------------------------------------------------- 会话数据库

    def _build_session_db_section(self, form: QFormLayout) -> None:
        """「会话数据库」：路径 + 打开文件夹；近 N 天导出 CSV；统计（点了才查）。

        数据来自 ``rx_store``（SQLite，每帧一行 append-only）。设置面板**打开时
        不碰库**：路径是纯字符串、统计要用户点「刷新」才查 —— 面板本来就要
        秒开，不能因为库里有几十万行就卡在打开动作上。
        """
        import rx_store
        db_path = rx_store.db_path()
        if not db_path:
            return          # 定位不到用户目录：整段不显示（同日志一节的处理）
        self._section_header(form, "会话数据库")

        # 用户 2026-11-01：「地址也要显示完全」—— 不再用 _elide_middle 中间掐成
        # "C:\Users\Lenovo\...\logs\sessions.db"，改成**完整路径 + 自动换行**
        # （面板窄就折行，tooltip 仍是全路径），与「日志 / 接收历史」同款。
        # 用户 2026-11-01 第二轮：「这个地址要显示成一排」—— 三处路径统一
        # 单行中间省略（完整路径在 tooltip），与日志 / 接收历史同款。
        self.lbl_db_path = _PathLabel(db_path, ui_font(10.5))
        self.lbl_db_path.setObjectName("groupCaption")
        # ⚠️ 最小宽度必须 setMinimumWidth(**1**)，不能是 0（同日志行的坑：
        #    Qt 把 0 当"没设过"、退回整条路径的 minimumSizeHint，面板被撑爆）
        self.lbl_db_path.setMinimumWidth(1)
        self.lbl_db_path.setToolTip(db_path)        # 完整路径（显示的是完整版）
        self.lbl_db_path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)

        self.btn_open_db_dir = InkButton("打开文件夹", variant="ghost")
        self.btn_open_db_dir.setToolTip("在资源管理器里打开会话数据库所在的文件夹")
        self.btn_open_db_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(db_path).parent))))
        # 路径**独占一行**（完整、自动换行），与「日志 / 接收历史」同款；
        # 不再和「打开文件夹」并排 —— 并排时路径被按钮挤窄、又无空格可折行，
        # 末尾 "sessions.db" 会被裁掉（用户 2026-11-01 点名"地址要显示完全"）。
        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(8)
        path_row.addWidget(self.lbl_db_path, 1)

        # 近 N 天导出（1~365，默认 7）：范围交给用户，默认值覆盖"这次车检"。
        self.spin_db_days = ChevronSpinBox()
        self.spin_db_days.setRange(1, 365)
        self.spin_db_days.setValue(7)
        # 2026-11-30（用户截图 #5「天数要在框的中间啊」）：数字水平居中。
        # ⚠️ 用 ChevronSpinBox 的 setCenterText（走原生 QAbstractSpinBox.setAlignment），
        #    ⛔ 别直接 setAlignment —— 内部 QLineEdit 会在布局/换字体时被 Qt 覆盖回去。
        self.spin_db_days.setCenterText(True)
        # ⛔⛔ 2026-11-29 第十轮（用户截图 #3「这些框只用框数字，单位放外面
        #    不会变了」）：统一口径 —— 全产品的单位都不进框，`setSuffix` 一律
        #    不用。这一处原来还留着 ``setSuffix(" 天")`` 是漏网（本轮验签
        #    [G10a] 抓出来的），现在改成 `_with_unit` 包装，框里只剩数字。
        self.spin_db_days.setToolTip("导出最近这么多天的会话数据（按帧，一天可能上万行）")
        # 宽度按**当前文字**动态收紧（用户 2026-11-02 第三次点名"空太多"）。
        # ⚠️ 单位外置后 text() 里不再有 " 天"，_fit_db_days_width 也跟着改成
        #    只量数字（见那边的说明）—— 否则会按旧口径多留一截。
        self._fit_db_days_width()
        self.spin_db_days.valueChanged.connect(
            lambda _=0: self._fit_db_days_width())
        self._db_days_field = self._with_unit(self.spin_db_days, " 天")
        self.btn_db_export = InkButton("导出 CSV", variant="ghost")
        self.btn_db_export.setToolTip(
            "把所选天数内的帧导出成 CSV：一行 = 一帧，电芯/温度空格分隔，"
            "可直接进 Excel 或 pandas")
        self.btn_db_export.clicked.connect(self._export_session_csv)
        export_row = QHBoxLayout()
        export_row.setContentsMargins(0, 0, 0, 0)
        export_row.setSpacing(8)
        # 右对齐（与下面「刷新」同一条右缘）：打开文件夹 + 数字框 + 导出，整组贴右。
        # 别给按钮加 stretch，否则会拉成一条长条。
        export_row.addStretch(1)
        export_row.addWidget(self.btn_open_db_dir)
        export_row.addWidget(self._db_days_field)
        export_row.addWidget(self.btn_db_export)

        # 统计行：**懒加载** —— 打开面板不查库，点「刷新」才 SELECT。
        self.lbl_db_stats = QLabel("共 — 帧（点「刷新」查询，打开面板不读库）")
        self.lbl_db_stats.setFont(ui_font(10.5))
        self.lbl_db_stats.setObjectName("groupCaption")
        self.lbl_db_stats.setMinimumWidth(1)
        self.lbl_db_stats.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_db_stats = InkButton("刷新", variant="ghost")
        self.btn_db_stats.setToolTip("查询总帧数、覆盖时间范围与车号数（只读）")
        self.btn_db_stats.clicked.connect(self._refresh_db_stats)
        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 0, 0, 0)
        stats_row.setSpacing(8)
        stats_row.addWidget(self.lbl_db_stats, 1)
        stats_row.addWidget(self.btn_db_stats)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addLayout(path_row)
        column.addLayout(export_row)
        column.addLayout(stats_row)
        form.addRow(self._row(column))

    def _refresh_db_stats(self) -> None:
        """查库统计（只有点「刷新」才碰库；失败只是显示"查不到"，不弹框）。"""
        import rx_store
        st = rx_store.stats()
        if st["count"] <= 0:
            self.lbl_db_stats.setText("共 0 帧（收到数据后自动入库）")
            self.lbl_db_stats.setToolTip("")
            return
        first = (st["first"] or "")[:19].replace("T", " ")
        last = (st["last"] or "")[:19].replace("T", " ")
        self.lbl_db_stats.setText(
            f"共 {st['count']} 帧 · {st['vehicles']} 台车 · {first} → {last}")
        self.lbl_db_stats.setToolTip(f"最早：{st['first']}\n最晚：{st['last']}")

    def _export_session_csv(self) -> None:
        """把最近 N 天的会话数据导出成 CSV（一行 = 一帧）。"""
        import rx_store
        days = int(self.spin_db_days.value())
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        desktop = Path.home() / "Desktop"
        folder = desktop if desktop.is_dir() else Path.home()
        default = str(folder / f"serial-{stamp}-session-{days}d.csv")
        path, _ = QFileDialog.getSaveFileName(
            self, f"导出近 {days} 天会话数据（CSV）", default, "CSV 表格 (*.csv)")
        if not path:
            return
        rows = rx_store.export_csv(path, days)
        if rows <= 0:
            QMessageBox.information(
                self, "导出会话数据",
                f"最近 {days} 天没有落库的数据。\n\n"
                "收到数据后会自动入库（这一节的「刷新」能看到总帧数）。")
            return
        app_log.info(f"会话数据已导出: {path}（{rows} 行）")
        self._flash_btn(self.btn_db_export, f"✓ {rows} 行")

    def _fit_db_days_width(self) -> None:
        """按当前数字（如「7」）收紧「近 N 天」数字框，避免大段空白。

        用户 2026-11-02 三次点名"空太多"：固定成能放「365」的宽度时，值=7
        右侧会空一大片。

        2026-11-29 第十轮：单位「天」已挪到框外（`_with_unit`），所以这里量的是
        **纯数字**（`str(value())`），不再是 `text()`（那会带 " 天"）。
        ``+22`` 右侧上下箭头自绘宽、``+16`` 左右文字内边距；下限 64 保证
        单/双位数够看，上限 124 让「365」在最宽的一档也放得下。
        ⛔ 别再改回 `spin.text()` —— 单位外置后它不含后缀，但**含 groupSeparator
        与 padding 语义**，量数字用 `str(value())` 更准。
        """
        spin = getattr(self, "spin_db_days", None)
        if spin is None:
            return
        fm = spin.fontMetrics()
        need = fm.horizontalAdvance(str(spin.value())) + 22 + 16   # 22=上下箭头, 16=左右内边距
        spin.setFixedWidth(max(64, min(124, need)))           # 64=下限, 124=「365」实测上限

    # ------------------------------------------------------------ 协议

    def _build_protocol_section(self, form: QFormLayout) -> None:
        """「协议」：解析规则 JSON 编辑 + 校验/保存 + 试跑。

        为什么（用户："换一台 BMS 就得改 Python 重打包，太麻烦"）：标题写法
        （``Voltage590:`` / ``Pack3:``）、值的位数（4 位 mV / 2 位℃）、错误字样
        都可能变 —— 做成规则文件后，在面板里改、校验、试跑、保存即生效。
        """
        import rx_protocol
        self._section_header(form, "协议")
        # ⛔⛔ 2026-12-01 第五轮（用户截图：「最后几个字该成不重启就可以了，放在一排」）：
        #    原文是两行（"...不用重启；\n「试跑」只做验证、不保存。"），用户要把
        #    尾巴改成「不重启」并**排成一行**。两处一起改才成：
        #      ① 文字："不用重启" → "不重启"，删掉「试跑」那半句（挪进 tooltip）
        #      ② **关掉 setWordWrap**：开着它 + `addWidget(hint, 1)` 时，标签只拿到
        #         head_row 里剩下的宽度，这句 二十几个字会在任意位置折成 2~3 行
        #         （实测折成「...不重\n启」）。关掉后 sizeHint 就是整句宽度，
        #         布局按它分配，整句一定在一行内。
        #    ⚠️ `setMinimumWidth(1)` 必须保留（同日志行的坑：不钉会把面板撑爆）。
        hint = QLabel("解析规则（JSON）。改完点「保存」立刻生效，不重启")
        hint.setFont(ui_font(10.5))
        hint.setObjectName("groupCaption")
        hint.setWordWrap(False)
        # 同日志行的坑：不钉 1 的话 minimumSizeHint 会把面板撑爆
        hint.setMinimumWidth(1)
        hint.setToolTip(
            "「试跑」只做验证、不保存。\n\n"
            "可改的 7 项：module_header / temp_header（段标题）、"
            "cell_value / cell_width（电芯值的正则与取几位）、"
            "temp_value / temp_width（温度的）、error_pattern（错误字样）。\n"
            "⛔ 默认值与原来写死在代码里的口径一字不差，改坏了点「恢复默认」即可。")
        self.btn_proto_reset = InkButton("恢复默认", variant="ghost")
        self.btn_proto_reset.setToolTip("删掉自定义规则，回到内置默认（与旧版本行为一致）")
        self.btn_proto_reset.clicked.connect(self._restore_protocol)
        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)
        head_row.addWidget(hint, 1)
        head_row.addWidget(self.btn_proto_reset)

        self.txt_proto = QPlainTextEdit()
        self.txt_proto.setFont(mono_font(10))
        self.txt_proto.setFixedHeight(150)          # 10 行上下（可滚动）
        self.txt_proto.setPlainText(
            json.dumps(rx_protocol.active(), ensure_ascii=False, indent=2))
        self.txt_proto.setToolTip("当前的协议规则（JSON）。校验不通过时不要保存。")
        self.lbl_proto_state = QLabel("")
        self.lbl_proto_state.setFont(ui_font(10.5))
        self.lbl_proto_state.setObjectName("groupCaption")
        self.lbl_proto_state.setMinimumWidth(1)
        self.lbl_proto_state.setWordWrap(True)
        self.btn_proto_check = InkButton("校验", variant="ghost")
        self.btn_proto_check.setToolTip("只检查规则是否合法（报出是哪一项有问题），不保存")
        self.btn_proto_check.clicked.connect(self._check_protocol)
        self.btn_proto_save = InkButton("保存", variant="ghost")
        self.btn_proto_save.setToolTip("校验通过后落盘并立刻生效（显示层马上按新规则解析）")
        self.btn_proto_save.clicked.connect(self._save_protocol)
        buttons_row = QHBoxLayout()
        buttons_row.setContentsMargins(0, 0, 0, 0)
        buttons_row.setSpacing(8)
        buttons_row.addWidget(self.lbl_proto_state, 1)
        buttons_row.addWidget(self.btn_proto_check)
        buttons_row.addWidget(self.btn_proto_save)

        # ---- 试跑 ----
        self.txt_proto_sample = QPlainTextEdit()
        self.txt_proto_sample.setFont(mono_font(10))
        self.txt_proto_sample.setFixedHeight(84)    # 4~5 行
        self.txt_proto_sample.setPlaceholderText(
            "把一段真实接收数据粘到这里（含标题行），点「试跑」看解析结果")
        self.btn_proto_try = InkButton("试跑", variant="ghost")
        self.btn_proto_try.setToolTip("用左上的规则解析下面这段文本（不保存、不影响接收区）")
        self.btn_proto_try.clicked.connect(self._try_protocol)
        self.lbl_proto_try = QLabel("试跑结果：—")
        self.lbl_proto_try.setFont(ui_font(10.5))
        self.lbl_proto_try.setObjectName("groupCaption")
        self.lbl_proto_try.setMinimumWidth(1)
        self.lbl_proto_try.setWordWrap(True)
        try_row = QHBoxLayout()
        try_row.setContentsMargins(0, 0, 0, 0)
        try_row.setSpacing(8)
        try_row.addWidget(self.btn_proto_try)
        try_row.addWidget(self.lbl_proto_try, 1)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addLayout(head_row)
        column.addWidget(self.txt_proto)
        column.addLayout(buttons_row)
        column.addWidget(self.txt_proto_sample)
        column.addLayout(try_row)
        form.addRow(self._row(column))

    def _proto_say(self, text: str, ok: bool) -> None:
        """原地显示校验/保存结果（不弹框：这里是高频编辑的输入区）。"""
        self.lbl_proto_state.setText(("✓ " if ok else "✗ ") + text)
        self.lbl_proto_state.setToolTip(text)

    def _protocol_json(self) -> dict | None:
        """编辑框里的 JSON → 规则字典；解析或校验失败时原地报错并返回 None。"""
        import rx_protocol
        text = self.txt_proto.toPlainText().strip()
        if not text:
            self._proto_say("规则是空的 —— 点「恢复默认」可载回默认规则", False)
            return None
        try:
            profile = json.loads(text)
        except ValueError as exc:
            self._proto_say(f"JSON 解析失败：{exc}", False)
            return None
        ok, message = rx_protocol.validate(profile)
        if not ok:
            self._proto_say(message, False)
            return None
        return profile

    def _check_protocol(self) -> None:
        profile = self._protocol_json()
        if profile is not None:
            self._proto_say("规则有效（7 项全部通过）", True)

    def _save_protocol(self) -> None:
        import rx_protocol
        import ui_highlight
        profile = self._protocol_json()
        if profile is None:
            return
        if not rx_protocol.save_profile(profile):
            self._proto_say("保存失败（写入配置失败，规则未生效）", False)
            return
        ui_highlight.set_protocol(profile)      # 立刻生效（不用重启）
        self._proto_say("已保存并生效（显示层已按新规则解析）", True)

    def _restore_protocol(self) -> None:
        import rx_protocol
        import ui_highlight
        rx_protocol.save_profile(None)
        ui_highlight.set_protocol(None)
        self.txt_proto.setPlainText(
            json.dumps(rx_protocol.DEFAULT, ensure_ascii=False, indent=2))
        self._proto_say("已恢复默认规则（与旧版本行为一致）", True)

    def _try_protocol(self) -> None:
        import rx_protocol
        profile = self._protocol_json()
        if profile is None:
            return
        result = rx_protocol.sample_parse(
            self.txt_proto_sample.toPlainText(), profile)
        self.lbl_proto_try.setText("试跑结果：" + result["note"])
        self.lbl_proto_try.setToolTip(
            f"电压模组：{result['cells']}\n温度模组：{result['temps']}")

    def _export_log(self) -> None:
        """把日志文件复制一份到用户选定的位置。

        用**复制**而不是改日志输出位置：程序后续照常往原位置追加，导出的那份
        是按下按钮那一刻的快照。结果在按钮上原地显示（跟「检查更新」同一套
        手感）—— 只弹个框、按钮没反应的话，用户会以为没点中。
        """
        source = app_log.path()
        if not source:
            return
        src = Path(source)
        target, _ = QFileDialog.getSaveFileName(
            self, "导出日志", str(Path.home() / src.name),
            "日志文件 (*.log *.txt);;所有文件 (*)")
        if not target:
            return
        try:
            shutil.copyfile(src, target)
        except OSError as exc:
            app_log.error(f"导出日志失败: {exc}")
            self.btn_export_log.setText("导出失败")
            QTimer.singleShot(4000, self._restore_export_text)
            QMessageBox.warning(self, "导出日志", f"导出失败：\n{exc}")
            return
        app_log.info(f"日志已导出: {target}")
        self.btn_export_log.setText("✓ 已导出")
        QTimer.singleShot(4000, self._restore_export_text)

    def _export_data(self, kind: str) -> None:
        """导出已接收数据的 CSV（宽表）/ JSON（嵌套）。

        数据来源是 ``rx_export.session()``（模块级单例，主窗口每帧喂），所以
        **不依赖接收区里显示着什么** —— 暂停、清空显示、翻历史都不会丢数据。
        """
        import rx_export
        session = rx_export.session()
        rounds = session.rounds()
        if not rounds:
            QMessageBox.information(
                self, "导出数据",
                "还没有解析到可导出的数据。\n\n"
                "需要有 Voltage1: / Temperature1: 这两类帧进来（BMS 行标志一轮结束）。")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        desktop = Path.home() / "Desktop"
        folder = desktop if desktop.is_dir() else Path.home()
        default = str(folder / f"serial-{stamp}-data.{kind}")
        if kind == "csv":
            caption, filt = "导出数据（CSV 宽表）", "CSV 表格 (*.csv)"
        else:
            caption, filt = "导出数据（JSON）", "JSON 文件 (*.json)"
        path, _ = QFileDialog.getSaveFileName(self, caption, default, filt)
        if not path:
            return
        try:
            if kind == "csv":
                rows = session.write_csv(path)
                # 反馈文字要**短**：这两颗按钮现在是田字布局里的一格（宽度锁死，
                # 见 _build_log_section），长文案会把按钮顶宽、两列当场对不齐。
                msg = f"✓ {rows} 行"
            else:
                from version import VERSION as _ver
                meta = {"app": "CQUFSAE串口助手", "version": _ver}
                n = session.write_json(path, meta=meta)
                msg = f"✓ {n} 轮"
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", f"写文件失败：{exc}")
            return
        button = self.btn_export_csv if kind == "csv" else self.btn_export_json
        self._flash_btn(button, msg)

    def _flash_btn(self, button, text: str, ms: int = 3200) -> None:
        """在按钮上原地显示结果，几秒后复原（和「检查更新」同一套反馈）。

        ⛔⛔ 必须带 ``context``（第二个实参 = 按钮），不能写成
           ``singleShot(ms, lambda ...)``：设置面板的收场在
           ``main_window._on_settings_geometry_done`` 里是
           ``dialog.close() + dialog.deleteLater()`` —— 面板**会真的析构**。
           用户在点过这几个按钮之后 2.6~4 秒内关掉面板，定时器到点就落到
           已删除的 ``InkButton`` 上，抛
           ``RuntimeError: Internal C++ object (InkButton) already deleted``
           （实测：控制台一段没人认领的 traceback，进程继续跑）。
        ⛔ 带 context 后 Qt 会在宿主析构时自动掐断这条单发定时器 —— 已实测
           A/B：不带 context 崩、带 context 静默不调。
        ⛔ 这里也**不要**改成「闭包里 try/except RuntimeError」——那只是把异常
           咽掉，定时器到点仍会白跑一遍注定失败的回调；带 context 是让它
           **根本不发**。同类的 ``_flash_button`` 用的是 try 版，因为它的宿主
           是常驻对话框（不析构），两处场景不同，别互相「统一」。
        """
        original = button.text()
        button.setText(text)
        QTimer.singleShot(ms, button, lambda b=button, o=original: b.setText(o))

    def _restore_export_text(self) -> None:
        self.btn_export_log.setText("导出日志")

    # ------------------------------------------------------------ 按钮显隐

    def _build_button_section(self, form: QFormLayout, specs, hidden: set[str]) -> None:
        # 2026-11-30（用户截图 #3「这些也是」）：删掉「界面按钮」总标题。
        # 开关网格（含它内部「接收区 / 发送区 / 串口设置」分组小标题）照常生成。
        # ⛔ 自测里 caption_y("界面按钮") 用来验"日志在其下方"——那两处要
        #    改用别的锚点，否则找不到这个标题会假挂。

        # 按分组归拢，保持 specs 给的顺序（dict 自 Python 3.7 起保序）
        groups: dict[str, list[tuple[str, str]]] = {}
        for key, label, group in specs:
            groups.setdefault(group, []).append((key, label))

        body = _ButtonGrid(groups)
        body.setAutoFillBackground(False)
        for key, toggle in body.switches.items():
            toggle.setChecked(key not in hidden)
            toggle.toggled.connect(self._on_buttons_changed)
            self._button_switches[key] = toggle

        # 原来这里有一条按钮清单专用的滚动区；现在整个面板共用一条滚动条，
        # 网格直接跨两列铺进表单（用户点名"移除原先单独为界面按钮设置的滑轨"）。
        form.addRow(body)

    def _on_buttons_changed(self, _checked: bool) -> None:
        if self._on_buttons is not None:
            self._on_buttons(self.hidden_buttons())

    def hidden_buttons(self) -> list[str]:
        """被关掉的按钮键名。顺序跟着 button_specs 走，便于比较。"""
        return [key for key, toggle in self._button_switches.items()
                if not toggle.isChecked()]

    # ------------------------------------------------------------ 检查更新

    # 本机 GitHub 直连通常不通（要靠 Clash）：第一遍走系统代理失败后，
    # 第二遍显式走本机 Clash 常用端口再试一次，还不行才报失败。

    @staticmethod
    def _local_version() -> tuple:
        """本地版本号，同样补齐到三段，跟远端 tag 的口径一致。"""
        from version import VERSION
        parts = tuple(int(p) for p in VERSION.split("."))
        return parts + (0,) * (3 - len(parts))

    def _check_update(self) -> None:
        """多源检查更新：**全部源并行发**，先回者参与、取版本号最高者胜。

        2026-10-25 用户要求"不开代理也要快速更新"：这里原本是"逐源串行 + 每源
        4s + 整链 2 轮 + 代理 3 层"，最坏 10×4×2×3 ≈ 4 分钟（断网时按钮一直转）。
        改成复用自动检查那条并行实现（``updater.UpdateChecker``）：典型 0.3~1.5s，
        代理解析（系统 → 本机 Clash → 直连）与"取最新而非取最先"都在它里面，
        两条入口从此只有一份实现。
        """
        if self._checker is not None:
            return                       # 已经在查了：别叠第二条，也别重入
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("检查中…")
        checker = self._make_checker()
        self._checker = checker
        checker.checked.connect(self._on_update_checked)
        checker.failed.connect(self._on_update_check_failed)
        checker.start()

    def _make_checker(self):
        """工厂：自测里换成"假网络"的 Checker（见 selftest 的检查更新用例）。"""
        import updater
        return updater.UpdateChecker(self)

    def _on_update_checked(self, info: dict) -> None:
        self._checker = None
        self._finish_update_check()
        self._handle_update_info(info)

    def _on_update_check_failed(self, reason: str) -> None:
        self._checker = None
        self._finish_update_check()
        self.lbl_version.setText(f"检查失败：{reason}")
        self._flash_button_result("网络失败")

    def _handle_update_info(self, info: dict) -> None:
        from updater import UpdateDialog, update_asset_and_hash, version_tuple
        from version import VERSION
        latest = version_tuple(info["version"])
        if latest <= self._local_version():
            self.lbl_version.setText(f"已是最新版本 v{VERSION}")
            self._flash_button_result("✓ 已是最新")
            return
        latest_str = info["version"]
        self.lbl_version.setText(f"发现新版本 v{latest_str}")
        self._flash_button_result(f"发现 v{latest_str}！")
        dialog = UpdateDialog(latest=latest_str, current=VERSION,
                              # 按"安装版/免安装版"挑对应资产的**远端**哈希
                              sha256=update_asset_and_hash(info)[1],
                              tag=f"v{latest_str}", auto=False, parent=self)
        dialog.exec()

    def _flash_button_result(self, text: str) -> None:
        """结果在**按钮上**原地显示 4 秒再复原。

        只改版本行那行小灰字用户根本注意不到（"点了没反应"的体感就是
        这么来的）—— 结果必须出现在手指按下过的地方。
        """
        self.btn_check_update.setText(text)
        QTimer.singleShot(4000, self._restore_button_text)

    def _restore_button_text(self) -> None:
        if self.btn_check_update.text() != "检查中…":
            self.btn_check_update.setText("检查更新")

    def _finish_update_check(self) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText("检查更新")
        # 注：全局代理策略由 UpdateChecker 自己还原（QNetworkProxy 是全局状态，
        # 检查过程中可能切到 Clash / 直连，留着会影响随后的大文件下载）。

    # ------------------------------------------------------------ 杂项

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 深色面板配系统白标题栏是全界面最扎眼的撞色（用户截图点名）——
        # 对话框也要走一遍 DWM 深色标题栏 + 圆角，和主窗口同一套处理
        apply_titlebar_theme(self, self._scheme)
        # 面板是"用的时候才打开"的：这一开期间可能收过数据、切过车、别的车也
        # 存了历史 —— 「接收历史」的车号列表每次打开都重建一次（构造时已经建过
        # 一次，两次走同一个入口，没有第二份逻辑）。
        if hasattr(self, "cmb_history"):
            self._refresh_history_labels()

    def _row(self, layout) -> QWidget:
        """把一个横向布局包成控件，当表单的"字段"用。

        ⚠️ 必须紧跟一句 ``setContentsMargins(0, 0, 0, 0)``：``QWidget.setLayout()``
        会把布局的内边距设成**样式默认值**（本机 9px），包出来的字段就整体右移
        9px，跟同一张表单里别的字段对不上（毛玻璃那一行的滑杆就是这么比主题
        下拉框多出 9px 的）。
        """
        holder = QWidget()
        holder.setLayout(layout)
        layout.setContentsMargins(0, 0, 0, 0)
        return holder

    def _caption(self, text: str) -> QLabel:
        """分节小标题。跨两列，左边缘和左侧的行标签对齐；
        上面的留白靠 QLabel 自己的 contentsMargins 撑（QFormLayout 不支持
        "某两行之间多留一点"），让一节与一节之间有呼吸。"""
        label = QLabel(text)
        # 用户 2026-11-26：分区标题统一缩小 + 变暗淡（像"串口选择"那种系统设置
        # 观感）。10.5pt 与 _inline_caption/_field_label 一档，groupCaption 让
        # 它走样式表的 @ink_2@（暗灰），不再像正文一样又大又亮。
        label.setFont(ui_font(10.5))
        label.setObjectName("groupCaption")
        # 2026-11-29 第九轮（用户截图 #5「这两行的间隔我还是不满意」）：6 → **0**。
        # ⛔ 别再往回调：那 6px 是"分节标题上方比下方松"的**唯一**来源。
        #    实测量化（改前，面板 532 宽，_check/_probe_r9_v.py）：
        #        电压数据行数行 y=340 h=34 → divider y=382 h=1   gap 8
        #        divider → caption 控件 y=391 h=25 margins(0,6,0,0) gap 8
        #        标题**墨迹**实际在 397（391+6）→ 主题行 y=424        gap 8
        #    也就是说 form.verticalSpacing(8) 一处都没错，是"控件矩形比文字
        #    高 6px 且多出来的全在上边"让 divider→标题 = 15、标题→下一行 = 8，
        #    上下差一倍 —— 用户看到的"标题上面松、下面挤"就是它。
        #    归零后控件高 19（= 10.5pt 文字行高），divider→标题→首行 各 8，
        #    垂直节奏与全表其它行一致。
        # ⚠️ selftest.py 有判据钉着这个值（搜"分区标题上边距"），两处同改。
        label.setContentsMargins(0, 0, 0, 0)
        return label

    def _section_header(self, form: QFormLayout, text: str) -> None:
        """分区标题 + 其上方 1px 暗淡横线（用户 2026-11-26「分区也要有那种
        暗淡的横线隔开」，参照系统设置的分组细分隔线）。

        横线走 `QWidget#sectionDivider`（ui_theme 里 background: @line@，
        1px），随主题切换、不写死颜色。⛔ 不动 `_caption` 的返回类型/字号/
        objectName —— 第 3 项自测断言依赖它仍是 groupCaption QLabel。
        顺序固定：先横线行、后标题行，标题仍紧贴本组第一行之前。
        """
        divider = QWidget()
        divider.setObjectName("sectionDivider")
        divider.setFixedHeight(1)     # 真钉 1px：QFormLayout 会拉伸 row widget，
        form.addRow(divider)          # 光靠 QSS 的 min/max-height 不够稳。
        form.addRow(self._caption(text))

    def _label(self, text: str) -> QLabel:
        """表单行的左侧标签（12.5pt 常规）。

        2026-11-29 第六轮（用户截图 #3「像这样同一行左侧的文字和右侧的框
        之间的间隔要相同」）——**定宽 = 全表最宽标签**。

        ⛔⛔ 为什么必须这么做：`QFormLayout` 是两列栅格，**标签列的宽 = 表内
        最宽标签**，但每个标签控件自己只占它的 sizeHint 宽（`AlignLeft` 靠左
        摆），于是"标签右缘 → 字段左缘"的空隙 = 列宽 − 本标签宽，**逐行不同**。
        实测（devtools/_probe_settings_r6c.py，真面板 684px 字段列）：
            历史数据采样间隔(136) → gap 10
            SOC 数据来源(107)     → gap 39
            时间戳显示(85)        → gap 61
            动画帧率(68)          → gap 78
            主题(34)              → gap 112
        最大差 102px，正是用户圈出来的那个"间隔不一样"。
        ⛔ 给标签换 SizePolicy 一点用都没有（实测 Expanding/Minimum/Preferred
           四种结果完全相同）—— 栅格不把余量分给标签，别往那条路试。

        正解：**把每个标签都钉成最宽标签的宽度**。列宽本来就是那个值，于是
        每个标签都精确撑满自己的列、gap 恒等于 `setHorizontalSpacing(_MERGE_GAP)`
        = 10px。⛔ 不改行结构（仍是 `addRow(标签, 字段)` 两列形式）——
        自测大量断言依赖 `LabelRole` / `FieldRole`，改成跨列会全线崩。

        ⚠️ 宽度是**本表实测**来的（`_LABEL_W` 由 `_measure_label_width` 在
           建表前扫一遍注册表算好），不是写死的数字：字体/缩放/文案变了自动跟上。
        """
        label = QLabel(text)
        label.setFont(ui_font(12.5))
        _w = getattr(self, "_label_w", 0)
        if _w > 0:
            # ⛔ setFixedWidth 而不是 setMinimumWidth：最小宽只保证"不被压扁"，
            #    标签仍按自己的 sizeHint 摆，gap 照样逐行不同（就是老毛病）。
            label.setFixedWidth(_w)
            # ⛔⛔ 2026-11-29 第八轮（用户截图「这些地方文字要左边对齐啊」）
            #     ——**必须左对齐**，文字左缘排出同一条竖线。
            #
            #    第七轮曾改右对齐，理由是让"文字右缘 → 框"的 gap 恒等于
            #    hspacing(10px)。代价是**文字左缘随字数参差**：
            #        主题(34)           文字左缘 88px   ★ 明显右缩
            #        模组个数(68)        文字左缘 54px
            #        电压数据行数(102)    文字左缘 20px
            #        模组温度采集数(119)  文字左缘 3px
            #    左缘最大差 85px —— 就是用户这次圈出来的那条"没对齐"。
            #
            #    ⚠️⚠️ **左缘齐 与 gap 恒定 在定宽标签列里数学上不可兼得**：
            #         文字左缘齐 → 右缘 = 左缘 + 文字宽 → gap 随文字长短变；
            #         文字右缘齐 → gap 恒定 → 左缘参差。
            #    实测两轮数据（devtools/_probe_left_edges.py，29 行）：
            #         左对齐：左缘差 0px，   gap 差 87px
            #         右对齐：左缘差 85px，  gap 差 2px
            #    用户两轮先后点名这两条，最终定的是**左缘优先**
            #    （"文字要左边对齐"是阅读习惯问题，gap 参差是观感问题）。
            #    ⛔ 别再翻转回去：翻转一次就必然把另一条重新引爆，
            #       两轮已经各踩一遍了（第六轮右对齐 → 第八轮左对齐）。
            #
            #    若将来真要做到"左缘齐 且 gap 恒定"，唯一出路是**取消定宽列**
            #    —— 让每个标签控件 = 自身文字宽、gap 由 hspacing 恒定，
            #    但那样文字左缘会各不同（又变回"没对齐"），所以做不成。
            #    真的想彻底解决只能重排成「标签在上、控件在下」的单列布局，
            #    那是结构性改动，会崩掉大量依赖 LabelRole/FieldRole 的自测。
            label.setAlignment(Qt.AlignmentFlag.AlignLeft
                               | Qt.AlignmentFlag.AlignVCenter)
        return label

    def _with_unit(self, spin: QWidget, unit: str) -> QWidget:
        """把 ``[数字框][4px][单位小字]`` 包成**一个**字段控件。

        2026-11-29 第十轮（用户截图 #3「这些框只用框数字，单位放外面不会变了」）：
        单位从此不再进 QSpinBox 的 suffix，而是框外一枚固定小字。好处是三重的 ——
          · 框里只剩数字，右边缘不因单位长短而参差；
          · 框宽只由**数字位数**决定，换单位（mV→℃）时框宽一分不变，
            "不会变了"就是这句；
          · 单位宽窄不再参与 ``_spin_w`` 的撑宽，整列框可以一次性收窄。

        ⛔ 单位小字用 ``_inline_caption``（10.5pt + groupCaption）——与
           「年/月/日」「~」同一个层级，不是正文；⛔ 别用 ``_merge_caption``
           （那是"第二个设置项的名字"用的 12.5pt）。
        ⛔ 间距 4 而不是 ``_MERGE_GAP(10)``：单位是**贴在数字上的后缀**，
           不是"另一个控件"。10 会让「2500 mV」读成「2500    mV」。
        """
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_UNIT_GAP)
        row.addWidget(spin)
        caption = self._inline_caption(unit)
        # 单位小字**水平 Fixed**：否则会被字段列的 HBox 抢走余量、把单位推到行尾
        # （与合并行小标签同一个坑，见 _build_custom_section 里的说明）。
        caption.setSizePolicy(QSizePolicy.Policy.Fixed,
                              QSizePolicy.Policy.Preferred)
        # 竖直居中：单位比框矮，宿主的默认顶端对齐会让它浮在框的上半部分。
        row.addWidget(caption, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        # 把单位标签挂到容器上：合并行要**按行统一单位宽度**才能让左右两只框
        # 对齐（用户 2026-11-29 第十一轮截图 #1「还是让温度范围和电压范围的框
        # 对齐吧」："mV" 26px / "℃" 19px 差 7px，右框整只左移 7px）。
        # ⛔ 别在调用处 findChild(QLabel) 现找：容器里将来可能还有别的标签。
        box._unit_label = caption
        return box

    def _inline_caption(self, text: str) -> QLabel:
        """行内**辅助小字**（"赛季：" / "年" / "月" / "~"）。

        字号与「模组 i」里那些"电芯数量："一致（10.5pt 的 groupCaption），
        这样同一张面板里"字段名前缀"看着是同一种东西。⛔ 最小宽度必须钉住
        文字宽度：字段区不够宽时 QLayout 会把这个 min 小的标签压扁（踩过，
        "个"被压成 2px）。

        ⛔ **只给"辅助标注"用，别给合并行里第二个设置项的名字用** ——
        那是完整的设置名（"温度采集数据行数"/"界面材质"/"总电压来源"…），
        和同一行第一项的 `_label` 放一起时 10.5pt+groupCaption(粗体) 会明显
        "一半粗一半细"（用户 2026-11-27 五张截图点名）。那种用 `_merge_caption`。
        """
        label = QLabel(text)
        label.setFont(ui_font(10.5))
        label.setObjectName("groupCaption")
        label.setMinimumWidth(label.fontMetrics().horizontalAdvance(text) + 2)
        return label

    def _merge_caption(self, text: str) -> QLabel:
        """合并行里**第二个设置项的名字**：字体与行标签 `_label` 完全一致。

        用户 2026-11-27 五张截图：「字体要和前面的保持一致啊，这种两个设置在
        一排的可以单独优化排列」。截图里「电压数据行数 [2] **温度采集数据行数**
        [2]」这行，后一个标签又粗又小 —— 因为走了 `_inline_caption`
        （10.5pt + groupCaption，QSS `font-weight:600`），而前一个走 `_label`
        （12.5pt 常规）。这里统一成 12.5pt 常规、**不挂** groupCaption
        objectName（避免粗体 + 变暗），只保留最小宽度钉住防被压扁。

        ⛔ 别改 `_inline_caption` 来"一劳永逸"：车辆区「赛季：」、时间戳行的
        「年/月/日/时钟」、范围行的「~」都复用它，那些是辅助标注，本来就该小。
        """
        label = QLabel(text)
        label.setFont(ui_font(12.5))
        label.setMinimumWidth(label.fontMetrics().horizontalAdvance(text) + 2)
        return label

    def _refresh_glass_label(self, value: int) -> None:
        self.lbl_glass.setText(f"{value}%")

    def _on_glass_changed(self, value: int) -> None:
        self._refresh_glass_label(value)
        if self._on_glass is not None:
            self._on_glass(int(value))

    def values(self) -> tuple[str, int]:
        """返回 (主题模式, 毛玻璃强度)。"""
        return (str(self.cmb_theme.currentData()), int(self.slider_glass.value()))
