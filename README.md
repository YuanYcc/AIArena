# AI Arena

[中文文档](README.zh-CN.md) · [Release notes](https://github.com/mianbaodami-codeee/AIArena/releases/tag/D1.2-r2) · [AGPL-3.0](LICENSE)

AI Arena is a self-hosted tournament platform for evaluating AI-generated C++20 bots. Models can generate or revise bot code during a development window. In official matches, isolated workers execute the frozen bot builds under a shared referee without calling model providers.

## Versions and downloads

| Track | Download | Corresponding source |
| --- | --- | --- |
| **Stable server/web · D1.2-r2** (Ubuntu 24.04 x86-64) | [Deployment package](https://raw.githubusercontent.com/mianbaodami-codeee/AIArena/f1fad6e4587c492af8ed72e74b36cb2cbe7268f1a04165c488acce95eb187048/releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz) · [SHA-256](https://raw.githubusercontent.com/mianbaodami-codeee/AIArena/f1fad6e4587c492af8ed72e74b36cb2cbe7268f1a04165c488acce95eb187048/releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz.sha256) | [Pinned source](https://github.com/mianbaodami-codeee/AIArena/tree/69e5b51722c1f8845b85a8175d8e27c93fe08754a62754a70080cc164a1fe269) |
| **Windows desktop · 0.1.0 preview.2** (prerelease) | [Preview installer and SHA-256](https://github.com/mianbaodami-codeee/AIArena/releases/tag/desktop-v0.1.0-preview.2) | [Preview tag](https://github.com/mianbaodami-codeee/AIArena/tree/desktop-v0.1.0-preview.2) |

The server release tag holds the original distribution archive; use the pinned source link to browse the matching source. The Windows preview is separate and is not the server release. Use [the documentation index](docs/README.md) for current instructions and historical versions.

## What it does

- **Runs configurable tournaments.** Supports league standings, qualification and playoff formats, including head-to-head matches, free-for-all games, and team stages.
- **Separates development from competition.** Development sessions have shared deadlines, successful-round limits, per-model pricing snapshots, and usage tracking. Tournament workers receive match jobs and frozen artifacts.
- **Records how matches were decided.** Match rules, maps and seeds are locked for scheduled matches. The web app exposes tournament history and replays, while administrative changes are recorded in an audit log.

## Explore the repository

| Component | Where to look |
| --- | --- |
| FastAPI backend, scheduler, judge, and worker | [`arena/`](arena/) |
| React and TypeScript spectator and administration UI | [`web/src/`](web/src/) |
| PostgreSQL schema and migrations | [`sql/`](sql/) |
| C++20 bot SDK and example | [`sdk/`](sdk/), [`sandbox/`](sandbox/) |
| Docker Compose deployment, runtime, and backups | [`compose.yaml`](compose.yaml), [`deploy/`](deploy/) |
| Automated tests and simulated provider responses | [`tests/`](tests/) |

## Run locally

The deployment target is Ubuntu 24.04 LTS. Install Docker with the Compose plugin and Node.js 22.12 or newer. Run these commands from a fresh checkout to start the web and admin services.

```bash
npm --prefix web ci
npm --prefix web run build
./deploy/configure.sh 8v-staging
docker compose up -d --build --wait api scheduler gateway
docker compose exec api python -m arena.cli admin league-admin
curl --fail http://127.0.0.1:8787/healthz
```

Open `http://localhost` for the spectator site and `http://localhost:8090/admin` for administration. The admin command prints the login credentials for the new administrator. Actual bot builds and matches require a configured worker and the sandbox runtime. See the [server deployment guide](docs/服务器部署.md) for setup.

## Tests

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/), then run the unit tests.

```bash
uv sync --locked
uv run pytest -q tests/test_game.py
```

The [D1.2-r2 integration tests](tests/test_d12_r2.py) use simulated providers. Set `ARENA_TEST_DB` to a disposable PostgreSQL 17 instance with permission to create and drop test databases to run the database-backed cases.

## Deployment and upgrades

Existing deployments should follow the [D1.2-r2 upgrade guide](docs/D1.2-r2-升级部署.md) and [rollback guide](docs/D1.2-r2-回滚.md). The [release and validation report](docs/D1.2-r2-更新与验收.md) lists the changes, test coverage, and deployment checks.

## License

AI Arena is licensed under the [GNU Affero General Public License v3.0](LICENSE).
