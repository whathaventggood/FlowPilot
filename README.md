# FlowPilot｜研发协作后端与构建故障诊断 Agent

FastAPI单体后端：项目成员提交工单、失败日志和知识文档，受权限控制的只读Agent检索证据，生成结构化诊断建议并保存报告、工具轨迹和审计。默认mock，无需模型API Key。当前版本提供完整 MVP 与本地演示流程。

## 已实现

- 注册、登录、Argon2密码哈希、JWT验签与当前用户。
- 项目创建/读取/更名，成员添加/读取/角色修改/移除；owner/member/read_only角色隔离。
- 项目内工单创建、详情、标题/描述/状态筛选、稳定分页与行锁状态迁移；旧全局和练习接口全部下线。
- 工单构建日志；不可覆盖的文档版本、分块和项目内文本检索；数据库唯一/CHECK/复合外键约束。
- mock与真实兼容模型适配、Tool Calling、服务端工具注册/分发/参数校验/逐次授权；有界循环与安全失败状态。
- 带原文引用的结构化报告、证据快照、诊断历史、工具轨迹；业务写入和审计同事务。
- Alembic、PostgreSQL真实库回归、Ruff、合成HTTP演示、持久性/迁移/锁验证脚本及Docker运行文件。

真实模型供应商联调尚未验证；Docker 配置语法已检查，镜像实际构建和容器运行尚未验证。

## 本机演示（不动原业务数据库）

完成下方首次配置并启动 PostgreSQL 后，在项目根目录执行：

```bash
.venv/bin/python -m scripts.demo --http --output docs/evidence/mvp_http_demo.json
.venv/bin/python -m scripts.check_demo_persistence docs/evidence/mvp_http_demo.json --output docs/evidence/my_persistence.json
```

第一条命令创建随机命名的空隔离库、迁移、临时启动Uvicorn，经真实HTTP完成注册/登录、两个项目、成员、工单、日志、文档、诊断和读取，再停止临时服务。输出包括mock报告、三次工具轨迹与只读/非成员拒绝结果，不含密码或令牌。第二条用新进程独立连接读回已提交报告。演示数据库保留，不自动删除。

不启动监听服务的ASGI演示：`.venv/bin/python -m scripts.demo`。同样使用真实PostgreSQL，仍新建隔离库。

## 首次配置与开发服务

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cp .env.example .env
```

仅在本地.env配置数据库密码和至少32字节的随机JWT密钥；示例是占位符，不能用于真实账户。已有.env直接沿用，不覆盖。数据库默认flowpilot用户、127.0.0.1:5433；可用FLOWPILOT_DB_HOST/PORT/USER/NAME改变连接。开发库与原测试库不被验收脚本清空。

```bash
docker compose up -d --wait db
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m uvicorn app.main:app --reload
```

启动后Swagger：[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)，健康检查：[http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)。health仅表示进程响应。Swagger先注册、登录，再在Authorize输入返回的Bearer令牌。请求示例正文：

| 操作 | 方法与路径 | 正文 |
| --- | --- | --- |
| 注册 | POST /auth/register | `{"email":"owner@example.com","password":"Local-demo-password!2026"}` |
| 登录 | POST /auth/login | 与注册相同 |
| 创建项目 | POST /projects | `{"name":"构建排障"}` |
| 添加成员 | POST /projects/{project_id}/members | `{"user_id":2,"role":"read_only"}` |
| 创建工单 | POST /projects/{project_id}/tickets | `{"title":"CI失败","description":"依赖安装失败"}` |
| 添加日志 | POST /projects/{project_id}/tickets/{ticket_id}/logs | `{"content":"ModuleNotFoundError: No module named 'requests'"}` |
| 导入文档 | POST /projects/{project_id}/documents | `{"title":"依赖排查","version":"1","content":"requests dependency: check requirements.txt and pip environment"}` |
| 发起诊断 | POST /projects/{project_id}/tickets/{ticket_id}/diagnoses | 无正文 |
| 查看结果/轨迹 | GET /projects/{project_id}/runs/{run_id} 及 /tool-calls | 无正文 |

完整接口以Swagger为准；不要复制演示数字当固定ID。

## Docker运行方式

在本机Docker Desktop就绪、.env已配置时：

```bash
docker compose up --build -d --wait
```

db用命名卷持久化；api连接db:5432，启动时执行Alembic升级后运行Uvicorn，端口仅绑定本机8000。API容器使用非root用户，不把.env或虚拟环境复制进镜像。迁移保留历史工单原字段和 NULL 归属，并创建约束、索引与 MVP 表。

不要用`docker compose down -v`清理重要数据。镜像实际构建/启动尚未验证。

## 验收与排错

```bash
.venv/bin/python -m scripts.verify_baseline --existing-db
```

默认强制mock，在新隔离库执行迁移/差异检查和完整pytest，并执行Ruff/格式检查。若还需脚本启动Docker数据库，去掉`--existing-db`。`--offline`只执行离线检查，不能当数据库验收。

脚本优先用已安装uv检查同一虚拟环境依赖，显式使用可写临时缓存；无uv回退pip。任一步失败仍返回非零，未绕过依赖校验。命令、退出码和日志保存在docs/evidence/baseline_*。实际测试结果以本地执行报告为准。

完成上述 HTTP 演示后，可运行额外验证：

```bash
.venv/bin/python -m scripts.verify_migrations
.venv/bin/python -m scripts.check_demo_lock
```

前者新建隔离库验证旧无归属工单保留及升级/降级/再升级；后者使用docs/evidence/mvp_http_demo.json指向的隔离库，经两个独立连接确认行锁，且不修改工单。不是并发性能测试。

## 真实模型（可选，尚未供应商联调）

默认保持`FLOWPILOT_LLM_BACKEND=mock`。真实调用能力由固定的HTTPS兼容Chat Completions适配层提供；只有用户自行配置以下环境并发起诊断才会调用供应商并可能产生费用：

```text
FLOWPILOT_LLM_BACKEND=compatible
FLOWPILOT_LLM_BASE_URL=https://your-provider.example/v1
FLOWPILOT_LLM_MODEL=your-model
FLOWPILOT_LLM_API_KEY=仅在本地配置
```

模型必须支持工具调用；适配层协议/错误处理已用内存HTTP测试，无真实外部请求。演示与自动测试强制mock。日志和文档作为不可信数据传给工具/模型，服务端权限与引用校验不由提示词替代。

## 范围与限制

默认5轮模型、8次工具、30秒循环预算；HTTP10秒、响应体1MB；SQL5秒语句/3秒锁等待。同步SQL不能由asyncio硬抢占。工具只读，报告是建议；引用验证来源和原文存在，不保证真实因果判断正确。

文档检索是词项基线，无向量召回。同步诊断占用请求线程；重复POST创建新run；进程崩溃可留下running，不支持恢复、队列、幂等或exactly-once。历史NULL归属工单不可由API访问，数据库列仍可空；没有RLS、生产流量、性能或准确率数据。

LangGraph、MCP、向量/混合检索、写工具与审批、Redis/队列、租约、复杂恢复、微服务、Kubernetes和复杂前端均延后。

## 架构文档

参见 [项目架构与数据模型](docs/PROJECT_GUIDE.md)。
