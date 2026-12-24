"""生成 deb 里的元数据、systemd unit 和维护脚本。

除可选的自定义 postinst 脚本文件外，内容都由模板生成，profile 里不能直接
塞任意 shell。这样 OTA 侧的 postinst/prerm 行为可预期、可校验。
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from deb_packager.models import Profile, ServiceConfig, render

_SAFE_ARG = re.compile(r"^[A-Za-z0-9_@%+=:,./-]+$")
_UNSAFE_CLEANUP = {"/", "/etc", "/usr", "/lib", "/home", "/opt", "/var", "/var/lib"}


def systemd_quote(value: str) -> str:
    """按 systemd 的规则给一个参数加引号。"""
    if _SAFE_ARG.fullmatch(value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def render_unit(profile: Profile, service: ServiceConfig) -> str:
    """生成一个 service unit 的文本。"""
    root = profile.resolved_install_root()
    python = profile.resolved_python()
    vendor = f"{root.rstrip('/')}/vendor"

    def expand(value: str) -> str:
        return render(
            value,
            root=root,
            package=profile.package,
            python=python,
            name=service.name,
        )

    exec_args = [expand(item) for item in service.exec]
    command = " ".join([systemd_quote(python), *(systemd_quote(arg) for arg in exec_args)])

    environment: dict[str, str] = {}
    for key, value in service.environment.items():
        environment[key] = expand(value)
    if profile.resolved_dependencies_mode() == "vendor":
        current_pythonpath = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            f"{vendor}:{current_pythonpath}" if current_pythonpath else vendor
        )

    lines = [
        "[Unit]",
        f"Description={service.description or profile.display_name or profile.package}",
    ]
    if service.after:
        lines.append("After=" + " ".join(service.after))
    if service.wants:
        lines.append("Wants=" + " ".join(service.wants))
    lines.extend(
        [
            "",
            "[Service]",
            "Type=simple",
            f"User={service.user}",
        ]
    )
    if service.group:
        lines.append(f"Group={service.group}")
    if service.supplementary_groups:
        lines.append("SupplementaryGroups=" + " ".join(service.supplementary_groups))
    lines.append(f"WorkingDirectory={expand(service.working_directory)}")
    for key, value in environment.items():
        lines.append(f"Environment={systemd_quote(f'{key}={value}')}")
    lines.append(f"ExecStart={command}")
    lines.append(f"Restart={service.restart}")
    lines.append(f"RestartSec={service.restart_sec}")
    lines.append(f"TimeoutStopSec={service.timeout_stop_sec}")
    if service.memory_max:
        lines.append(f"MemoryMax={service.memory_max}")
    if service.runtime_directory:
        lines.append(f"RuntimeDirectory={service.runtime_directory}")
        lines.append(f"RuntimeDirectoryMode={service.runtime_directory_mode}")
        if service.runtime_directory_preserve:
            lines.append("RuntimeDirectoryPreserve=yes")
    lines.extend(["", "[Install]", "WantedBy=multi-user.target", ""])
    return "\n".join(lines)


def _description_lines(profile: Profile) -> list[str]:
    first = profile.display_name or profile.package
    details = profile.description.strip().splitlines()
    lines = [f"Description: {first}"]
    lines.extend(f" {line}" if line else " ." for line in details)
    return lines


def render_control(profile: Profile, architecture: str) -> str:
    """生成 DEBIAN/control。"""
    lines = [
        f"Package: {profile.package}",
        f"Version: {profile.version}",
        f"Architecture: {architecture}",
        f"Maintainer: {profile.maintainer}",
        "Section: misc",
        "Priority: optional",
    ]
    if profile.depends:
        lines.append("Depends: " + ", ".join(profile.depends))
    lines.extend([*_description_lines(profile), ""])
    return "\n".join(lines)


def _cleanup_paths(profile: Profile) -> list[str]:
    root = profile.resolved_install_root()
    python = profile.resolved_python()
    result: list[str] = []
    for pattern in profile.cleanup_paths:
        path = render(pattern, root=root, package=profile.package, python=python)
        if not path.startswith("/"):
            raise ValueError(f"cleanup path must be absolute: {path}")
        if path.rstrip("/") in _UNSAFE_CLEANUP:
            raise ValueError(f"refusing to clean dangerous path: {path}")
        result.append(path)
    return result


def _writable_paths(profile: Profile) -> list[str]:
    """把运行期可写目录展开成绝对路径，并限制在安装目录内。"""
    if not profile.install_user:
        return []
    root = profile.resolved_install_root().rstrip("/") or "/"
    python = profile.resolved_python()
    result: list[str] = []
    for pattern in profile.writable_paths:
        if not pattern.strip():
            continue
        path = render(pattern, root=root, package=profile.package, python=python)
        if not path.startswith("/"):
            raise ValueError(f"writable path must be absolute: {path}")
        normalized = path.rstrip("/") or "/"
        if normalized != root and not normalized.startswith(root + "/"):
            raise ValueError(f"writable path must be inside {root}: {path}")
        result.append(path)
    return result


def _render_ownership(profile: Profile) -> list[str]:
    """生成 postinst 里的目录创建与 chown 片段。"""
    paths = _writable_paths(profile)
    if not paths:
        return []
    user = profile.install_user or ""
    # chown 的 "user:" 形式使用该用户的登录组。
    owner = shlex.quote(f"{user}:")
    lines = [f"if getent passwd {shlex.quote(user)} >/dev/null 2>&1; then"]
    for path in paths:
        quoted = shlex.quote(path)
        lines.append(f"    mkdir -p {quoted}")
        lines.append(f"    chown -R {owner} {quoted} || true")
    lines.extend(
        [
            "else",
            f"    echo 'warning: install_user {user} not found, skip chown' >&2",
            "fi",
        ]
    )
    return lines


def render_preinst(profile: Profile) -> str:
    """venv 模式下先删旧 venv，避免手工部署留下的文件混进新包。"""
    lines = ["#!/bin/sh", "set -e", ""]
    if profile.resolved_dependencies_mode() == "venv":
        venv = profile.resolved_venv_root()
        lines.extend(
            [
                "# 旧 venv 不受 dpkg 追踪，先删掉再解包。",
                f"if [ -f {shlex.quote(venv + '/pyvenv.cfg')} ]; then",
                f"    rm -rf {shlex.quote(venv)}",
                "fi",
                "",
            ]
        )
    return "\n".join(lines)


def _postinst_script_lines(profile: Profile) -> list[str]:
    if not profile.postinst_enabled or not profile.postinst_script:
        return []
    path = Path(profile.postinst_script).expanduser()
    if not path.is_absolute():
        path = Path(profile.project_dir) / path
    if not path.is_file():
        raise ValueError(f"postinst script not found: {path}")
    content = path.read_text(encoding="utf-8").strip("\n")
    if not content:
        return []
    return ["# 自定义 postinst 脚本", *content.splitlines(), ""]


def render_postinst(profile: Profile) -> str:
    """生成 postinst：清旧 unit、修可写目录权限、注册并重启服务。"""
    services = [service.name for service in profile.services]
    custom = _postinst_script_lines(profile)
    lines = [
        "#!/bin/sh",
        "set -e",
        "",
        "# 清理旧版 deploy 脚本留下的 unit/drop-in，避免 /etc 覆盖 /lib。",
    ]
    for path in _cleanup_paths(profile):
        lines.append(f"rm -rf {shlex.quote(path)}")
    ownership = _render_ownership(profile)
    if ownership:
        lines.extend(["", "# 运行期需要写入的目录，chown 给安装用户。", *ownership])
    if custom and profile.postinst_position == "before":
        lines.extend(["", *custom])
    lines.extend(
        [
            "",
            "systemctl daemon-reload || true",
        ]
    )
    for name in services:
        quoted = shlex.quote(name)
        lines.append(f"systemctl enable {quoted} >/dev/null 2>&1 || true")
    for name in services:
        quoted = shlex.quote(name)
        lines.extend(
            [
                f"systemctl restart {quoted} || true",
                "i=0",
                "while [ $i -lt 5 ]; do",
                f"    systemctl is-active --quiet {quoted} && break",
                "    i=$((i + 1))",
                "    sleep 1",
                "done",
                f"systemctl is-active --quiet {quoted} "
                f'|| echo "warning: {name} is not active" >&2',
            ]
        )
    if custom and profile.postinst_position == "after":
        lines.extend(["", *custom])
    lines.append("")
    return "\n".join(lines)


def render_prerm(profile: Profile) -> str:
    """生成 prerm：删除或反配置前停服务。"""
    lines = ["#!/bin/sh", "set -e", 'case "$1" in', "    remove|deconfigure)"]
    for service in profile.services:
        quoted = shlex.quote(service.name)
        lines.append(f"        systemctl stop {quoted} || true")
        lines.append(f"        systemctl disable {quoted} || true")
    lines.extend(["        ;;", "esac", ""])
    return "\n".join(lines)


def render_postrm(profile: Profile) -> str:
    """生成 postrm：文件删除后重新加载 systemd。"""
    return "\n".join(["#!/bin/sh", "set -e", "", "systemctl daemon-reload || true", ""])
