"""ONB-040: a reconsulta do pedido que ficou incerto sem linha de evento (o processo caiu depois de o serviço apagar a
intenção e antes de a rota desfazer o pedido).

Ele só é dado por ausente se nenhum envio daquele tipo de evento, por rota nenhuma, é recente. Se o evento que o autorizador
registrou reproduz o pedido, ele fecha como registrado; se não, segue incerto, e outra `idempotencia` pede o evento de novo.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import decidir_cancelamentos
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.core import resiliencia
from app.core.idempotencia import travar
from app.core.retorno_de_evento import limite_da_ausencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select

from tests import nf3e_comum
from tests import test_contrato_v2_cancelamento_substituicao as nfce
from tests import test_nf3e_vinculacao as nf3e
from tests.contrato_v2_comum import prot_nfe, situacao
from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA,
    autorizado,
    envelhecer,
    gravar,
    ler,
    linha,
    pedir,
    preparar,
)
from tests.test_cancelamento_pendente import _Documento, rede
from tests.test_mdfe_evento_rotas import INCLUSAO_DFE as CORPO_DFE

__all__ = ["endpoints_65", "rede", "sefaz_65"]

endpoints_65, sefaz_65 = nfce.endpoints_65, nfce.sefaz

CANCELAR = {"justificativa": JUSTIFICATIVA}
OUTRO_TEXTO = {"justificativa": "Outro motivo de cancelamento do documento"}
CORRECOES = [
    {"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"},
    {"grupo": "infQ", "campo": "qCarga", "valor": "10.0000", "item": 1},
]
CARTA = {"correcoes": CORRECOES}
OUTRA_CARTA = {"correcoes": CORRECOES[:1]}
CONDUTOR = {"nome": "JOAO DA SILVA", "cpf": "11144477735"}
OUTRO_CONDUTOR = {"nome": "MARIA DE SOUZA", "cpf": "52998224725"}
V1 = {"cte": "cte", "cteos": "cte-os", "mdfe": "mdfe"}
ROTA_V1 = {
    "cancelamento": "cancelar",
    "carta_correcao": "carta-correcao",
    "inclusao_condutor": "condutores",
    "encerramento": "encerrar",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


def _ha(minutos: int) -> str:
    """`dhRegEvento` de `minutos` atrás."""
    return (datetime.now(UTC) - timedelta(minutes=minutos)).isoformat(timespec="seconds")


async def _sem_linha(*idempotencias: str, passa_o_tempo: bool = True) -> None:
    """A intenção do pedido que caiu saiu do banco, e a chave estrangeira zerou a ligação dele. `idempotencias`: todos os
    pedidos que ficam sem linha, os de antes inclusive. O conteúdo guardado é trocado: outro sistema escreve o mesmo texto com
    outra descrição do evento (`descEvento` com acento), e sem linha quem reconhece o evento é o texto."""
    await gravar("DELETE FROM nfe_eventos WHERE cstat IS NULL")
    await gravar(
        "UPDATE eventos_v2 SET detalhe_sha256 = repeat('0', 64) WHERE nfe_evento_id IS NULL"
    )
    async with obter_sessionmaker()() as sessao:
        sem_linha = await sessao.scalars(select(EventoV2).where(EventoV2.nfe_evento_id.is_(None)))
        assert sorted((item.idempotencia, item.estado) for item in sem_linha) == [
            (idempotencia, "situacao_incerta") for idempotencia in sorted(idempotencias)
        ]
    if passa_o_tempo:
        await envelhecer()


class _Transporte:
    """Um CT-e, CT-e OS ou MDF-e autorizado, com um pedido de evento sem linha."""

    def __init__(self, cliente, tenant, sefaz, modelo: str) -> None:
        self.cliente, self.tenant, self.sefaz, self.modelo = cliente, tenant, sefaz, modelo
        self.doc: dict[str, Any] = {}
        self.sem_linha: list[str] = []

    async def abrir(
        self, tipo: str, dados: dict, idem: str = "evento-0001", *, passa_o_tempo: bool = True
    ) -> None:
        if not self.doc:
            self.doc = await autorizado(self.cliente, self.tenant, self.modelo)
        self.sefaz.cai_no_evento, self.sefaz.processa = True, False
        assert (await self.pedir(tipo, dados, idem)).status_code == 504
        self.sefaz.cai_no_evento, self.sefaz.processa = False, True
        self.sem_linha.append(idem)
        await _sem_linha(*self.sem_linha, passa_o_tempo=passa_o_tempo)

    async def pedir(self, tipo: str, dados: dict, idem: str = "evento-0001"):
        return await pedir(
            self.cliente, self.tenant, self.modelo, self.doc["referencia"], tipo, dados, idem
        )

    async def v1(self, tipo: str, dados: dict):
        return await self.cliente.post(
            f"/v1/transportes/{V1[self.modelo]}/{self.doc['chave']}/{ROTA_V1[tipo]}",
            json=dados,
            headers=self.tenant["cabecalho"],
        )

    def registrados_ha(self, minutos: int) -> None:
        """Os eventos que o autorizador guarda foram registrados `minutos` atrás."""
        for _, retorno in self.sefaz.eventos:
            retorno.find(".//{*}dhRegEvento").text = _ha(minutos)

    async def reconsultar(self, idem: str = "evento-0001") -> dict[str, Any]:
        rota = f"/v2/{self.modelo}/documentos/{self.doc['referencia']}/eventos/{idem}"
        resposta = await ler(self.cliente, self.tenant, f"{rota}/reconsultar", "post")
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    async def estado(self) -> str:
        rota = f"/v2/{self.modelo}/documentos/{self.doc['referencia']}"
        return (await ler(self.cliente, self.tenant, rota)).json()["estado"]


# ------------------------------------------------------------------ CT-e, CT-e OS e MDF-e


@pytest.mark.parametrize("cai", [False, True], ids=["registra", "cai"])
@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_evento_da_v1_em_voo_nao_deixa_dar_o_pedido_por_ausente(
    cliente, tenant_pronto, sefaz, modelo, cai
) -> None:
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir("cancelamento", CANCELAR)
    lidos: list[str] = []

    async def reconsulta_no_meio() -> None:
        sefaz.durante = None
        lidos.append((await documento.reconsultar())["estado"])

    sefaz.durante, sefaz.cai_no_evento = reconsulta_no_meio, cai
    assert (await documento.v1("cancelamento", OUTRO_TEXTO)).status_code == (504 if cai else 200)
    assert lidos == ["situacao_incerta"]


@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_sem_o_protocolo_na_consulta_o_pedido_sem_linha_segue_incerto(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """Sem o protocolo, a consulta não mostra que o autorizador conhece o documento: não prova falta de evento."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir("cancelamento", CANCELAR)

    def sem_protocolo(raiz) -> None:
        for protocolo in raiz.xpath("*[starts-with(local-name(), 'prot')]"):
            raiz.remove(protocolo)

    sefaz.troca_na_consulta = sem_protocolo
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"
    sefaz.troca_na_consulta = None
    assert (await documento.reconsultar())["estado"] == "nao_registrado"


