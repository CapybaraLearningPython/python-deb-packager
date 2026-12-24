# deb-packager

为 OTA 交付生成**无交互 deb** 的内部工具。

它只负责构建：

- `.deb`
- `manifest.json`
- `.sha256`

不安装、不重启服务，不处理 A/B 槽、回滚、签名或 OTA 编排。安装和升级由
OTA 侧负责。

完整使用说明见 [docs/references/deb-packager-user-manual.md](docs/references/deb-packager-user-manual.md)。

## 做什么

- 按 profile 描述，把任意 Python + systemd 项目的代码、`.env`、依赖打进 deb
- 在目标 arm64/amd64 Linux 机器上通过 SSH 执行依赖安装和 `dpkg-deb`
- 依赖支持两种落点：systemd 项目装在包内 `vendor/`，由 unit 的 `PYTHONPATH`
  指向；脚本自启的项目可把 venv 整体打进 deb
- 代码必须 git clean，用 `git archive HEAD` 导出，manifest 记录 commit
- 首次 SSH 连接自动接受主机指纹并记录到
  `~/.config/deb-packager/known_hosts`

## 安装和启动

需要本机有 `uv`，目标机有 `python3`、`dpkg-deb`、`tar`。目标机没有 `uv`
时，工具会从 PyPI 下载对应架构的 uv 并缓存、上传。

```bash
cd deb-packager
uv sync
uv run deb-packager serve
# 浏览器打开 http://127.0.0.1:8787
```

命令行构建：

```bash
export DEB_PACKAGER_PASSWORD='...'
uv run deb-packager build profiles/rayx.json \
  --host 192.168.20.215 \
  --user radxa
```

`--password-env` 可以改读取密码的环境变量名；没有设置时会交互式询问。
密码不会落盘，也不会写进日志。

校验 profile 和 git 状态：

```bash
uv run deb-packager validate profiles/rayx.json
uv run deb-packager list
```

## Profile

一个项目一个 JSON，集中放在 `profiles/`。最小示例：

```json
{
  "package": "sample-app",
  "version": "0.1.0",
  "maintainer": "you@example.com",
  "project_dir": "/absolute/path/to/project",
  "install_root": "/opt/{package}",
  "python": "{root}/.venv/bin/python",
  "requirements": "auto",
  "env_files": [
    { "source": ".env", "target": "{root}/.env", "mode": "0644" }
  ],
  "services": [
    {
      "name": "sample-app",
      "exec": ["-m", "app", "serve"],
      "user": "root",
      "working_directory": "{root}",
      "unit_path": "/lib/systemd/system/{name}.service"
    }
  ]
}
```

主要字段：

| 字段 | 说明 |
|---|---|
| `package` / `version` | Debian 包名（小写）和版本，版本手填 |
| `project_dir` | 项目路径；可以是 monorepo 的子目录 |
| `include` / `exclude` | 相对项目根的 glob；`include` 为空表示全部已跟踪文件 |
| `install_root` | 目标安装目录，支持 `{package}` |
| `python` | 目标机解释器，默认 `{root}/.venv/bin/python` |
| `requirements` | `auto` / `uv.lock` / `requirements.txt` |
| `dependencies_mode` | `auto` / `vendor` / `venv` / `none`；auto = 有服务用 vendor，无服务用打包的 venv |
| `base_python` | venv 模式的基础解释器；留空则取现有解释器的 `sys._base_executable` |
| `env_files` | 从构建机带进包的外部文件；`source` 可以是不入库的 `.env` |
| `services` | systemd unit 列表，全部由模板生成 |
| `cleanup_paths` | postinst 里删除的旧 unit/drop-in，例如 `deploy.sh` 遗留文件 |
| `install_user` | 可选；安装后把可写目录 chown 给这个用户（用其登录组） |
| `writable_paths` | 运行期需要写入的目录，每项渲染后必须在 `install_root` 内；`{root}` 表示整个安装目录 |
| `postinst_enabled` | 是否启用自定义 postinst，默认 `false`；未启用时忽略脚本路径 |
| `postinst_script` | 启用时必填；自定义 postinst 脚本路径（相对 `project_dir` 或绝对路径） |
| `postinst_position` | 自定义脚本位置：`before`（启动服务前，默认）或 `after`（启动服务后） |
| `output_dir` | 产物目录，默认 `dist/` |
| `keep_remote` | 保留目标机临时目录，排查用 |

占位符：`{root}`、`{package}`、`{python}`、`{vendor}`、`{name}`。

`env_files.source` 是相对 `project_dir` 的路径或绝对路径；`.env` 通常被
gitignore，所以不会被 `git archive` 带进来，必须显式声明。manifest 只记录
它的 sha256 和大小，不记录内容。

## 构建流程

1. 检查 `project_dir` 对应的 git 路径没有未提交改动
2. `git archive HEAD:<prefix>` 导出项目，按 include/exclude 过滤
3. `uv export` 从 `uv.lock` 生成 `requirements.txt`（或直接用 requirements.txt）
4. SSH 连接目标机，读取 `dpkg --print-architecture`
5. 确认 profile 指定的解释器存在，读取 Python 版本
6. 上传 staging，按 `dependencies_mode` 安装依赖：vendor 模式用目标机 Python + uv 装到 `vendor/`；venv 模式在 staging 里创建 `<venv>`（基础解释器来自 `base_python` 或现有解释器的 `sys._base_executable`），装完再把脚本里的临时路径改回安装路径
7. 在目标机执行 `dpkg-deb --root-owner-group --build`
8. 校验 deb 文件列表，下载到 `dist/<package>/<version>/`
9. 生成 manifest 和 sha256

依赖安装只允许 wheel：`uv pip install --no-build`。缺 sdist 或需要编译的
包会直接失败，不会静默生成一个装不上的包。

安装后的文件默认归 `root` 只读。服务在运行期要写安装目录里的日志或配置时，
配置 `install_user` 和 `writable_paths`，postinst 会创建并 `chown -R` 这些
目录；代码和 `vendor/` 仍保持 root 所有。

## 产物

```text
dist/sample-app/0.1.0/
├── sample-app_0.1.0_arm64.deb
├── sample-app_0.1.0_arm64.deb.sha256
└── manifest.json
```

manifest 给 OTA 侧校验用，包含版本、架构、sha256、大小、git commit、
目标机、Python 版本、依赖来源和包列表。

## 安全边界

- 只支持 SSH 账号密码登录；密码只在内存里
- 不保存密码到浏览器或服务端配置
- 首次连接自动接受主机指纹并写入 known_hosts；指纹不一致会拒绝连接
- postinst/prerm/postrm 全部由模板生成，profile 不能注入任意 shell
- cleanup 路径拒绝 `/`、`/etc`、`/usr` 等危险目录
- deb 默认不允许出现 `.venv` 或 `__pycache__`

## 开发

```bash
uv run ruff check .
uv run pytest
```
