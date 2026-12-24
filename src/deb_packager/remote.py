"""通过 SSH 在目标机上执行构建。

只支持账号密码登录：机器人更换频繁，不假设固定机器或已配好的密钥。
密码只在内存里使用，不写配置、不进日志。首次连接的主机指纹会自动接受并
记录到 `~/.config/deb-packager/known_hosts`。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import shlex
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import paramiko

UV_VERSION = "0.11.18"

Log = Callable[[str], None]


class RemoteError(RuntimeError):
    """SSH 连接、远程命令或文件传输失败。"""


@dataclass(frozen=True)
class Target:
    host: str
    user: str
    password: str
    port: int = 22


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


def _default_known_hosts() -> Path:
    override = os.environ.get("DEB_PACKAGER_KNOWN_HOSTS")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "deb-packager" / "known_hosts"


def _default_cache_dir() -> Path:
    override = os.environ.get("DEB_PACKAGER_CACHE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cache" / "deb-packager"


def _fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    encoded = base64.b64encode(digest).decode().rstrip("=")
    return f"SHA256:{encoded}"


class SshClient:
    """一个带日志和超时的 paramiko 封装。"""

    def __init__(self, target: Target, log: Log | None = None) -> None:
        self._target = target
        self._log = log or (lambda _message: None)
        self._client: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self.host_key_fingerprint: str | None = None

    def __enter__(self) -> SshClient:
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def connect(self) -> None:
        """建立连接并记录主机指纹。"""
        if self._client is not None:
            return
        known_hosts = _default_known_hosts()
        known_hosts.parent.mkdir(parents=True, exist_ok=True)
        client = paramiko.SSHClient()
        if known_hosts.is_file():
            client.load_host_keys(str(known_hosts))
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self._log(
            f"连接 {self._target.user}@{self._target.host}:{self._target.port} ..."
        )
        try:
            client.connect(
                self._target.host,
                port=self._target.port,
                username=self._target.user,
                password=self._target.password,
                allow_agent=False,
                look_for_keys=False,
                timeout=15,
                banner_timeout=15,
                auth_timeout=15,
            )
        except paramiko.BadHostKeyException as exc:
            raise RemoteError(
                f"目标机主机指纹与 {known_hosts} 不一致，拒绝连接：{exc}"
            ) from exc
        except paramiko.AuthenticationException as exc:
            raise RemoteError("SSH 账号或密码错误") from exc
        except OSError as exc:
            raise RemoteError(f"SSH 连接失败：{exc}") from exc

        transport = client.get_transport()
        if transport is not None:
            self.host_key_fingerprint = _fingerprint(transport.get_remote_server_key())
            self._log(f"主机指纹 {self.host_key_fingerprint}")
        client.save_host_keys(str(known_hosts))
        self._client = client

    @property
    def client(self) -> paramiko.SSHClient:
        if self._client is None:
            raise RemoteError("SSH 尚未连接")
        return self._client

    @property
    def sftp(self) -> paramiko.SFTPClient:
        if self._sftp is None:
            self._sftp = self.client.open_sftp()
        return self._sftp

    def close(self) -> None:
        """关闭 SFTP 和 SSH。"""
        if self._sftp is not None:
            try:
                self._sftp.close()
            finally:
                self._sftp = None
        if self._client is not None:
            self._client.close()
            self._client = None

    def _command_with_env(self, command: str, env: dict[str, str] | None) -> str:
        if not env:
            return command
        prefix = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
        return f"env {prefix} sh -c {shlex.quote(command)}"

    def run(
        self,
        command: str,
        *,
        check: bool = True,
        timeout: float = 300.0,
        env: dict[str, str] | None = None,
        log_output: bool = True,
    ) -> CommandResult:
        """执行远程命令，按行回显输出。"""
        full_command = self._command_with_env(command, env)
        self._log(f"$ {command}")
        channel = self.client.get_transport().open_session()  # type: ignore[union-attr]
        channel.exec_command(full_command)
        deadline = time.monotonic() + timeout
        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        stdout_buffer = b""
        stderr_buffer = b""

        def emit(buffer: bytes, stream: list[bytes], is_stderr: bool) -> bytes:
            stream.append(buffer)
            if log_output:
                text = buffer.decode("utf-8", errors="replace")
                for line in text.splitlines():
                    if line.strip():
                        self._log(("! " if is_stderr else "") + line)
            return b""

        while True:
            if time.monotonic() > deadline:
                channel.close()
                raise RemoteError(f"远程命令超时（{timeout:.0f}s）：{command}")
            if channel.recv_ready():
                chunk = channel.recv(32768)
                if chunk:
                    stdout_buffer += chunk
                    while b"\n" in stdout_buffer:
                        line, stdout_buffer = stdout_buffer.split(b"\n", 1)
                        stdout_buffer = emit(line + b"\n", stdout_chunks, False)
            if channel.recv_stderr_ready():
                chunk = channel.recv_stderr(32768)
                if chunk:
                    stderr_buffer += chunk
                    while b"\n" in stderr_buffer:
                        line, stderr_buffer = stderr_buffer.split(b"\n", 1)
                        stderr_buffer = emit(line + b"\n", stderr_chunks, True)
            if (
                channel.exit_status_ready()
                and not channel.recv_ready()
                and not channel.recv_stderr_ready()
            ):
                break
            select.select([channel], [], [], 0.2)

        if stdout_buffer:
            emit(stdout_buffer, stdout_chunks, False)
        if stderr_buffer:
            emit(stderr_buffer, stderr_chunks, True)
        exit_code = channel.recv_exit_status()
        channel.close()

        result = CommandResult(
            exit_code=exit_code,
            stdout=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
            stderr=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
        )
        if check and exit_code != 0:
            tail = (result.stderr or result.stdout).strip().splitlines()[-8:]
            detail = "\n".join(tail) or "no output"
            raise RemoteError(f"远程命令失败（exit {exit_code}）：{command}\n{detail}")
        return result

    def mkdir_p(self, remote_path: str) -> None:
        """在目标机上递归创建目录。"""
        self.run(f"mkdir -p {shlex.quote(remote_path)}", check=True)

    def put(self, local_path: str | Path, remote_path: str) -> None:
        """上传一个文件，自动创建父目录。"""
        local = Path(local_path)
        remote_parent = str(Path(remote_path).parent)
        self.mkdir_p(remote_parent)
        size_mib = local.stat().st_size / 1024 / 1024
        self._log(f"上传 {local.name}（{size_mib:.1f} MiB）-> {remote_path}")
        self.sftp.put(str(local), remote_path, confirm=True)
        self.sftp.chmod(remote_path, local.stat().st_mode & 0o777)
        self._log(f"上传完成 {local.name}")

    def get(self, remote_path: str, local_path: str | Path) -> None:
        """下载文件。"""
        local = Path(local_path)
        local.parent.mkdir(parents=True, exist_ok=True)
        self._log(f"下载 {remote_path} -> {local}")
        self.sftp.get(remote_path, str(local))

    def upload_tree(self, local_dir: str | Path, remote_tar: str, remote_dir: str) -> None:
        """把本地目录打成 tar.gz 上传并在目标机解压。"""
        local = Path(local_dir)
        with tempfile.TemporaryDirectory(prefix="deb-packager-upload-") as tmp:
            archive = Path(tmp) / "tree.tar.gz"
            # 用 Python 的 tarfile 而不是系统 tar：macOS 的 bsdtar 会带
            # AppleDouble/xattr 头，目标机解包时出现一堆警告。
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(str(local), arcname=".", recursive=False)
                for path in sorted(local.rglob("*")):
                    tar.add(
                        str(path),
                        arcname=path.relative_to(local).as_posix(),
                        recursive=False,
                    )
            self.put(archive, remote_tar)
        self.mkdir_p(remote_dir)
        self.run(
            f"tar -xzf {shlex.quote(remote_tar)} -C {shlex.quote(remote_dir)}",
            check=True,
        )

    def mktemp_dir(self, prefix: str = "deb-packager.") -> str:
        """在目标机创建临时目录。

        用 /var/tmp 而不是 /tmp：很多板子的 /tmp 是 tmpfs，会被算进内存，
        几百 MB 的 venv 容易触发 OOM。
        """
        result = self.run(
            f"mktemp -d /var/tmp/{prefix}XXXXXX",
            check=True,
            log_output=False,
        )
        path = result.stdout.strip()
        if not path:
            raise RemoteError("mktemp 没有返回路径")
        return path

    def dpkg_architecture(self) -> str:
        """目标机 dpkg 架构，例如 amd64 / arm64。"""
        return self.run(
            "dpkg --print-architecture", check=True, log_output=False
        ).stdout.strip()

    def python_version(self, python: str) -> str:
        """目标渲染后的解释器版本。"""
        result = self.run(
            f"{shlex.quote(python)} -c 'import sys; print(\"%d.%d\" % sys.version_info[:2])'",
            check=True,
            log_output=False,
        )
        return result.stdout.strip()

    def ensure_uv(self, architecture: str) -> str:
        """确保目标机有 uv，返回远程可执行路径。"""
        existing = self.run(
            "command -v uv || true", check=False, log_output=False
        ).stdout.strip()
        if existing:
            self._log(f"使用目标机已安装的 uv：{existing}")
            return existing

        version_dir = f"{UV_VERSION}-{architecture}"
        absolute = self.run(
            f'printf "%s/.cache/deb-packager/uv/{version_dir}/uv" "$HOME"',
            check=True,
            log_output=False,
        ).stdout.strip()
        if not absolute:
            raise RemoteError("无法解析目标机 HOME 路径")
        check = self.run(f"test -x {shlex.quote(absolute)}", check=False, log_output=False)
        if check.exit_code == 0:
            return absolute

        local = _download_uv(architecture, self._log)
        self.put(local, absolute)
        self.run(f"chmod +x {shlex.quote(absolute)}", check=True)
        return absolute


def _download_uv(architecture: str, log: Log) -> Path:
    """从 PyPI 下载目标架构的 uv wheel，取出静态二进制并缓存。"""
    platform = {
        "amd64": "manylinux_2_17_x86_64",
        "arm64": "manylinux_2_17_aarch64",
    }.get(architecture)
    if platform is None:
        raise RemoteError(f"不支持的架构：{architecture}")

    cache = _default_cache_dir() / "uv" / UV_VERSION / architecture
    binary = cache / "uv"
    if binary.is_file():
        return binary

    cache.mkdir(parents=True, exist_ok=True)
    log(f"下载 uv {UV_VERSION}（{architecture}）...")
    url = f"https://pypi.org/pypi/uv/{UV_VERSION}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            metadata = json.load(response)
    except OSError as exc:
        raise RemoteError(f"下载 uv 元数据失败：{exc}") from exc

    candidates = [
        item
        for item in metadata.get("urls", [])
        if item.get("filename", "").endswith(".whl")
        and platform in item.get("filename", "")
    ]
    if not candidates:
        raise RemoteError(f"PyPI 上没有找到 uv 的 {architecture} wheel")
    wheel_url = candidates[0]["url"]

    with tempfile.TemporaryDirectory(prefix="deb-packager-uv-") as tmp:
        wheel = Path(tmp) / "uv.whl"
        try:
            urllib.request.urlretrieve(wheel_url, wheel)
        except OSError as exc:
            raise RemoteError(f"下载 uv wheel 失败：{exc}") from exc
        with zipfile.ZipFile(wheel) as archive:
            member = next(
                (
                    name
                    for name in archive.namelist()
                    if name.endswith(".data/scripts/uv")
                ),
                None,
            )
            if member is None:
                raise RemoteError("uv wheel 里没有找到 uv 可执行文件")
            binary.write_bytes(archive.read(member))
    binary.chmod(0o755)
    log(f"uv 已缓存：{binary}")
    return binary
