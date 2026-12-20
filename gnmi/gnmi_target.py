#!/usr/bin/env python3
# (linha 1: shebang, indica que o ficheiro se executa com o Python 3)
# Docstring do modulo: descreve o servidor e o mapeamento entre caminhos gNMI e tabelas da base de dados
"""gNMI target dos KPIs do ConferenceControl 2.0 (modelo YANG: conference-control), ao estilo do lab8.
  /kpis/persistent/<kpi>  -> tabela 'kpi'          (SQLite /data/kpi.db, sobrevive a reinicios)
  /kpis/volatile/<kpi>    -> tabela 'kpi_volatile' (espelho da htable do Kamailio, a zero a cada arranque)
Suporta Capabilities, Get (folhas ou contentores) e Subscribe (STREAM: SAMPLE periodico, ON_CHANGE, ONCE)."""
import os, sqlite3, time                                     # os: variaveis de ambiente; sqlite3: ler a BD; time: relogio e pausas
from concurrent import futures                               # Pool de threads usada pelo servidor gRPC para atender pedidos em paralelo
import grpc                                                  # Biblioteca gRPC (transporte do gNMI)
from gnmi import gnmi_pb2 as pb                              # Mensagens gNMI (Path, Update, Notification...) geradas pelo protoc a partir do .proto
from gnmi import gnmi_pb2_grpc as rpc                        # Classes do servico gNMI (gNMIServicer, add_..._to_server) geradas pelo protoc

KPI_DB = os.environ.get("KPI_DB", "/data/kpi.db")            # Caminho da BD SQLite (volume partilhado com o Kamailio); por omissao /data/kpi.db
PORT   = int(os.environ.get("GNMI_PORT", "57400"))           # Porta TCP onde o servidor escuta; por omissao 57400 (a porta habitual do gNMI)
PERSIST  = ["total-conferences", "failed-attempts", "forbidden-attempts", "rejected-by-leader"]   # Nomes (como no YANG) dos KPIs persistentes
VOLATILE = PERSIST + ["active-conferences"]                  # Os volateis sao os mesmos mais o active-conferences (so existe em memoria)
LEAVES = [("kpis", "persistent", k) for k in PERSIST] + [("kpis", "volatile", k) for k in VOLATILE]   # Todas as folhas do modelo, cada uma como tuplo (kpis, tipo, nome)

def read_leaf(leaf):                                         # Le o valor atual de uma folha (tuplo kpis/tipo/nome) na base de dados
    table = "kpi" if leaf[1] == "persistent" else "kpi_volatile"   # Persistentes na tabela 'kpi'; voláteis na tabela espelho 'kpi_volatile'
    try:                                                     # A BD pode nao existir ou estar bloqueada: trata-se o erro abaixo
        c = sqlite3.connect("file:%s?mode=ro" % KPI_DB, uri=True, timeout=3)   # Abre a BD so para leitura (mode=ro); espera ate 3 s se estiver bloqueada
        r = c.execute("SELECT value FROM %s WHERE name=?" % table, (leaf[2].replace("-", "_"),)).fetchone()   # Procura o KPI; o nome YANG usa '-' e a BD usa '_'
        c.close()                                            # Fecha a ligacao a BD
    except sqlite3.Error:                                    # Qualquer erro do SQLite (ficheiro inexistente, tabela em falta, bloqueio...)
        return 0                          # a BD ainda nao existe (o Kamailio ainda nao arrancou)   # Devolve 0 em vez de falhar o pedido gNMI
    return r[0] if r else 0                                  # Se a linha existe devolve o valor; se nao existe devolve 0

def to_tuple(prefix, path):                                  # Converte um prefixo + caminho gNMI num tuplo de nomes
    return tuple(e.name for e in list(prefix.elem) + list(path.elem) if e.name)   # Junta os elementos do prefixo e do caminho e ignora nomes vazios

def expand(key):                                             # Devolve as folhas do modelo que estao debaixo do caminho pedido
    """Folhas do modelo debaixo do caminho pedido (permite /kpis, /kpis/volatile ou uma folha)."""   # Docstring da funcao (nao pode levar comentario no interior)
    return [lf for lf in LEAVES if lf[:len(key)] == key]     # Uma folha serve se o inicio do seu tuplo for igual ao caminho pedido

def to_path(leaf):                                           # Converte um tuplo (kpis, tipo, nome) num objeto Path do gNMI
    return pb.Path(elem=[pb.PathElem(name=n) for n in leaf]) # Cada nome passa a ser um PathElem (um segmento do caminho)

def notif(leaf_values):                                      # Constroi uma Notification gNMI a partir de uma lista de (folha, valor)
    return pb.Notification(timestamp=time.time_ns(),         # Marca a notificacao com o instante atual, em nanosegundos
        update=[pb.Update(path=to_path(lf), val=pb.TypedValue(uint_val=v)) for lf, v in leaf_values])   # Um Update por folha, com o valor como inteiro sem sinal

