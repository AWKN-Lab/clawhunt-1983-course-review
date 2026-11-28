# clawhunt-1983-course-review

ClawHunt #1983（S6-ACAD-030）样品仓库：会员空间平台课程评价提交接口——资格、时间窗与一人一评。

## 内容

- `src/review.py` — 提交接口服务层：POST / PUT / GET `/api/mini/academy/enrollments/{id}/review` 的纯函数实现，返回 (http_status, body)，规则顺序即契约：报名存在 → 资格（本人且 completed，否则 403）→ 时间窗（end_at 起 14 天，超期 409 ACAD_REVIEW_WINDOW_CLOSED）→ 字段校验（否则 400）→ 一人一评（重复 POST 409）→ 敏感词扫描（命中 pending，未命中 visible）→ 发出 academy.review.changed 事件并重算评价汇总。
- `src/guard.py` — 各项守卫：资格检查、时间窗检查、去重检查、修改时间窗检查（24 小时内一次）、字段校验（rating_overall 必填 1–5、可选评分 1–5、comment 至多 300 字、tags 预设短语内多选至多 5 个、is_anonymous 布尔）、敏感词扫描桩。
- `src/store.py` — 内存存储：报名、评价、事件日志、汇总重算。
- `data/fixtures.json` — 8 条虚构报名（覆盖 completed / absent / enrolled、本人与他人、不同课期），预设标签与样例敏感词。
- `data/sample_outputs/` — 5 个场景的运行结果（正常提交、敏感词 pending、第 15 天 409、25 小时 PUT 409、重复 POST 409）。
- `scripts/generate_samples.py` — 重新生成 5 个场景输出。
- `scripts/mutation_check.py` — 变异自证（8 个变异）。
- `scripts/check_window.py` — 时间窗守卫检查（14 天与 24 小时边界）。
- `tests/` — pytest 测试（每条验收标准至少 1 个测试，另有边界与字段校验测试）。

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
python3 -m pytest -q tests/            # 32 passed
python3 scripts/mutation_check.py      # MUTATION CHECK: PASS (8/8 caught)
python3 scripts/check_window.py        # WINDOW CHECK: PASS (4/4 cases)
python3 scripts/generate_samples.py    # 重新生成 5 个场景输出
```

Python 3.11+。若本机没有带 pytest 的解释器，`setup.sh` 会建 `.venv` 并安装 `requirements.txt`（只有 pytest）。

## 规则（与任务原文一致）

- 资格：只有本人且学习记录为 completed 的报名可以评价；absent 状态提交返回 403；非本人提交返回 403；未完成（enrolled）提交返回 403。
- 时间窗：课期 end_at 起 14 天内可提交；第 15 天提交返回 409 与错误码 ACAD_REVIEW_WINDOW_CLOSED；边界为 end_at + 14 天整点（含）可提交，之后一秒即超期。
- 一人一评：一次报名只能评价一次，重复 POST 返回 409 ACAD_REVIEW_ALREADY_EXISTS。
- 修改：提交后 24 小时内可用 PUT 修改一次，之后只读；25 小时后 PUT 返回 409；第二次 PUT 返回 409 ACAD_REVIEW_ALREADY_EDITED；24 小时整点（含）可修改。
- 请求字段：rating_overall 必填 1–5；rating_content、rating_instructor、rating_organization 可选 1–5；comment 至多 300 字；tags 预设短语内多选，至多 5 个，不重复；is_anonymous 布尔。
- 敏感词过滤：comment 经过平台敏感词过滤，命中时 status=pending 等待人工审核，未命中为 visible；修改后重新扫描；pending 的评价不计入汇总。
- 事件与汇总：提交或修改后发出 academy.review.changed 事件，触发评价汇总重算；汇总只计 visible 的评价。

## 生产接线点

- FastAPI 路由：把 `submit_review` / `update_review` / `get_review` 接到 POST / PUT / GET `/api/mini/academy/enrollments/{id}/review`；ReviewError 的 status / code / message 直接映射为 HTTP 响应。
- 数据库：报名读 enrollments 表（status、user_id、course end_at），评价写 reviews 表；一人一评用 enrollment_id 唯一约束兜底，并发重复提交由数据库约束拦截。
- 敏感词过滤桩：`guard.SENSITIVE_WORDS` 是样例词表，生产替换为平台敏感词服务调用；过滤结果只决定 status，不改写 comment 原文。
- 事件：`store.emit_changed` 是内存事件记录，生产替换为真实事件总线投递；汇总重算接评价汇总任务。
- 依赖 S3-MINI（会员小程序 v1）的报名与课期读取先用接口桩，README 之外的对接点：报名状态 absent 的判定口径、课期 end_at 的时区口径、评价汇总重算的触发方式，以核心团队确认为准。
- 技术约定遵循平台统一约定：后端 Python 3.11+、FastAPI、SQLAlchemy 2、Alembic、PostgreSQL 16，业务表含统一公共字段，配置与密钥只从环境变量读取，不引入向境外发送数据的第三方 SDK。全部数据虚构，AI 不计算金额。
