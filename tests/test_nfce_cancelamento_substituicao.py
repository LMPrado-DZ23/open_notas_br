"""Cancelamento por substituição da NFC-e (110112) pela rota `/v1`, de ponta a ponta com transporte falso.

O caso da NT 2018.004 §2: a NFC-e 1 (emissão normal) autorizada, a NFC-e 2 emitida em contingência off-line para a
mesma operação e transmitida depois (autorizada). A 1 é cancelada referenciando a 2. Nenhum endereço é chamado.

Cobre sucesso (prova gravada, nota cancelada, substituta intacta, fatura e webhook), rejeição da autoridade, queda de
rede (504, e a repetição com 573), repetição depois do sucesso, dois pedidos ao mesmo tempo, recusa local pelas
regras da NT (nada sai), substituta de outro tenant e nota inexistente.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import evento_servico
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import delete, select, update

from tests.nfe_comum import NS, digest_enviado, retorno_evento, retorno_nfe, tenant_com_escopo
from tests.test_contingencia_nfce import CONTINGENCIA, _offline, _pedido
from tests.test_produtor_rural_rotas import (
    CPF,
    NFCE,
    OUTRO_CPF,
    _cadastrar,
    _subir_certificado,
    _v1,
    pfx_e_cpf,
)

URL_EVENTO_65 = "https://homologacao.sefaz.invalida/nfce/evento"
JUSTIFICATIVA = "NFC-e emitida em duplicidade com a de contingencia"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db, tenant_pronto):
    """Linhas do modelo 65 em GO; as do 55 (`.../nfe/ws`) vêm do `tenant_pronto`."""
    for servico, url in (
        (ServicoSefaz.NFE_AUTORIZACAO, "https://homologacao.sefaz.invalida/nfce/ws"),
        (ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_EVENTO_65),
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


def _autorizacao(corpo: bytes) -> bytes:
    """`protNFe` completo, com `dhRecbto` de agora (o prazo de 168 h conta dele)."""
    chave = etree.fromstring(corpo).find(f".//{{{NS}}}infNFe").attrib["Id"][3:]
    agora = datetime.now(UTC).isoformat(timespec="seconds")
    return retorno_nfe(
        "<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f"<cUF>52</cUF><dhRecbto>{agora}</dhRecbto>"
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><chNFe>{chave}</chNFe>'
        f"<dhRecbto>{agora}</dhRecbto><nProt>152260000000{chave[25:28]}</nProt>"
        f"<digVal>{digest_enviado(corpo)}</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


class Sefaz:
    """Autoriza NFC-e e responde eventos com o `cStat` configurado; guarda o que recebeu."""

    def __init__(self) -> None:
        self.eventos: list[tuple[str, bytes]] = []
        self.cstat = "135"
        self.cair = False

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            return _autorizacao(corpo)
        self.eventos.append((url, corpo))
        if self.cair:
            raise TimeoutError("SEFAZ sem resposta")
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        motivo = "Evento registrado e vinculado a NF-e" if self.cstat == "135" else "Rejeicao"
        return retorno_evento(
            chave=chave.group(1).decode(), tipo="110112", cstat=self.cstat, motivo=motivo
        )


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falsa = Sefaz()
    transporte_falso["impl"] = falsa
    return falsa


def _cabecalho(tenant_pronto, chave: str | None = None) -> dict:
    return {
        **tenant_pronto["cabecalho"],
        "Idempotency-Key": chave or f"subst-{uuid.uuid4().hex[:12]}",
    }


async def _par(cliente, tenant_pronto) -> tuple[str, str]:
    """NFC-e 1 normal autorizada e NFC-e 2 off-line transmitida e autorizada, mesma operação."""
    normal = await cliente.post(
        "/v1/nfce/emitir", json=_pedido(), headers=_cabecalho(tenant_pronto)
    )
    assert normal.status_code == 201, normal.text
    assert normal.json()["autorizada"] is True
    offline = await cliente.post(
        "/v1/nfce/emitir", json=_offline(), headers=_cabecalho(tenant_pronto)
    )
    assert offline.status_code == 201, offline.text
    substituta = offline.json()["chave"]
    transmitida = await cliente.post(
        f"/v1/contingencia/{substituta}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    assert transmitida.json()["autorizado"] is True
    return normal.json()["chave"], substituta


async def _cancelar(cliente, tenant_pronto, chave: str, substituta: str, **extra):
    return await cliente.post(
        f"/v1/nfce/{chave}/cancelamento-substituicao",
        json={"justificativa": JUSTIFICATIVA, "chave_substituta": substituta, **extra},
        headers=tenant_pronto["cabecalho"],
    )


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    documento = await sessao_db.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.chave == chave)
        .execution_options(populate_existing=True)
    )
    assert documento is not None
    return documento


async def test_sucesso_grava_a_prova_cancela_a_nota_e_nao_mexe_na_substituta(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == tenant_pronto["tenant"]["id"])
        .values(webhook_url="https://cliente.invalido/webhook")
    )
    await sessao_db.commit()
    chave, substituta = await _par(cliente, tenant_pronto)
    antes = await _documento(sessao_db, substituta)
    prova_substituta = (antes.protocolo, antes.xml_autorizado, antes.codigo_status)

    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)

    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert corpo["cstat"] == "135" and corpo["registrado"] is True
    assert corpo["ja_estava_registrado"] is False and corpo["sequencia"] == 1
    assert corpo["tipo_evento"] == "110112" and corpo["chave_substituta"] == substituta
    assert corpo["protocolo"] == "135260000000099"

    ((url, envelope),) = sefaz.eventos
    assert url == URL_EVENTO_65, "evento do modelo 65 da UF do emitente, nunca o do 55"
    env_evento = etree.fromstring(envelope).find(f".//{{{NS}}}envEvento")
    validar_xml(
        etree.tostring(env_evento), arquivo="envEventoCancSubst_v1.00.xsd", versao="cancsubst-1.00"
    )
    inf = env_evento.find(f".//{{{NS}}}infEvento")
    assert inf.get("Id") == f"ID110112{chave}01"
    assert inf.findtext(f"{{{NS}}}cOrgao") == "52" and inf.findtext(f"{{{NS}}}nSeqEvento") == "1"
    det = inf.find(f"{{{NS}}}detEvento")
    assert det.findtext(f"{{{NS}}}chNFeRef") == substituta
    assert det.findtext(f"{{{NS}}}cOrgaoAutor") == "52" and det.findtext(f"{{{NS}}}tpAutor") == "1"
    cancelada = await _documento(sessao_db, chave)
    assert det.findtext(f"{{{NS}}}nProt") == cancelada.protocolo
    assert det.findtext(f"{{{NS}}}xJust") == JUSTIFICATIVA

    assert cancelada.codigo_status == "CANCELADA"
    depois = await _documento(sessao_db, substituta)
    assert (depois.protocolo, depois.xml_autorizado, depois.codigo_status) == prova_substituta
    evento = await sessao_db.scalar(
        select(NfeEvento).where(NfeEvento.fiscal_document_id == cancelada.id)
    )
    assert evento is not None and evento.tipo_evento == "110112" and evento.cstat == "135"
    assert evento.protocolo_evento == "135260000000099" and "<retEvento" in evento.proc_evento
    fatura_cancelada = await sessao_db.get(Invoice, cancelada.invoice_id, populate_existing=True)
    fatura_substituta = await sessao_db.get(Invoice, depois.invoice_id, populate_existing=True)
    assert fatura_cancelada.status is StatusFatura.CANCELADA
    assert fatura_substituta.status is StatusFatura.AUTORIZADA
    aviso = await sessao_db.scalar(
        select(WebhookDelivery).where(WebhookDelivery.tipo_evento == "nfce.cancelada")
    )
    assert aviso is not None
    assert aviso.payload["chave"] == chave and aviso.payload["chave_substituta"] == substituta
    assert aviso.payload["cstat"] == "135"

    # Repetição: o mesmo evento, sem novo envio.
    repetida = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["ja_estava_registrado"] is True
    assert repetida.json()["protocolo"] == "135260000000099" and repetida.json()["cstat"] == "135"
    assert len(sefaz.eventos) == 1

    # Outra substituta para a nota já cancelada: o estado não admite.
    outra = await _cancelar(cliente, tenant_pronto, chave, chave)
    assert outra.status_code == 409, outra.text
    assert outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert len(sefaz.eventos) == 1


async def test_mesma_fatura_nas_duas_notas_continua_acobertada(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    cancelada = await _documento(sessao_db, chave)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == substituta)
        .values(invoice_id=cancelada.invoice_id)
    )
    await sessao_db.commit()
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 201, resposta.text
    fatura = await sessao_db.get(Invoice, cancelada.invoice_id, populate_existing=True)
    assert fatura.status is StatusFatura.AUTORIZADA


async def test_sem_fatura_a_nota_cancela_do_mesmo_jeito(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.chave == chave).values(invoice_id=None)
    )
    await sessao_db.commit()
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 201, resposta.text
    assert (await _documento(sessao_db, chave)).codigo_status == "CANCELADA"


async def test_rejeicao_da_autoridade_nao_cancela_e_o_pedido_pode_ser_repetido(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    sefaz.cstat = "915"
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["cstat"] == "915" and "915" in resposta.json()["detail"]
    documento = await _documento(sessao_db, chave)
    assert documento.codigo_status != "CANCELADA"
    assert (
        await sessao_db.scalar(
            select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id)
        )
        is None
    )

    sefaz.cstat = "135"
    de_novo = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert de_novo.status_code == 201, de_novo.text
    assert de_novo.json()["sequencia"] == 1, "a NT só admite nSeqEvento 1"


async def test_queda_de_rede_e_504_e_a_repeticao_com_573_nao_inventa_prova(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    sefaz.cair = True
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["pode_ter_sido_processada"] is True
    assert (await _documento(sessao_db, chave)).codigo_status != "CANCELADA"

    # O primeiro chegou: a autoridade responde duplicidade. 573 não traz prova própria.
    sefaz.cair = False
    sefaz.cstat = "573"
    repetida = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert repetida.status_code == 201, repetida.text
    assert repetida.json()["cstat"] == "573" and repetida.json()["ja_estava_registrado"] is True
    # Sem a prova (não há consulta do modelo 65 aqui), não é registro: a confirmar.
    assert repetida.json()["registrado"] is False
    assert repetida.json()["cancelamento_a_confirmar"] is True
    # Ponto de junção com claude/respostas-repeticao: hoje o 573 não traz prova e a nota não muda.
    assert (await _documento(sessao_db, chave)).codigo_status != "CANCELADA"
    assert (
        await sessao_db.scalar(
            select(WebhookDelivery).where(WebhookDelivery.tipo_evento == "nfce.cancelada")
        )
        is None
    )

    # Depois do 573 gravado, o novo pedido sai com nSeqEvento 1 (a NT não admite outro) e a prova ocupa a linha.
    sefaz.cstat = "135"
    com_prova = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert com_prova.status_code == 201, com_prova.text
    assert com_prova.json()["sequencia"] == 1 and com_prova.json()["cstat"] == "135"
    assert [
        etree.fromstring(corpo).findtext(f".//{{{NS}}}nSeqEvento") for _, corpo in sefaz.eventos
    ] == ["1", "1", "1"]
    cancelada = await _documento(sessao_db, chave)
    assert cancelada.codigo_status == "CANCELADA"
    gravados = (
        await sessao_db.scalars(
            select(NfeEvento).where(NfeEvento.fiscal_document_id == cancelada.id)
        )
    ).all()
    assert [(g.sequencia, g.cstat) for g in gravados] == [(1, "135")]


async def _linhas(sessao_db, chave: str) -> list[tuple]:
    documento = await _documento(sessao_db, chave)
    gravadas = await sessao_db.scalars(
        select(NfeEvento)
        .where(NfeEvento.fiscal_document_id == documento.id)
        .execution_options(populate_existing=True)
    )
    return [(g.sequencia, g.cstat, g.motivo, g.xml_evento, g.reservado_ate) for g in gravadas]


@pytest.mark.parametrize("falha", ["queda", "soap_fault"])
async def test_tentativa_sem_desfecho_depois_do_573_nao_apaga_o_573(
    cliente, tenant_pronto, endpoints, sefaz, transporte_falso, sessao_db, falha
) -> None:
    """O 573 diz que o evento existe no autorizador: uma tentativa nova que cai não pode levar a linha de volta a "nunca saiu"."""
    from tests.test_nfce_regularizacao_worker import FAULT

    chave, substituta = await _par(cliente, tenant_pronto)
    sefaz.cstat = "573"
    assert (await _cancelar(cliente, tenant_pronto, chave, substituta)).json()["cstat"] == "573"

    antes = await _linhas(sessao_db, chave)
    assert [(linha[0], linha[1]) for linha in antes] == [(1, "573")]
    if falha == "queda":
        sefaz.cair = True
    else:

        async def fault(*, url, corpo, timeout_s):
            return FAULT

        transporte_falso["impl"] = fault
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 504, resposta.text
    assert await _linhas(sessao_db, chave) == antes


@pytest.mark.parametrize("anterior", ["queda", "573"])
async def test_a1_que_nao_abre_deixa_a_tentativa_anterior_como_estava(
    cliente, tenant_pronto, endpoints, sefaz, transporte_falso, sessao_db, anterior
) -> None:
    """O A1 não abriu: nada saiu agora, e isso não diz nada do envio anterior. A dúvida dele fica, sem reserva presa."""
    chave, substituta = await _par(cliente, tenant_pronto)
    sefaz.cair, sefaz.cstat = anterior == "queda", "573"
    primeira = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert primeira.status_code == (504 if anterior == "queda" else 201), primeira.text
    antes = await _linhas(sessao_db, chave)
    [(sequencia, cstat, _motivo, _xml, reservado_ate)] = antes
    assert (sequencia, cstat) == (1, None if anterior == "queda" else "573")
    assert reservado_ate is None

    async def sem_a1(**_) -> bytes:
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE)

    transporte_falso["impl"] = sem_a1
    recusada = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert recusada.json()["codigo"] == "CERTIFICADO_AUSENTE", recusada.text
    assert await _linhas(sessao_db, chave) == antes

    transporte_falso["impl"] = sefaz
    sefaz.cair, sefaz.cstat = False, "135"
    assert (await _cancelar(cliente, tenant_pronto, chave, substituta)).json()["cstat"] == "135"


async def test_dois_pedidos_ao_mesmo_tempo_enviam_um_so_evento(
    cliente, tenant_pronto, endpoints, sefaz, transporte_falso
) -> None:
    """O segundo chega com o primeiro na rede: 409, sem esperar nem enviar. Depois, devolve o mesmo evento."""
    chave, substituta = await _par(cliente, tenant_pronto)
    no_meio = []

    async def segura(*, url, corpo, timeout_s):
        no_meio.append(
            await asyncio.wait_for(_cancelar(cliente, tenant_pronto, chave, substituta), 30)
        )
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = segura
    primeira = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert primeira.status_code == 201, primeira.text
    assert no_meio[0].status_code == 409, no_meio[0].text
    assert no_meio[0].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    depois = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert depois.status_code == 200, depois.text
    assert depois.json()["ja_estava_registrado"] is True
    assert primeira.json()["protocolo"] == depois.json()["protocolo"] == "135260000000099"
    assert len(sefaz.eventos) == len(no_meio) == 1


async def test_soap_fault_fica_sem_desfecho_como_a_queda(
    cliente, tenant_pronto, endpoints, sefaz, transporte_falso
) -> None:
    from tests.test_nfce_regularizacao_worker import FAULT

    chave, substituta = await _par(cliente, tenant_pronto)

    async def fault(*, url, corpo, timeout_s):
        return FAULT

    transporte_falso["impl"] = fault
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    # O Fault não prova que o cancelamento por substituição ficou de fora: 504, pode ter sido processado.
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["pode_ter_sido_processada"] is True


async def test_recusa_local_pelas_regras_da_nt_nao_envia_nada(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    outra_normal = await cliente.post(
        "/v1/nfce/emitir", json=_pedido(), headers=_cabecalho(tenant_pronto)
    )
    assert outra_normal.status_code == 201, outra_normal.text

    resposta = await _cancelar(cliente, tenant_pronto, chave, outra_normal.json()["chave"])
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert resposta.json()["detalhes"][0]["regra"] == "NT 2018.004 P15-10 (920)"

    pendente = await cliente.post(
        "/v1/nfce/emitir", json=_offline(), headers=_cabecalho(tenant_pronto)
    )
    assert pendente.status_code == 201, pendente.text
    sem_autorizacao = await _cancelar(cliente, tenant_pronto, chave, pendente.json()["chave"])
    assert sem_autorizacao.status_code == 422, sem_autorizacao.text
    assert sem_autorizacao.json()["detalhes"][0]["regra"] == "NT 2018.004 5P31-10 (912)"
    assert "transmitir" in sem_autorizacao.json()["detail"]

    vencida = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    vencida.xml_autorizado = re.sub(
        r"<dhRecbto>[^<]+</dhRecbto>",
        "<dhRecbto>2020-01-01T00:00:00-03:00</dhRecbto>",
        vencida.xml_autorizado,
    )
    await sessao_db.commit()
    fora = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert fora.status_code == 409, fora.text
    assert fora.json()["codigo"] == "EVENTO_FORA_DO_PRAZO"
    assert sefaz.eventos == []


async def test_nota_inexistente_e_substituta_de_outro_tenant(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    # Outro dígito verificador: o `cNF` é sorteado, e o dígito pode ser qualquer um.
    outro_dv = "4" if chave.endswith("3") else "3"
    inexistente = await _cancelar(cliente, tenant_pronto, chave[:-1] + outro_dv, substituta)
    assert inexistente.status_code == 404, inexistente.text
    nfe = await _cancelar(cliente, tenant_pronto, chave[:20] + "55" + chave[22:], substituta)
    assert nfe.status_code == 422, nfe.text

    outro = await tenant_com_escopo(cliente)
    await sessao_db.execute(
        delete(DocumentoContingencia).where(DocumentoContingencia.chave == substituta)
    )
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == substituta)
        .values(tenant_id=outro["tenant"]["id"], invoice_id=None)
    )
    await sessao_db.commit()
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detalhes"][0]["regra"] == "NT 2018.004 5P31-10 (912)"
    assert sefaz.eventos == []


async def test_circuito_aberto_e_certificado_ausente_nao_enviam(
    cliente, tenant_pronto, endpoints, sefaz, monkeypatch
) -> None:
    from app.api.v1 import nfce_substituicao as rota
    from app.core.circuit import CircuitoAberto

    chave, substituta = await _par(cliente, tenant_pronto)

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30.0)

    monkeypatch.setattr(rota, "executar", aberto)
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 504, resposta.text
    assert "nada foi enviado" in resposta.json()["detail"]

    async def sem_certificado(*args, **kwargs):
        return None

    monkeypatch.setattr(rota.certificados, "ativo", sem_certificado)
    ausente = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert ausente.json()["codigo"] == "CERTIFICADO_AUSENTE", ausente.text
    assert sefaz.eventos == []


async def test_nota_cancelada_por_outro_evento_enquanto_esperava(
    cliente, tenant_pronto, endpoints, sefaz, monkeypatch
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)

    async def cancelada_por_outro(*args, **kwargs):
        raise evento_servico.DocumentoJaCancelado(chave)

    monkeypatch.setattr(evento_servico, "registrar", cancelada_por_outro)
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"


async def test_mesmo_evento_registrado_por_outro_pedido_antes_do_envio(
    cliente, tenant_pronto, endpoints, sefaz, monkeypatch
) -> None:
    """Outro pedido registra entre a conferência da rota e a do serviço: o mesmo evento volta, e nada sai de novo."""
    chave, substituta = await _par(cliente, tenant_pronto)
    original = evento_servico.registrar

    async def outro_antes(*args, **kwargs):
        monkeypatch.setattr(evento_servico, "registrar", original)
        outro = await _cancelar(cliente, tenant_pronto, chave, substituta)
        assert outro.status_code == 201, outro.text
        return await original(*args, **kwargs)

    monkeypatch.setattr(evento_servico, "registrar", outro_antes)
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["ja_estava_registrado"] is True and len(sefaz.eventos) == 1


def test_matriz_tem_linha_propria_do_cancelamento_por_substituicao() -> None:
    """A célula genérica de cancelamento não mostra o 110112; a linha própria some só se alguém a apagar."""
    from scripts.matriz import CELULAS, Implementacao, Validacao

    (linha,) = [
        c
        for c in CELULAS
        if c.documento == "NFC-e (65)"
        and c.capacidade == "cancelamento"
        and c.escopo.operacao == "cancelamento por substituição (110112)"
    ]
    assert linha.implementacao is Implementacao.IMPLEMENTED
    assert linha.validacao is Validacao.TESTED_INTEGRATION
    assert linha.evidencia == "tests/test_nfce_cancelamento_substituicao.py"


async def test_envelope_fora_do_schema_proprio_do_110112_nao_sai(
    cliente, tenant_pronto, endpoints, sefaz, monkeypatch
) -> None:
    """O XSD genérico aceita qualquer `detEvento`; o `envEventoCancSubst_v1.00` recusa o `descEvento` com acento."""
    from app.nfe import evento

    chave, substituta = await _par(cliente, tenant_pronto)
    monkeypatch.setattr(evento, "DESC_CANCELAMENTO_SUBSTITUICAO", "Cancelamento por substituição")
    resposta = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert "envEventoCancSubst_v1.00.xsd" in resposta.json()["detail"]
    assert sefaz.eventos == []


async def test_chave_substituta_com_digito_errado_e_recusada_sem_envio(
    cliente, tenant_pronto, endpoints, sefaz
) -> None:
    chave, substituta = await _par(cliente, tenant_pronto)
    errada = substituta[:43] + str((int(substituta[43]) + 1) % 10)
    resposta = await _cancelar(cliente, tenant_pronto, chave, errada)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detalhes"][0]["regra"] == "NT 2018.004 P31-14 (910)"
    assert sefaz.eventos == []


async def test_produtor_rural_cancela_por_substituicao_com_o_e_cpf_dele(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    """Emitente pessoa física: o autor do 110112 é o CPF (leiauteEventoCancSubst_v1.00; MOC, G08, 574), e o e-CPF de
    outro titular é recusado antes de sair qualquer coisa."""
    cab = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, cab, pfx_e_cpf())
    assert (await _cadastrar(cliente, cab)).status_code == 200
    normal = await cliente.post(
        "/v1/nfce/emitir", json=_v1(**NFCE), headers=_cabecalho(tenant_pronto)
    )
    off_line = await cliente.post(
        "/v1/nfce/emitir",
        json=_v1(**NFCE, tipo_emissao="9", contingencia=CONTINGENCIA),
        headers=_cabecalho(tenant_pronto),
    )
    assert normal.status_code == off_line.status_code == 201, (normal.text, off_line.text)
    chave, substituta = normal.json()["chave"], off_line.json()["chave"]
    transmitida = await cliente.post(f"/v1/contingencia/{substituta}/transmitir", headers=cab)
    assert transmitida.json()["autorizado"] is True, transmitida.text

    await _subir_certificado(cliente, cab, pfx_e_cpf(OUTRO_CPF))
    recusado = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
    assert CPF not in recusado.text.replace(chave, "") and OUTRO_CPF not in recusado.text
    assert sefaz.eventos == []

    await _subir_certificado(cliente, cab, pfx_e_cpf())
    registrado = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert registrado.status_code == 201, registrado.text
    ((_, envelope),) = sefaz.eventos
    inf = etree.fromstring(envelope).find(f".//{{{NS}}}infEvento")
    assert inf.findtext(f"{{{NS}}}CPF") == CPF and inf.find(f"{{{NS}}}CNPJ") is None
    assert (await _documento(sessao_db, chave)).codigo_status == "CANCELADA"


async def test_recusa_da_repeticao_depois_da_queda_nao_encerra_o_cancelamento(
    cliente, tenant_pronto, endpoints, sefaz, sessao_db
) -> None:
    """O 110112 ficou sem resposta; a repetição recebe 915, que não diz se o primeiro foi registrado: 504 com
    `desfecho_pendente`, a linha segue pendente (nunca 422 de recusa) e o pedido seguinte reenvia a mesma tentativa."""
    chave, substituta = await _par(cliente, tenant_pronto)
    sefaz.cair = True
    assert (await _cancelar(cliente, tenant_pronto, chave, substituta)).status_code == 504
    sefaz.cair, sefaz.cstat = False, "915"
    duvida = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert duvida.status_code == 504, duvida.text
    assert duvida.json()["desfecho_pendente"] is True and duvida.json()["cstat"] == "915"
    documento = await _documento(sessao_db, chave)
    [linha] = (
        await sessao_db.scalars(
            select(NfeEvento)
            .where(NfeEvento.fiscal_document_id == documento.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert (linha.cstat, linha.reservado_ate) == (None, None)
    sefaz.cstat = "135"
    registrado = await _cancelar(cliente, tenant_pronto, chave, substituta)
    assert registrado.status_code == 201, registrado.text
    assert (await _documento(sessao_db, chave)).codigo_status == "CANCELADA"
