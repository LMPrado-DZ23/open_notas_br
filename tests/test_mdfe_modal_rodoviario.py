"""Modal rodoviário do MDF-e: preenchido, aceito pelo XSD oficial do modal e conferido em todas as rotas.

Inverte o antigo `tests/test_mdfe_modal_rodoviario_defeito.py`, que fixava o defeito: o gerador escrevia
`infModal/rodo` vazio, o `mdfe_v3.00.xsd` não desce no modal (`xs:any` com `processContents="skip"`) e nenhum ponto
do código aplicava o `mdfeModalRodoviario_v3.00.xsd`, que exige `veicTracao`. Agora:

- o XML devolvido por `POST /v1/transportes/mdfe` e o XML que `POST /v1/transportes/mdfe/emitir` entrega ao
  transporte falso trazem o modal do pedido, na ordem do XSD, aceito pelo XSD oficial do modal carregado pelo
  próprio teste (`tests/verificacao_xmldsig.erros_xsd`), além do XSD do documento;
- pedido sem veículo de tração ou condutor (ou fora dos formatos e cardinalidades do XSD) é recusado na entrada;
- pedido que passa na entrada, mas gera modal fora do XSD, é recusado com `REGRA_LEIAUTE` antes de gravar e de
  transmitir, e o número reservado não é consumido;
- regra do MOC conferível localmente também recusa com `REGRA_LEIAUTE`, citando a regra;
- o DAMDFE gerado pela rota de representação a partir do `mdfeProc` gravado na emissão imprime veículo, RNTRC e
  condutores — o XML é o do gerador, não o golden de `tests/golden_documentos.py`.

Nada sai da máquina: o transporte é o dublê do `conftest`, o certificado é o A1 de teste gerado em memória.
"""

from __future__ import annotations

import base64
import gzip
from io import BytesIO
from typing import Any

import pytest
from app.db.models.invoice import FiscalDocument
from app.mdfe import REGRA_XSD
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import func, select

from notasbr.chave import ChaveAcesso
from tests.mdfe_comum import (
    CPF_CONDUTOR,
    PLACA_REBOQUE,
    PLACA_TRACAO,
    RNTRC,
    modal_completo,
    modal_minimo,
)
from tests.test_mdfe_transmissao import CHAVE, endpoint_mdfe, payload, ret_mdfe  # noqa: F401
from tests.verificacao_xmldsig import erros_xsd

NS = "{http://www.portalfiscal.inf.br/mdfe}"
XSD_MODAL = "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd"
XSD_MDFE = "mdfe-3.00/mdfe_v3.00.xsd"
ROTA_GERAR = "/v1/transportes/mdfe"
ROTA_EMITIR = "/v1/transportes/mdfe/emitir"

#: Filhos de `rodo` no pedido completo, na ordem da `xs:sequence` do XSD do modal.
ORDEM_COMPLETO = [
    "infANTT",
    "veicTracao",
    "veicReboque",
    "veicReboque",
    "codAgPorto",
    "lacRodo",
    "lacRodo",
]


def _sem_identidade(**extra: Any) -> dict[str, Any]:
    """Sem número e chave: o motor reserva o número, que é o que a recusa não pode consumir."""
    return {k: v for k, v in payload(**extra).items() if k not in ("numero", "chave")}


def _rodo(mdfe: etree._Element) -> etree._Element:
    rodo = mdfe.find(f".//{NS}infModal/{NS}rodo")
    assert rodo is not None
    return rodo


def _conferir_modal_aceito(mdfe: etree._Element, ordem: list[str]) -> etree._Element:
    rodo = _rodo(mdfe)
    assert [etree.QName(filho).localname for filho in rodo] == ordem
    assert erros_xsd(mdfe, XSD_MDFE) == []
    assert erros_xsd(rodo, XSD_MODAL) == []
    veiculo = rodo.find(f"{NS}veicTracao")
    assert veiculo is not None
    assert veiculo.findtext(f"{NS}placa") == PLACA_TRACAO
    assert veiculo.findtext(f"{NS}condutor/{NS}CPF") == CPF_CONDUTOR
    return rodo


def _enviado(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(".//{*}mdfeDadosMsg")
    assert dados is not None and dados.text
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


async def _documentos(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))


