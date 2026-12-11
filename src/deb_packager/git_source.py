"""从 git 取一份干净的代码树。

构建只接受已提交内容：先检查项目路径没有未提交改动，再用
`git archive HEAD:<subdir>` 导出。这样 `.env`、本地缓存、未跟踪文件都不会
被意外打进 deb。
"""

from __future__ import annotations

import fnmatch
import io
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path


class GitError(RuntimeError):
    """项目不是 git 仓库、工作区不干净或导出失败。"""


@dataclass(frozen=True)
class SourceInfo:
    """导出结果摘要。"""

    repo_root: Path
    project_prefix: str
    commit: str
    files: list[str]
    total_bytes: int


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    process = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        check=False,
    )
    if check and process.returncode != 0:
        message = process.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {message}")
    return process


def inspect_project(project_dir: str | Path) -> tuple[Path, str, str]:
    """返回仓库根目录、项目相对路径前缀和当前 commit。"""
    project = Path(project_dir).expanduser().resolve()
    if not project.is_dir():
        raise GitError(f"project_dir does not exist: {project}")
    top = _git(project, "rev-parse", "--show-toplevel")
    repo_root = Path(top.stdout.decode().strip()).resolve()
    try:
        relative = project.relative_to(repo_root)
    except ValueError as exc:
        raise GitError(f"{project} is not inside {repo_root}") from exc
    prefix = relative.as_posix()
    prefix = "" if prefix == "." else prefix
    commit = _git(project, "rev-parse", "HEAD").stdout.decode().strip()

    # pathspec 相对当前目录解析，必须在仓库根目录执行，否则子目录项目的
    # 路径会被拼成 <project>/<project>，脏检查永远通过。
    status_args = ["status", "--porcelain", "--untracked-files=normal"]
    if prefix:
        status_args.extend(["--", prefix])
    status = _git(repo_root, *status_args).stdout.decode(
        "utf-8", errors="replace"
    ).strip()
    if status:
        raise GitError(
            "工作区不干净，未提交的改动不会进入构建"
            f"（构建只导出 HEAD={commit[:12]} 的已提交内容）：\n{status}\n"
            "先提交或清理后再打包。"
        )
    return repo_root, prefix, commit


def _matches(relative: str, pattern: str) -> bool:
    pattern = pattern.strip().strip("/")
    if not pattern:
        return False
    if any(char in pattern for char in "*?["):
        return fnmatch.fnmatchcase(relative, pattern)
    return relative == pattern or relative.startswith(pattern + "/")


def _is_included(relative: str, include: list[str], exclude: list[str]) -> bool:
    if any(_matches(relative, pattern) for pattern in exclude):
        return False
    if not include:
        return True
    return any(_matches(relative, pattern) for pattern in include)


def export_tree(
    project_dir: str | Path,
    destination: str | Path,
    *,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> SourceInfo:
    """导出项目已提交内容到 destination，并按 include/exclude 过滤。"""
    include = include or []
    exclude = exclude or []
    repo_root, prefix, commit = inspect_project(project_dir)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)

    revision = f"HEAD:{prefix}" if prefix else "HEAD"
    archive = _git(repo_root, "archive", "--format=tar", revision)
    if not archive.stdout:
        raise GitError(f"git archive {revision} returned no data")
    try:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            try:
                tar.extractall(destination, filter="data")
            except TypeError:
                # Python 3.11 没有 filter 参数。
                tar.extractall(destination)
    except tarfile.TarError as exc:
        raise GitError(f"cannot extract git archive: {exc}") from exc

    files: list[str] = []
    total_bytes = 0
    for path in sorted(destination.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(destination).as_posix()
        if not _is_included(relative, include, exclude):
            path.unlink(missing_ok=True)
            continue
        files.append(relative)
        total_bytes += path.lstat().st_size

    for path in sorted(destination.rglob("*"), reverse=True):
        if path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()
            except OSError:
                pass

    if not include:
        # 没写 include 时，至少保证有东西可打。
        if not files:
            raise GitError("git archive 导出的项目为空")
    else:
        missing = [
            pattern
            for pattern in include
            if not any(_matches(match, pattern) for match in files)
        ]
        if missing:
            raise GitError(f"include 没有匹配到任何文件：{', '.join(missing)}")

    return SourceInfo(
        repo_root=repo_root,
        project_prefix=prefix,
        commit=commit,
        files=files,
        total_bytes=total_bytes,
    )
