import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "dockerhub-retention.py"
SPEC = importlib.util.spec_from_file_location("dockerhub_retention", SCRIPT)
retention = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(retention)


class DockerHubRetentionTests(unittest.TestCase):
    def test_keeps_two_highest_stable_versions(self):
        tags = {
            "latest": "newest",
            "1.9.10": "third",
            "1.10.0": "second",
            "2.0.0": "newest",
            "2.0.0-rc": "preview",
            "nightly": "nightly",
        }
        self.assertEqual(
            retention.retention_plan(tags, published_version="2.0.0"),
            (["2.0.0", "1.10.0"], ["1.9.10"]),
        )

    def test_leaves_the_first_release_available(self):
        self.assertEqual(retention.retention_plan({"latest": "one", "1.0.0": "one"}), (["1.0.0"], []))

    def test_refuses_cleanup_while_latest_still_points_to_an_older_version(self):
        tags = {"latest": "old", "1.0.0": "old", "1.0.1": "new"}
        with self.assertRaisesRegex(RuntimeError, "latest must point"):
            retention.retention_plan(tags)

    def test_waits_for_the_published_tag_to_be_visible(self):
        tags = {"latest": "old", "1.0.0": "old"}
        with self.assertRaisesRegex(RuntimeError, "Published tag 1.0.1 is not visible"):
            retention.retention_plan(tags, published_version="1.0.1")


if __name__ == "__main__":
    unittest.main()
