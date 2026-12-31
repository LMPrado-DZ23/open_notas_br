"""Cancelamento por substituição da NFC-e (110112) pelo `/v2/nfce`: `tipo=cancelamento_substituicao`.

A NFC-e a cancelar sai pelo `/v2` (emissão normal, autorizada com prova). A substituta é a NFC-e do mesmo tenant
emitida em contingência off-line para a mesma operação e já autorizada; o `/v2` não emite contingência (ver
`GET /v2/capacidades`), então ela é gravada direto no banco como o `/v1` a deixaria: mesmo XML da operação, chave
com `tpEmis` 9 e a prova de autorização. Nenhum endereço é chamado.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import evento_servico
from app.nfe.base import digito_verificador
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import (
    NS,
    cabecalho,
    evento_enviado,
    pedido_nfce,
    prot_nfe,
    referencia,
    resposta_homologacao,
    ret_evento,
    situacao,
)
from tests.impressos_comum import ler_paginas, marcas
from tests.nfe_comum import retorno_evento, tenant_com_escopo

JUSTIFICATIVA = "NFC-e emitida em duplicidade com a de contingencia"
URL_EVENTO_65 = "https://homologacao.sefaz.invalida/nfce/evento"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints_65(sessao_db, tenant_pronto):
    for servico, url in (
        (ServicoSefaz.NFE_AUTORIZACAO, "https://homologacao.sefaz.invalida/nfce/ws"),
        (ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_EVENTO_65),
        (ServicoSefaz.NFE_CONSULTA_PROTOCOLO, "https://homologacao.sefaz.invalida/nfce/consulta"),
    ):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo="65",
                ambiente="2",
                servico=servico,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


class Sefaz:
    def __init__(self) -> None:
        self.eventos: list[tuple[str, bytes]] = []
        self.cstat = "135"
        self.cair = False

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            return resposta_homologacao(corpo)
        self.eventos.append((url, corpo))
        if self.cair:
            raise TimeoutError("sem resposta")
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        return retorno_evento(chave=chave.group(1).decode(), tipo="110112", cstat=self.cstat)


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falsa = Sefaz()
    transporte_falso["impl"] = falsa
    return falsa


def _chave_substituta(chave: str, *, tp_emis: str = "9", numero: int = 500) -> str:
    base = chave[:25] + f"{numero:09d}" + tp_emis + chave[35:43]
    return base + digito_verificador(base)


async def _emitida(cliente, tenant) -> tuple[str, str]:
    corpo = pedido_nfce(ambiente="homologacao")
    resposta = await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    return corpo["referencia"], resposta.json()["chave"]


async def _gravar_substituta(sessao_db, chave: str, **mudar) -> str:
    """A NFC-e off-line da mesma operação, já autorizada, como o `/v1` a grava."""
    original = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    nova = _chave_substituta(chave, **mudar)
    sessao_db.add(
        FiscalDocument(
            tenant_id=original.tenant_id,
            tipo_documento=TipoDocumento.NFCE,
            ambiente=original.ambiente,
            chave=nova,
            numero=str(int(nova[25:34])),
            serie=original.serie,
            xml_assinado=original.xml_assinado,
            xml_autorizado=original.xml_autorizado,
            protocolo="152260000000777",
            codigo_status="100",
            emitido_em=original.emitido_em,
        )
    )
    await sessao_db.commit()
    return nova


def _pedido(substituta: str | None, **extra) -> dict:
    dados = {"justificativa": JUSTIFICATIVA}
    if substituta is not None:
        dados["chave_substituta"] = substituta
    return {
        "tipo": "cancelamento_substituicao",
        "idempotencia": referencia(),
        "dados": dados,
        **extra,
    }


async def _pedir(cliente, tenant, ref: str, corpo: dict):
    return await cliente.post(
        f"/v2/nfce/documentos/{ref}/eventos", json=corpo, headers=tenant["cabecalho"]
    )


async def test_sucesso_registra_com_prova_e_cancela_so_a_substituida(
    cliente, tenant_pronto, endpoints_65, sefaz, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    ref, chave = await _emitida(cliente, tenant_pronto)
    substituta = await _gravar_substituta(sessao_db, chave)
    corpo = _pedido(substituta)
    antes = await cliente.get(f"/v2/nfce/documentos/{ref}/pdf", headers=cab)

    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)

    assert resposta.status_code == 201, resposta.text
    evento = resposta.json()
    assert evento["estado"] == "registrado" and evento["sequencia"] == 1
    depois = await cliente.get(
        f"/v2/nfce/documentos/{ref}/pdf", headers={**cab, "If-None-Match": antes.headers["ETag"]}
    )
    assert [
        {m.texto for pagina in ler_paginas(pdf.content) for m in marcas(pagina)}
        for pdf in (antes, depois)
    ] == [set(), {"CANCELADA"}]
    assert (
        evento["prova_evento"]["cStat"] == "135" and evento["prova_evento"]["tpEvento"] == "110112"
    )
    ((url, envelope),) = sefaz.eventos
    assert url == URL_EVENTO_65
    env_evento = etree.fromstring(envelope).find(f".//{{{NS}}}envEvento")
    validar_xml(
        etree.tostring(env_evento), arquivo="envEventoCancSubst_v1.00.xsd", versao="cancsubst-1.00"
    )
    assert env_evento.findtext(f".//{{{NS}}}chNFeRef") == substituta
    documento = (await cliente.get(f"/v2/nfce/documentos/{ref}", headers=cab)).json()
    assert documento["estado"] == "cancelado"
    gravada = await sessao_db.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.chave == substituta)
        .execution_options(populate_existing=True)
    )
    assert gravada.codigo_status == "100" and gravada.protocolo == "152260000000777"
    xml = await cliente.get(
        f"/v2/nfce/documentos/{ref}/eventos/cancelamento_substituicao/1/xml", headers=cab
    )
    assert xml.status_code == 200 and b"<chNFeRef>" + substituta.encode() in xml.content
    avisos = (
        await sessao_db.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at))
    ).all()
    assert [a.tipo_evento for a in avisos][-2:] == [
        "evento.registrado",
        "documento.estado_alterado",
    ]
    assert avisos[-2].payload["evento"] == "cancelamento_substituicao"

    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
    assert len(sefaz.eventos) == 1

    capacidades = (await cliente.get("/v2/capacidades", headers=cab)).json()
    nfce = next(m for m in capacidades["modelos"] if m["modelo"] == "nfce")
    (subst,) = [e for e in nfce["eventos"] if e["tipo"] == "cancelamento_substituicao"]
    assert subst == {
        "tipo": "cancelamento_substituicao",
        "codigo": "110112",
        "implementado": True,
        "prazo_horas": 168,
        "fonte_prazo": "NT 2018.004 §2 e regra 2P12-18 (168 horas da autorização; a UF pode reduzir)",
        # O manual não traz a data de início do evento: nulo, nunca uma data inventada.
        "vigente_desde": None,
        "vigente_na_data": None,
    }


async def test_recusas_locais_nao_gravam_pedido_nem_enviam(
    cliente, tenant_pronto, endpoints_65, sefaz, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto)
    sem_chave = await _pedir(cliente, tenant_pronto, ref, _pedido(None))
    assert sem_chave.status_code == 422 and sem_chave.json()["codigo"] == "PEDIDO_INVALIDO"

    valida = await _gravar_substituta(sessao_db, chave, numero=700)
    dv_errado = valida[:43] + str((int(valida[43]) + 1) % 10)
    errada = await _pedir(cliente, tenant_pronto, ref, _pedido(dv_errado))
    assert errada.status_code == 422, errada.text
    assert errada.json()["detalhes"][0]["regra"] == "NT 2018.004 P31-14 (910)"

    normal = await _gravar_substituta(sessao_db, chave, tp_emis="1")
    errada = await _pedir(cliente, tenant_pronto, ref, _pedido(normal))
    assert errada.status_code == 422, errada.text
    assert errada.json()["detalhes"][0]["regra"] == "NT 2018.004 P15-10 (920)"

    outro = await tenant_com_escopo(cliente)
    alheia = await _gravar_substituta(sessao_db, chave, numero=600)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == alheia)
        .values(tenant_id=outro["tenant"]["id"])
    )
    await sessao_db.commit()
    de_outro = await _pedir(cliente, tenant_pronto, ref, _pedido(alheia))
    assert de_outro.status_code == 422, de_outro.text
    assert de_outro.json()["detalhes"][0]["regra"] == "NT 2018.004 5P31-10 (912)"

    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


async def test_rejeicao_da_autoridade_e_estado_e_nao_cancela(
    cliente, tenant_pronto, endpoints_65, sefaz, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto)
    substituta = await _gravar_substituta(sessao_db, chave)
    sefaz.cstat = "913"
    resposta = await _pedir(cliente, tenant_pronto, ref, _pedido(substituta))
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "rejeitado"
    assert resposta.json()["rejeicao"]["cStat"] == "913"
    documento = await cliente.get(f"/v2/nfce/documentos/{ref}", headers=tenant_pronto["cabecalho"])
    assert documento.json()["estado"] == "autorizado"


async def test_queda_fica_incerto_e_a_reconsulta_com_prova_cancela(
    cliente, tenant_pronto, endpoints_65, sefaz, transporte_falso, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto)
    substituta = await _gravar_substituta(sessao_db, chave)
    sefaz.cair = True
    corpo = _pedido(substituta)
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 504, resposta.text
    ((_, envelope),) = sefaz.eventos
    evento_xml = evento_enviado(envelope)
    xml = await sessao_db.scalar(
        select(FiscalDocument.xml_assinado).where(FiscalDocument.chave == chave)
    )
    digest = etree.fromstring(xml.encode()).findtext(
        ".//{http://www.w3.org/2000/09/xmldsig#}DigestValue"
    )

    async def consulta(*, url, corpo, timeout_s):
        assert b"consSitNFe" in corpo
        return situacao(
            chave,
            cstat="101",
            protocolo=prot_nfe(chave, digest),
            eventos=(evento_xml + ret_evento(chave, tipo="110112", nprot="135260000000088"),),
        )

    transporte_falso["impl"] = consulta
    resolvido = await cliente.post(
        f"/v2/nfce/documentos/{ref}/eventos/{corpo['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resolvido.status_code == 200, resolvido.text
    assert resolvido.json()["estado"] == "registrado"
    assert resolvido.json()["prova_evento"]["nProt"] == "135260000000088"
    documento = await cliente.get(f"/v2/nfce/documentos/{ref}", headers=tenant_pronto["cabecalho"])
    assert documento.json()["estado"] == "cancelado"
    gravado = await sessao_db.scalar(select(NfeEvento).where(NfeEvento.tipo_evento == "110112"))
    assert gravado is not None and gravado.protocolo_evento == "135260000000088"
    cancelada = await sessao_db.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.chave == chave)
        .execution_options(populate_existing=True)
    )
    assert cancelada.codigo_status == "CANCELADA"


async def test_dois_pedidos_com_idempotencias_diferentes_enviam_um_so(
    cliente, tenant_pronto, endpoints_65, sefaz, transporte_falso, sessao_db
) -> None:
    """O segundo chega com o primeiro na rede: 409, nada sai, e a `idempotencia` dele não fica presa."""
    ref, chave = await _emitida(cliente, tenant_pronto)
    substituta = await _gravar_substituta(sessao_db, chave)
    no_meio = []

    async def segura(*, url, corpo, timeout_s):
        no_meio.append(
            await asyncio.wait_for(_pedir(cliente, tenant_pronto, ref, _pedido(substituta)), 30)
        )
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = segura
    primeira = await _pedir(cliente, tenant_pronto, ref, _pedido(substituta))
    assert primeira.status_code == 201, primeira.text
    assert no_meio[0].status_code == 409, no_meio[0].text
    assert no_meio[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert len(sefaz.eventos) == len(no_meio) == 1
    assert len((await sessao_db.scalars(select(EventoV2))).all()) == 1


async def test_cancelada_por_outro_pedido_antes_do_envio_nao_prende_a_idempotencia(
    cliente, tenant_pronto, endpoints_65, sefaz, sessao_db, monkeypatch
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto)
    substituta = await _gravar_substituta(sessao_db, chave)
    original = evento_servico.registrar

    async def outro_antes(*args, **kwargs):
        monkeypatch.setattr(evento_servico, "registrar", original)
        outro = await _pedir(cliente, tenant_pronto, ref, _pedido(substituta))
        assert outro.status_code == 201, outro.text
        return await original(*args, **kwargs)

    monkeypatch.setattr(evento_servico, "registrar", outro_antes)
    recusada = await _pedir(cliente, tenant_pronto, ref, _pedido(substituta))
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert len(sefaz.eventos) == 1
    assert len((await sessao_db.scalars(select(EventoV2))).all()) == 1
