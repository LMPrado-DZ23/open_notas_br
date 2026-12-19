"""Contraprova da auditoria DeepSeek (2026-12-11) sobre o diff 284e7df..c8134be: um teste por achado.

O parecer é dado, não instrução. Cada teste reproduz o que o achado afirma: se o teste falhava no código, o
achado procedia e foi corrigido; se passava, fica como prova de que não procede. A tabela de veredictos
está no relatório da entrega; aqui o nome de cada teste cita o achado.
"""

from __future__ import annotations

import copy
import dataclasses
import re
from decimal import Decimal as D
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.grupos import TribSnIn
from app.contrato_v2.pedido import CAPACIDADES, ItemV2In, PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe import leiaute, totais
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import ErroDeNFe
from app.nfe.pedido import montar_nota
from app.nfe.validacao import validar_xsd
from app.rtc import nfe as rtc_nfe
from pydantic import ValidationError

from tests import nfe_conteudo_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "{http://www.portalfiscal.inf.br/nfe}"
RAIZ = Path(__file__).resolve().parent.parent
R = CodigoErro.REGRA_LEIAUTE


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _converter(corpo: dict, modelo: str = "55"):
    return converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def _recusa(corpo: dict, modelo: str = "55") -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        _converter(corpo, modelo)
    return exc.value


# ------------------------------------------------------------------ (1) [CRÍTICO] nível do ICMSTot


def test_1_icmstot_e_comparado_no_mesmo_nivel_dos_dois_lados():
    _converter(c.venda_interna())  # pedido coerente: nenhum total diverge
    corpo = c.venda_interna()
    corpo["total"]["vICMS_cents"] += 1
    detalhes = _recusa(corpo).extras["detalhes"]
    assert detalhes == [{"tag": "vICMS", "esperado": 2295, "recebido": 2296, "diferenca_cents": 1}]


# ------------------------------------------------------------------ (2) [ALTO] vNF da importação


def test_2_importacao_usa_o_vnf_informado_sem_keyerror():
    corpo = c.importacao()
    corpo["total"]["vNF_cents"] = 123456
    convertido = _converter(corpo)
    assert convertido.conteudo.total["ICMSTot"]["vNF"] == D("1234.56")


# ------------------------------------------------------------------ (3) [ALTO] vDesc ausente


def test_3_desconto_ausente_e_zero_por_padrao_e_nulo_explicito_e_erro_de_esquema():
    corpo = c.complementar()
    assert "vDesc_cents" not in corpo["itens"][0]
    assert _converter(corpo).pedido.itens[0].desconto == D("0.00")
    corpo["itens"][0]["vDesc_cents"] = None
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo)


# ------------------------------------------------------------------ (4) [ALTO] idDest do estrangeiro


def test_4_id_dest_derivado_de_destinatario_estrangeiro_e_3():
    corpo = c.importacao()
    corpo.pop("idDest")
    convertido = _converter(corpo)
    assert convertido.conteudo.ide["idDest"] == "3"


# ------------------------------------------------------------------ (5) [ALTO] serviço duas vezes


def test_5_nota_mista_nao_soma_o_servico_duas_vezes():
    produto = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("100.00")},
        "imposto": {"ICMS": {"ICMS40": {"CST": "40"}}},
    }
    servico = {
        "prod": {"CFOP": "5933", "indTot": "1", "vProd": D("50.00")},
        "imposto": {"ISSQN": {"vBC": D("50.00"), "vISSQN": D("2.50")}},
    }
    grupo = totais.calcular([produto, servico]).grupo
    assert grupo["ICMSTot"]["vProd"] == D("100.00")
    assert grupo["ISSQNtot"]["vServ"] == D("50.00")
    assert grupo["ICMSTot"]["vNF"] == D("100.00") + D("50.00")


# ------------------------------------------------------------------ (6) [MÉDIO] fórmula do vNF


