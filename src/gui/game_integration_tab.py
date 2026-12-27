"""游戏联动整合标签页

将 ToN 与 RUSHDOWN 等游戏联动统一收纳在同一个主标签页下，通过子标签切换，
减少顶部主标签栏宽度，同时保持主窗口上 ton_damage_system_tab / rushdown_tab 引用不变。
"""

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from i18n import translate as _


class GameIntegrationTab(QWidget):
    """收纳多个游戏联动页面的容器标签页"""

    def __init__(self, ton_tab: QWidget, rushdown_tab: QWidget, parent=None):
        super().__init__(parent)
        self.ton_tab = ton_tab
        self.rushdown_tab = rushdown_tab

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.addTab(self.ton_tab, _("main.tabs.ton"))
        self.sub_tabs.addTab(self.rushdown_tab, _("main.tabs.rushdown"))
        layout.addWidget(self.sub_tabs)

    def update_ui_texts(self):
        self.sub_tabs.setTabText(0, _("main.tabs.ton"))
        self.sub_tabs.setTabText(1, _("main.tabs.rushdown"))
        if hasattr(self.ton_tab, "update_ui_texts"):
            self.ton_tab.update_ui_texts()
        if hasattr(self.rushdown_tab, "update_ui_texts"):
            self.rushdown_tab.update_ui_texts()
