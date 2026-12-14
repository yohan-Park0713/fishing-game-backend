import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from scripts import build_lambda as build


def test_deployment_probe_covers_all_supported_entrypoints():
    assert set(build.HANDLERS) == {
        "fishing",
        "sell",
        "upgrade",
        "market_price",
        "profile",
        "profile_update",
        "dex_register",
        "rankings",
        "policy",
        "ranking",
    }


def test_source_allowlist_and_zip_are_reproducible(tmp_path):
    src = tmp_path / "src"
    package = src / "fishing_game"
    (package / "tests").mkdir(parents=True)
    for name in (
        "__init__.py",
        "feature.py",
        "test_feature.py",
        "tests/helper.py",
        ".env",
        "local.pem",
    ):
        (package / name).write_text("sample\n", encoding="utf-8")
    files = build.source_files(src)
    assert set(files) == {"fishing_game/__init__.py", "fishing_game/feature.py"}
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    build.write_zip(first, files)
    build.write_zip(second, dict(reversed(list(files.items()))))
    assert build.digest(first) == build.digest(second)
    with ZipFile(first) as package_zip:
        assert package_zip.namelist() == sorted(files)
        assert package_zip.getinfo("fishing_game/feature.py").date_time == (
            1980,
            1,
            1,
            0,
            0,
            0,
        )


def test_wheel_requires_exact_hash_and_keeps_package_data_not_cli(tmp_path):
    wheel = tmp_path / "jmespath-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "jmespath-1.0.dist-info/WHEEL", "Root-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr("jmespath/data.json", "{}")
        archive.writestr("jmespath-1.0.data/scripts/jp.py", "standalone script")
    with pytest.raises(build.BuildError, match="hash-matched"):
        build.wheel_files(tmp_path, {"jmespath": ("1.0", "0" * 64)})
    files = build.wheel_files(tmp_path, {"jmespath": ("1.0", build.digest(wheel))})
    assert set(files) == {"jmespath-1.0.dist-info/WHEEL", "jmespath/data.json"}


@pytest.mark.parametrize(
    "member",
    [
        "jmespath/../../outside.py",
        "jmespath/native.pyd",
        "jmespath/test.so.1",
        "jmespath/setup.pth",
    ],
)
def test_invalid_wheel_members_are_rejected(tmp_path, member):
    wheel = tmp_path / "jmespath-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "jmespath-1.0.dist-info/WHEEL", "Root-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr(member, "")
    with pytest.raises(build.BuildError):
        build.wheel_files(tmp_path, {"jmespath": ("1.0", build.digest(wheel))})


def test_verify_extracts_outside_repo_with_isolated_subprocess(tmp_path, monkeypatch):
    archive = tmp_path / "artifact.zip"
    build.write_zip(archive, {"fishing_game/__init__.py": b""})
    visited = []

    def inspect(args, *, env, cwd, check):
        assert not cwd.is_relative_to(build.ROOT)
        assert (cwd / "fishing_game" / "__init__.py").is_file()
        assert args[1:5] == ["-I", "-S", "-B", "-c"]
        assert args[-2] == str(cwd)
        assert json.loads(args[-1])[-1] == list(build.HANDLERS)
        assert check and "PYTHONPATH" not in env and "AWS_ACCESS_KEY_ID" not in env
        visited.append(Path(cwd))

    monkeypatch.setattr(build.subprocess, "run", inspect)
    build.verify_zip(archive, build.read_lock(build.ROOT / "requirements-lambda.txt"))
    assert len(visited) == 1 and not visited[0].exists()


@pytest.mark.parametrize(
    "member", ["../outside.py", "src/fishing_game/__init__.py", "fishing_game/.env"]
)
def test_verify_rejects_archive_paths_before_spawn(tmp_path, monkeypatch, member):
    archive = tmp_path / "artifact.zip"
    build.write_zip(archive, {member: b""})

    def forbidden(*args, **kwargs):
        pytest.fail("Unsafe archive must not be executed")

    monkeypatch.setattr(build.subprocess, "run", forbidden)
    with pytest.raises(build.BuildError):
        build.verify_zip(
            archive, build.read_lock(build.ROOT / "requirements-lambda.txt")
        )
