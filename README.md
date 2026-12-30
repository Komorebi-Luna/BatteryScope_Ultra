# BatteryScope Ultra V4.3.1

**Windows 桌面端 Android 电池健康度与充电功率观测工具**：通过已授权的 ADB（USB 调试或无线调试）只读采集电池信息，测量满充容量、健康度、厂商 SOH，并显示实时充电功率曲线、导出检测报告。

- 免 Root、手机端无需安装任何 App
- 主程序解压运行，内置 ADB，无需配置 Python / Android Studio / ADB 环境
- 主要在本机运行，无广告、使用统计或开发者遥测；不主动向开发者服务器上传设备信息、检测结果或历史记录（详见 [PRIVACY.md](PRIVACY.md)）
- 开源协议：**GPL-3.0-only**

> ⚠️ 电池健康度受满充状态、温度、电量计学习及系统权限影响，所有读数**仅供参考**，不构成维修、保修或售后依据。本项目为个人开源项目，与各手机厂商及 AI 服务商无任何关联。

## 下载与使用

请到本仓库的 **Releases** 页面下载最新 Windows 发布包：

- 文件名：`BatteryScope_Ultra_V4.3.1_Windows_x64.zip`
- 解压后得到 `BatteryScope Ultra V4.3.1/` 目录，双击其中的 `BatteryScope_Ultra_V4.3.1.exe` 即可运行
- 系统要求：Windows 10（1809 及以上）/ Windows 11 x64。若电脑缺少微软 Visual C++ v14 x64 运行库，请先安装微软官方组件（安装时可能需要管理员权限） https://aka.ms/vs/17/release/vc_redist.x64.exe
- 发布包采用 PyInstaller **onedir** 布局（exe + `_internal/` 依赖目录），Qt/PySide6 动态库为独立文件，便于审计与按 LGPL-3.0 替换
- 发布包内包含 `使用说明.txt`、`更新日志.txt`、`LICENSE`、`THIRD_PARTY_NOTICES.md` 与 `LICENSES/` 全部许可文本
- 当前 exe 未做商业代码签名，Windows SmartScreen 可能提示“未知发布者”，请核对 Release 说明中的 SHA-256 后运行

## 选择检测方式

连接手机并授权 USB 调试或无线调试，按官方规格填写典型容量（额定容量选填）并选好电芯类型。

- **充电测容（V4.3 改进）** 适合 Android 14 以下或无法直读健康度的手机。用 USB 连电脑充电，或通过无线调试连接并另接充电器。打开「充电测容」，点击「开始测容」。一次测量即可出结果，建议尽量息屏并保持电脑唤醒。可手动结束或选择 80%、90%、100% 为测容终点。结束采样后手机仍会充电。
- **电池概览** 用于查看系统提供的容量、厂商健康度与原有推算结果。建议充至 100% 后加充 20–40 分钟，连接电脑、息屏静置 2 分钟再重新采集。

### 充电测容如何计算

约每 3 秒读取电池电量、温度及可用的计量数据。优先使用电量计（Charge counter）的净增量。电量计缺失、停滞或只随百分比跳变时，若从起点有连续的电池电流读数，可按实际采样间隔做梯形积分。计量对象是进入电池的净电荷量。两路数值不相加。

**采用多个区间的容量中位数。** 电量跳字位置采用相邻读数的中点，排除起止时未走完的电量刻度。每个区间按净充入量除以电量增幅估算满充容量，再取中位数，除以典型容量（缺失时用额定容量）得到估算健康度。双电芯默认为已合计，确认数据为单芯口径后才选择 ×2。

- **快速初估** 电量上升 3 个百分点、持续 30 秒且取得 10 次有效采样后，数据满足条件即可显示初估。短区间易受电量取整影响，继续充电会滚动更新。
- **单次保存** 电量上升 10 个百分点、持续 2 分钟且取得至少 30 次采样及 10 个有效区间，结果无异常时可点「结束并保存」或「保存本次」。近期中位数从第 1 次开始显示，包含合格的本次预览。复测可选，按同设备、容量基准、倍率和计量方式保留最近 5 次。区间可能重叠，区间数不代表独立测试次数。
- **双电芯校验** 选择串联双电芯后，主倍率按电量计口径设置。若两路存在稳定的两倍关系，程序分别核对整段和三个不重叠的采样段。符合条件时只调整对照电流的倍率，显示原始和换算后的差异。电量计本身的净增量不会因两路比例而翻倍。
- **质量检查** 同口径差异达到 15% 或区间波动过大时暂停显示健康度。温度可读时，达到 40 °C 提示复测，达到 45 °C 结束采样。阈值为经验筛选条件，不保证测量精度。导出的 CSV 保留电流原值、换算倍率和初估标记。
- 仅有电量百分比时无法测容。系统电量校正、温度及后台负载会影响结果。详见 [使用说明](使用说明.txt)。

