"""Build and independently smoke-test a shared Python 3.13 Lambda ZIP."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "dist" / "fishing-game-lambda.zip"
MODULES = {
    "boto3": "boto3",
    "botocore": "botocore",
    "jmespath": "jmespath",
    "python-dateutil": "dateutil",
    "s3transfer": "s3transfer",
    "six": "six",
    "urllib3": "urllib3",
}
HANDLERS = (
    "fishing",
    "sell",
    "upgrade",
    "market_price",
    "profile",
    "ranking",
    "profile_update",
    "dex_register",
    "rankings",
    "policy",
)
MAX_UNPACKED_BYTES = 250 * 1024 * 1024
_DEV_DIRS = {"tests", "scripts", "docs", "__pycache__", "dist", "build", "venv"}
_LOCK_PATTERN = re.compile(r"([a-z0-9-]+)==([a-z0-9.]+) --hash=sha256:([0-9a-f]{64})")


class BuildError(Exception):
    """Packaging or verification failed."""


def read_lock(path: Path) -> dict[str, tuple[str, str]]:
    lock = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _LOCK_PATTERN.fullmatch(line)
        if match is None:
            raise BuildError(
                "Expected an exact version and SHA-256 for every dependency"
            )
        name, version, digest = match.groups()
        if name in lock:
            raise BuildError("Duplicate runtime dependency in lock")
        lock[name] = version, digest
    if lock.keys() != MODULES.keys():
        raise BuildError("Runtime lock differs from the allowed dependency set")
    return lock


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _member(name: str) -> PurePosixPath:
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts) or "\\" in name or ":" in name:
        raise BuildError("Unsafe archive member path")
    path = PurePosixPath(name)
    if (
        path.suffix.lower() in {".so", ".pyd", ".dll", ".dylib", ".exe", ".pyc", ".pth"}
        or ".so." in path.name.lower()
    ):
        raise BuildError("Native binaries, bytecode and import hooks are excluded")
    return path


def wheel_files(folder: Path, lock: dict[str, tuple[str, str]]) -> dict[str, bytes]:
    wheels = {digest(path): path for path in folder.glob("*.whl")}
    files: dict[str, bytes] = {}
    for name, (version, checksum) in lock.items():
        wheel = wheels.get(checksum)
        if wheel is None:
            raise BuildError(f"Missing hash-matched wheel for {name}=={version}")
        dist = f"{name.replace('-', '_')}-{version}.dist-info"
        if not wheel.name.endswith("-none-any.whl"):
            raise BuildError("Expected a platform-independent Python wheel")
        root = MODULES[name]
        with ZipFile(wheel) as archive:
            metadata = archive.read(f"{dist}/WHEEL").decode("utf-8").splitlines()
            tags = [line[5:] for line in metadata if line.startswith("Tag: ")]
            if (
                "Root-Is-Purelib: true" not in metadata
                or not any(tag in {"py3-none-any", "py313-none-any"} for tag in tags)
                or any(not tag.endswith("-none-any") for tag in tags)
            ):
                raise BuildError("Wheel does not advertise pure Python 3 compatibility")
            for info in archive.infolist():
                if info.is_dir():
                    continue
                path = _member(info.filename)
                first = path.parts[0]
                if first == dist.removesuffix(".dist-info") + ".data" and path.parts[
                    1:2
                ] == ("scripts",):
                    continue  # Standalone wheel CLI scripts are not Lambda dependencies.
                if first not in {root, f"{root}.py", dist} or info.filename in files:
                    raise BuildError("Unexpected or overlapping wheel member")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise BuildError("Symbolic links are excluded from the package")
                files[info.filename] = archive.read(info)
    return files


def _source_member(path: PurePosixPath) -> bool:
    return (
        path.suffix == ".py"
        and not set(path.parts[:-1]).intersection(_DEV_DIRS)
        and all(part.isidentifier() for part in (*path.parts[:-1], path.stem))
        and not path.name.startswith("test_")
    )


def source_files(src: Path) -> dict[str, bytes]:
    pkg = src / "fishing_game"
    if pkg.is_symlink() or pkg.is_junction() or not (pkg / "__init__.py").is_file():
        raise BuildError("Missing or linked fishing_game source package")
    files = {}
    for path in pkg.rglob("*.py"):
        relative = path.relative_to(src)
        if not _source_member(relative):
            continue
        if any(
            entry.is_symlink() or entry.is_junction()
            for entry in (path, *path.parents)
            if entry.is_relative_to(pkg)
        ):
            raise BuildError("Linked source paths are excluded")
        files[relative.as_posix()] = path.read_bytes()
    return files


def write_zip(path: Path, files: dict[str, bytes]) -> None:
    if sum(map(len, files.values())) > MAX_UNPACKED_BYTES:
        raise BuildError("The deployment ZIP exceeds the uncompressed size limit")
    with ZipFile(path, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, ZIP_DEFLATED, compresslevel=9)


def _isolated_environment() -> dict[str, str]:
    # No inherited AWS credentials, Python paths or package-index settings.
    names = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG")
    return {name: os.environ[name] for name in names if name in os.environ}


def download_wheels(destination: Path, lock_path: Path) -> None:
    env = _isolated_environment() | {"PIP_CONFIG_FILE": os.devnull}
    args = [
        sys.executable,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--no-input",
        "--disable-pip-version-check",
        "download",
        "--keyring-provider",
        "disabled",
        "--index-url",
        "https://pypi.org/simple",
        "--require-hashes",
        "--only-binary=:all:",
        "--dest",
        str(destination),
        "-r",
        str(lock_path),
    ]
    # The only executable is this Python interpreter, with explicit arguments.
    subprocess.run(args, env=env, cwd=destination, check=True)  # nosec B603


_PROBE = """
import importlib
import importlib.metadata
import json
import socket
import sys
from pathlib import Path

