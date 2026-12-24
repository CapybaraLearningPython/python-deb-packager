"""Tests for remote command construction."""

from deb_packager.remote import SshClient


def test_command_with_env_uses_shell_for_compound_commands() -> None:
    client = object.__new__(SshClient)
    command = client._command_with_env(
        "cd /tmp/stage && uv pip install -r /tmp/requirements.txt",
        {"UV_NO_PROGRESS": "1"},
    )
    assert command == (
        "env UV_NO_PROGRESS=1 sh -c "
        "'cd /tmp/stage && uv pip install -r /tmp/requirements.txt'"
    )
    assert client._command_with_env("echo hi", None) == "echo hi"
