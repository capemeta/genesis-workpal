# WorkPal Linux Multi-Architecture Packaging

Isolated two-stage packaging pipeline for Linux desktop targets:

- **Stage 1 (`common/`)**: Builds an architecture-specific, format-agnostic `AppPayload` (PyInstaller frozen Python backend + prebuilt frontend `dist/` + Electron shell + bundled Node.js + `@playwright/mcp` + launcher script with Fcitx/IBus & KySec defaults).
- **Stage 2 (`packagers/deb/`, `packagers/rpm/`)**: Wraps the exact same `AppPayload` into `.deb` (`dpkg-deb`) and/or `.rpm` (`rpmbuild`).

## Supported Targets (`targets/`)

| Target ID | Architecture / ABI | Formats | Debian Arch | RPM Arch |
|---|---|---|---|---|
| `loongarch64-abi1` | Loongson 3A6000 / Kylin V10 SP1 (Old World ABI 1.0) | `.deb` | `loongarch64` | — |
| `loongarch64-abi2` | LoongArch64 New World (ABI 2.0) | `.deb` | `loong64` | — |
| `arm64` | Phytium / Kunpeng AArch64 | `.deb`, `.rpm` | `arm64` | `aarch64` |
| `x86_64` | Hygon / Zhaoxin / Ubuntu / UOS / Kylin x86_64 | `.deb`, `.rpm` | `amd64` | `x86_64` |

## Usage on Kylin V10 SP1 (`loongarch64-abi1`)

```bash
source ~/workpal-dev/env.sh
cd /data/workspace/genesis-workpal
bash packaging/linux/build.sh --target loongarch64-abi1 --format deb
```

Output artifact:
- `dist/linux/loongarch64-abi1/workpal_<version>_loongarch64-abi1.deb`

Install & verify on prototype:
```bash
sudo dpkg -i dist/linux/loongarch64-abi1/workpal_*_loongarch64-abi1.deb
workpal
```
