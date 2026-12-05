import socket, ssl, threading, os, json, sys, datetime, uuid, re, http.client, base64, glob

DIR = os.path.dirname(os.path.abspath(__file__))
CERT = os.path.join(DIR, "cert.pem")
KEY = os.path.join(DIR, "key.pem")
LOG_DIR = os.path.join(DIR, "logs")
MAP_FILE = os.path.join(DIR, "hosts.json")
CFG_FILE = os.path.join(DIR, "config.json")
DEVICE_FILE = os.path.join(DIR, "device.json")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 443

os.makedirs(LOG_DIR, exist_ok=True)
lock = threading.Lock()
seq = [0]


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


HOSTMAP = load_json(MAP_FILE, {})
CFG = load_json(CFG_FILE, {})
CFG.setdefault("enabled", True)
CFG.setdefault("base_url", "https://api.xiaomimimo.com/v1")
CFG.setdefault("model", "mimo-v2.6-flash")
CFG.setdefault("api_key", "")
CFG.setdefault("system_prompt", "你是一位耐心的高中老师。用简洁的中文回答，不要用表格和 emoji。")
CFG.setdefault("max_tokens", 800)
CFG.setdefault("image_prompt", "把图片里的文字完整读出来，按原样输出，不要解答，不要解释，不要总结。")
CFG.setdefault("image_system_prompt", "你是一个OCR引擎。只输出图片里的文字，逐行原样输出，不要任何解释、寒暄或补充。")

# hard guard: only the cheap tier is allowed
if any(k in CFG["model"].lower() for k in ("pro", "ultra", "speed")):
    CFG["model"] = "mimo-v2.6-flash"

TARGETS = load_json(os.path.join(DIR, "targets.json"), None) or load_json(os.path.join(DIR, "targets.example.json"), {})
VIDEO_HOSTS = set(TARGETS.get("cdn_hosts") or [])
VIDEO_DIR = os.path.join(DIR, "videos")
VIDEO_MAP = os.path.join(DIR, "video_map.json")
DEFAULT_VIDEO = os.path.join(DIR, "video.mp4")
DEVICE = load_json(DEVICE_FILE, {})

if not HOSTMAP:
    with open(os.path.join(DIR, "mitm.log"), "a", encoding="utf-8") as f:
        f.write("[FATAL] host map is empty, refusing to start\n")
    sys.exit(1)


def logline(msg):
    with lock:
        with open(os.path.join(DIR, "mitm.log"), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}\n")


