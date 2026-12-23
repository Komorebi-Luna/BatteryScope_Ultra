# 安全策略 / Security Policy

## 报告安全问题

请**不要**通过公开 Issue 提交以下内容：

- 真实设备序列号、无线调试地址、配对码、二维码、原始快照；
- 个人 `data/` 目录中的历史记录与配置；
- 可直接利用的漏洞细节与利用代码。

请通过 GitHub 仓库的 **Security → Report a vulnerability**（Security Advisories）私下报告。若入口不可用，可在公开 Issue 中仅请求私下联络方式，勿附敏感信息。

报告时请说明：受影响版本、Windows 版本、复现步骤、影响范围；如需提供日志，请先移除设备序列号、用户名、路径及配对信息。

## 安全边界

- 本软件只读采集电池信息；无线调试涉及用户授权的配对、连接与断开操作，不会修改手机电池参数或获取 Root。
- ADB 调试授权等同于对该电脑的较高信任，请只在可信电脑上授权，并在使用后撤销。
- 发布包未进行商业代码签名，Windows SmartScreen 可能提示“未知发布者”；请从本仓库 Releases 下载并核对 `SHA256SUMS.txt` 中的 SHA-256。
- 程序不要求关闭杀毒软件或系统防护；如安全软件报毒，请先核对文件哈希并通过上述私下渠道反馈。
- 内置 ADB 来自 Google 官方 Android SDK Platform-Tools，保留原始 `NOTICE.txt` 与 `source.properties`；如发现文件被替换，请重新下载发布包。
