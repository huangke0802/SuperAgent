# super-agent-python 应用平台

“搭起控制面”的 Python 项目初始化与插件化 CLI Runtime。第 05 节实现浏览器 → Python → MySQL 的最小真实链路：FastAPI 存活/就绪接口、SQLAlchemy 与 Alembic 迁移、工作台页面外壳和单机 Docker Compose 部署。第 06 节在进程内加入运行管理器、Mock/Claude CLI 适配与 Local/Docker 执行插件。仓库不实现账号、Chat、任务表、SSE、自建 Agent Loop 或模型 API 适配器；Mock 输出只是测试数据，不展示伪造的真实成果或用量。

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
│   ├── app/                    # main.py、api/、core/、db/、runtime/
│   │   └── runtime/            # 契约、管理器、适配器、环境插件、Mock CLI、演示
│   ├── migrations/             # Alembic 迁移
│   ├── tests/                  # 接口、协议与 Runtime 测试
│   ├── alembic.ini
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── Dockerfile
│   └── runtime.Dockerfile      # 轻量 Mock Runtime 镜像
├── frontend/
│   ├── src/                    # 页面、路由、API 请求与样式
│   ├── public/                 # 课程 Demo 的标识资源
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── vite.config.ts
│   ├── nginx.conf
│   └── Dockerfile
├── gateway/
│   └── litellm/config.yaml     # Anthropic 兼容入口，厂商 Key 只留在网关侧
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

验证接口：

```bash
curl -i http://127.0.0.1:8000/api/v1/health/live
curl -i http://127.0.0.1:8000/api/v1/health/ready
```

存活接口只检查进程；就绪接口检查数据库能否连接并执行 `SELECT 1`，连接、读取和写入超时均为 3 秒。数据库不可用时后端仍能启动：存活返回 `200`，就绪返回 `503` 且 `code` 为 `DEPENDENCY_UNAVAILABLE`。页面首次打开检查一次就绪状态；失败后点击“重试”重新请求，不自动轮询。

## 测试

```bash
cd backend && uv run pytest -q
cd frontend && npm ci && npm run build
```

后端测试覆盖存活/就绪两种数据库状态、统一错误结构（404、422、500）、请求标识与响应头一致、日志字段，以及数据库不可用时应用仍可响应。测试使用内存中的桩会话，不连接业务数据库。Alembic 迁移针对空数据库执行，`system_metadata.key` 唯一；再次执行 `upgrade head` 应无新增迁移。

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

#### 通过国内模型网关调用

Claude Code 只说 Anthropic Messages API。要调用 DeepSeek、GLM、通义等非 Anthropic 协议模型，本仓库采用“网关前置”方式：LiteLLM 暴露 Anthropic 兼容入口并负责协议转换，真实厂商 Key 只存在网关侧，Agent 容器只拿到一个短期网关令牌。官方接入说明见 `https://docs.litellm.ai/docs/proxy/client_setup/claude_code`。

在 `.env` 中只填写占位变量名，真实值由部署环境注入：

```bash
LITELLM_MASTER_KEY=<网关管理密钥>
DEEPSEEK_API_KEY=<仅网关可见>
ZHIPU_API_KEY=<仅网关可见>
DASHSCOPE_API_KEY=<仅网关可见>
RUNTIME_GATEWAY_TOKEN=<LiteLLM 虚拟密钥，不是厂商 Key>
RUNTIME_CLAUDE_BASE_URL=http://model-gateway:4000
RUNTIME_CLAUDE_AUTH_ENV_KEY=RUNTIME_GATEWAY_TOKEN
RUNTIME_CLAUDE_DEFAULT_MODEL=deepseek
RUNTIME_MODEL_ALIASES=deepseek=deepseek-chat,glm=glm-4.6,qwen=qwen-plus
RUNTIME_ALLOWED_MODEL_IDS=deepseek,glm,qwen
RUNTIME_DOCKER_NETWORK=superagent-runtime-egress
```

启动网关（镜像固定为 `ghcr.io/berriai/litellm:v1.108.0`，配置只读挂载）：

```bash
docker compose --profile gateway up -d model-gateway
```

