# 字体、词典和 Wi-Fi 传书回归

在 Kindle 工程根目录用 Bash 执行。所有 WebDAV 数据由本机回环服务器生成。测试会清空专用安卓模拟器的 `org.legado.plus.lab` 数据，使用测试字体和临时词库。请勿使用真机、共享书库或真实账号。

## 主机

```bash
bash scripts/build-worker.sh host
worker=$(find .build -path '*/target/release/examples/kindle-worker' -type f -print -quit)
python3 tests/reading_resources_replay.py "$worker"
python3 tests/wifi_upload_replay.py "$worker"
font=../Legado-plus-for-Android/app/src/main/assets/fonts/LegadoRareHan.ttf
python3 tests/wifi_resources_replay.py "$worker" "$font"
```

`font` 可替换为本机有效的 TTF 样本。传书测试检查分类、重复文件、断线清理、StarDict 配套文件、透明 PNG 原图及 TXT 词典和同名书籍分开导入。

检查传输途中关闭同步、更换账号和关闭自动同步。模拟文件写入后清单更新中断，核对重新同步时只收录校验通过的文件。损坏清单不得覆盖已安装内容。

## 安卓

准备 `LegadoLab`（`emulator-5576`），安装同级安卓工程 `bash assistant/check.sh --plus-lab` 的测试版。默认安卓工程为 `../Legado-plus-for-Android`，路径可用 `KL_ANDROID_PROJECT` 指定。以下测试按顺序运行，同一模拟器上不要同时运行多个测试。

```bash
export KL_PLUS_LAB=1
out=.build/reading-resource-ui
python3 tests/android_wifi_transfer.py
python3 tests/android_reading_resources_ui.py --out "$out"
python3 tests/android_sources_settings.py
python3 tests/android_webdav_http_ui.py
```

检查中断重传、格式校验、书源确认、两个开关默认关闭、独立列表、按需下载、刷新和断网关闭最后一项。仅开启词典自动同步时，Wi-Fi 接收结束返回书架应只上传新增词典。浏览清单不能触发其他类别的请求。

## 两端互通

启动三台临时 Kindle 模拟器。端口按 PW2、KPW3、KV 排列，替换成本机实际的回环转发端口和测试密钥。用两种 ARM 目标构建工作进程和带界面测试入口的程序。

```bash
export KL_PLUS_LAB=1
guests=(--ports 4872 4892 4890 --key ../eink-emulator/build/ssh/id_ed25519)
bash scripts/build-worker.sh armv7-unknown-linux-musleabi
bash scripts/build-worker.sh armv7-unknown-linux-musleabihf
KL_TEST_SOURCE_LOGIN=1 bash scripts/build-native.sh kindlepw2
KL_TEST_SOURCE_LOGIN=1 bash scripts/build-native.sh kindlehf
wifi=(--key ../eink-emulator/build/ssh/id_ed25519 --font "$font" --out .build/reading-resource-ui)
python3 tests/wifi_resources_guest.py "${wifi[@]}" --port 4872 --target kindlepw2
python3 tests/wifi_resources_guest.py "${wifi[@]}" --port 4892 --target kindlehf
python3 tests/wifi_resources_guest.py "${wifi[@]}" --port 4890 --target kindlehf
python3 tests/android_reading_resources.py "${guests[@]}"
python3 tests/android_reading_resources_ui.py "${guests[@]}" --extended --out .build/reading-resource-ui
```

Wi-Fi 测试通过回环端口实传五类文件，先在 Kindle 上拒绝书源再确认，检查传书结束后的书架计数、壁纸模式和透明像素。传书测试中 `--font` 指待上传的字体，菜单字体可用 `--display-font` 指定。

WebDAV 界面测试默认使用开发环境中已有的中文字体，也可传入 `--font /path/to/menu.ttf`。扩展视口覆盖 167、212、300 PPI 及横竖屏，结果只代表对应尺寸的布局。截图保存在输出目录，安卓为 PNG，Kindle 为 PGM。

检查双向同步、内容相同的文件去重、同名不同内容并存、并发冲突、错误字节数、损坏的词库索引和失败后重试。每个新文件点一次「下载」只应取回一次文件内容，重复点按和刷新不能重下。
