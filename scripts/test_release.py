import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from release import TARGETS, checked_version, checksum, publish, verify_archive

SHA = "a" * 40
ENV = {
    "GH_REPO": "WhyFaust/fmem", "GITHUB_SHA": SHA,
    "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main",
}


class Fixture:
    def __init__(self):
        self.main = SHA
        self.releases = []
        self.refs = []
        self.calls = []
        self.fail_upload = False
        self.bad_digest = False

    def gh(self, *args):
        if args[:2] == ("release", "create"):
            self.calls.append(args[1])
            self.releases.append({"tag_name": args[2], "draft": True, "target_commitish": args[5]})
        elif args[:2] == ("release", "upload"):
            self.calls.append(args[1])
            if self.fail_upload:
                raise subprocess.CalledProcessError(1, args)
            files = [Path(name) for name in args[3:-1]]
            self.releases[-1]["assets"] = [
                {"name": file.name, "state": "uploaded", "size": file.stat().st_size,
                 "digest": "bad" if self.bad_digest else f"sha256:{checksum(file)}"}
                for file in files
            ]
        elif args[:2] == ("release", "edit"):
            self.calls.append(args[1])
            self.releases[-1]["draft"] = False
        elif args[:4] == ("api", "--paginate", "--slurp", "repos/WhyFaust/fmem/releases"):
            return json.dumps([self.releases])
        elif "/git/ref/heads/main" in args[1]:
            return self.main
        elif "/git/matching-refs/" in args[1]:
            return json.dumps(self.refs)
        elif "/commits/" in args[1]:
            return SHA
        else:
            raise AssertionError(args)
        return ""


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist = Path(temp.name)
        for target in TARGETS:
            (self.dist / f"fmem-{target}.zip").write_bytes(target.encode())
        self.hub = Fixture()

    def publish(self, env=ENV):
        publish("0.1.2", self.dist, env, self.hub.gh)

    def test_exact_release_published_once(self):
        self.publish()
        self.publish()
        self.assertEqual(self.hub.calls, ["create", "upload", "edit"])
        self.assertEqual(self.hub.releases[0]["target_commitish"], SHA)
        self.assertEqual(len(self.hub.releases[0]["assets"]), 5)
        self.assertEqual(len((self.dist / "SHA256SUMS").read_text().splitlines()), 4)

    def test_pr_manual_tag_and_stale_main_never_publish(self):
        for env in (
            {**ENV, "GITHUB_EVENT_NAME": "pull_request"},
            {**ENV, "GITHUB_EVENT_NAME": "workflow_dispatch"},
            {**ENV, "GITHUB_REF": "refs/tags/v0.1.2"},
            {**ENV, "GH_REPO": "Someone/fmem"},
        ):
            with self.assertRaises(ValueError):
                self.publish(env)
        self.hub.main = "b" * 40
        self.publish()
        self.assertEqual(self.hub.calls, [])

    def test_missing_archive_or_foreign_tag_never_creates_draft(self):
        self.hub.refs = [{"ref": "refs/tags/v0.1.2"}]
        with self.assertRaisesRegex(ValueError, "существующий тег"):
            self.publish()
        self.hub.refs = [{"ref": "refs/tags/v0.1.20"}]
        (self.dist / f"fmem-{TARGETS[0]}.zip").unlink()
        with self.assertRaisesRegex(ValueError, "четыре"):
            self.publish()
        self.assertEqual(self.hub.calls, [])

    def test_failed_or_wrong_upload_stays_draft_and_retry_succeeds(self):
        self.hub.fail_upload = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()
        self.assertTrue(self.hub.releases[0]["draft"])
        self.hub.main = "b" * 40
        self.hub.fail_upload, self.hub.bad_digest = False, True
        with self.assertRaisesRegex(ValueError, "не совпадают"):
            self.publish()
        self.assertTrue(self.hub.releases[0]["draft"])
        self.hub.bad_digest = False
        self.publish()
        self.assertEqual(self.hub.calls, ["create", "upload", "upload", "upload", "edit"])

    def test_newer_version_or_foreign_draft_is_not_overwritten(self):
        for entry in (
            {"tag_name": "v0.1.3", "draft": False},
            {"tag_name": "v0.1.2", "draft": True, "target_commitish": "b" * 40},
        ):
            self.hub.releases = [entry]
            with self.assertRaises(ValueError):
                self.publish()
        self.assertEqual(self.hub.calls, [])

    def test_archive_has_exact_binary_bytes_and_plugin_version(self):
        target = TARGETS[0]
        binary = self.dist / "fmem"
        binary.write_bytes(b"proper binary")
        archive = self.dist / f"fmem-{target}.zip"
        for version, contents, passes in (
            ("0.1.2", b"proper binary", True),
            ("0.1.1", b"proper binary", False),
            ("0.1.2", b"wrong binary", False),
        ):
            with ZipFile(archive, "w") as out:
                out.writestr(binary.name, contents)
                out.writestr(".codex-plugin/plugin.json", json.dumps({"version": version}))
            if passes:
                verify_archive(archive, binary, "0.1.2")
            else:
                with self.assertRaisesRegex(ValueError, "не совпадает"):
                    verify_archive(archive, binary, "0.1.2")

    def test_declared_versions_must_match(self):
        plugin = self.dist / "plugin/.codex-plugin"
        plugin.mkdir(parents=True)
        marketplace = self.dist / ".agents/plugins/marketplace.json"
        marketplace.parent.mkdir(parents=True)
        marketplace.write_text('{"plugins":[{"source":{"path":"./plugin"}}]}')
        (self.dist / "Cargo.toml").write_text('[package]\nversion = "0.1.2"\n')
        (self.dist / "Cargo.lock").write_text('[[package]]\nname = "fmem"\nversion = "0.1.2"\n')
        (plugin / "plugin.json").write_text('{"version":"0.1.2"}')
        self.assertEqual(checked_version(self.dist), "0.1.2")
        (plugin / "plugin.json").write_text('{"version":"0.1.1"}')
        with self.assertRaises(ValueError):
            checked_version(self.dist)


if __name__ == "__main__":
    unittest.main()
