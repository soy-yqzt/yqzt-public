# 舆情侦探 · 公网部署包

本目录是「舆情侦探」当前版本的自包含部署包，包含完整代码、静态页面、规则引擎、平台在线探测、管理后台，以及截至 **2026-12-09** 的现有数据快照。

数据快照：49 个实体、242 条舆情事件、354 篇文档、294 条平台在线状态、220 条 AI 任务、4 条热搜提示。

---

## 1. 服务器要求

- Linux（x86_64 / arm64 均可）
- Docker Engine 24+ 与 Docker Compose v2
- 建议至少 1 vCPU / 1 GB 内存 / 5 GB 可用磁盘
- 公网访问需放行 **80、443** 端口
- 服务器需能访问外网 HTTPS（用于热搜抓取、舆情搜索、六个平台在线探测）

检查环境：

```bash
docker --version
docker compose version
```

---

## 2. 快速部署（IP 访问）

```bash
unzip yqzt-public-3.1.0-20261209.zip
cd yqzt-public

chmod +x deploy.sh scripts/init-env.sh
./deploy.sh
```

`deploy.sh` 会：

1. 若无 `.env`，自动生成随机 `ADMIN_TOKEN` 并打印；
2. 构建镜像；
3. 启动应用与 Caddy 反向代理；
4. 输出容器状态。

随后访问：

```
http://服务器公网IP/
```

管理后台：

```
http://服务器公网IP/admin
```

首次进入需要管理员令牌，令牌在 `.env` 的 `ADMIN_TOKEN` 中，或由 `scripts/init-env.sh` 生成时打印。

---

## 2.1 Render 一键部署（免费）

包内已包含 `render.yaml`，可直接用 Render Blueprint 创建免费 Web 服务 + 免费 PostgreSQL。

1. 把本目录推送到 GitHub 仓库（不要提交 `.env`、`.venv`）。
2. 打开 https://dashboard.render.com/blueprints → **New Blueprint Instance** → 选择该仓库。
3. Render 会读取 `render.yaml` 并自动：
   - 用 `Dockerfile` 构建镜像；
   - 创建免费 PostgreSQL，并通过 `DATABASE_URL` 注入；
   - 首次启动且数据库为空时，自动从镜像内 `data/yqzt.db` 导入快照；
   - 生成随机 `ADMIN_TOKEN`；
   - 使用 `/api/health` 做健康检查；
   - 在 Singapore 区域创建免费实例。
4. 部署完成后访问 `https://<服务名>.onrender.com`，管理后台为 `/admin`。
5. 管理员令牌在 Render 控制台的 **Environment** 中查看。

注意事项：

- 免费 Web 实例 15 分钟无访问会休眠，首次访问需要等待冷启动。
- 数据存储在 PostgreSQL，重新部署或重启不会丢失。
- Render 免费 PostgreSQL 容量 1 GB，创建 30 天后过期；到期前升级实例，或按 2.2 节把 `DATABASE_URL` 换成 Neon 等长期免费的 PostgreSQL。
- 如需把本地 SQLite 数据迁移到任意外部 PostgreSQL：

```bash
DATABASE_URL='postgresql://user:pass@host:5432/db' \
  .venv/bin/python scripts/migrate_to_postgres.py --source data/yqzt.db --clear
```

- 如需 AI 直连，部署后在管理后台「AI 接入」填写 Base URL、模型与 Key，或通过 Render 环境变量配置 `AI_MODE=api`、`AI_API_KEY`、`AI_BASE_URL`、`AI_MODEL`。

## 2.2 切换到 Neon 免费 PostgreSQL（长期保存）

Render 免费 PostgreSQL 会在创建 30 天后过期。Neon 免费套餐不会按时间过期，当前数据快照约 30 MB，容量足够。切换后应用无需改代码，只改 `DATABASE_URL`。

1. 打开 https://neon.tech 注册并创建项目，区域建议选择离用户最近的 Singapore 或 US West。
2. 在 Neon 控制台 **Connect** 中复制连接串，使用 **Pooled connection**，格式类似：

```text
postgresql://<user>:<password>@<endpoint>-pooler.<region>.aws.neon.tech/<db>?sslmode=require
```

3. 修改仓库中的 `render.yaml`：
   - 删除整个 `databases:` 段，避免 Render 继续创建会过期的免费库；
   - 把 `DATABASE_URL` 改为手动填写：

```yaml
      - key: DATABASE_URL
        sync: false
```

4. 提交并推送后，在 Render 控制台 **Environment** 中把 `DATABASE_URL` 填为 Neon 连接串，保存并重新部署。
5. 首次启动时 Neon 为空，应用会自动从镜像内 `data/yqzt.db` 导入快照，无需手工迁移。

如果 Render 旧库中已有新产生的数据，需要先做 PostgreSQL 到 PostgreSQL 的迁移：

```bash
# 在 Render 控制台复制旧库的 External Database URL
pg_dump --no-owner --no-privileges "$RENDER_DATABASE_URL" > yqzt.sql
psql "$NEON_DATABASE_URL" -f yqzt.sql
```

注意事项：

- 必须保留连接串末尾的 `sslmode=require`，Neon 不接受非 SSL 连接。
- 使用 Pooled 连接串可避免免费实例连接数不足；应用每次请求都会新建并关闭连接。
- Neon 免费实例空闲后会缩容，冷启动首次查询可能慢几百毫秒，不影响数据。
- 切换后不要再让 Render Blueprint 管理 `DATABASE_URL`，否则同步时可能被覆盖。

## 3. 绑定域名并启用 HTTPS

1. 将域名 A 记录解析到服务器公网 IP；
2. 编辑 `.env`：

```env
SITE_ADDRESS=yqzt.example.com
```

