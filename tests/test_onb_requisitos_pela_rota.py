"""Requisitos ONB-010, 011, 012, 015, 072, 111 e 210 provados pela rota `/v2`, com PostgreSQL real e dublê de autorizador.

O texto de cada requisito está em `open-notas-br-requisitos-dz23.md` (§2.1, §2.2, §3.12 e §4). Cada teste prova uma
condição do requisito olhando o que **sai** para o autorizador (o XML que o dublê recebeu) ou o que a rota devolve e
grava; o id vai no nome do teste. A conferência de cada um é plantar o defeito em `app/` e ver o teste reprovar
(`docs/DECISOES.md`, 2026-12-19).
"""

from __future__ import annotations

import inspect
from decimal import Decimal

import pytest
from app.core.resiliencia import registro_padrao
from lxml import etree
from sqlalchemy import func, select

from tests.contrato_v2_comum import (
    cabecalho,
    item,
    pedido,
    pedido_nfce,
    referencia,
    resposta_homologacao,
    totais,
)
from tests.test_nfe_eventos_endpoints_rotas import catalogo

__all__ = ["catalogo"]

NS = "{http://www.portalfiscal.inf.br/nfe}"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
def enviados(transporte_falso) -> list[bytes]:
    """O dublê do autorizador: guarda cada envelope que recebe e autoriza a NF-e."""
    recebidos: list[bytes] = []

    async def autorizar(*, url, corpo, timeout_s):
        recebidos.append(corpo)
        return resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    return recebidos


async def _emitir(cliente, tenant, corpo, modelo="nfe"):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


def _nota_enviada(enviados: list[bytes]) -> etree._Element:
    assert len(enviados) == 1, "o autorizador devia ter recebido exatamente um envelope"
    return etree.fromstring(enviados[0]).find(f".//{NS}infNFe")


def _texto(no: etree._Element, caminho: str) -> str | None:
    return no.findtext("/".join(f"{NS}{parte}" for parte in caminho.split("/")))


async def _documentos_gravados(sessao_db) -> int:
    from app.db.models.contrato_v2 import DocumentoV2

    return await sessao_db.scalar(select(func.count()).select_from(DocumentoV2))


# ------------------------------------------------------------------------------------------ ONB-010


async def test_onb_010_valores_e_tributos_do_pedido_chegam_ao_autorizador_sem_troca(
    cliente, tenant_pronto, enviados
) -> None:
    """O DZ23 calcula: o que o pedido traz (CFOP, CST, base, alíquota, valor) é o que vai no XML, número por número."""
    itens = [
        item(
            CFOP="5405",
            qCom_dec="3.0000",
            vUnCom_cents=3000,
            vProd_cents=9000,
            ICMS={
                "orig": "2",
                "CST": "20",
                "modBC": "0",
                "pRedBC_ppm": 250000,
                "vBC_cents": 6750,
                "pICMS_ppm": 120000,
                "vICMS_cents": 810,
            },
            PIS={"CST": "01", "vBC_cents": 6750, "pPIS_ppm": 16500, "vPIS_cents": 111},
            COFINS={"CST": "01", "vBC_cents": 6750, "pCOFINS_ppm": 76000, "vCOFINS_cents": 513},
        )
    ]
    corpo = pedido(ambiente="homologacao", itens=itens)

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 201, resposta.text
    nota = _nota_enviada(enviados)
    assert _texto(nota, "det/prod/CFOP") == "5405"
    icms = nota.find(f".//{NS}ICMS20")
    assert [icms.findtext(f"{NS}{t}") for t in ("orig", "CST", "modBC")] == ["2", "20", "0"]
    assert [icms.findtext(f"{NS}{t}") for t in ("pRedBC", "vBC", "pICMS", "vICMS")] == [
        "25.0000",
        "67.50",
        "12.0000",
        "8.10",
    ]
    pis = nota.find(f".//{NS}PISAliq")
    assert [pis.findtext(f"{NS}{t}") for t in ("CST", "vBC", "pPIS", "vPIS")] == [
        "01",
        "67.50",
        "1.6500",
        "1.11",
    ]
    cofins = nota.find(f".//{NS}COFINSAliq")
    assert [cofins.findtext(f"{NS}{t}") for t in ("vBC", "pCOFINS", "vCOFINS")] == [
        "67.50",
        "7.6000",
        "5.13",
    ]
    total = nota.find(f".//{NS}ICMSTot")
    esperado = totais(itens)
    assert total.findtext(f"{NS}vICMS") == f"{Decimal(esperado['vICMS_cents']) / 100:.2f}"
    assert total.findtext(f"{NS}vNF") == f"{Decimal(esperado['vNF_cents']) / 100:.2f}"