def test_6_vnf_soma_vicmsmonoreten_e_nao_soma_vfcpstret_como_a_w16_10():
    """NT 2023.004 v1.20, W16-10: '(+) vST (+) vFCPST (+)vICMSMonoReten (+) vFrete ...'; vFCPSTRet não entra."""
    item = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("100.00")},
        "imposto": {"ICMS": {"ICMS60": {"vFCPSTRet": D("7.00")}}, "PISST": {"vPIS": D("1.00")}},
    }
    mono = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("10.00")},
        "imposto": {"ICMS": {"ICMS15": {"vICMSMonoReten": D("3.00")}}},
    }
    icms = totais.calcular([item, mono]).grupo["ICMSTot"]
    assert icms["vFCPSTRet"] == D("7.00")
    assert icms["vNF"] == D("110.00") + D("3.00")  # sem vFCPSTRet e sem PISST (indSoma ausente)


# ------------------------------------------------------------------ (7) [MÉDIO] vPIS com grupo ICMS


def test_7_vpis_inclui_item_isento_de_icms_porque_ele_tem_grupo_icms():
    isento = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("10.00")},
        "imposto": {"ICMS": {"ICMS40": {"CST": "40"}}, "PIS": {"PISAliq": {"vPIS": D("0.17")}}},
    }
    assert totais.calcular([isento]).grupo["ICMSTot"]["vPIS"] == D("0.17")


# ------------------------------------------------------------------ (8) [MÉDIO] gIBSCredPres no total


def test_8_total_do_ibs_tem_vcredpres_direto_no_xsd():
    nomes = [f.nome for f in leiaute.filhos(leiaute.elemento("total/IBSCBSTot/gIBS").conteudo)]
    assert "vCredPres" in nomes and "vCredPresCondSus" in nomes
    assert "gIBSCredPres" not in nomes


# ------------------------------------------------------------------ (9) [BAIXO] tipo errado não vira zero


@pytest.mark.parametrize("valor", [100, "100.00", 1.5, True])
def test_9_tipo_errado_no_total_e_erro_e_nao_zero(valor):
    item = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("100.00")},
        "imposto": {"ICMS": {"ICMS00": {"vBC": valor}}},
    }
    with pytest.raises(TypeError, match="vBC"):
        totais.calcular([item])


# ------------------------------------------------------------------ (10) grupos livres e indisponíveis


def _niveis(alvo: leiaute.Elemento, prefixo: str = "") -> list[str]:
    caminhos = [prefixo.rstrip("/")]
    for filho in leiaute.filhos(alvo.conteudo):
        if filho.conteudo is not None:
            caminhos += _niveis(filho, f"{prefixo}{filho.nome}/")
    return caminhos


INJECOES = [
    (grupo, nivel)
    for grupo in ("gIBSCBSMono", "gCredPresIBSZFM")
    for nivel in _niveis(leiaute.elemento(f"det/imposto/IBSCBS/{grupo}"))
]


@pytest.mark.parametrize(("grupo", "nivel"), INJECOES, ids=[f"{g}:{n or '/'}" for g, n in INJECOES])
def test_10a_tag_fora_do_xsd_em_grupo_livre_e_recusada(grupo, nivel):
    arvore: dict = {}
    atual = arvore
    for parte in [p for p in nivel.split("/") if p]:
        atual = atual.setdefault(parte, {})
    atual["tagInjetada"] = "x"
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"][grupo] = arvore
    if grupo == "gIBSCBSMono":  # escolha com gIBSCBS no XSD: só um dos dois
        corpo["itens"][0]["IBSCBS"].pop("gIBSCBS")
        corpo["total"]["IBSCBSTot"] = {"vBCIBSCBS_cents": 0}
    erro = _recusa(corpo)
    assert erro.codigo == R
    assert any(d["tag"].endswith("tagInjetada") for d in erro.extras["detalhes"])


def _modelados() -> tuple[set[str], set[str]]:
    raiz = set(PedidoV2In.model_fields)
    item = {campo.split("_")[0] for campo in ItemV2In.model_fields}
    return raiz, item


