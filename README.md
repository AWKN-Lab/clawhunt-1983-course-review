# clawhunt-1983-course-review

ClawHunt #1983（S6-ACAD-030）样品仓库：会员空间平台课程评价提交接口——资格、时间窗与一人一评。

## 内容

- `src/review.py` — 提交接口服务层：POST / PUT / GET `/api/mini/academy/enrollments/{id}/review` 的纯函数实现，返回 (http_status, body)，规则顺序即契约：认证上下文（AuthContext，否则 401/403）→ 报名存在 → 资格（本人且 completed，否则 403）→ 时间窗（[end_at, end_at + 336 小时]，超期 409 ACAD_REVIEW_WINDOW_CLOSED，课期结束前 409 ACAD_REVIEW_WINDOW_NOT_OPEN）→ 字段校验（否则 400）→ 一人一评（重复 POST 409）→ 敏感词扫描（命中 pending，未命中 visible）→ 发出 academy.review.changed 事件并重算评价汇总。写入与修改在写锁内完成，任一步失败整单回滚。PUT 须带从 GET 读到的 version：缺失 400、过期 409 ACAD_REVIEW_CONFLICT，成功后 version 加 1。
- `src/auth.py` — 可信认证上下文：AuthContext 与 resolve_actor_id，actor_id 只从认证上下文取值，调用者传入的 actor_id 须与上下文一致否则 403，原始字符串 actor_id 一律 401。纯函数接口为模拟边界，未接真实认证服务。
- `src/production.py` — 生产数据库接线参考：reviews 表 DDL 与唯一索引（UNIQUE (enrollment_id)、UNIQUE (user_id, course_id)），事务包裹的写入与修改（insert_review_tx / update_review_tx），唯一冲突返回明确 409，失败回滚，永不静默覆盖。修改用一条条件 UPDATE（WHERE id = :id AND version = :version AND edit_count = 0，version 加 1；rowcount 为 0 即 409 ACAD_REVIEW_CONFLICT），两个并发修改事务只有一个能成功；第二次修改即使带重读的最新 version 也返回 409（M21，一次修改限制是同一原子条件的一部分）。
- `migrations/001_reviews_unique.sql` — 与 production.py 的 DDL 逐字节一致的迁移文件（测试强制一致）。
- `migrations/002_reviews_version.sql` — 乐观锁 version 列（默认 1）的迁移文件，与 production.py 的 VERSION_DDL 逐字节一致（测试强制一致）。
- `src/guard.py` — 各项守卫：资格检查、时间窗检查（[end_at, end_at + 336 小时]，14 天 = 336 小时）、去重检查、修改时间窗检查（24 小时内，时间边界）、字段校验（rating_overall 必填 1–5、可选评分 1–5、comment 至多 300 字、tags 预设短语内多选至多 5 个、is_anonymous 布尔）、敏感词扫描桩、乐观锁版本检查（check_version：缺失或非整数 400，过期 409 ACAD_REVIEW_CONFLICT，已修改过一次 409 ACAD_REVIEW_CONFLICT，即使带最新 version，M21）。
- `src/store.py` — 内存存储：报名、评价、事件日志、汇总重算，带写锁。已声明局限：内存字典不能证明并发唯一约束，生产唯一性靠数据库唯一索引加事务。
- `data/fixtures.json` — 8 条虚构报名（覆盖 completed / absent / enrolled、本人与他人、不同课期），预设标签与样例敏感词。
- `data/sample_outputs/` — 5 个场景的运行结果（正常提交、敏感词 pending、第 15 天 409、25 小时 PUT 409、重复 POST 409）。
- `scripts/generate_samples.py` — 重新生成 5 个场景输出。
- `scripts/mutation_check.py` — 变异自证（8 个变异）。
- `scripts/check_window.py` — 时间窗守卫检查（课期结束前拒绝、整点允许、14 天与 24 小时边界，共 6 个场景）。
- `tests/` — pytest 测试（68 个：每条验收标准至少 1 个测试，另有边界、字段校验、并发与回滚、生产事务、认证上下文、乐观锁冲突测试，以及 M21 一次修改限制的正反例测试、M22 数据库自增测试、M23 真实 SQLAlchemy Session 测试、M24 改后重核计数反例测试）。

## 运行

```bash
bash setup.sh   # pytest + 变异自证 + 时间窗守卫 + MANIFEST 核验
```

预期输出，最后一行：

```
SELFTEST: PASS
```

单项：

```bash
python3 -m pytest -q tests/            # 68 passed
python3 scripts/mutation_check.py      # MUTATION CHECK: PASS (8/8 caught)
python3 scripts/check_window.py        # WINDOW CHECK: PASS (6/6 cases)
python3 scripts/generate_samples.py    # 重新生成 5 个场景输出
```

Python 3.11+。若本机没有带 pytest 的解释器，`setup.sh` 会建 `.venv` 并安装 `requirements.txt`（pytest 与 SQLAlchemy）。

