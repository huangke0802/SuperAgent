# super-agent-python 应用平台

“搭起控制面”的 Python 项目初始化与插件化 CLI Runtime。第 05 节实现浏览器 → Python → MySQL 的最小真实链路：FastAPI 存活/就绪接口、SQLAlchemy 与 Alembic 迁移、工作台页面外壳和单机 Docker Compose 部署。第 06 节在进程内加入运行管理器、Mock/Claude CLI 适配与 Local/Docker 执行插件。第 07 节在工作台接入对话：会话与消息存入 MySQL，每次发送创建一个 Chat Run 并交给 Runtime 执行，回复经 SSE 逐段显示，可停止，刷新后从数据库读取历史。第 08 节加入任务队列、Worker 与 Watchdog：任务排队、领取、执行、停止、审阅与交付文件都落在 MySQL；页面用轮询读取最新状态，不新增任务 SSE。第 09 节加入 Automation：保存一次性或五段 Cron 时间规则，到点在同一事务中创建普通 Task，继续由第 08 节执行；页面提供预览、启停、触发历史与中断核查。仓库不实现账号、自建 Agent Loop 或模型 API 适配器；Mock 输出只是测试数据，不展示伪造的真实成果或用量。

## 技术栈与目录

| 部分 | 选择 |
| --- | --- |
| 后端 | Python 3.12、FastAPI、Uvicorn |
| 配置 | 根目录 `.env` 与环境变量（环境变量优先） |
| 数据库 | MySQL 8.0、SQLAlchemy 2、PyMySQL、Alembic |
| 前端 | React 18、TypeScript、Vite、浏览器 `fetch` |
| 部署 | Docker、Docker Compose、Nginx |
| Runtime | 进程内运行管理器、JSONL CLI 协议、Local/Docker 插件 |
| 测试 | pytest、TypeScript 检查与前端构建 |

```text
.
├── backend/
│   ├── app/                    # main.py、api/、core/、db/、runtime/、chat/、tasks/、automation/
│   │   ├── runtime/            # 契约、管理器、适配器、环境插件、Mock CLI、演示
│   │   ├── chat/               # 对话服务、SSE 队列、存储、用量、运维工具
│   │   ├── tasks/              # 队列存储、Worker、Watchdog、模板、文件、审阅
│   │   └── automation/         # 时间规则、扫描器、触发事务、历史与中断核查
│   ├── task-templates/         # 只读样例模板（代码资料 / 内容资料）
│   │   ├── membership-code/
│   │   └── membership-content/
│   ├── migrations/             # Alembic 迁移
│   ├── tests/                  # 接口、协议、Runtime 与对话测试
│   ├── alembic.ini
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── Dockerfile
│   └── runtime.Dockerfile      # 轻量 Mock Runtime 镜像
├── frontend/
│   ├── src/                    # 页面、组件、API 请求（含 SSE 解析）与样式
│   │   └── components/         # ChatWorkspace、TasksView、DeliverablesView、AutomationsView、ServiceStatus
│   ├── tests/                  # SSE 解析、任务/自动化请求层与错误处理的 Node 内置测试
│   ├── public/                 # 课程 Demo 的标识资源
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── vite.config.ts
│   ├── nginx.conf
│   └── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

前端视觉样式与标识复用课程资料 `03-功能需求与页面设计/demo-assets/`。后端与 Alembic 从源码文件位置定位项目根目录的 `.env`，因此配置文件发现不依赖当前工作目录。

## 准备

1. 准备 Python 3.12（由 `uv` 自动安装）、`uv`、Node.js 22、npm，以及 Docker + Docker Compose。
2. 在项目根目录创建本地配置：

   ```bash
   cp .env.example .env
   ```

   `.env` 已加入 `.gitignore`。示例值仅用于本地开发，不要提交真实凭据。容器环境变量会覆盖 `.env` 中同名的值。

3. Compose 把 MySQL 容器的 `3306` 映射到宿主机 `127.0.0.1:3307`，与 `.env` 的 `DB_HOST=127.0.0.1`、`DB_PORT=3307` 对应。若 `3307` 已被占用，同时修改 `docker-compose.yml` 的主机端口和 `.env` 的 `DB_PORT`，不要停止占用端口的其他服务。

## 本地开发

以下命令在项目根目录执行。

```bash
# 1) 启动 MySQL 并等待健康（healthcheck 通过后再继续）
docker compose up -d mysql
docker compose ps

# 2) 安装后端依赖，执行迁移
uv sync --frozen --project backend
uv run --project backend alembic -c backend/alembic.ini upgrade head

# 3) 启动后端（另一个终端）
cd backend && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4) 安装前端依赖并启动 Vite（另一个终端，回到项目根目录）
cd frontend && npm ci && npm run dev
```

浏览器打开 `http://127.0.0.1:5173`。Vite 将 `/api` 原路径代理到本机 `8000` 端口；如需修改后端地址，设置 `VITE_API_PROXY_TARGET`，默认值是 `http://127.0.0.1:8000`。

监听地址由 `frontend/vite.config.ts` 的 `server.host` 决定，`npm run dev` 不再传入 `--host`。当前是 `0.0.0.0`，所以从其他机器访问时用这台机器的地址（例如 `http://<本机 IP>:5173`），`localhost` 指的是浏览器所在的机器。开发服务器没有登录保护，不要暴露到不可信网络；只想本机访问时把 `server.host` 改回 `127.0.0.1`。

验证接口：

```bash
curl -i http://127.0.0.1:8000/api/v1/health/live
curl -i http://127.0.0.1:8000/api/v1/health/ready
```

存活接口只检查进程；就绪接口检查数据库能否连接并执行 `SELECT 1`，连接、读取和写入超时均为 3 秒。数据库不可用时后端仍能启动：存活返回 `200`，就绪返回 `503` 且 `code` 为 `DEPENDENCY_UNAVAILABLE`。页面首次打开检查一次就绪状态；失败后点击“重试”重新请求，不自动轮询。

## 测试

```bash
cd backend && uv run pytest -q
cd frontend && npm ci && npm run build && npm test
```

`npm run build` 先执行 `tsc --noEmit` 再打包，类型检查包含在内；`npm test` 使用 Node 内置测试运行器，覆盖 SSE 分片解析与请求层。

后端测试覆盖存活/就绪两种数据库状态、统一错误结构（404、422、500）、请求标识与响应头一致、日志字段，以及数据库不可用时应用仍可响应。这部分测试使用内存中的桩会话，不连接业务数据库。Alembic 迁移针对空数据库执行，`system_metadata.key` 唯一；再次执行 `upgrade head` 应无新增迁移。

对话测试需要真实的 MySQL（行锁、JSON、MEDIUMTEXT 和迁移都无法用 SQLite 代替）。它们在同一台服务器上使用独立的 `superagent_chat_test` 库：每次运行先清空所有表并从零迁移，结束后再次清空，库本身保留。代码拒绝在任何不以 `_test` 结尾的库上运行，不会读写 `superagent`。服务器不可达时这些测试显示为跳过而不是通过；如需用其他库，设置 `CHAT_TEST_DATABASE_URL`。

对话测试覆盖：迁移与关系、404/422/409、`accepted` 先入队再启动、多段输出与最终结果不重复、Local 续聊与各类拒绝、同一会话并发只创建一组消息、断线后后台继续保存且只有一个 Runtime 读取者、输出与队列上限、UTF-8 截断边界、慢读客户端、启动/执行失败、超时、句柄返回前的取消、清理未确认、最终保存失败与最多 3 次重试、重启后的恢复与解除阻止，以及用量的累计、增量与未知值。还覆盖：先写入后提交（写不进去就不启动 CLI）、运行 ID 在运行期间即可查到、重启后交给过 Runtime 的运行保持阻止、`running` 状态未能保存时重启仍保持阻止，以及没有资源引用时拒绝解除且退出码非零。

## Docker Compose 部署

启动顺序不能替代数据库就绪与迁移检查，请按下面顺序执行：

```bash
# 1) 在项目根目录，使用 .env 中的数据库名、用户名、密码和根密码
docker compose build
docker compose up -d mysql
docker compose ps                # 等 mysql 状态为 healthy

# 2) 用容器内的同一组 DB_* 配置执行一次迁移
docker compose run --rm backend alembic upgrade head

# 3) 启动业务容器
docker compose up -d backend frontend

# 4) 打开前端，确认请求经过同源 /api 代理
curl -i http://127.0.0.1:8080/api/v1/health/ready
```

Nginx 把 `/api/` 原路径代理到 `backend:8000`，其余请求返回前端静态文件；浏览器不直接连接 MySQL。MySQL 默认不向公网发布端口，数据保存在 Compose 命名卷 `mysql_data`。

查看日志：

```bash
docker compose logs -f backend
docker compose logs -f frontend
docker compose logs -f mysql
```

## 停止与清理

```bash
docker compose stop             # 停止容器，保留数据卷
docker compose down             # 移除容器和网络，保留数据卷
docker compose down -v          # 连同数据卷一起删除，仅在确认可丢弃数据时使用
```

删除数据卷不是普通重启步骤。排查就绪失败时，可停止数据库容器后再启动：`docker compose stop mysql` → 检查页面显示不可用 → `docker compose start mysql` → 在页面点击“重试”。

