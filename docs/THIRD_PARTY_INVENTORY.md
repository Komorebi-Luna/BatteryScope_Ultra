# 第三方组件清单（V4.3.4 onedir 构建）

本清单基于 `dist/BatteryScope_Ultra/` 实际构建产物整理（2026-12-30）。第三方组件保留各自许可，不因项目 GPL-3.0-only 而改变。

## 实际分发组件

| 组件 | 版本 | 许可 | 发布包位置 | 是否修改 | 许可文件 | 源码/义务 |
|---|---|---|---|---|---|---|
| Qt 6（Core、Gui、Widgets、PrintSupport、Svg、Network、OpenGL） | 6.12.1 | LGPL-3.0 | `_internal/PySide6/Qt6*.dll` | 否 | `LICENSES/LGPL-3.0.txt`、`LICENSES/Qt-LGPLv3-NOTICE.txt` | Qt 官方 6.12.1 源码归档/子模块；onedir 动态库可替换 |
| PySide6 / Shiboken6 | 6.12.1 | LGPL-3.0 / GPLv3 | `_internal/PySide6/*.pyd`、`_internal/shiboken6/shiboken6*.dll` | 否 | 同上 | PySide6-6.12.1-src 官方源码 |
| Qt 平台/图片/样式/TLS 插件 | 6.12.1 | LGPL-3.0（插件内第三方代码按 Qt 源码 `src/3rdparty` 各自许可） | `_internal/PySide6/plugins/`（platforms、styles、imageformats、iconengines、tls、networkinformation、generic） | 否 | 同上 + `LICENSES/Additional-Runtime-Notices.md` | Qt 官方源码 |
| Android SDK Platform-Tools（ADB） | 37.0.1 | Apache-2.0 | `_internal/platform-tools/`（仅 5 个原始文件） | 否 | `LICENSES/Apache-2.0.txt`、`LICENSES/Android-Platform-Tools-NOTICE.txt` | AOSP / 官方 ZIP |
| CPython Runtime | 3.13.14 | PSF License | `_internal/python313.dll`、标准库/pyd | 否 | `LICENSES/Python-PSF.txt` | python.org / GitHub cpython |
| OpenSSL | 3.0.21 | Apache-2.0 | `_internal/libcrypto-3.dll`、`libssl-3.dll` | 否 | `LICENSES/Apache-2.0.txt` | OpenSSL 官方 3.0.21 源码 |
| libffi | 3.4.4 (ABI 8) | MIT | `_internal/libffi-8.dll` | 否 | `LICENSES/Additional-Runtime-Notices.md` | libffi 上游 |
| Expat / bzip2 / xz / zlib / libpng 等 | CPython 3.13.14 / Qt 6.12.1 内置 | 各自开源许可 | `_internal/pyexpat.pyd`、`_bz2.pyd`、`_lzma.pyd`、Qt DLL | 否 | `LICENSES/Additional-Runtime-Notices.md` | 各上游项目/Qt 3rdparty |
| PyInstaller | 6.22.3 | GPL-2.0-or-later with Bootloader Exception，运行时钩子 Apache-2.0 | exe bootloader、PYZ runtime hooks | 否 | `LICENSES/PyInstaller-GPLv2-with-exception.txt` | PyInstaller 官方源码 |
| setuptools | 84.2.1 | MIT | exe 内嵌 PYZ | 否 | `LICENSES/Setuptools-MIT.txt` | pypa/setuptools |
| packaging | 26.4 | Apache-2.0 / BSD-2-Clause | exe 内嵌 PYZ | 否 | `LICENSES/Packaging-Apache-2.0.txt`、`LICENSES/Packaging-BSD-2-Clause.txt` | pypa/packaging |
| Segno | 1.6.6 | BSD-3-Clause | exe 内嵌 | 否 | `LICENSES/Segno-BSD-3-Clause.txt` | Segno 上游 |
| BatteryScope UI 字体（Noto Sans SC 子集） | 自定义子集 | SIL OFL 1.1 | `_internal/assets/`、`assets/` | 是（子集化并重命名，非保留字体名） | `LICENSES/OFL-1.1.txt` | Noto/Source Han Sans 上游 |

## 已从正式发布排除的组件

- Windows UCRT 与 Visual C++ v14 x64 运行库由操作系统或用户提供，不分发来自 JDK 或其他软件安装目录的运行库。

- `Qt6Pdf.dll`、`qpdf.dll`、PDFium 相关：未使用（PDF 导出由 Qt PrintSupport 完成）。
- `Qt6VirtualKeyboard.dll`、`qtvirtualkeyboardplugin.dll` 及 `Qt6Qml*.dll`、`Qt6Quick.dll`：程序使用 Windows 系统输入法，不需要 Qt Virtual Keyboard。
- `opengl32sw.dll`（Mesa 软件 OpenGL 回退）：未随包分发。
- 开发/测试工具（pytest、pypdf、Pillow、numpy、fontTools、Cython、Zig）：不随普通用户运行包分发（Cython 生成的本项目 `.pyd` 属项目自身代码）。

## 核验说明

- 最终 ZIP 组件以 `scripts/package_release.py` 打包产物为准；如构建环境变化导致 Qt 插件或 DLL 增减，须同步更新本清单与 `LICENSES/Additional-Runtime-Notices.md`。
- [运行库版本与版权索引](../LICENSES/Additional-Runtime-Notices.md) 链接到本地许可。Setuptools 的 PYZ 子包包括 backports、importlib_metadata、jaraco、more_itertools、packaging、tomli、wheel、zipp，完整 vendored 声明见 [Python-Vendored.txt](../LICENSES/Python-Vendored.txt)。
- PySide6 绑定含 QtCore、QtGui、QtNetwork、QtPrintSupport、QtWidgets。Qt 插件包括 qwindows、qdirect2d、qminimal、qoffscreen、qmodernwindowsstyle、qtuiotouchplugin、qsvgicon、qnetworklistmanager、qcertonlybackend、qopensslbackend、qschannelbackend，以及 qgif、qicns、qico、qjpeg、qsvg、qtga、qtiff、qwbmp、qwebp。另含 qt 和 qtbase 的翻译资源。第三方归属与许可见 [Qt-Third-Party-Notices.txt](../LICENSES/Qt-Third-Party-Notices.txt)。
