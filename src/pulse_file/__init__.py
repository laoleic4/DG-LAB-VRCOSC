"""官方 .pulse 波形文件导入支持。

移植自 MofuNadenade/DG-LAB-VRCOSC 的 core/official 模块：
- pulse_file_models.py: .pulse 文件数据结构（FrequencyMode 四种频率模式等）
- pulse_file_parser.py: 解析器 + PulseOperation 转换（四种频率模式、脉冲元循环、速度倍率）
- importer.py: 面向目标项目的导入适配层（.pulse -> PULSE_DATA 条目）

用法:
    from pulse_file.importer import import_pulse_file
    result = import_pulse_file("xxx.pulse")
    if result.success:
        register_imported_pulse(result.name, result.operations)
"""
