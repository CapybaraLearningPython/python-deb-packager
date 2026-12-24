"""control、unit 和维护脚本生成。"""

from __future__ import annotations

import pytest

from deb_packager.artifacts import (
    render_control,
    render_postinst,
    render_postrm,
    render_preinst,
    render_prerm,
    render_unit,
)
from deb_packager.models import EnvFile, Profile, ServiceConfig


def _profile() -> Profile:
    return Profile.model_validate(
        {
            "package": "sample-app",
            "version": "1.2.3",
            "maintainer": "test@example.com",
            "display_name": "Sample App",
            "description": "First line.\nSecond line.",
            "depends": ["alsa-utils"],
            "project_dir": "/tmp/sample",
            "install_root": "/opt/{package}",
            "python": "{root}/.venv/bin/python",
            "services": [
                ServiceConfig(
                    name="sample-app",
                    exec=["-m", "app", "serve"],
                    user="ubuntu",
                    group="ubuntu",
                    supplementary_groups=["audio", "robot"],
                    environment={"FOO": "bar"},
                    working_directory="{root}",
                    memory_max="512M",
                    runtime_directory="sample",
                    unit_path="/lib/systemd/system/{name}.service",
                )
            ],
            "cleanup_paths": ["/etc/systemd/system/sample-app.service"],
            "env_files": [EnvFile(source=".env", target="{root}/.env")],
        }
    )


def test_render_control() -> None:
    control = render_control(_profile(), "arm64")
    assert "Package: sample-app" in control
    assert "Version: 1.2.3" in control
    assert "Architecture: arm64" in control
    assert "Depends: alsa-utils" in control
    assert "Description: Sample App" in control
    assert " First line." in control


def test_render_unit() -> None:
    profile = _profile()
    unit = render_unit(profile, profile.services[0])
    assert "User=ubuntu" in unit
    assert "Group=ubuntu" in unit
    assert "SupplementaryGroups=audio robot" in unit
    assert "WorkingDirectory=/opt/sample-app" in unit
    assert "Environment=PYTHONPATH=/opt/sample-app/vendor" in unit
    assert "Environment=FOO=bar" in unit
    assert (
        "ExecStart=/opt/sample-app/.venv/bin/python -m app serve" in unit
    )
    assert "RuntimeDirectory=sample" in unit
    assert "MemoryMax=512M" in unit


def test_render_scripts() -> None:
    profile = _profile()
    postinst = render_postinst(profile)
    assert "rm -rf /etc/systemd/system/sample-app.service" in postinst
    assert "systemctl daemon-reload" in postinst
    assert "systemctl enable sample-app" in postinst
    assert "systemctl restart sample-app" in postinst
    assert "chown" not in postinst


def test_postinst_chowns_writable_paths() -> None:
    profile = _profile().model_copy(
        update={
            "install_user": "ubuntu",
            "writable_paths": ["{root}/logs", "{root}/config"],
        }
    )
    postinst = render_postinst(profile)
    assert "if getent passwd ubuntu >/dev/null 2>&1; then" in postinst
    assert "mkdir -p /opt/sample-app/logs" in postinst
    assert "chown -R ubuntu: /opt/sample-app/logs" in postinst
    assert "chown -R ubuntu: /opt/sample-app/config" in postinst
    assert "warning: install_user ubuntu not found" in postinst


def test_postinst_custom_script_positions(tmp_path) -> None:
    script = tmp_path / "postinst.sh"
    script.write_text("echo custom-before\necho custom-after\n", encoding="utf-8")
    base = _profile().model_copy(update={"project_dir": str(tmp_path)})

    before = render_postinst(
        base.model_copy(
            update={"postinst_enabled": True, "postinst_script": "postinst.sh"}
        )
    )
    assert "echo custom-before" in before
    assert before.index("echo custom-before") < before.index("systemctl daemon-reload")

    after = render_postinst(
        base.model_copy(
            update={
                "postinst_enabled": True,
                "postinst_script": str(script),
                "postinst_position": "after",
            }
        )
    )
    assert after.index("echo custom-after") > after.index("systemctl is-active")


def test_postinst_missing_script_rejected(tmp_path) -> None:
    profile = _profile().model_copy(
        update={
            "project_dir": str(tmp_path),
            "postinst_enabled": True,
            "postinst_script": "missing.sh",
        }
    )
    with pytest.raises(ValueError, match="postinst script not found"):
        render_postinst(profile)


def test_postinst_disabled_ignores_script(tmp_path) -> None:
    profile = _profile().model_copy(
        update={
            "project_dir": str(tmp_path),
            "postinst_script": "missing.sh",
        }
    )
    postinst = render_postinst(profile)
    assert "自定义 postinst" not in postinst


def test_postinst_enabled_requires_script() -> None:
    with pytest.raises(ValueError, match="postinst_script is required"):
        Profile.model_validate(_profile().model_dump() | {"postinst_enabled": True})


def test_postinst_rejects_writable_path_outside_root() -> None:
    profile = _profile().model_copy(
        update={"install_user": "ubuntu", "writable_paths": ["/etc/robot"]}
    )
    with pytest.raises(ValueError):
        render_postinst(profile)


def test_venv_mode_skips_vendor_and_cleans_old_venv() -> None:
    profile = _profile().model_copy(update={"dependencies_mode": "venv"})
    unit = render_unit(profile, profile.services[0])
    assert "PYTHONPATH" not in unit

    preinst = render_preinst(profile)
    assert "rm -rf /opt/sample-app/.venv" in preinst

    vendor_preinst = render_preinst(_profile())
    assert "rm -rf" not in vendor_preinst

    prerm = render_prerm(profile)
    assert "systemctl stop sample-app" in prerm
    assert "systemctl disable sample-app" in prerm

    assert "daemon-reload" in render_postrm(profile)


def test_cleanup_rejects_dangerous_path() -> None:
    profile = _profile().model_copy(update={"cleanup_paths": ["/etc"]})
    try:
        render_postinst(profile)
    except ValueError as exc:
        assert "dangerous" in str(exc)
    else:
        raise AssertionError("expected ValueError")
