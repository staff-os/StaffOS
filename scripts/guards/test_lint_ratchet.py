"""lint_ratchet.py 的自测：用假的工具输出代替 shellcheck，在临时 Git 仓库里验证「只拦新增」。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lint_ratchet  # noqa: E402
from lint_ratchet import Finding, new_findings  # noqa: E402


def fake_shellcheck(cmd: list[str]) -> str:
    """每行含 BAD 记一条 SC2086，含 UGLY 记一条 SC2034。"""
    lines = Path(cmd[-1]).read_text(encoding="utf-8").splitlines()
    comments = []
    for i, line in enumerate(lines, 1):
        if "BAD" in line:
            comments.append({"line": i, "code": 2086, "message": "Double quote"})
        if "UGLY" in line:
            comments.append({"line": i, "code": 2034, "message": "unused"})
    return json.dumps({"comments": comments})


class NewFindingsTest(unittest.TestCase):
    def test_moved_lines_are_not_new(self) -> None:
        base = [Finding("a.sh", 3, "SC2086", "m")]
        head = [Finding("a.sh", 10, "SC2086", "m")]
        self.assertEqual(new_findings(base, head), [])

    def test_extra_occurrence_is_new(self) -> None:
        base = [Finding("a.sh", 3, "SC2086", "m")]
        head = [Finding("a.sh", 3, "SC2086", "m"), Finding("a.sh", 9, "SC2086", "m")]
        self.assertEqual(len(new_findings(base, head)), 2)

    def test_fixed_code_does_not_offset_new_code(self) -> None:
        base = [Finding("a.sh", 1, "SC2034", "m")]
        head = [Finding("a.sh", 1, "SC2086", "m")]
        self.assertEqual([f.code for f in new_findings(base, head)], ["SC2086"])


class ParserTest(unittest.TestCase):
    def test_actionlint_embedded_shellcheck_uses_sc_code(self) -> None:
        out = json.dumps([
            {"kind": "shellcheck", "line": 5, "message": "shellcheck reported issue in this script: SC2086:info:1:5: x"},
            {"kind": "expression", "line": 7, "message": "undefined property"},
        ])
        codes = [f.code for f in lint_ratchet._parse_actionlint(out, "w.yml")]
        self.assertEqual(codes, ["SC2086", "expression"])

    def test_hadolint_and_empty_output(self) -> None:
        out = json.dumps([{"code": "DL3008", "line": 2, "message": "pin versions"}])
        self.assertEqual(lint_ratchet._parse_hadolint(out, "Dockerfile")[0].code, "DL3008")
        self.assertEqual(lint_ratchet._parse_shellcheck("", "a.sh"), [])


class MainTest(unittest.TestCase):
    def setUp(self) -> None:
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
            subprocess.run(["git", *args], check=True)
        self._commit({"old.sh": "echo BAD\necho UGLY\n", "keep.sh": "echo ok\n"})
        self.base = self._rev()

    def tearDown(self) -> None:
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _commit(self, files: dict[str, str]) -> None:
        for name, content in files.items():
            Path(name).write_text(content, encoding="utf-8", newline="\n")
        subprocess.run(["git", "add", "-A"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "c"], check=True)

    def _rev(self) -> str:
        return subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def _main(self, *argv: str) -> int:
        return lint_ratchet.main(["--tool", "shellcheck", *argv], runner=fake_shellcheck)

    def test_existing_findings_do_not_block(self) -> None:
        self._commit({"old.sh": "# touched\necho BAD\necho UGLY\n"})
        self.assertEqual(self._main("--base-rev", self.base, "--head-rev", self._rev()), 0)

    def test_new_finding_in_changed_file_blocks(self) -> None:
        self._commit({"old.sh": "echo BAD\necho UGLY\necho BAD again\n"})
        self.assertEqual(self._main("--base-rev", self.base, "--head-rev", self._rev()), 1)

    def test_new_file_counts_all_findings_as_new(self) -> None:
        self._commit({"new.sh": "echo BAD\n"})
        self.assertEqual(self._main("--base-rev", self.base, "--head-rev", self._rev()), 1)

    def test_all_mode_only_reports(self) -> None:
        self.assertEqual(self._main("--all"), 0)


if __name__ == "__main__":
    unittest.main()