## 规则（与任务原文一致）

- 资格：只有本人且学习记录为 completed 的报名可以评价；absent 状态提交返回 403；非本人提交返回 403；未完成（enrolled）提交返回 403。actor_id 只从可信认证上下文（AuthContext）取值，调用者传入的 actor_id 与上下文不一致返回 403 ACAD_REVIEW_ACTOR_MISMATCH，未认证返回 401，原始字符串 actor_id 一律拒绝。
- 时间窗：课期 end_at 起 336 小时（14 天）内可提交，窗口为 [end_at, end_at + 336 小时]，两端含整点；课期结束前提交返回 409 与错误码 ACAD_REVIEW_WINDOW_NOT_OPEN；第 15 天提交返回 409 与错误码 ACAD_REVIEW_WINDOW_CLOSED；边界为 end_at + 336 小时整点（含）可提交，之后一秒即超期。
- 一人一评：一次报名只能评价一次，重复 POST 返回 409 ACAD_REVIEW_ALREADY_EXISTS。样品内用写锁保证检查与写入串行，失败回滚；生产靠 reviews 表唯一索引 UNIQUE (enrollment_id) 与 UNIQUE (user_id, course_id) 加事务兜底，冲突返回明确 409，永不静默覆盖。内存字典本身不能证明并发唯一约束。
- 修改：提交后 24 小时内可用 PUT 修改一次，之后只读；25 小时后 PUT 返回 409；第二次 PUT 返回 409 ACAD_REVIEW_CONFLICT，即使带从 GET 重读的最新 version 也一样（M21：一次修改限制与版本条件是同一原子条件）；24 小时整点（含）可修改。PUT 请求体须带 version（从 GET 读到的当前版本）：缺失或非整数返回 400，过期版本返回 409 ACAD_REVIEW_CONFLICT、原评价不动；修改成功后 version 加 1、edit_count 变 1。并发修改同一评价时恰一个成功，另一个 409。
- 请求字段：rating_overall 必填 1–5；rating_content、rating_instructor、rating_organization 可选 1–5；comment 至多 300 字；tags 预设短语内多选，至多 5 个，不重复；is_anonymous 布尔。
- 敏感词过滤：comment 经过平台敏感词过滤，命中时 status=pending 等待人工审核，未命中为 visible；修改后重新扫描；pending 的评价不计入汇总。
- 事件与汇总：提交或修改后发出 academy.review.changed 事件，触发评价汇总重算；汇总只计 visible 的评价。

## 生产接线点

- FastAPI 路由：把 `submit_review` / `update_review` / `get_review` 接到 POST / PUT / GET `/api/mini/academy/enrollments/{id}/review`；路由依赖平台认证（session / JWT）生成 AuthContext 后传入服务层，请求体里的 actor_id 如与上下文不一致即 403 ACAD_REVIEW_ACTOR_MISMATCH；ReviewError 的 status / code / message 直接映射为 HTTP 响应。
- 认证：纯函数接口为模拟边界，未接真实认证服务；生产由 FastAPI 认证依赖生成 AuthContext，actor_id 不再由调用者任意传入。
- 数据库：报名读 enrollments 表（status、user_id、course end_at），评价写 reviews 表；一人一评用 enrollment_id 唯一约束兜底，并发重复提交由数据库约束拦截。生产建表与唯一索引见 migrations/001_reviews_unique.sql（UNIQUE (enrollment_id)、UNIQUE (user_id, course_id)）；提交与修改各包在一个事务里（见 src/production.py 的 insert_review_tx / update_review_tx），唯一冲突返回明确 409，失败回滚，永不静默覆盖。并发修改用乐观锁：reviews 表加 version 列（migrations/002_reviews_version.sql，默认 1），修改是一条条件 UPDATE（WHERE id = :id AND version = :version AND edit_count = 0，version 加 1，M21），rowcount 为 0 即 409 ACAD_REVIEW_CONFLICT、回滚、原评价不动；第二次修改即使带最新 version 也一样被拒；样品内同一规则由 guard.check_version 执行，GET 返回当前 version，PUT 须带上它。
- 敏感词过滤桩：`guard.SENSITIVE_WORDS` 是样例词表，生产替换为平台敏感词服务调用；过滤结果只决定 status，不改写 comment 原文。
- 事件：`store.emit_changed` 是内存事件记录，生产替换为真实事件总线投递；汇总重算接评价汇总任务。
- 依赖 S3-MINI（会员小程序 v1）的报名与课期读取先用接口桩，README 之外的对接点：报名状态 absent 的判定口径、课期 end_at 的时区口径、评价汇总重算的触发方式，以核心团队确认为准。
- 技术约定遵循平台统一约定：后端 Python 3.11+、FastAPI、SQLAlchemy 2、Alembic、PostgreSQL 16，业务表含统一公共字段，配置与密钥只从环境变量读取，不引入向境外发送数据的第三方 SDK。全部数据虚构，AI 不计算金额。
