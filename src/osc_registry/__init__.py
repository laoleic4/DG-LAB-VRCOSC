"""
OSC 注册表引擎

从上游 MofuNadenade 版移植。提供"OSC地址 → 动作回调"的可运行时注册引擎：
- OSCAddressRegistry: 地址注册表（按名称/代码/ID 索引）
- OSCActionRegistry: 动作注册表（带参数类型校验的异步回调）
- OSCBindingRegistry: 地址↔动作多对多绑定
- OSCTemplateRegistry: OSC 代码模板
"""

from .osc_types import (
    OSCPrimitive, OSCValue, OSCValueType,
    OSCInt, OSCFloat, OSCString, OSCBool, OSCBytes, OSCNone,
    OSCMidiPacket, OSCTimeTag, OSCList,
    get_osc_value,
    OSCActionCallback, OSCActionTypedCallback,
    OSCAddressDict, OSCTemplateDict, OSCBindingDict,
)
from .osc_common import (
    OSCAction, OSCAddress, OSCBinding, OSCAddressValidator,
    AddressCallback, ActionCallback, BindingCallback,
)
from .osc_address import OSCAddressRegistry
from .osc_action import OSCActionRegistry
from .osc_binding import OSCBindingRegistry
from .osc_template import OSCTemplate, OSCTemplateRegistry

__all__ = [
    # 类型
    'OSCPrimitive', 'OSCValue', 'OSCValueType',
    'OSCInt', 'OSCFloat', 'OSCString', 'OSCBool', 'OSCBytes', 'OSCNone',
    'OSCMidiPacket', 'OSCTimeTag', 'OSCList',
    'get_osc_value',
    'OSCActionCallback', 'OSCActionTypedCallback',
    'OSCAddressDict', 'OSCTemplateDict', 'OSCBindingDict',
    # 实体
    'OSCAction', 'OSCAddress', 'OSCBinding', 'OSCAddressValidator',
    'AddressCallback', 'ActionCallback', 'BindingCallback',
    # 注册表
    'OSCAddressRegistry', 'OSCActionRegistry', 'OSCBindingRegistry',
    'OSCTemplate', 'OSCTemplateRegistry',
]
