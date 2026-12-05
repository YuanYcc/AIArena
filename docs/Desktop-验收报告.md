# AI Arena Desktop Edition 预览版验收

本版本在 D1.2-r2 的共享赛事核心上增加 Windows 桌面启动器、独立 WSL 2 运行环境、安装包和构建流程。生产服务器和正式部署配置没有参与验证。

## 已执行

| 检查 | 结果 |
| --- | --- |
| Python 单元与 PostgreSQL 17.12 定向集成 | 25 项通过。包含真实数据库迁移、桌面会话与服务器接口隔离、4 个模拟模型从赛事向导开发到赛后回放、D1.2-r2 回归 |
| Go 启动器测试 | 4 项通过。验证一次性本机入口、Cookie 与 Origin、节点接口隔离、密钥界面脱敏、资源配置、共享 API 代理、管理会话和安装包运行组件校验 |
| TypeScript 与 Vite | 构建通过。桌面运行环境使用同一套前端 |
| Windows 编译与安装包结构 | Go 启动器交叉编译为 Windows x86-64 GUI PE 文件。NSIS 生成含启动器、卸载器、许可证、Linux 来宾和运行依赖清单的 EXE。7-Zip 校验安装包完整性通过，提取的来宾镜像 SHA-256 与构建输出一致 |
| 隔离参数 | 现有 Docker 启动参数检查通过，仍要求 gVisor、无网络、只读文件系统、非特权用户和资源配额。使用包内 runsc 尝试在本 Linux Cloud 启动最小沙箱时，sentry 在创建环回网络阶段退出，该项未通过 |

本地构建产物约 480 MiB，使用 NSIS 3.08、Go 1.27.4、Debian 13 来宾及 Ubuntu 24.04 编译容器。构建脚本输出包级校验文件及 Debian 依赖版本清单。第三方组件的许可证保留于来宾文件系统，相关源码可按软件包版本在 Debian Sources、Ubuntu Launchpad 和 gVisor 项目查询。

本地安装包 SHA-256

```text
62549be40cc4dbff5e4f6b5073a48f1576554ac8391c51c63ecb848a99f60024
```

## 待验证

当前 Linux Cloud 没有 Windows 或 WSL 2。Windows 真机安装提示、快捷方式、DPAPI、重启恢复、gVisor 在 WSL 中的实际隔离，以及从真实模型调用到完整观战的验收仍待执行。未使用真实模型额度。GitHub Actions 包含 Windows 安装器测试，虚拟化环境上的完整赛程需要独立验证。

建议先使用不含 API Key 的测试机或虚拟机，从桌面快捷方式启动。在 WSL 启动完成后运行本地 Bot 赛事，验证编译、对局、排名和回放。随后使用获准的测试供应商和低额度小赛验证生成流程。再执行比赛中途退出、重新打开、离线恢复和数据库备份还原。

限制包括完整赛事工作台暂为中文、Windows ARM64 及 macOS/Linux 启动器未实现、原生 Codex 私有授权和 Vertex ADC 未配置到桌面首次运行流程。最低硬件为工程估算，需由 Windows 真机验收确认。备份导入应使用受信的 PostgreSQL 17 custom 格式数据库。每次公开发行需使用对应的安装包校验值。
