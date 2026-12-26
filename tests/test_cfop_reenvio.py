"""O CFOP que deixa de valer recusa a emissão nova e não toca o documento que já existe.

Depois da emissão autorizada, a tabela passa a recusar todo CFOP. A repetição do mesmo pedido (mesma `Idempotency-Key`
ou, nas rotas de transporte do v1, mesma chave de acesso) e a consulta devolvem o documento, sem novo envio; o pedido
novo é 422 sem envio. O segundo caso também prova, pela rota, que cada modelo recusa pela função única.
"""

from __future__ import annotations

from collections import Counter

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.tax import cfop

from tests import contrato_v2_comum, nf3e_comum
from tests import contrato_v2_transportes_comum as transportes_v2
from tests.contrato_v2_transportes_comum import preparar
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.idempotencia_comum import com_chave
from tests.nfe_comum import autorizar_enviado
from tests.test_nf3e_contrato_v2 import _corpo as corpo_nf3e
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_transportes_repeticao import GERAR, ROTAS, _preparar

SERVICOS = [d for d in DOCUMENTOS if d.slug != "nfag"]  # a NFAg não leva CFOP
TRANSPORTES_V1 = ("cte", "cte-os", "cte-simplificado")
TRANSPORTES_V2 = ("cte", "cteos", "cte-simplificado")


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
def nenhum_cfop_vale(monkeypatch):
    def aplicar() -> None:
        monkeypatch.setattr(cfop, "recusa", lambda codigo, *a, **k: f"CFOP {codigo} revogado")

    return aplicar


async def _prova(
    cliente, cab, caminho, corpo, aplicar, *, consulta, novo, envios, codigo="REGRA_LEIAUTE"
) -> None:
    """Emite, tira a validade dos CFOPs, repete, consulta e tenta um pedido novo (`novo`: caminho, corpo, cabeçalho)."""
    primeira = await cliente.post(caminho, json=corpo, headers=cab)
    assert primeira.status_code in (200, 201), primeira.text
    antes = envios()
    aplicar()

    repetida = await cliente.post(caminho, json=corpo, headers=cab)
    assert repetida.status_code in (200, 201), repetida.text
    assert (repetida.json()["chave"], envios()) == (primeira.json()["chave"], antes)
    if consulta is not None:
        lida = await cliente.get(consulta(primeira.json()["chave"]), headers=cab)
        assert lida.status_code == 200, lida.text

    caminho_novo, corpo_novo, cab_novo = novo
    recusada = await cliente.post(caminho_novo, json=corpo_novo, headers=cab_novo)
    assert recusada.status_code == 422 and "revogado" in recusada.text, recusada.text
    assert recusada.json().get("codigo") == codigo
    assert envios() == antes


@pytest.fixture
def envios(transporte_falso) -> Counter:
    """Conta o que chega ao autorizador da NF-e, que autoriza a chave recebida."""
    contados: Counter = Counter()

    async def contado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        contados["documento"] += 1
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = contado
    return contados


async def test_nfe_v1(cliente, tenant_pronto, envios, nenhum_cfop_vale) -> None:
    cab = tenant_pronto["cabecalho"]
    await _prova(
        cliente,
        com_chave(cab, "venda-cfop-0001"),
        "/v1/nfe/emitir",
        PEDIDO,
        nenhum_cfop_vale,
        consulta=lambda _chave: "/v1/nfe/documentos",
        novo=("/v1/nfe/emitir", PEDIDO, com_chave(cab)),
        codigo="PEDIDO_INVALIDO",
        envios=lambda: envios["documento"],
    )


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nfe_e_nfce_v2(cliente, tenant_pronto, envios, nenhum_cfop_vale, modelo) -> None:
    montar = contrato_v2_comum.pedido if modelo == "nfe" else contrato_v2_comum.pedido_nfce
    corpo, novo = montar(), montar()
    base, caminho = tenant_pronto["cabecalho"], f"/v2/{modelo}/documentos"
    await _prova(
        cliente,
        contrato_v2_comum.cabecalho(base, corpo),
        caminho,
        corpo,
        nenhum_cfop_vale,
        consulta=lambda _chave: f"{caminho}/{corpo['referencia']}",
        novo=(caminho, novo, contrato_v2_comum.cabecalho(base, novo)),
        envios=lambda: envios["documento"],
    )


