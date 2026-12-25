"""`/v1/nfe/dfe`: o NSU é do interessado e do ambiente, não do tenant (ONB-221).

O `/v1` consulta pelo CNPJ do A1 **ativo**: o mesmo tenant passa a outro CNPJ quando envia outro certificado. Antes da
migration 0088, `dfe_documentos` era única por `(tenant_id, nsu)` e o controle, um só: o documento de outro CNPJ ou
ambiente com o mesmo NSU contava como repetido e não era gravado.
"""

from __future__ import annotations

import asyncio

from app.db.models.invoice import DfeControle, DfeDocumento
from app.db.models.tenant import TenantCertificate
from sqlalchemy import select, update

from tests.recebidos_comum import chave, res_nfe, ret_dist
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_onb_distribuicao_estados import _estragar, _producao, v1_nos_dois_ambientes
from tests.test_onb_plataforma import _consultar_v1, _envelhecer_v1, _passar_as_esperas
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
    while not preso.chamadas:
        await asyncio.sleep(0.01)
    await _trocar_de_cnpj(cliente, cab, OUTRO_CNPJ)
    segunda = await _consultar(cliente, cab, ult_nsu="4")
    preso.liberar.set()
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