def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected network or AWS credential lookup")

socket.create_connection = socket.getaddrinfo = forbidden
socket.socket.connect = socket.socket.connect_ex = forbidden
root = Path(sys.argv[1])
versions, modules, handlers = json.loads(sys.argv[2])
sys.path.insert(0, str(root))

import boto3
import botocore.session
boto3.client = boto3.resource = boto3.Session.client = boto3.Session.resource = forbidden
botocore.session.Session.create_client = botocore.session.Session.get_credentials = forbidden

installed = {dist.metadata["Name"].lower(): dist.version
             for dist in importlib.metadata.distributions(path=[str(root)])}
assert installed == versions, "Runtime dependency closure differs from lock"
for name in modules:
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve().is_relative_to(root)
for name in handlers:
    module = importlib.import_module("fishing_game.handler." + name)
    assert Path(module.__file__).resolve().is_relative_to(root)
    response = module.lambda_handler(
        {"body":"{}", "idempotencyKey":"test-key", "source":"aws.events",
         "requestContext":{"authorizer":{"sub":"synthetic"}}}, None,
    )
    assert response["ok"] is False and response["error_code"] == "authentication_required"
    json.dumps(response, allow_nan=False)
    print("PASS", name, "import, fail-closed, JSON")
assert not any("site-packages" in path for path in sys.path)
print("PASS exact runtime dependency versions and isolated imports")
"""


def verify_zip(path: Path, lock: dict[str, tuple[str, str]]) -> None:
    versions = {name: pin[0] for name, pin in lock.items()}
    roots = {"fishing_game", *MODULES.values(), "six.py"} | {
        f"{name.replace('-', '_')}-{version}.dist-info"
        for name, version in versions.items()
    }
    with tempfile.TemporaryDirectory(prefix="fishing-lambda-verify-") as directory:
        target = Path(directory).resolve()
        if target.is_relative_to(ROOT):
            raise BuildError(
                "Verification must use a temporary directory outside the repository"
            )
        with ZipFile(path) as archive:
            members = archive.infolist()
            if (
                len({item.filename for item in members}) != len(members)
                or sum(item.file_size for item in members) > MAX_UNPACKED_BYTES
            ):
                raise BuildError(
                    "Duplicate ZIP paths or uncompressed size limit exceeded"
                )
            for info in members:
                relative = _member(info.filename)
                if (
                    relative.parts[0] not in roots
                    or (
                        relative.parts[0] == "fishing_game"
                        and not _source_member(relative)
                    )
                    or stat.S_ISLNK(info.external_attr >> 16)
                ):
                    raise BuildError("Unexpected deployment ZIP member")
                output = target / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, output.open("xb") as sink:
                    shutil.copyfileobj(source, sink)
        args = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            _PROBE,
            str(target),
            json.dumps([versions, list(MODULES.values()), HANDLERS]),
        ]
        # Fixed verifier code runs via this Python interpreter, without a shell.
        subprocess.run(args, env=_isolated_environment(), cwd=target, check=True)  # nosec B603


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--wheel-dir", type=Path, help="use an offline directory of locked wheels"
    )
    group.add_argument(
        "--verify-only", action="store_true", help="verify the existing dist ZIP"
    )
    args = parser.parse_args(argv)
    try:
        if sys.version_info[:2] != (3, 13):
            raise BuildError("Python 3.13 is required")
        lock_path = ROOT / "requirements-lambda.txt"
        lock = read_lock(lock_path)
        if args.verify_only:
            verify_zip(OUTPUT, lock)
        else:
            OUTPUT.parent.mkdir(exist_ok=True)
            # Stage beside the destination for atomic publication on one volume.
            with tempfile.TemporaryDirectory(
                dir=OUTPUT.parent, prefix=".lambda-build-"
            ) as directory:
                staging = Path(directory)
                wheels = args.wheel_dir
                if wheels is None:
                    wheels = staging / "wheels"
                    wheels.mkdir()
                    download_wheels(wheels, lock_path)
                pending = staging / OUTPUT.name
                write_zip(
                    pending, source_files(ROOT / "src") | wheel_files(wheels, lock)
                )
                verify_zip(pending, lock)
                if not OUTPUT.exists() or digest(pending) != digest(OUTPUT):
                    pending.replace(OUTPUT)
                else:
                    print("PASS rebuilt ZIP matches existing SHA-256")
        print(f"{OUTPUT.relative_to(ROOT)}: {OUTPUT.stat().st_size} bytes")
        print(f"SHA-256: {digest(OUTPUT)}")
    except (
        BuildError,
        BadZipFile,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"Lambda packaging failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
