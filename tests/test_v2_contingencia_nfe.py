"""Contingência da NF-e e da NFC-e pelo `/v2` (ONB-043, 050, 051, 060, 104 e 112): rota real, PostgreSQL real e
autorizadores dublês.

Regra fiscal: MOC 7.0 §3.3 (EPEC), Anexo III §2.1.2 (FS-DA) e §2.1.3 (SVC) e Anexo IV (off-line da NFC-e).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.contrato_v2.numeracao import representacao_canonica
from app.core.resiliencia import registro_padrao
from app.danfe.comum import TEXTO_EPEC, TEXTO_FSDA, TEXTO_VIA_ESTABELECIMENTO
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.nfe.validacao import ErroValidacaoNFe, validar_xml, validar_xsd
from lxml import etree
from sqlalchemy import func, select, update

from tests.contingencia_v2_comum import (
    ENTRADA,
    URL_AN,
    URL_NORMAL,
    URL_SVC,
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cai,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    epec,
    recusa,
    retransmissao_no_meio,
    rota,
)
from tests.contrato_v2_comum import NS, pedido, pedido_nfce, situacao
from tests.golden_pdf import colapsar, faixa_em_toda_folha, texto_normalizado
from tests.nfe_comum import retorno_stat, tenant_com_escopo

#: (modelo, tpEmis, modalidade) do que nasce sem autorização prévia.
SEM_AUTORIZACAO = [
    pytest.param("nfe", "4", "epec", id="epec"),
    pytest.param("nfe", "5", "fs_da", id="fs-da"),
    pytest.param("nfce", "9", "offline", id="offline"),
]
CALCULO = {
    "id": "00000000-0000-4000-8000-00000000000a",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}
CANCELAMENTO = {
    "tipo": "cancelamento",
    "idempotencia": "cancelar-0001",
    "dados": {"justificativa": "venda desfeita no balcao"},
}
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b"<soap:Reason><soap:Text>Erro</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    return autoridade


async def _em_contingencia(cliente, tenant, modelo: str, tp_emis: str, **extra) -> dict:
    corpo = corpo_em_contingencia(modelo, tp_emis, **extra)
    resposta = await emitir(cliente, tenant, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "em_contingencia", doc
    return doc


async def _linha(sessao_db) -> DocumentoContingencia:
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).execution_options(populate_existing=True)
    )
    assert linha is not None
    return linha


async def _quantos(sessao_db, modelo) -> int:
    return await sessao_db.scalar(select(func.count()).select_from(modelo))


async def _autorizados(sessao_db) -> int:
    return await sessao_db.scalar(
        select(func.count())
        .select_from(FiscalDocument)
        .where(FiscalDocument.xml_autorizado.is_not(None))
    )


# ---------------------------------------------------------------------------- o caminho inteiro


@pytest.mark.parametrize(("modelo", "tp_emis", "modalidade"), SEM_AUTORIZACAO)
async def test_onb_043_onb_050_onb_060_onb_104_onb_112_nasce_em_contingencia_e_sai_na_regularizacao(
    modelo, tp_emis, modalidade, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis)
    ref, chave = doc["referencia"], doc["chave"]
    assert chave[34] == tp_emis and doc["prova"]["nProt"] is None and sefaz.quantas("envio") == 0
    bloco = doc["contingencia"]
    assert (bloco["modalidade"], bloco["tpEmis"]) == (modalidade, tp_emis)
    assert (bloco["situacao"], bloco["autorizador"]) == ("pendente", "normal")
    assert bloco["xJust"] == ENTRADA["xJust"] and bloco["fora_do_prazo"] is False
    assert datetime.fromisoformat(bloco["dhCont"]) == datetime.fromisoformat(ENTRADA["dhCont"])
    assert (bloco["prazo_transmissao"] is None) == (modalidade == "fs_da")
    entrada = [
        ("documento.estado_alterado", "em_contingencia"),
        ("contingencia.entrou", "em_contingencia"),
    ]
    assert await avisos(sessao_db, ref) == entrada

    # O XML servido é o assinado, que é o documento que circula: com hash, válido no XSD e com dhCont/xJust.
    xml = await rota(cliente, tenant_pronto, modelo, ref, "/xml")
    assert xml.status_code == 200, xml.text
    assert xml.headers["x-sha256"] == hashlib.sha256(xml.content).hexdigest()
    validar_xsd(xml.content)
    ide = etree.fromstring(xml.content).find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}tpEmis") == tp_emis
    assert ide.findtext(f"{{{NS}}}xJust") == ENTRADA["xJust"]

    # Enquanto não é autorizada: nem cancelar, nem substituir (ONB-021, ONB-040).
    cedo = await rota(cliente, tenant_pronto, modelo, ref, "/eventos", json=CANCELAMENTO)
    assert cedo.status_code == 409 and cedo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    outra = (pedido if modelo == "nfe" else pedido_nfce)(
        ambiente="homologacao", substitui_referencia=ref
    )
    recusada = await emitir(cliente, tenant_pronto, modelo, outra)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"

    # Reconsultar o que nunca foi enviado não pergunta nada, e não muda nada.
    igual = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert igual["estado"] == "em_contingencia" and sefaz.quantas("consulta") == 0

    enviada = await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    assert enviada.status_code == 200, enviada.text
    autorizada = enviada.json()
    assert autorizada["estado"] == "autorizado" and autorizada["chave"] == chave
    assert autorizada["prova"]["nProt"] and autorizada["contingencia"]["situacao"] == "autorizada"
    assert sefaz.chamadas[-1][0] == "envio" and sefaz.chamadas[-1][2] == chave
    assert await avisos(sessao_db, ref) == [
        *entrada,
        ("documento.estado_alterado", "autorizado"),
        ("contingencia.saiu", "autorizado"),
    ]
    processado = await rota(cliente, tenant_pronto, modelo, ref, "/xml")
    validar_xml(processado.content, arquivo="procNFe_v4.00.xsd")

    # Repetir não envia de novo nem avisa; e agora o cancelamento vale.
    repetida = await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    assert repetida.json()["estado"] == "autorizado" and sefaz.quantas("envio") == 1
    assert len(await avisos(sessao_db, ref)) == 4
    sefaz.evento = cancelamento
    cancelada = await rota(cliente, tenant_pronto, modelo, ref, "/eventos", json=CANCELAMENTO)
    assert cancelada.status_code == 201 and cancelada.json()["estado"] == "registrado"
    assert (await rota(cliente, tenant_pronto, modelo, ref)).json()["estado"] == "cancelado"


@pytest.mark.parametrize(("modelo", "tp_emis", "modalidade"), SEM_AUTORIZACAO)
async def test_onb_020_043_mesma_referencia_em_contingencia_nao_emite_de_novo(
    modelo, tp_emis, modalidade, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    fixo = {"referencia": "a" * 32, "calculo": CALCULO}
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis, **fixo)
    antes = list(sefaz.chamadas)
    corpo = corpo_em_contingencia(modelo, tp_emis, **fixo)
    repetida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert repetida.json()["chave"] == doc["chave"]
    assert repetida.json()["contingencia"]["modalidade"] == modalidade
    outro_motivo = {**corpo, "xJust": "outro motivo da entrada"}
    normal = {k: v for k, v in corpo.items() if k not in ("tpEmis", "dhCont", "xJust")}
    for outro in (outro_motivo, normal):
        conflito = await emitir(cliente, tenant_pronto, modelo, outro)
        assert conflito.status_code == 409, conflito.text
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert sefaz.chamadas == antes and await _quantos(sessao_db, FiscalDocument) == 1


# ---------------------------------------------------------------------------- SVC


async def test_onb_104_svc_autoriza_consulta_e_cancela_na_svc(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "7"))
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    ref = doc["referencia"]
    assert doc["estado"] == "autorizado" and doc["chave"][34] == "7"
    assert [c[:2] for c in sefaz.chamadas] == [("status", URL_SVC), ("envio", URL_SVC)]
    bloco = doc["contingencia"]
    assert (bloco["modalidade"], bloco["autorizador"]) == ("svc", "SVC-RS")
    assert bloco["situacao"] == "autorizada" and bloco["prazo_transmissao"] is None
    # A SVC autoriza: a nota não passa por `em_contingencia`, e não há entrada nem saída a avisar.
    assert await avisos(sessao_db, ref) == [("documento.estado_alterado", "autorizado")]
    # Nada a transmitir depois (MOC 7.0 Anexo III §2.3.1).
    posterior = await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")
    assert posterior.status_code == 409 and sefaz.quantas("envio") == 1

    # A SVC não atende a CC-e (Anexo III §2.1.3.4 d): ela vai ao autorizador normal; o cancelamento, à SVC.
    sefaz.evento = cancelamento
    correcao = {
        "tipo": "carta_correcao",
        "idempotencia": "corrigir-0001",
        "dados": {"correcao": "endereco de entrega do destinatario"},
    }
    await rota(cliente, tenant_pronto, "nfe", ref, "/eventos", json=correcao)
    assert ("evento", URL_NORMAL) in [c[:2] for c in sefaz.chamadas]
    cancelada = await rota(cliente, tenant_pronto, "nfe", ref, "/eventos", json=CANCELAMENTO)
    assert cancelada.json()["estado"] == "registrado", cancelada.text
    assert [c[:2] for c in sefaz.chamadas if c[0] == "evento"][-1] == ("evento", URL_SVC)


@pytest.mark.parametrize("recebeu", [True, False], ids=["recebeu", "nao-recebeu"])
async def test_onb_104_queda_na_svc_e_resolvida_pela_consulta_na_svc(
    recebeu, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = sefaz.recebe_e_cai if recebeu else cai
    corpo = corpo_em_contingencia("nfe", "7")
    caiu = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    ref = corpo["referencia"]
    doc = (await rota(cliente, tenant_pronto, "nfe", ref)).json()
    assert doc["estado"] == "situacao_incerta"
    assert doc["contingencia"]["situacao"] == "sem_confirmacao"

    depois = (await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")).json()
    assert sefaz.chamadas[-1][:2] == ("consulta", URL_SVC)
    linha = await _linha(sessao_db)
    if recebeu:
        assert depois["estado"] == "autorizado" and linha.status == "autorizada"
    else:
        # 217 com a emissão terminada: nada chegou, a tentativa acabou sem nota e a linha não fica pendente.
        assert depois["estado"] == "erro_envio" and depois["rejeicao"]["cStat"] == "217"
        assert linha.status == "rejeitada" and linha.ultimo_cstat == "217"


async def test_onb_104_duplicidade_na_svc_fica_incerta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = recusa("204")
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "7"))
    assert resposta.json()["estado"] == "situacao_incerta"
    assert (await _linha(sessao_db)).status == "sem_confirmacao"
    sefaz.consulta = cai
    ref = resposta.json()["referencia"]
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")).status_code == 504
    # Resposta sem veredito: nem autorizada, nem 217. Nada muda.
    sefaz.consulta = lambda _c: situacao(resposta.json()["chave"], cstat="656")
    igual = await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")
    assert igual.json()["estado"] == "situacao_incerta", igual.text
    assert (await _linha(sessao_db)).status == "sem_confirmacao"


async def test_onb_104_svc_rejeitada_e_refeita_com_o_mesmo_numero(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = recusa("225")
    corpo = corpo_em_contingencia("nfe", "7")
    primeira = (await emitir(cliente, tenant_pronto, "nfe", corpo)).json()
    assert primeira["estado"] == "rejeitado" and primeira["contingencia"]["situacao"] == "rejeitada"
    sefaz.envio = Autoridade().envio
    nova = corpo_em_contingencia("nfe", "7", substitui_referencia=primeira["referencia"])
    segunda = (await emitir(cliente, tenant_pronto, "nfe", nova)).json()
    assert segunda["estado"] == "autorizado", segunda
    assert (segunda["numero"], segunda["chave"]) == (primeira["numero"], primeira["chave"])
    assert await _quantos(sessao_db, DocumentoContingencia) == 1


async def test_onb_104_soap_fault_na_svc_fica_sem_confirmacao(
    cliente, tenant_pronto, sefaz
) -> None:
    """O SOAP Fault não prova que a SVC não recebeu a NF-e: sem desfecho, a linha sem confirmação, como a queda."""
    sefaz.envio = lambda _corpo: FAULT
    corpo = corpo_em_contingencia("nfe", "7")
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is True
    doc = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert doc["estado"] == "situacao_incerta"
    assert doc["contingencia"]["situacao"] == "sem_confirmacao"


async def test_soap_fault_na_emissao_normal_fica_sem_desfecho(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.envio = lambda _corpo: FAULT
    corpo = pedido(ambiente="homologacao")
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert resposta.status_code == 504, resposta.text
    doc = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert doc["estado"] == "situacao_incerta" and doc["contingencia"] is None


async def test_soap_fault_atrasado_nao_apaga_a_autorizacao_que_a_consulta_provou(
    cliente, tenant_pronto, transporte_falso, sefaz
) -> None:
    corpo = pedido(ambiente="homologacao")

    async def autoriza_pela_consulta(**http) -> bytes:
        if b"<enviNFe" not in http["corpo"]:
            return await sefaz(**http)
        with pytest.raises(TimeoutError):
            sefaz.recebe_e_cai(http["corpo"])
        consultada = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
        assert consultada.json()["estado"] == "autorizado", consultada.text
        return FAULT

    transporte_falso["impl"] = autoriza_pela_consulta
    assert (await emitir(cliente, tenant_pronto, "nfe", corpo)).status_code == 504
    doc = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert doc["estado"] == "autorizado" and doc["rejeicao"] is None


async def test_onb_104_svc_fora_de_operacao_nao_emite(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.status = lambda _c: retorno_stat(
        "<tpAmb>2</tpAmb><cStat>113</cStat><xMotivo>Servico desativado</xMotivo>"
    )
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "7"))
    assert resposta.status_code == 502, resposta.text
    assert await _quantos(sessao_db, DocumentoV2) == 0 and sefaz.quantas("envio") == 0


# ---------------------------------------------------------------------------- nunca duas notas para a mesma venda


@pytest.mark.parametrize(
    ("modelo", "tp_emis"), [("nfe", "4"), ("nfe", "5"), ("nfe", "7"), ("nfce", "9")]
)
async def test_onb_021_043_queda_na_normal_e_contingencia_nunca_dao_duas_notas(
    modelo, tp_emis, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A emissão normal cai no meio. Enquanto o autorizador não diz que não a recebeu, a contingência da mesma venda é
    recusada; depois do 217, ela sai com outro número (MOC 7.0 Anexo IV §5, Anexo III §2.1.3.5 e §3.3.1)."""
    sefaz.envio = cai
    normal = (pedido if modelo == "nfe" else pedido_nfce)(ambiente="homologacao")
    assert (await emitir(cliente, tenant_pronto, modelo, normal)).status_code == 504
    ref = normal["referencia"]

    corpo = corpo_em_contingencia(modelo, tp_emis, substitui_referencia=ref)
    cedo = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert cedo.status_code == 409 and cedo.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    sefaz.consulta = cai
    assert (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).status_code == 504
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).status_code == 409

    sefaz.consulta = sefaz.pela_base
    consultada = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert consultada["estado"] == "erro_envio"
    sefaz.envio = Autoridade().envio
    doc = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()
    assert doc["numero"] == consultada["numero"] + 1, doc
    await rota(cliente, tenant_pronto, modelo, doc["referencia"], "/regularizar")
    final = (await rota(cliente, tenant_pronto, modelo, doc["referencia"])).json()
    assert final["estado"] == "autorizado" and await _autorizados(sessao_db) == 1


