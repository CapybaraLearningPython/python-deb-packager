# deb-packager 用户手册

| 项目 | 内容 |
|---|---|
| 适用产品 | deb-packager OTA 构建工具 |
| 适用对象 | 构建与发布人员、设备维护人员 |
| 修订日期 | 2026-12-03 |
| 文档范围 | 环境要求、Web 界面、Profile 配置、依赖模式、构建流程、产物结构与常见问题。签名、A/B 分区、回滚与 OTA 编排不在本工具范围内。 |

本手册中，「构建机」指运行 deb-packager 的电脑，「目标机」指接收 deb 的机器人；「产物」指构建生成的 `.deb`、`manifest.json` 与 `.sha256` 文件。

## 1. 产品概述

### 1.1 功能简介

deb-packager 将 Python 项目打包为非交互安装的 Debian 软件包，供 OTA 流程分发。工具完成以下工作：

- 从 git 仓库导出已提交内容，按规则过滤后生成安装树；
- 在目标机上使用 uv 安装依赖，并按配置放入 `vendor/` 或随包 venv；
- 生成 systemd unit、postinst/prerm/postrm 等维护脚本；
- 在目标机执行 `dpkg-deb` 构建，回传产物并生成 manifest 与 sha256。

工具只负责构建，不执行安装、不重启设备、不做版本签名与回滚。

### 1.2 运行方式

提供命令行与本地 Web 界面两种方式，二者使用同一套 Profile 与构建逻辑。

| 入口 | 用途 |
|---|---|
| `deb-packager serve` | 启动本地 Web 界面，编辑 Profile 并构建 |
| `deb-packager build <profile>` | 命令行构建单个 Profile |
| `deb-packager validate <profile>` | 校验 Profile 与 git 状态，不连接目标机 |
| `deb-packager list` | 列出 Profile 及有效性 |

> **技术说明**：Web 界面默认监听 `127.0.0.1:8787`，不对外网开放。Profile 默认读取当前工作目录下的 `profiles/`，可通过环境变量 `DEB_PACKAGER_PROFILES` 或 `--profiles-dir` 指定。

## 2. 环境要求

### 2.1 构建机

- Python 3.12 及以上，已安装本项目依赖；
- 可访问目标机 22 端口；
- 构建 `uv.lock` 生成的依赖时需要能访问 PyPI 或镜像源（用于下载 uv 可执行文件）；
- 目标机主机指纹首次连接时自动接受，记录于 `~/.config/deb-packager/known_hosts`。

### 2.2 目标机

- Debian 系 Linux，具备 `dpkg-deb`、`systemctl`；
- 已开放 SSH，构建使用账号密码登录；密码仅在内存中使用，不落盘、不写日志；
- **构建期间可访问 PyPI 或镜像源**。依赖在目标机上通过 uv 下载并安装，安装产物本身不需要联网；
- `/var/tmp` 位于磁盘而非 tmpfs。大体积 venv 的构建在 `/tmp` 为 tmpfs 的设备上可能因内存不足失败；
- venv 模式要求 `base_python` 指向的解释器存在；vendor 模式要求 `python` 指向的解释器已存在。

> **技术说明**：目标机缺少 uv 时，构建机会下载对应架构的静态 uv 并上传，项目本身不需要是 uv 管理的。依赖安装仅接受 wheel，缺少 wheel 或需要本地编译的包会直接失败。

## 3. 快速开始

### 3.1 准备项目

1. 项目必须位于 git 仓库中，且相关路径没有未提交改动；
2. 项目根目录提供 `requirements.txt` 或 `uv.lock`；
3. 确认目标机上 profile 指定的 Python 解释器存在（vendor 模式），或确认 `base_python` 可用（venv 模式）。

未提交的 `.env` 等文件不会进入包，需通过 Profile 的 `env_files` 显式声明。

### 3.2 启动 Web 界面

```bash
uv run deb-packager serve
```

浏览器打开 `http://127.0.0.1:8787`，在左侧选择或新建 Profile，填写目标机地址、用户名与密码后点击「开始构建」。

### 3.3 命令行构建

```bash
uv run deb-packager validate profiles/rayx.json
DEB_PACKAGER_PASSWORD=<密码> uv run deb-packager build profiles/rayx.json \
  --host 192.168.10.72 --user ubuntu
```

