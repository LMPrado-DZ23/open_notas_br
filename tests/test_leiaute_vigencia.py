"""Vigência do leiaute por data de emissão e ambiente (ONB-002, ONB-013 item 5 e ONB-090).

- tabela: cada data está na página citada da fonte versionada, e o último pacote é o que o motor declara e valida;
- `/v2/capacidades?data=`: o leiaute de cada ambiente na data, com a fonte ou a pendência;
- NF-e e NFC-e: `dhEmi` antes do pacote instalado é `LEIAUTE_INDISPONIVEL_NA_DATA`, sem número gasto nem envio.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
import yaml
from app.api.v2 import documentos
from app.contrato_v2 import vigencia
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.core.catalogo_erros import ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import AmbienteFiscal
from app.nfe import validacao
from app.versao import APP_VERSION
from pypdf import PdfReader
from sqlalchemy import func, select

from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce, resposta_homologacao

RAIZ = Path(__file__).resolve().parents[1]
PRODUCAO, HOMOLOGACAO = AmbienteFiscal.PRODUCAO, AmbienteFiscal.HOMOLOGACAO
COM_MOTOR = [str(slug) for slug, cfg in MODELOS.items() if cfg.motor_v2]
LINHAS = [
    pytest.param(modelo, ambiente, linha, id=f"{modelo}-{ambiente.value}-{linha.versao}")
    for modelo, por_ambiente in vigencia.TABELA.items()
    for ambiente, linhas in por_ambiente.items()
    for linha in linhas
]


# ---------------------------------------------------------------------------------------------- tabela


def test_onb_090_todo_modelo_com_motor_tem_vigencia_nos_dois_ambientes() -> None:
    assert sorted(vigencia.TABELA) == sorted(COM_MOTOR)
    assert all(set(linhas) == {PRODUCAO, HOMOLOGACAO} for linhas in vigencia.TABELA.values())


@pytest.mark.parametrize(("modelo", "ambiente", "linha"), LINHAS)
def test_onb_090_data_de_vigencia_esta_na_fonte_ou_e_pendencia(modelo, ambiente, linha) -> None:
    assert (linha.inicio is None) == bool(linha.pendencia)
    if linha.fonte is None:
        assert linha.inicio is None
        return
    fontes = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))["fontes"]
    assert linha.fonte.arquivo in {fonte.get("arquivo") for fonte in fontes}
    if linha.inicio is None:
        return
    arquivo = RAIZ / linha.fonte.arquivo
    if linha.fonte.pagina is None:
        texto = arquivo.read_text(encoding="utf-8")
    else:
        texto = PdfReader(arquivo).pages[linha.fonte.pagina - 1].extract_text()
    assert f"{linha.inicio:%d/%m/%Y}" in re.sub(r"\s", "", texto)


@pytest.mark.parametrize("modelo", [m for m in COM_MOTOR if m != "nfse-nacional"])
def test_onb_090_ultimo_pacote_da_tabela_e_o_que_o_motor_declara(modelo) -> None:
    declarado = documentos._leiaute(MODELOS[ModeloV2(modelo)])
    for linhas in vigencia.TABELA[modelo].values():
        assert linhas[-1].leiaute == declarado


@pytest.mark.parametrize(
    ("modelo", "ambiente", "quando", "versao"),
    [
        ("nfe", PRODUCAO, date(2026, 12, 13), None),
        ("nfe", PRODUCAO, date(2026, 12, 14), "4.00"),
        ("nfce", HOMOLOGACAO, date(2026, 12, 6), None),
        ("nfce", HOMOLOGACAO, date(2026, 12, 7), "4.00"),
        ("cte", PRODUCAO, date(2026, 12, 13), None),
        ("cte", HOMOLOGACAO, date(2020, 1, 1), "4.00"),
        ("dce", HOMOLOGACAO, date(2024, 10, 29), None),
        ("nfse-nacional", PRODUCAO, date(2026, 12, 7), "1.01"),
        ("nfse-nacional", PRODUCAO, date(2026, 12, 8), "1.02"),
        ("nfse-nacional", HOMOLOGACAO, date(2026, 12, 8), "1.01"),
        ("gtve", PRODUCAO, date(2026, 12, 14), None),
    ],
)
def test_onb_090_leiaute_vigente_muda_no_dia_da_fonte(modelo, ambiente, quando, versao) -> None:
    linha = vigencia.vigente(modelo, ambiente, quando)
    assert (linha and linha.versao) == versao


def test_onb_090_pacote_novo_substitui_o_anterior_no_dia_dele(monkeypatch) -> None:
    """A troca de pacote é uma linha a mais na tabela: até a véspera vale o anterior."""
    anterior = vigencia.TABELA["nfe"][PRODUCAO][0]
    novo = vigencia.Vigencia("4.00", "PL_teste", date(2027, 3, 1), anterior.fonte)
    monkeypatch.setitem(vigencia.TABELA, "nfe", {PRODUCAO: (anterior, novo)})
    assert vigencia.vigente("nfe", PRODUCAO, date(2027, 2, 28)) is anterior
    assert vigencia.vigente("nfe", PRODUCAO, date(2027, 3, 1)) is novo


def test_onb_090_nfse_segue_a_escolha_da_instalacao_na_transicao(monkeypatch) -> None:
    monkeypatch.setenv("NFSE_VERSAO_LEIAUTE_PRODUCAO", "1.01")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        linha = vigencia.vigente("nfse-nacional", PRODUCAO, date(2026, 12, 20))
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert linha is not None and linha.versao == "1.01"


# ---------------------------------------------------------------------------------------------- rotas


async def _capacidades(cliente, tenant, **params) -> dict:
    resposta = await cliente.get("/v2/capacidades", params=params, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def test_onb_090_capacidades_dizem_o_leiaute_da_data(cliente, tenant_pronto) -> None:
    corpo = await _capacidades(cliente, tenant_pronto, data="2026-12-10")
    assert corpo["data"] == "2026-12-10"
    na_data = {m["modelo"]: m["leiaute_na_data"] for m in corpo["modelos"]}
    assert na_data["nfe"] == {
        "producao": None,
        "homologacao": {
            "versao": "4.00",
            "pacote": "PL_010i",
            "vigente_desde": "2026-12-07",
            "fonte": "NT 2025.002-RTC v1.61, cronograma da v1.60 (até), página 6",
            "pendencia": None,
        },
    }
    assert na_data["nfse-nacional"]["producao"]["versao"] == "1.02"
    assert na_data["nfse-nacional"]["homologacao"]["versao"] == "1.01"
    mdfe = na_data["mdfe"]["producao"]
    assert mdfe["vigente_desde"] is None and mdfe["fonte"] is None
    assert "2022.002" in mdfe["pendencia"]
    assert na_data["gtve"] == {} and na_data["nfse-municipal"] == {}


async def test_onb_090_capacidades_sem_data_valem_hoje_em_brasilia(
    cliente, tenant_pronto, monkeypatch
) -> None:
    monkeypatch.setattr(documentos, "hoje_em_brasilia", lambda: date(2026, 12, 14))
    corpo = await _capacidades(cliente, tenant_pronto)
    assert corpo["data"] == "2026-12-14"
    nfe = next(m for m in corpo["modelos"] if m["modelo"] == "nfe")
    assert nfe["leiaute_na_data"]["producao"]["vigente_desde"] == "2026-12-14"


async def test_onb_090_data_ilegivel_nas_capacidades_e_422(cliente, tenant_pronto) -> None:
    resposta = await cliente.get(
        "/v2/capacidades?data=14/12/2026", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text


async def test_onb_002_version_diz_api_commit_e_um_leiaute_por_modelo_com_motor(
    cliente, monkeypatch
) -> None:
    monkeypatch.setenv("GIT_COMMIT", "0123456789abcdef0123456789abcdef01234567")
    corpo = (await cliente.get("/v2/version")).json()
    assert (corpo["api"], corpo["contrato"]) == (APP_VERSION, 2)
    assert corpo["commit"] == "0123456789abcdef0123456789abcdef01234567"
    assert sorted(item["modelo"] for item in corpo["leiautes"]) == sorted(COM_MOTOR)
    assert all(item["versao"] and item["pacote"] for item in corpo["leiautes"])

    monkeypatch.delenv("GIT_COMMIT")
    assert (await cliente.get("/v2/version")).json()["commit"] is None


# ---------------------------------------------------------------------------------------------- NF-e e NFC-e


@pytest.fixture
def enviados(transporte_falso):
    recebidos: list[bytes] = []

    async def autorizar(*, url, corpo, timeout_s):
        recebidos.append(corpo)
        return resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    yield recebidos
    registro_padrao.resetar()


async def _emitir(cliente, tenant, corpo, modelo):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


@pytest.mark.parametrize(
    ("modelo", "montar", "ambiente"),
    [
        ("nfe", pedido, "homologacao"),
        ("nfe", pedido, "simulacao"),
        ("nfce", pedido_nfce, "simulacao"),
    ],
)
async def test_onb_013_dhemi_antes_do_leiaute_instalado_e_recusado_sem_gastar_numero(
    cliente, tenant_pronto, enviados, sessao_db, modelo, montar, ambiente
) -> None:
    # 02h UTC do dia 7 ainda é dia 6 em Brasília.
    corpo = montar(ambiente=ambiente, dhEmi="2026-12-07T02:00:00+00:00")
    recusada = await _emitir(cliente, tenant_pronto, corpo, modelo)

    assert recusada.status_code == 422, recusada.text
    erro = recusada.json()
    assert (erro["codigo"], erro["retryable"]) == ("LEIAUTE_INDISPONIVEL_NA_DATA", False)
    assert erro["detalhes"] == [
        {
            "tag": "dhEmi",
            "recebido": "2026-12-06T23:00:00-03:00",
            "ambiente": "homologacao",
            "vigente_desde": "2026-12-07",
            "fonte": "NT 2025.002-RTC v1.61, cronograma da v1.60 (até), página 6",
        }
    ]
    assert enviados == []
    assert await sessao_db.scalar(select(func.count()).select_from(DocumentoV2)) == 0

    # A mesma referência, com data coberta, é aceita, e o número é o primeiro.
    corpo["dhEmi"] = "2026-12-07T03:00:00+00:00"
    aceita = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert aceita.status_code == 201, aceita.text
    assert aceita.json()["numero"] == 1


def _nota(dh_emi: str, tp_amb: str) -> bytes:
    return (
        f'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe><ide><dhEmi>{dh_emi}</dhEmi>'
        f"<tpAmb>{tp_amb}</tpAmb></ide></infNFe></NFe>"
    ).encode()


@pytest.mark.parametrize("dh_emi", ["2026-12-13T23:59:59-03:00", "2026-12-14T02:59:59+00:00"])
def test_onb_013_em_producao_vale_a_data_de_producao_em_brasilia(dh_emi) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        validacao.validar_xsd(_nota(dh_emi, "1"))
    assert erro.value.codigo == "LEIAUTE_INDISPONIVEL_NA_DATA"
    assert "14/12/2026" in str(erro.value.detalhe) and "producao" in str(erro.value.detalhe)
    # No dia da vigência o XML segue para o XSD, que recusa esta nota incompleta.
    with pytest.raises(validacao.ErroValidacaoNFe):
        validacao.validar_xsd(_nota("2026-12-13T23:00:00-04:00", "1"))


@pytest.mark.parametrize(
    "xml", [_nota("ontem", "1"), _nota("2020-01-01T00:00:00-03:00", "9"), b"<NFe/>"]
)
def test_onb_013_sem_data_ou_ambiente_legivel_quem_recusa_e_o_xsd(xml) -> None:
    with pytest.raises(validacao.ErroValidacaoNFe):
        validacao.validar_xsd(xml)
