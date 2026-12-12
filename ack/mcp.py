"""Minimal MCP stdio client for SkyLink, so ack can read live game state without a harness.

    from ack.mcp import SkyLink
    mcp = SkyLink.launch(cfg)          # starts dotnet + SkyLinkLauncher.dll
    mcp.call('get_cell_info')          # tool name as the server lists it
    mcp.close()
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
from pathlib import Path

PROTOCOL = '2024-11-05'
LAUNCHER = 'SKSE/Plugins/SkyLinkAI_Launcher/SkyLinkLauncher.dll'


class MCPError(RuntimeError):
    pass


def launcher(cfg) -> Path:
    path = cfg.data_path(LAUNCHER)
    if not path.exists():
        raise MCPError(f'SkyLink launcher not found at {path}: install SkyLink AI with Vortex')
    return path


class MCP:
    def __init__(self, launcher_dll: Path):
        self.proc = subprocess.Popen(['dotnet', str(launcher_dll)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                     encoding='utf-8', bufsize=1)
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self.next_id = 0
        reply = self.request('initialize', {'protocolVersion': PROTOCOL, 'capabilities': {},
                                            'clientInfo': {'name': 'ack', 'version': '1.0'}})
        if 'error' in reply:
            raise MCPError(f'initialize failed: {reply["error"]}')
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def _reader(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _send(self, payload: dict):
        self.proc.stdin.write(json.dumps(payload) + '\n')
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 240) -> dict:
        self.next_id += 1
        rid = self.next_id
        self._send({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
        while True:
            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                raise MCPError(f'{method}: no reply in {timeout:g}s')
            if line is None:
                raise MCPError(f'{method}: SkyLink closed the pipe')
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get('id') == rid:
                return msg

    def call(self, name: str, arguments: dict | None = None, timeout: float = 240) -> dict:
        reply = self.request('tools/call', {'name': name, 'arguments': arguments or {}}, timeout)
        if 'error' in reply:
            raise MCPError(f'{name}: {reply["error"]}')
        content = reply.get('result', {}).get('content', [])
        text = next((c.get('text', '') for c in content if c.get('type') == 'text'), '')
        try:
            return json.loads(text) if text else {}
        except ValueError:
            return {'text': text}

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.terminate()
        except OSError:
            pass


class SkyLink(MCP):
    @classmethod
    def launch(cls, cfg) -> 'SkyLink':
        return cls(launcher(cfg))
