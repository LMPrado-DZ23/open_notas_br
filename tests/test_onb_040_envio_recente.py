"""ONB-040: a consulta que não lista o evento só o prova ausente se nenhum envio dele, por rota nenhuma, é recente.

O envio da `/v1` que cai não deixa pedido nem reserva: só o `ultimo_envio_em` da linha, gravado antes da rede
(`app.core.retorno_de_evento`). Aqui ele sai no meio da consulta (`em_voo`) ou logo antes dela (`antes`), é registrado pelo
autorizador e perde a resposta. Também: duas reconsultas do mesmo evento, a trava de quem o envia e os filtros da trilha.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.v2.documentos import decidir_cancelamentos
from app.core import auditoria, resiliencia
from app.core.idempotencia import travar
from app.core.retorno_de_evento import reservar, sem_os_de_outra_origem
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select, text, update

from tests import dce_comum
from tests import test_dce_regras_comuns as dce
from tests.contrato_v2_transportes_comum import (
    autorizado,
    contar,
    envelhecer,
    gravar,
    ler,
    linha,
    pedir,
    preparar,
)
from tests.test_cancelamento_pendente import PEDIDOS, _Documento, _envelhecer, _evento, rede
from tests.test_dce_v2 import tenant as tenant_dce
from tests.trava_controlada import controlar_trava

__all__ = ["rede", "tenant_dce"]

JUSTIFICATIVA = {"justificativa": "Erro na identificacao do tomador"}
CORRECAO = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]}
V1 = {"cte": "cte", "cteos": "cte-os", "mdfe": "mdfe"}
#: Evento, rota da `/v1` e a recusa que o autorizador dá a quem o pede de novo quando ele já existe.
CANCELAMENTO = ("cancelamento", "cancelar", JUSTIFICATIVA, "218")
CARTA = ("carta_correcao", "carta-correcao", CORRECAO, "631")
QUANDO = pytest.mark.parametrize("quando", ["em_voo", "antes"])
#: Os que respondem o cancelamento pela reconsulta do próprio evento; os outros, pela do documento.
COM_ROTA_DO_EVENTO = {"nfe", "nfce", "cte", "cteos", "cte-simplificado", "mdfe", "dce", "nf3e"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


@QUANDO
@pytest.mark.parametrize(
    ("modelo", "evento"),
    [
        ("cte", CARTA),
        ("cteos", CARTA),
        ("cte", CANCELAMENTO),
        ("cteos", CANCELAMENTO),
        ("mdfe", CANCELAMENTO),
    ],
    ids=["cte-carta", "cteos-carta", "cte", "cteos", "mdfe"],
)
async def test_envio_da_v1_que_caiu_nao_deixa_a_consulta_provar_a_ausencia(
    cliente, tenant_pronto, sefaz, quando, modelo, evento
) -> None:
    tipo, rota_v1, dados, recusa = evento
    doc = await autorizado(cliente, tenant_pronto, modelo)
    ref = doc["referencia"]
    reconsulta = f"/v2/{modelo}/documentos/{ref}/eventos/evento-0001/reconsultar"

    async def v1():
        return await cliente.post(
            f"/v1/transportes/{V1[modelo]}/{doc['chave']}/{rota_v1}",
            json=dados,
            headers=tenant_pronto["cabecalho"],
        )

    async def registra_e_cai() -> None:
        sefaz.depois = None
        sefaz.processa = True
        assert (await v1()).status_code == 504

    sefaz.cai_no_evento, sefaz.processa = True, False
    await pedir(cliente, tenant_pronto, modelo, ref, tipo, dados)
    await envelhecer()
    if quando == "em_voo":
        sefaz.depois = registra_e_cai  # a foto da consulta já foi tirada
    else:
        await registra_e_cai()
        registrados, sefaz.eventos = sefaz.eventos, []  # ainda não aparece na consulta
    incerto = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert incerto.json()["estado"] == "situacao_incerta", incerto.text
    gravada = await linha(NfeEvento)
    assert (gravada.sequencia, gravada.cstat, gravada.reservado_ate) == (1, None, None)

    # O autorizador já tem o evento: a recusa da repetição não o nega, nem abre outra sequência.
    if quando == "antes":
        sefaz.eventos = registrados
    sefaz.cai_no_evento, sefaz.processa, sefaz.cstat_evento = False, False, recusa
    await v1()
    assert await contar(NfeEvento) == 1
    provado = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert provado.json()["estado"] == "registrado", provado.text
    assert len(sefaz.eventos) == 1


@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_passada_a_janela_do_ultimo_envio_a_ausencia_volta_a_valer(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    """Quem guarda o instante é a linha, com a hora do banco, já confirmado quando a rede começa."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    vistos: list[datetime | None] = []

    async def ver() -> None:
        vistos.append((await linha(NfeEvento)).ultimo_envio_em)

    sefaz.cai_no_evento, sefaz.processa, sefaz.durante = True, False, ver
    await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", JUSTIFICATIVA)
    sefaz.durante = None
    assert vistos and vistos[0] is not None
    assert (await linha(NfeEvento)).ultimo_envio_em == vistos[0], "a queda não o apaga"
    reconsulta = f"/v2/{modelo}/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '1 hour'")
    for minutos, esperado in (("9", "situacao_incerta"), ("11", "nao_registrado")):
        await gravar(
            f"UPDATE nfe_eventos SET ultimo_envio_em = clock_timestamp() - interval '{minutos} minutes'"
        )
        lido = await ler(cliente, tenant_pronto, reconsulta, "post")
        assert lido.json()["estado"] == esperado, lido.text


