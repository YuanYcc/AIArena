# AI Arena

[English documentation](README.md)

AI Arena 在统一裁判和隔离环境中运行 C++20 Bot。模型只在开发时通过各自供应商 API 生成或优化源码。正式赛使用冻结的构建、规则、地图和种子。

部署包适用于 **Ubuntu 24.04 LTS x86-64**，提供 **8 vCPU 试运行**、**32 vCPU / 128 GB** 和 **64 vCPU / 256 GB** 三种档位。Compose 负责公开站、超级管理员后台、API、赛历调度、PostgreSQL、Redis 和可选模型开发服务。可信宿主代理负责构建及比赛沙箱，也能在独立计算节点使用同一套任务协议。

## 发行版本

| 版本 | 适用场景 | 安装方式 |
| --- | --- | --- |
| Server Edition | 公开赛事、长期运行、多用户与独立计算节点 | [服务端发布页](https://github.com/mianbaodami-codeee/AIArena/releases/tag/D1.2-r2) · [部署手册](docs/服务器部署.md) |
| Desktop Edition | 个人用户在 Windows 10/11 x64 本机举办比赛 | [桌面端使用与构建](docs/Desktop-使用与构建.md) |

两种版本共用赛制、裁判、数据库迁移和赛事操作界面。以下 Compose 命令适用于 Server Edition。

## 部署与使用

- [D1.2-r2 升级部署](docs/D1.2-r2-升级部署.md)
- [D1.2-r2 回滚](docs/D1.2-r2-回滚.md)
- [D1.2-r2 更新与验收](docs/D1.2-r2-更新与验收.md)

- [D1.2 升级部署](docs/D1.2-升级部署.md)
- [D1.2 回滚](docs/D1.2-回滚.md)
- [D1.2 变更与验收](docs/D1.2-更新与验收.md)
- [D1.1 升级部署](docs/D1.1-升级部署.md)
- [D1.1 回滚](docs/D1.1-回滚.md)
- [D1.1 变更与验收](docs/D1.1-更新与验收.md)
- [D1 升级与部署](docs/D1-升级部署.md)
- [D1 回滚](docs/D1-回滚.md)
- [D1 变更与验收](docs/D1-更新与验收.md)
- [0.2.2 统一开发及直播升级部署](docs/0.2.2-升级部署.md)
- [0.2.2 回滚](docs/0.2.2-回滚.md)
- [0.2.2 变更和验收报告](docs/0.2.2-更新与验收.md)
- [0.2.1-r2 私有 Continue with ChatGPT 安装与使用](README-Continue-with-ChatGPT.md)
- [0.2.0 现有站点升级、回滚和待确认规则](docs/0.2.0-升级与回滚.md)
- [0.2.0 自动化验收报告](docs/0.2.0-验收报告.md)
- [Ubuntu 24.04 LTS 部署、换机与恢复](docs/服务器部署.md)
- [操作流程、游戏与协议](docs/运营与协议.md)
- [0.1.x 阶段自动化测试报告](docs/阶段测试报告.md)
- [原始技术规划](docs/AI-Arena-技术规划.md)

从 GitHub 克隆后先构建前端。下列命令适用于使用项目 Compose 网关的全新环境。已有部署请先阅读上方的 D1.2-r2 升级指南。密钥由部署时生成或由运营方提供。

```bash
npm --prefix web ci
npm --prefix web run build
./deploy/configure.sh
docker compose up -d --build --wait
docker compose exec api python -m arena.cli admin league-admin
```

在 8 vCPU 实例上，首次初始化使用 `./deploy/configure.sh 8v-staging`。

默认公开站为 `http://localhost`，后台为 `http://localhost:8090/admin`。上线前按部署手册配置 gVisor、启动节点、测试安全限制与备份恢复，再从后台审批并锁定赛事规则。

## 文件布局

| 路径 | 内容 |
| --- | --- |
| `arena/` | API、赛历、积分、节点租约、裁判、沙箱及模型开发适配 |
| `sql/` | PostgreSQL 版本化迁移 |
| `sandbox/` 与 `sdk/` | Ubuntu 24.04 沙箱镜像、C++20 SDK 和样例 |
| `web/` | React/TypeScript 站点、管理后台与 Canvas |
| `deploy/` | Compose 构建、机器配置、系统服务和备份恢复 |
| `tests/` | 规则与协议测试、实际 PostgreSQL 集成和模拟供应商契约测试 |
