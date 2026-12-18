import sys
import os
import re
import sqlite3
import KSR as KSR

# ---- DoD1: funcoes auxiliares ------------------------------------------
def reg_expires():
    """expires do REGISTER (parametro do Contact ou header Expires); None se nao indicado."""
    m = re.search(r"expires=(\d+)", KSR.hdr.get("Contact") or "", re.I)
    if m:
        return int(m.group(1))
    ex = (KSR.hdr.get("Expires") or "").strip()
    return int(ex) if ex.isdigit() else None

def is_registered():
    """True se o AoR do To tem contactos em 'location' (altera o R-URI, o que nao afeta o save)."""
    KSR.pv.sets("$ru", KSR.pv.get("$tu"))
    return KSR.registrar.lookup("location") == 1

def caller_is_registered():
    """Verifica o registo do utilizador que iniciou a chamada (From), sem alterar o destino."""
    original_ruri = KSR.pv.get("$ru")
    KSR.pv.sets("$ru", KSR.pv.get("$fu"))
    registered = (KSR.registrar.lookup("location") == 1)
    KSR.pv.sets("$ru", original_ruri)
    return registered

# ---- DoD3: sala comum --------------------------------------------------
COMMON_ROOM = "common"                      # AoR da sala: sip:common@acme.operador

def focus_uri():
    """URI do servidor de conferencias (focus); configuravel por variavel de ambiente."""
    return os.getenv("FOCUS_URI") or "sip:focus@focus:5070"

def is_common_room():
    """True se o R-URI e a sala comum (sip:common@<dominio local>)."""
    return (KSR.pv.get("$rU") == COMMON_ROOM and
            KSR.pv.get("$rd") == (os.getenv("SIP_DOMAIN") or ""))
# ------------------------------------------------------------------------

# ---- DoD4: sala da equipa ----------------------------------------------
TEAM_ROOM   = "team"                        # AoR da sala: sip:team@acme.operador
LEADER_USER = "leader"                      # chefe de equipa: sip:leader@acme.operador

def is_team_room():
    return (KSR.pv.get("$rU") == TEAM_ROOM and
            KSR.pv.get("$rd") == (os.getenv("SIP_DOMAIN") or ""))

# Estado partilhado entre processos (htable, por pseudo-variaveis)
def ht_gets(tbl, key):
    v = KSR.pv.get("$sht(%s=>%s)" % (tbl, key))
    return "" if v is None else str(v)

def ht_sets(tbl, key, val):
    KSR.pv.sets("$sht(%s=>%s)" % (tbl, key), val)

def ht_geti(tbl, key):
    try:
        return int(KSR.pv.get("$sht(%s=>%s)" % (tbl, key)))
    except (TypeError, ValueError):
        return 0

def ht_seti(tbl, key, val):
    KSR.pv.seti("$sht(%s=>%s)" % (tbl, key), val)

def ht_del(tbl, key):
    KSR.pv.unset("$sht(%s=>%s)" % (tbl, key))

def req_key(callid):
    return re.sub(r"[^A-Za-z0-9_-]", "_", callid or "")

def q_push(key):                            # fila de pedidos pendentes (o chefe decide o mais antigo)
    q = ht_gets("sala", "queue")
    ht_sets("sala", "queue", (q + "|" + key) if q else key)

def q_pop():
    parts = [x for x in ht_gets("sala", "queue").split("|") if x]
    key = parts.pop(0) if parts else None
    ht_sets("sala", "queue", "|".join(parts))
    return key