@pytest.mark.parametrize(
    "mudar",
    [
        pytest.param(lambda i: i["ICMS"].pop("CST"), id="icms_completo_mas_sem_cst"),
        pytest.param(lambda i: i.pop("CFOP"), id="sem_cfop"),
        pytest.param(lambda i: i["PIS"].pop("CST"), id="pis_sem_cst"),
        pytest.param(lambda i: i["COFINS"].pop("CST"), id="cofins_sem_cst"),
        pytest.param(lambda i: i["ICMS"].pop("pICMS_ppm"), id="cst_00_sem_aliquota"),
        pytest.param(lambda i: i["ICMS"].pop("vBC_cents"), id="cst_00_sem_base"),
    ],
)
async def test_onb_010_nunca_escolhe_cst_cfop_aliquota_nem_base_pedido_sem_eles_e_recusado(
    cliente, tenant_pronto, enviados, sessao_db, mudar
) -> None:
    corpo = pedido(ambiente="homologacao")
    mudar(corpo["itens"][0])

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert enviados == [], "nada foi enviado ao autorizador"
    assert await _documentos_gravados(sessao_db) == 0


@pytest.mark.parametrize(
    ("mudar", "codigo", "tag"),
    [
        pytest.param(
            lambda c: c["itens"][0]["ICMS"].update(vICMS_cents=1701),
            "TRIBUTO_INCONSISTENTE",
            "vICMS",
            id="icms_um_centavo_acima",
        ),
        pytest.param(
            lambda c: c["itens"][0]["PIS"].update(vPIS_cents=164),
            "TRIBUTO_INCONSISTENTE",
            "vPIS",
            id="pis_um_centavo_abaixo",
        ),
        pytest.param(
            lambda c: c["total"].update(vNF_cents=c["total"]["vNF_cents"] + 1),
            "TOTAL_DIVERGENTE",
            "vNF",
            id="total_um_centavo_acima",
        ),
    ],
)
async def test_onb_010_nunca_troca_numero_que_veio_recusa_com_o_esperado_e_nao_corrige(
    cliente, tenant_pronto, enviados, sessao_db, mudar, codigo, tag
) -> None:
    corpo = pedido(ambiente="homologacao")
    mudar(corpo)

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == codigo
    assert resposta.json()["detalhes"][0]["tag"].split("/")[-1] == tag
    assert enviados == [], "o número errado não é corrigido: nada sai"
    assert await _documentos_gravados(sessao_db) == 0


async def test_onb_010_o_caminho_v2_nao_chama_o_motor_tributario(
    cliente, tenant_pronto, enviados, monkeypatch
) -> None:
    """`/v1/tributario/*` calcula; a emissão pelo `/v2` não passa por nenhuma função de cálculo dele."""
    import app.tax.integracao_emissao as integracao_emissao
    from app.tributario import calculo, reforma, regimes, simples, simples_previa, simulacao

    chamadas: list[str] = []

    def proibida(nome: str):
        def chamar(*args, **kwargs):
            chamadas.append(nome)
            raise AssertionError(f"o /v2 chamou o motor tributário: {nome}")

        return chamar

    alvos = 0
    for modulo in (
        calculo,
        reforma,
        regimes,
        simples,
        simples_previa,
        simulacao,
        integracao_emissao,
    ):
        for nome, funcao in vars(modulo).items():
            if inspect.isfunction(funcao) and funcao.__module__ == modulo.__name__:
                monkeypatch.setattr(modulo, nome, proibida(f"{modulo.__name__}.{nome}"))
                alvos += 1
    assert alvos > 10, "a barreira precisa cobrir o motor inteiro"

    resposta = await _emitir(cliente, tenant_pronto, pedido(ambiente="homologacao"))

    assert resposta.status_code == 201, resposta.text
    assert chamadas == []


