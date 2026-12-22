"""ONNX Runtime must never be imported with its telemetry on: it would report to Microsoft from the user's machine."""
import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SWITCH = "ORT_DISABLE_TELEMETRY"

# Runs in a fresh interpreter. A finder at the front of sys.meta_path sees every import of onnxruntime, notes what the
# switch was at that moment, and hands back an empty stand-in, so the real library (and its telemetry) never loads.
PROBE = r"""
import importlib, importlib.abc, importlib.machinery, json, os, pkgutil, sys, types

seen = []

class Watch(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] != "onnxruntime":
            return None
        seen.append([name, os.environ.get("ORT_DISABLE_TELEMETRY")])
        return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        return types.ModuleType(spec.name)

    def exec_module(self, module):
        module.__getattr__ = lambda attr: (_ for _ in ()).throw(ImportError("stand-in for onnxruntime"))

sys.meta_path.insert(0, Watch())

import redactd
failed = {}
for m in pkgutil.walk_packages(redactd.__path__, "redactd."):
    try:
        importlib.import_module(m.name)
    except Exception as e:  # reported, so a module that cannot load is not silently left out
        failed[m.name] = repr(e)

from redactd.guard import tagger
for call in (lambda: tagger.ort_fn("missing.onnx"), lambda: importlib.import_module("onnxruntime.quantization")):
    try:
        call()
    except ImportError:
        pass
print(json.dumps({"seen": seen, "failed": failed, "switch": os.environ.get("ORT_DISABLE_TELEMETRY")}))
"""


def run(code, **env):
    base = {k: v for k, v in os.environ.items() if k != SWITCH}
    base.update(PYTHONPATH=str(SRC), REDACTD_HOME=tempfile.mkdtemp(), **env)
    return subprocess.run([sys.executable, "-c", code], env=base, capture_output=True, text=True, timeout=120)


def imports_onnxruntime(path):
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        if any(n.split(".")[0] == "onnxruntime" for n in names):
            return True
    return False


class Telemetry(unittest.TestCase):
    def test_importing_redactd_switches_it_off(self):
        show = f"import os, redactd; print(os.environ.get('{SWITCH}'))"
        self.assertEqual(run(show).stdout.strip(), "1")
        self.assertEqual(run(show, **{SWITCH: "0"}).stdout.strip(), "1", "a setting from outside must not turn it back on")

    def test_each_entry_point_switches_it_off_before_its_own_imports(self):
        for module in ("redactd.cli", "redactd.daemon", "redactd.guard.tagger", "redactd.guard.load", "redactd.proxy.redact"):
            r = run(f"import os, {module}; print(os.environ.get('{SWITCH}'))")
            self.assertEqual(r.stdout.strip(), "1", f"{module}: {r.stderr[-400:]}")

    def test_onnxruntime_is_never_imported_with_telemetry_on(self):
        import json
        r = run(PROBE)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["failed"], {}, "every module must load, or its imports go unchecked")
        names = {name for name, _ in out["seen"]}
        self.assertIn("onnxruntime", names, "the probe saw no import of onnxruntime, so it checked nothing")
        self.assertIn("onnxruntime.quantization", names)
        self.assertEqual([s for s in out["seen"] if s[1] != "1"], [], "onnxruntime was imported with telemetry on")

    def test_only_the_package_imports_onnxruntime(self):
        # A script outside the package would not pass through redactd/__init__.py first.
        skip = {".venv", ".git", "build", "dist", "node_modules"}
        users = [p for p in ROOT.rglob("*.py") if not skip & set(p.relative_to(ROOT).parts) and imports_onnxruntime(p)]
        self.assertTrue(users, "no import of onnxruntime found; has it moved out of Python?")
        outside = [str(p.relative_to(ROOT)) for p in users if SRC / "redactd" not in p.parents]
        self.assertEqual(outside, [], "import onnxruntime only inside the redactd package")

    def test_the_switch_comes_before_any_other_redactd_code(self):
        body = ast.parse((SRC / "redactd" / "__init__.py").read_text()).body
        at = next(i for i, n in enumerate(body) if SWITCH in ast.unparse(n))
        for node in body[:at]:
            ok = isinstance(node, ast.Expr) or (isinstance(node, ast.Import) and [a.name for a in node.names] == ["os"])
            self.assertTrue(ok, f"nothing but the docstring and `import os` may come first: {ast.unparse(node)}")


if __name__ == "__main__":
    unittest.main()
