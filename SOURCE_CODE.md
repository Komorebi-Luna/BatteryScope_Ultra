# BatteryScope Ultra V4.3.5 对应源码与重建

在提供 Windows ZIP 的同一 GitHub Release（`v4.3.5`）的 Assets 区域免费下载下列三个源码归档及 `SHA256SUMS.txt`。请在二进制可下载期间持续提供这些文件。通过其他渠道再分发时，也请提供对应源码及许可证。

- `BatteryScope_Ultra_V4.3.5_Source.zip` 与该标签的 Git 树一致，包括应用源码、原生模块输入、更新模块与 Win32 更新助手源码（`updater.py`、`scripts/updater_helper.c`）、构建和测试脚本、依赖锁定清单及素材。项目代码适用 [GPL-3.0-only](LICENSE)。按 [README](README.md) 在 Windows x64 的全新目录中运行 `scripts/build_official.py`（会先用 Zig 编译更新助手，再编译原生模块并打包）。每次正式发布还需：① 用 `scripts/make_delta.py` 以上一版完整 ZIP 与新版完整 ZIP 生成增量包，并作为 Release Asset 上传；② 把增量包提交到发布标签树内的 `updates/BatteryScope_Ultra_Vx.y.z_delta.zip`（随源码标签一起提交）供 jsDelivr 标签 CDN 提供下载；③ 更新仓库根目录的 `update.json`（含完整包与 `deltas` 地址/哈希）并在 Release Assets 附加 `CHANGELOG-Vx.y.z.md`。PyInstaller 6.22.3 上游源码见 <https://github.com/pyinstaller/pyinstaller/tree/v6.22.3>。
- Qt 6.12.1（含 Qt Base、SVG、Image Formats 等）[qt-everywhere-src-6.12.1.tar.xz](https://download.qt.io/archive/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz)，SHA-256 `cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f`。
- Qt for Python 6.12.1（PySide6 和 Shiboken6）[pyside-setup-everywhere-src-6.12.1.tar.xz](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz)，SHA-256 `0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300`。

链接同时提供官方上游镜像。Windows 包使用 PyPI 6.12.1 的未修改动态库，以上游发行版本匹配，未自行修改 Qt。上游构建说明见 [Qt for Windows](https://doc.qt.io/qt-6/windows-building.html) 与 [Qt for Python](https://doc.qt.io/qtforpython-6/building_from_source/index.html)。使用兼容 Windows x64 工具链构建共享版 Qt，再用配套 Qt 路径构建绑定及 Shiboken。构建工具、路径与时间戳可能影响二进制哈希。

## 替换和调试

允许修改和替换 LGPL 库，并为调试这些修改进行逆向工程。退出程序，备份解压目录，在副本的 `_internal/PySide6/` 与 `_internal/shiboken6/` 中替换 ABI 兼容的 DLL、PYD 和相应 plugins，保持原相对路径。运行 `.\BatteryScope_Ultra.exe --self-test` 后启动验证。若 Python 绑定代码或 ABI 改变，请在构建环境中安装重建的 wheel 后重新打包。完整条款与版权信息见 [第三方说明](THIRD_PARTY_NOTICES.md) 和 [LICENSES](LICENSES/)。