def notify_leader(aor):
    """F9: MESSAGE do servico para o chefe com o AoR de quem quer entrar."""
    KSR.pv.sets("$ru", "sip:%s@%s" % (LEADER_USER, os.getenv("SIP_DOMAIN") or ""))
    if (KSR.registrar.lookup("location") != 1):                  # R-URI passa a ser o Contact do chefe
        KSR.info("  DoD4: chefe nao registado, MESSAGE nao enviada\n")
        return False
    KSR.pv.sets("$uac_req(method)", "MESSAGE")
    KSR.pv.sets("$uac_req(ruri)",   KSR.pv.get("$ru"))
    KSR.pv.sets("$uac_req(furi)",   "sip:%s@%s" % (TEAM_ROOM, os.getenv("SIP_DOMAIN") or ""))
    KSR.pv.sets("$uac_req(turi)",   "sip:%s@%s" % (LEADER_USER, os.getenv("SIP_DOMAIN") or ""))
    KSR.pv.sets("$uac_req(hdrs)",   "Content-Type: text/plain\r\n")
    KSR.pv.sets("$uac_req(body)",   "%s quer aceder a sala da equipa. Responde # para aceitar ou * para rejeitar." % aor)
    KSR.uac.uac_req_send()
    return True

# ---- DoD5: KPIs ---------------------------------------------------------
KPI_DB    = "/data/kpi.db"                  # KPIs persistentes (volume partilhado com o gNMI target)
KPI_NAMES = ("total_conferences", "failed_attempts", "forbidden_attempts", "rejected_by_leader")
ROOMS     = (COMMON_ROOM, TEAM_ROOM)

def ht_add(tbl, key, delta):
    v = max(0, ht_geti(tbl, key) + delta)   # nao e atomico entre processos (ok para o laboratorio)
    ht_seti(tbl, key, v)
    return v

def ht_exists(tbl, key):
    return KSR.pv.get("$sht(%s=>%s)" % (tbl, key)) not in (None, "")

