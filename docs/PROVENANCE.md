# 开发来源与公开接口说明 / Provenance

## 1. 开发与素材来源

- BatteryScope Ultra 的产品需求、电池健康度计算规则、数据处理流程、界面组织及测试方案由项目维护者设计，并在 AI 编程工具辅助下进行实现、修改与验证；核心健康度逻辑经多机型真机数据核对。
- 项目图标及界面视觉元素由维护者使用程序化绘制（见 `scripts/generate_icon.py`）和 AI 辅助设计工具生成、筛选与调整；未使用第三方应用的图标、截图或界面素材。
- 开发后期曾参考同类 Android 应用对部分厂商接口的使用情况，相关接口名称已通过公开内核资料交叉核验。本项目未在发行内容中包含第三方应用的 APK、反编译代码、原始资源或专有数据库；公开仓库与发布包中不附带任何竞品文件。

## 2. 公开接口依据

电池数据通过用户授权的 ADB 获取，来源包括 Android 系统服务、Linux `power_supply` 接口及设备厂商公开的内核接口：

- Linux Power Supply 类文档：<https://docs.kernel.org/power/power_supply_class.html>
- 欧加系公开内核节点（OnePlus 开源内核 `oplus_configfs.c`）：
  <https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8650/blob/38d50357db2728300a61b6f757f2d3a09651c155/vendor/oplus/kernel/charger/v2/oplus_configfs.c>
  该文件中可查到的接口包括：`battery_fcc`、`battery_rm`、`battery_soh`、`design_capacity`、`battery_manu_date`、`vbat_uv` 等，以及 `oplus_chg` 类与 `battery` 设备的创建。其中 `vbat_uv` 在该内核实现中为阈值语义（`vbat_uv_thr`），本项目不将其作为实时端电压用于功率计算。
- Android 系统电池服务字段（`dumpsys battery`、`BatteryManager`/`HealthInfo` 等）包括 Android 标准接口及厂商扩展字段；不同厂商与系统版本对同一节点的含义、单位、权限可能存在差异，相关读数仅供参考。

## 3. 与第三方应用的关系

- 本项目与 DevCheck、加加电池等任何第三方应用无关联、无合作、无官方授权；仅为说明开发来源而提及名称，未使用其 Logo、界面素材、代码或数据库。
- 项目历史中曾对公开 APK 做过只读字符串级比对（结果保存在仓库外私人开发档案，不随项目公开）；该比对仅用于内部核查，不应被理解为法律意义上的“无相似性鉴定”。
- 不同设备厂商及系统版本可能对相同接口采用不同含义、单位或权限策略，相关读数仅用于参考。

## 4. 法律说明

本记录为项目维护者的技术来源说明，不构成法律意见；如涉及正式法律争议，请以具备资质的专业机构鉴定为准。
