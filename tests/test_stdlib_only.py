"""The services, scripts and tests import only the Python standard library, so nothing is installed to run
or test them. An import of anything else says where it comes from, on its own line: "not the standard library"."""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class StdlibOnlyTests(unittest.TestCase):
    def test_nothing_outside_the_standard_library_unless_it_says_so(self):
        files = [ROOT / "homeserver", *(p for d in ("services", "cli", "scripts", "tests") for p in (ROOT / d).rglob("*.py"))]
        ours = {p.stem for p in files} | {p.parent.name for p in files}  # a sibling module, or a package of ours
        for path in files:
            source = path.read_text()
            lines = source.splitlines()
            for node in ast.walk(ast.parse(source, str(path))):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                outside = {n.split(".")[0] for n in names} - set(sys.stdlib_module_names) - ours
                said = "not the standard library" in lines[node.lineno - 1]
                self.assertTrue(not outside or said, f"{path.relative_to(ROOT)}:{node.lineno} imports {sorted(outside)}: "
                                "use the standard library, or say on that line where it is installed")
