<img src="device/assets/launch-icon.png" width="64" alt="开源阅读plus">

# Legado plus for Kindle

「开源阅读plus」适用于已越狱的 Kindle。你可以读本地书、追连载，也可以通过 WebDAV 在多台 Kindle 之间同步书架、阅读进度、书签和笔记。

**[下载 v0.7.6 安装包](https://github.com/IswordSun/Legado-plus-for-Kindle/releases/download/v0.7.6/kindle-legado-0.7.6-install.zip)** · [安装指南](release/INSTALL.md) · [更新说明](release/CHANGELOG-0.7.6.md)

**使用 WebDAV 的读者请先同步再升级。** 新版会把已开启的内容迁移到 `LegadoPlus/`。保留原服务器地址和旧目录，各设备都升级后再继续阅读。[查看迁移说明](docs/webdav-v2.md)

- **首次安装**　请先安装 KUAL 或 SH_Integration / Scriptlets 文档启动器。
- **从 v0.7.3 及更早版本升级**　请先备份，再用 USB [手动升级一次](release/INSTALL.md#升级与回退)。v0.7.2 和 v0.7.3 即使检测到新版，也可能提示「无法保存更新」。
- **从 v0.7.4 起**　可从「设置 → [在线升级](release/ONLINE-UPDATE.md)」检查和下载。

## 阅读与追更

- **本地阅读**　通过 USB 或 Wi-Fi 传入 TXT、EPUB、MOBI、AZW3、PDF、CBZ 等[本地文件](release/INSTALL.md#本地书格式与大小)。长按正文选中文字，可以划线、写笔记、查词或搜索全书。
- **连载追更**　自行导入 Legado 3.0 书源后即可搜书。书架显示未读新章数，在目录点「只看新章 → 下载新章」，就能一次下载分散在各卷的更新。
- **书源登录**　导入可信书源后，在「搜书」的书源列表点「登录」。支持的站点可用表单、扫码或授权码登录，具体方式见[书源登录说明](release/SOURCE-COMPATIBILITY.md#在-kindle-上登录书源)。
- **Wi-Fi 传书**　在「书架 → 导入 → Wi-Fi 传书」打开传输页，用同一网络的手机或电脑[批量传入书籍、字体、词典、书源和壁纸](release/INSTALL.md#用-wi-fi-传文件)。
- **跨设备续读**　在一台 Kindle 上换源后，通过 WebDAV 同步，另一台装有相同书源的 Kindle 可以接着读选定的版本。
- **字体与词典**　在「设置 → 云端同步 → 同步内容」分别开启[自备字体或离线词典同步](release/INSTALL.md#按需下载字体和词典)。在另一台 Kindle 或[安卓版](https://github.com/IswordSun/Legado-plus-for-Android)上按需下载。
- **图文阅读**　支持竖排 EPUB、小字批注和随正文排版的 SVG 插图。图书详情会显示从当前章起能连续离线读多少章，还能按需下载正文、补齐插图。
- **快捷面板**　从书库顶部下拉或轻点状态栏，即可选择 Wi-Fi、切换蓝牙或调节亮度。选择 Wi-Fi 后，面板会自动刷新连接结果。可用控件随机型而异。
- **快速启动**　在「设置 → 快速启动（实验性）」中开启，默认关闭，仅在本机生效，下次打开应用时切换。Kindle Voyage 通过固件、系统服务和压感翻页键检查后也可开启。检查未通过、初代 Kindle Touch 或启用了锁屏密码的设备沿用常规启动。如遇显示异常，可在 `kindle-legado` 目录新建空文件 `.strict-isolation`，让下次启动恢复常规模式。

Legado plus for Kindle **不内置或提供书源**。阅读本地书无需导入书源。

## 界面预览

点击图片可查看原图。

| 书源登录 | Wi-Fi 连接确认 | 在线升级 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/login.png" width="320" alt="书源登录">](docs/screenshots/login.png) | [<img src="docs/screenshots/wifi.png" width="320" alt="Wi-Fi 连接确认">](docs/screenshots/wifi.png) | [<img src="docs/screenshots/upgrade.png" width="320" alt="在线升级">](docs/screenshots/upgrade.png) |

| 书架分组 | 真机阅读 | 快捷面板 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/shelf.png" width="320" alt="书架上方显示上次阅读的《灯塔来信》和 9 个新章，下方是置顶分组与本地书">](docs/screenshots/shelf.png) | [<img src="docs/screenshots/reader.png" width="320" alt="Kindle Voyage 上的《红楼梦》第一回，繁体正文保留夹注标记">](docs/screenshots/reader.png) | [<img src="docs/screenshots/quick-panel.png" width="320" alt="从书库下拉，选择 Wi-Fi 网络、开关蓝牙和调节亮度">](docs/screenshots/quick-panel.png) |

| 只看新章 | 按需缓存 | 图文阅读 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/updates.png" width="320" alt="目录筛出三卷中的 9 个新章，可点「下载新章」一起保存">](docs/screenshots/updates.png) | [<img src="docs/screenshots/offline.png" width="320" alt="已连续缓存 4 章，可从第一章起补齐 10 章或一键补图">](docs/screenshots/offline.png) | [<img src="docs/screenshots/illustrated.png" width="320" alt="《灯塔来信》第一章，灯塔与邮船的黑白插图排在正文段落之间">](docs/screenshots/illustrated.png) |

<details>
<summary>查看更多界面 · 排版设置、段评与阅读统计</summary>

| 排版设置 | 段落评论 | 阅读统计 |
| :---: | :---: | :---: |
| [<img src="docs/screenshots/typography.png" width="320" alt="调整字体、字号、字重、行距和页边距时预览正文">](docs/screenshots/typography.png) | [<img src="docs/screenshots/comments.png" width="320" alt="点段落旁的气泡查看段评，也可从顶部进入本章评论">](docs/screenshots/comments.png) | [<img src="docs/screenshots/stats.png" width="320" alt="近半年阅读热力图和每月阅读时长">](docs/screenshots/stats.png) |

</details>

首行三张为 v0.7.3 在电脑上用演示数据渲染的应用界面。其余截图中，《红楼梦》正文截自 Kindle Voyage 真机，段评截自 Paperwhite 2 固件模拟器，其余七张截自运行 v0.7.2 的 Paperwhite 6 固件模拟器。示例书籍、评论和阅读记录仅用于界面演示。

## 参考文档

[全部版本](https://github.com/IswordSun/Legado-plus-for-Kindle/releases) · [书源兼容性](release/SOURCE-COMPATIBILITY.md) · [评论解析规则](docs/评论解析规则.md) · [源码构建](release/SOURCE.md)

## 许可

Copyright © 2026 IswordSun · [AGPL-3.0-only](LICENSE) · [第三方组件与许可](release/COMPONENTS.md)