def read_request(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(8192)
        if not chunk:
            return None
        data += chunk
    head, rest = data.split(b"\r\n\r\n", 1)
    hdrs = {}
    lines = head.split(b"\r\n")
    first = lines[0].decode("latin-1", "replace").split()
    for ln in lines[1:]:
        if b":" in ln:
            k, v = ln.split(b":", 1)
            hdrs[k.strip().lower().decode("latin-1")] = v.strip().decode("latin-1")
    try:
        cl = int(hdrs.get("content-length", "0"))
    except Exception:
        cl = 0
    while len(rest) < cl:
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
    return first, hdrs, head, rest[:cl]


def field(body, name):
    m = re.search(rb'name="' + name.encode() + rb'"\r\n\r\n(.*?)\r\n--', body, re.S)
    return m.group(1).decode("utf-8", "replace").strip() if m else ""


def parse_multipart(body, ctype):
    """Return (fields, files) with binary-safe part extraction."""
    fields, files = {}, {}
    m = re.search(r'boundary="?([^";]+)"?', ctype or "")
    if not m:
        return fields, files
    boundary = b"--" + m.group(1).encode()
    for part in body.split(boundary):
        if not part or part in (b"--", b"--\r\n"):
            continue
        part = part[2:] if part.startswith(b"\r\n") else part
        if part.endswith(b"--"):
            part = part[:-2]
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        nm = re.search(rb'name="([^"]*)"', head)
        if not nm:
            continue
        name = nm.group(1).decode("latin-1")
        if re.search(rb'filename="', head):
            files[name] = data
        else:
            fields[name] = data.decode("utf-8", "replace").strip()
    return fields, files


def emit(tls, event, data):
    payload = f"event:{event}\nid:{uuid.uuid4()}\nretry:1000\ndata:\n{data}\n\n".encode()
    tls.sendall(f"{len(payload):x}\r\n".encode() + payload + b"\r\n")


def msg_json(mid, scene, item):
    return json.dumps({"msg": "成功", "code": 0, "data": {
        "msg": {"messageScene": scene, "messageId": mid, "messageRole": "assistant"},
        "list": [item]}}, ensure_ascii=False)


def mimo_stream(user_content, system=None, max_tokens=None, no_think=False):
    from urllib.parse import urlparse
    u = urlparse(CFG["base_url"])
    host = u.netloc
    base_path = u.path.rstrip("/")
    conn = http.client.HTTPSConnection(host, timeout=90)
    req = {
        "model": CFG["model"],
        "messages": [
            {"role": "system", "content": system or CFG["system_prompt"]},
            {"role": "user", "content": user_content},
        ],
        "stream": True,
        "max_tokens": max_tokens or CFG["max_tokens"],
    }
    if no_think:
        req["thinking"] = {"type": "disabled"}
    payload = json.dumps(req, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "api-key": CFG["api_key"],
        "Authorization": "Bearer " + CFG["api_key"],
    }
    conn.request("POST", base_path + "/chat/completions", payload, headers)
    resp = conn.getresponse()
    if resp.status != 200:
        err = resp.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"mimo {resp.status}: {err}")
    buf = b""
    while True:
        chunk = resp.read(1024)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            try:
                obj = json.loads(data)
                delta = obj["choices"][0]["delta"]
                rc = delta.get("reasoning_content") or ""
                if rc:
                    yield ("reasoning", rc)
                piece = delta.get("content") or ""
                if piece:
                    yield ("text", piece)
            except Exception:
                continue


def vkey(p):
    m = re.search(r"(\d+)", os.path.basename(p))
    return (int(m.group(1)) if m else 0, os.path.basename(p))