[查看 V4.3.1 更新日志](docs/CHANGELOG-V4.3.1.md) · [查看 V4.3 更新日志](docs/CHANGELOG-V4.3.md) · [查看 V4.2 更新日志](docs/CHANGELOG-V4.2.md) · [查看 V4.1 更新日志](docs/CHANGELOG-V4.1.md) · [查看 V4.0 更新日志](docs/CHANGELOG-V4.0.md)

## 界面预览

![V4.3 充电测容演示](docs/screenshots/charge-session.png)

以下为 V3.3 既有功能截图。

| 补充容量 / 千问搜索 | 实时监控 | 历史记录（置信度标记） |
|---|---|---|
| ![补充容量](docs/screenshots/capacity-ai-search.png) | ![实时监控](docs/screenshots/monitor.png) | ![历史记录](docs/screenshots/history-confidence.png) |

## 功能特性

- **电池健康度**：满充容量 FCC、额定/典型双口径 SOH、厂商 SOH（如 `batt_soh`）对照；不内置机型额定/典型容量数据库，容量基准由用户按官网规格手动填写并按机型保存（部分已验证机型保留针对设备上报方式的兼容规则，如双电芯容量折算）
- **电芯类型必选**：新机型需手动勾选「单电芯」或「串联双电芯」；用于电池端功率相关的电压换算（概览采集与实时监控；串联双电芯且系统只报单节电压时 × 2），不改变 FCC、SOH、容量基准和健康度评级规则
- **连接方式**：USB 调试 + 无线调试（Android 11+ 扫码或配对码），合并本机 5037 / 15037 两个 ADB 服务，内置 Platform-Tools
- **实时监控**：默认 1 秒采样，功率曲线（纵轴每格 10 W、不设固定上限）+ 电量时间曲线（每 20% 一格），摘要条显示时段、时长、电量起止（`电量 63% → 61%（-2%）`）与能量变化，支持导出高清 PNG
- **监控中可刷新**：实时监控运行期间可返回电池概览点击「刷新设备」或「重新采集」，无需先停止监控，监控继续采样且已采集曲线保留；只有刷新发现当前手机已下线时才自动结束本次监控。切换另一台手机、管理无线连接或开始充电测容前仍需先停止监控
- **检测报告**：一键导出 PNG / PDF，含三框指南（建议测试条件 / USB 调试 / 无线调试）
- **历史记录**：20 列 CSV，按物理设备分组；未充到 100% 的记录标记「置信度低」、健康度标「参考」，仅保留在列表、不参与趋势曲线
- **读取诊断**：逐项列出数据来源及每个内核节点的可读 / 部分受限 / 权限受限状态
- **AI 搜索**：容量补充页内置“使用千问网页版搜索”，复制含机型代号的原厂电池规格提问（典型容量、额定容量、单电芯或双电芯）并打开千问网页版，由用户自行粘贴发送
- **退出释放**：正常关闭时会保守尝试释放本实例启动的 ADB 服务（5037 仅在启动前未监听时停止；15037 仅在本实例打开无线调试且之前未监听时停止）。若同时运行其他 ADB 工具或多个软件实例，连接状态可能受到影响

## 隐私与安全

- 电池检测过程中仅执行信息读取操作，不主动修改手机电池状态、重置电池统计、安装应用或获取 Root；无线调试涉及用户授权的配对、连接与断开操作
- 历史、配置、快照仅保存在本机 `data/`（程序目录不可写时回退到 `%LOCALAPPDATA%\BatteryScope Ultra\data`），源码仓库不包含任何个人数据
- “使用千问网页版搜索”会把包含机型的查询文本复制到剪贴板（覆盖当前剪贴板）并打开第三方网页 `https://www.qianwen.com/`，是否提交由用户决定；查询文本不包含序列号、无线地址、历史或快照
- 请仅在信任的电脑上授权 USB/无线调试；`--snapshot` 生成的原始快照可能包含序列号，分享前请自行检查

## 使用与开发

在 Windows x64 上使用 Python 3.13。当前验证环境：Python 3.13.14、PySide6 6.12.1、PyInstaller 6.22.3。目标系统为 Windows 10 1809 及以上和 Windows 11 x64，不支持 32 位系统。

```powershell
python -m pip install -r requirements-dev.txt

python app.py --demo        # 演示模式（无需手机）
python app.py               # 正常运行
python charge.py --help     # 命令行版本
python tests/run_all.py --require-all   # 全量自动化测试
```

### 构建 Windows 发布版

