"""EPEC da NFC-e em São Paulo (NT 2014.003 v1.01 da SEFAZ-SP), de ponta a ponta com transporte simulado.

Sem as pendências da fonte resolvidas (endereço `.asm`, namespace e action, `nfeCabecMsg`), o motor recusa
transmitir: é o primeiro teste. Os demais preenchem `nfce_epec.SERVICO_RECEPCAO` e o endereço com dublês — o ponto
exato onde a fonte que falta vai entrar — e exercitam o fluxo: evento no XSD oficial, sucesso 136, rejeição,
queda, duplicidade 485, bloqueio 142, bloqueio local por EPEC vencido, dois pedidos ao mesmo tempo, DANFE com a
frase da NT, regularização com a mesma chave e outro tenant. Nenhum endereço é chamado.
"""

from __future__ import annotations

import asyncio
import copy
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from app.contingencia import nfce_epec, regras
from app.core import servicos_soap
from app.core.resiliencia import registro_padrao
from app.danfe.comum import TEXTO_EPEC_NFCE
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import epec
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import func, select, update

from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import NS, retorno_evento, retorno_nfe, tenant_com_escopo
from tests.test_contingencia_nfce import CONTINGENCIA, _pedido, autorizar_com_protocolo_completo

URL_EPEC = "https://epec.sefaz.invalida/EPECws/RecepcaoEPEC.asmx"
URL_AUTORIZACAO = "https://homologacao.sefaz.invalida/nfce-sp/ws"
SP = {"uf": "SP", "codigo_municipio": "3550308", "municipio": "Sao Paulo", "cep": "01017911"}
#: URLs de homologação da página oficial da SEFAZ-SP: o registry do QR Code recusa outra em SP (`app.nfe.qrcode_uf`).
URLS_SP = {
    "url_qrcode": "https://www.homologacao.nfce.fazenda.sp.gov.br/qrcode",
    "url_consulta": "https://www.homologacao.nfce.fazenda.sp.gov.br/consulta",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
def fonte_resolvida(monkeypatch):
    """Dublê do que a fonte ainda não dá: a definição SOAP do RecepcaoEPEC e um endereço completo."""
    monkeypatch.setattr(
        nfce_epec,
        "SERVICO_RECEPCAO",
        replace(servicos_soap.NFE_RECEPCAO_EVENTO, nome="teste.nfce.recepcao_epec"),
    )
    monkeypatch.setitem(nfce_epec.ENDERECOS, (nfce_epec.RECEPCAO, "2"), URL_EPEC)


@pytest.fixture
async def autorizacao_sp(sessao_db, tenant_pronto):
    sessao_db.add(
        WebserviceSefaz(
            uf="SP",
            modelo="65",
            ambiente="2",
            servico=ServicoSefaz.NFE_AUTORIZACAO,
            url=URL_AUTORIZACAO,
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://portal.fazenda.sp.gov.br/servicos/nfce/Paginas/WebServices.aspx",
        )
    )
    await sessao_db.commit()


def _pedido_sp(**extra) -> dict:
    corpo = _pedido(tipo_emissao="4", contingencia=CONTINGENCIA, **{**URLS_SP, **extra})
    corpo["emitente"] = {**copy.deepcopy(corpo["emitente"]), **SP}
    corpo["destinatario"] = {**copy.deepcopy(corpo["destinatario"]), **SP}
    return corpo


def _chave(corpo: bytes) -> str:
    achado = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
    assert achado is not None
    return achado.group(1).decode()


def epec_ret(cstat: str, *, protocolo: str = "535260000000001", pendentes: tuple[str, ...] = ()):
    async def responde(*, url, corpo, timeout_s):
        bruto = retorno_evento(
            chave=_chave(corpo), tipo="110140", cstat=cstat, motivo="Retorno", protocolo=protocolo
        )
        extra = "".join(f"<chNFePend>{c}</chNFePend>" for c in pendentes)
        return bruto.replace(b"</nProt></infEvento>", f"</nProt>{extra}</infEvento>".encode())

    return responde


class Sefaz:
    def __init__(self) -> None:
        self.epec: list[bytes] = []
        self.autorizacoes: list[bytes] = []
        self.resposta_epec = epec_ret("136")

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if url == URL_EPEC:
            self.epec.append(corpo)
            if isinstance(self.resposta_epec, Exception):
                raise self.resposta_epec
            return await self.resposta_epec(url=url, corpo=corpo, timeout_s=timeout_s)
        assert url == URL_AUTORIZACAO, url
        self.autorizacoes.append(corpo)
        return await autorizar_com_protocolo_completo(url=url, corpo=corpo, timeout_s=timeout_s)


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falsa = Sefaz()
    transporte_falso["impl"] = falsa
    return falsa


def _cab(tenant_pronto, chave: str) -> dict:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": chave}


async def _emitir(cliente, tenant_pronto, chave: str = "nfce-epec-0001", **extra):
    return await cliente.post(
        "/v1/nfce/emitir", json=_pedido_sp(**extra), headers=_cab(tenant_pronto, chave)
    )


async def _linha(sessao_db, chave: str) -> DocumentoContingencia:
    linha = await sessao_db.scalar(
        select(DocumentoContingencia)
        .where(DocumentoContingencia.chave == chave)
        .execution_options(populate_existing=True)
    )
    assert linha is not None
    return linha


async def _documentos(sessao_db) -> int:
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))