def pick_video(path):
    vids = sorted(glob.glob(os.path.join(VIDEO_DIR, "*.mp4")), key=vkey)
    if not vids:
        return DEFAULT_VIDEO
    name = os.path.basename(path.split("?")[0])
    key = name[:-4] if name.lower().endswith(".mp4") else name
    with lock:
        try:
            mp = load_json(VIDEO_MAP, {})
        except Exception:
            mp = {}
        cur = mp.get(key)
        if cur and os.path.exists(cur):
            return cur
        used = set(mp.values())
        nxt = None
        for v in vids:
            if os.path.abspath(v) not in used:
                nxt = os.path.abspath(v)
                break
        if nxt is None:
            nxt = os.path.abspath(vids[len(mp) % len(vids)])
        mp[key] = nxt
        try:
            with open(VIDEO_MAP, "w", encoding="utf-8") as f:
                json.dump(mp, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    logline(f"map {key[:12]}... -> {os.path.basename(nxt)}")
    return nxt


def serve_video(tls, hdrs, path, sid):
    if not path.lower().split("?")[0].endswith(".mp4"):
        logline(f"[{sid}] video 404 {path}")
        tls.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return
    video = pick_video(path)
    if not os.path.exists(video):
        logline(f"[{sid}] video 404 (no file)")
        tls.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return
    size = os.path.getsize(video)
    start, end, status, extra = 0, size - 1, "200 OK", ""
    m = re.match(r"bytes=(\d*)-(\d*)", hdrs.get("range", ""))
    if m:
        if m.group(1):
            start = int(m.group(1))
        if m.group(2):
            end = min(int(m.group(2)), size - 1)
        if start >= size:
            tls.sendall(f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            return
        status = "206 Partial Content"
        extra = f"Content-Range: bytes {start}-{end}/{size}\r\n"
    with open(video, "rb") as f:
        f.seek(start)
        body = f.read(end - start + 1)
    head = (f"HTTP/1.1 {status}\r\nContent-Type: video/mp4\r\nContent-Length: {len(body)}\r\n"
            f"Accept-Ranges: bytes\r\n{extra}Connection: close\r\n\r\n").encode()
    logline(f"[{sid}] video {status} {os.path.basename(video)} {len(body)}B")
    tls.sendall(head + body)


def remember_device(fields):
    """Persist the device profile from the first real request (local only, gitignored)."""
    keys = ["deviceSn", "deviceId", "model", "screen", "appVersion", "osAppVersion",
            "client", "deviceSku", "mid", "imei", "product"]
    new = {k: fields[k].strip() for k in keys if fields.get(k)}
    if not new or new == DEVICE:
        return
    DEVICE.update(new)
    try:
        with open(DEVICE_FILE, "w", encoding="utf-8") as f:
            json.dump(DEVICE, f, ensure_ascii=False, indent=2)
        logline(f"device profile saved: model={DEVICE.get('model')} sn={DEVICE.get('deviceSn')}")
    except Exception as e:
        logline(f"device save failed: {e}")


def clean_question(q):
    """Strip the dictionary "explain from a study angle" wrapper, keep only the looked-up text."""
    t = (q or "").strip()
    if "学习的角度来解释这句话" in t:
        m = re.search(r"[“\"「『](.+?)[”\"」』]", t)
        if m:
            return m.group(1).strip()
    return t

def handle_ai(tls, head, hdrs, body, sid):
    fields, files = parse_multipart(body, hdrs.get("content-type", ""))
    scene = (fields.get("messageScene") or "dayiPracticeAsk").strip()
    remember_device(fields)
    device = (fields.get("deviceId") or DEVICE.get("deviceId") or DEVICE.get("deviceSn") or "").strip()
    raw = fields.get("messageContents") or ""
    question = ""
    try:
        for it in json.loads(raw):
            if it.get("type") == "text":
                question = it.get("text", {}).get("content", "")
    except Exception:
        pass

    image = files.get("messageImages")
    if not CFG.get("api_key"):
        return False

    if image:  # 拍照、扫描头扫图等任何带图的场景都走这里
        user_content = [
            {"type": "text", "text": CFG.get("image_prompt", "把图片里的文字完整读出来，按原样输出。")},
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}},
        ]
        sys_prompt = None
        img_tokens = int(CFG.get("image_max_tokens", 1200))
        no_think = True
        label = f"[image {len(image)}B]"
    elif question:
        user_content = clean_question(question)
        sys_prompt = None
        img_tokens = None
        no_think = False
        label = question[:80]
    else:
        return False

    logline(f"[{sid}] AI {scene}: {label}")
    mid = "A_" + uuid.uuid4().hex.upper()
    chatid = uuid.uuid4().hex.upper()
    uid = "U_" + uuid.uuid4().hex.upper()

    tls.sendall(b"HTTP/1.1 200 OK\r\nServer: YDWS\r\nContent-Type: text/event-stream\r\n"
                b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")

    emit(tls, "begin", json.dumps({"msg": "成功", "code": 0, "data": {
        "msg": {"messageScene": scene, "messageId": mid, "messageRole": "assistant"},
        "list": [{"chat": {"assistantMessageId": mid, "chatId": chatid,
                           "aiNotebookQuestionId": "", "yid": "", "aiNotebookStatus": 0,
                           "userMessageId": uid, "deviceId": device}, "type": "chat"}]}},
        ensure_ascii=False))
    emit(tls, "message", msg_json(mid, scene, {"type": "intention", "intention": {"intention": "intention_other"}}))
    emit(tls, "message", msg_json(mid, scene, {"strategy": {"supportAiNotebook": False, "supportDeepExplain": False,
                                                            "strategy": "no_explain", "supportVideoTutor": True},
                                               "type": "strategy"}))
    emit(tls, "message", msg_json(mid, scene, {"type": "hitTiku", "hitTiku": {"showTiku": False}}))

    try:
        for kind, piece in mimo_stream(user_content, sys_prompt, img_tokens, no_think):
            if kind == "reasoning":
                emit(tls, "message", msg_json(mid, scene, {"text": {"type": "reasoningText", "content": piece}, "type": "text"}))
            else:
                emit(tls, "message", msg_json(mid, scene, {"text": {"type": "text", "content": piece}, "type": "text"}))
    except Exception as e:
        logline(f"[{sid}] MIMO-ERR {e}")
        emit(tls, "message", msg_json(mid, scene, {"text": {"type": "text", "content": "（MiMo 调用失败）"}, "type": "text"}))

    emit(tls, "end", "[DONE]")
    tls.sendall(b"0\r\n\r\n")
    return True


def forward(tls, head, hdrs, body, ip, sid):
    host = hdrs.get("host", "").split(":")[0]
    up = socket.create_connection((ip, 443), 10)
    up.settimeout(30)
    uctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    uctx.check_hostname = False
    uctx.verify_mode = ssl.CERT_NONE
    ups = uctx.wrap_socket(up, server_hostname=host)
    lines = head.split(b"\r\n")
    newlines = [lines[0]]
    for ln in lines[1:]:
        low = ln.lower()
        if low.startswith(b"connection:") or low.startswith(b"proxy-connection:"):
            continue
        newlines.append(ln)
    newlines.append(b"Connection: close")
    ups.sendall(b"\r\n".join(newlines) + b"\r\n\r\n" + body)
    cw = None
    total = 0
    while True:
        data = ups.recv(65536)
        if not data:
            break
        total += len(data)
        tls.sendall(data)
    logline(f"[{sid}] forward {hdrs.get('host')} -> {total}B")
    try:
        ups.close()
    except Exception:
        pass


def handle(conn, addr):
    with lock:
        seq[0] += 1
        sid = seq[0]
    peer = f"{addr[0]}:{addr[1]}"
    sni = {"name": ""}
    try:
        conn.settimeout(30)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERT, KEY)

        def cb(sslsock, server_name, c):
            sni["name"] = server_name or ""
            return None

        ctx.sni_callback = cb
        tls = ctx.wrap_socket(conn, server_side=True)
        req = read_request(tls)
        if not req:
            return
        first, hdrs, head, body = req
        path = first[1] if len(first) > 1 else "/"
        host = sni["name"] or hdrs.get("host", "").split(":")[0]

        if host in VIDEO_HOSTS and CFG.get("video_enabled", True):
            serve_video(tls, hdrs, path, sid)
            return

        ip = HOSTMAP.get(host)
        if not ip:
            logline(f"[{sid}] {peer} SNI={host} NOT-IN-MAP")
            return
        logline(f"[{sid}] {peer} {first[0]} {path} SNI={host}")

        if CFG.get("enabled") and path.startswith("/teacherp/chat/ask/sse"):
            if handle_ai(tls, head, hdrs, body, sid):
                return
        forward(tls, head, hdrs, body, ip, sid)
    except ssl.SSLError as e:
        logline(f"[{sid}] {peer} TLS-FAIL {e}")
    except Exception as e:
        logline(f"[{sid}] {peer} ERR {type(e).__name__}: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(128)
    logline(f"mitm :{PORT} map={len(HOSTMAP)} ai={'on' if CFG.get('api_key') else 'off'} model={CFG['model']}")
    while True:
        try:
            conn, addr = srv.accept()
        except Exception as e:
            logline(f"accept {e}")
            continue
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    main()
