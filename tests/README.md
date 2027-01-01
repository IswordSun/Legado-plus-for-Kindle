# Kindle 回归测试

以下命令在仓库根目录执行。编译依赖见[构建说明](../release/SOURCE.md)。Shell 和 Python 测试保留原入口，原生测试源码统一放在 [c/](c/)。原有跨端脚本可以继续从 `tests/` 导入辅助模块。

## 本机快速检查

```sh
bash tests/launch_preflight.sh
bash tests/app_update.sh
bash tests/reader_find.sh
bash tests/shelf_controls.sh
bash tests/cover_thumbnail_cache.sh
```

## 用工作进程回放

```sh
export CARGO_TARGET_DIR="$PWD/.build/target"
bash scripts/build-worker.sh host
worker="$CARGO_TARGET_DIR/release/examples/kindle-worker"
python3 tests/source_replay.py "$worker"
python3 tests/source_public_reading_replay.py "$worker"
python3 tests/webdav_deletion_replay.py "$worker"
python3 tests/dictionary_replay.py "$worker"
python3 tests/reading_resources_replay.py "$worker"
python3 tests/wifi_upload_replay.py "$worker"
```

[安卓公开目录测试](android_public_detail.py)使用本机虚构网页验证请求次数、试读提示和刷新。仅在已开启飞行模式并安装测试版的 LegadoLab 模拟器上运行 `KL_PLUS_LAB=1 python3 tests/android_public_detail.py`。脚本会清空模拟器里的测试应用数据。双端删除、离线重试与统计保留见[四机联测](book_deletion_replay.py)。

需要预览器的测试先运行 `bash scripts/build-native.sh host`。

| 验证范围 | 测试入口 |
| --- | --- |
| 电子书解析与插图 | [EPUB](local_epub_replay.py) · [多图与离线重开](multi_illustrations_replay.py) · [下载检查](download_check_replay.py) |
| 书源与登录 | [脚本上下文](script_context_replay.py) · [网页登录测试说明](browser-login.md) |
| 云端同步 | [V2 迁移](webdav_v2_replay.py) · [异常恢复](webdav_v2_recovery.py) · [安卓联测](android_webdav_replay.py) |
| 固件与设备 | [模拟器辅助文件](emulator/) · [休眠](sleep_power.sh) · [电源恢复](power_route_retry.sh) |

固件模拟器使用独立的测试磁盘和样本书。检查从书库启动、打开书籍、翻页、保存进度和退出后系统恢复。固件镜像和个人书库不随仓库分发。
