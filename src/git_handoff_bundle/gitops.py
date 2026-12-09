import os
from pathlib import Path
import stat
import subprocess
import tempfile

from .bundle import Bundle, HandoffError, UntrackedFile, check_unique_paths, portable_parts


_REPO_ENV = {
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_DIR", "GIT_INDEX_FILE",
    "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_QUARANTINE_PATH", "GIT_WORK_TREE",
}
_PATCH_OPTIONS = (
    "--binary", "--full-index", "--no-color", "--no-ext-diff", "--no-textconv",
    "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "--unified=3",
    "--inter-hunk-context=0", "--diff-algorithm=myers", "--no-indent-heuristic",
    "--ignore-submodules=none", "--ita-invisible-in-index",
)


def git(directory: Path, *args: str, data: bytes | None = None) -> bytes:
    environment = {key: value for key, value in os.environ.items() if key not in _REPO_ENV}
    environment["GIT_ALLOW_PROTOCOL"] = "file"
    result = subprocess.run(
        [
            "git", "--no-pager", "--no-optional-locks", "-c", "core.quotepath=true",
            "-c", "core.protectNTFS=true", "-c", "core.protectHFS=true",
            "-C", str(directory), *args,
        ],
        input=data,
        capture_output=True,
        env=environment,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise HandoffError(detail or f"Git exited with code {result.returncode}.")
    return result.stdout


def checkout_root(directory: Path) -> Path:
    root = git(directory, "rev-parse", "--show-toplevel").rstrip(b"\r\n")
    return Path(root.decode("utf-8", errors="surrogateescape")).resolve()


def tracked_changes(root: Path) -> Bundle:
    status = git(
        root, "status", "--porcelain=v2", "-z", "--untracked-files=no",
        "--no-renames", "--ignore-submodules=none",
    )
    for row in status.split(b"\0"):
        if row.startswith(b"u "):
            raise HandoffError("Resolve the unmerged index entries before capturing.")
        if row.startswith(b"1 ") and row.split(b" ", 3)[2].startswith(b"S"):
            raise HandoffError("Submodule changes require a separate handoff.")
    base = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    return Bundle(
        base,
        git(root, "diff", *_PATCH_OPTIONS, "--cached", base, "--"),
        git(root, "diff", *_PATCH_OPTIONS, "--"),
    )


def patch_paths(root: Path, patch: bytes) -> list[str]:
    if not patch:
        return []
    stats = git(root, "apply", "--numstat", "-z", "-", data=patch)
    paths = []
    for row in stats.split(b"\0"):
        if not row:
            continue
        fields = row.split(b"\t", 2)
        if len(fields) != 3 or not fields[2]:
            raise HandoffError("Expected a patch with explicit additions and deletions.")
        path = fields[2].decode("utf-8", errors="surrogateescape")
        paths.append(path)
    check_unique_paths(paths)
    return paths


def untracked_path(root: Path, path: str, *, create_parents: bool) -> Path:
    parts = portable_parts(path)
    parent = root
    for part in parts[:-1]:
        parent /= part
        if create_parents:
            parent.mkdir(exist_ok=True)
        metadata = parent.lstat()
        reparse_point = getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if not stat.S_ISDIR(metadata.st_mode) or reparse_point:
            raise HandoffError(f"Untracked path crosses a linked or non-directory entry: {path!r}")
    return parent / parts[-1]


def read_untracked(root: Path, selected: list[str]) -> tuple[UntrackedFile, ...]:
    if not selected:
        return ()
    available = git(root, "ls-files", "--others", "--exclude-standard", "-z")
    names = {path.decode("utf-8", errors="surrogateescape") for path in available.split(b"\0")}
    files = []
    for relative in selected:
        path = untracked_path(root, relative, create_parents=False)
        if relative not in names:
            raise HandoffError(f"Choose an untracked, non-ignored file: {relative!r}")
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise HandoffError(f"Untracked selection must be a regular file: {relative!r}")
        files.append(UntrackedFile(relative, path.read_bytes(), bool(mode & stat.S_IXUSR)))
    return tuple(files)


def capture(root: Path, includes: list[str]) -> Bundle:
    selected = [path.removeprefix("./") for path in includes]
    check_unique_paths(selected)
    tracked = tracked_changes(root)
    files = read_untracked(root, selected)
    patch_paths(root, tracked.staged)
    patch_paths(root, tracked.unstaged)
    if tracked != tracked_changes(root) or files != read_untracked(root, selected):
        raise HandoffError("The checkout changed during capture. Retry after writes finish.")
    if not (tracked.staged or tracked.unstaged or files):
        raise HandoffError("No tracked changes or selected untracked files to capture.")
    return Bundle(tracked.base, tracked.staged, tracked.unstaged, files)


def write_untracked(root: Path, item: UntrackedFile) -> None:
    path = untracked_path(root, item.path, create_parents=True)
    with path.open("xb") as output:
        output.write(item.data)
    if item.executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


def publish_checkout(staging: Path, target: Path) -> None:
    if os.name == "nt":
        staging.rename(target)
        return
    target.mkdir()
    try:
        staging.rename(target)
    except OSError:
        try:
            target.rmdir()
        except OSError:
            pass
        raise


def restore(root: Path, target: Path, bundle: Bundle) -> None:
    target = target.parent.resolve(strict=True) / target.name
    if target.exists() or target.is_symlink():
        raise HandoffError("The destination already exists. Choose a new directory.")
    try:
        git(root, "cat-file", "-e", f"{bundle.base}^{{commit}}")
    except HandoffError:
        raise HandoffError(f"The source checkout does not have base commit {bundle.base}.") from None
    with tempfile.TemporaryDirectory(prefix=".git-handoff-", dir=target.parent) as scratch:
        stage = Path(scratch)
        hooks = stage / "empty-template"
        hooks.mkdir()
        checkout = stage / "checkout"

        git(
            root, "clone", "--local", "--no-hardlinks", "--dissociate", "--no-checkout",
            "--origin", "handoff-source", "--template", str(hooks), "--", str(root), str(checkout),
        )
        git(checkout, "-c", f"core.hooksPath={hooks}", "checkout", "--detach", bundle.base)
        patch_paths(checkout, bundle.staged)
        working_paths = patch_paths(checkout, bundle.unstaged)
        if bundle.staged:
            git(checkout, "apply", "--index", "--whitespace=nowarn", "-", data=bundle.staged)
        if bundle.unstaged:
            git(checkout, "apply", "--whitespace=nowarn", "-", data=bundle.unstaged)
            indexed = {
                path.decode("utf-8", errors="surrogateescape")
                for path in git(checkout, "ls-files", "-z").split(b"\0")
            }
            additions = [path for path in working_paths if path not in indexed]
            if additions:
                git(checkout, "--literal-pathspecs", "add", "--intent-to-add", "--force", "--", *additions)
        for item in bundle.untracked:
            write_untracked(checkout, item)
        if tracked_changes(checkout) != Bundle(bundle.base, bundle.staged, bundle.unstaged):
            raise HandoffError("Restored Git changes differ from the bundle in this checkout.")
        publish_checkout(checkout, target)
