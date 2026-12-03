"""搭建 deb 的 staging 根目录。

staging 的目录结构就是目标机根文件系统：`stage/opt/app/...` 会装到
`/opt/app/...`，`stage/lib/systemd/system/x.service` 会装到对应位置。
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from deb_packager.artifacts import (
    render_control,
    render_postinst,
    render_postrm,
    render_preinst,
    render_prerm,
    render_unit,
)
from deb_packager.models import Profile, render


class StagingError(RuntimeError):
    """staging 构建失败。"""


@dataclass(frozen=True)
class EnvFileInfo:
    target: str
    sha256: str
    size: int


@dataclass(frozen=True)
class StageInfo:
    stage_root: Path
    install_root: str
    files: list[str]
    total_bytes: int
    env_files: list[EnvFileInfo]
    unit_paths: list[str]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _target_path(stage_root: Path, absolute: str) -> Path:
    if not absolute.startswith("/"):
        raise StagingError(f"target path must be absolute: {absolute}")
    return stage_root / absolute.lstrip("/")


def _write(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(mode)


def _copy_tree(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)


def build_stage(
    profile: Profile,
    source_dir: str | Path,
    stage_root: str | Path,
    *,
    architecture: str,
) -> StageInfo:
    """把代码、外部文件、unit 和维护脚本摆进 staging。"""
    source = Path(source_dir)
    stage = Path(stage_root)
    root = profile.resolved_install_root()
    python = profile.resolved_python()

    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    install_dir = _target_path(stage, root)
    _copy_tree(source, install_dir)
    if profile.resolved_dependencies_mode() == "vendor":
        (install_dir / "vendor").mkdir(parents=True, exist_ok=True)
        (install_dir / "vendor" / ".keep").write_text("", encoding="utf-8")

    env_files: list[EnvFileInfo] = []
    for item in profile.env_files:
        source_path = Path(item.source).expanduser()
        if not source_path.is_absolute():
            source_path = Path(profile.project_dir) / source_path
        if not source_path.is_file():
            raise StagingError(f"env file not found: {source_path}")
        target = render(
            item.target,
            root=root,
            package=profile.package,
            python=python,
        )
        destination = _target_path(stage, target)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination)
        destination.chmod(int(item.mode, 8))
        env_files.append(
            EnvFileInfo(
                target=target,
                sha256=_sha256(destination),
                size=destination.stat().st_size,
            )
        )

    unit_paths: list[str] = []
    for service in profile.services:
        unit_path = profile.service_unit_path(service)
        destination = _target_path(stage, unit_path)
        _write(destination, render_unit(profile, service), 0o644)
        unit_paths.append(unit_path)

    debian = stage / "DEBIAN"
    debian.mkdir(parents=True, exist_ok=True)
    _write(debian / "control", render_control(profile, architecture), 0o644)
    _write(debian / "preinst", render_preinst(profile), 0o755)
    _write(debian / "postinst", render_postinst(profile), 0o755)
    _write(debian / "prerm", render_prerm(profile), 0o755)
    _write(debian / "postrm", render_postrm(profile), 0o755)

    files: list[str] = []
    total_bytes = 0
    for path in sorted(stage.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(stage).as_posix()
        if relative.startswith("DEBIAN/"):
            continue
        files.append(relative)
        total_bytes += path.lstat().st_size

    return StageInfo(
        stage_root=stage,
        install_root=root,
        files=files,
        total_bytes=total_bytes,
        env_files=env_files,
        unit_paths=unit_paths,
    )
