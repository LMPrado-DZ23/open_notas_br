"""A substituta em contingência já foi entregue ao comprador: enquanto há folga ela espera a consulta da primeira nota da
venda, e nas últimas 6 horas do prazo dela sai mesmo sem essa resposta. Rota real, PostgreSQL real e o autorizador dublê.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from sqlalchemy import update

from tests.contingencia_v2_comum import (
    cai,
    chave_de,
    emitir,
    epec,
    recusa,
    rota,
)
from tests.contrato_v2_comum import situacao
from tests.test_nfe_autorizada_com_alerta import (
    _digest,
    _legado,
    autoriza,
    consulta_120,
    protocolo_120,
    sefaz,
)
from tests.test_v2_chave_cedida_contingencia import (
    ALERTA,
    TRANSMISSOES,
    _acionar,
    _chave_de_b,
    _conferir_devolvida,
    _gravar,
    _pedido,
    _reemitida,
)

__all__ = ["sefaz"]

OUTRA_CHAVE_DE_A = [("nfce", "1", "9"), ("nfe", "1", "4"), ("nfe", "1", "5")]
NO_FIM, COM_FOLGA = timedelta(hours=5, minutes=55), timedelta(hours=6, minutes=5)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _faltando(tempo: timedelta) -> None:
    await _gravar(update(DocumentoContingencia).values(prazo_transmissao=datetime.now(UTC) + tempo))


def _sem_resposta_de_a(sefaz, caso: str) -> None:
    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        if caso == "656":
            return situacao(chave, cstat="656")
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]))
        novo = "" if caso == "sem-digval" else f"<digVal>{'A' * 27}=</digVal>"
        return situacao(chave, cstat="120", protocolo=re.sub(r"<digVal>[^<]+</digVal>", novo, prot))

    sefaz.consulta = cai if caso == "fora-do-ar" else responder


async def _transmitir(quem, cliente, tenant, sefaz, modelo, ref_a, ref_b):
    sefaz.envio = autoriza()
    return await _acionar(
        quem, cliente, tenant, sefaz, modelo, ref_a, ref_b, await _chave_de_b(ref_b)
    )


@pytest.mark.parametrize("quem", TRANSMISSOES)
@pytest.mark.parametrize("caso", ["fora-do-ar", "656", "sem-digval", "outro-xml"])
@pytest.mark.parametrize(("modelo", "de", "para"), OUTRA_CHAVE_DE_A)
async def test_no_fim_do_prazo_a_substituta_sai_sem_a_resposta_da_primeira(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, caso, quem
) -> None:
    ref_a, ref_b, chave_a = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )
    _sem_resposta_de_a(sefaz, caso)
    await _faltando(COM_FOLGA)
    envios, eventos = sefaz.quantas("envio"), sefaz.quantas("evento")
    await _transmitir(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b)
    assert (sefaz.quantas("envio"), sefaz.quantas("evento")) == (envios, eventos)

    registro_padrao.resetar()
    await _faltando(NO_FIM)
    await _transmitir(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b)

    assert sefaz.quantas("envio") == envios + 1
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", ref_a)
    ((codigo, texto),) = [(a["codigo"], a["mensagem"]) for a in b["avisos"]]
    assert codigo == "OUTRA_NOTA_SEM_RESPOSTA" and ref_a in texto and "cancelada" in texto
    # A primeira continua à vista, e a consulta ainda a resolve.
    a = (await rota(cliente, tenant_pronto, modelo, ref_a)).json()
    assert (a["estado"], a["chave"]) == ("situacao_incerta", chave_a)
    pendentes = (await cliente.get("/v2/pendentes", headers=tenant_pronto["cabecalho"])).json()
    assert ref_a in [item["referencia"] for item in pendentes["itens"]]
    registro_padrao.resetar()
    consulta_120(sefaz)
    assert (await rota(cliente, tenant_pronto, modelo, ref_a, "/reconsultar")).json()[
        "estado"
    ] == "autorizado"
    for ref, outra in ((ref_a, ref_b), (ref_b, ref_a)):
        lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()
        assert (lida["outra_nota_da_venda"], lida["avisos"]) == (outra, [])


async def test_com_o_prazo_ja_vencido_a_substituta_tambem_sai(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9", enviada=False
    )
    sefaz.consulta = cai
    await _faltando(-timedelta(hours=1))
    await _transmitir("regularizar-b", cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b)
    assert (await rota(cliente, tenant_pronto, "nfce", ref_b)).json()["estado"] == "autorizado"


@pytest.mark.parametrize("quem", TRANSMISSOES)
async def test_no_fim_do_prazo_com_a_chave_da_primeira_a_duplicidade_devolve_a_chave(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    """B tem a chave de A: o autorizador recusa a segunda (204), e a consulta seguinte devolve a chave."""
    achados = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9", enviada=False
    )
    await _faltando(NO_FIM)
    sefaz.consulta, sefaz.envio = cai, recusa("204", "Duplicidade de NF-e")
    envios = sefaz.quantas("envio")
    await _acionar(quem, cliente, tenant_pronto, sefaz, "nfce", *achados)
    assert sefaz.quantas("envio") == envios + 1
    registro_padrao.resetar()
    consulta_120(sefaz)
    await _acionar(quem, cliente, tenant_pronto, sefaz, "nfce", *achados)
    assert sefaz.quantas("envio") == envios + 1
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, "nfce", *achados)


async def test_a_chave_autorizada_para_a_substituta_nao_e_outra_nota(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Uma chave só vale para um XML: autorizada a de B, com a mesma chave, não há nota de A a cancelar."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9", enviada=False
    )
    await _faltando(NO_FIM)
    sefaz.consulta = cai
    await _transmitir("regularizar-b", cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b)
    b = (await rota(cliente, tenant_pronto, "nfce", ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"], b["avisos"]) == ("autorizado", None, [])


@pytest.mark.parametrize("quem", ["regularizar-b", "v1-transmitir"])
@pytest.mark.parametrize(("modelo", "de", "para"), OUTRA_CHAVE_DE_A)
async def test_repetir_a_substituta_ja_autorizada_devolve_a_autorizacao_sem_consultar(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, quem
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )
    sefaz.consulta = cai
    await _faltando(NO_FIM)
    await _transmitir(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b)
    await _faltando(COM_FOLGA)
    chamadas = len(sefaz.chamadas)
    repetida = await _acionar(
        quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, await _chave_de_b(ref_b)
    )
    assert repetida.status_code == 200, repetida.text
    dados = repetida.json()
    assert dados.get("estado") == "autorizado" or dados["ja_autorizado"] is True
    assert len(sefaz.chamadas) == chamadas


@pytest.mark.parametrize("caso", ["fora-do-ar", "656"])
@pytest.mark.parametrize("quem", ["regularizar-b", "v1-transmitir"])
@pytest.mark.parametrize(("modelo", "de", "para"), [*OUTRA_CHAVE_DE_A, ("nfce", "9", "9")])
async def test_o_504_cita_a_referencia_e_a_chave_da_primeira(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, quem, caso
) -> None:
    ref_a, ref_b, chave_a = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )
    _sem_resposta_de_a(sefaz, caso)
    feito = await _acionar(
        quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, await _chave_de_b(ref_b)
    )
    erro = feito.json()
    assert (feito.status_code, erro["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert ref_a in erro["detail"] and chave_a in erro["detail"]
    assert erro["referencia"] == ref_a and erro["pode_ter_sido_processada"] is True


@pytest.mark.parametrize("quem", ["regularizar-b", "worker"])
async def test_no_fim_do_prazo_o_epec_que_faltava_e_a_nota_saem_sem_a_resposta_da_primeira(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfe", "1", "4", enviada=False
    )
    await _gravar(update(DocumentoContingencia).values(epec_protocolo=None, epec_cstat=None))
    sefaz.consulta, sefaz.evento = cai, epec()
    await _faltando(NO_FIM)
    eventos = sefaz.quantas("evento")
    for _ in range(2):
        await _transmitir(quem, cliente, tenant_pronto, sefaz, "nfe", ref_a, ref_b)
        registro_padrao.resetar()
    assert sefaz.quantas("evento") == eventos + 1
    b = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", ref_a)


async def _duas_anteriores(
    cliente, tenant_pronto, sefaz, sessao_db, modelo: str, de_b: str, para: str
) -> tuple[dict, dict, dict]:
    """A, normal, e B (`de_b`), incertas; C, em contingência, por transmitir."""
    recusada = update(DocumentoV2).values(rejeicao={"cStat": "999", "xMotivo": "x"})
    a = _pedido(modelo, "1")
    await _legado(cliente, tenant_pronto, sefaz, sessao_db, modelo, a)
    await _gravar(recusada)
    b = _pedido(modelo, de_b, substitui_referencia=a["referencia"], natOp="OUTRA NATUREZA")
    await _legado(cliente, tenant_pronto, sefaz, sessao_db, modelo, b)
    await _gravar(recusada)
    c = _pedido(modelo, para, substitui_referencia=b["referencia"])
    assert (await emitir(cliente, tenant_pronto, modelo, c)).json()["estado"] == "em_contingencia"
    await _gravar(
        update(DocumentoV2)
        .where(DocumentoV2.referencia.in_([a["referencia"], b["referencia"]]))
        .values(rejeicao=ALERTA)
    )
    return a, b, c


async def test_duas_anteriores_sem_resposta_e_a_emissao_repetida_mostra_o_aviso(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """C sai no fim do prazo e aponta uma nota só."""
    a, b, c = await _duas_anteriores(cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9")
    sefaz.consulta, sefaz.envio = cai, autoriza()
    await _faltando(NO_FIM)
    saiu = await rota(cliente, tenant_pronto, "nfce", c["referencia"], "/regularizar")
    assert saiu.status_code == 200, saiu.text
    repetida = (await emitir(cliente, tenant_pronto, "nfce", c)).json()
    assert repetida["estado"] == "autorizado"
    assert repetida["outra_nota_da_venda"] in (a["referencia"], b["referencia"])
    ((codigo, tag),) = [(x["codigo"], x["tag"]) for x in repetida["avisos"]]
    assert (codigo, tag) == ("OUTRA_NOTA_SEM_RESPOSTA", "outra_nota_da_venda")


async def test_linha_sem_prazo_gravado_continua_esperando_a_primeira(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9", enviada=False
    )
    await _gravar(update(DocumentoContingencia).values(prazo_transmissao=None))
    sefaz.consulta = cai
    feito = await _transmitir("regularizar-b", cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b)
    assert feito.status_code == 504, feito.text


async def test_com_folga_a_segunda_anterior_sem_resposta_tambem_segura_a_substituta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A normal e B em SVC têm chaves diferentes: B não consta, e A continua sem resposta."""
    a, b, c = await _duas_anteriores(cliente, tenant_pronto, sefaz, sessao_db, "nfe", "7", "4")
    perguntas = []

    def so_a_primeira_vez(corpo: bytes) -> bytes:
        perguntas.append(chave_de(corpo))
        return situacao(perguntas[-1], cstat="217" if len(perguntas) == 1 else "656")

    sefaz.consulta, sefaz.envio = so_a_primeira_vez, autoriza()
    await _faltando(COM_FOLGA)
    envios = sefaz.quantas("envio")
    feito = await rota(cliente, tenant_pronto, "nfe", c["referencia"], "/regularizar")
    assert feito.status_code == 504 and a["referencia"] in feito.json()["detail"], feito.text
    assert len(set(perguntas)) == 2 and sefaz.quantas("envio") == envios
    resolvida = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()
    assert resolvida["estado"] == "erro_envio"
