"""Apoio dos testes do contrato v2 de CT-e, CT-e OS, CT-e Simplificado e MDF-e: pedido, rota e autorizador falso."""

from __future__ import annotations

import asyncio
import base64
import gzip
import uuid
from collections import Counter
from typing import Any

from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import obter_sessionmaker
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import func, select, text

from tests.contrato_v2_comum import envelhecer_envios
from tests.test_transportes_repeticao import ROTAS, _linha

#: Modelo do v2 → a rota v1 de onde sai o corpo válido.
DA_V1 = {"cte": "cte", "cteos": "cte-os", "cte-simplificado": "cte-simplificado", "mdfe": "mdfe"}
MODELOS = tuple(DA_V1)
CODIGO = {"cte": "57", "cteos": "67", "cte-simplificado": "57", "mdfe": "58"}
JUSTIFICATIVA = "Cancelado a pedido do tomador do servico"
NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"


def referencia() -> str:
    return uuid.uuid4().hex


def pedido(modelo: str, **extra: Any) -> dict[str, Any]:
    corpo = ROTAS[DA_V1[modelo]].corpo()
    for campo in ("numero", "chave", "ambiente"):
        corpo.pop(campo, None)
    return {
        **corpo,
        "referencia": referencia(),
        "ambiente": "homologacao",
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        **extra,
    }


def cab(tenant_pronto: dict[str, Any], corpo: dict[str, Any]) -> dict[str, str]:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": corpo["referencia"]}


class Autorizador:
    """Responde pelo que recebe (a chave é do serviço, o teste não a escolhe) e conta cada envio por tipo.

    A base é o simulador do v2; daqui saem os desvios: outro `cStat`, queda, SOAP Fault, prova de outra chave, eventos
    na consulta.
    """

    def __init__(self) -> None:
        self.envios: Counter[str] = Counter()
        self.cstat = "100"
        self.motivo = "resposta do teste"
        self.com_protocolo = True
        self.cai = False
        self.fault = False
        self.cstat_evento = "135"
        self.prova_do_evento = True
        self.cai_no_evento = False
        self.fault_no_evento = False
        #: O autorizador processou o que recebeu? (a queda pode vir antes ou depois disso)
        self.processa = True
        self.documentos: dict[str, etree._Element] = {}
        self.eventos: list[tuple[etree._Element, etree._Element]] = []
        self.cai_na_consulta = False
        self.fault_na_consulta = False
        self.troca_na_consulta: Any = None
        self.espera: asyncio.Event | None = None
        #: Roda antes de o autorizador processar o pedido, e depois de processar mas antes de a resposta sair.
        self.durante: Any = None
        self.depois: Any = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        pedido = _fiscal(corpo)
        nome = etree.QName(pedido).localname
        tipo = (
            "evento"
            if nome.startswith("evento")
            else "consulta"
            if nome.startswith("cons")
            else "documento"
        )
        self.envios[tipo] += 1
        if self.espera is not None:
            await self.espera.wait()
        if self.durante is not None:
            await self.durante()
        base = await AutorizadorDeTransporteSimulado().enviar(
            url=url, corpo=corpo, timeout_s=timeout_s
        )
        resposta = etree.fromstring(base)
        resultado = getattr(self, f"_{tipo}")(pedido, resposta)
        if self.depois is not None:
            await self.depois()
        return etree.tostring(resultado)

    def _documento(self, pedido: etree._Element, resposta: etree._Element) -> etree._Element:
        if self.fault:
            return _fault()
        for tag, valor in (("cStat", self.cstat), ("xMotivo", self.motivo)):
            for no in resposta.iter(f"{{*}}{tag}"):
                no.text = valor
        protocolo = next(
            no for no in resposta.iter() if etree.QName(no).localname in ("protCTe", "protMDFe")
        )
        if self.processa and self.cstat in ("100", "150"):
            self.documentos[pedido[0].get("Id")[-44:]] = etree.fromstring(etree.tostring(protocolo))
        if not self.com_protocolo or self.cstat not in ("100", "150"):
            protocolo.getparent().remove(protocolo)
        if self.cai:
            raise ErroTransporte("sem resposta")
        return resposta

    def _evento(self, pedido: etree._Element, resposta: etree._Element) -> etree._Element:
        if self.fault_no_evento:
            return _fault()
        inf = next(resposta.iter("{*}infEvento"))
        inf.find("{*}cStat").text = self.cstat_evento
        if self.processa and self.cstat_evento in ("134", "135", "136"):
            self.eventos.append((pedido, etree.fromstring(etree.tostring(inf.getparent()))))
        if not self.prova_do_evento:
            for tag in ("nProt", "dhRegEvento"):
                inf.remove(inf.find(f"{{*}}{tag}"))
        if self.cai_no_evento:
            raise ErroTransporte("sem resposta")
        return resposta

    def _consulta(self, pedido: etree._Element, resposta: etree._Element) -> etree._Element:
        if self.cai_na_consulta:
            raise ErroTransporte("sem resposta")
        if self.fault_na_consulta:
            return _fault()
        raiz = next(n for n in resposta.iter() if "retConsSit" in str(n.tag))
        ns = etree.QName(raiz).namespace
        chave = next(n.text for n in pedido.iter() if "}ch" in str(n.tag))
        if chave in self.documentos:
            raiz.find("{*}cStat").text = "100"
            raiz.append(etree.fromstring(etree.tostring(self.documentos[chave])))
            sufixo = "MDFe" if "mdfe" in ns else "CTe"
            for evento, retorno in self.eventos:
                proc = etree.SubElement(
                    raiz, f"{{{ns}}}procEvento{sufixo}", versao=retorno.get("versao")
                )
                proc.append(etree.fromstring(etree.tostring(evento)))
                proc.append(etree.fromstring(etree.tostring(retorno)))
        if self.troca_na_consulta is not None:
            self.troca_na_consulta(raiz)
        return resposta