def kpi_init():
    """Uma vez por arranque: volateis a zero (htable e tabela kpi_volatile); tabela persistente criada se nao existir."""
    for n in KPI_NAMES + ("active_conferences",):
        ht_seti("kpi", n, 0)
    try:
        c = sqlite3.connect(KPI_DB, timeout=5)
        c.execute("CREATE TABLE IF NOT EXISTS kpi (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS kpi_volatile (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        for n in KPI_NAMES:
            c.execute("INSERT OR IGNORE INTO kpi VALUES (?, 0)", (n,))               # persistente: mantem o valor
        for n in KPI_NAMES + ("active_conferences",):
            c.execute("INSERT OR REPLACE INTO kpi_volatile VALUES (?, 0)", (n,))      # volatil: zero a cada arranque
        c.commit(); c.close()
    except Exception as e:
        KSR.err("[KPI] erro a criar a BD: %s\n" % e)

def vol_sync(c, name):
    """Copia o valor volatil (htable) para a tabela lida pelo gNMI target (a htable continua a ser a fonte)."""
    c.execute("INSERT OR REPLACE INTO kpi_volatile VALUES (?, ?)", (name, ht_geti("kpi", name)))

def kpi_inc(name):
    ht_add("kpi", name, 1)                  # volatil (htable)
    try:
        c = sqlite3.connect(KPI_DB, timeout=5)
        c.execute("UPDATE kpi SET value = value + 1 WHERE name = ?", (name,))   # persistente (SQLite)
        vol_sync(c, name)                                                       # espelho do volatil para o gNMI
        c.commit(); c.close()
    except Exception as e:
        KSR.err("[KPI] erro a atualizar a BD: %s\n" % e)
    KSR.info("[KPI] %s +1 (volatil=%d)\n" % (name, ht_geti("kpi", name)))

def active_add(delta):
    ht_add("kpi", "active_conferences", delta)
    try:
        c = sqlite3.connect(KPI_DB, timeout=5)
        vol_sync(c, "active_conferences")
        c.commit(); c.close()
    except Exception as e:
        KSR.err("[KPI] erro a atualizar a BD: %s\n" % e)

<<<<<<< HEAD
# ---- DoD6: validacao por PIN (variante PIN) ----------------------------
PIN_SERVICE = "validar"                     # MESSAGE para sip:validar@acme.operador
PIN_CODE    = "0000"                        # PIN de todos os utilizadores (simplificacao do enunciado)

def access_mode():
    """'domain' (por omissao): so utilizadores acme.operador | 'pin': as salas exigem validacao por PIN."""
    return "pin" if (os.getenv("ACCESS_MODE") or "").strip().lower() == "pin" else "domain"

def is_pin_service():
    """True se o R-URI e sip:validar@<dominio local>."""
    return (KSR.pv.get("$rU") == PIN_SERVICE and
            KSR.pv.get("$rd") == (os.getenv("SIP_DOMAIN") or ""))

def pin_key(user, domain):
    return req_key("%s@%s" % (user, domain))                     # chave na htable 'validados'

def is_validated():
    """True se o utilizador do From esta na htable 'validados'."""
    return ht_gets("validados", pin_key(KSR.pv.get("$fU"), KSR.pv.get("$fd"))) != ""
# ------------------------------------------------------------------------

=======
>>>>>>> origin/main
# Mandatory function - module initiation
def mod_init():
    KSR.info("===== from Python mod init\n")
    return kamailio()

class kamailio:
    # Mandatory function - Kamailio class initiation
    def __init__(self):
        KSR.info('===== kamailio.__init__\n')

    # Mandatory function - Kamailio subprocesses
    def child_init(self, rank):
        KSR.info('===== kamailio.child_init(%d)\n' % rank)
        if rank == 1:                                                    # DoD5: so um processo inicializa os KPIs
            kpi_init()
        return 0

    # Function called for REQUEST messages received 
    def ksr_request_route(self, msg):
        # Get the local domain value 
        local_domain = os.getenv("SIP_DOMAIN") or ""        

        # Working as a Registrar server
        if  (msg.Method == "REGISTER"):
            KSR.info("REGISTER R-URI: " + KSR.pv.get("$ru") + "\n")      # Obtaining values via Pseudo-variables (pv)
            KSR.info("            To: " + KSR.pv.get("$tu") +
                           " Contact: " + KSR.hdr.get("Contact") +"\n")  # Obtaining values via message header fields

            # ---- DoD1 ----------------------------------------------------
            if (KSR.pv.get("$td") != local_domain):                      # dominio do To nao e acme.operador
                KSR.sl.send_reply(403, "Forbidden")
                return 1
            if (reg_expires() == 0 and not is_registered()):             # deregisto de quem nao esta registado
                KSR.sl.send_reply(404, "Not Found")
                return 1
            # ---------------------------------------------------------

<<<<<<< HEAD
            # ---- DoD6: o deregisto retira a validacao por PIN ------------
            if (reg_expires() == 0):
                ht_del("validados", pin_key(KSR.pv.get("$tU"), KSR.pv.get("$td")))
            # ---------------------------------------------------------

=======
>>>>>>> origin/main
            KSR.registrar.save('location', 0)                            # Calling Kamailio "registrar" module (200 OK)
            return 1

        # Working as a Redirect server
        if (msg.Method == "INVITE"):                      
            KSR.info("INVITE R-URI: " + KSR.pv.get("$ru") + "\n")
            KSR.info("        From: " + KSR.pv.get("$fu") +
                              " To: " + KSR.pv.get("$tu") +"\n")
            
            # ---- DoD2: chamada de voz entre utilizadores -----------------
            # Max-Forwards: decrementa e evita ciclos (modulo maxfwd)
            if (KSR.maxfwd.process_maxfwd(10) < 0):
                KSR.sl.send_reply(483, "Too Many Hops")
                return 1

            # re-INVITE (dentro de um dialogo: tem To-tag) -> segue o Route
            if (KSR.pv.get("$tt")):
                KSR.rr.loose_route()
                KSR.tm.t_relay()
                return 1

<<<<<<< HEAD
            # ---- DoD6: variante PIN -> o acesso as salas exige validacao por PIN
            #      (em vez de dominio/registo). Variante dominio: comportamento DoD2-DoD5.
            if (access_mode() == "pin" and (is_common_room() or is_team_room())):
                if (not is_validated()):
                    KSR.info("  DoD6: INVITE sala de " + KSR.pv.get("$fu") + " nao validado -> 403\n")
                    kpi_inc("forbidden_attempts")
                    KSR.sl.send_reply(403, "Forbidden")
                    return 1
                KSR.info("  DoD6: " + KSR.pv.get("$fu") + " validado por PIN\n")
            else:
                # Seguranca: so utilizadores acme.operador, e so para acme.operador
                if (KSR.pv.get("$fd") != local_domain or KSR.pv.get("$td") != local_domain):
                    KSR.info("  DoD2: INVITE recusado (dominio) -> 403\n")
                    if (KSR.pv.get("$rd") == local_domain and KSR.pv.get("$rU") in ROOMS):
                        kpi_inc("forbidden_attempts")
                    KSR.sl.send_reply(403, "Forbidden")
                    return 1

                # Seguranca: qualquer chamada nova exige que o utilizador de origem
                # (From) esteja registado, incluindo chamadas normais e acesso as salas.
                if (not caller_is_registered()):
                    KSR.info("  INVITE recusado: utilizador de origem nao registado -> 403\n")
                    if (KSR.pv.get("$rU") in ROOMS):
                        kpi_inc("forbidden_attempts")
                    KSR.sl.send_reply(403, "Forbidden")
                    return 1
=======
            # Seguranca: so utilizadores acme.operador, e so para acme.operador
            if (KSR.pv.get("$fd") != local_domain or KSR.pv.get("$td") != local_domain):
                KSR.info("  DoD2: INVITE recusado (dominio) -> 403\n")
                if (KSR.pv.get("$rd") == local_domain and KSR.pv.get("$rU") in ROOMS):
                    kpi_inc("forbidden_attempts")
                KSR.sl.send_reply(403, "Forbidden")
                return 1

            # Seguranca: qualquer chamada nova exige que o utilizador de origem
            # (From) esteja registado, incluindo chamadas normais e acesso as salas.
            if (not caller_is_registered()):
                KSR.info("  INVITE recusado: utilizador de origem nao registado -> 403\n")
                if (KSR.pv.get("$rU") in ROOMS):
                    kpi_inc("forbidden_attempts")
                KSR.sl.send_reply(403, "Forbidden")
                return 1
>>>>>>> origin/main

            # ---- DoD3: sala comum sip:common@acme.operador ---------------
            # Chegou aqui: From e To sao de acme.operador (os restantes ja receberam 403).
            # Qualquer utilizador do dominio entra; o INVITE segue para o servidor de conferencias.
                
            if (is_common_room()):
                KSR.info("  DoD3: sala comum -> " + focus_uri() + "\n")
                KSR.pv.sets("$ru", focus_uri())                          # R-URI passa a ser o servidor de conferencias
                KSR.rr.record_route()                                    # BYE/ACK desta sessao passam no Kamailio
                KSR.tm.t_on_reply("ksr_onreply_route_FOCUS")             # DoD5: conta as conferencias
                KSR.tm.t_on_failure("ksr_failure_route_INVITE")          # focus sem resposta -> failure route (408)
                if (KSR.tm.t_relay() < 0):                               # focus nao resolve / contentor parado
                    KSR.info("  DoD3: t_relay falhou -> 503\n")
                    kpi_inc("failed_attempts")                           # DoD5: cenario B
                    KSR.tm.t_reply(503, "Service Unavailable")
                return 1
            # ---------------------------------------------------------
                        
            # ---- DoD4: sala da equipa sip:team@acme.operador -------------
            # From e To sao de acme.operador (os restantes ja receberam 403).
            if (is_team_room()):
                return self.invite_team(local_domain)
            
            # Resposta depende do estado de registo do destinatario
            if (KSR.registrar.lookup("location") == 1):                  # registado: R-URI passa a ser o Contact
                KSR.info("  lookup changed R-URI to : " + KSR.pv.get("$ru") +"\n")
                KSR.rr.record_route()                                    # Kamailio fica no caminho de ACK/BYE
                KSR.tm.t_relay()                                         # Forwarding using transaction mode
                return 1

            KSR.info("  DoD2: destinatario nao registado -> 404\n")
            KSR.tm.t_newtran()                                           # resposta stateful: o ACK do 404 e absorvido
            KSR.tm.t_reply(404, "Not Found")
            return 1
            # ---------------------------------------------------------

        if (msg.Method == "ACK"):
            KSR.info("ACK R-URI: " + KSR.pv.get("$ru") + "\n")
            # ---- DoD2 ----------------------------------------------------
            if (KSR.rr.loose_route() > 0):        # ACK do 200 OK (dentro do dialogo, com Route)
                KSR.tm.t_relay()
                return 1
            if (KSR.tm.t_check_trans() > 0):      # ACK de uma resposta negativa (ex.: 404) -> absorvido pelo tm
                KSR.tm.t_relay()
            return 1                              # ACK sem transacao: descarta (evita ciclos)
            # ---------------------------------------------------------

        if (msg.Method == "BYE"):
            KSR.info("BYE R-URI: " + KSR.pv.get("$ru") + "\n")
            # DoD3: o BYE de quem sai da sala comum segue o Route (Record-Route do INVITE) ate ao focus
            KSR.rr.loose_route()    # In case there are Record-Route headers
            KSR.registrar.lookup("location")
            KSR.tm.t_on_reply("ksr_onreply_route_FOCUS")                 # DoD4: BYE do chefe fecha a sala
            KSR.tm.t_relay()
            return 1

        if (msg.Method == "CANCEL"):
            KSR.info("CANCEL R-URI: " + KSR.pv.get("$ru") + "\n")
            KSR.rr.loose_route()    # In case there are Record-Route headers
            KSR.registrar.lookup("location")
            KSR.tm.t_relay()
            return 1

        # ---- DoD4: o chefe responde # (aceita) ou * (rejeita) por MESSAGE ----
        if (msg.Method == "MESSAGE"):
            KSR.info("MESSAGE R-URI: " + KSR.pv.get("$ru") + " From: " + KSR.pv.get("$fu") + "\n")
<<<<<<< HEAD
            # ---- DoD6: PIN enviado por MESSAGE para sip:validar@acme.operador ----
            if (is_pin_service()):
                return self.pin_validate(local_domain)
=======
>>>>>>> origin/main
            if (KSR.pv.get("$fd") != local_domain):
                KSR.sl.send_reply(403, "Forbidden")
                return 1
            if (is_team_room() and KSR.pv.get("$fU") == LEADER_USER):
                return self.leader_decision()
            KSR.sl.send_reply(403, "Forbidden")                          # restantes MESSAGE nao sao servico
            return 1

        # If this part is reached then Method is not allowed
        KSR.sl.send_reply(403, "Forbiden method")
        return 1

    # Function called for REPLY messages received
    def ksr_reply_route(self, msg):
        KSR.info("===== response - from kamailio python script\n")
        KSR.info("      Status is:"+ str(KSR.pv.get("$rs")) + "\n")
        return 1

    # Function called for messages sent/transit
    def ksr_onsend_route(self, msg):
        KSR.info("===== onsend route - from kamailio python script\n")
        KSR.info("      %s\n" %(msg.Type))
        return 1

    # Special function for INVITE methods (on failure)
    def ksr_failure_route_INVITE(self, msg):
        KSR.info("===== INVITE failure route - from kamailio python script\n")
        KSR.info("      failure status: " + str(KSR.pv.get("$T_reply_code")) + "\n")
        # ---- DoD5: Focus sem resposta (408) ou com erro 5xx -> failed-attempts +1 e 503 ao utilizador ----
        try:
            code = int(KSR.pv.get("$T_reply_code") or 0)
        except (TypeError, ValueError):
            code = 0
        if (KSR.pv.get("$tU") in ROOMS and (code == 408 or code >= 500)):
            kpi_inc("failed_attempts")
            try:
                KSR.hdr.append_to_reply("Retry-After: 30\r\n")
            except Exception:
                pass
            KSR.tm.t_reply(503, "Service Unavailable")
        return 1

        # ---- DoD4 -----------------------------------------------------------------
    def relay_team_to_focus(self):
        KSR.pv.sets("$ru", focus_uri())
        KSR.rr.record_route()
        KSR.tm.t_on_reply("ksr_onreply_route_FOCUS")                     # 200 do chefe abre a sala
        KSR.tm.t_on_failure("ksr_failure_route_INVITE")
        if (KSR.tm.t_relay() < 0):
            KSR.info("  DoD4: t_relay falhou -> 503\n")
            kpi_inc("failed_attempts")
            KSR.tm.t_reply(503, "Service Unavailable")
        return 1

    def invite_team(self, local_domain):
        # F1: o chefe "abre" a sala -> INVITE para o Focus
<<<<<<< HEAD
        if (KSR.pv.get("$fU") == LEADER_USER and KSR.pv.get("$fd") == local_domain):
=======
        if (KSR.pv.get("$fU") == LEADER_USER):
>>>>>>> origin/main
            KSR.info("  DoD4: chefe -> Focus\n")
            return self.relay_team_to_focus()

        # Sala ainda fechada -> servico temporariamente indisponivel
        if (ht_geti("sala", "team_open") == 0):
            KSR.info("  DoD4: sala fechada -> 480\n")
            if (KSR.tm.t_newtran() < 0):
                return 1
            KSR.tm.t_reply(480, "Temporarily Unavailable")
            return 1

        # Sala aberta -> pedido pendente da aprovacao do chefe
        aor = KSR.pv.get("$fu")
        key = req_key(KSR.pv.get("$ci"))
        if (KSR.tm.t_newtran() < 0):                                     # retransmissao do INVITE
            return 1
        KSR.tm.t_reply(180, "Ringing")                                   # F8: pedido pendente
        KSR.tmx.t_suspend()                                              # o INVITE fica em espera
        idx = KSR.pv.get("$T(id_index)")
        lab = KSR.pv.get("$T(id_label)")
        KSR.info("  DoD4: pedido pendente de %s (suspenso idx=%s label=%s)\n" % (aor, idx, lab))
        ht_sets("pend", key, "%s:%s:%s" % (idx, lab, aor))
        q_push(key)
        notify_leader(aor)                                               # F9
        return 1

    def leader_decision(self):
        body = (KSR.pv.get("$rb") or "").strip()                         # F11
        if (body not in ("#", "*")):
            KSR.info("  DoD4: resposta do chefe invalida: '%s'\n" % body)
            KSR.sl.send_reply(400, "Bad Request")
            return 1
        KSR.sl.send_reply(200, "OK")                                     # F12
        key = q_pop()                                                    # o chefe decide o pedido mais antigo
        if (key is None):
            KSR.info("  DoD4: nao ha pedidos pendentes\n")
            return 1
        val = ht_gets("pend", key)
        ht_del("pend", key)
        try:
            idx, lab, aor = val.split(":", 2)
            idx, lab = int(idx), int(lab)
        except ValueError:
            KSR.info("  DoD4: pedido pendente expirou (%s)\n" % key)
            return 1
        route = "ksr_route_TEAM_CONTINUE" if body == "#" else "ksr_route_TEAM_REJECT"
        KSR.info("  DoD4: chefe respondeu '%s' a %s -> %s\n" % (body, aor, route))
        KSR.tmx.t_continue(idx, lab, route)
        return 1

    # Correm sobre o INVITE original da utilizadora (retomado pelo t_continue)
    def ksr_route_TEAM_CONTINUE(self, msg):                              # F13: chefe aceitou (#)
        return self.relay_team_to_focus()

    def ksr_route_TEAM_REJECT(self, msg):                                # F13': chefe rejeitou (*)
        kpi_inc("rejected_by_leader")                                    # DoD5
        KSR.tm.t_reply(603, "Decline")
        return 1

        # Respostas 200 do Focus (INVITE e BYE das salas):
    #   DoD4: o 200 ao INVITE do chefe abre a sala; o 200 ao BYE do chefe fecha-a
    #   DoD5: conta conferencias (1.o participante) e conferencias ativas (ultimo a sair)
    def ksr_onreply_route_FOCUS(self, msg):
        try:
            rs = int(KSR.pv.get("$rs") or 0)
        except (TypeError, ValueError):
            rs = 0
        if (rs != 200):
            return 1
        to_u, from_u = KSR.pv.get("$tU"), KSR.pv.get("$fU")
        room = to_u if to_u in ROOMS else (from_u if from_u in ROOMS else None)   # BYE iniciado pelo Focus tem From/To trocados
        if (room is None):
            return 1
        rm  = KSR.pv.get("$rm")
        key = req_key(KSR.pv.get("$ci"))                                 # um dialogo por participante
        if (rm == "INVITE"):
<<<<<<< HEAD
            if (room == TEAM_ROOM and from_u == LEADER_USER and KSR.pv.get("$fd") == (os.getenv("SIP_DOMAIN") or "")):
=======
            if (room == TEAM_ROOM and from_u == LEADER_USER):
>>>>>>> origin/main
                ht_seti("sala", "team_open", 1)
                KSR.info("  DoD4: sala da equipa ABERTA\n")
            if (not ht_exists("dlg", key)):                              # ignora retransmissoes do 200
                ht_seti("dlg", key, 1)
                if (ht_add("sala", "part_" + room, 1) == 1):             # 1.o participante da sala
                    kpi_inc("total_conferences")
                    active_add(1)
        elif (rm == "BYE"):
<<<<<<< HEAD
            if (room == TEAM_ROOM and to_u == TEAM_ROOM and from_u == LEADER_USER and KSR.pv.get("$fd") == (os.getenv("SIP_DOMAIN") or "")):
=======
            if (room == TEAM_ROOM and to_u == TEAM_ROOM and from_u == LEADER_USER):
>>>>>>> origin/main
                ht_seti("sala", "team_open", 0)
                ht_sets("sala", "queue", "")
                KSR.info("  DoD4: sala da equipa FECHADA\n")
            if (ht_exists("dlg", key)):
                ht_del("dlg", key)
                if (ht_add("sala", "part_" + room, -1) == 0):            # saiu o ultimo participante
                    active_add(-1)
<<<<<<< HEAD
        return 1

    # ---- DoD6: validacao por PIN ------------------------------------------------
    def pin_validate(self, local_domain):
        user, dom = KSR.pv.get("$fU"), KSR.pv.get("$fd")
        if (access_mode() != "pin" and dom != local_domain):             # variante dominio: externos nao usam o servico
            KSR.info("  DoD6: MESSAGE de dominio externo (variante dominio) -> 403\n")
            KSR.sl.send_reply(403, "Forbidden")
            return 1
        pin = (KSR.pv.get("$rb") or "").strip()                          # F1/F3: o corpo da MESSAGE e o PIN
        if (pin == PIN_CODE):
            ht_sets("validados", pin_key(user, dom), "1")                # valida (ou renova: expira em 1h)
            KSR.info("  DoD6: PIN correto, %s@%s validado\n" % (user, dom))
            KSR.sl.send_reply(200, "OK")                                 # F2
        else:
            KSR.info("  DoD6: PIN errado de %s@%s -> 403\n" % (user, dom))
            KSR.sl.send_reply(403, "Forbidden")                          # F4
=======
>>>>>>> origin/main
        return 1