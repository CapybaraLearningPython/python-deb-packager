"""构建编排：本地导出源码、远程装依赖、生成 deb 和 manifest。"""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from deb_packager.git_source import GitError, SourceInfo, export_tree
from deb_packager.models import Profile
from deb_packager.remote import SshClient, Target
from deb_packager.staging import StageInfo, build_stage

Log = Callable[[str], None]


class BuildError(RuntimeError):
    """构建前检查或构建过程失败。"""


@dataclass
class BuildResult:
    package: str
    version: str
    architecture: str
    deb_path: Path
    manifest_path: Path
    sha256_path: Path
    sha256: str
    size: int
    log_lines: list[str] = field(default_factory=list)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _prepare_requirements(
    profile: Profile,
    workdir: Path,
    log: Log,
) -> tuple[Path, str, list[str]]:
    """生成本次要安装的 requirements 文件，返回路径、来源类型和包列表。"""
    project = Path(profile.project_dir)
    uv_lock = project / "uv.lock"
    requirements = project / "requirements.txt"
    kind = profile.requirements
    if kind == "auto":
        if uv_lock.is_file():
            kind = "uv.lock"
        elif requirements.is_file():
            kind = "requirements.txt"
        else:
            raise BuildError("项目里没有 uv.lock 或 requirements.txt")

    if kind == "uv.lock":
        if not uv_lock.is_file():
            raise BuildError(f"找不到 {uv_lock}")
        output = workdir / "requirements.txt"
        log(f"从 uv.lock 导出 {output.name} ...")
        try:
            process = subprocess.run(
                [
                    "uv",
                    "export",
                    "--frozen",
                    "--no-dev",
                    "--format",
                    "requirements.txt",
                    "--no-emit-project",
                    "--no-hashes",
                    "--output-file",
                    str(output),
                ],
                cwd=project,
                capture_output=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise BuildError("本机找不到 uv，请先安装并加入 PATH") from exc
        if process.returncode != 0:
            detail = process.stderr.decode("utf-8", errors="replace").strip()
            raise BuildError(f"uv export 失败：{detail}")
    else:
        if not requirements.is_file():
            raise BuildError(f"找不到 {requirements}")
        output = workdir / "requirements.txt"
        shutil.copy2(requirements, output)

    lines = [
        line.strip()
        for line in output.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not output.is_file():
        raise BuildError("requirements.txt 没有生成")
    return output, kind, lines


def _check_env_files(profile: Profile) -> None:
    for item in profile.env_files:
        path = Path(item.source).expanduser()
        if not path.is_absolute():
            path = Path(profile.project_dir) / path
        if not path.is_file():
            raise BuildError(f"env file not found: {path}")


def _check_postinst_script(profile: Profile) -> None:
    if not profile.postinst_enabled or not profile.postinst_script:
        return
    path = Path(profile.postinst_script).expanduser()
    if not path.is_absolute():
        path = Path(profile.project_dir) / path
    if not path.is_file():
        raise BuildError(f"postinst script not found: {path}")


def _has_wheel_env_file(profile: Profile) -> bool:
    """外部文件里有没有本地 wheel：有则依赖安装要在安装根目录下执行。"""
    return any(item.source.lower().endswith(".whl") for item in profile.env_files)


def _requirements_install_cwd(profile: Profile, install_root: str) -> str | None:
    return install_root if _has_wheel_env_file(profile) else None


def _requirements_install_command(
    uv: str,
    python: str,
    vendor: str,
    requirements: str,
    cwd: str | None = None,
) -> str:
    command = (
        f"{uv} pip install --python {python} --target {vendor} "
        f"-r {requirements} --no-build --link-mode=copy"
    )
    if cwd:
        return f"cd {shlex.quote(cwd)} && {command}"
    return command


def _resolve_base_python(
    ssh: SshClient,
    profile: Profile,
    python: str,
) -> str:
    """venv 模式的基础解释器：显式配置优先，否则取现有 venv 的真实解释器。"""
    if profile.base_python:
        base = profile.base_python
        check = ssh.run(f"test -x {shlex.quote(base)}", check=False, log_output=False)
        if check.exit_code != 0:
            raise BuildError(f"base_python 不存在或不可执行：{base}")
        return base

    code = "import sys; print(sys._base_executable or sys.executable)"
    probe = ssh.run(
        f"{shlex.quote(python)} -c {shlex.quote(code)}",
        check=False,
        log_output=False,
    )
    base = probe.stdout.strip()
    if probe.exit_code != 0 or not base:
        raise BuildError(
            f"无法从 {python} 推导基础解释器；请在 profile 里设置 base_python"
        )
    return base


def _rewrite_venv_paths(ssh: SshClient, staged_venv: str, remote_stage: str) -> None:
    """把 venv 里指向临时 staging 的路径改回安装后的路径。"""
    pattern = shlex.quote(f"s|{remote_stage}||g")
    for directory in (staged_venv, f"{staged_venv}/bin"):
        ssh.run(
            f"find {shlex.quote(directory)} -maxdepth 1 -type f "
            f"-exec sed -i {pattern} {{}} +",
            check=False,
            log_output=False,
        )


def _remote_stage_stats(ssh: SshClient, remote_stage: str) -> tuple[int, int]:
    """统计 staging 里（不含 DEBIAN）的文件数和字节数。"""
    command = (
        f"find {shlex.quote(remote_stage)} -type f "
        f"! -path {shlex.quote(remote_stage + '/DEBIAN/*')} "
        "-printf '%s\\n' | awk '{n++; s+=$1} END {print n+0, s+0}'"
    )
    result = ssh.run(command, check=False, log_output=False)
    parts = result.stdout.split()
    if len(parts) != 2:
        return 0, 0
    return int(parts[0]), int(parts[1])


def _write_manifest(
    path: Path,
    *,
    profile: Profile,
    architecture: str,
    deb_name: str,
    sha256: str,
    size: int,
    source: SourceInfo,
    stage: StageInfo,
    target: Target,
    fingerprint: str | None,
    python: str,
    python_version: str,
    dependencies_mode: str,
    base_python: str | None,
    install_files: int,
    install_bytes: int,
    requirements_kind: str,
    requirements_sha: str,
    packages: list[str],
) -> None:
    payload = {
        "schema": 1,
        "package": profile.package,
        "version": profile.version,
        "architecture": architecture,
        "deb": deb_name,
        "sha256": sha256,
        "size": size,
        "builtAt": datetime.now(UTC).isoformat(),
        "git": {
            "commit": source.commit,
            "projectPrefix": source.project_prefix,
            "repoRoot": str(source.repo_root),
            "clean": True,
        },
        "target": {
            "host": target.host,
            "user": target.user,
            "hostKey": fingerprint,
            "python": python,
            "pythonVersion": python_version,
        },
        "dependencies": {
            "mode": dependencies_mode,
            "basePython": base_python,
            "source": requirements_kind,
            "sha256": requirements_sha,
            "packages": packages,
        },
        "install": {
            "root": stage.install_root,
            "files": install_files,
            "bytes": install_bytes,
            "envFiles": [
                {"target": item.target, "sha256": item.sha256, "size": item.size}
                for item in stage.env_files
            ],
            "units": stage.unit_paths,
        },
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def build_package(
    profile: Profile,
    target: Target,
    *,
    force: bool = False,
    log: Log | None = None,
) -> BuildResult:
    """执行一次完整构建。"""
    log = log or (lambda _message: None)
    log_lines: list[str] = []

    def emit(message: str) -> None:
        log_lines.append(message)
        log(message)

    mode = profile.resolved_dependencies_mode()
    try:
        venv_root = profile.resolved_venv_root() if mode == "venv" else None
    except ValueError as exc:
        raise BuildError(str(exc)) from exc

    _check_env_files(profile)
    _check_postinst_script(profile)
    project = Path(profile.project_dir)
    log(f"检查 git 工作区：{project}")
    work = Path(tempfile.mkdtemp(prefix="deb-packager-build-"))
    try:
        try:
            source = export_tree(
                project,
                work / "src",
                include=profile.include,
                exclude=profile.exclude,
            )
        except GitError as exc:
            raise BuildError(str(exc)) from exc
        emit(f"commit {source.commit}，文件 {len(source.files)} 个")

        if mode == "none":
            requirements_path = None
            requirements_kind = "none"
            requirements_sha = ""
            packages = []
        else:
            requirements_path, requirements_kind, packages = _prepare_requirements(
                profile, work, emit
            )
            requirements_sha = _sha256_file(requirements_path)

        with SshClient(target, emit) as ssh:
            architecture = ssh.dpkg_architecture()
            if profile.architecture != "auto" and profile.architecture != architecture:
                raise BuildError(
                    f"profile 要求 {profile.architecture}，目标机是 {architecture}"
                )
            emit(f"目标架构 {architecture}")

            stage = build_stage(
                profile,
                source_dir=work / "src",
                stage_root=work / "stage",
                architecture=architecture,
            )
            # export_tree 的 destination 是临时目录，这里重新指向它。
            if not stage.files:
                raise BuildError("staging 里没有文件")

            remote_work = ssh.mktemp_dir()
            emit(f"远程临时目录 {remote_work}")
            try:
                ssh.upload_tree(
                    stage.stage_root,
                    f"{remote_work}/stage.tar.gz",
                    f"{remote_work}/stage",
                )
                remote_stage = f"{remote_work}/stage"
                if requirements_path is not None:
                    ssh.put(requirements_path, f"{remote_work}/requirements.txt")

                python = profile.resolved_python()
                base_python: str | None = None
                python_version = ""
                if mode == "vendor":
                    check = ssh.run(
                        f"test -x {shlex.quote(python)}",
                        check=False,
                        log_output=False,
                    )
                    if check.exit_code != 0:
                        raise BuildError(
                            "目标机解释器不存在或不可执行："
                            f"{python}；请修改 profile 的 Python 解释器"
                        )
                    python_version = ssh.python_version(python)
                    emit(f"解释器 {python}（Python {python_version}）")

                    vendor = f"{remote_stage}{stage.install_root}/vendor"
                    ssh.mkdir_p(vendor)
                    uv = ssh.ensure_uv(architecture)
                    install_cwd = _requirements_install_cwd(
                        profile, f"{remote_stage}{stage.install_root}"
                    )
                    command = _requirements_install_command(
                        uv,
                        python,
                        vendor,
                        f"{remote_work}/requirements.txt",
                        cwd=install_cwd,
                    )
                    emit("安装依赖到 vendor/ ...")
                    ssh.run(
                        command,
                        timeout=1800,
                        env={"UV_COMPILE_BYTECODE": "0", "UV_NO_PROGRESS": "1"},
                    )
                    # 有些 wheel/uv 版本仍会留下 __pycache__，deb 不允许这类文件。
                    ssh.run(
                        f"find {shlex.quote(vendor)} -type d -name __pycache__ "
                        f"-prune -exec rm -rf {{}} + ; "
                        f"find {shlex.quote(vendor)} -name '*.pyc' -delete",
                        check=False,
                        log_output=False,
                    )
                elif mode == "venv":
                    if venv_root is None:
                        raise BuildError("缺少 venv 路径")
                    base_python = _resolve_base_python(ssh, profile, python)
                    python_version = ssh.python_version(base_python)
                    emit(f"解释器 {base_python}（Python {python_version}）")

                    staged_venv = f"{remote_stage}{venv_root}"
                    uv = ssh.ensure_uv(architecture)
                    emit(f"创建 venv {venv_root} ...")
                    ssh.run(
                        f"{shlex.quote(uv)} venv "
                        f"--python {shlex.quote(base_python)} "
                        f"{shlex.quote(staged_venv)}",
                        timeout=300,
                        env={"UV_NO_PROGRESS": "1"},
                    )
                    emit("安装依赖到 venv ...")
                    install_cwd = _requirements_install_cwd(
                        profile, f"{remote_stage}{stage.install_root}"
                    )
                    prefix = f"cd {shlex.quote(install_cwd)} && " if install_cwd else ""
                    ssh.run(
                        f"{prefix}{shlex.quote(uv)} pip install "
                        f"--python {shlex.quote(staged_venv + '/bin/python')} "
                        f"-r {shlex.quote(remote_work + '/requirements.txt')} "
                        "--no-build --link-mode=copy",
                        timeout=1800,
                        env={"UV_COMPILE_BYTECODE": "0", "UV_NO_PROGRESS": "1"},
                    )
                    ssh.run(
                        f"find {shlex.quote(staged_venv)} -type d -name __pycache__ "
                        f"-prune -exec rm -rf {{}} + ; "
                        f"find {shlex.quote(staged_venv)} -name '*.pyc' -delete",
                        check=False,
                        log_output=False,
                    )
                    emit("修正 venv 内脚本路径 ...")
                    _rewrite_venv_paths(ssh, staged_venv, remote_stage)

                install_files, install_bytes = _remote_stage_stats(ssh, remote_stage)

                deb_name = f"{profile.package}_{profile.version}_{architecture}.deb"
                remote_deb = f"{remote_work}/{deb_name}"
                emit(f"打包 {deb_name} ...")
                ssh.run(
                    f"dpkg-deb --root-owner-group --build {remote_stage} {remote_deb}",
                    timeout=600,
                )
                ssh.run(f"dpkg-deb -I {remote_deb}", log_output=True)
                listing = ssh.run(f"dpkg-deb -c {remote_deb}", log_output=False)
                markers = ["/__pycache__/", "/.git/", "/._"]
                if mode != "venv":
                    markers.append("/.venv/")
                forbidden = [
                    line
                    for line in listing.stdout.splitlines()
                    if any(marker in line for marker in markers)
                ]
                if forbidden:
                    raise BuildError(
                        "deb 里出现了不允许的文件：\n" + "\n".join(forbidden[:10])
                    )

                output_dir = Path(profile.output_dir).expanduser()
                if not output_dir.is_absolute():
                    output_dir = Path.cwd() / output_dir
                artifact_dir = output_dir / profile.package / profile.version
                if artifact_dir.exists() and any(artifact_dir.iterdir()) and not force:
                    raise BuildError(
                        f"产物目录已存在：{artifact_dir}；确认覆盖请传 force=true"
                    )
                artifact_dir.mkdir(parents=True, exist_ok=True)
                local_deb = artifact_dir / deb_name
                ssh.get(remote_deb, local_deb)
                sha256 = _sha256_file(local_deb)
                size = local_deb.stat().st_size
                sha_path = artifact_dir / f"{deb_name}.sha256"
                sha_path.write_text(f"{sha256}  {deb_name}\n", encoding="utf-8")
                manifest_path = artifact_dir / "manifest.json"
                _write_manifest(
                    manifest_path,
                    profile=profile,
                    architecture=architecture,
                    deb_name=deb_name,
                    sha256=sha256,
                    size=size,
                    source=source,
                    stage=stage,
                    target=target,
                    fingerprint=ssh.host_key_fingerprint,
                    python=python,
                    python_version=python_version,
                    dependencies_mode=mode,
                    base_python=base_python,
                    install_files=install_files,
                    install_bytes=install_bytes,
                    requirements_kind=requirements_kind,
                    requirements_sha=requirements_sha,
                    packages=packages,
                )
                emit(f"产物：{local_deb}")
                emit(f"sha256：{sha256}")
                return BuildResult(
                    package=profile.package,
                    version=profile.version,
                    architecture=architecture,
                    deb_path=local_deb,
                    manifest_path=manifest_path,
                    sha256_path=sha_path,
                    sha256=sha256,
                    size=size,
                    log_lines=log_lines,
                )
            finally:
                if not profile.keep_remote:
                    ssh.run(
                        f"rm -rf {remote_work}",
                        check=False,
                        log_output=False,
                    )
    finally:
        shutil.rmtree(work, ignore_errors=True)