async def test_onb_021_a_normal_que_chegou_a_sefaz_impede_a_contingencia(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = sefaz.recebe_e_cai
    normal = pedido_nfce(ambiente="homologacao")
    await emitir(cliente, tenant_pronto, "nfce", normal)
    ref = normal["referencia"]
    consultada = await rota(cliente, tenant_pronto, "nfce", ref, "/reconsultar")
    assert consultada.json()["estado"] == "autorizado"
    corpo = corpo_em_contingencia("nfce", "9", substitui_referencia=ref)
    recusada = await emitir(cliente, tenant_pronto, "nfce", corpo)
    assert recusada.status_code == 409 and await _autorizados(sessao_db) == 1
    assert await _quantos(sessao_db, DocumentoContingencia) == 0


@pytest.mark.parametrize(("modelo", "tp_emis", "modalidade"), SEM_AUTORIZACAO)
async def test_onb_043_onb_112_217_depois_da_queda_nao_encerra_a_contingencia(
    modelo, tp_emis, modalidade, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A transmissão posterior cai. O 217 da consulta só diz que falta transmitir: o documento já circula."""
    await com_webhook(cliente, tenant_pronto)
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis)
    ref = doc["referencia"]
    sefaz.envio = cai
    caiu = await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    assert caiu.status_code == 504, caiu.text
    atual = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    assert atual["estado"] == "em_contingencia"
    assert atual["contingencia"]["situacao"] == "sem_confirmacao"
    assert (await rota(cliente, tenant_pronto, modelo, ref, "/xml")).status_code == 200

    consultada = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert consultada["estado"] == "em_contingencia" and sefaz.chamadas[-1][0] == "consulta"
    substituta = corpo_em_contingencia(modelo, tp_emis, substitui_referencia=ref)
    assert (await emitir(cliente, tenant_pronto, modelo, substituta)).status_code == 409

    sefaz.envio = Autoridade().envio
    enviada = (await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")).json()
    assert enviada["estado"] == "autorizado"
    assert [nome for nome, _, _ in sefaz.chamadas[-2:]] == ["consulta", "envio"]
    assert [tipo for tipo, _ in await avisos(sessao_db, ref)].count("contingencia.entrou") == 1


async def test_onb_112_transmissao_que_chegou_e_caiu_nao_e_reenviada(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    sefaz.envio = sefaz.recebe_e_cai
    await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    envios = sefaz.quantas("envio")
    resolvida = (await rota(cliente, tenant_pronto, "nfce", ref, "/reconsultar")).json()
    assert resolvida["estado"] == "autorizado" and sefaz.quantas("envio") == envios
    assert (await _linha(sessao_db)).status == "autorizada"


async def test_onb_032_consulta_sem_resposta_na_contingencia_nao_muda_nada(
    cliente, tenant_pronto, sefaz
) -> None:
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    sefaz.envio = sefaz.consulta = cai
    await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    resposta = await rota(cliente, tenant_pronto, "nfce", ref, "/reconsultar")
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    atual = (await rota(cliente, tenant_pronto, "nfce", ref)).json()
    assert atual["estado"] == "em_contingencia"


async def test_onb_043_autorizacao_achada_pela_v1_aparece_no_v2_com_o_aviso_de_saida(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    doc = await _em_contingencia(cliente, tenant_pronto, "nfce", "9")
    sefaz.envio = sefaz.recebe_e_cai
    await rota(cliente, tenant_pronto, "nfce", doc["referencia"], "/regularizar")
    v1 = await cliente.post(
        f"/v1/nfce/{doc['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert v1.status_code == 200, v1.text
    pendentes = await cliente.get("/v2/pendentes", headers=tenant_pronto["cabecalho"])
    assert pendentes.json()["total"] == 0
    lida = await rota(cliente, tenant_pronto, "nfce", doc["referencia"])
    assert lida.json()["estado"] == "autorizado"
    assert (await avisos(sessao_db, doc["referencia"]))[-1] == ("contingencia.saiu", "autorizado")


# ---------------------------------------------------------------------------- rejeição na regularização


@pytest.mark.parametrize(("modelo", "tp_emis", "modalidade"), SEM_AUTORIZACAO)
async def test_onb_022_043_rejeitada_na_regularizacao_e_refeita_com_o_mesmo_numero(
    modelo, tp_emis, modalidade, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """ "Se vier a ser rejeitada, gerar novamente o arquivo com a mesma numeração e série, sanando a irregularidade e
    transmitir novamente" (MOC 7.0 Anexo IV §5). O EPEC registrado é da chave: não sai de novo."""
    await com_webhook(cliente, tenant_pronto)
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis)
    ref = doc["referencia"]
    sefaz.envio = recusa("610", "Rejeicao: total divergente")
    rejeitada = (await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")).json()
    assert rejeitada["estado"] == "rejeitado"
    assert rejeitada["rejeicao"]["cStat"] == "610"
    assert (await avisos(sessao_db, ref))[-1] == ("contingencia.saiu", "rejeitado")
    assert (await rota(cliente, tenant_pronto, modelo, ref, "/xml")).status_code == 409

    nova = corpo_em_contingencia(modelo, tp_emis, substitui_referencia=ref)
    refeita = await emitir(cliente, tenant_pronto, modelo, nova)
    assert refeita.status_code == 201, refeita.text
    segunda = refeita.json()
    assert segunda["estado"] == "em_contingencia"
    assert (segunda["numero"], segunda["chave"]) == (doc["numero"], doc["chave"])
    assert sefaz.quantas("evento") == (1 if tp_emis == "4" else 0)
    linha = await _linha(sessao_db)
    assert linha.status == "pendente" and linha.ultimo_cstat is None
    if tp_emis == "4":
        assert segunda["contingencia"]["epec"]["nProt"] == "891260000000001"

    # A tentativa antiga não tem mais contingência a transmitir; só a nova.
    antiga = await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    assert antiga.status_code == 409, antiga.text
    sefaz.envio = Autoridade().envio
    final = await rota(cliente, tenant_pronto, modelo, segunda["referencia"], "/regularizar")
    assert final.json()["estado"] == "autorizado" and await _autorizados(sessao_db) == 1


@pytest.mark.parametrize(("modelo", "tp_emis"), [("nfe", "5"), ("nfce", "9")])
async def test_onb_021_retransmissao_que_comecou_antes_da_trava_impede_a_substituicao(
    modelo, tp_emis, cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis)
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, modelo, doc["referencia"], "/regularizar")
    retransmissao_no_meio(monkeypatch)
    montar = pedido if modelo == "nfe" else pedido_nfce
    nova = montar(ambiente="homologacao", substitui_referencia=doc["referencia"])
    recusada = await emitir(cliente, tenant_pronto, modelo, nova)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert await _quantos(sessao_db, FiscalDocument) == 1


async def test_onb_022_rejeitada_em_fsda_nao_devolve_o_numero_a_svc(
    cliente, tenant_pronto, sefaz
) -> None:
    """O número transmitido numa forma de emissão não vai em outra modalidade de contingência (MOC 7.0 Anexo III §2.1.3.5)."""
    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/regularizar")
    sefaz.envio = Autoridade().envio
    nova = corpo_em_contingencia("nfe", "7", substitui_referencia=doc["referencia"])
    pela_svc = (await emitir(cliente, tenant_pronto, "nfe", nova)).json()
    assert pela_svc["estado"] == "autorizado", pela_svc
    assert pela_svc["numero"] == doc["numero"] + 1


async def test_onb_021_a_rejeitada_substituida_por_nota_normal_nao_sai_mais(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Refeita em emissão normal numa série nova, a venda deixa a nota off-line rejeitada fora de uso, também no `/v1`."""
    doc = await _em_contingencia(cliente, tenant_pronto, "nfce", "9")
    ref = doc["referencia"]
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    sefaz.envio = Autoridade().envio
    nova = pedido_nfce(ambiente="homologacao", substitui_referencia=ref, serie=2)
    assert (await emitir(cliente, tenant_pronto, "nfce", nova)).json()["estado"] == "autorizado"
    envios = sefaz.quantas("envio")
    pela_v1 = f"/v1/contingencia/{doc['chave']}/transmitir"
    for resposta in (
        await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar"),
        await cliente.post(pela_v1, headers=tenant_pronto["cabecalho"]),
    ):
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefaz.quantas("envio") == envios and await _autorizados(sessao_db) == 1


async def test_onb_022_rejeitada_offline_volta_em_emissao_normal_com_o_mesmo_numero(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, "nfce", "9")
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, "nfce", doc["referencia"], "/regularizar")
    sefaz.envio = Autoridade().envio
    nova = pedido_nfce(ambiente="homologacao", substitui_referencia=doc["referencia"])
    segunda = (await emitir(cliente, tenant_pronto, "nfce", nova)).json()
    assert segunda["estado"] == "autorizado" and segunda["numero"] == doc["numero"]
    assert segunda["chave"] != doc["chave"] and segunda["contingencia"] is None


async def test_onb_043_retransmissao_da_rejeitada_em_voo_impede_a_substituicao(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A rejeitada pode ser transmitida de novo (causa externa sanada). Se essa tentativa fica sem resposta, ela volta a
    poder virar nota, e a substituição espera."""
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    sefaz.envio = sefaz.recebe_e_cai
    await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    assert (await rota(cliente, tenant_pronto, "nfce", ref)).json()["estado"] == "em_contingencia"
    nova = pedido_nfce(ambiente="homologacao", substitui_referencia=ref)
    assert (await emitir(cliente, tenant_pronto, "nfce", nova)).status_code == 409

    # O registro ainda diz rejeitado, mas a linha já marcou o envio: vale a linha.
    await sessao_db.execute(update(DocumentoV2).values(estado="rejeitado"))
    await sessao_db.commit()
    recusada = await emitir(cliente, tenant_pronto, "nfce", nova)
    assert recusada.status_code == 409
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"


async def test_onb_033_denegada_na_regularizacao_fica_denegada(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = recusa("302", "Uso Denegado")
    final = await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/regularizar")
    assert final.json()["estado"] == "denegado" and final.json()["rejeicao"]["cStat"] == "302"


# ---------------------------------------------------------------------------- EPEC


async def test_onb_104_epec_sem_resposta_fica_incerto_e_a_regularizacao_o_registra(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    caiu = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    assert "/regularizar" in caiu.json()["proxima_acao"]
    ref = corpo["referencia"]
    doc = (await rota(cliente, tenant_pronto, "nfe", ref)).json()
    assert doc["estado"] == "situacao_incerta" and doc["contingencia"]["epec"]["nProt"] is None
    assert await avisos(sessao_db, ref) == [("documento.estado_alterado", "situacao_incerta")]
    # Sem o protocolo do EPEC não há DANFE nem XML a entregar (MOC 7.0 §3.3.1).
    pdf = await rota(cliente, tenant_pronto, "nfe", ref, "/pdf")
    assert pdf.status_code == 409 and pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/xml")).status_code == 409
    # O 217 da nota não a devolve para `erro_envio`: o EPEC pode estar registrado.
    consultada = await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")
    assert consultada.json()["estado"] == "situacao_incerta" and sefaz.quantas("consulta") == 1

    sefaz.evento = epec()
    regular = (await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")).json()
    assert regular["estado"] == "em_contingencia" and sefaz.quantas("envio") == 0
    assert regular["contingencia"]["epec"]["nProt"] == "891260000000001"
    assert (await avisos(sessao_db, ref))[-1] == ("contingencia.entrou", "em_contingencia")
    assert sefaz.chamadas[-1][:2] == ("evento", URL_AN)


async def test_onb_104_epec_que_a_consulta_lista_e_registrado_com_o_protocolo(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    sefaz.consulta = sefaz.com_epec
    resposta = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    achado = resposta.json()
    assert achado["estado"] == "em_contingencia", achado
    assert achado["contingencia"]["epec"]["cStat"] == "136"
    assert achado["contingencia"]["epec"]["nProt"] == "891260000000001"
    assert sefaz.quantas("evento") == 1


async def test_onb_104_evento_de_outro_tipo_na_consulta_nao_vale_como_epec(
    cliente, tenant_pronto, sefaz
) -> None:
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    sefaz.consulta = lambda pedido_: sefaz.com_epec(pedido_).replace(b"110140", b"110110")
    lida = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")).json()
    assert lida["estado"] == "situacao_incerta"
    assert lida["contingencia"]["epec"]["nProt"] is None


async def test_onb_060_epec_recusado_depois_da_queda_nao_avisa_saida_sem_entrada(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    sefaz.evento = epec("142", None)
    await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/regularizar")
    assert await avisos(sessao_db, corpo["referencia"]) == [
        ("documento.estado_alterado", "situacao_incerta"),
        ("documento.estado_alterado", "rejeitado"),
    ]


async def test_onb_104_epec_registrado_durante_a_consulta_nao_e_regravado(
    cliente, tenant_pronto, transporte_falso, sefaz, sessao_db
) -> None:
    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    ref = corpo["referencia"]

    async def registra_no_meio(**http) -> bytes:
        if b"<consSitNFe" in http["corpo"]:
            transporte_falso["impl"], sefaz.evento = sefaz, epec("136", "891260000000002")
            await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")
            return sefaz.com_epec(http["corpo"])
        return await sefaz(**http)

    transporte_falso["impl"] = registra_no_meio
    lida = (await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")).json()
    assert lida["estado"] == "em_contingencia"
    assert lida["contingencia"]["epec"]["nProt"] == "891260000000002"


async def test_onb_104_epec_recusado_termina_sem_nota(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.evento = epec("142", None)
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "4"))
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "rejeitado" and doc["rejeicao"]["cStat"] == "142"
    assert doc["contingencia"]["situacao"] == "epec_recusado"
    # Recusado o EPEC, a venda sai em outra modalidade.
    nova = corpo_em_contingencia("nfe", "5", substitui_referencia=doc["referencia"])
    segunda = (await emitir(cliente, tenant_pronto, "nfe", nova)).json()
    assert segunda["estado"] == "em_contingencia"
    assert await _quantos(sessao_db, DocumentoContingencia) == 2


@pytest.mark.parametrize("existe", [True, False])
async def test_onb_104_epec_ja_registrado_sem_protocolo_segue_para_a_transmissao(
    existe, cliente, tenant_pronto, sefaz
) -> None:
    """573 sem protocolo: a nota vai, e quem sabe do EPEC é a SEFAZ (468 se ele não existe)."""
    sefaz.evento = epec("573", None)
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "4"))
    doc = resposta.json()
    assert doc["estado"] == "situacao_incerta" and doc["contingencia"]["epec"]["cStat"] == "573"
    if not existe:
        sefaz.envio = recusa("468", "NF-e com Tipo Emissao = 4, sem EPEC correspondente")
    final = await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/regularizar")
    assert final.json()["estado"] == ("autorizado" if existe else "rejeitado"), final.text
    assert sefaz.quantas("evento") == 1


async def test_onb_104_epec_registrado_prende_a_venda_ao_tpemis_4_e_a_chave(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "4")
    ref = doc["referencia"]
    sefaz.envio = recusa("610")
    await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")
    normal = pedido(ambiente="homologacao", substitui_referencia=ref)
    recusada = await emitir(cliente, tenant_pronto, "nfe", normal)
    assert recusada.status_code == 409 and "EPEC registrado" in recusada.text
    outro_mes = {"dhEmi": "2026-02-02T08:00:00-03:00"}
    for troca in ({"serie": 2}, outro_mes):
        nova = corpo_em_contingencia("nfe", "4", substitui_referencia=ref, **troca)
        resposta = await emitir(cliente, tenant_pronto, "nfe", nova)
        assert resposta.status_code == 422, resposta.text
        assert "chave do EPEC" in resposta.text
    assert (await _linha(sessao_db)).chave == doc["chave"]


@pytest.mark.parametrize(("modelo", "tp_emis"), [("nfe", "4"), ("nfe", "5"), ("nfce", "9")])
async def test_onb_104_onb_013_nota_rejeitada_e_refeita_com_a_data_de_emissao_original(
    cliente, tenant_pronto, sefaz, modelo, tp_emis
) -> None:
    """MOC 7.0, Anexo III, §2.3.2 (p. 20): mesma numeração e série, sem alterar a data de emissão. Esta é anterior à
    implantação do leiaute instalado, que é o que o autorizador valida hoje."""
    emissao = {"dhEmi": "2026-12-05T10:00:00-03:00"}
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis, **emissao)
    autoriza, sefaz.envio = sefaz.envio, recusa("610")
    final = await rota(cliente, tenant_pronto, modelo, doc["referencia"], "/regularizar")
    assert final.json()["estado"] == "rejeitado", final.text

    refeita = await _em_contingencia(
        cliente, tenant_pronto, modelo, tp_emis, substitui_referencia=doc["referencia"], **emissao
    )
    assert (refeita["numero"], refeita["serie"]) == (doc["numero"], doc["serie"])
    sefaz.envio = autoriza
    final = await rota(cliente, tenant_pronto, modelo, refeita["referencia"], "/regularizar")
    assert final.json()["estado"] == "autorizado", final.text
    xml = await rota(cliente, tenant_pronto, modelo, refeita["referencia"], "/xml")
    assert b"<dhEmi>2026-12-05T10:00:00-03:00</dhEmi>" in xml.content


async def test_onb_104_epec_com_destinatario_estrangeiro(cliente, tenant_pronto, sefaz) -> None:
    corpo = corpo_em_contingencia("nfe", "4")
    del corpo["destinatario"]["documento"]
    corpo["destinatario"]["idEstrangeiro"] = "AB123456"
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert resposta.status_code == 201, resposta.text
    evento = etree.fromstring(sefaz.eventos[0])
    assert evento.findtext(f".//{{{NS}}}dest/{{{NS}}}idEstrangeiro") == "AB123456"


async def test_onb_104_epec_sem_servico_do_an_nao_gasta_numero(
    cliente, tenant_pronto, sessao_db
) -> None:
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "4"))
    assert resposta.status_code == 501, resposta.text
    assert await _quantos(sessao_db, FiscalDocument) == 0


# ---------------------------------------------------------------------------- impresso


@pytest.mark.parametrize(
    ("modelo", "tp_emis", "textos"),
    [
        ("nfe", "4", (TEXTO_EPEC, "PROTOCOLO DE AUTORIZAÇÃO DO EPEC")),
        ("nfe", "5", (TEXTO_FSDA, "DADOS DA NF-E")),
        ("nfce", "9", ("EMITIDA EM CONTINGÊNCIA", "Pendente de autorização")),
    ],
)
@pytest.mark.parametrize("ambiente", ["homologacao", "simulacao"])
async def test_onb_051_impresso_de_cada_modalidade(
    ambiente, modelo, tp_emis, textos, cliente, tenant_pronto, sefaz
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis, ambiente=ambiente)
    ref = doc["referencia"]
    pdf = await rota(cliente, tenant_pronto, modelo, ref, "/pdf")
    assert pdf.status_code == 200, pdf.text
    texto = colapsar(texto_normalizado(pdf.content))
    for trecho in textos:
        assert trecho in texto
    if tp_emis == "4":
        # O número que o simulador devolve não sai como se fosse do Fisco.
        epec = doc["contingencia"]["epec"]["nProt"]
        assert (epec in texto) == (ambiente == "homologacao")
    assert faixa_em_toda_folha(pdf.content) == (ambiente == "simulacao")
    segunda_via = {"via": "estabelecimento"}
    segunda = await rota(cliente, tenant_pronto, modelo, ref, "/pdf", params=segunda_via)
    if modelo == "nfce":
        assert TEXTO_VIA_ESTABELECIMENTO in colapsar(texto_normalizado(segunda.content))
        assert TEXTO_VIA_ESTABELECIMENTO not in texto
    else:
        # A 2ª via é da NFC-e, e o simplificado não serve a estas modalidades (MOC 7.0 Anexo II §3.11).
        assert segunda.status_code == 422
        simplificado = {"formato": "simplificado"}
        simples = await rota(cliente, tenant_pronto, modelo, ref, "/pdf", params=simplificado)
        assert simples.status_code == 409, simples.text


# ---------------------------------------------------------------------------- pedido, prazo, simulação, tenant


@pytest.mark.parametrize(
    ("modelo", "troca", "codigo"),
    [
        ("nfe", {"tpEmis": "9"}, "PEDIDO_INVALIDO"),
        ("nfce", {"tpEmis": "6"}, "PEDIDO_INVALIDO"),
        ("nfce", {"tpEmis": "4"}, "PEDIDO_INVALIDO"),
        ("nfe", {"tpEmis": "7", "ambiente": "simulacao"}, "PEDIDO_INVALIDO"),
        ("nfe", {"tpEmis": "6"}, "PEDIDO_INVALIDO"),
        ("nfe", {"dhCont": "2099-01-01T00:00:00-03:00"}, "REGRA_LEIAUTE"),
        ("nfe", {"dhCont": None}, None),
        ("nfe", {"xJust": " " * 20}, None),
        ("nfe", {"tpEmis": "1"}, None),
        ("nfce", {"tpEmis": "1"}, None),
    ],
)
async def test_onb_043_pedido_de_contingencia_recusado_antes_do_numero(
    modelo, troca, codigo, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    corpo = {**corpo_em_contingencia(modelo, "5" if modelo == "nfe" else "9"), **troca}
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 422, resposta.text
    if codigo is not None:
        assert resposta.json()["codigo"] == codigo
    if troca == {"tpEmis": "1"}:
        assert "só existem com tpEmis diferente de 1" in resposta.text
    assert sefaz.chamadas == [] and await _quantos(sessao_db, FiscalDocument) == 0


async def test_onb_043_xml_fora_do_xsd_nao_gasta_numero(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    def recusa_do_xsd(_xml: bytes) -> None:
        raise ErroValidacaoNFe("elemento fora do leiaute")

    monkeypatch.setattr("app.contingencia.nfe.validar_xsd", recusa_do_xsd)
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo_em_contingencia("nfce", "9"))
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"
    monkeypatch.undo()
    doc = await _em_contingencia(cliente, tenant_pronto, "nfce", "9")
    assert doc["numero"] == 1


async def test_onb_112_epec_da_nfce_em_sp_diz_o_que_falta_na_fonte(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    corpo = corpo_em_contingencia("nfce", "4")
    corpo["emitente"].update(uf="SP", codigo_municipio="3550308", municipio="Sao Paulo")
    corpo["destinatario"] = None
    corpo["nfce"] = {}
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo)
    assert resposta.status_code == 501, resposta.text
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    assert await _quantos(sessao_db, FiscalDocument) == 0


def test_onb_021_a_emissao_normal_mantem_o_hash_das_referencias_ja_gravadas() -> None:
    antigo = {"referencia": "a" * 32, "natOp": "VENDA", "emitente": {"CRT": "3"}, "itens": [{}]}
    antigo["total"] = {"vNF_cents": 100}
    vazios = dict.fromkeys(("numero", "finalidade_numero", "dhCont", "xJust", "gPgtoVinc"))
    com_os_campos = {**antigo, **vazios, "tpEmis": "1"}
    com_os_campos["total"] = {"vNF_cents": 100, "vProdLiqTot_cents": None}
    assert representacao_canonica(com_os_campos) == antigo
    assert representacao_canonica({**com_os_campos, "tpEmis": "9"})["tpEmis"] == "9"


async def test_onb_112_prazo_vencido_aparece_e_a_autorizacao_fora_de_prazo_vale(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    ontem = datetime.now(UTC) - timedelta(hours=1)
    await sessao_db.execute(update(DocumentoContingencia).values(prazo_transmissao=ontem))
    await sessao_db.commit()
    vencida = (await rota(cliente, tenant_pronto, "nfce", ref)).json()
    assert vencida["estado"] == "em_contingencia" and vencida["contingencia"]["fora_do_prazo"]
    normal = sefaz.envio
    sefaz.envio = lambda corpo: normal(corpo).replace(b"<cStat>100<", b"<cStat>150<")
    final = (await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")).json()
    assert final["estado"] == "autorizado" and final["prova"]["cStat"] == "150"
    assert final["contingencia"]["fora_do_prazo"] is False


@pytest.mark.parametrize(("modelo", "tp_emis", "modalidade"), SEM_AUTORIZACAO)
async def test_onb_070_a_contingencia_simulada_nunca_vai_ao_autorizador_real(
    modelo, tp_emis, modalidade, cliente, tenant_pronto, sefaz
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, modelo, tp_emis, ambiente="simulacao")
    final = await rota(cliente, tenant_pronto, modelo, doc["referencia"], "/regularizar")
    assert final.json()["estado"] == "autorizado", final.text
    assert final.json()["autoridade"] == "simulador" and sefaz.chamadas == []


async def test_onb_070_simulacao_sem_desfecho_e_consultada_no_simulador(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, "nfce", "9", ambiente="simulacao")
    await sessao_db.execute(update(DocumentoContingencia).values(status="sem_confirmacao"))
    await sessao_db.commit()
    ref = doc["referencia"]
    consultada = await rota(cliente, tenant_pronto, "nfce", ref, "/reconsultar")
    assert consultada.json()["estado"] == "em_contingencia", consultada.text
    final = await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    assert final.json()["estado"] == "autorizado" and sefaz.chamadas == []


async def test_onb_070_epec_simulado_repetido_pela_v1_vai_ao_simulador(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "4", ambiente="simulacao")
    sem_protocolo = update(DocumentoContingencia).values(
        epec_protocolo=None, epec_registrado_em=None
    )
    await sessao_db.execute(sem_protocolo)
    await sessao_db.commit()
    v1 = f"/v1/contingencia/{doc['chave']}"
    repetido = await cliente.post(f"{v1}/epec", headers=tenant_pronto["cabecalho"])
    assert repetido.status_code == 200 and repetido.json()["epec_protocolo"], repetido.text
    assert sefaz.chamadas == []
    pdf = await cliente.get(f"{v1}/representacao", headers=tenant_pronto["cabecalho"])
    assert faixa_em_toda_folha(pdf.content)


async def test_onb_074_regularizar_respeita_tenant_escopo_e_documento(
    cliente, tenant_pronto, sefaz
) -> None:
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    outro = await tenant_com_escopo(cliente)
    for sufixo in ("", "/xml", "/pdf", "/reconsultar", "/regularizar"):
        assert (await rota(cliente, outro, "nfce", ref, sufixo)).status_code == 404, sufixo
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")).status_code == 404
    assert (await rota(cliente, tenant_pronto, "bpe", ref, "/regularizar")).status_code == 501
    normal = pedido(ambiente="homologacao")
    await emitir(cliente, tenant_pronto, "nfe", normal)
    sem = await rota(cliente, tenant_pronto, "nfe", normal["referencia"], "/regularizar")
    assert sem.status_code == 409 and "não foi emitido em contingência" in sem.text

    envios = sefaz.quantas("envio")
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": ["leitura"]},
        headers=tenant_pronto["cabecalho"],
    )
    leitor = {"cabecalho": {"X-API-Key": rotacao.json()["api_key"]}}
    assert (await rota(cliente, leitor, "nfce", ref)).status_code == 200
    assert (await rota(cliente, leitor, "nfce", ref, "/regularizar")).status_code == 403
    assert sefaz.quantas("envio") == envios


async def test_onb_070_contingencia_em_producao_passa_pela_mesma_trava(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = corpo_em_contingencia("nfce", "9", ambiente="producao")
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo)
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"


async def test_onb_041_capacidades_contingencia_e_pendentes_dizem_o_que_o_motor_faz(
    cliente, tenant_pronto, sefaz
) -> None:
    cab = tenant_pronto["cabecalho"]
    modelos = (await cliente.get("/v2/capacidades", headers=cab)).json()["modelos"]
    contingencias = {m["modelo"]: m["contingencia"] for m in modelos if m["contingencia"]}
    assert contingencias == {
        "nfe": ["svc", "epec", "fs_da"],
        "nfce": ["offline"],
        "cte": ["offline", "svc"],
        "cteos": ["offline", "svc"],
        "cte-simplificado": ["offline", "svc"],
        "mdfe": ["offline"],
        "dce": ["offline"],
        "nfcom": ["offline"],
        "nfag": ["offline"],
        "nfgas": ["offline"],
    }
    transmitem = {m["modelo"] for m in modelos if m["servicos"]["contingencia_transmitida"]}
    assert transmitem == set(contingencias)
    for modelo in contingencias:
        detalhe = (await cliente.get(f"/v2/{modelo}/contingencia?uf=SP", headers=cab)).json()
        rotas = [m["no_motor"] for m in detalhe["modalidades"] if m["transmite"]]
        assert rotas and all(f"/v2/{modelo}/documentos" in texto for texto in rotas)
    nfce = (await cliente.get("/v2/nfce/contingencia?uf=SP", headers=cab)).json()
    epec_sp = next(m for m in nfce["modalidades"] if m["tpEmis"] == "4")
    assert epec_sp["transmite"] is False and "SEFAZ-SP" in epec_sp["motivo"]

    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "5")
    itens = (await cliente.get("/v2/pendentes", headers=cab)).json()["itens"]
    assert {(i["origem"], i["estado"], i["chave"]) for i in itens} == {
        ("documento_v2", "em_contingencia", doc["chave"]),
        ("contingencia", "pendente", doc["chave"]),
    }


async def test_onb_074_regularizar_documento_de_producao_passa_pela_trava_do_modelo(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref = (await _em_contingencia(cliente, tenant_pronto, "nfce", "9"))["referencia"]
    await sessao_db.execute(update(DocumentoContingencia).values(ambiente="1"))
    await sessao_db.commit()
    resposta = await rota(cliente, tenant_pronto, "nfce", ref, "/regularizar")
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert sefaz.chamadas == [] and (await _linha(sessao_db)).status == "pendente"


# ------------------------------------------------- a tentativa que cedeu a chave e chegou tarde ao autorizador

#: (modelo, tpEmis): a emissão normal da NF-e e da NFC-e, e a NF-e pela SVC-RS.
CHAVE_CEDIDA = [
    pytest.param("nfe", "1", id="nfe"),
    pytest.param("nfce", "1", id="nfce"),
    pytest.param("nfe", "7", id="svc"),
]


def _corpo_cedente(modelo: str, tp_emis: str, **extra) -> dict:
    if tp_emis != "1":
        return corpo_em_contingencia(modelo, tp_emis, **extra)
    montar = pedido if modelo == "nfe" else pedido_nfce
    return montar(ambiente="homologacao", **extra)


async def _cedeu_e_chegou_tarde(cliente, tenant, sefaz, modelo: str, tp_emis: str):
    """A sai e cai sem resposta; a reconsulta logo depois recebe 217 e A termina `erro_envio`. B substitui A com outro
    conteúdo, herda número e `cNF` e sai com a mesma chave; nesse meio tempo o lote de A chega, e B recebe 204."""
    atrasado: dict[str, bytes] = {}

    def atrasa(corpo: bytes) -> bytes:
        atrasado[chave_de(corpo)] = corpo
        raise TimeoutError("a resposta se perdeu e o lote ainda não chegou")

    sefaz.envio = atrasa
    a = _corpo_cedente(modelo, tp_emis)
    assert (await emitir(cliente, tenant, modelo, a)).status_code == 504
    cedente = (await rota(cliente, tenant, modelo, a["referencia"], "/reconsultar")).json()
    assert cedente["estado"] == "erro_envio", cedente

    def chega_o_de_a(corpo: bytes) -> bytes:
        sefaz.recebidas.update(atrasado)
        return recusa("204", "Duplicidade de NF-e")(corpo)

    sefaz.envio = chega_o_de_a
    b = _corpo_cedente(
        modelo, tp_emis, substitui_referencia=a["referencia"], natOp="OUTRA NATUREZA"
    )
    herdeira = (await emitir(cliente, tenant, modelo, b)).json()
    assert herdeira["estado"] == "situacao_incerta", herdeira
    assert (herdeira["numero"], herdeira["chave"]) == (cedente["numero"], cedente["chave"])
    return a["referencia"], b["referencia"], cedente["chave"]


@pytest.mark.parametrize(("modelo", "tp_emis"), CHAVE_CEDIDA)
async def test_a_chave_volta_a_quem_o_autorizador_autorizou_e_a_substituta_termina_sem_nota(
    modelo, tp_emis, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(
        cliente, tenant_pronto, sefaz, modelo, tp_emis
    )

    b = await rota(cliente, tenant_pronto, modelo, ref_b, "/reconsultar")
    assert b.status_code == 200, b.text
    assert (b.json()["estado"], b.json()["chave"]) == ("rejeitado", None)
    assert b.json()["rejeicao"]["cStat"] == "204" and ref_a in b.json()["rejeicao"]["xMotivo"]
    a = (await rota(cliente, tenant_pronto, modelo, ref_a)).json()
    assert (a["estado"], a["chave"], a["prova"]["chave"]) == ("autorizado", chave, chave)
    assert a["prova"]["digVal"] == etree.fromstring(sefaz.recebidas[chave]).findtext(
        ".//{http://www.w3.org/2000/09/xmldsig#}DigestValue"
    )
    xml = await rota(cliente, tenant_pronto, modelo, ref_a, "/xml")
    assert xml.status_code == 200 and b"OUTRA NATUREZA" not in xml.content
    assert await _autorizados(sessao_db) == 1
    assert (await avisos(sessao_db, ref_a))[-1] == ("documento.estado_alterado", "autorizado")
    assert (await avisos(sessao_db, ref_b))[-1] == ("documento.estado_alterado", "rejeitado")
    if tp_emis != "1":
        linha = await _linha(sessao_db)
        documento_a = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == chave)
        )
        assert (linha.fiscal_document_id, linha.status) == (documento_a.id, "autorizada")

    # A nota de A é recuperável e cancelável pelo v2; B não recebe outra vez a chave nem o número.
    cancelada = await rota(cliente, tenant_pronto, modelo, ref_a, "/eventos", json=CANCELAMENTO)
    assert cancelada.status_code in (200, 201), cancelada.text
    repetida = await rota(cliente, tenant_pronto, modelo, ref_b, "/reconsultar")
    assert (repetida.json()["estado"], repetida.json()["chave"]) == ("rejeitado", None)


@pytest.mark.parametrize(("modelo", "tp_emis"), CHAVE_CEDIDA)
async def test_a_reconsulta_de_quem_cedeu_a_chave_pergunta_pela_substituta(
    modelo, tp_emis, cliente, tenant_pronto, sefaz
) -> None:
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(
        cliente, tenant_pronto, sefaz, modelo, tp_emis
    )
    a = await rota(cliente, tenant_pronto, modelo, ref_a, "/reconsultar")
    assert (a.status_code, a.json()["estado"], a.json()["chave"]) == (200, "autorizado", chave)
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (b["estado"], b["chave"]) == ("rejeitado", None)


@pytest.mark.parametrize(("modelo", "tp_emis"), CHAVE_CEDIDA)
async def test_chave_autorizada_para_xml_de_fora_da_cadeia_e_divergencia_explicita(
    modelo, tp_emis, cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(
        cliente, tenant_pronto, sefaz, modelo, tp_emis
    )
    estranho = re.sub(
        rb"<DigestValue>[^<]+</DigestValue>",
        b"<DigestValue>" + b"A" * 27 + b"=</DigestValue>",
        sefaz.recebidas[chave],
        count=1,
    )
    assert estranho != sefaz.recebidas[chave]
    sefaz.recebidas[chave] = estranho
    for referencia in (ref_b, ref_a):
        resposta = await rota(cliente, tenant_pronto, modelo, referencia, "/reconsultar")
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZACAO_DE_OUTRO_XML"
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (b["estado"], b["chave"]) == ("situacao_incerta", chave)
    assert b["rejeicao"]["codigo"] == "AUTORIZACAO_DE_OUTRO_XML"
    a = (await rota(cliente, tenant_pronto, modelo, ref_a)).json()
    assert (a["estado"], a["chave"]) == ("erro_envio", None)
    assert await _autorizados(sessao_db) == 0


async def test_refeita_em_outro_tpemis_tem_outra_chave_e_a_anterior_fica_com_a_dela(
    cliente, tenant_pronto, sefaz
) -> None:
    """FS-DA rejeitada na transmissão posterior e refeita na emissão normal com o mesmo número: o `tpEmis` é campo da
    chave, então a chave nova é outra, e a anterior não a cede."""
    doc = await _em_contingencia(cliente, tenant_pronto, "nfe", "5")
    sefaz.envio = recusa("610", "Rejeicao: total divergente")
    rejeitada = (
        await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/regularizar")
    ).json()
    assert rejeitada["estado"] == "rejeitado"
    sefaz.envio = Autoridade().envio
    normal = pedido(ambiente="homologacao", substitui_referencia=doc["referencia"])
    refeita = (await emitir(cliente, tenant_pronto, "nfe", normal)).json()
    assert refeita["estado"] == "autorizado" and refeita["numero"] == doc["numero"], refeita
    assert refeita["chave"][34] == "1" and refeita["chave"] != doc["chave"]
    anterior = (await rota(cliente, tenant_pronto, "nfe", doc["referencia"])).json()
    assert anterior["chave"] == doc["chave"]


async def test_svc_refeita_com_outro_numero_nao_leva_a_linha_nem_a_chave_da_anterior(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = recusa("225")
    primeira = (
        await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "7"))
    ).json()
    assert primeira["estado"] == "rejeitado"
    sefaz.envio = Autoridade().envio
    nova = corpo_em_contingencia(
        "nfe",
        "7",
        substitui_referencia=primeira["referencia"],
        numero=900,
        finalidade_numero="regularizacao",
    )
    segunda = (await emitir(cliente, tenant_pronto, "nfe", nova)).json()
    assert segunda["estado"] == "autorizado" and segunda["numero"] == 900, segunda
    assert segunda["chave"] != primeira["chave"]
    anterior = (await rota(cliente, tenant_pronto, "nfe", primeira["referencia"])).json()
    assert anterior["chave"] == primeira["chave"]
    linhas = (await sessao_db.scalars(select(DocumentoContingencia))).all()
    assert sorted(linha.chave for linha in linhas) == sorted((primeira["chave"], segunda["chave"]))


@pytest.mark.parametrize("quem_pergunta", ["substituta", "primeira"])
async def test_a_chave_volta_a_quem_assinou_mesmo_duas_tentativas_atras(
    quem_pergunta, cliente, tenant_pronto, sefaz
):
    """A0 e A1 cederam a chave, uma depois da outra, e o lote que chega é o de A0: é a ela que a autorização volta,
    não à tentativa mais próxima da cadeia."""
    atrasado: dict[str, bytes] = {}

    def atrasa(corpo: bytes) -> bytes:
        atrasado.setdefault(chave_de(corpo), corpo)
        raise TimeoutError("a resposta se perdeu e o lote ainda não chegou")

    sefaz.envio = atrasa
    a0 = pedido(ambiente="homologacao")
    assert (await emitir(cliente, tenant_pronto, "nfe", a0)).status_code == 504
    assert (await rota(cliente, tenant_pronto, "nfe", a0["referencia"], "/reconsultar")).json()[
        "estado"
    ] == "erro_envio"
    a1 = pedido(ambiente="homologacao", substitui_referencia=a0["referencia"], natOp="SEGUNDA")
    assert (await emitir(cliente, tenant_pronto, "nfe", a1)).status_code == 504
    cedente = (await rota(cliente, tenant_pronto, "nfe", a1["referencia"], "/reconsultar")).json()
    assert cedente["estado"] == "erro_envio"

    def chega_o_de_a0(corpo: bytes) -> bytes:
        sefaz.recebidas.update(atrasado)
        return recusa("204", "Duplicidade de NF-e")(corpo)

    sefaz.envio = chega_o_de_a0
    b = pedido(ambiente="homologacao", substitui_referencia=a1["referencia"], natOp="TERCEIRA")
    assert (await emitir(cliente, tenant_pronto, "nfe", b)).json()["chave"] == cedente["chave"]
    # A reconsulta da primeira passa pela segunda, que também cedeu a chave, até a substituta que a tem.
    perguntada = b["referencia"] if quem_pergunta == "substituta" else a0["referencia"]
    resposta = await rota(cliente, tenant_pronto, "nfe", perguntada, "/reconsultar")
    assert resposta.status_code == 200, resposta.text
    assert (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()[
        "estado"
    ] == "rejeitado"
    estados = {
        ref: (await rota(cliente, tenant_pronto, "nfe", ref)).json()
        for ref in (a0["referencia"], a1["referencia"])
    }
    assert (estados[a0["referencia"]]["estado"], estados[a0["referencia"]]["chave"]) == (
        "autorizado",
        cedente["chave"],
    )
    assert (estados[a1["referencia"]]["estado"], estados[a1["referencia"]]["chave"]) == (
        "erro_envio",
        None,
    )
