"""Profile 校验和占位符展开。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from deb_packager.models import EnvFile, Profile, ServiceConfig, render


def _profile(**overrides: object) -> Profile:
    values: dict[str, object] = {
        "package": "sample-app",
        "version": "0.1.0",
        "maintainer": "test@example.com",
        "project_dir": "/tmp/sample",
        "install_root": "/opt/{package}",
        "python": "{root}/.venv/bin/python",
        "services": [ServiceConfig(name="sample-app", exec=["-m", "app"])],
    }
    values.update(overrides)
    return Profile.model_validate(values)


def test_render_placeholders() -> None:
    value = {
        "root": "/opt/app",
        "package": "app",
        "python": "/opt/app/.venv/bin/python",
        "name": "app",
    }
    assert render("{root}/vendor", **value) == "/opt/app/vendor"
    assert render("{root}/.env", **value) == "/opt/app/.env"
    assert render("{name}.service", **value) == "app.service"
    assert render("{python} -m app", **value) == "/opt/app/.venv/bin/python -m app"


def test_profile_resolves_paths() -> None:
    profile = _profile()
    assert profile.resolved_install_root() == "/opt/sample-app"
    assert profile.resolved_python() == "/opt/sample-app/.venv/bin/python"
    assert profile.service_unit_path(profile.services[0]) == (
        "/lib/systemd/system/sample-app.service"
    )


def test_invalid_package_and_version() -> None:
    with pytest.raises(ValidationError):
        _profile(package="Sample_App")
    with pytest.raises(ValidationError):
        _profile(version="v0.1.0")
    with pytest.raises(ValidationError):
        _profile(install_root="opt/app")


def test_invalid_env_mode() -> None:
    with pytest.raises(ValidationError):
        EnvFile(source=".env", target="/opt/app/.env", mode="6444")


def test_install_user_and_writable_paths() -> None:
    profile = _profile(install_user="  radxa ", writable_paths=["{root}/logs"])
    assert profile.install_user == "radxa"
    assert _profile(install_user="   ").install_user is None

    with pytest.raises(ValidationError):
        _profile(install_user="Radxa User")
    with pytest.raises(ValidationError):
        _profile(writable_paths=["/opt/sample-app/logs"])


def test_dependencies_mode_and_venv_root() -> None:
    vendor = _profile()
    assert vendor.resolved_dependencies_mode() == "vendor"
    assert vendor.resolved_venv_root() == "/opt/sample-app/.venv"

    venv = _profile(
        dependencies_mode="venv",
        base_python="/usr/bin/python3",
        python="{root}/zhuomiandazi/.venv/bin/python",
    )
    assert venv.resolved_dependencies_mode() == "venv"
    assert venv.resolved_venv_root() == "/opt/sample-app/zhuomiandazi/.venv"

    no_service = _profile(services=[])
    assert no_service.resolved_dependencies_mode() == "venv"

    with pytest.raises(ValidationError):
        _profile(base_python="python3")


def test_venv_root_must_be_inside_install_root() -> None:
    profile = _profile(dependencies_mode="venv", python="/usr/bin/python3")
    with pytest.raises(ValueError):
        profile.resolved_venv_root()


def test_duplicate_service_names_rejected() -> None:
    with pytest.raises(ValidationError):
        _profile(
            services=[
                ServiceConfig(name="app", exec=["-m", "app"]),
                ServiceConfig(name="app", exec=["-m", "app"]),
            ]
        )
