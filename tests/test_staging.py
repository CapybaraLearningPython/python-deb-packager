"""staging 目录结构、外部文件、unit 和 DEBIAN 脚本。"""

from __future__ import annotations

from pathlib import Path

from deb_packager.models import Profile, ServiceConfig
from deb_packager.staging import build_stage


def test_build_stage_layout(tmp_path: Path) -> None:
    source = tmp_path / "src"
    (source / "app").mkdir(parents=True)
    (source / "app" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TOKEN=abc\n", encoding="utf-8")

    profile = Profile.model_validate(
        {
            "package": "sample-app",
            "version": "0.1.0",
            "maintainer": "test@example.com",
            "project_dir": str(tmp_path),
            "install_root": "/opt/{package}",
            "python": "{root}/.venv/bin/python",
            "env_files": [
                {
                    "source": str(env_file),
                    "target": "{root}/.env",
                    "mode": "0600",
                }
            ],
            "services": [
                ServiceConfig(
                    name="sample-app",
                    exec=["-m", "app"],
                    unit_path="/lib/systemd/system/{name}.service",
                )
            ],
        }
    )

    stage = build_stage(profile, source, tmp_path / "stage", architecture="arm64")

    root = tmp_path / "stage" / "opt" / "sample-app"
    assert (root / "app" / "main.py").is_file()
    assert (root / "vendor").is_dir()
    assert (root / ".env").read_text() == "TOKEN=abc\n"
    assert (root / ".env").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "stage" / "lib" / "systemd" / "system" / "sample-app.service").is_file()

    control = (tmp_path / "stage" / "DEBIAN" / "control").read_text()
    assert "Architecture: arm64" in control
    for name in ("preinst", "postinst", "prerm", "postrm"):
        path = tmp_path / "stage" / "DEBIAN" / name
        assert path.is_file()
        assert path.stat().st_mode & 0o111

    assert stage.install_root == "/opt/sample-app"
    assert stage.env_files[0].target == "/opt/sample-app/.env"
    assert "opt/sample-app/app/main.py" in stage.files


def test_venv_mode_skips_vendor_and_writes_preinst(tmp_path: Path) -> None:
    source = tmp_path / "src"
    (source / "app").mkdir(parents=True)
    (source / "app" / "main.py").write_text("print('hi')\n", encoding="utf-8")

    profile = Profile.model_validate(
        {
            "package": "sample-app",
            "version": "0.1.0",
            "maintainer": "test@example.com",
            "project_dir": str(tmp_path),
            "install_root": "/opt/{package}",
            "python": "{root}/.venv/bin/python",
            "dependencies_mode": "venv",
            "services": [],
        }
    )

    build_stage(profile, source, tmp_path / "stage", architecture="arm64")
    root = tmp_path / "stage" / "opt" / "sample-app"
    assert not (root / "vendor").exists()

    preinst = (tmp_path / "stage" / "DEBIAN" / "preinst").read_text()
    assert "rm -rf /opt/sample-app/.venv" in preinst
    assert (tmp_path / "stage" / "DEBIAN" / "preinst").stat().st_mode & 0o111
