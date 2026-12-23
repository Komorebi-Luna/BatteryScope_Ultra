# 运行时附加第三方声明 / Additional Runtime Notices

本文件补充 `THIRD_PARTY_NOTICES.md` 中随 Python 运行时与打包产物分发的底层组件。完整许可文本优先采用 `LICENSES/` 中的官方文本；标准许可正文同时可通过下列官方地址核对。

| 组件 | 实际版本/来源 | 许可 | 发布包位置 | 说明 / 版权 | 文本与来源 |
|---|---|---|---|---|---|
| OpenSSL | 3.5.7（`libcrypto-3-x64.dll`、`libssl-3-x64.dll`） | Apache-2.0 | `_internal/` | Copyright The OpenSSL Project Authors；由 CPython Windows 构建收集 | 许可全文 `LICENSES/Apache-2.0.txt`；<https://github.com/openssl/openssl/tree/openssl-3.5.7> |
| libffi | 8（`libffi-8.dll`） | MIT | `_internal/` | Copyright (c) 1996-2024 Anthony Green, Red Hat, Inc and others | <https://github.com/libffi/libffi/blob/master/LICENSE> |
| Expat | CPython 3.13.14 内置（`pyexpat.pyd`） | MIT | `_internal/` | Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper；Copyright (c) 2001-2023 Expat maintainers | <https://github.com/libexpat/libexpat/blob/master/expat/COPYING> |
| bzip2 | CPython 3.13.14 内置（`_bz2.pyd`） | bzip2-1.0.6（BSD 类） | `_internal/` | Copyright (c) 1996-2019 Julian R Seward | <https://sourceware.org/bzip2/> |
| xz / liblzma | CPython 3.13.14 内置（`_lzma.pyd`） | 0BSD / Public Domain | `_internal/` | Copyright (c) Lasse Collin；部分文件额外适用 LGPL-2.1+（详见上游） | <https://github.com/tukaani-project/xz/blob/master/COPYING> |
| zlib | CPython / Qt 运行时内置 | zlib License | `_internal/` | Copyright (c) Jean-loup Gailly and Mark Adler | <https://zlib.net/zlib_license.html> |
| libpng / libjpeg-turbo / libwebp / libtiff / giflib 等 Qt 图片插件依赖 | 随 Qt 6.12.1 官方构建及插件分发 | 各自开源许可（libpng、IJG/libjpeg-turbo、BSD 类等） | `_internal/PySide6/plugins/imageformats/`、`_internal/PySide6/Qt6Gui.dll` | 保留 Qt 官方插件原样，未修改；详见 Qt 6.12.1 源码 `qtbase/src/3rdparty/` 下对应 LICENSE 文件 | <https://download.qt.io/archive/qt/6.12/6.12.1/single/>（Qt 源码 `LICENSES/` 与 `src/3rdparty`） |
| Microsoft Visual C++ Runtime | `VCRUNTIME140.dll`、`VCRUNTIME140_1.dll`、`MSVCP140*.dll`、`ucrtbase.dll`、`api-ms-win-*.dll` | Microsoft Visual C++ Redistributable 再分发条款（非开源许可） | `_internal/` | 由 PyInstaller / CPython 构建环境收集；按 Microsoft 再分发允许范围随应用分发 | <https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files>；<https://visualstudio.microsoft.com/license-terms/> |
| setuptools | 84.2.1（PyInstaller PYZ 收集） | MIT | exe 内嵌 PYZ | Copyright (c) Python Packaging Authority | `LICENSES/Setuptools-MIT.txt`；<https://github.com/pypa/setuptools> |
| packaging | 26.4（PyInstaller PYZ 收集） | Apache-2.0 或 BSD-2-Clause | exe 内嵌 PYZ | Copyright (c) Donald Stufft and individual contributors | `LICENSES/Packaging-Apache-2.0.txt`、`LICENSES/Packaging-BSD-2-Clause.txt`；<https://github.com/pypa/packaging> |
| PyInstaller runtime hooks | 6.22.3 | GPL-2.0-or-later with Bootloader Exception | exe 内嵌 | Copyright PyInstaller Development Team；实际随包包含 bootloader、runtime hooks（如 `pyi_rth_pyside6`、`pyi_rth_pkgutil`、`pyi_rth_setuptools` 等，以最终构建 PYZ 为准） | `LICENSES/PyInstaller-GPLv2-with-exception.txt`；<https://github.com/pyinstaller/pyinstaller> |
| Cython | 3.1.6（仅构建期生成 `.pyd`） | Apache-2.0 | 不随运行包分发工具本体 | Copyright (c) Cython Developers；生成代码中如含其运行时片段适用其许可 | <https://github.com/cython/cython>；`LICENSES/Apache-2.0.txt` |
| Zig | 0.13.0（仅构建期编译器） | MIT | 不随运行包分发 | Copyright (c) Zig contributors | <https://github.com/ziglang/zig> |

说明：
- 上述底层运行时组件由 CPython 3.13.14 与 Qt/PySide6 官方二进制分发，本项目未修改其二进制；部分组件未在发布包中附带独立的完整许可全文，正式公开发布前应以官方对应版本源码/安装包中的许可文本为准，并在后续版本中补齐到 `LICENSES/`。
- `docs/THIRD_PARTY_INVENTORY.md` 记录最终 ZIP 的实际文件清单与组件对应关系；如构建环境变化导致实际分发的 DLL/插件变化，须同步更新本文件。
