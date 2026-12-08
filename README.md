# 窗羽 · 建筑窗格鸟撞改造复勘

兰渡图书馆物业组有 2 名设施主管、3 名巡查员和一组外聘档案审计员。巡查员用 `东楼鸟撞路线表.csv` 记编号和发现数，物业用工单系统记录防撞贴膜和完工回执。跨日未填的巡查行容易被当成零事故，反射强的窗格无法按同等巡查工作量比较，施工前后天气不同也会影响人工复勘。窗羽接收分窗测量、巡查证据和施工回执，输出改造前的排查建议及带原始路线编号的复勘证据。演示数据由合成观测构成，输出服务于馆内排查。

## 快速启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://localhost:18438/health
# 可选：播种“东楼下一面西窗”两类措施翻转演示（每类两张以上改造单、含队列排除与证据不足单）
docker compose exec -T backend python -m scripts.seed_measure_compare
# 可选：运行端到端测试（需可用的 PostgreSQL，设置 TEST_DATABASE_URL 或 DATABASE_URL）
docker compose exec -T backend python -m pytest tests/ -q
```

- HTTP 网关 18438、FastAPI 19438、PostgreSQL 17938。接口定义在 `/openapi.json`。
- 五服务使用 Nginx、FastAPI、Python worker、PostgreSQL、Redis，模型使用 scikit-learn。网关只提供 API 代理。
- 源码由 `backend/domain/` 的业务模块、`backend/migrations/` 的事实表和 `backend/core/` 的平台接口组成。
- 完成 Compose 数据库和 Redis 配置后，本地可安装 `backend/requirements.txt`，设置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID`、`JWT_SECRET`，从 `backend` 分别运行 `uvicorn main:app` 及 `python -m core.queue_worker`。非演示部署使用独立密码并关闭 `SEED_DEMO`。
- 演示播种提供兰渡图书馆东楼、3 块窗格、270 条参考巡查及 3 个演示账号。自然键保持幂等，用户完成的巡查不受重复播种影响。
- 采用 MIT License。

| 角色 | 演示账号 / 密码 | 工作入口 |
|---|---|---|
| 主管 | `admin / admin-wangxu-demo` | 登记建筑、录入参考样本、独立签署复勘 |
| 巡查员 | `operator / operator-wangxu-demo` | 测量窗格、录巡测、申请筛查、选择对照窗并登记实际安装 |
| 审计员 | `viewer / viewer-wangxu-demo` | 核对路线、在场证据、模型快照和已签报告 |

登录后在 API 请求头提供 JWT Bearer。写操作按角色授权并入审计日志。业务日以建筑时区计算，输入日期用 ISO 格式。

## 示例剧本

1. 08:00 登记兰渡图书馆东楼 `LAN-EAST`，使用已有的东面镜面窗 `LAN-E13`（反射 0.76、3.7 平方米），与同外立面窗 `LAN-E14`（反射 0.73、3.9 平方米）比较。
2. 08:20 为 E13 提交每期搜索 360 分钟的风险估计。worker 在 270 条参考巡查上拟合，返回预测观察数和归一化指标。
3. 09:00 创建外侧图案改造单。对照窗必须同楼同向、同材质，反射差不超过 0.20 且面积比例至少 75%。
4. 施工前 21 天内分别完成三个不同日期的路线轮次。每个轮次对两块窗各巡查 20 分钟并完整覆盖，观察零起也显式填 0。
5. 施工当日 15:30 填实际施工日和 `LAN-INSTALL-13` 回执号。没有安装记录时禁止签复勘。
6. 施工后 21 天内在对应时段和天气下复查两窗。只补目标窗、漏查相邻的 E14 时，复勘拒绝并提示需要至少三组配对巡查日。
7. 17:05 追加缺失对照记录后，设施主管对完整覆盖的路线执行复勘签署。交接材料包含改造单、每个前后轮次及两组观察率。
8. 次日审计员核对 `GET /retrofits/{code}/follow-up`，复查处理为 `close_out` 或 `follow_up`，同一改造单只保留一张已签报告。
9. 西楼下一面 west/mirror 窗 `LAN-W09` 选策：审计员调用 `GET /panes/LAN-W09/measure-comparison`，核对队列只含同楼同向同玻璃单据、每类至少两张单；默认逐单等权推荐 `exterior_pattern`，加 `?weighting=patrol_volume` 则按巡查量加权改荐 `external_screen`，响应内可逐单回查效应、权重与依据；主管用 `POST /panes/LAN-W09/measure-recommendations` 固化采用依据。已签单的晚到巡查修改返回 409，旧签报可经 `/follow-up/history` 与版本恢复接口找回；未签单的晚到更正经 `PUT /rounds/{code}/observations/{pane}` 写入并在比较中实时体现。