# ------------------------------------------------------------------------------------------ ONB-011


async def test_onb_011_unidades_do_pedido_viram_as_casas_do_leiaute_no_xml(
    cliente, tenant_pronto, enviados
) -> None:
    """Dinheiro `_cents` -> 2 casas; `_ppm` -> 4 casas; quantidade e valor unitário nas casas do pedido/leiaute."""
    itens = [
        item(),
        item(
            cProd="SKU2",
            qCom_dec="3",
            vUnCom_cents=None,
            vUnCom_dec="3.3333333333",
            vProd_cents=1000,
            ICMS={
                "orig": "1",
                "CST": "20",
                "modBC": "3",
                "pRedBC_ppm": 333300,
                "vBC_cents": 667,
                "pICMS_ppm": 120000,
                "vICMS_cents": 80,
            },
            PIS={"CST": "07"},
            COFINS={"CST": "99", "vBC_cents": 1000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 30},
        ),
    ]
    corpo = pedido(ambiente="homologacao", itens=itens)

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 201, resposta.text
    dets = _nota_enviada(enviados).findall(f"{NS}det")
    primeiro, segundo = dets
    assert _texto(primeiro, "prod/vProd") == "100.00"
    assert _texto(primeiro, "prod/qCom") == "2.0000"
    assert _texto(primeiro, "prod/vUnCom") == "50.0000000000"
    assert primeiro.findtext(f".//{NS}ICMS00/{NS}pICMS") == "17.0000"
    assert primeiro.findtext(f".//{NS}ICMS00/{NS}vICMS") == "17.00"
    assert primeiro.findtext(f".//{NS}PISAliq/{NS}pPIS") == "1.6500"
    assert primeiro.findtext(f".//{NS}COFINSAliq/{NS}pCOFINS") == "7.6000"
    assert _texto(segundo, "prod/vProd") == "10.00"
    assert _texto(segundo, "prod/qCom") == "3.0000"
    assert _texto(segundo, "prod/vUnCom") == "3.3333333333"
    assert segundo.findtext(f".//{NS}ICMS20/{NS}pRedBC") == "33.3300"
    assert segundo.findtext(f".//{NS}ICMS20/{NS}vBC") == "6.67"
    assert segundo.findtext(f".//{NS}COFINSOutr/{NS}vCOFINS") == "0.30"


@pytest.mark.parametrize(
    ("mudar", "campo"),
    [
        pytest.param(
            lambda i: i.update(vProd_cents=10000.5), "vProd_cents", id="centavos_fracionario"
        ),
        pytest.param(
            lambda i: i["ICMS"].update(pICMS_ppm=170000.5), "pICMS_ppm", id="ppm_fracionario"
        ),
        pytest.param(lambda i: i.update(qCom_dec="2.00001"), "qCom_dec", id="quantidade_5_casas"),
        pytest.param(lambda i: i.update(qCom_dec=2.0), "qCom_dec", id="quantidade_float"),
        pytest.param(
            lambda i: i["ICMS"].update(pICMS_ppm=1_000_001), "pICMS_ppm", id="ppm_acima_do_teto"
        ),
    ],
)
async def test_onb_011_numero_fora_da_escala_do_pedido_e_recusado_sem_arredondar(
    cliente, tenant_pronto, enviados, sessao_db, mudar, campo
) -> None:
    corpo = pedido(ambiente="homologacao")
    mudar(corpo["itens"][0])

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert campo in resposta.text
    assert enviados == []
    assert await _documentos_gravados(sessao_db) == 0


