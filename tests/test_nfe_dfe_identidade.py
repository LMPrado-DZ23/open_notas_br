"""`/v1/nfe/dfe`: o NSU é do interessado e do ambiente, não do tenant (ONB-221).

O `/v1` consulta pelo CNPJ do A1 **ativo**: o mesmo tenant passa a outro CNPJ quando envia outro certificado. Antes da
migration 0088, `dfe_documentos` era única por `(tenant_id, nsu)` e o controle, um só: o documento de outro CNPJ ou
ambiente com o mesmo NSU contava como repetido e não era gravado.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from app.db.models.invoice import DfeControle, DfeDocumento
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.mdfe.dfe import ResultadoDistMDFe
from app.mdfe.dfe import interpretar_retorno as interpretar_mdfe
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe
from app.nfe.dfe_repositorio import (
    controle_do_par,
    controle_para_leitura,
    guardar,
    travar_controle,
)
from sqlalchemy import select, update

from tests.recebidos_comum import chave, res_evento, res_nfe, ret_dist, zipado
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_mdfe_dfe import ret_dist as ret_mdfe
from tests.test_nfe_dfe_rotas import _tenant_da_resposta
from tests.test_onb_distribuicao_estados import _estragar, _producao, v1_nos_dois_ambientes
from tests.test_onb_plataforma import (
    _consultar_v1,
    _envelhecer_v1,
    _passar_as_esperas,
    _sem_documento,
)
from tests.test_recebidos_rotas import an, endpoints_an

__all__ = ["an", "endpoints_an", "v1_nos_dois_ambientes"]

OUTRO_CNPJ = "11444777000161"


def _n(numero: int) -> str:
    return f"{numero:015d}"


def _lote(*documentos: tuple[int, int], maximo: int | None = None) -> bytes:
    """Lote da fila com os pares (NSU, nota)."""
    ultimo = max(n for n, _ in documentos)
    docs = tuple((n, res_nfe(chave(nota))) for n, nota in documentos)
    return ret_dist("138", ult=ultimo, maximo=maximo or ultimo, docs=docs)


async def _trocar_de_cnpj(cliente, cabecalho, cnpj: str) -> None:
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(cnpj=cnpj), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": f"a1-{cnpj}"},
        headers=cabecalho,
    )
    assert enviado.status_code in (200, 201), enviado.text


async def _recebidos(cliente, cabecalho) -> list[tuple[str, str]]:
    resposta = await cliente.get("/v1/nfe/dfe/recebidos?limite=100", headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    return sorted((d["nsu"], d["chave"]) for d in resposta.json()["documentos"])


async def _controle(cliente, cabecalho, **parametros) -> dict:
    resposta = await cliente.get("/v1/nfe/dfe/controle", params=parametros, headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _consultar(cliente, cabecalho, **corpo) -> dict:
    resposta = await _consultar_v1(cliente, cabecalho, **corpo)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def test_dois_cnpjs_do_mesmo_tenant_com_o_mesmo_nsu(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((5, 1), maximo=9), _lote((5, 2))]
    primeiro = await _consultar(cliente, cab, ult_nsu="4")
    assert (primeiro["documentos_gravados"], primeiro["ultimo_nsu"]) == (1, _n(5))

    await _trocar_de_cnpj(cliente, cab, OUTRO_CNPJ)
    # O outro CNPJ ainda não consultou: não há cursor nem intervalo mínimo dele.
    vazio = await _controle(cliente, cab)
    assert (vazio["ultimo_nsu"], vazio["max_nsu"], vazio["ultima_consulta_em"]) == (
        _n(0),
        _n(0),
        None,
    )
    segundo = await _consultar(cliente, cab, ult_nsu="4")

    assert (segundo["documentos_gravados"], segundo["documentos_repetidos"]) == (1, 0)
    assert (segundo["ultimo_nsu"], segundo["max_nsu"], segundo["lacunas"]) == (_n(5), _n(5), [])
    assert await _recebidos(cliente, cab) == sorted([(_n(5), chave(1)), (_n(5), chave(2))])
    assert (await _controle(cliente, cab))["max_nsu"] == _n(5)


async def test_os_dois_ambientes_com_o_mesmo_nsu(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((5, 1), maximo=9), _producao(_lote((5, 2)))]
    await _consultar(cliente, cab, ult_nsu="4")
    producao = await _consultar(cliente, cab, ult_nsu="4", ambiente="1")

    assert (producao["documentos_gravados"], producao["ultimo_nsu"], producao["max_nsu"]) == (
        1,
        _n(5),
        _n(5),
    )
    assert await _recebidos(cliente, cab) == sorted([(_n(5), chave(1)), (_n(5), chave(2))])
    assert (await _controle(cliente, cab, ambiente="2"))["max_nsu"] == _n(9)
    assert (await _controle(cliente, cab, ambiente="1"))["max_nsu"] == _n(5)
    # Sem o parâmetro, o da consulta mais recente.
    assert (await _controle(cliente, cab))["max_nsu"] == _n(5)


async def test_documento_de_outro_par_nao_dispensa_lacuna(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [
        _lote((1, 1), (2, 2), (3, 3)),
        _estragar(_producao(_lote((1, 4), (2, 5), (3, 6))), 2),
    ]
    await _consultar(cliente, cab, ult_nsu="0")
    await _envelhecer_v1(sessao_db)
    producao = await _consultar(cliente, cab, ult_nsu="0", ambiente="1")

    assert producao["documentos_gravados"] == 2
    assert [(i["de"], i["ate"]) for i in producao["intervalos_pulados"]] == [(_n(2), _n(2))]


async def test_consultas_simultaneas_de_dois_cnpjs(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, app_teste
) -> None:
    cab = tenant_pronto["cabecalho"]
    respostas = [_lote((5, 1)), _lote((5, 2))]

    class _Preso:
        """A primeira consulta fica na rede enquanto o certificado é trocado e a segunda passa."""

        def __init__(self) -> None:
            self.chamadas, self.liberar = 0, asyncio.Event()

        async def enviar(self, **_) -> bytes:
            self.chamadas += 1
            vez = self.chamadas
            if vez == 1:
                await self.liberar.wait()
            return respostas[vez - 1]

    preso = _Preso()
    from app.api.v1 import nfe_dfe

    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: preso
    primeira = asyncio.create_task(_consultar_v1(cliente, cab, ult_nsu="4"))
    async with asyncio.timeout(60):
        while not preso.chamadas:
            # Se a primeira falhar antes da rede, o laço não teria fim: o erro dela aparece aqui.
            assert not primeira.done(), primeira.result().text
            await asyncio.sleep(0.01)
    await _trocar_de_cnpj(cliente, cab, OUTRO_CNPJ)
    segunda = await _consultar(cliente, cab, ult_nsu="4")
    preso.liberar.set()
    async with asyncio.timeout(60):
        resposta = await primeira

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["documentos_gravados"], segunda["documentos_gravados"]) == (1, 1)
    assert await _recebidos(cliente, cab) == sorted([(_n(5), chave(1)), (_n(5), chave(2))])


async def _herdado(sessao_db, cnpj_do_controle: bool = False) -> None:
    """Deixa o que está gravado como antes da 0088: sem CNPJ nem ambiente."""
    await sessao_db.execute(update(DfeDocumento).values(cnpj=None, ambiente=None))
    await sessao_db.execute(update(DfeControle).values(cnpj=None, ambiente=None, cursores={}))
    await sessao_db.commit()


async def test_reentrega_de_documento_herdado_nao_se_perde_nem_duplica(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((1, 1), (2, 2))]
    await _consultar(cliente, cab, ult_nsu="0")
    await _herdado(sessao_db)

    herdado = await _controle(cliente, cab)
    assert (herdado["ultimo_nsu"], herdado["max_nsu"]) == (_n(2), _n(2))
    assert len(await _recebidos(cliente, cab)) == 2

    # O mesmo XML no NSU 1 passa a ter identidade; XML diferente no NSU 2 é outro documento e entra.
    an.distribuicao += [_lote((1, 1), (2, 9))]
    await _envelhecer_v1(sessao_db)
    await _passar_as_esperas(sessao_db)
    reentrega = await _consultar(cliente, cab, ult_nsu="0")

    assert (reentrega["documentos_gravados"], reentrega["documentos_repetidos"]) == (1, 1)
    assert await _recebidos(cliente, cab) == sorted(
        [(_n(1), chave(1)), (_n(2), chave(2)), (_n(2), chave(9))]
    )
    sessao_db.expire_all()
    linhas = (await sessao_db.scalars(select(DfeDocumento))).all()
    assert sorted((d.nsu, d.cnpj is None, d.ambiente) for d in linhas) == [
        (_n(1), False, "2"),
        (_n(2), False, "2"),
        (_n(2), True, None),
    ]


async def test_documento_herdado_nao_dispensa_o_ilegivel(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((1, 1), (2, 2), (3, 3)), _estragar(_lote((1, 1), (2, 2), (3, 3)), 2)]
    await _consultar(cliente, cab, ult_nsu="0")
    await _herdado(sessao_db)
    await _passar_as_esperas(sessao_db)
    reentrega = await _consultar(cliente, cab, ult_nsu="0")

    assert [(i["de"], i["ate"]) for i in reentrega["intervalos_pulados"]] == [(_n(2), _n(2))]
    assert len(await _recebidos(cliente, cab)) == 3


async def test_com_dois_certificados_ativos_o_controle_mostra_o_mais_recente(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((5, 1))]
    await _consultar(cliente, cab, ult_nsu="4")
    await _trocar_de_cnpj(cliente, cab, OUTRO_CNPJ)
    await sessao_db.execute(update(TenantCertificate).values(ativo=True))
    await sessao_db.commit()

    assert (await _controle(cliente, cab))["ultimo_nsu"] == _n(5)
    assert (await _controle(cliente, cab, ambiente="1"))["ultimo_nsu"] == _n(0)


async def test_controle_recusa_ambiente_invalido(cliente, tenant_pronto) -> None:
    resposta = await cliente.get(
        "/v1/nfe/dfe/controle?ambiente=3", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text


@pytest.mark.parametrize("quantos", [1, 2])
async def test_documento_legivel_com_nsu_nao_numerico_recusa_o_lote(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, quantos
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    lote = _lote(*[(5 + i, 1 + i) for i in range(quantos)])
    for i in range(quantos):
        lote = lote.replace(f'NSU="{_n(5 + i)}"'.encode(), b'NSU="abc"')
    assert lote.count(b'NSU="abc"') == quantos
    an.distribuicao.append(lote)

    resposta = await _consultar_v1(cliente, cab, ult_nsu="4")

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "LOTE_DFE_INCONSISTENTE"
    assert await _recebidos(cliente, cab) == []
    assert (await sessao_db.scalars(select(DfeDocumento))).all() == []


@pytest.mark.parametrize("classe", [ResultadoDistDFe, ResultadoDistMDFe])
def test_resultado_da_distribuicao_exige_os_nsus_do_lote(classe) -> None:
    """Leitor que os esqueça não passa o lote sem conferência."""
    campos = {"cstat": "137", "motivo": None, "ultimo_nsu": _n(0), "max_nsu": _n(0)}
    if classe is ResultadoDistMDFe:
        campos["ambiente"] = "2"
    with pytest.raises(TypeError, match="nsus"):
        classe(**campos)


def test_leitor_do_mdfe_do_v1_preenche_os_nsus() -> None:
    assert interpretar_mdfe(ret_mdfe("138", ult=5, maximo=5, nsus=(4, 5)).encode()).nsus == (
        _n(4),
        _n(5),
    )


# ------------------------------------------------------------------------- tenant de antes da 0088 (rodada dfe1)


async def _tenant_antigo(cliente, cabecalho, an, sessao_db) -> None:
    """Controle em 500, como antes da 0088: sem identidade e sem `cursores`; as esperas do interessado ficam."""
    an.distribuicao.append(_sem_documento(500))
    await _consultar(cliente, cabecalho, ult_nsu="500")
    await _herdado(sessao_db)


@pytest.mark.parametrize("primeira", ["429", "656", "cons_nsu"])
async def test_tenant_antigo_nao_ve_o_cursor_zerado_antes_do_primeiro_dist_nsu(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, primeira
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    await _tenant_antigo(cliente, cab, an, sessao_db)
    if primeira == "429":
        resposta = await _consultar_v1(cliente, cab, ult_nsu="500")
        assert resposta.status_code == 429, resposta.text
    else:
        await _passar_as_esperas(sessao_db)
        if primeira == "656":
            an.distribuicao.append(ret_dist("656", ult=500, maximo=500, motivo="x"))
            corpo = await _consultar(cliente, cab, ult_nsu="500")
        else:
            an.distribuicao.append(
                ret_dist("138", ult=300, maximo=500, docs=((300, res_nfe(chave(300))),))
            )
            corpo = await _consultar(cliente, cab, nsu="300")
        assert (corpo["ultimo_nsu"], corpo["max_nsu"], corpo["lacunas_total"]) == (
            _n(500),
            _n(500),
            0,
        )
        assert corpo["intervalos_pulados"] == []

    controle = await _controle(cliente, cab, ambiente="2")
    assert (controle["ultimo_nsu"], controle["max_nsu"]) == (_n(500), _n(500))
    assert (controle["lacunas_total"], controle["intervalos_pulados"]) == (0, [])


async def test_o_primeiro_dist_nsu_aceito_assume_o_lugar_do_cursor_antigo(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    await _tenant_antigo(cliente, cab, an, sessao_db)
    await _passar_as_esperas(sessao_db)
    an.distribuicao.append(_sem_documento(501))

    corpo = await _consultar(cliente, cab, ult_nsu="500")

    assert corpo["ultimo_nsu"] == _n(501)
    assert (await _controle(cliente, cab))["ultimo_nsu"] == _n(501)


@pytest.mark.parametrize("ultimo", ["1", "2"])
async def test_sem_ambiente_o_controle_desempata_pela_consulta_mais_recente(
    cliente, tenant_pronto, sessao_db, ultimo
) -> None:
    """A 0088 copia o mesmo `updated_at` para todos os pares: decide o `em` de cada cursor."""
    await _trocar_de_cnpj(cliente, tenant_pronto["cabecalho"], OUTRO_CNPJ)
    tenant = await _tenant_da_resposta(sessao_db, tenant_pronto)
    instante = datetime(2026, 12, 1, tzinfo=UTC)
    for ambiente in ("1", "2"):
        em = f"2026-12-01T{10 if ambiente == ultimo else 9:02d}:00:00+00:00"
        sessao_db.add(
            DfeControle(
                tenant_id=tenant.id,
                cnpj=OUTRO_CNPJ,
                ambiente=ambiente,
                ultimo_nsu=_n(int(ambiente)),
                max_nsu=_n(int(ambiente)),
                cursores={f"{ambiente}:{OUTRO_CNPJ}": {"nsu": _n(int(ambiente)), "em": em}},
                updated_at=instante,
            )
        )
        await sessao_db.flush()
    await sessao_db.commit()

    assert (await _controle(cliente, tenant_pronto["cabecalho"]))["ultimo_nsu"] == _n(int(ultimo))


@pytest.mark.parametrize("herdado", [False, True])
async def test_nsu_repetido_no_mesmo_lote_nao_derruba(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, herdado
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    if herdado:
        an.distribuicao.append(_lote((5, 1)))
        await _consultar(cliente, cab, ult_nsu="4")
        await _herdado(sessao_db)
        await _passar_as_esperas(sessao_db)
    an.distribuicao.append(_lote((5, 1), (5, 1)))

    corpo = await _consultar(cliente, cab, ult_nsu="4")

    assert corpo["documentos_gravados"] + corpo["documentos_repetidos"] == 2
    assert await _recebidos(cliente, cab) == [(_n(5), chave(1))]


async def test_dois_documentos_diferentes_com_o_mesmo_nsu_no_lote_recusam_o_lote(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao.append(_lote((5, 1), (5, 2)))

    resposta = await _consultar_v1(cliente, cab, ult_nsu="4")

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "LOTE_DFE_INCONSISTENTE"
    assert await _recebidos(cliente, cab) == []


@pytest.mark.parametrize(
    ("pedido", "numero"),
    [
        ({"nsu": "5"}, b'NSU="abc"'),
        ({"nsu": "5"}, b'NSU=""'),
        ({"chave": chave(1)}, b'NSU="abc"'),
        ({"chave": chave(1)}, b'NSU=""'),
    ],
)
async def test_consulta_pontual_recusa_documento_legivel_sem_nsu_numerico(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, pedido, numero
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    lote = _lote((5, 1))
    atributo = f'NSU="{_n(5)}"'.encode()
    assert atributo in lote
    an.distribuicao.append(lote.replace(atributo, numero))

    resposta = await _consultar_v1(cliente, cab, **pedido)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "LOTE_DFE_INCONSISTENTE"
    assert await _recebidos(cliente, cab) == []


def _sem_nsu(*notas: int, numero: int | None = None) -> bytes:
    """Resposta da consulta por chave, válida no XSD: `docZip` sem `NSU` (ou com o `NSU` dado)."""
    brutos = tuple((numero, "resNFe_v1.01.xsd", zipado(res_nfe(chave(nota)))) for nota in notas)
    return ret_dist("138", ult=0, maximo=0, brutos=brutos)


@pytest.mark.parametrize("numero", [None, 0])
async def test_consulta_por_chave_grava_documento_sem_nsu_sem_perder_nem_duplicar(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, numero
) -> None:
    """NT 2014.002 §3.7 (p. 10): o `NSU` é facultativo; `docZip/@NSU` é `use="optional"` no XSD 1.01."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_sem_nsu(n, numero=numero) for n in (1, 2, 1)]
    feitos = []
    for nota in (1, 2, 1):
        corpo = await _consultar(cliente, cab, chave=chave(nota))
        feitos.append((corpo["documentos_gravados"], corpo["documentos_repetidos"]))
        await _passar_as_esperas(sessao_db)

    assert feitos == [(1, 0), (1, 0), (0, 1)]
    assert await _recebidos(cliente, cab) == [(_n(0), chave(1)), (_n(0), chave(2))]
    controle = await _controle(cliente, cab)
    assert (controle["ultimo_nsu"], controle["lacunas"], controle["intervalos_pulados"]) == (
        _n(0),
        [],
        [],
    )
    linha = await sessao_db.scalar(select(DfeControle))
    assert [c.get("avulsos", []) for c in linha.cursores.values()] in ([], [[]])


