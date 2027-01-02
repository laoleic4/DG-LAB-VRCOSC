# ton_websocket_handler.py
"""ToNSaveManager WebSocket API 客户端：断线后自动重连"""
import asyncio
import json
import logging

import websockets
from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)


class WebSocketClient(QObject):
    status_update_signal = Signal(str)   # "connected" / "disconnected"
    message_received = Signal(str)
    error_signal = Signal(str)

    def __init__(self, url, reconnect_interval=3.0):
        super().__init__()
        self.url = url
        self.reconnect_interval = reconnect_interval
        self.websocket = None
        self._closing = False
        self._last_error = None

    async def start_connection(self):
        """连接并持续接收消息；连接失败或断开后按间隔自动重连，直到调用 close()/stop()"""
        self._closing = False
        while not self._closing:
            try:
                async with websockets.connect(self.url, proxy=None) as ws:
                    self.websocket = ws
                    self._last_error = None
                    logger.info(f"已连接 ToN WebSocket: {self.url}")
                    self.status_update_signal.emit("connected")
                    async for message in ws:
                        await self.process_message(message)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                error = f"WebSocket connection error: {e}"
                # 同一错误只上报一次，避免 ToNSaveManager 未启动时每隔几秒刷屏
                if not self._closing and error != self._last_error:
                    self._last_error = error
                    self.error_signal.emit(error)
            finally:
                was_connected = self.websocket is not None
                self.websocket = None
            if self._closing:
                break
            if was_connected:
                logger.info("ToN WebSocket 已断开，准备重连")
                self.status_update_signal.emit("disconnected")
            await asyncio.sleep(self.reconnect_interval)

    async def process_message(self, message):
        """解析 JSON 消息并转发"""
        logger.debug(message)
        try:
            json_data = json.loads(message)
        except (json.JSONDecodeError, TypeError):
            logger.warning("ws message is not json format")
            return
        self.message_received.emit(json.dumps(json_data))

    def stop(self):
        """标记停止，正在等待的重连循环会在下次检查时退出"""
        self._closing = True

    async def close(self):
        """关闭连接并停止重连"""
        self._closing = True
        if self.websocket:
            await self.websocket.close()
        self.status_update_signal.emit("disconnected")
