#!/usr/bin/env python3
import os, socket, uuid, datetime

PORT = int(os.environ.get("FOCUS_PORT", "5070"))
IP = socket.gethostbyname(socket.gethostname())
dialogs = {}          # call-id -> to-tag (um dialogo por participante)

def log(msg):
    print("%s [focus] %s" % (datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], msg), flush=True)

def parse(data):
    head, _, body = data.partition("\r\n\r\n")
    lines = head.split("\r\n")
    hdrs = {}
    for l in lines[1:]:
        if ":" in l:
            k, v = l.split(":", 1)
            hdrs.setdefault(k.strip().lower(), []).append(v.strip())
    return lines[0], hdrs, body

def reply(code, reason, hdrs, to_tag, extra="", body=""):
    out = ["SIP/2.0 %d %s" % (code, reason)]
    for v in hdrs.get("via", []):          out.append("Via: " + v)
    for v in hdrs.get("record-route", []): out.append("Record-Route: " + v)
    out.append("From: " + hdrs["from"][0])
    to = hdrs["to"][0]
    out.append("To: " + (to if "tag=" in to else "%s;tag=%s" % (to, to_tag)))
    out.append("Call-ID: " + hdrs["call-id"][0])
    out.append("CSeq: " + hdrs["cseq"][0])
    if extra: out.append(extra)
    out.append("Content-Length: %d" % len(body))
    return ("\r\n".join(out) + "\r\n\r\n" + body).encode()

def sdp():
    return ("v=0\r\no=focus 1 1 IN IP4 %s\r\ns=Conferencia\r\nc=IN IP4 %s\r\nt=0 0\r\n"
            "m=audio 40000 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\n") % (IP, IP)

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("0.0.0.0", PORT))
log("a escuta em %s:%d" % (IP, PORT))
while True:
    data, addr = sock.recvfrom(65535)
    try:
        start, h, _ = parse(data.decode(errors="replace"))
        if start.startswith("SIP/2.0"):
            continue
        method = start.split()[0]
        cid = h["call-id"][0]
        if method == "INVITE":
            tag = dialogs.setdefault(cid, uuid.uuid4().hex[:8])      # retransmissao -> mesmo to-tag
            log("INVITE  call-id=%s  participantes=%d" % (cid, len(dialogs)))
            sock.sendto(reply(200, "OK", h, tag,
                              "Contact: <sip:focus@%s:%d>\r\nContent-Type: application/sdp" % (IP, PORT), sdp()), addr)
        elif method == "ACK":
            log("ACK     call-id=%s" % cid)
        elif method == "BYE":
            if cid in dialogs:
                tag = dialogs.pop(cid)
                log("BYE     call-id=%s  participantes=%d" % (cid, len(dialogs)))
                sock.sendto(reply(200, "OK", h, tag), addr)
            else:
                sock.sendto(reply(481, "Call/Transaction Does Not Exist", h, uuid.uuid4().hex[:8]), addr)
        else:
            sock.sendto(reply(501, "Not Implemented", h, uuid.uuid4().hex[:8]), addr)
    except Exception as e:
        log("erro a tratar mensagem de %s: %s" % (addr, e))