# 贡献指南 / Contributing

感谢你愿意改进 BatteryScope Ultra。

## 基本要求

1. 遵守 [LICENSE](LICENSE)（GPL-3.0-only）及 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
2. 提交前运行 `python tests/run_all.py`，确保测试通过（Windows 下可加 `QT_QPA_PLATFORM=offscreen` 做离屏 UI 测试）。
3. 保持电池健康度核心逻辑稳定：FCC 来源与回退顺序、双口径 SOH、厂商 SOH、双电芯容量折算、评级阈值与 20 列历史 CSV 格式未经明确讨论不要改动。
4. 界面修改保持现有视觉风格与既有功能，不重新设计整套界面。

## 隐私与素材红线

- 不得提交真实设备序列号、无线调试地址/配对码、个人历史、配置、快照、截图中的个人桌面或账号信息。
- 测试数据必须为人工构造或充分脱敏；推荐使用 `TESTUSB...`、`FAKE...` 等明显虚构值。
- 不得提交第三方 APK、DEX、smali、反编译代码、提取资源、数据库或未授权的代码/图片/字体。
- 不得提交密钥、证书、`adbkey`、token、`.env`、私钥文件。

## 提交与 PR

- 一个 PR 聚焦一个主题，说明修改内容、测试结果、是否影响健康度核心逻辑。
- 新增第三方依赖或素材必须说明来源与许可证，并同步更新 `THIRD_PARTY_NOTICES.md` / `LICENSES/`。
- 不得通过删除测试、跳过测试或降低断言来“通过”测试。
- 不要在 PR 中包含构建产物（`dist/`、`build/`、`release/`、`*.exe`、`*.zip`）或个人 `data/`。

## 开发环境

参见 [README.md](README.md) 与 `requirements-build-lock.txt`。Python 3.13 x64、PySide6 6.12.1、PyInstaller 6.22.3、Segno 1.6.6；原生模块构建另需 Cython 3.1.6、Zig 0.13.0 与 Python 头文件/导入库。