async def test_631_antigo_de_outra_rota_nao_deixa_dar_o_pedido_por_ausente(
    cliente, tenant_pronto, sefaz
) -> None:
    documento = _Transporte(cliente, tenant_pronto, sefaz, "cte")
    await documento.abrir("cancelamento", CANCELAR)
    sefaz.cstat_evento = "631"
    assert (await documento.v1("cancelamento", CANCELAR)).json()["cstat"] == "631"
    await envelhecer()
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"


@pytest.mark.parametrize("gravado", [True, False], ids=["da-v1", "de-fora"])
@pytest.mark.parametrize(
    ("modelo", "tipo", "dados", "estado"),
    [
        ("cte", "cancelamento", CANCELAR, "cancelado"),
        ("cte", "carta_correcao", CARTA, "autorizado"),
        ("cteos", "carta_correcao", CARTA, "autorizado"),
        ("mdfe", "cancelamento", CANCELAR, "cancelado"),
        ("mdfe", "inclusao_condutor", CONDUTOR, "autorizado"),
        ("mdfe", "encerramento", {"municipio_ibge": "5208707"}, "encerrado"),
        (
            "mdfe",
            "encerramento",
            {"municipio_ibge": "5208707", "data_encerramento": "2026-12-20"},
            "encerrado",
        ),
    ],
)
async def test_evento_registrado_que_reproduz_o_pedido_o_fecha(
    cliente, tenant_pronto, sefaz, modelo, tipo, dados, estado, gravado
) -> None:
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir(tipo, dados)
    registrado = await documento.v1(tipo, dados)
    assert registrado.json()["cstat"] == "135", registrado.text
    if not gravado:
        await gravar("DELETE FROM nfe_eventos")
        await gravar("UPDATE fiscal_documents SET cancelado_em = NULL, encerrado_em = NULL")
    lido = await documento.reconsultar()
    assert lido["estado"] == "registrado", lido
    assert lido["prova_evento"]["nProt"] == registrado.json()["protocolo"]
    assert await documento.estado() == estado
    evento, pedido = await linha(NfeEvento), await linha(EventoV2)
    assert pedido.nfe_evento_id == evento.id and evento.proc_evento


