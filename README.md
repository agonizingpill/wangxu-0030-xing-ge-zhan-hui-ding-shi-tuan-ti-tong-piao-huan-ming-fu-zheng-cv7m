# 行格 · 展会定时团体通票换名复证

谷纸工艺周的三人入口组按时段接收团体名单。传真报名存在同名和不同写法，主票交还后若换名太晚，闸口容易放行交回者。需要一名陪同者的访客还可能持有有效票但同行人迟到。系统用同团原报名资料生成现场身份核对清单，把换名前交回、主管审证、同行核销结合起来。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl http://127.0.0.1:18609/health
docker compose exec -T backend python -m scripts.seed_demo
docker compose down -v --remove-orphans
```

网关 18609，Python 3.11 FastAPI 19609，PostgreSQL 18109。通过 `/openapi.json` 查看 HTTP API。PostgreSQL 保存事实记录和工作队列，Redis 用于任务进程健康探针，Nginx 转发 JSON 请求。在 `backend` 安装 `requirements.txt` 后可设置 `PROJECT_ID`、`DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 本地启动 API 和 `python -m core.queue_worker`。`SEED_DEMO` 控制合成数据导入。项目许可证见 LICENSE。

| 用户 | 口令 | 任务 |
|---|---|---|
| admin | admin-wangxu-demo | 建定时组、发票、实际核验替换身份 |
| operator | operator-wangxu-demo | 接报名资料、接收交回、发起比对和换名、登记闸口入场 |
| viewer | viewer-wangxu-demo | 查看缺省脱敏名单、候选证据、核销票据 |

## 入场日剧本

1. 09:30 检查 `GRP-RED` 纸桥展，10:00 东门入场。
2. 09:35 接收 `PASS-R1` 原持有人交回见证 `SIGNED-G17`。
3. 09:38 录入替补人的规范化姓名、报名来源、四位联络尾号，排队比对。
4. 09:40 从同团候选选 `VIS-ALT`，同时保留来自异团的同名人员与本团独立。
5. 09:45 主管现场验对 `FIX-G17-44`，确认换名。此时原持有人已无法核销。
6. 09:50 同行者 `VIS-ESC` 在东门先行验证，09:52 替补人在同一闸口核销。任一重复核销失败。

关系权重用 Fellegi–Sunter 对数比，根据 40 对仿真标注按字段估计同人和异人一致率，使用 Laplace 平滑。姓名使用 Unicode 规格化和比对阈值，来源和尾号精确比对。限定候选为同一活动组，低可信候选显式标为建议核验。所有替换均由独立主管检查现场证据。持票状态和跨角色签认见迁移 010、030 与 `domain/transfer.py`、`domain/gate.py`。身份数据均为虚构。

## 传真漏项补问

传真件缺项时先做同团身份比对：空字段一律跳过（不计为不一致），只按已收到的字段计算候选可信度。系统在重算后只就「预期最能区分身份」的一个缺项发起补问，缺项的优先级用候选后验熵的期望下降量（基于原标注样本估计的 Fellegi–Sunter 权重）排序。

- `POST /groups/{group}/inquiries` 录入带空项的传真证据，立即排队重算（`inquiry_recompute`）。
- `GET /inquiries/{id}` 查看会话：已收/缺失字段、当前有效比对、候选、补问列表（不回传任何原始身份值）。
- `GET /inquiries/{id}/progress` 查询补问进度、证据日志和核对结论。
- `POST /questions/{id}/answer` 提交当前问题的答案。同一问题两人同时作答时，先提交成功的唯一答卷生效，后到者收到 409 且留 rejected 记录。
- `POST /inquiries/{id}/corrections` 登记现场更正：只允许更正已采集字段；旧比对立即作废并排队按新世代重算，仍开放的问题作废。
- `POST /manual-reviews/{id}/decision` 主管对人工核对下结论；`GET /manual-reviews/{id}` 查询结论。

会话状态机：`collecting`（仍有补问）→ `ready_supervisor`（仅一名候选过原门槛）或 `manual_review`（无候选过门槛，或问完仍分不清）→ 换名主管验签后 `resolved`。

每次收到补答或更正都使世代 `generation` 加一：旧比对标记 `superseded`，迟到的 worker 旧结论若世代不符会被直接丢弃、不写入。换名只接受当前世代的比对；`superseded` 或被更新结论取代的比对一律拒绝。人工确认的比对只能换给该次核对确认的具体人员。相关表与约束见迁移 040 与 `domain/inquiries.py`、`domain/record_linkage.py`。