async def test_sem_a_fonte_completa_recusa_antes_de_gastar_numero(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 501, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    pendencias = corpo["pendencias"]
    assert any(".asm'" in p and "RecepcaoEPEC.asm" in p for p in pendencias)
    assert nfce_epec.PENDENCIA_WSDL.format(servico="RecepcaoEPEC") in pendencias
    assert nfce_epec.PENDENCIA_CABECALHO in pendencias
    assert sefaz.epec == [] and await _documentos(sessao_db) == 0

    servicos = await cliente.get("/v1/nfce/epec/servicos", headers=tenant_pronto["cabecalho"])
    assert servicos.status_code == 200, servicos.text
    lista = servicos.json()
    assert len(lista) == 4 and all(not s["utilizavel"] and s["pendencias"] for s in lista)
    homologacao_status = next(
        s for s in lista if s["servico"] == "EPECStatusServico" and s["ambiente"] == "homologacao"
    )
    assert homologacao_status["url_na_fonte"].endswith("EPECStatusServico.asmx")
    assert nfce_epec.PENDENCIA_LEIAUTE_STATUS in homologacao_status["pendencias"]


async def test_sucesso_danfe_regularizacao_e_repeticao_sem_reenvio(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida, autorizacao_sp
) -> None:
    servicos = (
        await cliente.get("/v1/nfce/epec/servicos", headers=tenant_pronto["cabecalho"])
    ).json()
    recepcao = next(
        s for s in servicos if s["servico"] == "RecepcaoEPEC" and s["ambiente"] == "homologacao"
    )
    assert recepcao["utilizavel"] is True and recepcao["pendencias"] == []

    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    chave = corpo["chave"]
    assert chave[34] == "4" and chave[20:22] == "65" and corpo["autorizada"] is False
    assert corpo["cstat"] == "136"
    cont = corpo["contingencia"]
    assert cont["modalidade"] == "EPEC" and cont["epec_protocolo"] == "535260000000001"
    emitido = datetime.fromisoformat(cont["emitido_em"])
    assert datetime.fromisoformat(cont["prazo_transmissao"]) == emitido + regras.UM_DIA

    (enviado,) = sefaz.epec
    env = etree.fromstring(enviado).find(f".//{{{NS}}}envEvento")
    validar_xml(etree.tostring(env), arquivo="eventoEPEC_v0.01.xsd", versao="epec-nfce-0.01")
    assert env.get("versao") == "0.01"
    det = env.find(f".//{{{NS}}}detEvento")
    assert [etree.QName(e).localname for e in det] == [
        "descEvento",
        "cOrgaoAutor",
        "tpAutor",
        "verAplic",
        "dhEmi",
        "tpNF",
        "IE",
        "dest",
        "vNF",
        "vICMS",
    ]
    assert det.findtext(f"{{{NS}}}cOrgaoAutor") == "35" and det.findtext(f"{{{NS}}}tpNF") == "1"
    assert det.findtext(f"{{{NS}}}dest/{{{NS}}}UF") == "SP"
    assert det.findtext(f"{{{NS}}}dest/{{{NS}}}CPF") == "11144477735"
    assert det.findtext(f"{{{NS}}}vNF") == "10.00"
    assert env.find(f".//{{{NS}}}infEvento").get("Id") == f"ID110140{chave}01"

    danfe = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert danfe.status_code == 200, danfe.text
    texto = colapsar(texto_normalizado(danfe.content))
    assert colapsar(TEXTO_EPEC_NFCE) in texto
    assert "535260000000001" in texto and "SEFAZ sem resposta no PDV" in texto

    # Repetir o EPEC registrado não envia nada.
    de_novo = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert de_novo.status_code == 200, de_novo.text
    assert de_novo.json()["epec_protocolo"] == "535260000000001" and len(sefaz.epec) == 1

    # Regularização: a NFC-e vai à SEFAZ-SP com a mesma chave e o mesmo XML (NT 2014.003 §05.1).
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    assert transmitida.json()["autorizado"] is True
    (autorizado,) = sefaz.autorizacoes
    assert f"NFe{chave}".encode() in autorizado
    assert (await _linha(sessao_db, chave)).status == "autorizada"

    # Outro tenant não enxerga nem reenvia este EPEC.
    outro = await tenant_com_escopo(cliente)
    alheio = await cliente.post(f"/v1/contingencia/{chave}/epec", headers=outro["cabecalho"])
    assert alheio.status_code == 404, alheio.text


async def test_rejeicao_bloqueia_o_danfe_e_o_reenvio_resolve(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida
) -> None:
    sefaz.resposta_epec = epec_ret("228")
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 201, resposta.text
    chave = resposta.json()["chave"]
    linha = await _linha(sessao_db, chave)
    assert (
        linha.status == "epec_recusado"
        and linha.epec_cstat == "228"
        and linha.epec_protocolo is None
    )
    danfe = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert danfe.status_code == 409, danfe.text

    sefaz.resposta_epec = epec_ret("136", protocolo="535260000000002")
    resolvido = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert resolvido.status_code == 200, resolvido.text
    assert resolvido.json()["status"] == "pendente"
    assert resolvido.json()["epec_protocolo"] == "535260000000002"


async def test_bloqueio_142_traz_as_chaves_pendentes(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida
) -> None:
    pendente = "35261211222333000181650010000000091400000001"
    sefaz.resposta_epec = epec_ret("142", pendentes=(pendente,))
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 201, resposta.text
    linha = await _linha(sessao_db, resposta.json()["chave"])
    assert linha.status == "epec_recusado" and linha.epec_cstat == "142"
    assert pendente in (linha.epec_motivo or "")


async def test_queda_grava_sem_epec_e_a_repeticao_com_485_nao_inventa_protocolo(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida
) -> None:
    sefaz.resposta_epec = TimeoutError("SEFAZ-SP sem resposta")
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    chave = (await sessao_db.scalar(select(FiscalDocument.chave))) or ""
    linha = await _linha(sessao_db, chave)
    assert linha.epec_protocolo is None and linha.status == "pendente"

    # O primeiro chegou: a SEFAZ responde duplicidade de numeração, sem protocolo.
    sefaz.resposta_epec = epec_ret("485")
    repetido = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["status"] == "pendente" and repetido.json()["epec_protocolo"] is None
    assert "124" in repetido.json()["epec_motivo"]
    danfe = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert danfe.status_code == 409, danfe.text


async def test_epec_vencido_bloqueia_novo_epec_sem_gastar_numero(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida
) -> None:
    primeira = await _emitir(cliente, tenant_pronto)
    assert primeira.status_code == 201, primeira.text
    chave = primeira.json()["chave"]
    await sessao_db.execute(
        update(DocumentoContingencia)
        .where(DocumentoContingencia.chave == chave)
        .values(prazo_transmissao=datetime.now(UTC) - timedelta(minutes=1))
    )
    await sessao_db.commit()

    segunda = await _emitir(cliente, tenant_pronto, chave="nfce-epec-0002")
    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["pendentes"] == [chave]
    assert await _documentos(sessao_db) == 1 and len(sefaz.epec) == 1


async def test_dois_pedidos_de_epec_ao_mesmo_tempo_enviam_um_so(
    cliente, tenant_pronto, sefaz, transporte_falso, sessao_db, fonte_resolvida, monkeypatch
) -> None:
    from app.api.v1 import contingencia as rota

    sefaz.resposta_epec = TimeoutError("sem resposta")
    await _emitir(cliente, tenant_pronto)
    chave = (await sessao_db.scalar(select(FiscalDocument.chave))) or ""
    sefaz.epec.clear()
    sefaz.resposta_epec = epec_ret("136")

    original = rota.travar
    chamadas = 0
    segundo_esperando = asyncio.Event()

    async def travar(sessao, tenant_id, alvo):
        nonlocal chamadas
        chamadas += 1
        if chamadas == 2:
            segundo_esperando.set()
        await original(sessao, tenant_id, alvo)

    async def segura(*, url, corpo, timeout_s):
        await asyncio.wait_for(segundo_esperando.wait(), timeout=30)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    monkeypatch.setattr(rota, "travar", travar)
    transporte_falso["impl"] = segura
    primeira, segunda = await asyncio.gather(
        cliente.post(f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]),
        cliente.post(f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]),
    )
    assert primeira.status_code == segunda.status_code == 200, (primeira.text, segunda.text)
    assert len(sefaz.epec) == 1
    assert (
        primeira.json()["epec_protocolo"] == segunda.json()["epec_protocolo"] == "535260000000001"
    )