## 模型和复勘口径

训练特征为窗格反射率、绿植距离、计划巡查分钟数及玻璃材质独热编码。Poisson 损失的直方图梯度提升估计预期观察数，约束反射率及巡查量单调递增、距离单调递减。请求时间应在相同材质的历史巡查时长范围内。各类别至少 8 例、总体至少 48 例。样本按记录号排序并记录 SHA-256。观察率为预计次数除以分钟再乘 100，达到每 100 分钟 0.50 起列为优先排查。

同轮两窗须各覆盖至少 50%，有效分钟数为巡查分钟乘覆盖比例，各至少 12 分钟。施工当天剔除。跨前后窗口的配对要求对应时段与天气一致，且目标和对照的有效工作量分别相差不超过较大值的 25%。确定性最大匹配选出尽量多的配对巡查日，每天最多贡献一个时段，优先选有效覆盖较高的轮次。每侧须包含至少 3 个不同巡查日，目标和对照各累计至少 60 个有效分钟。签署报告计算目标前后观察率差减去对照前后观察率差，负值为 `close_out`，其余为 `follow_up`。

玻璃材质和朝向枚举见 `catalog.py` 与馆窗迁移。巡查时段与天气见 `patrols.py` 和巡查迁移。措施枚举见 `retrofits.py` 与改造迁移。改造单状态 `planned`、`installed`、`certified` 由安装回执和签署结果导出。安装登记人与复勘签署人独立。建筑行锁协调巡查录入、安装证据和签署以固定报告当时的覆盖范围。

## 措施比较与西窗选策

东楼为下一面西窗选防撞措施时，复勘证据来自多张历史改造单。窗格面积与巡查工作量差异很大，直接合并原始鸟数会被一两扇大窗带偏，因此比较接口只使用**每张改造单自身的效应**（签署报告中的双重差分观察率差，已是每 100 有效分钟口径），不合并原始鸟数。

- `GET /panes/{pane_code}/measure-comparison`（别名 `GET /buildings/{code}/measure-comparison?target_pane=...`、`GET /measure-comparisons?target_pane=...`、`GET /retrofits/measure-comparison?target_pane=...`，任意登录角色可读）。
  - 队列只收与目标窗**同楼、同朝向、同玻璃材质**的改造单（按改造单目标窗匹配；单内对照窗本就满足同立面同材质等可比条件）。
  - 每种措施至少有 **2 张不同改造单且各有当前效应**才进入推荐；不足时该组 `eligible=false`，若合格措施类别少于两类，顶层 `status="insufficient_evidence"`、`recommendation=null`，并在 `evidence_gaps` 逐条明说缺什么。
  - 响应同时给出两种聚合，结论可能翻转：`weightings.equal_order` 为**逐单等权**算术平均；`weightings.patrol_volume` 为**按实际巡查量加权**，权重取各单当前报告 `metrics` 中施工前后 × 目标/对照四格的有效巡查分钟之和（`patrol_volume.weights` 暴露每单分钟数与权重份额，可用载荷重算）。效应越负表示撞窗下降越多，排序取最小者；`method_divergence` 标明两种口径是否推荐不同措施。
  - 查询参数 `weighting=equal_order|patrol_volume`（默认 `equal_order`）决定顶层 `recommendation` 采用哪一口径及其 `adoption_basis`；`measures=exterior_pattern,external_screen` 可限定比较措施。
  - `measures[].orders[]` 回查每张所用改造单：单号、状态、目标/对照窗、`current_effect`、来源（`signed_report` 或未签已装单的 `live_preview`）、报告版本、签署人/时间、巡查量分解、完整 `metrics` 与配对轮次，以及 `/retrofits/{code}`、`/retrofits/{code}/follow-up`、`/retrofits/{code}/follow-up/history` 链接；`adoption_basis.lineage` 汇总采用依据所涉全部单据。
