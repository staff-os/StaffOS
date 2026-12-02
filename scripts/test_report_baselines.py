"""report_baselines.py 的自测：计数规则与「只减不增」判定。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_baselines  # noqa: E402
from report_baselines import compare, count_eslint_suppressions, count_ignore_imports, count_lines  # noqa: E402


class CountTest(unittest.TestCase):
    def test_ignore_imports_across_contracts(self) -> None:
        text = """
[[tool.importlinter.contracts]]
name = "a"
ignore_imports = ["x -> y", "z -> w"]

[[tool.importlinter.contracts]]
name = "b"
"""
        self.assertEqual(count_ignore_imports(text), 2)
        self.assertEqual(count_ignore_imports(None), 0)

    def test_eslint_suppressions_sums_counts(self) -> None:
        text = '{"a.tsx": {"r1": {"count": 2}, "r2": {"count": 1}}, "b.tsx": {"r1": {"count": 3}}}'
        self.assertEqual(count_eslint_suppressions(text), 6)

    def test_lines_skip_comments_and_blanks(self) -> None:
        self.assertEqual(count_lines("# header\n\nadd_index a\nadd_index b\n"), 2)


class CompareTest(unittest.TestCase):
    def test_only_increases_are_reported(self) -> None:
        self.assertEqual(compare({"a": 2, "b": 5}, {"a": 3, "b": 1}), ["a"])
        self.assertEqual(compare(None, {"a": 3}), [])


class MainTest(unittest.TestCase):
    def _run(self, base: dict[str, int], head: dict[str, int], *argv: str) -> int:
        values = {"BASE": base, "HEAD": head}
        with mock.patch.object(report_baselines, "measure", side_effect=lambda rev: values[rev]):
            return report_baselines.main(["--base-rev", "BASE", "--head-rev", "HEAD", *argv])

    def _values(self, n: int) -> dict[str, int]:
        return {b.name: n for b in report_baselines.BASELINES}

    def test_increase_fails_without_label(self) -> None:
        self.assertEqual(self._run(self._values(1), self._values(2), "--labels", ""), 1)

    def test_label_allows_increase(self) -> None:
        self.assertEqual(self._run(self._values(1), self._values(2), "--labels", "bug,baseline-increase"), 0)

    def test_report_only_never_fails(self) -> None:
        self.assertEqual(self._run(self._values(1), self._values(2), "--report-only"), 0)

    def test_decrease_passes(self) -> None:
        self.assertEqual(self._run(self._values(2), self._values(1), "--labels", ""), 0)


if __name__ == "__main__":
    unittest.main()
