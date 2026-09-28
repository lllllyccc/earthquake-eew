---
feature: account-system
status: delivered
updated: 2026-02-14
branch: feat/account-system
commits: 504c8e6..1a1fffa
---

# 账号机制与开发者后台（多租户公共服务）

## Report

**What was built** — 单实例多租户公共服务：邀请码注册 + 邮箱/密码（PBKDF2 200k）+ 会话 Cookie；SQLite 五表（users/sessions/invite_codes/strategies/app_settings）；游客只读公开内容，登录用户管理本人策略并使用算法实验室，开发者 admin 具备用户治理、邀请码、系统状态与引擎参数热改。旧 `config.json` 策略经全成全败事务迁入 admin 并备份；`ws_server`/`status_reporter` 优先直读 SQLite；内部接口（`/api/config`、`/api/ws_status`）改为回环 + `X-EEW-Internal-Token` 双检，防同机反代泄露 Bark 密钥。前端含登录/注册/个人策略/管理后台。

**Verification** — `python -m unittest tests.test_account tests.test_account_http tests.test_account_migrate`（22 PASS）；`python tests/regression.py`（全过）；`python tests/regression_wide.py`（全过）。独立审查两轮：critical（迁移丢配置、注册竞态）与 major（限速绕过、status 断链、GET 状态变更、内部接口鉴权）已修复并复审确认。

**Journey log** — 1) 环境禁止 `git worktree add`，改在主检出开 `feat/account-system` 分支（非默认 worktree）。2) 首版迁移用「库中已有策略」当完成标记，部分失败会丢 config.json，改为 `legacy_config_migrated` 标记 + 原子批量插入。3) 注册先建用户后占邀请码存在并发孤儿账号，改为 `BEGIN IMMEDIATE` 事务。4) 仅靠 `request.client.host` 回环无法防同机反代，补内部令牌。5) 测试模块共享 `db` 连接导致串测，增加 `db.rebind()`。

## [S1] Problem

项目此前是单人自用的地震预警面板：`monitor.py` 提供 FastAPI 控制台与策略管理，配置写在全局 `config.json`，无任何鉴权（DEPLOY.md 仅靠防火墙限制 8090 端口）。现在要作为**公共项目**对外开放，任何人可注册使用自己的监控/推送策略；同时开发者（项目所有者）需要独立的管理后台，用于用户治理、邀请码发放与全局参数热调整。缺少账号体系与数据隔离时，无法安全地把实例暴露到公网。

## [S2] Design

### [S2.1] 产品形态与角色

单实例**多租户公共服务**（非纯开源自托管优先）。三种主体：

| 主体 | 能力 |
|---|---|
| 游客 | 只读公开内容：最近地震、地图、论文、公开事件详情 |
| 登录用户 | 管理**自己的**监控策略与 Bark 推送、算法实验室（单点/网格/候选）、对自己的策略做推送测试 |
| 管理员（开发者） | 用户列表/封禁/解封/重置密码、邀请码生成与回收、系统状态与指标、全局配置（引擎参数）热修改 |

第一期唯一管理员为开发者本人；`users.role ∈ {user, admin}`，`users.status ∈ {active, banned}`。

### [S2.2] 注册与登录

- **邀请码注册**：注册需有效未使用邀请码 + 邮箱 + 密码。邀请码由管理员在后台生成，一次性、可设过期时间（默认 7 天）。
- 登录：邮箱 + 密码 → 服务端会话 Cookie（`eew_session`，HttpOnly、SameSite=Lax、Secure 由反代/HTTPS 决定）。
- 密码存储：`hashlib.pbkdf2_hmac('sha256', …)`，随机 16 字节盐，迭代 200_000，常量时间比较（`hmac.compare_digest`）。不引入第三方哈希库。
- 会话：随机 32 字节 token（`secrets.token_urlsafe`），存 SQLite `sessions` 表，过期默认 30 天，可续期；登出删除。绑定 `user_id`、创建时间、过期时间、可选 UA。
- 登录/注册接口做简单失败计数（同 IP 或同邮箱连续失败 5 次后拒绝 60s），防爆破。

### [S2.3] 数据模型（SQLite）

路径：运行目录下 `data/app.db`（可用 `EEW_DB_PATH` 覆盖）。使用标准库 `sqlite3`，WAL 模式；多线程下每线程独立连接或全局锁串行写。

