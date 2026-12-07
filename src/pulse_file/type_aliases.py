"""目标项目的波形类型别名。

对齐上游 MofuNadenade 版 models.py 的基础类型定义（频率 10-240、强度 0-100，
PulseOperation = ((f,f,f,f),(s,s,s,s))），使 .pulse 解析器产物可直接交给
dglab_controller / dglab_bluetooth 发送。
"""

from typing import Tuple

WaveformFrequency = int
"""波形频率，范围在 [10, 240]"""

WaveformStrength = int
"""波形强度，范围在 [0, 100]"""

WaveformFrequencyOperation = Tuple[
    WaveformFrequency, WaveformFrequency, WaveformFrequency, WaveformFrequency
]
"""波形频率操作数据"""

WaveformStrengthOperation = Tuple[
    WaveformStrength, WaveformStrength, WaveformStrength, WaveformStrength
]
"""波形强度操作数据"""

PulseOperation = Tuple[
    WaveformFrequencyOperation,
    WaveformStrengthOperation
]
"""波形操作数据"""