async def test_onb_011_data_e_hora_vao_em_iso_8601_com_fuso_e_sem_fuso_e_recusada(
    cliente, tenant_pronto, enviados, sessao_db
) -> None:
    sem_fuso = pedido(ambiente="homologacao", dhEmi="2026-12-10T14:30:00")
    recusada = await _emitir(cliente, tenant_pronto, sem_fuso)
    assert recusada.status_code == 422 and "dhEmi" in recusada.text
    assert enviados == [] and await _documentos_gravados(sessao_db) == 0

    com_fuso = pedido(ambiente="homologacao", dhEmi="2026-12-10T14:30:00-03:00")
    aceita = await _emitir(cliente, tenant_pronto, com_fuso)
    assert aceita.status_code == 201, aceita.text
    assert _texto(_nota_enviada(enviados), "ide/dhEmi") == "2026-12-10T14:30:00-03:00"


# ------------------------------------------------------------------------------------------ ONB-012


async def test_onb_012_nome_do_campo_e_a_tag_do_leiaute_mais_o_sufixo_da_unidade(
    cliente, tenant_pronto, enviados
) -> None:
    """A tradução é mecânica: `<tag>_cents|_ppm|_dec` vira `<tag>` do mesmo grupo, e texto/código não leva sufixo."""
    corpo = pedido(ambiente="homologacao")
    itens = corpo["itens"][0]
    esperado = {
        ("det/prod/cProd", itens["cProd"]),
        ("det/prod/NCM", itens["NCM"]),
        ("det/prod/CFOP", itens["CFOP"]),
        ("det/prod/uCom", itens["uCom"]),
        ("det/prod/vProd", "100.00"),  # vProd_cents
        ("det/imposto/ICMS/ICMS00/orig", itens["ICMS"]["orig"]),
        ("det/imposto/ICMS/ICMS00/CST", itens["ICMS"]["CST"]),
        ("det/imposto/ICMS/ICMS00/modBC", itens["ICMS"]["modBC"]),
        ("det/imposto/ICMS/ICMS00/vBC", "100.00"),  # vBC_cents
        ("det/imposto/ICMS/ICMS00/pICMS", "17.0000"),  # pICMS_ppm
        ("det/imposto/ICMS/ICMS00/vICMS", "17.00"),  # vICMS_cents
        ("det/imposto/PIS/PISAliq/pPIS", "1.6500"),  # pPIS_ppm
        ("det/imposto/PIS/PISAliq/vPIS", "1.65"),  # vPIS_cents
        ("det/imposto/COFINS/COFINSAliq/pCOFINS", "7.6000"),  # pCOFINS_ppm
        ("det/imposto/COFINS/COFINSAliq/vCOFINS", "7.60"),  # vCOFINS_cents
        ("total/ICMSTot/vNF", "100.00"),  # vNF_cents
    }

    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 201

    nota = _nota_enviada(enviados)
    for caminho, valor in sorted(esperado):
        assert _texto(nota, caminho) == valor, caminho


@pytest.mark.parametrize(
    "mudar",
    [
        pytest.param(lambda i: i["ICMS"].update(pICMS_cents=17), id="sufixo_de_outra_unidade"),
        pytest.param(lambda i: i["ICMS"].update(vICMS=17), id="tag_sem_sufixo"),
        pytest.param(lambda i: i.update(valor_do_imposto_cents=17), id="nome_inventado"),
        pytest.param(lambda i: i.update(vProd=100), id="dinheiro_sem_sufixo"),
        pytest.param(lambda i: i["PIS"].update(pPIS=1.65), id="percentual_sem_sufixo"),
    ],
)
async def test_onb_012_campo_fora_do_padrao_tag_mais_sufixo_e_recusado_nao_ignorado(
    cliente, tenant_pronto, enviados, sessao_db, mudar
) -> None:
    corpo = pedido(ambiente="homologacao")
    mudar(corpo["itens"][0])

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert "Extra inputs are not permitted" in resposta.text
    assert enviados == [] and await _documentos_gravados(sessao_db) == 0