## 插件化 Runtime（第 06 节）

第 06 节只交付“一次运行”的管理能力：控制面提交目标、获得运行句柄、顺序读取事件、请求取消、等待最终结果。Agent 的模型调用和工具循环由外部 CLI 提供，本仓库不自建 Agent Loop，也不调用模型 API。

```text
app/runtime/
├── contracts.py          # 运行请求、句柄事件、结果、能力声明
├── manager.py            # 运行管理器：校验、状态竞争、取消、超时、缓冲、回收
├── registry.py           # 服务端显式注册表与默认构建
├── adapters/             # mock、claude：CLI 启动描述与输出解析
├── environments/         # local、docker：启动/读取/停止/清理进程或容器
├── mock_cli.py           # 测试替身，不访问外网
├── demo.py               # 无需前端的最小演示
└── fixtures/             # Claude 协议夹具来源说明放在 tests/fixtures/
```

### 调用契约

- `submit()` 先校验请求、适配器和环境插件，再创建句柄并立即返回；同步校验失败不创建运行。
- 句柄提供 `run_id`、`events()`、`cancel()`、`wait()`、`release()` 和 `retry_cleanup()`。事件只有一个消费者；断开不自动取消；`wait()` 可重复等待同一份结果；终态且清理已确认后 `release()` 或默认 10 分钟后回收。
- 状态为 `created → starting → running → stopping →` 终态；自然结束、取消、超时按首次原子登记的原因定终态，清理无法确认时报告 `failed / cleanup_unconfirmed` 并保留资源标识。未确认清理的句柄不能按普通终态释放；`retry_cleanup()` 只重试停止/清理，不重新执行 CLI，运行层关闭时也会再次尝试并报告仍未确认的资源。
- 事件类型为 `started`、`output`、`usage`、`error`、`finished`，`finished` 恰好一次，序号按实际对外发送从 1 连续编号。未知 CLI 事件跳过，终态和错误事件不会因慢消费者被丢弃。
- 默认事件缓冲 1 MiB、单条展示输出 64 KiB、单条协议记录 4 MiB。达到展示上限后保留已展示内容、丢弃后续展示内容，发送一次截断提示并继续排空管道；协议上限按单条记录而非整个读取块判断。CLI 没有提供的数据保持 `null`，不推断为 0，也不虚构费用。
- 最终状态记录 `exit_code`；无法取得时写入 `exit_info` 说明原因，如 `no_process_created`、`exit_code_not_available_after_stop` 或 `cleanup_unconfirmed`。
- 工作区必须在 `RUNTIME_WORKSPACE_ROOT` 内，越界路径和不符合规则的符号链接会被拒绝。运行 ID 只用于关联日志、事件和结果，不作为身份或凭据；日志保留调用方提供的 `request_id`。

### 本地演示

默认配置是 Mock CLI + `local`，不提供隔离。演示使用隔离工作区 `.runtime-workspaces/demo`，目标为“分析会员提醒规则”，超时 120 秒：

```bash
cd backend && uv run python -m app.runtime.demo
```

输出按段打印 `SELF_CHECK`、`REQUEST`、`EVENT`、`RESULT`、`LAUNCH_DESCRIPTION`、`RAW_CLI_RECORDS`、`EVENT_SEQUENCE` 和 `SHUTDOWN`，用于核对请求、启动描述、原始 Mock 记录和归一化事件的对应关系。环境变量中的敏感值不会打印。

### Docker 插件

Mock 镜像使用镜像内 Python 与随镜像提供的测试程序，工作区挂载为 `/workspace`，容器以非 root 用户运行，默认 `--network=none`，不挂 Docker Socket、不使用特权或宿主网络。每次运行创建临时容器，并按容器 ID 停止、删除，不按名称批量清理。`docker inspect` 失败不会被当作“已停止”：只有明确拿到停止状态、明确不存在（`No such container`/`No such object`）或 `rm -f` 成功且客户端进程已退出时才确认清理；权限错误和网络错误返回未确认。

```bash
# 在项目根目录，先准备轻量 Mock 镜像；镜像不存在时自检失败，不会回退到 local
docker build -f backend/runtime.Dockerfile -t superagent-runtime-mock:local backend

# 再运行同一个演示，只切换执行环境
cd backend && RUNTIME_ENVIRONMENT=docker uv run python -m app.runtime.demo
```

Docker 插件不支持跨容器会话恢复；带 `session_ref` 的请求会在创建句柄前明确失败。Docker Engine 可连接不等于已完成企业隔离验收。

### Claude Code 适配

实施时核对了本机 `claude 2.1.69 (Claude Code)` 的 `--version` 与 `--help`，其中非交互/结构化输出选项包括 `-p`、`--output-format=stream-json`、`--verbose`、`--include-partial-messages`、`--input-format`、`--resume`、`--model`、`--allowedTools` 与 `--permission-mode`。字段映射参考 Anthropic 官方文档页面 `https://docs.anthropic.com/en/docs/claude-code/headless`。2026-11-25 再次尝试用 `web_fetch` 与 `curl` 获取该页的逐字官方样例，均因连接 `docs.anthropic.com:443` 超时失败，因此没有取得可保存的官方事件文件。测试夹具位于 `backend/tests/fixtures/claude_stream.jsonl`，来源和版本说明见同目录 `SOURCES.txt`；它是根据文档字段合成的脱敏协议夹具，不是真实模型输出或逐字官方样例。Claude 协议与目标版本的真实兼容性未验证。

启用前需要显式配置、账号授权与费用范围，例如：

```bash
RUNTIME_ADAPTER=claude RUNTIME_ALLOW_ENV_KEYS=ANTHROPIC_API_KEY \
RUNTIME_ALLOWED_MODEL_IDS=claude-sonnet-4-6 \
uv run python -m app.runtime.demo
```

未安装程序、未登录、协议不兼容或权限失败时，启动前报错且不回退到 Mock；配置不会启用 `--dangerously-skip-permissions`。本轮未执行真实模型调用，因此“真实 Claude Agent 已验证”不成立；只有 Mock 与协议夹具通过。

### Runtime 测试

```bash
cd backend && uv run pytest -q

# 已构建 Mock 镜像且 Docker Engine 可用时，额外运行容器契约测试
cd backend && RUN_DOCKER_INTEGRATION=1 uv run pytest tests/test_runtime_docker.py -q
```

自动化测试覆盖分片解析、慢消费者与有界缓冲（先到输出保留、后到输出丢弃）、stdout/stderr 顺序、启动失败、非零退出、退出码与缺失原因、重复等待与单消费者、Local 会话存在与缺失、取消/超时/竞争/清理未确认/重试清理、配置与路径校验、Docker 清理确认三态，以及 Claude 协议映射、错误结果、未知事件、缺失字段、单条记录上限和用量去重。

## 对话（第 07 节）

工作台可以新建或选择对话、发送消息、逐段看到回复、停止执行，刷新后从数据库读取历史。回复来自第 06 节的 Runtime，默认用 Mock CLI 和 Local 环境；Mock 的输出与用量都是测试数据，页面会标注“测试数据”。

本课按单实例运行，使用服务端配置的固定身份（`CHAT_IDENTITY_ID`）和固定 Agent（`CHAT_AGENT_ID`），只适用于受信任的教学环境。身份、Agent、CLI、模型、环境和工作区都由服务端决定，浏览器不能指定程序、路径、环境变量或凭据。

### 启动与迁移

- 本机：按“本地开发”执行即可。`alembic upgrade head` 依次执行 `0001`（系统元数据）、`0002`（`chat_sessions`、`chat_runs`、`chat_messages`、`chat_usage`）、`0003`（`chat_runs.submitted_at`，可空，已有行为 `NULL`）、`0004`（`tasks`、`task_runs`、`task_events`、`task_usage`、`task_artifacts`）和 `0005`（`automations`、`automations_runs`）。迁移与应用启动分离，启动后端不会自动建表。
- Compose：按“Docker Compose 部署”执行。Compose 只把数据库、日志以及下面列出的 Runtime 和 Chat 变量传给后端容器，不会把整个 `.env` 交给容器（其中有宿主机端口和 root 密码）。会话工作区放在命名卷 `runtime_workspaces`，后端容器重建后已有对话仍可续聊；`docker compose down -v` 会连同它一起删除。

### 接口

普通响应沿用统一结构，只有发送接口在校验通过后返回 `text/event-stream`。

| 方法与路径 | 成功时的 `data` |
| --- | --- |
| `POST /api/v1/chat/sessions` | `session_id`、`title`、`status`、`created_at` |
| `GET /api/v1/chat/sessions` | `sessions` 数组：`session_id`、`title`、`status`、`updated_at`、`error` |
| `GET /api/v1/chat/sessions/{session_id}/messages` | `session_id`、`status`、`error`、`messages` |
| `POST /api/v1/chat/sessions/{session_id}/messages` | 事件流，见下一节 |
| `POST /api/v1/chat/sessions/{session_id}/stop` | `session_id`、`run_id`、`accepted`、`status` |

