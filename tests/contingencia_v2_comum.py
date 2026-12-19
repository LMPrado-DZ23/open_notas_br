"""Apoio dos testes da contingência pelo `/v2`: autorizador dublê, emissão, avisos e fila do worker."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contingencia import regularizacao_v2
from app.contrato_v2 import contingencia as contrato
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import (
    NS,
    NS_DSIG,
    cabecalho,
    evento_enviado,
    pedido,
    pedido_nfce,
    prot_nfe,
    resposta_homologacao,
    situacao,
)
from tests.nfe_comum import retorno_evento, retorno_nfe, retorno_stat

URL_NORMAL = "https://homologacao.sefaz.invalida/nfe/ws"
URL_NFCE = "https://homologacao.sefaz.invalida/nfce/ws"
URL_SVC = "https://hom.svc-rs.invalida/ws"
URL_AN = "https://hom.an.invalida/evento"
ENTRADA = {"dhCont": "2026-01-02T08:00:00-03:00", "xJust": "SEFAZ de origem fora do ar"}
CORPO_DO_AVISO = {"modelo", "referencia", "estado", "sequencia_aviso", "ocorrido_em"}


async def cadastrar_endpoints(sessao_db) -> None:
    """Os serviços que o `tenant_pronto` não cadastra: consulta, SVC-RS, Ambiente Nacional e NFC-e."""
    for modelo, uf, servico, url, autorizador in (
        ("55", "GO", ServicoSefaz.NFE_CONSULTA_PROTOCOLO, URL_NORMAL, "GO"),
        ("55", "GO", ServicoSefaz.NFE_AUTORIZACAO_SVC, URL_SVC, "SVC-RS"),
        ("55", "GO", ServicoSefaz.NFE_STATUS_SVC, URL_SVC, "SVC-RS"),
        ("55", "GO", ServicoSefaz.NFE_CONSULTA_PROTOCOLO_SVC, URL_SVC, "SVC-RS"),
        ("55", "GO", ServicoSefaz.NFE_RECEPCAO_EVENTO_SVC, URL_SVC, "SVC-RS"),
        ("55", "AN", ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_AN, "AN"),
        ("65", "GO", ServicoSefaz.NFE_AUTORIZACAO, URL_NFCE, "GO"),
        ("65", "GO", ServicoSefaz.NFE_CONSULTA_PROTOCOLO, URL_NFCE, "GO"),
        ("65", "GO", ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_NFCE, "GO"),
    ):
        sessao_db.add(
            WebserviceSefaz(
                uf=uf,
                modelo=modelo,
                ambiente="2",
                servico=servico,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/webServices.aspx",
                autorizador=autorizador,
            )
        )
    await sessao_db.commit()


def recusa(cstat: str, motivo: str = "Rejeicao do teste") -> Callable[[bytes], bytes]:
    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        return retorno_nfe(
            "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
            f'<protNFe versao="4.00"><infProt><chNFe>{chave}</chNFe><cStat>{cstat}</cStat>'
            f"<xMotivo>{motivo}</xMotivo></infProt></protNFe>"
        )

    return responder


def chave_de(corpo: bytes) -> str:
    raiz = etree.fromstring(corpo)
    inf = raiz.find(f".//{{{NS}}}infNFe")
    if inf is not None:
        return inf.attrib["Id"][3:]
    return raiz.findtext(f".//{{{NS}}}chNFe") or ""


def epec(cstat: str = "136", protocolo: str | None = "891260000000001"):
    def responder(corpo: bytes) -> bytes:
        return retorno_evento(
            chave=chave_de(corpo),
            tipo="110140",
            cstat=cstat,
            motivo="Retorno do EPEC",
            protocolo=str(protocolo),
        ).replace(b"<nProt>None</nProt>", b"")

    return responder


def cancelamento(corpo: bytes) -> bytes:
    """Qualquer evento registrado e vinculado (135), com protocolo."""
    raiz = etree.fromstring(corpo)
    return retorno_evento(chave=chave_de(corpo), tipo=raiz.findtext(f".//{{{NS}}}tpEvento") or "")


def status_107(_corpo: bytes) -> bytes:
    return retorno_stat("<tpAmb>2</tpAmb><cStat>107</cStat><xMotivo>Em Operacao</xMotivo>")


def cai(_corpo: bytes) -> bytes:
    raise TimeoutError("autorizador sem resposta")


class Autoridade:
    """Dublê das autoridades da NF-e e da NFC-e: cada serviço responde o que o teste mandar, e tudo é registrado."""

    def __init__(self) -> None:
        self.chamadas: list[tuple[str, str, str]] = []
        self.recebidas: dict[str, bytes] = {}
        self.envio: Callable[[bytes], bytes] = resposta_homologacao
        self.evento: Callable[[bytes], bytes] = epec()
        self.status: Callable[[bytes], bytes] = status_107
        self.consulta: Callable[[bytes], bytes] = self.pela_base
        self.eventos: list[bytes] = []

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        servico = next(
            nome
            for nome, marca in (
                ("status", b"<consStatServ"),
                ("consulta", b"<consSitNFe"),
                ("evento", b"<envEvento"),
                ("envio", b"<enviNFe"),
            )
            if marca in corpo
        )
        chave = chave_de(corpo)
        self.chamadas.append((servico, url, chave))
        if servico == "evento":
            self.eventos.append(corpo)
        return getattr(self, servico)(corpo)

    def pela_base(self, corpo: bytes) -> bytes:
        """A consulta de quem tem base: autorizada se recebeu (`recebidas`), senão 217."""
        chave = chave_de(corpo)
        if chave not in self.recebidas:
            return situacao(chave, cstat="217")
        digest = etree.fromstring(self.recebidas[chave]).findtext(f".//{{{NS_DSIG}}}DigestValue")
        return situacao(chave, protocolo=prot_nfe(chave, digest))

    def recebe_e_cai(self, corpo: bytes) -> bytes:
        self.recebidas[chave_de(corpo)] = corpo
        raise TimeoutError("a resposta se perdeu")

    def com_epec(self, corpo: bytes) -> bytes:
        """124 "EPEC Autorizado": a consulta lista o EPEC que a resposta perdida registrou (MOC 7.0 §3.3.16)."""
        chave = chave_de(corpo)
        retorno = etree.fromstring(epec()(self.eventos[-1])).find(f".//{{{NS}}}retEvento")
        texto = evento_enviado(self.eventos[-1]) + etree.tostring(retorno, encoding="unicode")
        return situacao(chave, cstat="124", eventos=(texto,))

    def quantas(self, servico: str) -> int:
        return sum(nome == servico for nome, _, _ in self.chamadas)


def corpo_em_contingencia(modelo: str, tp_emis: str, **extra: Any) -> dict:
    montar = pedido if modelo == "nfe" else pedido_nfce
    return montar(**{"ambiente": "homologacao", "tpEmis": tp_emis, **ENTRADA, **extra})


async def emitir(cliente, tenant: dict, modelo: str, corpo: dict):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def rota(cliente, tenant: dict, modelo: str, referencia: str, sufixo: str = "", **extra: Any):
    """GET para ler; POST quando o sufixo é uma ação."""
    caminho = f"/v2/{modelo}/documentos/{referencia}{sufixo}"
    if sufixo in ("/regularizar", "/reconsultar", "/eventos") or "json" in extra:
        return await cliente.post(caminho, headers=tenant["cabecalho"], **extra)
    return await cliente.get(caminho, headers=tenant["cabecalho"], **extra)


async def com_webhook(cliente, tenant: dict) -> None:
    resposta = await cliente.post(
        "/v1/me/webhook", json={"url": "https://cliente.invalid/h"}, headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text


async def avisos(sessao_db, referencia: str) -> list[tuple[str, str]]:
    """(tipo, estado) dos avisos da referência na ordem da sequência; confere o corpo mínimo (ONB-060)."""
    linhas = (await sessao_db.scalars(select(WebhookDelivery))).all()
    meus = sorted(
        (item for item in linhas if item.payload.get("referencia") == referencia),
        key=lambda item: item.payload["sequencia_aviso"],
    )
    assert [item.payload["sequencia_aviso"] for item in meus] == list(range(1, len(meus) + 1))
    for item in meus:
        if not item.tipo_evento.startswith("evento."):
            assert set(item.payload) == CORPO_DO_AVISO
    return [(item.tipo_evento, item.payload["estado"]) for item in meus]


def retransmissao_no_meio(monkeypatch) -> None:
    """Outra requisição começa a retransmitir a contingência entre a leitura do registro e a trava da chave dela."""
    original = contrato.travar

    async def travar(db, tenant_id, recurso: str) -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(DocumentoContingencia).values(status="sem_confirmacao"))
            await outra.commit()
        await original(db, tenant_id, recurso)

    monkeypatch.setattr(contrato, "travar", travar)


async def rodar_worker(implementacao, **extra: Any) -> dict[str, int]:
    """Uma rodada do worker do `/v2`, com sessão própria e o dublê no lugar do transporte do tenant."""

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await implementacao(url=url, corpo=corpo, timeout_s=timeout_s)

    async with obter_sessionmaker()() as sessao:
        return await regularizacao_v2.processar_pendentes(
            sessao, transporte_de=lambda _sessao, _tenant: Transporte(), **extra
        )
