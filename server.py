#!/usr/bin/env python3
"""
Hikvision VideoWall (ISAPI) Web Control Server
Supports:
- HDMI input sources drag-to-wall / drag-to-window
- Custom RTSP URL sources (ISAPI StreamInputChannel + dynamic decoding)
- Built-in simulated RTSP streams (colorbars / testsrc via ffmpeg -> mediamtx)
- Local video file upload -> looping RTSP stream -> push to videowall
"""

import http.server
import json
import os
import re
import socket
import socketserver
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"
RTSP_PORT = int(os.environ.get("RTSP_PORT", "8554"))

CONFIG = {
    "host": os.environ.get("HIK_HOST", "192.0.0.64"),
    "port": int(os.environ.get("HIK_PORT", "80")),
    "username": os.environ.get("HIK_USER", "admin"),
    "password": os.environ.get("HIK_PASS", ""),
    "wallId": os.environ.get("HIK_WALL_ID", "1"),
}

# Active local ffmpeg publishers: slug -> {"proc": Popen, "name": str, "url": str, "file": Path|None, "streamId": str}
LOCAL_STREAMS = {}


def detect_local_ip(target_host: str) -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((target_host, 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "192.0.0.100"


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def xml_find_text(elem, path: str, default: str = "") -> str:
    if elem is None:
        return default
    cur = elem
    for p in path.split("/"):
        found = None
        for child in cur:
            if strip_ns(child.tag) == p:
                found = child
                break
        if found is None:
            return default
        cur = found
    return (cur.text or "").strip()


def xml_find_all(elem, tag_name: str):
    if elem is None:
        return []
    return [c for c in elem.iter() if strip_ns(c.tag) == tag_name]


def xml_escape(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def isapi_request(method: str, path: str, xml_body: str = None, timeout: float = 5.0):
    base_url = f"http://{CONFIG['host']}:{CONFIG['port']}"
    url = base_url + path

    pwd_mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    pwd_mgr.add_password(None, base_url, CONFIG["username"], CONFIG["password"])
    digest_handler = urllib.request.HTTPDigestAuthHandler(pwd_mgr)
    proxy_handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(proxy_handler, digest_handler)

    data = xml_body.encode("utf-8") if xml_body is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/xml; charset=UTF-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return {
                "ok": 200 <= resp.status < 300,
                "status": resp.status,
                "method": method,
                "path": path,
                "ms": round((time.time() - t0) * 1000),
                "body": body,
            }
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return {
            "ok": False,
            "status": e.code,
            "method": method,
            "path": path,
            "ms": round((time.time() - t0) * 1000),
            "body": body,
            "error": str(e),
        }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "method": method,
            "path": path,
            "ms": round((time.time() - t0) * 1000),
            "body": "",
            "error": str(e),
        }


def parse_device_info(xml_text: str):
    try:
        root = ET.fromstring(xml_text)
        return {
            "deviceName": xml_find_text(root, "deviceName"),
            "model": xml_find_text(root, "model"),
            "serialNumber": xml_find_text(root, "serialNumber"),
            "macAddress": xml_find_text(root, "macAddress"),
            "firmwareVersion": xml_find_text(root, "firmwareVersion"),
            "firmwareReleasedDate": xml_find_text(root, "firmwareReleasedDate"),
        }
    except Exception:
        return {}


def parse_walls(xml_text: str):
    walls = []
    try:
        root = ET.fromstring(xml_text)
        for w in xml_find_all(root, "VideoWall"):
            wid = xml_find_text(w, "id")
            if wid:
                walls.append({"id": wid, "name": xml_find_text(w, "name") or f"电视墙{wid}"})
    except Exception:
        pass
    return walls


def parse_wall_detail(xml_text: str):
    outputs = []
    name = ""
    try:
        root = ET.fromstring(xml_text)
        name = xml_find_text(root, "name")
        for out in xml_find_all(root, "WallOutput"):
            outputs.append({
                "id": xml_find_text(out, "id"),
                "outputID": xml_find_text(out, "outputID"),
                "x": int(xml_find_text(out, "Rect/Coordinate/x", "0") or 0),
                "y": int(xml_find_text(out, "Rect/Coordinate/y", "0") or 0),
                "width": int(xml_find_text(out, "Rect/width", "1920") or 1920),
                "height": int(xml_find_text(out, "Rect/height", "1080") or 1080),
            })
    except Exception:
        pass
    return {"name": name, "outputs": outputs}


def parse_windows(xml_text: str):
    windows = []
    try:
        root = ET.fromstring(xml_text)
        for win in xml_find_all(root, "WallWindow"):
            wid = xml_find_text(win, "id")
            if not wid:
                continue
            subs = []
            for sub in xml_find_all(win, "SubWindow"):
                subs.append({
                    "id": xml_find_text(sub, "id", "1"),
                    "signalMode": xml_find_text(sub, "SubWindowParam/signalMode"),
                    "videoInputChannelID": xml_find_text(sub, "SubWindowParam/videoInputChannelID"),
                    "streamingChannelID": xml_find_text(sub, "SubWindowParam/streamingChannelID"),
                    "rotateAngle": int(xml_find_text(sub, "SubWindowParam/rotateAngle", "0") or 0),
                })
            windows.append({
                "id": wid,
                "wndOperateMode": xml_find_text(win, "wndOperateMode", "resolutionCoordinate"),
                "x": int(xml_find_text(win, "ResolutionRect/Coordinate/x", "0") or 0),
                "y": int(xml_find_text(win, "ResolutionRect/Coordinate/y", "0") or 0),
                "width": int(xml_find_text(win, "ResolutionRect/width", "1920") or 1920),
                "height": int(xml_find_text(win, "ResolutionRect/height", "1080") or 1080),
                "layerIdx": int(xml_find_text(win, "layerIdx", "0") or 0),
                "windowMode": int(xml_find_text(win, "windowMode", "1") or 1),
                "subWindows": subs,
            })
    except Exception:
        pass
    windows.sort(key=lambda item: item["layerIdx"])
    return windows


def parse_inputs(xml_text: str):
    inputs = []
    try:
        root = ET.fromstring(xml_text)
        for ch in xml_find_all(root, "VideoInputChannel"):
            cid = xml_find_text(ch, "id")
            if not cid:
                continue
            inputs.append({
                "id": cid,
                "name": xml_find_text(ch, "name") or f"Input {cid}",
                "portType": xml_find_text(ch, "portType", "HDMI"),
                "imageWidth": int(xml_find_text(ch, "imageWidth", "0") or 0),
                "imageHeight": int(xml_find_text(ch, "imageHeight", "0") or 0),
                "fps": int(xml_find_text(ch, "FPS", "0") or 0),
                "boardID": xml_find_text(ch, "PortInBoard/boardID"),
                "portID": xml_find_text(ch, "PortInBoard/portID"),
                "signalStatus": xml_find_text(ch, "signalStatus", "unknown"),
            })
    except Exception:
        pass
    return inputs


def parse_streams(xml_text: str):
    streams = []
    try:
        root = ET.fromstring(xml_text)
        for ch in xml_find_all(root, "StreamInputChannel"):
            cid = xml_find_text(ch, "id")
            if not cid:
                continue
            url = xml_find_text(ch, "StreamInput/StreamInputRealtime/StreamRealtimeUnitList/StreamRealtimeUnit/StreamInURL/URL")
            local_meta = None
            for slug, info in LOCAL_STREAMS.items():
                if info.get("streamId") == cid or (url and url.endswith("/" + slug)):
                    alive = info["proc"].poll() is None
                    local_meta = {"slug": slug, "alive": alive, "kind": info.get("kind", "sim")}
                    break
            streams.append({
                "id": cid,
                "name": xml_find_text(ch, "name") or f"RTSP {cid}",
                "group": xml_find_text(ch, "group", "default"),
                "url": url,
                "local": local_meta,
            })
    except Exception:
        pass
    return streams


def parse_scenes(xml_text: str):
    scenes = []
    try:
        root = ET.fromstring(xml_text)
        for sc in xml_find_all(root, "WallScene"):
            sid = xml_find_text(sc, "id")
            if sid:
                scenes.append({
                    "id": sid,
                    "name": xml_find_text(sc, "sceneName") or xml_find_text(sc, "name") or f"场景 {sid}",
                    "enabled": xml_find_text(sc, "enabled", "true") == "true",
                })
    except Exception:
        pass
    return scenes


def register_rtsp_channel(name: str, rtsp_url: str):
    safe_name = xml_escape(name[:30] or "RTSP")
    safe_url = xml_escape(rtsp_url)
    ch_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<StreamInputChannel version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
        "  <id></id>\n"
        f"  <name>{safe_name}</name>\n"
        "  <group>web</group>\n"
        "  <startDecoding>true</startDecoding>\n"
        "  <StreamInput>\n"
        "    <streamInputMode>realtime</streamInputMode>\n"
        "    <StreamInputRealtime>\n"
        "      <StreamRealtimeUnitList>\n"
        "        <StreamRealtimeUnit>\n"
        "          <streamType>in URL</streamType>\n"
        "          <StreamInURL>\n"
        f"            <URL>{safe_url}</URL>\n"
        "          </StreamInURL>\n"
        "        </StreamRealtimeUnit>\n"
        "      </StreamRealtimeUnitList>\n"
        "    </StreamInputRealtime>\n"
        "  </StreamInput>\n"
        "</StreamInputChannel>"
    )
    r = isapi_request("POST", "/ISAPI/DisplayDev/Video/streaming/channels", ch_xml)
    cid = ""
    if r["ok"]:
        m = re.search(r"<ID>(\d+)</ID>|<id>(\d+)</id>", r["body"])
        if m:
            cid = m.group(1) or m.group(2)
    return cid, r


def bind_window_signal(wall_id: str, win_id: str, sub_id: str, signal_type: str, signal_id: str):
    traces = []
    if signal_type == "stream":
        xml_payload = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<SubWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            f"  <id>{sub_id}</id>\n"
            "  <SubWindowParam>\n"
            "    <signalMode>stream id</signalMode>\n"
            f"    <streamingChannelID>{signal_id}</streamingChannelID>\n"
            "  </SubWindowParam>\n"
            "</SubWindow>"
        )
        r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}", xml_payload)
        traces.append({k: v for k, v in r.items() if k != "body"})
        if r["ok"]:
            r2 = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}/start", "")
            traces.append({k: v for k, v in r2.items() if k != "body"})
        return r["ok"], traces, "" if r["ok"] else r.get("body", "")
    else:
        xml_payload = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<SubWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            f"  <id>{sub_id}</id>\n"
            "  <SubWindowParam>\n"
            "    <signalMode>video input</signalMode>\n"
            f"    <videoInputChannelID>{signal_id}</videoInputChannelID>\n"
            "  </SubWindowParam>\n"
            "</SubWindow>"
        )
        r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}", xml_payload)
        traces.append({k: v for k, v in r.items() if k != "body"})
        return r["ok"], traces, "" if r["ok"] else r.get("body", "")


