"""本地 Web UI：编辑 profile、填目标机、构建并下载产物。"""

from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ValidationError

from deb_packager.build import BuildError, build_package
from deb_packager.git_source import GitError, inspect_project
from deb_packager.models import Profile
from deb_packager.profiles import (
    ProfileError,
    list_profiles,
    load_profile,
    save_profile,
)
from deb_packager.remote import RemoteError, Target

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class BuildRequest(BaseModel):
    profile: str
    host: str
    user: str
    password: str
    port: int = 22
    force: bool = False
    profile_data: dict[str, Any] | None = None


class NewProfileRequest(BaseModel):
    name: str


@dataclass
class _Job:
    id: str
    profile: str
    host: str
    user: str
    status: str = "running"
    logs: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    paths: dict[str, Path] = field(default_factory=dict)
    error: str | None = None


def _validation_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """把 pydantic 的 ctx 里不可序列化的异常转成字符串。"""
    result: list[dict[str, Any]] = []
    for item in exc.errors(include_url=False):
        ctx = item.get("ctx")
        if ctx:
            ctx = {key: str(value) for key, value in ctx.items()}
        result.append(
            {
                "loc": list(item.get("loc", ())),
                "msg": item.get("msg"),
                "type": item.get("type"),
                **({"ctx": ctx} if ctx else {}),
            }
        )
    return result


class _ProfileStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        if not _NAME_RE.fullmatch(name):
            raise HTTPException(status_code=400, detail="invalid profile name")
        return self.directory / f"{name}.json"

    def read_raw(self, name: str) -> dict[str, Any]:
        path = self.path(name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="profile not found")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def save_raw(self, name: str, payload: dict[str, Any]) -> Profile:
        try:
            profile = Profile.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=_validation_errors(exc)) from exc
        save_profile(self.path(name), profile)
        return profile


def _template_path() -> Path:
    return Path(__file__).with_name("templates") / "index.html"


def create_app(profiles_dir: Path) -> FastAPI:
    app = FastAPI(title="deb-packager", docs_url=None, redoc_url=None)
    store = _ProfileStore(profiles_dir)
    jobs: dict[str, _Job] = {}
    jobs_lock = threading.Lock()

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _template_path().read_text(encoding="utf-8")

    @app.get("/api/profiles")
    def api_profiles() -> list[dict[str, Any]]:
        return list_profiles(store.directory)

    @app.get("/api/profiles/{name}")
    def api_profile(name: str) -> dict[str, Any]:
        return store.read_raw(name)

    @app.put("/api/profiles/{name}")
    def api_save_profile(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        profile = store.save_raw(name, payload)
        return {"ok": True, "package": profile.package, "version": profile.version}

    @app.post("/api/profiles")
    def api_create_profile(body: NewProfileRequest) -> dict[str, Any]:
        path = store.path(body.name)
        if path.exists():
            raise HTTPException(status_code=409, detail="profile already exists")
        template = {
            "schema_version": 1,
            "package": "example-app",
            "version": "0.1.0",
            "maintainer": "you@example.com",
            "display_name": "Example App",
            "description": "Replace this description.",
            "architecture": "auto",
            "project_dir": "/absolute/path/to/project",
            "include": [],
            "exclude": ["tests/**", "docs/**", "**/__pycache__/**"],
            "install_root": "/opt/{package}",
            "python": "{root}/.venv/bin/python",
            "requirements": "auto",
            "dependencies_mode": "auto",
            "base_python": None,
            "env_files": [],
            "services": [
                {
                    "name": "example-app",
                    "exec": ["-m", "app"],
                    "user": "root",
                    "group": None,
                    "supplementary_groups": [],
                    "environment": {},
                    "working_directory": "{root}",
                    "after": ["network-online.target"],
                    "wants": ["network-online.target"],
                    "restart": "on-failure",
                    "restart_sec": 10,
                    "timeout_stop_sec": 20,
                    "memory_max": None,
                    "runtime_directory": None,
                    "unit_path": "/lib/systemd/system/{name}.service",
                }
            ],
            "cleanup_paths": [],
            "install_user": None,
            "writable_paths": [],
            "output_dir": "dist",
        }
        save_profile(path, Profile.model_validate(template))
        return {"ok": True}

    @app.post("/api/validate")
    def api_validate(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            profile = Profile.model_validate(payload)
        except ValidationError as exc:
            return {"ok": False, "errors": _validation_errors(exc)}
        return {
            "ok": True,
            "package": profile.package,
            "version": profile.version,
            "installRoot": profile.resolved_install_root(),
            "python": profile.resolved_python(),
        }

    @app.post("/api/build")
    def api_build(request: BuildRequest) -> dict[str, Any]:
        if request.profile_data is not None:
            try:
                profile = Profile.model_validate(request.profile_data)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=400, detail=_validation_errors(exc)
                ) from exc
        else:
            try:
                profile = load_profile(store.path(request.profile))
            except ProfileError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        # 构建只导出已提交内容，工作区有改动时直接拒绝，不启动任务。
        try:
            inspect_project(profile.project_dir)
        except GitError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        job = _Job(
            id=uuid.uuid4().hex,
            profile=request.profile,
            host=request.host,
            user=request.user,
        )
        with jobs_lock:
            jobs[job.id] = job
            while len(jobs) > 20:
                oldest = next(iter(jobs))
                jobs.pop(oldest, None)

        def run() -> None:
            try:
                result = build_package(
                    profile,
                    Target(
                        host=request.host,
                        user=request.user,
                        password=request.password,
                        port=request.port,
                    ),
                    force=request.force,
                    log=job.logs.append,
                )
                job.result = {
                    "package": result.package,
                    "version": result.version,
                    "architecture": result.architecture,
                    "deb": result.deb_path.name,
                    "manifest": result.manifest_path.name,
                    "sha256": result.sha256,
                    "size": result.size,
                }
                job.paths = {
                    "deb": result.deb_path,
                    "manifest": result.manifest_path,
                    "sha256": result.sha256_path,
                }
                job.status = "succeeded"
            except (BuildError, RemoteError, GitError, ProfileError) as exc:
                job.error = str(exc)
                job.status = "failed"
                job.logs.append(f"错误：{exc}")
            except Exception as exc:  # noqa: BLE001 - 线程里必须兜住并回报
                job.error = f"{type(exc).__name__}: {exc}"
                job.status = "failed"
                job.logs.append(f"未预期错误：{job.error}")

        threading.Thread(target=run, daemon=True).start()
        return {"job": job.id}

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str) -> dict[str, Any]:
        with jobs_lock:
            job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return {
            "id": job.id,
            "profile": job.profile,
            "host": job.host,
            "user": job.user,
            "status": job.status,
            "logs": job.logs[-500:],
            "result": job.result,
            "error": job.error,
        }

    @app.get("/api/jobs/{job_id}/download/{kind}")
    def api_download(job_id: str, kind: str) -> FileResponse:
        with jobs_lock:
            job = jobs.get(job_id)
        if job is None or job.status != "succeeded" or job.result is None:
            raise HTTPException(status_code=404, detail="artifact not available")
        path = job.paths.get(kind)
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="artifact not found")
        return FileResponse(path, filename=path.name)

    return app


__all__ = ["create_app"]