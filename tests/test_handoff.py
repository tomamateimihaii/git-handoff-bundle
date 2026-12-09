import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="git handoff tests ")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.source = self.folder / "source repo"
        self.source.mkdir()
        self.bundle = self.folder / "handoff.zip"
        self.restored = self.folder / "restored repo"
        self.environment = os.environ.copy()
        self.environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONUTF8="1")
        self.git("init", "--initial-branch=main")
        self.git("config", "core.autocrlf", "false")
        self.write("example.txt", b"original\n")
        self.write("data.bin", b"\x00original\xff")
        self.write(".gitignore", b"local-settings.txt\n")
        self.git("add", ".")
        self.git("commit", "-m", "Create sample repository")

    def git(self, *args, root=None):
        return subprocess.run(
            ["git", "-C", str(root or self.source), "-c", "user.name=Test",
             "-c", "user.email=test@example.invalid", *args],
            env=self.environment,
            capture_output=True,
            check=True,
        ).stdout

    def write(self, name, contents):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)

    def run_handoff(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "git_handoff_bundle", *args],
            env=self.environment,
            cwd=self.folder,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )

    def capture(self, *args, root=None):
        return self.run_handoff("capture", str(self.bundle), "--repo", str(root or self.source), *args)

    def restore(self, *, root=None):
        return self.run_handoff("restore", str(self.bundle), str(self.restored),
                                "--repo", str(root or self.source))

    def rewrite_bundle(self, transform):
        with zipfile.ZipFile(self.bundle) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        transform(entries)
        with zipfile.ZipFile(self.bundle, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)

    def test_round_trip_preserves_staging_binary_and_selected_untracked(self):
        self.write("example.txt", b"staged\n")
        self.write("data.bin", b"\x00staged\xff")
        self.git("add", "example.txt", "data.bin")
        self.write("example.txt", b"original\n")
        self.write("data.bin", b"\x00unstaged\xff")
        self.write("notes/my review.txt", b"next step\n")
        self.write("excluded.txt", b"outside selection\n")
        self.write("local-settings.txt", b"ignored\n")
        old_index = self.git("show", ":example.txt")
        old_status = self.git("status", "--short", "-z")
        self.assertEqual(self.git("diff", "HEAD", "--", "example.txt"), b"")
        captured = self.capture("--include", "notes/my review.txt")
        self.assertEqual(captured.returncode, 0, captured.stderr)

        inspected = self.run_handoff("inspect", str(self.bundle), "--format", "json")
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        report = json.loads(inspected.stdout)
        self.assertEqual(report["staged_paths"], ["data.bin", "example.txt"])
        self.assertEqual(report["unstaged_paths"], ["data.bin", "example.txt"])
        self.assertEqual(report["untracked_paths"], ["notes/my review.txt"])

        restored = self.restore()
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", root=self.restored).decode().strip(), report["base"])
        self.assertEqual(self.git("show", ":example.txt", root=self.restored), old_index)
        self.assertEqual((self.restored / "example.txt").read_bytes(), b"original\n")
        self.assertEqual((self.restored / "data.bin").read_bytes(), b"\x00unstaged\xff")
        self.assertEqual(self.git("show", ":data.bin", root=self.restored), b"\x00staged\xff")
        self.assertEqual((self.restored / "notes/my review.txt").read_bytes(), b"next step\n")
        self.assertFalse((self.restored / "excluded.txt").exists())
        self.assertFalse((self.restored / "local-settings.txt").exists())
        self.assertEqual(self.git("status", "--short", "-z"), old_status)

    def test_intent_to_add_and_staged_deletion_survive(self):
        self.git("rm", "example.txt")
        self.write("planned.txt", b"some work\n")
        self.git("add", "-N", "planned.txt")
        captured = self.capture()
        self.assertEqual(captured.returncode, 0, captured.stderr)
        restored = self.restore()
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.git("status", "--short", "-z", root=self.restored),
                         self.git("status", "--short", "-z"))

    def test_linked_source_worktree(self):
        linked = self.folder / "linked checkout"
        self.git("worktree", "add", "--detach", str(linked), "HEAD")
        (linked / "example.txt").write_bytes(b"worktree-only edit\n")
        captured = self.capture(root=linked)
        self.assertEqual(captured.returncode, 0, captured.stderr)
        restored = self.restore(root=linked)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((self.restored / "example.txt").read_bytes(), b"worktree-only edit\n")
        self.assertEqual((self.source / "example.txt").read_bytes(), b"original\n")

    def test_receiving_repository_can_be_an_independent_clone(self):
        receiver = self.folder / "receiving repository"
        self.git("clone", "--no-hardlinks", str(self.source), str(receiver))
        self.write("example.txt", b"unfinished source edit\n")
        captured = self.capture()
        self.assertEqual(captured.returncode, 0, captured.stderr)
        restored = self.restore(root=receiver)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((self.restored / "example.txt").read_bytes(), b"unfinished source edit\n")
        self.assertEqual((receiver / "example.txt").read_bytes(), b"original\n")
        self.assertEqual(self.git("status", "--short", root=receiver), b"")

    def test_no_changes_and_ignored_selection_are_rejected(self):
        self.write("local-settings.txt", b"excluded\n")
        empty = self.capture()
        self.assertEqual(empty.returncode, 2)
        self.assertIn("No tracked changes", empty.stderr)
        selected = self.capture("--include", "local-settings.txt")
        self.assertEqual(selected.returncode, 2)
        self.assertIn("non-ignored file", selected.stderr)
        self.assertFalse(self.bundle.exists())

    def test_capture_does_not_replace_an_existing_bundle(self):
        self.write("example.txt", b"new\n")
        self.bundle.write_bytes(b"existing file")
        result = self.capture()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.bundle.read_bytes(), b"existing file")

    def test_destination_exists_and_stays_intact(self):
        self.write("example.txt", b"new\n")
        self.assertEqual(self.capture().returncode, 0)
        self.restored.mkdir()
        sentinel = self.restored / "keep.txt"
        sentinel.write_bytes(b"my existing work\n")
        result = self.restore()
        self.assertEqual(result.returncode, 2)
        self.assertIn("destination already exists", result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"my existing work\n")

    def test_corrupted_payload_is_detected_before_restore(self):
        self.write("example.txt", b"new\n")
        self.assertEqual(self.capture().returncode, 0)
        self.rewrite_bundle(lambda entries: entries.update({
            "unstaged.patch": b" " + entries["unstaged.patch"][1:],
        }))
        result = self.restore()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Checksum mismatch", result.stderr)
        self.assertFalse(self.restored.exists())

    def test_manifest_path_outside_checkout_is_rejected(self):
        self.write("note.txt", b"note\n")
        self.assertEqual(self.capture("--include", "note.txt").returncode, 0)

        def change_path(entries):
            manifest = json.loads(entries["manifest.json"])
            manifest["untracked"][0]["path"] = "../outside.txt"
            entries["manifest.json"] = json.dumps(manifest).encode()

        self.rewrite_bundle(change_path)
        result = self.restore()
        self.assertEqual(result.returncode, 2)
        self.assertIn("portable filename", result.stderr)
        self.assertFalse(self.restored.exists())
        self.assertFalse((self.folder / "outside.txt").exists())

    def test_unavailable_base_is_rejected(self):
        self.write("example.txt", b"new\n")
        self.assertEqual(self.capture().returncode, 0)

        def change_base(entries):
            manifest = json.loads(entries["manifest.json"])
            manifest["base"] = "0" * 40
            entries["manifest.json"] = json.dumps(manifest).encode()

        self.rewrite_bundle(change_base)
        result = self.restore()
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not have base commit", result.stderr)
        self.assertFalse(self.restored.exists())

    def test_failed_patch_does_not_leave_a_destination(self):
        self.write("example.txt", b"pending change\n")
        self.assertEqual(self.capture().returncode, 0)
        self.write("example.txt", b"unrelated base content\n")
        self.git("add", "example.txt")
        self.git("commit", "-m", "Unrelated change")
        unrelated = self.git("rev-parse", "HEAD").decode().strip()

        def change_base(entries):
            manifest = json.loads(entries["manifest.json"])
            manifest["base"] = unrelated
            entries["manifest.json"] = json.dumps(manifest).encode()

        self.rewrite_bundle(change_base)
        result = self.restore()
        self.assertEqual(result.returncode, 2)
        self.assertIn("patch does not apply", result.stderr)
        self.assertFalse(self.restored.exists())
        self.assertFalse(list(self.folder.glob(".git-handoff-*")))
        self.assertEqual(self.git("status", "--short"), b"")
