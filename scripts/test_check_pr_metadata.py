"""check_pr_metadata.py 的自测：提交信息（commit-msg 钩子）与 PR 标题规则。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_pr_metadata import check_message, check_title  # noqa: E402


class CheckTitleTest(unittest.TestCase):
    def test_valid_title(self) -> None:
        self.assertEqual(check_title("fix(deploy): 修复超时"), [])
        self.assertEqual(check_title("docs: 补充说明"), [])

    def test_rejects_unknown_type_and_english_subject(self) -> None:
        self.assertTrue(check_title("feature: 新功能"))
        self.assertTrue(check_title("fix: fix timeout"))


class CheckMessageTest(unittest.TestCase):
    def test_valid_message_with_body_and_comments(self) -> None:
        message = "feat(ci): 新增提交信息钩子\n\n正文可以是任意内容。\n# 以 # 开头的是 git 注释\n"
        self.assertEqual(check_message(message), [])

    def test_rejects_bad_subject(self) -> None:
        errors = check_message("update stuff\n")
        self.assertEqual(len(errors), 1)
        self.assertIn("提交信息首行", errors[0])

    def test_rejects_co_author_trailer(self) -> None:
        message = "fix: 修复超时\n\nCo-Authored-By: Someone <someone@example.com>\n"
        self.assertEqual(check_message(message), ["提交信息含 Co-authored-by，请删除该行"])

    def test_co_author_in_comment_is_ignored(self) -> None:
        self.assertEqual(check_message("fix: 修复超时\n# Co-authored-by: x <x@example.com>\n"), [])

    def test_git_generated_subjects_are_allowed(self) -> None:
        for subject in ("Merge branch 'main'", 'Revert "fix: 修复超时"', "fixup! fix: 修复超时"):
            self.assertEqual(check_message(subject + "\n"), [], subject)

    def test_empty_message_is_left_to_git(self) -> None:
        self.assertEqual(check_message("# only comments\n\n"), [])


if __name__ == "__main__":
    unittest.main()
