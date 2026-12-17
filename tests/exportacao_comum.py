"""Apoio dos testes da exportação em lote e do acesso delegado (ADR 0025). PostgreSQL real, sem rede.

Cenário: o consumidor X é dono dos tenants A e B; os consumidores C e D (escritórios de contabilidade) têm acesso
delegado ao tenant A. Os documentos são gravados direto no banco, como o autorizador os deixaria: o que se prova é a
exportação, não a emissão.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.config import Settings
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.exportacao.processamento import processar_fila

from notasbr.chave import montar_chave
from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin

CNPJ = "11222333000181"
INICIO = "2026-01-01T00:00:00-03:00"
FIM = "2026-12-31T23:59:59-03:00"
EMITIDO_EM = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
NS = "http://www.portalfiscal.inf.br/nfe"


def chave(modelo: str, numero: int) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2606",
        cnpj=CNPJ,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


def proc(chave_acesso: str, cstat: str = "100", corpo: str = "") -> str:
    """Documento autorizado sintético, com acento (UTF-8 de mais de um byte) e o `cStat` no `infProt`."""
    return (
        f'<nfeProc xmlns="{NS}" versao="4.00"><NFe><infNFe Id="NFe{chave_acesso}">'
        f"<xProd>Serviço de manutenção</xProd>{corpo}</infNFe></NFe><protNFe><infProt>"
        f"<chNFe>{chave_acesso}</chNFe><cStat>{cstat}</cStat><nProt>152260000000001</nProt>"
        "</infProt></protNFe></nfeProc>"
    )


def documento(
    tenant_id: uuid.UUID,
    tipo: TipoDocumento,
    chave_acesso: str | None,
    *,
    xml_autorizado: str | None = None,
    xml_assinado: str | None = "<NFe><assinada/></NFe>",
    codigo_status: str | None = "100",
    emitido_em: datetime | None = EMITIDO_EM,
    protocolo: str | None = None,
) -> FiscalDocument:
    return FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        chave=chave_acesso,
        numero="1",
        serie="1",
        codigo_status=codigo_status,
        protocolo=protocolo,
        xml_assinado=xml_assinado,
        xml_autorizado=xml_autorizado,
        emitido_em=emitido_em,
    )


def evento(
    tenant_id: uuid.UUID,
    documento_id: uuid.UUID,
    tipo: str,
    *,
    cstat: str = "135",
    sequencia: int = 1,
    proc_evento: str | None = "<procEventoNFe><retEvento/></procEventoNFe>",
) -> NfeEvento:
    return NfeEvento(
        tenant_id=tenant_id,
        fiscal_document_id=documento_id,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=cstat,
        protocolo_evento="135260000000002",
        xml_evento=f'<evento versao="1.00"><tpEvento>{tipo}</tpEvento><xJust>ação</xJust></evento>',
        proc_evento=proc_evento,
    )


def recebido(
    tenant_id: uuid.UUID,
    chave_acesso: str,
    *,
    modelo: str = "nfe",
    situacao: str = "autorizada",
    completo: bool = True,
) -> DocumentoRecebido:
    return DocumentoRecebido(
        tenant_id=tenant_id,
        modelo=modelo,
        direcao="tomado" if modelo == "nfse" else "recebido",
        cnpj=CNPJ,
        ambiente="2",
        chave=chave_acesso,
        nsu="000000000000001",
        tipo="completo" if completo else "resumo",
        situacao=situacao,
        emissao=EMITIDO_EM,
        xml_completo=proc(chave_acesso[:44]) if completo else None,
        xml_resumo=None if completo else f"<resNFe><chNFe>{chave_acesso}</chNFe></resNFe>",
    )


def configuracao(**campos: Any) -> Settings:
    return Settings(environment="test", nfse_adapter="mock", **campos)


async def processar(**campos: Any) -> list[tuple[uuid.UUID, str]]:
    return await processar_fila(obter_sessionmaker(), configuracao(**campos))


async def delegar(
    cliente,
    tenant: dict,
    consumidor: dict,
    *,
    escopos: list[str] | None = None,
    documentos: list[str] | None = None,
    direcoes: list[str] | None = None,
    inicio: str | None = None,
    fim: str | None = None,
    expira_em: str | None = None,
) -> dict:
    """O tenant concede acesso delegado ao consumidor; o consumidor emite a credencial dele."""
    corpo: dict[str, Any] = {
        "consumidor": consumidor["slug"],
        "escopos": escopos or ["leitura", "exportacao"],
        "delegacao": {
            "documentos": documentos or ["nfe", "nfce", "nfse", "cte", "cteos", "mdfe"],
            "direcoes": direcoes or ["emitidos", "recebidos"],
            "inicio": inicio,
            "fim": fim,
        },
    }
    if expira_em is not None:
        corpo["expira_em"] = expira_em
    autorizado = await cliente.post("/v1/me/vinculos", json=corpo, headers=tenant["cab"])
    assert autorizado.status_code == 201, autorizado.text
    vinculo_id = autorizado.json()["id"]
    credencial = await cliente.post(
        f"/v1/consumidor/vinculos/{vinculo_id}/credencial", headers=consumidor["cab"]
    )
    assert credencial.status_code == 200, credencial.text
    return {"id": vinculo_id, "cab": {"X-API-Key": credencial.json()["api_key"]}}


async def montar_cenario(cliente, app_teste) -> dict:
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, f"exp-x-{uuid.uuid4().hex[:6]}")
    contador_c = await criar_consumidor(cliente, f"exp-c-{uuid.uuid4().hex[:6]}")
    contador_d = await criar_consumidor(cliente, f"exp-d-{uuid.uuid4().hex[:6]}")
    tenant_a = await criar_tenant(cliente, dono)
    tenant_b = await criar_tenant(cliente, dono)
    return {
        "dono": dono,
        "contador_c": contador_c,
        "contador_d": contador_d,
        "a": tenant_a,
        "b": tenant_b,
        "tenant_a": uuid.UUID(tenant_a["id"]),
        "tenant_b": uuid.UUID(tenant_b["id"]),
    }


async def pedir(cliente, cab: dict, **campos: Any):
    corpo: dict[str, Any] = {"inicio": INICIO, "fim": FIM, **campos}
    return await cliente.post("/v1/exportacoes", json=corpo, headers=cab)


async def baixar(cliente, cab: dict, exportacao_id: str) -> tuple[zipfile.ZipFile, bytes, Any]:
    resposta = await cliente.get(f"/v1/exportacoes/{exportacao_id}/arquivo", headers=cab)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.content
    return zipfile.ZipFile(io.BytesIO(corpo)), corpo, resposta


def manifesto(arquivo: zipfile.ZipFile) -> dict:
    return json.loads(arquivo.read("manifesto.json"))


def sha256(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def daqui_a(dias: int) -> str:
    return (datetime.now(UTC) + timedelta(days=dias)).isoformat()