- 会话状态为 `idle`、`running`、`save_failed`、`blocked`。本轮 Chat Run 处于 `pending` 时，会话同样显示为 `running`。
- 无会话返回 `404`；空白或超过长度上限的消息返回 `422`；同一会话正在运行或已被阻止返回 `409`，错误码分别是 `SESSION_RUNNING`、`SESSION_BLOCKED`、`SESSION_SAVE_FAILED`。
- 没有运行可停止时返回 `run_id=null`、`accepted=false`。停止被受理不表示 CLI 已退出，以事件流的 `finished` 或历史为准。
- 新建会话的标题是默认值“新对话”，发送第一条消息后更新为消息开头。页面重新打开时进入最近使用过的对话。

### 事件流

发送接口用 `fetch` POST 读取，每条事件包含 `type`、`session_id`、`run_id`、`sequence`、`data`，事件名与 `type` 一致，`run_id` 是 Chat Run ID。

| 事件 | 含义 |
| --- | --- |
| `accepted` | 消息已保存，本轮已登记；不代表 CLI 已启动 |
| `started` | CLI 已启动。启动失败不会发送它 |
| `output` | `text`、`truncated`：追加文本，或提示已截断 |
| `usage` | 可选。缺失的值为 `null`，页面不会把未知用量显示成 0 |
| `error` | `code`、`message`：脱敏后的错误，已收到的回复保留 |
| `finished` | `status`、`saved`、`truncated`。保存失败时仍会发送，且 `saved=false` |

连接空闲时每 `CHAT_HEARTBEAT_SECONDS` 秒发送一条注释帧（`: keep-alive`）。

断开连接、切换会话或关闭页面只取消展示订阅，不取消后台运行；只有后台任务读取 Runtime 事件。重新打开页面只查询已保存的消息和状态，不会接回原来的事件流，也不自动重发。

### 配置与上限

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `CHAT_IDENTITY_ID` | `local-dev` | 服务端固定的身份标识 |
| `CHAT_AGENT_ID` | `superagent-default` | 服务端固定的 Agent 引用 |
| `CHAT_MAX_MESSAGE_BYTES` | `32768` | 单条消息上限 |
| `CHAT_MAX_REPLY_BYTES` | `1048576` | 回复保存与展示的上限（1 MiB），在 UTF-8 字符边界截断 |
| `CHAT_SSE_QUEUE_EVENTS` | `256` | 每条事件流的展示队列最多排队的事件数 |
| `CHAT_SSE_QUEUE_BYTES` | `1048576` | 展示队列最多排队的字节数 |
| `CHAT_SAVE_MAX_ATTEMPTS` | `3` | 最终保存失败时的最多写入次数 |
| `CHAT_HEARTBEAT_SECONDS` | `15` | 事件流空闲心跳间隔 |

展示队列有明确上限。客户端读取太慢导致队列放不下时，这条事件流会被断开，后台继续读取 CLI 直到拿到结束、会话引用和用量，并照常保存；页面提示连接异常，刷新后可看到最终结果。一轮的执行时间上限是 `RUNTIME_TIMEOUT_SECONDS`。

### 故障处理

| 情况 | 处理 |
| --- | --- |
| 提交前写入失败 | 不把这一轮交给 Runtime。重试写入（最多 `CHAT_SAVE_MAX_ATTEMPTS` 次）后仍失败，则记为失败并保留用户消息 |
| 启动或执行失败 | 更新原 Run 和回复，保留用户消息与已收到的文本，发送 `error` 和 `finished` |
| 最终保存失败 | 发送 `error.code=save_failed` 和 `finished.saved=false`；在内存中记下失败标记并阻止该会话继续发送，只重试写数据库，不重跑 CLI |
| Runtime 返回 `cleanup_unconfirmed` | 会话置为 `blocked`，不能继续发送 |
| 服务重启 | 遗留的 `pending` / `running` 记为 `failed / service_interrupted`，保留已存内容，不重跑，也不恢复未保存的回复。交给过 Runtime 的，会话置为 `blocked`；从未交给它的，会话回到 `idle` |

每一轮都**先写入、后提交**：Runtime 收到这一轮之前，`chat_runs.submitted_at` 必须已经写入数据库。这样即使 CLI 已启动而 `running` 状态没能保存（写入失败，或写入前服务就退出了），重启后也能从数据库看出“这一轮可能有 CLI 在运行”，从而保持阻止，而不是把它当成从未启动。Runtime 的运行 ID 在句柄返回时立即写入 Chat Run；`started` 到达后才改为 `running`。最终保存时，缺少运行 ID 或资源标识的失败结果不会抹掉此前已记录的值。

内存中的保存失败标记在重启后丢失，只适用于本课的单实例部署。

### 续聊规则

每个会话使用服务端生成的工作区。首次发送会启动新的 CLI 会话；之后每一轮把实际的会话引用交给 Runtime 恢复。Runtime 返回句柄后立即把它的运行 ID 写入 Chat Run；CLI 返回会话引用后再保存。

| 情况 | 结果 |
| --- | --- |
| CLI 已启动但没有可恢复的引用 | `409 RESUME_REFERENCE_MISSING`，保留历史，不悄悄新开 CLI 会话 |
| 恢复失败、CLI 类型或执行环境改变 | 明确的错误，保留历史；环境标识由适配器、执行环境和工作区根目录组成 |
| 当前环境不支持恢复（例如 06 的 Docker 临时容器） | `409 RESUME_UNSUPPORTED`，不回退到 Local |

手动新建对话不继承旧上下文。页面能显示历史，不代表 CLI 读过这些消息。

### 被阻止的会话

无法确认旧进程或容器已退出时，会话保持 `blocked`。不要只改数据库状态来绕过检查，使用运维工具先核对资源，再解除：

```bash
# 本机（在 backend 目录）
uv run python -m app.chat.maintenance list
uv run python -m app.chat.maintenance check <session_id>
uv run python -m app.chat.maintenance unblock <session_id>

# Compose
docker compose exec backend python -m app.chat.maintenance list
```

`check` 显示该会话最后一次运行对应的资源是否已不存在；`unblock` 只在资源确认已结束后才解除，被拒绝时退出码为 `1`。解除后历史保留；如果 CLI 上下文已经丢失，请新建对话。

没有记录资源引用时，工具无法证明旧 CLI 已退出，因此报告 `unknown` 并拒绝解除，这个对话会一直保持阻止（历史仍可查看），需要新建对话。不要用改数据库的方式绕过。

### 本机 Mock、Compose Mock 与真实 CLI

- **本机 Mock**：默认配置。CLI 是本机 Python 进程，继承当前用户权限，不做隔离；工作区在仓库根目录的 `.runtime-workspaces`。
- **Compose Mock**：`RUNTIME_ADAPTER=mock`、`RUNTIME_ENVIRONMENT=local` 的“Local”指后端容器内部，不是宿主机，不能借此调用宿主机上的程序。工作区固定在容器的 `/app/.runtime-workspaces`（命名卷）。在 Docker 插件环境下运行对话需要先按第 06 节准备 Mock 镜像，本课没有新增 Docker Socket 挂载，也没有放开网络。
- **真实 CLI**：需要显式配置、账号授权和费用范围，条件见“Claude Code 适配”。后端镜像里没有安装 Claude Code，Compose 下不能直接使用；本机安装了也不等于已授权。

### 代理与事件流

- Vite 开发服务器把 `/api` 原路径代理到本机 `8000` 端口，事件流逐段到达。
- Nginx 对 `/api/` 关闭了响应缓冲（`proxy_buffering off`、`proxy_cache off`），读取超时为 300 秒，长于一整轮 CLI 运行加上停止等待和最终保存的时间。之前的 10 秒超时会在空闲 10 秒后切断事件流。

### 验证记录（2026-11-26）

自动化测试：后端 `73 passed, 4 skipped`（跳过的是需要 Docker Engine 与 Mock 镜像的容器契约测试）；前端 `npm run build` 通过，`npm test` 23 项通过。新增的回归测试做过变异检查：把对应修复逐个还原后，测试都会失败。

真实服务与真实 MySQL（独立库，未使用 `superagent`）：

- 迁移 `0003`：空库升到 `0003`（`submitted_at` 存在）、降到 `0002`（列被移除）、再升到 `0003`。
- 运行期间的数据库：CLI 仍在运行、尚未保存时，`chat_runs` 已有 `submitted_at`、`runtime_run_id` 和 `resource_ref`。

- 本机 `uvicorn` + `curl`：新建、发送（事件逐条到达）、同一对话第二轮（两轮使用同一个 CLI 会话引用，4 条消息、2 条用量记录）、`404`、`422`、无运行时停止、运行中再次发送返回 `409`、不同会话并行、停止后状态为 `cancelled` 并保留已收文本、客户端断开后后台继续运行并保存结果。
- 浏览器（无头 Chromium）经 Vite：首次打开、发送、停止、生成中刷新后显示“后台生成”横幅并从横幅停止、切换会话查看失败记录、注入的 HTML 与脚本按纯文本渲染。
- Compose（独立项目名、独立数据卷）：空库迁移、经 Nginx 逐段转发、两轮续聊、后端容器重建后续聊、失败过的对话再次发送返回 `409`、事件流空闲 17 秒后心跳帧仍能穿过 Nginx 且停止生效。