async def test_prova_listada_completa_a_linha_da_v1_que_caiu(cliente, tenant_pronto, sefaz) -> None:
    """A `/v1` mandou o mesmo evento, que foi registrado, e perdeu a resposta: a linha dela ganha a prova."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, "cte")
    await documento.abrir("cancelamento", CANCELAR)
    sefaz.cai_no_evento = True
    assert (await documento.v1("cancelamento", CANCELAR)).status_code == 504
    antes = await linha(NfeEvento)
    assert (await documento.reconsultar())["estado"] == "registrado"
    depois = await linha(NfeEvento)
    assert (depois.id, depois.cstat) == (antes.id, "135") and depois.proc_evento


async def test_registrado_na_sequencia_de_outra_tentativa_nao_troca_o_xml_dela(
    cliente, tenant_pronto, sefaz
) -> None:
    """A sequência 1 é aqui a da tentativa de outra carta, sem desfecho: a prova deste pedido não a sobrescreve."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, "cte")
    await documento.abrir("carta_correcao", CARTA)
    await documento.v1("carta_correcao", CARTA)
    await gravar("DELETE FROM nfe_eventos")
    sefaz.cai_no_evento, sefaz.processa = True, False
    assert (await documento.v1("carta_correcao", OUTRA_CARTA)).status_code == 504
    antes = (await linha(NfeEvento)).xml_evento
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"
    depois = await linha(NfeEvento)
    assert (depois.xml_evento, depois.cstat) == (antes, None)


@pytest.mark.parametrize(
    ("modelo", "tipo", "primeiro", "segundo"),
    [
        ("cte", "carta_correcao", OUTRA_CARTA, CARTA),
        ("cteos", "carta_correcao", OUTRA_CARTA, CARTA),
        ("mdfe", "inclusao_condutor", OUTRO_CONDUTOR, CONDUTOR),
    ],
)
async def test_evento_de_outro_conteudo_deixa_incerto_e_outra_idempotencia_resolve(
    cliente, tenant_pronto, sefaz, modelo, tipo, primeiro, segundo
) -> None:
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    documento.doc = await autorizado(cliente, tenant_pronto, modelo)
    assert (await documento.v1(tipo, primeiro)).json()["cstat"] == "135"
    await documento.abrir(tipo, segundo)
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"
    assert (await documento.pedir(tipo, segundo)).json()["ja_existia"] is True, "não reenvia"

    de_novo = await documento.pedir(tipo, segundo, "evento-0002")
    assert (de_novo.status_code, de_novo.json()["estado"]) == (201, "registrado"), de_novo.text
    assert de_novo.json()["sequencia"] == 2 and len(sefaz.eventos) == 2
    lido = await documento.reconsultar()
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 2), "o evento agora existe"


REPETIDOS = [
    ("cte", "carta_correcao", CARTA, OUTRA_CARTA),
    ("cteos", "carta_correcao", CARTA, OUTRA_CARTA),
    ("mdfe", "inclusao_condutor", CONDUTOR, OUTRO_CONDUTOR),
]


@pytest.mark.parametrize("origem", ["v2", "v1", "de-fora"])
@pytest.mark.parametrize(("modelo", "tipo", "dados", "outros"), REPETIDOS)
async def test_o_mesmo_evento_registrado_antes_do_pedido_nao_o_prova(
    cliente, tenant_pronto, sefaz, modelo, tipo, dados, outros, origem
) -> None:
    """X, Y e X de novo, que não saiu: o primeiro X é de outro pedido. Pedido de novo, o terceiro evento fecha o antigo."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    documento.doc = await autorizado(cliente, tenant_pronto, modelo)
    for ordem, conteudo in enumerate((dados, outros), start=1):
        if origem == "v2":
            feito = await documento.pedir(tipo, conteudo, f"antes-000{ordem}")
            assert feito.json()["sequencia"] == ordem, feito.text
        else:
            assert (await documento.v1(tipo, conteudo)).json()["cstat"] == "135"
    await documento.abrir(tipo, dados)
    if origem == "de-fora":
        await gravar("DELETE FROM nfe_eventos")
        documento.registrados_ha(30)
    lido = await documento.reconsultar()
    assert (lido["estado"], lido["prova_evento"]["nProt"]) == ("situacao_incerta", None), lido
    if origem == "de-fora":
        return

    de_novo = await documento.pedir(tipo, dados, "evento-0002")
    assert (de_novo.json()["estado"], de_novo.json()["sequencia"]) == ("registrado", 3)
    lido = await documento.reconsultar()
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 3), lido


@pytest.mark.parametrize(
    ("modelo", "tipo", "dados"),
    [
        ("cte", "cancelamento", CANCELAR),
        ("mdfe", "encerramento", {"municipio_ibge": "5208707"}),
    ],
)
async def test_evento_unico_registrado_antes_do_pedido_o_fecha(
    cliente, tenant_pronto, sefaz, modelo, tipo, dados
) -> None:
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir(tipo, dados)
    await documento.v1(tipo, dados)
    await gravar("DELETE FROM nfe_eventos")
    documento.registrados_ha(30)
    assert (await documento.reconsultar())["estado"] == "registrado"


async def test_evento_de_fora_gravado_pela_consulta_vale_pela_data_do_registro(
    cliente, tenant_pronto, sefaz
) -> None:
    """A linha que a consulta criou não tem envio daqui: a data dela é a do registro, não a da gravação."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, "cte")
    await documento.abrir("carta_correcao", CARTA)
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '1 hour'")
    await documento.v1("carta_correcao", CARTA)
    await gravar("DELETE FROM nfe_eventos")
    documento.registrados_ha(30)
    assert (await documento.reconsultar())["estado"] == "registrado"
    documento.sem_linha.clear()

    await documento.v1("carta_correcao", OUTRA_CARTA)
    await documento.abrir("carta_correcao", CARTA, "evento-0002")
    assert (await documento.reconsultar("evento-0002"))["estado"] == "situacao_incerta"


