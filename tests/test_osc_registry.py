"""osc_registry 引擎单元测试。"""
import asyncio

import pytest

from osc_registry import (
    OSCAddressRegistry, OSCActionRegistry, OSCBindingRegistry, OSCTemplateRegistry,
    OSCAction, OSCAddress, OSCAddressValidator,
    OSCInt, OSCFloat, OSCString, OSCBool, get_osc_value,
)


@pytest.fixture
def addr_reg():
    return OSCAddressRegistry()


@pytest.fixture
def action_reg():
    return OSCActionRegistry()


@pytest.fixture
def bind_reg():
    return OSCBindingRegistry()


# ---------- 地址验证 ----------

class TestValidator:
    def test_valid_code(self):
        ok, err = OSCAddressValidator.validate_osc_code("/avatar/parameters/x")
        assert ok and not err

    def test_no_slash(self):
        ok, err = OSCAddressValidator.validate_osc_code("avatar/x")
        assert not ok and "/" in err

    def test_invalid_chars(self):
        for ch in (' ', '#', '*', ',', '?', '[', ']'):
            ok, err = OSCAddressValidator.validate_osc_code(f"/a{ch}b")
            assert not ok

    def test_name_reserved(self):
        ok, _ = OSCAddressValidator.validate_address_name("[手动输入...]")
        assert not ok

    def test_name_too_long(self):
        ok, _ = OSCAddressValidator.validate_address_name("x" * 51)
        assert not ok

    def test_action_name_empty(self):
        ok, _ = OSCAddressValidator.validate_action_name("  ")
        assert not ok


# ---------- 地址注册表 ----------

class TestAddressRegistry:
    def test_register_and_lookup(self, addr_reg):
        a = addr_reg.register_address("强度A", "/avatar/parameters/DGLab/StrengthA")
        assert addr_reg.get_address_by_name("强度A") is a
        assert addr_reg.get_address_by_code("/avatar/parameters/DGLab/StrengthA") is a
        assert addr_reg.get_address_by_id(a.id) is a
        assert addr_reg.get_address_count() == 1

    def test_register_invalid_rejected(self, addr_reg):
        with pytest.raises(ValueError):
            addr_reg.register_address("坏地址", "not-a-path")

    def test_unregister(self, addr_reg):
        a = addr_reg.register_address("n", "/x")
        assert addr_reg.unregister_address(a.id) is True
        assert addr_reg.get_address_count() == 0
        assert addr_reg.unregister_address(a.id) is False

    def test_callbacks(self, addr_reg):
        added, removed = [], []
        addr_reg.add_address_added_callback(added.append)
        addr_reg.add_address_removed_callback(removed.append)
        a = addr_reg.register_address("n", "/x")
        addr_reg.unregister_address(a.id)
        assert len(added) == 1 and len(removed) == 1

    def test_config_roundtrip(self, addr_reg):
        addr_reg.register_address("a", "/a")
        addr_reg.register_address("b", "/b")
        cfg = addr_reg.export_to_config()
        addr_reg.load_from_config(cfg)
        assert addr_reg.get_address_count() == 2
        assert addr_reg.get_address_by_name("a").code == "/a"

    def test_update(self, addr_reg):
        a = addr_reg.register_address("old", "/old")
        assert addr_reg.update_address_name(a.id, "new") is True
        assert addr_reg.get_address_by_name("new") is a
        assert addr_reg.update_address_code(a.id, "/new") is True
        assert addr_reg.get_address_by_code("/new") is a


# ---------- 动作注册表与类型校验 ----------

class TestActionRegistry:
    def test_register_and_handle(self, action_reg):
        called = []

        async def cb(v):
            called.append(v)

        act = action_reg.register_action("set", cb, OSCFloat)
        assert asyncio.run(act.handle(get_osc_value(1.5))) is True
        assert len(called) == 1

    def test_wrong_type_rejected(self, action_reg):
        called = []

        async def cb(v):
            called.append(v)

        act = action_reg.register_action("set", cb, OSCFloat)
        assert asyncio.run(act.handle(get_osc_value(1))) is False
        assert asyncio.run(act.handle(get_osc_value("s"))) is False
        assert not called

    def test_multi_type(self, action_reg):
        called = []

        async def cb(v):
            called.append(v)

        act = action_reg.register_action("set", cb, OSCInt, OSCFloat)
        assert asyncio.run(act.handle(get_osc_value(1))) is True
        assert asyncio.run(act.handle(get_osc_value(1.5))) is True
        assert asyncio.run(act.handle(get_osc_value("x"))) is False
        assert len(called) == 2

    def test_unregister(self, action_reg):
        async def cb(v): ...
        act = action_reg.register_action("x", cb, OSCFloat)
        assert action_reg.unregister_action(act.id) is True
        assert action_reg.get_action_count() == 0

    def test_duplicate_name_overwrites_lookup(self, action_reg):
        async def cb(v): ...
        a1 = action_reg.register_action("x", cb, OSCFloat)
        a2 = action_reg.register_action("x", cb, OSCInt)
        assert action_reg.get_action_by_name("x") is a2


