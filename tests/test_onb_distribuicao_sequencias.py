"""ONB-221: a distribuição DF-e por sequências **geradas** de respostas do Ambiente Nacional.

O código do produto roda em memória contra um AN simulado (`tests.distribuicao_modelo`), e os invariantes são
conferidos depois de cada passo:

a. nada responde 500; b. `completo` só com prova do AN e tudo o que existe até o `maxNSU` gravado ou declarado;
c. nenhuma perda silenciosa atrás do cursor; d. cursor à frente do AN, depois de 137 ou 589, tem negativa; e. negativa só
com 589 ou 137; f. cursor que passa do negado fecha a negativa e registra o trecho; g. `configurar` só dá 409 depois de
documento da fila; h. esperas e recusas coerentes com a última resposta; i. intervalos sem sobreposição, e nem eles nem
as lacunas com NSU gravado; j. resposta a pedido superado por nova declaração não vale; k. declarar de novo o mesmo
número não muda nada; l. cada situação avisa exatamente uma vez; m. o que o AN entregou ou citou termina gravado, listado
ou à frente do cursor.

A busca vai até o comprimento 4 no alfabeto de base e até o 3 no alfabeto inteiro, que acrescenta os lotes de vários
documentos e as demais respostas possíveis. `test_onb_distribuicao_diferencial.py` repete um conjunto no banco real.
`ONB_SEQUENCIAS_PROFUNDIDADE=5` amplia a busca exaustiva (8 milhões de sequências por máquina, uns 6 minutos).
"""

from __future__ import annotations

import asyncio
import os
import random
from itertools import pairwise

import pytest
from app.db.models.invoice import DfeControle, DfeDocumento
from app.nfe import dfe_repositorio, dfe_servico
from app.nfe.dfe_servico import PedidoDFe
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import delete, select

from tests import distribuicao_modelo as md
from tests.recebidos_comum import CNPJ_INTERESSADO, chave, res_nfe, ret_dist

PROFUNDIDADE = int(os.environ.get("ONB_SEQUENCIAS_PROFUNDIDADE", "4"))


@pytest.fixture
def em_memoria(monkeypatch):
    md.instalar(monkeypatch)


@pytest.mark.parametrize("maquina", md.MAQUINAS)
async def test_onb_221_todas_as_sequencias_curtas_mantem_os_invariantes(
    em_memoria, maquina
) -> None:
    busca = await md.explorar(maquina, PROFUNDIDADE)
    quebras = [f"{trilha}: {mensagem}" for _, trilha, mensagem in busca.quebras[:8]]
    assert not quebras, "\n".join(quebras)
    assert busca.estados > 2000, "a busca deixou de alcançar os estados que alcançava"


@pytest.mark.parametrize("maquina", md.MAQUINAS)
async def test_onb_221_lotes_e_respostas_raras_mantem_os_invariantes(em_memoria, maquina) -> None:
    busca = await md.explorar(maquina, 3, eventos=md.EVENTOS)
    quebras = [f"{trilha}: {mensagem}" for _, trilha, mensagem in busca.quebras[:8]]
    assert not quebras, "\n".join(quebras)


@pytest.mark.parametrize("maquina", md.MAQUINAS)
def test_onb_221_sequencias_longas_mantem_os_invariantes(em_memoria, maquina) -> None:
    @settings(
        max_examples=300,
        derandomize=True,
        deadline=None,
        database=None,
        suppress_health_check=[HealthCheck.too_slow],
    )
    @given(
        st.integers(min_value=0, max_value=4),
        st.lists(st.sampled_from(md.EVENTOS), min_size=6, max_size=30),
    )
    def caso(m: int, eventos: list[str]) -> None:
        asyncio.run(md.percorrer(maquina, eventos, m))

    caso()


#: Cada linha quebrava um invariante antes da oitava ou da nona rodada.
ACHADOS = {
    "negado_e_656_adiante": ("cfg_acima", "589", "656_adiante", "138_alem"),
    "137_negado_e_656_adiante": ("cfg_acima", "137_abaixo", "656_adiante", "137_em_dia"),
    "656_nao_e_negativa": ("cfg_acima", "656_igual"),
    "656_atras_nao_e_negativa": ("cfg_acima", "656_atras"),
    "declarado_de_novo_durante_o_137": ("corrida_137_em_dia",),
    "declarado_de_novo_durante_o_138": ("cfg_acima", "corrida_138_alem"),
    "declarado_de_novo_durante_o_656": ("corrida_656_adiante",),
    "lote_ilegivel_nao_fecha_a_declaracao": ("138_ilegivel", "cfg_igual"),
    "intervalo_sem_o_ja_gravado_por_consulta": ("138_parcial", "cons_doc", "656_adiante"),
    "intervalos_nao_se_sobrepoem": ("cfg_abaixo", "656_adiante", "cfg_abaixo", "656_adiante"),
    "negado_sem_o_ja_gravado": ("cfg_acima", "137_abaixo", "cons_doc", "138_alem"),
    "consulta_pontual_do_v1_encurta_o_intervalo": ("cfg_abaixo", "589", "137_em_dia", "cons_doc"),
    "primeiro_do_lote_ilegivel": ("l3_ileg1",),
    "primeiro_do_lote_vazio": ("l3_vazio1",),
    "lote_inteiro_ilegivel": ("l3_ileg123",),
    "ultimo_do_lote_ilegivel": ("l3_ileg3",),
    "doczip_sem_nsu": ("cfg_igual", "137_em_dia", "l3_semnsuileg2"),
    "lacuna_do_ja_gravado_por_consulta": ("cons_doc", "l3_ileg3"),
    "lacuna_entregue_depois_pela_fila": ("l3_ileg123", "cfg_abaixo", "l3_ok"),
    "lacuna_no_buraco_do_ja_gravado": ("138_parcial", "cons_doc", "138_buraco"),
    "mesmo_numero_nao_apaga_a_negativa": ("cfg_acima", "137_abaixo", "cfg_mesmo", "137_em_dia"),
    "mesmo_numero_depois_de_137_zerado": ("cfg_abaixo", "137_zerado", "cfg_mesmo"),
    "consulta_ilegivel_antes_de_declarar": ("cons_ilegivel", "cfg_acima"),
    "espera_da_resposta_superada_137": ("cfg_acima", "corrida_137_em_dia"),
    "espera_da_resposta_superada_656": ("corrida_656_adiante",),
    "documento_repetido_na_fila_confirma": (
        "corrida_138_alem",
        "cons_doc",
        "138_parcial",
        "cfg_igual",
    ),
}