# ------------------------------------------------------------------------------------------ ONB-015


async def test_onb_015_calculo_e_guardado_e_devolvido_igual_sem_ser_interpretado(
    cliente, tenant_pronto, enviados
) -> None:
    """Os três campos voltam como vieram na emissão, na leitura e na repetição; motor e arredondamento são opacos."""
    corpo = pedido(ambiente="homologacao")
    corpo["calculo"] = {
        "id": "snapshot-qualquer-nao-e-lido",
        "motor": "fiscal-engine:v99-que-o-open-notas-nao-conhece",
        "arredondamento": "regra-futura-do-dz23",
    }

    emitida = await _emitir(cliente, tenant_pronto, corpo)
    assert emitida.status_code == 201, emitida.text
    lida = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    repetida = await _emitir(cliente, tenant_pronto, corpo)

    for resposta in (emitida, lida, repetida):
        assert resposta.json()["calculo"] == corpo["calculo"], resposta.request.method
    assert repetida.json()["ja_existia"] is True
    assert len(enviados) == 1


@pytest.mark.parametrize(
    "mudar",
    [
        pytest.param(lambda c: c.pop("calculo"), id="sem_calculo"),
        pytest.param(lambda c: c["calculo"].pop("id"), id="sem_id"),
        pytest.param(lambda c: c["calculo"].pop("motor"), id="sem_motor"),
        pytest.param(lambda c: c["calculo"].pop("arredondamento"), id="sem_arredondamento"),
        pytest.param(lambda c: c["calculo"].update(extra="x"), id="campo_a_mais"),
    ],
)
async def test_onb_015_todo_pedido_leva_os_tres_campos_do_calculo(
    cliente, tenant_pronto, enviados, sessao_db, mudar
) -> None:
    corpo = pedido(ambiente="homologacao")
    mudar(corpo)

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert "calculo" in resposta.text
    assert enviados == [] and await _documentos_gravados(sessao_db) == 0


# ---------------------------------------------------------------------------- NFC-e (010, 011, 012, 015)
# O mesmo requisito vale para o modelo 65: sem endereço do autorizador para a NFC-e, a emissão é em simulação e o XML
# é lido pela rota `/xml` (o mesmo montador do XML assinado e enviado).


async def _nfce_emitida(cliente, tenant, corpo) -> etree._Element:
    resposta = await _emitir(cliente, tenant, corpo, "nfce")
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado" and resposta.json()["chave"][20:22] == "65"
    xml = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert xml.status_code == 200
    return etree.fromstring(xml.content).find(f".//{NS}infNFe")


async def test_onb_010_onb_011_onb_012_nfce_valores_unidades_e_tags_do_pedido_chegam_ao_xml(
    cliente, tenant_pronto
) -> None:
    corpo = pedido_nfce(
        itens=[
            item(
                CFOP="5103",
                qCom_dec="3.0000",
                vUnCom_cents=3000,
                vProd_cents=9000,
                ICMS={
                    "orig": "2",
                    "CST": "20",
                    "modBC": "0",
                    "pRedBC_ppm": 250000,
                    "vBC_cents": 6750,
                    "pICMS_ppm": 120000,
                    "vICMS_cents": 810,
                },
                PIS={"CST": "01", "vBC_cents": 6750, "pPIS_ppm": 16500, "vPIS_cents": 111},
                COFINS={"CST": "01", "vBC_cents": 6750, "pCOFINS_ppm": 76000, "vCOFINS_cents": 513},
            )
        ]
    )
    corpo["total"] = totais(corpo["itens"])

    nota = await _nfce_emitida(cliente, tenant_pronto, corpo)

    assert _texto(nota, "det/prod/CFOP") == "5103"
    assert _texto(nota, "det/prod/vProd") == "90.00"
    assert _texto(nota, "det/prod/qCom") == "3.0000"
    icms = nota.find(f".//{NS}ICMS20")
    assert [icms.findtext(f"{NS}{t}") for t in ("orig", "CST", "modBC")] == ["2", "20", "0"]
    assert [icms.findtext(f"{NS}{t}") for t in ("pRedBC", "vBC", "pICMS", "vICMS")] == [
        "25.0000",
        "67.50",
        "12.0000",
        "8.10",
    ]
    assert nota.findtext(f".//{NS}PISAliq/{NS}pPIS") == "1.6500"
    assert nota.findtext(f".//{NS}COFINSAliq/{NS}vCOFINS") == "5.13"


