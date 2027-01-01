# Kindle 版项目结构

[安装与使用](../release/INSTALL.md) · [构建与复现](../release/SOURCE.md) · [运行测试](../tests/README.md) · [组件与许可](../release/COMPONENTS.md)

## 按功能找代码

| 功能 | 界面与设备 | 数据与规则 |
| --- | --- | --- |
| 书架、分组、下载 | [书架入口](../native/library.c)、[书架控件](../native/shelf/) | [书目、分组与统计](../engine/library/) |
| 正文、批注、词典 | [阅读入口](../native/reader.c)、[阅读工具](../native/reading/) | [本地书籍](../engine/local_books.rs)、[文件解析](../engine/document_import.rs)、[词典](../engine/dictionaries.rs) |
| 书源、登录、评论 | [登录界面](../native/login/)、[评论列表](../native/reading/reviews.c) | [书源](../engine/sources/)、[脚本](../engine/scripts/)、[共用规则](../engine/rules/)、[评论规则](评论解析规则.md)、[公开阅读配置](公开阅读配置.md) |
| 云端同步、跨端兼容 | [设置](../native/settings/) | [WebDAV V2](webdav-v2.md)、[同步引擎](../engine/sync/)、[安卓数据兼容](../engine/android/) |
| Wi-Fi 传书、系统维护 | [网络与壁纸](../native/settings/)、[启动和休眠](../device/) | [网页和传输服务](../engine/transfer/)、[更新与维护](../engine/system/) |

## 构建时各目录怎么配合

- [build-native.sh](../scripts/build-native.sh) 编译 [原生界面](../native/) 和 [设备核心](../native/core/)。屏幕、输入和排版相关代码在核心目录。
- [build-worker.sh](../scripts/build-worker.sh) 把 [工作进程](../engine/worker.rs) 和各模块复制到固定版本的上游源码树，并应用 [reader-core 补丁](../engine/patches/)。新增或移动模块时同步检查复制清单。
- [build-test-artifacts.sh](../scripts/build-test-artifacts.sh) 从指定 Git 提交构建两套 ARM 程序。[package-test.py](../scripts/package-test.py) 生成并验证安装包和源码包。构建缓存位于 `.build/`，本地发布产物位于 `dist/`。
- [发布文档](../release/) 保留各版本说明、在线升级说明和许可文件。历史发布页直接引用这些路径。
