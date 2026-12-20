#!/usr/bin/env python3
"""Cliente gNMI dos KPIs, ao estilo do lab8 (stub gRPC directo).
Uso:  python kpi_client.py caps
      python kpi_client.py get /kpis/volatile/active-conferences      (aceita tambem /kpis ou /kpis/persistent)
      python kpi_client.py sub /kpis/volatile/failed-attempts [onchange|sample] [segundos]"""
import sys, time
import grpc
from gnmi import gnmi_pb2 as pb
from gnmi import gnmi_pb2_grpc as rpc

SERVER = "gnmi_target:57400"

def to_path(text):
    # NB: o string_to_path do lab8 gera um elemento vazio com o '/' inicial; aqui ignoram-se os vazios
    return pb.Path(elem=[pb.PathElem(name=e) for e in text.split("/") if e])

def show(update):
    path = "/" + "/".join(e.name for e in update.path.elem)
    field = update.val.WhichOneof("value")
    print("%s = %s" % (path, getattr(update.val, field)))

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "get"
    with grpc.insecure_channel(SERVER) as channel:
        stub = rpc.gNMIStub(channel)
        try:
            if cmd == "caps":
                caps = stub.Capabilities(pb.CapabilityRequest())
                print("gNMI version:", caps.gNMI_version)
                print("modelos:", [m.name for m in caps.supported_models])
            elif cmd == "get":
                path = sys.argv[2] if len(sys.argv) > 2 else "/kpis"
                res = stub.Get(pb.GetRequest(path=[to_path(path)], type=pb.GetRequest.ALL, encoding=pb.PROTO))
                for n in res.notification:
                    for u in n.update:
                        show(u)
            elif cmd == "sub":
                path = sys.argv[2]
                mode = pb.SubscriptionMode.SAMPLE if (len(sys.argv) > 3 and sys.argv[3] == "sample") else pb.SubscriptionMode.ON_CHANGE
                seconds = int(sys.argv[4]) if len(sys.argv) > 4 else 60
                sub = pb.Subscription(path=to_path(path), mode=mode, sample_interval=2_000_000_000)
                req = pb.SubscribeRequest(subscribe=pb.SubscriptionList(
                    subscription=[sub], mode=pb.SubscriptionList.STREAM, encoding=pb.JSON_IETF))
                end = time.time() + seconds
                for r in stub.Subscribe(iter([req])):
                    if r.sync_response:
                        print("-- sincronizado (estado inicial recebido) --"); continue
                    for u in r.update.update:
                        show(u)
                    if time.time() > end:
                        break
        except grpc.RpcError as e:
            print("erro gRPC:", e.code().name, "-", e.details())

if __name__ == "__main__":
    main()