未执行：

- 真实 Claude Code：本机存在 `claude` 程序，但没有账号授权与费用确认，本轮没有发起真实调用。
- Docker 插件环境下的对话：需要先构建 Mock 镜像，未验证。
- 保存失败、`blocked` 与服务重启恢复：只在自动化测试中用受控故障验证过，没有在真实服务上复现；`unblock` 只验证了 `list` 在无阻止会话时的输出。
- 真实服务崩溃后的恢复：杀掉后端、重启、确认会话被阻止、旧 CLI 仍在运行时拒绝解除、CLI 退出后解除，这一整条链路只有自动化测试覆盖，尚未在真实服务上验证。
- 慢客户端导致展示队列断开：只在自动化测试中验证。
- Compose 下的浏览器操作：只验证了静态资源加载和接口经 Nginx 的转发，没有在浏览器里走完整流程。

开发库 `superagent` 当时处于 `0002`，聊天表为空。本机联调前需先执行 `alembic upgrade head` 应用 `0003`（新增一个可空列）、`0004`（任务相关五张表）和 `0005`（自动化相关两张表）。

### 已知限制

- 不支持多实例、持久任务恢复、跨环境续聊、实时流重订阅和事件重放。
- 没有请求幂等键：连接在收到 `accepted` 之前断开时，页面先查询历史再由用户决定是否重发，重复发送不会自动去重。
- 回复按纯文本渲染，不解析 Markdown。
- 没有记录资源引用的被阻止会话无法用运维工具解除，只能新建对话。
- 进程核对按记录的 PID 判断。PID 被其他进程复用时会显示为“仍在运行”并拒绝解除（偏安全），需要人工确认。

## 任务调度与 Watchdog（第 08 节）

任务页和工作成果页已接入真实数据：创建任务后由 Worker 领取并交给第 06 节的 Runtime 执行，结果、运行事件、用量、交付文件和审阅结论都存入 MySQL。页面只发起请求并展示服务端事实，用 **3 秒轮询**读取最新状态；任务不新增 SSE 通道。对话仍用第 07 节的 SSE。

本课按**单实例、单进程**运行：`TASK_MAX_CONCURRENCY` 个 Worker，每个 Worker 一次只执行一个任务，不启动多个副本或多个 Worker 进程。默认配置下 CLI 是 Mock、环境是 Local，所有输出与交付文件均为**测试数据**。

### 数据模型与迁移

`0004` 建立五张表：`tasks`（排队、停止请求、审阅结论）、`task_runs`（每项任务唯一一条运行记录）、`task_events`（`task_run_id + sequence` 唯一；Worker 输出与 Watchdog 提醒共用序号）、`task_usage`（未知用量为 `null`，累计与增量分开展示）、`task_artifacts`（实际登记的文件）。时间与第 07 节一致：MySQL `DATETIME(6)`，应用层存 UTC 无时区时间。

任务状态是 `queued | running | succeeded | failed | cancelled | interrupted`。**`running` 只表示已领取**：CLI 是否真正启动，要看运行记录的 `started` 字段或 `started` 事件。`stopping` 是 Run 状态；员工停止时 Task 仍为 `running`，只是 `stop_requested=true`，直到退出被确认才进入终态。每项任务最多执行一次，没有重试按钮，也不会自动重跑。

### 接口

普通响应沿用 `code`、`message`、`data`、`request_id` 的统一结构。

| 方法与路径 | 成功时的 `data` |
| --- | --- |
| `POST /api/v1/tasks` | `task_id`、`status`、`created_at`、`acceptance_missing` |
| `GET /api/v1/tasks` | `tasks`：`task_id`、`title`、`status`、`stop_requested`、`created_at`、`updated_at` |
| `GET /api/v1/tasks/{task_id}` | 任务字段、`run`（未领取时为 `null`） |
| `GET /api/v1/tasks/{task_id}/events?cursor=&limit=` | `events`、`next_cursor`、`last_cursor` |
| `POST /api/v1/tasks/{task_id}/cancel` | `task_id`、`accepted`、`status`、`stop_requested` |
| `GET /api/v1/input-templates` | `templates`：`id`、`name`、`description` |
| `GET /api/v1/tasks/{task_id}/artifacts` | `artifacts`：`artifact_id`、`run_id`、`name`、`type`、`size`、`created_at`、`download_url` |
| `GET /api/v1/tasks/{task_id}/artifacts/{artifact_id}/content` | 文件下载（始终 `attachment`，`nosniff`，`sandbox`） |
| `GET /api/v1/tasks/{task_id}/artifacts/{artifact_id}/preview` | `text`、`truncated`、`reason`；HTML 只作为文本返回 |
| `POST /api/v1/tasks/{task_id}/review` | `review_status`、`reviewer`、`reviewed_at`、`review_comment` |

创建请求只接收 `title`（可空，由后端生成）、`goal`、`acceptance_criteria`（可空）、`source_session_id`、`input_template_id`、`parent_task_id`。程序、工作目录、环境变量、凭据等字段一律忽略，不会传给 CLI。审阅只接收 `status`（`accepted` / `changes_requested`）和可选 `comment`。

- 任务不存在或不属于当前身份一律 `404 TASK_NOT_FOUND`；来源会话、模板、父任务不存在分别是 `404 SESSION_NOT_FOUND`、`INPUT_TEMPLATE_NOT_FOUND`、`TASK_NOT_FOUND`。
- 父任务尚未结束且清理未确认返回 `409 PARENT_TASK_UNFINISHED`；运行未结束或清理未确认时审阅返回 `409 REVIEW_NOT_ALLOWED`。
- 参数格式错误、事件游标非法或属于别的任务、分页大小超出 1..100 都是 `422`。游标绑定任务，页面用 `last_cursor` 在下一轮轮询时续读。
- `succeeded` 在页面显示“执行完成，待查看结果”。审阅状态初始为 `pending`，重复提交同一结论不产生新变更；要求修改时用 `parent_task_id` 新建返工任务。审阅永不改变运行结果。

### 领取与并发

Worker 对 `queued` 行做条件更新（`WHERE status='queued'`），更新 1 行才创建该任务唯一的 `task_runs` 行；更新 0 行说明取消或别的 Worker 先得手，什么也不做。取消与领取因此不能都成功：取消先到就没有 Run、不会启动 CLI；领取先到就登记停止请求，由该 Worker 停止。运行名额也由 Worker 数量限制：只有确认前一项的最终状态已保存，Worker 才释放名额并领取下一项。

创建后唤醒调度器，唤醒丢失也没有关系：还有定期扫描。工作区由服务端生成，路径为 `<工作区根目录>/tasks/<task_id>`，页面不能指定。

### 停止、超时与 Watchdog

- 排队中取消：立即变为 `cancelled`，不创建 Run、不调用 Runtime。
- 句柄尚未返回时取消：先登记原因并记下“待取消”；句柄一出现就立即取消；提交前再次核对停止请求，已停止的任务不会启动 CLI。
- 执行中取消：Task 仍 `running` 且 `stop_requested=true`，Run 为 `stopping`；Runtime 确认退出后才是 `cancelled`。重复调用安全，终态后返回 `accepted=false`。
- 停止原因**先登记者有效**：Watchdog 的超时先到就是 `failed / timed_out`，后来到达的员工取消不改结果；先由员工取消则最终是 `cancelled`。
- 自然结束与取消竞态：Runtime 已记录正常结束时按结果保存，之后到达的取消不改结果。
- 清理未确认（停止或退出后仍无法证明资源已结束）记 `interrupted / cleanup_unconfirmed`，保留资源标识和原因，不声称已安全取消。
- 总时限来自 `RUNTIME_TIMEOUT_SECONDS`，Runtime 的超时和 Watchdog 用同一个数值；`failed / timed_out` 是唯一结果。
- 受控启动期限内拿不到运行句柄记 `interrupted / handle_unavailable`；晚到的句柄会立即被停止，不会留下继续运行的 CLI。

Watchdog 每 `TASK_WATCHDOG_INTERVAL_SECONDS` 秒只读数据库事实：运行开始时间、最近一次**真实 Runtime 事件**时间、停止请求时间、Runtime 句柄是否仍在本进程。它只做两件事：达到总时限时发一次有效停止请求；超过 `TASK_WATCHDOG_STALL_SECONDS` 没有新事件时写一次 `no_recent_output` 提醒。轮询、提醒都不是“进展”，不重置活动时间；新事件到来后同一段静默才允许再次提醒。提醒不停止任务，也不猜测原因。停止超过 `TASK_STOP_GRACE_SECONDS` 仍未确认、或本进程已经没有对应 Worker 时，记 `interrupted` 并说明是 `stop_unconfirmed` / `handle_lost`。时钟可注入，测试用可控时钟验证过 t=150 提醒、t=180 不重复、t=200 新事件重置、t=600 停止的时间线。

### 保存失败与重启

事件尾部最多每 1 秒落库一次，运行结束时强制冲刷；事件总量与结果文本各上限 1 MiB，超限只记录一次截断，仍继续读完以获取最终状态和用量。