async def test_envio_recusado_por_duplicidade_nao_data_o_evento_de_outra_origem(
    cliente, tenant_pronto, sefaz
) -> None:
    """A sequência 1 é de outro sistema; a carta daqui, outra, levou 631 nela. O envio dela não é o do evento de lá."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, "cte")
    await documento.abrir("carta_correcao", CARTA)
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '1 hour'")
    await documento.v1("carta_correcao", CARTA)
    await gravar("DELETE FROM nfe_eventos")
    documento.registrados_ha(30)
    await documento.abrir("carta_correcao", CARTA, "evento-0002")
    sefaz.cstat_evento = "631"
    recusada = await documento.v1("carta_correcao", OUTRA_CARTA)
    assert recusada.json()["codigo"] == "EVENTO_SEQUENCIA_EM_USO", recusada.text

    assert (await documento.reconsultar())["estado"] == "registrado"
    assert (await documento.reconsultar("evento-0002"))["estado"] == "situacao_incerta"


@pytest.mark.parametrize(
    ("modelo", "tipo", "dados"),
    [("cte", "cancelamento", CANCELAR), ("mdfe", "inclusao_condutor", CONDUTOR)],
)
async def test_pedido_recente_nao_fecha_com_o_evento_de_outro_envio(
    cliente, tenant_pronto, sefaz, modelo, tipo, dados
) -> None:
    """A transmissão do pedido ainda pode estar em andamento: nada se decide antes da janela."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir(tipo, dados, passa_o_tempo=False)
    assert (await documento.v1(tipo, dados)).json()["cstat"] == "135"
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"
    await envelhecer()
    assert (await documento.reconsultar())["estado"] == "registrado"


