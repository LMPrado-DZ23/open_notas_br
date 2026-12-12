"""Defeito registrado: o MDF-e sai com `<rodo/>` vazio, que o XSD oficial do modal rodoviário recusa.

Fato verificável hoje, sem `xfail`. `app/mdfe/gerador.py` escreve `infModal/rodo` sem filhos, o pedido
(`app/mdfe/schemas.py`) não tem veículo, e nenhum ponto do código aplica o `mdfeModalRodoviario_v3.00.xsd`
(o `mdfe_v3.00.xsd` não desce no modal). O autorizador valida o modal à parte e recusaria o documento.

Os dois caminhos que produzem o XML são conferidos: a geração local (`POST /v1/transportes/mdfe`) e o XML que a
emissão (`POST /v1/transportes/mdfe/emitir`) entrega ao transporte falso — o mesmo usado como evidência das
células de transmissão e autorização síncrona, que por isso ficam em `TESTED_LOCAL`.

**O lote do modal rodoviário do MDF-e deve inverter estas asserções**: o modal gerado tem de passar no XSD
(`erros_xsd(...) == []`), e então geração, validação XSD, transmissão e autorização voltam a poder subir.
"""

from __future__ import annotations

import base64
import gzip
import uuid

from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_mdfe_transmissao import endpoint_mdfe, payload, ret_mdfe  # noqa: F401
from tests.verificacao_xmldsig import erros_xsd

NS_MDFE = "{http://www.portalfiscal.inf.br/mdfe}"
XSD_MODAL = "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd"
XSD_MDFE = "mdfe-3.00/mdfe_v3.00.xsd"


def _conferir_modal_recusado(mdfe: etree._Element) -> None:
    rodo = mdfe.find(f".//{NS_MDFE}infModal/{NS_MDFE}rodo")
    assert rodo is not None
    assert len(rodo) == 0, "o modal deixou de sair vazio: inverta as asserções deste arquivo"
    # O documento principal passa: o mdfe_v3.00.xsd não desce no modal, por isso o defeito passava calado.
    assert erros_xsd(mdfe, XSD_MDFE) == []
    erros = erros_xsd(rodo, XSD_MODAL)
    assert len(erros) == 1, erros
    assert "Missing child element(s)" in erros[0]
    assert "veicTracao" in erros[0]


async def test_geracao_local_emite_modal_que_o_xsd_oficial_recusa(cliente, sessao_db) -> None:
    from app.certificates import service as certificados

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"mdfe-modal-{uuid.uuid4().hex[:6]}", "nome": "MDFe Modal"}
    )
    assert criado.status_code == 201, criado.text
    await certificados.registrar(
        sessao_db,
        uuid.UUID(criado.json()["id"]),
        apelido="a1",
        pfx=gerar_pfx(),
        senha=SENHA.decode(),
    )
    await sessao_db.commit()

    resposta = await cliente.post(
        "/v1/transportes/mdfe",
        json=payload(),
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert resposta.status_code == 200, resposta.text
    _conferir_modal_recusado(etree.fromstring(resposta.content))


async def test_emissao_entrega_ao_transporte_o_mesmo_modal_recusado(
    cliente,
    tenant_pronto,
    endpoint_mdfe,  # noqa: F811
    transporte_falso,
) -> None:
    enviados: list[bytes] = []

    async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return ret_mdfe()

    transporte_falso["impl"] = capturar
    resposta = await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    (corpo,) = enviados
    dados = etree.fromstring(corpo).find(".//{*}mdfeDadosMsg")
    assert dados is not None and dados.text
    _conferir_modal_recusado(etree.fromstring(gzip.decompress(base64.b64decode(dados.text))))