| 参数 | 说明 |
|---|---|
| `--host` / `--user` / `--port` | 目标机 SSH 信息，端口默认 22 |
| `--password-env` | 读取密码的环境变量名，默认 `DEB_PACKAGER_PASSWORD`；未设置时交互式询问 |
| `--force` | 允许覆盖已有产物目录 |
| `--keep-remote` | 保留目标机临时目录，用于排查 |

## 4. Web 界面

### 4.1 页面结构

| 区域 | 用途 |
|---|---|
| Profiles | 选择、新建 Profile；加载后显示保存状态 |
| 目标机 | 主机、用户名、密码、端口与「覆盖已有产物」 |
| Profile 配置 | 分页编辑包信息、代码来源、外部文件、服务、运行时、清理项；右侧同步显示 JSON |
| 构建进度 | 步骤状态、总进度、耗时；原始输出折叠显示，失败时自动展开 |

构建期间表单内容以当前值为准，无需先保存；保存后写入 `profiles/<名称>.json`。

### 4.2 构建进度

进度区按固定步骤显示：检查项目、导出源码、准备依赖清单、连接目标机、生成安装树、上传文件、校验解释器、安装依赖、构建 deb、下载产物、完成。每个步骤显示状态与耗时，当前步骤下方显示最近一条日志。

构建失败时，失败步骤标记为红色，原始输出自动展开；产物下载链接与结果摘要仅在成功后显示。

## 5. Profile 配置

### 5.1 字段说明

| 字段 | 说明 |
|---|---|
| `package` / `version` | Debian 包名（小写）与版本；版本手动填写 |
| `maintainer` | 维护者姓名与邮箱，写入 control |
| `display_name` / `description` | 展示名称与描述 |
| `architecture` | `auto`、`amd64` 或 `arm64`；`auto` 读取目标机架构 |
| `depends` | 依赖的系统 deb 包，例如 `libportaudio2` |
| `project_dir` | 项目路径；可以是 monorepo 的子目录 |
| `include` / `exclude` | 相对项目根的 glob；`include` 为空表示全部已跟踪文件 |
| `install_root` | 目标安装目录，支持 `{package}` |
| `python` | 目标机解释器路径，默认 `{root}/.venv/bin/python` |
| `requirements` | `auto`、`uv.lock` 或 `requirements.txt` |
| `dependencies_mode` | `auto`、`vendor`、`venv` 或 `none`，见 5.2 |
| `base_python` | venv 模式的基础解释器；留空时取现有解释器的 `sys._base_executable` |
| `env_files` | 从构建机带入包内的外部文件，常用于 `.env` |
| `services` | systemd unit 列表，见 5.3 |
| `cleanup_paths` | postinst 删除的旧 unit 或 drop-in |
| `install_user` | 安装后将可写目录 chown 给该用户（使用其登录组） |
| `writable_paths` | 运行期需要写入的目录，必须在 `install_root` 内；`{root}` 表示整个安装目录 |
| `postinst_enabled` | 是否启用自定义 postinst，默认 `false`；未启用时忽略 `postinst_script`，不检查文件是否存在 |
| `postinst_script` | 启用时必填；脚本路径（相对 `project_dir` 或绝对路径），内容并入生成的 postinst，以 root 在 `set -e` 下执行 |
| `postinst_position` | 自定义脚本插入位置：`before`（清理和目录授权之后、启动服务之前，默认）或 `after`（服务重启与状态检查之后） |
| `output_dir` | 产物目录，默认 `dist`；相对路径基于服务进程的当前目录 |
| `keep_remote` | 保留目标机临时目录，排查用 |

占位符支持 `{root}`、`{package}`、`{python}`、`{vendor}`、`{name}`。

### 5.2 依赖模式

| 模式 | 依赖位置 | 加载方式 | 适用场景 |
|---|---|---|---|
| `auto` | 有服务时同 `vendor`，无服务时同 `venv` | 随模式 | 默认值 |
| `vendor` | `{root}/vendor` | unit 自动设置 `PYTHONPATH` | systemd 托管的服务 |
| `venv` | `{root}/.../.venv`，随包分发 | 解释器自身 site-packages | 由脚本启动、需要依赖随包的项目 |
| `none` | 不安装 | 由项目自行处理 | 纯文件包或依赖已预装 |

`auto` 规则：Profile 中 `services` 非空时使用 vendor，否则使用 venv。

**vendor 模式**

- 依赖安装到 `{root}/vendor`，生成的 unit 自动追加 `Environment=PYTHONPATH={root}/vendor`；
- 目标机必须预先存在 `python` 指向的解释器；解释器内的 site-packages 不参与运行。