async def test_gerar_em_epec_e_recusado(cliente, tenant_pronto, sessao_db) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_pedido_sp(), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    assert "/v1/nfce/emitir" in resposta.json()["detail"]
    assert await _documentos(sessao_db) == 0


CHAVE = "35261211222333000181650010000000014100000010"


def _evento(**mudar):
    dados = dict(
        chave=CHAVE,
        cnpj="11222333000181",
        uf="SP",
        ie="123456789012",
        valor_nf="10.00",
        valor_icms="0",
        ambiente="2",
        dh_emi="2026-12-15T10:00:00-03:00",
    )
    dados.update(mudar)
    return epec.montar_evento_nfce(**dados)


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        ({"chave": CHAVE[:20] + "55" + CHAVE[22:]}, "modelo 65"),
        ({"chave": CHAVE[:34] + "1" + CHAVE[35:]}, "tpEmis 4"),
        ({"dest_uf": "SP"}, "exatamente um"),
        ({"dest_uf": "SP", "dest_cpf": "1", "dest_cnpj": "2"}, "exatamente um"),
        ({"dest_cpf": "11144477735"}, "a UF dele"),
    ],
)
def test_evento_recusa_o_que_a_nt_recusa(mudar: dict, trecho: str) -> None:
    with pytest.raises(epec.ErroEPEC, match=trecho):
        _evento(**mudar)