async def test_varios_documentos_sem_nsu_na_mesma_resposta_sao_todos_gravados(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao.append(_sem_nsu(1, 2, 2))

    corpo = await _consultar(cliente, cab, chave=chave(1))

    assert (corpo["documentos_gravados"], corpo["documentos_repetidos"]) == (2, 1)
    assert await _recebidos(cliente, cab) == [(_n(0), chave(1)), (_n(0), chave(2))]


async def test_documento_sem_nsu_herdado_passa_ao_par_sem_duplicar(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_sem_nsu(1), _sem_nsu(1)]
    await _consultar(cliente, cab, chave=chave(1))
    await _herdado(sessao_db)
    await _passar_as_esperas(sessao_db)

    corpo = await _consultar(cliente, cab, chave=chave(1))

    assert (corpo["documentos_gravados"], corpo["documentos_repetidos"]) == (0, 1)
    assert await _recebidos(cliente, cab) == [(_n(0), chave(1))]


async def test_depois_do_nsu_repetido_a_fila_volta_a_andar_por_cons_nsu(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """A saída que o 422 indica."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [
        _lote((4, 1), (5, 2), (5, 3)),
        _lote((4, 1), maximo=6),
        _lote((6, 4)),
    ]
    recusado = await _consultar_v1(cliente, cab, ult_nsu="3")
    assert recusado.status_code == 422, recusado.text
    assert f"`ult_nsu` igual a {_n(5)}" in recusado.json()["detail"]
    await _passar_as_esperas(sessao_db)
    await _consultar(cliente, cab, nsu="4")
    await _passar_as_esperas(sessao_db)

    corpo = await _consultar(cliente, cab, ult_nsu="5")

    assert (corpo["ultimo_nsu"], corpo["documentos_gravados"]) == (_n(6), 1)


# ------------------------------------------------------------------------------- o cursor antigo e a vista juntada


async def test_o_aceite_de_um_par_zera_a_vista_do_cursor_antigo_nos_outros(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """Mostrar o cursor antigo a outro par faria o cliente pular documentos dele."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    await _tenant_antigo(cliente, cab, an, sessao_db)
    await _passar_as_esperas(sessao_db)
    assert (await _controle(cliente, cab, ambiente="1"))["ultimo_nsu"] == _n(500)
    an.distribuicao.append(_sem_documento(500))

    await _consultar(cliente, cab, ult_nsu="500")

    assert (await _controle(cliente, cab, ambiente="1"))["ultimo_nsu"] == _n(0)


_PULADO = {"de": _n(1), "ate": _n(2)}
_DO_PAR = {"de": _n(8), "ate": _n(9)}


def _linha(tenant_id, cnpj: str | None, **campos) -> DfeControle:
    padrao = {"ultimo_nsu": _n(0), "max_nsu": _n(0), "cursores": {}, "intervalos_pulados": []}
    return DfeControle(
        tenant_id=tenant_id,
        cnpj=cnpj,
        ambiente=None if cnpj is None else campos.pop("ambiente", "2"),
        **{**padrao, **campos},
    )


@pytest.mark.parametrize("do_par", [None, "sem_documentos"])
async def test_a_vista_do_par_sem_cursor_junta_o_que_o_antigo_e_ele_sabem(
    sessao_db, tenant_pronto, do_par
) -> None:
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    antes = datetime(2026, 12, 1, tzinfo=UTC)
    depois = datetime(2026, 12, 2, tzinfo=UTC)
    sessao_db.add(
        _linha(
            tenant_id,
            None,
            ultimo_nsu=_n(50),
            max_nsu=_n(70),
            intervalos_pulados=[_PULADO],
            barrado_desde=antes,
            barrado_motivo="consumo_indevido",
        )
    )
    sessao_db.add(
        _linha(
            tenant_id,
            OUTRO_CNPJ,
            max_nsu=_n(60),
            intervalos_pulados=[_DO_PAR],
            barrado_desde=None if do_par is None else depois,
            barrado_motivo=do_par,
        )
    )
    await sessao_db.commit()

    vista = await controle_para_leitura(sessao_db, tenant_id, cnpj=OUTRO_CNPJ, ambiente="2")

    assert (vista.ultimo_nsu, vista.max_nsu) == (_n(50), _n(70))
    assert vista.intervalos_pulados == [_PULADO, _DO_PAR]
    assert (vista.barrado_desde, vista.barrado_motivo) == (
        (antes, "consumo_indevido") if do_par is None else (depois, do_par)
    )


async def test_entre_pares_vale_o_de_updated_at_mais_novo(sessao_db, tenant_pronto) -> None:
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    for ambiente, dia, hora in (("1", 2, "09"), ("2", 1, "10")):
        sessao_db.add(
            _linha(
                tenant_id,
                OUTRO_CNPJ,
                ambiente=ambiente,
                cursores={ambiente: {"nsu": _n(1), "em": f"2026-12-01T{hora}:00:00+00:00"}},
                updated_at=datetime(2026, 12, dia, tzinfo=UTC),
            )
        )
        await sessao_db.flush()

    vista = await controle_para_leitura(sessao_db, tenant_id, cnpj=OUTRO_CNPJ, ambiente=None)

    assert vista.ambiente == "1"


@pytest.mark.parametrize(
    ("cstat", "pontual", "do_an", "esperado"),
    [
        ("589", False, 0, 700),  # só 137 e 138 informam o máximo do par
        ("138", True, 40, 700),  # a consulta pontual não
        ("137", False, 40, 50),  # nunca abaixo do cursor
        ("137", False, 60, 60),
    ],
)
async def test_quando_o_maximo_herdado_e_trocado(
    sessao_db, tenant_pronto, cstat, pontual, do_an, esperado
) -> None:
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    sessao_db.add(
        _linha(
            tenant_id,
            OUTRO_CNPJ,
            ultimo_nsu=_n(50),
            max_nsu=_n(700),
            cursores={f"2:{OUTRO_CNPJ}": {"nsu": _n(50), "max_herdado": True}},
        )
    )
    await sessao_db.commit()

    resumo = await guardar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=OUTRO_CNPJ,
        ambiente="2",
        resultado=ResultadoDistDFe(
            cstat=cstat, motivo="x", ultimo_nsu=_n(min(do_an, 50)), max_nsu=_n(do_an), nsus=()
        ),
        pontual=pontual,
    )

    assert resumo.max_nsu == _n(esperado)


@pytest.mark.parametrize("pedido", [{"chave": chave(1)}, {"nsu": "5"}])
async def test_ilegivel_sem_nsu_na_consulta_pontual_nao_recusa(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, pedido
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao.append(
        ret_dist("138", ult=0, maximo=0, brutos=((None, "resNFe_v1.01.xsd", "AAAA"),))
    )

    corpo = await _consultar(cliente, cab, **pedido)

    assert corpo["documentos_gravados"] == 0


@pytest.mark.parametrize("resposta", ["656", "lote_recusado"])
async def test_o_intervalo_minimo_da_tentativa_e_o_do_ambiente_consultado(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, resposta
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    ruim = (
        ret_dist("656", ult=5, maximo=5, motivo="x") if resposta == "656" else _lote((5, 1), (5, 2))
    )
    an.distribuicao += [_producao(ruim), _sem_documento(5)]
    primeira = await _consultar_v1(cliente, cab, ambiente="1", ult_nsu="4")
    assert primeira.status_code == (200 if resposta == "656" else 422), primeira.text
    # A homologação não herda o intervalo de produção, e a produção o tem armado.
    assert (await _consultar_v1(cliente, cab, ambiente="2", ult_nsu="5")).status_code == 200
    repetida = await _consultar_v1(cliente, cab, ambiente="1", ult_nsu="4")
    assert repetida.status_code == 422, repetida.text
    assert "intervalo menor" in repetida.text


@pytest.mark.parametrize("zero", [0, None])
async def test_documento_sem_nsu_na_fila_nao_conta_como_inicio_do_lote(
    sessao_db, tenant_pronto, zero
) -> None:
    """Primeira sincronização com histórico (NT §3.5): um `NSU` zero no lote não vira o começo dele."""
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    documentos = [DocumentoDFe(nsu=_n(500), schema="resNFe", xml=res_nfe(chave(1)))]
    if zero is not None:
        documentos.append(DocumentoDFe(nsu=_n(zero), schema="resNFe", xml=res_nfe(chave(2))))

    resumo = await guardar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=OUTRO_CNPJ,
        ambiente="2",
        nsu_pedido=_n(0),
        resultado=ResultadoDistDFe(
            cstat="138",
            motivo="x",
            ultimo_nsu=_n(500),
            max_nsu=_n(500),
            documentos=tuple(documentos),
            nsus=(),
        ),
    )

    assert (resumo.novos, resumo.lacunas_total) == (len(documentos), 0)


async def test_reentrega_nao_toma_documento_antigo_de_outro_tenant_nem_de_outro_par(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((5, 1)), _lote((5, 1))]
    await _consultar(cliente, cab, ult_nsu="4")
    # O mesmo XML no mesmo NSU: um já identificado (deste tenant, outro CNPJ) e um sem identidade de outro tenant.
    outro = Tenant(
        nome="o", slug="outro-0088", api_key_prefix="outro-0088", api_key_hash="outro-0088"
    )
    sessao_db.add(outro)
    await sessao_db.flush()
    original = await sessao_db.scalar(select(DfeDocumento))
    alheio = DfeDocumento(
        tenant_id=outro.id,
        nsu=original.nsu,
        schema=original.schema,
        chave=original.chave,
        xml=original.xml,
    )
    sessao_db.add(alheio)
    await sessao_db.commit()
    await _trocar_de_cnpj(cliente, cab, OUTRO_CNPJ)

    corpo = await _consultar(cliente, cab, ult_nsu="4")

    assert (corpo["documentos_gravados"], corpo["documentos_repetidos"]) == (1, 0)
    assert await _recebidos(cliente, cab) == [(_n(5), chave(1))] * 2
    await sessao_db.refresh(alheio)
    assert (alheio.tenant_id, alheio.cnpj, alheio.ambiente) == (outro.id, None, None)


async def test_travar_o_controle_rele_o_que_outra_consulta_gravou_durante_a_rede(
    sessao_db, tenant_pronto
) -> None:
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    antes = await controle_do_par(sessao_db, tenant_id, cnpj=OUTRO_CNPJ, ambiente="2")
    await sessao_db.commit()
    async with obter_sessionmaker()() as outra:
        linha = await controle_do_par(outra, tenant_id, cnpj=OUTRO_CNPJ, ambiente="2")
        linha.ultimo_nsu = _n(7)
        await outra.commit()

    await travar_controle(sessao_db, tenant_id, cnpj=OUTRO_CNPJ, ambiente="2")

    assert antes.ultimo_nsu == _n(7)


async def test_o_maximo_herdado_de_varios_pares_vale_so_ate_o_an_informar_o_do_par(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_sem_documento(3), _sem_documento(3)]
    await _consultar(cliente, cab, ult_nsu="3")
    linha = await sessao_db.scalar(select(DfeControle))
    chave_do_par = next(iter(linha.cursores))
    linha.cursores = {chave_do_par: {**linha.cursores[chave_do_par], "max_herdado": True}}
    linha.max_nsu = _n(700)
    await sessao_db.commit()
    assert (await _controle(cliente, cab))["lacunas_total"] == 697
    await _passar_as_esperas(sessao_db)

    corpo = await _consultar(cliente, cab, ult_nsu="3")

    assert (corpo["max_nsu"], corpo["lacunas_total"]) == (_n(3), 0)


# ------------------------------------------------------------------------------------------------- consulta por `nsu`


@pytest.mark.parametrize("numero", [None, 0])
async def test_cons_nsu_sem_numero_grava_com_o_pedido_e_fecha_a_lacuna_sem_andar_o_cursor(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, numero
) -> None:
    """NT 2014.002 §3.6 (p. 9): o `consNSU` devolve o documento "referente ao NSU informado"."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [_lote((4, 1), (6, 3)), _sem_nsu(2, numero=numero)]
    fila = await _consultar(cliente, cab, ult_nsu="3")
    assert fila["lacunas"] == ["5"]
    await _passar_as_esperas(sessao_db)

    corpo = await _consultar(cliente, cab, nsu="5")

    assert (corpo["documentos_gravados"], corpo["ultimo_nsu"], corpo["lacunas"]) == (1, _n(6), [])
    assert await _recebidos(cliente, cab) == [
        (_n(4), chave(1)),
        (_n(5), chave(2)),
        (_n(6), chave(3)),
    ]


@pytest.mark.parametrize(
    "brutos",
    [
        ((None, 1), (None, 2)),
        ((None, 1), (5, 2)),
    ],
)
async def test_cons_nsu_com_mais_de_um_docZip_e_algum_sem_numero_recusa(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, brutos
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    docs = tuple((n, "resNFe_v1.01.xsd", zipado(res_nfe(chave(nota)))) for n, nota in brutos)
    an.distribuicao.append(ret_dist("138", ult=0, maximo=0, brutos=docs))

    resposta = await _consultar_v1(cliente, cab, nsu="5")

    assert resposta.status_code == 422, resposta.text
    assert await _recebidos(cliente, cab) == []


# ---------------------------------------------------------------------------------------- a lista filtrada pela chave


async def _por_chave(cliente, cabecalho, valor: str, **parametros):
    return await cliente.get(
        "/v1/nfe/dfe/recebidos", params={"chave": valor, **parametros}, headers=cabecalho
    )


async def test_o_documento_sem_numero_se_le_pela_chave_com_todos_os_da_nota(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """Sem número ele é o último da lista por NSU: atrás de 100 numerados, só o filtro o alcança."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    alvo = chave(500)
    da_nota = tuple((n, res_evento(alvo, tipo=f"2102{n:02d}")) for n in range(1, 22))
    an.distribuicao.append(ret_dist("138", ult=21, maximo=121, docs=da_nota))
    for inicio in (22, 72):
        outros = tuple((n, res_nfe(chave(n))) for n in range(inicio, inicio + 50))
        an.distribuicao.append(ret_dist("138", ult=inicio + 49, maximo=121, docs=outros))
    an.distribuicao.append(_sem_nsu(500))
    for ult in ("0", "21", "71"):
        await _consultar(cliente, cab, ult_nsu=ult)
        await _passar_as_esperas(sessao_db)
    await _consultar(cliente, cab, chave=alvo)
    assert (_n(0), alvo) not in await _recebidos(cliente, cab)

    for extra in ({}, {"limite": 1}):
        resposta = await _por_chave(cliente, cab, alvo, **extra)

        assert resposta.status_code == 200, resposta.text
        documentos = resposta.json()["documentos"]
        assert resposta.json()["total"] == len(documentos) == 22
        assert {d["chave"] for d in documentos} == {alvo}
        assert [d["nsu"] for d in documentos] == [_n(n) for n in (*range(21, 0, -1), 0)]


async def test_o_filtro_por_chave_e_so_do_tenant(cliente, tenant_pronto, sessao_db) -> None:
    outro = Tenant(slug="outro-chave", nome="Outro", api_key_prefix="x", api_key_hash="y-chave")
    sessao_db.add(outro)
    await sessao_db.flush()
    sessao_db.add(
        DfeDocumento(tenant_id=outro.id, nsu=_n(1), schema="resNFe", chave=chave(1), xml="<a/>")
    )
    await sessao_db.commit()

    resposta = await _por_chave(cliente, tenant_pronto["cabecalho"], chave(1))

    assert resposta.status_code == 200, resposta.text
    assert resposta.json() == {"total": 0, "documentos": []}


@pytest.mark.parametrize("valor", ["", "123", "x" * 44, chave(1) + "0"])
async def test_o_filtro_por_chave_recusa_o_que_nao_e_chave(cliente, tenant_pronto, valor) -> None:
    resposta = await _por_chave(cliente, tenant_pronto["cabecalho"], valor)

    assert resposta.status_code == 422, resposta.text


# ----------------------------------------------------------------------------- sem número, a identidade é o conteúdo


async def test_o_mesmo_conteudo_sem_numero_e_gravado_em_cada_tenant_e_em_cada_par(
    sessao_db, tenant_pronto
) -> None:
    tenant_id = (await _tenant_da_resposta(sessao_db, tenant_pronto)).id
    outro = Tenant(
        slug="outro-conteudo", nome="Outro", api_key_prefix="x", api_key_hash="y-conteudo"
    )
    sessao_db.add(outro)
    await sessao_db.flush()

    async def gravar(tenant, cnpj: str, ambiente: str, numero: int = 0) -> int:
        documento = DocumentoDFe(nsu=_n(numero), schema="resNFe", xml=res_nfe(chave(1)))
        resumo = await guardar(
            sessao_db,
            tenant_id=tenant,
            cnpj=cnpj,
            ambiente=ambiente,
            resultado=ResultadoDistDFe(
                cstat="138",
                motivo="x",
                ultimo_nsu=_n(0),
                max_nsu=_n(0),
                documentos=(documento,),
                nsus=(),
            ),
            pontual=True,
            por_chave=True,
        )
        await sessao_db.flush()
        return resumo.novos

    feitos = [
        await gravar(tenant_id, OUTRO_CNPJ, "2"),
        await gravar(outro.id, OUTRO_CNPJ, "2"),
        await gravar(tenant_id, "11222333000181", "2"),
        await gravar(tenant_id, OUTRO_CNPJ, "1"),
        await gravar(tenant_id, OUTRO_CNPJ, "1"),
    ]
    assert feitos == [1, 1, 1, 1, 0]
    # Com número num par, o mesmo conteúdo sem número é outra linha: a identidade é outra.
    assert await gravar(outro.id, "11222333000181", "2", numero=7) == 1
    assert await gravar(outro.id, "11222333000181", "2") == 1


async def test_na_fila_o_documento_sem_numero_recusa_e_o_656_leva_o_trecho_a_intervalos_pulados(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """A saída que `DECISOES.md` descreve, e o caso em que o AN repete o lote."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    brutos = tuple(
        (numero, "resNFe_v1.01.xsd", zipado(res_nfe(chave(nota))))
        for numero, nota in ((6, 1), (None, 2))
    )
    lote = ret_dist("138", ult=7, maximo=7, brutos=brutos)
    an.distribuicao += [lote, lote, ret_dist("656", ult=7, maximo=7, motivo="Consumo Indevido")]
    for _ in range(2):
        recusado = await _consultar_v1(cliente, cab, ult_nsu="5")
        assert recusado.status_code == 422, recusado.text
        await _passar_as_esperas(sessao_db)

    await _consultar(cliente, cab, ult_nsu="5")

    controle = await _controle(cliente, cab)
    assert controle["ultimo_nsu"] == _n(7)
    assert [(i["de"], i["ate"]) for i in controle["intervalos_pulados"]] == [(_n(6), _n(7))]
    assert await _recebidos(cliente, cab) == []


def _um_sem_nsu(nota: int, *, ult: int = 0) -> bytes:
    brutos = ((None, "resNFe_v1.01.xsd", zipado(res_nfe(chave(nota)))),)
    return ret_dist("138", ult=ult, maximo=ult, brutos=brutos)


@pytest.mark.parametrize(("ult", "situacao"), [(5, 200), (9, 422)])
async def test_cons_nsu_so_leva_o_pedido_quando_o_ult_nsu_nao_aponta_outro(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, ult, situacao
) -> None:
    """`ultNSU` é o "Último NSU pesquisado" (NT 2014.002 v1.40, B08, p. 6): outro número é de outra consulta."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao.append(_um_sem_nsu(1, ult=ult))

    resposta = await _consultar_v1(cliente, cab, nsu="5")

    assert resposta.status_code == situacao, resposta.text
    assert await _recebidos(cliente, cab) == ([(_n(5), chave(1))] if situacao == 200 else [])


async def test_numero_ja_ocupado_por_outro_conteudo_nao_descarta_o_documento(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """O número deduzido pelo `consNSU` não pode fazer a fila perder o documento que o tem de verdade."""
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    an.distribuicao += [
        _um_sem_nsu(1),  # consNSU 5: o número 5 é deduzido
        _lote((5, 2)),  # a fila traz o 5 verdadeiro
        _lote((5, 2)),
        _um_sem_nsu(3),  # consNSU 5 outra vez, outro documento
    ]
    feitos = []
    for pedido in ({"nsu": "5"}, {"ult_nsu": "4"}, {"ult_nsu": "4"}, {"nsu": "5"}):
        corpo = await _consultar(cliente, cab, **pedido)
        feitos.append((corpo["documentos_gravados"], corpo["documentos_repetidos"]))
        await _passar_as_esperas(sessao_db)

    assert feitos == [(1, 0), (1, 0), (0, 1), (1, 0)]
    assert await _recebidos(cliente, cab) == [
        (_n(0), chave(2)),
        (_n(0), chave(3)),
        (_n(5), chave(1)),
    ]


async def test_cons_nsu_nao_empresta_o_numero_com_um_ilegivel_ao_lado(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    an, cab = v1_nos_dois_ambientes, tenant_pronto["cabecalho"]
    brutos = (
        (None, "resNFe_v1.01.xsd", zipado(res_nfe(chave(1)))),
        (5, "resNFe_v1.01.xsd", "AAAA"),
    )
    an.distribuicao.append(ret_dist("138", ult=0, maximo=0, brutos=brutos))

    resposta = await _consultar_v1(cliente, cab, nsu="5")

    assert resposta.status_code == 422, resposta.text
    assert await _recebidos(cliente, cab) == []
