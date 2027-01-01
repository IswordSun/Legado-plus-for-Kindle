# <img src="device/assets/launch-icon.png" width="34" align="absmiddle" alt=""> 开源阅读plus

**Legado plus for Kindle** · 在已越狱的 Kindle 上读书、追连载，换到[安卓手机](https://github.com/IswordSun/Legado-plus-for-Android)接着读。

**[下载 v0.7.7 安装包](https://github.com/IswordSun/Legado-plus-for-Kindle/releases/download/v0.7.7/kindle-legado-0.7.7-install.zip)** · [安装指南](release/INSTALL.md) · [更新说明](release/CHANGELOG-0.7.7.md)

> **WebDAV 升级提醒**　先在旧版同步并备份，再升级所有设备。Kindle v0.7.6 和安卓 v0.1.5 起使用新目录。[迁移步骤](#跨设备续读)

| 书架与导航 | 真机阅读 | 图文混排 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/voyage-shelf.png" width="268" alt="书架顶部保留上次阅读，底部左侧切换栏目，右侧翻页">](docs/screenshots/voyage-shelf.png) | [<img src="docs/screenshots/reader.png" width="268" alt="Kindle Voyage 上的《红楼梦》第一回，繁体正文带夹注">](docs/screenshots/reader.png) | [<img src="docs/screenshots/illustrated.png" width="268" alt="《灯塔来信》的黑白插图随正文排版">](docs/screenshots/illustrated.png) |

<details>
<summary>更多截图 · 追更、段评、排版、统计与设置</summary>

| 筛选新章 | 离线阅读 | 段落评论 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/updates.png" width="268" alt="在目录中只看新章，跨卷下载更新">](docs/screenshots/updates.png) | [<img src="docs/screenshots/offline.png" width="268" alt="在图书详情中查看已缓存的章节并补齐缺图">](docs/screenshots/offline.png) | [<img src="docs/screenshots/comments.png" width="268" alt="点正文段落旁的气泡阅读评论">](docs/screenshots/comments.png) |

| 排版设置 | 阅读统计 | 快速启动 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/typography.png" width="268" alt="调整字体、字重和页边距时预览正文">](docs/screenshots/typography.png) | [<img src="docs/screenshots/voyage-stats.png" width="268" alt="近半年阅读热力图和本周阅读时长">](docs/screenshots/voyage-stats.png) | [<img src="docs/screenshots/voyage-settings.png" width="268" alt="应用设置里的实验性快速启动开关默认关闭">](docs/screenshots/voyage-settings.png) |

</details>

《红楼梦》截自 Voyage 真机，其余为 Voyage、Paperwhite 2 和 6 的固件模拟器截图。部分界面为早期版本，点图可放大。

## 安装与升级

- **首次安装**　需要 KUAL 或 SH_Integration / Scriptlets 文档启动器。解压后把 `kindle-legado/` 和 `fonts/` 复制到 Kindle 根目录，合并同名目录并保留已有字体。按[安装指南](release/INSTALL.md#首次安装)复制启动文件，安全弹出并拔掉 USB 后打开「开源阅读plus」。
- **已有旧版**　v0.7.4 起可在「我的 → [在线升级](release/ONLINE-UPDATE.md)」更新（旧版入口在「设置」）。v0.7.3 及更早版本请先备份，用 USB [手动升级一次](release/INSTALL.md#升级与回退)。

## 开始阅读

底部导航为「书架、发现、我的」，右侧保留翻页键。旧版的「搜书」和「设置」分别对应「发现」和「我的」。

- **导入本地书**　把文件放进 `kindle-legado/inbox/books/`，断开 USB 后点「书架 → 导入 → 本地书籍」。支持无 DRM 的 TXT、EPUB、MOBI、AZW3、PDF、CBZ 等文件。[格式与大小限制](release/INSTALL.md#本地书格式与大小)
- **无线传书**　点「书架 → 导入 → Wi-Fi 传书」。用同一 Wi-Fi 下的手机或电脑打开屏幕上的地址，输入访问码，可[批量发送书籍、字体、词典、书源和休眠壁纸](release/INSTALL.md#用-wi-fi-传文件)。
- **阅读与批注**　长按正文可划线、写笔记、查词或搜索全书。竖排 EPUB 支持小字夹注，在线书可在详情页补齐缺图。
- **追连载**　应用不内置或提供书源。在「发现 → 书源管理 → 导入 / 订阅」添加可信的 Legado 3.0 书源，按需[登录](release/SOURCE-COMPATIBILITY.md#在-kindle-上登录书源)。在目录点「只看新章 → [下载新章](release/SOURCE-COMPATIBILITY.md#只下载新章)」，可一次下载分散在各卷的更新。
- **快速启动**　「我的 → 快速启动（实验性）」默认关闭。Voyage 通过设备检查后也可开启，退出应用再打开即可生效。[适用条件与恢复常规启动](release/INSTALL.md#升级与回退)

## 跨设备续读

两端使用同一个 WebDAV 地址和账号，无需配对。[旧版迁移](docs/webdav-v2.md)时保留原地址和旧目录，应用会自动创建 `LegadoPlus/`，只迁移已开启的项目。迁移后请停用旧版，避免新记录留在旧目录。

1. 在「我的 → 云端同步」填写账号信息，再进「同步内容」选择项目。安卓端在「我的 → WebDAV」选择对应项目。
2. 如需同步分组和置顶，Kindle 开启「分组与书源」，手机开启「书架分组和置顶」。
3. 先同步有阅读记录的设备，再到另一台同步并核对书架、进度、书签和笔记。Kindle 在「云端同步」页点「立即同步」。

开启自动同步和书架同步后，支持的本地原书也会上传。自备字体和离线词典默认关闭，可分别开启并[按需下载](release/INSTALL.md#按需下载字体和词典)。

## 文档与许可

[历史版本](https://github.com/IswordSun/Legado-plus-for-Kindle/releases) · [常用设置](release/INSTALL.md#常用设置) · [书源兼容性](release/SOURCE-COMPATIBILITY.md) · [评论解析规则](docs/评论解析规则.md) · [项目结构](docs/README.md) · [源码构建](release/SOURCE.md) · [测试指南](tests/README.md)

Copyright © 2026 IswordSun · [AGPL-3.0-only](LICENSE) · [第三方组件与许可](release/COMPONENTS.md)