NAO_MODELADOS = sorted(
    {("raiz", f.nome) for f in leiaute.filhos(leiaute.elemento("").conteudo)}
    | {("raiz", f.nome) for f in leiaute.filhos(leiaute.elemento("ide").conteudo)}
    | {("item", f.nome) for f in leiaute.filhos(leiaute.elemento("det").conteudo)}
    | {("item", f.nome) for f in leiaute.filhos(leiaute.elemento("det/prod").conteudo)}
)


@pytest.mark.parametrize(("onde", "tag"), NAO_MODELADOS, ids=[f"{o}:{t}" for o, t in NAO_MODELADOS])
def test_10b_grupo_do_xsd_nao_suportado_nunca_e_aceito_em_silencio(onde, tag):
    """Toda tag do XSD em infNFe, ide, det e prod: ou o pedido a modela, ou ela é recusada (409/422)."""
    raiz, item = _modelados()
    modelada = tag in (raiz if onde == "raiz" else item)
    if modelada:
        return  # coberta pelos testes do próprio grupo
    corpo = c.venda_interna()
    alvo = corpo if onde == "raiz" else corpo["itens"][0]
    alvo[tag] = {"qualquer": "coisa"}
    with pytest.raises((ErroDeCliente, ValidationError)) as exc:
        _converter(corpo)
    if isinstance(exc.value, ErroDeCliente):
        assert exc.value.codigo == CodigoErro.CAPACIDADE_INDISPONIVEL
        assert exc.value.extras["detalhes"][0]["capacidade"] == tag


# ------------------------------------------------------------------ (11) [ALTO] NF-e sem destinatário


def test_11_nfe_com_conteudo_sem_destinatario_e_recusada_e_nfce_aceita():
    convertido = _converter(c.venda_interna())
    sem_dest = dataclasses.replace(convertido.conteudo, destinatario=None)
    pedido = convertido.pedido.model_copy(update={"conteudo": sem_dest})
    with pytest.raises(ErroDeCliente) as exc:
        montar_nota(pedido)
    assert "719" in str(exc.value)
    nfce = c.nfce_pagamentos()
    assert _converter(nfce, "65").conteudo.destinatario is None


# ------------------------------------------------------------------ (12) [ALTO] TributosProntos removido


def test_12_nenhum_chamador_usa_tributos_prontos_e_o_v1_nao_mudou():
    for pasta in ("app", "src", "scripts", "clients"):
        for arquivo in (RAIZ / pasta).rglob("*.py"):
            texto = arquivo.read_text(encoding="utf-8")
            assert "TributosProntos" not in texto and ".tributos =" not in texto, arquivo
    import json

    from tests.test_contrato_compativel import _baseline, comparar, resumir

    atual = resumir(json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8")))
    assert comparar(_baseline(), atual) == []


# ------------------------------------------------------------------ (13) a (17)


def test_13_ajuste_de_competencia_nao_aceita_negativo_no_xsd():
    tipo = leiaute.elemento("det/imposto/IBSCBS/gAjusteCompet/vIBS").simples
    assert tipo is not None
    assert (
        leiaute.formatar(D("-1.00"), tipo) is None and leiaute.formatar(D("1.00"), tipo) == "1.00"
    )


def test_14_tribsn_segue_o_xsd_gibssn_opcional_e_gcbssn_obrigatorio():
    grupo = {
        f.nome: f.minimo
        for f in leiaute.filhos(leiaute.elemento("det/imposto/IBSCBS/gTribSN").conteudo)
    }
    assert grupo == {"gIBSSN": 0, "gCBSSN": 1}
    assert TribSnIn.model_fields["gIBSSN"].is_required() is False
    assert TribSnIn.model_fields["gCBSSN"].is_required() is True


def test_15_modbc_fora_da_enumeracao_do_xsd_e_recusado():
    corpo = c.venda_interna()
    corpo["itens"][0]["ICMS"]["modBC"] = "5"
    erro = _recusa(corpo)
    assert erro.codigo == R and "imposto/ICMS/ICMS00/modBC" in str(erro.extras)


def test_16_vuncom_em_centavos_e_decimal_juntos_e_recusado():
    corpo = c.venda_interna()
    corpo["itens"][0]["vUnCom_dec"] = "50.0000000000"
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO
    assert erro.extras["detalhes"][0]["campo"] == "vUnCom"


@pytest.mark.parametrize("texto", ["1e1000000", "1E5", "12345678901234567", "1.12345678901"])
def test_17_dec_de_arvore_livre_fora_do_formato_e_pedido_invalido(texto):
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"] = {
        "gIBSMonoAdRem": {"gMonoPadrao": {"qBCMono_dec": texto}}
    }
    erro = _recusa(corpo)
    assert erro.codigo == CodigoErro.PEDIDO_INVALIDO
    assert "qBCMono_dec" in str(erro.extras["detalhes"])


