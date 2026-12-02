"""自绘控件：主按钮、开关、活动指示。

黑白系统里没有色相可以承载强调，只能靠反白：浅色主题下主按钮是墨色实底、
反白文字，深色主题下反过来。这是黑白界面里最经得起看的一种做法。

控件都从原生控件派生，``setChecked()`` / ``isChecked()`` / ``toggled`` /
``clicked`` 这些 API 原样保留，调用方（包括 selftest）不用改，只换长相。

动效克制：小米那套是「短、快、收得住」——160ms 上下的颜色过渡，
不做外发光、不做扩散环、不做弹跳。过渡一律走 ``ui_anim`` 那套 120fps 的
非线性补间，不用 Qt 自带的动画（它的节拍约 60fps，高刷屏上能看出台阶）。
"""

from __future__ import annotations

from PySide6.QtCore import (
    QEvent, QLineF, QMargins, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor, QFontMetrics, QFontMetricsF, QImage, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QSlider, QSpinBox, QStyle,
    QStyledItemDelegate, QWidget,
)

from ui_anim import (Tween, in_out_quint, linear,
                     out_cubic, out_expo, out_quint)
from ui_theme import (
    CAPTION_BTN_H, CAPTION_BTN_W, GLYPH_CLOSE, GLYPH_COLLAPSE, GLYPH_EXPAND_CHEVRON,
    SWITCH_KNOB, SWITCH_ON, icon_font, mix, qcolor, switch_off_color, ui_font,
)


# ------------------------------------------------------------ 文字墨迹测量

# 「文字在框里到底偏上还是偏下」不做任何字体度量推算，**直接看渲染结果**。
# 教训（2026-10-12）：QFontMetrics.tightBoundingRect 不认字体回退 ——
# "5000 行" 的 "行" 由回退字体画出来，tight 报的下界比真实墨迹低 1.4px；
# 而 QLineEdit 内部的行盒又按回退后的字号重新居中（基线整体上移 2px）。
# 两处都不可推算。抓一次渲染按明暗差扫，两个问题一起消失。

_EDIT_INK_CACHE: dict[tuple, float | None] = {}
_TEXT_INK_CACHE: dict[tuple, tuple | None] = {}
def _ink_bias(fm: QFontMetrics, text: str) -> float:
    """**墨迹**中心相对"按 advance 算出的行盒中心"的横向偏移（正 = 墨迹偏右）。

    ⛔ 只按 ``horizontalAdvance`` 居中会漏掉字形左右 side bearing 的不对称：
       实测「开屏动画」选 "planB" 时左留白 52 / 右留白 50，补掉这点才齐平。

    ⚠️ **只给不可编辑下拉框用**（文字由 QStyleSheetStyle 按 self.fontMetrics
       画，度量与绘制同源）。数字框那边不能用：QLineEdit 的行内布局跟
       ``tightBoundingRect`` 对不上（单字 "0" 报 bias=+0.5，照它挪实测整体
       左移 2px），所以 ChevronSpinBox 只按 advance 摆。
    ⚠️ ``tightBoundingRect`` 是**整数**矩形，精度只有 ±0.5px；限幅 ±3px 兜底，
       真失准时也只会偏 3px，不会把文字推到框外。
    """
    if not text:
        return 0.0
    adv = fm.horizontalAdvance(text)
    tight = fm.tightBoundingRect(text)
    if adv <= 0 or tight.width() <= 0:
        return 0.0
    bias = (tight.left() + tight.right() + 1) / 2.0 - adv / 2.0
    return max(-3.0, min(3.0, bias))


def _edit_ink_offset(edit: QLineEdit) -> float | None:
    """行内编辑框里**文字墨迹**的竖直中心（相对编辑框顶部，逻辑像素）。

    抓编辑框自己的渲染扫明暗差：背景是否透明、有没有边框、行盒多高、
    用了哪个回退字体，全都自动包含在画面里。测不到就返回 None，调用方
    回退到旧的字号线性近似。

    ⚠️ 聚焦时光标、全选时的高亮块都会撑满整行、把测量整个污染掉 ——
    这两种情况一律返回 None（宁可不摆，也好过照着错的目标摆）。
    """
    if not isinstance(edit, QLineEdit):
        return None
    text = edit.text()
    height = edit.height()
    if not text or height <= 0 or edit.hasFocus() or edit.hasSelectedText():
        return None
    dpr = edit.devicePixelRatioF() or 1.0
    key = (edit.font().key(), text, height, round(dpr, 2))
    if key in _EDIT_INK_CACHE:
        return _EDIT_INK_CACHE[key]
    gray = edit.grab().toImage().convertToFormat(
        QImage.Format.Format_Grayscale8)
    width, ih = gray.width(), gray.height()
    # ⚠️ 与下面 `_combo_label_ink_offset` 同一套保护：控件被压窄时 grab 出来是
    #    无效图，``constBits()`` 返回 None，下一行就 AttributeError（在 paintEvent
    #    链路里被 Qt 吞掉 → 控件不刷新）。这种尺寸本来也量不出墨迹。
    if gray.isNull() or width < 8 or ih < 4:
        return None
    bits = gray.constBits()
    if bits is None:
        return None
    data = bits.tobytes()
    bpl = gray.bytesPerLine()
    rows = []
    for y in range(ih):
        row = data[y * bpl:y * bpl + width]
        if row and (max(row) - min(row)) > 60:
            rows.append(y)
    offset = None
    if rows:
        offset = ((rows[0] + rows[-1] + 1) / 2.0) / dpr
    _EDIT_INK_CACHE[key] = offset
    return offset


def _combo_label_ink_offset(combo) -> float | None:
    """不可编辑下拉框里**文字墨迹**的竖直中心（相对控件顶部，逻辑像素）。

    和 _edit_ink_offset 同一思路（抓渲染扫明暗差），但文字由样式直接画、没有
    可移动的内部编辑框 —— 扫的时候要避开右侧自绘的 chevron。
    """
    text = combo.currentText()
    height = combo.height()
    if not text or height <= 0:
        return None
    # ⚠️ 控件被压得很窄时（比如右侧栏正在做"向右折叠"动画）抓出来的是无效图像，
    #    `constBits()` 返回 None，下面一行就崩（实测：折叠时 QComboBox 0 宽）。
    #    这种尺寸下本来也量不出墨迹，直接给 None（调用方会退回默认偏移）。
    if combo.width() < 24 or combo.height() < 8:
        return None
    dpr = combo.devicePixelRatioF() or 1.0
    gray = combo.grab().toImage().convertToFormat(
        QImage.Format.Format_Grayscale8)
    width, ih = gray.width(), gray.height()
    if gray.isNull() or width < 8 or ih < 4:
        return None
    bits = gray.constBits()
    if bits is None:
        return None
    data = bits.tobytes()
    bpl = gray.bytesPerLine()
    x_lo = int(4 * dpr)
    x_hi = max(width - int(30 * dpr), x_lo + 1)     # 右边 30px 是 chevron 区
    rows = []
    for y in range(ih):
        row = data[y * bpl:y * bpl + width]
        segment = row[x_lo:x_hi]
        if segment and (max(segment) - min(segment)) > 60:
            rows.append(y)
    if not rows:
        return None
    return ((rows[0] + rows[-1] + 1) / 2.0) / dpr


def text_ink(font, text: str, dpr: float = 2.0) -> tuple | None:
    """把文字渲染成小图量出墨迹盒 ``(左, 上, 右, 下)``——相对文本原点与基线。

    给**自己画的**文字用（InkButton 的 drawText）：那里没有现成的渲染画面可抓，
    就现画一张。含字体回退的真实墨迹，比任何 QFontMetrics 推算都准。
    """
    if not text:
        return None
    key = (font.key(), text, round(dpr, 2))
    if key in _TEXT_INK_CACHE:
        return _TEXT_INK_CACHE[key]
    fm = QFontMetricsF(font)
    pad = 6
    width = int(fm.horizontalAdvance(text)) + pad * 2
    height = int(fm.ascent() + fm.descent()) + pad * 2
    # ⚠️ QImage 按**物理像素**建（×dpr）；setDevicePixelRatio 只是给坐标映射用，
    # 不会把画布放大 —— 搞反的话 dpr=2 时画布只有一半大，文字直接被裁掉。
    image = QImage(max(int(width * dpr), 4), max(int(height * dpr), 4),
                   QImage.Format.Format_Grayscale8)
    image.setDevicePixelRatio(dpr)
    image.fill(0)
    painter = QPainter(image)
    painter.setFont(font)
    painter.setPen(QColor(255, 255, 255))
    painter.drawText(QPointF(pad, fm.ascent() + pad), text)
    painter.end()
    data = image.constBits().tobytes()
    bpl = image.bytesPerLine()
    width, height = image.width(), image.height()
    left = right = top = bottom = None
    for y in range(height):
        row = data[y * bpl:y * bpl + width]
        xs = [x for x, v in enumerate(row) if v > 60]
        if xs:
            if top is None:
                top = y
            bottom = y
            left = xs[0] if left is None else min(left, xs[0])
            right = xs[-1] if right is None else max(right, xs[-1])
    if left is None:
        result = None
    else:
        result = (left / dpr - pad, top / dpr - fm.ascent() - pad,
                  (right + 1) / dpr - pad, (bottom + 1) / dpr - fm.ascent() - pad)
    _TEXT_INK_CACHE[key] = result
    return result


def optical_text_shift(font, text: str, dpr: float = 2.0) -> float:
    """文字块要**往下**挪多少才视觉居中（正 = 下移）。

    Qt 画单行文字时按"行盒"垂直居中：基线落在 ``中心 + (ascent-descent)/2``，
    而墨迹中心相对基线是 ``(top+bottom)/2`` —— 两者相加就是墨迹中心偏离
    控件中心的量，取负即为修正量。
    """
    ink = text_ink(font, text, dpr)
    if ink is None:
        return 0.0
    fm = QFontMetricsF(font)
    return -((fm.ascent() - fm.descent()) / 2.0 + (ink[1] + ink[3]) / 2.0)


# ------------------------------------------------------------------ 主按钮

class InkButton(QPushButton):
    """药丸按钮。primary 是墨色实底（主操作），ghost 是浅底描边（次操作）。"""

    def __init__(self, text: str = "", variant: str = "ghost",
                 parent: QWidget | None = None,
                 pad: int = 44) -> None:
        # 2026-11-30：`pad` 让**个别密集排布**的按钮（日志那四颗并排一行）
        # 能收窄左右内边距；默认 44 维持全产品原有观感，别动其它调用点。
        # ⚠️ 反馈文字会临时换上更长的 text（"✓ 0000 行"），`setText` 重算
        #    sizeHint 时也用这枚 pad，才不会把等宽的一排当场顶宽。
        super().__init__(text, parent)
        self._variant = variant
        self._ink_pad = int(pad)
        self._hover = 0.0
        self._press = 0.0
        # 可用度 0~1（禁用态过渡用）。初值按当前状态，避免首帧闪一下。
        self._enabled_t = 1.0 if self.isEnabled() else 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(ui_font(12.5, ui_font().weight()))
        # 让全局 QPushButton 规则整块放过：不排除的话会在自绘圆角外再描一圈轮廓
        self.setObjectName("inkButton")
        # 尺寸必须自己给死。QSS 里 #inkButton 把 padding 清零了（自绘不需要它），
        # 结果按钮只剩文字宽度 —— 两个字的按钮就 34px 宽，文字顶到药丸边缘，
        # 看着像没画背景。这里按「文字 + 左右内边距」算出最小尺寸并锁住。
        self._apply_size_hint()
        # 悬停是一进一出两段，时长不同（进入略快、退出略缓），所以时长在
        # enter/leave 里各自给；补间本身复用同一个，随时打断也不会跳。
        self._hover_anim = Tween(160, out_cubic, self._on_hover, parent=self)
        # 按下反馈走一段 110ms 的短补间：苹果 §1 要"按下即时反馈"，但颜色的
        # 0→1 **硬切**在高刷屏上是一次跳变 —— 110ms 感知上仍是"即刻"，又平滑。
        self._press_anim = Tween(120, out_cubic, self._on_press, parent=self)
        # 禁用/启用之间的过渡（灰化不是"啪"一下，而是很快地淡过去）。
        self._enabled_anim = Tween(160, out_cubic, self._on_enabled, parent=self)

    def _apply_size_hint(self) -> None:
        metrics = QFontMetrics(self.font())
        width = metrics.horizontalAdvance(self.text()) + self._ink_pad
        height = max(34, metrics.height() + 16)
        self.setMinimumSize(width, height)

    def setText(self, text: str) -> None:      # noqa: N802 (Qt 命名)
        super().setText(text)
        if hasattr(self, "_hover_anim"):
            self._apply_size_hint()

    def enterEvent(self, event) -> None:
        self._animate_to(1.0, 150)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._animate_to(0.0, 220)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._press_anim.start(self._press, 1.0, 110)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._press_anim.start(self._press, 0.0, 160)
        super().mouseReleaseEvent(event)

    def _animate_to(self, target: float, duration: int) -> None:
        self._hover_anim.start(self._hover, target, duration)

    def _on_hover(self, value) -> None:
        self._hover = float(value)
        self.update()

    def _on_press(self, value) -> None:
        self._press = float(value)
        self.update()

    def _on_enabled(self, value) -> None:
        self._enabled_t = float(value)
        self.update()

    def changeEvent(self, event) -> None:
        # 启用/禁用之间补一段过渡（调用方 setEnabled 很频繁，硬切会显脏）。
        if event.type() == QEvent.Type.EnabledChange:
            self._enabled_anim.start(
                self._enabled_t, 1.0 if self.isEnabled() else 0.0, 160)
        super().changeEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -1.0, -1.0)
        radius = rect.height() / 2.0          # 药丸
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        if self._variant == "primary":
            base = qcolor("fill_primary")
            hot = qcolor("fill_primary_hover")
            text_color = qcolor("on_primary")
        else:
            base = qcolor("surface_2")
            hot = qcolor("surface_hover")
            text_color = qcolor("ink")

        lit = max(self._hover, self._press)
        # 先把**可用态**画法定出来，再按 (1 - _enabled_t) 朝禁用态混合 ——
        # 这样启用/禁用之间是"淡过去"，不是硬切。
        fill = mix(base, hot, lit)
        border = (mix(qcolor("line"), qcolor("line_strong"), lit)
                  if self._variant == "ghost" else None)
        dim = 1.0 - self._enabled_t
        if dim > 0.0:
            transparent = QColor(0, 0, 0, 0)
            fill = mix(fill, transparent, dim)
            text_color = mix(text_color, qcolor("ink_disabled"), dim)
            border = mix(border if border is not None else transparent,
                         qcolor("line"), dim)
        painter.fillPath(path, fill)
        if border is not None and border.alpha() > 0:
            pen = QPen(border)
            pen.setWidthF(1.0)
            painter.strokePath(path, pen)

        painter.setPen(text_color)
        painter.setFont(self.font())
        # 文字在药丸里做**视觉**居中：Qt 的 AlignCenter 按"行盒"居中，而汉字/
        # 数字的字形在行盒里天然偏下（用户点名"与上下边框距离不等"）。按实测
        # 墨迹算一个修正量（optical_text_shift），只挪文字、不挪药丸。
        dy = optical_text_shift(self.font(), self.text(),
                                self.devicePixelRatioF() or 2.0)
        painter.drawText(rect.adjusted(0.0, dy, 0.0, dy),
                         Qt.AlignmentFlag.AlignCenter, self.text())


# --------------------------------------------------------- 列表式动作行按钮