@pytest.mark.parametrize(
    ("mudar", "codigo"),
    [
        pytest.param(
            lambda c: c["itens"][0]["ICMS"].update(vICMS_cents=1701),
            "TRIBUTO_INCONSISTENTE",
            id="icms_inconsistente",
        ),
        pytest.param(
            lambda c: c["total"].update(vNF_cents=c["total"]["vNF_cents"] + 1),
            "TOTAL_DIVERGENTE",
            id="total_divergente",
        ),
        pytest.param(lambda c: c["itens"][0]["ICMS"].pop("CST"), "PEDIDO_INVALIDO", id="sem_cst"),
        pytest.param(lambda c: c["itens"][0].pop("CFOP"), None, id="sem_cfop"),
        pytest.param(
            lambda c: c["itens"][0]["ICMS"].update(pICMS_cents=17), None, id="sufixo_errado"
        ),
        pytest.param(
            lambda c: c["itens"][0].update(vProd_cents=10000.5), None, id="centavos_float"
        ),
        pytest.param(lambda c: c.pop("calculo"), None, id="sem_calculo"),
        pytest.param(lambda c: c["calculo"].pop("id"), None, id="calculo_sem_id"),
        pytest.param(lambda c: c["calculo"].pop("motor"), None, id="calculo_sem_motor"),
        pytest.param(
            lambda c: c["calculo"].pop("arredondamento"), None, id="calculo_sem_arredondamento"
        ),
        pytest.param(lambda c: c["itens"][0].update(qCom_dec="2.00001"), None, id="qcom_5_casas"),
        pytest.param(lambda c: c.update(dhEmi="2026-12-10T14:30:00"), None, id="dhemi_sem_fuso"),
    ],
)
async def test_onb_010_onb_011_onb_012_onb_015_nfce_pedido_fora_do_contrato_e_recusado_sem_gravar(
    cliente, tenant_pronto, sessao_db, mudar, codigo
) -> None:
    corpo = pedido_nfce()
    mudar(corpo)

    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfce")

    assert resposta.status_code == 422, resposta.text
    if codigo:
        assert resposta.json()["codigo"] == codigo
    assert await _documentos_gravados(sessao_db) == 0


async def test_onb_015_nfce_calculo_e_devolvido_igual_na_emissao_e_na_leitura(
    cliente, tenant_pronto
) -> None:
    corpo = pedido_nfce()
    corpo["calculo"] = {"id": "qualquer", "motor": "motor-x:v9", "arredondamento": "regra-y"}

    emitida = await _emitir(cliente, tenant_pronto, corpo, "nfce")
    lida = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )

    assert emitida.json()["calculo"] == lida.json()["calculo"] == corpo["calculo"]


# ------------------------------------------------------------------------------------------ ONB-072


async def test_onb_072_cnpj_base_diferente_do_certificado_e_422_antes_de_transmitir(
    cliente, tenant_pronto, enviados, sessao_db
) -> None:
    from app.db.models.invoice import FiscalDocument, Invoice

    emitente = {**pedido()["emitente"], "cnpj": "99888777000100"}
    corpo = pedido(ambiente="homologacao", emitente=emitente)

    resposta = await _emitir(cliente, tenant_pronto, corpo)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
    assert enviados == [], "recusa local, antes de transmitir"
    for tabela in (FiscalDocument, Invoice):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0