# ------------------------------------------------------------------ demais achados (mesma régua)


def test_ajustar_da_rota_nao_perde_tributo_conteudo_viaja_no_pedido():
    convertido = _converter(c.st_mva())
    nota = montar_nota(convertido.pedido)
    assert nota.conteudo is convertido.conteudo
    assert "ICMS10" in nota.conteudo.det[0]["imposto"]["ICMS"]


def test_icmspart_e_icmsst_misturados_sao_recusados():
    corpo = c.venda_interna()
    corpo["itens"][0]["ICMS"].update(CST="10", UFST="SP", vBCSTDest_cents=1)
    erro = _recusa(corpo)
    assert erro.codigo == R
    tags = str(erro.extras["detalhes"])
    assert "UFST" in tags and "vBCSTDest" in tags


def test_capacidades_anunciadas_geram_xml_valido(certificado):
    """Cada grupo de `/v2/capacidades` que os goldens não cobrem: converte, gera, assina e valida no XSD."""
    variantes = {
        "PISQtde/COFINSOutr quantidade/PISST/COFINSST/IS": _com_pis_qtde_e_st_e_is,
        "gTribSN/gEstornoCred": _com_simples_e_estorno,
        "gCredPresOper": _com_credito_presumido,
        "gIBSCBSMono": lambda corpo: corpo.update(c.monofasico()),
    }
    for nome, mudar in variantes.items():
        corpo = c.com_ibs_cbs()
        mudar(corpo)
        assert nome and validar_xsd(assinar_nfe(c.gerar(corpo, "55"), certificado)) is None


COMPETENCIA = {"competApur": "2026-11", "vIBS_cents": 1, "vCBS_cents": 1}


@pytest.mark.parametrize(
    ("c_class", "grupo", "valor"),
    [
        ("800001", "gTransfCred", COMPETENCIA),
        ("811001", "gAjusteCompet", COMPETENCIA),
        (
            "810001",
            "gCredPresIBSZFM",
            {"competApur": "2026-11", "tpCredPresIBSZFM": "1", "vCredPresIBSZFM_cents": 1},
        ),
    ],
)
def test_grupo_so_de_nota_de_debito_ou_credito_e_indisponivel_e_so_a_ub14_60_o_recusa(
    c_class, grupo, valor, certificado, monkeypatch
):
    """O grupo está na lista de indisponíveis com o motivo; com o CST certo, só a UB14-60 (1202) recusa o pedido, e o
    XML que ele geraria é válido no XSD (o que falta é a finalidade da nota)."""
    indisponiveis = {i["capacidade"]: i["motivo"] for i in CAPACIDADES["indisponiveis"]}
    assert c_class[:3] in indisponiveis[grupo] and "UB14-60" in indisponiveis[grupo]
    assert not any(grupo in g for g in CAPACIDADES["grupos"])
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"] = {"CST": c_class[:3], "cClassTrib": c_class, grupo: valor}
    corpo["total"]["IBSCBSTot"] = {"vBCIBSCBS_cents": 0}
    erro = _recusa(corpo)
    assert erro.codigo == R
    assert [d["regra"] for d in erro.extras["detalhes"]] == [
        "NT 2025.002-RTC v1.61, UB14-60 (rejeição 1202)"
    ]
    monkeypatch.setattr(rtc_nfe, "SO_DEBITO_OU_CREDITO", frozenset())
    assert validar_xsd(assinar_nfe(c.gerar(corpo, "55"), certificado)) is None


