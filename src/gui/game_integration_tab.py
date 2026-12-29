"""游戏联动整合标签页

将 ToN 与 RUSHDOWN 等游戏联动统一收纳在同一个主标签页下，通过子标签切换，
减少顶部主标签栏宽度，同时保持主窗口上 ton_damage_system_tab / rushdown_tab 引用不变。
"""

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from i18n import translate as _


class GameIntegrationTab(QWidget):
    """收纳多个游戏联动页面的容器标签页"""

    def __init__(
        self,
        ton_tab: QWidget,
        rushdown_tab: QWidget,
        ecliptica_tab: QWidget = None,
        cheese_tab: QWidget = None,
        parent=None,
    ):
        super().__init__(parent)
        self.ton_tab = ton_tab
        self.rushdown_tab = rushdown_tab
        self.ecliptica_tab = ecliptica_tab
        self.cheese_tab = cheese_tab

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.addTab(self.ton_tab, _("main.tabs.ton"))
        self.sub_tabs.addTab(self.rushdown_tab, _("main.tabs.rushdown"))
        if self.ecliptica_tab is not None:
            self.sub_tabs.addTab(self.ecliptica_tab, _("main.tabs.ecliptica"))
        if self.cheese_tab is not None:
            self.sub_tabs.addTab(self.cheese_tab, _("main.tabs.cheese"))
        layout.addWidget(self.sub_tabs)

    def update_ui_texts(self):
        idx = 0
        self.sub_tabs.setTabText(idx, _("main.tabs.ton"))
        idx += 1
        self.sub_tabs.setTabText(idx, _("main.tabs.rushdown"))
        idx += 1
        if self.ecliptica_tab is not None:
            self.sub_tabs.setTabText(idx, _("main.tabs.ecliptica"))
            idx += 1
        if self.cheese_tab is not None:
            self.sub_tabs.setTabText(idx, _("main.tabs.cheese"))
        if hasattr(self.ton_tab, "update_ui_texts"):
            self.ton_tab.update_ui_texts()
        if hasattr(self.rushdown_tab, "update_ui_texts"):
            self.rushdown_tab.update_ui_texts()
        if self.ecliptica_tab is not None and hasattr(self.ecliptica_tab, "update_ui_texts"):
            self.ecliptica_tab.update_ui_texts()
        if self.cheese_tab is not None and hasattr(self.cheese_tab, "update_ui_texts"):
            self.cheese_tab.update_ui_texts()
