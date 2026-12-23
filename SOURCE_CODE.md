# 对应源码说明 / Corresponding Source

本文件说明 BatteryScope Ultra 正式 Windows 版本所包含开源组件的对应源码获取方式，配合 [LICENSE](LICENSE)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [LICENSES/](LICENSES/) 使用。

## 1. 项目自身源码

- 项目：BatteryScope Ultra V3.3
- 仓库源码：随 GitHub 仓库 `main` 分支及正式标签（发布时打 `v3.3.0` 标签，须指向最终干净提交）。
- 项目源码归档：Release 附件 `BatteryScope_Ultra_V3.3_Source.zip`（由最终干净 Git 提交导出，不含 `data/`、`backup/`、构建产物）。
- 主程序、Cython 原生模块（`app`、`charge`、`wireless`、`windows_runtime`、`ui.theme`、`ui.charts`、`ui.report`、`ui.optics`、`ui.wireless`）源码即仓库内对应 `.py` 文件；原生 `.pyd` 由 `python scripts/compile_native.py` 生成。
- 构建复现步骤见 README“使用与开发”章节，精确依赖见 `requirements-build-lock.txt`。

## 2. 项目许可

- 项目原创代码与文档：**GPL-3.0-only**（GNU General Public License v3.0，SPDX：`GPL-3.0-only`），全文见 [LICENSE](LICENSE) / `LICENSES/GPL-3.0.txt`。
- 发布包中的第三方组件保留各自许可；项目整体 GPL-3.0-only 不改变第三方组件的许可。

## 3. Qt / PySide6 / Shiboken6（LGPL-3.0）

正式版采用 PyInstaller **onedir** 布局：`BatteryScope_Ultra_V3.3.exe` 与 `_internal/PySide6/` 下的 Qt/PySide6/Shiboken6 动态库分离存放，用户可替换动态库并调试修改后的程序。完整组件清单与实际分发模块见 [docs/THIRD_PARTY_INVENTORY.md](docs/THIRD_PARTY_INVENTORY.md)。

| 组件 | 版本 | 许可 | 官方源码（准确版本） |
|---|---|---|---|
| Qt 6（实际分发模块：Core、Gui、Widgets、PrintSupport、Svg、Network 及对应插件） | 6.12.1 | LGPL-3.0（另有 GPLv3/商业授权） | 全部源码：<https://download.qt.io/archive/qt/6.12/6.12.1/single/>；模块源码：<https://download.qt.io/archive/qt/6.12/6.12.1/submodules/>；许可：<https://doc.qt.io/qt-6/licensing.html> |
| Qt for Python (PySide6) | 6.12.1 | LGPL-3.0 / GPLv3 | <https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/> |
| Shiboken6 | 6.12.1 | LGPL-3.0 / GPLv3 | 随 PySide6 源码包 `sources/shiboken6` 或 <https://code.qt.io/cgit/pyside/pyside-setup.git/?h=v6.12.1> |

- 本项目未修改 Qt/PySide6/Shiboken6 源码或二进制。
- 本项目已从正式发布中排除未实际使用的 Qt Virtual Keyboard、Qt PDF、Qt QML/Quick 与 opengl32sw（见 `BatteryScope_Ultra.spec` 过滤规则），因此不随包分发这些模块。
- 说明：Qt 官方源码归档体积较大，未放入普通 Git 仓库或随运行包重复打包；如 GitHub Release 附件容量允许，将另行上传对应版本源码归档或提供与二进制相邻的直接下载说明与校验值。维护者须保证上述官方地址在发布版本生命周期内可用；如官方地址变更，Release 说明与后续版本须同步更新。

## 4. ADB / Android SDK Platform-Tools 37.0.1（Apache-2.0）

- 发布包内位置：`_internal/platform-tools/`；运行时由 `windows_runtime.py` 缓存到用户目录或程序目录。
- 随包仅包含 Google 官方 Platform-Tools 37.0.1 的 5 个原始文件：`adb.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll`、`NOTICE.txt`、`source.properties`，未修改。
- 官方下载：<https://dl.google.com/android/repository/platform-tools_r37.0.1-win.zip>
- AOSP 源码：<https://android.googlesource.com/platform/packages/modules/adb/>、<https://android.googlesource.com/platform/development/>；Apache-2.0 全文见 `LICENSES/Apache-2.0.txt`，完整通知见 `LICENSES/Android-Platform-Tools-NOTICE.txt`。

## 5. Python 与底层运行时

正式版包含由 PyInstaller 收集的 CPython 3.13.14 Windows 运行时（`python313.dll`、`python3.dll` 及标准库扩展）及相关 DLL（OpenSSL 3.5.7、libffi、Expat、bzip2、xz/liblzma、zlib、Microsoft Visual C++ Runtime 等），不是独立的官方 Windows embeddable ZIP。对应许可与版权声明汇总见 `docs/THIRD_PARTY_INVENTORY.md` 与 `LICENSES/`。

- CPython 源码：<https://www.python.org/downloads/release/python-31314/> / <https://github.com/python/cpython/tree/v3.13.14>
- OpenSSL：<https://github.com/openssl/openssl/tree/openssl-3.5.7>
- 其它运行时组件与许可文本：见 `docs/THIRD_PARTY_INVENTORY.md`。

## 6. 打包与构建组件

- PyInstaller 6.22.3（GPL-2.0-or-later with Bootloader Exception）：<https://github.com/pyinstaller/pyinstaller>，许可全文见 `LICENSES/PyInstaller-GPLv2-with-exception.txt`。实际随包包含 bootloader 与 runtime hooks；`setuptools`/`packaging` 等打包环境模块如仍被 PYZ 收集，其许可与来源见 `docs/THIRD_PARTY_INVENTORY.md`。
- Cython 3.1.6（Apache-2.0，仅用于生成本项目 `.pyd`）、Zig 0.13.0（MIT，仅作编译器）：不随运行包提供开发工具本体。
- Segno 1.6.6（BSD-3-Clause）：<https://github.com/heuer/segno>，许可见 `LICENSES/Segno-BSD-3-Clause.txt`。

## 7. 字体

- `assets/BatteryScopeUI.ttf`：Noto Sans SC / Source Han Sans 子集，字体族已重命名为 `BatteryScope UI SC`，SIL OFL 1.1，见 `LICENSES/OFL-1.1.txt`。OFL 允许随软件分发，不单独售卖字体。

## 8. 如何替换 Qt 动态库（LGPL-3.0）

1. 解压发布 ZIP，保持 `BatteryScope_Ultra_V3.3.exe` 与 `_internal/` 同目录。
2. 用兼容版本的 Qt6 DLL 替换 `_internal/PySide6/` 下同名文件（例如 `Qt6Core.dll`、`Qt6Gui.dll`、`Qt6Widgets.dll` 等）。
3. 直接运行 exe 即可测试替换后的库；项目的反向工程/调试限制不禁止为调试此类修改而进行的研究。
4. 也可修改 [PySide6] 兼容的源码后按 README 重新构建。

---
最后更新：2026-12-23（V3.3 整改）。如未来发布新版本，须同步更新本文件的版本、组件清单、链接与校验信息；不得只保留官网首页链接。
