import sys
import os
import re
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

            # Seguranca: so utilizadores acme.operador, e so para acme.operador
            if (KSR.pv.get("$fd") != local_domain or KSR.pv.get("$td") != local_domain):
                KSR.info("  DoD2: INVITE recusado (dominio) -> 403\n")
                KSR.sl.send_reply(403, "Forbidden")
                return 1

            # ---- DoD3: sala comum sip:common@acme.operador ---------------
            # Chegou aqui: From e To sao de acme.operador (os restantes ja receberam 403).
            # Qualquer utilizador do dominio entra; o INVITE segue para o servidor de conferencias.
            if (is_common_room()):
                KSR.info("  DoD3: sala comum -> " + focus_uri() + "\n")
                KSR.pv.sets("$ru", focus_uri())                          # R-URI passa a ser o servidor de conferencias
                # Focus do proprio dominio (ex.: terminal Twinkle registado): o R-URI passa a ser o seu Contact
                if (KSR.pv.get("$rd") == local_domain and KSR.registrar.lookup("location") != 1):
                    KSR.info("  DoD3: focus nao registado -> 503\n")
                    KSR.tm.t_newtran()                                   # resposta stateful: o ACK do 503 e absorvido
                    KSR.tm.t_reply(503, "Service Unavailable")
                    return 1
                KSR.rr.record_route()                                    # BYE/ACK desta sessao passam no Kamailio
                KSR.tm.t_on_failure("ksr_failure_route_INVITE")          # focus indisponivel -> failure route
                KSR.tm.t_relay()                                         # erro/timeout: o tm devolve a resposta ao UA
                return 1
            # ---------------------------------------------------------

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
            KSR.tm.t_relay()
            return 1

        if (msg.Method == "CANCEL"):
            KSR.info("CANCEL R-URI: " + KSR.pv.get("$ru") + "\n")
            KSR.rr.loose_route()    # In case there are Record-Route headers
            KSR.registrar.lookup("location")
            KSR.tm.t_relay()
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
        # DoD3: o tm reencaminha para o UA a resposta de erro (ex.: 408 se o focus nao responde).
        # DoD5 (KPI Failed Conferences): contar aqui as tentativas falhadas.
        KSR.info("      failure status: " + str(KSR.pv.get("$T_reply_code")) + "\n")
        return 1