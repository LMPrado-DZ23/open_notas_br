"""Vigência do leiaute por dia de transmissão e ambiente (ONB-002, ONB-013 item 5 e ONB-090).

- tabela: cada data está no trecho citado da fonte versionada, e o último pacote é o que o motor declara e valida;
- `/v2/capacidades?data=`: o leiaute de cada ambiente na data, com a fonte ou a pendência;
- NF-e e NFC-e: dia de transmissão sem pacote instalado é `LEIAUTE_INDISPONIVEL_NA_DATA`, sem número gasto nem envio; o
  `dhEmi` antigo não é motivo de recusa (a nota de contingência refeita está em `tests/test_v2_contingencia_nfe.py`).
"""

from __future__ import annotations

import html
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
        texto = html.unescape(re.sub(r"<[^>]+>", " ", arquivo.read_text(encoding="utf-8")))
    else:
        texto = PdfReader(arquivo).pages[linha.fonte.pagina - 1].extract_text()
    assert f"{linha.inicio:%d/%m/%Y}" in linha.fonte.trecho
    assert linha.fonte.trecho in " ".join(texto.split())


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
        ("nfse-nacional", PRODUCAO, date(2026, 12, 6), "1.01"),
        ("nfse-nacional", PRODUCAO, date(2026, 12, 7), "1.02"),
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
    assert na_data["gtve"] == {}
    # A municipal tem motor no v2: o pacote ABRASF 2.04, sem data de início em fonte versionada.
    for ambiente in ("producao", "homologacao"):
        municipal = na_data["nfse-municipal"][ambiente]
        assert (municipal["versao"], municipal["vigente_desde"]) == ("2.04", None)
        assert municipal["pendencia"].startswith("ABRASF 2.04")


async def test_onb_090_capacidades_sem_data_valem_hoje_em_brasilia(
    cliente, tenant_pronto, monkeypatch
) -> None:
    monkeypatch.setattr(documentos, "hoje_em_brasilia", lambda: date(2026, 12, 14))
    corpo = await _capacidades(cliente, tenant_pronto)
    assert corpo["data"] == "2026-12-14"
    nfe = next(m for m in corpo["modelos"] if m["modelo"] == "nfe")
    assert nfe["leiaute_na_data"]["producao"]["vigente_desde"] == "2026-12-14"


