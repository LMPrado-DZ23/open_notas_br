"""Contingência da NF-e (55): SVC-AN/SVC-RS (tpEmis 6/7) e EPEC (tpEmis 4), por rota HTTP + PostgreSQL + transporte falso.

O que cada teste confere, com a seção do manual (`sources/oficiais/insumos-2026-12-03/nfe/manuais/`):

- **SVC** (MOC 7.0 Anexo III §2.1.3): só com o status `107` da SVC (§2.1.3.4 g); `tpEmis` da SVC que atende a UF
  (mapa oficial do portal, `data/contingencia_uf.json`); `dhCont`/`xJust` no XML e no DANFE (§2.1.3.5 a); número
  novo para não repetir o que ficou pendente (§2.1.3.5, nota); o `tpEmis` na chave impede chave igual nos dois
  ambientes (§2.1.3.5 b); nada a transmitir depois (§2.3.1); a pendente é inutilizada (§2.3.3);
- **EPEC** (MOC 7.0 Visão Geral §3.3; Anexo III §2.1.4): NF-e com tpEmis 4, EPEC com os dados dela assinado e
  enviado ao **Ambiente Nacional**, sucesso `136` (§5.12.4), DANFE com a expressão do EPEC e o protocolo do evento no
  campo 2 (Anexo II §3.9.3), e transmissão posterior à SEFAZ de origem com a **mesma chave** (§3.3.1, nota).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.core.resiliencia import registro_padrao
from app.danfe.comum import TEXTO_EPEC
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import epec as epec_mod
from app.nfe.validacao import validar_xml, validar_xsd
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import situacao
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import NS, retorno_evento, retorno_nfe, retorno_stat
from tests.test_contingencia_nfce import autorizar_com_protocolo_completo
from tests.test_nfce_inutilizacao_integracao import ret_inut
from tests.test_nfe_emissao_servico import PEDIDO

URL_NORMAL = "https://homologacao.sefaz.invalida/nfe/ws"
URL_SVC = "https://hom.svc-rs.invalida/ws/NfeAutorizacao4.asmx"
URL_SVC_STATUS = "https://hom.svc-rs.invalida/ws/NfeStatusServico4.asmx"
URL_AN = "https://hom.an.invalida/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx"
CONTINGENCIA = {
    "dh_cont": "2026-01-02T08:00:00-03:00",
    "justificativa": "SEFAZ de origem fora do ar",
}
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b"<soap:Reason><soap:Text>Erro</soap:Text></soap:Reason></soap:Fault>"
    b"</soap:Body></soap:Envelope>"
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db):
    linhas = (
        ("GO", ServicoSefaz.NFE_AUTORIZACAO_SVC, URL_SVC, "SVC-RS"),
        ("GO", ServicoSefaz.NFE_STATUS_SVC, URL_SVC_STATUS, "SVC-RS"),
        ("GO", ServicoSefaz.NFE_CONSULTA_PROTOCOLO, URL_NORMAL, "GO"),
        ("AN", ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_AN, "AN"),
    )
    for uf, servico, url, autorizador in linhas:
        sessao_db.add(
            WebserviceSefaz(
                uf=uf,
                modelo="55",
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


def _pedido(tipo: str | None = None, **extra) -> dict:
    pedido = {**PEDIDO, **extra}
    if tipo is not None:
        pedido.update({"tipo_emissao": tipo, "contingencia": CONTINGENCIA})
    return pedido


def _cab(tenant_pronto, chave: str) -> dict:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": f"contingencia-{chave}"}


def _status(cstat: str = "107", motivo: str = "Servico SVC em Operacao") -> bytes:
    return retorno_stat(f"<tpAmb>2</tpAmb><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>")


def _epec_enviado(corpo: bytes) -> etree._Element:
    raiz = etree.fromstring(corpo)
    return raiz.find(f".//{{{NS}}}envEvento")


def _chave_do_epec(corpo: bytes) -> str:
    return _epec_enviado(corpo).findtext(f".//{{{NS}}}chNFe")


class Roteador:
    """Transporte falso por URL: cada serviço responde o que o teste mandar, e tudo é registrado."""

    def __init__(self) -> None:
        self.enviados: list[tuple[str, bytes]] = []
        self.respostas: dict[str, object] = {}

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.enviados.append((url, corpo))
        resposta = self.respostas[url]
        if isinstance(resposta, Exception):
            raise resposta
        if callable(resposta):
            return await resposta(url=url, corpo=corpo, timeout_s=timeout_s)
        assert isinstance(resposta, bytes)
        return resposta

    def urls(self) -> list[str]:
        return [url for url, _ in self.enviados]


@pytest.fixture
def roteador(transporte_falso) -> Roteador:
    rota = Roteador()
    transporte_falso["impl"] = rota
    return rota


def epec_136(protocolo: str = "891260000000001"):
    async def responde(*, url, corpo, timeout_s):
        return retorno_evento(
            chave=_chave_do_epec(corpo),
            tipo="110140",
            cstat="136",
            motivo="Evento registrado, mas nao vinculado a NF-e",
            protocolo=protocolo,
        )

    return responde


async def test_svc_indisponivel_contingencia_retorno_e_regularizacao(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    # A nº 1 vai à SEFAZ de origem e não volta.
    roteador.respostas[URL_NORMAL] = TimeoutError("SEFAZ GO fora do ar")
    normal = await cliente.post(
        "/v1/nfe/emitir", json=_pedido(), headers=_cab(tenant_pronto, "svc-0001")
    )
    assert normal.status_code == 504, normal.text

    # Entrada na SVC-RS (GO é atendida pela SVC-RS no portal): status 107 e emissão com tpEmis 7.
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = autorizar_com_protocolo_completo
    svc = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-0002")
    )
    assert svc.status_code == 201, svc.text
    corpo = svc.json()
    assert corpo["autorizada"] is True and corpo["numero"] == 2
    assert corpo["chave"][34] == "7"
    assert roteador.urls()[-2:] == [URL_SVC_STATUS, URL_SVC]
    cont = corpo["contingencia"]
    assert cont["modalidade"] == "SVC-RS" and cont["autorizador"] == "SVC-RS"
    assert cont["status"] == "autorizada" and cont["prazo_transmissao"] is None
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == corpo["chave"])
    )
    validar_xml(documento.xml_autorizado.encode("utf-8"), arquivo="procNFe_v4.00.xsd")
    ide = etree.fromstring(documento.xml_assinado.encode()).find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}tpEmis") == "7"
    assert ide.findtext(f"{{{NS}}}dhCont") == CONTINGENCIA["dh_cont"]
    assert ide.findtext(f"{{{NS}}}xJust") == CONTINGENCIA["justificativa"]

    # DANFE da SVC: papel comum, protocolo de autorização e dhCont/xJust impressos.
    danfe = await cliente.get(f"/v1/nfe/{corpo['chave']}/danfe", headers=tenant_pronto["cabecalho"])
    assert danfe.status_code == 200, danfe.text
    texto = colapsar(texto_normalizado(danfe.content))
    assert "Emitida em contingência SVC-RS desde 02/01/2026 08:00:00" in texto
    assert "Motivo: SEFAZ de origem fora do ar" in texto
    assert "PROTOCOLO DE AUTORIZAÇÃO DE USO" in texto
    pelo_contingencia = await cliente.get(
        f"/v1/contingencia/{corpo['chave']}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert pelo_contingencia.status_code == 200
    com_bobina = await cliente.get(
        f"/v1/contingencia/{corpo['chave']}/representacao?largura=58",
        headers=tenant_pronto["cabecalho"],
    )
    assert com_bobina.status_code == 422, "a largura é só do cupom da NFC-e"

    # Nada a transmitir depois: a SVC já autorizou.
    retransmitir = await cliente.post(
        f"/v1/contingencia/{corpo['chave']}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert retransmitir.status_code == 409
    assert retransmitir.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"

    # Saída da contingência: a próxima emissão normal vai à SEFAZ de origem com o número seguinte.
    roteador.respostas[URL_NORMAL] = autorizar_com_protocolo_completo
    volta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido(), headers=_cab(tenant_pronto, "svc-0003")
    )
    assert volta.status_code == 201 and volta.json()["numero"] == 3
    assert volta.json()["chave"][34] == "1" and volta.json()["contingencia"] is None
    assert roteador.urls()[-1] == URL_NORMAL

    # A nº 1, pendente de retorno: não consta → inutilizada. Série sem lacuna e sem número repetido.
    pendente = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.numero == "1"))
    roteador.respostas[URL_NORMAL] = situacao(pendente.chave, cstat="217")
    consulta = await cliente.get(
        f"/v1/nfe/{pendente.chave}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.status_code == 200 and consulta.json()["autorizada"] is False
    pedido_da_faixa = {
        "referencia": uuid.uuid4().hex,
        "ambiente": "homologacao",
        "uf": "GO",
        "serie": 1,
        "numero_inicial": 1,
        "numero_final": 1,
        "justificativa": "Numero sem retorno substituido na SVC-RS",
        "ano": pendente.chave[2:4],
    }
    # A consulta só lê: sem o 217 gravado, a nota segue sem desfecho, e o 409 diz como gravá-lo.
    sem_prova = await cliente.post(
        "/v2/nfe/inutilizacoes", json=pedido_da_faixa, headers=tenant_pronto["cabecalho"]
    )
    assert sem_prova.status_code == 409 and sem_prova.json()["codigo"] == "NUMERO_EM_USO"
    reconciliar = f"/v1/nfe/{pendente.chave}/reconciliar"
    assert reconciliar in sem_prova.json()["proxima_acao"]
    conciliada = await cliente.post(f"{reconciliar}?uf=GO", headers=tenant_pronto["cabecalho"])
    assert conciliada.status_code == 200, conciliada.text
    roteador.respostas[URL_NORMAL] = ret_inut(
        modelo="55",
        inicial="1",
        final="1",
        ano=pendente.chave[2:4],
        cnpj=pendente.chave[6:20],
    )
    inutilizada = await cliente.post(
        "/v2/nfe/inutilizacoes", json=pedido_da_faixa, headers=tenant_pronto["cabecalho"]
    )
    assert inutilizada.status_code == 201, inutilizada.text
    serie = await cliente.get("/v2/nfe/series/1?uf=GO", headers=tenant_pronto["cabecalho"])
    assert serie.json()["lacunas"] == []
    chaves = (await sessao_db.scalars(select(FiscalDocument.chave))).all()
    assert len(chaves) == len(set(chaves)) == 3


async def test_svc_de_outra_uf_e_recusada_sem_gastar_numero(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("6"), headers=_cab(tenant_pronto, "svc-uf")
    )
    assert resposta.status_code == 422
    assert "SVC-RS" in resposta.json()["detail"]
    assert roteador.enviados == []


@pytest.mark.parametrize(
    ("resposta_status", "status_http", "codigo"),
    [
        (_status("114", "SVC desabilitada pela SEFAZ Origem"), 502, "AUTORIZADOR_RECUSOU"),
        (TimeoutError("sem resposta"), 504, "AUTORIZADOR_INACESSIVEL"),
        (FAULT, 502, "AUTORIZADOR_RECUSOU"),
    ],
)
async def test_svc_sem_107_nao_emite(
    cliente, tenant_pronto, endpoints, roteador, sessao_db, resposta_status, status_http, codigo
) -> None:
    roteador.respostas[URL_SVC_STATUS] = resposta_status
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-st")
    )
    assert resposta.status_code == status_http, resposta.text
    assert resposta.json()["codigo"] == codigo
    assert URL_SVC not in roteador.urls()
    assert await sessao_db.scalar(select(FiscalDocument.id)) is None


async def test_svc_com_circuito_aberto_nao_chama(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    circuito = registro_padrao.obter("sefaz:SVC-RS:homologacao:55:status")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-c1")
    )
    assert resposta.status_code == 504 and roteador.enviados == []

    registro_padrao.resetar()
    roteador.respostas[URL_SVC_STATUS] = _status()
    circuito = registro_padrao.obter("sefaz:SVC-RS:homologacao:55:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-c2")
    )
    assert resposta.status_code == 504 and URL_SVC not in roteador.urls()


async def test_svc_queda_na_autorizacao_fica_sem_confirmacao(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = TimeoutError("sem resposta")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-q")
    )
    assert resposta.status_code == 504
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert linha.status == "sem_confirmacao" and linha.autorizador == "SVC-RS"


async def test_svc_soap_fault_fica_sem_confirmacao(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = FAULT
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-f")
    )
    # O Fault não prova que a NF-e não foi recebida pela SVC: sem confirmação, como a queda.
    assert resposta.status_code == 504
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert linha.status == "sem_confirmacao" and linha.ultimo_motivo.startswith("SOAP Fault")


async def test_svc_fault_com_cpf_nao_vai_a_resposta_nem_a_anotacao(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    """O Fault pode repetir o pedido (destinatário pessoa física): a resposta e a anotação levam só o código."""
    from tests.test_fault_sem_texto import CPF, FAULT_COM_CPF

    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = FAULT_COM_CPF
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-cpf")
    )

    assert resposta.status_code == 504
    assert CPF not in resposta.text and "sem cadastro" not in resposta.text
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert (linha.status, linha.ultimo_motivo) == ("sem_confirmacao", "SOAP Fault soap:Sender")
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert CPF not in f"{documento.codigo_status} {documento.mensagem_status}"


async def test_svc_rejeicao_e_documento_sem_impresso(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no Schema XML</xMotivo>"
    )
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-r")
    )
    assert resposta.status_code == 201
    assert resposta.json()["autorizada"] is False
    assert resposta.json()["contingencia"]["status"] == "rejeitada"
    pdf = await cliente.get(
        f"/v1/contingencia/{resposta.json()['chave']}/representacao",
        headers=tenant_pronto["cabecalho"],
    )
    assert pdf.status_code == 409 and pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


async def test_svc_sem_endpoint_e_501(cliente, tenant_pronto, roteador) -> None:
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-501")
    )
    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


async def test_svc_replay_devolve_o_documento_com_a_contingencia(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = autorizar_com_protocolo_completo
    primeira = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-rep")
    )
    enviados = len(roteador.enviados)
    segunda = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "svc-rep")
    )
    assert segunda.status_code == 201
    assert segunda.json()["ja_existia"] is True
    assert segunda.json()["contingencia"]["status"] == "autorizada"
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert len(roteador.enviados) == enviados


async def test_epec_registra_no_an_imprime_e_regulariza_com_a_mesma_chave(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    roteador.respostas[URL_AN] = epec_136()
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-1")
    )
    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    chave = corpo["chave"]
    assert chave[34] == "4" and corpo["autorizada"] is False and corpo["cstat"] == "136"
    cont = corpo["contingencia"]
    assert cont["modalidade"] == "EPEC" and cont["status"] == "pendente"
    assert cont["epec_protocolo"] == "891260000000001"
    assert cont["prazo_transmissao"] is not None

    # O EPEC saiu para o AN, assinado, válido no XSD oficial, com os dados da própria NF-e.
    ((url, enviado),) = roteador.enviados
    assert url == URL_AN
    env = _epec_enviado(enviado)
    epec_mod._validar(etree.tostring(env), "envEPEC_v1.00.xsd")
    assert env.findtext(f".//{{{NS}}}tpEvento") == "110140"
    assert env.findtext(f".//{{{NS}}}chNFe") == chave
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    nfe = etree.fromstring(documento.xml_assinado.encode())
    validar_xsd(documento.xml_assinado.encode())
    assert env.findtext(f".//{{{NS}}}dest/{{{NS}}}vNF") == nfe.findtext(
        f".//{{{NS}}}ICMSTot/{{{NS}}}vNF"
    )
    assert env.findtext(f".//{{{NS}}}dest/{{{NS}}}CPF") == nfe.findtext(
        f".//{{{NS}}}dest/{{{NS}}}CPF"
    )
    assert documento.protocolo is None

    # DANFE em papel comum com a expressão do EPEC e o protocolo do evento no campo 2.
    danfe = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert danfe.status_code == 200, danfe.text
    texto = colapsar(texto_normalizado(danfe.content))
    assert TEXTO_EPEC in texto
    assert "PROTOCOLO DE AUTORIZAÇÃO DO EPEC" in texto
    assert "891260000000001 02/12/2026 12:00:00" in texto
    assert "Consulta de autenticidade no portal da NF-e www.nfe.fazenda.gov.br/portal" in texto
    assert "Emitida em contingência EPEC desde 02/01/2026 08:00:00" in texto
    assert "Campos não encontrados" not in texto
    # O DANFE "normal" continua bloqueado: a NF-e ainda não tem autorização de uso.
    bloqueado = await cliente.get(f"/v1/nfe/{chave}/danfe", headers=tenant_pronto["cabecalho"])
    assert bloqueado.status_code == 409

    # Transmissão posterior à SEFAZ de origem, com a mesma chave.
    roteador.respostas[URL_NORMAL] = autorizar_com_protocolo_completo
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    assert transmitida.json()["autorizado"] is True
    url, enviado = roteador.enviados[-1]
    assert url == URL_NORMAL
    assert etree.fromstring(enviado).find(f".//{{{NS}}}infNFe").attrib["Id"] == f"NFe{chave}"
    await sessao_db.refresh(documento)
    validar_xml(documento.xml_autorizado.encode("utf-8"), arquivo="procNFe_v4.00.xsd")

    # Depois de autorizada, o EPEC não se registra mais.
    de_novo = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert de_novo.status_code == 409


async def test_epec_recusado_bloqueia_o_danfe_e_o_reenvio_resolve(
    cliente, tenant_pronto, endpoints, roteador
) -> None:
    async def bloqueado(*, url, corpo, timeout_s):
        return retorno_evento(
            chave=_chave_do_epec(corpo),
            tipo="110140",
            cstat="142",
            motivo="Ambiente de Contingencia EPEC bloqueado para o Emitente",
        )

    roteador.respostas[URL_AN] = bloqueado
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-142")
    )
    assert resposta.status_code == 201
    chave = resposta.json()["chave"]
    assert resposta.json()["contingencia"]["status"] == "epec_recusado"
    assert resposta.json()["cstat"] == "142"
    pdf = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert pdf.status_code == 409 and "EPEC ainda não registrado" in pdf.json()["detail"]

    roteador.respostas[URL_AN] = epec_136("891260000000002")
    reenvio = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert reenvio.status_code == 200, reenvio.text
    assert reenvio.json()["status"] == "pendente"
    assert reenvio.json()["epec_protocolo"] == "891260000000002"

    # Registrado, o EPEC não sai de novo: a repetição devolve a linha como está.
    enviados = len(roteador.enviados)
    repetido = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert repetido.status_code == 200 and len(roteador.enviados) == enviados
    for campo in ("status", "epec_cstat", "epec_protocolo"):
        assert repetido.json()[campo] == reenvio.json()[campo]


@pytest.mark.parametrize(
    ("falha", "status_http", "codigo"),
    [
        (TimeoutError("sem resposta"), 504, "AUTORIZADOR_INACESSIVEL"),
        # O Fault não prova que o EPEC ficou de fora: como a queda.
        (FAULT, 504, "AUTORIZADOR_INACESSIVEL"),
    ],
)
async def test_epec_sem_resposta_grava_a_nfe_e_manda_repetir(
    cliente, tenant_pronto, endpoints, roteador, sessao_db, falha, status_http, codigo
) -> None:
    roteador.respostas[URL_AN] = falha
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-q")
    )
    assert resposta.status_code == status_http
    assert resposta.json()["codigo"] == codigo
    assert "/epec" in resposta.json()["proxima_acao"]
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert linha.status == "pendente" and linha.epec_protocolo is None
    # A repetição com a mesma Idempotency-Key devolve a NF-e já gravada, sem número novo.
    repetida = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-q")
    )
    assert repetida.status_code == 201 and repetida.json()["ja_existia"] is True
    assert repetida.json()["chave"] == linha.chave


async def _epec_por_registrar(cliente, tenant_pronto, roteador, sessao_db, **linha) -> str:
    """A chave da NF-e tpEmis 4 cujo EPEC ficou sem resposta, com a linha ajustada."""
    roteador.respostas[URL_AN] = TimeoutError("sem resposta")
    await cliente.post("/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-r"))
    await sessao_db.execute(update(DocumentoContingencia).values(**linha))
    chave = await sessao_db.scalar(select(DocumentoContingencia.chave))
    await sessao_db.commit()
    registro_padrao.resetar()
    roteador.enviados.clear()
    roteador.respostas[URL_NORMAL] = autorizar_com_protocolo_completo
    return chave


@pytest.mark.parametrize(
    "linha",
    [{"status": "pendente"}, {"status": "epec_recusado", "epec_cstat": "142"}],
    ids=["sem-resposta", "recusado"],
)
async def test_nota_epec_sem_o_evento_registrado_nao_e_transmitida(
    cliente, tenant_pronto, endpoints, roteador, sessao_db, linha
) -> None:
    chave = await _epec_por_registrar(cliente, tenant_pronto, roteador, sessao_db, **linha)
    caminho = f"/v1/contingencia/{chave}"
    recusada = await cliente.post(f"{caminho}/transmitir", headers=tenant_pronto["cabecalho"])
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert f"{caminho}/epec" in recusada.json()["proxima_acao"]
    assert roteador.enviados == []

    roteador.respostas[URL_AN] = epec_136()
    await cliente.post(f"{caminho}/epec", headers=tenant_pronto["cabecalho"])
    saiu = await cliente.post(f"{caminho}/transmitir", headers=tenant_pronto["cabecalho"])
    assert saiu.status_code == 200 and saiu.json()["autorizado"] is True, saiu.text


async def test_nota_epec_ja_enviada_e_consultada_mas_nao_reenviada_sem_o_evento(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    chave = await _epec_por_registrar(
        cliente, tenant_pronto, roteador, sessao_db, status="sem_confirmacao"
    )
    roteador.respostas[URL_NORMAL] = situacao(chave, cstat="217")
    recusada = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert (recusada.status_code, recusada.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    ((_url, corpo),) = roteador.enviados
    assert b"consSitNFe" in corpo
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).execution_options(populate_existing=True)
    )
    assert linha.status == "sem_confirmacao"


async def test_nota_com_epec_que_o_autorizador_diz_ja_ter_e_transmitida(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    """573 sem protocolo: o evento existe no autorizador, que recusa a nota (468) se não existir."""
    chave = await _epec_por_registrar(cliente, tenant_pronto, roteador, sessao_db, epec_cstat="573")
    saiu = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert saiu.status_code == 200 and saiu.json()["autorizado"] is True, saiu.text


async def test_epec_sem_endpoint_do_an_recusa_antes_de_numerar(
    cliente, tenant_pronto, roteador, sessao_db
) -> None:
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-501")
    )
    assert resposta.status_code == 501
    assert await sessao_db.scalar(select(FiscalDocument.id)) is None


async def test_epec_so_para_nfe_com_tpemis_4(cliente, tenant_pronto, endpoints, roteador) -> None:
    from tests.test_contingencia_nfce import _offline

    gerada = await cliente.post(
        "/v1/nfce/gerar", json=_offline(), headers=tenant_pronto["cabecalho"]
    )
    chave = gerada.json()["chave"]
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 409


async def test_reenvio_do_epec_exige_certificado(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    from app.db.models.tenant import TenantCertificate

    roteador.respostas[URL_AN] = TimeoutError("sem resposta")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "epec-cert")
    )
    chave = (
        resposta.json().get("chave")
        or (await sessao_db.scalar(select(DocumentoContingencia))).chave
    )
    for certificado in (await sessao_db.scalars(select(TenantCertificate))).all():
        await sessao_db.delete(certificado)
    await sessao_db.commit()
    sem = await cliente.post(f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"])
    assert sem.status_code == 422 and sem.json()["codigo"] == "CERTIFICADO_AUSENTE"


@pytest.mark.parametrize("tipo", ["4", "7"])
async def test_xml_fora_do_xsd_e_regra_leiaute(
    cliente, tenant_pronto, endpoints, roteador, monkeypatch, tipo
) -> None:
    from app.contingencia import nfe as contingencia_nfe
    from app.nfe import servico
    from app.nfe.validacao import ErroValidacaoNFe

    def recusa(_xml):
        raise ErroValidacaoNFe("XML não valida em nfe_v4.00.xsd: teste")

    monkeypatch.setattr(contingencia_nfe, "validar_xsd", recusa)
    monkeypatch.setattr(servico, "validar_xsd", recusa)
    roteador.respostas[URL_SVC_STATUS] = _status()
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido(tipo), headers=_cab(tenant_pronto, f"xsd-{tipo}")
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"


async def test_nfce_offline_fora_do_xsd_e_regra_leiaute(
    cliente, tenant_pronto, monkeypatch
) -> None:
    from app.contingencia import nfe as contingencia_nfe
    from app.nfe.validacao import ErroValidacaoNFe

    from tests.test_contingencia_nfce import _offline

    def recusa(_xml):
        raise ErroValidacaoNFe("XML não valida em nfe_v4.00.xsd: teste")

    monkeypatch.setattr(contingencia_nfe, "validar_xsd", recusa)
    for rota, cabecalho in (
        ("/v1/nfce/emitir", _cab(tenant_pronto, "xsd-65")),
        ("/v1/nfce/gerar", tenant_pronto["cabecalho"]),
    ):
        resposta = await cliente.post(rota, json=_offline(), headers=cabecalho)
        assert resposta.status_code == 422, rota
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"


def test_epec_monta_o_evento_da_nf_e_com_cnpj_do_destinatario() -> None:
    """Destinatário com CNPJ: o EPEC leva o CNPJ e a IE, não o CPF (MOC 7.0 §5.12.1, P28/P29/P31)."""
    from app.certificates.cofre import CertificadoA1
    from app.contingencia.nfe import montar_epec
    from app.nfe.assinatura import assinar_nfe
    from app.nfe.gerador import gerar_nfe

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.test_nfe_gerador import nota

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    base = nota(
        tipo_emissao="4",
        dh_contingencia=datetime(2026, 1, 2, 8, 0, tzinfo=UTC),
        justificativa_contingencia="SEFAZ de origem fora do ar",
    )
    base.destinatario.documento = "11222333000181"
    base.destinatario.ie = "1234567"
    assinada = assinar_nfe(gerar_nfe(base), certificado)
    env = etree.fromstring(montar_epec(assinada, id_lote="7", certificado=certificado))
    dest = env.find(f".//{{{NS}}}dest")
    assert dest.findtext(f"{{{NS}}}CNPJ") == "11222333000181"
    assert dest.find(f"{{{NS}}}CPF") is None
    assert dest.findtext(f"{{{NS}}}IE") == "1234567"