class RowButton(QPushButton):
    """紧凑无边框「动作行」（苹果设置列表 / 现代 monochrome 列表风）。

    与药丸 :class:`InkButton` 的区别：**静止态无边框、无底色**，文字左对齐，
    只在悬停时浮出一层 ``surface_2`` 浅底、文字转 ``ink``，按下再深一档到
    ``surface_hover``；禁用时文字转 ``ink_disabled``、无悬停反馈。用途是把串口
    配置卡底部一叠同款描边药丸换成安静的一列动作行（用户「做好看一些」）。

    行高固定 32、水平 Expanding、圆角 8、左内边距 10；字体 ``ui_font(12.5)``。
    ``setText`` 只影响文字、不改高度（改宽由布局决定）。⛔ 不画图标/箭头 ——
    这几颗里有开关语义（打开=关闭），箭头会误导。
    ``muted=True`` 时文字静止用 ``ink_3``（次要动作，如 DLC），悬停仍转 ``ink``。
    ``outlined=True`` 时改画**常驻浅底 + 描边的胶囊按钮**、文字居中：用户
    2026-11-25 先点名「历史记录和近期记录仍需要按钮」，随后补「查看历史报错
    和标记也要」「DLC 也一样」，所以五颗全部描边。⛔ 宽度按文字取合适尺寸
    （不是撑满整行）——「按钮要大小合适」；行高仍锁 32，窄档可压到 88。
    """

    HEIGHT = 32
    RADIUS = 8
    PAD_LEFT = 10

    def __init__(self, text: str = "", muted: bool = False,
                 outlined: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._muted = muted
        self._outlined = outlined
        self._hover = 0.0
        self._press = 0.0
        self._enabled_t = 1.0 if self.isEnabled() else 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(ui_font(12.5))
        # 绕开全局 QPushButton 规则（自绘，别在行外再描一圈框）
        self.setObjectName("rowButton")
        # 描边按钮按文字取自然宽度，由调用方在竖排布局里居中放；普通动作行吃满整行。
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred if outlined else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed)
        if outlined:
            self.setMinimumWidth(88)
        self.setFixedHeight(self.HEIGHT)
        # 悬停 120ms 补间（进入即到位），按下/禁用短补间，全部复用 ui_anim Tween。
        self._hover_anim = Tween(120, out_cubic, self._on_hover, parent=self)
        self._press_anim = Tween(110, out_cubic, self._on_press, parent=self)
        self._enabled_anim = Tween(160, out_cubic, self._on_enabled, parent=self)

    def enterEvent(self, event) -> None:
        self._hover_anim.start(self._hover, 1.0, 120)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_anim.start(self._hover, 0.0, 160)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._press_anim.start(self._press, 1.0, 110)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._press_anim.start(self._press, 0.0, 160)
        super().mouseReleaseEvent(event)

    def _on_hover(self, value) -> None:
        self._hover = float(value)
        self.update()

    def _on_press(self, value) -> None:
        self._press = float(value)
        self.update()

    def _on_enabled(self, value) -> None:
        self._enabled_t = float(value)
        self.update()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange:
            self._enabled_anim.start(
                self._enabled_t, 1.0 if self.isEnabled() else 0.0, 160)
        super().changeEvent(event)

    def sizeHint(self) -> QSize:      # noqa: N802 (Qt 命名)
        # 高度固定；描边态文字居中，左右各留 18px 呼吸，按文字取宽度。
        # 普通动作行左对齐，宽度由 Expanding 布局撑满，这里只给个合理下限。
        metrics = QFontMetrics(self.font())
        pad = 36 if self._outlined else self.PAD_LEFT + 12
        return QSize(metrics.horizontalAdvance(self.text()) + pad, self.HEIGHT)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        path = QPainterPath()
        # 描边态画成胶囊（和老 InkButton 同一观感）；普通动作行仍是 8px 圆角。
        radius = self.HEIGHT / 2.0 if self._outlined else self.RADIUS
        path.addRoundedRect(rect, radius, radius)

        lit = max(self._hover, self._press)
        # 禁用：整体淡向 ink_disabled，且不参与悬停补间（外部已 setEnabled(False)
        # 时 enter/leave 不会触达，这里再按 _enabled_t 混合兜底）。
        dim = 1.0 - self._enabled_t
        if self._outlined:
            # 常驻可见的按钮：浅底 + line 描边，悬停/按下再深一档。
            # ⛔ 底和边全程不透明，不能像普通动作行那样从透明补上来 —— 那正是
            #   用户说的「看不出是按钮」。
            fill = QColor(mix(qcolor("surface_2"), qcolor("surface_hover"), lit))
            border = QColor(mix(qcolor("line"), qcolor("line_strong"), lit))
            # DLC 仍是 muted 的次要动作：同一套描边胶囊，但文字淡一档。
            base_ink = qcolor("ink_3") if self._muted else qcolor("ink_2")
            text_color = QColor(mix(base_ink, qcolor("ink"), lit))
            if dim > 0.0:
                fill.setAlphaF(fill.alphaF() * (1.0 - dim))
                border.setAlphaF(border.alphaF() * (1.0 - dim))
                text_color = QColor(mix(text_color, qcolor("ink_disabled"), dim))
            painter.fillPath(path, fill)
            if border.alpha() > 0:
                pen = QPen(border)
                pen.setWidthF(1.0)
                painter.strokePath(path, pen)
            text_rect = rect
            align = Qt.AlignmentFlag.AlignCenter
        else:
            # 静止：透明底、无边框。悬停浮出 surface_2，按下再深到 surface_hover。
            # ⛔ 只补间**透明度**（0→255），RGB 恒为 surface_2：如果用
            #    mix(transparent, surface_2, t) 会把 RGB 一起朝黑色插值，半程渲染成
            #    半透明**发暗**的一层（实测 #0a0b0d，比卡片底还暗），像块脏印而不是浅底。
            hover_c = qcolor("surface_2")
            press_c = qcolor("surface_hover")
            fill = QColor(mix(hover_c, press_c, self._press))  # 按下偏深（RGB 层面）
            fill.setAlphaF(min(1.0, lit))                      # 只让透明度随悬停/按下升
            # 文字：静止 ink_2（secondary）/ ink_3（muted），悬停转 ink。
            base_text = qcolor("ink_3") if self._muted else qcolor("ink_2")
            text_color = QColor(mix(base_text, qcolor("ink"), lit))
            if dim > 0.0:
                fill.setAlphaF(fill.alphaF() * (1.0 - dim))
                text_color = QColor(mix(text_color, qcolor("ink_disabled"), dim))
            if fill.alpha() > 0:
                painter.fillPath(path, fill)
            # 左对齐 + 左内边距；垂直居中（汉字的行盒居中偏差这里不追 0.5px 级，
            # 32px 行高下 AlignVCenter 已足够）。
            text_rect = rect.adjusted(self.PAD_LEFT, 0.0, -8.0, 0.0)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft

        painter.setPen(text_color)
        painter.setFont(self.font())
        painter.drawText(text_rect, align, self.text())


# ------------------------------------------------------------------ 图标按钮

class IconButton(QPushButton):
    """Windows 风格的图标按钮。

    反馈方式照 Windows 11 的命令按钮来：平时无边框无底色，悬停时浮出一层圆角浅底，
    按下再深一档 —— 不靠描边来划分区域，视觉上安静得多。

    variant="flat" 是常规命令按钮（界面里现在统一用这一档，无静息底色）；
    "filled" 是实心主操作按钮，保留给将来真正需要色块强调的场景。
    字形来自系统图标字体，所以每个按钮都必须有 tooltip，否则图标靠猜。

    ``hover_fill=False`` 连悬停浮出的那层浅底也一并去掉，按钮**任何时候都是透明的**，
    只靠字形本身由 ink_2 提亮到 ink 来给反馈。底栏那颗齿轮用的就是这一档 ——
    它孤零零地贴在左下角，浮出一块圆角方块在那片干净的底栏上很显眼（深色下尤其），
    而它旁边就是一行没人会误点的状态文字，"按下去是它"这件事字形变亮已经说得够清楚。
    """

    def __init__(self, glyph: str, tooltip: str = "", size: int = 30,
                 glyph_size: int = 15, variant: str = "flat",
                 hover_fill: bool = True, cursor: str = "pointing",
                 parent: QWidget | None = None, width: int | None = None) -> None:
        super().__init__("", parent)
        self._glyph = glyph
        self._variant = variant
        self._hover_fill = hover_fill
        self._hover = 0.0
        self._press = 0.0
        self._active = False
        # 可用度 0~1（禁用态过渡用，见 changeEvent / paintEvent）
        self._enabled_t = 1.0 if self.isEnabled() else 0.0
        # width 给了就是**矩形**按钮（标题栏那三颗），不给就是正方形
        self.setFixedSize(width or size, size)
        # 光标形状可挑：绝大多数按钮用"手"暗示可点；复制这类"指着眼前的数据"
        # 的按钮用箭头更合适（用户点名：复制按钮悬停保持箭头）。
        self.setCursor(Qt.CursorShape.ArrowCursor if cursor == "arrow"
                       else Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        # 自绘，所以要绕开全局 QPushButton 规则，否则会在自绘圆角外再描一圈
        self.setObjectName("iconButton")
        self._glyph_font = icon_font(glyph_size)
        self._hover_anim = Tween(150, out_cubic, self._on_hover, parent=self)
        # 按下即时反馈走短补间（同 InkButton）：0→1 硬切在高刷屏上是一次跳变。
        self._press_anim = Tween(120, out_cubic, self._on_press, parent=self)
        # 启用/禁用过渡
        self._enabled_anim = Tween(160, out_cubic, self._on_enabled, parent=self)

    def _radius(self) -> float:
        """悬停色块的圆角半径。正方形按钮按宽度取一个比例上的"方中带圆"，
        矩形按钮（标题栏那三颗）要在子类里改小 —— 见 ``CaptionButton``。"""
        return self.width() * 0.26

    def set_glyph(self, glyph: str) -> None:
        self._glyph = glyph
        self.update()

    def set_active(self, active: bool) -> None:
        """激活态：字形和圆角描边染上主题蓝，表示"这个功能正开着"。

        给暂停键这类**两态**按钮用 —— 光把两竖换成三角太小，用户根本注意不到
        状态变过（用户反馈过"按了没反应"）。界面唯一的功能色就是开关那支蓝，
        激活 = 有色的语义和它保持一致。
        """
        if self._active == active:
            return
        self._active = active
        self.update()

    def enterEvent(self, event) -> None:
        self._animate_to(1.0, 140)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._animate_to(0.0, 200)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._press_anim.start(self._press, 1.0, 110)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._press_anim.start(self._press, 0.0, 160)
        super().mouseReleaseEvent(event)

    def _animate_to(self, target: float, duration: int) -> None:
        self._hover_anim.start(self._hover, target, duration)

    def _on_hover(self, value) -> None:
        self._hover = float(value)
        self.update()

    def _on_press(self, value) -> None:
        self._press = float(value)
        self.update()

    def _on_enabled(self, value) -> None:
        self._enabled_t = float(value)
        self.update()

    def changeEvent(self, event) -> None:
        # 一部分图标按钮会被 show/hide 或可用性切换（例如"保存"在一无数据时禁用），
        # 硬切灰色同样是一次跳变 —— 补一段很快的过渡。
        if event.type() == QEvent.Type.EnabledChange:
            self._enabled_anim.start(
                self._enabled_t, 1.0 if self.isEnabled() else 0.0, 160)
        super().changeEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -1.0, -1.0)
        radius = self._radius()
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        lit = max(self._hover, self._press)
        # 先算**可用态**的外观，再按 (1 - _enabled_t) 朝禁用态混 —— 见 InkButton。
        fill = QColor(0, 0, 0, 0)
        border = None
        if self._active:
            # 激活态：淡蓝圆角底 + 细蓝描边 + 蓝字形 —— 压过悬停/按下的灰阶反馈，
            # 状态一眼可见（两竖换三角太小，用户反馈过"按了没反应"）
            fill = QColor(SWITCH_ON)
            fill.setAlpha(38)                 # 淡淡一层底，不做成实心色块
            border = QColor(SWITCH_ON)
            glyph_color = QColor(SWITCH_ON)
        elif self._variant == "filled":
            base = qcolor("fill_primary")
            fill = mix(base, qcolor("fill_primary_hover"), lit)
            glyph_color = qcolor("on_primary")
        else:
            # 平时完全透明，只有悬停/按下才浮出底色；
            # hover_fill=False 的（底栏齿轮）连这一层也不画，永远只留字形
            if self._hover_fill:
                fill = mix(qcolor("surface_hover", 0), qcolor("surface_hover"),
                           max(lit, 0.0) if lit > 0.01 else 0.0)
            # ⚠️ 静止态直接用 ink（243，与卡片标题同亮）。图标是**细笔画**，经
            #    抗锯齿后峰值比同色文字低一大截，之前"往 ink 混 35%/55%"每档只差
            #    10-15%，肉眼看不出来（用户连说两轮"改了个寂寞"）。悬停反馈本来就
            #    靠背景药丸（hover_fill），不靠提亮。
            glyph_color = qcolor("ink")

        dim = 1.0 - self._enabled_t
        if dim > 0.0:
            transparent = QColor(0, 0, 0, 0)
            fill = mix(fill, transparent, dim)
            glyph_color = mix(glyph_color, qcolor("ink_disabled"), dim)
            if border is not None:
                border = mix(border, transparent, dim)

        if fill.alpha() > 0:
            painter.fillPath(path, fill)
        if border is not None and border.alpha() > 0:
            painter.setPen(QPen(border, 1.0))
            painter.drawPath(path)

        self._draw_glyph(painter, rect, glyph_color)

    def _draw_glyph(self, painter, rect, color) -> None:
        """画图标本体。默认就是"把字形居中"；子类可以换一种画法。

        抽成方法是为了 ``AlertButton`` —— 它要的是两色自绘图形，
        而字形这条路一个图标只有一个颜色。
        """
        painter.setPen(color)
        painter.setFont(self._glyph_font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._glyph)


