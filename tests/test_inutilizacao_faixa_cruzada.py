"""A faixa que cruza outra já inutilizada (cStat 256) não é prova de inutilização.

MOC 7.0, Visão Geral, §5.3.5, p. 81: 563 (I07) é o pedido igual, e confirma; 256 (I07a) diz que algum número pertence a uma
faixa anterior, sem dizer qual, e nenhum foi inutilizado agora. Só contam os números cobertos por 102 ou 563.
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, InutilizacaoV2
from app.db.models.invoice import NfeInutilizacao
from app.db.session import obter_sessionmaker
from sqlalchemy import delete, select, update

from tests.contingencia_v2_comum import cai, corpo_em_contingencia, emitir, recusa
from tests.contrato_v2_comum import pedido, resposta_homologacao
from tests.test_inutilizacao_emissao_corrida import SERIE, _estrito, cena, inutiliza
from tests.test_nfe_autorizada_com_alerta import sefaz

__all__ = ["_estrito", "cena", "sefaz"]

VERSOES = pytest.mark.parametrize("versao", ["v1", "v2"])


def _recusada(versao: str, resposta) -> None:
    """A recusa tem a mesma ação nas duas versões; muda só o envelope."""
    dados = resposta.json()
    if versao == "v1":
        assert resposta.status_code == 422, resposta.text
        assert "cStat 256" in dados["detail"]
    else:
        assert (resposta.status_code, dados["estado"]) == (201, "rejeitada"), resposta.text
        assert dados["rejeicao"]["cStat"] == "256" and dados["prova"]["nProt"] is None
    assert "só os números que faltam" in " ".join(dados["proxima_acao"].split())


def _barrada(resposta, codigo: str) -> dict:
    assert resposta.status_code == 409, resposta.text
    dados = resposta.json()
    assert dados["codigo"] == codigo and "nada foi enviado" in dados["detail"]
    return dados


async def _gravar_como_antes(estado: str = "homologada") -> None:
    """A linha e a referência como a versão anterior as deixava depois de um 256."""
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(update(NfeInutilizacao).values(cstat="256"))
        await sessao.execute(update(InutilizacaoV2).values(estado=estado))
        await sessao.commit()


@VERSOES
@pytest.mark.parametrize("repeticao", [False, True], ids=["primeiro-envio", "repeticao"])
async def test_o_256_recusa_solta_a_faixa_e_diz_o_que_pedir(cena, versao, repeticao) -> None:
    ref = {"referencia": uuid.uuid4().hex}
    if repeticao:
        cena.inutilizacao = cai
        assert (await cena.inutilizar(versao, **ref)).status_code == 504
    cena.inutilizacao = inutiliza("256")
    _recusada(versao, await cena.inutilizar(versao, **ref))
    assert await cena.reservas() == []
    vista = await cena.serie()
    assert (vista["inutilizadas"], vista["em_inutilizacao"]) == ([], [])
    assert (await cena.emitir("v2-nfe-1")).status_code == 201
    assert await cena.numeros() == [1], "nenhum número da faixa recusada é pulado"

    # Repetido, o pedido volta à rede: a resposta pode ter mudado.
    antes = cena.inutilizacoes
    _recusada(versao, await cena.inutilizar(versao, inicio=1, fim=2, **ref))
    cena.inutilizacao = inutiliza()
    feita = await cena.inutilizar(versao, **ref)
    assert feita.status_code in (200, 201) and cena.inutilizacoes == antes + 2, feita.text
    if versao == "v2":
        assert (feita.json()["estado"], feita.json()["rejeicao"]) == ("homologada", None)
        assert feita.json()["proxima_acao"] is None
    assert await cena.reservas() == [("1", "2", "102")]


@VERSOES
async def test_a_nota_autorizada_segue_para_a_sefaz_que_a_recusa(cena, versao) -> None:
    """Com protocolo, a nota tem desfecho: quem diz que o número foi usado é o autorizador (241)."""
    assert (await cena.emitir("v2-nfe-1")).json()["estado"] == "autorizado"
    cena.inutilizacao = inutiliza("241")
    recusada = await cena.inutilizar(versao)
    assert "241" in recusada.text and cena.inutilizacoes == 1, recusada.text
    assert await cena.reservas() == []


async def test_a_outra_recusa_nao_ganha_a_orientacao_nem_volta_a_rede(cena) -> None:
    cena.inutilizacao = inutiliza("241")
    ref = {"referencia": uuid.uuid4().hex}
    for _ in range(2):
        dados = (await cena.inutilizar("v2", **ref)).json()
        assert (dados["estado"], dados["proxima_acao"]) == ("rejeitada", None)
    assert cena.inutilizacoes == 1
    recusada = await cena.inutilizar("v1")
    assert recusada.status_code == 422 and "faltam" not in recusada.json()["proxima_acao"]


@pytest.mark.parametrize("refeita_por", ["v1", "v2"])
async def test_a_recusada_com_256_aceita_a_prova_do_pedido_seguinte(cena, refeita_por) -> None:
    """Refeita por ela mesma, sem resposta na primeira vez, ou por outro pedido da mesma faixa."""
    ref = {"referencia": uuid.uuid4().hex}
    cena.inutilizacao = inutiliza("256")
    _recusada("v2", await cena.inutilizar("v2", **ref))
    if refeita_por == "v2":
        cena.inutilizacao = cai
        assert (await cena.inutilizar("v2", **ref)).status_code == 504
    cena.inutilizacao = inutiliza("563")
    if refeita_por == "v1":
        assert (await cena.inutilizar("v1")).status_code == 200
    dados = (await cena.inutilizar("v2", **ref)).json()
    assert (dados["estado"], dados["rejeicao"], dados["proxima_acao"]) == ("homologada", None, None)
    assert cena.inutilizacoes == (3 if refeita_por == "v2" else 2)


async def test_o_256_de_outra_faixa_nao_solta_a_que_esta_sem_resposta(cena) -> None:
    cena.inutilizacao = cai
    assert (await cena.inutilizar("v1")).status_code == 504
    cena.inutilizacao = inutiliza("256", inicial="8", final="9")
    assert (await cena.inutilizar("v1")).status_code == 504
    assert await cena.reservas() == [("1", "2", None)]


@VERSOES
@pytest.mark.parametrize(
    ("inicio", "fim", "faltam"),
    [
        (5, 15, [(11, 15)]),
        (1, 5, [(1, 1)]),
        (1, 25, [(1, 1), (11, 19), (23, 25)]),
        (15, 20, [(15, 19)]),
        (10, 10, []),
        (2, 9, []),
    ],
)
async def test_a_faixa_que_cruza_a_ja_inutilizada_nem_sai(
    cena, versao, inicio, fim, faltam
) -> None:
    for de, ate in ((2, 10), (20, 22)):
        assert (await cena.inutilizar("v2", inicio=de, fim=ate)).status_code == 201
    dados = _barrada(await cena.inutilizar(versao, inicio=inicio, fim=fim), "NUMERO_EM_USO")
    assert [(f["inicio"], f["fim"]) for f in dados["faltam"]] == faltam
    assert ("só os números que faltam" in dados["proxima_acao"]) is bool(faltam)
    assert cena.inutilizacoes == 2 and len(await cena.reservas()) == 2
    for de, ate in faltam:
        assert (await cena.inutilizar(versao, inicio=de, fim=ate)).status_code in (200, 201)


@VERSOES
async def test_a_faixa_que_cruza_a_que_esta_na_rede_ou_sem_resposta_espera(cena, versao) -> None:
    primeira = await cena.segurar("inutilizacao", cena.inutilizar(versao, inicio=2, fim=10))
    dados = _barrada(await cena.inutilizar(versao, inicio=5, fim=15), "IDEMPOTENCIA_EM_ANDAMENTO")
    assert "2 a 10" in dados["detail"] and dados["retryable"] is True
    cena.inutilizacao = cai
    cena.liberar.set()
    assert (await primeira).status_code == 504
    dados = _barrada(await cena.inutilizar(versao, inicio=5, fim=15), "IDEMPOTENCIA_EM_ANDAMENTO")
    assert "repita primeiro" in dados["proxima_acao"] and cena.inutilizacoes == 1
    # Vizinha não é cruzada.
    cena.inutilizacao = inutiliza()
    assert (await cena.inutilizar(versao, inicio=11, fim=15)).status_code in (200, 201)


@VERSOES
async def test_a_que_ja_saiu_pode_ser_repetida_mesmo_cruzando_outra(cena, versao) -> None:
    """Gravada antes desta regra: 1 a 5 sem resposta e 2 a 3 homologada depois. Só a SEFAZ dá o desfecho da primeira."""
    ref = {"referencia": uuid.uuid4().hex}
    cena.inutilizacao = cai
    assert (await cena.inutilizar(versao, inicio=1, fim=5, **ref)).status_code == 504
    async with obter_sessionmaker()() as sessao:
        campos = (await sessao.execute(select(NfeInutilizacao.__table__))).mappings().one()
        copia = {k: v for k, v in campos.items() if k not in ("id", "ambiente")}
        sessao.add(
            NfeInutilizacao(**{**copia, "numero_inicial": "2", "numero_final": "3", "cstat": "102"})
        )
        await sessao.commit()
    cena.inutilizacao = inutiliza("256")
    _recusada(versao, await cena.inutilizar(versao, inicio=1, fim=5, **ref))
    assert await cena.reservas() == [("2", "3", "102")]
    # Solta, a mesma faixa é um pedido novo, e o motor já sabe o que falta.
    dados = _barrada(await cena.inutilizar(versao, inicio=1, fim=5, **ref), "NUMERO_EM_USO")
    assert [(f["inicio"], f["fim"]) for f in dados["faltam"]] == [(1, 1), (4, 5)]


@VERSOES
@pytest.mark.parametrize("estado", ["homologada", "situacao_incerta"])
async def test_a_linha_antiga_com_256_nao_prova_a_faixa(cena, versao, estado) -> None:
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", **ref)).status_code == 201
    await _gravar_como_antes(estado)
    vista = await cena.serie()
    assert (vista["proximo_numero"], vista["inutilizadas"], vista["em_inutilizacao"]) == (1, [], [])
    assert (
        await cena.emitir("v2-nfe-1", numero=3, finalidade_numero="migracao")
    ).status_code == 201
    assert (await cena.serie())["lacunas"] == [{"inicio": 1, "fim": 2}]
    assert await cena.reservas() == [("1", "2", "256")], (
        "a leitura não reescreve o que estava gravado"
    )

    # O mesmo pedido volta à rede como envio novo; o que não sai não deixa a faixa presa.
    cena.inutilizacao = inutiliza("256")
    _recusada(versao, await cena.inutilizar(versao, **ref))
    assert await cena.reservas() == [] and cena.inutilizacoes == 2
    cena.inutilizacao = inutiliza("563")
    assert (await cena.inutilizar(versao, **ref)).status_code in (200, 201)
    assert (await cena.serie())["inutilizadas"] == [{"inicio": 1, "fim": 2}]


async def test_a_homologada_antiga_cuja_linha_outro_pedido_refez_le_a_prova_nova(cena) -> None:
    """O pedido novo apaga a linha do 256, e a referência antiga fica sem ela."""
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", **ref)).status_code == 201
    await _gravar_como_antes()
    assert (await cena.inutilizar("v1")).status_code == 200
    vista = await cena.inutilizar("v2", **ref)
    assert vista.status_code == 201 and vista.json()["estado"] == "homologada", vista.text
    assert cena.inutilizacoes == 2 and len(await cena.reservas()) == 1


async def test_a_incerta_antiga_que_teve_256_nao_escapa_do_cruzamento(cena) -> None:
    """O 256 já foi o desfecho do envio dela: repetir é pedido novo, e o motor sabe o que falta."""
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", inicio=1, fim=5, **ref)).status_code == 201
    await _gravar_como_antes("situacao_incerta")
    assert (await cena.inutilizar("v2", inicio=2, fim=3)).status_code == 201
    dados = _barrada(await cena.inutilizar("v2", inicio=1, fim=5, **ref), "NUMERO_EM_USO")
    assert [(f["inicio"], f["fim"]) for f in dados["faltam"]] == [(1, 1), (4, 5)]
    assert cena.inutilizacoes == 2


async def test_a_referencia_sem_desfecho_ve_a_faixa_provada_por_outra(cena) -> None:
    ref = {"referencia": uuid.uuid4().hex}
    assert (await cena.inutilizar("v2", **ref)).status_code == 201
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(update(InutilizacaoV2).values(estado="situacao_incerta"))
        await sessao.commit()
    vista = await cena.inutilizar("v2", **ref)
    assert vista.json()["estado"] == "homologada" and cena.inutilizacoes == 1


@pytest.mark.parametrize("forma", ["v1-nfe-1", "v2-nfe-1", "v1-nfce-1", "v2-nfce-1"])
@pytest.mark.parametrize("antiga", [False, True], ids=["sem-linha", "linha-antiga-256"])
async def test_a_numeracao_automatica_passa_pelo_numero_inutilizado_por_outro_sistema(
    cena, forma, antiga
) -> None:
    """206: a SEFAZ já tem o número inutilizado, e o motor não sabia. Cada emissão gasta um e segue."""
    modelo = forma.split("-")[1]
    if antiga:
        assert (await cena.inutilizar("v2", modelo)).status_code == 201
        await _gravar_como_antes()
    cena.sefaz.envio = recusa("206")
    for _ in range(2):
        assert (await cena.emitir(forma)).status_code == 201
    cena.sefaz.envio = resposta_homologacao
    feita = await cena.emitir(forma)
    assert feita.status_code == 201 and await cena.numeros() == [1, 2, 3], feita.text
    # Nem lacuna a inutilizar de novo: o destino dos dois é conhecido.
    vista = await cena.serie(modelo)
    assert (vista["proximo_numero"], vista["lacunas"]) == (4, [])


async def test_a_venda_recusada_por_206_sai_com_outro_numero(cena) -> None:
    cena.sefaz.envio = recusa("206")
    corpo = pedido(ambiente="homologacao", serie=SERIE)
    assert (await emitir(cena.cliente, cena.tenant, "nfe", corpo)).json()["estado"] == "rejeitado"
    cena.sefaz.envio = resposta_homologacao
    feita = await cena.emitir("v2-nfe-1", substitui_referencia=corpo["referencia"])
    assert feita.json()["estado"] == "autorizado", feita.text
    assert await cena.numeros() == [1, 2]


@pytest.mark.parametrize("primeiro", ["simulacao", "homologacao"])
async def test_a_faixa_simulada_e_a_real_nao_respondem_uma_pela_outra(cena, primeiro) -> None:
    """A simulação grava o `tpAmb` da homologação, e não prova nada dela."""
    segundo = {"simulacao": "homologacao", "homologacao": "simulacao"}[primeiro]
    for ambiente in (primeiro, segundo):
        feita = await cena.inutilizar("v2", ambiente=ambiente)
        assert feita.json()["estado"] == "homologada", feita.text
        do_simulador = feita.json()["prova"]["xMotivo"].startswith("SIMULACAO")
        assert do_simulador is (ambiente == "simulacao")
    assert cena.inutilizacoes == 1 and len(await cena.reservas()) == 2
    # Cruzada só vale dentro do mesmo mundo.
    assert (await cena.inutilizar("v1", inicio=2, fim=3)).status_code == 409
    vista = await cena.inutilizar("v2", inicio=2, fim=3, ambiente="simulacao")
    assert vista.status_code == 409


@pytest.mark.parametrize("tipo", ["1", "5"])
@pytest.mark.parametrize("nota", ["simulacao", "homologacao"])
async def test_a_nota_em_aberto_so_barra_a_inutilizacao_da_mesma_origem(cena, tipo, nota) -> None:
    """Sem resposta (`1`) ou em contingência (`5`): as duas dividem o `tpAmb` e o contador, não o autorizador."""
    outra = {"simulacao": "homologacao", "homologacao": "simulacao"}[nota]
    cena.sefaz.envio = cai
    feita = await cena.emitir(f"v2-nfe-{tipo}")
    assert feita.status_code == (504 if tipo == "1" else 201), feita.text
    # O simulador sempre responde: a nota sem desfecho dele é a mesma, com a origem trocada.
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(update(DocumentoV2).values(ambiente=nota))
        await sessao.commit()
    _barrada(await cena.inutilizar("v2", ambiente=nota), "NUMERO_EM_USO")
    passa = await cena.inutilizar("v2", ambiente=outra)
    assert (passa.status_code, passa.json()["estado"]) == (201, "homologada"), passa.text


@pytest.mark.parametrize("nota", ["simulacao", "homologacao"])
@pytest.mark.parametrize("rota", ["transmitir", "epec"])
async def test_a_faixa_em_aberto_so_barra_o_envio_da_mesma_origem(cena, rota, nota) -> None:
    """A FS-DA e o EPEC que ainda vão sair, com o número numa faixa sem desfecho de cada origem."""
    corpo = corpo_em_contingencia(
        "nfe", "5" if rota == "transmitir" else "4", ambiente=nota, serie=SERIE
    )
    feita = await emitir(cena.cliente, cena.tenant, "nfe", corpo)
    assert feita.status_code == 201, feita.text
    # A faixa dos números 5 e 6, sem resposta, passa a ser a do número da nota.
    cena.inutilizacao = cai
    assert (await cena.inutilizar("v2", inicio=5, fim=6)).status_code == 504

    async def faixa(simulada: bool) -> None:
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeInutilizacao).values(
                    numero_inicial="1", numero_final="2", simulada=simulada
                )
            )
            if rota == "epec":
                sem_registro = {"epec_protocolo": None, "epec_registrado_em": None}
                await sessao.execute(update(DocumentoContingencia).values(**sem_registro))
            await sessao.commit()

    async def enviar():
        return await cena.cliente.post(
            f"/v1/contingencia/{feita.json()['chave']}/{rota}", headers=cena.tenant["cabecalho"]
        )

    await faixa(simulada=nota == "simulacao")
    _barrada(await enviar(), "NUMERO_EM_USO")
    await faixa(simulada=nota != "simulacao")
    passa = await enviar()
    assert passa.status_code == 200, passa.text


@pytest.mark.parametrize("cstat", ["102", "241"])
async def test_a_homologada_antiga_com_a_resposta_do_simulador_volta_a_rede(cena, cstat) -> None:
    """A versão anterior ligava a referência real à linha da simulação."""
    simulada, real = ({"referencia": uuid.uuid4().hex} for _ in range(2))
    assert (await cena.inutilizar("v2", ambiente="simulacao", **simulada)).status_code == 201
    assert (await cena.inutilizar("v2", **real)).status_code == 201
    async with obter_sessionmaker()() as sessao:
        falsa = select(NfeInutilizacao.id).where(NfeInutilizacao.simulada).scalar_subquery()
        await sessao.execute(update(InutilizacaoV2).values(nfe_inutilizacao_id=falsa))
        await sessao.execute(delete(NfeInutilizacao).where(~NfeInutilizacao.simulada))
        await sessao.commit()
    cena.inutilizacao = inutiliza(cstat)
    feita = await cena.inutilizar("v2", **real)
    assert feita.status_code == 201 and cena.inutilizacoes == 2, feita.text
    assert feita.json()["estado"] == ("homologada" if cstat == "102" else "rejeitada")
    assert not (feita.json()["prova"]["xMotivo"] or "").startswith("SIMULACAO")
    repetida = await cena.inutilizar("v2", ambiente="simulacao", **simulada)
    assert repetida.status_code == 200 and cena.inutilizacoes == 2