3. 重启：

```bash
docker compose up -d
```

Caddy 会自动向 Let's Encrypt 申请并续期证书。访问 `https://yqzt.example.com/`。

> 申请证书需要服务器 80/443 可从公网访问，且域名未被 CDN 代理。若使用 Cloudflare，建议先设为 DNS only，证书签发成功后再按需开启代理。

---

## 4. 配置说明

生产配置全部在 `.env` 中，模板见 `.env.example`。

### 必填

| 变量 | 说明 |
|---|---|
| `ADMIN_TOKEN` | 管理端令牌。为空时容器拒绝启动；请使用 32 位以上随机串 |
| `SITE_ADDRESS` | `:80` 表示用 IP 访问；域名表示自动 HTTPS |

### AI 模式

| `AI_MODE` | 说明 |
|---|---|
| `rule` | 纯规则定级，不依赖外部 AI，推荐公网直接运行 |
| `api` | 后端直连 OpenAI 兼容接口，需要填写 `AI_API_KEY` / `AI_BASE_URL` / `AI_MODEL` |
| `trae_agent` | 任务进入队列，由 TRAE 客户端人工回填 |

默认 `rule`。规则引擎本身包含红/橙/黄/蓝定级、一票否决、红标、劣迹与证据守卫，不依赖 AI。

部署后可直接在管理后台「AI 接入」页在线切换模式、填写 Base URL / 模型 / API Key 并测试连接，保存后立即生效，无需重启；该配置保存在数据库，优先级高于 `.env`。

### 热搜调度

| 变量 | 默认 | 说明 |
|---|---|---|
| `HOT_SCHEDULER_ENABLED` | `1` | 是否启用后台热搜抓取 |
| `HOT_SCHEDULER_TICK` | `60` | 调度检查间隔（秒） |
| `HOT_ALERT_AUTO_COLLECT` | `1` | 识别到负面热搜后是否自动建档并收录 |
| `HOT_ALERT_MAX_ARCHIVES` | `6` | 单次最多自动收录几条 |
| `HOT_ALERT_DEDUPE_HOURS` | `6` | 相同实体 + 标题去重窗口 |

公网演示若无自动建档需求，可设置 `HOT_ALERT_AUTO_COLLECT=0`。

### 数据路径

Docker Compose 已固定：

```env
DATA_DIR=/app/data
DB_PATH=/app/data/yqzt.db
```

宿主机数据目录为 `./data`。

---

## 5. 数据备份与恢复

### 备份

```bash
docker compose stop app
cp -a data "data.backup-$(date +%Y%m%d-%H%M%S)"
docker compose start app
```

### 恢复

```bash
docker compose stop app
cp -a data.backup-YYYYMMDD-HHMMSS/yqzt.db data/yqzt.db
docker compose start app
```

也可在线备份：

```bash
docker compose exec app python - <<'PY'
import sqlite3
src = sqlite3.connect('/app/data/yqzt.db')
dst = sqlite3.connect('/app/data/yqzt-backup.db')
src.backup(dst)
src.close(); dst.close()
print('ok')
PY
```

备份文件在宿主机的 `data/yqzt-backup.db`。

---

## 6. 升级版本

保留数据目录，只替换程序文件：

```bash
docker compose down
# 用新部署包覆盖 app/、static/、scripts/、requirements.txt 等代码文件
# 不要覆盖 data/yqzt.db
docker compose up -d --build
```

SQLite 为单文件数据库，请保持 **单实例运行**，不要对 `app` 服务做多副本横向扩容。

如果使用 PostgreSQL（设置 `DATABASE_URL`），数据存放在外部数据库，`app` 可以安全重建；升级时无需保留本地 `data/yqzt.db`，它只用于首次启动播种。

---

## 7. 健康检查与排障

```bash
docker compose ps
docker compose logs -f app
docker compose logs -f caddy
curl -fsS http://127.0.0.1/api/health
```

常见问题：

| 现象 | 处理 |
|---|---|
| 启动报 `ADMIN_TOKEN` 相关错误 | 在 `.env` 设置强随机令牌 |
| 访问 502 | 应用未就绪，查看 `docker compose logs app` |
| HTTPS 证书签发失败 | 检查域名解析、80/443 放行、CDN 代理状态 |
| 平台在线查询显示“未核验” | 服务器无法访问对应平台，或平台临时风控 |
| 热搜不更新 | 检查 `HOT_SCHEDULER_ENABLED=1` 与服务器外网访问 |
| `database is locked` | 确认只有一个 app 容器在写同一数据库 |

---

## 8. 安全说明

- 必须设置强 `ADMIN_TOKEN`，不要使用示例值。
- `.env` 含管理员令牌，不要提交到 Git，也不要放进公开静态目录。
- 建议通过云防火墙只开放 80/443，不直接暴露 8000。
- 当前版本的收录、更新、平台探测、热搜扫描、重分析、AI 提交等写接口均要求 `X-Admin-Token`，但管理后台仍建议仅对管理员开放，或通过反向代理/WAF 增加访问限制。
- 平台在线情况表示“站内可检索到相关内容”，不代表版权作品当前在架或可播放。

---

## 9. 包内结构

```
yqzt-public/
├── app/                  # FastAPI 应用、规则引擎、抓取与业务服务
├── static/               # 前台与后台页面
├── scripts/              # TRAE 队列工具、init-env.sh
├── tests/                # 规则与平台探测回归测试（60 项）
├── data/yqzt.db          # 初始数据快照（PostgreSQL 首次启动时导入）
├── Dockerfile
├── docker-compose.yml
├── Caddyfile
├── .env.example
├── deploy.sh
├── requirements.txt
└── README.md
```

本地验证测试（可选）：

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

当前回归结果：**60 passed**。