# ---------- 绑定注册表 ----------

class TestBindingRegistry:
    def _make(self, addr_reg, action_reg):
        addr = addr_reg.register_address("强度A", "/avatar/parameters/DGLab/StrengthA")

        async def cb(v): ...
        action = action_reg.register_action("set_strength", cb, OSCFloat)
        return addr, action

    def test_register_and_query(self, addr_reg, action_reg, bind_reg):
        addr, action = self._make(addr_reg, action_reg)
        bind_reg.register_binding(addr, action)
        assert bind_reg.get_binding_count() == 1
        assert bind_reg.get_binding(addr) is action
        assert bind_reg.is_address_bound(addr)
        assert bind_reg.is_action_bound(action)
        assert bind_reg.get_actions_by_address(addr) == [action]

    def test_multiple_actions_per_address(self, addr_reg, action_reg, bind_reg):
        addr, a1 = self._make(addr_reg, action_reg)

        async def cb2(v): ...
        a2 = action_reg.register_action("second", cb2, OSCFloat)
        bind_reg.register_binding(addr, a1)
        bind_reg.register_binding(addr, a2)
        assert bind_reg.get_binding_count() == 2
        assert set(bind_reg.get_actions_by_address(addr)) == {a1, a2}
        # get_binding 返回第一个
        assert bind_reg.get_binding(addr) is a1

    def test_unregister_removes_all_for_address(self, addr_reg, action_reg, bind_reg):
        addr, a1 = self._make(addr_reg, action_reg)

        async def cb2(v): ...
        a2 = action_reg.register_action("second", cb2, OSCFloat)
        bind_reg.register_binding(addr, a1)
        bind_reg.register_binding(addr, a2)

        bind_reg.unregister_binding(addr)
        assert bind_reg.get_binding_count() == 0
        assert not bind_reg.has_action_binding(a1)
        assert not bind_reg.has_action_binding(a2)

    def test_unregister_by_id(self, addr_reg, action_reg, bind_reg):
        addr, action = self._make(addr_reg, action_reg)
        b = bind_reg.register_binding(addr, action)
        assert bind_reg.unregister_binding_by_id(b.id) is True
        assert bind_reg.get_binding_count() == 0

    def test_changed_callback(self, addr_reg, action_reg, bind_reg):
        addr, action = self._make(addr_reg, action_reg)
        events = []
        bind_reg.add_binding_changed_callback(lambda addr, action: events.append((addr, action)))
        bind_reg.register_binding(addr, action)
        bind_reg.unregister_binding(addr)
        # 注册时 (addr, action)，注销时 (addr, None)
        assert len(events) == 2
        assert events[0][1] is action
        assert events[1][1] is None

    def test_export_and_validate(self, addr_reg, action_reg, bind_reg):
        addr, action = self._make(addr_reg, action_reg)
        bind_reg.register_binding(addr, action)
        cfg = bind_reg.export_to_config()
        assert cfg == [{'address_name': '强度A', 'action_name': 'set_strength'}]
        assert bind_reg.validate_binding_data(cfg[0])
        assert not bind_reg.validate_binding_data({'address_name': ''})
        assert not bind_reg.validate_binding_data({'action_name': 'x'})


# ---------- 模板注册表 ----------

