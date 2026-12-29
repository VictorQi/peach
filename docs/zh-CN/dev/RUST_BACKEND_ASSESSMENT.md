# 保留 Peach 的 React 界面，逐步用 Rust 替换 Python

[English](../../dev/RUST_BACKEND_ASSESSMENT.md) · **简体中文**

**建议以 Peach fork 为产品主仓，保留现有 React、播放器、托盘和安装程序。第一批让 Rust 处理本地影片的探测与九宫格，Python 继续决定处理范围、写入账本和发布结果。** 完整替换 Python 在架构上可行，现有 Peach Next 程序不能直接接管服务端口。首批交付仍需 Python。

[按页面查请求与 Python 处理函数](REACT_PYTHON_ROUTES.md) · [迁移矩阵](NATIVE_MIGRATION.md) · [代码导航](CODEBASE_MAP.md)

## 评估范围

基线为 Peach `52bc6a576` 和 Peach Next `f3c843a568e0`。从 React 的操作和取数位置出发，跟踪 URL 构造、方法、共享模块、FastAPI 注册和处理函数。用 CodeGraph 与 Codebase Memory 交叉检查调用者，按 TypeScript 和 Python 语法树核对导入、常量及分派表。动态回调和 SQL 触发器回到源码核实。这里记录的是静态调用关系，尚未联跑两个后端。

| 入口范围 | 方法与路径去重 | 如何理解 |
| --- | ---: | --- |
| React 直接请求 | 298 | 427 处调用。包括 `apiGet`、`apiSend`、`apiSendBytes`、旧 `api` 和原生 `fetch`。 |
| 再计入 React 的表单、资源和链接 | 309 | 包括普通登录表单、图片和后端提供的下载地址。 |
| 再计入共享模块 | 340 | 35 组中 4 组与 React 重合。总计 167 GET、170 POST、2 PUT、1 HEAD。 |

这 340 组里有 318 组走 `/api/`。同一路径的不同方法分别计数，查询参数、动作和响应分支保留在调用处。一个请求可能对应多个页面，一处调用也可能发往多个地址。运行时传入的任意图片地址、浏览器自行发出的请求、页面深链和外部客户端没有穷举。未出现在表里的接口仍可能有其他使用者。

## 从页面走到 Python

