# AI Arena 0.2.1-r2 私有 ChatGPT 授权

适用于已有 v0.2.0 的 Ubuntu 24.04 x86-64、`/opt/ai-arena`、Docker Compose 和宿主机 Nginx。此次更新增加管理后台 **ChatGPT 授权 → Continue with ChatGPT**。使用你自己的 ChatGPT 账号登录官方 Codex，编程任务继续走已有生成、编译和审计流程。公开站无登录入口。运营员登录、赛事规则、席位、历史和现有供应商文件保留。

## 日常使用

1. 登录 [AI Arena 管理后台](https://admin.agentmapqa.xyz/admin)，打开「ChatGPT 授权」，点击 **Continue with ChatGPT**。
2. 打开显示的 OpenAI 授权页，输入一次性设备代码。若提示设备登录未启用，在 ChatGPT 的安全设置或工作区设置中启用设备代码认证。
3. 返回后台，点击「获取可选模型」，选中要使用的 Codex 模型，然后点击「加入参赛列表」并确认。同一型号已有参赛记录时会直接显示原记录。新记录使用 Codex 默认推理等级，正式席位和编程场次仍在各自页面管理。
4. 在「构建与开发」创建编程场次。额度不足、能看到额外付费额度、无法确认额度或授权失效时，该模型的编程任务暂停。确认额度或授权恢复后，在「ChatGPT 授权」恢复任务。恢复沿用原场次截止时间。
5. 需要更换账号时先「解除授权」，然后再点 **Continue with ChatGPT**。设备授权失效时可重新获取代码。OpenAI API Key 连接仍可单独使用。

这一入口使用官方 Codex 的受信私有执行器和设备授权。设备页在 `auth.openai.com`；登录凭据留在实例专用运行账号的受限目录。后端不读取浏览器 Cookie，也不把个人 ChatGPT 会话当作公开服务。授权和读取目录不发模型推理请求。首次实际编程运行由主办方自行发起。运行前核对 ChatGPT 账号设置中的自动充值或额外信用点；执行器遇到上游明确报告额外额度或普通额度不可用时阻止任务，也不会切换到付费 API。Codex 的订阅接口未公开每轮输出上限参数，本版按官方响应统计并拒绝超预算的源码，适用于私有编程。 [Codex 设备授权](https://learn.chatgpt.com/docs/auth) · [受信私有自动化](https://learn.chatgpt.com/docs/auth/ci-cd-auth) · [App Server 协议](https://learn.chatgpt.com/docs/app-server)

## 安装到现有服务器

在主办方确认维护窗口后用有 Docker 权限的账号执行。上传 `ai-arena-0.2.1-r2-private-chatgpt.tar.gz` 和对应 `.sha256`。以下命令在同一个 Bash 会话持续使用。保留原项目目录、`.env`、Nginx 和证书。已装好 0.2.1 并启用私有执行器时，跳过第 2 步，已有 008 迁移会被识别。对局进行中时先在后台暂停并等待已发任务收齐。

### 1. 校验包、构建镜像、备份

```bash
set -euo pipefail
umask 077
sha256sum -c ai-arena-0.2.1-r2-private-chatgpt.tar.gz.sha256
RELEASE="$(mktemp -d "$PWD/ai-arena-0.2.1-r2.XXXXXX")"
tar -xzf ai-arena-0.2.1-r2-private-chatgpt.tar.gz -C "$RELEASE"
cd /opt/ai-arena
docker build -f "$RELEASE/deploy/api.Dockerfile" -t ai-arena-api:private-codex-0.2.1-r2 "$RELEASE"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="/opt/ai-arena/backups/private-codex-$RUN_ID"
install -d -m 0700 "$BACKUP_DIR"
ROLLBACK_IMAGE="ai-arena-api:before-private-codex-$RUN_ID"
docker tag "$(docker compose images -q api)" "$ROLLBACK_IMAGE"
printf '%s\n' "$ROLLBACK_IMAGE" > "$BACKUP_DIR/old-image.txt"
docker compose --profile agents ps --status running --services > "$BACKUP_DIR/running.txt"
if grep -Fxq generation "$BACKUP_DIR/running.txt"; then docker compose --profile agents stop generation; fi
docker compose stop api scheduler
BACKUP="$(./deploy/backup.sh "$BACKUP_DIR")"
(cd "$BACKUP_DIR" && sha256sum -c "$(basename "$BACKUP").sha256")
```

### 2. 安装私有运行器

下载固定版本的官方 Codex CLI。以下 SHA-256 来自对应的 GitHub Release 资产元数据。系统服务有独立账号，运行器与容器仅通过 Unix Socket 通信。

```bash
RUNNER_DIR=/opt/ai-arena-codex
sudo install -d -m 0755 "$RUNNER_DIR/bin" "$RUNNER_DIR/arena"
if ! id arena-codex >/dev/null 2>&1; then
  sudo useradd --system --user-group --home-dir /var/lib/arena-codex --shell /usr/sbin/nologin arena-codex
fi
TOOL_TMP="$(mktemp -d)"
cd "$TOOL_TMP"
curl -fL --retry 2 https://github.com/openai/codex/releases/download/rust-v0.172.0/codex-x86_64-unknown-linux-musl.tar.gz -o codex.tar.gz
printf 'a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392  codex.tar.gz\n' | sha256sum -c -
tar -xzf codex.tar.gz
sudo install -m 0755 codex-x86_64-unknown-linux-musl "$RUNNER_DIR/bin/codex"
"$RUNNER_DIR/bin/codex" --version
sudo install -m 0644 "$RELEASE"/arena/codex{_runner,_link}.py "$RUNNER_DIR/arena/"
sudo install -m 0644 "$RELEASE/deploy/arena-codex.service" /etc/systemd/system/arena-codex.service
sudo systemctl daemon-reload
sudo systemctl enable --now arena-codex.service
sudo systemctl is-active arena-codex.service
for attempt in $(seq 1 25); do
  if sudo test -S /run/arena-codex/control.sock; then break; fi
  sleep 1
done
sudo test -S /run/arena-codex/control.sock
```

### 3. 执行迁移并启动

保留现有供应商配置。此前只运行比赛、没有供应商文件时，可给编程服务设置包内空配置。若原文件在自定义路径，继续使用原路径。

```bash
cd /opt/ai-arena
printf 'ARENA_CODEX_GID=%s\n' "$(id -g arena-codex)" > "$RELEASE/codex.runtime.env"
# 只有原 providers.json 不存在且没有配置其他路径时才执行下一行
# printf 'ARENA_PROVIDERS_PATH=%s\n' "$RELEASE/deploy/providers.empty.json" >> "$RELEASE/codex.runtime.env"

arena_compose() {
  docker compose --env-file /opt/ai-arena/.env --env-file "$RELEASE/codex.runtime.env" \
    -f /opt/ai-arena/compose.yaml -f "$RELEASE/deploy/codex.compose.yaml" --profile agents "$@"
}
arena_compose config --quiet
docker tag ai-arena-api:private-codex-0.2.1-r2 ai-arena-api:local
arena_compose run --rm --no-deps -T api python -m arena.cli migrate
arena_compose up -d --no-build --no-deps --wait api scheduler
if grep -Fxq generation "$BACKUP_DIR/running.txt"; then
  arena_compose up -d --no-build --no-deps generation
fi
curl -fsS http://127.0.0.1:8787/healthz
arena_compose exec -T db psql -U arena -d arena -Atc "SELECT name FROM schema_migration WHERE name='008_private_codex.sql';"
```

只授权时运行私有执行器即可。正式发起编程任务才需要 `generation`。如果原先未启动，先确认旧队列中需要处理的任务，再用 `arena_compose up -d --no-build --no-deps generation` 启动。后续维护命令继续带上两个 Compose 文件和两个 env 文件。若无套接字或授权页提示执行器不可用，可检查 `sudo journalctl -u arena-codex -n 60` 和 `arena_compose logs generation`。Nginx 到管理 API 需传递既有管理域名的 Host。后台开始授权的请求须通过原有 Origin 校验。

### 4. 发布管理网页

在服务器用 `sudo nginx -T` 查看现有管理站的静态根目录。使用包内 `web/dist`。若两个网站共享根目录，发布一次即可。先加新的哈希资源，再替换入口；旧资源保留。

```bash
read -r -p 'Nginx 管理站现有静态目录: ' LIVE_WEBROOT
sudo test -f "$LIVE_WEBROOT/index.html"
sudo cp -a "$LIVE_WEBROOT/index.html" "$BACKUP_DIR/admin-index.html"
for file in "$RELEASE"/web/dist/assets/*; do
  dest="$LIVE_WEBROOT/assets/${file##*/}"
  if sudo test -e "$dest"; then sudo cmp "$file" "$dest"; else sudo install -m 0644 "$file" "$dest"; fi
done
STAGED_INDEX="$(sudo mktemp "$LIVE_WEBROOT/.arena-index.XXXXXX")"
sudo install -m 0644 "$RELEASE/web/dist/index.html" "$STAGED_INDEX"
sudo mv -T "$STAGED_INDEX" "$LIVE_WEBROOT/index.html"
curl -fsS https://admin.agentmapqa.xyz/admin -o /dev/null
```

## 回滚

服务未完全升级时先查询迁移编号。008 只追加字段及扩展任务状态，可以保留在数据库中。旧版无法恢复这些任务，也不识别 Codex 连接；再次创建编程场次前应检查模型绑定。切换镜像前暂停开发服务，保留数据库和备份。如果需要精确退回旧数据，从 `$BACKUP` 恢复到独立回滚库再切换连接，保留已升级库与后续写入。 [v0.2.0 数据库恢复与独立库切换](docs/0.2.0-升级与回滚.md)

```bash
cd /opt/ai-arena
arena_compose stop api scheduler generation
sudo systemctl disable --now arena-codex.service
docker tag "$(cat "$BACKUP_DIR/old-image.txt")" ai-arena-api:local
docker compose up -d --no-build --no-deps --wait api scheduler
if grep -Fxq generation "$BACKUP_DIR/running.txt"; then
  docker compose --profile agents up -d --no-build --no-deps generation
fi
if sudo test -f "$BACKUP_DIR/admin-index.html"; then
  STAGED_INDEX="$(sudo mktemp "$LIVE_WEBROOT/.arena-index.XXXXXX")"
  sudo install -m 0644 "$BACKUP_DIR/admin-index.html" "$STAGED_INDEX"
  sudo mv -T "$STAGED_INDEX" "$LIVE_WEBROOT/index.html"
fi
```

## 交接和验证

- `arena/codex_runner.py` 负责设备授权、状态校验、模型目录和私有编程。
- `arena/codex_link.py` 是 Arena 与执行器之间的 Unix Socket 客户端。
- `sql/008_private_codex.sql` 增加推理等级和可恢复的暂停状态。
- `tests/test_private_codex.py` 使用模拟官方进程和独立 PostgreSQL 覆盖授权、模型注册、已有记录复用、额度暂停、会话访问控制和恢复。真实登录和推理留给实例所有者完成。

本地验证通过 26 项自动化测试，包含旧库迁移、暂停后恢复和编程结果进入构建队列。本次修复在 Chromium 的 1440、390 和 320 像素宽度验证了只选一次、创建记录和复用现有记录，模型目录使用模拟响应。官方 Codex 0.172.0 二进制已校验，并通过 App Server 初始化和未登录状态查询。Docker 构建定义与 Compose 配置通过检查，正式镜像在目标服务器构建。