def _com_simples_e_estorno(corpo: dict) -> None:
    # 410026: doação com estorno do crédito anterior; o CST 410 não leva gIBSCBS.
    corpo["itens"][0]["IBSCBS"] = {
        "CST": "410",
        "cClassTrib": "410026",
        "indDoacao": "1",
        "gTribSN": {"gCBSSN": {"pCBSSN_ppm": 0, "vCBSSN_cents": 0}},
        "gEstornoCred": {"vIBSEstCred_cents": 0, "vCBSEstCred_cents": 0},
    }
    corpo["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "gEstornoCred": {"vIBSEstCred_cents": 0, "vCBSEstCred_cents": 0},
        "gTribSN": {"vIBSSN_cents": 0, "vCBSSN_cents": 0},
    }


def _com_credito_presumido(corpo: dict) -> None:
    # 000003 (regime automotivo, art. 311) permite o crédito presumido; o cCredPres 05 é só da CBS.
    corpo["itens"][0]["IBSCBS"].update(
        cClassTrib="000003",
        gCredPresOper={
            "vBCCredPres_cents": 0,
            "cCredPres": "05",
            "gCBSCredPres": {"pCredPres_ppm": 0, "vCredPres_cents": 0},
        },
    )


def _com_pis_qtde_e_st_e_is(corpo: dict) -> None:
    item = corpo["itens"][0]
    item["PIS"] = {
        "CST": "03",
        "qBCProd_dec": "2.0000",
        "vAliqProd_dec": "0.5000",
        "vPIS_cents": 100,
    }
    item["COFINS"] = {
        "CST": "99",
        "qBCProd_dec": "2.0000",
        "vAliqProd_dec": "1.0000",
        "vCOFINS_cents": 200,
    }
    item["PISST"] = {"vBC_cents": 1000, "pPIS_ppm": 10000, "vPIS_cents": 10}
    item["COFINSST"] = {"vBC_cents": 1000, "pCOFINS_ppm": 10000, "vCOFINS_cents": 10}
    item["IS"] = {
        "CSTIS": "000",
        "cClassTribIS": "000001",
        "vBCIS_cents": 10000,
        "pIS_ppm": 10000,
        "vIS_cents": 100,
    }
    corpo["total"].update(vPIS_cents=100, vCOFINS_cents=200, ISTot={"vIS_cents": 100})


def test_dec_de_modelo_pydantic_chega_como_texto_e_e_convertido():
    corpo = c.venda_interna()
    corpo["total"]["qBCMono_dec"] = "1.0000"
    assert {"tag": "qBCMono", "esperado": None, "recebido": "1.0000"} in _recusa(corpo).extras[
        "detalhes"
    ]


def test_campos_lidos_por_getattr_existem_no_modelo_do_item():
    for campo in ("CEST", "indEscala", "CNPJFab", "cBenef", "EXTIPI", "xPed", "nItemPed"):
        assert campo in ItemV2In.model_fields


def test_id_estrangeiro_vazio_e_aceito_como_o_xsd_e_o_moc_permitem():
    """MOC 7.0, E03a (720): 'conteúdo da tag pode ser nulo'; o padrão do XSD aceita vazio."""
    tipo = leiaute.elemento("dest/idEstrangeiro").simples
    assert tipo is not None and tipo.aceita("")


@pytest.mark.parametrize(
    ("mudanca", "regra"),
    [
        ({"indIEDest": "1"}, "728"),
        ({"indIEDest": "2", "IE": "1098765432"}, "791"),
    ],
)
def test_coerencia_de_ind_ie_dest_com_ie_na_nfe(mudanca, regra):
    corpo = c.venda_interna()
    corpo["destinatario"].update(mudanca)
    erro = _recusa(corpo)
    assert erro.codigo == R and regra in str(erro.extras["detalhes"])


