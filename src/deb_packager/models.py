"""Deb 打包配置模型。

配置集中放在工具仓库的 `profiles/` 下，一个项目一个 JSON。这里只描述
“包长什么样”，不关心怎么连目标机，连接信息由构建时传入。
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+~:-]*$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")

PlaceholderValue = str


def render(
    value: str,
    *,
    root: str,
    package: str,
    python: str | None = None,
    name: str | None = None,
) -> str:
    """展开配置里的占位符。

    支持的占位符：`{root}`、`{package}`、`{python}`、`{vendor}`、`{name}`。
    `python` 本身可以包含 `{root}`，所以先展开解释器再展开命令行。
    """
    mapping = {
        "root": root,
        "package": package,
        "vendor": f"{root.rstrip('/')}/vendor",
    }
    if python is not None:
        mapping["python"] = python
    if name is not None:
        mapping["name"] = name
    result = value
    for key, replacement in mapping.items():
        result = result.replace("{" + key + "}", replacement)
    return result


class EnvFile(BaseModel):
    """从构建机带进包里的外部文件，典型是 `.env`。"""

    source: str
    target: str
    mode: str = "0644"

    @field_validator("mode")
    @classmethod
    def _validate_mode(cls, value: str) -> str:
        if not re.fullmatch(r"0?[0-7]{3}", value):
            raise ValueError("mode must be an octal string such as 0644")
        return value


class ServiceConfig(BaseModel):
    """一个 systemd service 的生成参数。"""

    name: str
    exec: list[str] = Field(default_factory=list)
    description: str = ""
    user: str = "root"
    group: str | None = None
    supplementary_groups: list[str] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    working_directory: str = "{root}"
    after: list[str] = Field(default_factory=lambda: ["network-online.target"])
    wants: list[str] = Field(default_factory=lambda: ["network-online.target"])
    restart: str = "on-failure"
    restart_sec: int = 10
    timeout_stop_sec: int = 20
    memory_max: str | None = None
    runtime_directory: str | None = None
    runtime_directory_mode: str = "0770"
    runtime_directory_preserve: bool = True
    unit_path: str = "/lib/systemd/system/{name}.service"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not SERVICE_RE.fullmatch(value):
            raise ValueError("service name may only contain letters, digits and _ . @ -")
        return value

    @field_validator("exec")
    @classmethod
    def _validate_exec(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("exec must not be empty")
        if any(not item for item in value):
            raise ValueError("exec entries must not be empty")
        return value

    @field_validator("restart")
    @classmethod
    def _validate_restart(cls, value: str) -> str:
        allowed = {
            "no",
            "on-success",
            "on-failure",
            "on-abnormal",
            "on-abort",
            "on-watchdog",
            "always",
        }
        if value not in allowed:
            raise ValueError(f"restart must be one of {sorted(allowed)}")
        return value

    @field_validator("restart_sec", "timeout_stop_sec")
    @classmethod
    def _validate_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("timeouts must be positive")
        return value


class Profile(BaseModel):
    """一个项目的打包描述。"""

    schema_version: int = 1
    package: str
    version: str
    maintainer: str
    description: str = ""
    display_name: str = ""
    architecture: Literal["auto", "amd64", "arm64"] = "auto"
    depends: list[str] = Field(default_factory=list)
    project_dir: str
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    install_root: str = "/opt/{package}"
    python: str = "{root}/.venv/bin/python"
    requirements: Literal["auto", "uv.lock", "requirements.txt"] = "auto"
    dependencies_mode: Literal["auto", "vendor", "venv", "none"] = "auto"
    base_python: str | None = None
    env_files: list[EnvFile] = Field(default_factory=list)
    services: list[ServiceConfig] = Field(default_factory=list)
    cleanup_paths: list[str] = Field(default_factory=list)
    install_user: str | None = None
    writable_paths: list[str] = Field(default_factory=list)
    postinst_enabled: bool = False
    postinst_script: str | None = None
    postinst_position: Literal["before", "after"] = "before"
    output_dir: str = "dist"
    keep_remote: bool = False

    @field_validator("package")
    @classmethod
    def _validate_package(cls, value: str) -> str:
        if not PACKAGE_RE.fullmatch(value):
            raise ValueError("package must be a lowercase Debian package name")
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not VERSION_RE.fullmatch(value):
            raise ValueError("version must start with a digit and contain no spaces")
        return value

    @field_validator("project_dir")
    @classmethod
    def _validate_project_dir(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("project_dir must not be empty")
        return value

    @field_validator("install_root")
    @classmethod
    def _validate_install_root(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("install_root must be an absolute path")
        return value.rstrip("/") or "/"

    @field_validator("output_dir")
    @classmethod
    def _validate_output_dir(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("output_dir must not be empty")
        return value

    @field_validator("install_user")
    @classmethod
    def _validate_install_user(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not USER_RE.fullmatch(value):
            raise ValueError("install_user must be a local user name")
        return value

    @field_validator("postinst_script")
    @classmethod
    def _validate_postinst_script(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("base_python")
    @classmethod
    def _validate_base_python(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not value.startswith("/"):
            raise ValueError("base_python must be an absolute path on the target")
        return value

    @model_validator(mode="after")
    def _validate_postinst(self) -> Profile:
        if self.postinst_enabled and not self.postinst_script:
            raise ValueError("postinst_script is required when postinst_enabled is true")
        return self

    @model_validator(mode="after")
    def _validate_writable_paths(self) -> Profile:
        if self.writable_paths and not self.install_user:
            raise ValueError("writable_paths requires install_user")
        return self

    @model_validator(mode="after")
    def _validate_services(self) -> Profile:
        names = [service.name for service in self.services]
        if len(names) != len(set(names)):
            raise ValueError("service names must be unique")
        return self

    def resolved_install_root(self) -> str:
        """展开安装目录里的 `{package}`。"""
        return render(self.install_root, root=self.install_root, package=self.package)

    def resolved_python(self) -> str:
        """展开解释器路径。"""
        root = self.resolved_install_root()
        return render(self.python, root=root, package=self.package)

    def resolved_dependencies_mode(self) -> Literal["vendor", "venv", "none"]:
        """auto：有服务用 vendor，没有服务用打包的 venv。"""
        if self.dependencies_mode == "auto":
            return "vendor" if self.services else "venv"
        return self.dependencies_mode

    def resolved_venv_root(self) -> str:
        """venv 根目录，来自解释器路径的 `<venv>/bin/python*`。"""
        path = PurePosixPath(self.resolved_python())
        if path.parent.name != "bin" or not path.name.startswith("python"):
            raise ValueError("venv 模式下 python 必须是 <venv>/bin/python*")
        venv = str(path.parent.parent)
        root = self.resolved_install_root().rstrip("/") or "/"
        if venv == root or not venv.startswith(root + "/"):
            raise ValueError("venv 模式下 venv 必须是 install_root 的子目录")
        return venv

    def service_unit_path(self, service: ServiceConfig) -> str:
        root = self.resolved_install_root()
        python = self.resolved_python()
        return render(
            service.unit_path,
            root=root,
            package=self.package,
            python=python,
            name=service.name,
        )
