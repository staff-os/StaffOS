"""type_diff.py 的测试。运行：python -m unittest discover -s scripts -p "test_type_diff.py" """

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import type_diff  # noqa: E402


def diag(file, line, code, message, severity="error"):
    return json.dumps({"file": file, "line": line, "column": 1, "code": code,
                       "message": message, "severity": severity, "hint": None})


class TypeDiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, *rows):
        path = self.dir / name
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return path

    def run_diff(self, base_rows, head_rows, *extra):
        base = self.write("base.jsonl", *base_rows)
        head = self.write("head.jsonl", *head_rows)
        out = self.dir / "report.md"
        code = type_diff.main(["--base", str(base), "--head", str(head), "--output", str(out), *extra])
        return code, out.read_text(encoding="utf-8")

    def test_shifted_line_is_not_new(self):
        code, report = self.run_diff(
            [diag("app/a.py", 10, "arg-type", "bad arg")],
            [diag("app/a.py", 42, "arg-type", "bad arg")],
        )
        self.assertEqual(code, 0)
        self.assertIn("新增 **0**", report)

    def test_new_and_fixed_are_reported(self):
        code, report = self.run_diff(
            [diag("app/a.py", 1, "attr-defined", "old problem")],
            [diag("app/b.py", 7, "union-attr", "new problem")],
        )
        self.assertEqual(code, 0)
        self.assertIn("新增 **1**", report)
        self.assertIn("`app/b.py:7`", report)
        self.assertIn("修复 **1**", report)

    def test_duplicate_messages_counted(self):
        _, report = self.run_diff(
            [diag("app/a.py", 1, "arg-type", "same")],
            [diag("app/a.py", 1, "arg-type", "same"), diag("app/a.py", 9, "arg-type", "same")],
        )
        self.assertIn("新增 **1**", report)
        self.assertIn("`app/a.py:9`", report)

    def test_notes_and_noise_ignored(self):
        _, report = self.run_diff(
            ["Success: no issues found"],
            [diag("app/a.py", 3, "misc", "just a note", severity="note"), "not json"],
        )
        self.assertIn("本 PR 没有引入或修复类型诊断", report)

    def test_fail_on_new_prefix(self):
        code, _ = self.run_diff([], [diag("app/services/x.py", 1, "arg-type", "boom")],
                                "--fail-on-new", "app/services/")
        self.assertEqual(code, 1)
        code, _ = self.run_diff([], [diag("app/api/x.py", 1, "arg-type", "boom")],
                                "--fail-on-new", "app/services/")
        self.assertEqual(code, 0)

    def test_missing_base_file_means_empty_baseline(self):
        head = self.write("head.jsonl", diag("app/a.py", 1, "arg-type", "x"))
        out = self.dir / "r.md"
        type_diff.main(["--base", str(self.dir / "absent.jsonl"), "--head", str(head), "--output", str(out)])
        self.assertIn("新增 **1**", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
