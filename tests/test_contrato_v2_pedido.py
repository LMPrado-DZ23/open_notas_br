"""Conferências do pedido v2 e da prova (ONB-011 a ONB-015 e ONB-031), sem banco e sem rede.

Cada recusa leva o código do catálogo e a lista `detalhes` com o item, a tag, o esperado e o recebido.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.contrato_v2 import prova as provas
from app.contrato_v2.pedido import PedidoV2In, arredonda_par, converter, hash_canonico
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.base import digito_verificador

from tests.contrato_v2_comum import item, pedido, pedido_nfce


def _recusa(corpo: dict, modelo: str = "55") -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    return exc.value


def _com_item(**campos) -> dict:
    return pedido(itens=[item(**campos)])


# ------------------------------------------------------------------ arredondamento e hash


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [("2.5", 2), ("3.5", 4), ("2.4999", 2), ("2.5001", 3), ("-2.5", -2)],
)
def test_arredonda_par_segue_nbr5891(valor, esperado):
    assert arredonda_par(Decimal(valor)) == esperado


def test_hash_canonico_ignora_ordem_das_chaves():
    assert hash_canonico({"a": 1, "b": 2}) == hash_canonico({"b": 2, "a": 1})
    assert hash_canonico({"a": 1}) != hash_canonico({"a": 2})


# ------------------------------------------------------------------ esquema e unidades (ONB-011/012)


def test_campo_desconhecido_e_recusado_nunca_ignorado():
    with pytest.raises(ValueError):
        PedidoV2In.model_validate({**pedido(), "vFrete_cents": 100})


def test_ppm_fora_da_faixa_e_recusado():
    corpo = _com_item()
    corpo["itens"][0]["ICMS"]["pICMS_ppm"] = 1_000_001
    with pytest.raises(ValueError):
        PedidoV2In.model_validate(corpo)


def test_conversao_de_unidades_sem_float():
    # ONB-012: nome da tag do leiaute + sufixo de unidade (`pICMS_ppm`, `vICMS_cents`) traduzido sem float.
    convertido = converter(PedidoV2In.model_validate(pedido()), modelo_codigo="55")
    imposto = convertido.conteudo.det[0]["imposto"]
    icms = imposto["ICMS"]["ICMS00"]
    # `Decimal("17") == Decimal("17.0000")`: só o texto prova a escala do leiaute (4 casas na alíquota, 2 no valor).
    assert isinstance(icms["pICMS"], Decimal) and str(icms["pICMS"]) == "17.0000"
    assert isinstance(icms["vICMS"], Decimal) and str(icms["vICMS"]) == "17.00"
    assert str(imposto["PIS"]["PISAliq"]["pPIS"]) == "1.6500"
    assert str(imposto["COFINS"]["COFINSAliq"]["vCOFINS"]) == "7.60"
    assert convertido.pedido.itens[0].valor_unitario == Decimal("50")


# ------------------------------------------------------------------ produto


def test_valor_unitario_exatamente_um():
    erro = _recusa(_com_item(vUnCom_cents=None))
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO
    assert erro.extras["detalhes"][0]["campo"] == "vUnCom"


def test_quantidade_zero_e_recusada():
    erro = _recusa(_com_item(qCom_dec="0", vProd_cents=0))
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO


def test_vprod_diferente_de_quantidade_vezes_unitario():
    erro = _recusa(_com_item(vProd_cents=10002))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    assert erro.extras["detalhes"][0] == {
        "item": 1,
        "tag": "vProd",
        "regra": "vProd = qCom x vUnCom, com tolerância de 1 centavo (MOC 7.0, Anexo I, I11-10 (629), nota *4)",
        "esperado": 10000,
        "recebido": 10002,
    }


@pytest.mark.parametrize(
    ("quantidade", "preco", "aceitos"),
    [
        # Empate exato: 14,985 e 0,125. Passam o centavo par e o de cima, e mais nenhum.
        ("0.5", 2997, {1498, 1499}),
        ("0.5", 25, {12, 13}),
        ("0.250", 2994, {748, 749}),
        # Sem empate (10,3155): um centavo para cada lado.
        ("0.345", 2990, {1031, 1032, 1033}),
        ("2", 5000, {9999, 10000, 10001}),
    ],
)
def test_vprod_dentro_da_tolerancia_do_moc(quantidade, preco, aceitos):
    """MOC 7.0, Anexo I, I11-10 (629), nota (*4): R$ 0,01 para mais ou para menos. O total segue a soma exata do informado."""
    for valor in range(min(aceitos) - 3, max(aceitos) + 4):
        corpo = pedido_nfce()
        linha = corpo["itens"][0]
        linha |= {"qCom_dec": quantidade, "vUnCom_cents": preco, "vProd_cents": valor}
        linha |= {"ICMS": {"orig": "0", "CST": "41"}}
        for tributo in ("PIS", "COFINS"):
            linha[tributo] = {"CST": "07"}
        corpo["itens"] = [linha]
        corpo["total"] = dict.fromkeys(
            ("vBC_cents", "vICMS_cents", "vDesc_cents", "vPIS_cents", "vCOFINS_cents"), 0
        ) | {"vProd_cents": valor, "vNF_cents": valor}
        corpo["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": valor}]}
        if valor in aceitos:
            convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="65")
            assert convertido.conteudo.det[0]["prod"]["vProd"] == Decimal(valor) / 100
            # O total não tem tolerância (W07-10 e W16-10): o da conta, quando é outro, é recusado.
            corpo["total"]["vProd_cents"] = valor + 1
            assert _recusa(corpo, "65").codigo == CodigoErro.TOTAL_DIVERGENTE
        else:
            detalhe = _recusa(corpo, "65").extras["detalhes"][0]
            assert (detalhe["tag"], detalhe["recebido"]) == ("vProd", valor)


def test_desconto_maior_que_o_produto():
    corpo = _com_item(vDesc_cents=10001)
    corpo["total"]["vNF_cents"] = (
        0  # o esquema não aceita total negativo; o desconto é o que se testa
    )
    corpo["pag"]["detPag"][0]["vPag_cents"] = 0
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    assert erro.extras["detalhes"][0]["tag"] == "vDesc"


# ------------------------------------------------------------------ ICMS


def test_icms_exige_exatamente_cst_ou_csosn():
    erro = _recusa(_com_item(ICMS={"orig": "0", "CST": "00", "CSOSN": "102"}))
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO


def test_crt_3_com_csosn_nao_e_recusado():
    """N12a-10 (591) é facultativa da UF: vira o aviso `CSOSN_FORA_DO_SIMPLES`."""
    corpo = _com_item(ICMS={"orig": "0", "CSOSN": "102"})
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    assert "ICMSSN102" in convertido.conteudo.det[0]["imposto"]["ICMS"]


def test_crt_1_com_cst_nao_e_recusado():
    """N12-20 (590) é facultativa da UF: vira o aviso `CST_NO_SIMPLES_NACIONAL`."""
    corpo = pedido()
    corpo["emitente"]["crt"] = "1"
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    assert "ICMS00" in convertido.conteudo.det[0]["imposto"]["ICMS"]


def test_csosn_inexistente_no_xsd_e_regra_de_leiaute():
    corpo = _com_item(ICMS={"orig": "0", "CSOSN": "999"})
    corpo["emitente"]["crt"] = "1"
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    assert erro.extras["detalhes"][0]["recebido"] == "999"


def test_csosn_500_e_montado_no_grupo_do_xsd():
    corpo = _com_item(ICMS={"orig": "0", "CSOSN": "500"})
    corpo["emitente"]["crt"] = "1"
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    assert "ICMSSN500" in convertido.conteudo.det[0]["imposto"]["ICMS"]


def test_csosn_102_nao_tem_base_nem_aliquota():
    corpo = _com_item(ICMS={"orig": "0", "CSOSN": "102", "vBC_cents": 1})
    corpo["emitente"]["crt"] = "1"
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE


def test_cst_10_sem_os_campos_de_st_e_recusado_pelo_xsd():
    erro = _recusa(_com_item(ICMS={"orig": "0", "CST": "10"}))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    tags = {d["tag"] for d in erro.extras["detalhes"]}
    assert "imposto/ICMS/ICMS10/modBCST" in tags and "imposto/ICMS/ICMS10/vICMSST" in tags


def test_cst_40_nao_tem_valores():
    erro = _recusa(_com_item(ICMS={"orig": "0", "CST": "40", "vICMS_cents": 1}))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE


def test_cst_00_exige_grupo_completo_e_nao_tem_reducao():
    erro = _recusa(_com_item(ICMS={"orig": "0", "CST": "00", "pRedBC_ppm": 1, "vBC_cents": 10000}))
    regras = [d["regra"] for d in erro.extras["detalhes"]]
    tags = {d["tag"] for d in erro.extras["detalhes"] if d["recebido"] is None}
    assert any("o grupo ICMS00 não tem pRedBC" in r for r in regras)
    assert {
        "imposto/ICMS/ICMS00/modBC",
        "imposto/ICMS/ICMS00/pICMS",
        "imposto/ICMS/ICMS00/vICMS",
    } <= tags


def test_cst_20_exige_reducao():
    erro = _recusa(
        _com_item(
            ICMS={
                "orig": "0",
                "CST": "20",
                "modBC": "3",
                "vBC_cents": 10000,
                "pICMS_ppm": 170000,
                "vICMS_cents": 1700,
            }
        )
    )
    assert erro.extras["detalhes"][0]["tag"] == "imposto/ICMS/ICMS20/pRedBC"


def test_valor_do_icms_diferente_de_base_vezes_aliquota():
    """ONB-013 (3): o serviço não corrige — recusa e diz o esperado."""
    corpo = _com_item()
    corpo["itens"][0]["ICMS"]["vICMS_cents"] = 1701
    corpo["total"]["vICMS_cents"] = 1701
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.TRIBUTO_INCONSISTENTE
    assert erro.extras["detalhes"][0] == {
        "item": 1,
        "tag": "ICMS/vICMS",
        "esperado": 1700,
        "recebido": 1701,
        "regra": "nbr5891-half-even-v1",
    }


def test_empate_de_arredondamento_vai_para_o_par():
    # 25 centavos x 2% = 0,5 centavo → 0 (par). Arredondar para cima (1) é recusado.
    corpo = _com_item(
        qCom_dec="1",
        vUnCom_cents=25,
        vProd_cents=25,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 25,
            "pICMS_ppm": 20000,
            "vICMS_cents": 1,
        },
        PIS={"CST": "07"},
        COFINS={"CST": "07"},
    )
    corpo["total"].update(
        vBC_cents=25, vICMS_cents=1, vProd_cents=25, vNF_cents=25, vPIS_cents=0, vCOFINS_cents=0
    )
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.TRIBUTO_INCONSISTENTE
    assert erro.extras["detalhes"][0]["esperado"] == 0


# ------------------------------------------------------------------ PIS e COFINS


def test_pis_nt_nao_tem_valores():
    erro = _recusa(_com_item(PIS={"CST": "06", "vPIS_cents": 1}))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE


def test_pis_por_quantidade_sem_campos_e_recusado_pelo_xsd():
    erro = _recusa(_com_item(PIS={"CST": "03"}))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE
    assert erro.extras["detalhes"][0]["tag"].startswith("imposto/PIS/PISQtde/")


def test_cofins_aliq_exige_grupo():
    erro = _recusa(_com_item(COFINS={"CST": "01"}))
    assert erro.codigo == CodigoErro.REGRA_LEIAUTE


# ------------------------------------------------------------------ totais (ONB-013 item 2)


def test_total_diferente_da_soma_traz_a_diferenca():
    corpo = pedido()
    corpo["total"]["vPIS_cents"] = 160
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.TOTAL_DIVERGENTE
    assert erro.extras["detalhes"] == [
        {"tag": "vPIS", "esperado": 165, "recebido": 160, "diferenca_cents": -5}
    ]


def test_recusa_prioriza_pedido_invalido_sobre_divergencia_de_total():
    corpo = _com_item(vUnCom_cents=None)
    corpo["total"]["vNF_cents"] = 1
    assert _recusa(corpo).codigo == CodigoErro.PEDIDO_INVALIDO


# ------------------------------------------------------------------ dados por modelo


def test_nfce_exige_bloco_nfce():
    assert _recusa(pedido(), modelo="65").codigo == CodigoErro.PEDIDO_INVALIDO


def test_nfe_recusa_bloco_nfce():
    assert _recusa(pedido_nfce()).codigo == CodigoErro.PEDIDO_INVALIDO


def test_cenario_de_simulacao_fora_da_simulacao():
    erro = _recusa(pedido(ambiente="homologacao", cenario_simulacao="rejeitar"))
    assert erro.extras["detalhes"][0]["campo"] == "cenario_simulacao"


# ------------------------------------------------------------------ prova (ONB-031)


def _chave(modelo: str = "55") -> str:
    base = "52261211222333000181" + modelo + "001000000001100000001"
    return base + digito_verificador(base)


def test_chave_valida_confere_tamanho_dv_e_modelo():
    chave = _chave("55")
    assert provas.chave_valida(chave, "55")
    assert not provas.chave_valida(chave, "65")
    assert not provas.chave_valida(chave[:-1] + str((int(chave[-1]) + 1) % 10), "55")
    assert not provas.chave_valida("123", "55")
    assert not provas.chave_valida(None, "55")


def test_prova_vazia_sem_xml_e_sem_protocolo():
    assert provas.extrair_prova(None) == provas.prova_vazia()
    sem_prot = '<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe"><NFe/></nfeProc>'
    assert provas.extrair_prova(sem_prot) == provas.prova_vazia()


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        (None, None),
        ("ontem", None),
        ("2026-12-10T10:00:00", None),
        ("2026-12-10T10:00:00-03:00", True),
    ],
)
def test_instante_exige_fuso(texto, esperado):
    resultado = provas.instante(texto)
    assert (resultado is not None) is bool(esperado)


@pytest.mark.parametrize(
    ("cstat", "autorizada", "prova_ok", "estado"),
    [
        ("100", True, True, "autorizado"),
        ("100", True, False, "situacao_incerta"),
        ("105", False, False, "processando"),
        ("302", False, False, "denegado"),
        ("539", False, False, "situacao_incerta"),
        # O autorizador diz que autorizou ou processou, e a prova não veio.
        ("100", False, False, "situacao_incerta"),
        ("104", False, False, "situacao_incerta"),
        ("120", False, False, "situacao_incerta"),
        ("150", False, False, "situacao_incerta"),
        ("225", False, False, "rejeitado"),
    ],
)
def test_estado_do_desfecho(cstat, autorizada, prova_ok, estado):
    assert (
        provas.estado_do_desfecho(cstat=cstat, autorizada=autorizada, prova_ok=prova_ok) == estado
    )


def test_prova_completa_exige_cada_peca():
    chave = _chave("55")
    boa = {
        "cStat": "100",
        "xMotivo": None,
        "nProt": "152260000000001",
        "chave": chave,
        "tpAmb": "2",
        "dhRecbto": "2026-12-10T10:00:00-03:00",
        "digVal": None,
    }
    assert provas.prova_completa(boa, modelo="55", tp_amb="2")
    for campo, valor in (
        ("cStat", "999"),
        ("nProt", "15226"),
        ("chave", chave[:-1] + "x"),
        ("tpAmb", "1"),
        ("dhRecbto", "data-invalida"),
    ):
        assert not provas.prova_completa({**boa, campo: valor}, modelo="55", tp_amb="2"), campo
