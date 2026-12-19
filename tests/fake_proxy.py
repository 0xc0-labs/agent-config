"""Simulate only the local scheduler probe, over stdin and stdout."""

import base64
import hashlib
import json
import os
import sys
import time

stdin = sys.stdin.buffer
write = sys.stdout.buffer.write
mode = os.environ["MODE"]
assert sys.argv[1:] == ["app-server", "proxy"]
assert stdin.readline() == b"GET / HTTP/1.1\r\n"
headers = {}
while (line := stdin.readline()) != b"\r\n":
    name, value = line.split(b":", 1)
    headers[name.lower()] = value.strip()
assert headers[b"host"] == b"localhost"
if mode == "hang":
    time.sleep(30)
key = headers[b"sec-websocket-key"]
accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
      b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")


def receive():
    op, size = stdin.read(2)
    assert op == 129 and size >= 128
    size -= 128
    if size == 126:
        size = int.from_bytes(stdin.read(2), "big")
    mask = stdin.read(4)
    return json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(stdin.read(size))))


def reply(data):
    payload = json.dumps(data).encode()
    length = len(payload)
    write(b"\x81" + (bytes([length]) if length < 126 else b"\x7e" + length.to_bytes(2, "big")) + payload)


init = receive()
assert init["method"] == "initialize" and init["params"]["clientInfo"]["name"]
reply({"id": init["id"], "result": {}})
assert receive()["method"] == "initialized"
read = receive()
assert read["method"] == "thread/read"
assert read["params"] == {"threadId": os.environ["CODEX_THREAD_ID"], "includeTurns": False}
if mode == "error":
    reply({"id": read["id"], "error": "private"})
elif mode == "oversize":
    write(b"\x81\x7f" + (2**32).to_bytes(8, "big"))
else:
    target = {"id": read["params"]["threadId"], "status": {"type": mode}, "preview": "private" * 25}
    if mode == "wrong-thread":
        target.update(id="other", status={"type": "idle"})
    reply({"id": read["id"], "result": {"thread": target}})
