#!/usr/bin/env python3
"""Dependency-free WebSocket relay for heart-rate data.

    /ws/...   -> publisher  (the watch app, e.g. HeartSoos)
    /listen   -> listener   (the PC running relay_client.py)

Every text frame received from a publisher is forwarded to all listeners.
Pure standard library: nothing to install, works on a host without DNS.

    python3 relay.py            # listens on 0.0.0.0:8790
"""
import base64
import hashlib
import json
import socket
import struct
import threading
import time

PORT = 8790
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

listeners = []
lock = threading.Lock()


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def text_frame(payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        return bytes([0x81, n]) + payload
    if n < 65536:
        return bytes([0x81, 126]) + struct.pack(">H", n) + payload
    return bytes([0x81, 127]) + struct.pack(">Q", n) + payload


def read_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def read_frame(sock):
    b1, b2 = read_exact(sock, 2)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack(">H", read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", read_exact(sock, 8))[0]
    key = read_exact(sock, 4) if masked else None
    payload = read_exact(sock, length) if length else b""
    if key:
        payload = bytes(c ^ key[i % 4] for i, c in enumerate(payload))
    return opcode, payload


def handshake(sock):
    header = b""
    while b"\r\n\r\n" not in header:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("empty handshake")
        header += chunk
    lines = header.decode("latin-1").split("\r\n")
    path = lines[0].split(" ")[1] if " " in lines[0] else "/"
    key = ""
    for line in lines:
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    response = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Accept: %s\r\n\r\n" % accept
    )
    sock.sendall(response.encode())
    return path


def serve_client(sock, ip):
    try:
        path = handshake(sock)
    except Exception as exc:  # noqa: BLE001
        log("handshake failed %s: %s" % (ip, exc))
        sock.close()
        return

    if path.startswith("/ws"):
        log("publisher connected: %s (%s)" % (ip, path))
        n = 0
        try:
            while True:
                opcode, payload = read_frame(sock)
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    sock.sendall(bytes([0x8A, len(payload)]) + payload)
                    continue
                if opcode == 0x1:
                    n += 1
                    if n == 1 or n % 60 == 0:
                        log("frame #%d: %s" % (n, payload[:80].decode("utf-8", "replace")))
                    with lock:
                        targets = list(listeners)
                    for target in targets:
                        try:
                            target.sendall(text_frame(payload))
                        except Exception:  # noqa: BLE001
                            with lock:
                                if target in listeners:
                                    listeners.remove(target)
        except Exception:  # noqa: BLE001
            pass
        finally:
            sock.close()
            log("publisher disconnected: %s (%d frames)" % (ip, n))
        return

    with lock:
        listeners.append(sock)
        total = len(listeners)
    log("listener connected: %s (%s) - total %d" % (ip, path, total))
    try:
        try:
            sock.sendall(text_frame(json.dumps({"relay": "ready"}).encode()))
        except Exception:  # noqa: BLE001
            pass
        while True:
            opcode, payload = read_frame(sock)
            if opcode == 0x8:
                break
            if opcode == 0x9:
                sock.sendall(bytes([0x8A, len(payload)]) + payload)
    except Exception:  # noqa: BLE001
        pass
    finally:
        with lock:
            if sock in listeners:
                listeners.remove(sock)
            total = len(listeners)
        sock.close()
        log("listener left: %s - total %d" % (ip, total))


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(16)
    log("heart-rate relay listening on 0.0.0.0:%d" % PORT)
    while True:
        client, addr = srv.accept()
        client.settimeout(None)
        threading.Thread(target=serve_client, args=(client, addr[0]), daemon=True).start()


if __name__ == "__main__":
    main()