```sql
users(
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  display_name TEXT DEFAULT '',
  role TEXT NOT NULL DEFAULT 'user',      -- user | admin
  status TEXT NOT NULL DEFAULT 'active',  -- active | banned
  created_at TEXT NOT NULL,
  last_login_at TEXT
)

sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
)

invite_codes(
  code TEXT PRIMARY KEY,
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_by INTEGER REFERENCES users(id),
  used_at TEXT
)

strategies(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT DEFAULT '',
  lat REAL NOT NULL,
  lng REAL NOT NULL,
  min_intensity REAL NOT NULL,
  max_intensity REAL NOT NULL,
  max_distance REAL NOT NULL,
  sound TEXT NOT NULL,
  call TEXT NOT NULL,
  push_url TEXT NOT NULL,          -- Bark，仅本人与管理员可见
  panel_url TEXT DEFAULT '',
  eqlist_fallback TEXT DEFAULT 'off',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
)

app_settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL               -- JSON 编码
)
```

- 监控策略从全局 `config.json` 迁入 `strategies` 表并挂到 `user_id`；原 `CONFIG` 列表语义由「全库活跃策略」替代（预警线程仍全局处理事件，触发时遍历全部 `status=active` 用户的策略）。
- `app_settings` 存放引擎/全局参数（如 `engine_config` 的可热改子集），管理员写入后对运行中进程生效（内存缓存 + 保存后 reload 钩子）。
- 地震事件日志仍用现有 JSON 文件（全局共享只读展示）；不按用户拆分。策略命中明细写入事件记录时保留 `user_id`/`strategy_id`，公开接口默认脱敏（不暴露 `push_url`、邮箱）。

### [S2.4] HTTP 面

**公开（无需登录）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | SPA 壳（公开页签：地震/地图/论文） |
| GET | `/api/events` | 最近地震（策略明细脱敏，不含 push_url） |
| GET | `/api/map_data` | 地震点；设备点仅登录后返回自己的 |
| GET | `/api/paper/*`、`/api/reports/*` | 论文与报告 |
| GET | `/event` | 事件详情页（脱敏） |
| GET | `/api/status` | 服务健康摘要（不含策略与密钥） |
| GET/POST | `/api/auth/login`、`/api/auth/register`、`/api/auth/logout`、`/api/auth/me` | 会话生命周期 |

**用户（需登录）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST/PUT/DELETE | `/api/strategies`、`/api/strategies/{id}` | 仅本人策略 CRUD（替代 `/add` `/update/{id}` `/delete/{id}`） |
| POST | `/api/strategies/{id}/test` | 对本人策略发测试推送 |
| GET | `/api/engine/*`、`/api/intensity_grid` | 算法实验室 |
| GET | `/api/my/events` | 与本人策略相关的事件命中（可选增强，若时间紧可复用 `/api/events` + 过滤参数） |

