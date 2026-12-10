#!/usr/bin/env python3
"""
Hikvision VideoWall ISAPI Client (zero third-party dependencies).
Encapsulates all verified ISAPI endpoints for DS-B30-S11 / Hikvision VideoWall controllers.
"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def xml_find_text(elem: Optional[ET.Element], path: str, default: str = "") -> str:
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


def xml_find_all(elem: Optional[ET.Element], tag_name: str) -> List[ET.Element]:
    if elem is None:
        return []
    return [c for c in elem.iter() if strip_ns(c.tag) == tag_name]


def xml_escape(s: Any) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


class HikVideoWallClient:
    """Thread-safe ISAPI client with HTTP Digest Auth and system-proxy bypass."""

    def __init__(
        self,
        host: str = "192.0.0.64",
        port: int = 80,
        username: str = "admin",
        password: str = "",
        timeout: float = 5.0,
        on_trace: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.username = username.strip()
        self.password = password
        self.timeout = timeout
        self.on_trace = on_trace

    def update_config(self, host: str, port: int, username: str, password: str) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.username = username.strip()
        self.password = password

    def request(
        self,
        method: str,
        path: str,
        xml_body: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        base_url = f"http://{self.host}:{self.port}"
        url = base_url + path

        pwd_mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pwd_mgr.add_password(None, base_url, self.username, self.password)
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
            with opener.open(req, timeout=timeout or self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                result = {
                    "ok": 200 <= resp.status < 300,
                    "status": resp.status,
                    "method": method,
                    "path": path,
                    "ms": round((time.time() - t0) * 1000),
                    "body": body,
                    "error": "",
                }
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            result = {
                "ok": False,
                "status": e.code,
                "method": method,
                "path": path,
                "ms": round((time.time() - t0) * 1000),
                "body": body,
                "error": str(e),
            }
        except Exception as e:
            result = {
                "ok": False,
                "status": 0,
                "method": method,
                "path": path,
                "ms": round((time.time() - t0) * 1000),
                "body": "",
                "error": str(e),
            }

        if self.on_trace is not None:
            try:
                self.on_trace({k: v for k, v in result.items() if k != "body"})
            except Exception:
                pass
        return result

    # --- Parsers ---

    @staticmethod
    def parse_device_info(xml_text: str) -> Dict[str, str]:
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

    @staticmethod
    def parse_walls(xml_text: str) -> List[Dict[str, str]]:
        walls: List[Dict[str, str]] = []
        try:
            root = ET.fromstring(xml_text)
            for w in xml_find_all(root, "VideoWall"):
                wid = xml_find_text(w, "id")
                if wid:
                    walls.append({"id": wid, "name": xml_find_text(w, "name") or f"电视墙{wid}"})
        except Exception:
            pass
        return walls

    @staticmethod
    def parse_wall_detail(xml_text: str) -> Dict[str, Any]:
        outputs: List[Dict[str, Any]] = []
        name = ""
        try:
            root = ET.fromstring(xml_text)
            name = xml_find_text(root, "name")
            for out in xml_find_all(root, "WallOutput"):
                outputs.append(
                    {
                        "id": xml_find_text(out, "id"),
                        "outputID": xml_find_text(out, "outputID"),
                        "x": int(xml_find_text(out, "Rect/Coordinate/x", "0") or 0),
                        "y": int(xml_find_text(out, "Rect/Coordinate/y", "0") or 0),
                        "width": int(xml_find_text(out, "Rect/width", "1920") or 1920),
                        "height": int(xml_find_text(out, "Rect/height", "1080") or 1080),
                    }
                )
        except Exception:
            pass
        return {"name": name, "outputs": outputs}

    @staticmethod
    def parse_windows(xml_text: str) -> List[Dict[str, Any]]:
        windows: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
            for win in xml_find_all(root, "WallWindow"):
                wid = xml_find_text(win, "id")
                if not wid:
                    continue
                subs = []
                for sub in xml_find_all(win, "SubWindow"):
                    subs.append(
                        {
                            "id": xml_find_text(sub, "id", "1"),
                            "signalMode": xml_find_text(sub, "SubWindowParam/signalMode"),
                            "videoInputChannelID": xml_find_text(sub, "SubWindowParam/videoInputChannelID"),
                            "streamingChannelID": xml_find_text(sub, "SubWindowParam/streamingChannelID"),
                            "rotateAngle": int(xml_find_text(sub, "SubWindowParam/rotateAngle", "0") or 0),
                        }
                    )
                windows.append(
                    {
                        "id": wid,
                        "wndOperateMode": xml_find_text(win, "wndOperateMode", "resolutionCoordinate"),
                        "x": int(xml_find_text(win, "ResolutionRect/Coordinate/x", "0") or 0),
                        "y": int(xml_find_text(win, "ResolutionRect/Coordinate/y", "0") or 0),
                        "width": int(xml_find_text(win, "ResolutionRect/width", "1920") or 1920),
                        "height": int(xml_find_text(win, "ResolutionRect/height", "1080") or 1080),
                        "layerIdx": int(xml_find_text(win, "layerIdx", "0") or 0),
                        "windowMode": int(xml_find_text(win, "windowMode", "1") or 1),
                        "subWindows": subs,
                    }
                )
        except Exception:
            pass
        windows.sort(key=lambda item: item["layerIdx"])
        return windows

    @staticmethod
    def parse_inputs(xml_text: str) -> List[Dict[str, Any]]:
        inputs: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
            for ch in xml_find_all(root, "VideoInputChannel"):
                cid = xml_find_text(ch, "id")
                if not cid:
                    continue
                inputs.append(
                    {
                        "id": cid,
                        "name": xml_find_text(ch, "name") or f"Input {cid}",
                        "portType": xml_find_text(ch, "portType", "HDMI"),
                        "imageWidth": int(xml_find_text(ch, "imageWidth", "0") or 0),
                        "imageHeight": int(xml_find_text(ch, "imageHeight", "0") or 0),
                        "fps": int(xml_find_text(ch, "FPS", "0") or 0),
                        "boardID": xml_find_text(ch, "PortInBoard/boardID"),
                        "portID": xml_find_text(ch, "PortInBoard/portID"),
                        "signalStatus": xml_find_text(ch, "signalStatus", "unknown"),
                    }
                )
        except Exception:
            pass
        return inputs

    @staticmethod
    def parse_streams(xml_text: str) -> List[Dict[str, Any]]:
        streams: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
            for ch in xml_find_all(root, "StreamInputChannel"):
                cid = xml_find_text(ch, "id")
                if not cid:
                    continue
                url = xml_find_text(
                    ch,
                    "StreamInput/StreamInputRealtime/StreamRealtimeUnitList/StreamRealtimeUnit/StreamInURL/URL",
                )
                streams.append(
                    {
                        "id": cid,
                        "name": xml_find_text(ch, "name") or f"RTSP {cid}",
                        "group": xml_find_text(ch, "group", "default"),
                        "url": url,
                    }
                )
        except Exception:
            pass
        return streams

    @staticmethod
    def parse_scenes(xml_text: str) -> List[Dict[str, Any]]:
        scenes: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
            for sc in xml_find_all(root, "WallScene"):
                sid = xml_find_text(sc, "id")
                if sid:
                    scenes.append(
                        {
                            "id": sid,
                            "name": xml_find_text(sc, "sceneName") or xml_find_text(sc, "name") or f"场景 {sid}",
                            "enabled": xml_find_text(sc, "enabled", "true") == "true",
                        }
                    )
        except Exception:
            pass
        return scenes

    # --- High-level API ---

    @staticmethod
    def parse_outputs(xml_text: str) -> Dict[str, Dict[str, Any]]:
        outputs: Dict[str, Dict[str, Any]] = {}
        try:
            root = ET.fromstring(xml_text)
            for out in xml_find_all(root, "VideoOutputChannel"):
                oid = xml_find_text(out, "id")
                if not oid:
                    continue
                outputs[oid] = {
                    "id": oid,
                    "name": xml_find_text(out, "name"),
                    "portType": xml_find_text(out, "portType"),
                    "imageWidth": int(xml_find_text(out, "OutputResolution/imageWidth", "0") or 0),
                    "imageHeight": int(xml_find_text(out, "OutputResolution/imageHeight", "0") or 0),
                    "resolution": xml_find_text(out, "OutputResolution/resolution"),
                    "sendCardSN": xml_find_text(out, "LEDSendCardSerialNumber"),
                    "status": xml_find_text(out, "outputPortAccessStatus"),
                }
        except Exception:
            pass
        return outputs

    @staticmethod
    def resolve_physical_outputs(
        wall_outputs: List[Dict[str, Any]],
        output_channels: Dict[str, Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Map logical WallOutput rects to true physical pixel coordinates using OutputResolution."""
        if not wall_outputs:
            return []
        # Group by logical row (y) and sort left-to-right by logical x
        rows: Dict[int, List[Dict[str, Any]]] = {}
        for item in wall_outputs:
            rows.setdefault(int(item["y"]), []).append(dict(item))

        resolved: List[Dict[str, Any]] = []
        cur_y = 0
        for row_y in sorted(rows.keys()):
            row_items = sorted(rows[row_y], key=lambda o: int(o["x"]))
            cur_x = 0
            row_max_h = 0
            for o in row_items:
                ch = output_channels.get(str(o.get("outputID", "")), {})
                w = ch.get("imageWidth") or int(o["width"])
                h = ch.get("imageHeight") or int(o["height"])
                o["x"] = cur_x
                o["y"] = cur_y
                o["width"] = w
                o["height"] = h
                o["name"] = ch.get("name", "")
                o["sendCardSN"] = ch.get("sendCardSN", "")
                resolved.append(o)
                cur_x += w
                row_max_h = max(row_max_h, h)
            cur_y += row_max_h
        return resolved

    def fetch_full_state(self, wall_id: str = "1") -> Dict[str, Any]:
        r_dev = self.request("GET", "/ISAPI/System/deviceInfo")
        if not r_dev["ok"]:
            raise RuntimeError(r_dev.get("error") or f"连接失败 (HTTP {r_dev['status']})")

        r_walls = self.request("GET", "/ISAPI/DisplayDev/VideoWall")
        walls = self.parse_walls(r_walls["body"])
        if walls and not any(w["id"] == wall_id for w in walls):
            wall_id = walls[0]["id"]

        r_wall = self.request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}")
        r_outputs = self.request("GET", "/ISAPI/DisplayDev/Video/outputs/channels")
        r_wins = self.request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows")
        r_inputs = self.request("GET", "/ISAPI/DisplayDev/Video/inputs/channels")
        r_streams = self.request("GET", "/ISAPI/DisplayDev/Video/streaming/channels")
        r_scenes = self.request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene")

        wall_detail = parse_wall_detail = self.parse_wall_detail(r_wall["body"])
        output_channels = self.parse_outputs(r_outputs["body"])
        physical_outputs = self.resolve_physical_outputs(wall_detail["outputs"], output_channels)
        return {
            "device": self.parse_device_info(r_dev["body"]),
            "walls": walls,
            "wall": {
                "id": wall_id,
                "name": wall_detail["name"] or f"电视墙{wall_id}",
                "outputs": physical_outputs,
            },
            "windows": self.parse_windows(r_wins["body"]),
            "inputs": self.parse_inputs(r_inputs["body"]),
            "streams": self.parse_streams(r_streams["body"]),
            "scenes": self.parse_scenes(r_scenes["body"]),
        }

    def open_window(
        self,
        wall_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
        window_mode: int = 1,
        signal_type: str = "hdmi",
        signal_id: str = "",
    ) -> str:
        x = max(0, int(round(x)))
        y = max(0, int(round(y)))
        width = max(64, int(round(width)))
        height = max(64, int(round(height)))
        open_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<WallWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            "  <wndOperateMode>resolutionCoordinate</wndOperateMode>\n"
            "  <ResolutionRect>\n"
            f"    <Coordinate><x>{x}</x><y>{y}</y></Coordinate>\n"
            f"    <width>{width}</width>\n"
            f"    <height>{height}</height>\n"
            "  </ResolutionRect>\n"
            f"  <windowMode>{int(window_mode)}</windowMode>\n"
            "</WallWindow>"
        )
        r_open = self.request("POST", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows", open_xml)
        if not r_open["ok"]:
            raise RuntimeError(r_open.get("error") or r_open.get("body") or f"开窗失败 (HTTP {r_open['status']})")

        m = re.search(r"<ID>(\d+)</ID>|<id>(\d+)</id>", r_open["body"])
        win_id = (m.group(1) or m.group(2)) if m else ""
        if win_id and signal_id:
            self.bind_signal(wall_id, win_id, signal_type, signal_id, sub_id="1")
        return win_id

    def update_window(
        self,
        wall_id: str,
        win_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
        window_mode: int = 1,
    ) -> None:
        x = max(0, int(round(x)))
        y = max(0, int(round(y)))
        width = max(64, int(round(width)))
        height = max(64, int(round(height)))
        xml_payload = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<WallWindow version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            f"  <id>{win_id}</id>\n"
            "  <wndOperateMode>resolutionCoordinate</wndOperateMode>\n"
            "  <ResolutionRect>\n"
            f"    <Coordinate><x>{x}</x><y>{y}</y></Coordinate>\n"
            f"    <width>{width}</width>\n"
            f"    <height>{height}</height>\n"
            "  </ResolutionRect>\n"
            f"  <windowMode>{int(window_mode)}</windowMode>\n"
            "</WallWindow>"
        )
        r = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}", xml_payload)
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"更新窗口失败 (HTTP {r['status']})")

    def bind_signal(
        self,
        wall_id: str,
        win_id: str,
        signal_type: str,
        signal_id: str,
        sub_id: str = "1",
    ) -> None:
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
            r = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}", xml_payload)
            if not r["ok"]:
                raise RuntimeError(r.get("error") or r.get("body") or f"绑定 RTSP 失败 (HTTP {r['status']})")
            self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}/start", "")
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
            r = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}", xml_payload)
            if not r["ok"]:
                raise RuntimeError(r.get("error") or r.get("body") or f"绑定 HDMI 失败 (HTTP {r['status']})")

    def set_window_zorder(self, wall_id: str, win_id: str, action: str) -> None:
        if action not in ("top", "bottom"):
            raise ValueError("action must be 'top' or 'bottom'")
        r = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/{action}", "")
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"调整图层失败 (HTTP {r['status']})")

    def delete_window(self, wall_id: str, win_id: str) -> None:
        r = self.request("DELETE", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}")
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"关闭窗口失败 (HTTP {r['status']})")

    def clear_windows(self, wall_id: str) -> int:
        r_wins = self.request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows")
        wins = self.parse_windows(r_wins["body"])
        for w in wins:
            self.request("DELETE", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{w['id']}")
        return len(wins)

    def get_window_status(self, wall_id: str, win_id: str, sub_id: str = "1") -> Dict[str, Any]:
        r = self.request("GET", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/windows/{win_id}/sub/{sub_id}/status")
        if not r["ok"]:
            return {}
        try:
            root = ET.fromstring(r["body"])
            return {
                "isLinked": xml_find_text(root, "isLinked") == "true",
                "isDecoding": xml_find_text(root, "isDecoding") == "true",
                "isDecodingEnabled": xml_find_text(root, "isDecodingEnabled") == "true",
                "imageWidth": int(xml_find_text(root, "imageWidth", "0") or 0),
                "imageHeight": int(xml_find_text(root, "imageHeight", "0") or 0),
                "videoFPS": int(xml_find_text(root, "videoFPS", "0") or 0),
            }
        except Exception:
            return {}

    def register_rtsp_channel(self, name: str, rtsp_url: str) -> str:
        safe_name = xml_escape((name or "RTSP")[:30])
        safe_url = xml_escape(rtsp_url.strip())
        ch_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<StreamInputChannel version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            "  <id></id>\n"
            f"  <name>{safe_name}</name>\n"
            "  <group>desktop</group>\n"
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
        r = self.request("POST", "/ISAPI/DisplayDev/Video/streaming/channels", ch_xml)
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"添加 RTSP 通道失败 (HTTP {r['status']})")
        m = re.search(r"<ID>(\d+)</ID>|<id>(\d+)</id>", r["body"])
        return (m.group(1) or m.group(2)) if m else ""

    def delete_rtsp_channel(self, channel_id: str) -> None:
        r = self.request("DELETE", f"/ISAPI/DisplayDev/Video/streaming/channels/{channel_id}")
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"删除 RTSP 通道失败 (HTTP {r['status']})")

    def save_scene(self, wall_id: str, scene_id: str, name: str = "") -> None:
        scene_name = xml_escape(name or f"场景{scene_id}")
        xml_payload = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<WallScene version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
            f"  <id>{scene_id}</id>\n"
            f"  <sceneName>{scene_name}</sceneName>\n"
            "  <enabled>true</enabled>\n"
            "</WallScene>"
        )
        r1 = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}", xml_payload)
        r2 = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}/saveData", "")
        if not (r1["ok"] or r2["ok"]):
            raise RuntimeError(r2.get("error") or r1.get("error") or "保存场景失败")

    def activate_scene(self, wall_id: str, scene_id: str) -> None:
        r = self.request("PUT", f"/ISAPI/DisplayDev/VideoWall/{wall_id}/scene/{scene_id}/activate", "")
        if not r["ok"]:
            raise RuntimeError(r.get("error") or r.get("body") or f"调用场景失败 (HTTP {r['status']})")