class TestTemplateRegistry:
    def test_register_and_query(self):
        reg = OSCTemplateRegistry()
        reg.register_template("强度A", "/avatar/parameters/DGLab/StrengthA", "A通道强度")
        assert reg.get_template_count() == 1
        assert reg.get_template_options() == ["/avatar/parameters/DGLab/StrengthA"]
        assert reg.get_template_by_name("强度A").description == "A通道强度"

    def test_prefix_query(self):
        reg = OSCTemplateRegistry()
        reg.register_template("a", "/avatar/x")
        reg.register_template("b", "/avatar/y")
        reg.register_template("c", "/soundpad/z")
        assert len(reg.get_templates_by_prefix("/avatar")) == 2

    def test_config_roundtrip(self):
        reg = OSCTemplateRegistry()
        reg.load_from_config([{'name': 'n', 'pattern': '/p', 'description': 'd'}])
        assert reg.export_to_config() == [{'name': 'n', 'pattern': '/p', 'description': 'd'}]


class TestOSCDebugFilter:
    """OSC 调试浮层过滤器"""

    def test_filter_disabled_shows_all(self):
        from osc_debug import OSCDebugFilter
        f = OSCDebugFilter()
        assert f.matches("/avatar/parameters/Anything") is True

    def test_partial_match(self):
        from osc_debug import OSCDebugFilter, OSCDebugFilterMode
        f = OSCDebugFilter()
        f.enabled = True
        f.set_filter_mode(OSCDebugFilterMode.PARTIAL_MATCH)
        f.set_filter_text("Velocity")
        assert f.matches("/avatar/parameters/VelocityX") is True
        assert f.matches("/avatar/parameters/Strength") is False

    def test_regex_match(self):
        from osc_debug import OSCDebugFilter, OSCDebugFilterMode
        f = OSCDebugFilter()
        f.enabled = True
        assert f.set_filter_mode(OSCDebugFilterMode.REGEX) is True
        f.set_filter_text(r"/avatar/parameters/OGB/.*/Intensity")
        assert f.matches("/avatar/parameters/OGB/A/Intensity") is True
        assert f.matches("/avatar/parameters/SoundPad/Button/1") is False

    def test_invalid_regex_fails_mode_switch(self):
        from osc_debug import OSCDebugFilter, OSCDebugFilterMode
        f = OSCDebugFilter()
        f.enabled = True
        assert f.set_filter_mode(OSCDebugFilterMode.REGEX) is True
        assert f.set_filter_text("[invalid") is False
        assert f.get_regex_error() is not None
        # 正则无效时显示所有项
        assert f.matches("/anything") is True


class TestOSCDebugDisplayManager:
    """OSC 调试浮层管理器（纯逻辑测试：pytest 下不创建 Qt 窗口）"""

    @staticmethod
    def _make_mgr():
        from osc_debug import OSCDebugDisplayManager
        mgr = OSCDebugDisplayManager()
        # monkeypatch 显示路径：pytest 捕获输出下 Qt show/raise 会挂起，
        # 只测数据记录/过滤/清理逻辑，不触碰窗口。
        mgr._update_display = lambda: None
        mgr._schedule_cleanup = lambda: None
        return mgr

    def test_disabled_ignores_items(self):
        mgr = self._make_mgr()
        mgr.set_enabled(False)
        mgr.add_or_update_debug_item("/test", [1])
        assert mgr.debug_items == {}

    def test_enabled_records_items(self):
        mgr = self._make_mgr()
        mgr.set_enabled(True)
        mgr.add_or_update_debug_item("/test/a", [1, 2.5, "str", True])
        assert "/test/a" in mgr.debug_items
        item = mgr.debug_items["/test/a"]
        # 原始值应被包装为 OSCValue
        assert all(hasattr(v, 'value_type') for v in item.values)
        assert item.types == "int, float, string, bool"

    def test_filter_shows_matching(self):
        """filter.matches=True 表示显示该地址"""
        mgr = self._make_mgr()
        from osc_debug import OSCDebugFilter
        f = OSCDebugFilter()
        f.enabled = True
        f.set_filter_text("/OGB")
        mgr.set_enabled(True)
        mgr.set_debug_filter(f)
        mgr.add_or_update_debug_item("/OGB/a", [1])
        assert "/OGB/a" in mgr.debug_items
        mgr.add_or_update_debug_item("/other/b", [1])
        assert "/other/b" not in mgr.debug_items

    def test_expired_items_hidden(self):
        import time
        mgr = self._make_mgr()
        mgr.set_enabled(True)
        mgr.set_display_duration(0.01)
        mgr.set_fadeout_duration(0.01)
        mgr.add_or_update_debug_item("/t", [1])
        time.sleep(0.05)
        mgr._cleanup_expired_items()
        assert mgr.debug_items == {}
