"""requirements 选择：auto 优先 uv.lock，其次 requirements.txt。"""

from __future__ import annotations

from pathlib import Path

import pytest

from deb_packager.build import BuildError, _prepare_requirements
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