class CaptionButton(IconButton):
    """标题栏三颗键（最小化 / 最大化还原 / 关闭）。

    和普通图标按钮的差别只有**形状**：矩形 46×30、圆角很小（6px，跟着系统那套
    "方角 + 轻微圆角"的悬停色块），而不是正方形的大圆角块。其余全部继承 ——
    悬停/按下的补间、透明静息态、`set_active` 都在 ``IconButton`` 里，这样三颗键
    的手感和界面其它图标按钮是同一条曲线。

    ⚠️ 静止时**不铺底色**（和 IconButton 一样），只有悬停/按下才浮出色块 ——
    这正是 Windows 标题栏的行为；关掉键不做成红色也是刻意的：界面规矩是
    "黑白灰 + 开关那一支蓝"，插一个系统红会破坏唯一的功能色语义。
    """

    def __init__(self, glyph: str, tooltip: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(glyph, tooltip, size=CAPTION_BTN_H, glyph_size=11,
                         hover_fill=True, parent=parent, width=CAPTION_BTN_W)

    def _radius(self) -> float:
        return 6.0


class AlertButton(IconButton):
    """「定位最近一次异常」按钮：**红色感叹号**。

    为什么自绘而不是用 Segoe 的字形（E7BA / E814…）：那些字形整枚图标跟着按钮的
    灰阶反馈走，给不了"固定是警示红"这个要求。

    造型：一个粗感叹号（圆头竖线 + 圆点）。用户先要过"圆角三角形内含红色感叹号"，
    后来改成"三角形不要了，只保留红色感叹号" —— 所以这里**没有**三角形，
    悬停时红色往白里提一点当反馈（底下还有一层圆角色块兜着）。
    """

    def __init__(self, tooltip: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__("", tooltip, size=30, glyph_size=15, parent=parent)

    def _draw_glyph(self, painter, rect, color) -> None:
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        lit = max(self._hover, self._press)
        # 悬停/按下时往白里提一点：纯固定红在悬停时毫无反应，手感会跟其它图标按钮脱节
        red = mix(QColor(qcolor("alert_red")), QColor("#FFFFFF"), 0.22 * lit)

        pen = QPen(red, 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(cx, cy - 6.4), QPointF(cx, cy + 1.0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(red)
        painter.drawEllipse(QPointF(cx, cy + 4.4), 1.5, 1.5)



# ------------------------------------------------------------------ 开关

class Switch(QCheckBox):
    """胶囊开关。开启时**蓝色轨道 + 白色圆点**，浅色和深色主题完全一致。

    开关是状态指示，用固定色比"跟着主题反白"更容易一眼读懂。
    关闭态的轨道仍跟主题走（浅灰 / 深灰），否则分不出开还是关。
    """

    TRACK_W = 40.0
    TRACK_H = 23.0
    GAP_PX = 10.0

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._t = 1.0 if self.isChecked() else 0.0
        # 文字在**左**、轨道在右（用户 2026-11-27 截图：「这里开关和文字位置
        # 换一下」）。默认 False = 老口径（轨道左、文字右），只有显式
        # ``set_text_first(True)`` 的实例才翻过来 —— 定制功能区的无文字开关
        # 与「串口开关」等都不受影响。
        self._text_first = False
        # 轨道是否贴**控件右缘**（见 set_track_right）。默认 False = 老口径：
        # 轨道紧跟在文字后面，控件多宽都跟它无关。
        self._track_right = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(ui_font(11.0))
        # 无障碍：自绘控件没有原生勾选框，读屏软件拿不到任何线索 —— 必须
        # 显式给出角色、名称与状态。名称随文字走；「定制功能」区里开关自己
        # 不带文字（名字在左侧 QLabel 上），由 set_accessible_label 补。
        self.setAccessibleName(text)
        self.toggled.connect(self._on_accessible_state)
        self._sync_accessible_state()
        self.toggled.connect(self._on_toggled)
        # 滑块位移是小位移，用 out_quint 起步更干脆、收尾更慢，看着"贴手"
        self._knob_anim = Tween(190, out_quint, self._on_value, parent=self)

    def set_accessible_label(self, name: str, description: str = "") -> None:
        """给"无文字开关"补上读屏名称/说明（它自己画不出文字时读屏是哑的）。"""
        self.setAccessibleName(name)
        if description:
            self.setAccessibleDescription(description)

    def _sync_accessible_state(self) -> None:
        self.setAccessibleDescription("已开启" if self.isChecked() else "已关闭")

    def _on_accessible_state(self, _checked: bool) -> None:
        self._sync_accessible_state()

    def set_text_first(self, enabled: bool = True) -> None:
        """文字挪到轨道**左边**（默认是轨道在左、文字在右）。

        只影响本实例：``sizeHint`` / ``paintEvent`` / ``hitButton`` 三处都按
        ``_text_first`` 现算几何，命中区始终跟着绘制走（别在这里另写一套判定，
        否则又会出现"点得到但看不见 / 看得见点不到"）。
        """
        enabled = bool(enabled)
        if enabled == self._text_first:
            return
        self._text_first = enabled
        self.updateGeometry()
        self.update()

    def set_track_right(self, enabled: bool = True) -> None:
        """让轨道贴住**控件右缘**（只对``_text_first`` 的实例有意义）。

        2026-11-29 第六轮续（用户图 2「让按钮对齐」）：
        设置面板「界面按钮」区的开关排在一张网格里，同一列的控件被拉成同宽，
        但轨道仍是 "文字宽 + GAP" 起算 —— 于是同列各行的轨道左缘
        实测 85 / 70 / 40 参差不齐（差 45px），看着就是"按钮没对齐"。

        开启后 ``_track_rect`` 令 ``track.right() == width()``：
        列宽一致 → 轨道位置一致 → 任何一行都对齐。
        ⚠️ 文字仍是左对齐、可用宽度 = ``width − TRACK_W − GAP``；
           列太窄时文字会被裁，所以调用方必须给足列宽（见 _ButtonGrid）。
        """
        enabled = bool(enabled)
        if enabled == self._track_right:
            return
        self._track_right = enabled
        self.updateGeometry()
        self.update()

    def _text_w(self) -> int:
        """文字区宽度（没有文字就是 0）。"""
        if not self.text():
            return 0
        return QFontMetrics(self.font()).horizontalAdvance(self.text())

    def _text_area(self, track: QRectF) -> tuple[float, float]:
        """贴右缘态下文字的 ``(起笔 x, 可用宽)`` —— 绘制与命中**共用这一处**。

        == 2026-11-29 第十一轮定案：**文字左端对齐** ==

        用户截图 #7 原话「这些字还是要左端对齐的，可以调整一下顺序，方便对齐」。
        上一轮（第十轮）为了让"文字右缘 → 轨道左缘"恒等于 ``GAP_PX``，把文字
        **右对齐**到轨道左缘 —— 代价是同列文字左缘随字数参差（实测 25/60/85/
        55/48），正是这一轮圈出来的病。

        ⛔⛔ 两轮口径**互斥**，别再翻：
            列宽固定（= 本列最宽文字 + GAP + 轨道宽）+ 轨道贴右缘
            ⇒ 「左缘齐」与「右缘间隙恒定」只能满足一个。
            用户最终口径是**左缘优先**，所以这里起笔恒为 0，间隙变成
            ``GAP_PX + (本列最宽文字 − 本项文字)``。
        实测 Δ（12.5pt、MiSans）：显示时间戳 75 / HEX 60 / 定时发送 60 /
        保留行数 60 / 波特率 45 / 编码 30 / DLC 27 —— 同一列里 Δ ≤ 33px，
        多数 ≤ 15px，比第十轮之前的 32~81px 好得多。
        ⛔ 别再靠调 ``GAP_PX`` 或 ``COLUMN_SLACK`` 去压这个 Δ：它只由
           "本列最宽 − 本项" 决定，与 GAP 无关（GAP 是最宽那一枚的间隙）。

        控件窄到连文字都放不下时（正常布局下不会，列宽就是按最宽那颗算的），
        可用宽收到「轨道左缘 − GAP」，由 ``_display_text`` 用省略号收尾 ——
        ⛔ 别硬画然后被 painter 裁掉半个字。
        """
        avail = max(0.0, track.left() - self.GAP_PX)
        if float(self._text_w()) <= avail:
            return 0.0, float(self._text_w())
        return 0.0, avail

    def _display_text(self, avail: float) -> str:
        """按可用宽度决定实际画什么文字（放不下就用省略号）。

        2026-11-29 第六轮续：``set_track_right`` 之后文字区宽 = 
        ``控件宽 − 轨道宽 − 间距``，不再等于文字自然宽。列宽给足时原样显示；
        窄了就省略 —— ⛔ 别让它硬画然后被 painter 裁掉半个字。
        """
        text = self.text()
        if not text:
            return text
        if avail >= self._text_w():
            return text
        metrics = QFontMetrics(self.font())
        return metrics.elidedText(text, Qt.TextElideMode.ElideRight,
                                 max(0, int(avail)))

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        width = int(self.TRACK_W)
        if self.text():
            width += int(self.GAP_PX) + self._text_w()
        return QSize(width, max(int(self.TRACK_H) + 6, metrics.height() + 2))

    minimumSizeHint = sizeHint

    def _track_rect(self) -> QRectF:
        """胶囊轨道在控件里的位置（与 paintEvent 的绘制几何保持一致）。"""
        if self._track_right:
            # 贴右缘：位置只由控件宽度决定 → 同列（同宽）的开关必然对齐。
            left = float(self.width()) - self.TRACK_W
            left = max(0.0, left)
        elif self._text_first:
            left = float(self._text_w() + self.GAP_PX)
        else:
            left = 0.0
        return QRectF(left, (self.height() - self.TRACK_H) / 2.0,
                      self.TRACK_W, self.TRACK_H)

    def hitButton(self, pos: QPoint) -> bool:
        """命中区按**圆角胶囊轨道**（及其右侧的开关文字）算，不是整个控件矩形。

        ⚠️ 两个历史坑叠在一起，这里必须同时避开：
        1) QCheckBox 默认命中区按**原生勾选框**（Fusion 的 14px 小方框）算，
           跟自绘的 40px 胶囊轨道对不上 —— 点轨道中段、右半边全是"没反应"
           （用户报"部分拨动开关无法点击或无法切换状态"）；
        2) 一度改成 ``rect().contains(pos)``（整个控件矩形）修上一条 —— 于是
           横向占满整行、纵向占满控件高度（含轨道上下的留白）的区域都能触发，
           "停在开关同一高度随便点一下也切换"（用户报的新问题）。
        正确做法就是**几何跟着绘制走**：轨道内用胶囊判定（四角按圆角切掉），
        轨道右侧的文字区矩形照常可点，其余留白一律不响应。
        """
        point = QPointF(pos)
        track = self._track_rect()
        if track.contains(point):
            # 胶囊：把四个角的圆外区域排除 —— 与 fillPath 画的形状一致
            radius = self.TRACK_H / 2.0
            cx = min(max(point.x(), track.left() + radius), track.right() - radius)
            cy = min(max(point.y(), track.top() + radius), track.bottom() - radius)
            return QLineF(point, QPointF(cx, cy)).length() <= radius
        if self.text():
            # 文字区矩形跟着 `_text_first` / `_track_right` 换边
            # ⛔ 必须与 paintEvent 同一套几何：贴右缘时文字区 = 左缘到轨道左缘；
            #    否则会出现"看得见（绘制按轨道右缘起算）点不到（命中区算在别处）"。
            # ⚠️ 2026-11-29 第十一轮：贴右缘态的文字**左对齐到列左缘**（见
            #    _text_area 的定案说明）。命中区跟着只盖那一段真实文字，别把
            #    右侧的空白也算热区 —— 否则"停在开关同一高度随便点一下也切换"
            #    的老毛病会从空白处回来。
            if self._text_first:
                _tl, _av = self._text_area(track)
                text_rect = QRectF(max(0.0, _tl - 4.0), 0.0,
                                   _av + 8.0, float(self.height()))
            else:
                text_rect = QRectF(track.right() + self.GAP_PX, 0.0,
                                   self.width() - track.right() - self.GAP_PX,
                                   float(self.height()))
            return text_rect.contains(point)
        return False

    def mousePressEvent(self, event) -> None:
        """按下即翻转，不等松开 —— **但只在命中区（自绘轨道）内才算**。

        以前跟着 QCheckBox 默认走「松开才切换」：用户从按下到松开通常
        100~200ms，再叠加 190ms 的滑块动画，手感就是"按下去半天没反应"
        （用户报"设置里的拨动开关按下有延迟，和别的开关不一样"—— 实测
        对照开关/定制开关/行标签三条路径全部只在松开瞬间翻转，探针
        devtools/_probe_toggle_timing.py）。改成**按下瞬间**就翻转：
        反馈提前到指尖落下的那一刻，所有 Switch 一致跟手。

        ⚠️⚠️ 这里必须自己过一遍 ``hitButton()``：覆写了 mousePressEvent 就
        **绕开了 QAbstractButton 原本的命中判定**，不加这一句的话控件矩形内
        任何位置按下都会翻转 —— 而开关控件比轨道宽得多（它横向占满整行的
        字段列，实测 381px vs 轨道 40px），于是"停在开关同一高度随便点一下
        就切换"（用户 2026-10-12 再次点名，就是这个原因：hitButton 写得再对
        也没人调它）。

        注意这里不能调 super()：QAbstractButton 的按下处理会把 release
        记成一次"点击"，松开时会再翻转一次（等于翻回去）。自己翻转完
        直接 accept，release 落下来时 down 状态没置位，不会再触发切换。
        """
        if (event.button() == Qt.MouseButton.LeftButton and self.isEnabled()
                and self.hitButton(event.position().toPoint())):
            self.setChecked(not self.isChecked())
            event.accept()
            return
        super().mousePressEvent(event)

    def _on_toggled(self, checked: bool) -> None:
        self._knob_anim.start(self._t, 1.0 if checked else 0.0)

    def _on_value(self, value) -> None:
        self._t = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        enabled = self.isEnabled()
        # 轨道位置统一走 _track_rect()：命中区、绘制、sizeHint 三处必须是
        # **同一份几何**，否则「看得见点不到」的老 bug 会以新形式回来。
        track = self._track_rect()
        radius = self.TRACK_H / 2.0
        path = QPainterPath()
        path.addRoundedRect(track, radius, radius)

        off = switch_off_color()
        on = QColor(SWITCH_ON) if enabled else qcolor("line_strong")
        painter.fillPath(path, mix(off, on, self._t))

        # 圆点恒为白色（用户指定），两套主题一致。
        # 浅色主题下白点压在浅灰轨道上会有点"陷进去"，所以补一圈极淡的描边
        # 给它一点边界，这是开关的常规处理。
        knob_r = radius - 2.5
        cx = track.left() + radius + (track.width() - self.TRACK_H) * self._t
        cy = track.center().y()
        knob = QRectF(cx - knob_r, cy - knob_r, knob_r * 2, knob_r * 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(SWITCH_KNOB) if enabled else qcolor("surface_2"))
        painter.drawEllipse(knob)
        if enabled:
            ring = QPen(QColor(15, 18, 22, 34))
            ring.setWidthF(1.0)
            painter.setPen(ring)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(knob.adjusted(0.5, 0.5, -0.5, -0.5))

        if self.text():
            painter.setPen(qcolor("ink") if enabled else qcolor("ink_disabled"))
            painter.setFont(self.font())
            if self._text_first:
                # 贴右缘时文字区 = 左缘 → 轨道左缘（与 hitButton 同一套几何）
                # ⚠️ 2026-11-29 第十一轮：`_track_right` 时文字**左对齐**，
                #    起笔恒为 0（见 _text_area 的定案说明）。命中区同步。
                if self._track_right:
                    _tl, _av = self._text_area(track)
                    text_rect = QRectF(_tl, 0.0, _av, float(self.height()))
                else:
                    text_rect = QRectF(0.0, 0.0,
                                       max(0.0, track.left() - self.GAP_PX),
                                       float(self.height()))
            else:
                text_rect = QRectF(track.right() + self.GAP_PX, 0.0,
                                   self.width() - track.right() - self.GAP_PX,
                                   float(self.height()))
            painter.drawText(text_rect,
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             self._display_text(text_rect.width()))


# ------------------------------------------------------------------ 滑杆

class GlassSlider(QSlider):
    """毛玻璃强度滑杆：轨道与滑块**完全自绘**。

    为什么不用 QSS 画：QSS 的滑杆子控件定位是隐式的 —— 真机（2x 缩放）实测
    groove 被默认定位缩进了 ~17px，而滑块的滑动范围仍从控件左缘起算，
    强度在两端时圆点整个悬在轨道外面（用户报"滑轨显示异常仍未解决"）。
    与其跟这套玄学规则纠缠，不如和 Switch 一样自己画：几何全部自己算，
    任何缩放下都不会错位。

    交互：点击轨道即跳到该值，按住拖动连续调；滚轮不改数值
    （与 ChevronSpinBox/ChevronComboBox 同一条铁律 —— 避免误操作）。
    """

    TRACK_H = 4.0
    KNOB_D = 15.0

    def __init__(self, orientation=Qt.Orientation.Horizontal,
                 parent: QWidget | None = None) -> None:
        super().__init__(orientation, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # -- 几何 ------------------------------------------------------------
    def _span(self) -> float:
        """滑块中心可移动的距离（轨道两端各留出半个滑块半径）。"""
        return max(1.0, self.width() - self.KNOB_D)

    def _knob_cx(self) -> float:
        rng = self.maximum() - self.minimum()
        frac = ((self.value() - self.minimum()) / rng) if rng > 0 else 0.0
        return self.KNOB_D / 2.0 + self._span() * frac

    def _value_at(self, x: float) -> int:
        frac = (x - self.KNOB_D / 2.0) / self._span()
        frac = 0.0 if frac < 0.0 else 1.0 if frac > 1.0 else frac
        rng = self.maximum() - self.minimum()
        return int(round(self.minimum() + rng * frac))

    # -- 绘制 ------------------------------------------------------------
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cy = self.height() / 2.0
        # 轨道（全宽、浅灰）与已填充段（左段、墨色）
        track = QRectF(0.0, cy - self.TRACK_H / 2.0, self.width(), self.TRACK_H)
        path = QPainterPath()
        path.addRoundedRect(track, self.TRACK_H / 2.0, self.TRACK_H / 2.0)
        painter.fillPath(path, qcolor("line_strong"))
        knob_cx = self._knob_cx()
        if knob_cx > self.KNOB_D / 2.0:
            filled = track.adjusted(0.0, 0.0, knob_cx - self.width(), 0.0)
            fill_path = QPainterPath()
            fill_path.addRoundedRect(filled, self.TRACK_H / 2.0, self.TRACK_H / 2.0)
            painter.fillPath(fill_path, qcolor("ink"))

        # 滑块：墨色圆（QSS 时代的同款配色），一圈底色描边把圆从轨道上托出来
        radius = self.KNOB_D / 2.0
        knob = QRectF(knob_cx - radius, cy - radius, self.KNOB_D, self.KNOB_D)
        if self.isEnabled():
            painter.setPen(QPen(qcolor("surface"), 2.0))
            painter.setBrush(qcolor("ink"))
        else:
            painter.setPen(QPen(qcolor("surface"), 2.0))
            painter.setBrush(qcolor("ink_disabled"))
        painter.drawEllipse(knob)

    # -- 交互 ------------------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._value_at(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.setValue(self._value_at(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def wheelEvent(self, event) -> None:
        event.ignore()      # 滚轮不许改数值（用户点名"避免误操作修改数值"）


# ------------------------------------------------------------------ 静态图标

class IconLabel(QLabel):
    """纯展示的图标（不响应点击）。字形与 ``IconButton`` 同源，所以两者摆在一起时
    大小和粗细是一致的 —— 用文字符号画图标是干不出这个效果的。"""

    def __init__(self, glyph: str, px: int = 14,
                 parent: QWidget | None = None) -> None:
        super().__init__(glyph, parent)
        self.setFont(icon_font(px))
        self.setObjectName("iconLabel")


# ------------------------------------------------------------------ 标签 + 控件

class LabeledField(QWidget):
    """把「标签 + 控件」绑成一行。

    存在的理由只有一个：让「编码」「历史」这类**带标签的下拉框**能作为一个整体
    参与显隐。只藏下拉框会剩一个孤零零的标签挂在选项行里，比不藏还难看；
    逐个 setVisible 又会让调用方（设置面板、主窗口）都要记住谁跟着谁。
    绑成一个控件之后，显隐逻辑和那些开关完全一样。
    """

    def __init__(self, text: str, field: QWidget, spacing: int = 10,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.field = field
        self._text = text
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(spacing)
        self.label = QLabel(text)
        self.label.setFont(ui_font(10.5))
        row.addWidget(self.label)
        row.addWidget(field)

    def label_text(self) -> str:
        """控件上显示的名字。设置面板给的显示名要和它一致。"""
        return self._text


# ------------------------------------------------------------------ 搜索框

class SearchEdit(QLineEdit):
    """接收区搜索框：回车 = 下一个，Shift+回车 = 上一个。

    这两件事必须在 ``keyPressEvent`` 里拦，不能靠 ``returnPressed`` ——
    后者对 Shift+回车 一样会发，根本区分不出方向。

    Esc 不在这里管：它由主窗口那条窗口级快捷键统一处理。
    ``QShortcut`` 是在按键送到焦点控件**之前**被匹配掉的，写在这里收不到。
    """

    next_requested = Signal()
    prev_requested = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            (self.prev_requested if shift else self.next_requested).emit()
            return
        super().keyPressEvent(event)


# ------------------------------------------------------------------ 下拉框箭头

#: chevron **墨迹**左缘距控件右缘的距离（逻辑像素）。
#:
#: 下拉框（ARROW_W=20、GLYPH_PX=11）与数字框（ARROW_W=22、GLYPH_PX=9）参数不同，
#: 但实测**渲染出来的墨迹列区间完全一致**：逻辑 ``[w-14, w-6]``。
#: （dpr=2 抓图，两类各 7 个样本，见 2026-11-29 第三版量测。）
#:
#: ⛔ 这个数不能从 ARROW_W 推 —— ``_draw_chevron`` 的 rect 各是
#:    ``QRectF(w-ARROW_W, …, ARROW_W, …)``，字形在里面 AlignCenter，
#:    墨迹宽度由 icon 字体的 ``GLYPH_PX`` 决定，两者一变这个常数就得重新量。
CHEVRON_INK_INSET = 14


def _draw_chevron(painter: QPainter, rect: QRectF, glyph: str, px: int,
                  color: QColor) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setPen(color)
    painter.setFont(icon_font(px))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, glyph)
    painter.restore()


class _PopupItemDelegate(QStyledItemDelegate):
    """弹层条目的绘制：圆角内嵌色块 + 内缩文字。

    **为什么要自己画**（2026-10-15 用户截图点名"这种难看的 UI"）：
    QComboBox 弹层里 ``QComboBox QAbstractItemView::item`` 那套 QSS 规则在
    Fusion 上是**失效**的 —— 逐项试过 9 个开关（resizeMode / sizeAdjustPolicy /
    uniformItemSizes / 视图级样式表…）都不动，去掉 ``selection-background-color``
    也没用：选中态始终由样式引擎画成"顶到两边、方角、比行还高"的矩形，
    正是截图里那条丑东西。所以条目绘制改由这里接管：色块自己画成圆角 + 内缩，
    和界面其它圆角元素同一套语言（半径、内边距都取自 ui_theme 的 token）。
    """

    # 条目左右内边距：文字与色块左缘的距离（和卡片内边距一脉相承）
    PAD_X = 10
    # 色块相对条目四周的内缩：留出这一圈，色块才是"嵌在列表里"而不是"铺满一行"
    CHIP_INSET_X = 4
    CHIP_INSET_Y = 3
    CHIP_RADIUS = 8
    # 行高（逻辑像素）。比原先 QSS 撑出来的 30 略收一点，列表更紧凑。
    ROW_H = 28

    # 条目右侧的删除叉（只在 ``set_item_delete_enabled(True)`` 的下拉上启用，
    # 例如「车号」：用户 2026-10-22 要"车号展开后车号数字后面一个删除按钮(X)"）。
    # 宽度要同时用于**绘制**和**命中判定**（见 ChevronComboBox.eventFilter），
    # 两边必须用同一个常量，否则点得中看不见 / 看得见点不中。
    DELETE_W = 30
    DELETE_PX = 12

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.delete_enabled = False

    def sizeHint(self, option, index) -> QSize:      # noqa: N802 (Qt 命名)
        height = max(self.ROW_H, option.fontMetrics.height() + 12)
        return QSize(0, height)

    def paint(self, painter: QPainter, option, index) -> None:
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected or hovered:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            # 选中比悬停重一点：两者会同时为真（鼠标就在选中项上），取更亮的那个
            painter.setBrush(qcolor("sel", 30 if selected else 18))
            box = option.rect.adjusted(self.CHIP_INSET_X, self.CHIP_INSET_Y,
                                       -self.CHIP_INSET_X, -self.CHIP_INSET_Y)
            painter.drawRoundedRect(QRectF(box), self.CHIP_RADIUS, self.CHIP_RADIUS)
            painter.restore()

        raw = str(index.data() or "")
        painter.save()
        painter.setPen(qcolor("ink"))
        painter.setFont(option.font)
        # ⛔⛔ 2026-12-01 第十三轮：右内缩不能再按整个 `DELETE_W(30)` 算。
        #    × 的实际绘制区是 `DELETE_W - 8 = 22` 宽、从 `rect.right()-26` 起
        #    （见 `_paint_delete`），所以文字只要停在 `rect.right()-30` 之前就
        #    不会压到它。原来按 10+30=40 缩，白吃掉 10px 文字宽度 —— 车号框
        #    86px 时文字区只剩 22px，连「E74」(27) 都放不下，弹层就永远没法
        #    与控件同宽（这是「弹层比框大一圈」的第二半账）。
        #    改成 `PAD_X + (DELETE_W - 8)` = 32 之后文字区多出 8px，
        #    弹层可以收到与控件同宽而条目仍完整。非删除下拉 else 分支不变。
        right_pad = self.PAD_X + (self.DELETE_W - 8 if self.delete_enabled else 0)
        text_rect = option.rect.adjusted(self.PAD_X, 0, -right_pad, 0)
        # 超长条目（蓝牙设备那串 "MAC — 名字 — 信号 — 负载"）在屏幕宽度封顶后
        # 必须省略，否则文字会被视口硬裁成半个字。
        text = option.fontMetrics.elidedText(raw,
                                             Qt.TextElideMode.ElideRight,
                                             max(0, text_rect.width()))
        painter.drawText(text_rect,
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         text)
        painter.restore()

        if self.delete_enabled and self._deletable(index):
            self._paint_delete(painter, option)

    @staticmethod
    def _deletable(index) -> bool:
        """这一条能不能删：条目 data 非空才算（「（未选择）」data 是空串）。

        ⛔ 不能"开着 delete 就每条都画 ×"：占位行不是档案，点上去只会得到一个
        什么都不做的确认框（第一版实测就是这样，看着像坏了）。
        """
        return bool(index.data(Qt.ItemDataRole.UserRole))

    def _paint_delete(self, painter: QPainter, option) -> None:
        """画条目右端的「×」：悬停条目上更亮一档，暗示"这里能点"。"""
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = QRectF(option.rect.right() - self.DELETE_W + 4,
                      option.rect.top(), self.DELETE_W - 8, option.rect.height())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setPen(qcolor("ink_2" if hovered else "ink_3"))
        painter.setFont(icon_font(self.DELETE_PX))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, GLYPH_CLOSE)
        painter.restore()


# 弹层离屏幕边缘至少留这么多（逻辑像素）：弹层是独立顶层窗口，贴在窗口右侧的
# 下拉（蓝牙设备那一栏）按最宽条目算出来的宽度会顶出屏幕右缘。
_POPUP_SCREEN_MARGIN = 12

# 弹层**最多显示几行**，多出来的靠视图自己的滚动条滚（用户 2026-11-21 点名
# "这个太长太宽了"：历史采样间隔 30 档，弹层撑到 864px 高、直接跑出屏幕下缘）。
# 高度最终仍由 _cap_popup_height 按"行高 × 行数"封顶（容器几何归我们管）。
# ⚠️ 但**光改容器几何不够**：super().showPopup() 里 Qt 会先按"全部条目"摆一版
#    弹层并立刻画出来（放不下还会翻到控件上方），那一帧在我们改几何之前就上了
#    屏幕。所以 showPopup 里还要把本值喂给 setMaxVisibleItems，让 Qt 自己算出来
#    的也是 8 行 —— 详见 ChevronComboBox.showPopup 里的实测记录
#    （devtools/_probe_rx_lines_maxvis.py：8 行 → Qt 自己给出 176x286@646，
#     与我们的目标 651 只差 5px；不设的话它按 12 行给出 176x354 并翻到 y=260）。
_POPUP_MAX_ROWS = 8

# 弹层竖向除"行"以外的一圈常量高度：QSS 的 padding 6+6 + 边框 1+1 + 容器布局 5+5。
# 实测来源：30 行样式下容器高 864 = 30×28 + 24。改 QSS 的 padding/边框要同步改这里。
_POPUP_CHROME_H = 24

# 弹层**不做任何动画**（用户 2026-12-01 第十六轮：
# 「为什么下拉车号的动画有多余的残影，我不是让你做成和别的下拉动画一样的吗」）。
#
# ⛔⛔ 弹层从第一次上屏起就是**终态矩形**：位置、尺寸、滚动位置、内容、模糊，
#    全程一个像素都不动，也没有任何淡入/模糊/位移。它和普通 Qt 下拉完全一样 ——
#    「点开 → 立刻就在那儿」。
# ⛔ 不许再往弹层上挂任何 QGraphicsEffect / opacity / geometry 补间。上一轮
#    （od194）给弹层加了 `QGraphicsBlurEffect` 的 16→0 淡出，本意是"只糊不挪"，
#    真机被用户判成「多余的残影」—— 弹层是**菜单**，不是转场，菜单不该有动画。
#    高斯模糊只属于"车辆数据区"那条转场（ui_settings._VehRegionBlur），别混用。
#
# 历史包袱（别复活）：
#   · 25% 高的小条长到满高（150ms 高度补间）——第 14 次报障「从右下角往左上角
#     移动」就是它（叠加 `QWidget.setGeometry()` 在隐藏态不同步平台窗口）。
#   · od194 的模糊淡出 —— 第 16 次报障「多余的残影」。




class ChevronComboBox(QComboBox):
    """下拉框。箭头用系统图标字体自绘的 chevron，不用 QSS 的三角。

    原因见 ui_theme 里 ``QComboBox::down-arrow`` 的注释：QSS 靠"零尺寸 + 彩色边框"
    拼三角，Fusion 下常被挤成一个小方块，看着毛糙。自绘 chevron 与界面其它图标同源，
    主题跟随、高 DPI 下也锐利。原生箭头已在 QSS 里关掉，这里只补画一个。

    弹层条目由 :class:`_PopupItemDelegate` 接管绘制（QSS 的 ``::item`` 在 Fusion
    上失效，见那边的说明）。

    ⛔ **曾经有过"框内两行显示"**（2026-11-26，给串口框用），2026-11-29 用户
       「算了，这个串口显示还是改成一行吧」→ 整套移除。串口框现在同所有下拉
       框一样是**单行 + 省略号**，完整名字展开弹层看。
    """

    ARROW_W = 20
    GLYPH_PX = 11
    # 条目右端的「×」被点击：(条目文字)。只在 set_item_delete_enabled(True) 时发。
    delete_requested = Signal(str)
    # 可编辑时内部那层 QLineEdit 的目标 x。Qt 的 QSS 不支持负 margin，样式表
    # 挪不动它，只能像 ChevronSpinBox 那样在事件过滤器里摆。
    # 目标是让**墨迹左边缘**和不可编辑的下拉框（由 QSS padding-left(8px)+边框
    # 直接画、落在 9px）齐平。可编辑的文字在 QLineEdit 行盒里另带约 2px 的
    # 内部左移，实测 edit.x=7 时墨迹正好落在 9px（2026-10-12 首次逐像素标定
    # 为 11↔13；2026-11-28 全局左内边距 12→8，同步减 4）。
    # ⚠️ 改字号/字体/左内边距后要重新量（探针 devtools/_probe_ink_all.py）。
    EDIT_TARGET_X = 7

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._placing_edit = False
        # 弹层**没有动画**（见模块常量注释），所以这里不留任何补间/effect 字段。
        # 条目绘制的 delegate **惰性**创建（见 _ensure_popup_delegate）：
        # 在 __init__ 里碰 self.view() 会提前把弹层容器窗口建出来，凭空多出
        # 一堆隐藏顶层窗口 —— 实测会改变窗口管理器对主窗口的行为（全屏往返后
        # 位置被夹到 (0,0)），所以第一次弹出时才装。
        self._item_delegate: _PopupItemDelegate | None = None
        self._item_delete = False
        self._popup_target = None
        # 弹层的**世代号**：每次 showPopup / hidePopup 自增一次；延时回调带着
        # 自己那一代的号回来，对不上就直接退出 —— 否则"开→关→再开"时上一轮
        # 排的收尾校正会打进新一轮，把新弹层按旧目标几何摆一遍。
        # ⛔ 只用于"事后校正几何"，不驱动任何补间（弹层零位移，见模块常量注释）。
        self._popup_seq = 0
        # 非编辑态的文字垂直自适应（见 _fit_text_vertical）：
        # _fit_shift = 当前实例 padding 造成的文字位移（正 = 下移，0 = 全局基准）；
        # _fit_key = 已经量过并稳定的"字体+文字+尺寸+dpr"组合，避免重复抓图。
        self._fit_shift = 0
        self._fit_key = None
        self._fit_retried = False
        # 水平居中（用户 2026-11-25 只要配置卡那 7 个框）：不碰全局 QSS，
        # 由 setCenterText() 对本实例单独开，见 _fit_text_vertical / setEditable。
        self._center_text = False
        self.currentTextChanged.connect(lambda _text: self._place_edit())
        edit = self.lineEdit()
        if edit is not None:
            edit.installEventFilter(self)

    def setEditable(self, editable: bool) -> None:
        """⚠️ 过滤器必须挂在**这里**再补一次。

        ``lineEdit()`` 在构造时还不存在 —— 调用方是构造完才 ``setEditable(True)``
        的，所以 __init__ 里那次 install 拿不到编辑框，后续 Move/Resize 全都收
        不到，_place_edit 永远不会跑（实测：x 一直停在 13）。
        另外把编辑框的 textChanged 也接上：换端口这类"文字变了但控件没动"的
        情况不会有 Move/Resize，不接就永远摆不上（串口选择框踩过）。
        """
        super().setEditable(editable)
        edit = self.lineEdit()
        if editable and edit is not None:
            edit.installEventFilter(self)
            edit.textChanged.connect(lambda _text: self._place_edit())
            self._place_edit()

    def setCenterText(self, enabled: bool = True) -> None:
        """只把**本实例**的框内文字水平居中，不影响其它下拉框。

        ⛔⛔ 2026-11-29 第五轮（用户四张截图：「怎么有的地方没有改到」）：
            **可编辑框（车号 / 波特率 / 保留行数）也居中**，与不可编辑框用
            同一条准绳。上一轮"所有可打字框都不居中"的拍板已被用户推翻 ——
            理由很直接：那几只左对齐的框和上下排居中的框并排，看着就是没改到。
            代价（用户已知并接受）：打字时字符从光标两侧长，整行文字会随字数
            左右移动；删空时框里只剩右边一个 chevron。
            ⚠️ 文字**装不下**时仍退回左对齐（见 _place_editable）：那种情况下
               居中会把首尾同时裁掉，连端口名开头都看不见。

        不可编辑框的文字由 QStyleSheetStyle 画，Qt 6.12 + Fusion 下
        ``text-align`` 实测**完全不起作用**（只有 ``padding-left`` 能挪文字），
        所以按字宽算一条左 padding 居中，上下 padding 仍由
        _fit_text_vertical 按实测墨迹标定，绝不改动。
        可编辑框走另一条路（文字在内部 QLineEdit 里，吃原生 setAlignment）——
        见 _place_editable，两条路径都由 _place_edit 分派。
        """
        self._center_text = bool(enabled)
        self._fit_key = None
        self._place_edit()

    def _place_edit(self) -> None:
        """把文字摆到位 —— 编辑态摆内层编辑框，非编辑态调实例 padding。

        编辑态：x 按居中/左对齐分派（见 _place_editable），y 按**实测墨迹**
        垂直居中（见 _edit_ink_offset）；事件过滤器里每次 Move/Resize 纠一次，
        样式摆回去就再纠回来。
        非编辑态：文字由 QStyleSheetStyle 画，挪不动它 —— 改为**改本控件的
        padding**把内容区整体推到位（见 _fit_text_vertical）。
        ⚠️ 防重入同 ChevronSpinBox：量墨迹的 grab() 会激活布局、再触发本函数。
        """
        if self._placing_edit or self.height() <= 0:
            return
        self._placing_edit = True
        try:
            if self.isEditable():
                self._place_editable()
            else:
                self._fit_text_vertical()
        finally:
            self._placing_edit = False

    def _place_editable(self) -> None:
        """可编辑框：摆内层编辑框的**位置与宽度**，再让它自己居中文字。

        用户 2026-11-29 第五轮（四张截图「怎么有的地方没有改到」）拍板：
        **可编辑框也居中**，与不可编辑框同一条准绳（墨迹到左内缘 == 到 chevron
        墨迹）。上一轮"可打字框一律左对齐"的口径已作废。

        ⛔ 水平居中的做法是"把编辑框撑满内容区，让 AlignHCenter 在**整个内容区**
        里居中"，不是"算一个左偏移去挪编辑框"——后者每次 resize 都要重算、还得
        跟着字宽抖动。撑满之后：

            编辑框范围 = [EDIT_TARGET_X, w - ARROW_W)
            其中心      = (EDIT_TARGET_X + w - ARROW_W) / 2 = (w - 13) / 2

        而不可编辑框的准绳是 ``(1 + w - CHEVRON_INK_INSET) / 2``，代入
        ``CHEVRON_INK_INSET = 14``、``EDIT_TARGET_X = 7``、``ARROW_W = 20``：
        ``(w-13)/2`` **恒等于** ``(1 + w - 14)/2``。两条路径天生对齐 —— 改
        ARROW_W / EDIT_TARGET_X / CHEVRON_INK_INSET 任一个都要重新验这个等式，
        否则可编辑框会比旁边不可编辑的框偏几像素（这正是用户截图指的东西）。

        ⚠️ 竖直仍按**实测墨迹**居中（_edit_ink_offset），与居中无关，别动。
        """
        edit = self.lineEdit()
        if edit is None:
            return
        x = self.EDIT_TARGET_X
        y = edit.y()
        offset = _edit_ink_offset(edit)
        if offset is not None:
            y = round(self.height() / 2.0 - offset)
            y = max(0, min(self.height() - edit.height(), y))
        # 编辑框宽度：不居中时只让出箭头区、贴左；居中时**撑满**内容区，
        # 让 AlignHCenter 在整个内容区里均分（见 docstring 的恒等式）。
        if self._center_text:
            want_w = max(0, self.width() - self.ARROW_W - x)
            align = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
        else:
            want_w = edit.width()
            align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if edit.alignment() != align:
            edit.setAlignment(align)
        # ⛔ textMargins 必须是对称的 0/0：撑满 + AlignHCenter 之后，任何一侧
        #    的非零边距都会把居中域推歪（上一版为"半个箭头宽偏移"写过
        #    ``(shift, 0, -shift, 0)`` 那种补丁，必须清掉）。
        if edit.textMargins() != QMargins(0, 0, 0, 0):
            edit.setTextMargins(0, 0, 0, 0)
        # 文字装不下时**退回左对齐**：居中会把首尾同时裁掉（端口名 "COM7 — …"
        # 开头就被吃掉了），那时宁可左边起排，至少还能看到开头。
        if self._center_text:
            need = edit.fontMetrics().horizontalAdvance(edit.text())
            if need > want_w - 4:
                want_w = edit.width()
                align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                if edit.alignment() != align:
                    edit.setAlignment(align)
                # ⛔ 退回左对齐还不够：QLineEdit 会**把光标位置滚进视野**。
                #    setCurrentIndex / 程序设置文字之后光标停在末尾，于是这个
                #    200px 宽、内容 279px 的框从**尾部**开始显示 —— 截图里
                #    "COM7 — USB-SERIAL CH340 (COM7)" 显示成 "ERIAL CH340 (COM7)"，
                #    端口名 COM7 整个看不见，还没有省略号。
                #    只在**没有焦点**时把光标归零：那是"已选好的静态值"，从头
                #    显示才符合预期；用户真在打字时绝不能动光标（归零会让后续
                #    输入插到开头，直接毁掉输入体验）。
                if not edit.hasFocus():
                    edit.setCursorPosition(0)
        if edit.width() != want_w:
            edit.resize(want_w, edit.height())
        if edit.x() != x or edit.y() != y:
            edit.move(x, y)

    def _fit_text_vertical(self) -> None:
        """非编辑态：按**实测墨迹**给本控件算一条竖直居中的 padding。

        不可编辑下拉框的文字由 QStyleSheetStyle 画在内容区正中 —— 行盒居中
        不等于字形居中（下伸部空着，字看着偏下；x 高度的词如 "none" 偏得更多），
        而且偏多少**逐条文字不同**，全局 QSS 给不出一个对所有人都对的值。
        所以量一条、改一条：padding 上下各挪半格（和=12 不变、框高不变），
        把内容区整体推到墨迹居中为止。

        ⚠️ 必须把**当前 padding 已经造成的位移**（_fit_shift）从测量里扣掉再算
        目标，否则下一次进来会把自己刚矫正过的结果当成"本来就居中"再改回去，
        每轮 resize 来回抖（踩过）。
        """
        text = self.currentText()
        dpr = self.devicePixelRatioF() or 1.0
        key = (self.font().key(), text, self.width(), self.height(),
               round(dpr, 2), self._center_text)
        if key == self._fit_key:
            return                    # 这个组合量过且已稳定，别再抓图
        offset = _combo_label_ink_offset(self)
        if offset is None:
            # ⛔ 首秀/重排瞬间 combo.grab() 可能抓到还没绘制出来的空图（show 比首帧
            #    paint 早），量不到墨迹就退回默认偏移 —— 文字长期偏（自测里偶发的
            #    "上留白 12 / 下留白 7"）。首帧画完后再补量一次即可，且只补一次，
            #    避免连续空白时无限重试。
            if not self._fit_retried:
                self._fit_retried = True
                QTimer.singleShot(0, self._place_edit)
            return
        self._fit_retried = False
        base_delta = (offset - self.height() / 2.0) - self._fit_shift
        shift = int(round(-base_delta))        # 目标位移（正 = 下移）
        shift = max(-4, min(4, shift))
        self._fit_key = key
        # ⚠️ 竖直位移为 0 时原实现直接返回、不写实例 stylesheet；但水平居中
        #   要靠那条 padding 才能落地（尤其 setCenterText 时 shift 往往正好是 0）。
        #   所以居中标记打开时必须继续往下走，把算好的左 padding 写进去。
        if shift == self._fit_shift and not self._center_text:
            return
        self._fit_shift = shift
        # 基准（全局 QSS）是上下 6/6；位移 s 要把上下各挪 s：上 6+s、下 6-s
        top = 6 + shift
        bottom = 6 - shift
        # 水平：默认左对齐（padding-left 8）；setCenterText(True) 的实例把
        # 墨迹中心摆到**整个框**的中线（见 _centered_left）。
        # ⛔ 这里的 8/8 必须与 ui_theme 的 ``QComboBox, QSpinBox { padding }``
        #    和 EDIT_TARGET_X 三处同步（2026-11-28 收 chrome：12/10 → 8/8）。
        # ⚠️ 居中态右 padding 收到 **0**（用户 2026-11-29「字符距离两侧的距离
        #    都要相等」）：右侧那 8px 会把内容区再压窄，窄框（赛季 82px）就
        #    装不下"2026"了；视觉上的右侧留白由箭头区（20px）自己提供。
        left, right = 8, 8
        if self._center_text:
            right = 0
            left = self._centered_left(text)
        self.setStyleSheet(
            f"QComboBox {{ padding: {top}px {right}px {bottom}px {left}px; }}")

    def _centered_left(self, text: str) -> int:
        """算出"字符墨迹到**左内缘**与到**箭头墨迹**等距"所需的 ``padding-left``。

        ⛔⛔ 这是**第三版**口径（用户 2026-11-29，原话）：
            「我的意思是**字符中央距离左边框和箭头的距离相等**」。

        口径演进（三版，别搞混）：
          ① `(width - ARROW_W)/2` —— 内容区中线，文字整体偏左 ARROW_W/2；
          ② `width / 2`           —— 整框中线，没算箭头那块也是"视觉面积"；
          ③ 本函数               —— 墨迹到左内缘 == 到 chevron 墨迹。
        用户认可的最终形态是 ③：箭头在视觉上占了一块，所以文字的有效居中止于
        **箭头墨迹左缘**，不是框的右缘。目标墨迹中心 = ``(左内缘 + 箭头墨迹左缘)/2``。
        以 142 宽的「开屏动画」为例：``(1 + 128) / 2 = 64.5``，比 ② 的 71 再左移 6.5。

        实测映射（dpr=2 抓图，11 个下拉框全对得上）：``墨迹中心 = 1 + left +
        字号行盒的中心``，那个 1 是左 1px 描边；行盒与墨迹之间那点 side bearing
        差值由 _ink_bias 补掉。

        ⛔ 两条硬上限，越界就退回"内容区居中"（宁可略偏也不截字）：
          · 内容区宽 = ``width - left - ARROW_W - 2``（2 = 左右描边），必须
            装得下 text_w，否则 QStyleSheetStyle 会把文字省略成"20…"；
          · 墨迹右端不能钻进 chevron（墨迹起点 ``width - CHEVRON_INK_INSET``，
            留 2px）。
        实测窄框（赛季 82 / SOC 来源 80）刚好落在上限上，仍能等距。
        """
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(text)
        # 两个端点：左 = 1px 描边内缘；右 = 箭头墨迹左缘（chevron 在 [w-14, w-6]）。
        # 目标墨迹中心取这两者的中点。142 宽 → (1 + 128) / 2 = 64.5。
        ink_left_edge = 1.0
        ink_right_edge = self.width() - CHEVRON_INK_INSET
        target = (ink_left_edge + ink_right_edge) / 2.0
        ideal = int(round(target - 1 - text_w / 2 - _ink_bias(fm, text)))
        limit = self.width() - text_w - self.ARROW_W - 4
        return max(2, min(ideal, limit))

    def resizeEvent(self, event) -> None:
        # 宿主先 resize，编辑框的坐标才是最终值 —— 这里再摆一次（缓存后很便宜）
        super().resizeEvent(event)
        self._place_edit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._place_edit()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.lineEdit() and self.isEditable() \
                and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._place_edit()
        # 弹层条目的「×」：按下就吞掉这次点击（不改选中、不留弹层），
        # 交给调用方去弹二次确认。命中区域必须和委托绘制用同一个宽度。
        if self._item_delete and event.type() == QEvent.Type.MouseButtonPress:
            view = self.view()
            if view is not None and obj is view.viewport():
                pos = event.position().toPoint()
                index = view.indexAt(pos)
                if index.isValid() and _PopupItemDelegate._deletable(index):
                    rect = view.visualRect(index)
                    # ⛔⛔ 2026-12-01 第十三轮：命中左界必须跟**绘制矩形**对齐，
                    #    不能按整个 `DELETE_W(30)` 算。
                    #    绘制矩形是 `(right-DELETE_W+4, top, DELETE_W-8, h)`
                    #    ⇒ × 真正占据的是 `[right-26, right-4]`。
                    #    原来门限取 `right-DELETE_W+1` = `right-29`，比绘制
                    #    左界还靠左 3px；`right_pad` 收到 32 之后文字右缘到了
                    #    `right-32`，于是「文字末端」到「删除热区」只剩 3px
                    #    （R36d 实测 64 vs 67），鼠标稍偏就误删一整台车。
                    #    门限改成 `right-22+2` = `right-20`：与绘制左界差 6px
                    #    的容差，文字末端到热区恢复 12px 缓冲；× 的墨迹
                    #    (right-19.5 ~ right-11.5) 完整落在区内，点得中。
                    if pos.x() >= rect.right() - (_PopupItemDelegate.DELETE_W - 8) + 2:
                        # ⛔ 取 UserRole（= 档案名），不是显示文本：
                        #    车号下拉显示的是"E74"，档案名是"E74-2026"。
                        text = str(index.data(Qt.ItemDataRole.UserRole) or "")
                        self.hidePopup()
                        self.delete_requested.emit(text)
                        return True
        return super().eventFilter(obj, event)

    def _cancel_vehicle_transition(self) -> None:
        """开下拉 = **立刻收掉**车号转场（收掉时会把待落数据补上）。

        ⛔⛔⛔ 第 17 次报障②「这个下拉动画这么还是有残留啊，请清除残留重构，
           和别的下拉动画做成一样的」的**根因**就是少了这一步。

        真机取证（devtools/_probe_r54_real_flow.py，按用户真实操作顺序复现）：
          车号转场要跑满 1 秒，而用户选完一辆车**马上又点开车号框**是常见动作。
          此刻弹层是浮在**正在模糊的车号数据区**上的 —— 那块糊字就贴在弹层
          下边缘外面，看起来完全是"弹层自己留了一圈糊边/残影"。
          逐像素比「同一次弹层 + 背景不模糊」的基准：模糊一停差集立刻归零，
          模糊期间只有窗口圆角那 1 个设备像素在变（80/51504 px）。
          ⇒ 弹层本身一个像素都没画错，是**它背后的转场还开着**。

        ⚠️ 为什么可以直接收：`_veh_stop()` 里会先 `_veh_flush_pending()` 把等到
          峰值才落的数据补 apply 掉（第 24 次报障②：数据换在模糊峰值那一档），
          再拆 effect 刷屏 —— 收掉 = 直接显示**新数据**的终态，不会少任何数据。
          ⛔ 这条依赖别断：如果哪天 `_veh_stop()` 不再补落 pending，
             这里收掉转场就会让"用户点开下拉、选车没生效"。
        ⚠️ 只在**真有转场在跑**时才调：`_veh_stop()` 会同步刷两层，没必要白花几毫秒。
        """
        w = self.window()
        for _ in range(6):
            if w is None:
                return
            # ⛔ 判据是 **overlay 或 pending 任一非空**：只判 overlay 会漏掉
            #   "刚 `_veh_start`、effect 还没挂上"那一小段窗口期（pending 已经在等）。
            if (getattr(w, "_veh_overlay", None) is not None
                    or getattr(w, "_veh_pending", None) is not None):
                stop = getattr(w, "_veh_stop", None)
                if callable(stop):
                    try:
                        stop()
                    except RuntimeError:
                        pass
                return
            w = w.parentWidget()

    def showPopup(self) -> None:
        # ⛔ 打开任何下拉之前，先把还在跑的车号转场收掉（见方法注释）。
        self._cancel_vehicle_transition()
        # 新一轮展开：世代号 +1 作废上一轮在途的收尾校正。
        # ⚠️ 必须在**最开头**做：后面任何一步都可能排 singleShot。
        self._popup_seq += 1
        # 弹出列表默认是一个**不透明的矩形顶层窗口**——QSS 给视图画的圆角会被
        # 窗口直角边缘整个裁掉，看起来就是一块直角板（用户点名"缺少圆角"）。
        # 把容器窗口改成无边框 + 半透明，视图自己画的圆角才圆得起来；
        # 视图四周的空隙由 QSS 的 margin 留出（半透明处透出桌面/底色）。
        # ⛔ 这组 flags/attribute 只在**首次**设置：``setWindowFlags`` 对已经
        #    创建了原生句柄的窗口是「销毁重建」，高频点击（开→关→再开）时
        #    每一轮 showPopup 都重建一次，DWM 可能拍到旧窗口销毁前的最后一帧
        #    —— Qt 默认把弹层摆成"当前项对齐控件"（压在控件框上边），那一帧
        #    就是用户报的「框的上边有残影闪烁」（2026-11-03 点名，数据位）。
        #    设过一遍之后窗口类型不再变化，重复进入只走几何路径。
        container = self.view().window()
        if not getattr(self, "_popup_flags_done", False):
            container.setWindowFlags(Qt.WindowType.Popup
                                     | Qt.WindowType.FramelessWindowHint
                                     | Qt.WindowType.NoDropShadowWindowHint)
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self._popup_flags_done = True
        # ⛔ 延迟到下一拍：editable 下拉（车号）首次 winId() 要建原生 HWND，
        #    同步调用会阻塞 364ms，让"动画"看起来和别的下拉完全不同。
        self._round_popup_window(container, defer=True)
        self._ensure_popup_delegate()
        self._fit_popup_width()
        # ⛔ **必须先告诉 Qt 最多显示几行**：`_cap_popup_height` 只改容器几何，
        #    拦不住 Qt 自己算的那一版 —— super().showPopup() 内部会按**全部条目**
        #    摆一次弹层并立刻画出来。实测（devtools/_probe_rx_lines_paint2.py）：
        #    "保留行数"12 条 → Qt 摆成 176x354（12 行），而控件在 y=613、下方只剩
        #    300px，Qt 判定放不下就**翻到控件上方 y=260** —— 于是用户点开时先看到
        #    一个 12 行的大列表在控件上方闪一下，150ms 后才跳到正确位置的 8 行框
        #    （用户 2026-11-27「保留行数的下拉动画有问题」就是这个）。
        #    设了 maxVisibleItems 之后 Qt 自己算出来就是 8 行（176x286@646，与
        #    我们的目标 651 只差 5px），首帧即正确，不再有那次大跳。
        # ⚠️ 这里只影响"超过 8 条"的下拉；条目不足 8 条时 Qt 本来就不会截。
        self.setMaxVisibleItems(_POPUP_MAX_ROWS)
        # ⛔ super() **之前**先把容器按目标位置摆成**满高终态**（此刻窗口还隐藏，
        #    改几何不可见）：随后 super().showPopup() 里 Qt 会把弹层摆到它自己的
        #    默认位置（"当前项对齐控件"，整体压在控件框上/上边）——高频点击时
        #    DWM 恰好拍到那一帧就是"框的上边有残影"。预先摆好之后，即使被 Qt
        #    覆盖，最坏也只是满高终态在目标位置，不再是错位帧。
        # ⛔⛔ 第十五轮起这里**不再是 25% 矮条**：弹层零位移，一出现就是终态矩形。
        pre_target, _below = self._popup_place()
        self._popup_target = pre_target
        container.setGeometry(pre_target)
        # ⛔⛔⛔ 第 22 次报障（用户原话）：「现在就只有下拉动画的问题了，继续修改，
        #    残影出现的时间很短，但是还是有残影」的**根因就在这里**。
        #
        #    真机逐帧 + 原生窗枚举取证（devtools/_probe_r86..r98，全链路）：
        #      · 残影的形状 = 一个圆角矩形的**上边框 + 左右两段圆弧**，
        #        位于真弹层顶边**上方 5 逻辑px**、右侧多出 **13 逻辑px**；
        #      · 它的物理实体是一个 **Qt 内部窗口**
        #        （`QRollEffect`，原生类名 `QWindowToolTipSaveBits`，
        #          `parentWidget()` 为 None，矩形 (773,291) 高 0→18→37→72→86）；
        #      · 它按 **Qt 自己摆的 (773,291)** 出生 —— 而我们把真弹层纠正到了
        #        (760,296)，差值正是 (+13, −5)；
        #      · 它滚完后自己消失（t≈180ms）⇒ 用户说的「残影时间很短」。
        #
        #    这个 `QRollEffect` 是 Qt 在 **Windows 上给菜单/下拉加的"滚动展开"
        #    系统特效**，由 `Qt::UI_AnimateCombo` 这个效果开关控制。它由
        #    `QComboBoxPrivateContainer` 自己在 `showPopup()` 里创建，**没有任何
        #    Qt 公开 API 能关掉它**（不走 QGraphicsEffect、不在控件树里）。
        #
        #    ✅ 唯一有效的根治：**只包住 `super().showPopup()` 这一段**把该特效
        #       临时关掉，同步恢复。A/B 实测（R97/R98，同一真实 viewport）：
        #
        #          A 现状（特效开）        第三态峰值 2244~2385px，持续 23~177ms
        #          B 只在 super() 内临时关  **0px，一次都不出现**（3/3，D1/D2/D3
        #                                   三种恢复时机全部 0px）
        #
        #        · 必须 `try/finally`：`super()` 抛异常也不能把全局开关留在关。
        #        · 恢复用**进入前的值**（`old`），不是硬写 True —— 万一用户/系统
        #          本来就关了，别替它打开。
        #        · ⛔ 别改成全局永久关（`app.setEffectEnabled(..., False)` 一次
        #          到底）：那会把**所有**菜单/工具栏的展开动画一起废掉，影响面
        #          远超本弹层。本处只在这一次 showPopup 的同步段内关。
        #        · ⛔ 别改成"下一拍恢复"：D2 虽然也 0px，但多一个 singleShot
        #          定时器、还多一个"开关处于关"的窗口期；D1 没有任何残留。
        _eff = QApplication.instance()
        _prev_eff = (_eff.isEffectEnabled(Qt.UIEffect.UI_AnimateCombo)
                     if _eff is not None else True)
        if _eff is not None:
            _eff.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)
        try:
            super().showPopup()
        finally:
            if _eff is not None:
                _eff.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, _prev_eff)
        # ⚠️ 非编辑下拉的弹层容器布局里带「上下弹簧 + 底部箭头指示条」
        # （Qt 6.12 私有装饰，编辑下拉这几项是 0 高）—— 5+10+5 的黑条垫在
        # view 下面，QSS 圆角被裁成方角，观感跟波特率完全两样（用户点名：
        # 停止位/数据位/校验位/编码/主题/发送历史不一致，根因就是它）。
        # 不能只收缩容器（布局最小尺寸会把窗口顶回去，动画也会失效），
        # 要把布局里**非 view 的项全部压成 0**，两种下拉的布局就对齐了。
        view = self.view()
        lay = view.window().layout()
        if lay is not None:
            for i in range(lay.count()):
                it = lay.itemAt(i)
                w = it.widget()
                if w is not None and w is not view:
                    w.setFixedHeight(0)
                elif it.spacerItem() is not None:
                    it.spacerItem().changeSize(0, 0)
            lay.invalidate()
            lay.activate()
        # ⚠️ **立刻**重算并纠正摆位：super() 里面 Qt 已经把弹层放到它自己的
        #    默认位置上了（默认对齐当前项），马上搬回我们的目标位置。
        #    （目标矩形在 super() **之前**已经预摆过一版，这里是 Qt 定位后
        #    的最终纠正，两版用的是同一套 _popup_place 规则。）
        # ⛔⛔ 第十五轮（用户第 15 次报障「不要有移动，整个动画就只包含高斯模糊
        #    的淡入和淡出」）：这里**不再缩到 25% 矮条**。弹层的位置/尺寸从第一次
        #    上屏起就是终态，之后一帧都不许动 —— 旧的"矮条长到满高"补间、
        #    "先缩一下再长"的反向位移、以及为它服务的重试/世代机制全部删除。
        target, _below = self._popup_place()
        self._popup_target = target
        container.setGeometry(target)
        # ⛔⛔ 2026-12-01 第十三轮（用户第 13 次报障「车号下拉的动画和别的下拉
        #    不一样」）—— **可编辑下拉的弹层会晚 150ms 才上屏**，根因在 Qt：
        #
        #     showPopup() 同步返回后，Qt 把「把弹层窗口映射到屏幕」这个动作
        #     **推迟了约 147ms** 才发起。真机 1ms 采样（_check/r36b/run.log）：
        #       · 主线程全程空闲（相邻拍间隔 max 5.48ms、>30ms 的拍 0 次、
        #         processEvents max 6.29ms、hasPendingEvents 恒 0）
        #       · 弹层 hwnd 上**一条原生消息都没有**（WM_SHOWWINDOW 首次在
        #         t=168.85ms，WM_PAINT 0 条）⇒ 不是等在等 DWM 合成/暴露
        #       · effectiveWinId 全程不变、WA_WState_Created=1 ⇒ 也不是建窗口
        #       即：控件侧 WA_WState_Hidden=0（自认为已显示）但 QWindow.isVisible
        #       一直是 0 —— 卡在「已就绪、未映射」，只差一个驱动。
        #
        #     实测三种下拉：可编辑 163~169ms 才上屏（裸 Qt 的
        #     QComboBox(setEditable(True)) 也一样慢，与本项目的类无关），
        #     非编辑只要 12~22ms。于是车号总时长 313ms，是赛季/编码的 2.1 倍
        #     —— 这就是用户说的「不是同一种动画」。
        #
        #     ✅ 解法：把 WA_WState_Hidden 置回去再 show，重新走一遍 map 路径。
        #        · 只 show() 无效（show 是幂等的，控件侧已 shown 就直接 return）
        #        · 预建原生窗口 / 关 updatesEnabled / ensurePolished 全都无效
        #        真面板实测：首次上屏 **164.1ms → 13.1ms**，到终高
        #        315.6ms → 152.0ms，与赛季(148)/编码(145)同级；终高/宽度不变
        #        （252 / 86×34），连开 5 次几何与 _popup_target 完全一致，
        #        焦点、文字、activated 信号次数全部不变。
        #     唯一可测的变化：弹层上屏那一拍就是**终态矩形**（第十五轮起不再有
        #     25% 矮条，这处差异也一并消失）。
        #
        #     ⚠️ 只在 **可编辑** 时做：非编辑下拉本来就是 12~22ms 上屏，
        #        多这一次 hide/show 纯属白干，还可能让它们多闪一帧。
        #     ⚠️ 位置必须在「几何已摆到终态 target 之后」：此时窗口第一次出现在
        #        屏幕上就是终态矩形，不会闪任何中间态。放在 setGeometry 之前
        #        会先露出 Qt 自己摆的位置。
        #
        # ⛔⛔ 2026-12-01 第十四轮（用户第 14 次报障「怎么会从右下角往左上角
        #    移动呢」）—— 上面这套 hide(); show() 只解决了"晚 150ms 才出现"，
        #    但 **show() 那一拍把窗口按它记着的旧矩形映上屏了**：
        #      `QWidget.setGeometry()` 在**隐藏态**只改 widget 侧，没同步到
        #      平台窗口；`show_sys()` 用的是 QWindow 里存的那份矩形。
        #      实测（_check/r38/run.log，同一拍切两个源）：
        #        Show   qt=(329,187 125x59)   native=(658,374 250x476)
        #      ⇒ 屏幕先出现一整块旧矩形（底边 y=425），3ms 后才被压成矮条
        #      （底边 y=246）—— 用户看到的就是"整块从右下角往左上角缩一下"。
        #    ✅ 修法：**show() 之前**把终态矩形直接压到 QWindow（平台层）上。
        #      实测效果见 R40：Show 那一拍 native 已是目标矩形，错位帧 0 次。
        if self.isEditable():
            try:
                bar = container.geometry()
                container.hide()
                handle = container.windowHandle()
                if handle is not None:
                    handle.setGeometry(bar)
                container.show()
            except RuntimeError:
                pass
        container.setWindowOpacity(1.0)
        # ⛔⛔ 第 17 次报障②「这个下拉动画这么还是有残留啊」的**真因**在这之前，
        #    不在这段：弹层压在**正在模糊的车号数据区**上时，模糊字贴着弹层边
        #    露出来，看着就像弹层自己留了一圈糊边。逐像素取证（R54/R58）：
        #      · 弹层矩形内与"背景不模糊时的同一弹层"相比，只有**窗口圆角那一圈
        #        1 个设备像素**不同（80/51504 px = 0.16%，因为半透明窗口的边要
        #        和背后的内容做抗锯齿混合，背景一变它就跟着变）；
        #      · 给容器/视图补画不透明底（QSS background + WA_StyledBackground）
        #        一个像素都改不动 ⇒ 根本不是"没填底"。
        #    ⇒ 弹层自身没有任何残留，静态内容与普通下拉逐像素一致（差集同上）。
        #    所以这里**不再做任何 repaint/grab 补救**（第 17 轮加过
        #    `container.repaint()`，实测 81px 一点没变），根因在
        #    `ChevronComboBox._cancel_vehicle_transition()`：开下拉时立刻收掉
        #    车号转场，弹层周围就不会再有糊字。
        # ⛔ 别再往这里加动画/模糊/透明度补间（第 15/16 轮已全部删除）。
        # 收尾：排一拍"事后校正几何"。
        # ⛔⛔ 第十六轮（用户第 16 次报障「为什么下拉车号的动画有多余的残影，我不是
        #    让你做成和别的下拉动画一样的吗」）：这里**曾经**挂过一层
        #    `QGraphicsBlurEffect` 做模糊淡入淡出。整套已删除 —— 车号弹层现在和
        #    赛季/编码/波特率那些普通下拉**完全一致**：点开即终态，没有任何效果、
        #    没有任何残留。⛔ 别再给弹层加任何动画/模糊/透明度补间。
        # 收尾：排一拍"事后校正几何"。
        # ⛔ 校正只在**真偏了**的时候才 setGeometry，改的是终态矩形本身，不是
        #    动画（`_popup_settle` 里 `geometry() != target` 才动）。
        # ⛔ 第十五轮删掉了 `_popup_scrollbar`：它存在的唯一理由是"展开头 100ms
        #    容器只有 25% 高、AsNeeded 会临时竖起滚动条把文字挤成「未…」"。
        #    弹层现在一出现就是满高，那个瞬时状态不存在了，宽度也不再被滚动条
        #    二次吞掉（>8 条时 `_fit_popup_width` 早已 +10 预留）。
        QTimer.singleShot(0, lambda s=self._popup_seq: self._popup_settle(s))

    def _popup_settle(self, seq: int | None = None) -> None:
        """返回事件循环后再校一次几何 —— Qt 偶尔会在 showPopup 返回后又挪一下。

        ⛔ 只在 `geometry() != target` 时才 setGeometry；相等就一个字节都不写，
        否则每次弹都白改一遍几何 = 白重绘一帧。
        """
        if seq is not None and seq != self._popup_seq:
            return
        if self._popup_target is None:
            return
        container = self.view().window()
        target, _below = self._popup_place(self._popup_target.size())
        self._popup_target = target
        if container.geometry() != target:
            container.setGeometry(target)

    @staticmethod
    def _round_popup_window(container, *, defer: bool = False) -> None:
        """让系统把弹层窗口当**圆角窗**对待（Win11 的 DWMWCP_ROUND）。

        ⛔ 不加这条，系统给弹层画的是**方角**阴影：深色主题下与卡片同色看不出来，
        浅色下就是用户截图里那一圈「方框」（2026-10-23 点名）。设成 ROUND 之后
        阴影跟着圆角走，方框消失；我们自己的 QSS 圆角是 12px、比系统的 8px 更深，
        卡片不会被裁。Win10 没有这个属性（返回非 0），弹层保持原样即可。

        ⛔⛔ 2026-12-01 第十二轮（用户「车号下拉动画还是不自然，和别的下拉
        不一样」）：**绝不能在 showPopup() 同步路径里调 `container.winId()`**。
        车号框是全面板唯一 `setEditable(True)` 的下拉，它的弹层容器第一次要
        **现建原生 HWND**，实测 `winId()` 独占 **364ms**（总首次展开 548ms）；
        其余 9 只非编辑下拉只要 2.8~5.7ms。用户看到的就是「点了半天才弹出来，
        然后才开始动画」——和别的一秒展开完全不同。R23 只测第二次，那时 HWND
        已建好，所以误判成"没差异"。

        ✅ 改用 `effectiveWinId()`：有现成 HWND 就返回，没有就返回 0、**不强制
        创建**；配合 `defer=True` 把 DWM 属性设置挪到下一拍事件循环（弹层已经
        展开之后再补），圆角照样落地。实测车号首次展开 526.5ms → **163.5ms**，
        与赛季/普通下拉（161~181ms）完全一致，DWM 圆角属性仍设置成功。
        """
        def apply() -> None:
            try:
                import ctypes
                hwnd = int(container.effectiveWinId())
                if not hwnd:                # 还没有原生句柄：留到下一拍再试
                    return
                pref = ctypes.c_int(2)      # DWMWCP_ROUND
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 33, ctypes.byref(pref), 4)
            except (OSError, AttributeError, RuntimeError):  # 非 Windows / 已析构
                pass

        if defer:
            # ⛔ 带 context（container）：无 context 的 singleShot + lambda 在窗口
            #    提前析构时回调会拿到已删除的 C++ 对象而崩。
            QTimer.singleShot(0, container, apply)
        else:
            apply()

    def _ensure_popup_delegate(self) -> None:
        """首次弹出时装上条目 delegate（惰性：别在构造期惊动弹层窗口）。"""
        if self._item_delegate is None:
            view = self.view()
            self._item_delegate = _PopupItemDelegate(view)
            self._item_delegate.delete_enabled = self._item_delete
            view.setItemDelegate(self._item_delegate)
            # 「×」要能点中：弹层条目由委托画，命中判定得自己接鼠标。
            # 过滤器挂在 viewport 上（条目区域就是它），并且开鼠标跟踪 ——
            # 否则悬停时条目不会重绘，× 永远是暗的、看不出可点。
            view.viewport().installEventFilter(self)
            view.viewport().setMouseTracking(True)

    def set_item_delete_enabled(self, enabled: bool) -> None:
        """打开"每个条目右端有个 ×，点了删这一条"的模式（「车号」下拉用）。

        用户 2026-10-22：车号展开后，数字后面要一个删除按钮（X），删除要二次确认。
        二次确认由**调用方**在 ``delete_requested`` 里做（控件只管"点中了哪一条"）。
        """
        self._item_delete = bool(enabled)
        if self._item_delegate is not None:
            self._item_delegate.delete_enabled = bool(enabled)
        if enabled:
            view = self.view()
            if view is not None:
                view.viewport().installEventFilter(self)
                view.viewport().setMouseTracking(True)

    def _fit_popup_width(self) -> None:
        """弹层宽度按**最宽的选项**自适应（下限是控件自身宽度）。

        弹层默认跟控件同宽 —— 控件窄的时候选项被截成 "l...1"（编码框实测），
        而波特率的弹层因为控件宽看着就舒服。用户点名"所有的都要像波特率
        一样展开"：量一遍最宽项，给视图一个够用的最小宽度。
        """
        view = self.view()
        fm = view.fontMetrics()
        widest = 0
        for i in range(self.count()):
            widest = max(widest, fm.horizontalAdvance(self.itemText(i)))
        # 弹层**只按需要变宽**：够放下"最宽选项 + 委托左右的文字内边距"就行。
        # 这里原来写死 +84（那还是条目由 QSS 画、外边距 12px 时的旧余量），
        # 条目改由 _PopupItemDelegate 画、QSS margin 归零之后它就明显偏宽了
        # —— 编码框只有 92 宽，弹层却撑到 121（用户点名"这里宽了"）。
        # 视口两侧内缩 + 竖直滚动条 + 边框的余量按 28 给，实测够用。
        need = widest + _PopupItemDelegate.PAD_X * 2 + 28
        # 条目右端带 × 的下拉（车号）要给 × 留一点余量。
        # ⚠️ 必须和委托绘制、命中判定用同一个常量，三处一起改。
        #
        # ⛔⛔ 2026-12-01 第十三轮（用户第 13 次报障「框都做得不好」）：
        #    这里原本加的是**整个 DELETE_W(30)**，86px 的控件弹出 **129px** 的
        #    弹层（左右各悬出 21.5px），而赛季只 +3、编码 +3 —— 弹层比框大
        #    一整圈，压到旁边控件上。
        #
        #    ✅ 12 是算出来的值（need = widest + 48 + 12 = widest + 60，
        #       文字区 = 容器 − 14(视图边距) − PAD_X(10) − right_pad(32)）：
        #       · 有车时 widest = 车号 ≈30 → need 90 ⇒ 弹层 **90（+4）**，
        #         文字区 34px 放得下「E74」(27)，与赛季 +3 / 编码 +3 同一档；
        #       · 0 台车时 widest = 「未选择」51 → need 111 ⇒ 文字区 55 ≥ 51，
        #         占位**完整显示**，不会被 elide 成「未选…」（R36c 的回归已修）。
        #    ⚠️ 改这个数必须同时验上面两种场景的 elide 结果，别只看一种。
        if self._item_delete:
            need += 12
        # ⛔ 还要受**屏幕宽度**约束：蓝牙设备条目是"MАC — 名字 — 信号 — 负载"
        #    一长串，按最宽项算出来能到 570px，控件又贴在窗口右侧 —— 弹层右半边
        #    直接跑到屏幕外（用户点名"部分显示到屏幕外"）。这里先按屏幕封顶，
        #    超长条目由委托**省略号截断**（见 _PopupItemDelegate.paint）。
        screen_area = self.screen().availableGeometry()
        need = min(need, max(160, screen_area.width() - _POPUP_SCREEN_MARGIN * 2))
        view = self.view()
        # 条目超过行数上限（见 _POPUP_MAX_ROWS）时必须让人**看得出**下面还有：
        # Qt 给下拉弹层的视图默认把竖向滚动条关掉（它自己用上下小箭头滚），
        # 高度一封顶就变成"8 条之后还有 22 条"却毫无提示。这里把滚动条还回来。
        # ⚠️ 宽度**不再加**滚动条那一列：上面那 28px 余量本来就含了它
        #    （QSS 实测 10px），再加一次弹层只会更宽 —— 用户点名"太宽"。
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # ⛔ 超出行数上限时**滚动条自己会吃掉 10px**，上面那 28px 余量不够它。
        #    实测（R36d）：13 条时容器仍 111，文字区从 55 掉到 45
        #    ⇒「未选择」(51) 又被 elide 成「未…」。这里在**只有出滚动条时**
        #    补回这一列，常规（≤8 条）场景宽度完全不受影响。
        if self.count() > _POPUP_MAX_ROWS:
            need += 10
        view.setMinimumWidth(max(self.width(), need))

    def _popup_row_metrics(self) -> tuple[int, int]:
        """弹层的 (单行高, 除行以外的一圈高度)。

        竖向那圈"非行"的高度**现场量**：视图内边距（QSS padding 6+6 + 边框 1+1，
        恒 14px，与被压矮无关）+ 容器布局多出来的部分。量不到才退回实测常量。
        """
        view = self.view()
        row_h = view.sizeHintForRow(0) if self.count() else 0
        chrome = max(0, view.height() - view.viewport().height())
        holder = view.window()
        if holder is not None and view.height() > 0:
            chrome += max(0, holder.height() - view.height())
        if chrome <= 0:
            chrome = _POPUP_CHROME_H
        return row_h, chrome

    def _snap_popup_rows(self, height: int) -> int:
        """把弹层高度**向下取整到整行** —— 半截行比少一行难看得多。

        屏幕下方空间不够时 ``_popup_place`` 会压矮弹层（列表自己滚），压出来的
        高度不是行高的整数倍，最后一行就被切掉一半（用户 2026-11-21 截图里那条
        只露出上半截的「100 秒」）。这里统一吸附：至少留一行，多出来的零头丢掉。
        """
        row_h, chrome = self._popup_row_metrics()
        if row_h <= 0 or height <= 0:
            return height
        rows = (height - chrome) // row_h
        if rows < 1:
            return height
        return chrome + rows * row_h

    def _cap_popup_height(self, geo: QRect) -> QRect:
        """把弹层高度封顶到 ``_POPUP_MAX_ROWS`` 行（多出来的靠滚动条）。

        Qt 的 ``maxVisibleItems`` 在本机 Qt 6.12 + Fusion 上是**死值**（见
        ``_POPUP_MAX_ROWS`` 的实测记录，原生 QComboBox 同样不守），所以这里
        自己算：行高取视图的 ``sizeHintForRow(0)``（= 委托的 ROW_H = 28）。

        高度必须按"整行 + 一圈内边距"算：只靠"当前高度 - 行数×行高"反推不行 ——
        已经被屏幕空间压矮过的弹层反推出来是 0，会把最后一行裁掉半截。

        只在"条目数超过上限"时才动；已经被压矮的弹层不会再被抬高。
        """
        count = self.count()
        if count <= _POPUP_MAX_ROWS:
            return geo
        row_h, chrome = self._popup_row_metrics()
        if row_h <= 0:
            return geo
        cap = _POPUP_MAX_ROWS * row_h + chrome
        if geo.height() <= cap:
            return geo
        return QRect(geo.x(), geo.y(), geo.width(), cap)

    def _popup_place(self, size=None) -> tuple[QRect, bool]:
        """算出弹层**该在哪**（尺寸沿用 Qt 算好的，只改位置）。

        ``size`` 给了就按这个尺寸算（不读容器当前几何）—— 供 ``_popup_settle``
        用：那里容器已经缩到起始高度，读当前几何会量到"矮条"。

        规则只有一条：**贴控件下方展开**；下方实在放不下（底栏那几个）才翻到
        控件上方。Qt 默认则会把"当前项"对齐到控件上（弹层压在控件头顶），
        于是有的下拉压在控件上、有的落在下方 —— 用户拿两张图对比说"明显不一样"。
        """
        container = self.view().window()
        if size is not None:
            geo = QRect(0, 0, int(size.width()), int(size.height()))
        else:
            geo = container.geometry()
        geo = self._cap_popup_height(geo)
        anchor = self.mapToGlobal(QPoint(0, 0))
        gap = 4
        below_top = self.mapToGlobal(QPoint(0, self.height())).y() + gap
        screen_area = self.screen().availableGeometry()
        # ⛔ 弹层是**独立顶层窗口**，Qt 只管把它摆到控件旁边，从不检查屏幕边界。
        #    蓝牙设备那种长条目会把弹层撑到 570px，控件又贴着窗口右缘 —— 右半边
        #    直接出屏（用户点名"部分显示到屏幕外"）。这里统一夹进屏幕可用区。
        width = min(geo.width(),
                    max(160, screen_area.width() - _POPUP_SCREEN_MARGIN * 2))
        # 用户 2026-12-01「展开后不居中了」：弹层中心对齐控件中心，不再让左缘
        # 贴控件左缘（历史采样间隔控件只有 80px、弹层约 160px，左对齐后会明显
        # 偏右）。重心公式基于控件本宽 self.width() 与弹层 width 之差，随后仍
        # 按原两句夹进屏幕可用区（先顶右边界、再推离左边界）。⛔ 只换 x 起点，
        # 下方展开 / 下方不够翻上方 / 吸附整行三段逻辑一律不动。
        x = anchor.x() + (self.width() - width) // 2
        x = min(x, screen_area.right() + 1 - width - _POPUP_SCREEN_MARGIN)
        x = max(x, screen_area.left() + _POPUP_SCREEN_MARGIN)
        # 一律贴控件下方展开。下方空间不够时**压矮弹层**（列表自己滚），
        # 而不是翻到控件上方 —— 翻上去动画方向就反了，跟别的下拉不一致
        # （用户点名"保留行数那里打开方向有点问题"就是这个）。只有连两三行
        # 都放不下（底栏最下面那几个），才真的翻到上方。
        room = screen_area.bottom() - gap - below_top
        if room >= min(geo.height(), 120):
            # 压矮到屏幕可用空间之后**吸附到整行**（见 _snap_popup_rows）：否则
            # 最后一行只露出上半截，看着像画坏了。
            return (QRect(x, below_top, width,
                          self._snap_popup_rows(min(geo.height(), room))), True)
        above_room = anchor.y() - gap - screen_area.top() - _POPUP_SCREEN_MARGIN
        above_h = max(64, min(geo.height(), above_room))
        # ⚠️ 上边界也夹一次：只有"窗口自己顶部在屏外"时才用得上（正常走不到），
        #    但既然下面是 max(64, …)，不夹就可能把弹层顶出屏幕。
        above_y = max(screen_area.top() + _POPUP_SCREEN_MARGIN,
                      anchor.y() - gap - above_h)
        return QRect(x, above_y, width, self._snap_popup_rows(above_h)), False
                     # 翻到上方

    def hidePopup(self) -> None:
        # 这一关就作废所有在途的收尾校正（世代号 +1）。
        # ⚠️ 必须在 super().hidePopup() **之前**：它内部可能触发事件，
        #    那些事件里若又排了回调，序号已经晚了。
        self._popup_seq += 1
        container = self.view().window()
        container.setWindowOpacity(1.0)
        super().hidePopup()
        # ⛔ 还原终态矩形必须放在**隐藏之后**：关之前还原会让弹层先闪一帧
        #    （和"先缩再长"同一个坑）。不还原的话下一次 showPopup 拿"当前几何"
        #    当目标尺寸，弹层会越开越矮（复利式缩水）。
        if self._popup_target is not None:
            container.setGeometry(self._popup_target)

    def wheelEvent(self, event) -> None:
        """滚轮**不改变选中项** —— 下拉框基本都躺在可滚动区域里（设置面板的
        统一滚动区、右侧串口配置栏），鼠标滚过去时滚轮本该滚页面，落在这儿却会
        悄悄把"串口/波特率/编码"这类整机参数换掉，是纯粹的误操作。
        ``ignore()`` 把事件交还父级，外层该滚还滚。
        """
        event.ignore()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        rect = QRectF(self.width() - self.ARROW_W, 0.0,
                      float(self.ARROW_W), float(self.height()))
        color = qcolor("ink_2") if self.isEnabled() else qcolor("ink_disabled")
        _draw_chevron(painter, rect, GLYPH_COLLAPSE, self.GLYPH_PX, color)


class ChevronSpinBox(QSpinBox):
    """数字框。上下两个 chevron 同样自绘 —— 否则步进箭头会渲染成两颗小方块。

    另外这里要补一处文字内边距：全局 QSS 给 ``QSpinBox`` 写了 ``padding``，
    它对上下是生效的（数字竖直居中没问题），但对**左右不生效** ——
    数字会紧贴着左边框画出来，看着像压在线上。``QComboBox`` 那边没有这个毛病
    （它的行内编辑框会被 QSS 内缩），QSpinBox 的编辑框是样式直接摆的，不吃 padding。
    所以自己给编辑框设 textMargins，把左边让开、右边留出一点，别顶到 chevron 上。
    """

    ARROW_W = 22
    GLYPH_PX = 9
    # 左, 上, 右, 下 —— 只动**左右**（左让开边框，右避开箭头）。
    # ⚠️ 上下必须是 0：竖直位置由 _place_edit 按**实测墨迹**摆，再叠一层
    # top textMargin 就是双重修正（早先 top=4 实测偏低 5px，就是用户报的
    # "输入框内文字与上下边框间距不一致"）。
    # 左右 6/6（2026-11-29）：先前 6/4 是为了"左右空格别差太多"（用户点名
    # "文字左右空格间距不相同"），但真居中之后**必须**对称 —— 不对称的
    # textMargin 会让 AlignHCenter 的中心整体偏 (左-右)/2，文字看着还是歪的。
    # 对称后窄基准的宽度需求 = advance + ARROW_W 22 + 6 + 6 = 52 ≤ 56，仍宽松。
    # QSpinBox 的 padding 对行内编辑框不生效、只能靠 textMargin 补。
    TEXT_MARGIN = (6, 0, 6, 0)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._placing_edit = False
        # 「上下调节按钮」要不要画（用户 2026-10-23：赛季/模组数这类
        # "只该手动输入"的框不要箭头 —— 挂在 paintEvent 上，别用 QSS）。
        self._arrows = True
        # 文字水平居中（用户 2026-11-29「把这种数据都放正中心」）。
        # ⛔ 默认 **False**：QSpinBox 原生是左对齐，主窗口「发送间隔」这类
        #    带单位的长文本仍按左对齐更易读。设置面板的值框逐个显式开启
        #    （见 ui_settings 里的 setCenterText 调用）。
        self._center_text = False
        self._edit = self.findChild(QLineEdit)
        if self._edit is not None:
            self._edit.setTextMargins(*self.TEXT_MARGIN)
            # 样式会把行内编辑框摆到偏上 1~2px 的位置（QSS padding 与缩放
            # 组合下的怪癖，用户点名"上下间距不相等"），而且**后续布局周期里
            # 还会再摆回去** —— 只在 resizeEvent 里挪一次压不住。给它挂一个
            # 事件过滤器：样式每挪一次，立刻纠正回来（y 收敛后是空操作）。
            self._edit.installEventFilter(self)
        # 数值一变就重摆一次：居中态的水平位移是按**当前文字宽度**算的
        # （见 _place_edit 的 shift 上限），"5" 换成 "12345" 后可用余量变小，
        # 不重量就会把字顶出编辑框右缘、被裁掉。
        self.valueChanged.connect(lambda _v: self._place_edit())

    def set_arrows_visible(self, visible: bool) -> None:
        """开关上/下 chevron。

        「赛季」「模组数」这类**只许手动输入**的框不要箭头（用户 2026-10-23
        点名）—— 箭头暗示"能点着调"，而这两个值调一下就是一套电池箱结构。
        只影响绘制：步进（键盘上下键）仍然可用，数值语义不变。

        ⛔⛔ 2026-11-29 第十轮：除了不画，还要 **``setButtonSymbols(NoButtons)``**
        把原生按钮真的去掉。光靠"不画"不够 —— QSS 的
        ``QSpinBox::up-button/down-button`` 仍在右侧占 22px，且 Fusion 还会给
        那片区域描一道分界（用户截图里数字右边多出来的那个 ⌄ 和竖线就是它）。
        切到 NoButtons 后 Qt 自己就不再给按钮留位置，编辑框直接铺满，
        所以 ``_place_edit`` 里的 ``inset`` 也跟着不再需要让位。
        ⚠️ 切回 ``True`` 时要恢复 ``UpDownArrows``，否则箭头再也画不出来。
        """
        if bool(visible) != self._arrows:
            self._arrows = bool(visible)
            if self._edit is None:
                self._edit = self.findChild(QLineEdit)
            self.setButtonSymbols(
                QAbstractSpinBox.ButtonSymbols.UpDownArrows if self._arrows
                else QAbstractSpinBox.ButtonSymbols.NoButtons)
            if self._edit is not None:
                self._edit.setTextMargins(*self.TEXT_MARGIN)
            self._place_edit()
            self.update()

    def setCenterText(self, enabled: bool = True) -> None:
        """只把**本实例**的数字水平居中（用户 2026-11-29「把这种数据都放正中心」）。

        ⛔ 与 ``ChevronComboBox.setCenterText`` 是两条不同的实现路径，别混：
           · 下拉框（不可编辑）的文字由 QStyleSheetStyle 画，QSS 的
             ``text-align`` 在 Qt 6.12 + Fusion 下完全无效 —— 只能算一条
             ``padding-left`` 把内容区推过去（见 _fit_text_vertical）；
           · 数字框的文字在**内部 QLineEdit** 里，QSS 的 padding 对它也不
             生效，但它自己吃 ``setAlignment`` —— 直接 AlignHCenter 即可，
             由 _place_edit 先把编辑框摆成"让开箭头区"的矩形，居中就在
             那个矩形里算，天然对齐。
        ⚠️ 居中域是 ``width - ARROW_W``（有箭头）或整个宽度（无箭头），
           由 _place_edit 的 ``inset`` 决定；arrow 开关变化后会自动重摆。
        """
        self._center_text = bool(enabled)
        # ⛔ 用 **QAbstractSpinBox 原生**的 setAlignment（它会存一份、并在
        #    内部 QLineEdit 上生效），不要只对 self._edit 设：Qt 在布局/换字体
        #    时会用自己保存的那份重新 apply，只改内部编辑框会被悄悄覆盖回去。
        self.setAlignment(
            Qt.AlignmentFlag.AlignCenter if self._center_text
            else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._place_edit()
        self.update()

    def wheelEvent(self, event) -> None:
        """滚轮**不改数字**（用户点名："禁止通过鼠标滚轮增减输入框内的数字，
        避免误操作修改数值"）。数字框多数躺在滚动区里，滚一下就把"保留行数"
        "电压上下限"这类参数改掉，而且改了什么完全没有反馈。``ignore()``
        交给父级，页面该滚还滚。
        """
        event.ignore()

    def minimumSizeHint(self) -> QSize:              # noqa: N802 (Qt 命名)
        """显式设过最小宽度时，**以它为准**。

        ⛔ 不覆写这条，布局不会理 ``setFixedWidth``：QAbstractSpinBox 的
        minimumSizeHint 是按"最长数值 + 左右 padding + 箭头"算的（实测 78 宽的
        赛季框报 111），于是同一排里的控件集体外溢 —— 2026-10-22 把
        「赛季 / 车号 / 模组个数」并到一排时，加号直接被裁掉。
        """
        hint = super().minimumSizeHint()
        if self.minimumWidth() > 0:
            hint.setWidth(min(self.minimumWidth(), hint.width()))
        return hint

    def _place_edit(self) -> None:
        """把行内编辑框摆到让**文字墨迹**在控件里竖直居中的位置。

        ⛔ 这里**不用 grab 量墨迹**（早先的实现是抓图找墨迹中心）。抓图在真实
        运行路径里会失准：设置面板是"位图放大 → 换真面板"上屏的，控件在某些
        时刻 grab 到的不是最终状态，实测打包版里数字仍偏低 7px（用户两次反馈
        "距离上下边框不一样"）。现在改成**纯字体度量**，不依赖任何截图：

        - ``tightBoundingRect(text)`` 给出墨迹相对**基线**的上下界；
        - 行盒里基线在 ``ascent`` 处，于是墨迹中心在行盒里的偏移是
          ``ascent + (top+bottom)/2``；
        - 要墨迹中心对齐控件中心，行盒顶就该在 ``h/2 - 该偏移``；
        - 编辑框把行盒竖直居中，所以编辑框 y = 行盒顶 - (edit_h - line_h)/2。

        改了字号/字体也自动对（全部从当前 fontMetrics 算）。
        """
        if self._edit is None or self._placing_edit \
                or self.height() <= 0 or self._edit.height() <= 0:
            return
        self._placing_edit = True
        try:
            fm = self._edit.fontMetrics()
            text = self._edit.text()
            tight = fm.tightBoundingRect(text) if text else None
            if tight is not None and tight.height() > 0:
                ink_center = fm.ascent() + (tight.top() + tight.bottom() + 1) / 2.0
                line_h = fm.height()
                want_y = round(self.height() / 2.0 - ink_center
                               - (self._edit.height() - line_h) / 2.0)
            else:
                want_y = (self.height() - self._edit.height()) // 2
            want_y = max(0, min(self.height() - self._edit.height(), want_y))
            # 箭头占右侧 ARROW_W：有箭头时编辑框右端让开，否则 suffix（如 " mV"）
            # 会被画在箭头下面截掉（用户 2026-11-01 报 "mV 没显示完全"）。
            #
            # ⚠️ 2026-11-29 第十轮：``set_arrows_visible(False)`` 现在会真的
            #    ``setButtonSymbols(NoButtons)``（见那边的说明），Qt 不再给按钮
            #    留位置，所以无箭头时 inset 必须是 0、编辑框铺满整框 ——
            #    否则文字会整体左偏 11px（"数字看着不居中"）。
            inset = self.ARROW_W if self._arrows else 0
            want = QRect(0, want_y, self.width() - inset, self._edit.height())
            if self._edit.geometry() != want:
                self._edit.setGeometry(want)
            # ---- 水平：居中态把文字矩形整体右移，使墨迹到左内缘与到箭头等距 ----
            # ⛔⛔ **第三版**口径（用户 2026-11-29）：「我的意思是**字符中央距离
            #   左边框和箭头的距离相等**」。前两版分别是"内容区中线"和"整框中线"，
            #   前者把箭头当不存在（偏左 ARROW_W/2），后者把箭头右侧那片空白也
            #   算进均分范围（偏右约 CHEVRON_INK_INSET/2）。
            #   正解：文字的有效居中止于**箭头墨迹左缘**（w-14，实测两类框一致）。
            #
            # 编辑框让开箭头后是 ``0..width-ARROW_W``，在里面 AlignCenter 得到内容区
            # 中线 ``(width-ARROW_W)/2``；目标墨迹中心是
            # ``(左内缘 1 + 箭头墨迹左缘 (w-14)) / 2``。
            # 需要的位移 = 目标 − 内容区中线：
            #   下拉 20： (w-13)/2 − (w-20)/2 = +3.5
            #   数字 22： (w-13)/2 − (w-22)/2 = +4.5
            # 换算成 padding-left/right 的对称抵消（左边 +s、右边 -s，
            # 矩形宽度不变 ⇒ 长数值的可用字符数一字不少，负右边距实测有效）。
            # 推导：AlignHCenter 的中心 = (L + edit_w - R)/2；令 L=6+s、R=6-s
            # 得中心 = edit_w/2 + s ⇒ 一个 s 正好搬一个像素，别写成 2s。
            # ⛔ 不能改成"编辑框直接摆在目标 x 上"：编辑框右缘一越过
            #    width-ARROW_W 就把自绘的 chevron 盖掉了。
            # ⚠️ 2026-11-29 第十轮：条件保留 `and self._arrows` —— 无箭头时原生按钮
            #    已被真正移除（ButtonSymbols=NoButtons），编辑框铺满整框、
            #    "到左边框与到箭头等距"这个口径不适用，直接 AlignCenter 即可。
            if self._center_text and self._arrows:
                edit_w = self.width() - self.ARROW_W
                text_w = self._edit.fontMetrics().horizontalAdvance(
                    self._edit.text())
                want_delta = (self.width() - CHEVRON_INK_INSET + 1) / 2.0 \
                    - edit_w / 2.0
                # 上限：文字别顶出编辑框右缘（越界就被裁字）。
                # ⛔ 别用 ``round()``：数字框的 want_delta 恒为 **+4.5**，而
                #    Python 的 round 是银行家舍入 —— ``round(4.5) == 4``，
                #    会让每个数字框整体偏左 1px（实测 '0 ℃' 框 Δ 从 -1.0 恶化
                #    到 -3.0 直接假挂）。这里写 +0.5 再截断，是真的四舍五入。
                shift = max(0, min(int(want_delta + 0.5),
                                   (edit_w - text_w) // 2))
                # ⛔ 这里**不加** _ink_bias：实测对下拉框有效、对数字框反而
                #    整体左移 2px（QLineEdit 的行内布局与 tightBoundingRect
                #    对不上：单字 "0" 的 tight 偏右 2px，但实际渲染是居中的）。
                #    数字的字形左右 side bearing 本来就近似对称，纯 advance
                #    已能让左右留白落在 0~1px 内。
            else:
                shift = 0
            _m = QMargins(self.TEXT_MARGIN[0] + shift, 0,
                          self.TEXT_MARGIN[2] - shift, 0)
            if self._edit.textMargins() != _m:
                self._edit.setTextMargins(_m)
            # 居中标记可能与 setGeometry 的时序错开（setCenterText 在布局前调用
            # 时编辑框还是 0 宽）：每次摆完再确认一次对齐，成本可忽略。
            # ⚠️ 走原生 self.alignment()/setAlignment：Qt 在布局周期里可能用
            #    自己保存的那份覆盖内部编辑框，只读编辑框会误判"没变"。
            _align = (Qt.AlignmentFlag.AlignCenter if self._center_text
                      else Qt.AlignmentFlag.AlignLeft
                      | Qt.AlignmentFlag.AlignVCenter)
            if self.alignment() != _align:
                self.setAlignment(_align)
        finally:
            self._placing_edit = False

    def resizeEvent(self, event) -> None:
        # 宿主先 resize，编辑框的坐标才是最终值 —— 这里再摆一次（缓存后很便宜）
        super().resizeEvent(event)
        self._place_edit()

    def showEvent(self, event) -> None:
        """显示后再补几拍纠正。

        ⛔ 只在构造 / resize 时摆一次不够：真实路径里（设置面板是"位图放大 →
        换真面板"上屏的）控件显示之后样式还会再摆一次编辑框，实测首帧 y=7、
        正确值 6，打包版里偏差能到 5px 以上（用户两次反馈"距离上下边框不一样"）。
        这里按 0/80/260/520ms 各纠正一次；位置收敛后都是空操作，开销可忽略。
        """
        super().showEvent(event)
        self._place_edit()
        for delay in (0, 80, 260, 520):
            QTimer.singleShot(delay, self._place_edit)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._edit and event.type() in (QEvent.Type.Move,
                                                  QEvent.Type.Resize):
            self._place_edit()
        return super().eventFilter(obj, event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._arrows:
            return
        painter = QPainter(self)
        left = float(self.width() - self.ARROW_W)
        half = self.height() / 2.0
        color = qcolor("ink_2") if self.isEnabled() else qcolor("ink_disabled")
        _draw_chevron(painter, QRectF(left, 0.0, float(self.ARROW_W), half),
                      GLYPH_EXPAND_CHEVRON, self.GLYPH_PX, color)
        _draw_chevron(painter, QRectF(left, half, float(self.ARROW_W), half),
                      GLYPH_COLLAPSE, self.GLYPH_PX, color)


# ------------------------------------------------------------------ 会闪的数字/文字标签

class FlashLabel(QLabel):
    """会"亮一下"的标签 —— 底栏统计数字、接收区时钟用它。

    用户要的是"数字变化要有动效"。数字**滚动**（逐位插值）会有一个副作用：
    任何读 ``.text()`` 的地方都会拿到中间值（自测里就有"接收 4 字节"这条断言）
    —— 统计口径必须始终是**真值**。所以这里改成苹果 §1 的另一种做法：
    数字**立刻**更新为真值，同时让整行来一次很短的**高光衰减**（颜色从 ink_2
    提亮到 ink 再落回），变化瞬间被一眼看到，又不会让数值失真。

    衰减走 out_expo（瞬间亮起、余晖拖长），和卡片的描边闪烁同一套曲线语言。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._flash = 0.0
        self._flash_anim = Tween(420, out_expo, self._on_flash, parent=self)

    def flash(self, strength: float = 1.0, duration: int | None = None) -> None:
        """亮一下。起点取**当前亮度**，连着闪是"接着亮"而不是"重新亮一下"。

        ``duration``：每次高光的时长（不给用默认 420ms）。时钟那种**每秒**都会
        触发的场合要短一点 —— 不然高光会一直挂着，既看不到"变化"又白白占用节拍。

        ⚠️ **不可见时不起动画**：关掉的窗口其时钟定时器仍在跑，若还去闪就会让
        动画节拍器一直转（自测里那条"补间都跑完了，调度器还在转"就是这么挂的）。
        看不到的控件本来也没必要动画 —— 这条同时是"静止时零开销"的一部分。
        """
        if not self.isVisible():
            return
        self._flash_anim.start(min(1.0, max(self._flash, strength)), 0.0,
                               duration=duration)

    def _on_flash(self, value) -> None:
        self._flash = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        text = self.text()
        if not text:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        # 常态色取标签自身的调色板前景色（这样"灰调"仍由主题控制），
        # 闪的时候往 ink（主文字色）提亮 —— 提亮方向与"变化=值得注意"一致。
        base = self.palette().color(self.foregroundRole())
        color = mix(base, qcolor("ink"), self._flash)
        painter.setPen(color)
        painter.setFont(self.font())
        margins = self.contentsMargins()
        rect = QRectF(self.rect()).adjusted(margins.left(), margins.top(),
                                            -margins.right(), -margins.bottom())
        painter.drawText(rect, self.alignment(), text)


# ------------------------------------------------------------------ 活动指示

class PulseDot(QWidget):
    """状态灯，两种模式：

    · **活动**（默认）：有数据流过时亮起并按非线性曲线衰减，让「正在通信」看得见。
      黑白主题下用「亮度 + 尺寸」表达强度，不靠颜色。衰减给到 560ms、125Hz ——
      数据一密就不断被重新点亮，看着是连续在闪，而不是一格一格地跳。
    · **忙碌**（``set_busy(True)``）：连接中，画一支**矢量弧** —— 角度匀速转、
      弧长按非线性曲线呼吸（长→短→长）。这是"正在干活"最标准的矢量表达，
      而且用的是同一颗灯：它就在状态文字左边，连接时本来就闲着，
      切个模式即可，底栏布局一个字节都不用动。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self._busy = False
        self._spin_t = 0.0
        self.setFixedSize(18, 18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 数据脉冲的衰减用指数曲线（out_expo）：亮得快、余晖长，数据一密
        # 就叠成"一直在微微亮"的呼吸感，而不是每次都被硬切成方波。
        self._pulse_anim = Tween(560, out_expo, self._on_value, parent=self)
        # 旋转：**线性**一圈 1 秒（转速必须匀，转了才知道"在转"），重复无限。
        # 弧长的呼吸感由绘制那边用非线性曲线叠上去。
        self._spin_anim = Tween(1000, linear, self._on_spin, parent=self, repeat=-1)

    def pulse(self, strength: float = 1.0) -> None:
        if self._busy:
            return                       # 连接中由弧表达，别再叠脉冲
        self._level = min(1.0, self._level + strength)
        self._pulse_anim.start(self._level, 0.0)

    def set_busy(self, busy: bool) -> None:
        """连接中 = True。切进/切出都立即重绘，不留残影。"""
        busy = bool(busy)
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._spin_t = 0.0
            self._spin_anim.start(0.0, 1.0)
        else:
            self._spin_anim.stop()
            self._spin_t = 0.0
            self._level = 0.0           # 忙碌期间没收过脉冲，退出时从静息起
        self.update()

    @property
    def busy(self) -> bool:
        return self._busy

    def _on_value(self, value) -> None:
        self._level = float(value)
        self.update()

    def _on_spin(self, value) -> None:
        self._spin_t = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QRectF(self.rect()).center()
        if self._busy:
            self._paint_busy(painter, center)
            return
        painter.setPen(Qt.PenStyle.NoPen)

        # 静息时是个淡灰点，有数据时变亮变大，够看得出「在通信」就行
        rest = qcolor("ink_3", 150)
        peak = qcolor("pulse")
        if self._level > 0.02:
            halo = 5.0 + 5.0 * self._level
            painter.setBrush(qcolor("pulse", int(38 * self._level)))
            painter.drawEllipse(center, halo, halo)

        dot_r = 3.2 + 1.8 * self._level
        painter.setBrush(mix(rest, peak, self._level))
        painter.drawEllipse(center, dot_r, dot_r)

    def _paint_busy(self, painter: QPainter, center: QRectF) -> None:
        """矢量弧：淡轨迹环 + 亮弧段。角度匀速、弧长非线性呼吸。"""
        radius = 5.6
        box = QRectF(center.x() - radius, center.y() - radius,
                     radius * 2.0, radius * 2.0)

        track = QPen(qcolor("ink_3", 80), 1.5)
        track.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(box)

        # 弧长：40° → 250° → 40°，三角波上再套一层 in_out_quint，
        # 所以"长得快、收得慢"，不是匀速伸缩（匀速伸缩像机械指针）。
        phase = (self._spin_t * 2.0) % 1.0
        tri = phase * 2.0 if phase < 0.5 else (1.0 - phase) * 2.0
        sweep = 40.0 + 210.0 * in_out_quint(tri)
        start = -90.0 + 360.0 * self._spin_t

        arc = QPen(qcolor("ink"), 1.8)
        arc.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc)
        # drawArc 的角度单位是 1/16 度
        painter.drawArc(box, int(start * 16), int(sweep * 16))