def test_estrangeiro_vai_como_ex_e_sem_destinatario_nao_ha_dest() -> None:
    sem = _evento()
    assert sem.find(f".//{{{NS}}}dest") is None
    com = _evento(dest_uf="EX", dest_id_estrangeiro="AB12345")
    assert com.findtext(f".//{{{NS}}}dest/{{{NS}}}idEstrangeiro") == "AB12345"


@pytest.mark.parametrize(
    ("resultado", "status"),
    [
        (epec.ResultadoEPEC("128", None, "136", "ok", "535", chave="1" * 44), "pendente"),
        (epec.ResultadoEPEC("128", None, "136", "ok", "535", tp_evento="110111"), "pendente"),
        (epec.ResultadoEPEC("215", "Falha Schema", None, None, None), "epec_recusado"),
    ],
)
def test_136_de_outra_chave_ou_outro_evento_nao_registra(resultado, status) -> None:
    linha = DocumentoContingencia(chave=CHAVE, modelo="65", tp_emis="4", status="pendente")
    nfce_epec.anotar(linha, resultado)
    assert linha.status == status and linha.epec_protocolo is None


def test_retorno_de_lote_sem_evento_vira_recusa() -> None:
    bruto = retorno_nfe("<cStat>999</cStat>").replace(b"retEnviNFe", b"retEnvEvento")
    resultado = epec.interpretar_retorno(bruto)
    assert resultado.pendentes == () and resultado.cstat_evento is None


def _nfce_minima(dest: str) -> bytes:
    return (
        f'<NFe xmlns="{NS}"><infNFe Id="NFe{CHAVE}" versao="4.00"><ide><nNF>1</nNF>'
        "<dhEmi>2026-12-15T10:00:00-03:00</dhEmi><tpAmb>2</tpAmb></ide>"
        "<emit><CNPJ>11222333000181</CNPJ><enderEmit><UF>SP</UF></enderEmit><IE>123456789012</IE></emit>"
        f"{dest}<total><ICMSTot><vICMS>0.00</vICMS><vNF>10.00</vNF></ICMSTot></total></infNFe></NFe>"
    ).encode()


@pytest.mark.parametrize(
    ("dest", "uf", "campo"),
    [
        ("<dest><idEstrangeiro>AB12345</idEstrangeiro></dest>", "EX", "idEstrangeiro"),
        ("", None, None),
    ],
)
def test_evento_montado_da_nfce_estrangeiro_ou_sem_destinatario(dest, uf, campo) -> None:
    from app.certificates.cofre import CertificadoA1

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    env = etree.fromstring(
        nfce_epec.montar(_nfce_minima(dest), id_lote="1", certificado=certificado)
    )
    assert env.findtext(f".//{{{NS}}}dest/{{{NS}}}UF") == uf
    if campo:
        assert env.findtext(f".//{{{NS}}}dest/{{{NS}}}{campo}") == "AB12345"


async def test_fatura_em_erro_da_mesma_chave_e_reaproveitada(
    cliente, tenant_pronto, sefaz, sessao_db, fonte_resolvida
) -> None:
    from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
    from app.db.models.invoice import Invoice

    fatura = Invoice(
        tenant_id=tenant_pronto["tenant"]["id"],
        idempotency_key="nfce-epec-0001",
        status=StatusFatura.ERRO,
        tipo_documento=TipoDocumento.NFCE,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        valor_servico="0",
        descricao_servico="falhou antes do envio",
        competencia=None,
    )
    sessao_db.add(fatura)
    await sessao_db.commit()
    resposta = await _emitir(cliente, tenant_pronto)
    assert resposta.status_code == 201, resposta.text
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert documento.invoice_id == fatura.id
