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
            
            # A special destination with the objective of failing...
            if (KSR.pv.get("$tu") == "sip:nobody@sipnet.a"):       # To-URI for failing
                KSR.pv.sets("$ru", "sip:nobody@sipnet.alice:9999") # R-URI replacement to a new destination
#                KSR.forward()      # Forwarding to the new R-URI
                KSR.tm.t_on_failure("ksr_failure_route_INVITE")  # Definition of on_failure for INVITE
                KSR.tm.t_relay()   # Forwarding using transaction mode to the new R-URI
                return 1                

            if (KSR.pv.get("$td") != local_domain): # Check if To domain is the local domain
#                KSR.forward()      # Forwarding to a different network using statless mode
                KSR.rr.record_route()  # Add Record-Route header
                KSR.tm.t_relay()   # Forwarding using transaction mode
                return 1

            if (KSR.pv.get("$td") == local_domain):  # Check if To domain is local
                if (KSR.registrar.lookup("location") == 1):   # Check if registered
                    KSR.info("  lookup changed R-URI to : " + KSR.pv.get("$ru") +"\n")
#                    KSR.forward()       # Forwarding to UA contact using statless mode
                    KSR.rr.record_route()  # Add Record-Route header
                    KSR.tm.t_relay()   # Forwarding using transaction mode
                    return 1
                else:
                    KSR.sl.send_reply(404, "Not found")
                    return 1
                
        if (msg.Method == "ACK"):
            KSR.info("ACK R-URI: " + KSR.pv.get("$ru") + "\n")
            KSR.rr.loose_route()  # In case there are Record-Route headers
            KSR.registrar.lookup("location")
            KSR.tm.t_relay()
            return 1

        if (msg.Method == "BYE"):
            KSR.info("BYE R-URI: " + KSR.pv.get("$ru") + "\n")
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
        return 1
