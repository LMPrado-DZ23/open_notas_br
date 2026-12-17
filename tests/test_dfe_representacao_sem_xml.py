"""DANFE-COM, DANFAG e DANFGas pela v1: documento gravado sem XML nenhum responde o código do catálogo, como a v2."""

from __future__ import annotations

import uuid

import pytest
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.nfag.perfil import PERFIL as NFAG
from app.nfcom.perfil import PERFIL as NFCOM
from app.nfgas.perfil import PERFIL as NFGAS

from tests import nfag_comum, nfcom_comum, nfgas_comum

CASOS = [
    pytest.param(NFCOM, nfcom_comum, "tenant_nfcom", "danfecom", id="nfcom"),
    pytest.param(NFAG, nfag_comum, "tenant_nfag", "danfag", id="nfag"),
    pytest.param(NFGAS, nfgas_comum, "tenant_nfgas", "danfgas", id="nfgas"),
]


@pytest.mark.parametrize(("perfil", "comum", "tenant_de", "rota"), CASOS)
async def test_v1_representacao_de_documento_sem_xml_e_409_do_catalogo(
    cliente, sessao_db, perfil, comum, tenant_de, rota
) -> None:
    tenant = await getattr(comum, tenant_de)(cliente, sessao_db)
    chave = f"43261211222333000181{perfil.modelo}0010000000011073628669"
    sessao_db.add(
        FiscalDocument(
            tenant_id=uuid.UUID(tenant["id"]),
            tipo_documento=perfil.tipo_documento,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            chave=chave,
            numero="1",
            serie="1",
        )
    )
    await sessao_db.commit()

    resposta = await cliente.get(f"/v1/{perfil.slug}/{chave}/{rota}", headers=tenant["cabecalho"])

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"
