"""mTLS de verdade nas rotas que falam com o autorizador — contra servidor HTTPS local que exige certificado.

O defeito que estes testes fecham: a dependência das rotas devolvia `TransporteHTTP()` cru, sem certificado de
cliente nem `action`. Os testes de rota sempre sobrescreveram a dependência com dublê, então nada acusava —
contra a SEFAZ real nenhuma chamada autenticaria.

Aqui a dependência **não** é sobrescrita na chamada que se mede. O servidor é TLS com `CERT_REQUIRED` e uma AC
gerada no teste; o que ele guarda é o que chegou pelo fio. Para cada família de rota (emissão e evento de NF-e,
DF-e, manifestação, eventos RTC, emissão e evento de CT-e, emissão e evento de MDF-e) prova-se:

(a) o transporte real montado pela dependência apresenta o certificado do tenant, e o servidor o recebe;
(b) a `action` SOAP chega com o valor do serviço chamado (SOAP 1.2: `action=` no `Content-Type`);
(c) sem certificado ativo a rota responde `CERTIFICADO_AUSENTE` e **nenhuma conexão** é aberta;
(d) o tenant A nunca usa o certificado do tenant B (e vice-versa).

Para eventos, o documento de base é emitido antes com dublê (é preparação, não o que se mede); a dependência
real entra só na chamada do evento.

Sem rede externa: tudo em `127.0.0.1`. Nenhum certificado real é lido.
"""

from __future__ import annotations

import logging
import ssl
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

import httpx
import pytest
from app.api.v1 import nfe_emissao
from app.certificates import service as certificados
from app.certificates.cofre import ErroCertificado
from app.core import servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import FalhaDaEmpresa
from app.core.resiliencia import registro_padrao
from app.core.servicos_soap import ServicoSoap
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.tenant import TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import transporte_tenant
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteHTTP
from app.nfe.transporte_tenant import TransporteDoTenant, transporte_do_tenant
from sqlalchemy import select, update

from tests import bpe_comum
from tests.cteos_comum import pedido as pedido_cteos
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.envelope_comum import conferir_envelope
from tests.mtls_local import CNPJ, SENHA, AcDeTeste, confiar_na_ac, confiar_no_cofre, iniciar
from tests.nfe_comum import tenant_com_escopo
from tests.test_mdfe_transmissao import payload as payload_mdfe
from tests.test_mdfe_transmissao import ret_mdfe
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_nfe_eventos_transmissao import CHAVE as CHAVE_NFE
from tests.test_nfe_eventos_transmissao import _documento as documento_nfe_autorizado
from tests.test_transporte_schemas import CHAVE_MDFE, cte

NS_CTE = "http://www.portalfiscal.inf.br/cte"
CHAVE_CTE = cte()["chave"]


# --------------------------------------------------------------------------------------------------
# Infraestrutura: AC, servidor, endpoints, tenants
# --------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def ac() -> AcDeTeste:
    return AcDeTeste()


@pytest.fixture(autouse=True)
def cofre_confia_na_ac(ac, monkeypatch):
    """Também nos testes sem servidor: o A1 de teste é emitido pela AC daqui (ADR 0040)."""
    confiar_no_cofre(monkeypatch, ac)


@pytest.fixture
def servidor(ac, tmp_path, monkeypatch):
    estado, servidor_http = iniciar(ac, tmp_path)
    confiar_na_ac(monkeypatch, ac)
    registro_padrao.resetar()
    yield estado
    servidor_http.shutdown()
    servidor_http.server_close()
    registro_padrao.resetar()


#: (modelo, UF, serviço) de cada linha da tabela oficial que as famílias usam — todas apontando para o servidor.
_LINHAS = [
    *(
        ("55", "GO", servico)
        for servico in (
            ServicoSefaz.NFE_AUTORIZACAO,
            ServicoSefaz.NFE_RECEPCAO_EVENTO,
            ServicoSefaz.NFE_STATUS,
            ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            ServicoSefaz.NFE_RET_AUTORIZACAO,
            ServicoSefaz.NFE_INUTILIZACAO,
        )
    ),
    ("55", "AN", ServicoSefaz.NFE_DISTRIBUICAO),
    # Manifestação do destinatário (cOrgao 90): Ambiente Nacional, não a UF da chave.
    ("55", "AN", ServicoSefaz.NFE_RECEPCAO_EVENTO),
    ("57", "GO", ServicoSefaz.CTE_RECEPCAO_SINC),
    ("57", "GO", ServicoSefaz.CTE_RECEPCAO_EVENTO),
    ("58", "GO", ServicoSefaz.MDFE_RECEPCAO_SINC),
    ("67", "GO", ServicoSefaz.CTE_RECEPCAO_OS),
    ("58", "GO", ServicoSefaz.MDFE_RECEPCAO_EVENTO),
    ("65", "GO", ServicoSefaz.NFE_CONSULTA_PROTOCOLO),
    ("57", "GO", ServicoSefaz.CTE_CONSULTA_PROTOCOLO),
    ("58", "GO", ServicoSefaz.MDFE_CONS_NAO_ENC),
    ("58", "GO", ServicoSefaz.MDFE_DISTRIBUICAO),
]


