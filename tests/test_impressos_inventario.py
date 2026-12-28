"""Inventário das rotas `/v1` e `/v2` que geram impresso: quem decide a faixa da simulação é o registro do documento.

Cada rota, com o documento do ambiente `simulacao` (autorizado, rejeitado e cancelado), sai com a faixa "SEM VALOR
FISCAL" em toda folha. Com o mesmo documento registrado como de homologação ou de produção, sai sem ela em toda folha,
ainda que o XML traga o `verAplic` do simulador. Rota de PDF nova que não entre aqui reprova.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from decimal import Decimal
from io import BytesIO

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.session import obter_sessionmaker
from app.main import app
from pypdf import PdfReader
from sqlalchemy import select, update

from tests import bpe_comum, dce_comum, nfag_comum, nfcom_comum, nfgas_comum
from tests import bpe_variantes as variantes
from tests import test_bpe_v2 as bpe_v2
from tests import test_bpe_variantes_v2 as bpe_variantes_v2
from tests import test_dce_v2 as dce_v2
from tests import test_nf3e_contrato_v2 as nf3e_v2
from tests import test_nfag_v2 as nfag_v2
from tests import test_nfcom_v2 as nfcom_v2
from tests import test_nfgas_v2 as nfgas_v2
from tests.contingencia_v2_comum import ENTRADA, cadastrar_endpoints
from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.contrato_v2_transportes_comum import preparar
from tests.golden_pdf import faixa_em_toda_folha
from tests.impressos_comum import ler_paginas, marcas
from tests.nf3e_comum import endpoints as endpoints_nf3e

#: Rota do documento no v2 (por modelo), a do PDF pela chave no v1 e o formato do XML enviado a `/v1/representacoes`.
FAMILIAS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "nfe": ("/v2/{modelo}/documentos/{referencia}/pdf", ("/v1/nfe/{chave}/danfe",), "danfe"),
    "dce": ("/v2/dce/documentos/{referencia}/pdf", ("/v1/dce/{chave}/dace",), "dace"),
    "bpe": ("/v2/bpe/documentos/{referencia}/pdf", ("/v1/bpe/{chave}/dabpe",), "dabpe"),
    "bpe-ta": ("/v2/bpe-ta/documentos/{referencia}/pdf", ("/v1/bpe-ta/{chave}/dabpe",), "dabpe"),
    "nf3e": ("/v2/nf3e/documentos/{referencia}/pdf", ("/v1/nf3e/{chave}/pdf",), "danf3e"),
    "nfcom": ("/v2/nfcom/documentos/{referencia}/pdf", ("/v1/nfcom/{chave}/danfecom",), "danfecom"),
    "nfag": ("/v2/nfag/documentos/{referencia}/pdf", ("/v1/nfag/{chave}/danfag",), "danfag"),
    "nfgas": ("/v2/nfgas/documentos/{referencia}/pdf", ("/v1/nfgas/{chave}/danfgas",), "danfgas"),
    "cte": ("/v2/cte/documentos/{referencia}/pdf", (), "dacte"),
    "cteos": ("/v2/cteos/documentos/{referencia}/pdf", (), "dacte_os"),
    "cte-simplificado": ("/v2/cte-simplificado/documentos/{referencia}/pdf", (), "dacte"),
    "mdfe": ("/v2/mdfe/documentos/{referencia}/pdf", (), "damdfe"),
}
#: Rotas cobertas fora do quadro acima: cada uma tem o seu teste abaixo.
AVULSAS = (
    "/v1/representacoes",
    "/v1/emissoes/{invoice_id}/representacao",
    "/v2/recebidos/{chave}/pdf",
    "/v1/contingencia/{chave}/representacao",
)
#: PENDÊNCIA do lote dos impressos da NFS-e (worktree `onb-impressos-modelo`): o DANFSe ainda não lê o registro por
#: estas rotas. Quem entregar aquele lote as tira daqui e as cobre.
PENDENTES_DA_NFSE = (
    "/v1/emissoes/{invoice_id}/danfse",
    "/v2/nfse-nacional/documentos/{referencia}/pdf",
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def test_toda_rota_de_impresso_esta_no_inventario() -> None:
    publicadas = {
        caminho
        for caminho, operacoes in app.openapi()["paths"].items()
        for operacao in operacoes.values()
        if "application/pdf" in str(operacao.get("responses"))
    }
    cobertas = {rota for v2, v1, _ in FAMILIAS.values() for rota in (v2, *v1)}
    assert publicadas == cobertas | set(AVULSAS) | set(PENDENTES_DA_NFSE)


async def _tenant(familia: str, cliente, sessao_db, transporte_falso, tenant_pronto):
    if familia == "dce":
        return await dce_comum.tenant_dce(cliente, sessao_db)
    if familia in ("bpe", "bpe-ta"):
        dados = await bpe_comum.tenant_bpe(cliente, sessao_db)
        await bpe_comum.cadastrar_endpoints(sessao_db)
        await variantes.cadastrar_endpoints_variantes(sessao_db)
        return dados
    for nome, modulo, montar in (
        ("nfcom", nfcom_comum, "tenant_nfcom"),
        ("nfag", nfag_comum, "tenant_nfag"),
        ("nfgas", nfgas_comum, "tenant_nfgas"),
    ):
        if familia == nome:
            dados = await getattr(modulo, montar)(cliente, sessao_db)
            await modulo.cadastrar_endpoints(sessao_db)
            return dados
    if familia == "nf3e":
        sessao_db.add_all(endpoints_nf3e())
        await sessao_db.commit()
    elif familia != "nfe":
        await preparar(sessao_db, transporte_falso)
    return tenant_pronto


def _pedido(familia: str, **extra) -> dict:
    if familia == "nfe":
        return pedido(**extra)
    if familia == "bpe-ta":
        return bpe_variantes_v2.pedido("ta", **extra)
    if familia == "nf3e":
        return nf3e_v2._corpo("simulacao", **extra)
    modulos = {
        "dce": dce_v2,
        "bpe": bpe_v2,
        "nfcom": nfcom_v2,
        "nfag": nfag_v2,
        "nfgas": nfgas_v2,
    }
    if familia in modulos:
        return modulos[familia].pedido(**extra)
    return pedido_transporte(familia, ambiente="simulacao", **extra)


async def _emitir(cliente, tenant, familia: str, **extra) -> dict:
    corpo = _pedido(familia, **extra)
    resposta = await cliente.post(
        f"/v2/{familia}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code in (200, 201), resposta.text
    return resposta.json()


async def _cancelar(cliente, tenant, familia: str, referencia: str) -> None:
    justificativa = {"justificativa": "Cancelamento a pedido do tomador do servico"}
    resposta = await cliente.post(
        f"/v2/{familia}/documentos/{referencia}/eventos",
        json={"tipo": "cancelamento", "idempotencia": "cancel-0001", "dados": justificativa},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code in (200, 201), resposta.text
    atual = await cliente.get(f"/v2/{familia}/documentos/{referencia}", headers=tenant["cabecalho"])
    assert atual.json()["estado"] == "cancelado", atual.text


async def _registrar_como(referencia: str, ambiente: str) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == referencia)
            .values(ambiente=ambiente)
        )
        await sessao.commit()


async def _documento(referencia: str) -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(
            select(FiscalDocument)
            .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
            .where(DocumentoV2.referencia == referencia)
        )
    assert documento is not None
    return documento


def _escreve(pagina, texto: bytes) -> bool:
    return any(
        operador == b"Tj" and getattr(operandos[0], "original_bytes", operandos[0]) == texto
        for operandos, operador in pagina.get_contents().operations
    )


def _sem_faixa_em_folha_nenhuma(pdf: bytes) -> bool:
    """A faixa é o texto inclinado; o aviso de homologação que a norma obriga tem a mesma frase, deitado."""
    return not any(m.texto == "SEM VALOR FISCAL" for p in ler_paginas(pdf) for m in marcas(p))


def _diz_cancelada(pdf: bytes) -> bool:
    return all(_escreve(p, b"CANCELADA") for p in PdfReader(BytesIO(pdf)).pages)


async def _conferir(
    cliente, tenant, referencia: str, pedidos: Iterable[tuple], *, cancelado: bool = False
) -> None:
    """`pedidos`: (método, rota, argumentos). Primeiro como está (simulação), depois registrado nos outros ambientes."""
    pedidos = list(pedidos)
    for ambiente in ("simulacao", "homologacao", "producao"):
        await _registrar_como(referencia, ambiente)
        for metodo, rota, argumentos in pedidos:
            resposta = await cliente.request(
                metodo, rota, headers=tenant["cabecalho"], **argumentos
            )
            assert resposta.status_code == 200, (rota, ambiente, resposta.text)
            conferir = (
                faixa_em_toda_folha if ambiente == "simulacao" else _sem_faixa_em_folha_nenhuma
            )
            assert conferir(resposta.content), (rota, ambiente)
            assert _diz_cancelada(resposta.content) == cancelado, (rota, ambiente)
    await _registrar_como(referencia, "simulacao")


def _envio(xml: str, formato: str) -> tuple:
    arquivo = {"arquivo": ("documento.xml", xml.encode(), "application/xml")}
    return ("POST", "/v1/representacoes", {"files": arquivo, "params": {"formato": formato}})


@pytest.mark.parametrize("estado", ["autorizado", "rejeitado", "cancelado"])
@pytest.mark.parametrize("familia", sorted(FAMILIAS))
async def test_toda_rota_do_documento_simulado(
    familia, estado, cliente, sessao_db, transporte_falso, tenant_pronto
) -> None:
    tenant = await _tenant(familia, cliente, sessao_db, transporte_falso, tenant_pronto)
    extra = {"cenario_simulacao": "rejeitar"} if estado == "rejeitado" else {}
    saida = await _emitir(cliente, tenant, familia, **extra)
    referencia = saida["referencia"]
    if estado == "cancelado":
        await _cancelar(cliente, tenant, familia, referencia)
    else:
        assert saida["estado"] == estado, saida
    documento = await _documento(referencia)

    rota_v2, rotas_v1, formato = FAMILIAS[familia]
    pedidos = [
        ("GET", rota_v2.format(modelo=familia, referencia=referencia), {}),
        # O BP-e TA não tem XML processado: o que o cliente guarda e envia é o BPe assinado.
        _envio(
            documento.xml_assinado
            if familia == "bpe-ta"
            else documento.xml_autorizado or documento.xml_assinado,
            formato,
        ),
    ]
    for rota in rotas_v1:
        # O DANFE A4 da v1 só sai com o protocolo gravado.
        if familia == "nfe" and estado == "rejeitado":
            continue
        pedidos.append(("GET", rota.format(chave=documento.chave), {}))
    await _conferir(cliente, tenant, referencia, pedidos, cancelado=estado == "cancelado")


async def test_nfce_pela_rota_por_modelo(cliente, tenant_pronto) -> None:
    corpo = pedido_nfce()
    resposta = await cliente.post(
        "/v2/nfce/documentos",
        json=corpo,
        headers=cabecalho(tenant_pronto["cabecalho"], corpo),
    )
    assert resposta.json()["estado"] == "autorizado", resposta.text
    rota = f"/v2/nfce/documentos/{corpo['referencia']}/pdf"
    await _conferir(cliente, tenant_pronto, corpo["referencia"], [("GET", rota, {})])


async def test_emissao_e_recebido_do_documento_simulado(cliente, tenant_pronto, sessao_db) -> None:
    saida = await _emitir(cliente, tenant_pronto, "nfe")
    documento = await _documento(saida["referencia"])
    tenant_id = documento.tenant_id
    fatura = Invoice(
        tenant_id=tenant_id,
        idempotency_key=uuid.uuid4().hex,
        status=StatusFatura.AUTORIZADA,
        valor_servico=Decimal("100.00"),
        descricao_servico="Venda",
    )
    sessao_db.add(fatura)
    await sessao_db.flush()
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.id == documento.id).values(invoice_id=fatura.id)
    )
    sessao_db.add(
        DocumentoRecebido(
            tenant_id=tenant_id,
            modelo="nfe",
            direcao="recebido",
            cnpj="11222333000181",
            ambiente="2",
            chave=documento.chave,
            nsu="000000000000001",
            tipo="completo",
            situacao="autorizada",
            xml_completo=documento.xml_autorizado,
        )
    )
    await sessao_db.commit()

    await _conferir(
        cliente,
        tenant_pronto,
        saida["referencia"],
        [
            ("GET", f"/v1/emissoes/{fatura.id}/representacao", {}),
            ("GET", f"/v2/recebidos/{documento.chave}/pdf", {}),
        ],
    )


async def test_contingencia_do_documento_simulado(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await cadastrar_endpoints(sessao_db)
    corpo = pedido_nfce(ambiente="simulacao", tpEmis="9", **ENTRADA)
    resposta = await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code in (200, 201, 202), resposta.text
    documento = await _documento(corpo["referencia"])
    rota = f"/v1/contingencia/{documento.chave}/representacao"
    await _conferir(cliente, tenant_pronto, corpo["referencia"], [("GET", rota, {})])
