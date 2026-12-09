from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import zipfile
import zlib


_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_RESERVED = re.compile(
    r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:[.]|$)",
    re.IGNORECASE,
)


class HandoffError(Exception):
    """The handoff could not be completed."""


@dataclass(frozen=True)
class UntrackedFile:
    path: str
    data: bytes
    executable: bool


@dataclass(frozen=True)
class Bundle:
    base: str
    staged: bytes
    unstaged: bytes
    untracked: tuple[UntrackedFile, ...] = ()


def portable_parts(path: str) -> list[str]:
    parts = path.split("/")
    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or part.lower() == ".git"
            or part.lower().startswith("git~")
            or part.endswith((".", " "))
            or _RESERVED.match(part)
            or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part)
        ):
            raise HandoffError(f"Path is outside the portable filename set: {path!r}")
    return parts


def check_unique_paths(paths: list[str]) -> None:
    if len(set(paths)) != len(paths):
        raise HandoffError("The file list contains duplicate paths.")
    prefixes: dict[str, str] = {}
    for path in paths:
        parts = portable_parts(path)
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            if prefixes.setdefault(prefix.casefold(), prefix) != prefix:
                raise HandoffError("The file list contains case-colliding paths.")


def describe(data: bytes) -> dict[str, int | str]:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def file_member(index: int) -> str:
    return f"files/{index}"


def write_bundle(path: Path, bundle: Bundle) -> None:
    manifest = {
        "version": 1,
        "base": bundle.base,
        "staged": describe(bundle.staged),
        "unstaged": describe(bundle.unstaged),
        "untracked": [
            {"path": item.path, "executable": item.executable, **describe(item.data)}
            for item in bundle.untracked
        ],
    }
    try:
        output = path.open("xb")
    except FileExistsError:
        raise HandoffError("The bundle path already exists. Choose a new filename.") from None
    try:
        with output, zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
            archive.writestr("staged.patch", bundle.staged)
            archive.writestr("unstaged.patch", bundle.unstaged)
            for index, item in enumerate(bundle.untracked):
                archive.writestr(file_member(index), item.data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def read_payload(archive: zipfile.ZipFile, member: str, record: object) -> bytes:
    if not isinstance(record, dict) or type(record.get("size")) is not int:
        raise HandoffError(f"Invalid manifest record for {member}.")
    if archive.getinfo(member).file_size != record["size"]:
        raise HandoffError(f"Size mismatch for {member}.")
    contents = archive.read(member)
    if describe(contents)["sha256"] != record.get("sha256"):
        raise HandoffError(f"Checksum mismatch for {member}.")
    return contents


def read_bundle(path: Path) -> Bundle:
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise HandoffError("The archive contains duplicate members.")
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest["version"] != 1:
                raise HandoffError("Unsupported bundle manifest version.")
            base = manifest.get("base")
            if not isinstance(base, str) or not _COMMIT.fullmatch(base):
                raise HandoffError("The bundle needs a full base commit ID.")
            entries = manifest.get("untracked")
            if not isinstance(entries, list):
                raise HandoffError("Invalid untracked file list.")
            expected_members = {"manifest.json", "staged.patch", "unstaged.patch"}
            expected_members.update(file_member(i) for i in range(len(entries)))
            if set(names) != expected_members:
                raise HandoffError("The archive members do not match its manifest.")
            untracked = []
            for index, item in enumerate(entries):
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    raise HandoffError("Invalid untracked file path.")
                portable_parts(item["path"])
                if type(item.get("executable")) is not bool:
                    raise HandoffError("Invalid executable flag in an untracked file record.")
                contents = read_payload(archive, file_member(index), item)
                untracked.append(UntrackedFile(item["path"], contents, item["executable"]))
            check_unique_paths([item.path for item in untracked])
            return Bundle(
                base,
                read_payload(archive, "staged.patch", manifest.get("staged")),
                read_payload(archive, "unstaged.patch", manifest.get("unstaged")),
                tuple(untracked),
            )
    except (zipfile.BadZipFile, zlib.error, EOFError, KeyError, ValueError, RuntimeError):
        raise HandoffError("Invalid or unreadable bundle archive.") from None