def _fiscal(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(f"{{{NS_SOAP}}}Body")[0]
    if len(dados):
        return etree.fromstring(etree.tostring(dados[0]))
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


def _fault() -> etree._Element:
    return etree.fromstring(
        f'<soap:Envelope xmlns:soap="{NS_SOAP}"><soap:Body><soap:Fault><soap:Code>'
        "<soap:Value>soap:Receiver</soap:Value></soap:Code><soap:Reason>"
        '<soap:Text xml:lang="pt">recusado no envelope</soap:Text></soap:Reason></soap:Fault>'
        "</soap:Body></soap:Envelope>"
    )


async def preparar(sessao_db, transporte_falso) -> Autorizador:
    """Endpoints da tabela oficial (recepção, evento e consulta dos três modelos) e o autorizador falso."""
    for rota in ROTAS.values():
        for linha in rota.endpoints():
            if linha.servico not in (
                ServicoSefaz.CTE_RECEPCAO_EVENTO,
                ServicoSefaz.CTE_CONSULTA_PROTOCOLO,
            ):
                sessao_db.add(linha)
    for modelo, evento, consulta in (
        ("57", ServicoSefaz.CTE_RECEPCAO_EVENTO, ServicoSefaz.CTE_CONSULTA_PROTOCOLO),
        ("67", ServicoSefaz.CTE_RECEPCAO_EVENTO, ServicoSefaz.CTE_CONSULTA_PROTOCOLO),
        ("58", ServicoSefaz.MDFE_RECEPCAO_EVENTO, ServicoSefaz.MDFE_CONSULTA_PROTOCOLO),
    ):
        for servico in (evento, consulta):
            sessao_db.add(_linha(modelo, servico, f"https://{modelo}.invalido/{servico}"))
    await sessao_db.commit()
    autorizador = Autorizador()
    transporte_falso["impl"] = autorizador
    return autorizador


#: Modelo do v2 → (modelo fiscal, serviço de recepção, método) na SVC-SP.
RECEPCAO_SVC = {
    "cte": ("57", ServicoSefaz.CTE_RECEPCAO_SINC, "CTeRecepcaoSincV4"),
    "cteos": ("67", ServicoSefaz.CTE_RECEPCAO_OS, "CTeRecepcaoOSV4"),
    "cte-simplificado": ("57", ServicoSefaz.CTE_RECEPCAO_SIMP, "CTeRecepcaoSimpV4"),
}


async def na_svc(
    sessao_db, transporte_falso, autorizador: Autorizador, modelo: str, situacao: str = "113"
) -> list[str]:
    """A SVC-SP cadastrada, com o status `situacao` (113 em operação, 114 fora). Devolve as URLs chamadas."""
    from tests.test_contingencia_cte import URL_SVSP, _linha_ws, ret_status

    codigo, servico, metodo = RECEPCAO_SVC[modelo]
    status = f"{URL_SVSP}CTeStatusServicoV4"
    sessao_db.add(_linha_ws(codigo, "SP", servico, URL_SVSP + metodo, "SVSP"))
    sessao_db.add(_linha_ws(codigo, "SP", ServicoSefaz.CTE_STATUS, status, "SVSP"))
    await sessao_db.commit()
    urls: list[str] = []

    async def roteado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        urls.append(url)
        if url == status:
            return ret_status(situacao)
        return await autorizador(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = roteado
    return urls


async def emitir(cliente, tenant_pronto, modelo: str, corpo: dict[str, Any]):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cab(tenant_pronto, corpo)
    )


async def autorizado(cliente, tenant_pronto, modelo: str, **extra: Any) -> dict[str, Any]:
    resposta = await emitir(cliente, tenant_pronto, modelo, pedido(modelo, **extra))
    assert resposta.status_code == 201, resposta.text
    assert resposta.json().get("estado") == "autorizado", resposta.text
    return resposta.json()


async def pedir(
    cliente, tenant_pronto, modelo: str, ref: str, tipo: str, dados: dict, idem="evento-0001"
):
    return await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/eventos",
        json={"tipo": tipo, "idempotencia": idem, "dados": dados},
        headers=tenant_pronto["cabecalho"],
    )


