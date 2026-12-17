"""Eventos de marcação do Fisco na NFCom (ONB-191; MOC NFCom 1.00a, Visão Geral §3.6.1, §3.6.2 e §6.1.1).

A consulta da situação lista os `procEventoNFCom` que o Fisco gera quando outro documento referencia esta NFCom
(240140 substituição, 240150/240151 ajuste, 240160 a 240162 cofaturamento, 240170 liberação de prazo). O que passa
no XSD, está registrado e é desta chave, tipo, sequência e ambiente é gravado; o efeito na situação:

- 240140: NFCom substituída (v1 `substituida`), cancelamento recusado aqui (L06, 224);
- 240150 sem o 240151: referenciada por NFCom de Ajuste autorizada, cancelamento recusado (L08, 525);
- 240160 sem o 240161/240162: referenciada por cofaturamento autorizado, cancelamento recusado (L09, 526).
"""

from __future__ import annotations

import pytest
from app.core import servicos_soap
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.nfcom import evento
from app.nfe.soap import desenvelopar
from lxml import etree
from sqlalchemy import select

from tests import nfcom_comum as c
from tests.idempotencia_comum import com_chave

JUSTIFICATIVA = "erro de faturamento do periodo"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _fiscais() -> list[NfeEvento]:
    async with obter_sessionmaker()() as outra:
        return list(
            (
                await outra.scalars(
                    select(NfeEvento)
                    .where(NfeEvento.tipo_evento.in_(tuple(evento.EVENTOS_DO_FISCO)))
                    .order_by(NfeEvento.tipo_evento)
                )
            ).all()
        )


def _evento_assinado(cert_der: bytes, chave: str, tipo: str, sequencia: int) -> bytes:
    """`eventoNFCom` do Fisco com o envelope do leiaute (o `detEvento` é `skip` no XSD) e assinatura no formato do
    `xmldsig` (o motor não confere a assinatura do Fisco: confere o retorno)."""
    import base64

    ds = "http://www.w3.org/2000/09/xmldsig#"
    valor = base64.b64encode(b"assinatura do fisco").decode()
    certificado = base64.b64encode(cert_der).decode()
    return (
        f'<eventoNFCom xmlns="{c.NS}" versao="1.00"><infEvento Id="ID{tipo}{chave}{sequencia:03d}">'
        f"<cOrgao>43</cOrgao><tpAmb>2</tpAmb><CNPJ>87958674000181</CNPJ><chNFCom>{chave}</chNFCom>"
        f"<dhEvento>2026-12-14T10:00:00-03:00</dhEvento><tpEvento>{tipo}</tpEvento>"
        f'<nSeqEvento>{sequencia}</nSeqEvento><detEvento versaoEvento="1.00"><evFisco>'
        f"<descEvento>{evento.EVENTOS_DO_FISCO.get(tipo, 'Outro')}</descEvento></evFisco></detEvento>"
        f'</infEvento><Signature xmlns="{ds}"><SignedInfo><CanonicalizationMethod '
        'Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/><SignatureMethod '
        'Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>'
        f'<Reference URI="#ID{tipo}{chave}{sequencia:03d}"><Transforms><Transform '
        'Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature"/><Transform '
        'Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/></Transforms><DigestMethod '
        'Algorithm="http://www.w3.org/2000/09/xmldsig#sha1"/>'
        f"<DigestValue>{valor}</DigestValue></Reference></SignedInfo><SignatureValue>{valor}"
        f"</SignatureValue><KeyInfo><X509Data><X509Certificate>{certificado}</X509Certificate>"
        "</X509Data></KeyInfo></Signature></eventoNFCom>"
    ).encode()


def _proc(cert_der: bytes, chave: str, tipo: str, *, sequencia: int = 1, **retorno) -> str:
    assinado = _evento_assinado(cert_der, chave, tipo, sequencia)
    campos = {"tpEvento": tipo, "nSeqEvento": str(sequencia), **retorno}
    ret = desenvelopar(c.ret_evento(chave, **campos), servicos_soap.NFCOM_RECEPCAO_EVENTO)
    return evento.montar_proc(assinado, ret).decode().split("?>", 1)[1]


async def _autorizada_v1(cliente, tenant, transporte_falso) -> str:
    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )
    return emitida.json()["chave"]


def _consulta(transporte_falso, chave: str, eventos: str, enviados: list[bytes]) -> None:
    async def responder(*, url, corpo, timeout_s):
        enviados.append(corpo)
        if b"consSitNFCom" in corpo:
            return c.ret_cons_sit(chave, eventos=eventos)
        return c.ret_evento(chave)

    transporte_falso["impl"] = responder


async def _consultar(cliente, tenant, chave: str):
    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _cancelar(cliente, tenant, chave: str):
    return await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )


