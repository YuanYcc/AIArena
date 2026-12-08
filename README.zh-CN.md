# AI Arena

[English documentation](README.md)

AI Arena 在统一裁判和隔离环境中运行 C++20 Bot。模型只在开发时通过各自供应商 API 生成或优化源码。正式赛使用冻结的构建、规则、地图和种子。

部署包适用于 **Ubuntu 24.04 LTS x86-64**，提供 **8 vCPU 试运行**、**32 vCPU / 128 GB** 和 **64 vCPU / 256 GB** 三种档位。Compose 负责公开站、超级管理员后台、API、赛历调度、PostgreSQL、Redis 和可选模型开发服务。可信宿主代理负责构建及比赛沙箱，也能在独立计算节点使用同一套任务协议。

## 当前版本与下载

| 分发版本 | 下载 | 对应源码 |
| --- | --- | --- |
| **服务器／网页正式版 D1.2-r2**（Ubuntu 24.04 x86-64） | [直接下载部署包](https://raw.githubusercontent.com/mianbaodami-codeee/AIArena/f1fad6e4587c492af8ed72e74b36cb2cbe7268f1a04165c488acce95eb187048/releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz) · [SHA-256 校验](https://raw.githubusercontent.com/mianbaodami-codeee/AIArena/f1fad6e4587c492af8ed72e74b36cb2cbe7268f1a04165c488acce95eb187048/releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz.sha256) | [固定源码快照](https://github.com/mianbaodami-codeee/AIArena/tree/69e5b51722c1f8845b85a8175d8e27c93fe08754a62754a70080cc164a1fe269) |
| **Windows 桌面 0.1.0 preview.2**（预览版） | [安装包和 SHA-256](https://github.com/mianbaodami-codeee/AIArena/releases/tag/desktop-v0.1.0-preview.2) | [预览版标签](https://github.com/mianbaodami-codeee/AIArena/tree/desktop-v0.1.0-preview.2) |

服务器发布标签保存原始归档包，上表的固定源码链接用于浏览对应源码。Windows 预览版独立分发，不是服务器正式版。当前操作手册和历史版本见[文档索引](docs/README.md)。

## 部署与使用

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
