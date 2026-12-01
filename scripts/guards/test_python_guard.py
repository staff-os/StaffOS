"""python_guard.py 的测试：每个用例在临时 git 仓库里构造基线与改动后运行守卫。

运行：python -m unittest discover -s scripts/guards -p "test_*.py"
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parent / "python_guard.py"
API = "services/backend/app/api"
SVC = "services/backend/app/services"
TESTS = "services/backend/tests"


class GuardRepo:
    def __init__(self, root: Path):
        self.root = root
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "guard@example.com")
        self.git("config", "user.name", "guard")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")

    def commit(self, message: str = "c") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def guard(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        return subprocess.run(
            [sys.executable, str(GUARD), *args],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", env=env,
        )


class PythonGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = GuardRepo(Path(self._tmp.name))
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))
        """)
        self.repo.write(f"{SVC}/items.py", """
            def helper(x):
                return x
        """)
        self.repo.commit("base")

    def tearDown(self):
        self._tmp.cleanup()

    def assertBlocked(self, result, rule):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"[{rule}]", result.stdout)

    def assertPassed(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_new_sql_in_api_is_blocked(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def create_item(db, item):
                db.add(item)
                await db.commit()
        """)
        result = self.repo.guard("--base-rev", "HEAD")
        self.assertBlocked(result, "no-new-api-sql")
        self.assertIn("items.py:5:", result.stdout)
        self.assertIn("items.py:6:", result.stdout)

    def test_existing_sql_untouched_passes(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                # 只加了一行注释
                return await db.execute(select(Item))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_reformatting_existing_call_passes(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(
                    select(Item)
                )
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_moving_code_between_files_passes(self):
        self.repo.write(f"{API}/items.py", """
            from .queries import list_items
        """)
        self.repo.write(f"{API}/queries.py", """
            async def list_items(db):
                return await db.execute(select(Item))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_moving_sql_into_services_passes(self):
        self.repo.write(f"{API}/items.py", """
            from app.services.items import list_items
        """)
        self.repo.write(f"{SVC}/items.py", """
            def helper(x):
                return x

            async def list_items(db):
                return await db.execute(select(Item))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_ignore_with_reason_passes(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def ping(db):
                # guard-ignore: no-new-api-sql -- 健康检查只需一次 SELECT 1
                await db.execute(text("SELECT 1"))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_ignore_without_reason_is_blocked(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def ping(db):
                await db.execute(text("SELECT 1"))  # guard-ignore: no-new-api-sql
        """)
        self.assertBlocked(self.repo.guard("--base-rev", "HEAD"), "no-new-api-sql")

    def test_ignore_for_other_rule_does_not_apply(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def ping(db):
                await db.execute(text("SELECT 1"))  # guard-ignore: no-new-any -- 不相干
        """)
        self.assertBlocked(self.repo.guard("--base-rev", "HEAD"), "no-new-api-sql")

    def test_sql_outside_api_is_not_api_sql(self):
        self.repo.write(f"{SVC}/items.py", """
            def helper(x):
                return x

            async def count(db):
                return await db.scalar(select(Item))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD", "--rule", "no-new-api-sql"))

    def test_new_mock_in_tests_is_blocked(self):
        self.repo.write(f"{TESTS}/test_items.py", """
            from unittest.mock import AsyncMock

            def test_x():
                db = AsyncMock()
                assert db
        """)
        self.assertBlocked(self.repo.guard("--base-rev", "HEAD"), "no-new-test-mock")

    def test_physical_delete_getattr_and_any_are_blocked(self):
        self.repo.write(f"{SVC}/items.py", """
            from typing import Any

            def helper(x):
                return x

            async def purge(db, item, name: Any) -> dict[str, Any]:
                await db.delete(item)
                return getattr(item, name)
        """)
        result = self.repo.guard("--base-rev", "HEAD")
        for rule in ("no-new-physical-delete", "no-new-getattr", "no-new-any"):
            self.assertBlocked(result, rule)

    def test_staged_mode_only_sees_index(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def create_item(db, item):
                db.add(item)
        """)
        # 未暂存：--staged 不应看到
        self.assertPassed(self.repo.guard("--staged"))
        self.repo.git("add", "-A")
        self.assertBlocked(self.repo.guard("--staged"), "no-new-api-sql")

    def test_commit_range_mode(self):
        self.repo.write(f"{API}/items.py", """
            async def list_items(db):
                return await db.execute(select(Item))

            async def create_item(db, item):
                db.add(item)
        """)
        self.repo.commit("add create")
        self.assertBlocked(self.repo.guard("--base-rev", "HEAD^1", "--head-rev", "HEAD"), "no-new-api-sql")
        self.assertPassed(self.repo.guard("--base-rev", "HEAD", "--head-rev", "HEAD"))

    def test_deleting_a_file_with_violations_passes(self):
        self.repo.git("rm", "-q", f"{API}/items.py")
        self.assertPassed(self.repo.guard("--staged"))

    def test_skill_scripts_under_app_data_are_excluded(self):
        self.repo.write("services/backend/app/data/skill_scripts/tool.py", """
            from typing import Any

            def run(payload: Any) -> None:
                print(getattr(payload, "x"))
        """)
        self.assertPassed(self.repo.guard("--base-rev", "HEAD"))

    def test_bad_revision_exits_2(self):
        self.assertEqual(self.repo.guard("--base-rev", "no-such-rev").returncode, 2)


if __name__ == "__main__":
    unittest.main()