async def ler(cliente, tenant_pronto, caminho: str, metodo: str = "get"):
    return await getattr(cliente, metodo)(caminho, headers=tenant_pronto["cabecalho"])


async def contar(modelo: Any) -> int:
    async with obter_sessionmaker()() as sessao:
        return int(await sessao.scalar(select(func.count()).select_from(modelo)) or 0)


async def linha(modelo: Any) -> Any:
    """A única linha da tabela, lida em outra sessão."""
    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(modelo))).one()


async def gravar(comando: str) -> None:
    """O que outra requisição (ou uma queda) deixou no banco, direto por SQL."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(text(comando))
        await sessao.commit()


async def envelhecer() -> None:
    """O relógio passou: nenhuma transmissão original pode mais estar em andamento."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            text(
                "UPDATE documentos_v2 SET updated_at = updated_at - interval '11 minutes', "
                "created_at = created_at - interval '11 minutes'"
            )
        )
        await sessao.execute(
            text("UPDATE eventos_v2 SET created_at = created_at - interval '11 minutes'")
        )
        await envelhecer_envios(sessao)
        await sessao.commit()


__all__ = [
    "CODIGO",
    "JUSTIFICATIVA",
    "MODELOS",
    "Autorizador",
    "DocumentoV2",
    "EventoV2",
    "FiscalDocument",
    "NfeEvento",
    "autorizado",
    "cab",
    "contar",
    "emitir",
    "envelhecer",
    "gravar",
    "ler",
    "linha",
    "na_svc",
    "pedido",
    "pedir",
    "preparar",
    "referencia",
]
