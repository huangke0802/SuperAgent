# super-agent-python 应用平台

“搭起控制面”的 Python 项目初始化。本仓库只实现浏览器 → Python → MySQL 的最小真实链路：FastAPI 存活/就绪接口、SQLAlchemy 与 Alembic 迁移、工作台页面外壳，以及单机 Docker Compose 部署。本阶段不接大模型，不实现账号、Chat、任务、Agent 执行，也不展示伪造的任务、成果或用量。

## 技术栈与目录

| 部分 | 选择 |
| --- | --- |
| 后端 | Python 3.12、FastAPI、Uvicorn |
| 配置 | 根目录 `.env` 与环境变量（环境变量优先） |
| 数据库 | MySQL 8.0、SQLAlchemy 2、PyMySQL、Alembic |
| 前端 | React 18、TypeScript、Vite、浏览器 `fetch` |
| 部署 | Docker、Docker Compose、Nginx |
| 测试 | pytest、TypeScript 检查与前端构建 |

```text
.
├── backend/
│   ├── app/                    # main.py、api/、core/、db/
│   ├── migrations/             # Alembic 迁移
│   ├── tests/                  # 接口与响应约定测试
│   ├── alembic.ini
│   ├── pyproject.toml
│   ├── uv.lock
│   └── Dockerfile
├── frontend/
│   ├── src/                    # 页面、路由、API 请求与样式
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

## 约定与限制

- 业务接口统一返回 `code`、`message`、`data` 和 `request_id`；`request_id` 由服务端生成，同时写入 `X-Request-ID` 响应头和 JSON 结构化日志。客户端传入的同名请求头不会被信任。
- 日志只输出到标准输出，包含 `timestamp`、`level`、`service`、`method`、`path`、`status_code`、`duration_ms` 和 `request_id`；不记录数据库密码、令牌、请求正文或异常堆栈。
- 迁移与应用启动分离，不在应用启动时自动建表；就绪接口也不代表迁移已完成。
- 工作台的输入、Agent 选择、资料上传、任务提交，任务与工作成果列表，管理页面中的用户、Agent、模型、用量均为占位入口，标注“后续实现/尚未实现”。
- 当前不引入 ClickHouse、Redis、消息队列、向量数据库或 Agent 编排框架，也不实现 SSE、后台调度和模型调用。
