"""命令行入口。"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from deb_packager.build import BuildError, build_package
from deb_packager.git_source import GitError, inspect_project
from deb_packager.models import Profile
from deb_packager.profiles import (
    ProfileError,
    default_profiles_dir,
    list_profiles,
    load_profile,
)
from deb_packager.remote import RemoteError, Target

DEFAULT_PASSWORD_ENV = "DEB_PACKAGER_PASSWORD"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deb-packager",
        description="为 OTA 生成无交互 deb、manifest 和 sha256",
    )
    parser.add_argument("--version", action="version", version="deb-packager 0.1.0")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="启动本地 Web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--profiles-dir", default=None)

    build = subparsers.add_parser("build", help="构建一个 deb")
    build.add_argument("profile", help="profile JSON 路径")
    build.add_argument("--host", required=True)
    build.add_argument("--user", required=True)
    build.add_argument("--port", type=int, default=22)
    build.add_argument(
        "--password-env",
        default=DEFAULT_PASSWORD_ENV,
        help=f"从该环境变量读取密码（默认 {DEFAULT_PASSWORD_ENV}）",
    )
    build.add_argument("--force", action="store_true", help="覆盖已有产物")
    build.add_argument("--keep-remote", action="store_true", help="保留目标机临时目录")

    validate = subparsers.add_parser("validate", help="校验 profile 和 git 状态")
    validate.add_argument("profile")

    listing = subparsers.add_parser("list", help="列出 profile")
    listing.add_argument("--profiles-dir", default=None)
    return parser


def _print_log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _read_password(env_name: str) -> str:
    value = os.environ.get(env_name)
    if value:
        return value
    return getpass.getpass("SSH password: ")


def _validate(profile_path: str) -> Profile:
    profile = load_profile(profile_path)
    repo_root, prefix, commit = inspect_project(profile.project_dir)
    print(f"profile: {profile.package} {profile.version}")
    print(f"repo: {repo_root} prefix={prefix or '.'} commit={commit}")
    print(f"install_root: {profile.resolved_install_root()}")
    print(f"python: {profile.resolved_python()}")
    mode = profile.resolved_dependencies_mode()
    print(f"dependencies: {mode}")
    if mode == "venv":
        print(f"venv: {profile.resolved_venv_root()}")
        print(f"base_python: {profile.base_python or '<auto: sys._base_executable>'}")
    print(f"services: {', '.join(service.name for service in profile.services) or '-'}")
    for item in profile.env_files:
        source = Path(item.source).expanduser()
        if not source.is_absolute():
            source = Path(profile.project_dir) / source
        if not source.is_file():
            raise ProfileError(f"env file not found: {source}")
        print(f"env: {source} -> {item.target} ({item.mode})")
    return profile


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "serve":
        from deb_packager.web import create_app

        profiles_dir = args.profiles_dir or default_profiles_dir()
        app = create_app(Path(profiles_dir))
        import uvicorn

        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "list":
        for item in list_profiles(args.profiles_dir or default_profiles_dir()):
            status = "ok" if item.get("valid") else "invalid"
            print(f"{item['name']}: {status} {item.get('package', '')}")
        return 0

    if args.command == "validate":
        try:
            _validate(args.profile)
        except (ProfileError, GitError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "build":
        try:
            profile = load_profile(args.profile)
            if args.keep_remote:
                profile = profile.model_copy(update={"keep_remote": True})
            password = _read_password(args.password_env)
            result = build_package(
                profile,
                Target(
                    host=args.host,
                    user=args.user,
                    password=password,
                    port=args.port,
                ),
                force=args.force,
                log=_print_log,
            )
        except (ProfileError, GitError, BuildError, RemoteError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"deb: {result.deb_path}")
        print(f"manifest: {result.manifest_path}")
        print(f"sha256: {result.sha256}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