@pytest.mark.parametrize("nome", TRANSPORTES_V1)
async def test_transportes_v1(
    cliente, tenant_pronto, sessao_db, transporte_falso, nenhum_cfop_vale, nome
) -> None:
    rota, cab = ROTAS[nome], tenant_pronto["cabecalho"]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    caminho_novo, novo = GERAR[nome]
    await _prova(
        cliente,
        com_chave(cab, "venda-cfop-0001"),  # só o Simplificado exige
        rota.caminho,
        rota.corpo(),
        nenhum_cfop_vale,
        consulta=(lambda chave: f"/v1/transportes/cte-os/{chave}") if nome == "cte-os" else None,
        novo=(caminho_novo, novo(), com_chave(cab)),
        codigo="REGRA_LEIAUTE" if nome == "cte-os" else None,  # nas outras, 422 só com o texto
        envios=lambda: autorizador.chamadas,
    )


@pytest.mark.parametrize("modelo", TRANSPORTES_V2)
async def test_transportes_v2(
    cliente, tenant_pronto, sessao_db, transporte_falso, nenhum_cfop_vale, modelo
) -> None:
    autorizador = await preparar(sessao_db, transporte_falso)
    corpo, novo = transportes_v2.pedido(modelo), transportes_v2.pedido(modelo)
    caminho = f"/v2/{modelo}/documentos"
    await _prova(
        cliente,
        transportes_v2.cab(tenant_pronto, corpo),
        caminho,
        corpo,
        nenhum_cfop_vale,
        consulta=lambda _chave: f"{caminho}/{corpo['referencia']}",
        novo=(caminho, novo, transportes_v2.cab(tenant_pronto, novo)),
        codigo="REGRA_LEIAUTE" if modelo == "cteos" else "PEDIDO_INVALIDO",
        envios=lambda: autorizador.envios.total(),
    )


@pytest.mark.parametrize("versao", ["v1", "v2"])
@pytest.mark.parametrize("doc", SERVICOS, ids=[d.slug for d in SERVICOS])
async def test_nfcom_e_nfgas(
    cliente, sessao_db, transporte_falso, nenhum_cfop_vale, doc, versao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    enviados: list[bytes] = []

    def recepcao(corpo: bytes) -> bytes:
        enviados.append(corpo)
        return doc.autoriza(corpo)

    doc.autorizador(transporte_falso, recepcao=recepcao)
    base = tenant["cabecalho"]
    if versao == "v1":
        caminho, corpo, novo = f"/v1/{doc.slug}/emitir", doc.corpo_v1(), doc.corpo_v1()
        cab, cab_novo = com_chave(base, "venda-cfop-0001"), com_chave(base)
    else:
        caminho, corpo, novo = f"/v2/{doc.slug}/documentos", doc.pedido_v2(), doc.pedido_v2()
        cab, cab_novo = (com_chave(base, c["referencia"]) for c in (corpo, novo))
    await _prova(
        cliente,
        cab,
        caminho,
        corpo,
        nenhum_cfop_vale,
        consulta=lambda chave: (
            f"/v1/{doc.slug}/{chave}" if versao == "v1" else f"{caminho}/{corpo['referencia']}"
        ),
        novo=(caminho, novo, cab_novo),
        envios=lambda: len(enviados),
    )


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_nf3e(cliente, tenant_pronto, sessao_db, app_teste, nenhum_cfop_vale, versao) -> None:
    sessao_db.add_all(nf3e_comum.endpoints())
    await sessao_db.commit()
    falso = nf3e_comum.AutorizadorFalso(recepcao=lambda chave: nf3e_comum.ret_nf3e(chave))
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    base = tenant_pronto["cabecalho"]
    if versao == "v1":
        caminho, corpo, novo = "/v1/nf3e/emitir", nf3e_comum.pedido(), nf3e_comum.pedido()
        cab, cab_novo = com_chave(base, "venda-cfop-0001"), com_chave(base)
    else:
        caminho, corpo, novo = "/v2/nf3e/documentos", corpo_nf3e(), corpo_nf3e()
        cab, cab_novo = (com_chave(base, c["referencia"]) for c in (corpo, novo))
    await _prova(
        cliente,
        cab,
        caminho,
        corpo,
        nenhum_cfop_vale,
        consulta=lambda chave: (
            f"/v1/nf3e/{chave}" if versao == "v1" else f"{caminho}/{corpo['referencia']}"
        ),
        novo=(caminho, novo, cab_novo),
        envios=lambda: len(falso.servicos()),
    )
