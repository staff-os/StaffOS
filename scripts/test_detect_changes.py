"""detect_changes.py 的自测：路径到 job 的映射。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from detect_changes import COMPONENTS, IMAGES, detect, detect_images  # noqa: E402


def selected(*files: str) -> set[str]:
    return {name for name, run in detect(list(files)).items() if run}


class DetectTest(unittest.TestCase):
    def test_single_component(self) -> None:
        self.assertEqual(selected("services/llm-proxy/app/proxy.py"), {"llm_proxy"})
        self.assertEqual(selected("plugins/channel-staffos/src/channel.ts"), {"plugins"})
        self.assertEqual(selected("bridges/qwenpaw/channel.py"), {"bridges"})

    def test_dataagent_is_not_wired_yet(self) -> None:
        self.assertEqual(selected("bridges/dataagent/src/index.ts"), set())

    def test_infra_paths(self) -> None:
        self.assertEqual(selected("deploy/deploy.sh"), {"infra"})
        self.assertEqual(selected("services/backend/Dockerfile"), {"backend", "infra"})
        self.assertEqual(selected("docker-compose.yml"), {"infra"})
        self.assertEqual(selected(".github/workflows/type-check.yml"), {"infra"})

    def test_docs_only_runs_nothing(self) -> None:
        self.assertEqual(selected("docs/README.md"), set())

    def test_gate_change_runs_everything(self) -> None:
        self.assertEqual(selected(".github/workflows/quality-gate.yml"), set(COMPONENTS))
        self.assertEqual(selected("scripts/detect_changes.py"), set(COMPONENTS))



class DetectImagesTest(unittest.TestCase):
    def test_pr_builds_only_touched_images(self) -> None:
        self.assertEqual(detect_images("pull_request", ["services/backend/uv.lock"]), ["backend"])
        self.assertEqual(detect_images("pull_request", ["bridges/qwenpaw/channel.py"]), ["qwenpaw"])
        self.assertEqual(detect_images("pull_request", ["plugins/channel-staffos/dist/index.cjs"]), ["backend"])

    def test_source_changes_do_not_rebuild_service_images(self) -> None:
        self.assertEqual(detect_images("pull_request", ["services/backend/app/main.py"]), [])

    def test_shared_build_scripts(self) -> None:
        self.assertEqual(detect_images("pull_request", ["artifacts/common.sh"]), ["qwenpaw", "hermes", "openclaw"])
        self.assertEqual(detect_images("pull_request", ["scripts/ci_image_check.sh"]), list(IMAGES))

    def test_push_builds_nothing_and_schedule_builds_all(self) -> None:
        self.assertEqual(detect_images("push", ["services/backend/uv.lock"]), [])
        self.assertEqual(detect_images("schedule", []), list(IMAGES))


if __name__ == "__main__":
    unittest.main()
