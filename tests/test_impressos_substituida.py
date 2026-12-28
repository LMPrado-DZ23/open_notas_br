"""O impresso da original depois que a substituta é autorizada, em todo modelo que aceita substituição.

A substituta sai pela rota de emissão, com PostgreSQL real e autorizador falso; nenhuma linha é escrita à mão, salvo onde
o teste diz. No BP-e a substituição não é emitida por este motor, e a marca vem do evento (`test_impressos_situacao.py`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from app.api.v1 import nfe_emissao, transportes_consulta
from app.core import resiliencia
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.situacao import SUBSTITUIVEIS, situacao_do_documento
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select, text

from tests.contrato_v2_transportes_comum import (
    JUSTIFICATIVA,
    emitir,
    ler,
    pedir,
    preparar,
)
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.idempotencia_comum import com_chave
from tests.nf3e_comum import AutorizadorFalso, ret_nf3e
from tests.nf3e_comum import endpoints as endpoints_nf3e
from tests.recebidos_cte_comum import proc_evento
from tests.test_contrato_v2_tags_rotas import novo
from tests.test_dfe_servicos_fisco import _autorizada as emitir_do_nucleo
from tests.test_dfe_servicos_fisco import _substituta as substituta_do_nucleo
from tests.test_impressos_situacao import _marca
from tests.test_nf3e_rotas_v1 import _emitir as emitir_nf3e
from tests.test_nf3e_rotas_v1 import _tenant as tenant_nf3e

Emitir = Callable[[str | None], Awaitable[tuple[str, str]]]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


def _do_transporte(modelo: str, substituida: str | None) -> dict[str, Any]:
    corpo = novo(modelo)
    if substituida is None:
        return corpo
    documento = corpo["documento"]
    grupo = documento if modelo == "cte-simplificado" else documento["infCTeNorm"]
    documento["ide"]["tpCTe"] = "6" if modelo == "cte-simplificado" else "3"
    grupo["infCteSub"] = {"chCte": substituida}
    return corpo


NUCLEO = {doc.slug: doc for doc in DOCUMENTOS}
#: Modelo do teste → tipo gravado. `test_todo_modelo_substituivel_esta_aqui` prende a lista à do código.
MODELOS = {
    "cte": TipoDocumento.CTE,
    "cteos": TipoDocumento.CTE_OS,
    "cte-simplificado": TipoDocumento.CTE,
    "nfcom": TipoDocumento.NFCOM,
    "nfag": TipoDocumento.NFAG,
    "nfgas": TipoDocumento.NFGAS,
    "nf3e": TipoDocumento.NF3E,
}


@pytest.fixture
async def cena(
    request, cliente, sessao_db, app_teste, transporte_falso, tenant_pronto
) -> tuple[Emitir, dict]:
    """Emissão autorizada pela rota do modelo: `await emitir(chave substituída ou None)` → `(chave, rota do PDF)`."""
    modelo = request.param
    if modelo in NUCLEO:
        doc = NUCLEO[modelo]
        tenant = await doc.tenant(cliente, sessao_db)

        async def do_nucleo(substituida: str | None) -> tuple[str, str]:
            if substituida is None:
                chave = await emitir_do_nucleo(cliente, tenant, transporte_falso, doc)
            else:
                corpo = {**doc.corpo_v1(), "documento": substituta_do_nucleo(doc, substituida)}
                resposta = await cliente.post(
                    f"/v1/{modelo}/emitir", json=corpo, headers=com_chave(tenant["cabecalho"])
                )
                assert resposta.json()["autorizado"] is True, resposta.text
                chave = resposta.json()["chave"]
            return chave, f"/v1/{modelo}/{chave}/{doc.perfil.formato_pdf}"

        return do_nucleo, tenant
    if modelo == "nf3e":
        sessao_db.add_all(endpoints_nf3e())
        await sessao_db.commit()
        tenant = await tenant_nf3e(cliente, sessao_db, "nf3e-a")
        falso = AutorizadorFalso(recepcao=lambda chave: ret_nf3e(chave))
        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso

        async def da_nf3e(substituida: str | None) -> tuple[str, str]:
            extra = (
                {"finNF3e": "2", "gSub": {"chNF3e": substituida, "motSub": "01"}}
                if substituida
                else {}
            )
            resposta = await emitir_nf3e(cliente, tenant, **extra)
            assert resposta.status_code == 201, resposta.text
            chave = resposta.json()["chave"]
            return chave, f"/v1/nf3e/{chave}/pdf"

        return da_nf3e, tenant
    tenant = tenant_pronto
    await preparar(sessao_db, transporte_falso)

    async def do_transporte(substituida: str | None) -> tuple[str, str]:
        corpo = _do_transporte(modelo, substituida)
        resposta = await emitir(cliente, tenant, modelo, corpo)
        assert resposta.json().get("estado") == "autorizado", resposta.text
        return resposta.json()["chave"], f"/v2/{modelo}/documentos/{corpo['referencia']}/pdf"

    return do_transporte, tenant


def _por_modelo(*modelos: str) -> Any:
    return pytest.mark.parametrize(
        "cena", modelos or MODELOS, indirect=True, ids=list(modelos or MODELOS)
    )


async def _gravar(chave: str, **campos: Any) -> None:
    async with obter_sessionmaker()() as sessao:
        documento = (
            await sessao.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
        ).one()
        for campo, valor in campos.items():
            setattr(documento, campo, valor)
        await sessao.commit()


def test_todo_modelo_substituivel_esta_aqui() -> None:
    assert set(MODELOS.values()) == SUBSTITUIVEIS


@_por_modelo()
async def test_original_sai_substituida_quando_a_substituta_e_autorizada(cliente, cena) -> None:
    emitir_pela_rota, tenant = cena
    original, pdf = await emitir_pela_rota(None)
    antes = await cliente.get(pdf, headers=tenant["cabecalho"])
    assert antes.status_code == 200 and _marca(antes.content) == ""

    _, pdf_da_substituta = await emitir_pela_rota(original)

    depois = await cliente.get(pdf, headers=tenant["cabecalho"])
    assert _marca(depois.content) == "SUBSTITUÍDA"
    assert depois.headers.get("ETag") != antes.headers.get("ETag") or pdf.startswith("/v1")
    da_substituta = await cliente.get(pdf_da_substituta, headers=tenant["cabecalho"])
    assert _marca(da_substituta.content) == ""


@pytest.mark.parametrize(
    ("campos", "marca"),
    [
        ({"xml_autorizado": None}, ""),
        ({"ambiente": AmbienteFiscal.PRODUCAO}, ""),
        ({"codigo_status": "CANCELADA"}, "SITUAÇÃO A CONFIRMAR"),
        ({"resposta_bruta": {"consulta_encerrada": "101"}}, "SITUAÇÃO A CONFIRMAR"),
    ],
    ids=["não autorizada", "outro ambiente", "marcada como cancelada", "encerrada na consulta"],
)
@_por_modelo("cte")
async def test_substituta_que_nao_vale_nao_substitui(cliente, cena, campos, marca) -> None:
    emitir_pela_rota, tenant = cena
    original, pdf = await emitir_pela_rota(None)
    substituta, _ = await emitir_pela_rota(original)
    await _gravar(substituta, **campos)
    assert _marca((await cliente.get(pdf, headers=tenant["cabecalho"])).content) == marca


@_por_modelo("cte")
async def test_substituta_de_outra_empresa_nao_marca(cliente, cena) -> None:
    from tests.nfe_comum import tenant_com_escopo

    outro = await tenant_com_escopo(cliente)
    emitir_pela_rota, tenant = cena
    original, pdf = await emitir_pela_rota(None)
    substituta, _ = await emitir_pela_rota(original)
    await _gravar(substituta, tenant_id=uuid.UUID(outro["tenant"]["id"]))
    assert _marca((await cliente.get(pdf, headers=tenant["cabecalho"])).content) == ""


@_por_modelo("cte")
async def test_modelo_sem_fonte_de_substituicao_nao_procura_substituta(cliente, cena) -> None:
    """Fora de `SUBSTITUIVEIS` não há regra oficial citada: a mesma referência não marca."""
    emitir_pela_rota, _ = cena
    original, _ = await emitir_pela_rota(None)
    await emitir_pela_rota(original)
    await _gravar(original, tipo_documento=TipoDocumento.MDFE)
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == original)
        )
        assert await situacao_do_documento(sessao, documento) is SituacaoImpressa.VIGENTE


async def test_a_busca_da_substituta_usa_o_indice(sessao_db, tenant_pronto) -> None:
    """Custo limitado: com milhares de documentos da empresa, o plano só visita a linha da substituta."""
    procurada = "35261211222333000181570010000000011000000017"
    xml = "'<CTe>' || repeat('x', 2000) || '<infCteSub><chCte>' || chave || '</chCte></infCteSub></CTe>'"
    await sessao_db.execute(
        text(
            "INSERT INTO fiscal_documents (id, tenant_id, tipo_documento, chave, xml_assinado, xml_autorizado) "
            f"SELECT gen_random_uuid(), :tenant, 'cte', 'S' || n, {xml}, '<p/>' FROM (SELECT n, "
            "CASE WHEN n = 7 THEN :procurada ELSE lpad(n::text, 44, '1') END AS chave "
            "FROM generate_series(1, 3000) n) AS s"
        ),
        {"tenant": uuid.UUID(tenant_pronto["tenant"]["id"]), "procurada": procurada},
    )
    await sessao_db.execute(text("ANALYZE fiscal_documents"))
    from app.db.models.invoice import CHAVE_SUBSTITUIDA

    # `prepare` com o plano genérico: é o que o driver usa depois de repetir a consulta.
    await sessao_db.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
    sql = f"SELECT id FROM fiscal_documents WHERE tenant_id = $1 AND {CHAVE_SUBSTITUIDA} = $2"
    await sessao_db.execute(text(f"PREPARE busca (uuid, text) AS {sql}"))
    plano = await sessao_db.scalar(
        text(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) EXECUTE busca "
            f"('{tenant_pronto['tenant']['id']}', '{procurada}')"
        )
    )
    await sessao_db.execute(text("DEALLOCATE busca"))
    no = plano[0]["Plan"]
    assert "ix_fiscal_documents_chave_substituida" in str(no), no
    assert no["Actual Rows"] == 1
    assert no["Shared Hit Blocks"] + no["Shared Read Blocks"] < 20


# --------------------------------------------------------------------------- 240140 na consulta do CT-e


@pytest.fixture
def consulta_do_cte(app_teste, transporte_falso) -> dict[str, Any]:
    """`GET /v1/transportes/consulta` pelo mesmo autorizador falso da emissão, com o evento que o teste acrescenta."""
    estado: dict[str, Any] = {"evento": None}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            resposta = etree.fromstring(
                await transporte_falso["impl"](url=url, corpo=corpo, timeout_s=timeout_s)
            )
            if estado["evento"] is not None:
                raiz = next(n for n in resposta.iter() if "retConsSit" in str(n.tag))
                involucro = etree.SubElement(
                    raiz, "{http://www.portalfiscal.inf.br/cte}procEventoCTe", versao="4.00"
                )
                involucro.append(etree.fromstring(estado["evento"]))
            return etree.tostring(resposta)

    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = Duble
    yield estado
    app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)


async def _consultar(cliente, tenant, documento: str, chave: str):
    return await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": documento, "chave": chave, "uf": "GO", "ambiente": "2"},
        headers=tenant["cabecalho"],
    )


async def _eventos() -> list[NfeEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(await sessao.scalars(select(NfeEvento)))


@pytest.mark.parametrize(
    ("cena", "documento"), [("cte", "cte"), ("cteos", "cteos")], indirect=["cena"]
)
async def test_240140_listado_na_consulta_marca_a_original(
    cliente, cena, consulta_do_cte, documento
) -> None:
    """A substituta foi emitida em outro sistema: só a consulta da original diz que ela existe."""
    emitir_pela_rota, tenant = cena
    chave, pdf = await emitir_pela_rota(None)
    consulta_do_cte["evento"] = proc_evento(chave, tipo="240140")
    for _ in range(2):
        resposta = await _consultar(cliente, tenant, documento, chave)
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["cstat"], resposta.json()["autorizada"]) == ("100", True)
    (evento,) = await _eventos()
    assert (evento.tipo_evento, evento.cstat) == ("240140", "135") and evento.proc_evento
    assert _marca((await cliente.get(pdf, headers=tenant["cabecalho"])).content) == "SUBSTITUÍDA"


@pytest.mark.parametrize(
    ("de", "para"),
    [
        ("<chCTe>{chave}</chCTe><dhEvento>", "<chCTe>{outra}</chCTe><dhEvento>"),
        ("<chCTe>{chave}</chCTe><tpEvento>", "<chCTe>{outra}</chCTe><tpEvento>"),
        ("<cOrgao>52</cOrgao><tpAmb>2</tpAmb>", "<cOrgao>52</cOrgao><tpAmb>1</tpAmb>"),
        ("<infEvento><tpAmb>2</tpAmb>", "<infEvento><tpAmb>1</tpAmb>"),
        ("<cStat>135</cStat>", "<cStat>136</cStat>"),
        ("<tpEvento>240140</tpEvento><xEvento>", "<tpEvento>240150</tpEvento><xEvento>"),
        ("<nSeqEvento>1</nSeqEvento><dhReg", "<nSeqEvento>2</nSeqEvento><dhReg"),
        ("<nProt>152260000000002</nProt>", ""),
        ('versaoEvento="4.00"', 'versaoEvento="9.00"'),
    ],
    ids=[
        "chave do pedido",
        "chave do retorno",
        "ambiente do pedido",
        "ambiente do retorno",
        "não vinculado",
        "tipo do retorno",
        "sequência do retorno",
        "sem protocolo",
        "fora do XSD",
    ],
)
@_por_modelo("cte")
async def test_240140_que_nao_confere_nao_e_gravado(
    cliente, cena, consulta_do_cte, de, para
) -> None:
    emitir_pela_rota, tenant = cena
    chave, pdf = await emitir_pela_rota(None)
    outra = chave[:-1] + ("1" if chave[-1] != "1" else "2")
    bom = proc_evento(chave, tipo="240140").decode()
    ruim = bom.replace(de.format(chave=chave), para.format(outra=outra))
    assert ruim != bom
    consulta_do_cte["evento"] = ruim.encode()
    assert (await _consultar(cliente, tenant, "cte", chave)).status_code == 200
    assert await _eventos() == []
    assert _marca((await cliente.get(pdf, headers=tenant["cabecalho"])).content) == ""


@_por_modelo("cte")
async def test_240140_lido_na_reconsulta_do_evento_no_v2(cliente, cena, transporte_falso) -> None:
    """O cancelamento pedido no `/v2` ficou sem resposta; a reconsulta dele traz a marcação do Fisco na original."""
    emitir_pela_rota, tenant = cena
    chave, pdf = await emitir_pela_rota(None)
    referencia = pdf.split("/")[4]
    autorizador = transporte_falso["impl"]
    autorizador.processa, autorizador.cai_no_evento = False, True
    await pedir(
        cliente, tenant, "cte", referencia, "cancelamento", {"justificativa": JUSTIFICATIVA}
    )
    autorizador.troca_na_consulta = lambda raiz: raiz.append(
        etree.fromstring(proc_evento(chave, tipo="240140"))
    )
    await ler(
        cliente,
        tenant,
        f"/v2/cte/documentos/{referencia}/eventos/evento-0001/reconsultar",
        "post",
    )
    assert [e.tipo_evento for e in await _eventos() if e.proc_evento] == ["240140"]
    assert _marca((await cliente.get(pdf, headers=tenant["cabecalho"])).content) == "SUBSTITUÍDA"