async def test_onb_072_filial_do_mesmo_cnpj_base_e_aceita(cliente, tenant_pronto, enviados) -> None:
    """Só as 8 primeiras posições contam: outro estabelecimento da mesma raiz usa o mesmo A1."""
    from notasbr.cadastros import dv_cnpj

    corpo14 = f"{pedido()['emitente']['cnpj'][:8]}0002"
    filial = corpo14 + dv_cnpj(corpo14)
    emitente = {**pedido()["emitente"], "cnpj": filial}
    resposta = await _emitir(
        cliente, tenant_pronto, pedido(ambiente="homologacao", emitente=emitente)
    )

    assert resposta.status_code == 201, resposta.text
    assert len(enviados) == 1


async def test_onb_072_o_cofre_so_devolve_metadados_nunca_o_pfx_nem_a_senha(
    cliente, tenant_pronto
) -> None:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    cab = tenant_pronto["cabecalho"]
    lista = await cliente.get("/v1/me/certificados", headers=cab)
    saude = await cliente.get("/v1/me/certificados/saude", headers=cab)
    exportacao = await cliente.get("/v1/me/exportacao", headers=cab)

    assert lista.status_code == saude.status_code == exportacao.status_code == 200
    (certificado,) = lista.json()
    # Só metadados: lista fechada de campos (CNPJ, validade, impressão digital...), nada de PFX nem senha.
    assert set(certificado) == {
        "id",
        "apelido",
        "cnpj",
        "subject_cn",
        "emissor",
        "numero_serie",
        "valido_de",
        "valido_ate",
        "fingerprint_sha256",
        "ativo",
        "created_at",
        "dias_restantes",
    }

    def chaves(valor) -> set[str]:
        if isinstance(valor, dict):
            return {str(k).lower() for k in valor} | set().union(
                *(chaves(v) for v in valor.values())
            )
        if isinstance(valor, list):
            return set().union(*(chaves(v) for v in valor)) if valor else set()
        return set()

    for resposta in (lista, saude, exportacao):
        nomes = chaves(resposta.json())
        assert not [n for n in nomes if any(t in n for t in ("pfx", "senha", "privada", "segredo"))]
        for segredo in (SENHA, b"PRIVATE KEY", gerar_pfx()[:64]):
            assert segredo not in resposta.content


# ------------------------------------------------------------------------------------------ ONB-111


async def test_onb_111_cancelamento_da_nfce_e_transmitido_110111_com_o_protocolo_do_evento(
    cliente, tenant_pronto, catalogo, transporte_falso
) -> None:
    import re

    from tests.nfe_comum import ecoar, retorno_evento
    from tests.test_nfce_eventos_endpoints_rotas import _pedido

    eventos: list[bytes] = []

    async def sefaz(*, url, corpo, timeout_s):
        if b"<enviNFe" in corpo:
            return resposta_homologacao(corpo)
        eventos.append(corpo)
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo).group(1).decode()
        return ecoar(retorno_evento(chave=chave, protocolo="135260000000099"), corpo)

    transporte_falso["impl"] = sefaz
    corpo = _pedido("SP", "homologacao")
    emitida = await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitida.status_code == 201, emitida.text
    chave, protocolo_da_autorizacao = emitida.json()["chave"], emitida.json()["prova"]["nProt"]
    assert chave[20:22] == "65"

    cancelamento = await cliente.post(
        f"/v2/nfce/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": referencia(),
            "dados": {"justificativa": "Consumidor desistiu da compra no caixa"},
        },
        headers=tenant_pronto["cabecalho"],
    )

    assert cancelamento.status_code == 201, cancelamento.text
    registro = cancelamento.json()
    assert registro["estado"] == "registrado"
    assert registro["prova_evento"]["tpEvento"] == "110111"
    assert registro["prova_evento"]["cStat"] == "135"
    assert registro["prova_evento"]["nProt"] == "135260000000099"
    # O que saiu: o evento 110111 desta chave, com o protocolo de autorização da NFC-e e a justificativa.
    assert len(eventos) == 1
    inf = etree.fromstring(eventos[0]).find(f".//{NS}infEvento")
    assert inf.findtext(f"{NS}tpEvento") == "110111"
    assert inf.findtext(f"{NS}chNFe") == chave
    assert inf.findtext(f".//{NS}nProt") == protocolo_da_autorizacao
    assert inf.findtext(f".//{NS}xJust") == "Consumidor desistiu da compra no caixa"
    # A nota passa a cancelada e o XML do evento, com o retorno do autorizador, é servido pela rota.
    doc = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert doc.json()["estado"] == "cancelado"
    xml = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    raiz = etree.fromstring(xml.content)
    assert raiz.tag == f"{NS}procEventoNFe"
    assert raiz.find(f"{NS}retEvento/{NS}infEvento/{NS}nProt").text == "135260000000099"