数据库写入采用**有限重试**：最终状态最多写 `TASK_SAVE_MAX_ATTEMPTS` 次，间隔依次为 `TASK_SAVE_RETRY_SECONDS` 的 1 倍、2 倍（默认 3 次、1 秒和 2 秒）。仍失败时只在内存里记下任务与运行标识、暂停领取新任务；数据库恢复后把这些任务记为 `interrupted / final_state_unconfirmed`，确认资源已结束后才恢复调度。清理未确认的资源保留异常标记、继续暂停领取，等待部署者处理，不无限缓存输出，也不重跑 CLI。

服务重启时，`queued` 继续排队；已领取但仍在 `running` / `stopping` 的任务和运行记为 `interrupted / service_interrupted`，保留记录和可能已完成的外部操作提示，**不自动重跑**。正常关闭时先请求本实例的运行停止，剩余资源由 Runtime 的 `close()` 尝试清理，未确认的资源写在日志里，不承诺全部已停止。

### 输入模板与交付文件

模板根目录由部署者配置（`TASK_TEMPLATE_ROOT`，相对路径相对 `backend/`，镜像中为 `/app/task-templates`）。每个允许的子目录是一个模板，可选 `template.json` 提供名称和说明。仓库带两个样例：会员功能起始代码（代码与测试）和会员权益资料（带稳定来源编号的 Markdown 与来源清单），内容都是测试数据。

领取后服务端复制模板到新工作区：拒绝符号链接和特殊文件，排除凭据、依赖缓存和其他运行留下的文件；模板总大小超过 `TASK_MAX_TEMPLATE_BYTES` 时任务失败，不悄悄使用半份输入。模板或 CLI/环境不可用时记失败，不更换 CLI、模型或 Mock。

只有结果目录 `output/` 中的真实普通文件才会登记为交付物；符号链接、隐藏文件、超过 `TASK_MAX_FILE_BYTES` 或超出 `TASK_MAX_FILES` 的文件被跳过并写成提醒。文件复制到受控目录 `<工作区根目录>/artifacts/tasks/<task>/<run>/`，读取时重新校验归属、相对路径、大小和符号链接。HTML 作为附件下载，预览接口只返回文本，不执行不可信内容。

### 配置

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `TASK_MAX_CONCURRENCY` | `2` | Worker 数量；每个 Worker 一次只跑一个任务 |
| `TASK_SCHEDULE_INTERVAL_SECONDS` | `5` | 领取扫描间隔；创建任务会立即唤醒 |
| `TASK_WATCHDOG_ENABLED` | `true` | 是否启动 Watchdog |
| `TASK_WATCHDOG_INTERVAL_SECONDS` | `30` | Watchdog 检查间隔 |
| `TASK_WATCHDOG_STALL_SECONDS` | `120` | 无真实事件多久提醒一次 |
| `TASK_STOP_GRACE_SECONDS` | `10` | 停止未确认多久记 `interrupted` |
| `TASK_STARTUP_DEADLINE_SECONDS` | `30` | 等待 Runtime 句柄的受控期限 |
| `TASK_SAVE_MAX_ATTEMPTS` / `TASK_SAVE_RETRY_SECONDS` | `3` / `1` | 单次写库的有界重试与间隔基数 |
| `TASK_MAX_TITLE_CHARS` | `200` | 标题字符上限 |
| `TASK_MAX_GOAL_BYTES` / `TASK_MAX_ACCEPTANCE_BYTES` | `32768` / `32768` | 目标与验收上限 |
| `TASK_MAX_RESULT_BYTES` / `TASK_MAX_EVENTS_BYTES` | `1048576` / `1048576` | 结果与事件保存上限 |
| `TASK_MAX_FILE_BYTES` / `TASK_MAX_FILES` | `5242880` / `20` | 单文件大小与文件数量上限 |
| `TASK_MAX_REVIEW_BYTES` / `TASK_MAX_PREVIEW_BYTES` | `8192` / `204800` | 审阅说明与文本预览上限 |
| `TASK_TEMPLATE_ROOT` / `TASK_MAX_TEMPLATE_BYTES` | `task-templates` / `10485760` | 只读模板目录与总大小上限 |

Compose 只显式传入上表变量，并把模板目录固定为镜像内的 `/app/task-templates`；工作区与交付物仍在命名卷 `runtime_workspaces` 中，容器重建后文件不丢。**不要运行多个后端副本**。

### 前端与验证

任务页提供列表、创建（可选模板）、详情（状态、队列位置、运行阶段、事件日志、结果、用量、提醒、交付文件、审阅、停止）；工作成果页列出登记过的文件。Chat 输入框旁有“转为任务”，把当前输入预填到任务创建表单，由员工确认后才提交。页面隐藏、切换视图、卸载或任务进入终态时停止轮询；请求失败时保留上次内容并给出重试入口。

自动化测试：后端 `101 passed, 4 skipped`（跳过的是需要 Docker Engine 与 Mock 镜像的容器契约测试）；前端 `npm run build` 通过，`npm test` 28 项通过。任务测试覆盖迁移与模型一致、创建/列表/详情/分页/404/409/422、并发领取与取消竞态、A/B/C 顺序、停止与停止中状态、先到原因、超时、Watchdog 时间线、清理未确认、保存失败暂停与恢复、重启恢复、孤儿运行、输出上限、模板与文件、审阅与返工。

真实服务验证记录：待本节末尾补记。

未执行：真实 Claude Code（没有账号授权与费用确认）；Docker 插件环境下的任务；真实崩溃后 Watchdog 全链路（只在自动化测试中用可控时钟与受控故障验证）。

## 定时创建任务 Automation（第 09 节）

Automation 只决定“何时创建普通 Task”：员工保存目标、验收要求、输入模板和时间规则；扫描器到点后在**同一事务**中写触发记录、创建第 08 节的 `queued` Task、推进下一次时间。Task 后续仍由第 08 节的 Worker/Watchdog 执行，Automation 不启动 CLI、不新建队列、不重试已执行的 Task。单实例、单进程，默认 Mock CLI + Local。

自动化计划不接收浏览器指定的身份、程序、宿主路径、环境变量、模型凭据或挂载参数；编辑、启停、触发和核查都按服务端身份隔离。

### 数据与时间规则

`0005` 建立 `automations`（配置、版本、下一次时间、启停状态）和 `automations_runs`（每次计划点的决定、快照、关联 Task、核查字段）。`(automation_id, scheduled_at)` 唯一；时间与任务一致，存 naive UTC，时区另存 IANA 名称。

- `once`：请求带 ISO 8601 `run_at`（必须有 UTC 偏移）和 IANA `timezone`。服务端核对偏移确实符合该时区当时刻的偏移，拒绝错误偏移、不存在或过去的本地时间；存 UTC。
- `recurring`：只收五段 Cron（分钟、小时、日期、月份、星期），支持数值、`*`、列表、范围和步长，周日为 `0` 或 `7`；拒绝秒、年份和非标准扩展。日期与星期都受限时取 OR，任一为 `*` 时由另一字段决定。
- 循环规则沿 UTC 分钟时间线匹配当地 Cron：夏令时跳过的当地分钟不触发；回拨重复的当地分钟对应两个不同 UTC 点，分别处理，仍受重叠规则限制。五年内找不到下一个有效点时拒绝保存。
- 预览最多返回 3 个计划点，每项同时给 `utc` 和带偏移的 `local`。创建或改时间规则、启用循环计划都从当前时刻严格向后计算；停用把 `next_run_at` 置空；只改名称、目标、验收或模板时保留已有下一次时间。重复 enable/disable 返回现状，不改版本或时间。

### 触发事务、漏跑与重叠

启动后立即扫一次，之后每 `AUTOMATION_SCAN_INTERVAL_SECONDS` 秒扫描启用且已到期的计划，按时间和 ID 排序并限制每批数量。每次扫描固定一个 UTC `now`；每个到期项重新加锁读取，再在一个短事务内完成：

1. 以原 `next_run_at` 为本次 `scheduled_at`，检查唯一计划点是否已处理；
2. 查最后一次**实际创建过 Task** 的触发记录，按重叠规则决定创建还是跳过；
3. 创建时调用 `TaskService.create_in(db, draft)`，复用第 08 节校验，只写 `queued` Task，不自行提交；
4. 写 `created` 或 `skipped` 记录，保存本次版本、目标、验收和模板快照；
5. 一次性计划处理后停用，循环计划从扫描 `now` 严格向后推进；
6. 提交成功后唤醒第 08 节调度器，唤醒丢失由周期扫描兜底。

任一步失败全部回滚，不推进时间，下一轮重试原计划点；事务里不调用 CLI 或模型。停机错过多次时只处理最早的一个未处理计划点，不逐日补跑；新下一次时间仍从扫描 `now` 计算。

重叠判断始终看最后一次实际创建的 Task：`queued`/`running`（含停止中）跳过；`interrupted` 且未核查解除跳过；已核查解除或 `succeeded`/`failed`/`cancelled` 可新建。跳过记录通过 `blocking_run_id` 指向造成阻塞的 created 记录；**核查解除必须提交该 created 记录 ID**，不能拿 skipped 记录本身。解除只写处理人、时间和说明，不改旧 Task、不补跑 skipped、不改 `next_run_at`；重复请求不覆盖第一次结果。普通 `running`/`stopping` 只能走第 08 节 Task 停止流程。

