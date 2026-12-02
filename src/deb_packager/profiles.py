"""Profile 的读取、校验和保存。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from pydantic import ValidationError

from deb_packager.models import Profile


class ProfileError(RuntimeError):
    """profile 不存在、无法解析或校验失败。"""


def load_profile(path: str | Path) -> Profile:
    """读取并校验一个 profile。"""
    profile_path = Path(path).expanduser()
    try:
        raw = json.loads(profile_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProfileError(f"cannot read profile {profile_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(f"invalid JSON in {profile_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {profile_path} must be a JSON object")
    try:
        profile = Profile.model_validate(raw)
    except ValidationError as exc:
        raise ProfileError(f"invalid profile {profile_path}:\n{exc}") from exc
    project_dir = Path(profile.project_dir).expanduser()
    if not project_dir.is_absolute():
        project_dir = (profile_path.parent / project_dir).resolve()
    profile = profile.model_copy(update={"project_dir": str(project_dir)})
    return profile


def save_profile(path: str | Path, profile: Profile) -> None:
    """原子写入 profile，保持 JSON 可读。"""
    profile_path = Path(path).expanduser()
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    payload = profile.model_dump(mode="json", exclude_none=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=profile_path.name, dir=profile_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, profile_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def list_profiles(directory: str | Path) -> list[dict[str, object]]:
    """列出目录下的 profile 摘要，按文件名排序。"""
    root = Path(directory).expanduser()
    if not root.is_dir():
        return []
    result: list[dict[str, object]] = []
    for path in sorted(root.glob("*.json")):
        try:
            profile = load_profile(path)
        except ProfileError as exc:
            result.append(
                {
                    "name": path.stem,
                    "path": str(path),
                    "valid": False,
                    "error": str(exc),
                }
            )
            continue
        result.append(
            {
                "name": path.stem,
                "path": str(path),
                "valid": True,
                "package": profile.package,
                "version": profile.version,
                "projectDir": profile.project_dir,
                "services": [service.name for service in profile.services],
            }
        )
    return result


def default_profiles_dir() -> Path:
    """默认 profile 目录：环境变量 > 当前工作目录下的 profiles/。"""
    override = os.environ.get("DEB_PACKAGER_PROFILES")
    if override:
        return Path(override).expanduser()
    return Path.cwd() / "profiles"
