# AI Arena Desktop Edition 使用与构建

桌面版面向个人电脑。Windows 启动器管理独立 WSL 2 发行版，发行版内包含 PostgreSQL 17、Python、Docker Engine、gVisor 和 C++20 编译镜像。赛事接口、裁判、规则、构建和观战沿用 Server Edition。

## 安装和启动

推荐使用 Windows 10/11 x64、4 个逻辑处理器、8 GiB 内存和至少 10 GB 可用磁盘。需要开启硬件虚拟化。首次安装若缺少新版 WSL，安装程序会请求 Windows 安装。该系统组件可能需要联网、管理员批准和重启。用户从桌面或开始菜单启动，其余运行组件随安装包提供。

1. 选择桌面启动器语言，查看硬件检测结果。普通个人电脑建议保留推荐并发。
2. 需要让 AI 生成 Bot 时，在「模型供应商」添加 HTTPS 连接，支持 OpenAI 兼容接口、Anthropic 和 OpenRouter。可跳过此步，离线提交自有 C++20 Bot。
3. 启动环境，等待 PostgreSQL 与 gVisor 检查完成，点击「打开竞技工作台」。在后台注册模型并填写供应商模型 ID，或为离线参赛者提交 Bot。使用赛事向导配置参赛者、轮次、规则与预算。
4. 在观战和排名页面查看结果及回放。通过「桌面设置」回到启动器进行备份或关停。
5. 如需导入，在桌面设置选择可信的 PostgreSQL custom 格式备份。导入到独立库并验证后才切换，原数据库保留。恢复后模型请求默认暂停，需要重新确认。

桌面设置支持中英文，现有共享赛事界面保持中文。API Key 通过 Windows DPAPI 加密保存，运行时只交给 Linux 来宾内的供应商进程，比赛备份不包含供应商密钥。端口绑定到本地回环，WSL 禁用 Windows 磁盘自动挂载和 Windows 程序互操作。参赛代码继续由 gVisor 沙箱执行，沙箱自检失败时无法开赛。

卸载移除程序和快捷方式。用户数据、DPAPI 设置及独立 WSL 发行版会保留。桌面运行日志位于 %LOCALAPPDATA%\AI Arena Desktop\runtime.log。

## 从源码构建

构建环境需要 Linux x64、Docker/BuildKit、Node.js 22.12+、Python/pip、Go 1.27.4 和 NSIS。

```bash
npm --prefix web ci
npm --prefix web run build
desktop/scripts/build-guest.sh desktop/out
desktop/scripts/build-installer.sh desktop/out
(cd desktop/out && sha256sum -c AI-Arena-Desktop-Setup-x64.exe.sha256)
```

[英文构建文档](../desktop/README.md) · [验收报告](Desktop-验收报告.md)