@pytest.mark.parametrize("parte", ["evento", "retEvento"])
@pytest.mark.parametrize(
    ("campo", "valor"),
    [("tpAmb", "1"), ("ch", None), ("tpEvento", "110110"), ("nSeqEvento", "2")],
)
@pytest.mark.parametrize("modelo", ["cte", "mdfe"])
async def test_listado_que_diverge_no_pedido_ou_no_retorno_nao_prova(
    cliente, tenant_pronto, sefaz, modelo, campo, valor, parte
) -> None:
    """O pedido e o retorno do `procEvento` falam deste documento, deste ambiente, deste tipo e da mesma sequência."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, modelo)
    await documento.abrir("cancelamento", CANCELAR)
    await documento.v1("cancelamento", CANCELAR)
    await gravar("DELETE FROM nfe_eventos")
    await gravar("UPDATE fiscal_documents SET cancelado_em = NULL")
    sufixo = "MDFe" if modelo == "mdfe" else "CTe"
    chave = documento.doc["chave"]
    de_outro = chave[:-1] + ("1" if chave[-1] == "0" else "0")

    def troca(raiz) -> None:
        inf = f".//{{*}}{parte}{sufixo}/{{*}}infEvento/{{*}}"
        no = raiz.find(inf + (f"ch{sufixo}" if campo == "ch" else campo))
        no.text = valor or de_outro

    sefaz.troca_na_consulta = troca
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"
    assert await documento.estado() != "cancelado"
    sefaz.troca_na_consulta = None
    assert (await documento.reconsultar())["estado"] == "registrado"


async def test_evento_de_muitos_campos_fecha_pela_outra_idempotencia(
    cliente, tenant_pronto, sefaz
) -> None:
    """A inclusão de DF-e não se refaz a partir do XML: o evento igual, já registrado, deixa o pedido sem linha incerto."""
    documento = _Transporte(cliente, tenant_pronto, sefaz, "mdfe")
    await documento.abrir("inclusao_dfe", CORPO_DFE)
    outra = await documento.pedir("inclusao_dfe", CORPO_DFE, "evento-0002")
    assert outra.json()["estado"] == "registrado", outra.text
    assert (await documento.reconsultar())["estado"] == "situacao_incerta"


# ------------------------------------------------------------------ NFC-e


async def test_573_reposto_nao_esconde_o_reenvio_que_caiu(
    cliente, tenant_pronto, endpoints_65, sefaz_65, transporte_falso, sessao_db
) -> None:
    """O retorno do 573 fica guardado, e não é prova do registro: o reenvio que caiu depois dele ainda conta, e passada a
    janela ele segue dizendo que o cancelamento existe. O texto da `/v1` é outro: a linha dela não é a deste pedido."""
    cab = tenant_pronto["cabecalho"]
    ref, chave = await nfce._emitida(cliente, tenant_pronto)
    substituta = await nfce._gravar_substituta(sessao_db, chave)
    sefaz_65.cair = True
    pedido = nfce._pedido(substituta)
    assert (await nfce._pedir(cliente, tenant_pronto, ref, pedido)).status_code == 504
    await _sem_linha(pedido["idempotencia"])

    async def v1():
        return await cliente.post(
            f"/v1/nfce/{chave}/cancelamento-substituicao",
            json={**OUTRO_TEXTO, "chave_substituta": substituta},
            headers=cab,
        )

    async def reconsultar() -> tuple[str, str]:
        transporte_falso["impl"] = consulta
        rota = f"/v2/nfce/documentos/{ref}"
        lido = await cliente.post(
            f"{rota}/eventos/{pedido['idempotencia']}/reconsultar", headers=cab
        )
        assert lido.status_code == 200, lido.text
        return lido.json()["estado"], (await cliente.get(rota, headers=cab)).json()["estado"]

    digest = await sessao_db.scalar(
        select(FiscalDocument.xml_assinado).where(FiscalDocument.chave == chave)
    )
    digest = digest.split("<DigestValue>")[1].split("<")[0]

    async def consulta(**_) -> bytes:
        return situacao(chave, cstat="100", protocolo=prot_nfe(chave, digest))

    sefaz_65.cair, sefaz_65.cstat = False, "573"
    assert (await v1()).json()["cstat"] == "573"
    await envelhecer()
    sefaz_65.cair = True
    assert (await v1()).status_code == 504
    gravado = await linha(NfeEvento)
    assert (gravado.cstat, gravado.protocolo_evento) == ("573", None) and gravado.proc_evento
    assert await reconsultar() == ("situacao_incerta", "cancelamento_pendente")
    await envelhecer()
    assert await reconsultar() == ("situacao_incerta", "cancelamento_pendente")


# ------------------------------------------------------------------ NF3e


class _Autorizador(nf3e._Autorizador):
    """Cada evento registrado tem o próprio protocolo e a data do registro."""

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        resposta = await super().enviar(url=url, corpo=corpo, timeout_s=timeout_s)
        protocolo = str(int(nf3e_comum.PROTOCOLO_EVENTO) + len(self.chamadas))
        return resposta.replace(
            f"<nProt>{nf3e_comum.PROTOCOLO_EVENTO}<".encode(), f"<nProt>{protocolo}<".encode()
        ).replace(b"2026-12-10T11:00:00-03:00", _ha(0).encode())


class _NF3e:
    def __init__(self, cliente, tenant, autorizador) -> None:
        self.cliente, self.tenant, self.autorizador = cliente, tenant, autorizador
        self.referencia = ""
        self.sem_linha: list[str] = []

    async def abrir(
        self, tipo: str, idem: str, *, passa_o_tempo: bool = True, **dados: str
    ) -> None:
        self.autorizador.respostas["evento"] = TimeoutError("caiu")
        assert (await self.pedir(tipo, idem, **dados)).status_code == 504
        del self.autorizador.respostas["evento"]
        self.sem_linha.append(idem)
        await _sem_linha(*self.sem_linha, passa_o_tempo=passa_o_tempo)

    async def pedir(self, tipo: str, idem: str, **dados: str):
        return await nf3e._pedir(self.cliente, self.tenant, self.referencia, tipo, idem, **dados)

    async def v1(self, justificativa: str):
        chave = (await linha(FiscalDocument)).chave
        return await self.cliente.post(
            f"/v1/nf3e/{chave}/cancelar",
            json={"justificativa": justificativa},
            headers=self.tenant["cabecalho"],
        )

    async def reconsultar(self, idem: str) -> dict[str, Any]:
        resposta = await self.cliente.post(
            f"/v2/nf3e/documentos/{self.referencia}/eventos/{idem}/reconsultar",
            headers=self.tenant["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    async def listar(self, *, ha: int | None = None) -> None:
        """A consulta passa a listar os eventos registrados até aqui (`ha`: registrados tantos minutos atrás)."""
        async with obter_sessionmaker()() as sessao:
            provas = [
                "<procEventoNF3e" + prova.split("<procEventoNF3e", 1)[1]
                for prova in await sessao.scalars(select(NfeEvento.proc_evento))
            ]
        if ha is not None:
            provas = [re.sub("(?<=<dhRegEvento>)[^<]+", _ha(ha), prova) for prova in provas]
        eventos = "".join(f'<procEventoNF3e versao="1.00">{p}</procEventoNF3e>' for p in provas)
        self.autorizador.respostas["consulta"] = lambda c: nf3e_comum.ret_cons_sit(
            c, eventos=eventos
        )


@pytest.fixture
async def nota(cliente, tenant_pronto, sessao_db, app_teste):
    sessao_db.add_all(nf3e_comum.endpoints())
    await sessao_db.commit()
    autorizador = _Autorizador(
        recepcao=lambda chave: nf3e_comum.ret_nf3e(chave),
        consulta=lambda chave: nf3e_comum.ret_cons_sit(chave),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: autorizador
    aberta = _NF3e(cliente, tenant_pronto, autorizador)
    aberta.referencia = await nf3e._autorizada(cliente, tenant_pronto)
    return aberta


@pytest.mark.parametrize("cai", [False, True], ids=["registra", "cai"])
async def test_nf3e_cancelamento_da_v1_em_voo_nao_deixa_dar_o_pedido_por_ausente(nota, cai) -> None:
    await nota.abrir("cancelamento", "evento-0001", **CANCELAR)
    lidos: list[str] = []

    async def no_meio(chave: str) -> bytes:
        lidos.append((await nota.reconsultar("evento-0001"))["estado"])
        if cai:
            raise TimeoutError("caiu")
        return nf3e_comum.ret_evento(chave)

    nota.autorizador.respostas["evento"] = no_meio
    assert (await nota.v1(OUTRO_TEXTO["justificativa"])).status_code == (504 if cai else 200)
    assert lidos == ["situacao_incerta"]


async def test_nf3e_cancelamento_registrado_que_reproduz_o_pedido_o_fecha(nota) -> None:
    await nota.abrir("cancelamento", "evento-0001", **CANCELAR)
    assert (await nota.v1(JUSTIFICATIVA)).status_code == 200
    await nota.listar()
    lido = await nota.reconsultar("evento-0001")
    assert (lido["estado"], lido["prova_evento"]["tpEvento"]) == ("registrado", "110111"), lido
    assert (await linha(DocumentoV2)).estado == "cancelado"


@pytest.mark.parametrize("n_pag", [{}, {"nPag": "1"}, {"nPag": "2"}], ids=["sem", "um", "dois"])
async def test_nf3e_vinculacao_de_outro_conteudo_deixa_incerto_e_outra_idempotencia_resolve(
    nota, n_pag
) -> None:
    pagamento = {**nf3e.PAGAMENTO, **n_pag}
    outro = {**pagamento, "idTransacao": "E1234567820261210PIX0002"}
    primeira = await nota.pedir("vinculacao_pagamento", "vincula-0001", **outro)
    assert primeira.json()["estado"] == "registrado", primeira.text
    await nota.abrir("vinculacao_pagamento", "vincula-0002", **pagamento)
    await nota.listar()
    assert (await nota.reconsultar("vincula-0002"))["estado"] == "situacao_incerta"

    de_novo = await nota.pedir("vinculacao_pagamento", "vincula-0003", **pagamento)
    assert (de_novo.status_code, de_novo.json()["estado"]) == (201, "registrado"), de_novo.text
    assert de_novo.json()["sequencia"] == 2
    await nota.listar()
    lido = await nota.reconsultar("vincula-0002")
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 2), lido


async def test_nf3e_vinculacao_posterior_de_outro_conteudo_nao_fecha_o_pedido(nota) -> None:
    """Ser de depois do pedido não basta: a de outro pagamento é pulada, e a do pedido, na sequência seguinte, o fecha."""
    await nota.abrir("vinculacao_pagamento", "vincula-0001", **nf3e.PAGAMENTO)
    outro = {**nf3e.PAGAMENTO, "idTransacao": "E1234567820261210PIX0002"}
    alheia = await nota.pedir("vinculacao_pagamento", "vincula-0002", **outro)
    assert (alheia.json()["estado"], alheia.json()["sequencia"]) == ("registrado", 1), alheia.text
    await nota.listar()
    lido = await nota.reconsultar("vincula-0001")
    assert (lido["estado"], lido["prova_evento"]["nProt"]) == ("situacao_incerta", None), lido

    de_novo = await nota.pedir("vinculacao_pagamento", "vincula-0003", **nf3e.PAGAMENTO)
    assert (de_novo.json()["estado"], de_novo.json()["sequencia"]) == ("registrado", 2)
    await nota.listar()
    lido = await nota.reconsultar("vincula-0001")
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 2), lido


async def test_nf3e_cancelamento_da_vinculacao_reproduz_o_pedido_pelo_protocolo_dela(nota) -> None:
    await nota.pedir("vinculacao_pagamento", "vincula-0001", **nf3e.PAGAMENTO)
    dados = {"idempotencia_vinculacao": "vincula-0001"}
    await nota.abrir("cancelamento_vinculacao", "desfaz-0001", **dados)
    de_novo = await nota.pedir("cancelamento_vinculacao", "desfaz-0002", **dados)
    assert de_novo.json()["estado"] == "registrado", de_novo.text
    await nota.listar()
    lido = await nota.reconsultar("desfaz-0001")
    assert (lido["estado"], lido["prova_evento"]["tpEvento"]) == ("registrado", "110301"), lido


async def test_nf3e_vinculacao_cancelada_nao_prova_a_nova(nota) -> None:
    """Vincula, cancela a vinculação e vincula de novo, que não saiu. Pedida de novo, a segunda fecha o pedido antigo."""
    await nota.pedir("vinculacao_pagamento", "vincula-0001", **nf3e.PAGAMENTO)
    desfeita = await nota.pedir(
        "cancelamento_vinculacao", "desfaz-0001", idempotencia_vinculacao="vincula-0001"
    )
    assert desfeita.json()["estado"] == "registrado", desfeita.text
    await nota.abrir("vinculacao_pagamento", "vincula-0002", **nf3e.PAGAMENTO)
    await nota.listar()
    lido = await nota.reconsultar("vincula-0002")
    assert (lido["estado"], lido["prova_evento"]["nProt"]) == ("situacao_incerta", None), lido

    de_novo = await nota.pedir("vinculacao_pagamento", "vincula-0003", **nf3e.PAGAMENTO)
    assert (de_novo.json()["estado"], de_novo.json()["sequencia"]) == ("registrado", 2)
    await nota.listar()
    lido = await nota.reconsultar("vincula-0002")
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 2), lido


async def test_nf3e_vinculacao_posterior_ao_pedido_e_ja_cancelada_tambem_nao_o_prova(nota) -> None:
    await nota.abrir("vinculacao_pagamento", "vincula-0001", **nf3e.PAGAMENTO)
    await nota.pedir("vinculacao_pagamento", "vincula-0002", **nf3e.PAGAMENTO)
    await nota.pedir(
        "cancelamento_vinculacao", "desfaz-0001", idempotencia_vinculacao="vincula-0002"
    )
    await nota.listar()
    assert (await nota.reconsultar("vincula-0001"))["estado"] == "situacao_incerta"


@pytest.mark.parametrize(("ha", "estado"), [(30, "situacao_incerta"), (5, "registrado")])
@pytest.mark.parametrize("linha_daqui", [False, True], ids=["sem-linha", "outra-tentativa"])
async def test_nf3e_vinculacao_de_fora_vale_pela_data_do_registro(
    nota, ha, estado, linha_daqui
) -> None:
    """Nem a gravação pela consulta nem o envio daqui de outro conteúdo, na mesma sequência, datam o evento de fora."""
    await nota.pedir("vinculacao_pagamento", "vincula-0001", **nf3e.PAGAMENTO)
    await nota.listar(ha=ha)
    await gravar("DELETE FROM eventos_v2")
    await gravar("DELETE FROM nfe_eventos")
    await nota.abrir("vinculacao_pagamento", "vincula-0002", **nf3e.PAGAMENTO)
    if linha_daqui:
        nota.autorizador.respostas["evento"] = TimeoutError("caiu")
        outro = {**nf3e.PAGAMENTO, "idTransacao": "E1234567820261210PIX0002"}
        caiu = await nota.pedir("vinculacao_pagamento", "vincula-0003", **outro)
        assert caiu.status_code == 504
    assert (await nota.reconsultar("vincula-0002"))["estado"] == estado


@pytest.mark.parametrize(
    ("tipo", "dados"),
    [("cancelamento", CANCELAR), ("vinculacao_pagamento", nf3e.PAGAMENTO)],
    ids=["cancelamento", "vinculacao"],
)
async def test_nf3e_pedido_recente_nao_fecha_com_o_evento_de_outro_envio(nota, tipo, dados) -> None:
    await nota.abrir(tipo, "evento-0001", passa_o_tempo=False, **dados)
    if tipo == "cancelamento":
        assert (await nota.v1(JUSTIFICATIVA)).status_code == 200
    else:
        assert (await nota.pedir(tipo, "evento-0002", **dados)).status_code == 201
    await nota.listar()
    assert (await nota.reconsultar("evento-0001"))["estado"] == "situacao_incerta"
    await envelhecer()
    assert (await nota.reconsultar("evento-0001"))["estado"] == "registrado"


async def test_nf3e_reconsulta_do_pedido_sem_linha_espera_a_trava_do_evento(nota) -> None:
    """Quem envia pela `/v1` grava a intenção sob a trava do evento: a reconsulta sem linha também a espera."""
    await nota.abrir("cancelamento", "evento-0001", **CANCELAR)
    documento = await linha(FiscalDocument)
    async with obter_sessionmaker()() as dono:
        await travar(dono, documento.tenant_id, f"evento:nf3e:{documento.chave}:110111")
        tarefa = asyncio.create_task(nota.reconsultar("evento-0001"))
        await asyncio.sleep(1.5)
        esperando = not tarefa.done()
        await dono.rollback()
    assert (await tarefa)["estado"] == "nao_registrado"
    assert esperando


# ------------------------------------------------------------------ NFCom (e NFAg, NFGás e BP-e, na mesma função)


@pytest.mark.parametrize("modelo", ["nfcom", "nfag", "nfgas", "bpe"])
async def test_vinculacao_cancelada_nao_responde_pela_nova(
    cliente, tenant_pronto, rede, modelo
) -> None:
    """Vincula, cancela a vinculação e vincula de novo: vai outro evento. Se ele não saiu, o pedido não é dado por
    registrado com a vinculação cancelada."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    pagamento = {**nf3e.PAGAMENTO, "nPag": "1"}
    feita = await documento.pedir("vinculacao_pagamento", pagamento, "vincula-0001")
    assert feita.status_code == 201, feita.text
    aponta = (
        {"nProtVincPgto": feita.json()["prova_evento"]["nProt"]}
        if modelo == "bpe"
        else {"idempotencia_vinculacao": "vincula-0001"}
    )
    desfeita = await documento.pedir("cancelamento_vinculacao", aponta, "desfaz-0001")
    assert desfeita.json()["estado"] == "registrado", desfeita.text
    rede.cai = True
    caiu = await documento.pedir("vinculacao_pagamento", pagamento, "vincula-0002")
    assert caiu.status_code == 504, caiu.text
    rede.cai = False
    await _sem_linha("vincula-0002")
    await documento.reconsultar()
    async with obter_sessionmaker()() as sessao:
        pedido = await sessao.scalar(
            select(EventoV2).where(EventoV2.idempotencia == "vincula-0002")
        )
        assert pedido.estado != "registrado" and pedido.nfe_evento_id is None

    nova = await documento.pedir("vinculacao_pagamento", pagamento, "vincula-0003")
    assert (nova.json()["estado"], nova.json()["sequencia"]) == ("registrado", 2), nova.text