- `POST /panes/{pane_code}/measure-recommendations`（operator/admin）把当时的队列、双口径结果、推荐与依据固化为快照；`GET /panes/{pane_code}/measure-recommendations` 列历史，`GET /measure-recommendations/{id}` 回查整份快照。

演示脚本 `python -m scripts.seed_measure_compare` 在 `LAN-EAST` 播种目标西窗 `LAN-W09`（west/mirror）与 7 张单：`exterior_pattern` 两张（大窗高量弱效应 WP01、小窗低量强效应 WP02）、`external_screen` 两张（大窗高量强效应 WS01、小窗低量中等 WS02）、`opaque_panel` 仅一张（门槛不达标），另有 west/clear 与 east/mirror 两张应被队列排除的单。构造数据下等权推荐 `exterior_pattern`（-2.667 对 -1.500），巡查量加权推荐 `external_screen`（-1.389 对 -1.111），并给出证据缺口。

### 晚到巡查与已签报告保护

- 晚到/更正巡查记录走 `PUT /rounds/{code}/observations/{pane_code}`（operator/admin），按 `(round_code,pane_code)` upsert；原有 `POST /rounds/{code}/observations` 同样经过校验。
- 写入前检查该观测所属轮次日期是否落在某张**已签署**改造单的 ±21 天证据窗口且该窗是其目标/对照窗；命中则返回 `409` 并列出单号——**晚到记录只能更新未签单**（`planned`/`installed` 均可，比较接口对未签已装单实时计算当前效应）。已签单的巡查数据因此不会被晚到记录改写。
- 签报改为版本留痕：`followup_reports` 仍每单一行当前报告（旧接口形状不变，新增 `report_version`），每次签署在 `followup_report_versions` 追加不可变快照。`GET /retrofits/{code}/follow-up/history` 列全部版本，`GET /retrofits/{code}/follow-up/versions/{version}` 取单版全文，`POST /retrofits/{code}/follow-up/versions/{version}/restore`（admin）把指定归档版本恢复为当前报告（台账不删改，恢复动作入审计）。已 `certified` 的单再次调用签署仍返回 409，不能经签署接口覆盖。

## 目录结构

```text
├── backend/                    FastAPI 应用、业务处理和后台任务
│   ├── main.py                 应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile              构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt        Python 依赖清单
│   ├── core/                   运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py           读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py      登录和身份查询接口
│   │   ├── jobs.py             后台任务入队与状态查询
│   │   └── queue_worker.py     从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/                 窗格巡查、鸟撞风险筛查、防撞改造与复勘
│   │   ├── routes.py           业务 API 的路由入口
│   │   ├── patrols.py          保存鸟撞巡查及实际观测（含已签单证据冻结守卫）
│   │   ├── risk_model.py       计算分窗鸟撞风险建议
│   │   ├── matched_patrols.py  匹配可对照的改造前后巡查记录
│   │   ├── reports.py          汇总改造复勘、版本留痕与原始巡查证据
│   │   ├── measure_comparison.py  同朝向同玻璃跨单比较、双权重聚合与推荐快照
│   │   ├── comparison_routes.py  措施比较与推荐快照 API
│   │   ├── tasks.py            为 worker 注册本项目的异步任务
│   │   └── seed.py             准备业务演示数据
│   ├── migrations/             按编号执行的 PostgreSQL 迁移，覆盖窗格、巡查证据、风险筛查、改造复勘与比较留痕
│   │   ├── 001_core.sql        创建账号、审计事件和任务队列表
│   │   └── 050_measure_comparison.sql  签报版本台账与措施推荐快照表
│   ├── scripts/                演示环境初始化命令
│   │   ├── seed_demo.py        初始化演示账号并导入业务样例
│   │   └── seed_measure_compare.py  播种西窗两类措施等权/加权翻转场景
│   └── tests/                  pytest 端到端测试（真实 uvicorn + HTTP，自带场景构造）
├── gateway/                    Nginx 网关配置
│   └── default.conf            转发 HTTP 请求到 API，并限制登录频率
├── .env.example                本地启动所需的环境变量示例
└── docker-compose.yml          编排网关、API、worker、PostgreSQL 与 Redis
```