### 接口

沿用统一信封和相对 `/api`。

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/v1/automations` | 创建，默认启用，返回配置 |
| `GET /api/v1/automations` | 配置列表 |
| `GET /api/v1/automations/{id}` | 配置、最多 3 次预览、最近触发记录 |
| `PUT /api/v1/automations/{id}` | 完整编辑名称、目标、验收、模板或时间规则 |
| `POST /api/v1/automations/{id}/enable` / `disable` | 启停；重复操作返回现状 |
| `POST /api/v1/automations/preview` | 仅校验并预览，不保存 |
| `GET /api/v1/automations/{id}/runs?cursor=&limit=` | 触发历史，默认 20、最多 100，游标绑定计划 |
| `POST /api/v1/automations/{id}/runs/{run_id}/resolve-overlap` | 核查特定中断记录后解除阻塞，`run_id` 必须是 created 记录 ID |

创建和完整编辑接收 `name`、`goal`、`acceptance_criteria`、`input_template_id`、`type`、`timezone`，以及 `once` 的 `run_at` 或 `recurring` 的 `cron`。`enabled`、`next_run_at`、状态、Task ID、程序、路径、凭据等都不从请求接收。计划/记录越权或不存在返回 `404`；时间、Cron、游标、解除参数错误返回 `422`；一次性计划已过期或已处理、普通运行试图解除、旧 Task 非 `interrupted` 返回 `409`。关联 Task 不存在时历史只显示未知，不伪造状态。

### 配置与验证

新增环境变量：`AUTOMATION_SCAN_INTERVAL_SECONDS`（默认 `30`）、`AUTOMATION_SCAN_BATCH`（默认 `20`）、`AUTOMATION_MAX_REVIEW_NOTE_CHARS`（默认 `2000`）。Compose 显式传入这三个变量；名称、目标、验收和模板上限复用第 08 节任务配置。

前端自动化页提供列表、创建/编辑、保存前预览、启停、触发历史分页、打开关联 Task 和中断核查；页面用 5 秒轮询读取服务端状态，隐藏、切换视图或卸载时停止，请求失败保留上次内容。编辑和停用时明确提示已创建 Task 不会取消或修改；核查解除要求勾选确认并填写 1～2000 字说明，文案明确这是人工责任确认而非系统自动证明。

`TaskService.create` 已拆为纯校验 + `create_in(db, draft)`：HTTP 创建仍自行开事务并提交，Automation 则在自己的事务内调用 `create_in`，两者复用同一套任务校验与 `create_task` 写入。

本次全量回归：后端 `117 passed, 4 skipped`（跳过的是需要 Docker Engine 与 Mock 镜像的容器契约测试），前端 `npm run build` 通过、`npm test` `39 passed`。新增测试覆盖时间偏移、夏令时跳过与回拨、日期/星期 OR、五年无结果、接口与身份范围、版本递增、预览不递增、编辑启停不跳过到期点、同事务创建与回滚、重复扫描、漏跑补一次、重叠跳过、中断核查幂等、错误游标和模板失效。**未执行**：真实等待到点的浏览器演示、真实企业数据源、多实例、真实通知和真实 Claude Code。

## 组织注册与登录（第 10 节）

后端在 `/api/v1/auth` 无条件提供 `register`、`login`、`me`、`logout` 和 `change-password`，即使 `chat_enabled=False` 也注册这些路由。迁移 `0008` 建立 `organizations`、`users`、`auth_sessions`：组织 `identity_id` 默认等于 slug，登录成功后由 `ContextVar` 把该身份传给 chat/tasks/automations 的现有存储层；后台 Worker/Scanner 未设置该值时继续使用 `CHAT_IDENTITY_ID`。启动时若 `AUTH_ENABLED=true`，会把 `CHAT_IDENTITY_ID` 对应的遗留组织补建出来，以保留已有对话、任务和自动化数据；只有显式配置 `AUTH_BOOTSTRAP_PASSWORD` 才会创建或更新该组织的管理员密码，密码不在代码或示例中硬编码。

注册体为 `organization_name`（2～64 字符）与 `organization_slug`（3～32 位小写字母、数字、连字符，首尾不能是连字符）。注册创建组织及同名管理员用户，系统生成临时密码只在本次响应中返回一次，不写日志；slug 重复返回 `409 ORGANIZATION_EXISTS`，不泄露其他组织信息。登录失败统一返回 `401 AUTH_INVALID_CREDENTIALS` 与“组织、用户名或密码不正确”，不区分组织/用户/密码错误。登录写入 `sa_session` Cookie（`HttpOnly`、`SameSite=Strict`、`Path=/`、按配置 `Secure`、`Max-Age` 等于会话 TTL），数据库只存 token 的 SHA-256 哈希；密码使用 `pbkdf2_sha256$240000$<salt>$<hash>` 存储并常量时间比较。所有注册/登录用户首次登录必须调用 `change-password` 改密（新密码至少 8 位，两次不一致返回 `422 PASSWORD_MISMATCH`，当前密码错误返回 `401 AUTH_INVALID_CURRENT_PASSWORD`），在此之前业务 API 一律返回 `403 PASSWORD_CHANGE_REQUIRED`；改密成功后撤销该用户的其他会话、保留当前会话。

开启鉴权且请求携带 `sa_session` 时，所有非 GET/HEAD/OPTIONS 请求必须带 `X-Requested-With: SuperAgent`，否则返回 `403 CSRF_REJECTED`；没有 Cookie 的登录/注册请求不受此限制。新增环境变量：`AUTH_ENABLED`（默认 `true`）、`AUTH_SESSION_TTL_SECONDS`（默认 `86400`）、`AUTH_COOKIE_SECURE`（默认 `false`，HTTPS 部署设为 `true`）、`AUTH_BOOTSTRAP_USERNAME`（默认 `admin`）、`AUTH_BOOTSTRAP_PASSWORD`（默认空，不创建初始用户）。测试使用临时 SQLite 文件，不连接开发库；`cd backend && .venv/bin/python -m pytest -q tests/test_auth_api.py tests/test_contract.py` 已通过。

## CLI 引擎、模型服务与绑定（第 11 节）

配置拆成三层：**CLI 引擎**（真正在沙箱/Docker 中执行的程序）、**模型服务**（官方 API 或转接 API）、**绑定关系**（哪个 CLI 用哪个服务、默认模型是什么）。天翼 Token Plan 是转接服务，不是 CLI：`GET /cli-engines` 只返回 `local`、`claude`、`kimi`、`zcode`、`qwen`、`qoder`，永不返回天翼。

管理员可在 `/api/v1/models` 管理当前组织的模型服务与绑定。路由挂在 `require_identity` 下；写操作和 `cli-engines/{key}/check` 额外要求 `is_admin=true`，否则 `403 MODEL_ADMIN_REQUIRED`。统一响应沿用 `code/message/data/request_id`。

| 方法与路径 | 成功时的 `data` |
| --- | --- |
| `GET /api/v1/models/cli-engines` | `engines`：全局 CLI 清单与安装状态 |
| `POST /api/v1/models/cli-engines/{key}/check` | `engine`：执行 `program --version` 后更新安装状态；程序不存在时返回 `installed=false` 而不是报错 |
| `GET /api/v1/models/providers` | `providers`：当前组织的服务列表 |
| `POST /api/v1/models/providers` | `provider`、`models`；`{name,kind,vendor,protocol,base_url,models_url?,api_key,model_source?}` |
| `PATCH /api/v1/models/providers/{id}` | `provider`、`models`；`api_key` 留空表示保持，可改 `name/base_url/models_url/protocol/model_source` |
| `DELETE /api/v1/models/providers/{id}` | `{}`，级联删除模型与相关绑定，并清空会话中的绑定引用 |
| `POST /api/v1/models/providers/{id}/refresh` | `provider`、`models`；`auto` 通过安全 HTTP 客户端拉取，`static` 重新校验静态清单 |
| `GET /api/v1/models/providers/{id}/models` | `models` |
| `GET /api/v1/models/bindings` | `bindings`：含 `provider_name` 与该服务的 `models` |
| `POST /api/v1/models/bindings` | `{binding}`；`{cli_key,provider_id,priority?,enabled?}` |
| `PATCH /api/v1/models/bindings/{id}` | `{binding}`；可改 `priority/enabled/default_model_id` |
| `DELETE /api/v1/models/bindings/{id}` | `{}` |
| `GET /api/v1/models/selections` | `selections`：仅返回已启用、服务可用且存在可用模型的绑定 |
| `POST /api/v1/models/selections` | `{cli_key,binding_id,model_ref}`；`{cli_key,binding_id,model_ref,session_id?}`，有 `session_id` 时同时更新该会话，否则只更新绑定的默认模型 |

`Provider` 只暴露 `api_key_masked` 与 `api_key_configured`，响应和日志都不出现明文或密文；`Model` 的调用字段为 `id`、`call_name`、`call_id`、`display_name`、`context_size`、`capabilities`（能力名称数组）、`available`、`checked_at`。跨组织、不存在的服务/绑定统一返回 `404 MODEL_NOT_FOUND`，非管理员写操作返回 `403`。

天翼 Token Plan 使用静态清单（不从 `/models` 自动发现）：`MiniMax-M3`、`kimi-k2.6`、`GLM-5.1`、`GLM-5.2`、`deepseek-v4-flash-0731-new`、`deepseek-v4-pro-0813`、`ctyun-smart-router`；Anthropic base 为 `https://ai.ctaigw.cn/coding`，OpenAI base 为 `https://ai.ctaigw.cn/coding/v1`。`call_id` 留空，默认用 `call_name` 调用。智谱官方服务仍从 BigModel `/models` 自动发现，并绑定到 ZCode CLI。

