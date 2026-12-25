"""ONB-023: a sequência é do emitente, do modelo, da série e do ambiente, pela rota de cada modelo.

Antes, duas filiais do tenant dividiam o contador, e simulação e homologação consumiam número da produção.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.contrato_v2 import numeracao as numeracao_v2
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade, NumeracaoNFe
from app.db.session import obter_sessionmaker
from app.nfe import numeracao
from app.nfe.base import CNF_PROIBIDOS, sortear_cnf
from sqlalchemy import func, select, text

from tests import contrato_v2_transportes_comum as transportes
from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import (
    TransporteDerivaChave,
    _autorizada,
    _tenant,
    certificado,  # noqa: F401 - fixture
)
from tests.test_nfe_emissao_servico import _emitir as emitir_no_servico

MATRIZ = "11222333000181"
FILIAL = "11222333000262"
TRANSPORTES = ("cte", "cteos", "cte-simplificado", "mdfe")


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _pedir(cliente, tenant, modelo: str, cnpj: str, **extra):
    if modelo in TRANSPORTES:
        corpo = transportes.pedido(modelo, **extra)
        # O transporte só assina com o A1 do próprio estabelecimento: cada filial envia o seu.
        enviado = await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(cnpj=cnpj), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=tenant["cabecalho"],
        )
        assert enviado.status_code in (200, 201), enviado.text
    else:
        corpo = (pedido_nfce if modelo == "nfce" else pedido)(**extra)
    corpo["emitente"] = {**corpo["emitente"], "cnpj": cnpj}
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


@pytest.mark.parametrize("modelo", ["nfe", "nfce", *TRANSPORTES])
async def test_onb_023_cada_filial_tem_a_sua_sequencia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    if modelo in TRANSPORTES:
        await transportes.preparar(sessao_db, transporte_falso)
    numeros = [
        (await _pedir(cliente, tenant_pronto, modelo, cnpj))["numero"]
        for cnpj in (MATRIZ, FILIAL, FILIAL, MATRIZ)
    ]
    assert numeros == [1, 1, 2, 2]
    assert await sessao_db.scalar(select(func.count()).select_from(NumeracaoNFe)) == 0


@pytest.mark.parametrize("modelo", ["nfe", "cte"])
async def test_onb_022_023_numero_de_uma_rejeitada_nao_passa_para_outra_filial(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    extra = {"cenario_simulacao": "rejeitar"} if modelo == "nfe" else {}
    if modelo == "cte":
        sefaz = await transportes.preparar(sessao_db, transporte_falso)
    await _pedir(cliente, tenant_pronto, modelo, FILIAL)
    if modelo == "cte":
        sefaz.cstat, sefaz.com_protocolo = "203", False
    rejeitada = await _pedir(cliente, tenant_pronto, modelo, FILIAL, **extra)
    assert (rejeitada["estado"], rejeitada["numero"]) == ("rejeitado", 2)
    if modelo == "cte":
        sefaz.cstat, sefaz.com_protocolo = "100", True

    da_matriz = await _pedir(
        cliente, tenant_pronto, modelo, MATRIZ, substitui_referencia=rejeitada["referencia"]
    )
    assert da_matriz["numero"] == 1


async def test_onb_023_homologacao_nao_consome_numero_da_producao_nem_repete_chave(
    sessao_db,
    certificado,  # noqa: F811 - fixture
) -> None:
    tenant = await _tenant(sessao_db)
    emitidos = [
        await emitir_no_servico(
            sessao_db, tenant, certificado, TransporteDerivaChave(_autorizada), ambiente=ambiente
        )
        for ambiente in (
            AmbienteFiscal.HOMOLOGACAO,
            AmbienteFiscal.HOMOLOGACAO,
            AmbienteFiscal.PRODUCAO,
        )
    ]
    assert [e.numero for e in emitidos] == [1, 2, 1]
    assert len({e.chave for e in emitidos}) == 3
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 3


async def test_onb_023_concorrencia_entre_filiais_e_ambientes_nao_repete_nem_pula(
    sessao_db,
) -> None:
    tenant = await _tenant(sessao_db)
    fabrica = obter_sessionmaker()
    identidades = [(c, a) for c in (MATRIZ, FILIAL) for a in ("1", "2")]
    # Uma delas já tinha contador, carregado pela migration: segue dali.
    sessao_db.add(
        NumeracaoIdentidade(
            tenant_id=tenant,
            cnpj_emitente=FILIAL,
            modelo=55,
            serie=1,
            ambiente="1",
            proximo_numero=100,
        )
    )
    await sessao_db.commit()

    async def reservar(emitente: str, ambiente: str) -> tuple[str, str, int]:
        async with fabrica() as sessao:
            numero = await numeracao.reservar(sessao, tenant, emitente=emitente, ambiente=ambiente)
            await sessao.commit()
            return emitente, ambiente, numero

    reservas = await asyncio.gather(*(reservar(*i) for i in identidades for _ in range(6)))
    for emitente, ambiente in identidades:
        inicio = 100 if (emitente, ambiente) == (FILIAL, "1") else 1
        numeros = sorted(n for e, a, n in reservas if (e, a) == (emitente, ambiente))
        assert numeros == list(range(inicio, inicio + 6))


async def test_onb_023_fixar_o_numero_vale_so_para_a_sequencia_do_emitente(
    cliente, tenant_pronto, sessao_db
) -> None:
    """Migração de outro emissor: a matriz fixa 900; a filial não pula, e o número fixado é de cada uma."""
    fixar = {"numero": 900, "finalidade_numero": "migracao"}
    assert (await _pedir(cliente, tenant_pronto, "nfe", MATRIZ, **fixar))["numero"] == 900
    assert (await _pedir(cliente, tenant_pronto, "nfe", FILIAL))["numero"] == 1
    assert (await _pedir(cliente, tenant_pronto, "nfe", MATRIZ))["numero"] == 901
    assert (await _pedir(cliente, tenant_pronto, "nfe", FILIAL, **fixar))["numero"] == 900

    repetido = pedido(**fixar)
    repetido["emitente"] = {**repetido["emitente"], "cnpj": FILIAL}
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=repetido, headers=cabecalho(tenant_pronto["cabecalho"], repetido)
    )
    assert resposta.status_code == 409 and resposta.json()["codigo"] == "NUMERO_EM_USO"

    simultaneas = await asyncio.gather(
        _pedir(cliente, tenant_pronto, "nfe", FILIAL, numero=950, finalidade_numero="migracao"),
        *(_pedir(cliente, tenant_pronto, "nfe", FILIAL) for _ in range(3)),
    )
    numeros = [d["numero"] for d in simultaneas]
    assert len(set(numeros)) == 4 and 950 in numeros
    proximo = await numeracao.proximo(
        sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]), emitente=FILIAL, ambiente="2"
    )
    assert proximo == max(numeros) + 1


async def test_onb_023_series_diz_de_quem_e_a_sequencia(cliente, tenant_pronto, sessao_db) -> None:
    cab = tenant_pronto["cabecalho"]

    async def serie(**consulta: str):
        return await cliente.get("/v2/nfe/series/1", params=consulta, headers=cab)

    vazia = (await serie()).json()
    assert (vazia["emitente"], vazia["tp_amb"], vazia["proximo_numero"]) == (None, None, 1)
    await _pedir(cliente, tenant_pronto, "nfe", MATRIZ)
    unica = (await serie()).json()
    assert (unica["emitente"], unica["tp_amb"], unica["proximo_numero"]) == (MATRIZ, "2", 2)

    for cenario in ("rejeitar", "autorizar"):
        await _pedir(cliente, tenant_pronto, "nfe", FILIAL, cenario_simulacao=cenario)
    ambigua = await serie()
    assert ambigua.status_code == 422, ambigua.text
    assert {(d["cnpj"], d["tp_amb"]) for d in ambigua.json()["detalhes"]} == {
        (MATRIZ, "2"),
        (FILIAL, "2"),
    }
    da_filial = (await serie(cnpj=FILIAL)).json()
    assert (da_filial["proximo_numero"], da_filial["ultimo_autorizado"]) == (3, 2)
    assert da_filial["lacunas"] == [{"inicio": 1, "fim": 1}]
    producao = (await serie(cnpj=FILIAL, ambiente="producao")).json()
    assert (producao["proximo_numero"], producao["lacunas"]) == (1, [])
    assert producao["ultimo_autorizado"] is None


async def test_onb_023_series_so_com_um_filtro_nao_mostra_o_que_e_de_outro(
    cliente, tenant_pronto, sessao_db
) -> None:
    """A filial sem uso, ou o ambiente sem uso, não recebe os números nem as inutilizações da matriz."""
    cab = tenant_pronto["cabecalho"]
    await _pedir(cliente, tenant_pronto, "nfe", MATRIZ)
    sessao_db.add(
        NfeInutilizacao(
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            cuf="52",
            ano="26",
            cnpj=MATRIZ,
            modelo="55",
            serie="1",
            numero_inicial="5",
            numero_final="6",
            justificativa="numeracao pulada por erro",
            cstat="102",
            xml_pedido="<inutNFe><tpAmb>2</tpAmb></inutNFe>",
        )
    )
    await sessao_db.commit()

    async def serie(**consulta: str):
        resposta = await cliente.get("/v2/nfe/series/1", params=consulta, headers=cab)
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    da_matriz = await serie(cnpj=MATRIZ)
    assert (da_matriz["ultimo_autorizado"], da_matriz["proximo_numero"]) == (1, 2)
    assert da_matriz["inutilizadas"] == [{"inicio": 5, "fim": 6}]
    for consulta in ({"cnpj": FILIAL}, {"ambiente": "producao"}):
        de_ninguem = await serie(**consulta)
        assert de_ninguem["proximo_numero"] == 1, consulta
        assert de_ninguem["ultimo_autorizado"] is None, consulta
        assert de_ninguem["inutilizadas"] == de_ninguem["lacunas"] == [], consulta


async def test_onb_023_series_so_com_o_cnpj_parte_do_piso_como_a_reserva(
    cliente, tenant_pronto, sessao_db
) -> None:
    tenant = uuid.UUID(tenant_pronto["tenant"]["id"])
    # O gatilho da 0076 recusa a escrita do serviço antigo: o piso é gravado como a migration o deixou.
    await sessao_db.execute(text("SET LOCAL session_replication_role = replica"))
    sessao_db.add(NumeracaoNFe(tenant_id=tenant, modelo=55, serie=1, proximo_numero=40, piso=40))
    await sessao_db.commit()
    for consulta in ({}, {"cnpj": FILIAL}, {"cnpj": FILIAL, "ambiente": "homologacao"}):
        resposta = await cliente.get(
            "/v2/nfe/series/1", params=consulta, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.json()["proximo_numero"] == 40, (consulta, resposta.text)
    assert (await _pedir(cliente, tenant_pronto, "nfe", FILIAL))["numero"] == 40


def test_codigo_numerico_da_chave_foge_dos_recusados_pela_b03_10() -> None:
    """NT 2019.001 v1.70, B03-10 (897): nem sequência proibida, nem igual ao número da nota."""
    sorteios = iter([0, 11111111, 12345678, 1234567, 77, 4321])
    assert sortear_cnf(77, sortear=lambda _: next(sorteios)) == "00004321"
    assert len(CNF_PROIBIDOS) == 20 and all(len(c) == 8 for c in CNF_PROIBIDOS)
    assert len({sortear_cnf(1) for _ in range(50)}) > 45


@pytest.mark.parametrize(
    ("ambiente", "tp_amb", "numero"),
    [
        ("homologacao", "2", 7),
        ("simulacao", "2", 7),
        ("homologacao", "1", None),
        ("producao", "2", None),
    ],
)
async def test_onb_022_023_numero_rejeitado_so_volta_no_mesmo_ambiente(
    sessao_db, ambiente, tp_amb, numero
) -> None:
    """A produção do `/v2` ainda não transmite: a regra é provada na função que decide o reaproveitamento."""
    anterior = DocumentoV2(
        tenant_id=uuid.uuid4(), modelo="nfe", referencia="r" * 32, ambiente=ambiente
    )
    documento = FiscalDocument(
        numero="7", serie="1", chave=f"522612{MATRIZ}55001000000007100000007" + "0"
    )
    assert (
        await numeracao_v2.numero_reaproveitavel(
            sessao_db,
            anterior=anterior,
            documento_anterior=documento,
            emitente=MATRIZ,
            tp_amb=tp_amb,
            serie=1,
        )
        == numero
    )