# ------------------------------------------------------------------------------------------ ONB-032


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_onb_032_leitura_igual_a_emissao_e_ausente_e_null(
    modelo, cliente, tenant_pronto
) -> None:
    """Prova, autoridade, ambiente e leiaute: o GET repete o POST, e o que a autoridade não disse é `null`."""
    cab = tenant_pronto["cabecalho"]
    montar = {"nfe": pedido, "nfce": pedido_nfce}[modelo]
    for cenario, estado in (("autorizar", "autorizado"), ("rejeitar", "rejeitado")):
        corpo = montar(cenario_simulacao=cenario)
        emitida = (await _emitir(cliente, tenant_pronto, corpo, modelo)).json()
        assert emitida["estado"] == estado
        lida = (
            await cliente.get(f"/v2/{modelo}/documentos/{corpo['referencia']}", headers=cab)
        ).json()
        for campo in ("prova", "autoridade", "ambiente", "leiaute", "rejeicao"):
            assert lida[campo] == emitida[campo], campo
        assert lida["leiaute"]["versao"] == "4.00"
        if estado == "rejeitado":
            assert lida["prova"] and set(lida["prova"].values()) == {None}


# ------------------------------------------------------------------------------------------ ONB-210

MODELOS_FUTUROS = ("nf3e", "nfag", "bpe", "gtve")


async def test_onb_210_modelos_futuros_aparecem_em_capacidades_e_nenhuma_rota_finge_funcionar(
    cliente, tenant_pronto
) -> None:
    """Sem motor, o modelo é listado com `motor: false` e toda rota responde 501; com motor, a rota funciona."""
    cab = tenant_pronto["cabecalho"]
    capacidades = (await cliente.get("/v2/capacidades", headers=cab)).json()
    por_modelo = {m["modelo"]: m for m in capacidades["modelos"]}
    assert set(MODELOS_FUTUROS) <= set(por_modelo)
    assert all(m["motor"] is m["motor_v2"] for m in capacidades["modelos"])

    sem_motor = [m for m in MODELOS_FUTUROS if por_modelo[m]["motor"] is False]
    assert sem_motor, "o teste só vale enquanto algum modelo futuro está sem motor"
    for modelo in MODELOS_FUTUROS:
        corpo = pedido()
        respostas = [
            await cliente.post(
                f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo)
            ),
            await cliente.get(f"/v2/{modelo}/documentos/{corpo['referencia']}", headers=cab),
            await cliente.get(f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=cab),
            await cliente.get(
                f"/v2/{modelo}/documentos/{corpo['referencia']}/eventos", headers=cab
            ),
        ]
        codigos = [(r.status_code, r.json().get("codigo")) for r in respostas]
        if por_modelo[modelo]["motor"] is False:
            assert por_modelo[modelo]["ambientes"] == [], modelo
            assert codigos == [(501, "MODELO_SEM_MOTOR")] * 4, modelo
        else:
            # Com motor, a leitura de referência inexistente é 404 do documento, nunca 501 de "sem motor".
            assert (501, "MODELO_SEM_MOTOR") not in codigos, modelo
            assert codigos[1][0] == 404, modelo