async def test_substituicao_marca_a_nota_e_recusa_o_cancelamento_sem_ir_a_rede(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []
    _consulta(transporte_falso, chave, _proc(tenant["cert_der"], chave, "240140"), enviados)

    corpo = await _consultar(cliente, tenant, chave)

    assert corpo["substituida"] is True and corpo["autorizado"] is True
    assert corpo["eventos_fisco"] == [
        {
            "tipo_evento": "240140",
            "descricao": "Autorizada NFCom de Substituição",
            "sequencia": 1,
            "cstat": "135",
            "protocolo": c.PROTOCOLO_EVENTO,
        }
    ]
    cancelamento = await _cancelar(cliente, tenant, chave)
    assert cancelamento.status_code == 409, cancelamento.text
    assert "L06" in cancelamento.json()["detail"]
    assert all(b"eventoNFCom" not in corpo or b"consSit" in corpo for corpo in enviados)


@pytest.mark.parametrize(
    ("marca", "libera", "regra"),
    [("240150", "240151", "L08"), ("240160", "240161", "L09"), ("240160", "240162", "L09")],
    ids=["ajuste", "cofaturamento-cancelado", "cofaturamento-substituido"],
)
async def test_referencia_por_ajuste_ou_cofaturamento_bloqueia_ate_o_evento_que_libera(
    cliente, tenant, transporte_falso, marca, libera, regra
) -> None:
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []
    _consulta(transporte_falso, chave, _proc(tenant["cert_der"], chave, marca), enviados)
    await _consultar(cliente, tenant, chave)

    bloqueado = await _cancelar(cliente, tenant, chave)
    assert bloqueado.status_code == 409 and regra in bloqueado.json()["detail"]

    eventos = _proc(tenant["cert_der"], chave, marca) + _proc(tenant["cert_der"], chave, libera)
    _consulta(transporte_falso, chave, eventos, enviados)
    corpo = await _consultar(cliente, tenant, chave)
    assert [e["tipo_evento"] for e in corpo["eventos_fisco"]] == [marca, libera]

    liberado = await _cancelar(cliente, tenant, chave)
    assert liberado.status_code == 200, liberado.text
    assert liberado.json()["comprovado"] is True


async def test_so_o_evento_do_fisco_com_prova_desta_nota_e_gravado(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    cert = tenant["cert_der"]
    outra_chave = chave[:-1] + ("0" if chave[-1] != "0" else "1")
    fora_do_xsd = _proc(cert, chave, "240170").replace(
        "<xEvento>Cancelamento</xEvento>", "<xEvento>X</xEvento>"
    )
    eventos = (
        _proc(cert, outra_chave, "240140")
        + _proc(cert, chave, "240150", cstat="999", protocolo=None)
        + _proc(cert, chave, "240160", tp_amb="1")
        + _proc(cert, chave, "240140", cstat="136")
        + _proc(cert, chave, "240150", cstat="134")
        + fora_do_xsd
        + _proc(cert, chave, "240170")
    )
    _consulta(transporte_falso, chave, eventos, [])

    corpo = await _consultar(cliente, tenant, chave)
    await _consultar(cliente, tenant, chave)

    assert [e["tipo_evento"] for e in corpo["eventos_fisco"]] == ["240170"]
    assert corpo["substituida"] is False  # o 136 (sem vínculo) não marca a nota como substituída
    assert (await _cancelar(cliente, tenant, chave)).status_code == 200, "136 e 134 não bloqueiam"
    assert [item.tipo_evento for item in await _fiscais()] == ["240170"], (
        "a consulta repetida não duplica"
    )


async def test_v2_reconsulta_da_autorizada_le_os_eventos_do_fisco(
    cliente, tenant, transporte_falso
) -> None:
    from tests.test_nfcom_v2 import _emitir, pedido

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    corpo = pedido(ambiente="homologacao")
    assert (await _emitir(cliente, tenant, corpo)).json()["estado"] == "autorizado"
    chave = (await _unico(FiscalDocument)).chave
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    _consulta(transporte_falso, chave, _proc(tenant["cert_der"], chave, "240140"), [])

    reconsulta = await cliente.post(f"{rota}/reconsultar", headers=tenant["cabecalho"])
    lista = await cliente.get(f"{rota}/eventos-fisco", headers=tenant["cabecalho"])

    assert reconsulta.json()["estado"] == "autorizado", reconsulta.text
    assert [e["tipo_evento"] for e in lista.json()] == ["240140"]
    assert (await _unico(DocumentoV2)).estado == "autorizado"
    evento_v2 = await cliente.post(
        f"{rota}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "z" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )
    assert evento_v2.status_code == 409 and "L06" in evento_v2.json()["detail"]


async def test_v2_lista_vazia_sem_documento_fiscal(cliente, tenant, sessao_db) -> None:
    from tests.test_nfcom_v2 import _emitir, pedido

    corpo = pedido(cenario_simulacao="rejeitar")
    await _emitir(cliente, tenant, corpo)
    from sqlalchemy import update

    await sessao_db.execute(update(DocumentoV2).values(fiscal_document_id=None))
    await sessao_db.commit()

    lista = await cliente.get(
        f"/v2/nfcom/documentos/{corpo['referencia']}/eventos-fisco", headers=tenant["cabecalho"]
    )

    assert lista.status_code == 200 and lista.json() == []


def test_xml_do_evento_do_fisco_passa_no_xsd_do_proc() -> None:
    from tests.verificacao_xmldsig import erros_xsd

    proc = _proc(b"certificado", "43261211222333000181620010000000011000000017", "240140")
    assert erros_xsd(proc.encode(), "nfcom-1.00/procEventoNFCom_v1.00.xsd") == []
    assert etree.fromstring(proc.encode()).findtext(f".//{{{c.NS}}}tpEvento") == "240140"