@pytest.mark.parametrize(
    ("criada", "esperado"), [("1 minute", "situacao_incerta"), ("1 hour", "nao_registrado")]
)
async def test_linha_sem_o_instante_vale_pela_data_de_criacao(
    cliente, tenant_pronto, sefaz, criada, esperado
) -> None:
    """Gravada pela versão anterior durante a troca: o pedido antigo não basta para dar o evento por ausente."""
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.cai_no_evento, sefaz.processa = True, False
    await pedir(cliente, tenant_pronto, "cte", doc["referencia"], "cancelamento", JUSTIFICATIVA)
    await envelhecer()
    await gravar(
        "UPDATE nfe_eventos SET ultimo_envio_em = NULL, "
        f"created_at = clock_timestamp() - interval '{criada}'"
    )
    reconsulta = f"/v2/cte/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    lido = await ler(cliente, tenant_pronto, reconsulta, "post")
    assert lido.json()["estado"] == esperado, lido.text


# ------------------------------------------------------------------ todos os modelos do v2


async def _outro_envio() -> None:
    """O que toda rota faz antes da rede, e a queda que solta a reserva."""
    async with obter_sessionmaker()() as sessao:
        intencao = (await sessao.scalars(select(NfeEvento))).one()
        reservar(intencao)
        await sessao.commit()
        await sessao.refresh(intencao)
        intencao.reservado_ate = None
        await sessao.commit()


