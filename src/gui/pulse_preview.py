"""
波形预览控件

从上游 MofuNadenade 版 gui/pulse/pulse_widgets.py 拆出 PulsePreviewWidget。
仿官方App样式绘制波形曲线，支持动画逐步高亮播放。
"""

from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, QRect, QPoint
from PySide6.QtGui import QPainter, QPen, QBrush, QColor, QPaintEvent, QFont
from PySide6.QtWidgets import QWidget

from i18n import translate as _

# 与 PULSE_DATA 值同构：((频率x4), (强度x4))
PulseOperation = tuple


class PulsePreviewWidget(QWidget):
    """波形预览图组件 - 仿照官方APP样式"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.pulse_data: List[PulseOperation] = []
        self.current_step: int = -1
        self.channel_value: int = 0
        self.setMinimumHeight(150)
        self.setMaximumHeight(200)

        # 设置样式
        self.setStyleSheet("""
            PulsePreviewWidget {
                background-color: #2b2b2b;
                border: 2px solid #d4af37;
                border-radius: 10px;
            }
        """)

        # 动画定时器
        self.animation_timer = QTimer()
        self.animation_timer.timeout.connect(self.update_animation)
        self.animation_step = 0

    def set_pulse_data(self, data: List[PulseOperation]) -> None:
        """设置波形数据"""
        self.pulse_data = data
        # 如果有数据，初始化显示第一步的强度范围
        if data:
            first_pulse = data[0]
            strength_tuple = first_pulse[1]
            self.channel_value = strength_tuple[0]
        else:
            self.channel_value = 0
        self.update()

    def set_current_step(self, step: int) -> None:
        """设置当前高亮步骤"""
        self.current_step = step
        self.update()

    def set_channel_value(self, value: int) -> None:
        """设置通道当前值"""
        self.channel_value = value
        self.update()

    def start_animation(self) -> None:
        """开始播放动画"""
        self.animation_timer.start(100)  # 100ms间隔

    def stop_animation(self) -> None:
        """停止播放动画"""
        self.animation_timer.stop()
        self.animation_step = 0
        self.current_step = -1
        self.update()

    def update_animation(self) -> None:
        """更新动画步骤"""
        if self.pulse_data:
            self.animation_step = (self.animation_step + 1) % len(self.pulse_data)
            self.current_step = self.animation_step
            # 更新当前值显示 - 显示当前步骤的强度范围
            current_pulse = self.pulse_data[self.animation_step]
            strength_tuple = current_pulse[1]  # (strength1, strength2, strength3, strength4)
            self.channel_value = strength_tuple[0]
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """绘制波形预览"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 获取绘制区域
        rect = self.rect()
        margin = 20
        draw_rect = QRect(margin, margin, rect.width() - 2 * margin, rect.height() - 2 * margin)

        if not self.pulse_data:
            # 绘制空状态
            painter.setPen(QPen(QColor("#666666"), 1))
            painter.drawText(draw_rect, Qt.AlignmentFlag.AlignCenter, _("gui.pulse_preview.empty"))
            return

        # 绘制波形曲线
        self._draw_pulse_curve(painter, draw_rect)

        # 绘制通道值显示
        self._draw_channel_value(painter, rect)

    def _draw_pulse_curve(self, painter: QPainter, draw_rect: QRect) -> None:
        """绘制波形曲线"""
        if not self.pulse_data:
            return

        # 计算点位置
        points: List[QPoint] = []
        step_width = draw_rect.width() / max(len(self.pulse_data) - 1, 1)

        for i, pulse in enumerate(self.pulse_data):
            # 使用第一个强度值作为高度
            intensity = pulse[1][0]  # 使用第一个强度参数
            x = draw_rect.left() + i * step_width
            y = draw_rect.bottom() - (intensity / 100.0) * draw_rect.height()
            points.append(QPoint(int(x), int(y)))

        # 绘制连接线
        if len(points) > 1:
            pen = QPen(QColor("#d4af37"), 3)
            painter.setPen(pen)

            for i in range(len(points) - 1):
                painter.drawLine(points[i], points[i + 1])

        # 绘制点
        brush = QBrush(QColor("#d4af37"))
        painter.setBrush(brush)
        painter.setPen(QPen(QColor("#d4af37"), 1))

        for i, point in enumerate(points):
            # 高亮当前步骤
            if i == self.current_step:
                painter.setBrush(QBrush(QColor("#ff6b6b")))
                painter.drawEllipse(point, 8, 8)
                painter.setBrush(brush)
            else:
                painter.drawEllipse(point, 5, 5)

    def _draw_channel_value(self, painter: QPainter, rect: QRect) -> None:
        """绘制强度范围显示"""
        font = QFont()
        font.setPointSize(12)
        font.setBold(True)
        painter.setFont(font)

        # 绘制强度范围
        painter.setPen(QPen(QColor("#d4af37"), 1))
        strength_text = f"强度:{self.channel_value:02d}"
        painter.drawText(rect.width() - 80, rect.height() - 30, strength_text)
