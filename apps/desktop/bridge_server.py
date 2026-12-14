"""
本地双向桥接服务（桌面端 <-> 浏览器插件 统一联动核心）
- WebSocket (ws://127.0.0.1:27391):
  * 桌面悬浮按钮点击 EN / 双语 / 中 -> 实时广播给 Chrome/Edge 插件执行原生 DOM 切换
  * 插件端切换模式或报告当前标签页状态（是否为可翻译网页 / chrome:// / PDF）-> 实时同步回桌面端
- HTTP API (http://127.0.0.1:27392):
  * POST /translate_batch: 浏览器插件共享桌面端 Kimi 大模型引擎 + SQLite 翻译缓存
  * GET  /status: 查询当前模式、连接状态与缓存条数
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

import websockets

from llm_translator import KimiTranslator


class LocalBridgeServer:
    def __init__(
        self,
        translator: KimiTranslator,
        ws_port: int = 27391,
        http_port: int = 27392,
        on_extension_mode: Callable[[str], None] | None = None,
        on_extension_status_change: Callable[[], None] | None = None,
    ):
        self.translator = translator
        self.ws_port = ws_port
        self.http_port = http_port
        self.on_extension_mode = on_extension_mode
        self.on_extension_status_change = on_extension_status_change

        self._current_mode: str = "en"
        self._clients: set = set()
        self._clients_lock = threading.Lock()
        self._tab_can_translate: bool = True
        self._active_tab_url: str = ""

        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_server = None
        self._http_server: ThreadingHTTPServer | None = None
        self._stop_event = threading.Event()

    @property
    def has_connected_extension(self) -> bool:
        with self._clients_lock:
            return len(self._clients) > 0

    @property
    def browser_dom_ready(self) -> bool:
        """浏览器扩展已连上，且当前活动标签页支持 DOM 整页翻译（非 PDF / chrome:// 等内置页）"""
        return self.has_connected_extension and self._tab_can_translate

    def set_current_mode(self, mode: str) -> None:
        self._current_mode = mode

    def start(self) -> None:
        threading.Thread(target=self._run_ws_thread, daemon=True, name="trans-WS").start()
        threading.Thread(target=self._run_http_thread, daemon=True, name="trans-HTTP").start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._http_server:
            try:
                self._http_server.shutdown()
                self._http_server.server_close()
            except Exception:
                pass

    def broadcast_mode(self, mode: str, force_refresh: bool = False) -> None:
        self._current_mode = mode
        payload = json.dumps(
            {"type": "SET_MODE", "mode": mode, "forceRefresh": force_refresh},
            ensure_ascii=False,
        )
        self._broadcast_raw(payload)

    def _broadcast_raw(self, payload: str) -> None:
        loop = self._ws_loop
        if not loop or not loop.is_running():
            return

        async def _send_all():
            with self._clients_lock:
                targets = list(self._clients)
            dead = []
            for ws in targets:
                try:
                    await ws.send(payload)
                except Exception:
                    dead.append(ws)
            if dead:
                with self._clients_lock:
                    for ws in dead:
                        self._clients.discard(ws)

        try:
            asyncio.run_coroutine_threadsafe(_send_all(), loop)
        except Exception:
            pass

    def _run_ws_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._ws_loop = loop

        async def _handler(ws):
            with self._clients_lock:
                self._clients.add(ws)
            if self.on_extension_status_change:
                self.on_extension_status_change()
            try:
                # 刚连接时同步当前桌面按钮模式给插件
                await ws.send(
                    json.dumps(
                        {"type": "WELCOME", "mode": self._current_mode},
                        ensure_ascii=False,
                    )
                )
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    mtype = msg.get("type")
                    if mtype == "MODE_SYNC":
                        mode = msg.get("mode")
                        if mode in ("en", "bi", "zh"):
                            self._current_mode = mode
                            if self.on_extension_mode:
                                self.on_extension_mode(mode)
                    elif mtype == "TAB_STATUS":
                        self._tab_can_translate = bool(msg.get("canTranslate", True))
                        self._active_tab_url = str(msg.get("url", ""))
                        if self.on_extension_status_change:
                            self.on_extension_status_change()
                    elif mtype == "PING":
                        await ws.send('{"type":"PONG"}')
            except Exception:
                pass
            finally:
                with self._clients_lock:
                    self._clients.discard(ws)
                if self.on_extension_status_change:
                    self.on_extension_status_change()

        async def _serve():
            try:
                async with websockets.serve(
                    _handler,
                    "127.0.0.1",
                    self.ws_port,
                    ping_interval=20,
                    ping_timeout=20,
                ) as server:
                    self._ws_server = server
                    print(f"[trans] WebSocket 桥接监听 ws://127.0.0.1:{self.ws_port}")
                    while not self._stop_event.is_set():
                        await asyncio.sleep(0.5)
            except Exception as e:
                print(f"[trans] WebSocket 启动失败: {e}")

        try:
            loop.run_until_complete(_serve())
        except Exception:
            pass
        finally:
            try:
                loop.close()
            except Exception:
                pass

    def _run_http_thread(self) -> None:
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                # 静音高频访问日志
                return

            def _send_json(self, code: int, obj: dict):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/status"):
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "mode": bridge._current_mode,
                            "connectedExtensions": len(bridge._clients),
                            "cacheCount": bridge.translator.cache.count(),
                            "engine": bridge.translator.cfg.active_engine_label(),
                        },
                    )
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                if self.path.startswith("/translate_batch"):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        req = json.loads(raw.decode("utf-8"))
                        texts = req.get("texts") or []
                        context = str(req.get("context") or "网页界面")
                        if not isinstance(texts, list):
                            self._send_json(400, {"ok": False, "error": "texts must be list"})
                            return
                        translations = bridge.translator.translate_batch(
                            [str(t) for t in texts],
                            context_hint=context,
                        )
                        err = bridge.translator.last_error
                        self._send_json(
                            200,
                            {
                                "ok": bool(translations) or not err,
                                "translations": translations,
                                "error": err,
                            },
                        )
                    except Exception as e:
                        self._send_json(500, {"ok": False, "error": str(e)})
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

        try:
            self._http_server = ThreadingHTTPServer(("127.0.0.1", self.http_port), Handler)
            print(f"[trans] HTTP 翻译桥接监听 http://127.0.0.1:{self.http_port}")
            self._http_server.serve_forever()
        except Exception as e:
            print(f"[trans] HTTP 桥接启动失败: {e}")
