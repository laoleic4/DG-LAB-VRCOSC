"""
OSC地址管理模块

从上游 MofuNadenade 版移植。提供OSC地址的定义和注册管理功能。
"""

import logging
from typing import Dict, List, Optional

from .osc_types import OSCAddressDict
from .osc_common import OSCAddress, AddressCallback

logger = logging.getLogger(__name__)


class OSCAddressRegistry:
    """OSC地址注册表"""

    def __init__(self) -> None:
        self._addresses: List[OSCAddress] = []
        self._addresses_by_name: Dict[str, OSCAddress] = {}
        self._addresses_by_code: Dict[str, OSCAddress] = {}
        self._addresses_by_id: Dict[int, OSCAddress] = {}
        self._next_address_id: int = 1
        self._address_added_callbacks: List[AddressCallback] = []
        self._address_removed_callbacks: List[AddressCallback] = []

    @property
    def addresses(self) -> List[OSCAddress]:
        """获取所有地址列表（只读）"""
        return self._addresses.copy()

    @property
    def addresses_by_name(self) -> Dict[str, OSCAddress]:
        """获取按名称索引的地址字典（只读）"""
        return self._addresses_by_name.copy()

    @property
    def addresses_by_code(self) -> Dict[str, OSCAddress]:
        """获取按代码索引的地址字典（只读）"""
        return self._addresses_by_code.copy()

    @property
    def addresses_by_id(self) -> Dict[int, OSCAddress]:
        """获取按ID索引的地址字典（只读）"""
        return self._addresses_by_id.copy()

    def get_address_by_name(self, name: str) -> Optional[OSCAddress]:
        """根据名称获取地址"""
        return self._addresses_by_name.get(name)

    def get_address_by_code(self, code: str) -> Optional[OSCAddress]:
        """根据代码获取地址"""
        return self._addresses_by_code.get(code)

    def get_address_by_id(self, address_id: int) -> Optional[OSCAddress]:
        """根据ID获取地址"""
        return self._addresses_by_id.get(address_id)

    def has_address_name(self, name: str) -> bool:
        return name in self._addresses_by_name

    def has_address_code(self, code: str) -> bool:
        return code in self._addresses_by_code

    def has_address_id(self, address_id: int) -> bool:
        return address_id in self._addresses_by_id

    def get_address_count(self) -> int:
        return len(self._addresses)

    def _get_next_address_id(self) -> int:
        current_id = self._next_address_id
        self._next_address_id += 1
        return current_id

    def add_address_added_callback(self, callback: AddressCallback) -> None:
        if callback not in self._address_added_callbacks:
            self._address_added_callbacks.append(callback)

    def remove_address_added_callback(self, callback: AddressCallback) -> None:
        if callback in self._address_added_callbacks:
            self._address_added_callbacks.remove(callback)

    def add_address_removed_callback(self, callback: AddressCallback) -> None:
        if callback not in self._address_removed_callbacks:
            self._address_removed_callbacks.append(callback)

    def remove_address_removed_callback(self, callback: AddressCallback) -> None:
        if callback in self._address_removed_callbacks:
            self._address_removed_callbacks.remove(callback)

    def notify_address_added(self, address: OSCAddress) -> None:
        for callback in self._address_added_callbacks:
            callback(address)

    def notify_address_removed(self, address: OSCAddress) -> None:
        for callback in self._address_removed_callbacks:
            callback(address)

    def register_address(self, name: str, code: str) -> OSCAddress:
        """注册地址"""
        address_id = self._get_next_address_id()
        address = OSCAddress(address_id, name, code)
        self._addresses.append(address)
        self._addresses_by_name[name] = address
        self._addresses_by_code[code] = address
        self._addresses_by_id[address_id] = address

        self.notify_address_added(address)
        return address

    def unregister_address(self, address_id: int) -> bool:
        """通过ID注销地址"""
        address = self._addresses_by_id.get(address_id)
        if not address:
            return False

        self._addresses.remove(address)
        self._addresses_by_name.pop(address.name, None)
        self._addresses_by_code.pop(address.code, None)
        self._addresses_by_id.pop(address_id, None)

        self.notify_address_removed(address)
        return True

    def unregister_address_by_instance(self, address: OSCAddress) -> bool:
        """通过地址实例注销地址"""
        return self.unregister_address(address.id)

    def clear_addresses(self) -> None:
        """清空所有地址"""
        self._addresses.clear()
        self._addresses_by_name.clear()
        self._addresses_by_code.clear()
        self._addresses_by_id.clear()

    def load_from_config(self, addresses_config: List[OSCAddressDict]) -> None:
        """从配置加载地址"""
        self.clear_addresses()

        for addr_config in addresses_config:
            try:
                name = addr_config.get('name', '')
                code = addr_config.get('code', '')
                if name and code:
                    self.register_address(name, code)
                    logger.debug(f"Loaded address: {name} -> {code}")
            except Exception as e:
                logger.error(f"Failed to load address: {e}")

        logger.info(f"Loaded {len(self._addresses)} addresses from config")

    def export_to_config(self) -> List[OSCAddressDict]:
        """导出所有地址到配置格式"""
        return [{'name': addr.name, 'code': addr.code} for addr in self._addresses]

    def update_address_name(self, address_id: int, new_name: str) -> bool:
        """通过ID更新地址名称"""
        address = self._addresses_by_id.get(address_id)
        if not address:
            return False

        old_name = address.name
        address.name = new_name.strip()

        self._addresses_by_name.pop(old_name, None)
        self._addresses_by_name[address.name] = address
        return True

    def update_address_code(self, address_id: int, new_code: str) -> bool:
        """通过ID更新地址代码"""
        address = self._addresses_by_id.get(address_id)
        if not address:
            return False

        old_code = address.code
        address.code = new_code.strip()

        self._addresses_by_code.pop(old_code, None)
        self._addresses_by_code[address.code] = address
        return True