**管理员（需 `role=admin`）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/admin/users` | 用户列表（邮箱、角色、状态、策略数、注册时间） |
| POST | `/api/admin/users/{id}/ban` / `unban` | 封禁后会话立即失效，策略暂停触发 |
| POST | `/api/admin/users/{id}/reset_password` | 随机临时密码返回一次 |
| GET/POST | `/api/admin/invite-codes` | 列表 / 生成（可设有效期） |
| POST | `/api/admin/invite-codes/{code}/revoke` | 作废未使用邀请码 |
| GET | `/api/admin/system` | 指标、数据源、推送/引擎延迟（复用现有 `_metrics`） |
| GET/PUT | `/api/admin/settings` | 全局配置读/热改（写 `app_settings` 并触发引擎 reload） |

旧表单接口 `/add` `/update/{loc_id}` `/delete/{loc_id}` `/test/{loc_id}`：已删除，前端统一走 `/api/strategies*` JSON API。

状态变更接口均为 POST（含 `/api/push_status`）。`/api/config` 与 `/api/ws_status` 仅供本机采集进程使用：回环来源 **且** 请求头 `X-EEW-Internal-Token`（`EEW_INTERNAL_TOKEN` 或 `data/internal_token`）。

### [S2.5] 前端

- 登录 / 注册（含邀请码）页面；未登录访问管理功能时跳转登录。
- 策略管理改为按当前用户调用 `/api/strategies*`；地图设备层仅显示本人策略。
- 新增「管理」导航（仅 admin 可见）：用户、邀请码、系统状态、全局配置。
- 公开页签不展示策略配置入口。

### [S2.6] 安全边界

- 所有写接口校验会话；对象级鉴权（策略必须 `user_id == current_user` 或 admin）。
- `push_url`（Bark token）仅在本人策略详情与管理员用户策略查看中返回，公开/他人视图一律省略。
- 登出、封禁、改密后旧会话失效（封禁与改密清空该用户 sessions）。
- Cookie 为 HttpOnly；生产 HTTPS 时 `Secure`（由 `EEW_SECURE_COOKIE=1` 控制）。
- 不实现 CSRF token：写接口统一 JSON + SameSite=Lax Cookie，且不使用 GET 做状态变更（删除旧 GET delete）。

### [S2.7] 迁移与首次启动

1. 启动时若 `users` 表不存在则建表。
2. 若尚无 admin：读取环境变量 `EEW_ADMIN_EMAIL` / `EEW_ADMIN_PASSWORD` 创建；皆缺则生成随机临时管理员并写入日志（便于首次登录后改密）。
3. 若存在旧 `config.json` 且 `app_settings.legacy_config_migrated` 未置位：将全部策略**原子**迁入 admin（全成全败），成功后原文件改名 `config.json.migrated`；失败保留 `config.json` 供重试。
4. 预警/采集/状态上报改为从 DB 读取活跃策略（内存短缓存），`save_config` 弃用。

### [S2.8] 测试边界

- 单测（stdlib `unittest` 或项目现有风格）：密码哈希/校验、会话过期、邀请码一次性与过期、策略归属鉴权、封禁后 401、管理员路由 403、公开接口不含 push_url、旧 config 迁移。
- 回归：现有 `tests/regression.py`、`tests/regression_wide.py` 不得被策略存储改动破坏（引擎层接口不变）。
- 不测真实 Bark 网络推送（可 mock HTTP）。

## [S3] Out of Scope

- 邮箱验证 / 找回密码邮件（邀请码制下第一期不做）
- OAuth / 第三方登录 / 双因素
- 按用户配额、计费、用量审计流水
- PostgreSQL、多实例水平扩展
- 独立移动 App、开放 API Key 给第三方
- 将地震事件数据按租户隔离（事件源全局共享）
- 风格/License/文档全面开源化（可另开任务）

## Tasks

- [x] T1: SQLite 数据层与建表/迁移（users/sessions/invite_codes/strategies/app_settings + 旧 config 迁移） — acceptance: 空库首次启动自动建表并创建 admin；旧 config.json 策略迁入 strategies 且文件改名备份 (covers: S2.3, S2.7)
- [x] T2: 密码与会话模块（PBKDF2、登录/注册/登出、中间件注入 current_user） — acceptance: 注册需有效邀请码；登录后受保护接口可访问，登出后 401；封禁用户立即 401 (covers: S2.2, S2.6; depends: T1)
- [x] T3: 策略 API 按用户隔离并移除旧表单路由 — acceptance: 用户仅能 CRUD 本人策略；他人/游客对策略写操作 401/403；GET 响应隐藏他人 push_url (covers: S2.4, S2.6; depends: T2)
- [x] T4: 管理员 API（用户治理、邀请码、系统状态、全局配置热改） — acceptance: 非 admin 调用管理路由 403；封禁/解封/重置密码/邀请码生成/作废可用；PUT settings 后引擎参数读取为新值 (covers: S2.4, S2.1; depends: T2)
- [x] T5: 预警触发改为读 DB 全量活跃策略 — acceptance: 新建用户策略后无需重启即可参与触发；banned 用户策略不触发；现有回归测试通过 (covers: S2.3, S2.7; depends: T3)
- [x] T6: 前端登录/注册/个人策略页与管理员后台页 — acceptance: 浏览器可走通注册→登录→增删策略→登出；admin 可见管理页且 guest 不可见 (covers: S2.5; depends: T3, T4)
- [x] T7: 单测补齐与回归/手工验证 — acceptance: 新增鉴权/迁移/归属单测全部通过；regression 与 regression_wide 通过或仅存 PRE-EXISTING 失败 (covers: S2.8; depends: T5, T6)