async def _outro_recente(documento: _Documento, rede) -> None:
    rede.cai = True
    outro = {**nf3e.PAGAMENTO, "idTransacao": "E1234567820261210PIX0002"}
    await documento.pedir("vinculacao_pagamento", outro, "vincula-0002")
    rede.cai = False
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '1 hour'")


async def _outro_em_631(documento: _Documento, rede) -> None:
    await _outro_recente(documento, rede)
    await envelhecer()
    await gravar("UPDATE nfe_eventos SET cstat = '631'")


async def _nada(documento: _Documento, rede) -> None:
    return None


@pytest.mark.parametrize(
    ("antes", "listado", "esperado"),
    [
        (_outro_recente, False, "situacao_incerta"),
        (_outro_em_631, False, "situacao_incerta"),
        (_nada, True, "situacao_incerta"),
        (_nada, False, "nao_registrado"),
    ],
    ids=["outro-envio-recente", "outro-em-631", "listado-sem-prova-aqui", "ausente"],
)
async def test_nfcom_vinculacao_sem_linha_segue_a_mesma_regra(
    cliente,
    tenant_pronto,
    rede,
    antes: Callable[..., Awaitable[None]],
    listado: bool,
    esperado: str,
) -> None:
    documento = _Documento(cliente, tenant_pronto, "nfcom")
    await documento.emitir()
    rede.cai = True
    await documento.pedir("vinculacao_pagamento", nf3e.PAGAMENTO, "vincula-0001")
    rede.cai = False
    await _sem_linha("vincula-0001")
    await antes(documento, rede)
    definicao = MODELOS[ModeloV2.NFCOM].evento("vinculacao_pagamento")
    async with obter_sessionmaker()() as sessao:
        await decidir_cancelamentos(
            sessao,
            (await sessao.scalars(select(Tenant))).one(),
            (await sessao.scalars(select(DocumentoV2))).one(),
            (await sessao.scalars(select(FiscalDocument))).one(),
            ausente=True,
            listados=[(str(definicao.codigo), 7)] if listado else [],
            limite=await limite_da_ausencia(sessao),
        )
        await sessao.commit()
        pedido = await sessao.scalar(
            select(EventoV2).where(EventoV2.idempotencia == "vincula-0001")
        )
        assert pedido.estado == esperado
