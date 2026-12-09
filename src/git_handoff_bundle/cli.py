import argparse
import json
from pathlib import Path
import sys
import tempfile

from .bundle import Bundle, HandoffError, read_bundle, write_bundle
from .gitops import capture, checkout_root, patch_paths, restore


def inspect_bundle(bundle: Bundle, output: str) -> str:
    with tempfile.TemporaryDirectory(prefix="git-handoff-inspect-") as scratch:
        directory = Path(scratch)
        report = {
            "base": bundle.base,
            "staged_paths": patch_paths(directory, bundle.staged),
            "unstaged_paths": patch_paths(directory, bundle.unstaged),
            "untracked_paths": [item.path for item in bundle.untracked],
        }
    if output == "json":
        return json.dumps(report, indent=2)
    lines = [f"Base commit {bundle.base}"]
    for label, key in [
        ("Staged", "staged_paths"),
        ("Unstaged", "unstaged_paths"),
        ("Selected untracked", "untracked_paths"),
    ]:
        paths = report[key]
        lines += ["", f"{label} files ({len(paths)})", *[f"  {path!r}" for path in paths]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="git-handoff-bundle",
        description="Package Git changes for another checkout while preserving staging.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("capture", help="write a bundle from the current checkout")
    pack.add_argument("bundle", type=Path, help="path for the new ZIP")
    pack.add_argument("--repo", type=Path, default=Path.cwd(), help="source checkout")
    pack.add_argument("--include", action="append", default=[], metavar="PATH",
                      help="add one non-ignored untracked file by its repository-relative path")
    inspect = commands.add_parser("inspect", help="verify the archive and list changed paths")
    inspect.add_argument("bundle", type=Path)
    inspect.add_argument("--format", choices=("text", "json"), default="text")
    unpack = commands.add_parser("restore", help="recreate the unfinished work in a new local checkout")
    unpack.add_argument("bundle", type=Path)
    unpack.add_argument("destination", type=Path, help="path for the new checkout")
    unpack.add_argument("--repo", type=Path, default=Path.cwd(),
                        help="local checkout containing the named base commit")
    args = parser.parse_args(argv)

    try:
        if args.command == "capture":
            bundle = capture(checkout_root(args.repo.resolve(strict=True)), args.include)
            write_bundle(args.bundle, bundle)
            print(f"Wrote {str(args.bundle)!r} at base {bundle.base}.")
        elif args.command == "inspect":
            print(inspect_bundle(read_bundle(args.bundle), args.format))
        else:
            bundle = read_bundle(args.bundle)
            restore(checkout_root(args.repo.resolve(strict=True)), args.destination, bundle)
            print(f"Restored {str(args.destination)!r} at base {bundle.base}.")
        return 0
    except (HandoffError, OSError) as error:
        message = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in str(error))
        print(f"git-handoff-bundle - {message}", file=sys.stderr)
        return 2