API Key 用 `cryptography.fernet.Fernet` 加密后存入 `model_providers.api_key_cipher`。环境变量：`MODEL_API_KEY_SECRET`（留空则由 `DB_PASSWORD + SERVICE_NAME` 派生）、`MODEL_FETCH_TIMEOUT_SECONDS`（默认 `10`）、`MODEL_MAX_RESPONSE_BYTES`（默认 `1048576`）、`MODEL_CATALOG_MAX`（默认 `500`）、仅测试使用的 `MODEL_ALLOW_LOCALHOST_HTTP`（默认 `false`）。迁移 `0009` 的 `model_sources`/`model_catalog` 保留一个版本但停止使用；迁移 `0010` 建立 `cli_engines`、`cli_installations`、`model_providers`、`provider_models`、`cli_provider_bindings`，给 `chat_sessions` 增加 `cli_key`（默认 `local`）、`binding_id`、`model_ref`，并把旧预设转换为服务、模型和绑定。

上游 HTTP 调用仍集中在 `app/models/client.py`：仅 https、拒绝 URL userinfo 与私网地址、禁用重定向、限制响应体大小，失败不回显上游正文。

运行时不再按预设注入全局 `ANTHROPIC_*`：`resolve_runtime_selection()` 按会话绑定读取服务、解密 Key、生成会话独立配置目录并构造 `RunRequest(cli_key, config_home, provider_env_ref, ...)`。Claude 用 `CLAUDE_CONFIG_DIR/settings.json`，Kimi 用 `KIMI_CODE_HOME/config.toml`（`api_key_env` + 模型表 + `default_model`），ZCode 用 `$HOME/.zcode/v2/provider_config.json` 与 `cli/config.json`（无 env 引用支持，密钥文件权限 0600），Qwen 用 `QWEN_CONFIG_DIR/settings.json`，Qoder 用 `QODERCN_CONFIG_DIR/settings.json`。密钥通过 Docker `--env-file`（0600）注入 `SUPERAGENT_API_KEY` 等变量，不进入命令行；只有 Kimi 支持 `api_key_env`，其余 CLI 没有等价选项，因此配置文件中的密钥写入 0600 文件，API 响应和日志仍不出现明文或密文。适配器按引擎配置生成非交互参数：Claude `claude -p --output-format=stream-json --verbose`，Kimi `kimi -p` 并支持 `-c` 续聊，ZCode `zcode --prompt ... --mode yolo`，Qwen `qwen -p --output-format stream-json`，Qoder `qodercn -p --output-format stream-json` 并支持 `-r` 续聊。无绑定或无可用模型时保持 Local Mock 行为。

真实 CLI 不进入后端 API 镜像。可选镜像：

```bash
docker compose --profile cli build cli-runtime
docker compose --profile cli run --rm cli-runtime claude --version
# 同时在 .env 设置 RUNTIME_ENVIRONMENT=docker，并把 RUNTIME_DOCKER_IMAGE
# 指向 superagent-runtime-cli:local（或显式设置 RUNTIME_CLI_IMAGE 并使用
# RUNTIME_ADAPTER=claude）；RUNTIME_CLI_IMAGE 由 Compose 传给后端。
```

## MCP 与 Skill（新增后端能力）

迁移 `0011` 建立 `task_drafts`、`mcp_run_grants`、`skills`、`mcp_audit_logs`。MCP 端点挂在 `/mcp/`（配置中的 `MCP_PUBLIC_URL` 使用该完整路径，避免隐式重定向），使用 `mcp==2.3.0` 的 `MCPServer` 与 `streamable_http_app()`；宿主 lifespan 会进入 `session_manager.run()`。默认只允许 `127.0.0.1`/`localhost` 的 Host 与本机 Origin，配置见 `.env.example` 的 `MCP_ALLOWED_HOSTS`、`MCP_ALLOWED_ORIGINS`、`MCP_PUBLIC_URL`。

每个 Chat Run 签发独立 Bearer 凭据，数据库只存 SHA-256；讨论轮可用 `prepare_task/list_tasks/get_task`，确认后的继续轮只可用绑定该草案的 `create_task`。`tools/list` 按本轮授权过滤，`tools/call` 再次独立校验；浏览器 Cookie 不参与 MCP 认证。凭据明文只随该轮 `RunRequest.extra_env`（`SUPERAGENT_MCP_TOKEN/URL/TOOLS`）传给 CLI，并写入本轮隔离的 0600 `.mcp.json`（仅引用环境变量），运行结束、取消、重启恢复或 shutdown 时撤销，不删除用户已有的配置文件。审计日志只记录身份、工具名、关联 ID 和结果类别。

草案 HTTP 接口在 `/api/v1/chat/sessions/{session_id}/task-drafts`：`GET /task-drafts`、`POST /{draft_id}/confirm|cancel|continue`；`continue` 在返回 SSE 前完成全部校验，错误为普通 JSON。Skill 接口在 `/api/v1/skills`，服务端身份定租户、软删除、列表省略 `content`，只保存文本，不执行也不自动加载。

## 数字员工与 Agent 协调（第 12 节）

迁移 `0013` 把第 07 节固定教学 Agent 保存为真实的 `standard` Agent，并保留原 Session ID、消息、Chat Run、CLI Session 引用、Task 来源会话和工作区引用；同时按身份幂等初始化一个平台 `super` Agent 及默认 Session。旧标识到新实体的映射以原 `chat_sessions.agent_id` 作为稳定 `agent_id`，迁移重复执行不会创建第二个实体；冲突时停止，不合并或覆盖数据。

Agent 按 `agent_id` 区分（名称可相同），保存 `kind`（`standard` / `super`）、名称、角色说明、工作方式、头像、模型模式（`default` / `pinned`）、服务端允许的配置引用、`agent_revision` 和软删除时间。`pinned` 只能引用当前身份已启用的 CLI/Provider 绑定，`default` 不接收固定引用；Skill 与 Connector 绑定只能选择当前可见、未删除或启用的资源，且 Connector 工具范围仍受服务端允许列表限制。客户端不能设置 `kind`、owner、工作区路径、可执行文件或凭据；SuperAgent 只能由服务端初始化，不能由浏览器删除。

Agent 接口在 `/api/v1/agents`：`GET ""` 返回当前身份可见的 Agent 与当前 Session 摘要，`POST ""` 创建普通 Agent 及首个 Session，`GET/PUT/DELETE /{id}` 查看、修改和软删除，`GET/POST /{id}/sessions` 查询和新建平台 Session，`POST /{id}/sessions/{session_id}/select` 切换当前 Session。旧 `/api/v1/chat/sessions` 路径保持兼容，映射到迁移后的教学 Agent。新 Session 不继承旧对话或 CLI 上下文；Docker 环境仍不支持跨容器恢复。同一 Agent 同时只允许一轮前台 Chat，切换 Session 不改变已开始 Run 的归属；有活跃 Chat、排队/运行/等待清理的 Task 或未撤销的 MCP 凭据时删除返回 `409`。

Chat 与 Task 运行前，服务端按 Agent 当前配置解析实际 CLI、模型和配置版本，将角色、工作方式与绑定 Skill 的工作说明写入本轮受控目录，并把相对路径索引交给 Runtime；Mock CLI 会读取这些文件用于验证，真实 CLI 只通过官方支持的 `--system-prompt` 接收角色与索引，不改写用户全局配置。Skill 正文不是权限或命令；编辑/删除不改变已启动 Run 的快照，但撤权会阻止下一次启动。Task 在确认时冻结角色、Skill 正文摘要、Connector 引用与模型意图，Worker 使用前重新校验权限；运行结束只清理平台本轮生成的资料，不删除用户工作区。

SuperAgent 的讨论轮通过真实 MCP 协议使用 `list_agents`、`prepare_agent`、`prepare_task`、`list_tasks` 和 `get_task`。`prepare_agent` 只生成 `agent` 草案；员工确认后继续该草案，服务端才签发仅能调用 `create_agent(draft_id)` 的短期授权，在单事务内创建 Agent、首个 Session 和绑定，重复调用返回同一真实 `agent_id`。`agent` 与 `task` 草案各自有类型、有效期和授权绑定，不能混用；普通 Agent 不具有成员管理工具。HTTP 草案接口为 `/api/v1/chat/sessions/{session_id}/agent-drafts` 的 `GET`、`POST /{draft_id}/confirm|cancel|continue`。任务草案新增可选 `assignee_agent_id`：仅 SuperAgent 可跨角色分派，确认后不能再次替换执行者；Task 记录分派 Agent 与创建时快照。

