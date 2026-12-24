"""requirements 选择：auto 优先 uv.lock，其次 requirements.txt。"""

from __future__ import annotations

from pathlib import Path

import pytest

from deb_packager.build import (
    BuildError,
    _prepare_requirements,
    _requirements_install_command,
    _requirements_install_cwd,
)
from deb_packager.models import Profile


def _profile(project: Path, requirements: str = "auto") -> Profile:
    return Profile.model_validate(
        {
            "package": "sample-app",
            "version": "0.1.0",
            "maintainer": "test@example.com",
            "project_dir": str(project),
            "requirements": requirements,
        }
    )


def test_requirements_txt(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("six==1.16.0\n# comment\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()

    path, kind, packages = _prepare_requirements(_profile(project), work, lambda _: None)

    assert kind == "requirements.txt"
    assert path.read_text() == "six==1.16.0\n# comment\n"
    assert packages == ["six==1.16.0"]


def test_missing_lock_files(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(BuildError, match="没有 uv.lock"):
        _prepare_requirements(_profile(project), work, lambda _: None)


def test_wheel_env_file_sets_install_cwd(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    profile = Profile.model_validate(
        {
            **_profile(project).model_dump(),
            "env_files": [
                {
                    "source": "wheels/saurus_core-0.1.8-py3-none-any.whl",
                    "target": "{root}/wheels/saurus_core-0.1.8-py3-none-any.whl",
                }
            ],
        }
    )
    assert _requirements_install_cwd(profile, "/remote/stage/home/radxa/app") == (
        "/remote/stage/home/radxa/app"
    )
    command = _requirements_install_command(
        "uv",
        "/usr/bin/python3",
        "/remote/vendor",
        "/remote/requirements.txt",
        cwd="/remote/stage/home/radxa/app",
    )
    assert command.startswith("cd /remote/stage/home/radxa/app && uv pip install ")
    assert "-r /remote/requirements.txt" in command


def test_non_wheel_env_file_keeps_default_cwd(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    profile = Profile.model_validate(
        {
            **_profile(project).model_dump(),
            "env_files": [{"source": ".env", "target": "{root}/.env"}],
        }
    )
    assert _requirements_install_cwd(profile, "/remote/stage/home/radxa/app") is None
    command = _requirements_install_command(
        "uv", "/usr/bin/python3", "/remote/vendor", "/remote/requirements.txt"
    )
    assert not command.startswith("cd ")
