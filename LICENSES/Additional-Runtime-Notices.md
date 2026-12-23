# Windows 运行时与第三方许可索引

CPython 3.13.14 x64 来自 [官方 NuGet 发行包](https://www.nuget.org/packages/python/3.13.14)，依赖版本参见 [Windows 外部依赖表](https://github.com/python/cpython/blob/v3.13.14/PCbuild/get_externals.bat)。

| 组件 | 条款 | 随附文件 |
|---|---|---|
| CPython 3.13.14、bzip2 1.0.8 | PSF 及 bzip2 等原始条款 | Python-PSF.txt |
| OpenSSL 3.0.21 | Apache-2.0 | Runtime-Licenses.txt、Apache-2.0.txt |
| libffi 3.4.4 (ABI 8)、Expat 2.8.1 | MIT | Runtime-Licenses.txt |
| XZ 5.2.5 的 liblzma、zlib 1.3.1、mpdecimal 4.0.0 | 公有领域、Zlib、BSD 类 | Runtime-Licenses.txt |
| Cython 3.1.6、Zig 0.13.0 | 构建工具，附生成代码有关声明 | Runtime-Licenses.txt |
| setuptools 84.2.1 内嵌依赖 | 各组件原始条款，保守收录全部 vendored 声明 | Python-Vendored.txt |
| Qt 内置及图片插件依赖 | FreeType、HarfBuzz、libpng、IJG、libjpeg-turbo、TIFF、WebP、Unicode、MPL 数据等各自条款 | Qt-Third-Party-Notices.txt |

Qt 归属信息取自 6.12.1 源码的 qt_attribution.json 和所引用的许可文本，包含可选配置。另附 JPEG 插件版本字符串对应的 3.2.0 声明。Qt 中公共后缀列表等第三方源码随同版 Qt 源码提供。获取与替换说明见 [SOURCE_CODE.md](../SOURCE_CODE.md)。