页面区分“已绑定”“本次已准备”“真实 CLI 使用未验证”；Agent 草案显示“已确认，尚未创建”，只有服务端返回真实 `created_agent_id` 后才展示入口。模型回复不用于证明 Agent 或 Task 已创建，Skill 正文不出现在页面摘要、日志或 MCP 结果中。

## 事件队列与 Inbox（第 13 节）

`0015` 建立 `inbox_sources/events/batches/batch_events/background_runs/proposals/actions/work_items/tracking/advancements`，并给 `tasks` 增加 `source_proposal_id`、版本与澄清请求兼容字段，给 `task_drafts` 增加 `source_kind=inbox` 来源（旧草案保持 `chat`）。API 在 `/api/v1/inbox`：`POST /mock-events`、`GET /events`、`GET /batches/{id}`、`GET /proposals`、`GET /proposals/{id}`、`POST /proposals/{id}/confirm|cancel`、`POST /batches/{id}/retry`、`GET /work-items`、`POST /todos/{id}/resolve`、`GET /tasks/{id}/advancements`。Task 确认仍走 `TaskService.create_in`，等待答复仍走 Task 的受控事务；Inbox 不新增通用 answer API。开关：`INBOX_MOCK_ENABLED`（默认 `false`，关闭时 Mock 注入返回 403）、`INBOX_AUTO_CREATE_ENABLED`（默认 `false`）、`INBOX_ADVANCEMENT_ENABLED`（默认 `false`）；等待时长字段为 `INBOX_P1_WAITING_DURATION_SECONDS=3600`、`INBOX_P2_WAITING_DURATION_SECONDS=86400`（代码内的 `waiting_duration`），不是每日定时简报。真实渠道、真实 CLI 的只读工具能力与真实外部通知均未验证，当前仅支持受控 Mock Runtime。

## 协作、项目与安全（第 14 节）

迁移 `0016` 建立公司用户与成员、Agent 成员/邀请、项目/项目成员/项目邀请、项目 Agent 关联、项目简报/记忆/仓库/文件索引以及会话安全摘要所需的表。与既有迁移一样，迁移和应用启动分离：本机执行 `uv run --project backend alembic -c backend/alembic.ini upgrade head`，Compose 执行 `docker compose run --rm backend alembic upgrade head`；服务就绪不代表迁移已完成。

实际路径映射如下（统一信封 `{code, message, data, request_id}`，写请求沿用第 14 节的 CSRF 与会话安全机制）：

- 用户与通讯录：`GET/POST /api/v1/admin/users`、`PATCH /api/v1/admin/users/{id}`、`GET /api/v1/directory/users`。
- Agent：`GET/POST /api/v1/agents`，`GET/PUT/DELETE /api/v1/agents/{id}`，`GET/POST /api/v1/agents/{id}/sessions`，`POST /api/v1/agents/{id}/sessions/{sid}/select`。
- Agent 协作：`POST /api/v1/agents/{id}/invites`，`POST /api/v1/agent-invites/{id}/{confirm|accept|decline|cancel}`，`GET /api/v1/agents/{id}/members`，`DELETE /api/v1/agents/{id}/members/{uid}`。
- 项目：`GET/POST /api/v1/projects`，`GET/PATCH /api/v1/projects/{id}`，`POST /api/v1/projects/{id}/invites`，`POST /api/v1/project-invites/{id}/{accept|decline|cancel}`，`GET /api/v1/projects/{id}/members`，`DELETE /api/v1/projects/{id}/members/{uid}`，`POST/DELETE /api/v1/projects/{id}/agents/{aid}`，`GET/PATCH /api/v1/projects/{id}/brief`，`GET/POST /api/v1/projects/{id}/memory`，`GET/POST /api/v1/projects/{id}/repos`，`GET/POST /api/v1/projects/{id}/files`，`GET/POST /api/v1/projects/{id}/tasks`，`POST /api/v1/projects/{id}/{archive|reopen}`。

认证接口沿用现有路径：`POST /api/v1/auth/change-password` 与文档中的 `/auth/password` 等价，保留现路径不改；`GET /api/v1/auth/me` 只返回当前安全摘要与 CSRF token，不返回会话值、密码哈希或权限全集。邀请是两步流程：所有者先确认，受邀人再接受或拒绝；取消动作仅按后端返回的可用动作展示，服务端最终校验资源关系；个人 SuperAgent 保持私有，不提供邀请入口。公司 `admin` 不自动获得 Chat、Task 或项目内容权限，前端隐藏操作不构成授权。管理页中的用户与 Agent 入口已接入第 14 节真实接口，原“约定与限制”中的占位描述以本节为准。

## 成本优化与审计（第 15 节）

迁移 `0017` 建立成本候选、价格版本、路由规则、月度配额、预留结算、用量与脱敏操作审计表；同样按上面的迁移命令执行，应用启动不自动建表。共 16 个 `/api/v1/cost/*` 端点，分组映射如下：

- 候选：`GET/POST /api/v1/cost/candidates`、`PATCH /api/v1/cost/candidates/{id}`、`POST /api/v1/cost/candidates/{id}/enable`、`POST /api/v1/cost/candidates/{id}/disable`。
- 价格：`GET /api/v1/cost/prices?candidate_id=`、`POST /api/v1/cost/prices`。
- 规则：`GET /api/v1/cost/rules`、`PATCH /api/v1/cost/rules/{task_type}`。
- 配额：`GET /api/v1/cost/quotas`、`PATCH /api/v1/cost/quotas/{user_id}`、`GET /api/v1/cost/quotas/me`。
- 预留：`GET /api/v1/cost/reservations`、`POST /api/v1/cost/reservations/{id}/reconcile`。
- 汇总：`GET /api/v1/cost/usage`、`GET /api/v1/cost/audit`。

默认配置：`COST_ADMISSION_ENABLED` 默认为关闭；开启后 Chat、Inbox 在启动 CLI 前执行敏感输入检查、模型规则路由与 Token 预留（Task 与 Inbox 后台步骤复用同一准入入口）。单次预留教学初值为 Chat `4000`、Task `20000`、Inbox 分析与需要 CLI 的推进各 `4000` Token，仅用于教学，不代表预测，也不是模型硬上限。月度额度未配置时不限制；显式 `unlimited` 与有限额度分开保存，`0` 不代表无限。金额与单价使用 `Decimal` 快照计算；无法归一的用量和未知价格保持 `null`，不按零处理；费用为估算值，USD 不作为本课额度单位。管理员页面提供候选与规则、价格、员工配额、异常核对、用量汇总、操作审计六个分区；员工页面显示本人额度、已结算、预留、未知与超额，并只按权限查询个人用量。

## 未验证与边界（第 14/15 节）

以下能力未验证或尚未实现，不按“已完成”表述：真实渠道接入、真实 CLI 端到端路由与付费探测、Docker/强隔离、SSO、microVM、远程 Worker、完整 OAuth、分布式撤权、防篡改审计与特定合规认证均未验证或未实现。Mock 只用于测试，不用于证明生产可用性。第 16 节文档本身把这些能力列为后续演进项；本版保留只读审计、脱敏摘要与稳定错误码，但不声称具备防篡改、合规认证或跨分布式节点即时撤权能力。

## 约定与限制

- 业务接口统一返回 `code`、`message`、`data` 和 `request_id`；`request_id` 由服务端生成，同时写入 `X-Request-ID` 响应头和 JSON 结构化日志。客户端传入的同名请求头不会被信任。
- 日志只输出到标准输出，包含 `timestamp`、`level`、`service`、`method`、`path`、`status_code`、`duration_ms` 和 `request_id`；Runtime 日志增加 `run_id`、`cli_id`、`error_category` 与 `resource_id`。不记录数据库密码、令牌、请求正文、原始 CLI 事件或异常堆栈。
- 迁移与应用启动分离，不在应用启动时自动建表；就绪接口也不代表迁移已完成。
- 工作台的资料上传仍为占位入口；用户管理、Agent 协作、项目与成本汇总已接入第 14/15 节真实接口与页面，任务、工作成果、自动化、Skill、模型与外部连接已有真实数据与页面。
- Runtime 仅在本机进程内管理运行句柄，重启后不恢复旧 CLI 进程；local 继承宿主机权限、不提供隔离，docker 容器也不是强隔离边界。
- 用户目标默认通过标准输入传给 CLI，避免出现在进程列表和日志；ZCode 的 `--prompt` 必须携带用户文本，因此只有目标文字（绝不含 API Key）出现在其进程参数里。
- 当前不引入 ClickHouse、Redis、消息队列、向量数据库或 Agent 编排框架，也不实现 HTTP 运行接口和模型 API 调用；这些留给后续课程。任务队列与后台调度仅在本进程内实现（第 08 节），Automation 扫描器同样只在本进程内运行（第 09 节）。
- 架构图里出现的 Codex 只是扩展位，没有注册占位插件；本版显式登记 `mock/local`、`claude`、`kimi`、`zcode`、`qwen`、`qoder` 适配器，天翼只作为转接服务存在。
