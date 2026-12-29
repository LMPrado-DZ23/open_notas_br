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
from sqlalchemy import select, update

from tests.conftest import tenant_com_escopo
from tests.contingencia_v2_comum import (
    cai,
    cancelamento,
    chave_de,
    emitir,
    epec,
    recusa,
    rodar_worker,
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


SEM_REGISTRO = {
    "sem-resposta": {"epec_cstat": None, "status": "pendente"},
    "recusado": {"epec_cstat": "142", "status": "epec_recusado"},
    "573-sem-protocolo": {"epec_cstat": "573", "status": "pendente"},
}


@pytest.mark.parametrize("prazo", [NO_FIM, -timedelta(hours=1)], ids=["no-fim", "vencido"])
@pytest.mark.parametrize("quem", [*TRANSMISSOES, "v1-epec"])
@pytest.mark.parametrize("caso", ["sem-resposta", "recusado"])
async def test_epec_sem_registro_espera_a_primeira_mesmo_no_fim_do_prazo(
    cliente, tenant_pronto, sefaz, sessao_db, caso, quem, prazo
) -> None:
    """Sem o evento registrado, o DANFE fica bloqueado e ninguém recebeu B: ela não sai com A sem desfecho."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfe", "1", "4", enviada=False
    )
    await _gravar(
        update(DocumentoContingencia).values(
            epec_protocolo=None, epec_registrado_em=None, **SEM_REGISTRO[caso]
        )
    )
    chave_b = await _chave_de_b(ref_b)
    impresso = await cliente.get(
        f"/v1/contingencia/{chave_b}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert (impresso.status_code, impresso.json()["codigo"]) == (409, "REPRESENTACAO_BLOQUEADA")
    sefaz.consulta, sefaz.evento, sefaz.envio = cai, epec(), autoriza()
    await _faltando(prazo)
    envios, eventos = sefaz.quantas("envio"), sefaz.quantas("evento")

    async def acionar():
        registro_padrao.resetar()
        if quem == "v1-epec":
            return await cliente.post(
                f"/v1/contingencia/{chave_b}/epec", headers=tenant_pronto["cabecalho"]
            )
        return await _acionar(quem, cliente, tenant_pronto, sefaz, "nfe", ref_a, ref_b, chave_b)

    for _ in range(2):
        feito = await acionar()
        if quem != "worker":
            assert feito.status_code == 504 and ref_a in feito.json()["detail"], feito.text
    assert (sefaz.quantas("envio"), sefaz.quantas("evento")) == (envios, eventos)
    b = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert b["estado"] != "autorizado" and b["outra_nota_da_venda"] is None

    # A não consta: B segue o caminho dela, com o evento antes da nota.
    sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="217")
    for _ in range(2):
        await _acionar("regularizar-b", cliente, tenant_pronto, sefaz, "nfe", ref_a, ref_b, chave_b)
    assert sefaz.quantas("evento") == eventos + 1
    b = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", None)


async def _autorizada_e_epec_sem_registro(
    cliente, tenant_pronto, sefaz, sessao_db, caso: str
) -> tuple[str, str, str]:
    """A autorizada com outra chave, e B, EPEC, sem o evento registrado. Devolve as referências e a chave de B."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfe", "1", "4", enviada=False
    )
    await _gravar(
        update(DocumentoContingencia).values(
            epec_protocolo=None, epec_registrado_em=None, **SEM_REGISTRO[caso]
        )
    )
    a = (await rota(cliente, tenant_pronto, "nfe", ref_a, "/reconsultar")).json()
    assert a["estado"] == "autorizado", a
    sefaz.evento, sefaz.envio = epec(), autoriza()
    return ref_a, ref_b, await _chave_de_b(ref_b)


async def _um_passo(quem: str, cliente, tenant, sefaz, refs: tuple[str, str, str]):
    registro_padrao.resetar()
    if quem == "v1-epec":
        return await cliente.post(f"/v1/contingencia/{refs[2]}/epec", headers=tenant["cabecalho"])
    return await _acionar(quem, cliente, tenant, sefaz, "nfe", *refs)