**venv 模式**

- 构建时在目标机 staging 目录内创建 `<venv>`，依赖安装到该 venv，随后随 deb 一起打包；
- `<venv>` 取自 `python` 路径，必须位于 `install_root` 下且形如 `<venv>/bin/python*`；
- 基础解释器优先使用 `base_python`，留空时读取现有解释器的 `sys._base_executable`；两者都不可用时构建失败；
- 打包前会将 venv 内脚本与 `pyvenv.cfg` 中指向临时 staging 的路径改写为安装路径；
- preinst 会在解包前删除目标机上已存在的同名 venv，避免手工部署残留；因此每次升级都会重建 venv；
- venv 内的解释器是指向基础解释器的符号链接，基础解释器路径必须在所有目标镜像上存在。

**none 模式**

跳过依赖清单准备、解释器校验与依赖安装，仅打包代码与脚本。

### 5.3 systemd 服务

每个服务对应一个 unit，全部由模板生成。主要字段：

| 字段 | 说明 |
|---|---|
| `name` | 服务名，同时决定默认 unit 文件名 |
| `exec` | 传给解释器的参数，**每行一个参数**，例如 `-m`、`uvicorn`、`main:app` |
| `user` / `group` | 运行用户与主组 |
| `supplementary_groups` | 附加组；组不存在时服务将无法启动（216/GROUP） |
| `working_directory` | 工作目录，通常为 `{root}` |
| `environment` | 环境变量，每行 `KEY=VALUE`；无需填写 PYTHONPATH |
| `after` / `wants` | systemd 依赖关系，逗号分隔 |
| `restart` / `restart_sec` | 重启策略与间隔 |
| `timeout_stop_sec` | 停止超时 |
| `memory_max` | cgroup 内存上限；留空表示不限 |
| `runtime_directory` | 创建 `/run/<名称>`；仅程序需要固定运行时目录时填写 |
| `unit_path` | unit 安装路径，默认 `/lib/systemd/system/{name}.service` |

> **技术说明**：环境中不要手工设置 `PYTHONPATH`，vendor 模式下工具会写入；venv 模式不写入。unit 安装到 `/lib`，`/etc` 下的同名 unit 会覆盖它，因此手工部署过的旧文件应放入 `cleanup_paths`。

### 5.4 外部文件与可写目录

`env_files` 每项包含源文件、包内目标路径与权限。包内文件属主为 root，运行用户需要读取时使用 `0644`；设置为 `0600` 时服务用户将无法读取。

`install_user` 与 `writable_paths` 用于运行期写入。postinst 会创建目录并 `chown -R` 给指定用户，仅作用于列出的目录；代码与 vendor 保持 root 只读。`writable_paths` 必须位于 `install_root` 内，且必须同时配置 `install_user`。

## 6. 构建流程

1. 校验 Profile、外部文件与 git 工作区；
2. `git archive HEAD:<prefix>` 导出项目，按 include/exclude 过滤；
3. 生成依赖清单：优先 `uv.lock`，否则 `requirements.txt`；
4. SSH 连接目标机，读取 `dpkg --print-architecture` 并校验架构；
5. 生成 staging：代码、外部文件、unit、control 与维护脚本；
6. 上传 staging 到 `/var/tmp/deb-packager.*`；
7. 按依赖模式安装依赖：
   - vendor：`uv pip install --target {root}/vendor`；
   - venv：`uv venv` 后在 staging 内创建 venv 并安装依赖，改写脚本路径；
   - none：跳过；
8. 执行 `dpkg-deb --root-owner-group --build`，检查产物中不含 `__pycache__`、`.git` 等文件；
9. 回传 deb，计算 sha256，写入 manifest；
10. 删除目标机临时目录（`keep_remote` 为真时保留）。

## 7. 产物

构建产物位于 `<output_dir>/<package>/<version>/`：

| 文件 | 内容 |
|---|---|
| `<package>_<version>_<arch>.deb` | 安装包 |
| `<package>_<version>_<arch>.deb.sha256` | 校验文件 |
| `manifest.json` | 构建元数据 |

manifest 主要字段：

- `package`、`version`、`architecture`、`sha256`、`size`、`builtAt`；
- `git`：commit、仓库根目录、项目前缀；
- `target`：主机、用户、主机指纹、解释器与 Python 版本；
- `dependencies`：`mode`、`basePython`、清单来源、清单 sha256 与包列表；
- `install`：安装目录、文件数、字节数、外部文件与 unit 列表。