@pytest.fixture
async def endpoints(sessao_db, servidor, monkeypatch) -> None:
    from app.dce import servicos as dce_servicos

    # A DC-e não usa `webservices_sefaz` (autorizador nacional único): o endereço sai de `data/dce_servicos.json`.
    monkeypatch.setattr(
        dce_servicos, "url", lambda servico, *, tp_amb: servidor.url(f"ws/{servico}")
    )
    # Status da NFCom, da NFAg e da NFGás: o RS é atendido pela SVRS, a UF com fonte oficial nos três.
    nucleo = [(doc.perfil.modelo, "RS", doc.perfil.ws_status) for doc in DOCUMENTOS]
    nucleo.append(("63", "RS", ServicoSefaz.BPE_STATUS))  # BP-e: o RS também é atendido pela SVRS
    for modelo, uf, servico in (*_LINHAS, *nucleo):
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf=uf,
                ambiente="2",
                servico=servico,
                url=servidor.url(f"ws/{servico.value}"),
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    # Eventos da reforma (NT 2026.011, 2.1): a rota usa a linha da SVRS, não a da UF da chave.
    sessao_db.add(
        WebserviceSefaz(
            modelo="55",
            uf="RS",
            ambiente="2",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url=servidor.url(f"ws/{ServicoSefaz.NFE_RECEPCAO_EVENTO.value}"),
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()


async def _tenant(
    cliente, ac: AcDeTeste, *, apelido: str, dias: int = 30, cnpj: str = CNPJ
) -> dict:
    """Tenant com escopo de emissão e A1 assinado pela AC de teste (um par de chaves por tenant)."""
    dados = await tenant_com_escopo(cliente)
    pfx, der = ac.a1(apelido=apelido, dias=dias, cnpj=cnpj)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": apelido},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {**dados, "der": der, "id": uuid.UUID(dados["tenant"]["id"])}


class _Duble:
    """Transporte de preparação: só emite o documento de base dos eventos."""

    def __init__(self, resposta: bytes) -> None:
        self._resposta = resposta

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return self._resposta


async def _com_duble(app_teste, resposta: bytes, acao: Callable[[], Awaitable[None]]) -> None:
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _Duble(resposta)
    try:
        await acao()
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)


def _ret_cte_autorizado() -> bytes:
    return (
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<retCTe xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF>'
        "<verAplic>SVRS</verAplic><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
        '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{CHAVE_CTE}</chCTe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
        "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado</xMotivo></infProt></protCTe></retCTe>"
        "</soap:Body></soap:Envelope>"
    ).encode()


# --------------------------------------------------------------------------------------------------
# Famílias de rota
# --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Familia:
    nome: str
    servico: ServicoSefaz
    #: Entrada do registro de serviços: o envelope e a action que precisam chegar ao servidor.
    soap: ServicoSoap
    #: Prepara o que a rota precisa encontrar (documento de base), com dublê. Recebe (cliente, app, sessao, tenant).
    preparar: Callable[..., Awaitable[None]]
    #: A chamada medida, com a dependência real.
    chamar: Callable[..., Awaitable]
    #: Código com que a rota traduz o HTTP 500 do servidor (o `/v2` tem catálogo próprio de tempo esgotado).
    codigo_falha: str = "AUTORIZADOR_INACESSIVEL"


async def _nada(*_args) -> None:
    return None


async def _preparar_nfe_evento(cliente, app_teste, sessao_db, tenant) -> None:
    await documento_nfe_autorizado(sessao_db, tenant["id"])


async def _preparar_cte_evento(cliente, app_teste, sessao_db, tenant) -> None:
    async def emitir() -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(data_emissao="2026-11-26T12:00:00"),
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text

    await _com_duble(app_teste, _ret_cte_autorizado(), emitir)


async def _preparar_mdfe_evento(cliente, app_teste, sessao_db, tenant) -> None:
    async def emitir() -> None:
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload_mdfe(), headers=tenant["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text

    await _com_duble(app_teste, ret_mdfe(), emitir)


def _get(caminho: str, parametros: dict[str, str]):
    async def chamar(cliente, tenant):
        return await cliente.get(caminho, params=parametros, headers=tenant["cabecalho"])

    return chamar


def _post(caminho: str, corpo: Callable[[], dict], *, idempotente: bool = False):
    async def chamar(cliente, tenant):
        cabecalhos = dict(tenant["cabecalho"])
        if idempotente:
            cabecalhos["Idempotency-Key"] = f"mtls-{uuid.uuid4().hex[:16]}"
        return await cliente.post(caminho, json=corpo(), headers=cabecalhos)

    return chamar


FAMILIAS = [
    Familia(
        "nfe_emissao",
        ServicoSefaz.NFE_AUTORIZACAO,
        servicos_soap.NFE_AUTORIZACAO,
        _nada,
        _post("/v1/nfe/emitir", lambda: dict(PEDIDO), idempotente=True),
    ),
    Familia(
        "nfe_evento",
        ServicoSefaz.NFE_RECEPCAO_EVENTO,
        servicos_soap.NFE_RECEPCAO_EVENTO,
        _preparar_nfe_evento,
        _post(
            f"/v1/nfe/{CHAVE_NFE}/cancelar",
            lambda: {"justificativa": "Cliente desistiu da compra antes da entrega"},
        ),
    ),
    Familia(
        "dfe",
        ServicoSefaz.NFE_DISTRIBUICAO,
        servicos_soap.NFE_DISTRIBUICAO_DFE,
        _nada,
        _post("/v1/nfe/dfe/consultar", lambda: {"ult_nsu": "0"}),
    ),
    Familia(
        "manifestacao",
        ServicoSefaz.NFE_RECEPCAO_EVENTO,
        servicos_soap.NFE_RECEPCAO_EVENTO,
        _nada,
        _post(f"/v1/nfe/{CHAVE_NFE}/manifestar", lambda: {"tipo": "210210"}),
    ),
    Familia(
        "eventos_rtc",
        ServicoSefaz.NFE_RECEPCAO_EVENTO,
        servicos_soap.NFE_RECEPCAO_EVENTO,
        _nada,
        _post(f"/v1/nfe/{CHAVE_NFE}/eventos-rtc", lambda: {"tipo": "112110"}),
    ),
    Familia(
        "cte_emissao",
        ServicoSefaz.CTE_RECEPCAO_SINC,
        servicos_soap.CTE_RECEPCAO_SINC,
        _nada,
        _post("/v1/transportes/cte/emitir", lambda: cte(data_emissao="2026-11-26T12:00:00")),
    ),
    Familia(
        "cte_evento",
        ServicoSefaz.CTE_RECEPCAO_EVENTO,
        servicos_soap.CTE_RECEPCAO_EVENTO,
        _preparar_cte_evento,
        _post(
            f"/v1/transportes/cte/{CHAVE_CTE}/cancelar",
            lambda: {"justificativa": "erro de digitacao no valor da prestacao de servico"},
        ),
    ),
    Familia(
        "cteos_emissao",
        ServicoSefaz.CTE_RECEPCAO_OS,
        servicos_soap.CTE_RECEPCAO_OS,
        _nada,
        _post("/v1/transportes/cte-os/emitir", pedido_cteos),
    ),
    Familia(
        "mdfe_emissao",
        ServicoSefaz.MDFE_RECEPCAO_SINC,
        servicos_soap.MDFE_RECEPCAO_SINC,
        _nada,
        _post("/v1/transportes/mdfe/emitir", payload_mdfe),
    ),
    Familia(
        "mdfe_evento",
        ServicoSefaz.MDFE_RECEPCAO_EVENTO,
        servicos_soap.MDFE_RECEPCAO_EVENTO,
        _preparar_mdfe_evento,
        _post(
            f"/v1/transportes/mdfe/{CHAVE_MDFE}/cancelar",
            lambda: {"justificativa": "erro de digitacao no valor da carga"},
        ),
    ),
    Familia(
        "nfe_recibo",
        ServicoSefaz.NFE_RET_AUTORIZACAO,
        servicos_soap.NFE_RET_AUTORIZACAO,
        _nada,
        _post("/v1/nfe/recibos/123456789012345?uf=GO", lambda: {}),
    ),
    Familia(
        "nfe_inutilizacao",
        ServicoSefaz.NFE_INUTILIZACAO,
        servicos_soap.NFE_INUTILIZACAO,
        _nada,
        _post(
            "/v1/nfe/inutilizacao",
            lambda: {
                "uf": "GO",
                "ano": "26",
                "serie": 1,
                "numero_inicial": 10,
                "numero_final": 12,
                "justificativa": "Falha de energia durante a emissao",
            },
        ),
    ),
    Familia(
        "mdfe_nao_encerrados",
        ServicoSefaz.MDFE_CONS_NAO_ENC,
        servicos_soap.MDFE_CONS_NAO_ENC,
        _nada,
        _get("/v1/transportes/mdfe/nao-encerrados", {"uf": "GO", "ambiente": "2"}),
    ),
    Familia(
        "mdfe_distribuicao",
        ServicoSefaz.MDFE_DISTRIBUICAO,
        servicos_soap.MDFE_DISTRIBUICAO_DFE,
        _nada,
        _post("/v1/transportes/mdfe/distribuicao/consultar", lambda: {"uf": "GO"}),
    ),
]


# ---------------------------------------------------------------------------- contrato /v2 (homologação)
def _ret_v2_autorizado(corpo_enviado: bytes) -> bytes:
    """Autorização com prova completa para a chave e o digest do que foi enviado (mesmo formato do `/v2`)."""
    # Recebido agora: o prazo de 24 h do cancelamento conta daqui (não de uma data fixa).
    from lxml import etree

    from tests.contrato_v2_comum import DH as agora
    from tests.nfe_comum import retorno_nfe

    raiz = etree.fromstring(corpo_enviado)
    inf = raiz.find(".//{http://www.portalfiscal.inf.br/nfe}infNFe")
    assert inf is not None
    chave = inf.attrib["Id"][3:]
    digest = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
    return retorno_nfe(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f"<cUF>52</cUF><dhRecbto>{agora}</dhRecbto>"
        '<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>{agora}</dhRecbto>"
        f"<nProt>152260000000001</nProt><digVal>{digest}</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


class _DubleV2:
    """Dublê de preparação do `/v2`: responde pelo corpo enviado, ou cai (para deixar situação incerta)."""

    def __init__(self, *, autorizar: bool) -> None:
        self._autorizar = autorizar

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if not self._autorizar:
            raise ErroTransporte("sem resposta na preparação")
        return _ret_v2_autorizado(corpo)


async def _emitir_v2(cliente, tenant):
    from tests.contrato_v2_comum import cabecalho, pedido

    corpo = pedido(ambiente="homologacao")
    tenant["v2_ref"] = corpo["referencia"]
    return await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


def _preparar_v2(*, autorizar: bool):
    async def preparar(cliente, app_teste, sessao_db, tenant) -> None:
        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _DubleV2(
            autorizar=autorizar
        )
        try:
            resposta = await _emitir_v2(cliente, tenant)
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        assert resposta.status_code in (201, 504), resposta.text

    return preparar


async def _chamar_v2_emissao(cliente, tenant):
    return await _emitir_v2(cliente, tenant)


async def _chamar_v2_reconsulta(cliente, tenant):
    return await cliente.post(
        f"/v2/nfe/documentos/{tenant['v2_ref']}/reconsultar", headers=tenant["cabecalho"]
    )


async def _chamar_v2_evento(cliente, tenant):
    return await cliente.post(
        f"/v2/nfe/documentos/{tenant['v2_ref']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
        },
        headers=tenant["cabecalho"],
    )


FAMILIAS += [
    Familia(
        "v2_emissao",
        ServicoSefaz.NFE_AUTORIZACAO,
        servicos_soap.NFE_AUTORIZACAO,
        _nada,
        _chamar_v2_emissao,
        codigo_falha="AUTORIZADOR_TIMEOUT",
    ),
    Familia(
        "v2_reconsulta",
        ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        servicos_soap.NFE_CONSULTA_PROTOCOLO,
        _preparar_v2(autorizar=False),
        _chamar_v2_reconsulta,
    ),
    Familia(
        "v2_evento",
        ServicoSefaz.NFE_RECEPCAO_EVENTO,
        servicos_soap.NFE_RECEPCAO_EVENTO,
        _preparar_v2(autorizar=True),
        _chamar_v2_evento,
        codigo_falha="AUTORIZADOR_TIMEOUT",
    ),
]


async def _preparar_v2_evento_incerto(cliente, app_teste, sessao_db, tenant) -> None:
    """Documento autorizado e um cancelamento que saiu sem resposta (fica `situacao_incerta`)."""
    await _preparar_v2(autorizar=True)(cliente, app_teste, sessao_db, tenant)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _DubleV2(autorizar=False)
    tenant["v2_evento"] = uuid.uuid4().hex
    try:
        resposta = await cliente.post(
            f"/v2/nfe/documentos/{tenant['v2_ref']}/eventos",
            json={
                "tipo": "cancelamento",
                "idempotencia": tenant["v2_evento"],
                "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
            },
            headers=tenant["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
    assert resposta.status_code == 504, resposta.text


async def _chamar_v2_evento_reconsulta(cliente, tenant):
    return await cliente.post(
        f"/v2/nfe/documentos/{tenant['v2_ref']}/eventos/{tenant['v2_evento']}/reconsultar",
        headers=tenant["cabecalho"],
    )


async def _chamar_v2_inutilizacao(cliente, tenant):
    return await cliente.post(
        "/v2/nfe/inutilizacoes",
        json={
            "referencia": uuid.uuid4().hex,
            "ambiente": "homologacao",
            "uf": "GO",
            "serie": 9,
            "numero_inicial": 10,
            "numero_final": 11,
            "justificativa": "Numeracao pulada por falha no sistema do emissor",
            "ano": "26",
        },
        headers=tenant["cabecalho"],
    )


async def _chamar_v2_status(cliente, tenant):
    return await cliente.get(
        "/v2/nfe/status-servico", params={"uf": "GO"}, headers=tenant["cabecalho"]
    )


FAMILIAS += [
    Familia(
        "v2_evento_reconsulta",
        ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        servicos_soap.NFE_CONSULTA_PROTOCOLO,
        _preparar_v2_evento_incerto,
        _chamar_v2_evento_reconsulta,
    ),
    Familia(
        "v2_inutilizacao",
        ServicoSefaz.NFE_INUTILIZACAO,
        servicos_soap.NFE_INUTILIZACAO,
        _nada,
        _chamar_v2_inutilizacao,
        codigo_falha="AUTORIZADOR_TIMEOUT",
    ),
    Familia(
        "v2_status_servico",
        ServicoSefaz.NFE_STATUS,
        servicos_soap.NFE_STATUS,
        _nada,
        _chamar_v2_status,
    ),
]
_IDS = [familia.nome for familia in FAMILIAS]


def _conferir_resposta_de_falha_do_autorizador(resposta, familia: Familia) -> None:
    """O servidor responde 500: a rota tem de traduzir para erro catalogado, nunca 500 próprio."""
    assert resposta.status_code != 500, resposta.text
    assert resposta.json().get("codigo") == familia.codigo_falha, resposta.text


# --------------------------------------------------------------------------------------------------
# (a) + (b): certificado do tenant e action do serviço chegam ao servidor
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("familia", FAMILIAS, ids=_IDS)
async def test_rota_apresenta_certificado_do_tenant_e_action_do_servico(
    familia: Familia, cliente, app_teste, sessao_db, servidor, endpoints, ac
) -> None:
    tenant = await _tenant(cliente, ac, apelido="tenant-a")
    await familia.preparar(cliente, app_teste, sessao_db, tenant)
    assert nfe_emissao.obter_transporte not in app_teste.dependency_overrides

    resposta = await familia.chamar(cliente, tenant)

    assert servidor.pedidos, f"nada chegou ao servidor: {resposta.status_code} {resposta.text}"
    for pedido in servidor.pedidos:
        assert pedido.certificado_cliente == tenant["der"]
        assert pedido.acao == familia.soap.acao
        conferir_envelope(pedido.corpo, familia.soap)
        assert pedido.cabecalhos["Content-Type"].startswith("application/soap+xml")
        assert pedido.caminho == f"/ws/{familia.servico.value}"
    assert servidor.falhas_tls == []
    _conferir_resposta_de_falha_do_autorizador(resposta, familia)


def _dependencia(nome: str):
    from app.api.v1 import nfe_dfe, nfe_eventos_rtc, nfe_manifestacao, transportes_mdfe_dfe

    return {
        "emissao": nfe_emissao.obter_transporte,
        "dfe": nfe_dfe.obter_transporte,
        "rtc": nfe_eventos_rtc.obter_transporte,
        "manifestacao": nfe_manifestacao.obter_transporte,
        "mdfe_dfe": transportes_mdfe_dfe.obter_transporte,
    }[nome]


@pytest.mark.parametrize(
    ("dependencia", "caminho", "corpo"),
    [
        ("emissao", "/v1/nfe/emitir", lambda: dict(PEDIDO)),
        (
            "emissao",
            "/v1/nfce/emitir",
            lambda: {
                **PEDIDO,
                "modelo": "65",
                "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
                "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
            },
        ),
        ("emissao", "/v1/transportes/cte/emitir", lambda: cte(data_emissao="2026-11-26T12:00:00")),
        ("dfe", "/v1/nfe/dfe/consultar", lambda: {"ult_nsu": "0"}),
        ("rtc", f"/v1/nfe/{CHAVE_NFE}/eventos-rtc", lambda: {"tipo": "112110"}),
        ("manifestacao", f"/v1/nfe/{CHAVE_NFE}/manifestar", lambda: {"tipo": "210210"}),
        ("mdfe_dfe", "/v1/transportes/mdfe/distribuicao/consultar", lambda: {"uf": "GO"}),
    ],
    ids=["nfe", "nfce", "cte", "dfe", "rtc", "manifestacao", "mdfe_dfe"],
)
async def test_rota_ainda_recusa_sem_certificado_com_transporte_substituido(
    dependencia, caminho, corpo, cliente, app_teste, servidor, endpoints
) -> None:
    """Defesa em profundidade: com a dependência substituída (dublê, ou A1 desativado entre a abertura do
    transporte e a assinatura), a própria rota continua recusando com `CERTIFICADO_AUSENTE`."""
    dados = await tenant_com_escopo(cliente)
    app_teste.dependency_overrides[_dependencia(dependencia)] = lambda: _Duble(b"")
    try:
        resposta = await cliente.post(
            caminho,
            json=corpo(),
            headers={**dados["cabecalho"], "Idempotency-Key": f"defesa-{uuid.uuid4().hex[:12]}"},
        )
    finally:
        app_teste.dependency_overrides.pop(_dependencia(dependencia), None)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert servidor.conexoes == 0


# --------------------------------------------------------------------------------------------------
# (c): sem certificado ativo → erro estável e nenhuma conexão
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("familia", FAMILIAS, ids=_IDS)
async def test_sem_certificado_ativo_erro_estavel_sem_conexao(
    familia: Familia, cliente, app_teste, sessao_db, servidor, endpoints, ac
) -> None:
    tenant = await _tenant(cliente, ac, apelido="tenant-sem")
    await familia.preparar(cliente, app_teste, sessao_db, tenant)
    await sessao_db.execute(
        update(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant["id"])
        .values(ativo=False)
    )
    await sessao_db.commit()

    resposta = await familia.chamar(cliente, tenant)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert servidor.conexoes == 0
    assert servidor.pedidos == []


# --------------------------------------------------------------------------------------------------
# (d): isolamento — A nunca usa o certificado de B
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("familia", FAMILIAS, ids=_IDS)
async def test_tenant_a_nunca_usa_o_certificado_do_tenant_b(
    familia: Familia, cliente, app_teste, sessao_db, servidor, endpoints, ac
) -> None:
    tenant_a = await _tenant(cliente, ac, apelido="tenant-a")
    # B é cadastrado **depois**: se a escolha fosse "o certificado mais recente", A sairia com o de B.
    tenant_b = await _tenant(cliente, ac, apelido="tenant-b")
    assert tenant_a["der"] != tenant_b["der"]
    await familia.preparar(cliente, app_teste, sessao_db, tenant_a)
    await familia.preparar(cliente, app_teste, sessao_db, tenant_b)

    await familia.chamar(cliente, tenant_a)
    vistos_a = {pedido.certificado_cliente for pedido in servidor.pedidos}
    servidor.pedidos.clear()
    await familia.chamar(cliente, tenant_b)
    vistos_b = {pedido.certificado_cliente for pedido in servidor.pedidos}

    assert vistos_a == {tenant_a["der"]}
    assert vistos_b == {tenant_b["der"]}


# --------------------------------------------------------------------------------------------------
# Regras de segurança do ponto único
# --------------------------------------------------------------------------------------------------
async def test_certificado_vencido_e_erro_estavel_antes_de_conectar(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    tenant = await _tenant(cliente, ac, apelido="vencido", dias=0)

    resposta = await FAMILIAS[0].chamar(cliente, tenant)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CERTIFICADO_VENCIDO"
    assert servidor.conexoes == 0
    usos = (
        await sessao_db.scalars(
            select(CertificadoUso).where(CertificadoUso.tenant_id == tenant["id"])
        )
    ).all()
    # A abertura que falhou não vai ao banco: a requisição faz rollback ao responder o erro.
    assert all(uso.sucesso is False for uso in usos)


async def test_certificado_de_outro_cnpj_e_recusado_antes_de_conectar(
    cliente, servidor, endpoints, ac
) -> None:
    """O A1 do tenant é de outro CNPJ que o emitente do pedido: recusa estável, nada sai pela rede."""
    tenant = await _tenant(cliente, ac, apelido="outro-cnpj", cnpj="11444777000161")

    resposta = await FAMILIAS[0].chamar(cliente, tenant)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "não pertence ao CNPJ do emitente" in resposta.json()["detail"]
    assert servidor.pedidos == []


async def test_uso_do_certificado_fica_registrado_com_a_operacao(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    """Com resposta válida a rota faz commit, e a linha de uso da abertura para transporte fica no banco."""
    tenant = await _tenant(cliente, ac, apelido="uso")
    servidor.status_resposta = 200
    servidor.corpo_resposta = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        b'<retDistDFeInt xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.01"><tpAmb>2</tpAmb>'
        b"<verAplic>AN</verAplic><cStat>137</cStat><xMotivo>Nenhum documento localizado</xMotivo>"
        b"<dhResp>2026-12-03T10:00:00-03:00</dhResp><ultNSU>000000000000000</ultNSU>"
        b"<maxNSU>000000000000000</maxNSU></retDistDFeInt></soap:Body></soap:Envelope>"
    )

    resposta = await FAMILIAS[2].chamar(cliente, tenant)

    assert resposta.status_code == 200, resposta.text

    operacoes = set(
        (
            await sessao_db.scalars(
                select(CertificadoUso.operacao).where(
                    CertificadoUso.tenant_id == tenant["id"], CertificadoUso.sucesso.is_(True)
                )
            )
        ).all()
    )
    assert "consulta_dfe" in operacoes


async def test_chave_privada_nunca_em_log_nem_resposta(
    cliente, servidor, endpoints, ac, caplog
) -> None:
    tenant = await _tenant(cliente, ac, apelido="segredo")
    caplog.set_level(logging.DEBUG)

    resposta = await FAMILIAS[0].chamar(cliente, tenant)

    assert servidor.pedidos
    for texto in (caplog.text, resposta.text):
        assert "PRIVATE KEY" not in texto
        assert "BEGIN CERTIFICATE" not in texto


async def test_servidor_recusa_cliente_sem_certificado_e_rota_responde_504(
    cliente, servidor, endpoints, ac, monkeypatch
) -> None:
    """Contraprova do servidor: transporte sem certificado de cliente (o defeito antigo) não passa do TLS."""
    tenant = await _tenant(cliente, ac, apelido="sem-mtls")

    async def transporte_sem_certificado(*_args, **_kwargs) -> TransporteHTTP:
        import ssl

        from app.certificates import cofre

        contexto = ssl.create_default_context()
        cofre._carregar_raizes_do_sistema(contexto)
        return TransporteHTTP(ssl_context=contexto)

    monkeypatch.setattr(transporte_tenant, "transporte_do_tenant", transporte_sem_certificado)

    resposta = await FAMILIAS[0].chamar(cliente, tenant)

    assert servidor.conexoes >= 1
    assert servidor.pedidos == []
    assert servidor.falhas_tls
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


# --------------------------------------------------------------------------------------------------
# Ponto único e action por chamada, sem rota
# --------------------------------------------------------------------------------------------------
async def test_ponto_unico_sem_certificado_levanta_certificado_ausente(
    sessao_db, tenant_id
) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        await transporte_do_tenant(sessao_db, tenant_id)
    assert erro.value.codigo == CodigoErro.CERTIFICADO_AUSENTE


async def test_ponto_unico_vencido_levanta_certificado_vencido(sessao_db, tenant_id, ac) -> None:
    pfx, _der = ac.a1(apelido="vencido", dias=0)
    await certificados.registrar(
        sessao_db, tenant_id, apelido="vencido", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()

    with pytest.raises(ErroCertificado) as erro:
        await transporte_do_tenant(sessao_db, tenant_id)

    assert erro.value.codigo == str(CodigoErro.CERTIFICADO_VENCIDO)
    assert "PRIVATE KEY" not in str(erro.value)
    uso = (await sessao_db.scalars(select(CertificadoUso))).one()
    assert (uso.operacao, uso.sucesso, uso.erro_tipo) == (
        "transmissao",
        False,
        "CertificadoExpirado",
    )


async def test_ponto_unico_mantem_verificacao_do_servidor_e_apaga_pem(
    sessao_db, tenant_id, ac, tmp_path, monkeypatch
) -> None:
    import ssl

    pasta = tmp_path / "tmp-pem"
    pasta.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta))
    pfx, _der = ac.a1(apelido="pem")
    await certificados.registrar(sessao_db, tenant_id, apelido="pem", pfx=pfx, senha=SENHA.decode())
    await sessao_db.commit()

    transporte = await transporte_do_tenant(sessao_db, tenant_id, operacao="teste")

    contexto = transporte._ssl_context
    assert isinstance(contexto, ssl.SSLContext)
    assert contexto.verify_mode == ssl.CERT_REQUIRED
    assert contexto.check_hostname is True
    assert list(pasta.iterdir()) == []
    uso = (await sessao_db.scalars(select(CertificadoUso))).one()
    assert (uso.operacao, uso.sucesso) == ("teste", True)


async def test_pem_temporario_some_mesmo_quando_o_contexto_falha(
    sessao_db, tenant_id, ac, tmp_path, monkeypatch
) -> None:
    import ssl

    pasta = tmp_path / "tmp-pem-erro"
    pasta.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(pasta))
    pfx, _der = ac.a1(apelido="pem-erro")
    await certificados.registrar(
        sessao_db, tenant_id, apelido="pem-erro", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()

    from app.certificates import cofre

    escrever = cofre._escrever_privado

    def escrever_e_recusar(caminho, conteudo) -> None:
        # Falha **depois** de o PEM existir em disco: é o caso em que a limpeza importa. Só no cofre — trocar
        # `ssl.SSLContext.load_cert_chain` inteiro derrubaria também a conexão do banco.
        escrever(caminho, conteudo)
        if caminho.name == "key.pem":
            raise ssl.SSLError("cadeia recusada")

    monkeypatch.setattr(cofre, "_escrever_privado", escrever_e_recusar)
    # `ssl.SSLError` é `OSError`: viraria "queda de rede" no `ClienteSefaz`. Sai como erro do certificado.
    with pytest.raises(ErroCertificado, match="não pôde ser carregado"):
        await transporte_do_tenant(sessao_db, tenant_id)
    assert list(pasta.iterdir()) == []


async def test_action_e_aplicada_por_chamada_no_mesmo_transporte(
    sessao_db, tenant_id, ac, servidor
) -> None:
    """Uma requisição pode falar com dois serviços (autorização e depois recibo): cada um com a sua action."""
    pfx, der = ac.a1(apelido="duas")
    await certificados.registrar(
        sessao_db, tenant_id, apelido="duas", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    transporte = await transporte_do_tenant(sessao_db, tenant_id)
    cliente = ClienteSefaz(transporte, timeout_s=5)

    # Entrada sintética em SOAP 1.1 (nenhum serviço do registro usa 1.1): prova o cabeçalho `SOAPAction`.
    servico_11 = replace(
        servicos_soap.NFE_STATUS,
        soap_versao="1.1",
        acao="http://exemplo.invalido/wsdl/Servico11/operacao",
    )
    for servico in (servicos_soap.NFE_AUTORIZACAO, servicos_soap.NFE_RET_AUTORIZACAO, servico_11):
        with pytest.raises(ErroTransporte, match="HTTP 500"):
            await cliente.chamar(
                url=servidor.url("ws/x"), xml_fiscal=b"<consReciNFe/>", servico=servico
            )

    assert [pedido.acao for pedido in servidor.pedidos] == [
        servicos_soap.NFE_AUTORIZACAO.acao,
        servicos_soap.NFE_RET_AUTORIZACAO.acao,
        "http://exemplo.invalido/wsdl/Servico11/operacao",
    ]
    assert servidor.pedidos[2].cabecalhos["Content-Type"].startswith("text/xml")
    assert b"http://schemas.xmlsoap.org/soap/envelope/" in servidor.pedidos[2].corpo
    assert {pedido.certificado_cliente for pedido in servidor.pedidos} == {der}
    # O transporte do tenant não foi mutado: cada chamada recebeu uma cópia.
    assert transporte._soap_action == ""


async def test_enviar_ao_servico_leva_action_e_versao_sem_cliente_sefaz(
    sessao_db, tenant_id, ac, servidor
) -> None:
    """Chamador que monta o envelope sozinho (recepção compactada) passa action e versão no transporte."""
    from app.nfe.transporte import enviar_ao_servico

    pfx, der = ac.a1(apelido="direto")
    await certificados.registrar(
        sessao_db, tenant_id, apelido="direto", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    transporte = await transporte_do_tenant(sessao_db, tenant_id)

    with pytest.raises(ErroTransporte, match="HTTP 500"):
        await enviar_ao_servico(
            transporte,
            url=servidor.url("ws/direto"),
            corpo=b"<soap:Envelope/>",
            timeout_s=5,
            soap_action=servicos_soap.CTE_RECEPCAO_SINC.acao,
            soap_versao="1.1",
        )

    (pedido,) = servidor.pedidos
    assert pedido.acao == servicos_soap.CTE_RECEPCAO_SINC.acao
    assert pedido.cabecalhos["Content-Type"].startswith("text/xml")
    assert pedido.certificado_cliente == der


async def test_enviar_ao_servico_com_duble_sem_para_servico() -> None:
    from app.nfe.transporte import enviar_ao_servico

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return corpo

    saida = await enviar_ao_servico(
        Duble(),
        url="https://x.invalido",
        corpo=b"<a/>",
        timeout_s=1,
        soap_action="x",
        soap_versao="1.2",
    )
    assert saida == b"<a/>"


async def test_duble_sem_para_servico_continua_valendo() -> None:
    """Dublê de teste que só tem `enviar` ignora a action: os testes existentes não precisam mudar."""
    from tests.nfe_comum import retorno_stat

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return retorno_stat("<cStat>107</cStat>")

    resposta = await ClienteSefaz(Duble()).chamar(
        url="https://exemplo.invalido/ws",
        xml_fiscal=b"<consStatServ/>",
        servico=servicos_soap.NFE_STATUS,
    )
    assert resposta.cstat == "107"


async def test_falha_de_conexao_do_httpx_vira_erro_de_transporte() -> None:
    """Porta fechada: o erro do `httpx` (recusa ou timeout de conexão, conforme o SO) não é `OSError`.

    Sem a tradução ele escapava do `ClienteSefaz` e a rota respondia 500 em vez de `AUTORIZADOR_INACESSIVEL`.
    """
    import socket

    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        porta = sonda.getsockname()[1]

    with pytest.raises(ErroTransporte, match="falha de conexão com o autorizador"):
        await TransporteHTTP().enviar(
            url=f"https://127.0.0.1:{porta}/ws", corpo=b"<x/>", timeout_s=2
        )


@pytest.mark.parametrize(
    ("erro", "da_empresa"),
    [
        (ssl.SSLError(1, "alerta do servidor"), True),
        (ssl.SSLCertVerificationError(1, "certificado do servidor"), False),
        (ConnectionResetError("conexão encerrada"), False),
        (TimeoutError("sem resposta"), False),
    ],
)
async def test_so_a_recusa_no_tls_fala_da_empresa(erro, da_empresa: bool) -> None:
    """Direto e embrulhado pelo `httpx`: o certificado do servidor e a queda são defeito do serviço."""

    class Direto:
        async def enviar(self, **_: object) -> bytes:
            raise erro

    with pytest.raises(ErroTransporte) as direto:
        await ClienteSefaz(Direto())._enviar(
            Direto(), "https://ws.invalido", b"<x/>", servicos_soap.NFE_STATUS, None
        )
    assert isinstance(direto.value, FalhaDaEmpresa) is da_empresa

    class ClienteHttp:
        async def post(self, *_args: object, **_kwargs: object) -> None:
            raise httpx.ConnectError("falhou") from erro

    with pytest.raises(ErroTransporte) as embrulhado:
        await TransporteHTTP(cliente=ClienteHttp()).enviar(
            url="https://ws.invalido", corpo=b"<x/>", timeout_s=2
        )
    assert isinstance(embrulhado.value, FalhaDaEmpresa) is da_empresa


def test_actions_de_nfe_conferem_com_as_fontes_registradas() -> None:
    """Nenhuma action inventada: a de cada serviço de NF-e está na seção `[SOAP_V4]` do ACBr; a de status, no WSDL
    oficial. A conferência completa do registro (namespace, elemento de dados, retorno) é `test_servicos_soap.py`."""
    import configparser
    from pathlib import Path

    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.optionxform = str  # type: ignore[assignment,method-assign]
    ini.read_string(
        Path("data/fontes/ACBrNFeServicos.ini").read_text(encoding="utf-8", errors="replace")
    )
    soap_v4 = ini["SOAP_V4"]
    assert soap_v4["NFeAutorizacao_4.00"] == servicos_soap.NFE_AUTORIZACAO.acao
    assert soap_v4["NFeRetAutorizacao_4.00"] == servicos_soap.NFE_RET_AUTORIZACAO.acao
    assert soap_v4["NfeInutilizacao_4.00"] == servicos_soap.NFE_INUTILIZACAO.acao
    assert soap_v4["NFeConsultaProtocolo_4.00"] == servicos_soap.NFE_CONSULTA_PROTOCOLO.acao
    assert soap_v4["NFeStatusServico_4.00"] == servicos_soap.NFE_STATUS.acao
    assert soap_v4["RecepcaoEvento_4.00"] == servicos_soap.NFE_RECEPCAO_EVENTO.acao
    wsdl = Path("tests/fixtures/wsdl/NfeStatusServico4_svrs_homolog.wsdl").read_text(
        encoding="utf-8"
    )
    assert f'soapAction="{servicos_soap.NFE_STATUS.acao}"' in wsdl


# --------------------------------------------------------------------------------------------------
# Abertura preguiçosa
# --------------------------------------------------------------------------------------------------
async def _usos(sessao_db, tenant_id) -> list[CertificadoUso]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.scalars(
                select(CertificadoUso).where(CertificadoUso.tenant_id == tenant_id)
            )
        ).all()
    )


async def test_replay_de_emissao_autorizada_sem_certificado_devolve_o_documento(
    cliente, app_teste, sessao_db, servidor, endpoints, ac
) -> None:
    """Repetir pedido já concluído devolve o resultado gravado: não depende de A1 nem toca o cofre."""
    from tests.nfe_comum import autorizar_enviado

    tenant = await _tenant(cliente, ac, apelido="replay")
    cabecalhos = {**tenant["cabecalho"], "Idempotency-Key": "replay-autorizada-01"}

    class Autoriza:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Autoriza()
    try:
        primeira = await cliente.post("/v1/nfe/emitir", json=dict(PEDIDO), headers=cabecalhos)
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
    assert primeira.status_code == 201, primeira.text
    await sessao_db.execute(
        update(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant["id"])
        .values(ativo=False)
    )
    await sessao_db.commit()
    usos_antes = len(await _usos(sessao_db, tenant["id"]))

    segunda = await cliente.post("/v1/nfe/emitir", json=dict(PEDIDO), headers=cabecalhos)

    assert segunda.status_code == 201, segunda.text
    assert segunda.json()["ja_existia"] is True
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert segunda.json()["protocolo"] == primeira.json()["protocolo"]
    assert len(await _usos(sessao_db, tenant["id"])) == usos_antes
    assert servidor.conexoes == 0


async def test_duas_chamadas_de_rede_abrem_o_certificado_uma_vez(
    sessao_db, tenant_id, ac, servidor
) -> None:
    pfx, der = ac.a1(apelido="uma-vez")
    await certificados.registrar(
        sessao_db, tenant_id, apelido="uma-vez", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    transporte = TransporteDoTenant(sessao_db, tenant_id)
    assert await _usos(sessao_db, tenant_id) == []  # criar não abre

    cliente = ClienteSefaz(transporte, timeout_s=5)
    for servico in (servicos_soap.NFE_AUTORIZACAO, servicos_soap.NFE_RET_AUTORIZACAO):
        with pytest.raises(ErroTransporte, match="HTTP 500"):
            await cliente.chamar(
                url=servidor.url("ws/x"), xml_fiscal=b"<consReciNFe/>", servico=servico
            )

    usos = await _usos(sessao_db, tenant_id)
    assert [(uso.operacao, uso.sucesso) for uso in usos] == [("transmissao", True)]
    assert [pedido.acao for pedido in servidor.pedidos] == [
        servicos_soap.NFE_AUTORIZACAO.acao,
        servicos_soap.NFE_RET_AUTORIZACAO.acao,
    ]
    assert {pedido.certificado_cliente for pedido in servidor.pedidos} == {der}


async def test_v2_simulacao_nao_abre_o_cofre_para_transmitir(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    """Ambiente `simulacao` fala com a SEFAZ em processo: nenhum mTLS, nenhum uso `transmissao`."""
    from tests.contrato_v2_comum import cabecalho, pedido

    tenant = await _tenant(cliente, ac, apelido="v2-simulacao")
    corpo = pedido(ambiente="simulacao")

    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["autoridade"] == "simulador"
    operacoes = {uso.operacao for uso in await _usos(sessao_db, tenant["id"])}
    assert "transmissao" not in operacoes
    assert servidor.conexoes == 0


async def test_v2_ambiente_real_exige_certificado_de_cliente(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    tenant = await _tenant(cliente, ac, apelido="v2-real")

    resposta = await _emitir_v2(cliente, tenant)

    assert resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT", resposta.text
    assert [pedido.certificado_cliente for pedido in servidor.pedidos] == [tenant["der"]]
    operacoes = {uso.operacao for uso in await _usos(sessao_db, tenant["id"])}
    assert "transmissao" in operacoes


# --------------------------------------------------------------------------------------------------
# CertificadoAmbiguo → erro estável do catálogo
# --------------------------------------------------------------------------------------------------
async def test_dois_certificados_ativos_viram_409_do_catalogo(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    tenant = await _tenant(cliente, ac, apelido="ambiguo-1")
    pfx, _der = ac.a1(apelido="ambiguo-2")
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "ambiguo-2"},
        headers=tenant["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    await sessao_db.execute(
        update(TenantCertificate)
        .where(TenantCertificate.tenant_id == tenant["id"])
        .values(ativo=True)
    )
    await sessao_db.commit()

    # Rota que assina (a própria rota pergunta pelo certificado) e rota que só transmite (abertura preguiçosa).
    emissao = await FAMILIAS[0].chamar(cliente, tenant)
    status = await cliente.get("/v1/nfe/status?uf=GO", headers=tenant["cabecalho"])

    for resposta in (emissao, status):
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AMBIGUO"
        assert "POST /v1/me/certificados" in resposta.json()["proxima_acao"]
    assert servidor.conexoes == 0


# --------------------------------------------------------------------------------------------------
# Trilha de uso do certificado: durável, independente da transação da rota
# --------------------------------------------------------------------------------------------------
_NS_NFE = "http://www.portalfiscal.inf.br/nfe"


def _soap(interno: bytes) -> bytes:
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno
        + b"</soap:Body></soap:Envelope>"
    )


def _sit(chave: str) -> bytes:
    from tests.test_nfce_consulta import resposta_situacao

    corpo = resposta_situacao(cstat="100", chave=chave)
    return _soap(corpo.split(b"?>", 1)[1])


_CHAVE_NFE_SIT = "5" * 44
_CHAVE_NFCE_SIT = "5" * 20 + "65" + "5" * 22

#: Rotas **de leitura** que falam com o autorizador pelo transporte do tenant (o inventário confere a lista).
LEITURAS = [
    (
        "nfe_status",
        "/nfe/status",
        "/v1/nfe/status?uf=GO",
        _soap(
            f'<retConsStatServ xmlns="{_NS_NFE}" versao="4.00"><tpAmb>2</tpAmb>'
            "<cStat>107</cStat><xMotivo>Servico em Operacao</xMotivo></retConsStatServ>".encode()
        ),
        200,
    ),
    (
        "nfe_situacao",
        "/nfe/{chave}/situacao",
        f"/v1/nfe/{_CHAVE_NFE_SIT}/situacao?uf=GO",
        _sit(_CHAVE_NFE_SIT),
        200,
    ),
    (
        "nfce_situacao",
        "/nfce/{chave}/situacao",
        f"/v1/nfce/{_CHAVE_NFCE_SIT}/situacao?uf=GO",
        _sit(_CHAVE_NFCE_SIT),
        200,
    ),
    (
        "v2_status_servico",
        "/{modelo}/status-servico",
        "/v2/nfe/status-servico?uf=GO",
        _soap(
            f'<retConsStatServ xmlns="{_NS_NFE}" versao="4.00"><tpAmb>2</tpAmb>'
            "<cStat>107</cStat><xMotivo>Servico em Operacao</xMotivo></retConsStatServ>".encode()
        ),
        200,
    ),
    (
        "transportes_consulta",
        "/transportes/consulta",
        f"/v1/transportes/consulta?documento=cte&chave={CHAVE_CTE}&uf=GO&ambiente=2",
        b"",
        None,
    ),
    (
        "mdfe_nao_encerrados",
        "/transportes/mdfe/nao-encerrados",
        "/v1/transportes/mdfe/nao-encerrados?uf=GO&ambiente=2",
        _soap(
            b'<retConsMDFeNaoEnc xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00">'
            b"<tpAmb>2</tpAmb><verAplic>RS</verAplic><cStat>112</cStat>"
            b"<xMotivo>Consulta MDF-e nao encerrados nao localizado</xMotivo><cUF>43</cUF>"
            b"</retConsMDFeNaoEnc>"
        ),
        200,
    ),
    (
        "v2_mdfe_nao_encerrados",
        "/mdfe/nao-encerrados",
        "/v2/mdfe/nao-encerrados?uf=GO&ambiente=homologacao",
        _soap(
            b'<retConsMDFeNaoEnc xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00">'
            b"<tpAmb>2</tpAmb><verAplic>RS</verAplic><cStat>112</cStat>"
            b"<xMotivo>Nenhum</xMotivo><cUF>43</cUF></retConsMDFeNaoEnc>"
        ),
        200,
    ),
    (
        "dce_status",
        "/dce/status",
        "/v1/dce/status?uf=PR",
        _soap(
            b'<retConsStatServDCe xmlns="http://www.portalfiscal.inf.br/dce" versao="1.00">'
            b"<tpAmb>2</tpAmb><verAplic>PR</verAplic><cStat>107</cStat>"
            b"<xMotivo>Servico em Operacao</xMotivo><cUF>41</cUF>"
            b"<dhRecbto>2026-12-15T10:00:05-03:00</dhRecbto></retConsStatServDCe>"
        ),
        200,
    ),
    *(
        (
            f"{doc.slug}_status",
            f"/{doc.slug}/status-servico",
            f"/v1/{doc.slug}/status-servico?uf=RS&ambiente=homologacao",
            doc.ret_status(),
            200,
        )
        for doc in DOCUMENTOS
    ),
    (
        "bpe_status",
        "/bpe/status",
        "/v1/bpe/status?uf=RS&ambiente=homologacao",
        bpe_comum.ret_status(),
        200,
    ),
]


async def _usos_duraveis(tenant_id) -> list[tuple[str, bool]]:
    """O que **outra** sessão enxerga: só o que foi de fato commitado."""
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as nova:
        linhas = await nova.execute(
            select(CertificadoUso.operacao, CertificadoUso.sucesso).where(
                CertificadoUso.tenant_id == tenant_id
            )
        )
        return [(operacao, sucesso) for operacao, sucesso in linhas]


def test_lista_de_leituras_cobre_o_inventario() -> None:
    from tests.test_transporte_inventario import CONHECIDAS, _dependencias, _rotas_do_app

    leituras = {
        rota.path
        for rota in _rotas_do_app()
        if rota.methods <= {"GET", "HEAD"}
        and any(funcao in CONHECIDAS for funcao in _dependencias(rota.dependant))
    }
    assert leituras == {caminho for _nome, caminho, *_ in LEITURAS}


@pytest.mark.parametrize(
    ("caminho_rota", "url", "corpo", "status"),
    [linha[1:] for linha in LEITURAS],
    ids=[linha[0] for linha in LEITURAS],
)
async def test_leitura_com_rede_deixa_uso_duravel(
    caminho_rota, url, corpo, status, cliente, servidor, endpoints, ac
) -> None:
    """(i) A rota de leitura não faz commit; mesmo assim o uso do A1 apresentado no mTLS fica gravado."""
    tenant = await _tenant(cliente, ac, apelido="leitura")
    servidor.status_resposta = 200 if corpo else 500
    servidor.corpo_resposta = corpo

    resposta = await cliente.get(url, headers=tenant["cabecalho"])

    if status is not None:
        assert resposta.status_code == status, resposta.text
    assert [pedido.certificado_cliente for pedido in servidor.pedidos][:1] == [tenant["der"]]
    usos = [uso for uso in await _usos_duraveis(tenant["id"]) if uso[0] != "assinatura"]
    assert len(usos) == 1 and usos[0][1] is True, usos


#: Entrada do registro de serviços que cada leitura precisa pôr no fio.
_SOAP_DAS_LEITURAS = {
    "nfe_status": servicos_soap.NFE_STATUS,
    "nfe_situacao": servicos_soap.NFE_CONSULTA_PROTOCOLO,
    "nfce_situacao": servicos_soap.NFE_CONSULTA_PROTOCOLO,
    "transportes_consulta": servicos_soap.CTE_CONSULTA,
    "mdfe_nao_encerrados": servicos_soap.MDFE_CONS_NAO_ENC,
    "v2_mdfe_nao_encerrados": servicos_soap.MDFE_CONS_NAO_ENC,
    "v2_status_servico": servicos_soap.NFE_STATUS,
    **{f"{doc.slug}_status": doc.perfil.status for doc in DOCUMENTOS},
    "bpe_status": servicos_soap.BPE_STATUS,
    "dce_status": servicos_soap.DCE_STATUS,
}


@pytest.mark.parametrize(
    ("nome", "url", "corpo"),
    [(linha[0], linha[2], linha[3]) for linha in LEITURAS],
    ids=[linha[0] for linha in LEITURAS],
)
async def test_leitura_envia_o_envelope_do_registro(
    nome, url, corpo, cliente, servidor, endpoints, ac
) -> None:
    """O corpo que chega ao servidor mTLS é o do registro: namespace do WSDL, elemento de dados e action."""
    assert set(_SOAP_DAS_LEITURAS) == {linha[0] for linha in LEITURAS}
    tenant = await _tenant(cliente, ac, apelido="envelope")
    servidor.status_resposta = 200 if corpo else 500
    servidor.corpo_resposta = corpo

    await cliente.get(url, headers=tenant["cabecalho"])

    servico = _SOAP_DAS_LEITURAS[nome]
    assert servidor.pedidos
    for pedido in servidor.pedidos:
        assert pedido.acao == servico.acao
        conferir_envelope(pedido.corpo, servico)


async def test_rota_que_falha_depois_da_rede_mantem_so_o_uso(
    cliente, sessao_db, servidor, endpoints, ac
) -> None:
    """(ii) A rota recusa depois da chamada real e faz rollback: o uso fica, nada mais da requisição fica."""
    from app.db.models.invoice import FiscalDocument

    tenant = await _tenant(cliente, ac, apelido="rollback")
    servidor.status_resposta = 200
    servidor.corpo_resposta = _sit("6" * 44)  # resposta de outra chave: a rota recusa

    resposta = await cliente.get(
        f"/v1/nfe/{_CHAVE_NFE_SIT}/situacao?uf=GO", headers=tenant["cabecalho"]
    )

    assert resposta.status_code >= 400, resposta.text
    assert servidor.pedidos
    assert await _usos_duraveis(tenant["id"]) == [("transmissao", True)]
    sessao_db.expire_all()
    documentos = (
        await sessao_db.scalars(
            select(FiscalDocument).where(FiscalDocument.tenant_id == tenant["id"])
        )
    ).all()
    assert documentos == []


async def test_trilha_de_uso_nao_commita_alteracao_alheia_da_rota(sessao_db, tenant_id, ac) -> None:
    """(iv) O uso é gravado em transação própria: a alteração pendente da sessão da rota não vai junto."""
    from app.db.models.tenant import Tenant

    pfx, _der = ac.a1(apelido="alheia")
    await certificados.registrar(
        sessao_db, tenant_id, apelido="alheia", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    tenant = await sessao_db.get(Tenant, tenant_id)
    assert tenant is not None
    tenant.nome = "alteracao-pendente-da-rota"
    await sessao_db.flush()

    await TransporteDoTenant(sessao_db, tenant_id).abrir()
    await sessao_db.rollback()

    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as nova:
        nome = await nova.scalar(select(Tenant.nome).where(Tenant.id == tenant_id))
    assert nome != "alteracao-pendente-da-rota"
    assert await _usos_duraveis(tenant_id) == [("transmissao", True)]


async def test_falha_ao_abrir_tambem_fica_na_trilha(sessao_db, tenant_id, ac) -> None:
    pfx, _der = ac.a1(apelido="vencido-trilha", dias=0)
    await certificados.registrar(
        sessao_db, tenant_id, apelido="vencido-trilha", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()

    with pytest.raises(ErroCertificado):
        await TransporteDoTenant(sessao_db, tenant_id).abrir()
    await sessao_db.rollback()

    assert await _usos_duraveis(tenant_id) == [("transmissao", False)]
