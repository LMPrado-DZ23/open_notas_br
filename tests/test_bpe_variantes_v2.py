"""`/v2/bpe-tm/documentos` e `/v2/bpe-ta/documentos`: o BP-e TM e o TA no contrato v2 (ONB-210 e seguintes), com
simulador em processo (`simulacao`) ou transporte falso (`homologacao`). Nada sai da máquina."""

from __future__ import annotations

import io
import uuid

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.golden_pdf import faixa_em_toda_folha
from tests.test_bpe_rotas_v1 import _autorizador as _autorizador_v1
from tests.test_bpe_variantes_rotas_v1 import _ret
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
VAR = pytest.mark.parametrize("var", ["tm", "ta"])
JUSTIFICATIVA = {"justificativa": "passageiro desistiu da viagem"}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


def _rota(var: str) -> str:
    return f"/v2/bpe-{var}/documentos"


def pedido(var: str, **extra) -> dict:
    base = v.pedido(var)
    corpo = {
        "referencia": uuid.uuid4().hex,
        "ambiente": "simulacao",
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "dhEmi": c.MOMENTO.isoformat(),
        "emitente": base["emitente"],
        "documento": base["documento"],
    }
    corpo.update(extra)
    return corpo


async def _emitir(cliente, tenant, var, corpo):
    return await cliente.post(
        _rota(var),
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


@VAR
async def test_simulacao_autoriza_com_prova_de_15_digitos_e_leiaute(cliente, tenant, var) -> None:
    corpo = pedido(var)
    resposta = await _emitir(cliente, tenant, var, corpo)

    assert resposta.status_code == 201, resposta.text
    saida = resposta.json()
    assert saida["modelo"] == f"bpe-{var}" and saida["estado"] == "autorizado"
    assert saida["autoridade"] == "simulador"
    prova = saida["prova"]
    assert prova["cStat"] == "100" and len(prova["nProt"]) == 15 and prova["chave"][20:22] == "63"
    assert saida["numero"] == 1 and saida["calculo"] == corpo["calculo"]


@VAR
async def test_idempotencia_mesma_referencia_e_conflito_de_corpo(cliente, tenant, var) -> None:
    corpo = pedido(var)
    primeira = await _emitir(cliente, tenant, var, corpo)
    repetida = await _emitir(cliente, tenant, var, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert repetida.json()["chave"] == primeira.json()["chave"]
    outro = {**corpo, "serie": 2}
    conflito = await _emitir(cliente, tenant, var, outro)
    assert conflito.status_code == 409 and conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    divergente = await cliente.post(
        _rota(var), json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": "x" * 32}
    )
    assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"


@VAR
async def test_rejeicao_e_queda_da_simulacao(cliente, tenant, var) -> None:
    rejeitado = await _emitir(cliente, tenant, var, pedido(var, cenario_simulacao="rejeitar"))
    assert (
        rejeitado.json()["estado"] == "rejeitado" and rejeitado.json()["rejeicao"]["cStat"] == "999"
    )
    queda = await _emitir(cliente, tenant, var, pedido(var, cenario_simulacao="sem_resposta"))
    assert queda.status_code == 504 and queda.json()["pode_ter_sido_processada"] is True


@VAR
async def test_tentativa_nova_reaproveita_o_numero_da_rejeitada(cliente, tenant, var) -> None:
    primeira = pedido(var, cenario_simulacao="rejeitar")
    numero = (await _emitir(cliente, tenant, var, primeira)).json()["numero"]
    segunda = pedido(var, substitui_referencia=primeira["referencia"])
    refeita = await _emitir(cliente, tenant, var, segunda)
    assert refeita.json()["numero"] == numero and refeita.json()["estado"] == "autorizado"


@VAR
async def test_homologacao_transmite_ao_servico_da_variante(
    cliente, tenant, transporte_falso, var
) -> None:
    enviados: list[dict] = []
    _autorizador_v1(transporte_falso, recepcao=lambda corpo: _ret(corpo), enviados=enviados)
    corpo = pedido(var, ambiente="homologacao")

    resposta = await _emitir(cliente, tenant, var, corpo)

    assert resposta.status_code == 201 and resposta.json()["estado"] == "autorizado"
    assert resposta.json()["autoridade"] == "sefaz"
    assert [e["url"] for e in enviados] == [v.VARIANTES[var]["url"]]
    consulta = await cliente.get(f"{_rota(var)}/{corpo['referencia']}", headers=tenant["cabecalho"])
    assert consulta.json()["estado"] == "autorizado"


@VAR
async def test_prova_de_outra_chave_nao_autoriza_e_reconsulta_resolve(
    cliente, tenant, transporte_falso, var
) -> None:
    _autorizador_v1(transporte_falso, recepcao=lambda corpo: _ret(corpo, chave="1" * 44))
    corpo = pedido(var, ambiente="homologacao")
    resposta = await _emitir(cliente, tenant, var, corpo)
    assert (
        resposta.json()["estado"] == "rejeitado" or resposta.json()["estado"] == "situacao_incerta"
    )
    estado = resposta.json()["estado"]
    chave = resposta.json()["chave"]
    if estado == "situacao_incerta":
        _autorizador_v1(
            transporte_falso,
            recepcao=lambda corpo: _ret(corpo),
            consulta=lambda xml: c.ret_cons_sit(chave),
        )
        reconsultado = await cliente.post(
            f"{_rota(var)}/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
        )
        assert reconsultado.json()["estado"] == "autorizado"


@VAR
async def test_soap_fault_fica_sem_desfecho_como_a_queda(
    cliente, tenant, transporte_falso, var
) -> None:
    from tests.test_bpe_rotas_v1 import FAULT

    _autorizador_v1(transporte_falso, recepcao=lambda corpo: FAULT)
    fault = await _emitir(cliente, tenant, var, pedido(var, ambiente="homologacao"))
    assert fault.status_code == 504 and fault.json()["pode_ter_sido_processada"] is True
    registro = (
        await cliente.get(
            f"{_rota(var)}/{fault.json().get('referencia', '')}", headers=tenant["cabecalho"]
        )
        if fault.json().get("referencia")
        else None
    )
    assert registro is None or registro.status_code in (200, 404)


@VAR
async def test_outro_tenant_nao_ve_o_documento(cliente, tenant, sessao_db, var) -> None:
    corpo = pedido(var)
    await _emitir(cliente, tenant, var, corpo)
    outro = await c.tenant_bpe(cliente, sessao_db)
    rotas = (
        f"{_rota(var)}/{corpo['referencia']}",
        f"{_rota(var)}/{corpo['referencia']}/eventos",
    )
    for rota in rotas:
        assert (await cliente.get(rota, headers=outro["cabecalho"])).status_code == 404
    assert (
        await cliente.post(f"{rotas[0]}/reconsultar", headers=outro["cabecalho"])
    ).status_code == 404
    # O BP-e normal não enxerga a referência da variante.
    assert (
        await cliente.get(f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"])
    ).status_code == 404


@VAR
async def test_producao_recusada_ate_a_homologacao_real(cliente, tenant, sessao_db, var) -> None:
    sem = await _emitir(cliente, tenant, var, pedido(var, ambiente="producao"))
    assert sem.status_code == 403 and sem.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    registro.producao_modelos = [f"bpe-{var}"]
    registro.api_key_escopos = ["leitura", "emissao", "producao"]
    await sessao_db.commit()
    habilitado = await _emitir(cliente, tenant, var, pedido(var, ambiente="producao"))
    assert habilitado.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


@VAR
async def test_regra_do_leiaute_recusa_sem_gravar(cliente, tenant, sessao_db, var) -> None:
    corpo = pedido(var)
    corpo["emitente"]["CNPJ"] = "11111111111111"
    resposta = await _emitir(cliente, tenant, var, corpo)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(DocumentoV2))).all() == []


async def test_tm_xml_processado_e_ta_protocolo_e_xml_assinado(cliente, tenant) -> None:
    tm, ta = pedido("tm"), pedido("ta")
    await _emitir(cliente, tenant, "tm", tm)
    await _emitir(cliente, tenant, "ta", ta)
    xml = await cliente.get(f"{_rota('tm')}/{tm['referencia']}/xml", headers=tenant["cabecalho"])
    assert xml.status_code == 200 and erros_xsd(xml.content, "bpe-1.00/procBPeTM_v1.00.xsd") == []
    prot = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/protocolo", headers=tenant["cabecalho"]
    )
    assert prot.status_code == 200 and etree.fromstring(prot.content).tag == f"{NS}protBPe"
    assinado = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/xml-assinado", headers=tenant["cabecalho"]
    )
    assert etree.fromstring(assinado.content).tag == f"{NS}BPeTA"
    # A rota do processado não existe no TA: a genérica responde que a operação não é do modelo.
    ausente = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert ausente.status_code == 409 and ausente.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


