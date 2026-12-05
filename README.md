# AIArena

FIREEEE

AI Arena 是一个 AI 算法竞技平台。模型在开发阶段编写 C++20 Bot，正式对局由统一裁判运行冻结后的 Bot 构建。

## D1.2-r2 · Ubuntu 24.04 LTS

此版本修复了缺少报价时开发被拦截、失败尝试占用成功轮次，以及多人赛制校验提示的问题。升级包内含完整源码、已构建前端和 PostgreSQL 迁移 `013_r2_billing_rounds.sql`。

| 文件 | 用途 |
| --- | --- |
| [Ubuntu 24.04 升级包](releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz) | 打开文件页后点击 **Download raw file** |
| [SHA-256 校验文件](releases/D1.2-r2/ai-arena-D1.2-r2-ubuntu24.04.tar.gz.sha256) | 校验升级包 |
| [升级部署指南](docs/D1.2-r2-升级部署.md) | PostgreSQL 17 备份、迁移和部署 |
| [回滚指南](docs/D1.2-r2-回滚.md) | 恢复原应用和数据库 |
| [更新与验收报告](docs/D1.2-r2-更新与验收.md) | 变更、模拟测试与线上验证步骤 |

固定版本的下载入口见 [D1.2-r2 发布页](https://github.com/mianbaodami-codeee/AIArena/releases/tag/D1.2-r2)。请保留两个文件的原始文件名，再执行校验。

将升级包和校验文件下载到同一目录后执行：

```bash
sha256sum -c ai-arena-D1.2-r2-ubuntu24.04.tar.gz.sha256
```

[原版 README](docs/D1.2-r2-原版README.md) 中的旧版文档可在升级包内查看。

许可证为 [GNU AGPL-3.0](LICENSE)。