@pytest.mark.parametrize("data", ["14/12/2026", "0", "2026-12-14T00:00:00", "2026-02-30", ""])
async def test_onb_090_data_das_capacidades_e_so_aaaa_mm_dd(cliente, tenant_pronto, data) -> None:
    resposta = await cliente.get(
        "/v2/capacidades", params={"data": data}, headers=tenant_pronto["cabecalho"]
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


MODALIDADES = pytest.mark.parametrize(
    ("modelo", "montar", "ambiente"),
    [
        ("nfe", pedido, "homologacao"),
        ("nfe", pedido, "simulacao"),
        ("nfce", pedido_nfce, "simulacao"),
    ],
)


@MODALIDADES
async def test_onb_013_dhemi_anterior_ao_leiaute_sai_no_pacote_do_dia_da_transmissao(
    cliente, tenant_pronto, enviados, modelo, montar, ambiente
) -> None:
    """A SEFAZ aceita NF-e com até 30 dias (MOC 7.0, Anexo I, rejeição 228) e a valida no schema implantado."""
    corpo = montar(ambiente=ambiente, dhEmi="2026-12-05T10:00:00-03:00")
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert b"<dhEmi>2026-12-05T10:00:00-03:00</dhEmi>" in xml.content
    assert len(enviados) == (ambiente == "homologacao")


@MODALIDADES
async def test_onb_013_dia_de_transmissao_sem_leiaute_e_recusado_sem_gastar_numero(
    cliente, tenant_pronto, enviados, sessao_db, monkeypatch, modelo, montar, ambiente
) -> None:
    monkeypatch.setattr(validacao, "hoje_em_brasilia", lambda: date(2026, 12, 6))
    corpo = montar(ambiente=ambiente)
    recusada = await _emitir(cliente, tenant_pronto, corpo, modelo)

    assert recusada.status_code == 422, recusada.text
    erro = recusada.json()
    assert (erro["codigo"], erro["retryable"]) == ("LEIAUTE_INDISPONIVEL_NA_DATA", False)
    assert erro["detalhes"] == [
        {
            "data_transmissao": "2026-12-06",
            "ambiente": "homologacao",
            "vigente_desde": "2026-12-07",
            "fonte": "NT 2025.002-RTC v1.61, cronograma da v1.60 (até), página 6",
        }
    ]
    assert enviados == []
    assert await sessao_db.scalar(select(func.count()).select_from(DocumentoV2)) == 0

    # O mesmo pedido, no dia da implantação, é aceito, e o número é o primeiro.
    monkeypatch.setattr(validacao, "hoje_em_brasilia", lambda: date(2026, 12, 7))
    aceita = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert aceita.status_code == 201, aceita.text
    assert aceita.json()["numero"] == 1


def _nota(tp_amb: str) -> bytes:
    return (
        '<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe><ide>'
        f"<dhEmi>2026-12-10T14:30:00-03:00</dhEmi><tpAmb>{tp_amb}</tpAmb></ide></infNFe></NFe>"
    ).encode()


def test_onb_013_em_producao_vale_a_implantacao_em_producao(monkeypatch) -> None:
    monkeypatch.setattr(validacao, "hoje_em_brasilia", lambda: date(2026, 12, 13))
    with pytest.raises(ErroDeCliente) as erro:
        validacao.validar_xsd(_nota("1"))
    assert erro.value.codigo == "LEIAUTE_INDISPONIVEL_NA_DATA"
    assert "14/12/2026" in str(erro.value.detalhe) and "producao" in str(erro.value.detalhe)
    # No dia da implantação o XML segue para o XSD, que recusa esta nota incompleta, mesmo com `dhEmi` anterior.
    monkeypatch.setattr(validacao, "hoje_em_brasilia", lambda: date(2026, 12, 14))
    with pytest.raises(validacao.ErroValidacaoNFe):
        validacao.validar_xsd(_nota("1"))


@pytest.mark.parametrize("xml", [_nota("9"), b"<NFe/>"])
def test_onb_013_sem_ambiente_legivel_quem_recusa_e_o_xsd(monkeypatch, xml) -> None:
    monkeypatch.setattr(validacao, "hoje_em_brasilia", lambda: date(2020, 1, 1))
    with pytest.raises(validacao.ErroValidacaoNFe):
        validacao.validar_xsd(xml)


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
async def test_onb_090_leiaute_e_leiaute_na_data_nunca_divergem(
    cliente, tenant_pronto, ambiente
) -> None:
    """Uma fonte só: `leiaute` (com a vigência) e `leiaute_na_data` dizem o mesmo pacote e a mesma pendência, em todo
    modelo, ambiente e data — inclusive antes do primeiro pacote da tabela e depois do último."""
    fiscal = "homologacao" if ambiente == "simulacao" else ambiente
    datas = [
        "2024-10-29",
        "2024-10-30",
        "2026-12-06",
        "2026-12-07",
        "2026-12-08",
        "2026-12-14",
        "2030-01-01",
    ]
    for data in datas:
        corpo = await _capacidades(cliente, tenant_pronto, data=data, ambiente=ambiente)
        for modelo in corpo["modelos"]:
            leiaute = modelo["leiaute"]
            if leiaute is None:
                assert modelo["leiaute_na_data"] == {}, (modelo["modelo"], data)
                continue
            na_data = modelo["leiaute_na_data"].get(fiscal)
            caso = (modelo["modelo"], ambiente, data)
            if na_data is None:
                assert leiaute["vigencia"] == "desconhecida", caso
                continue
            assert leiaute["vigencia"] == "vigente", caso
            assert (leiaute["versao"], leiaute["pacote"]) == (
                na_data["versao"],
                na_data["pacote"],
            ), caso
            assert leiaute["pendencia"] == na_data["pendencia"], caso
            assert (na_data["fonte"] is None) == (
                leiaute["base"] == "pacote instalado; a fonte não publica a data de início"
            ), caso
