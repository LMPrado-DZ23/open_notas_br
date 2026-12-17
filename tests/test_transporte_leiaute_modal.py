"""CT-e (57) e CT-e OS (67): modal validado em produção e recusa de leiaute com `REGRA_LEIAUTE` em todas as rotas.

O que se encontrou ao alinhar o MDF-e:

- **CT-e 57**: `app.cte.validar` aplicava só o `cte_v4.00.xsd`, cujo `infModal` é `xs:any` com
  `processContents="skip"`; o `cteModalRodoviario_v4.00.xsd` era carregado só pelo teste de integração. Um `rodo`
  com RNTRC fora do padrão passava pela produção. Agora o modal é validado em `validar()`, que `gerar_assinado` chama.
- **CT-e OS 67**: já validava o `rodoOS` no XSD do modal em produção (`app.cteos.validar`).
- **As duas**: a falha de XSD saía como 422 sem código do catálogo na geração (`HTTPException`) e como
  `PEDIDO_INVALIDO` na emissão. Agora é `REGRA_LEIAUTE`, com a fonte em `detalhes[].regra`, sem gravar e sem
  chamar o autorizador; regra local de montagem (`ValueError`) continua `PEDIDO_INVALIDO`/422 como antes.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import REGRA_XSD as REGRA_CTE
from app.cte import ErroCTe, validar
from app.cte.gerador import gerar_assinado
from app.cteos import REGRA_XSD as REGRA_CTE_OS
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import func, select

from tests.cteos_comum import pedido as pedido_cteos
from tests.test_cte_gerador import dados as dados_cte
from tests.test_cte_transmissao import endpoint_cte, ret_cte  # noqa: F401
from tests.test_cteos_rotas import endpoint_falso  # noqa: F401
from tests.test_transporte_schemas import cte

NS_CTE = "{http://www.portalfiscal.inf.br/cte}"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TestModalDoCteEmProducao:
    def test_rntrc_fora_do_padrao_recusado_pelo_xsd_do_modal(self, certificado) -> None:
        """Passa no `cte_v4.00.xsd` (o modal é `xs:any`); só o XSD do modal recusa."""
        with pytest.raises(ErroCTe, match="leiaute do modal rodoviário do CT-e") as erro:
            gerar_assinado(dados_cte(rntrc="1234"), certificado)
        assert "RNTRC" in str(erro.value)

    def test_versao_do_modal_diferente_recusa(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados_cte(), certificado))
        raiz.find(f".//{NS_CTE}infModal").set("versaoModal", "4.01")
        with pytest.raises(ErroCTe, match="versão do modal"):
            validar(etree.tostring(raiz))

    def test_outro_modal_recusa(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados_cte(), certificado))
        inf_modal = raiz.find(f".//{NS_CTE}infModal")
        inf_modal.replace(inf_modal[0], etree.Element(f"{NS_CTE}rodoOS"))
        with pytest.raises(ErroCTe, match="modal não suportado"):
            validar(etree.tostring(raiz))


def _nome_com_espaco(pedido: dict[str, Any]) -> dict[str, Any]:
    """Passa no Pydantic, mas o `TString` do XSD do documento recusa espaço nas pontas de `xNome`."""
    return {**pedido, "emitente": {**pedido["emitente"], "nome": " EMITENTE COM ESPACO "}}


def _recusa_de_leiaute(resposta, regra: str) -> None:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "REGRA_LEIAUTE"
    assert corpo["detalhes"][0]["regra"] == regra
    assert "xNome" in corpo["detail"]


async def _documentos(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))


async def test_emissao_de_cte_fora_do_leiaute_e_regra_leiaute_sem_transmitir(
    cliente,
    tenant_pronto,
    endpoint_cte,  # noqa: F811
    transporte_falso,
    sessao_db,
) -> None:
    enviados: list[bytes] = []

    async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return ret_cte()

    transporte_falso["impl"] = capturar
    resposta = await cliente.post(
        "/v1/transportes/cte/emitir",
        json=_nome_com_espaco(cte(data_emissao="2026-11-26T12:00:00")),
        headers=tenant_pronto["cabecalho"],
    )
    _recusa_de_leiaute(resposta, REGRA_CTE)
    assert enviados == []
    assert await _documentos(sessao_db) == 0


async def test_emissao_de_cteos_fora_do_leiaute_e_regra_leiaute_sem_transmitir(
    cliente,
    tenant_pronto,
    endpoint_falso,  # noqa: F811
    transporte_falso,
    sessao_db,
) -> None:
    enviados: list[bytes] = []

    async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return b""

    transporte_falso["impl"] = capturar
    resposta = await cliente.post(
        "/v1/transportes/cte-os/emitir",
        json=_nome_com_espaco(pedido_cteos()),
        headers=tenant_pronto["cabecalho"],
    )
    _recusa_de_leiaute(resposta, REGRA_CTE_OS)
    assert enviados == []
    assert await _documentos(sessao_db) == 0