用管理密钥创建一个只允许上述模型的虚拟密钥，把返回值填入 `RUNTIME_GATEWAY_TOKEN`：

```bash
curl -sS -X POST http://127.0.0.1:4000/key/generate \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"models":["deepseek-chat","glm-4.6","qwen-plus"]}'
```

本机 CLI 调试时把 `RUNTIME_CLAUDE_BASE_URL` 改为 `http://127.0.0.1:4000`；Docker 插件启动的 CLI 容器通过 `superagent-runtime-egress` 网络访问 `model-gateway:4000`。切换模型只改服务端白名单内的逻辑名称或 `request.model_id`，适配器按 `RUNTIME_MODEL_ALIASES` 解析成网关模型名，并通过 `--model` 和 `ANTHROPIC_MODEL` 同时传给 CLI。发现网关配置后，适配器会移除 `ANTHROPIC_API_KEY`，避免同时携带两套鉴权。

Docker 插件对已存在于后端进程环境的密钥使用 `--env=RUNTIME_GATEWAY_TOKEN`（只传变量名），不再把值写进 `docker run` 参数；非进程环境生成的值写入权限为 `600` 的临时 env 文件。`docker inspect` 仍可能显示容器环境变量，因此 Docker Engine 访问必须受限。

未安装程序、未登录、网关令牌缺失、协议不兼容或权限失败时，启动前报错且不回退到 Mock；配置不会启用 `--dangerously-skip-permissions`。本轮没有真实厂商 Key、网关账号或费用授权，未执行真实模型调用；“真实 Claude Agent 已验证”仍不成立，只有 Mock 与协议夹具通过。

### Runtime 测试

```bash
cd backend && uv run pytest -q

# 已构建 Mock 镜像且 Docker Engine 可用时，额外运行容器契约测试
cd backend && RUN_DOCKER_INTEGRATION=1 uv run pytest tests/test_runtime_docker.py -q
```

自动化测试覆盖分片解析、慢消费者与有界缓冲（先到输出保留、后到输出丢弃）、stdout/stderr 顺序、启动失败、非零退出、退出码与缺失原因、重复等待与单消费者、Local 会话存在与缺失、取消/超时/竞争/清理未确认/重试清理、配置与路径校验、Docker 清理确认三态、网关令牌按变量名传入而非参数值，以及 Claude 协议映射、模型别名、错误结果、未知事件、缺失字段、单条记录上限和用量去重。

## 约定与限制

- 业务接口统一返回 `code`、`message`、`data` 和 `request_id`；`request_id` 由服务端生成，同时写入 `X-Request-ID` 响应头和 JSON 结构化日志。客户端传入的同名请求头不会被信任。
- 日志只输出到标准输出，包含 `timestamp`、`level`、`service`、`method`、`path`、`status_code`、`duration_ms` 和 `request_id`；Runtime 日志增加 `run_id`、`cli_id`、`error_category` 与 `resource_id`。不记录数据库密码、令牌、请求正文、原始 CLI 事件或异常堆栈。
- 迁移与应用启动分离，不在应用启动时自动建表；就绪接口也不代表迁移已完成。
- 工作台的输入、Agent 选择、资料上传、任务提交，任务与工作成果列表，管理页面中的用户、Agent、模型、用量均为占位入口，标注“后续实现/尚未实现”。
- Runtime 仅在本机进程内管理运行句柄，重启后不恢复旧 CLI 进程；local 继承宿主机权限、不提供隔离，docker 容器也不是强隔离边界。模型网关只提供协议转换与凭据隔离，不代表模型输出安全或没有提示注入风险。
- 用户目标默认通过标准输入传给 CLI，避免出现在进程列表和日志；若后续适配器必须使用命令行参数，应单独记录进程列表与日志泄露风险。
- 当前不引入 ClickHouse、Redis、消息队列、向量数据库或 Agent 编排框架，也不实现 HTTP 运行接口、SSE、聊天存储、任务表、排队、后台调度和模型 API 调用；这些留给后续课程。
- 架构图里出现的 Codex 只是扩展位，没有注册占位插件；本版只有 `mock` 与 `claude` 两个显式登记的适配器。