class GnmiService(rpc.gNMIServicer):                         # Implementacao do servico gNMI (herda a classe gerada, que define as operacoes)
    def Capabilities(self, request, context):                # Operacao Capabilities: o cliente pergunta o que o servidor suporta
        print("Capabilities request", flush=True)            # Regista no log (flush=True para aparecer logo no docker logs)
        return pb.CapabilityResponse(                        # Resposta com as capacidades do servidor
            supported_models=[pb.ModelData(name="conference-control", organization="ACME", version="1.0")],   # Modelo YANG suportado
            supported_encodings=[pb.JSON_IETF, pb.PROTO], gNMI_version="0.10.0")   # Codificacoes aceites e versao do gNMI

    def Get(self, request, context):                         # Operacao Get: devolve o valor atual de um ou mais caminhos
        updates = []                                         # Lista de pares (folha, valor) a devolver
        for path in request.path:                            # O pedido pode conter varios caminhos
            leaves = expand(to_tuple(request.prefix, path))  # Descobre que folhas correspondem a este caminho
            if not leaves:                                   # Nenhuma folha corresponde: o caminho nao existe no modelo
                context.abort(grpc.StatusCode.NOT_FOUND, "caminho inexistente")   # Termina o pedido com o erro gRPC NOT_FOUND
            updates += [(lf, read_leaf(lf)) for lf in leaves]   # Le o valor de cada folha e acrescenta-o a lista
        print("Get: %d folha(s)" % len(updates), flush=True)  # Regista quantas folhas foram devolvidas
        return pb.GetResponse(notification=[notif(updates)]) # Responde com uma unica Notification com todos os valores

    def Subscribe(self, request_iterator, context):          # Operacao Subscribe: envia valores ao cliente ao longo do tempo (stream)
        sl = next(request_iterator).subscribe                # Le o primeiro pedido do cliente e obtem a lista de subscricoes
        plan = {}                                            # folha -> (modo, intervalo em segundos)   # Plano: para cada folha, o modo de envio e o intervalo
        for s in sl.subscription:                            # Percorre cada subscricao pedida
            interval = max((s.sample_interval / 1e9) if s.sample_interval else 2.0, 1.0)   # Intervalo de amostragem em segundos (ns/1e9); 2 s se nao indicado; minimo 1 s
            for lf in expand(to_tuple(sl.prefix, s.path)):   # Expande o caminho nas folhas correspondentes
                plan[lf] = (s.mode, interval)                # Guarda o modo (SAMPLE/ON_CHANGE...) e o intervalo dessa folha
        if not plan:                                         # Nenhuma folha valida na subscricao
            context.abort(grpc.StatusCode.NOT_FOUND, "caminho inexistente")   # Termina com NOT_FOUND
        print("Subscribe: %d folha(s), modo da lista=%d" % (len(plan), sl.mode), flush=True)   # Regista a subscricao recebida
        last, nxt = {}, {}                                   # last: ultimo valor enviado por folha; nxt: proximo instante de envio (modo SAMPLE)
        for lf in sorted(plan):                              # estado inicial   # Percorre as folhas por ordem para enviar o estado inicial
            last[lf] = read_leaf(lf)                         # Le o valor atual e guarda-o como "ultimo enviado"
            nxt[lf] = time.time() + plan[lf][1]              # Calcula quando sera o proximo envio periodico desta folha
            yield pb.SubscribeResponse(update=notif([(lf, last[lf])]))   # Envia ao cliente o valor inicial desta folha
        yield pb.SubscribeResponse(sync_response=True)       # fim do estado inicial   # Avisa o cliente de que o estado inicial ja foi todo enviado
        if sl.mode != pb.SubscriptionList.STREAM:            # ONCE / POLL: termina aqui   # Se nao for STREAM, nao ha atualizacoes continuas
            return                                           # Fecha a stream depois do estado inicial
        while context.is_active():                           # Enquanto o cliente mantiver a ligacao aberta
            time.sleep(0.5)                                  # Espera meio segundo entre verificacoes (evita ocupar o CPU)
            now = time.time()                                # Instante atual, para comparar com os proximos envios
            for lf, (mode, interval) in plan.items():        # Verifica cada folha subscrita
                v = read_leaf(lf)                            # Le o valor atual na base de dados
                if mode == pb.SubscriptionMode.SAMPLE:       # SAMPLE: envia sempre, em cada intervalo   # Modo periodico
                    if now >= nxt[lf]:                       # Ja passou o intervalo desde o ultimo envio?
                        nxt[lf] = now + interval             # Agenda o proximo envio
                        last[lf] = v                         # Atualiza o ultimo valor enviado
                        yield pb.SubscribeResponse(update=notif([(lf, v)]))   # Envia o valor, mesmo que nao tenha mudado
                elif v != last[lf]:                          # ON_CHANGE / TARGET_DEFINED: so quando muda   # Nos outros modos, so se o valor mudou
                    last[lf] = v                             # Atualiza o ultimo valor enviado
                    yield pb.SubscribeResponse(update=notif([(lf, v)]))   # Envia o novo valor ao cliente

if __name__ == "__main__":                                   # So executa o que segue se o ficheiro for corrido diretamente
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))   # Cria o servidor gRPC com ate 10 threads em simultaneo
    rpc.add_gNMIServicer_to_server(GnmiService(), server)    # Regista a nossa implementacao do servico gNMI no servidor
    server.add_insecure_port("0.0.0.0:%d" % PORT)             # so para o laboratorio: sem TLS nem autenticacao   # Escuta em todas as interfaces, sem cifragem
    server.start()                                           # Arranca o servidor (nao bloqueia)
    print("gNMI target a escuta em 0.0.0.0:%d (BD: %s)" % (PORT, KPI_DB), flush=True)   # Regista o arranque no log
    server.wait_for_termination()                            # Bloqueia o programa ate o servidor ser terminado