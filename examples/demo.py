"""Transfer a partially staged file and a new test plan between two checkouts."""

from pathlib import Path
import subprocess
import sys
import tempfile


def git(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Demo",
         "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false", *arguments],
        check=True,
    )


def handoff(*arguments: str) -> None:
    subprocess.run([sys.executable, "-m", "git_handoff_bundle", *arguments], check=True)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="git-handoff-demo-") as directory:
        folder = Path(directory)
        source = folder / "first checkout"
        source.mkdir()
        git(source, "init", "--initial-branch=main")
        git(source, "config", "core.autocrlf", "false")
        readme = source / "README.md"
        readme.write_bytes(b"# Sample\n\nPut the first task here.\n")
        git(source, "add", "README.md")
        git(source, "commit", "-m", "Add initial README")
        readme.write_bytes(b"# Sample\n\nThe first task passed.\n")
        git(source, "add", "README.md")
        readme.write_bytes(b"# Sample\n\nThe first task passed.\nThe second task still needs review.\n")
        (source / "test-plan.txt").write_bytes(b"Review the second task.\n")

        bundle = str(folder / "handoff.zip")
        destination = folder / "resumed checkout"
        handoff("capture", bundle, "--repo", str(source), "--include", "test-plan.txt")
        handoff("inspect", bundle)
        handoff("restore", bundle, str(destination), "--repo", str(source))
        git(destination, "status", "--short")


if __name__ == "__main__":
    main()
