#!/usr/bin/env python3
"""gNMI target dos KPIs do ConferenceControl 2.0 (modelo YANG: conference-control), ao estilo do lab8.
  /kpis/persistent/<kpi>  -> tabela 'kpi'          (SQLite /data/kpi.db, sobrevive a reinicios)
  /kpis/volatile/<kpi>    -> tabela 'kpi_volatile' (espelho da htable do Kamailio, a zero a cada arranque)
Suporta Capabilities, Get (folhas ou contentores) e Subscribe (STREAM: SAMPLE periodico, ON_CHANGE, ONCE)."""
import os, sqlite3, time
from concurrent import futures
import grpc
from gnmi import gnmi_pb2 as pb
from gnmi import gnmi_pb2_grpc as rpc

KPI_DB = os.environ.get("KPI_DB", "/data/kpi.db")
PORT   = int(os.environ.get("GNMI_PORT", "57400"))
PERSIST  = ["total-conferences", "failed-attempts", "forbidden-attempts", "rejected-by-leader"]
VOLATILE = PERSIST + ["active-conferences"]
LEAVES = [("kpis", "persistent", k) for k in PERSIST] + [("kpis", "volatile", k) for k in VOLATILE]

def read_leaf(leaf):
    table = "kpi" if leaf[1] == "persistent" else "kpi_volatile"
    try:
        c = sqlite3.connect("file:%s?mode=ro" % KPI_DB, uri=True, timeout=3)
        r = c.execute("SELECT value FROM %s WHERE name=?" % table, (leaf[2].replace("-", "_"),)).fetchone()
        c.close()
    except sqlite3.Error:
        return 0                          # a BD ainda nao existe (o Kamailio ainda nao arrancou)
    return r[0] if r else 0

def to_tuple(prefix, path):
    return tuple(e.name for e in list(prefix.elem) + list(path.elem) if e.name)

def expand(key):
    """Folhas do modelo debaixo do caminho pedido (permite /kpis, /kpis/volatile ou uma folha)."""
    return [lf for lf in LEAVES if lf[:len(key)] == key]

def to_path(leaf):
    return pb.Path(elem=[pb.PathElem(name=n) for n in leaf])

def notif(leaf_values):
    return pb.Notification(timestamp=time.time_ns(),
        update=[pb.Update(path=to_path(lf), val=pb.TypedValue(uint_val=v)) for lf, v in leaf_values])

class GnmiService(rpc.gNMIServicer):
    def Capabilities(self, request, context):
        print("Capabilities request", flush=True)
        return pb.CapabilityResponse(
            supported_models=[pb.ModelData(name="conference-control", organization="ACME", version="1.0")],
            supported_encodings=[pb.JSON_IETF, pb.PROTO], gNMI_version="0.10.0")

    def Get(self, request, context):
        updates = []
        for path in request.path:
            leaves = expand(to_tuple(request.prefix, path))
            if not leaves:
                context.abort(grpc.StatusCode.NOT_FOUND, "caminho inexistente")
            updates += [(lf, read_leaf(lf)) for lf in leaves]
        print("Get: %d folha(s)" % len(updates), flush=True)
        return pb.GetResponse(notification=[notif(updates)])

    def Subscribe(self, request_iterator, context):
        sl = next(request_iterator).subscribe
        plan = {}                                            # folha -> (modo, intervalo em segundos)
        for s in sl.subscription:
            interval = max((s.sample_interval / 1e9) if s.sample_interval else 2.0, 1.0)
            for lf in expand(to_tuple(sl.prefix, s.path)):
                plan[lf] = (s.mode, interval)
        if not plan:
            context.abort(grpc.StatusCode.NOT_FOUND, "caminho inexistente")
        print("Subscribe: %d folha(s), modo da lista=%d" % (len(plan), sl.mode), flush=True)
        last, nxt = {}, {}
        for lf in sorted(plan):                              # estado inicial
            last[lf] = read_leaf(lf)
            nxt[lf] = time.time() + plan[lf][1]
            yield pb.SubscribeResponse(update=notif([(lf, last[lf])]))
        yield pb.SubscribeResponse(sync_response=True)       # fim do estado inicial
        if sl.mode != pb.SubscriptionList.STREAM:            # ONCE / POLL: termina aqui
            return
        while context.is_active():
            time.sleep(0.5)
            now = time.time()
            for lf, (mode, interval) in plan.items():
                v = read_leaf(lf)
                if mode == pb.SubscriptionMode.SAMPLE:       # SAMPLE: envia sempre, em cada intervalo
                    if now >= nxt[lf]:
                        nxt[lf] = now + interval
                        last[lf] = v
                        yield pb.SubscribeResponse(update=notif([(lf, v)]))
                elif v != last[lf]:                          # ON_CHANGE / TARGET_DEFINED: so quando muda
                    last[lf] = v
                    yield pb.SubscribeResponse(update=notif([(lf, v)]))

if __name__ == "__main__":
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    rpc.add_gNMIServicer_to_server(GnmiService(), server)
    server.add_insecure_port("0.0.0.0:%d" % PORT)             # so para o laboratorio: sem TLS nem autenticacao
    server.start()
    print("gNMI target a escuta em 0.0.0.0:%d (BD: %s)" % (PORT, KPI_DB), flush=True)
    server.wait_for_termination()