async def _proximo_numero_e_1(cliente, cabecalho) -> None:
    """O pedido corrigido recebe o número 1: a recusa anterior não consumiu a sequência."""
    resposta = await cliente.post(ROTA_GERAR, json=_sem_identidade(), headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    inf = etree.fromstring(resposta.content).find(f"{NS}infMDFe")
    assert inf is not None
    assert ChaveAcesso.parse(inf.get("Id", "").removeprefix("MDFe")).numero_int == 1


class TestModalPreenchidoEAceito:
    async def test_geracao_local_com_todos_os_grupos(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            ROTA_GERAR,
            json=_sem_identidade(modal_rodoviario=modal_completo()),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        rodo = _conferir_modal_aceito(etree.fromstring(resposta.content), ORDEM_COMPLETO)
        assert rodo.findtext(f"{NS}infANTT/{NS}RNTRC") == RNTRC
        assert [p.text for p in rodo.iterfind(f"{NS}veicReboque/{NS}placa")] == [
            PLACA_REBOQUE,
            "GHI7J89",
        ]
        assert [n.text for n in rodo.iterfind(f"{NS}lacRodo/{NS}nLacre")] == [
            "LACRE-001",
            "LACRE-002",
        ]
        assert len(rodo.findall(f"{NS}veicTracao/{NS}condutor")) == 2

    async def test_geracao_local_com_o_minimo_do_xsd(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            ROTA_GERAR, json=_sem_identidade(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        rodo = _conferir_modal_aceito(etree.fromstring(resposta.content), ["veicTracao"])
        veiculo = rodo.find(f"{NS}veicTracao")
        assert veiculo is not None
        assert [etree.QName(filho).localname for filho in veiculo] == [
            "placa",
            "tara",
            "condutor",
            "tpRod",
            "tpCar",
        ]

    async def test_emissao_entrega_ao_transporte_o_modal_aceito(
        self,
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
            ROTA_EMITIR,
            json=payload(modal_rodoviario=modal_completo()),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        (corpo,) = enviados
        _conferir_modal_aceito(_enviado(corpo), ORDEM_COMPLETO)


@pytest.mark.parametrize(
    ("modal", "campo"),
    [
        (None, "modal_rodoviario"),
        ({}, "veiculo_tracao"),
        (
            modal_minimo(veiculo_tracao={**modal_minimo()["veiculo_tracao"], "condutores": []}),
            "condutores",
        ),
        (
            modal_minimo(
                veiculo_tracao={
                    **modal_minimo()["veiculo_tracao"],
                    "condutores": [
                        {"nome": f"CONDUTOR {i}", "cpf": CPF_CONDUTOR} for i in range(11)
                    ],
                }
            ),
            "condutores",
        ),
        (
            modal_minimo(veiculo_tracao={**modal_minimo()["veiculo_tracao"], "placa": "ab-1234"}),
            "placa",
        ),
        (
            modal_minimo(
                veiculo_tracao={
                    **modal_minimo()["veiculo_tracao"],
                    "condutores": [{"nome": "CONDUTOR", "cpf": "1234567890"}],
                }
            ),
            "cpf",
        ),
        (
            modal_minimo(veiculo_tracao={**modal_minimo()["veiculo_tracao"], "tipo_rodado": "07"}),
            "tipo_rodado",
        ),
        (
            modal_minimo(veiculo_tracao={**modal_minimo()["veiculo_tracao"], "tara": 1_000_000}),
            "tara",
        ),
        (modal_minimo(reboques=modal_completo()["reboques"] * 2), "reboques"),
        (modal_minimo(lacre=["X"]), "lacre"),
    ],
    ids=[
        "sem-modal",
        "sem-veiculo",
        "sem-condutor",
        "onze-condutores",
        "placa-fora-do-padrao",
        "cpf-curto",
        "tipo-de-rodado-inexistente",
        "tara-acima-do-leiaute",
        "quatro-reboques",
        "campo-desconhecido",
    ],
)
async def test_pedido_fora_do_xsd_do_modal_recusado_na_entrada(
    cliente, tenant_pronto, sessao_db, modal: dict | None, campo: str
) -> None:
    pedido = _sem_identidade()
    if modal is None:
        del pedido["modal_rodoviario"]
    else:
        pedido["modal_rodoviario"] = modal
    resposta = await cliente.post(ROTA_GERAR, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    assert resposta.headers["content-type"].startswith("application/problem+json")
    assert any(campo in erro["loc"] for erro in resposta.json()["detail"]), resposta.text
    assert await _documentos(sessao_db) == 0
    await _proximo_numero_e_1(cliente, tenant_pronto["cabecalho"])


def _condutor_com_espaco() -> dict[str, Any]:
    """Passa no Pydantic (2 a 60 caracteres), mas `TString` do XSD não aceita espaço nas pontas."""
    veiculo = {
        **modal_minimo()["veiculo_tracao"],
        "condutores": [{"nome": " CONDUTOR COM ESPACO ", "cpf": CPF_CONDUTOR}],
    }
    return modal_minimo(veiculo_tracao=veiculo)


def _recusa_de_leiaute(resposta, *, regra: str) -> dict[str, Any]:
    assert resposta.status_code == 422, resposta.text
    assert resposta.headers["content-type"].startswith("application/problem+json")
    corpo = resposta.json()
    assert corpo["codigo"] == "REGRA_LEIAUTE"
    assert corpo["proxima_acao"]
    assert corpo["detalhes"][0]["regra"] == regra
    return corpo


class TestModalForaDoLeiaute:
    async def test_geracao_recusa_com_regra_leiaute_sem_gravar_nem_consumir_numero(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        resposta = await cliente.post(
            ROTA_GERAR,
            json=_sem_identidade(modal_rodoviario=_condutor_com_espaco()),
            headers=tenant_pronto["cabecalho"],
        )
        corpo = _recusa_de_leiaute(resposta, regra=REGRA_XSD)
        assert "modal rodoviário do MDF-e" in corpo["detail"]
        assert "xNome" in corpo["detail"]
        assert await _documentos(sessao_db) == 0
        await _proximo_numero_e_1(cliente, tenant_pronto["cabecalho"])

    async def test_emissao_recusa_com_regra_leiaute_sem_transmitir_nem_gravar(
        self,
        cliente,
        tenant_pronto,
        endpoint_mdfe,  # noqa: F811
        transporte_falso,
        sessao_db,
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return ret_mdfe()

        transporte_falso["impl"] = capturar
        resposta = await cliente.post(
            ROTA_EMITIR,
            json=payload(modal_rodoviario=_condutor_com_espaco()),
            headers=tenant_pronto["cabecalho"],
        )
        corpo = _recusa_de_leiaute(resposta, regra=REGRA_XSD)
        assert "xNome" in corpo["detail"]
        assert enviados == []
        assert await _documentos(sessao_db) == 0

    @pytest.mark.parametrize("rota", [ROTA_GERAR, ROTA_EMITIR])
    async def test_regra_do_moc_recusa_com_regra_leiaute_citando_a_regra(
        self,
        cliente,
        tenant_pronto,
        endpoint_mdfe,  # noqa: F811
        transporte_falso,
        sessao_db,
        rota: str,
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return ret_mdfe()

        transporte_falso["impl"] = capturar
        veiculo = {
            **modal_minimo()["veiculo_tracao"],
            "condutores": [
                {"nome": "CONDUTOR UM", "cpf": CPF_CONDUTOR},
                {"nome": "CONDUTOR DOIS", "cpf": CPF_CONDUTOR},
            ],
        }
        pedido = payload(modal_rodoviario=modal_minimo(veiculo_tracao=veiculo))
        if rota == ROTA_GERAR:
            pedido = {k: v for k, v in pedido.items() if k not in ("numero", "chave")}
        resposta = await cliente.post(rota, json=pedido, headers=tenant_pronto["cabecalho"])
        corpo = _recusa_de_leiaute(
            resposta, regra="MOC MDF-e 3.00b, Anexo I, regra F99 (rejeição 577)"
        )
        assert "rejeição 577" in corpo["detail"]
        assert enviados == []
        assert await _documentos(sessao_db) == 0


def _texto(pdf: bytes) -> str:
    return "\n".join(pagina.extract_text() or "" for pagina in PdfReader(BytesIO(pdf)).pages)


async def test_damdfe_do_mdfe_emitido_imprime_veiculo_rntrc_e_condutores(
    cliente,
    tenant_pronto,
    endpoint_mdfe,  # noqa: F811
    transporte_falso,
    sessao_db,
) -> None:
    transporte_falso["resposta"] = ret_mdfe()
    emitido = await cliente.post(
        ROTA_EMITIR,
        json=payload(modal_rodoviario=modal_completo()),
        headers=tenant_pronto["cabecalho"],
    )
    assert emitido.status_code == 200, emitido.text
    sessao_db.expire_all()
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    assert documento is not None and documento.xml_autorizado
    assert etree.QName(etree.fromstring(documento.xml_autorizado.encode())).localname == "mdfeProc"

    resposta = await cliente.post(
        "/v1/representacoes",
        params={"formato": "damdfe"},
        files={"arquivo": ("mdfe.xml", documento.xml_autorizado.encode(), "application/xml")},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/pdf"
    texto = _texto(resposta.content)
    assert PLACA_TRACAO in texto
    assert RNTRC in texto
    assert "CONDUTOR DE TESTE" in texto
    assert "SEGUNDO CONDUTOR" in texto
    assert "123.456.789-09" in texto
