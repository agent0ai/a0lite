"""One uncompressed WebSocket for Responses JSON, with no subprotocol or extensions."""

import asyncio
import base64
import hashlib
import json
import os
from email import message_from_bytes
from urllib.parse import urlsplit


async def connect(endpoint, headers):
    url = urlsplit(endpoint)
    tls = url.scheme == "https"
    key = base64.b64encode(os.urandom(16)).decode()
    digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
    request = [f"GET {url.path} HTTP/1.1", f"Host: {url.netloc}", "Upgrade: websocket", "Connection: Upgrade",
               f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", *(f"{k}: {v}" for k, v in headers.items())]
    if any("\r" in line or "\n" in line for line in request):
        raise ValueError("Invalid WebSocket header")
    reader, writer = await asyncio.open_connection(url.hostname, url.port or (443 if tls else 80), ssl=tls)
    try:
        writer.write(("\r\n".join(request) + "\r\n\r\n").encode())
        status, fields = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n", 1)
        reply = message_from_bytes(fields)
        if (status.split()[:2] != [b"HTTP/1.1", b"101"] or reply.get("Upgrade", "").lower() != "websocket"
                or "upgrade" not in {word.strip().lower() for word in reply.get("Connection", "").split(",")}
                or reply.get("Sec-WebSocket-Accept") != base64.b64encode(digest).decode()
                or "Sec-WebSocket-Extensions" in reply or "Sec-WebSocket-Protocol" in reply):
            raise ConnectionError("WebSocket upgrade refused")
        return reader, writer
    except BaseException:
        writer.close()
        raise


async def send(writer, data, opcode=1):
    size, mask = len(data), os.urandom(4)
    length = bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2) if size < 65536 else b"\x7f" + size.to_bytes(8)
    writer.write(bytes([128 | opcode, 128 | length[0]]) + length[1:] + mask)
    data = bytearray(data)
    for i, key in enumerate(mask):  # translate the four lanes in C, even for multi-MB images
        data[i::4] = data[i::4].translate(bytes(x ^ key for x in range(256)))
    writer.write(data)
    await writer.drain()


async def receive(reader, writer):
    message = bytearray()
    opcode = 1  # text, then continuations; control frames can come between them
    while True:
        first, size = await reader.readexactly(2)
        kind = first & 127
        if size >= 128 or kind not in (opcode, 8, 9, 10) or kind >= 8 and (first < 128 or size > 125):
            raise ConnectionError("Invalid WebSocket frame")
        if size >= 126:
            size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8))
        if len(message) + size > 64 << 20:
            raise ConnectionError("WebSocket message too large")
        data = await reader.readexactly(size)
        if kind == 8:
            await send(writer, data, 8)
            raise ConnectionError("WebSocket closed")
        if kind == 9:
            await send(writer, data, 10)
        if kind == opcode:
            message.extend(data)
            if first & 128:
                return json.loads(message)
            opcode = 0