def stop_local_stream(slug: str):
    info = LOCAL_STREAMS.pop(slug, None)
    if not info:
        return
    proc = info.get("proc")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()
    f = info.get("file")
    if f and isinstance(f, Path) and f.exists():
        try:
            f.unlink()
        except Exception:
            pass


def start_ffmpeg_stream(slug: str, name: str, kind: str, input_args: list, file_path: Path = None):
    stop_local_stream(slug)
    pub_url = f"rtsp://127.0.0.1:{RTSP_PORT}/{slug}"
    local_ip = detect_local_ip(CONFIG["host"])
    pull_url = f"rtsp://{local_ip}:{RTSP_PORT}/{slug}"

    cmd = [
        FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
        *input_args,
        "-vf", "scale='min(1920,iw)':'min(1080,ih)':force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-g", "25", "-b:v", "2500k",
        "-an",
        "-f", "rtsp", "-rtsp_transport", "tcp", pub_url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    time.sleep(1.0)
    if proc.poll() is not None:
        err = (proc.stderr.read() or b"").decode("utf-8", errors="ignore")
        raise RuntimeError(f"ffmpeg 推流启动失败: {err[:300]}")

    cid, r = register_rtsp_channel(name, pull_url)
    LOCAL_STREAMS[slug] = {
        "proc": proc,
        "name": name,
        "url": pull_url,
        "kind": kind,
        "file": file_path,
        "streamId": cid,
    }
    return cid, pull_url, r


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, data, status=200):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            html_file = BASE_DIR / "index.html"
            if not html_file.exists():
                self.send_error(404, "index.html not found")
                return
            data = html_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/config":
            self._send_json(dict(CONFIG))
            return

        if path == "/api/state":
            wall_id = CONFIG["wallId"]
            r_dev = isapi_request("GET", "/ISAPI/System/deviceInfo")
            if not r_dev["ok"]:
                self._send_json({"ok": False, "error": r_dev.get("error") or f"HTTP {r_dev['status']}", "trace": [r_dev]}, status=502)
                return

            r_walls = isapi_request("GET", "/ISAPI/DisplayDev/VideoWall")
            r_wall = isapi_request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}")
            r_wins = isapi_request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows")
            r_inputs = isapi_request("GET", "/ISAPI/DisplayDev/Video/inputs/channels")
            r_streams = isapi_request("GET", "/ISAPI/DisplayDev/Video/streaming/channels")
            r_scenes = isapi_request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene")

            wall_detail = parse_wall_detail(r_wall["body"])
            self._send_json({
                "ok": True,
                "config": CONFIG,
                "localIp": detect_local_ip(CONFIG["host"]),
                "rtspPort": RTSP_PORT,
                "device": parse_device_info(r_dev["body"]),
                "walls": parse_walls(r_walls["body"]),
                "wall": {
                    "id": wall_id,
                    "name": wall_detail["name"],
                    "outputs": wall_detail["outputs"],
                },
                "windows": parse_windows(r_wins["body"]),
                "inputs": parse_inputs(r_inputs["body"]),
                "streams": parse_streams(r_streams["body"]),
                "scenes": parse_scenes(r_scenes["body"]),
                "trace": [
                    {k: v for k, v in r.items() if k != "body"}
                    for r in (r_dev, r_wall, r_wins, r_inputs, r_streams)
                ],
            })
            return

        m_st = re.match(r"^/api/windows/(\d+)/status$", path)
        if m_st:
            wid = m_st.group(1)
            r = isapi_request("GET", f"/ISAPI/DisplayDev/VideoWall/{CONFIG['wallId']}/windows/{wid}/sub/1/status")
            info = {}
            if r["ok"]:
                try:
                    root = ET.fromstring(r["body"])
                    info = {
                        "isLinked": xml_find_text(root, "isLinked") == "true",
                        "isDecoding": xml_find_text(root, "isDecoding") == "true",
                        "isDecodingEnabled": xml_find_text(root, "isDecodingEnabled") == "true",
                        "imageWidth": int(xml_find_text(root, "imageWidth", "0") or 0),
                        "imageHeight": int(xml_find_text(root, "imageHeight", "0") or 0),
                        "videoFPS": int(xml_find_text(root, "videoFPS", "0") or 0),
                    }
                except Exception:
                    pass
            self._send_json({"ok": r["ok"], "status": info, "trace": [{k: v for k, v in r.items() if k != "body"}]})
            return

        self.send_error(404, "Not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        wall_id = CONFIG["wallId"]

        # Raw video file upload: POST /api/upload-video?name=xxx.mp4
        if path == "/api/upload-video":
            qs = urllib.parse.parse_qs(parsed.query)
            orig_name = (qs.get("name") or ["video.mp4"])[0]
            ext = Path(orig_name).suffix.lower() or ".mp4"
            if ext not in (".mp4", ".mov", ".mkv", ".ts", ".avi", ".flv", ".webm"):
                self._send_json({"ok": False, "error": f"不支持的视频格式: {ext}"}, status=400)
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 500 * 1024 * 1024:
                self._send_json({"ok": False, "error": "文件大小需在 1B ~ 500MB 之间"}, status=400)
                return

            slug = f"vid_{int(time.time())}"
            save_path = UPLOAD_DIR / f"{slug}{ext}"
            remaining = length
            with open(save_path, "wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)

            try:
                stem = Path(orig_name).stem[:24] or slug
                cid, pull_url, r = start_ffmpeg_stream(
                    slug=slug,
                    name=f"视频:{stem}",
                    kind="file",
                    input_args=["-re", "-stream_loop", "-1", "-i", str(save_path)],
                    file_path=save_path,
                )
                self._send_json({
                    "ok": r["ok"],
                    "streamId": cid,
                    "url": pull_url,
                    "slug": slug,
                    "trace": [{k: v for k, v in r.items() if k != "body"}],
                })
            except Exception as e:
                try:
                    save_path.unlink()
                except Exception:
                    pass
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return

        body = self._read_json()

        if path == "/api/config":
            for k in ("host", "username", "password", "wallId"):
                if k in body and str(body[k]).strip():
                    CONFIG[k] = str(body[k]).strip()
            if "port" in body:
                try:
                    CONFIG["port"] = int(body["port"])
                except Exception:
                    pass
            self._send_json({"ok": True, "config": CONFIG})
            return

        # Add custom RTSP stream
        if path == "/api/streams":
            name = str(body.get("name", "")).strip() or "RTSP流"
            url = str(body.get("url", "")).strip()
            if not url.startswith("rtsp://"):
                self._send_json({"ok": False, "error": "请输入以 rtsp:// 开头的流地址"}, status=400)
                return
            cid, r = register_rtsp_channel(name, url)
            self._send_json({
                "ok": r["ok"],
                "streamId": cid,
                "trace": [{k: v for k, v in r.items() if k != "body"}],
                "error": "" if r["ok"] else r.get("body", ""),
            })
            return

        # Start simulated test stream (bars / testsrc)
        if path == "/api/sim/start":
            preset = str(body.get("preset", "bars"))
            if preset == "testsrc":
                slug = f"sim_test_{int(time.time()) % 10000}"
                name = "模拟动态画面"
                src = "testsrc2=size=1280x720:rate=25"
            else:
                slug = f"sim_bars_{int(time.time()) % 10000}"
                name = "模拟彩条流"
                src = "smptehdbars=size=1280x720:rate=25"
            try:
                cid, pull_url, r = start_ffmpeg_stream(
                    slug=slug,
                    name=name,
                    kind="sim",
                    input_args=["-re", "-f", "lavfi", "-i", src],
                )
                self._send_json({
                    "ok": r["ok"],
                    "streamId": cid,
                    "url": pull_url,
                    "slug": slug,
                    "trace": [{k: v for k, v in r.items() if k != "body"}],
                })
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return

        # Open window
        if path == "/api/windows":
            x = max(0, int(round(float(body.get("x", 0)))))
            y = max(0, int(round(float(body.get("y", 0)))))
            w = max(64, int(round(float(body.get("width", 1920)))))
            h = max(64, int(round(float(body.get("height", 1080)))))
            mode = int(body.get("windowMode", 1))
            signal_id = str(body.get("signalId", "")).strip()
            signal_type = str(body.get("signalType", "hdmi")).strip()

            open_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<WallWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
                "  <wndOperateMode>resolutionCoordinate</wndOperateMode>\n"
                "  <ResolutionRect>\n"
                f"    <Coordinate><x>{x}</x><y>{y}</y></Coordinate>\n"
                f"    <width>{w}</width>\n"
                f"    <height>{h}</height>\n"
                "  </ResolutionRect>\n"
                f"  <windowMode>{mode}</windowMode>\n"
                "</WallWindow>"
            )
            r_open = isapi_request("POST", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows", open_xml)
            traces = [{k: v for k, v in r_open.items() if k != "body"}]

            if not r_open["ok"]:
                self._send_json({"ok": False, "error": r_open.get("body") or r_open.get("error"), "trace": traces}, status=502)
                return

            m = re.search(r"<ID>(\d+)</ID>|<id>(\d+)</id>", r_open["body"])
            win_id = (m.group(1) or m.group(2)) if m else ""

            if win_id and signal_id:
                _, bind_traces, _ = bind_window_signal(wall_id, win_id, "1", signal_type, signal_id)
                traces.extend(bind_traces)

            self._send_json({"ok": True, "windowId": win_id, "trace": traces})
            return

        # Save or activate scene
        m_scene = re.match(r"^/api/scenes/(\d+)/(save|activate)$", path)
        if m_scene:
            scene_id, action = m_scene.group(1), m_scene.group(2)
            if action == "save":
                scene_name = xml_escape(str(body.get("name") or f"场景{scene_id}"))
                xml_payload = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<WallScene version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
                    f"  <id>{scene_id}</id>\n"
                    f"  <sceneName>{scene_name}</sceneName>\n"
                    "  <enabled>true</enabled>\n"
                    "</WallScene>"
                )
                r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}", xml_payload)
                traces = [{k: v for k, v in r.items() if k != "body"}]
                r2 = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}/saveData", "")
                traces.append({k: v for k, v in r2.items() if k != "body"})
                self._send_json({"ok": r2["ok"] or r["ok"], "trace": traces})
                return
            else:
                r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}/activate", "")
                self._send_json({"ok": r["ok"], "trace": [{k: v for k, v in r.items() if k != "body"}]})
                return

        self.send_error(404, "Not found")

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json()
        wall_id = CONFIG["wallId"]

        m_win = re.match(r"^/api/windows/(\d+)$", path)
        if m_win:
            win_id = m_win.group(1)
            x = max(0, int(round(float(body.get("x", 0)))))
            y = max(0, int(round(float(body.get("y", 0)))))
            w = max(64, int(round(float(body.get("width", 1920)))))
            h = max(64, int(round(float(body.get("height", 1080)))))
            mode = int(body.get("windowMode", 1))
            xml_payload = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<WallWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
                f"  <id>{win_id}</id>\n"
                "  <wndOperateMode>resolutionCoordinate</wndOperateMode>\n"
                "  <ResolutionRect>\n"
                f"    <Coordinate><x>{x}</x><y>{y}</y></Coordinate>\n"
                f"    <width>{w}</width>\n"
                f"    <height>{h}</height>\n"
                "  </ResolutionRect>\n"
                f"  <windowMode>{mode}</windowMode>\n"
                "</WallWindow>"
            )
            r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}", xml_payload)
            self._send_json({"ok": r["ok"], "trace": [{k: v for k, v in r.items() if k != "body"}], "error": "" if r["ok"] else r.get("body")})
            return

        m_sig = re.match(r"^/api/windows/(\d+)/signal$", path)
        if m_sig:
            win_id = m_sig.group(1)
            sub_id = str(body.get("subId", "1"))
            signal_id = str(body.get("signalId", "")).strip()
            signal_type = str(body.get("signalType", "hdmi")).strip()
            ok, traces, err = bind_window_signal(wall_id, win_id, sub_id, signal_type, signal_id)
            self._send_json({"ok": ok, "trace": traces, "error": err})
            return

        m_z = re.match(r"^/api/windows/(\d+)/(top|bottom)$", path)
        if m_z:
            win_id, action = m_z.group(1), m_z.group(2)
            r = isapi_request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/{action}", "")
            self._send_json({"ok": r["ok"], "trace": [{k: v for k, v in r.items() if k != "body"}], "error": "" if r["ok"] else r.get("body")})
            return

        self.send_error(404, "Not found")

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        wall_id = CONFIG["wallId"]

        m_stream = re.match(r"^/api/streams/(\d+)$", path)
        if m_stream:
            cid = m_stream.group(1)
            for slug, info in list(LOCAL_STREAMS.items()):
                if info.get("streamId") == cid:
                    stop_local_stream(slug)
            r = isapi_request("DELETE", f"/ISAPI/DisplayDev/Video/streaming/channels/{cid}")
            self._send_json({"ok": r["ok"], "trace": [{k: v for k, v in r.items() if k != "body"}]})
            return

        m_win = re.match(r"^/api/windows/(\d+)$", path)
        if m_win:
            win_id = m_win.group(1)
            r = isapi_request("DELETE", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}")
            self._send_json({"ok": r["ok"], "trace": [{k: v for k, v in r.items() if k != "body"}], "error": "" if r["ok"] else r.get("body")})
            return

        if path == "/api/windows":
            r_wins = isapi_request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows")
            wins = parse_windows(r_wins["body"])
            traces = []
            for w in wins:
                r = isapi_request("DELETE", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{w['id']}")
                traces.append({k: v for k, v in r.items() if k != "body"})
            self._send_json({"ok": True, "deleted": len(wins), "trace": traces})
            return

        self.send_error(404, "Not found")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Hikvision VideoWall Web Console running at http://127.0.0.1:{port} -> http://{CONFIG['host']}:{CONFIG['port']}")
    try:
        server.serve_forever()
    finally:
        for slug in list(LOCAL_STREAMS.keys()):
            stop_local_stream(slug)


if __name__ == "__main__":
    main()
