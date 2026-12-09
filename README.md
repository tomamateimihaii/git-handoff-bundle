# Git Handoff Bundle

Save unfinished work from an agent or developer checkout to a ZIP and reopen it in a fresh checkout. The bundle preserves staged and unstaged edits separately, including when both edits touch the same file. It can also carry untracked files you select.

## Install

Requires Python 3.11 or later and Git.

```sh
python -m pip install git+https://github.com/tomamateimihaii/git-handoff-bundle.git
```

## Capture, inspect, and resume

Capture from a checkout. Repeat `--include` for each untracked file you want to carry, using repository-relative paths.

```sh
git-handoff-bundle capture ../investigation.zip --include notes/review.txt
git-handoff-bundle inspect ../investigation.zip
```

Restore from a local checkout that has the base commit shown by `inspect`. The target directory should be a new path with an existing parent directory.

```sh
git-handoff-bundle restore investigation.zip ./resumed --repo ./existing-clone
git -C ./resumed status --short
git -C ./resumed diff --cached
git -C ./resumed diff
```

The new checkout starts at the bundle's exact base commit on detached HEAD. Use `git -C ./resumed switch -c resumed-task` when you want to commit the work on a branch.

For a complete example, run [examples/demo.py](examples/demo.py) from a clone of this repo after installation. It takes a partially staged README and a new test plan from one temporary checkout to another.

```sh
python examples/demo.py
```

## What goes in the bundle

- Two binary-capable Git patches and the base commit ID. A separate patch for each layer preserves partial staging.
- Regular non-ignored untracked files named with `--include`. Untracked files use portable relative paths.
- A manifest with sizes and SHA-256 checksums. `inspect --format json` verifies them and lists each layer's paths.

The ZIP contains your unfinished code. Restore checks the supplied base commit, applies both patches in a temporary local clone, and publishes the new directory after verifying the result. The source checkout stays in place. Resolve merge conflicts and save submodule changes separately before capture.

The destination needs the base commit in its local Git history. Capture includes Git's view of tracked changes, so checkout filters and platform-specific file modes need to produce equivalent Git content when you restore. The archive is an ordinary ZIP and the patch members can also be inspected with Git.

## Why preserve both layers?

Development handoffs can fail while moving uncommitted changes between machines. A portable snapshot lets a developer transfer the changes separately and inspect what will be brought over. [Reported cross-host handoff issue](https://github.com/openai/codex/issues/31719)

## Develop

```sh
python -m pip install .
python -m unittest discover -s tests -v
```
