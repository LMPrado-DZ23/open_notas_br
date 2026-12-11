"""ONB-022/023: número reaproveitado depois de rejeição e número explícito em regularização/migração.

Fonte da regra: MOC 7.0 §5.1.6 (rejeição descarta a NF-e sem armazená-la, "podendo ser corrigida e novamente
transmitida"; denegação armazena) e Anexo I (205 denegada, 206 inutilizada). Tudo em `simulacao`: nenhuma
autoridade real. Os testes de concorrência disparam as requisições ao mesmo tempo contra o mesmo banco.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoNFe
from sqlalchemy import select, update

from tests.contrato_v2_comum import cabecalho, pedido


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _emitir(cliente, tenant, corpo):
    return await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def _contador(sessao_db, serie: int) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(
        select(NumeracaoNFe.proximo_numero).where(
            NumeracaoNFe.serie == serie, NumeracaoNFe.modelo == 55
        )
    )


async def _rejeitado(cliente, tenant, serie: int) -> dict:
    corpo = pedido(cenario_simulacao="rejeitar", serie=serie)
    resposta = await _emitir(cliente, tenant, corpo)
    assert resposta.status_code == 201 and resposta.json()["estado"] == "rejeitado"
    return corpo | {"numero": resposta.json()["numero"]}


# ------------------------------------------------------------------ reaproveitamento (ONB-022)


async def test_tentativa_nova_de_rejeitado_reaproveita_o_numero(cliente, tenant_pronto, sessao_db):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=11)
    assert anterior["numero"] == 1

    nova = await _emitir(
        cliente, tenant_pronto, pedido(serie=11, substitui_referencia=anterior["referencia"])
    )

    assert nova.status_code == 201, nova.text
    assert nova.json()["estado"] == "autorizado" and nova.json()["numero"] == 1
    # A chave nova traz o número reaproveitado (posições 26-34) e o contador não pulou.
    assert nova.json()["chave"][25:34] == "000000001"
    assert await _contador(sessao_db, 11) == 2
    seguinte = await _emitir(cliente, tenant_pronto, pedido(serie=11))
    assert seguinte.json()["numero"] == 2


async def test_numero_ja_reaproveitado_nao_e_usado_de_novo(cliente, tenant_pronto, sessao_db):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=12)
    primeira = await _emitir(
        cliente,
        tenant_pronto,
        pedido(serie=12, cenario_simulacao="rejeitar", substitui_referencia=anterior["referencia"]),
    )
    assert primeira.json()["numero"] == 1
    # Segunda substituta da mesma anterior: o número já foi tomado, vem um novo.
    segunda = await _emitir(
        cliente, tenant_pronto, pedido(serie=12, substitui_referencia=anterior["referencia"])
    )
    assert segunda.json()["numero"] == 2


@pytest.mark.parametrize("cstat", ["205", "206"])
async def test_rejeicao_que_prende_o_numero_nao_reaproveita(
    cliente, tenant_pronto, sessao_db, cstat
):
    """205 (denegada na base) e 206 (inutilizada): o número não está livre no autorizador."""
    anterior = await _rejeitado(cliente, tenant_pronto, serie=13)
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == anterior["referencia"])
        .values(rejeicao={"cStat": cstat, "xMotivo": "Rejeicao"})
    )
    await sessao_db.commit()

    nova = await _emitir(
        cliente, tenant_pronto, pedido(serie=13, substitui_referencia=anterior["referencia"])
    )

    assert nova.json()["numero"] == 2


async def test_substituta_em_outra_serie_usa_a_numeracao_dela(cliente, tenant_pronto):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=14)
    nova = await _emitir(
        cliente, tenant_pronto, pedido(serie=15, substitui_referencia=anterior["referencia"])
    )
    assert nova.json()["serie"] == 15 and nova.json()["numero"] == 1


async def test_anterior_sem_documento_nao_tem_numero_a_reaproveitar(cliente, tenant_pronto):
    """Circuito aberto: nada saiu, nenhum número foi reservado; a substituta usa a reserva normal."""
    circuito = registro_padrao.obter("simulador:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    anterior = pedido(serie=16)
    assert (await _emitir(cliente, tenant_pronto, anterior)).status_code == 504
    circuito.resetar()

    nova = await _emitir(
        cliente, tenant_pronto, pedido(serie=16, substitui_referencia=anterior["referencia"])
    )

    assert nova.json()["numero"] == 1


async def test_numero_tomado_por_outro_documento_nao_e_reaproveitado(
    cliente, tenant_pronto, sessao_db
):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=17)
    # Outro documento (por exemplo, emitido pelo v1) já ocupa o mesmo número na série.
    sessao_db.add(
        FiscalDocument(
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            tipo_documento="nfe",
            ambiente="homologacao",
            chave="52261211222333000181550170000000011000000019",
            numero="1",
            serie="17",
        )
    )
    await sessao_db.commit()

    nova = await _emitir(
        cliente, tenant_pronto, pedido(serie=17, substitui_referencia=anterior["referencia"])
    )

    assert nova.status_code == 201, nova.text
    assert nova.json()["numero"] == 2


async def test_duas_substitutas_simultaneas_da_mesma_rejeitada(cliente, tenant_pronto, sessao_db):
    """Concorrência (2): um número reaproveitado, o outro novo; nada duplicado, nada perdido."""
    anterior = await _rejeitado(cliente, tenant_pronto, serie=18)
    pedidos = [pedido(serie=18, substitui_referencia=anterior["referencia"]) for _ in range(2)]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in pedidos))

    assert [r.status_code for r in respostas] == [201, 201], [r.text for r in respostas]
    assert sorted(r.json()["numero"] for r in respostas) == [1, 2]
    assert await _contador(sessao_db, 18) == 3


async def test_cinco_emissoes_simultaneas_na_mesma_serie(cliente, tenant_pronto, sessao_db):
    """Concorrência (5): reserva normal, números 1 a 5 sem repetição nem buraco."""
    respostas = await asyncio.gather(
        *(_emitir(cliente, tenant_pronto, pedido(serie=19)) for _ in range(5))
    )

    assert all(r.status_code == 201 for r in respostas), [
        (r.status_code, r.json().get("codigo"), r.json().get("detail")) for r in respostas
    ]
    assert sorted(r.json()["numero"] for r in respostas) == [1, 2, 3, 4, 5]
    assert await _contador(sessao_db, 19) == 6


# ------------------------------------------------------------------ número explícito (ONB-023)


async def test_migracao_com_numero_explicito_adianta_o_contador(cliente, tenant_pronto, sessao_db):
    corpo = pedido(serie=21, numero=500, finalidade_numero="migracao")

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["numero"] == 500
    assert await _contador(sessao_db, 21) == 501
    assert (await _emitir(cliente, tenant_pronto, pedido(serie=21))).json()["numero"] == 501
    # Mesmo corpo de novo: idempotente, sem conferir colisão com o próprio número.
    repetida = await _emitir(cliente, tenant_pronto, corpo)
    assert repetida.status_code == 200 and repetida.json()["numero"] == 500


async def test_regularizacao_com_numero_abaixo_do_contador_nao_o_recua(
    cliente, tenant_pronto, sessao_db
):
    for _ in range(3):
        await _emitir(cliente, tenant_pronto, pedido(serie=22, cenario_simulacao="rejeitar"))
    # Número com documento gravado (mesmo rejeitado) não é tomado por número explícito: o caminho para
    # reaproveitá-lo é `substitui_referencia`, que liga as duas tentativas.
    usado = await _emitir(
        cliente, tenant_pronto, pedido(serie=22, numero=2, finalidade_numero="regularizacao")
    )
    assert usado.status_code == 409 and usado.json()["codigo"] == "NUMERO_EM_USO"
    assert await _contador(sessao_db, 22) == 4
    livre = await _emitir(
        cliente, tenant_pronto, pedido(serie=22, numero=10, finalidade_numero="regularizacao")
    )
    assert livre.json()["numero"] == 10
    assert await _contador(sessao_db, 22) == 11


async def test_numero_explicito_em_faixa_inutilizada_e_recusado(cliente, tenant_pronto, sessao_db):
    sessao_db.add(
        NfeInutilizacao(
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            cuf="52",
            ano="26",
            cnpj="11222333000181",
            modelo="55",
            serie="23",
            numero_inicial="40",
            numero_final="49",
            justificativa="Faixa inutilizada para o teste de numeracao",
            cstat="102",
        )
    )
    await sessao_db.commit()

    corpo = pedido(serie=23, numero=45, finalidade_numero="migracao")
    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 409 and resposta.json()["codigo"] == "NUMERO_EM_USO"
    # Nada foi gravado: a mesma referência pode ser corrigida, e o contador não andou.
    sessao_db.expire_all()
    assert (
        await sessao_db.scalar(
            select(DocumentoV2.id).where(DocumentoV2.referencia == corpo["referencia"])
        )
        is None
    )
    assert await _contador(sessao_db, 23) is None


@pytest.mark.parametrize(
    "extra",
    [{"numero": 7}, {"finalidade_numero": "migracao"}],
    ids=["numero_sem_finalidade", "finalidade_sem_numero"],
)
async def test_numero_e_finalidade_vao_juntos(cliente, tenant_pronto, extra):
    resposta = await _emitir(cliente, tenant_pronto, pedido(serie=24, **extra))
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_dois_pedidos_simultaneos_com_o_mesmo_numero(cliente, tenant_pronto, sessao_db):
    """Concorrência (2): o mesmo número explícito em duas referências — uma emite, a outra é 409."""
    pedidos = [pedido(serie=25, numero=77, finalidade_numero="migracao") for _ in range(2)]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in pedidos))

    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    assert await _contador(sessao_db, 25) == 78


async def test_cinco_numeros_explicitos_simultaneos(cliente, tenant_pronto, sessao_db):
    """Concorrência (5): migração de cinco números distintos ao mesmo tempo; o contador fica no maior + 1."""
    explicitos = [
        pedido(serie=26, numero=n, finalidade_numero="migracao") for n in (104, 100, 103, 101, 102)
    ]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in explicitos))

    assert all(r.status_code == 201 for r in respostas), [r.text for r in respostas]
    assert sorted(r.json()["numero"] for r in respostas) == [100, 101, 102, 103, 104]
    assert await _contador(sessao_db, 26) == 105


async def test_reserva_normal_e_numero_explicito_simultaneos_nunca_repetem(
    cliente, tenant_pronto, sessao_db
):
    """Concorrência (2+3): reserva normal e número explícito disputando a mesma série nunca repetem número.

    O número explícito à frente do contador o adianta; quem reservar depois pula para além dele. Se uma
    reserva chegar antes ao mesmo número, o explícito é recusado (`NUMERO_EM_USO`), nunca duplicado.
    """
    explicitos = [pedido(serie=27, numero=n, finalidade_numero="migracao") for n in (2, 3)]
    normais = [pedido(serie=27) for _ in range(3)]

    respostas = await asyncio.gather(
        *(_emitir(cliente, tenant_pronto, p) for p in [*explicitos, *normais])
    )

    emitidas = [r.json()["numero"] for r in respostas if r.status_code == 201]
    recusadas = [r.json()["codigo"] for r in respostas if r.status_code != 201]
    assert len(emitidas) == len(set(emitidas)), emitidas
    assert set(recusadas) <= {"NUMERO_EM_USO"}
    # As três reservas normais sempre emitem, e o contador fica logo depois do maior número usado.
    assert len(emitidas) >= 3
    assert await _contador(sessao_db, 27) == max(emitidas) + 1


async def test_numero_explicito_prevalece_sobre_o_reaproveitamento(cliente, tenant_pronto):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=28)
    nova = await _emitir(
        cliente,
        tenant_pronto,
        pedido(
            serie=28,
            numero=900,
            finalidade_numero="regularizacao",
            substitui_referencia=anterior["referencia"],
        ),
    )
    assert nova.status_code == 201, nova.text
    assert nova.json()["numero"] == 900


# ------------------------------------------------------------------ achados da revisão do PR #182


async def test_cadeia_de_rejeitadas_reaproveita_o_mesmo_numero(cliente, tenant_pronto, sessao_db):
    """Codex P2: A rejeitada (nº 1) → B reaproveita e é rejeitada → C, apontando para B, também usa o 1."""
    a = await _rejeitado(cliente, tenant_pronto, serie=41)
    b = pedido(serie=41, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    resposta_b = await _emitir(cliente, tenant_pronto, b)
    assert resposta_b.json()["estado"] == "rejeitado" and resposta_b.json()["numero"] == 1

    c = await _emitir(
        cliente, tenant_pronto, pedido(serie=41, substitui_referencia=b["referencia"])
    )

    assert c.status_code == 201, c.text
    assert c.json()["numero"] == 1 and c.json()["estado"] == "autorizado"
    assert await _contador(sessao_db, 41) == 2


async def test_cadeia_nao_libera_numero_usado_fora_dela(cliente, tenant_pronto, sessao_db):
    """Outro lado: um documento fora da cadeia com o mesmo número continua bloqueando o reaproveitamento."""
    a = await _rejeitado(cliente, tenant_pronto, serie=42)
    b = pedido(serie=42, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    await _emitir(cliente, tenant_pronto, b)
    sessao_db.add(
        FiscalDocument(
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            tipo_documento="nfe",
            ambiente="homologacao",
            chave="52261211222333000181550420000000011999999990",
            numero="1",
            serie="42",
            protocolo="152260000000001",
        )
    )
    await sessao_db.commit()

    c = await _emitir(
        cliente, tenant_pronto, pedido(serie=42, substitui_referencia=b["referencia"])
    )

    assert c.status_code == 201, c.text
    assert c.json()["numero"] == 2


async def test_duas_substitutas_simultaneas_na_mesma_cadeia(cliente, tenant_pronto, sessao_db):
    """Concorrência: A → B (ambas rejeitadas); duas substitutas de B ao mesmo tempo, só uma leva o número."""
    a = await _rejeitado(cliente, tenant_pronto, serie=43)
    b = pedido(serie=43, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    await _emitir(cliente, tenant_pronto, b)
    pedidos = [pedido(serie=43, substitui_referencia=b["referencia"]) for _ in range(2)]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in pedidos))

    assert [r.status_code for r in respostas] == [201, 201], [r.text for r in respostas]
    assert sorted(r.json()["numero"] for r in respostas) == [1, 2]
    assert await _contador(sessao_db, 43) == 3


async def test_hash_de_referencia_gravada_antes_dos_campos_de_numero(
    cliente, tenant_pronto, sessao_db
):
    """Codex P2: referência gravada com o hash antigo (sem `numero`/`finalidade_numero`) repete sem conflito."""
    from app.contrato_v2.pedido import PedidoV2In, hash_canonico

    corpo = pedido(serie=44)
    primeira = await _emitir(cliente, tenant_pronto, corpo)
    assert primeira.status_code == 201
    hash_antigo = hash_canonico(PedidoV2In.model_validate(corpo).model_dump(mode="json"))
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(hash_pedido=hash_antigo)
    )
    await sessao_db.commit()

    repetida = await _emitir(cliente, tenant_pronto, corpo)

    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["ja_existia"] is True


async def test_numero_explicito_diferente_continua_sendo_conflito(cliente, tenant_pronto):
    corpo = pedido(serie=45, numero=300, finalidade_numero="migracao")
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 201

    outro = await _emitir(cliente, tenant_pronto, {**corpo, "numero": 301})
    sem_numero = {k: v for k, v in corpo.items() if k not in ("numero", "finalidade_numero")}
    sem = await _emitir(cliente, tenant_pronto, sem_numero)

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert sem.status_code == 409 and sem.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
