#!/usr/bin/env python3
# (linha 1: shebang, indica que o ficheiro se executa com o Python 3)
# Docstring do modulo: explica para que serve o cliente e como o utilizar
"""Cliente gNMI dos KPIs, ao estilo do lab8 (stub gRPC directo).
Uso:  python kpi_client.py caps
      python kpi_client.py get /kpis/volatile/active-conferences      (aceita tambem /kpis ou /kpis/persistent)
      python kpi_client.py sub /kpis/volatile/failed-attempts [onchange|sample] [segundos]"""
import sys, time                                             # sys: argumentos da linha de comandos; time: calcular quando parar a subscricao
import grpc                                                  # Biblioteca gRPC (transporte do gNMI)
from gnmi import gnmi_pb2 as pb                              # Mensagens gNMI geradas pelo protoc (Path, GetRequest, Subscription...)
from gnmi import gnmi_pb2_grpc as rpc                        # Stub do servico gNMI gerado pelo protoc (usado para chamar o servidor)

SERVER = "gnmi_target:57400"                                 # Endereco do servidor: nome do contentor na rede Docker + porta gNMI

def to_path(text):                                           # Converte um caminho em texto (/kpis/volatile/...) num objeto Path do gNMI
    # NB: o string_to_path do lab8 gera um elemento vazio com o '/' inicial; aqui ignoram-se os vazios   # Explica porque se filtram os vazios
    return pb.Path(elem=[pb.PathElem(name=e) for e in text.split("/") if e])   # Divide por '/', ignora segmentos vazios e cria um PathElem por segmento

def show(update):                                            # Escreve no ecra um Update (caminho = valor)
    path = "/" + "/".join(e.name for e in update.path.elem)  # Reconstroi o caminho em texto a partir dos elementos
    field = update.val.WhichOneof("value")                   # Descobre qual o campo do TypedValue preenchido (neste servidor, uint_val)
    print("%s = %s" % (path, getattr(update.val, field)))    # Imprime "caminho = valor", lendo o campo detetado

def main():                                                  # Funcao principal: interpreta o comando e fala com o servidor
    cmd = sys.argv[1] if len(sys.argv) > 1 else "get"        # 1.o argumento (caps/get/sub); se faltar, assume "get"
    with grpc.insecure_channel(SERVER) as channel:           # Abre um canal gRPC sem TLS para o servidor (fecha-o no fim do bloco)
        stub = rpc.gNMIStub(channel)                         # Cria o stub, o objeto com que se invocam as operacoes gNMI
        try:                                                 # Apanha os erros gRPC (servidor em baixo, NOT_FOUND...) no except final
            if cmd == "caps":                                # Comando "caps": pergunta as capacidades do servidor
                caps = stub.Capabilities(pb.CapabilityRequest())   # Envia o pedido Capabilities (vazio) e recebe a resposta
                print("gNMI version:", caps.gNMI_version)    # Mostra a versao do gNMI suportada
                print("modelos:", [m.name for m in caps.supported_models])   # Mostra os nomes dos modelos YANG suportados
            elif cmd == "get":                               # Comando "get": le o valor atual de um caminho
                path = sys.argv[2] if len(sys.argv) > 2 else "/kpis"   # 2.o argumento e o caminho; por omissao /kpis (todos os KPIs)
                res = stub.Get(pb.GetRequest(path=[to_path(path)], type=pb.GetRequest.ALL, encoding=pb.PROTO))   # Pede o valor (tipo ALL, codificacao PROTO)
                for n in res.notification:                   # A resposta traz uma ou mais Notifications
                    for u in n.update:                       # Cada Notification traz varios Updates (um por folha)
                        show(u)                              # Mostra cada folha e o respetivo valor
            elif cmd == "sub":                               # Comando "sub": subscreve atualizacoes de um caminho
                path = sys.argv[2]                           # 2.o argumento: caminho a subscrever (obrigatorio neste comando)
                mode = pb.SubscriptionMode.SAMPLE if (len(sys.argv) > 3 and sys.argv[3] == "sample") else pb.SubscriptionMode.ON_CHANGE   # "sample" = periodico; qualquer outro = so quando muda
                seconds = int(sys.argv[4]) if len(sys.argv) > 4 else 60   # 4.o argumento: duracao da subscricao em segundos (60 por omissao)
                sub = pb.Subscription(path=to_path(path), mode=mode, sample_interval=2_000_000_000)   # Uma subscricao; intervalo de 2 s (em nanosegundos), so usado no SAMPLE
                req = pb.SubscribeRequest(subscribe=pb.SubscriptionList(   # Pedido de Subscribe com uma lista de subscricoes
                    subscription=[sub], mode=pb.SubscriptionList.STREAM, encoding=pb.JSON_IETF))   # Modo STREAM = fica aberto a receber atualizacoes; codificacao JSON_IETF
                end = time.time() + seconds                  # Instante em que o cliente deixa de esperar atualizacoes
                for r in stub.Subscribe(iter([req])):        # Envia o pedido e percorre as respostas que o servidor for emitindo
                    if r.sync_response:                      # Resposta especial: o servidor ja enviou todo o estado inicial
                        print("-- sincronizado (estado inicial recebido) --"); continue   # Avisa e passa a proxima resposta
                    for u in r.update.update:                # Cada resposta normal traz os Updates com os valores
                        show(u)                              # Mostra o caminho e o valor recebidos
                    if time.time() > end:                    # Ja passou a duracao pedida?
                        break                                # Sai do ciclo e termina a subscricao
        except grpc.RpcError as e:                           # Erro devolvido pelo servidor ou falha de ligacao
            print("erro gRPC:", e.code().name, "-", e.details())   # Mostra o codigo (ex.: NOT_FOUND) e a descricao do erro

if __name__ == "__main__":                                   # So executa o que segue se o ficheiro for corrido diretamente
    main()                                                   # Chama a funcao principal