@pytest.mark.parametrize("inicio", [0, 3])
@pytest.mark.parametrize("achado", sorted(ACHADOS))
@pytest.mark.parametrize("maquina", md.MAQUINAS)
async def test_onb_221_sequencia_que_ja_quebrou(em_memoria, maquina, achado, inicio) -> None:
    await md.percorrer(maquina, ACHADOS[achado], inicio)


# ------------------------------------------------------------------------------------------ `/v1` da NF-e, no banco

#: O `/v1` não tem `configurar` nem `completo`; o cliente pede sempre do `ultimo_nsu` que o controle dá.
EVENTOS_V1 = (
    "l3_ileg1",
    "l3_ileg123",
    "l3_ileg3",
    "137_zerado",
    "137_em_dia",
    "138_alem",
    "138_parcial",
    "589",
    "656_atras",
    "656_adiante",
    "cons_doc",
    "cons_137",
)


async def _passo_v1(sessao, tenant_id, evento: str, m: int) -> int:
    """Um pedido do `/v1` contra o AN simulado; devolve o maior NSU existente depois dele."""
    controle = await dfe_repositorio.controle_do_par(
        sessao, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", persistir=False
    )
    c = int(controle.ultimo_nsu)
    pedido = PedidoDFe(ult_nsu=f"{c:015d}")
    documentos: tuple = ()
    ruins: tuple = ()
    if evento.startswith("l3_"):
        m = max(m, c + 3)
        documentos = (c + 1, c + 2, c + 3)
        ruins = tuple(c + int(i) for i in evento.removeprefix("l3_ileg"))
        cstat, ult, maximo = "138", c + 3, m
    elif evento == "137_zerado":
        cstat, ult, maximo = "137", 0, 0
    elif evento == "137_em_dia":
        m = max(m, c)
        cstat, ult, maximo = "137", c, c
        if m > c or c == 0:
            return m
    elif evento in ("138_alem", "138_parcial"):
        m = max(m, c + 3)
        documentos = (c + 1,) if evento == "138_parcial" else tuple(range(c + 1, m + 1))
        if len(documentos) > 50:
            return m
        cstat, ult, maximo = "138", documentos[-1], m
    elif evento == "589":
        cstat, ult, maximo = "589", 0, 0
    elif evento == "656_atras":
        cstat, ult, maximo = "656", max(c - 2, 0), m
    elif evento == "656_adiante":
        m = max(m, c + 2)
        cstat, ult, maximo = "656", c + 2, m
    else:
        abertos = [int(i["de"]) for i in controle.intervalos_pulados or []]
        alvo = min(abertos) if abertos else m
        if evento == "cons_137":
            alvo = m + 1
        if alvo == 0:
            return m
        pedido = PedidoDFe(nsu=f"{alvo:015d}")
        cstat, ult, maximo = "137" if evento == "cons_137" else "138", alvo, m
        documentos = () if evento == "cons_137" else (alvo,)
    resposta = ret_dist(
        cstat,
        ult=ult,
        maximo=maximo,
        docs=tuple((n, res_nfe(chave(1))) for n in documentos if n not in ruins),
        brutos=tuple((n, "resNFe_v1.01.xsd", "AAAA") for n in ruins),
        motivo="x",
    )

    class Transporte:
        async def enviar(self, **_) -> bytes:
            return resposta

    await dfe_servico.consultar(
        sessao,
        tenant_id=tenant_id,
        cnpj=CNPJ_INTERESSADO,
        pedido=pedido,
        url="https://an.exemplo.test",
        ambiente="2",
        transporte=Transporte(),
    )
    await sessao.commit()
    return m


async def test_onb_221_sequencias_do_v1_mantem_os_invariantes(sessao_db, tenant_id) -> None:
    sorteio = random.Random(221)
    for _ in range(80):
        await sessao_db.execute(delete(DfeDocumento))
        await sessao_db.execute(delete(DfeControle))
        await sessao_db.commit()
        m, trilha = 0, []
        for _ in range(8):
            trilha.append(sorteio.choice(EVENTOS_V1))
            m = await _passo_v1(sessao_db, tenant_id, trilha[-1], m)
            controle = await dfe_repositorio.controle_do_par(
                sessao_db, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", persistir=False
            )
            gravados = {int(n) for n in await sessao_db.scalars(select(DfeDocumento.nsu))}
            pulados = sorted(
                (int(i["de"]), int(i["ate"])) for i in controle.intervalos_pulados or []
            )
            assert all(a[1] < b[0] for a, b in pairwise(pulados)), trilha
            assert not [n for n in gravados if any(de <= n <= ate for de, ate in pulados)], trilha
            perdidos = [
                n
                for n in range(1, min(m, int(controle.ultimo_nsu)) + 1)
                if n not in gravados and not any(de <= n <= ate for de, ate in pulados)
            ]
            assert not perdidos, (trilha, perdidos)
