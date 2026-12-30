# 第三方组件与许可声明 / Third-Party Notices

BatteryScope Ultra 原创源代码与文档以 **GPL-3.0-only** 发布，完整条款见根目录 [LICENSE](LICENSE) 与 [LICENSES/GPL-3.0.txt](LICENSES/GPL-3.0.txt)。第三方组件继续适用各自许可。实际分发清单见 [docs/THIRD_PARTY_INVENTORY.md](docs/THIRD_PARTY_INVENTORY.md)，对应源码获取方式见 [SOURCE_CODE.md](SOURCE_CODE.md)。

## 1. 实际随发布包分发的主要组件

| 组件 | 版本 | 协议 | 发布包内位置 | 是否修改 |
|---|---|---|---|---|
| Qt 6（Core、Gui、Widgets、PrintSupport、Svg、Network、OpenGL 及实际收集的插件） | 6.12.1 | LGPL-3.0（另有 GPLv3/商业授权） | `_internal/PySide6/` | 否，动态库独立可替换 |
| PySide6 / Shiboken6 | 6.12.1 | LGPL-3.0 / GPLv3 | `_internal/PySide6/`、`_internal/shiboken6/` | 否 |
| Android SDK Platform-Tools（ADB，仅 5 个原始文件） | 37.0.1 | Apache-2.0（所含其他第三方组件适用其各自许可） | `_internal/platform-tools/`，运行时由 `windows_runtime.py` 缓存到用户目录 | 否；保留原始 `NOTICE.txt` 与 `source.properties` |
| CPython Windows runtime（由 PyInstaller 收集，非独立官方 embeddable ZIP） | 3.13.14 | PSF License | `_internal/python313.dll` 及标准库扩展 | 否 |
| OpenSSL | 3.0.21 | Apache-2.0 | `_internal/libcrypto-3.dll`、`libssl-3.dll` | 否 |
| libffi / Expat / bzip2 / liblzma / zlib / mpdecimal | 随 CPython 构建 | [各自条款](LICENSES/Additional-Runtime-Notices.md) | `_internal/` | 否 |
| PyInstaller（bootloader、runtime hooks） | 6.22.3 | GPL-2.0-or-later with Bootloader Exception，运行时钩子适用 Apache-2.0 | exe 内嵌 | 否 |
| setuptools | 84.2.1 | MIT | exe 内嵌 PYZ | 否 |
| packaging | 26.4 | Apache-2.0 / BSD-2-Clause | exe 内嵌 PYZ | 否 |
| Segno | 1.6.6 | BSD-3-Clause | exe 内嵌 | 否 |
| BatteryScope UI 字体（Noto Sans SC 子集） | 随项目 | SIL OFL 1.1（已重命名字体族 `BatteryScope UI SC`，保留原版权与 OFL） | `_internal/assets/`、`assets/` | 是（子集化/重命名） |

详见 [Python 嵌套依赖](LICENSES/Python-Vendored.txt)、[底层运行库](LICENSES/Runtime-Licenses.txt) 和 [Qt 内置第三方声明](LICENSES/Qt-Third-Party-Notices.txt)。Windows UCRT、Microsoft Visual C++ x64 运行库由系统或用户安装，本包不附带其 DLL。

## 2. 从正式发布中排除的组件

Qt Virtual Keyboard（GPLv3）、Qt PDF / PDFium、Qt QML/Quick 及其依赖、`opengl32sw.dll` 不随正式包分发（见 `BatteryScope_Ultra.spec` 过滤规则）。因此本说明不再把它们列为随包组件，也不会把全部 Qt 组件笼统归为 LGPL。

## 3. Qt / PySide6 LGPL-3.0 合规与替换方式

- 本项目未修改 Qt/PySide6/Shiboken6 源码或二进制。
- 正式包为 **PyInstaller onedir**：`BatteryScope_Ultra_V4.3.1.exe` 与 `_internal/` 内的 Qt/PySide6 动态库分离存放，用户可替换动态库并调试修改。替换与重建步骤见 [SOURCE_CODE.md](SOURCE_CODE.md)。
- 完整 LGPLv3 与 GPLv3 文本见 `LICENSES/LGPL-3.0.txt`、`LICENSES/GPL-3.0.txt`；Qt 声明见 `LICENSES/Qt-LGPLv3-NOTICE.txt`。源码获取方式见 [SOURCE_CODE.md](SOURCE_CODE.md)。

## 4. ADB / Android Platform-Tools

- 本项目随附 Android SDK Platform-Tools 37.0.1 中的 ADB 客户端及 Windows USB 支持组件。相关 AOSP 代码主要采用 Apache License 2.0，所含其他第三方组件继续适用其各自许可证。
- 随包保留 Google 官方发行的原始 `NOTICE.txt` 和 `source.properties`，相关二进制未修改；许可全文见 `LICENSES/Apache-2.0.txt` 与 `LICENSES/Android-Platform-Tools-NOTICE.txt`。
- 来源：<https://dl.google.com/android/repository/platform-tools_r37.0.1-win.zip>；AOSP ADB/Windows USB 源码：<https://android.googlesource.com/platform/packages/modules/adb/>、<https://android.googlesource.com/platform/development/>。

## 5. 字体与 Segno

- `assets/BatteryScopeUI.ttf`：Noto Sans SC / Source Han Sans 子集，原始版权 Adobe 2014–2021，保留字体名 “Source”；本项目已重命名字体族为 `BatteryScope UI SC`（PostScript 名 `BatteryScopeUISC-Regular`），不单独售卖字体。许可见 `LICENSES/OFL-1.1.txt`、`assets/OFL.txt`。
- Segno 1.6.6：BSD-3-Clause，许可见 `LICENSES/Segno-BSD-3-Clause.txt`、`assets/Segno-LICENSE.txt`。

## 6. 商标、非关联与免责声明

BatteryScope Ultra 是个人开源项目，与 Google/Android、一加、OPPO、realme、vivo/iQOO、小米、三星、荣耀、阿里巴巴/通义千问等公司无任何关联、合作、赞助或官方授权；文中机型代号与厂商名称仅用于客观描述兼容性与数据来源。软件按“现状”提供，电池健康度等读数受系统权限、满充状态、温度与电量计学习影响，仅供参考，不构成维修、保修或售后依据；详见 [LICENSE](LICENSE) 与 [PRIVACY.md](PRIVACY.md)。
