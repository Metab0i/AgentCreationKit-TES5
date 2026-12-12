"""Send one command to the running ack CK daemon and print its JSON reply.

    python -m ack.ck.ctl status
    python -m ack.ck.ctl wait idle 60
    python -m ack.ck.ctl load Skyrim.esm SSECKTest.esp --active SSECKTest.esp
    python -m ack.ck.ctl warnings                 # the CK's warning summary (deduplicated, grouped)
    python -m ack.ck.ctl warnings full [path]     # and write every distinct text to JSON
    python -m ack.ck.ctl '{"cmd": "place", "base": "CommonChair01", "editor_id": "Chair01"}'

The daemon (ack.ck.daemon) is the only process that acts on the CK; it answers the CK's warnings itself and
blocks until the requested work is really done.
"""
from __future__ import annotations

import json
import socket
import sys

from .. import config


def _command(argv: list[str]) -> dict:
    if not argv:
        return {'cmd': 'status'}
    if argv[0].startswith('{'):
        return json.loads(argv[0])
    name = argv[0].lower()
    rest = argv[1:]
    if name == 'load':
        plugins, active = [], None
        i = 0
        while i < len(rest):
            if rest[i] == '--active':
                i += 1
                active = rest[i]
            else:
                plugins.append(rest[i])
            i += 1
        return {'cmd': 'load', 'plugins': plugins, 'active': active}
    if name == 'wait':
        cmd = {'cmd': 'wait', 'until': rest[0] if rest else 'idle'}
        if cmd['until'] in ('cell', 'dialog', 'gone') and len(rest) > 1:
            cmd['value'] = rest[1]
            cmd['timeout'] = float(rest[2]) if len(rest) > 2 else 120
        elif len(rest) > 1:
            cmd['timeout'] = float(rest[1])
        return cmd
    if name == 'answer':
        return {'cmd': 'answer', 'hwnd': int(rest[0], 0), 'button': rest[1]}
    if name == 'shot':
        return {'cmd': 'shot', 'path': rest[0] if rest else None, 'main': '--main' in rest}
    if name == 'close':
        return {'cmd': 'close', 'force': '--force' in rest}
    if name == 'menu':
        return {'cmd': 'menu', 'path': ' '.join(rest)}
    if name == 'ref':
        cmd = {'cmd': 'ref', 'ref': rest[0]}
        if '--position' in rest:
            i = rest.index('--position')
            cmd['position'] = [None if v == '_' else float(v) for v in rest[i + 1:i + 4]]
        if '--rotation' in rest:
            i = rest.index('--rotation')
            cmd['rotation'] = [None if v == '_' else float(v) for v in rest[i + 1:i + 4]]
        if '--scale' in rest:
            cmd['scale'] = float(rest[rest.index('--scale') + 1])
        return cmd
    if name in ('cell', 'select', 'delete', 'place'):
        fields = {'cell': 'editor_id', 'select': 'ref', 'delete': 'ref', 'place': 'base'}
        cmd = {'cmd': name, fields[name]: rest[0]}
        if name == 'place' and len(rest) > 1:
            cmd['editor_id'] = rest[1]
        return cmd
    if name == 'warnings':
        cmd = {'cmd': 'warnings'}
        if rest:
            cmd['full'] = rest[0].lower() == 'full'
            if cmd['full'] and len(rest) > 1:
                cmd['path'] = rest[1]
        return cmd
    return {'cmd': name, **({'value': rest[0]} if rest else {})}


def send(command: dict) -> dict:
    cfg = config.load()
    info = cfg.work_dir / 'ckd.json'
    if not info.exists():
        raise SystemExit(f'the CK daemon is not running (start it with: python -m ack.ck.daemon); no {info}')
    where = json.loads(info.read_text(encoding='utf8'))
    with socket.create_connection(('127.0.0.1', where['port']), timeout=3600) as s:
        s.sendall((json.dumps(command) + '\n').encode('utf8'))
        data = b''
        while not data.endswith(b'\n'):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode('utf8'))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    reply = send(_command(argv))
    if not reply.get('ok'):
        print(json.dumps(reply, ensure_ascii=False))
        return 1
    if argv and argv[0].lower() == 'status' or not argv:
        print(json.dumps(reply['state'], indent=1, ensure_ascii=False))
    else:
        print(json.dumps(reply, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
