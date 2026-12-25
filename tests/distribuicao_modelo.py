"""Modelo de referência da distribuição DF-e e a máquina real rodando em memória (ONB-221).

O `_na_vez` de verdade (`/v2` de NF-e, CT-e e MDF-e, e o `/v1` do MDF-e) processa respostas de um Ambiente Nacional
simulado; só o que é banco, fila de avisos e trilha é trocado por memória. O modelo sabe quais NSU existem de verdade
(`m` é o maior; existem 1..m) e o que o tenant tem, e os invariantes são conferidos depois de cada passo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cache, lru_cache
from itertools import pairwise

from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import NSU_ZERO, DistribuicaoDfeControle
from app.mdfe import dfe as mdfe_dfe
from app.mdfe import dfe_servico
from app.nfe.transporte import ClienteSefaz
from app.recebidos import distribuicao as servico
from app.recebidos import distribuicao_mdfe, distribuicao_nfe, intervalos, uso_do_an
from app.recebidos.distribuicao_cte import com_uf
from app.recebidos.repositorio import Escopo

from tests import recebidos_comum, recebidos_cte_comum, recebidos_mdfe_comum
from tests.recebidos_comum import CNPJ_INTERESSADO

T0 = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
TENANT = uuid.UUID("00000000-0000-0000-0000-000000000221")
MAQUINAS = ("nfe", "cte", "mdfe", "mdfe-v1")

CONFIGURAR = ("cfg_abaixo", "cfg_igual", "cfg_acima")
FILA = (
    "137_zerado",
    "137_abaixo",
    "137_em_dia",
    "138_alem",
    "138_parcial",
    "138_antes",
    "138_ilegivel",
    "138_xsd",
    "589",
    "656_atras",
    "656_igual",
    "656_adiante",
    "656_sem_numero",
)
PONTUAL = ("cons_doc", "cons_137", "cons_ilegivel")
RECUSA = ("recusa_propria", "recusa_alheia")
#: O dono declara outro número enquanto a resposta ao pedido anterior ainda está em trânsito.
CORRIDA = ("corrida_137_em_dia", "corrida_138_alem", "corrida_656_adiante")
EVENTOS = CONFIGURAR + FILA + PONTUAL + RECUSA + CORRIDA


def _n(numero: int) -> str:
    return f"{numero:015d}"


@lru_cache
def _documento(tipo: str) -> bytes:
    if tipo == "nfe":
        return recebidos_comum.res_nfe(recebidos_comum.chave(1))
    if tipo == "cte":
        return recebidos_cte_comum.cte_proc(1)[1]
    return recebidos_mdfe_comum.mdfe_proc(1)[1]


_FORA_DO_XSD = {"nfe": b"<resNFe/>", "cte": b"<procCTe/>", "mdfe": b"<mdfeProc/>"}


@cache
def _resposta(tipo: str, cstat: str, ult: int, maximo: int, nsus: tuple, defeito: str) -> bytes:
    modulo = {
        "nfe": recebidos_comum,
        "cte": recebidos_cte_comum,
        "mdfe": recebidos_mdfe_comum,
    }[tipo]
    conteudo = _FORA_DO_XSD[tipo] if defeito == "xsd" else _documento(tipo) if nsus else b""
    resposta = modulo.ret_dist(
        cstat, ult=ult, maximo=maximo, docs=tuple((n, conteudo) for n in nsus), motivo="x"
    )
    if defeito == "ilegivel":
        inicio = resposta.index(b">", resposta.index(b"<docZip")) + 1
        resposta = resposta[:inicio] + b"AAAA" + resposta[resposta.index(b"</docZip>") :]
    return resposta


@dataclass
class Mundo:
    """O estado do sistema (a linha de controle) e o que é verdade fora dele."""

    maquina: str
    linha: dict | None = None
    #: maior NSU que existe no AN; existem 1..m
    m: int = 0
    gravados: frozenset = frozenset()
    #: até onde o cliente disse (ou o AN confirmou) que ele já tinha
    confiado: int = 0
    #: o declarado que o AN negou, enquanto não houve nova declaração nem correção
    negado: int | None = None
    #: maior NSU do AN quando a declaração vigente foi feita
    m_na_declaracao: int = 0
    da_fila: bool = False
    respondida: datetime | None = None
    relogio: datetime = T0
    ultima: str = ""
    trilha: tuple = field(default_factory=tuple)

    @property
    def tipo(self) -> str:
        return self.maquina.split("-")[0]

    @property
    def cursor(self) -> int:
        return 0 if self.linha is None else int(self.linha["ultimo_nsu"])


_COLUNAS = [c.key for c in DistribuicaoDfeControle.__table__.columns]


def _linha(estado: DistribuicaoDfeControle) -> dict:
    valores = {c: getattr(estado, c) for c in _COLUNAS}
    for lista in ("lacunas", "intervalos_pulados"):
        valores[lista] = [dict(x) if isinstance(x, dict) else x for x in valores[lista] or []]
    return valores


def _estado(linha: dict) -> DistribuicaoDfeControle:
    copia = dict(linha)
    for lista in ("lacunas", "intervalos_pulados"):
        copia[lista] = [dict(x) if isinstance(x, dict) else x for x in copia[lista]]
    return DistribuicaoDfeControle(**copia)


def _nova_linha(maquina: str) -> DistribuicaoDfeControle:
    return DistribuicaoDfeControle(
        id=uuid.UUID(int=1),
        tenant_id=TENANT,
        documento=maquina.split("-")[0],
        cnpj=CNPJ_INTERESSADO,
        tipo_interessado="CNPJ",
        ambiente="2",
        ultimo_nsu=NSU_ZERO,
        max_nsu=NSU_ZERO,
        lacunas=[],
        intervalos_pulados=[],
        recebeu_da_fila=False,
    )


class _Sessao:
    async def flush(self) -> None:
        return None

    commit = rollback = flush


class _Fio:
    """O que a execução em curso enxerga: o mundo, a linha e o documento que chega."""

    mundo: Mundo
    estado: DistribuicaoDfeControle | None
    entregues: set
    durante_a_rede = None


FIO = _Fio()


class _Vez:
    def __init__(self) -> None:
        self.quem = None

    async def respondida(self, *, instante, bloqueio, sem_documentos):
        if FIO.durante_a_rede is not None:
            FIO.durante_a_rede()
        if bloqueio is not None:
            return instante + bloqueio + uso_do_an.FOLGA
        if sem_documentos is not None:
            return instante + sem_documentos + uso_do_an.FOLGA
        return None

    async def fila_esgotada(self, *, instante, espera):
        return instante + espera + uso_do_an.FOLGA

    async def distribuiu(self, instante) -> None:
        FIO.mundo.respondida = instante


class _Transporte:
    def __init__(self, resposta: bytes) -> None:
        self.resposta = resposta

    async def enviar(self, **_) -> bytes:
        return self.resposta


def instalar(monkeypatch) -> None:
    """Troca banco, avisos e trilha por memória. O resto é o código do produto."""

    async def nada(*_a, **_k):
        return None

    async def ler(*_a, **_k):
        return FIO.estado

    async def criar(*_a, **_k):
        if FIO.estado is None:
            FIO.estado = _nova_linha(FIO.mundo.maquina)
        return FIO.estado

    async def gravar(_sessao, _escopo, aceitos):
        novos = {int(documento.nsu) for documento, _ in aceitos}
        repetidos = len(novos & FIO.entregues)
        FIO.entregues |= novos
        return len(novos) - repetidos, repetidos, [], 0

    async def gravar_mdfe(_sessao, resultado, **_k):
        novos = {int(d.nsu) for d in resultado.documentos}
        repetidos = len(novos & FIO.entregues)
        FIO.entregues |= novos
        return len(novos) - repetidos, repetidos

    async def respondida_em(*_a, **_k):
        return FIO.mundo.respondida

    async def sem_esperas(*_a, **_k):
        return []

    async def gravados(_sessao, _escopo, de, ate):
        return sorted(n for n in FIO.entregues if int(de) <= n <= int(ate))

    for alvo, nome, falso in (
        (servico, "nsus_gravados", gravados),
        (servico, "travar", nada),
        (servico, "ler_controle", ler),
        (servico, "controle_ou_novo", criar),
        (servico, "_gravar", gravar),
        (servico, "avisar_nsu_corrigido", nada),
        (servico, "avisar_nsu_negado", nada),
        (servico, "avisar_nsu_pulado", nada),
        (servico.auditoria, "registrar", nada),
        (intervalos, "avisar_nsu_pulado", nada),
        (dfe_servico, "travar", nada),
        (dfe_servico, "ler_controle", ler),
        (dfe_servico, "_controle_ou_novo", criar),
        (dfe_servico, "_gravar_documentos", gravar_mdfe),
        (uso_do_an, "respondida_em", respondida_em),
        (uso_do_an, "esperas", sem_esperas),
    ):
        monkeypatch.setattr(alvo, nome, falso)


def _motor(tipo: str):
    return {"nfe": distribuicao_nfe.MOTOR, "cte": com_uf("GO"), "mdfe": distribuicao_mdfe.MOTOR}[
        tipo
    ]


@dataclass(frozen=True)
class Pedido:
    """Um evento já traduzido para o AN desta situação."""

    nsu: int | None
    cstat: str
    ult: int
    maximo: int
    nsus: tuple = ()
    defeito: str = ""
    m: int = 0


def _pendente(mundo: Mundo) -> int | None:
    linha = mundo.linha
    if linha is None:
        return mundo.m or None
    abertos = [int(i["de"]) for i in linha["intervalos_pulados"]] + [
        int(x) for x in linha["lacunas"]
    ]
    abertos = [n for n in abertos if n <= mundo.m]
    return min(abertos) if abertos else (mundo.m or None)


def _traduzir(mundo: Mundo, evento: str) -> Pedido | None:
    """O que um AN fiel responderia; `None` quando o evento não pode acontecer nesta situação."""
    c, m = mundo.cursor, mundo.m
    consumo = "678" if mundo.tipo == "mdfe" else "656"
    match evento:
        case "137_zerado":
            return Pedido(None, "137", 0, 0, m=m)
        case "137_abaixo":
            return Pedido(None, "137", m, m, m=m) if 0 < m < c else None
        case "137_em_dia":
            return Pedido(None, "137", c, c, m=c) if c > 0 and m <= c else None
        case "138_alem":
            alvo = max(m, c + 2)
            if alvo - c > 50:
                return None
            return Pedido(None, "138", alvo, alvo, tuple(range(c + 1, alvo + 1)), m=alvo)
        case "138_parcial":
            alvo = max(m, c + 3)
            return Pedido(None, "138", c + 1, alvo, (c + 1,), m=alvo)
        case "138_antes":
            return Pedido(None, "138", c, max(m, c), (c,), m=max(m, c)) if c else None
        case "138_ilegivel" | "138_xsd":
            alvo = max(m, c + 1)
            defeito = "ilegivel" if evento == "138_ilegivel" else "xsd"
            return Pedido(None, "138", c + 1, alvo, (c + 1,), defeito, m=alvo)
        case "589":
            return Pedido(None, "589", 0, 0, m=m) if c > m else None
        case "656_atras":
            atras = min(c - 2, m)
            return Pedido(None, consumo, atras, m, m=m) if atras > 0 else None
        case "656_igual":
            # Com o declarado acima do real, o AN repete o número pedido e um `maxNSU` atrás dele.
            return Pedido(None, consumo, c, m, m=m) if c > 0 and m > 0 else None
        case "656_adiante":
            adiante = c + 2
            return Pedido(None, consumo, adiante, max(m, adiante), m=max(m, adiante))
        case "656_sem_numero":
            return Pedido(None, consumo, 0, 0, m=m)
        case "cons_doc" | "cons_ilegivel":
            alvo = _pendente(mundo)
            if alvo is None:
                return None
            defeito = "ilegivel" if evento == "cons_ilegivel" else ""
            return Pedido(alvo, "138", alvo, m, (alvo,), defeito, m=m)
        case "cons_137":
            return Pedido(m + 1, "137", 0, m, m=m)
    raise AssertionError(evento)


async def _consultar(mundo: Mundo, pedido: Pedido, agora: datetime) -> None:
    resposta = _resposta(
        mundo.tipo, pedido.cstat, pedido.ult, pedido.maximo, pedido.nsus, pedido.defeito
    )
    nsu = None if pedido.nsu is None else str(pedido.nsu)
    escopo = Escopo(tenant_id=TENANT, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=mundo.tipo)
    cliente = ClienteSefaz(_Transporte(resposta))
    if mundo.maquina == "mdfe-v1":
        await dfe_servico._na_vez(
            _Sessao(),
            _Vez(),
            tenant_id=TENANT,
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            url="https://an.exemplo.test",
            cliente=cliente,
            agora=agora,
            nsu=nsu,
            relogio=lambda: agora,
        )
        return
    await servico._na_vez(
        _Sessao(),
        escopo,
        _Vez(),
        motor=_motor(mundo.tipo),
        url="https://an.exemplo.test",
        cliente=cliente,
        agora=agora,
        nsu=nsu,
        relogio=lambda: agora,
    )


def _configurar(estado: DistribuicaoDfeControle, numero: int) -> bool:
    """A regra da rota `/v2/recebidos/configurar`; `False` é o 409."""
    pode = getattr(servico, "pode_declarar", None)
    if pode is None:
        if int(estado.ultimo_nsu) > 0 and estado.nsu_informado is None:
            return False
    elif not pode(estado):
        return False
    servico.declarar(estado, _n(numero))
    return True


class Quebra(AssertionError):
    def __init__(self, invariante: str, detalhe: str) -> None:
        super().__init__(f"({invariante}) {detalhe}")
        self.invariante = invariante


async def passo(anterior: Mundo, evento: str) -> Mundo | None:
    """Aplica o evento e confere os invariantes; `None` se ele não cabe nesta situação."""
    mundo = replace(anterior, trilha=(*anterior.trilha, evento), ultima=evento)
    FIO.mundo = mundo
    FIO.estado = None if anterior.linha is None else _estado(anterior.linha)
    FIO.entregues = set(anterior.gravados)
    FIO.durante_a_rede = None

    if evento in CONFIGURAR:
        numero = {"cfg_abaixo": max(1, mundo.m - 2), "cfg_igual": max(1, mundo.m)}.get(
            evento, mundo.m + 3
        )
        estado = FIO.estado or _nova_linha(mundo.maquina)
        aceito = _configurar(estado, numero)
        if aceito == mundo.da_fila:
            raise Quebra("g", f"configurar aceitou={aceito} com documento da fila={mundo.da_fila}")
        if not aceito:
            return None
        FIO.estado = estado
        mundo.confiado, mundo.negado, mundo.m_na_declaracao = numero, None, mundo.m
    elif evento == "recusa_propria":
        if FIO.estado is None or FIO.estado.proxima_consulta_em is None:
            return None
        antes = _linha(FIO.estado)
        agora = FIO.estado.proxima_consulta_em - timedelta(minutes=1)
        if FIO.estado.proxima_consulta_em <= mundo.relogio:
            return None
        try:
            await _consultar(mundo, Pedido(None, "137", 0, 0), agora)
        except servico.EmEspera:
            pass
        else:
            raise Quebra("h", "a espera gravada não barrou o distNSU")
        if _linha(FIO.estado) != antes:
            raise Quebra("h", "a recusa pela própria espera mexeu no controle")
    elif evento == "recusa_alheia":
        if FIO.estado is None:
            FIO.estado = _nova_linha(mundo.maquina)
        FIO.estado.barrado_desde = FIO.estado.barrado_desde or mundo.relogio
        FIO.estado.barrado_motivo = "sem_documentos"
    else:
        corrida = evento in CORRIDA
        if corrida and mundo.da_fila:
            return None
        pedido = _traduzir(mundo, evento.removeprefix("corrida_"))
        if pedido is None:
            return None
        base = mundo.relogio
        if FIO.estado is not None and FIO.estado.proxima_consulta_em is not None:
            base = max(base, FIO.estado.proxima_consulta_em)
        agora = base + timedelta(hours=2)
        mundo.relogio, mundo.m = agora, pedido.m
        antes = None if FIO.estado is None else _linha(FIO.estado)
        cursor_antes, entregues_antes = mundo.cursor, set(FIO.entregues)
        novo_numero = max(1, anterior.m - 2)
        declarou = False

        def declarar_no_meio() -> None:
            nonlocal declarou
            estado = FIO.estado or _nova_linha(mundo.maquina)
            if int(estado.ultimo_nsu) == novo_numero:
                return
            if _configurar(estado, novo_numero):
                FIO.estado, declarou = estado, True
                mundo.confiado, mundo.negado = novo_numero, None
                mundo.m_na_declaracao = anterior.m

        if corrida:
            FIO.durante_a_rede = declarar_no_meio
        try:
            await _consultar(mundo, pedido, agora)
        except (
            servico.LoteIncoerente,
            servico.RetornoForaDoLeiaute,
            mdfe_dfe.ErroDistribuicao,
        ) as exc:
            # A rota desfaz a transação e grava só a espera que a resposta criou.
            FIO.estado = None if antes is None else _estado(antes)
            FIO.entregues = entregues_antes
            ate = getattr(exc, "espera_ate", None)
            if ate is not None:
                FIO.estado = FIO.estado or _nova_linha(mundo.maquina)
                FIO.estado.proxima_consulta_em = ate
                FIO.estado.motivo_espera = "sem_documentos"
        except servico.EmEspera as exc:
            raise Quebra("h", f"barrado depois de vencida a espera: {exc}") from exc
        except Exception as exc:
            raise Quebra("a", f"{type(exc).__name__}: {exc}") from exc
        else:
            if corrida and not declarou:
                return None
            if not corrida:
                _depois_da_resposta(mundo, pedido, cursor_antes, entregues_antes)
            elif FIO.estado is None or int(FIO.estado.ultimo_nsu) != novo_numero:
                raise Quebra(
                    "j", f"a resposta ao pedido antigo valeu para a declaração {novo_numero}"
                )

    mundo.gravados = frozenset(FIO.entregues)
    mundo.linha = None if FIO.estado is None else _linha(FIO.estado)
    await conferir(mundo)
    return mundo


def _depois_da_resposta(mundo: Mundo, pedido: Pedido, cursor_antes: int, antes: set) -> None:
    estado = FIO.estado
    assert estado is not None
    cursor = int(estado.ultimo_nsu)
    if pedido.nsu is not None:
        if cursor != cursor_antes:
            raise Quebra("d", "o consNSU mexeu no cursor")
        return
    # O da fila confirma o cursor mesmo repetido (já obtido antes por `consNSU`).
    # O `/v1` do MDF-e grava em XML bruto o que só falha no XSD: também é documento recebido.
    bruto = mundo.maquina == "mdfe-v1" and pedido.defeito == "xsd"
    if pedido.cstat == "138" and pedido.nsus and (not pedido.defeito or bruto):
        mundo.da_fila = True
    if cursor < cursor_antes:
        mundo.confiado = min(mundo.confiado, cursor)
        mundo.negado = None
    if estado.nsu_negado_cstat is not None:
        mundo.negado = int(
            getattr(estado, "nsu_negado_declarado", None) or estado.nsu_informado or 0
        )
    consumo = pedido.cstat in ("656", "678")
    if pedido.cstat in ("137", "589") and 0 < mundo.m < cursor and cursor == cursor_antes:
        informou = pedido.cstat == "589" or 0 < pedido.maximo < cursor
        if informou and estado.nsu_informado is not None and estado.nsu_negado_cstat is None:
            raise Quebra("d", f"cursor {cursor} à frente do maxNSU {mundo.m} sem negativa")
    if consumo and estado.motivo_espera != "consumo_indevido":
        raise Quebra("h", "656 sem a espera de consumo")
    if pedido.cstat == "137" and estado.motivo_espera != "sem_documentos":
        raise Quebra("h", "137 sem a espera de sem documentos")
    if pedido.cstat in ("137", "138"):
        if estado.barrado_desde is not None:
            raise Quebra("h", "o AN respondeu e o controle segue como barrado")
        if pedido.cstat == "138":
            esgotada = cursor >= int(estado.max_nsu)
            if (estado.motivo_espera == "sem_documentos") != esgotada:
                raise Quebra("h", f"138 com cursor {cursor} e espera {estado.motivo_espera}")


def _cobre(intervalo: dict, numero: int) -> bool:
    return int(intervalo["de"]) <= numero <= int(intervalo["ate"])


async def conferir(mundo: Mundo) -> None:
    if mundo.linha is None:
        return
    estado = _estado(mundo.linha)
    try:
        saida = await rota._controle_out(
            _Sessao(), estado, relogio=mundo.relogio, pode_ver_esperas=True
        )
    except Exception as exc:
        raise Quebra("a", f"GET /controle: {type(exc).__name__} {exc}") from exc

    pulados = [(int(i["de"]), int(i["ate"])) for i in estado.intervalos_pulados]
    ordenados = sorted(pulados)
    if any(a[1] >= b[0] for a, b in pairwise(ordenados)):
        raise Quebra("i", f"intervalos sobrepostos {ordenados}")
    repetidos = [n for n in mundo.gravados if any(de <= n <= ate for de, ate in pulados)]
    if repetidos:
        raise Quebra("i", f"intervalo inclui NSU já gravado {sorted(repetidos)}")

    negado = None
    if estado.nsu_negado_cstat is not None:
        negado = int(getattr(estado, "nsu_negado_declarado", None) or estado.nsu_informado or 0)
        if estado.nsu_negado_cstat not in ("589", "137"):
            raise Quebra("e", f"negativa com cStat {estado.nsu_negado_cstat}")
        if int(estado.ultimo_nsu) > negado:
            raise Quebra("f", f"cursor {estado.ultimo_nsu} passou do negado {negado} em aberto")

    lacunas = {int(x) for x in estado.lacunas}
    confiado = mundo.confiado
    if mundo.negado is not None:
        confiado = min(confiado, mundo.m_na_declaracao)

    def visivel(numero: int) -> bool:
        return (
            numero in mundo.gravados
            or numero <= confiado
            or numero in lacunas
            or any(de <= numero <= ate for de, ate in pulados)
            or (negado is not None and numero <= negado)
        )

    if (
        mundo.negado is not None
        and int(estado.ultimo_nsu) > mundo.negado
        and mundo.m_na_declaracao < mundo.negado
    ):
        perdidos = [
            n for n in range(confiado + 1, min(mundo.m, mundo.negado) + 1) if not visivel(n)
        ]
        if perdidos:
            raise Quebra("f", f"passou do negado sem registrar {perdidos[:5]}")

    perdidos = [n for n in range(1, min(mundo.m, int(estado.ultimo_nsu)) + 1) if not visivel(n)]
    if perdidos:
        raise Quebra("c", f"perda silenciosa de {perdidos[:5]} (cursor {estado.ultimo_nsu})")

    if saida.completo:
        faltam = [
            n
            for n in range(1, min(mundo.m, int(estado.max_nsu)) + 1)
            if n not in mundo.gravados and n > confiado
        ]
        if faltam or negado is not None:
            raise Quebra("b", f"completo com {faltam[:5]} por buscar (negado={negado})")


def chave_de(mundo: Mundo) -> tuple:
    """Identidade do estado para a busca: tudo o que muda o futuro, sem os instantes."""
    linha = mundo.linha
    if linha is None:
        resumo = None
    else:
        resumo = (
            linha["ultimo_nsu"],
            linha["max_nsu"],
            linha["nsu_informado"],
            linha.get("nsu_negado_declarado"),
            linha["nsu_negado_cstat"],
            linha["ultimo_cstat"],
            linha["motivo_espera"],
            linha["barrado_desde"] is not None,
            linha["consultado_em"] is not None
            and (mundo.respondida is None or mundo.respondida <= linha["consultado_em"]),
            linha["proxima_consulta_em"] is not None
            and linha["proxima_consulta_em"] > mundo.relogio,
            tuple(linha["lacunas"]),
            tuple((i["de"], i["ate"], i.get("motivo")) for i in linha["intervalos_pulados"]),
            linha["recebeu_da_fila"],
        )
    return (
        resumo,
        mundo.m,
        mundo.gravados,
        mundo.confiado,
        mundo.negado,
        mundo.m_na_declaracao if mundo.negado is not None else 0,
        mundo.da_fila,
    )


@dataclass
class Busca:
    passos: int = 0
    estados: int = 0
    quebras: list = field(default_factory=list)


async def explorar(maquina: str, profundidade: int, *, inicios=(0, 3)) -> Busca:
    """Todas as sequências de até `profundidade` eventos, sem repetir estado já visto."""
    busca = Busca()
    fronteira = [Mundo(maquina, m=m) for m in inicios]
    vistos = {chave_de(mundo) for mundo in fronteira}
    for _ in range(profundidade):
        proxima = []
        for mundo in fronteira:
            for evento in EVENTOS:
                try:
                    novo = await passo(mundo, evento)
                except Quebra as quebra:
                    busca.passos += 1
                    busca.quebras.append(
                        (quebra.invariante, (maquina, mundo.trilha, evento), str(quebra))
                    )
                    continue
                if novo is None:
                    continue
                busca.passos += 1
                chave = chave_de(novo)
                if chave not in vistos:
                    vistos.add(chave)
                    proxima.append(novo)
        fronteira = proxima
    busca.estados = len(vistos)
    return busca


async def percorrer(maquina: str, eventos, m: int = 0) -> Mundo:
    """Uma sequência só; os eventos que não cabem são pulados."""
    mundo = Mundo(maquina, m=m)
    for evento in eventos:
        mundo = await passo(mundo, evento) or mundo
    return mundo