[请求层](../../../frontend/src/api.ts#L49)为适用的 GET 添加当前媒体库，携带同源会话，处理取消，并保留错误状态和响应体。JSON 提交与[原始文件上传](../../../frontend/src/api.ts#L73)共用错误语义。登录仍有 [HTML 表单](../../../frontend/src/react/pages/login/login-page.tsx#L57)。[应用装配](../../../src/peach/api.py#L1200)先挂专用路由，最后挂 [GET](../../../src/peach/routes_api.py#L851) 和 [POST](../../../src/peach/routes_api.py#L896) 通配入口。通配入口再查[分派表](../../../src/peach/web_router.py#L600)。替换时须保留匹配顺序、身份与本机限制、字段级错误和读版本快照。

### 已有三个目录，再加第四个

| 用户操作 | React 到 Python 的调用链 | 可观察结果 |
| --- | --- | --- |
| 设置里增加目录 | [读取配置](../../../frontend/src/react/settings/configuration.ts#L38) → `GET /api/configuration` → `read_configuration`。[选目录](../../../frontend/src/react/settings/media-settings.tsx#L75) → `POST /api/pick-folder`。 | 选择器只返回选择结果。取消不提交。保存时保留已有行的根身份和媒体库归属。 |
| 保存，或保存并扫描 | [提交按钮](../../../frontend/src/react/settings/media-settings.tsx#L418) → [save](../../../frontend/src/react/settings/media-settings.tsx#L227) → `POST /api/configuration` → [save_configuration](../../../src/peach/routes_configuration.py#L2104)。 | 提交目录列表、可用的来源行、端口和 revision。版本冲突返回 409。两种保存都会要求重载，只有“保存并扫描”写入 `configured` 首扫标记。 |
| Windows 托盘重载 | [SetupGate.poll](../../../src/peach/tray.py#L1149) → `start_first_scan` → `peach process configured` → [CLI](../../../src/peach/cli.py#L570) → [process_library](../../../src/peach/library_processing.py#L4068)。 | 以已配置来源为范围，已有根可能再次被遍历。CLI 登记处理任务并排入后继。保存成功只确认配置已写入磁盘。 |
| 空馆藏首次添加 | [LibraryImportPanel](../../../frontend/src/react/catalog-grid/library-import-panel.tsx#L99) → `POST /api/library-imports` → [add_library_folder](../../../src/peach/routes_configuration.py#L2069) → [enqueue](../../../src/peach/media_imports.py#L61) → [执行器](../../../src/peach/followups.py#L369) → [run](../../../src/peach/media_imports.py#L112)。 | 以根 ID 复用未结束任务。只投影选中的根，按运行 ID 恢复进度。这个添加控件仅在空馆藏显示。 |
| 打开扫描与采集 | [读取预算、目录与进度](../../../frontend/src/react/library-processing/library-processing.ts#L132)和[提交命令](../../../frontend/src/react/library-processing/library-processing-card.tsx#L196) → `GET/POST /api/library-processing` → [w_library_processing](../../../src/peach/web_library_processing.py#L738) 内的 `process` 回调。 | GET 由 `q_library_processing` 读取。启动类 POST 才进入处理函数。保留阶段、选中项、目录、断点和任务代次。 |

第一批必须从非空馆藏的设置入口验收。检验第四个目录出现一次、原三个目录归属不变、按配置启动扫描、最终能搜到并播放新片。若产品希望以后只扫新增根，可复用单根任务，但这将改变“保存并扫描”的范围，需要单独设计。

### 扫描、九宫格、封面与归类

1. [扫描](../../../src/peach/library_processing.py#L2791)按根维护断点并调用 `scan_location`。完整处理按阶段进入 `_prepare_processing_media → _probe_sources`。仅扫描和仅生成预览各有提前结束分支。
2. [探测](../../../src/peach/media_probe.py#L145)经 `probe_unmeasured → _record → _measure_batches` 在线程池调 `measure → probe_file`。Python 逐条写时长、显示宽高、编码、帧率、音轨和三个分类字段。**本地探测有源文件写入分支**。[prepare_local](../../../src/peach/mp4layout.py#L200)对符合条件的 MP4/M4V 原位调整四个字节，并有恢复记录。要求源文件只读时，应在进入该分支前分流，单独核实整条路径的写入。
3. [本地资料](../../../src/peach/library_processing.py#L3528)读取 NFO 和伴随海报，按字段归属处理。开启预览的可读影片经 [抽帧](../../../src/peach/library_processing.py#L3235)重试、拼图、图片校验和原子发布，再按影片 ID、路径、位置和有效状态更新 `asset.snapshot_path`。外层还负责 OCR、超时、重试和断点。
4. [外部采集](../../../src/peach/library_processing.py#L3023)按资料、封面、联网与预算分别判断。候选经 `_merge_candidates → _apply_finished_candidates → auto_apply_metadata`。[应用候选](../../../src/peach/metadata_auto_apply.py#L1798)按字段所有权写厂牌、系列与实体关联，艺人有独立分支。未满足自动应用条件的字段留待审核。[收尾](../../../src/peach/library_processing.py#L3135)按范围与设置安排官方样张、头像、厂牌等后继，主任务完成时图片可能仍在处理。

### 首页、任务弹层与名册

- **首页**从 [fetchCatalogPage](../../../frontend/src/react/catalog-grid/catalog-grid.ts#L72) 经 `GET /api/items` 到 [q_items](../../../src/peach/web_catalog.py#L659)。保留数字 ID、分页、文件与作品总数、多段和版本分组。首屏为空时，客户端另查一条未筛选的记录，区分“没有匹配项”和“馆藏为空”。详情另取 `/api/item`，不能用卡片字段直接替代。
- **进度**由[全站心跳](../../../frontend/src/running-tasks.ts#L24)读 `/api/result-updates`。任务中心另读 [任务列表与控制](../../../frontend/src/react/activity/tasks.ts#L152)。[q_result_updates](../../../src/peach/web_tasks.py#L37)将进度与业务版本分开。忙时且前台操作代次不变，后台结果版本按 30 秒间隔合并。[刷新器](../../../frontend/src/react/result-updates.tsx#L36)只使变化的查询组失效。抽帧进度不应触发整页重载。弹层开合另测网格宽度、列数和滚动位置，后端节流无法证明布局稳定。
- **艺人、厂牌、系列和事务所**从 [indexUrl](../../../frontend/src/react/index/index-data.ts#L219) 经 `/api/index → _get_index → q_index`，详情走 `/api/entity`。[事务所分支](../../../src/peach/web_entity.py#L878)从 `entity_membership` 统计人数，沿成员关系算作品数，取官方链接标识。只迁移作品与艺人关联会丢失这层关系。
- **图片**按[卡片规则](../../../frontend/src/card-art/markup.ts#L111)选实体图、厂牌标识、作品封面、代表头像或站点图标。封面保留版本、尺寸档和正面裁切。[悬停](../../../frontend/src/card-art/hover.ts#L119)可轮播 `/poster` 的格子，也可用 `/stream` 在原片分段跳播。这条路径没有要求扫描时为每部影片另存一份预览视频。

### 播放、退出与续播

[播放源选择](../../../frontend/src/player/stream.ts#L83)请求 [stream_plan](../../../src/peach/routes_media.py#L464)，按结果试播原片、直接送流或 HLS，退出时按会话取消。接替 [stream](../../../src/peach/routes_media.py#L394) 时须保留 Range、HEAD、修复头、挂载读取和转码退路。观看统计由 [telemetry](../../../frontend/src/player/telemetry.ts#L70) 写 `/api/activity`。续播另由 [syncPosition](../../../frontend/src/player/progress.ts#L55) 发 `PUT /api/player/memory`，与字幕共用 [remember_subtitles](../../../src/peach/routes_subtitles.py#L125)。客户端要核对回包的 `position.updated_at`，旧确认不能覆盖新进度。

## Rust 可以从哪里接入

在上述 318 组 API 中，按 Next 的字面量路由找到 14 种相同路径，对应前端 16 组请求。至少两组方法不符。Peach 读取 `GET /api/diagnostics`，Next 在该路径提供 POST。Peach 用 `POST /api/settings` 保存，Next 在该路径提供 GET。即使方法也相同，Peach 的 `GET /api/tasks` 需要任务历史与父子关系，Next 的同名入口返回根目录和能力摘要。路径重合无法衡量可替换比例。

| 交付顺序 | 复用与保留 | 验收和回退 |
| --- | --- | --- |
| 一、本地探测和九宫格 | 从 Next `src/local/preview.rs` 提取 `invoke`、`probe`、`extract` 和 `assemble_contact`。由 Python 按任务调用随包 Rust 进程，传入已授权文件，收回探测值、临时图和错误类别。保留 Python 调度、取消、文件发布和唯一账本写入权。 | 先走第四个目录，再跑空馆藏与手动采集。检查坏帧、取消、重启和重复触发。失败可切回原执行函数，无需迁表。 |
| 二、媒体读取与只读查询 | 先移本地字节流，再移首页、详情与名册。保留原会话、错误语义和版本发布。 | 比较同一文件的响应头、区间字节与取消结果，再比同一账本的排序、分组、图像和续播。逐路由退回 Python。 |
| 三、写入与宿主 | 按业务整体接替任务恢复、采集审核和字段所有权，再迁登录、页面装配、升级备份与托盘生命周期。 | 每类状态只有一个写入方。安装、覆盖升级、重启恢复与回退均能在无 Python 环境运行后，才移除 Python。 |

**首批的边界。** 下载后处理和升级修复也会调用 `process_library`，[空闲处理](../../../src/peach/web_idle_work.py#L142)会直接生成预览。限定首批调用来源，避免全局替换共享函数。Next 的 `local_app`、`run`、`Job::save` 和 `next_preview` 不随算法移入。保留单一托盘、服务和正式账本。若既有 Next 实例有独有资料，切换前须按文件身份对照新增目录、手工编辑、播放位置与未完成任务。

**已经测到的差异。** 三段 720 × 576、25 fps 的 H.264 合成片使用 1∶1、16∶15 和 8∶9 像素比。原 [display_dimensions](../../../src/peach/media_probe.py#L60) 得到宽度 720、768、640，Next `parse_probe` 均为 720。原九宫格取中间 94% 的九个中点，Next 取全片九等分中点。先对齐原行为，再用同批影片测耗时、CPU、内存和取消残留。FFmpeg 已是原生程序，目前没有 Rust 加速幅度的实测结论。
