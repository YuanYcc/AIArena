# Building AI Arena Desktop Edition

Desktop Edition reuses the Server Edition's API, PostgreSQL migrations, scheduler, worker, judge, and React UI. The Windows launcher manages a dedicated WSL 2 distribution. Its Debian guest contains PostgreSQL 17, Python, Docker Engine, gVisor and the compiler image. Neither Windows Docker Desktop nor a remote Arena server is required.

## Windows installation

Use an x64 Windows 10 or 11 machine with current WSL support and hardware virtualization enabled. The initial target is 4 logical processors, 8 GB RAM and 10 GB free space. A newer WSL package with systemd support is required. The installer can request the Microsoft WSL installation when needed. This system component can need internet access, administrator consent and a restart. The rest of the runtime is imported from the bundled image.

1. Download the Windows x64 EXE installer and its SHA-256 file. Install it and open the desktop shortcut.
2. Choose the launcher language and accept or lower the recommended limits. Configuring an HTTPS OpenAI-compatible, Anthropic, or OpenRouter connection is optional for offline tournaments.
3. Start the runtime and wait for the sandbox check. Open the competition workspace. Register the models and provider model IDs, or register participants and submit local C++20 bots for offline use.
4. Open the competition wizard to choose participants and stages. For provider-generated bots, confirm the development budget before starting development.
5. Use standings, match streams and replays in the workspace. The **Desktop settings** link returns to the launcher. The first-run panel also supports downloading and restoring database backups.

The launcher is bilingual. The shared competition workspace currently retains its existing Chinese interface.

## Security and data

- All untrusted source and binaries go through the same gVisor worker used on the server. Startup requires the runsc smoke test and the CPU, memory, swap, and PID quota checks. There is no direct Windows execution fallback.
- The distro disables automatic Windows drive mounts and Windows executable interop. PostgreSQL listens on a Unix socket. The frontend is served through a loopback-only, origin-checked session bridge. The worker API is blocked by the host reverse proxy and retains core worker authentication.
- The launcher saves settings in a Windows DPAPI-protected file. Keys pass over the launcher subprocess pipe into guest RAM-backed storage for the provider process, and are excluded from PostgreSQL backups. Configure the endpoint you intend to authorize.
- Store trusted PostgreSQL custom-format backups separately. Restore validates the schema in a new database, retains the previous local database and stops provider dispatch until it is explicitly resumed. Server Edition migration requires a compatible PostgreSQL 17 backup. Backups contain tournament data and credential hashes. Transfer them privately.
- Uninstall removes the app and shortcuts. The local database, WSL distribution and settings remain available for reinstall or recovery. The local app data and current diagnostic log are under %LOCALAPPDATA%\AI Arena Desktop.

## Build on Linux

Use Ubuntu 24.04 x64 with Docker/BuildKit, Node.js 22.12 or newer, Python with pip, Go 1.27.4, and NSIS. The build downloads the pinned OCI bases, verifies the gVisor package checksum, and downloads hash-locked Python wheels. The Debian package manifest records the installed package versions.

```bash
npm --prefix web ci
npm --prefix web run build
desktop/scripts/build-guest.sh desktop/out
desktop/scripts/build-installer.sh desktop/out
(cd desktop/out && sha256sum -c AI-Arena-Desktop-Setup-x64.exe.sha256)
```

When the Docker graph is space-constrained, a trusted packaging host can set ARENA_BUILD_IN_MEMORY=1 and allow 3 GB for the temporary guest filesystem. Use TMPDIR on a filesystem with room for the build context. The compiler image and wheel inputs can be reused through ARENA_RUNTIME_SANDBOX and ARENA_RUNTIME_DEPS. They must come from a trusted local build. Package mirror revisions and the database initialization timestamp can affect output bytes. Compare each release against its own SHA-256.

The GitHub workflow builds and cross-compiles the installer, runs backend and launcher tests, and checks installation, DPAPI, shortcuts and removal on hosted Windows. Windows WSL 2 competition acceptance still requires a Windows machine with virtualization available. See [the validation report](../docs/Desktop-验收报告.md).
