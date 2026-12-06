import ast
import sys
from pathlib import Path

files = [
    'src/dglab_bluetooth/models.py',
    'src/dglab_bluetooth/protocol.py',
    'src/dglab_bluetooth/channel_state.py',
    'src/dglab_bluetooth/controller.py',
    'src/dglab_bluetooth/client.py',
    'src/dglab_bluetooth/__init__.py',
    'src/gui/bluetooth_panel.py',
]

for rel in files:
    path = Path(rel)
    tree = ast.parse(path.read_text(encoding='utf-8'))
    imported = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imported[(a.asname or a.name.split('.')[0])] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == '*':
                    continue
                imported[(a.asname or a.name)] = node.lineno
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            pass
    # 属性访问的根名字
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            cur = node
            while isinstance(cur, ast.Attribute):
                cur = cur.value
            if isinstance(cur, ast.Name):
                used.add(cur.id)
    text = path.read_text(encoding='utf-8')
    unused = []
    for name, lineno in imported.items():
        if name in used:
            continue
        # 字符串注解 / __all__ 中的引用也算使用
        if f"'{name}'" in text or f'"{name}"' in text:
            continue
        # 仅出现在 import 行的名字
        occurrences = sum(1 for line in text.splitlines() if name in line)
        if occurrences <= 1:
            unused.append(f'{name} (line {lineno})')
    if unused:
        print(f'{rel}: 未使用 {", ".join(unused)}')
    else:
        print(f'{rel}: OK')