相对 `output_dir` 以服务进程当前目录为基准；从工具仓库启动时产物位于 `deb-packager/dist/`，而非被构建项目的目录。

## 8. 安装与验证

### 8.1 安装

```bash
sudo dpkg -i <package>_<version>_<arch>.deb
```

postinst 会清理 `cleanup_paths`、修正可写目录权限、启用并重启服务。构建阶段不执行安装，产物需由 OTA 流程或人工安装。

### 8.2 验证安装结果

```bash
dpkg -s <package>                      # Status 应为 install ok installed
dpkg -V <package>                      # 无输出表示文件与包记录一致
dpkg -S <install_root>/main.py         # 确认文件归属
systemctl show <service> -p FragmentPath,ExecMainStartTimestamp,ActiveState
```

`FragmentPath` 应指向 `/usr/lib/systemd/system/<name>.service`。若指向 `/etc/systemd/system/`，说明手工部署的旧 unit 仍在覆盖新 unit，需将其加入 `cleanup_paths` 后重新构建安装。

### 8.3 卸载

```bash
sudo dpkg -r <package>
sudo dpkg -P <package>                 # 同时清除配置记录
```

dpkg 只删除由其安装的文件。运行期生成的日志、缓存与手工部署遗留文件不会自动删除；venv 模式下旧 venv 会在下次安装的 preinst 中被清理。

## 9. 常见问题

| 现象 | 处理方法 |
|---|---|
| 提示工作区不干净 | 提交或清理 `project_dir` 下的改动；未跟踪文件需加入 `.gitignore` |
| 提示没有 `uv.lock` 或 `requirements.txt` | 在项目根目录补充依赖清单，或调整 `project_dir` |
| 目标机解释器不存在（vendor） | 先在目标机创建对应版本 venv，或修改 Profile 的 `python` |
| 无法推导基础解释器（venv） | 显式设置 `base_python` 为镜像中实际存在的解释器路径 |
| venv 构建时内存不足 | 确认目标机 `/var/tmp` 位于磁盘；关闭其他占用内存的服务后重试 |
| SSH 连接失败 `Unable to connect to port 22` | 确认目标机在线；macOS 上还需为启动构建的终端或 IDE 开启「本地网络」权限 |
| `nodename nor servname provided` | 主机字段含端口、协议前缀、全角字符或主机名无法解析；只填写 IP |
| 远程命令卡住 | 目标机可能正在执行 apt/dpkg，dpkg 前端锁会阻塞相关命令 |
| 产物目录已存在 | 勾选「覆盖已有产物」或使用 `--force` |
| deb 下载很慢或中断 | 目标机网络较弱；优先使用有线网络，中断后残留的半成品需覆盖重打 |
| 安装后服务未启动 | 查看 `systemctl status <service>`；确认 unit 来源、解释器路径与依赖模式匹配 |
| 服务启动报 216/GROUP | `supplementary_groups` 中的组在目标机不存在 |
| venv 包在旧镜像上不可用 | 基础解释器路径不存在；在目标镜像中补充对应解释器或改用其他路径重建 |

## 10. 注意事项

- **构建不等于安装**：工具不会在目标机执行安装、注册自启或回滚；这些动作由 OTA 流程负责。
- **凭据不落盘**：SSH 密码仅在内存中使用；Profile 中不要写入密码。主机指纹会记录在构建机本地。
- **依赖安装受网络影响**：构建期需要在目标机下载 wheel；安装 deb 时不需要联网。
- **仅支持 wheel**：依赖安装使用 `--no-build`，缺少 wheel 的包会直接失败。
- **版本手工维护**：`version` 需人工更新，工具不自动递增，也不校验与已发布版本的关系。
- **venv 体积较大**：venv 模式将依赖整体打入 deb，包体与安装占用明显增加；依赖较多的项目优先确认磁盘与传输条件。
- **升级不清理非包内文件**：除 venv 模式外，dpkg 不会删除旧版本或手工部署留下的多余文件；首次切换到包管理前建议清理安装目录。
- **镜像一致性**：venv 模式依赖基础解释器路径在所有 OTA 目标上一致；镜像更新后需重新确认。
- **问题反馈**：无法解决时，请提供 Profile（隐去敏感信息）、构建日志、目标机 `uname -a`、`dpkg -s` 输出与相关 `journalctl` 记录。
