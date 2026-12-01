# 闭门器回位性能台架筛查

汐岬公共场馆设备交付组的纯后端工作流。从通过标定的闭门器台架记录学习回位时间、反弹角与到位力的组合边界，新到货批次由设备交付岗按边界挑选复验样品。向收货工位交接参考边界、留出标定件通过率和待复验闭门器。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18268/healthz
curl --fail http://127.0.0.1:18268/api/workflow
```

直接访问 API 使用端口 19268，通过网关使用 18268，PostgreSQL 映射至 17768。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `closer-spring-R9.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-door-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物、创建抽验方案 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |
| inspector | 上报工位异响急验、领取检验任务、提交回单 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/closer-bench` 定位 `closer-spring-R9.csv`。自有批次通过 `POST /api/closer-bench` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/closer-bench/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 单类支持向量机 指标 `reference_acceptance`。门槛为 ≥ 0.7，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18268/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-door-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/pattern-catalog` 获取群组与异常分数目录。下游可按 `mode=all|routine|review` 筛选，并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256。

## 获批批次抽验

获批运行可对初筛通过件（`review=false`）建立抽验方案：按异常分（`novelty_margin` 升序）划档，各档内等概率抽取，漏检率按入样概率加权（Horvitz-Thompson）估计。

1. 分析员向 `POST /api/runs/{id}/sampling-plan` 提交 `strata_count`、`per_stratum`、`slots_per_shift` 及可选 `seed`。每个运行只有一份方案，重复提交返回原方案。方案把抽中件按班次台架容量排入各班次。
2. `GET /api/runs/{id}/sampling-plan` 回读抽验依据：种子、分档边界、各件入样概率与权重、名单快照哈希及回单进度。`GET .../tasks` 查看跨班任务板。
3. 检验岗通过 `POST .../urgent-reports` 上报工位异响，急验件插入当前班次并挤掉未开验的抽中件，被挤件跨班补测且名单与权重不变。抽中件转急验只复验一次，急验单与抽验单共用同一回单；未抽中的急验件不计入估计。
4. 检验岗 `POST /api/sampling-tasks/{task_id}/claim` 领取当前班次任务并确认台架位。两岗并发领同一件时沿用先确认的台架位，同岗重试返回原台架位、不重复占用。
5. 领件岗 `POST /api/sampling-tasks/{task_id}/receipt` 提交回单（`pass` 或 `defect`），重复提交同一结果返回原回单。
6. 抽中件回单齐了，`GET .../estimate` 才报漏检率，否则返回 `409 receipts_incomplete`。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `closing_ms` | 100–18000 |
| `rebound_deg` | 0–25 |
| `latch_force_n` | 0–200 |
| `baseline` | 0–1 |

调优字段为 `nu`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`domain/sampling.py` 实现分档等概率抽取与加权漏检率估计。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。
- `backend/tests/` 覆盖抽验域逻辑与接口流程；集成测试需要可达的 PostgreSQL（`SAMPLING_TEST_DATABASE_URL`）。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