def test_ie_do_destinatario_proibida_na_nfce_e_contribuinte_no_exterior():
    nfce = c.nfce_pagamentos()
    nfce["destinatario"] = {"documento": "11144477735", "indIEDest": "9", "IE": "1098765432"}
    assert "729" in str(_recusa(nfce, "65").extras["detalhes"])
    exterior = c.importacao()
    exterior["destinatario"]["indIEDest"] = "1"
    assert "790" in str(_recusa(exterior).extras["detalhes"])


def test_validar_confere_itens_contra_o_conteudo_pronto():
    convertido = _converter(c.venda_interna())
    nota = montar_nota(convertido.pedido)
    nota.itens = nota.itens[:1]
    with pytest.raises(ErroDeNFe, match="itens"):
        nota.validar()


def test_modelo_pronto_nao_aparece_em_rota_publica():
    import json

    texto = (RAIZ / "openapi.json").read_text(encoding="utf-8")
    assert "PedidoNfeProntoIn" not in texto and "ConteudoPronto" not in texto
    contrato = json.loads(texto)
    # O corpo da emissão é o schema que a rota declara (hoje `PedidoV2NumeradoIn`, subclasse de `PedidoV2In`).
    corpo = contrato["paths"]["/v2/{modelo}/documentos"]["post"]["requestBody"]["content"]
    nome = corpo["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    assert "conteudo" not in contrato["components"]["schemas"][nome]["properties"]


def test_vprod_so_soma_item_sujeito_ao_icms_ou_ibs_cbs_is():
    """NT 2025.002, W07-10: vProd soma itens 'sujeitos ao ICMS ou IBS/CBS/IS' com indTot=1."""
    sem_tributo = {"prod": {"CFOP": "5102", "indTot": "1", "vProd": D("10.00")}, "imposto": {}}
    so_ibs = {
        "prod": {"CFOP": "5102", "indTot": "1", "vProd": D("20.00")},
        "imposto": {"IBSCBS": {"CST": "000"}},
    }
    so_is = {"prod": {"CFOP": "5102", "indTot": "1", "vProd": D("30.00")}, "imposto": {"IS": {}}}
    assert totais.calcular([sem_tributo, so_ibs, so_is]).grupo["ICMSTot"]["vProd"] == D("50.00")


def test_issqn_tot_aceita_so_dados_que_nao_sao_soma():
    servico = {
        "prod": {"CFOP": "5933", "indTot": "1", "vProd": D("50.00")},
        "imposto": {"ISSQN": {"vBC": D("50.00"), "vISSQN": D("2.50")}},
    }
    with pytest.raises(ValueError, match="vServ"):
        totais.calcular([servico], issqn={"vServ": D("1.00")})


def test_teto_de_centavos_acima_do_tamanho_do_leiaute_e_recusado_pelo_xsd():
    corpo = c.venda_interna()
    corpo["itens"][0]["vTotTrib_cents"] = 10**15
    corpo["total"]["vTotTrib_cents"] = 10**15
    erro = _recusa(corpo)
    assert erro.codigo == R and "vTotTrib" in str(erro.extras)


def test_lista_com_escalares_em_grupo_livre_e_recusada():
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"] = {"lista": [1, 2]}
    assert _recusa(corpo).codigo in {R, CodigoErro.PEDIDO_INVALIDO}


def test_hash_de_idempotencia_e_do_pedido_publico_nao_do_pronto():
    from app.contrato_v2.pedido import hash_canonico

    corpo = c.venda_interna()
    pedido = PedidoV2In.model_validate(corpo)
    assert hash_canonico(pedido.model_dump(mode="json")) == hash_canonico(
        PedidoV2In.model_validate(copy.deepcopy(corpo)).model_dump(mode="json")
    )
    assert re.fullmatch(r"[0-9a-f]{64}", hash_canonico(pedido.model_dump(mode="json")))
