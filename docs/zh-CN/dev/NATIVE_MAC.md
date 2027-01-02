# 在 macOS 验证 Peach Native 并继续迁移

[English](../../dev/NATIVE_MAC.md) · **简体中文**

在隔离环境编译、测试并操作原版 Peach，证明已迁移的业务确实由 Rust 执行。按[迁移矩阵](NATIVE_MIGRATION.md)报告验证结果和缺口。需要继续开发时，从首个未完成的依赖开始。

## 核对分支与工作树

1. 在 [VictorQi/peach](https://github.com/VictorQi/peach) 的独立开发克隆中核对远端、工作树、提交和未跟踪文件，保留已有改动。旧验证分支 `agent/codex/native-mac-test` 早于第六阶段。新验证从最新的 `origin/master` 开始，禁止在生产检出里切换分支。
2. 阅读 [AGENTS.md](../../../AGENTS.md)、[工作树](../../../.claude/skills/peach-worktree/SKILL.md)和[跨平台约定](../../../.claude/skills/peach-cross-platform/SKILL.md)。按任务使用仓库技能。若已有代码索引，核对项目、分支和覆盖范围，跨语言调用以当前源码和实测为准。
3. 在开发克隆运行 `git fetch origin`，确认主检出的提交与 `origin/master` 一致，再用未占用的任务名执行 `scripts/agent_worktree.py create`。在新工作树中运行以下检查，确认包含第六阶段合并提交且两个提交号一致。若接手已有开发提交，先核对双方差异再继续。

```sh
git merge-base --is-ancestor c4845f59158322b3bf0488cddc47564e1c97b13d HEAD
git rev-parse HEAD
git rev-parse origin/master
```

对照[替换评估](RUST_BACKEND_ASSESSMENT.md)、[页面调用](REACT_PYTHON_ROUTES.md)、[接口归属表](../../dev/NATIVE_ROUTES.tsv)和 [ADR 0198–0204](../adr/README.md)恢复任务进度。若本机缺少 Beads 记录，从矩阵、提交和回归证据恢复，不覆盖已有任务库。

## 隔离生产环境

运行任何可能加载 Peach 的命令前，只读核对现有实例、监听端口、启动方式和路径归属。禁止读写或复制生产账本、访问真实馆藏、复用凭据、接管进程或更改已安装的应用、登录项、LaunchAgent、钥匙串、网络与挂载。

- 用 `mktemp -d` 创建临时根并解析真实路径。仅在测试进程树内清除继承的 `PEACH_SHARED_DATA_ROOT`、`PEACH_MEDIA_MOUNTS`、`PEACH_SHARED_SMB_*`、代理与凭据覆盖，设置全新的 `PEACH_DATA_ROOT`。分开配置、数据库、缓存、媒体、日志、临时文件和浏览器配置。启动前核实默认目录与符号链接不会指向生产。
- 使用合成媒体、字幕、NFO、图片和临时账本。首次设置创建测试用户，外部来源用回环服务模拟。禁用共享、外发、同步、自动更新和遥测。保留正常鉴权。
- 检查脚本和应用的单实例行为、默认端口和副作用。只启动绑定 `127.0.0.1` 的隔离实例。将 `TEST_PORT` 设为已核实空闲的测试端口，只对本次启动的进程检查 `/healthz`。不能确认隔离时暂停该入口，改用受控测试宿主并说明缺口。

```sh
.venv/bin/peach serve --host 127.0.0.1 --port "$TEST_PORT" --no-ledger-sync --no-mdns
```

## 编译与测试

先核对 Mac 架构、Xcode 命令行工具、Rust、Python、uv、Node.js、FFmpeg、FFprobe 和浏览器。按[依赖政策](DEPENDENCY_POLICY.md)和锁文件在工作树独立安装，优先原生架构。按[测试说明](TESTING.md)和[运行器规则](TEST_RUNNER.md)执行。上节服务命令在构建完成后使用。

```sh
uv sync --locked --all-extras
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend run build
export PYO3_PYTHON="$PWD/.venv/bin/python"
export PYO3_BUILD_EXTENSION_MODULE=1
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked --target-dir target -p peach-media -p peach-python
./scripts/test.sh auto --gate --base origin/master
./scripts/test.sh full
```

以上适用于保留 Python 宿主的过渡阶段。随模块退出更新命令，禁止为了通过旧检查重新引入生产 Python。修复编译、链接、加载及运行问题，保留首败原因，按影响范围补验。分别记录通过、失败、跳过和未验证项。

## 证明原页面实际调用 Rust

在运行中的测试服务上核实 `native_media.executable()` 与 `native_stream.extension().__file__`。记录产物的真实路径、架构、依赖和哈希，排除其他工作树、旧包和调试构建。用脱敏请求或任务 ID 关联原页面操作、服务进程、Rust 调用、返回值与账本或文件的实际变化。

| 操作 | 必须取得的证据 |
| --- | --- |
| 扫描和生成九宫格 | `target/release/peach-media` 实际执行 `probe` 和 `sheet`，结果与合成输入相符 |
| 播放与拖动 | `target/release/lib_peach_native.dylib` 中的 Rust `Reader` 读取指定区间，返回字节正确 |
| 查询、写入和采集 | 各选一条已迁移路径，记录执行的 Rust 函数以及对应的页面、账本或文件结果 |

在独立测试进程里让已迁移路径一旦调用旧 Python 业务回退就失败，保留必要的宿主和桥接，确认相同操作仍成功。再用缺少 Rust 产物的独立副本验证检测能识别缺失或回退。单凭库加载、FFmpeg 进程或 HTTP 成功状态不能判定通过。关闭临时诊断后用同一发布构建复测。

## 操作原界面与独立应用

使用独立浏览器配置，复用 `frontend/e2e/native-media.ts` 和现有回环用例。检查 `tests/support/native_stream.py` 中的 Windows DLL、进程和路径假设，为可移植场景补 Mac 等价测试，保留 Windows 覆盖。通过 `peach.platform`、`[media.locations]` 和 `[media.mounts]` 映射合成目录。保持账本的 Windows 路径语义，禁止从 Mac 写入 `asset.path`。需要已有记录时用预制合成账本。

- [ ] 从三个测试目录开始，在原设置页新增第四个。验证保存、首扫、暂停、继续和重启恢复。检查目录身份、任务唯一性、进度、时长、宽高比、音轨、九宫格、入库、搜索和播放。平台限制导致不能完成的写入单列待验。
- [ ] 扫描时浏览、筛选和开关任务弹层。检查滚动位置、缩放和筛选保持。验证 NFO、海报、来源顺序、样张、头像、别名和手工修改保护。
- [ ] 播放有声样片，检查 GET、HEAD、206、416、拖动、全屏、字幕、续播、HLS 和取消。分别记录音轨、解码与实际听音证据。关闭后核对句柄、连接、FFmpeg 及 Rust 子进程释放。
- [ ] 单独检查 `scripts/build_macos_standalone.py`、`scripts/peach_macos.spec` 和 `scripts/smoke_macos.py`。验证临时应用包含必要许可和 Rust 产物，且实际从包内调用。修复漏打包和误加载。禁止安装或激活生产副本。
- [ ] 仅清理本次创建的进程和临时资源，复核原有实例及端口。报告提交号、命令、脱敏证据、Rust 实际执行范围、剩余 Python 职责、回退和缺口。原始日志与截图留在本机。

## 继续替换 Python 后端

第五、六阶段的原页面和命令入口已在主线通过验证。先在隔离环境复核[第六阶段的入口](TESTING.md#第六阶段回归测试)，单列 Mac 上仍未验证的部分。ASGI、事务、定时器和桌面进程仍由 Python 管理。

1. `retire` 逐项核查生产调用方、PyO3 桥接、回退、打包依赖和子进程。在无 Python 环境验证启动、播放、任务恢复和退出。开发工具可独立保留。
2. `setup` 验证签名安装、覆盖升级、数据保留、卸载和回退。Windows 托盘与安装包在 Windows 上单独验收。
3. `accept` 在另行授权后进行生产验收与发行。

保持原 React、TypeScript、BoardUI、播放器、配置、SQLite 结构、媒体身份和权限边界。每项状态只允许一个写入方。可复用已有 Rust 能力，禁止引入 Vue、`next_*` 表、第二套业务模型或第二个常驻服务。

每批只做一条完整用户路径。先用 Given/When/Then 刻画旧行为，按 Red → Green → Refactor 实施。用两份隔离数据对比相同输入下的 HTTP、JSON、数据库、文件、任务状态和资源释放。覆盖权限、重复、并发、取消、重启与人工修改保护。使用显式状态、有界并发和背压，按风险补属性测试、模糊测试和原生检查。不得删断言、放宽标准或隐藏失败。

## 提交后继续

记录验证提交、命令、结果、剩余 Python 职责和回退步骤。日志和截图留在本机，只按实测结果更新矩阵。

已获授权的改动按[工作树流程](../../../.claude/skills/peach-worktree/SKILL.md)逐文件核对，提交后运行预检和 Gate，再推送任务分支。核对 PR 与验收结果，通过 `ready` 后从主检出执行 `integrate`。核实远端合并提交后，按分支预演 `prune`，再加 `--apply` 回收已完成的工作树。仅委托验证时交付报告即可。真实数据写入、生产切换、正式签名与发行另行授权。