@pytest.mark.parametrize("resposta", ["217", "656", "fora-do-ar", "ilegivel", "outra-chave"])
@pytest.mark.parametrize("quem", [*TRANSMISSOES, "v1-epec"])
@pytest.mark.parametrize("caso", ["sem-resposta", "recusado"])
async def test_epec_sem_registro_nao_sai_com_outra_nota_da_venda_autorizada(
    cliente, tenant_pronto, sefaz, sessao_db, caso, quem, resposta
) -> None:
    refs = await _autorizada_e_epec_sem_registro(cliente, tenant_pronto, sefaz, sessao_db, caso)
    perguntadas = []

    def responder(corpo: bytes) -> bytes:
        perguntadas.append(chave_de(corpo))
        if resposta == "fora-do-ar":
            return cai(corpo)
        if resposta == "ilegivel":
            return b"<html/>"
        if resposta == "outra-chave":
            return sefaz.com_epec(corpo).replace(refs[2].encode(), b"9" * 44)
        return situacao(perguntadas[-1], cstat=resposta)

    sefaz.consulta = responder
    antes = [sefaz.quantas(servico) for servico in ("envio", "evento")]
    # O EPEC recusado já não está na fila do worker.
    fora_da_fila = quem == "worker" and caso == "recusado"
    for _ in range(2):
        feito = await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
        if quem == "worker":
            assert (feito["adiadas"], feito["falhas"]) == (int(not fora_da_fila), 0), feito
            continue
        erro = feito.json()
        assert (feito.status_code, erro["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL"), erro
        assert refs[0] in erro["detail"] and "autorizada" in erro["detail"]
        assert "registro do EPEC" in erro["detail"] and refs[1] in erro["proxima_acao"]
        assert erro["referencia"] == refs[1]
    depois = [sefaz.quantas(servico) for servico in ("envio", "evento")]
    assert depois == antes
    assert perguntadas == ([] if fora_da_fila else [refs[2]] * 2)


@pytest.mark.parametrize("quem", [*TRANSMISSOES, "v1-epec"])
async def test_epec_que_a_consulta_lista_segue_com_a_outra_nota_apontada(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    """O EPEC registrado sem a nota bloqueia o emitente: B sai, e o evento não é enviado de novo."""
    refs = await _autorizada_e_epec_sem_registro(
        cliente, tenant_pronto, sefaz, sessao_db, "sem-resposta"
    )
    sefaz.consulta = sefaz.com_epec
    eventos = sefaz.quantas("evento")
    feito = await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
    if quem == "v1-epec":
        assert feito.json()["epec_protocolo"] == "891260000000001", feito.text
    if quem != "v1-transmitir":
        await _um_passo("regularizar-b", cliente, tenant_pronto, sefaz, refs)
    b = (await rota(cliente, tenant_pronto, "nfe", refs[1])).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", refs[0])
    assert sefaz.quantas("evento") == eventos


@pytest.mark.parametrize("cstat", ["573", "485"])
@pytest.mark.parametrize("quem", TRANSMISSOES)
async def test_epec_que_o_autorizador_diz_ja_ter_sai_com_a_outra_nota_autorizada(
    cliente, tenant_pronto, sefaz, sessao_db, quem, cstat
) -> None:
    refs = await _autorizada_e_epec_sem_registro(
        cliente, tenant_pronto, sefaz, sessao_db, "573-sem-protocolo"
    )
    await _gravar(update(DocumentoContingencia).values(epec_cstat=cstat))
    consultas = sefaz.quantas("consulta")
    await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
    b = (await rota(cliente, tenant_pronto, "nfe", refs[1])).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", refs[0])
    assert sefaz.quantas("consulta") == consultas


@pytest.mark.parametrize("quem", ["regularizar-b", "worker"])
async def test_a_outra_nota_cancelada_nao_segura_o_epec(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    refs = await _autorizada_e_epec_sem_registro(
        cliente, tenant_pronto, sefaz, sessao_db, "sem-resposta"
    )
    sefaz.evento = cancelamento
    pedido = {
        "tipo": "cancelamento",
        "idempotencia": "cancelar-0001",
        "dados": {"justificativa": "venda desfeita pelo cliente"},
    }
    await rota(cliente, tenant_pronto, "nfe", refs[0], "/eventos", json=pedido)
    a = (await rota(cliente, tenant_pronto, "nfe", refs[0])).json()
    assert a["estado"] == "cancelado", a
    sefaz.evento, sefaz.consulta = epec(), cai
    for _ in range(2):
        await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
    b = (await rota(cliente, tenant_pronto, "nfe", refs[1])).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", None)


async def test_a_parada_e_consultada_pelo_worker_uma_vez_por_hora(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    refs = await _autorizada_e_epec_sem_registro(
        cliente, tenant_pronto, sefaz, sessao_db, "sem-resposta"
    )
    agora = datetime.now(UTC)
    await _gravar(update(DocumentoContingencia).values(emitido_em=agora - timedelta(hours=7)))
    sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="217")
    consultas = sefaz.quantas("consulta")
    assert (await _um_passo("worker", cliente, tenant_pronto, sefaz, refs))["adiadas"] == 1
    assert (await rodar_worker(sefaz))["adiadas"] == 0
    assert sefaz.quantas("consulta") == consultas + 1
    proxima = await sessao_db.scalar(
        select(DocumentoContingencia.proxima_tentativa).where(
            DocumentoContingencia.chave == refs[2]
        )
    )
    assert timedelta(minutes=59) < proxima - agora < timedelta(minutes=65)


@pytest.mark.parametrize("quem", TRANSMISSOES)
@pytest.mark.parametrize("cstat", ["573", "485"])
async def test_epec_que_o_autorizador_diz_ja_ter_sai_no_fim_do_prazo(
    cliente, tenant_pronto, sefaz, sessao_db, cstat, quem
) -> None:
    """O EPEC existe: esperar além do prazo bloqueia o emitente (MOC 7.0 §3.3.8). Antes das 6 horas finais, B espera."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfe", "1", "4", enviada=False
    )
    await _gravar(
        update(DocumentoContingencia).values(
            epec_protocolo=None, epec_registrado_em=None, epec_cstat=cstat, status="pendente"
        )
    )
    refs = (ref_a, ref_b, await _chave_de_b(ref_b))
    sefaz.consulta, sefaz.evento, sefaz.envio = cai, epec(), autoriza()
    antes = sefaz.quantas("envio"), sefaz.quantas("evento")
    await _faltando(timedelta(hours=7))
    await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
    assert (sefaz.quantas("envio"), sefaz.quantas("evento")) == antes
    await _faltando(NO_FIM)
    await _um_passo(quem, cliente, tenant_pronto, sefaz, refs)
    b = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"]) == ("autorizado", ref_a)
    assert "OUTRA_NOTA_SEM_RESPOSTA" in [aviso["codigo"] for aviso in b["avisos"]]
    assert sefaz.quantas("evento") == antes[1]


@pytest.mark.parametrize("quem", ["regularizar-b", "v1-transmitir"])
async def test_a_chave_que_volta_autorizada_a_primeira_nao_pede_o_epec(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    """A e B com a mesma chave: a linha da contingência volta a A já autorizada, e não há segunda nota a barrar."""
    ref_a, ref_b, chave_a = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfe", "4", "4", enviada=False
    )
    chave_b = await _chave_de_b(ref_b)
    assert chave_b == chave_a
    await _gravar(
        update(DocumentoContingencia).values(
            epec_protocolo=None, epec_registrado_em=None, **SEM_REGISTRO["sem-resposta"]
        )
    )
    consultas, eventos = sefaz.quantas("consulta"), sefaz.quantas("evento")
    feito = await _um_passo(quem, cliente, tenant_pronto, sefaz, (ref_a, ref_b, chave_b))
    assert feito.status_code != 504, feito.text
    a = (await rota(cliente, tenant_pronto, "nfe", ref_a)).json()
    assert a["estado"] == "autorizado"
    assert sefaz.quantas("consulta") == consultas + 1
    assert sefaz.quantas("evento") == eventos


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


@pytest.mark.parametrize(("modelo", "de", "para"), OUTRA_CHAVE_DE_A)
async def test_primeira_com_protocolo_de_17_digitos_tem_desfecho(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para
) -> None:
    """O `nProt` de 17 dígitos (`TProt`) prova A, e B, já entregue, sai e a aponta."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )

    def com_17(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        digest = _digest(sefaz.recebidas[chave])
        prot = protocolo_120(chave, digest, nprot="15226000000000001")
        return situacao(chave, cstat="120", protocolo=prot)

    sefaz.consulta = com_17
    await _faltando(NO_FIM)
    sefaz.envio = autoriza()
    await rota(cliente, tenant_pronto, modelo, ref_b, "/regularizar")
    a = (await rota(cliente, tenant_pronto, modelo, ref_a)).json()
    assert (a["estado"], a["prova"]["nProt"]) == ("autorizado", "15226000000000001")
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (b["estado"], b["outra_nota_da_venda"], b["avisos"]) == ("autorizado", ref_a, [])


async def test_primeira_autorizada_com_a_prova_incompleta_traz_o_aviso(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Sem o `dhRecbto`, o XML autoriza A e a prova do `/v2` fica incompleta: A segue incerta, e B avisa."""
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9", enviada=False
    )

    def sem_hora(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]))
        return situacao(chave, cstat="120", protocolo=re.sub("<dhRecbto>.*?</dhRecbto>", "", prot))

    sefaz.consulta = sem_hora
    await _faltando(NO_FIM)
    await _transmitir("regularizar-b", cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b)
    a = (await rota(cliente, tenant_pronto, "nfce", ref_a)).json()
    b = (await rota(cliente, tenant_pronto, "nfce", ref_b)).json()
    assert (a["estado"], b["estado"]) == ("situacao_incerta", "autorizado")
    assert b["outra_nota_da_venda"] == ref_a
    assert [aviso["codigo"] for aviso in b["avisos"]] == ["OUTRA_NOTA_SEM_RESPOSTA"]


@pytest.mark.parametrize(("modelo", "para"), [("nfce", "9"), ("nfe", "4"), ("nfe", "5")])
async def test_chave_de_outra_empresa_com_escopo_nao_alcanca_a_nota(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, para
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, "1", para, enviada=False
    )
    chave_b = await _chave_de_b(ref_b)
    outra = await tenant_com_escopo(cliente)
    assert outra["tenant"]["id"] != tenant_pronto["tenant"]["id"]
    await _faltando(NO_FIM)
    sefaz.envio = autoriza()
    antes = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    chamadas = len(sefaz.chamadas)
    for ref in (ref_a, ref_b):
        negada = await rota(cliente, outra, modelo, ref, "/regularizar")
        assert negada.status_code == 404, negada.text
    for passo in ("transmitir", "epec"):
        negada = await cliente.post(
            f"/v1/contingencia/{chave_b}/{passo}", headers=outra["cabecalho"]
        )
        assert negada.status_code == 404, negada.text
    assert len(sefaz.chamadas) == chamadas
    assert (await rota(cliente, tenant_pronto, modelo, ref_b)).json() == antes
    # Controle: a dona da nota, com o mesmo escopo, transmite.
    sefaz.consulta = cai
    saiu = await rota(cliente, tenant_pronto, modelo, ref_b, "/regularizar")
    assert saiu.json()["estado"] == "autorizado", saiu.text
