"""极简 pytest 替身 + runner，用于没有 pytest 的机器上本地验证。

只实现本项目测试用到的子集：
- @pytest.fixture（支持名为 monkeypatch 的内置 fixture 与自定义 fixture）
- pytest.main([...])  -> 交给本 runner
- pytest.raises

用法：
    python tests/run_local_tests.py
"""
import inspect
import sys
import traceback
import types

_test_modules = []


class _MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setitem(self, mapping, key, value):
        had = key in mapping
        old = mapping.get(key)
        self._undo.append((mapping, key, had, old))
        mapping[key] = value

    def delitem(self, mapping, key, raising=True):
        had = key in mapping
        old = mapping.get(key)
        if not had and raising:
            raise KeyError(key)
        self._undo.append((mapping, key, had, old))
        mapping.pop(key, None)

    def setattr(self, target, name, value):
        had = hasattr(target, name)
        old = getattr(target, name, None)
        self._undo.append((target, name, had, old))
        setattr(target, name, value)

    def undo(self):
        while self._undo:
            target, key, had, old = self._undo.pop()
            if isinstance(target, dict):
                if had:
                    target[key] = old
                else:
                    target.pop(key, None)
            else:
                if had:
                    setattr(target, key, old)
                elif hasattr(target, key):
                    delattr(target, key)


class _Raises:
    def __init__(self, exc_type):
        self.exc_type = exc_type

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            raise AssertionError(f'期望抛出 {self.exc_type.__name__}，但没有异常')
        return issubclass(exc_type, self.exc_type)


def _fixture(fn=None, **_kwargs):
    def wrap(func):
        func.__is_fixture__ = True
        return func

    return wrap(fn) if fn is not None else wrap


def _main(args=None):
    """测试文件里 `pytest.main([__file__, '-q'])` 的落点：直接跑本模块"""
    caller = inspect.stack()[1].frame.f_locals
    module_name = caller.get('__name__')
    module = sys.modules[module_name]
    return run_module(module)


def install(fake_name='pytest'):
    module = types.ModuleType(fake_name)
    module.fixture = _fixture
    module.main = _main
    module.raises = _Raises
    module.mark = types.SimpleNamespace(parametrize=lambda *a, **k: (lambda f: f))
    sys.modules[fake_name] = module
    return module


def run_module(module):
    names = [n for n in dir(module) if n.startswith('test_') and callable(getattr(module, n))]
    passed = failed = 0
    for name in names:
        fn = getattr(module, name)
        kwargs = {}
        monkeypatch = None
        ok = True
        try:
            params = inspect.signature(fn).parameters
            for param in params:
                if param == 'monkeypatch':
                    monkeypatch = _MonkeyPatch()
                    kwargs['monkeypatch'] = monkeypatch
                else:
                    producer = getattr(module, param, None)
                    if producer is None:
                        raise LookupError(f'未知 fixture: {param}')
                    if 'monkeypatch' in inspect.signature(producer).parameters:
                        if monkeypatch is None:
                            monkeypatch = _MonkeyPatch()
                        kwargs[param] = producer(monkeypatch=monkeypatch)
                    else:
                        kwargs[param] = producer()
            result = fn(**kwargs)
            if inspect.iscoroutine(result):
                import asyncio
                asyncio.run(result)
        except Exception:  # noqa: BLE001 - runner 需要报告所有失败
            failed += 1
            ok = False
            print(f'FAIL {name}')
            print(indent(traceback.format_exc(), '    '))
        finally:
            if monkeypatch is not None:
                monkeypatch.undo()
        if ok:
            passed += 1
            print(f'PASS {name}')
    return passed, failed


def indent(text, prefix):
    return ''.join(prefix + line for line in text.splitlines(True))


def main():
    install()
    here = __file__.rsplit('/', 1)[0].rsplit('\\', 1)[0]
    from pathlib import Path
    tests_dir = Path(__file__).resolve().parent
    targets = sorted(p for p in tests_dir.glob('test_dglab_bluetooth_*.py'))
    if not targets:
        print('未找到蓝牙相关测试文件')
        return 1

    total_pass = total_fail = 0
    for path in targets:
        print(f'\n=== {path.name} ===')
        module_name = f'_local_{path.stem}'
        spec = __import__('importlib.util', fromlist=['util']).spec_from_file_location(
            module_name, path
        )
        module = __import__('importlib.util', fromlist=['util']).module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        module.__name__ = module_name
        passed, failed = run_module(module)
        total_pass += passed
        total_fail += failed

    print(f'\n合计：{total_pass} 通过，{total_fail} 失败')
    return 0 if total_fail == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
