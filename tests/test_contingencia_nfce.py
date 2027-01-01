"""Contingência off-line da NFC-e (tpEmis 9) de ponta a ponta: rota HTTP + PostgreSQL + transporte falso.

O roteiro é o exemplo prático do MOC 7.0 Anexo IV §5, executado pelas rotas:

1. a NFC-e nº 1 vai ao autorizador e **não volta** resposta (fica `SEM_CONF`);
2. a venda é emitida off-line com **número novo** (nº 2) — "É vedada a reutilização, em contingência, de número de
   NFC-e transmitida com tipo de emissão 'Normal'" —, `dhCont`/`xJust` no XML (§3) e o prazo até o fim do primeiro
   dia útil seguinte (§2 e §3);
3. o DANFE NFC-e sai com "EMITIDA EM CONTINGÊNCIA" e a 2ª via "Via do Estabelecimento" (§4; DANFE NFC-e 6.0 item
   3.1.8);
4. superado o problema, a nº 2 é transmitida com a **mesma chave** e o mesmo XML (§3) e fica autorizada;
5. a nº 1, pendente de retorno, é consultada (não consta) e **inutilizada** (§5) — nenhum número duplicado, nenhum
   perdido.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from io import BytesIO

import pytest
from app.contingencia import regras, transmissao
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.validacao import validar_xml, validar_xsd
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import select

from tests.contrato_v2_comum import situacao
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import NS, autorizar_enviado, digest_enviado, retorno_nfe
from tests.test_nfce_inutilizacao_integracao import ret_inut
from tests.test_nfe_emissao_servico import PEDIDO

CONTINGENCIA = {
    "dh_cont": "2026-01-02T08:00:00-03:00",
    "justificativa": "SEFAZ sem resposta no PDV",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def _pedido(**extra) -> dict:
    return {
        **PEDIDO,
        "modelo": "65",
        "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
        "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        **extra,
    }


def _offline(**extra) -> dict:
    return _pedido(
        tipo_emissao="9",
        assinatura_qrcode="YXNzaW5hdHVyYQ==",
        contingencia=CONTINGENCIA,
        **extra,
    )


@pytest.fixture
async def endpoints_nfce(sessao_db):
    for servico in (
        ServicoSefaz.NFE_AUTORIZACAO,
        ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        ServicoSefaz.NFE_INUTILIZACAO,
    ):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo="65",
                ambiente="2",
                servico=servico,
                url="https://homologacao.sefaz.invalida/nfce/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


async def autorizar_com_protocolo_completo(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
    """`retEnviNFe` com o `protNFe` completo (o `procNFe` resultante valida no XSD oficial)."""
    chave = etree.fromstring(corpo).find(f".//{{{NS}}}infNFe").attrib["Id"][3:]
    return retorno_nfe(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        "<cUF>52</cUF><dhRecbto>2026-12-13T10:00:00-03:00</dhRecbto>"
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><chNFe>{chave}</chNFe>'
        "<dhRecbto>2026-12-13T10:00:00-03:00</dhRecbto><nProt>135260000000001</nProt>"
        f"<digVal>{digest_enviado(corpo)}</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


def _cabecalho(tenant_pronto, chave: str) -> dict:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": chave}


async def _emitir_offline(cliente, tenant_pronto, chave_idempotencia: str = "nfce-cont-0002"):
    resposta = await cliente.post(
        "/v1/nfce/emitir", json=_offline(), headers=_cabecalho(tenant_pronto, chave_idempotencia)
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def test_indisponivel_contingencia_retorno_e_regularizacao_sem_duplicar_nem_perder_numero(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db
) -> None:
    # 1. A nº 1 sai e não volta.
    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("SEFAZ sem resposta")

    transporte_falso["impl"] = cai
    normal = await cliente.post(
        "/v1/nfce/emitir", json=_pedido(), headers=_cabecalho(tenant_pronto, "nfce-cont-0001")
    )
    assert normal.status_code == 504, normal.text
    assert normal.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    pendente = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.numero == "1", FiscalDocument.serie == "1")
    )
    assert pendente is not None and pendente.codigo_status == "SEM_CONF"

    # 2. Off-line: número novo, tpEmis 9 na chave, dhCont/xJust no XML, nada transmitido.
    enviados: list[bytes] = []

    async def proibido(*, url, corpo, timeout_s):
        enviados.append(corpo)
        raise AssertionError("emissão off-line não transmite")

    transporte_falso["impl"] = proibido
    corpo = await _emitir_offline(cliente, tenant_pronto)
    chave = corpo["chave"]
    assert enviados == []
    assert corpo["numero"] == 2 and corpo["autorizada"] is False and corpo["protocolo"] is None
    assert chave[34] == "9", "tpEmis é a 35ª posição da chave"
    cont = corpo["contingencia"]
    assert cont["tp_emis"] == "9" and cont["modalidade"] == "off-line"
    assert cont["status"] == "pendente" and cont["autorizador"] == "normal"
    assert cont["fonte"] == "MOC 7.0 Anexo IV §3 e §4"
    emissao = datetime.fromisoformat(cont["emitido_em"])
    assert datetime.fromisoformat(cont["prazo_transmissao"]) == (
        regras.fim_do_primeiro_dia_util_seguinte(emissao)
    )
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None and documento.protocolo is None
    xml = documento.xml_assinado.encode("utf-8")
    validar_xsd(xml)  # XSD oficial 4.00
    ide = etree.fromstring(xml).find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}tpEmis") == "9"
    assert ide.findtext(f"{{{NS}}}dhCont") == "2026-01-02T08:00:00-03:00"
    assert ide.findtext(f"{{{NS}}}xJust") == "SEFAZ sem resposta no PDV"
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == chave)
    )
    assert linha is not None and linha.fiscal_document_id == documento.id

    # 3. DANFE NFC-e em contingência e a 2ª via do estabelecimento.
    danfe = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert danfe.status_code == 200, danfe.text
    assert danfe.headers["content-type"] == "application/pdf"
    texto = colapsar(texto_normalizado(danfe.content))
    assert "EMITIDA EM CONTINGÊNCIA" in texto and "Pendente de autorização" in texto
    assert "Via do Estabelecimento" not in texto
    segunda = await cliente.get(
        f"/v1/contingencia/{chave}/representacao?via=estabelecimento",
        headers=tenant_pronto["cabecalho"],
    )
    assert segunda.status_code == 200
    assert "Via do Estabelecimento" in colapsar(texto_normalizado(segunda.content))
    assert "via-estabelecimento" in segunda.headers["content-disposition"]
    estreita = await cliente.get(
        f"/v1/contingencia/{chave}/representacao?largura=58", headers=tenant_pronto["cabecalho"]
    )
    assert estreita.status_code == 200, estreita.text
    assert float(PdfReader(BytesIO(estreita.content)).pages[0].mediabox.width) < 170

    # 4. Transmissão posterior: mesma chave, mesmo XML.
    capturados: list[bytes] = []

    async def autoriza(*, url, corpo, timeout_s):
        capturados.append(corpo)
        return await autorizar_com_protocolo_completo(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = autoriza
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    dados = transmitida.json()
    assert dados["autorizado"] is True and dados["protocolo"] == "135260000000001"
    assert dados["contingencia"]["status"] == "autorizada"
    assert dados["contingencia"]["tentativas"] == 1
    (enviado,) = capturados
    nfe_enviada = etree.fromstring(enviado).find(f".//{{{NS}}}NFe")
    # C14N exclusivo: o envelope SOAP declara outros namespaces no ancestral, que não são do documento.
    assert etree.tostring(nfe_enviada, method="c14n", exclusive=True) == etree.tostring(
        etree.fromstring(xml), method="c14n", exclusive=True
    )
    await sessao_db.refresh(documento)
    assert documento.protocolo == "135260000000001"
    validar_xml(documento.xml_autorizado.encode("utf-8"), arquivo="procNFe_v4.00.xsd")

    # Repetir não transmite de novo.
    transporte_falso["impl"] = proibido
    repetida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert repetida.status_code == 200
    assert repetida.json()["ja_autorizado"] is True and enviados == []

    # Autorizada, a representação é a do procNFe (sem a marca de contingência).
    depois = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert "EMITIDA EM CONTINGÊNCIA" not in colapsar(texto_normalizado(depois.content))

    # 5. A nº 1 pendente: consulta (217 = não consta) e inutilização do número.
    async def nao_consta(*, url, corpo, timeout_s):
        return situacao(pendente.chave, cstat="217")

    transporte_falso["impl"] = nao_consta
    consulta = await cliente.get(
        f"/v1/nfce/{pendente.chave}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.status_code == 200 and consulta.json()["autorizada"] is False

    async def inutiliza(*, url, corpo, timeout_s):
        return ret_inut(
            modelo="65",
            inicial="1",
            final="1",
            ano=pendente.chave[2:4],
            cnpj=pendente.chave[6:20],
        )

    pedido_da_faixa = {
        "referencia": uuid.uuid4().hex,
        "ambiente": "homologacao",
        "uf": "GO",
        "serie": 1,
        "numero_inicial": 1,
        "numero_final": 1,
        "justificativa": "Numero sem retorno substituido em contingencia",
        "ano": pendente.chave[2:4],
    }
    # A consulta só lê: sem o 217 gravado, a nota segue sem desfecho, e o 409 diz como gravá-lo.
    sem_prova = await cliente.post(
        "/v2/nfce/inutilizacoes", json=pedido_da_faixa, headers=tenant_pronto["cabecalho"]
    )
    assert sem_prova.status_code == 409 and sem_prova.json()["codigo"] == "NUMERO_EM_USO"
    reconciliar = f"/v1/nfce/{pendente.chave}/reconciliar"
    assert reconciliar in sem_prova.json()["proxima_acao"]
    conciliada = await cliente.post(f"{reconciliar}?uf=GO", headers=tenant_pronto["cabecalho"])
    assert conciliada.status_code == 200, conciliada.text
    transporte_falso["impl"] = inutiliza
    inutilizada = await cliente.post(
        "/v2/nfce/inutilizacoes", json=pedido_da_faixa, headers=tenant_pronto["cabecalho"]
    )
    assert inutilizada.status_code == 201, inutilizada.text
    serie = await cliente.get("/v2/nfce/series/1?uf=GO", headers=tenant_pronto["cabecalho"])
    assert serie.status_code == 200, serie.text
    assert serie.json()["lacunas"] == []


async def test_gerar_offline_tambem_registra_a_contingencia(
    cliente, tenant_pronto, sessao_db
) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_offline(), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 201, resposta.text
    chave = resposta.json()["chave"]
    consulta = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert consulta.status_code == 200
    assert consulta.json()["status"] == "pendente"
    lista = await cliente.get(
        "/v1/contingencia?modelo=65&status=pendente", headers=tenant_pronto["cabecalho"]
    )
    assert [item["chave"] for item in lista.json()] == [chave]
    assert (
        await cliente.get("/v1/contingencia?status=autorizada", headers=tenant_pronto["cabecalho"])
    ).json() == []


async def test_repetir_a_idempotency_key_devolve_a_mesma_nfce_offline(
    cliente, tenant_pronto
) -> None:
    primeira = await _emitir_offline(cliente, tenant_pronto, "nfce-cont-rep")
    segunda = await cliente.post(
        "/v1/nfce/emitir", json=_offline(), headers=_cabecalho(tenant_pronto, "nfce-cont-rep")
    )
    assert segunda.status_code == 201
    assert segunda.json()["ja_existia"] is True
    assert segunda.json()["chave"] == primeira["chave"]
    assert segunda.json()["contingencia"]["status"] == "pendente"


async def test_assinatura_do_qrcode_vem_do_cofre_e_a_do_pedido_e_ignorada(
    cliente, tenant_pronto, sessao_db
) -> None:
    """NT 2025.001 / DANFE NFC-e v6.0 §4.4.2: o 8º parâmetro é a assinatura RSA-SHA1 dos parâmetros 1 a 7 com o
    certificado que assina a NFC-e. O campo `assinatura_qrcode` do pedido (obsoleto) não vai para o documento: o
    motor assina com o A1 do cofre, e a assinatura confere com o certificado embutido no XML."""
    from tests.qrcode_offline import conferir_assinatura_do_qrcode

    dados = await _emitir_offline(cliente, tenant_pronto, "nfce-cont-qr")
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == dados["chave"])
    )
    assert documento is not None and documento.xml_assinado is not None
    assinatura = conferir_assinatura_do_qrcode(documento.xml_assinado.encode("utf-8"))
    assert assinatura != "YXNzaW5hdHVyYQ=="


async def test_offline_exige_dhcont_e_xjust(cliente, tenant_pronto) -> None:
    sem = _pedido(tipo_emissao="9", assinatura_qrcode="YXNzaW5hdHVyYQ==")
    resposta = await cliente.post(
        "/v1/nfce/emitir", json=sem, headers=_cabecalho(tenant_pronto, "nfce-cont-sem")
    )
    assert resposta.status_code == 422
    assert "contingencia" in resposta.text
    normal_com = _pedido(contingencia=CONTINGENCIA)
    resposta = await cliente.post(
        "/v1/nfce/emitir", json=normal_com, headers=_cabecalho(tenant_pronto, "nfce-cont-com")
    )
    assert resposta.status_code == 422


async def test_rejeicao_fica_registrada_e_permite_nova_tentativa(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f'<protNFe versao="4.00"><infProt><chNFe>{chave}</chNFe>'
        "<cStat>539</cStat><xMotivo>Duplicidade de NF-e</xMotivo></infProt></protNFe>"
    )
    rejeitada = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert rejeitada.status_code == 200, rejeitada.text
    assert rejeitada.json()["autorizado"] is False and rejeitada.json()["cstat"] == "539"
    assert rejeitada.json()["contingencia"]["status"] == "rejeitada"

    transporte_falso["impl"] = autorizar_enviado
    segunda = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert segunda.json()["autorizado"] is True
    assert segunda.json()["contingencia"]["tentativas"] == 2


async def test_queda_na_transmissao_vira_sem_confirmacao_e_a_repeticao_resolve(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert estado.json()["status"] == "sem_confirmacao"
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento.codigo_status == "SEM_CONF"

    # A repetição consulta a chave antes; só o "não consta" (217) libera o reenvio.
    async def nao_consta_e_autoriza(*, url, corpo, timeout_s):
        if b"<consSitNFe" in corpo:
            return situacao(chave, cstat="217")
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = nao_consta_e_autoriza
    resolvida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resolvida.json()["autorizado"] is True


async def test_soap_fault_fica_sem_confirmacao_como_a_queda(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]

    async def fault(*, url, corpo, timeout_s):
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b"<soap:Reason><soap:Text>Erro</soap:Text></soap:Reason></soap:Fault>"
            b"</soap:Body></soap:Envelope>"
        )

    transporte_falso["impl"] = fault
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    # O Fault não prova que a NFC-e não foi recebida: como a queda, a tentativa conta e a linha fica sem confirmação.
    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert estado.json()["tentativas"] == 1 and estado.json()["status"] == "sem_confirmacao"


async def test_circuito_aberto_nao_chama_o_autorizador(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    circuito = registro_padrao.obter("sefaz:GO:homologacao:65:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 504 and "circuito aberto" in resposta.json()["detail"]


async def test_sem_endpoint_e_501(cliente, tenant_pronto) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


async def test_outro_tenant_nao_ve_nem_transmite(cliente, tenant_pronto, endpoints_nfce) -> None:
    from tests.nfe_comum import tenant_com_escopo

    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    outro = await tenant_com_escopo(cliente)
    for metodo, caminho in (
        ("get", f"/v1/contingencia/{chave}"),
        ("post", f"/v1/contingencia/{chave}/transmitir"),
        ("get", f"/v1/contingencia/{chave}/representacao"),
    ):
        resposta = await getattr(cliente, metodo)(caminho, headers=outro["cabecalho"])
        assert resposta.status_code == 404, (caminho, resposta.text)
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
    lista = await cliente.get("/v1/contingencia", headers=outro["cabecalho"])
    assert lista.json() == []


async def test_chave_fora_do_padrao_e_422(cliente, tenant_pronto) -> None:
    resposta = await cliente.get("/v1/contingencia/123", headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422


async def test_via_do_estabelecimento_so_existe_na_nfce(cliente, tenant_pronto, sessao_db) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == chave)
    )
    linha.modelo = "58"
    linha.tp_emis = "2"
    await sessao_db.commit()
    resposta = await cliente.get(
        f"/v1/contingencia/{chave}/representacao?via=estabelecimento",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422


async def test_prazo_vencido_aparece_como_fora_do_prazo(cliente, tenant_pronto, sessao_db) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == chave)
    )
    linha.prazo_transmissao = datetime(2026, 1, 5, 23, 59, 59, tzinfo=FUSO_BRASILIA)
    await sessao_db.commit()
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert estado.json()["fora_do_prazo"] is True


async def test_circuito_aberto_e_a_mesma_venda_sai_off_line_com_a_mesma_idempotency_key(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db
) -> None:
    """PDV: a SEFAZ está fora (circuito aberto, nada enviado); a mesma venda é refeita off-line."""
    from app.db.models.invoice import Invoice

    circuito = registro_padrao.obter("sefaz:GO:homologacao:65:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    cabecalho = _cabecalho(tenant_pronto, "nfce-cont-pdv")
    normal = await cliente.post("/v1/nfce/emitir", json=_pedido(), headers=cabecalho)
    assert normal.status_code == 504
    offline = await cliente.post("/v1/nfce/emitir", json=_offline(), headers=cabecalho)
    assert offline.status_code == 201, offline.text
    assert offline.json()["numero"] == 1, "nada foi transmitido: o número não foi gasto"
    faturas = (await sessao_db.scalars(select(Invoice))).all()
    assert len(faturas) == 1


async def test_retorno_que_se_diz_autorizado_sem_proc_nao_autoriza(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db, monkeypatch
) -> None:
    """A5: `autorizado` e `protocolo` saem do que ficou gravado no documento, não do que o retorno diz de si."""
    from types import SimpleNamespace

    from app.api.v1 import contingencia as rota

    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    transporte_falso["impl"] = autorizar_com_protocolo_completo
    perfil = transmissao.perfil_de("65")

    def sem_proc(_resposta, _assinado, _chave):
        return SimpleNamespace(
            cstat="100",
            motivo="Autorizado",
            protocolo="135260000000001",
            proc=None,
            autorizada=True,
            alertas=(),
        )

    monkeypatch.setattr(
        rota,
        "perfil_do_documento",
        lambda _m, _assinado: perfil.__class__(
            **{
                **{c: getattr(perfil, c) for c in perfil.__dataclass_fields__},
                "interpretar": sem_proc,
            }
        ),
    )

    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["autorizado"], resposta.json()["protocolo"]) == (False, None)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    await sessao_db.refresh(documento)
    assert documento.protocolo is None and documento.xml_autorizado is None


async def test_denegacao_com_protocolo_e_proc_nao_vira_autorizada(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, sessao_db, monkeypatch
) -> None:
    """A5: os três juntos (veredito de autorização, proc e protocolo). 110 com proc e protocolo é denegação."""
    from app.api.v1 import contingencia as rota
    from app.contingencia.transmissao import RetornoTransmissao

    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    transporte_falso["impl"] = autorizar_com_protocolo_completo
    perfil = transmissao.perfil_de("65")

    def denegada(_resposta, _assinado, _chave):
        return RetornoTransmissao(
            cstat="110", motivo="Uso Denegado", protocolo="135260000000001", proc=b"<nfeProc/>"
        )

    monkeypatch.setattr(
        rota,
        "perfil_do_documento",
        lambda _m, _assinado: perfil.__class__(
            **{
                **{c: getattr(perfil, c) for c in perfil.__dataclass_fields__},
                "interpretar": denegada,
            }
        ),
    )

    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["autorizado"], resposta.json()["cstat"]) == (False, "110")
    assert resposta.json()["contingencia"]["status"] != "autorizada"
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    await sessao_db.refresh(documento)
    assert documento.protocolo is None and documento.xml_autorizado is None


def test_retorno_so_autoriza_com_os_tres() -> None:
    from app.contingencia.transmissao import RetornoTransmissao

    assert RetornoTransmissao("100", None, "1", b"<p/>").autorizada
    assert RetornoTransmissao("150", None, "1", b"<p/>").autorizada
    assert not RetornoTransmissao("110", None, "1", b"<p/>").autorizada
    assert not RetornoTransmissao("100", None, None, b"<p/>").autorizada
    assert not RetornoTransmissao("100", None, "1", None).autorizada
