"""git 导出：干净检查、子目录前缀、include/exclude。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from deb_packager.git_source import GitError, export_tree


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "app").mkdir()
    (repo / "app" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "README.md").write_text("readme\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("pass\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def test_export_clean_repo(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = export_tree(repo, tmp_path / "out", exclude=["tests/**"])
    assert source.commit
    assert set(source.files) == {"app/main.py", "README.md"}
    assert (tmp_path / "out" / "app" / "main.py").is_file()
    assert not (tmp_path / "out" / "tests").exists()


def test_include_filters_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = export_tree(repo, tmp_path / "out", include=["app"])
    assert source.files == ["app/main.py"]


def test_dirty_repo_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "app" / "main.py").write_text("changed\n", encoding="utf-8")
    with pytest.raises(GitError, match="工作区不干净"):
        export_tree(repo, tmp_path / "out")


def test_dirty_subdirectory_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "app" / "main.py").write_text("changed\n", encoding="utf-8")
    with pytest.raises(GitError, match="工作区不干净"):
        export_tree(repo / "app", tmp_path / "out")


def test_subdirectory_uses_prefix(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    sub = repo / "app"
    source = export_tree(sub, tmp_path / "out")
    assert source.project_prefix == "app"
    assert source.files == ["main.py"]
    assert (tmp_path / "out" / "main.py").is_file()