@QUANDO
@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_cancelamento_com_outro_envio_recente_continua_pendente(
    cliente, tenant_pronto, sessao_db, rede, modelo, quando
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai = False
    await _envelhecer(sessao_db)

    async def durante() -> None:
        rede.durante = None
        await _outro_envio()

    async def reconsultar() -> tuple[str, str]:
        if modelo in COM_ROTA_DO_EVENTO:
            rota = f"{documento.rota}/eventos/cancela-0001/reconsultar"
            resposta = await cliente.post(rota, headers=documento.cab)
            assert resposta.status_code == 200, resposta.text
        else:
            await documento.reconsultar()
        return (await _evento(sessao_db)).estado, await documento.estado()

    if quando == "em_voo":
        rede.durante = durante
    else:
        await _outro_envio()
    assert await reconsultar() == ("situacao_incerta", "cancelamento_pendente")
    assert rede.durante is None
    assert await contar(NfeEvento) == 1, "a intenção de quem pode estar a caminho fica"
    await _envelhecer(sessao_db)
    assert await reconsultar() == ("nao_registrado", "autorizado")


@pytest.mark.parametrize("modelo", ["bpe", "nfag", "nfcom", "nfgas"])
async def test_pedido_antigo_nao_fecha_com_outro_do_mesmo_cancelamento_recente(
    cliente, tenant_pronto, sessao_db, rede, modelo
) -> None:
    """O segundo pedido usa a mesma linha: enquanto ele pode estar a caminho, o primeiro também não tem desfecho."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    await _envelhecer(sessao_db)
    await documento.pedir(idempotencia="cancela-0002")
    # Só o pedido lembra do envio recente (linha gravada pela versão anterior).
    await gravar(
        "UPDATE nfe_eventos SET ultimo_envio_em = NULL, created_at = created_at - interval '1 hour'"
    )
    rede.cai = False
    assert await documento.reconsultar() == "cancelamento_pendente"
    async with obter_sessionmaker()() as sessao:
        assert set(await sessao.scalars(select(EventoV2.estado))) == {"situacao_incerta"}
    assert await contar(NfeEvento) == 1


async def test_nfcom_duplicidade_recente_sem_prova_tambem_segura_o_pedido(
    cliente, tenant_pronto, sessao_db, rede
) -> None:
    """O 631 da outra tentativa diz que o cancelamento existe; a consulta que ainda não o lista não prova o contrário."""
    documento = _Documento(cliente, tenant_pronto, "nfcom")
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    rede.cai = False
    await gravar("UPDATE eventos_v2 SET created_at = created_at - interval '1 hour'")
    await gravar("UPDATE nfe_eventos SET cstat = '631'")
    assert await documento.reconsultar() == "cancelamento_pendente"
    assert (await _evento(sessao_db)).estado == "situacao_incerta"


async def test_nfe_pedido_sem_linha_espera_o_outro_cancelamento_recente_da_nota(
    cliente, tenant_pronto, sessao_db, rede
) -> None:
    """O processo caiu antes de gravar a intenção deste pedido, e outro cancelamento, com outro texto, acabou de sair."""
    nota = _Documento(cliente, tenant_pronto, "nfe")
    await nota.emitir()
    rede.cai = True
    await nota.pedir()
    rede.cai = False
    await gravar(
        "UPDATE eventos_v2 SET nfe_evento_id = NULL, created_at = created_at - interval '1 hour'"
    )
    outro = "Outro texto de cancelamento da nota"
    await gravar(
        "UPDATE nfe_eventos SET xml_evento = "
        f"regexp_replace(xml_evento, '<xJust>[^<]*</xJust>', '<xJust>{outro}</xJust>')"
    )
    linha = await sessao_db.scalar(select(NfeEvento.xml_evento))
    assert outro in (linha or "")
    rota = f"{nota.rota}/eventos/cancela-0001/reconsultar"
    lido = await cliente.post(rota, headers=nota.cab)
    assert lido.json()["estado"] == "situacao_incerta", lido.text
    await _envelhecer(sessao_db)
    lido = await cliente.post(rota, headers=nota.cab)
    assert lido.json()["estado"] == "nao_registrado", lido.text


async def test_decidir_cancelamentos_sem_o_inicio_da_consulta_conta_a_duracao_dela(
    cliente, tenant_pronto, sessao_db, rede
) -> None:
    """Quem não diz quando a pergunta saiu espera mais três minutos: o envio de doze minutos atrás ainda não decide."""
    documento = _Documento(cliente, tenant_pronto, "nfcom")
    await documento.emitir()
    rede.cai = True
    await documento.pedir()
    for minutos, esperado in ((12, "situacao_incerta"), (14, "nao_registrado")):
        antes = datetime.now(UTC) - timedelta(minutes=minutos)
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(EventoV2).values(created_at=antes))
            await sessao.execute(update(NfeEvento).values(ultimo_envio_em=antes))
            await sessao.commit()
            await decidir_cancelamentos(
                sessao,
                (await sessao.scalars(select(Tenant))).one(),
                (await sessao.scalars(select(DocumentoV2))).one(),
                (await sessao.scalars(select(FiscalDocument))).one(),
                ausente=True,
            )
            await sessao.commit()
        assert (await _evento(sessao_db)).estado == esperado


# ------------------------------------------------------------------ DC-e


@QUANDO
async def test_dce_envio_da_v1_que_caiu_nao_deixa_a_consulta_provar_a_ausencia(
    cliente, tenant_dce, transporte_falso, quando
) -> None:
    referencia, chave = await dce.autorizada_v2(cliente, tenant_dce, transporte_falso)
    dce.cair(transporte_falso)
    assert (await dce.evento_v2(cliente, tenant_dce, referencia)).status_code == 504
    await dce.envelhecer_evento()
    rota = f"/v2/dce/documentos/{referencia}/eventos/cancel-0001/reconsultar"

    async def v1() -> None:
        dce.cair(transporte_falso)
        caiu = await dce.post(cliente, tenant_dce, f"/v1/dce/{chave}/cancelar", dce.JUSTIFICATIVA)
        assert caiu.status_code == 504, caiu.text

    async def consulta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if quando == "em_voo":
            await v1()
        return dce_comum.ret_cons_sit(chave)

    if quando == "antes":
        await v1()
    transporte_falso["impl"] = consulta
    incerto = await dce.post(cliente, tenant_dce, rota)
    assert incerto.json()["estado"] == "situacao_incerta", incerto.text
    dce.responder(
        transporte_falso, lambda _: dce_comum.ret_evento(chave, cstat="501", protocolo=None)
    )
    recusado = await dce.evento_v2(cliente, tenant_dce, referencia)
    assert recusado.json()["estado"] == "situacao_incerta", recusado.text
    assert (await dce.unico(NfeEvento)).cstat is None


async def test_dce_573_seguido_de_circuito_aberto_continua_em_duvida(
    cliente, tenant_dce, transporte_falso, monkeypatch
) -> None:
    """O circuito aberto diz que a repetição não saiu; não diz nada sobre o cancelamento que o 573 disse existir."""
    chave = await dce.autorizada(cliente, tenant_dce, transporte_falso)
    rota = f"/v1/dce/{chave}/cancelar"

    async def cancelar(cstat: str):
        dce.responder(
            transporte_falso, lambda _: dce_comum.ret_evento(chave, cstat=cstat, protocolo=None)
        )
        return await dce.post(cliente, tenant_dce, rota, dce.JUSTIFICATIVA)

    await cancelar("573")
    com_573 = (await dce.unico(NfeEvento)).xml_evento
    with monkeypatch.context() as remendo:
        dce._circuito_aberto(remendo)
        aberto = await dce.post(cliente, tenant_dce, rota, dce.JUSTIFICATIVA)
    assert aberto.status_code >= 500, aberto.text
    depois = await dce.unico(NfeEvento)
    assert (depois.xml_evento, depois.reservado_ate) == (com_573, None), "a linha do 573 fica"
    recusado = await cancelar("501")
    assert recusado.status_code == 504 and recusado.json()["desfecho_pendente"] is True, (
        recusado.text
    )
    assert (await dce.unico(NfeEvento)).cstat is None, "a recusa da repetição não encerra a dúvida"


# ------------------------------------------------------------------ duas reconsultas ao mesmo tempo


@pytest.mark.parametrize("outro", [False, True], ids=["mesmo-pedido", "outro-pedido"])
@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado", "mdfe"])
async def test_duas_reconsultas_do_evento_ausente_ao_mesmo_tempo(
    cliente, tenant_pronto, sefaz, modelo, outro
) -> None:
    """A primeira a responder apaga a intenção; a segunda acha o pedido decidido."""
    doc = await autorizado(cliente, tenant_pronto, modelo)
    argumentos = (
        cliente,
        tenant_pronto,
        modelo,
        doc["referencia"],
        "cancelamento",
        JUSTIFICATIVA,
    )
    sefaz.cai_no_evento, sefaz.processa = True, False
    await pedir(*argumentos)
    if outro:
        await pedir(*argumentos, idem="evento-0002")
    await envelhecer()
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}/eventos/{{}}/reconsultar"
    dentro: list[Any] = []

    async def durante() -> None:
        sefaz.depois = None
        dentro.append(
            await ler(cliente, tenant_pronto, rota.format(f"evento-000{2 if outro else 1}"), "post")
        )

    sefaz.depois = durante
    fora = await ler(cliente, tenant_pronto, rota.format("evento-0001"), "post")
    for resposta in (*dentro, fora):
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["estado"] == "nao_registrado"
    assert (dentro[0].json()["ja_existia"], fora.json()["ja_existia"]) == (False, True)
    assert await contar(NfeEvento) == 0


async def test_dce_duas_reconsultas_do_evento_ausente_ao_mesmo_tempo(
    cliente, tenant_dce, transporte_falso
) -> None:
    referencia, chave = await dce.autorizada_v2(cliente, tenant_dce, transporte_falso)
    dce.cair(transporte_falso)
    await dce.evento_v2(cliente, tenant_dce, referencia)
    await dce.envelhecer_evento()
    rota = f"/v2/dce/documentos/{referencia}/eventos/cancel-0001/reconsultar"
    dentro: list[Any] = []

    async def consulta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if not dentro:
            dentro.append(None)
            dentro[0] = await dce.post(cliente, tenant_dce, rota)
        return dce_comum.ret_cons_sit(chave)

    transporte_falso["impl"] = consulta
    fora = await dce.post(cliente, tenant_dce, rota)
    for resposta in (dentro[0], fora):
        assert (resposta.status_code, resposta.json()["estado"]) == (200, "nao_registrado")
    assert await dce.todos(NfeEvento) == []


# ------------------------------------------------------------------ a trava de quem envia


async def _espera(
    monkeypatch, tenant_id: uuid.UUID, nome: str, reconsultar: Callable[[], Awaitable[Any]]
) -> Any:
    """A reconsulta para na trava enquanto outra transação a tem, e só decide depois."""
    trava = controlar_trava(monkeypatch)
    async with obter_sessionmaker()() as outra:
        await travar(outra, tenant_id, nome)
        tarefa = asyncio.ensure_future(reconsultar())
        await trava.ate_ficar_ocupada(tarefa)
        intencao = (await outra.scalars(select(NfeEvento))).one()
        reservar(intencao)
        await outra.commit()
    return await tarefa


@pytest.mark.parametrize("modelo", ["cte", "cteos", "mdfe"])
async def test_transporte_a_reconsulta_espera_a_trava_de_quem_envia_o_evento(
    cliente, tenant_pronto, sefaz, monkeypatch, modelo
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    sefaz.cai_no_evento, sefaz.processa = True, False
    await pedir(cliente, tenant_pronto, modelo, doc["referencia"], "cancelamento", JUSTIFICATIVA)
    await envelhecer()
    rota = f"/v2/{modelo}/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    documento = await linha(FiscalDocument)
    lido = await _espera(
        monkeypatch,
        documento.tenant_id,
        f"evento:{documento.tipo_documento}:{doc['chave']}:110111",
        lambda: ler(cliente, tenant_pronto, rota, "post"),
    )
    assert lido.json()["estado"] == "situacao_incerta", lido.text
    assert await contar(NfeEvento) == 1


async def test_nfe_a_reconsulta_espera_a_trava_de_quem_envia_o_evento(
    cliente, tenant_pronto, sessao_db, rede, monkeypatch
) -> None:
    nota = _Documento(cliente, tenant_pronto, "nfe")
    await nota.emitir()
    rede.cai = True
    await nota.pedir()
    rede.cai = False
    await _envelhecer(sessao_db)
    documento = await linha(FiscalDocument)
    rota = f"{nota.rota}/eventos/cancela-0001/reconsultar"
    lido = await _espera(
        monkeypatch,
        documento.tenant_id,
        f"evento:{documento.chave}:cancelamento",
        lambda: cliente.post(rota, headers=nota.cab),
    )
    assert lido.json()["estado"] == "situacao_incerta", lido.text
    assert await contar(NfeEvento) == 1


async def test_nf3e_linha_que_outro_esta_gravando_nao_e_dada_por_ausente(
    cliente, tenant_pronto, sessao_db, rede
) -> None:
    """Sem esperar por ela: quem grava o desfecho tem a linha e vai pedir o documento, que a reconsulta já tem."""
    nota = _Documento(cliente, tenant_pronto, "nf3e")
    await nota.emitir()
    rede.cai = True
    await nota.pedir()
    rede.cai = False
    await _envelhecer(sessao_db)
    rota = f"{nota.rota}/eventos/cancela-0001/reconsultar"
    async with obter_sessionmaker()() as outra:
        await outra.scalars(select(NfeEvento).with_for_update())
        lido = await cliente.post(rota, headers=nota.cab)
    assert lido.json()["estado"] == "situacao_incerta", lido.text
    assert (await cliente.post(rota, headers=nota.cab)).json()["estado"] == "nao_registrado"


# ------------------------------------------------------------------ a trilha do 631 de outra origem


@pytest.mark.parametrize("diferenca", [None, "empresa", "tipo", "chave"])
async def test_so_a_recusa_do_mesmo_evento_da_mesma_empresa_diz_que_a_sequencia_e_alheia(
    tenant_pronto, sessao_db, diferenca
) -> None:
    tenant = (await sessao_db.scalars(select(Tenant))).one()
    outra = Tenant(slug="outra", nome="Outra", api_key_prefix="outra", api_key_hash="h-outra")
    sessao_db.add(outra)
    await sessao_db.flush()
    chave = "5" * 44
    await auditoria.registrar(
        sessao_db,
        tenant_id=outra.id if diferenca == "empresa" else tenant.id,
        acao="cte.evento",
        ator="teste",
        recurso_tipo="nfe_evento",
        recurso_id="6" * 44 if diferenca == "chave" else chave,
        resultado="631",
        detalhe={
            "tipo_evento": "110111" if diferenca == "tipo" else "110110",
            "sequencia": 1,
            "aceito": False,
        },
    )
    await sessao_db.flush()
    nossa = NfeEvento(
        tenant_id=tenant.id, tipo_evento="110110", sequencia=1, cstat="631", xml_evento="<e/>"
    )
    esperado = [] if diferenca is None else [nossa]
    assert await sem_os_de_outra_origem(sessao_db, [nossa], chave=chave) == esperado


async def test_a_trilha_de_uma_chave_e_lida_pelo_indice_do_recurso(
    tenant_pronto, sessao_db
) -> None:
    """Sem o índice, a leitura (sob a trava do evento) percorreria a trilha inteira da empresa."""
    tenant = (await sessao_db.scalars(select(Tenant))).one()
    for n in range(60):
        await auditoria.registrar(
            sessao_db,
            tenant_id=tenant.id,
            acao="cte.evento",
            ator="teste",
            recurso_tipo="nfe_evento",
            recurso_id=str(n).rjust(44, "0"),
            resultado="135",
        )
    await sessao_db.flush()
    await sessao_db.execute(text("ANALYZE auditoria_eventos"))
    # Tabela de teste cabe em poucas páginas, e a leitura inteira sairia mais barata que qualquer índice.
    await sessao_db.execute(text("SET LOCAL enable_seqscan = off"))
    plano = "\n".join(
        await sessao_db.scalars(
            text(
                "EXPLAIN SELECT (detalhe ->> 'sequencia')::int FROM auditoria_eventos WHERE tenant_id = :tenant "
                "AND recurso_id = :chave AND resultado = '631'"
            ),
            {"tenant": tenant.id, "chave": "1".rjust(44, "0")},
        )
    )
    assert "ix_auditoria_eventos_tenant_recurso" in plano, plano
