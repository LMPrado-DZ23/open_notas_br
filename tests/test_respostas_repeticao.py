"""Resposta montada a partir do que está gravado: repetição, lista e contingência dizem a situação de agora.

Cada teste emite pela rota real (transporte simulado), muda a linha como o cancelamento ou a reconciliação mudariam
e repete o pedido. O que se prova:

- CT-e, CT-e OS e MDF-e rejeitados com `nProt` voltam como a rejeição gravada, nunca como autorizados;
- documento cancelado não volta como autorizado, e a fatura da contingência não é fechada como autorizada;
- `cstat` é código do leiaute, nunca o rótulo interno (`AUTORIZADA`, `CANCELADA`, `SEM_CONF`), e fica vazio na nota
  cancelada (o cStat 100 do protocolo faria o cliente que só olha o código tratá-la como válida);
- só veredito sobre o documento (autorização, rejeição do conteúdo, denegação) volta como resultado: código de
  serviço, consumo indevido, processamento, duplicidade, "não consta" e `SEM_CONF` mandam consultar, sem retransmitir;
- a consulta não grava por cima do `SEM_CONF` o que não decide sobre o documento.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.contingencia import servico as contingencia
from app.core import rejeicoes
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.nfe import reconciliacao
from app.nfe.base import digito_verificador
from app.nfe.reconciliacao import cstat_da_prova
from app.transportes import reconciliacao as transportes
from sqlalchemy import delete, select

from tests import cteos_comum
from tests.apoio_origem import ORIGEM
from tests.contrato_v2_comum import evento_enviado, prot_nfe, ret_evento, situacao
from tests.contrato_v2_comum import referencia as referencia_v2
from tests.disputa import gravar, situacao_gravada
from tests.nfe_comum import autorizar_enviado, retorno_evento, retorno_nfe, tenant_com_escopo
from tests.test_contingencia_cte import (
    CHAVE_SVC,
    EMISSAO,
    URL_SVC_RECEPCAO,
    URL_SVC_STATUS,
    ret_status,
)
from tests.test_contingencia_cte import endpoints as endpoints_svc
from tests.test_contingencia_cte import ret_cte as ret_cte_svc
from tests.test_contingencia_nfce import _cabecalho as _cabecalho_nfce
from tests.test_contingencia_nfce import _emitir_offline, _offline, endpoints_nfce
from tests.test_contingencia_nfce import _pedido as _pedido_nfce
from tests.test_contingencia_nfe import FAULT, Roteador, roteador
from tests.test_contingencia_nfe import _pedido as _pedido_nfe
from tests.test_contrato_v2_reconsulta import (
    _consulta_cadastrada,
    _digest,
    _emitido,
    _evento_incerto,
    _responder,
)
from tests.test_cte_transmissao import endpoint_cte, ret_cte
from tests.test_mdfe_transmissao import endpoint_mdfe, ret_mdfe
from tests.test_mdfe_transmissao import payload as pedido_mdfe
from tests.test_nfe_consulta import CHAVE as CHAVE_CONSULTA
from tests.test_nfe_consulta import TransporteResposta, resposta_situacao
from tests.test_nfe_consulta import _documento as _documento_nfe
from tests.test_transporte_schemas import cte

__all__ = ["endpoint_cte", "endpoint_mdfe", "endpoints_nfce", "endpoints_svc", "roteador"]

MOTIVO_REJEICAO = "Rejeicao: CNPJ do emitente invalido"
PROTOCOLO_REJEICAO = "135260000000011"
CANCELADO_EM = datetime(2026, 12, 10, 12, tzinfo=UTC)
#: Prova mínima: o que interessa aqui é o `cStat` do protocolo, não o leiaute.
PROVA = "<proc><infProt><cStat>150</cStat></infProt></proc>"
CANCELADA = {"codigo_status": "CANCELADA", "mensagem_status": "Evento registrado"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@dataclass(frozen=True)
class Caso:
    rota: str
    corpo: dict
    autorizado: bytes
    #: Rejeição com `nProt` no `infProt`, como o leiaute permite.
    rejeitado: bytes


def _rejeicao(retorno: bytes, aceite: str) -> bytes:
    return retorno.replace(aceite.encode(), MOTIVO_REJEICAO.encode())


CASOS = {
    "cte": Caso(
        "/v1/transportes/cte/emitir",
        cte(data_emissao="2026-11-26T12:00:00"),
        ret_cte(),
        _rejeicao(ret_cte("207"), "Autorizado o uso do CT-e"),
    ),
    "cteos": Caso(
        "/v1/transportes/cte-os/emitir",
        cteos_comum.pedido(),
        cteos_comum.ret_cteos(),
        cteos_comum.ret_cteos("207", motivo=MOTIVO_REJEICAO),
    ),
    "mdfe": Caso(
        "/v1/transportes/mdfe/emitir",
        pedido_mdfe(),
        ret_mdfe(),
        _rejeicao(ret_mdfe("207"), "Autorizado o uso do MDF-e"),
    ),
}


@pytest.fixture
async def endpoints_transporte(sessao_db, endpoint_cte, endpoint_mdfe) -> None:
    sessao_db.add_all(cteos_comum.endpoints_cteos())
    await sessao_db.commit()


async def _documento() -> FiscalDocument:
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(FiscalDocument))).one()


async def _proibido(*, url, corpo, timeout_s):
    raise AssertionError("a repetição não fala com o autorizador")


async def _cai(*, url, corpo, timeout_s):
    raise TimeoutError("sem resposta")


def _cab(tenant_pronto) -> dict:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": "repeticao-0001"}


# ------------------------------------------------------------------ CT-e, CT-e OS e MDF-e


@pytest.mark.parametrize("linha_antiga", [False, True], ids=["linha_nova", "linha_antiga"])
@pytest.mark.parametrize("tipo", CASOS)
async def test_transporte_rejeitado_com_nprot_repete_a_rejeicao_gravada(
    cliente, tenant_pronto, endpoints_transporte, transporte_falso, tipo: str, linha_antiga: bool
) -> None:
    caso = CASOS[tipo]
    transporte_falso["resposta"] = caso.rejeitado
    primeira = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.status_code == 200, primeira.text
    assert (primeira.json()["autorizado"], primeira.json()["cstat"]) == (False, "207")
    documento = await _documento()
    # A coluna é o protocolo de autorização: o `nProt` de uma rejeição não vai para ela (só a linha antiga o tem).
    assert documento.protocolo is None
    if linha_antiga:
        await gravar(documento.id, protocolo=PROTOCOLO_REJEICAO)
    antes = (await _documento()).protocolo
    assert antes == (PROTOCOLO_REJEICAO if linha_antiga else None)

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])

    assert segunda.status_code == 200, segunda.text
    assert segunda.json() == {
        "chave": caso.corpo["chave"],
        "cstat": "207",
        "motivo": MOTIVO_REJEICAO,
        "protocolo": None,
        "autorizado": False,
        "em_processamento": False,
        "contingencia": None,
        "avisos": [],
    }
    # Relido do banco: a repetição responde do gravado e não escreve na coluna.
    assert (await _documento()).protocolo == antes


@pytest.mark.parametrize(
    ("gravado", "autorizado", "motivo"),
    [
        ({"cancelado_em": CANCELADO_EM}, False, "documento cancelado"),
        ({"codigo_status": "AUTORIZADA"}, True, None),
        # Encerrar é o fim normal da viagem: a autorização continua valendo.
        ({"encerrado_em": CANCELADO_EM}, True, None),
    ],
    ids=["cancelado", "autorizado_por_consulta", "encerrado"],
)
@pytest.mark.parametrize("tipo", CASOS)
async def test_transporte_autorizado_repete_a_situacao_de_agora(
    cliente,
    tenant_pronto,
    endpoints_transporte,
    transporte_falso,
    tipo: str,
    gravado: dict,
    autorizado: bool,
    motivo: str | None,
) -> None:
    caso = CASOS[tipo]
    transporte_falso["resposta"] = caso.autorizado
    primeira = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.json()["autorizado"] is True, primeira.text
    await gravar((await _documento()).id, **gravado)

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])

    assert segunda.status_code == 200, segunda.text
    assert segunda.json() == {
        **primeira.json(),
        "autorizado": autorizado,
        "motivo": motivo or primeira.json()["motivo"],
        "cstat": primeira.json()["cstat"] if autorizado else "",
    }


async def test_transporte_em_processamento_continua_mandando_consultar(
    cliente, tenant_pronto, endpoints_transporte, transporte_falso
) -> None:
    """`105` não é rejeição: o desfecho ainda não existe, e a repetição manda consultar a chave."""
    caso = CASOS["cte"]
    transporte_falso["resposta"] = ret_cte("105", com_protocolo=False)
    primeira = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.json()["em_processamento"] is True, primeira.text

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])

    assert segunda.status_code == 504, segunda.text
    assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


async def test_cte_os_lido_por_chave_segue_a_mesma_regra(
    cliente, tenant_pronto, endpoints_transporte, transporte_falso
) -> None:
    caso = CASOS["cteos"]
    rota = f"/v1/transportes/cte-os/{caso.corpo['chave']}"
    campos = ("situacao", "cstat", "protocolo", "autorizado")

    async def lido() -> tuple:
        corpo = (await cliente.get(rota, headers=tenant_pronto["cabecalho"])).json()
        return tuple(corpo[campo] for campo in campos)

    transporte_falso["resposta"] = caso.autorizado
    await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    documento_id = (await _documento()).id
    protocolo = cteos_comum.PROTOCOLO

    await gravar(documento_id, codigo_status="AUTORIZADA")
    assert await lido() == ("autorizado", "100", protocolo, True)
    await gravar(documento_id, cancelado_em=CANCELADO_EM)
    assert await lido() == ("cancelado", None, protocolo, False)
    await gravar(
        documento_id,
        cancelado_em=None,
        xml_autorizado=None,
        codigo_status="207",
        protocolo=PROTOCOLO_REJEICAO,
    )
    assert await lido() == ("nao_autorizado", "207", None, False)
    await gravar(documento_id, codigo_status="SEM_CONF", protocolo=None)
    assert await lido() == ("sem_confirmacao", None, None, False)


# ------------------------------------------------------------------ CT-e na SVC


@pytest.mark.parametrize(
    ("recepcao", "http", "repeticao"),
    [
        (ret_cte_svc(CHAVE_SVC, "516"), 200, 200),
        (ret_cte_svc(CHAVE_SVC, "105"), 200, 504),
        (TimeoutError("svc caiu"), 504, 504),
    ],
    ids=["rejeitado", "em_processamento", "sem_confirmacao"],
)
async def test_cte_sem_autorizacao_da_svc_so_repete_veredito(
    cliente,
    tenant_pronto,
    endpoints_svc,
    roteador: Roteador,
    recepcao,
    http: int,
    repeticao: int,
) -> None:
    roteador.respostas = {URL_SVC_STATUS: ret_status("113"), URL_SVC_RECEPCAO: recepcao}
    corpo = cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat())
    rota = "/v1/transportes/cte/emitir"
    primeira = await cliente.post(rota, json=corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.status_code == http, primeira.text
    # Linha gravada antes desta correção: o `nProt` da rejeição está na coluna.
    await gravar((await _documento()).id, protocolo=PROTOCOLO_REJEICAO)
    enviados = len(roteador.enviados)

    # A leitura da contingência não promove a linha a autorizada por causa desse protocolo.
    situacao = await cliente.get(
        f"/v1/contingencia/{CHAVE_SVC}", headers=tenant_pronto["cabecalho"]
    )
    assert situacao.json()["status"] == ("sem_confirmacao" if http == 504 else "rejeitada")
    segunda = await cliente.post(rota, json=corpo, headers=tenant_pronto["cabecalho"])

    assert segunda.status_code == repeticao, segunda.text
    assert len(roteador.enviados) == enviados
    if repeticao == 504:
        assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert f"consulte a chave {CHAVE_SVC}" in segunda.json()["proxima_acao"]
        return
    dados = segunda.json()
    assert (dados["autorizado"], dados["cstat"], dados["protocolo"]) == (False, "516", None)
    assert dados["em_processamento"] is False
    assert dados["contingencia"] == situacao.json()


# ------------------------------------------------------------------ NF-e e NFC-e


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nota_repetida_diz_a_situacao_de_agora(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, modelo: str
) -> None:
    rota = f"/v1/{modelo}/emitir"
    corpo = _pedido_nfe() if modelo == "nfe" else _pedido_nfce()
    transporte_falso["impl"] = autorizar_enviado
    primeira = await cliente.post(rota, json=corpo, headers=_cab(tenant_pronto))
    assert primeira.json()["autorizada"] is True, primeira.text
    documento_id = (await _documento()).id
    transporte_falso["impl"] = _proibido

    # Autorizada pela reconciliação: o rótulo interno não sai como cStat.
    await gravar(documento_id, codigo_status="AUTORIZADA")
    autorizada = await cliente.post(rota, json=corpo, headers=_cab(tenant_pronto))
    assert autorizada.status_code == 201, autorizada.text
    assert autorizada.json() == {**primeira.json(), "ja_existia": True}

    await gravar(documento_id, **CANCELADA)
    cancelada = await cliente.post(rota, json=corpo, headers=_cab(tenant_pronto))
    assert cancelada.json() == {
        **primeira.json(),
        "ja_existia": True,
        "autorizada": False,
        "cstat": "",
        "motivo": "Evento registrado",
        # O contrato da emissão só entrega o procNFe de nota autorizada.
        "xml_autorizado": None,
    }


@pytest.mark.parametrize(("cstat", "http"), [("225", 201), ("108", 504)])
async def test_nfe_na_svc_so_repete_veredito(
    cliente, tenant_pronto, sessao_db, transporte_falso, cstat: str, http: int
) -> None:
    """Linha da SVC `rejeitada` e documento sem confirmação: sai o último cStat da contingência, se ele decidir."""
    transporte_falso["resposta"] = retorno_nfe("<cStat>225</cStat><xMotivo>Falha</xMotivo>")
    await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    linha = contingencia.registrar(
        sessao_db,
        documento=documento,
        modelo="55",
        tp_emis="7",
        uf="GO",
        ambiente="2",
        emitido_em=CANCELADO_EM,
        autorizador="SVC-RS",
    )
    contingencia.anotar_tentativa(linha, cstat=cstat, motivo="Falha", autorizada=False)
    documento.codigo_status = "SEM_CONF"
    await sessao_db.commit()
    transporte_falso["impl"] = _proibido

    resposta = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))

    assert resposta.status_code == http, resposta.text
    if http == 201:
        assert (resposta.json()["cstat"], resposta.json()["autorizada"]) == ("225", False)
    else:
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


async def test_lista_de_nfe_mostra_cstat_e_nao_conta_cancelada_como_autorizada(
    cliente, tenant_pronto, transporte_falso
) -> None:
    transporte_falso["impl"] = autorizar_enviado
    await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    documento = await _documento()

    async def listar(filtro: str = "") -> list[tuple]:
        resposta = await cliente.get(
            f"/v1/nfe/documentos{filtro}", headers=tenant_pronto["cabecalho"]
        )
        return [(i["cstat"], i["protocolo"], i["autorizado"]) for i in resposta.json()["itens"]]

    await gravar(documento.id, codigo_status="AUTORIZADA")
    assert await listar() == [("100", documento.protocolo, True)]
    assert await listar("?apenas_autorizados=true") == [("100", documento.protocolo, True)]
    # Sem rótulo gravado, o protocolo basta para o filtro.
    await gravar(documento.id, codigo_status=None)
    assert len(await listar("?apenas_autorizados=true")) == 1

    await gravar(documento.id, cancelado_em=CANCELADO_EM)
    assert await listar() == [(None, documento.protocolo, False)]
    assert await listar("?apenas_autorizados=true") == []

    await gravar(documento.id, cancelado_em=None, **CANCELADA)
    assert await listar() == [(None, documento.protocolo, False)]
    assert await listar("?apenas_autorizados=true") == []

    await gravar(documento.id, codigo_status="SEM_CONF", protocolo=None, xml_autorizado=None)
    assert await listar() == [(None, None, False)]


def test_chave_que_nao_consta_tem_codigo_conhecido() -> None:
    """`NAO_CONSTA` só é gravado quando a consulta responde 217: o código não se perde com o rótulo."""
    assert cstat_da_prova(FiscalDocument(codigo_status="NAO_CONSTA")) == "217"


# ------------------------------------------------------------------ contingência


@pytest.mark.parametrize("cancelado", [False, True], ids=["autorizado", "cancelado"])
@pytest.mark.parametrize(
    ("tipo", "modelo", "tp_emis"),
    [
        ("nfe", "55", "4"),
        ("nfce", "65", "9"),
        ("cte", "57", "2"),
        ("cteos", "67", "2"),
        ("mdfe", "58", "2"),
    ],
)
async def test_contingencia_de_documento_cancelado_nao_sai_como_autorizada(
    cliente,
    tenant_pronto,
    sessao_db,
    transporte_falso,
    tipo: str,
    modelo: str,
    tp_emis: str,
    cancelado: bool,
) -> None:
    chave = "52261211222333000181" + modelo + "0010000000011000000011"
    marca = (
        {}
        if not cancelado
        else (CANCELADA if tipo in ("nfe", "nfce") else {"cancelado_em": CANCELADO_EM})
    )
    documento = FiscalDocument(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        tipo_documento=tipo,
        ambiente="homologacao",
        chave=chave,
        xml_assinado="<doc/>",
        protocolo="135260000000077",
        xml_autorizado=PROVA,
        **{"codigo_status": "AUTORIZADA", **marca},
    )
    sessao_db.add(documento)
    await sessao_db.flush()
    contingencia.registrar(
        sessao_db,
        documento=documento,
        modelo=modelo,
        tp_emis=tp_emis,
        uf="GO",
        ambiente="2",
        emitido_em=CANCELADO_EM,
    )
    await sessao_db.commit()
    transporte_falso["impl"] = _proibido

    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert (dados["autorizado"], dados["ja_autorizado"]) == (not cancelado, True)
    assert (dados["cstat"], dados["protocolo"]) == ("" if cancelado else "150", "135260000000077")
    esperado = None
    if cancelado:
        esperado = "Evento registrado" if marca is CANCELADA else "documento cancelado"
    assert dados["motivo"] == esperado
    # A contingência terminou (o autorizador aceitou o documento): a linha não volta à fila.
    assert dados["contingencia"]["status"] == "autorizada"
    assert await sessao_db.scalar(
        select(AuditoriaEvento.resultado).where(AuditoriaEvento.acao == "contingencia.sincronizar")
    ) == ("cancelada" if cancelado else "autorizada")


async def test_fatura_de_nota_cancelada_em_contingencia_fecha_cancelada(
    cliente, tenant_pronto, endpoints_nfce, sessao_db
) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    await gravar(
        (await _documento()).id, protocolo="135260000000077", xml_autorizado=PROVA, **CANCELADA
    )

    resposta = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert await sessao_db.scalar(select(Invoice.status)) is StatusFatura.CANCELADA


# ------------------------------------------------------------------ desfecho incerto: consultar, nunca resultado

#: Gravado por uma consulta antiga ou pela própria resposta: nada disso decide sobre o documento. O 656 é consumo
#: indevido só na NF-e; no MDF-e é rejeição de conteúdo (chave referenciada), e decide.
INCERTOS = ["SEM_CONF", "103", "105", "108", "109", "204", "217", "539", "999"]


@pytest.mark.parametrize(
    ("tipo", "gravado"),
    [(tipo, codigo) for tipo in CASOS for codigo in INCERTOS if codigo != "217"]
    + [("cte", "656"), ("cteos", "656")],
)
async def test_transporte_sem_veredito_manda_consultar(
    cliente, tenant_pronto, endpoints_transporte, transporte_falso, tipo: str, gravado: str
) -> None:
    caso = CASOS[tipo]
    transporte_falso["impl"] = _cai
    primeira = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.status_code == 504, primeira.text
    await gravar((await _documento()).id, codigo_status=gravado, mensagem_status="Motivo")

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])

    assert segunda.status_code == 504, segunda.text
    assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert f"consulte a chave {caso.corpo['chave']}" in segunda.json()["proxima_acao"]


@pytest.mark.parametrize("tipo", sorted(CASOS))
async def test_transporte_que_nao_consta_sai_de_novo_com_o_mesmo_xml(
    cliente, tenant_pronto, endpoints_transporte, transporte_falso, tipo: str
) -> None:
    """Depois do 217 da consulta, a repetição é a saída: vai o XML gravado, com a mesma chave, e uma vez só."""
    caso = CASOS[tipo]
    transporte_falso["impl"] = _cai
    primeira = await cliente.post(caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"])
    assert primeira.status_code == 504, primeira.text
    gravado = (await _documento()).xml_assinado
    await gravar((await _documento()).id, codigo_status="217", mensagem_status="Motivo")

    enviados: list[bytes] = []

    async def cai_de_novo(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return await _cai(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = cai_de_novo
    for _ in range(2):
        repetida = await cliente.post(
            caso.rota, json=caso.corpo, headers=tenant_pronto["cabecalho"]
        )
        assert repetida.status_code == 504, repetida.text
    documento = await _documento()
    assert len(enviados) == 1, "sem resposta de novo, só outra consulta libera outro envio"
    assert (documento.codigo_status, documento.xml_assinado) == ("SEM_CONF", gravado)


@pytest.mark.parametrize("gravado", ["SEM_CONF", "NAO_CONSTA", "105", "108", "204", "656", "999"])
async def test_nfce_sem_veredito_manda_consultar(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso, gravado: str
) -> None:
    transporte_falso["impl"] = _cai
    corpo = _pedido_nfce()
    primeira = await cliente.post("/v1/nfce/emitir", json=corpo, headers=_cab(tenant_pronto))
    assert primeira.status_code == 504, primeira.text
    await gravar((await _documento()).id, codigo_status=gravado)

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post("/v1/nfce/emitir", json=corpo, headers=_cab(tenant_pronto))

    assert segunda.status_code == 504, segunda.text
    assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert "/v1/nfce/" in segunda.json()["proxima_acao"]


async def test_nfce_off_line_transmitida_sem_resposta_manda_consultar(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    """Off-line só responde como emitida enquanto espera a transmissão; depois vale a regra do desfecho."""
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    transporte_falso["impl"] = _cai
    queda = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert queda.status_code == 504, queda.text

    transporte_falso["impl"] = _proibido
    repetida = await cliente.post(
        "/v1/nfce/emitir", json=_offline(), headers=_cabecalho_nfce(tenant_pronto, "nfce-cont-0002")
    )

    assert repetida.status_code == 504, repetida.text
    assert repetida.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


async def test_nfce_rejeitada_repete_a_rejeicao(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no Schema</xMotivo>"
    )
    corpo = _pedido_nfce()
    primeira = await cliente.post("/v1/nfce/emitir", json=corpo, headers=_cab(tenant_pronto))
    assert primeira.json()["cstat"] == "225", primeira.text

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post("/v1/nfce/emitir", json=corpo, headers=_cab(tenant_pronto))

    assert segunda.status_code == 201, segunda.text
    assert (segunda.json()["cstat"], segunda.json()["autorizada"]) == ("225", False)
    assert segunda.json()["motivo"] == "Falha no Schema"


@pytest.mark.parametrize(
    ("cstat", "gravado"),
    [
        ("217", "217"),
        ("108", "SEM_CONF"),
        ("656", "SEM_CONF"),
        ("252", "SEM_CONF"),
        ("999", "SEM_CONF"),
    ],
)
async def test_consulta_de_transporte_nao_grava_codigo_que_nao_decide(
    sessao_db, tenant_id, cstat: str, gravado: str
) -> None:
    """Na consulta, rejeição é do pedido de consulta (ambiente, certificado), não do documento."""
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="cte",
        chave="5" * 44,
        xml_assinado="<signed />",
        codigo_status="SEM_CONF",
        mensagem_status="envio sem confirmação",
    )
    sessao_db.add(documento)
    await sessao_db.commit()

    resultado = await transportes.aplicar_retorno(
        sessao_db,
        tenant_id=tenant_id,
        tipo_documento="cte",
        chave="5" * 44,
        ambiente="2",
        retorno=SimpleNamespace(chave="5" * 44, cstat=cstat, motivo="Motivo", autorizada=False),
        montar_proc=lambda *_: pytest.fail("sem autorização não monta prova"),
        validar_proc=lambda _: pytest.fail("sem autorização não valida prova"),
        origem=ORIGEM,
    )

    assert resultado.cstat == cstat
    assert (await situacao_gravada(documento.id))[0] == gravado


@pytest.mark.parametrize(
    ("cstat", "gravado"),
    [
        ("217", "NAO_CONSTA"),
        ("301", "301"),
        ("108", "SEM_CONF"),
        ("656", "SEM_CONF"),
        ("284", "SEM_CONF"),
    ],
)
async def test_consulta_de_nfe_nao_grava_codigo_que_nao_decide(
    sessao_db, tenant_id, cstat: str, gravado: str
) -> None:
    documento = await _documento_nfe(sessao_db, tenant_id)

    resultado = await reconciliacao.reconciliar(
        sessao_db,
        tenant_id=tenant_id,
        chave=CHAVE_CONSULTA,
        transporte=TransporteResposta(resposta_situacao(cstat=cstat, protocolo=None)),
        url="https://homologacao.sefaz.invalida/nfe/ws",
        ambiente="2",
        origem=ORIGEM,
    )

    assert resultado.cstat == cstat
    assert (await situacao_gravada(documento.id))[0] == gravado


@pytest.mark.parametrize(
    ("modelo", "cstat", "consulta", "decide"),
    [
        ("55", "225", False, True),
        ("55", "301", False, True),
        ("55", "301", True, True),
        ("55", "225", True, False),
        ("55", "217", False, False),
        ("55", "108", False, False),
        ("55", "656", False, False),
        ("55", "999", False, False),
        ("55", "204", False, False),
        ("55", "105", False, False),
        ("57", "516", False, True),
        ("57", "108", False, False),
        ("58", "656", False, True),
        ("58", "", False, False),
        ("00", "225", False, False),
    ],
)
def test_so_o_veredito_do_catalogo_decide(
    modelo: str, cstat: str, consulta: bool, decide: bool
) -> None:
    assert rejeicoes.decide_o_documento(modelo, cstat, consulta=consulta) is decide


# ------------------------------------------------------------------ fatura do documento cancelado


async def _fatura_do_documento() -> StatusFatura:
    async with obter_sessionmaker()() as outra:
        documento = (await outra.scalars(select(FiscalDocument))).one()
        fatura = await outra.get(Invoice, documento.invoice_id)
        assert fatura is not None
        return fatura.status


@pytest.mark.parametrize(
    ("tipo", "cstat", "fatura", "documento"),
    [
        ("110111", "135", StatusFatura.CANCELADA, "CANCELADA"),
        ("110110", "135", StatusFatura.AUTORIZADA, "100"),
    ],
    ids=["cancelamento", "carta_de_correcao"],
)
async def test_cancelamento_v1_fecha_a_fatura_cancelada(
    cliente, tenant_pronto, transporte_falso, tipo: str, cstat: str, fatura, documento: str
) -> None:
    transporte_falso["impl"] = autorizar_enviado
    emitida = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    chave = emitida.json()["chave"]
    assert await _fatura_do_documento() is StatusFatura.AUTORIZADA

    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_evento(chave=chave, tipo=tipo, cstat=cstat)
    rota, corpo = (
        ("cancelar", {"justificativa": "Cancelamento por erro de digitacao"})
        if tipo == "110111"
        else ("carta-correcao", {"correcao": "Correcao do endereco de entrega do destinatario"})
    )
    resposta = await cliente.post(
        f"/v1/nfe/{chave}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert await _fatura_do_documento() is fatura
    assert (await _documento()).codigo_status == documento


async def test_cancelamento_v2_confirmado_por_reconsulta_fecha_a_fatura(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    # O v2 não cria fatura; aqui ela é ligada à mão para provar que a reconsulta também a fecha.
    fatura = Invoice(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        idempotency_key=f"v2-{ref}",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="venda",
        competencia="2026-12",
    )
    sessao_db.add(fatura)
    await sessao_db.commit()
    await gravar((await _documento()).id, invoice_id=fatura.id)
    pedido_evento, evento_xml = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    digest = await _digest(sessao_db, chave)
    _responder(
        transporte_falso,
        situacao(
            chave,
            cstat="101",
            protocolo=prot_nfe(chave, digest),
            eventos=(evento_xml + ret_evento(chave, nprot="135260000000077"),),
        ),
    )

    resolvido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar",
        headers=cab,
    )

    assert resolvido.json()["estado"] == "registrado", resolvido.text
    assert await _fatura_do_documento() is StatusFatura.CANCELADA


# ------------------------------------------------------------------ NF-e rejeitada fora da contingência


@pytest.mark.parametrize(("cstat", "http"), [("225", 201), ("108", 504), ("204", 504)])
async def test_nfe_rejeitada_repete_a_rejeicao_e_sem_veredito_manda_consultar(
    cliente, tenant_pronto, transporte_falso, cstat: str, http: int
) -> None:
    transporte_falso["resposta"] = retorno_nfe(
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo>"
    )
    primeira = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    assert primeira.json()["cstat"] == cstat, primeira.text

    transporte_falso["impl"] = _proibido
    segunda = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))

    assert segunda.status_code == http, segunda.text
    if http == 504:
        assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        return
    dados = segunda.json()
    assert (dados["cstat"], dados["motivo"], dados["autorizada"]) == ("225", "Motivo 225", False)
    assert (dados["ja_existia"], dados["protocolo"], dados["chave"]) == (
        True,
        None,
        primeira.json()["chave"],
    )


# ------------------------------------------------------------------ 573 no cancelamento v1: prova pela consulta

NPROT_CANCELAMENTO = "135260000000077"
JUSTIFICATIVA_V1 = {"justificativa": "Cancelamento por erro de digitacao"}


class Autorizador:
    """Evento e consulta de situação no mesmo dublê: o que cada um responde, e o evento que saiu."""

    def __init__(self, chave: str, digest: str) -> None:
        self.chave = chave
        self.digest = digest
        self.evento: object = None
        self.consulta: object = None
        self.enviados: list[str] = []
        self.consultas = 0

    def prova(self) -> bytes:
        """`retConsSitNFe` listando o cancelamento que saiu, com protocolo: a prova do evento."""
        return situacao(
            self.chave,
            cstat="101",
            protocolo=prot_nfe(self.chave, self.digest),
            eventos=(self.enviados[0] + ret_evento(self.chave, nprot=NPROT_CANCELAMENTO),),
        )

    def sem_prova(self) -> bytes:
        return situacao(self.chave, cstat="100", protocolo=prot_nfe(self.chave, self.digest))

    def sem_protocolo(self) -> bytes:
        """O cancelamento listado, mas sem `nProt`: não é prova (ONB-031)."""
        return situacao(
            self.chave,
            cstat="101",
            protocolo=prot_nfe(self.chave, self.digest),
            eventos=(self.enviados[0] + ret_evento(self.chave, nprot=None),),
        )

    async def __call__(self, *, url, corpo, timeout_s):
        if b"consSitNFe" in corpo:
            self.consultas += 1
            resposta = self.consulta() if callable(self.consulta) else self.consulta
        else:
            self.enviados.append(evento_enviado(corpo))
            resposta = self.evento
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


@pytest.fixture
async def nfe_autorizada(cliente, tenant_pronto, transporte_falso, sessao_db) -> Autorizador:
    await _consulta_cadastrada(sessao_db)
    transporte_falso["impl"] = autorizar_enviado
    emitida = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    chave = emitida.json()["chave"]
    autorizador = Autorizador(chave, await _digest(sessao_db, chave))
    transporte_falso["impl"] = autorizador
    return autorizador


async def _cancelar(cliente, tenant_pronto, chave: str, rota: str = "cancelar"):
    corpo = (
        JUSTIFICATIVA_V1
        if rota == "cancelar"
        else {"correcao": "Correcao do endereco de entrega do destinatario"}
    )
    return await cliente.post(
        f"/v1/nfe/{chave}/{rota}", json=corpo, headers=tenant_pronto["cabecalho"]
    )


async def _eventos_gravados() -> list[tuple[int, str | None, str | None, bool]]:
    async with obter_sessionmaker()() as outra:
        eventos = (await outra.scalars(select(NfeEvento).order_by(NfeEvento.sequencia))).all()
        return [
            (e.sequencia, e.cstat, e.protocolo_evento, e.proc_evento is not None) for e in eventos
        ]


async def test_cancelamento_que_caiu_e_volta_573_cancela_com_a_prova_da_consulta(
    cliente, tenant_pronto, nfe_autorizada: Autorizador
) -> None:
    nfe_autorizada.evento = TimeoutError("sem resposta")
    queda = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)
    assert queda.status_code == 504, queda.text

    nfe_autorizada.evento = retorno_evento(chave=nfe_autorizada.chave, cstat="573")
    nfe_autorizada.consulta = nfe_autorizada.prova
    repetido = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)

    assert repetido.status_code == 200, repetido.text
    dados = repetido.json()
    assert (dados["registrado"], dados["ja_estava_registrado"]) == (True, True)
    assert dados["cancelamento_a_confirmar"] is False
    assert (dados["protocolo"], dados["sequencia"]) == (NPROT_CANCELAMENTO, 1)
    assert (await _documento()).codigo_status == "CANCELADA"
    assert await _fatura_do_documento() is StatusFatura.CANCELADA
    assert await _eventos_gravados() == [(1, "135", NPROT_CANCELAMENTO, True)]


@pytest.mark.parametrize(
    "consulta",
    ["sem_prova", "evento_sem_protocolo", "fora_do_ar", "soap_fault", "sem_endpoint"],
)
async def test_573_sem_prova_diz_que_o_cancelamento_esta_a_confirmar(
    cliente, tenant_pronto, nfe_autorizada: Autorizador, sessao_db, consulta: str
) -> None:
    nfe_autorizada.evento = retorno_evento(chave=nfe_autorizada.chave, cstat="573")
    nfe_autorizada.consulta = {
        "sem_prova": nfe_autorizada.sem_prova,
        "evento_sem_protocolo": nfe_autorizada.sem_protocolo,
        "fora_do_ar": TimeoutError("consulta sem resposta"),
        "soap_fault": FAULT,
        "sem_endpoint": None,
    }[consulta]
    if consulta == "sem_endpoint":
        await sessao_db.execute(
            delete(WebserviceSefaz).where(
                WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO
            )
        )
        await sessao_db.commit()

    resposta = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)

    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    # Sem a prova da consulta, o 573 não é registro: `registrado` falso e o cancelamento a confirmar.
    assert (dados["registrado"], dados["ja_estava_registrado"]) == (False, True)
    assert dados["cancelamento_a_confirmar"] is True
    assert nfe_autorizada.consultas == (0 if consulta == "sem_endpoint" else 1)
    # Nada afirma o cancelamento: a nota e a fatura seguem como estavam, e o 573 fica gravado com o retorno dele
    # como veio (cStat 573, que não é prova de registro).
    assert (await _documento()).codigo_status == "100"
    assert await _fatura_do_documento() is StatusFatura.AUTORIZADA
    assert await _eventos_gravados() == [(1, "573", None, True)]
    assert (
        await sessao_db.scalar(
            select(AuditoriaEvento.resultado).where(
                AuditoriaEvento.acao == "nfe.evento.110111.registrado"
            )
        )
        == "a_confirmar"
    )

    if consulta == "sem_endpoint":
        return
    # Repetir o pedido é a reconciliação: com a prova na consulta, a nota fecha cancelada.
    nfe_autorizada.consulta = nfe_autorizada.prova
    de_novo = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)
    assert de_novo.json()["cancelamento_a_confirmar"] is False, de_novo.text
    assert (await _documento()).codigo_status == "CANCELADA"
    assert await _fatura_do_documento() is StatusFatura.CANCELADA
    assert await _eventos_gravados() == [(1, "135", NPROT_CANCELAMENTO, True)]


async def test_dois_pedidos_de_cancelamento_ao_mesmo_tempo_gravam_uma_prova(
    cliente, tenant_pronto, nfe_autorizada: Autorizador, transporte_falso
) -> None:
    nfe_autorizada.evento = retorno_evento(chave=nfe_autorizada.chave, cstat="573")
    nfe_autorizada.consulta = nfe_autorizada.prova
    no_ar, liberar = asyncio.Event(), asyncio.Event()

    async def segurar(**pedido) -> object:
        """O primeiro envio fica na rede até o segundo pedido ter a resposta dele."""
        no_ar.set()
        await liberar.wait()
        return await nfe_autorizada(**pedido)

    transporte_falso["impl"] = segurar
    primeiro = asyncio.create_task(_cancelar(cliente, tenant_pronto, nfe_autorizada.chave))
    async with asyncio.timeout(60):
        await no_ar.wait()
        segundo = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)
        liberar.set()
        feito = await primeiro
    repetido = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave)

    # O cancelamento vai ao banco antes da rede: o segundo não envia nada, e repetido depois acha a prova.
    assert segundo.status_code == 409, segundo.text
    assert segundo.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert [r.status_code for r in (feito, repetido)] == [200, 200], [feito.text, repetido.text]
    assert [r.json()["cancelamento_a_confirmar"] for r in (feito, repetido)] == [False, False]
    assert len(nfe_autorizada.enviados) == 1
    assert (await _documento()).codigo_status == "CANCELADA"
    assert await _fatura_do_documento() is StatusFatura.CANCELADA
    assert await _eventos_gravados() == [(1, "135", NPROT_CANCELAMENTO, True)]


async def test_cancelamento_de_nota_de_outro_tenant_nao_consulta_nem_toca_a_nota(
    cliente, tenant_pronto, nfe_autorizada: Autorizador
) -> None:
    outro = await tenant_com_escopo(cliente)
    nfe_autorizada.evento = retorno_evento(chave=nfe_autorizada.chave, cstat="573")
    nfe_autorizada.consulta = nfe_autorizada.prova

    resposta = await cliente.post(
        f"/v1/nfe/{nfe_autorizada.chave}/cancelar",
        json=JUSTIFICATIVA_V1,
        headers=outro["cabecalho"],
    )

    assert resposta.status_code == 404, resposta.text
    assert (nfe_autorizada.enviados, nfe_autorizada.consultas) == ([], 0)
    assert (await _documento()).codigo_status == "100"
    assert await _fatura_do_documento() is StatusFatura.AUTORIZADA


async def test_carta_de_correcao_com_573_sem_a_prova_fica_sem_desfecho_e_nunca_cancela(
    cliente, tenant_pronto, nfe_autorizada: Autorizador
) -> None:
    """O 573 da carta busca a prova do mesmo texto (`tests/test_nfe_evento_rede_livre.py`). Sem ela, a sequência pode ser
    de outra carta: não vira registro deste texto, responde 504 e a nota segue autorizada."""
    nfe_autorizada.evento = retorno_evento(chave=nfe_autorizada.chave, tipo="110110", cstat="573")
    nfe_autorizada.consulta = TimeoutError("consulta sem resposta")

    resposta = await _cancelar(cliente, tenant_pronto, nfe_autorizada.chave, "carta-correcao")

    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    assert nfe_autorizada.consultas == 1
    assert (await _documento()).codigo_status == "100"
    assert await _fatura_do_documento() is StatusFatura.AUTORIZADA


# ------------------------------------------------------------------ 573 no cancelamento v2


async def _ligar_fatura(sessao_db, tenant_pronto, referencia_v2: str) -> None:
    """O v2 não cria fatura; aqui ela é ligada à mão para provar que o 573 com prova também a fecha."""
    fatura = Invoice(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        idempotency_key=f"v2-{referencia_v2}",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="venda",
        competencia="2026-12",
    )
    sessao_db.add(fatura)
    await sessao_db.commit()
    await gravar((await _documento()).id, invoice_id=fatura.id)


@pytest.mark.parametrize("consulta", ["com_prova", "sem_prova", "sem_endpoint"])
async def test_v2_cancelamento_573_so_cancela_com_a_prova_da_consulta(
    cliente, tenant_pronto, transporte_falso, sessao_db, consulta: str
) -> None:
    if consulta != "sem_endpoint":
        await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    await _ligar_fatura(sessao_db, tenant_pronto, ref)
    autorizador = Autorizador(chave, await _digest(sessao_db, chave))
    autorizador.evento = retorno_evento(chave=chave, cstat="573")
    autorizador.consulta = autorizador.prova if consulta == "com_prova" else autorizador.sem_prova
    transporte_falso["impl"] = autorizador
    idempotencia = referencia_v2()

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": idempotencia,
            "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
        },
        headers=cab,
    )

    assert resposta.status_code < 300, resposta.text
    provado = consulta == "com_prova"
    assert resposta.json()["estado"] == ("registrado" if provado else "situacao_incerta")
    documento = (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()
    assert (documento["estado"] == "cancelado") is provado
    assert ((await _documento()).codigo_status == "CANCELADA") is provado
    assert await _fatura_do_documento() is (
        StatusFatura.CANCELADA if provado else StatusFatura.AUTORIZADA
    )
    assert autorizador.consultas == (0 if consulta == "sem_endpoint" else 1)
    if provado or consulta == "sem_endpoint":
        return

    # A reconsulta do evento (v2) pega o 573 sem prova e fecha quando a prova aparece.
    autorizador.consulta = autorizador.prova
    resolvido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{idempotencia}/reconsultar", headers=cab
    )
    assert resolvido.json()["estado"] == "registrado", resolvido.text
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()[
        "estado"
    ] == "cancelado"
    assert await _fatura_do_documento() is StatusFatura.CANCELADA


# ------------------------------------------------------------------ contraprova: NFC-e off-line e fatura com 2 notas


async def test_nfce_off_line_recusada_na_transmissao_repete_a_recusa(
    cliente, tenant_pronto, endpoints_nfce, transporte_falso
) -> None:
    """A transmissão grava o cStat da recusa no documento, não só na linha da contingência: a repetição o acha."""
    chave = (await _emitir_offline(cliente, tenant_pronto))["chave"]
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no Schema</xMotivo>"
    )
    recusada = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert recusada.json()["contingencia"]["status"] == "rejeitada", recusada.text

    transporte_falso["impl"] = _proibido
    repetida = await cliente.post(
        "/v1/nfce/emitir",
        json=_offline(),
        headers=_cabecalho_nfce(tenant_pronto, "nfce-cont-0002"),
    )

    assert repetida.status_code == 201, repetida.text
    dados = repetida.json()
    assert (dados["cstat"], dados["motivo"], dados["autorizada"]) == (
        "225",
        "Falha no Schema",
        False,
    )
    assert dados["contingencia"]["status"] == "rejeitada"


@pytest.mark.parametrize(
    ("outra", "fatura"),
    [("autorizada", StatusFatura.AUTORIZADA), ("cancelada", StatusFatura.CANCELADA)],
)
async def test_cancelar_uma_nota_nao_fecha_a_fatura_que_outra_nota_ainda_acoberta(
    cliente, tenant_pronto, transporte_falso, sessao_db, outra: str, fatura
) -> None:
    """Fatura com duas notas (substituída e substituta, off-line e normal): só fecha cancelada sem nota viva."""
    transporte_falso["impl"] = autorizar_enviado
    emitida = await cliente.post("/v1/nfe/emitir", json=_pedido_nfe(), headers=_cab(tenant_pronto))
    chave = emitida.json()["chave"]
    primeira = await _documento()
    # Outra chave **válida**: o último dígito do `cNF` muda e o DV (módulo 11) é recalculado.
    corpo43 = chave[:42] + ("1" if chave[42] != "1" else "2")
    outra_chave = corpo43 + digito_verificador(corpo43)
    assert outra_chave != chave
    sessao_db.add(
        FiscalDocument(
            tenant_id=primeira.tenant_id,
            invoice_id=primeira.invoice_id,
            tipo_documento="nfe",
            ambiente="homologacao",
            chave=outra_chave,
            protocolo="135260000000088",
            xml_autorizado=PROVA,
            codigo_status="100" if outra == "autorizada" else "CANCELADA",
        )
    )
    await sessao_db.commit()

    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_evento(chave=chave)
    resposta = await cliente.post(
        f"/v1/nfe/{chave}/cancelar", json=JUSTIFICATIVA_V1, headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    async with obter_sessionmaker()() as outra_sessao:
        cancelada = await outra_sessao.get(FiscalDocument, primeira.id)
        assert cancelada is not None and cancelada.codigo_status == "CANCELADA"
        fechada = await outra_sessao.get(Invoice, primeira.invoice_id)
        assert fechada is not None and fechada.status is fatura
