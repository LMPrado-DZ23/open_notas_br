"""ONB-022/023: número reaproveitado depois de rejeição e número explícito em regularização/migração.

Fonte da regra: MOC 7.0 §5.1.6 (rejeição descarta a NF-e sem armazená-la, "podendo ser corrigida e novamente
transmitida"; denegação armazena) e Anexo I (205 denegada, 206 inutilizada). Tudo em `simulacao`: nenhuma
autoridade real. Os testes de concorrência disparam as requisições ao mesmo tempo contra o mesmo banco.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import select, update

from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce, sem_campos_comuns
from tests.venda_comum import referencias_gravadas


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
        select(NumeracaoIdentidade.proximo_numero).where(
            NumeracaoIdentidade.serie == serie, NumeracaoIdentidade.modelo == 55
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


async def test_numero_reaproveitado_sem_ceder_a_chave_nao_e_usado_de_novo(
    cliente, tenant_pronto, sessao_db
):
    """A rejeitada é do mês anterior: a substituta usa o número dela, mas a chave é outra (o mês está na chave), e a
    anterior fica com a sua. Uma segunda substituta da mesma anterior acha o número já tomado e recebe outro."""
    from notasbr.chave import ChaveAcesso, montar_chave

    anterior = await _rejeitado(cliente, tenant_pronto, serie=16)
    documento = await sessao_db.scalar(
        select(FiscalDocument)
        .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
        .where(DocumentoV2.referencia == anterior["referencia"])
    )
    assert documento is not None
    partes = ChaveAcesso.parse(documento.chave or "")
    ano, mes = int(partes.aamm[:2]), int(partes.aamm[2:])
    mes_anterior = f"{ano - (mes == 1):02d}{12 if mes == 1 else mes - 1:02d}"
    documento.chave = montar_chave(
        c_uf=partes.c_uf,
        aamm=mes_anterior,
        cnpj=partes.cnpj,
        modelo=partes.modelo,
        serie=partes.serie_int,
        numero=partes.numero_int,
        tp_emis=partes.tp_emis,
        c_nf=partes.c_nf,
    )
    chave_da_anterior = documento.chave
    await sessao_db.commit()

    primeira = await _emitir(
        cliente,
        tenant_pronto,
        pedido(serie=16, cenario_simulacao="rejeitar", substitui_referencia=anterior["referencia"]),
    )
    assert primeira.json()["numero"] == 1
    assert primeira.json()["chave"] != chave_da_anterior
    segunda = await _emitir(
        cliente, tenant_pronto, pedido(serie=16, substitui_referencia=anterior["referencia"])
    )
    assert segunda.json()["numero"] == 2, segunda.text


@pytest.mark.parametrize("cstat", ["205", "206", "218"])
async def test_rejeicao_que_prende_o_numero_nao_reaproveita(
    cliente, tenant_pronto, sessao_db, cstat
):
    """205 (denegada), 206 (inutilizada) e 218 (cancelada na base): o número não está livre no autorizador."""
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
    """Concorrência (2): uma venda, uma nota. A primeira a passar pela trava da venda reaproveita o número e sai; a
    outra encontra essa tentativa na cadeia e recebe 409 com a referência dela. Nada duplicado, nada perdido."""
    anterior = await _rejeitado(cliente, tenant_pronto, serie=18)
    pedidos = [pedido(serie=18, substitui_referencia=anterior["referencia"]) for _ in range(2)]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in pedidos))

    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    emitida = next(r for r in respostas if r.status_code == 201).json()
    barrada = next(r for r in respostas if r.status_code == 409).json()
    assert emitida["numero"] == 1 and emitida["estado"] == "autorizado"
    assert barrada["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert emitida["referencia"] in barrada["detail"]
    assert await _contador(sessao_db, 18) == 2


async def test_irma_autorizada_barra_outra_substituta_da_mesma_rejeitada(cliente, tenant_pronto):
    anterior = await _rejeitado(cliente, tenant_pronto, serie=19)
    primeira = await _emitir(
        cliente, tenant_pronto, pedido(serie=19, substitui_referencia=anterior["referencia"])
    )
    assert primeira.json()["estado"] == "autorizado"
    segunda = await _emitir(
        cliente, tenant_pronto, pedido(serie=19, substitui_referencia=anterior["referencia"])
    )
    assert segunda.status_code == 409 and primeira.json()["referencia"] in segunda.json()["detail"]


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
    """Concorrência: A → B (ambas rejeitadas); duas substitutas de B ao mesmo tempo. Uma venda, uma nota: uma leva o
    número, a outra recebe 409 com a referência dela."""
    a = await _rejeitado(cliente, tenant_pronto, serie=43)
    b = pedido(serie=43, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    await _emitir(cliente, tenant_pronto, b)
    pedidos = [pedido(serie=43, substitui_referencia=b["referencia"]) for _ in range(2)]

    respostas = await asyncio.gather(*(_emitir(cliente, tenant_pronto, p) for p in pedidos))

    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    emitida = next(r for r in respostas if r.status_code == 201).json()
    assert emitida["numero"] == 1
    assert (
        emitida["referencia"] in next(r for r in respostas if r.status_code == 409).json()["detail"]
    )
    assert await _contador(sessao_db, 43) == 2


async def test_hash_de_referencia_gravada_antes_dos_campos_de_numero(
    cliente, tenant_pronto, sessao_db
):
    """Codex P2: referência gravada com o hash antigo (sem `numero`/`finalidade_numero`) repete sem conflito."""
    from app.contrato_v2.pedido import PedidoV2In, hash_canonico

    corpo = pedido(serie=44)
    primeira = await _emitir(cliente, tenant_pronto, corpo)
    assert primeira.status_code == 201
    antigo = sem_campos_comuns(PedidoV2In.model_validate(corpo).model_dump(mode="json"))
    for posterior in (
        "tpEmis",
        "dhCont",
        "xJust",
        "gPgtoVinc",
    ):  # a contingência pelo /v2 e a vinculação de pagamento são mais novas que o número
        del antigo[posterior]
    # Os campos de 2027 também são mais novos.
    del antigo["emitente"]["tpRegimeIBSCBS"], antigo["total"]["vProdLiqTot_cents"]
    for item in antigo["itens"]:
        del item["vUnComLiq_dec"], item["cAtivSN"], item["ICMSPrevistoPagtoAntecip"]
    hash_antigo = hash_canonico(antigo)
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(hash_pedido=hash_antigo)
    )
    await sessao_db.commit()

    repetida = await _emitir(cliente, tenant_pronto, corpo)

    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["ja_existia"] is True


def test_campo_de_2027_informado_entra_no_hash():
    from app.contrato_v2.numeracao import PedidoV2NumeradoIn, representacao_canonica
    from app.contrato_v2.pedido import hash_canonico

    corpo = pedido()

    def resumo(emitente=None, item=None) -> str:
        novo = {
            **corpo,
            "emitente": {**corpo["emitente"], **(emitente or {})},
            "itens": [{**i, **(item or {})} for i in corpo["itens"]],
        }
        lido = PedidoV2NumeradoIn.model_validate(novo).model_dump(mode="json")
        return hash_canonico(representacao_canonica(lido))

    previsto = {"ICMSPrevistoPagtoAntecip": {"vICMSPrevisto_cents": 0}}
    resumos = [
        resumo(),
        resumo({"tpRegimeIBSCBS": "1"}),
        resumo(item={"cAtivSN": "01"}),
        resumo(item=previsto),
    ]
    assert len(set(resumos)) == 4


async def test_numero_explicito_diferente_continua_sendo_conflito(cliente, tenant_pronto):
    corpo = pedido(serie=45, numero=300, finalidade_numero="migracao")
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 201

    outro = await _emitir(cliente, tenant_pronto, {**corpo, "numero": 301})
    sem_numero = {k: v for k, v in corpo.items() if k not in ("numero", "finalidade_numero")}
    sem = await _emitir(cliente, tenant_pronto, sem_numero)

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert sem.status_code == 409 and sem.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_rejeicao_218_prende_o_numero_em_nfe_e_nfce(
    cliente, tenant_pronto, sessao_db, modelo
):
    """218 ("já está cancelada na base"): o autorizador guardou o número; a substituta sai com número novo."""

    def corpo_de(**extra):
        return (pedido_nfce if modelo == "nfce" else pedido)(serie=21, **extra)

    async def emitir(corpo):
        return await cliente.post(
            f"/v2/{modelo}/documentos",
            json=corpo,
            headers=cabecalho(tenant_pronto["cabecalho"], corpo),
        )

    anterior = corpo_de(cenario_simulacao="rejeitar")
    primeira = await emitir(anterior)
    assert primeira.status_code == 201 and primeira.json()["estado"] == "rejeitado", primeira.text
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == anterior["referencia"])
        .values(
            rejeicao={
                "cStat": "218",
                "xMotivo": "Rejeicao: NF-e ja esta cancelada na base de dados da SEFAZ",
            }
        )
    )
    await sessao_db.commit()

    nova = await emitir(corpo_de(substitui_referencia=anterior["referencia"]))

    assert nova.status_code == 201, nova.text
    assert nova.json()["numero"] == primeira.json()["numero"] + 1


async def _consulta_217(*, url, corpo: bytes, timeout_s) -> bytes:
    from tests.test_contrato_v2 import _consulta_nao_consta

    return _consulta_nao_consta(corpo)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_539_prende_o_numero_mesmo_depois_do_217_e_a_substituta_sai_com_numero_novo(
    cliente, tenant_pronto, transporte_falso, sessao_db, modelo
):
    """539 (duplicidade com diferença na chave): o número é de OUTRA nota. A reconsulta da nossa chave responde 217 e
    a tentativa termina (`erro_envio`, substituível), mas o número não volta: a substituta e a emissão seguinte
    usam números novos, sem repetir."""
    from tests.nfe_comum import retorno_nfe
    from tests.test_contrato_v2 import _consulta_cadastrada

    await _consulta_cadastrada(sessao_db)
    if modelo == "nfce":
        for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_CONSULTA_PROTOCOLO):
            sessao_db.add(
                WebserviceSefaz(
                    modelo="65",
                    uf="GO",
                    ambiente="2",
                    servico=servico,
                    url="https://homologacao.sefaz.invalida/nfce/ws",
                    versao_soap="1.2",
                    versao_layout="4.00",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
        await sessao_db.commit()
    fazer = pedido_nfce if modelo == "nfce" else pedido
    cab = tenant_pronto["cabecalho"]

    async def emitir(corpo):
        return await cliente.post(
            f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo)
        )

    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>539</cStat><xMotivo>Rejeicao: Duplicidade de NF-e com diferenca na Chave de Acesso"
        "</xMotivo>"
    )
    anterior = fazer(ambiente="homologacao", serie=31)
    primeira = await emitir(anterior)
    assert primeira.status_code == 201, primeira.text
    assert primeira.json()["estado"] == "situacao_incerta"
    assert primeira.json()["rejeicao"]["cStat"] == "539"
    numero = primeira.json()["numero"]

    transporte_falso["impl"] = _consulta_217
    reconsulta = await cliente.post(
        f"/v2/{modelo}/documentos/{anterior['referencia']}/reconsultar", headers=cab
    )
    assert reconsulta.json()["estado"] == "erro_envio", reconsulta.text
    assert reconsulta.json()["rejeicao"]["cStat"] == "539"  # a marca sobrevive à reconsulta

    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>539</cStat><xMotivo>Rejeicao: Duplicidade de NF-e com diferenca na Chave de Acesso"
        "</xMotivo>"
    )
    substituta = fazer(
        ambiente="homologacao", serie=31, substitui_referencia=anterior["referencia"]
    )
    nova = await emitir(substituta)
    assert nova.status_code == 201, nova.text
    assert nova.json()["numero"] == numero + 1

    seguinte = await emitir(fazer(ambiente="homologacao", serie=31))
    assert seguinte.json()["numero"] == numero + 2


async def test_cadeia_descartada_nao_inclui_tentativa_com_marca_de_numero_preso(
    cliente, tenant_pronto, sessao_db
):
    """A tentativa 539 mantém o número dela (é de outra nota): só a rejeitada comum cede o número na cadeia."""
    from app.contrato_v2.numeracao import documentos_descartados_da_cadeia

    comum = await _rejeitado(cliente, tenant_pronto, serie=41)
    marcada = await _rejeitado(cliente, tenant_pronto, serie=42)
    for corpo, cstat in ((comum, "999"), (marcada, "539")):
        await sessao_db.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == corpo["referencia"])
            .values(rejeicao={"cStat": cstat, "xMotivo": "x"})
        )
    await sessao_db.commit()

    async def cadeia(corpo):
        registro = await sessao_db.scalar(
            select(DocumentoV2).where(DocumentoV2.referencia == corpo["referencia"])
        )
        return await documentos_descartados_da_cadeia(sessao_db, registro)

    assert len(await cadeia(comum)) == 1
    assert await cadeia(marcada) == ()


def test_marca_do_numero_so_se_mantem_para_rejeicao_que_prende():
    from app.contrato_v2.numeracao import manter_marca_do_numero

    nova = {"cStat": "217", "xMotivo": "nao consta"}
    assert manter_marca_do_numero({"cStat": "539", "xMotivo": "dup"}, nova)["cStat"] == "539"
    assert (
        manter_marca_do_numero({"cStat": "204", "xMotivo": "dup"}, nova) == nova
    )  # mesma chave: libera
    assert manter_marca_do_numero(None, nova) == nova


# ------------------------------------------------------------------ a chave da tentativa descartada


async def _chave(cliente, tenant, referencia: str) -> str | None:
    lido = await cliente.get(f"/v2/nfe/documentos/{referencia}", headers=tenant["cabecalho"])
    return lido.json()["chave"]


async def test_substitutas_com_o_numero_da_rejeitada_saem_com_a_mesma_chave(cliente, tenant_pronto):
    """MOC 7.0 §5.1.6: a rejeitada corrigida sai de novo com a chave dela; quem cedeu a chave fica sem ela. A segunda
    substituta da mesma rejeitada, com C autorizada, é barrada: uma venda, uma nota."""
    a = await _rejeitado(cliente, tenant_pronto, serie=72)
    chave_a = await _chave(cliente, tenant_pronto, a["referencia"])
    b = pedido(serie=72, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    resposta_b = (await _emitir(cliente, tenant_pronto, b)).json()
    c = (
        await _emitir(
            cliente, tenant_pronto, pedido(serie=72, substitui_referencia=b["referencia"])
        )
    ).json()
    assert resposta_b["chave"] == c["chave"] == chave_a and c["estado"] == "autorizado"
    assert await _chave(cliente, tenant_pronto, a["referencia"]) is None
    assert await _chave(cliente, tenant_pronto, b["referencia"]) is None
    # C autorizada: outra substituta na mesma venda é barrada, com a referência dela.
    d = await _emitir(
        cliente, tenant_pronto, pedido(serie=72, substitui_referencia=a["referencia"])
    )
    assert d.status_code == 409 and c["referencia"] in d.json()["detail"]


async def test_numero_explicito_diferente_na_substituta_nao_tira_a_chave_da_anterior(
    cliente, tenant_pronto, sessao_db
):
    """O número preso pelo 539 continua preso: a substituta com outro número não leva a chave da anterior, e o
    número da anterior segue em uso."""
    a = await _rejeitado(cliente, tenant_pronto, serie=71)
    chave_a = await _chave(cliente, tenant_pronto, a["referencia"])
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == a["referencia"])
        .values(rejeicao={"cStat": "539", "xMotivo": "Duplicidade com diferenca na chave"})
    )
    await sessao_db.commit()
    b = await _emitir(
        cliente,
        tenant_pronto,
        pedido(
            serie=71,
            numero=900,
            finalidade_numero="regularizacao",
            substitui_referencia=a["referencia"],
        ),
    )
    assert b.status_code == 201 and b.json()["numero"] == 900, b.text
    assert b.json()["chave"] != chave_a
    assert await _chave(cliente, tenant_pronto, a["referencia"]) == chave_a
    de_novo = await _emitir(
        cliente, tenant_pronto, pedido(serie=71, numero=1, finalidade_numero="migracao")
    )
    assert de_novo.status_code == 409 and de_novo.json()["codigo"] == "NUMERO_EM_USO"


@pytest.mark.parametrize("serie_da_outra", [20, 21])
async def test_substitutas_simultaneas_de_pontos_diferentes_da_cadeia(
    serie_da_outra, cliente, tenant_pronto, monkeypatch
):
    """C substitui B e D substitui A, ao mesmo tempo, na mesma venda (A e B rejeitadas). As travas das referências são
    outras; a da venda é a mesma, e só uma sai. Na mesma série, o contador da numeração também as põe em fila; em séries
    diferentes, só a trava da venda."""
    from app.contrato_v2 import venda

    a = await _rejeitado(cliente, tenant_pronto, serie=20)
    b = pedido(serie=20, cenario_simulacao="rejeitar", substitui_referencia=a["referencia"])
    assert (await _emitir(cliente, tenant_pronto, b)).json()["estado"] == "rejeitado"
    original = venda.tentativas_da_cadeia
    barreira = asyncio.Barrier(2)

    async def junto(*args, **kwargs):
        lidas = await original(*args, **kwargs)
        # Sem a trava da venda as duas leem a cadeia antes de qualquer uma gravar; com ela, a segunda espera.
        with contextlib.suppress(TimeoutError, asyncio.BrokenBarrierError):
            await asyncio.wait_for(barreira.wait(), 2)
        return lidas

    monkeypatch.setattr(venda, "tentativas_da_cadeia", junto)
    respostas = await asyncio.gather(
        _emitir(cliente, tenant_pronto, pedido(serie=20, substitui_referencia=b["referencia"])),
        _emitir(
            cliente,
            tenant_pronto,
            pedido(serie=serie_da_outra, substitui_referencia=a["referencia"]),
        ),
    )
    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    # A recusada nem é gravada.
    saiu = next(r.json()["referencia"] for r in respostas if r.status_code == 201)
    assert await referencias_gravadas() == {a["referencia"], b["referencia"], saiu}
