# Hikvision VideoWall Web Console (ISAPI + RTSP)

零依赖的海康威视拼控器（视频综合平台，已实测 `DS-B30-S11`）可视化 Web 控制台，基于设备内置 **ISAPI** 接口实现大屏拼接画布控制，并支持通过 `ffmpeg` + `mediamtx` 将本地视频文件或模拟测试画面转为 RTSP 流上墙。

## 核心功能

- **实时双向同步大屏布局**：自动读取电视墙物理输出网格、当前已开窗口位置/尺寸/图层/信号源与场景列表。
- **拖拽信号源上墙 / 换源**：左侧展示全部 HDMI 输入源与 RTSP 网络流，拖到画布空白处开窗上墙，拖到已有窗口内切换信号源。
- **可视化画布操控**：
  - 空白处按住左键画框开窗
  - 窗口拖放移动 + 输出屏边缘磁吸对齐
  - 8 方向手柄任意像素缩放
  - 双击全屏、置顶/置底、分屏模式（1/4/6/8/9/16）、关窗与一键清屏
- **RTSP / 模拟测试流 / 本地视频上墙**：
  - 支持添加任意 `rtsp://` 网络信号源
  - 支持一键生成模拟彩条 / 动态测试流（`ffmpeg` → `mediamtx`）
  - 支持直接拖入 `.mp4 / .mov / .mkv` 本地视频文件，自动循环推成 RTSP 流上墙
- **场景管理与 ISAPI 实时日志**：支持场景保存/一键调用，右下角实时展示每次操作的 ISAPI Method、路径、状态码与耗时。

## 快速启动

### 1. 启动 PyQt6 原生桌面中控台（推荐）

桌面版包含独立封装的 [isapi_client.py](isapi_client.py) 与原生 Qt6 图形界面 [desktop_app.py](desktop_app.py)，支持自动读取 `/ISAPI/DisplayDev/Video/outputs/channels` 还原真实 LED 物理像素分辨率（如 `9120×2970`）、拖拽信号上墙/换源、空白处拉框开窗、8 方向缩放、右键菜单、场景预案与实时 ISAPI 日志。

```bash
python3 -m venv .venv
.venv/bin/pip install PyQt6
HIK_HOST=192.0.0.64 HIK_USER=admin HIK_PASS=你的密码 .venv/bin/python desktop_app.py
```

*(也可不传环境变量，直接 `.venv/bin/python desktop_app.py` 启动后在顶部工具栏输入 IP/密码点击「连接 / 刷新」。)*

### 2. 启动 Web 控制台（零第三方依赖，仅需 Python 3）

```bash
HIK_HOST=192.0.0.64 HIK_USER=admin HIK_PASS=你的密码 python3 server.py
```

浏览器打开 `http://127.0.0.1:8765`（也可启动后直接在页面右上角「设备配置」里修改 IP / 账号 / 密码）。

### 3. 如需使用本地视频 / 模拟流推 RTSP（可选）

安装并启动 `mediamtx`（以及 `ffmpeg`）：

```bash
brew install mediamtx ffmpeg
mediamtx ./mediamtx.yml
```

## 已实测的核心 ISAPI 接口（DS-B30-S11）

| 功能 | 方法 | 路径 |
| :--- | :--- | :--- |
| 设备信息 | `GET` | `/ISAPI/System/deviceInfo` |
| 电视墙列表 / 布局 | `GET` | `/ISAPI/DisplayDev/VideoWall/{wallId}` |
| 本地 HDMI 输入源 | `GET` | `/ISAPI/DisplayDev/Video/inputs/channels` |
| 网络流通道管理 | `GET / POST / DELETE` | `/ISAPI/DisplayDev/Video/streaming/channels` |
| 获取窗口 / 开窗 | `GET / POST` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows` |
| 移动 / 缩放 / 分屏 | `PUT` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows/{winId}` |
| 关窗 | `DELETE` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows/{winId}` |
| 窗口置顶 / 置底 | `PUT` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows/{winId}/top` (`bottom`) |
| 绑定信号源（HDMI / RTSP） | `PUT` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows/{winId}/sub/1` |
| 启动动态解码 | `PUT` | `/ISAPI/DisplayDev/VideoWall/{wallId}/windows/{winId}/sub/1/start` |
| 场景保存 / 切换 | `PUT` | `/ISAPI/DisplayDev/VideoWall/{wallId}/scene/{sceneId}/saveData` (`activate`) |
