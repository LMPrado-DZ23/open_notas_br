"""Contraprova do lote "ambiente pela fonte única": cada apontamento da revisão independente com a sua prova.

Os apontamentos que procediam têm teste vermelho antes da correção; os que não procediam têm aqui (ou num teste
já existente, citado) a prova de que o comportamento é o esperado.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb, tp_amb_do_contrato_v2
from app.db.models.webservice_sefaz import ServicoSefaz
from lxml import etree

from tests.test_ambiente_fonte_unica import NS_NFE, URL, _endpoints, _gravador

#: O dicionário que montava o AAD do CSC antes deste lote (`app/api/v2/credenciais.py`, `TP_AMB`).
TP_AMB_ANTIGO = {"producao": "1", "homologacao": "2"}


# ------------------------------------------------------------------------------- AAD do CSC (bytes idênticos)
@pytest.mark.parametrize("nome", ["producao", "homologacao"])
def test_aad_do_csc_e_byte_a_byte_o_mesmo_de_antes(nome: str) -> None:
    from app.api.v2.credenciais import aad
    from app.core.config import get_settings
    from app.core.vault import obter_cofre

    tenant_id = uuid.uuid4()
    antigo = aad(tenant_id, "GO", TP_AMB_ANTIGO[nome])
    novo = aad(tenant_id, "GO", tp_amb(nome))
    assert novo == antigo
    assert type(tp_amb(nome)) is str

    cofre = obter_cofre(get_settings())
    selado_antes = cofre.selar(b"CSCSINTETICO0123456789", aad=antigo)
    assert cofre.abrir(selado_antes, aad=novo) == b"CSCSINTETICO0123456789"


# --------------------------------------------------------------- tpAmb do contrato v2: função pública na fonte
@pytest.mark.parametrize(
    ("nome", "codigo"), [("producao", "1"), ("homologacao", "2"), ("simulacao", "2")]
)
def test_tp_amb_do_contrato_v2_e_publica_e_da_fonte_unica(nome: str, codigo: str) -> None:
    assert tp_amb_do_contrato_v2(nome) == codigo == tp_amb(ambiente_do_contrato_v2(nome))


def test_rotas_v2_nao_importam_conversao_privada() -> None:
    from app.api.v2 import documentos, operacoes

    assert not hasattr(documentos, "_tp_amb")
    assert operacoes.tp_amb_do_contrato_v2 is tp_amb_do_contrato_v2


# ------------------------------------------------- ValueError: entrada do cliente é 4xx, banco é erro claro
@pytest.mark.parametrize("valor", ["3", "x", "producao"])
async def test_status_da_nfe_com_ambiente_fora_do_leiaute_e_422(
    valor, cliente, tenant_pronto, transporte_falso
) -> None:
    enviados = _gravador(transporte_falso, b"")
    resposta = await cliente.get(
        "/v1/nfe/status", params={"uf": "GO", "ambiente": valor}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    assert enviados == []


@pytest.mark.parametrize("valor", ["teste", "1", "PRODUCAO"])
async def test_status_servico_v2_com_ambiente_fora_do_contrato_e_422(
    valor, cliente, tenant_pronto
) -> None:
    resposta = await cliente.get(
        "/v2/nfe/status-servico",
        params={"uf": "GO", "ambiente": valor},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text


async def test_emissao_v2_com_ambiente_fora_do_contrato_e_422(cliente, tenant_pronto) -> None:
    from tests.contrato_v2_comum import cabecalho, pedido

    corpo = pedido(ambiente="teste")
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 422, resposta.text


def test_credencial_gravada_com_ambiente_fora_do_dominio_e_erro_interno_com_motivo() -> None:
    """Valor fora de 1/2 no banco só nasce por escrita fora da API: é erro interno, com a causa na mensagem
    (o middleware registra a exceção com `logger.exception`)."""
    from app.api.v2.credenciais import _saida

    linha = SimpleNamespace(ambiente="9", uf="GO", id_token="1", created_at=None, updated_at=None)
    with pytest.raises(ValueError, match=r"tpAmb fora do leiaute \(1 ou 2\): '9'"):
        _saida(linha)  # type: ignore[arg-type]


# ------------------------------------------------- v2: a reconsulta escolhe o endpoint pelo ambiente do registro
@pytest.mark.parametrize(("ambiente", "codigo"), [("producao", "1"), ("homologacao", "2")])
async def test_url_da_reconsulta_v2_segue_o_ambiente_do_registro(
    ambiente, codigo, sessao_db
) -> None:
    from app.api.v2.documentos import _url_consulta

    await _endpoints(sessao_db, ServicoSefaz.NFE_CONSULTA_PROTOCOLO, modelo="55")
    documento = SimpleNamespace(
        chave="52261211222333000181550120000000011000000010",
        xml_assinado=f'<NFe xmlns="{NS_NFE}"><infNFe><emit><enderEmit><UF>GO</UF></enderEmit></emit>'
        "</infNFe></NFe>",
    )
    url = await _url_consulta(
        sessao_db,
        SimpleNamespace(codigo="55"),  # type: ignore[arg-type]
        SimpleNamespace(ambiente=ambiente),  # type: ignore[arg-type]
        documento,  # type: ignore[arg-type]
    )
    assert url == URL[codigo]


# ----------------------------------------------- emissão ponta a ponta: a nota é montada nos dois ambientes
@pytest.mark.parametrize(("rota", "modelo"), [("/v1/nfe/emitir", "55"), ("/v1/nfce/emitir", "65")])
@pytest.mark.parametrize("codigo", ["1", "2"])
async def test_emissao_monta_a_nota_no_ambiente_pedido(
    rota, modelo, codigo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    from tests.nfe_comum import autorizar_enviado, habilitar_producao
    from tests.test_nfce_emitir_rota import _pedido_nfce
    from tests.test_nfe_emissao_servico import PEDIDO

    await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "nfe", "nfce")
    await _endpoints(sessao_db, ServicoSefaz.NFE_AUTORIZACAO, modelo=modelo)
    enviados: list[tuple[str, bytes]] = []

    async def gravar_e_autorizar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append((url, corpo))
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = gravar_e_autorizar
    pedido = {**(PEDIDO if modelo == "55" else _pedido_nfce()), "ambiente": codigo}
    # O endereço do QR Code muda com o ambiente: omitido, o motor usa o oficial da UF.
    pedido.pop("url_qrcode", None)

    resposta = await cliente.post(
        rota,
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": f"e2e-amb-{modelo}-{codigo}"},
    )

    assert resposta.status_code == 201, resposta.text
    (url, corpo), *_ = enviados
    assert url == URL[codigo]
    ide = etree.fromstring(corpo).find(f".//{{{NS_NFE}}}infNFe/{{{NS_NFE}}}ide")
    assert ide is not None
    assert ide.findtext(f"{{{NS_NFE}}}tpAmb") == codigo
    assert ide.findtext(f"{{{NS_NFE}}}mod") == modelo
