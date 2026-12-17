#!/usr/bin/env python3
"""Focus: servidor de conferencias minimo (UAS SIP sobre UDP, stateful por dialogo).
 - Responde 200 OK a INVITE (com SDP) e a BYE; ignora ACK. Nao mistura media.
 - Faz eco de Via e Record-Route (obrigatorio para o BYE passar pelo Kamailio).
 - Sala da equipa: quando o chefe (leader) sai, o Focus termina a sessao de todos os
   outros participantes dessa sala (envia-lhes um BYE)."""
import os, re, socket, uuid, datetime

PORT = int(os.environ.get("FOCUS_PORT", "5070"))
TEAM_ROOM = os.environ.get("TEAM_ROOM", "team")
LEADER_USER = os.environ.get("LEADER_USER", "leader")
IP = socket.gethostbyname(socket.gethostname())
dialogs = {}          # call-id -> dados do dialogo (um por participante)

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

def uri_user(h):
    m = re.search(r"sip:([^@;>\s]+)@", h or "")
    return m.group(1) if m else ""

def hostport(uri, default=5060):
    m = re.search(r"sip:(?:[^@>;]+@)?([^:;>\s]+)(?::(\d+))?", uri)
    return (m.group(1), int(m.group(2) or default)) if m else None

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

def send_bye(sock, cid, d):
    """BYE iniciado pelo Focus dentro do dialogo do participante (passa pelo Kamailio via Route)."""
    d["cseq"] += 1
    contact = re.search(r"<([^>]+)>", d["contact"])
    ruri = contact.group(1) if contact else d["contact"]
    msg = ["BYE %s SIP/2.0" % ruri,
           "Via: SIP/2.0/UDP %s:%d;branch=z9hG4bK%s" % (IP, PORT, uuid.uuid4().hex[:12]),
           "Max-Forwards: 70"]
    for r in d["routes"]:
        msg.append("Route: " + r)
    msg += ["From: " + d["local"], "To: " + d["remote"], "Call-ID: " + cid,
            "CSeq: %d BYE" % d["cseq"], "Content-Length: 0"]
    dest = hostport(d["routes"][0] if d["routes"] else ruri)
    sock.sendto(("\r\n".join(msg) + "\r\n\r\n").encode(), dest)
    log("BYE -> %s (sala fechada pelo chefe) call-id=%s via %s:%d" % (uri_user(d["remote"]), cid, dest[0], dest[1]))

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("0.0.0.0", PORT))
log("a escuta em %s:%d" % (IP, PORT))
while True:
    data, addr = sock.recvfrom(65535)
    try:
        start, h, _ = parse(data.decode(errors="replace"))
        if start.startswith("SIP/2.0"):
            log("resposta a pedido do Focus: %s (call-id=%s)" % (start, h.get("call-id", ["?"])[0]))
            continue
        method = start.split()[0]
        cid = h["call-id"][0]
        if method == "INVITE":
            if cid not in dialogs:                                       # retransmissao -> mesmo dialogo
                tag = uuid.uuid4().hex[:8]
                to = h["to"][0]
                dialogs[cid] = {
                    "tag": tag, "room": uri_user(to), "user": uri_user(h["from"][0]),
                    "contact": h.get("contact", [""])[0],
                    "routes": [r for v in h.get("record-route", []) for r in re.findall(r"<[^>]+>", v)],
                    "local": "%s;tag=%s" % (to, tag) if "tag=" not in to else to,   # To do INVITE + a nossa tag
                    "remote": h["from"][0], "cseq": 0}
            d = dialogs[cid]
            log("INVITE  %s -> sala '%s'  call-id=%s  participantes=%d" % (d["user"], d["room"], cid, len(dialogs)))
            sock.sendto(reply(200, "OK", h, d["tag"],
                              "Contact: <sip:focus@%s:%d>\r\nContent-Type: application/sdp" % (IP, PORT), sdp()), addr)
        elif method == "ACK":
            log("ACK     call-id=%s" % cid)
        elif method == "BYE":
            d = dialogs.pop(cid, None)
            if d is None:
                sock.sendto(reply(481, "Call/Transaction Does Not Exist", h, uuid.uuid4().hex[:8]), addr)
                continue
            log("BYE     %s sai da sala '%s'  call-id=%s  participantes=%d" % (d["user"], d["room"], cid, len(dialogs)))
            sock.sendto(reply(200, "OK", h, d["tag"]), addr)
            # O chefe sai da sala da equipa -> a sala fecha e os restantes participantes saem
            if d["room"] == TEAM_ROOM and d["user"] == LEADER_USER:
                restantes = [(c, x) for c, x in dialogs.items() if x["room"] == TEAM_ROOM]
                log("chefe saiu: a fechar a sala '%s' (%d participante(s))" % (TEAM_ROOM, len(restantes)))
                for c, x in restantes:
                    send_bye(sock, c, x)
                    dialogs.pop(c, None)
                log("participantes=%d" % len(dialogs))
        else:
            sock.sendto(reply(501, "Not Implemented", h, uuid.uuid4().hex[:8]), addr)
    except Exception as e:
        log("erro a tratar mensagem de %s: %s" % (addr, e))