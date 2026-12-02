"""control、unit 和维护脚本生成。"""

from __future__ import annotations

from deb_packager.artifacts import (
    render_control,
    render_postinst,
    render_postrm,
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
