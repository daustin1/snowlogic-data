"""Security properties of the workflows, read as text. Not a YAML or syntax check: GitHub does that."""
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def text(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def jobs(name):
    parts = re.split(r"(?m)^  ([a-z]+):\n", text(name).split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


class Workflows(unittest.TestCase):
    def test_no_stored_secret_anywhere(self):
        for path in WORKFLOWS.glob("*.yml"):
            self.assertNotIn("secrets.", path.read_text(encoding="utf-8"), path.name)

    def test_only_the_publish_job_can_write_and_only_its_push_step_gets_the_token(self):
        found = jobs("collect.yml")
        self.assertEqual(["collect", "validate", "publish"], list(found))
        writes = {n: re.findall(r"(?m)^      ([a-z-]+): write$", body) for n, body in found.items()}
        self.assertEqual({"collect": [], "validate": [], "publish": ["contents"]}, writes)
        self.assertEqual(1, text("collect.yml").count("github.token"))
        publish = found["publish"]
        self.assertGreater(publish.index("github.token"), publish.index("validate_trails.py"))
        self.assertIn("github.ref == 'refs/heads/main'", publish)
        self.assertNotIn("pip ", publish)

    def test_the_artifact_and_the_commit_are_restricted_to_one_file(self):
        found = jobs("collect.yml")
        for name in ("validate", "publish"):
            self.assertLess(found[name].index('"f open_trails.json"'), found[name].index("validate_trails.py"))
        publish = found["publish"]
        self.assertLess(publish.index("unexpected changes"), publish.index("git add open_trails.json"))
        self.assertEqual(1, publish.count("git add "))

    def test_nothing_runs_on_a_schedule_until_switched_on(self):
        self.assertIn("vars.COLLECTION_ENABLED == 'true'", jobs("collect.yml")["collect"])
        self.assertIn("default: false", text("collect.yml"))
        self.assertIn("group: collect-open-trails", text("collect.yml"))

    def test_the_test_workflow_cannot_publish_or_collect(self):
        for word in ("git push", "scrape_trails.py", "write", "github.token", "schedule"):
            self.assertNotIn(word, text("test.yml"))

    def test_no_unquoted_value_contains_colon_space(self):
        # "key: a b: c" is invalid YAML, and GitHub then rejects the whole file.
        for path in WORKFLOWS.glob("*.yml"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                m = re.match(r"\s*(?:- )?[\w-]+: (?![|>\"'{\[#])(.*?)(?: #.*)?$", line)
                if m:
                    self.assertNotIn(": ", m.group(1), f"{path.name}:{number}")

    def test_least_privilege_pins_and_no_stored_credentials(self):
        for path in WORKFLOWS.glob("*.yml"):
            body = path.read_text(encoding="utf-8")
            self.assertIn("\npermissions: {}\n", body, path.name)
            for ref in re.findall(r"uses: \S+@(\S+)", body):
                self.assertRegex(ref, r"^[0-9a-f]{40}$", path.name)
            self.assertEqual(body.count("actions/checkout@"), body.count("persist-credentials: false"), path.name)
            self.assertNotIn("pull_request", body, path.name)


if __name__ == "__main__":
    unittest.main()