请在全新的工作副本里构建，避免覆盖已在使用的 dist 目录。使用带头文件和导入库的 CPython 3.13.14 x64，并将 Zig 0.13.0 放入 PATH 或用环境变量 ZIG_EXE 指定 zig.exe 的绝对路径。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build-lock.txt
.\.venv\Scripts\python.exe scripts/build_official.py
```

脚本重新编译 9 个原生模块，运行完整测试（跳过用例会阻止构建），生成 onedir 目录，检查图标、运行 EXE 自检并核对 ZIP 内容。发布包保存在 `release/` 下。请按 [SOURCE_CODE.md](SOURCE_CODE.md) 同步提供本项目和 Qt、PySide6、Shiboken6 的对应源码。

## 项目结构

- `app.py`：六个页面（概览、实时监控、充电测容、历史记录、读取诊断、设置）、设备切换与线程生命周期。连接未填写容量基准的新机型会弹出补充窗口；达到 100% 后加充 20–40 分钟、连接后息屏静置 2 分钟再点击重新采集。
- `charge.py`：ADB、解析、充电测容、FCC/SOH 回退、配置、20 列历史 CSV 与命令行。不内置机型容量库；容量基准来自用户手动填写；电芯类型用于概览与实时监控的电压和功率换算；内核节点被拒且系统服务无电流字段时（如部分 vivo / iQOO）会标记权限受限，实时监控在充电时用 `Charge counter` 约 30 秒变化估算均流并标注“估算”。
- `wireless.py`：无线调试（mDNS、配对、连接、15037 独立服务）。
- `windows_runtime.py`：将内置 ADB 按内容摘要缓存到用户目录，程序目录不可写时的数据目录回退。
- `ui/`：`optics.py`、`theme.py`、`charts.py` 负责液态玻璃视觉与图表，`report.py` 负责 PNG/PDF/监控图导出，`wireless.py` 为无线调试 UI。
- `tests/`：单元、回归与离屏 UI 测试。
- `scripts/`：构建、原生编译、字体子集、版本信息与发布打包脚本。
- `assets/`：图标与随附字体（含 OFL 许可）。
- `docs/`：开发来源说明（`PROVENANCE.md`）与界面截图。
- `LICENSES/`、`THIRD_PARTY_NOTICES.md`：第三方组件许可文本与声明。

> `data/` 为本地运行数据目录，已在 `.gitignore` 中忽略，不随仓库分发；首次运行或保存配置时自动创建。

## 开源许可与第三方组件

本项目代码以 **GNU General Public License v3.0（GPL-3.0-only）** 开源，详见 [LICENSE](LICENSE)。

发布包与源码包含的第三方组件：

- **Qt / PySide6 / Shiboken6 6.12.1** — LGPL-3.0（发布包采用 onedir 布局，Qt 动态库独立可替换；许可与源码链接见 [Qt-LGPLv3-NOTICE.txt](LICENSES/Qt-LGPLv3-NOTICE.txt)）
- **Android SDK Platform-Tools（ADB）37.0.1** — Apache-2.0及各组件许可（保留原始 `NOTICE.txt` 与 `source.properties`）
- **Python 3.13.14** — PSF License
- **PyInstaller 6.22.3** — GPL-2.0-or-later with Bootloader Exception
- **Segno 1.6.6** — BSD-3-Clause
- **BatteryScope UI 字体（Noto Sans SC 子集）** — SIL OFL 1.1

完整说明与许可全文见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[docs/THIRD_PARTY_INVENTORY.md](docs/THIRD_PARTY_INVENTORY.md)、[SOURCE_CODE.md](SOURCE_CODE.md) 与 [LICENSES/](LICENSES/)；隐私、安全与贡献说明见 [PRIVACY.md](PRIVACY.md)、[SECURITY.md](SECURITY.md)、[CONTRIBUTING.md](CONTRIBUTING.md)。

软件内「设置 → 开源许可与第三方组件」以与主界面一致的液态玻璃弹窗和只读富文本排版展示上述随包文档：Markdown 正常渲染标题、表格与链接，纯文本许可证以等宽字体换行显示，可通过下拉框切换全部文档。

## 开发来源与非关联声明

- 核心健康度逻辑由项目作者独立实现；开发后期曾查看 DevCheck、加加电池两款公开 APK 的功能与公开节点，未复制其代码、文案或素材。详见 [docs/PROVENANCE.md](docs/PROVENANCE.md)。
- 本项目与 Google/Android、一加、OPPO、realme、vivo/iQOO、小米、三星、荣耀及阿里巴巴/千问等公司无任何关联或官方授权；文中出现的机型代号与厂商名称仅用于描述兼容性。
- 软件按“现状”提供，不附带任何明示或默示担保；检测结果仅供参考。