async def test_sem_prova_nao_ha_protocolo_nem_xml(cliente, tenant) -> None:
    tm = pedido("tm", cenario_simulacao="rejeitar")
    ta = pedido("ta", cenario_simulacao="rejeitar")
    await _emitir(cliente, tenant, "tm", tm)
    await _emitir(cliente, tenant, "ta", ta)
    xml = await cliente.get(f"{_rota('tm')}/{tm['referencia']}/xml", headers=tenant["cabecalho"])
    prot = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/protocolo", headers=tenant["cabecalho"]
    )
    assert xml.status_code == 409 and prot.status_code == 409
    # O assinado existe mesmo sem prova.
    assinado = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/xml-assinado", headers=tenant["cabecalho"]
    )
    assert assinado.status_code == 200


async def test_xml_assinado_sem_documento_e_409(cliente, tenant, sessao_db) -> None:
    ta = pedido("ta")
    await _emitir(cliente, tenant, "ta", ta)
    registro = (await sessao_db.scalars(select(DocumentoV2))).one()
    registro.fiscal_document_id = None
    await sessao_db.commit()
    resposta = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/xml-assinado", headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 409


async def test_ta_pdf_dabpe_com_marca_de_simulacao_e_304_e_tm_nao_tem_pdf(cliente, tenant) -> None:
    ta, tm = pedido("ta"), pedido("tm")
    await _emitir(cliente, tenant, "ta", ta)
    await _emitir(cliente, tenant, "tm", tm)
    rota = f"{_rota('ta')}/{ta['referencia']}/pdf"
    pdf = await cliente.get(rota, headers=tenant["cabecalho"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    texto = "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert faixa_em_toda_folha(pdf.content) and "Documento Auxiliar do Bilhete" in " ".join(
        texto.split()
    )
    igual = await cliente.get(
        rota, headers={**tenant["cabecalho"], "If-None-Match": pdf.headers["etag"]}
    )
    assert igual.status_code == 304
    sem = await cliente.get(f"{_rota('tm')}/{tm['referencia']}/pdf", headers=tenant["cabecalho"])
    assert sem.status_code == 409 and sem.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"


async def test_ta_pdf_sem_xml_e_409(cliente, tenant, sessao_db) -> None:
    ta = pedido("ta")
    await _emitir(cliente, tenant, "ta", ta)
    registro = (await sessao_db.scalars(select(DocumentoV2))).one()
    registro.fiscal_document_id = None
    await sessao_db.commit()
    resposta = await cliente.get(
        f"{_rota('ta')}/{ta['referencia']}/pdf", headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 409


async def _evento(cliente, tenant, var, referencia, **extra):
    corpo = {"tipo": "cancelamento", "idempotencia": "cancel-0001", "dados": JUSTIFICATIVA, **extra}
    return await cliente.post(
        f"{_rota(var)}/{referencia}/eventos", json=corpo, headers=tenant["cabecalho"]
    )


@VAR
async def test_cancelamento_com_prova_xml_do_evento_e_idempotencia(cliente, tenant, var) -> None:
    corpo = pedido(var)
    await _emitir(cliente, tenant, var, corpo)
    ref = corpo["referencia"]

    evento = await _evento(cliente, tenant, var, ref)

    assert evento.status_code == 201, evento.text
    assert evento.json()["estado"] == "registrado" and evento.json()["sequencia"] == 1
    assert evento.json()["prova_evento"]["tpEvento"] == "110111"
    documento = await cliente.get(f"{_rota(var)}/{ref}", headers=tenant["cabecalho"])
    assert documento.json()["estado"] == "cancelado"
    xml = await cliente.get(
        f"{_rota(var)}/{ref}/eventos/cancelamento/1/xml", headers=tenant["cabecalho"]
    )
    assert erros_xsd(xml.content, "bpe-1.00/procEventoBPe_v1.00.xsd") == []
    repetido = await _evento(cliente, tenant, var, ref)
    assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
    conflito = await _evento(
        cliente, tenant, var, ref, dados={"justificativa": "outra justificativa longa"}
    )
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    linha = await cliente.get(f"{_rota(var)}/{ref}/eventos", headers=tenant["cabecalho"])
    assert [e["estado"] for e in linha.json()] == ["registrado"]


@VAR
async def test_evento_vedado_ou_pendente_da_variante(cliente, tenant, var) -> None:
    corpo = pedido(var)
    await _emitir(cliente, tenant, var, corpo)
    ref = corpo["referencia"]
    casos = {
        "tm": {"nao_embarque": 422, "excesso_bagagem": 422, "alteracao_poltrona": 422},
        "ta": {"alteracao_poltrona": 422, "excesso_bagagem": 422, "ajuste_bpe_ta": 409},
    }[var]
    for tipo, status in casos.items():
        resposta = await _evento(
            cliente, tenant, var, ref, tipo=tipo, idempotencia=f"x-{tipo}-0001"
        )
        assert resposta.status_code == status, (tipo, resposta.text)


async def test_ta_nao_embarque_pela_v2_e_depois_cancelamento_recusado(cliente, tenant) -> None:
    corpo = pedido("ta")
    await _emitir(cliente, tenant, "ta", corpo)
    ref = corpo["referencia"]
    aceito = await _evento(
        cliente, tenant, "ta", ref, tipo="nao_embarque", idempotencia="nembarque-1"
    )
    assert aceito.status_code == 201 and aceito.json()["estado"] == "registrado"
    recusado = await _evento(cliente, tenant, "ta", ref)
    assert recusado.status_code == 409 and "504" in recusado.json()["detail"]


async def test_evento_exige_documento_autorizado(cliente, tenant) -> None:
    corpo = pedido("tm", cenario_simulacao="rejeitar")
    await _emitir(cliente, tenant, "tm", corpo)
    resposta = await _evento(cliente, tenant, "tm", corpo["referencia"])
    assert resposta.status_code == 409
    assert FiscalDocument is not None
