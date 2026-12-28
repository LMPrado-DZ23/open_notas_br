"""Tabelas do Portal da NF-e e as regras que as citam: prefixo GS1 (882 e 884), uTrib do comércio exterior (817) e padrão do
regime especial (941); e as regras facultativas do `agropecuario` (309, 310, 312, 835 e 836).

As planilhas são lidas aqui por `tests/planilha_oficial.py`, e não pelo leitor do extrator.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from datetime import date, timedelta

import pytest
import yaml
from app.contrato_v2.avisos import AvisoV2Out, avisos_do_pedido
from app.contrato_v2.pedido import PedidoV2In
from app.tax import cfop, ncm, tabelas_nfe
from scripts import extrair_tabelas_nfe as extrator

from tests import nfe_conteudo_comum as c
from tests.planilha_oficial import RAIZ, linhas
from tests.test_nfe_campos_comuns import CPF, _com, _dest, _emitente, _item, _regras
from tests.test_onb_102_103_nfe_conteudo import _erros, _recusa

PASTA = RAIZ / "sources/oficiais/tabelas-nfe-2026-12-28"
GS1 = PASTA / "tabela-prefixo-gs1.xlsx"
UTRIB = PASTA / "it-2024.001-v2.40-ncm-utrib-vig-20261001.xlsx"
REGIME = PASTA / "tabela-padroes-regime-especial.xlsx"
HASHES = {
    GS1: "6f75b924f7fc97a2b5c4b6483479c035304ec642b48eebc61bd2b1afb5b62606",
    UTRIB: "afc8bfc94c4f957572dbcb94be2b1b0ce226124dc6d4d60eea94163305de98af",
    REGIME: "c10d2fdb149fd8cd82383d41d82db9a1acbd2b11714b549c3184549baec5dcd2",
}
V = c.venda_interna


# ------------------------------------------------------------------ fontes e extração


def _faixas_da_planilha() -> list[tuple[int, int]]:
    return [(int(f["fxPrefixIni"]), int(f["fxPrefixFim"])) for f in linhas(GS1, "Prefixo GS1")]


def _unidades_da_planilha() -> dict[str, tuple[str, date]]:
    """NCM -> (unidade, início)."""
    achadas = {}
    for linha in linhas(UTRIB, "NCM X uTrib_Vig 1-10-2026"):
        assert "Fim de vigência da NCM" not in linha
        inicio = date(1899, 12, 30) + timedelta(days=int(linha["Início de vigência da NCM"]))
        achadas[linha["NCM"]] = (
            linha["uTrib para uso em operações de Exportação (Abreviatura)"],
            inicio,
        )
    return achadas


@pytest.mark.parametrize("arquivo", HASHES, ids=lambda a: a.stem)
def test_planilha_tem_o_hash_do_manifesto(arquivo):
    manifesto = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    (fonte,) = [
        f for f in manifesto["fontes"] if f.get("arquivo") == arquivo.relative_to(RAIZ).as_posix()
    ]
    dados = arquivo.read_bytes()
    assert hashlib.sha256(dados).hexdigest() == fonte["sha256"] == HASHES[arquivo]
    assert fonte["bytes"] == len(dados)


def test_prefixos_versionados_sao_os_da_planilha():
    dados = json.loads((RAIZ / "app/tax/data/gs1_prefixos.json").read_text(encoding="utf-8"))
    assert dados["sha256_origem"] == HASHES[GS1]
    planilha = linhas(GS1, "Prefixo GS1")
    assert len(planilha) == 127
    assert sorted((i, f, int(e), n.strip()) for i, f, e, n in dados["faixas"]) == sorted(
        (int(p["fxPrefixIni"]), int(p["fxPrefixFim"]), int(p["indEsp"]), p["fxPais_Nome"])
        for p in planilha
    )


def test_unidades_versionadas_sao_as_da_planilha():
    dados = json.loads(gzip.decompress((RAIZ / "app/tax/data/ncm_utrib.json.gz").read_bytes()))
    assert dados["sha256_origem"] == HASHES[UTRIB]
    planilha = _unidades_da_planilha()
    assert len(planilha) == 10516
    assert dados["utrib"] == {
        codigo: [unidade, inicio.isoformat(), None]
        for codigo, (unidade, inicio) in planilha.items()
    }


def test_a_planilha_cobre_toda_ncm_vigente():
    vigentes = {
        item.codigo
        for item in ncm._tabela()[1].values()
        if len(item.codigo) == 8 and item.vigente_em(date(2026, 12, 28))
    }
    assert vigentes == set(_unidades_da_planilha())


def test_extrator_confere_e_regrava(tmp_path, monkeypatch, capsys):
    assert extrator.main(["--check"]) == 0
    monkeypatch.setattr(extrator, "SAIDA", tmp_path)
    assert extrator.main(["--check"]) == 1
    assert (
        "gs1_prefixos.json, ncm_utrib.json.gz, combustiveis_monofasicos.json, produtos_anp"
        in capsys.readouterr().err
    )
    assert extrator.main(["--apply"]) == 0
    assert extrator.main(["--check"]) == 0
    for nome in ("gs1_prefixos.json", "ncm_utrib.json.gz"):
        assert extrator._gravado(tmp_path / nome) == extrator._gravado(RAIZ / "app/tax/data" / nome)
    (tmp_path / "gs1_prefixos.json").write_text("{}", encoding="utf-8")
    assert extrator.main(["--check"]) == 1
    assert "ncm_utrib" not in capsys.readouterr().err


def test_extrator_grava_sem_a_hora_e_exige_a_opcao(tmp_path, monkeypatch):
    """Sem a data no cabeçalho do gzip, regravar não muda o arquivo versionado."""
    monkeypatch.setattr(extrator, "SAIDA", tmp_path)
    assert extrator.main(["--apply"]) == 0
    assert (tmp_path / "ncm_utrib.json.gz").read_bytes()[4:8] == bytes(4)
    with pytest.raises(SystemExit) as saida:
        extrator.main([])
    assert saida.value.code == 2


def test_extrator_recusa_fonte_diferente(monkeypatch):
    with pytest.raises(extrator.ErroExtracao, match="cabeçalho"):
        extrator._tabela(GS1, HASHES[GS1], "Prefixo GS1", ("outra",))
    monkeypatch.setattr(extrator, "SHA256_GS1", "0" * 64)
    with pytest.raises(extrator.ErroExtracao, match="sha256"):
        extrator.main(["--check"])


@pytest.mark.parametrize(
    "faixas",
    [
        [("5", "4", "0", "x")],
        [("0", "5", "0", "x"), ("5", "9", "0", "y")],
        [("990", "1000", "0", "x")],
        [(None, "4", "0", "x")],
    ],
    ids=["invertida", "sobreposta", "mais de 3 algarismos", "sem início"],
)
def test_extrator_recusa_faixa_ruim(faixas):
    with pytest.raises(extrator.ErroExtracao, match="Prefixo GS1"):
        extrator.faixas_gs1(faixas)


@pytest.mark.parametrize(
    "ruins",
    [
        [("0101210", "42370", None, "UN", "")],
        [(None, "42370", None, "UN", "")],
        [("01012100", None, None, "UN", "")],
        [("01012100", "42370", None, None, "")],
        [("01012100", "42370", None, "UN", ""), ("01012100", "42370", None, "KG", "")],
    ],
    ids=["7 dígitos", "sem NCM", "sem início", "sem unidade", "repetida"],
)
def test_extrator_recusa_unidade_ruim(ruins):
    with pytest.raises(extrator.ErroExtracao, match="uTrib"):
        extrator.unidades(ruins)


def test_extrator_le_o_fim_da_vigencia_quando_houver():
    (item,) = extrator.unidades([("01012100", "42370", "46295", "UN", "")]).values()
    assert item == ["UN", "2016-01-01", "2026-09-30"]


# ------------------------------------------------------------------ prefixo GS1 (882 e 884)


def _gtin(corpo13: str) -> str:
    """Completa o dígito verificador (módulo 10, pesos 3 e 1 da direita para a esquerda)."""
    soma = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(corpo13)))
    return corpo13 + str(-soma % 10)


def test_todo_prefixo_de_000_a_999_segue_a_planilha():
    validos = {p for inicio, fim in _faixas_da_planilha() for p in range(inicio, fim + 1)}
    for prefixo in range(1000):
        texto = f"{prefixo:03d}"
        # O GTIN-13 de prefixo 000 com seis zeros à frente seria um GTIN-8: o resto não é zero.
        assert tabelas_nfe.prefixo_gs1_valido(_gtin(texto + "123456789")) is (prefixo in validos)
        assert tabelas_nfe.prefixo_gs1_valido(_gtin(texto + "1234")) is (prefixo in validos)
        assert tabelas_nfe.prefixo_gs1_valido(_gtin("1" + texto + "123456789")) is (
            prefixo in validos
        )
        if texto[0] == "0":
            assert tabelas_nfe.prefixo_gs1_valido(_gtin(texto[1:] + "123456789")) is (
                prefixo in validos
            )


@pytest.mark.parametrize("codigo", ["96385074", "036000291452", "6291041500213", "10614141000415"])
def test_exemplo_publicado_de_cada_tamanho_tem_prefixo_valido(codigo):
    assert tabelas_nfe.prefixo_gs1_valido(codigo)
    assert not _erros(_item(V(), cEAN=codigo, cEANTrib=codigo))


@pytest.mark.parametrize("codigo", ["07891000315507", "00036000291452", "06291041500213"])
def test_gtin_14_com_zero_a_frente_so_avisa(codigo):
    """A validação da planilha completa o código com zeros até 14 posições e só consulta a faixa: o zero à frente não é
    motivo de rejeição. Que o GTIN-14 não comece com zero é observação sobre a composição dele."""
    assert tabelas_nfe.prefixo_gs1_valido(codigo)
    corpo = _item(V(), cEAN=codigo, cEANTrib="6291041500213")
    assert not _erros(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert [(a.codigo, a.tag, a.item) for a in avisos] == [
        ("GTIN_14_COM_ZERO_A_FRENTE", "prod/cEAN", 1)
    ]
    ambos = avisos_do_pedido(PedidoV2In.model_validate(_item(corpo, cEANTrib=codigo)))
    assert [a.tag for a in ambos] == ["prod/cEAN", "prod/cEANTrib"]


def test_gtin_14_com_zero_a_frente_tem_o_prefixo_conferido():
    ((tag, regra),) = _regras(_item(V(), cEAN="0" + SEM_FAIXA, cEANTrib="6291041500213"))
    assert (tag, "I03-20 (882)" in regra) == ("cEAN", True)


def test_faixa_especial_e_valida():
    for prefixo in ("020", "040", "200", "950", "977", "978", "990"):
        codigo = _gtin(prefixo + "123456789")
        assert not _erros(_item(V(), cEAN=codigo, cEANTrib=codigo))


SEM_FAIXA = _gtin("140" + "123456789")


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_882_e_884_recusam_o_prefixo_fora_da_tabela(modelo):
    corpo = V() if modelo == "55" else c.nfce_pagamentos()
    bom = "6291041500213"
    for campos, codigo in (
        ({"cEAN": SEM_FAIXA, "cEANTrib": bom}, ("cEAN", "I03-20 (882)")),
        ({"cEAN": bom, "cEANTrib": SEM_FAIXA}, ("cEANTrib", "I12-20 (884)")),
    ):
        ((tag, regra),) = _regras(_item(corpo, **campos), modelo)
        assert tag == codigo[0]
        assert codigo[1] in regra


def test_digito_errado_nao_soma_a_recusa_do_prefixo():
    """O prefixo só é conferido no GTIN íntegro: um erro de digitação dá uma recusa, não duas."""
    errado = SEM_FAIXA[:-1] + str((int(SEM_FAIXA[-1]) + 1) % 10)
    ((_, regra),) = _regras(_item(V(), cEAN=errado, cEANTrib="6291041500213"))
    assert "611" in regra


async def test_882_pela_rota(cliente, tenant_pronto):
    erro = await _recusa(
        cliente, tenant_pronto, _item(V(), cEAN=SEM_FAIXA, cEANTrib=SEM_FAIXA), "nfe"
    )
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert [(d["item"], d["tag"]) for d in erro["detalhes"]] == [(1, "cEAN"), (1, "cEANTrib")]


# ------------------------------------------------------------------ unidade do comércio exterior (817)


def _saida_vinculada(codigo: str, unidade: str | None = None, **campos) -> dict:
    """Venda com o fim específico de exportação: dois itens, NCM 22030000 (cerveja, LT na planilha)."""
    corpo = _com(V(), **campos)
    for item in corpo["itens"]:
        item["CFOP"] = codigo
        if unidade is not None:
            item["uCom"] = unidade
    return corpo


def _817(corpo: dict) -> list[int]:
    return [d["item"] for d in _erros(corpo) if "I14-10 (817)" in d.get("regra", "")]


@pytest.mark.parametrize("codigo", ["5501", "5502", "5504", "5505"])
def test_817_na_operacao_vinculada_a_exportacao(codigo):
    assert _817(_saida_vinculada(codigo)) == [1, 2]
    assert _817(_saida_vinculada(codigo, "LT")) == []
    assert _817(_saida_vinculada(codigo, "lt")) == []


def test_817_lista_os_cfop_da_regra():
    from app.contrato_v2.regras_complementos import CFOP_VINCULADO_A_EXPORTACAO

    assert {
        "1501", "2501", "5501", "5502", "5504", "5505", "6501", "6502", "6504", "6505",
    } == CFOP_VINCULADO_A_EXPORTACAO  # fmt: skip


def test_817_olha_a_unidade_tributavel():
    corpo = _saida_vinculada("5502", "LT")
    corpo["itens"][1] |= {"uTrib": "CX", "qTrib_dec": "1", "vUnTrib_dec": "30"}
    (erro,) = [d for d in _erros(corpo) if "817" in d["regra"]]
    assert (erro["item"], erro["tag"]) == (2, "uTrib")
    assert (erro["recebido"], erro["esperado"]) == ("CX", "LT")
    corpo["itens"][1]["uTrib"] = "LT"
    corpo["itens"][1]["uCom"] = "CX"
    assert _817(corpo) == []


def exportacao(**campos) -> dict:
    """Venda para o exterior (idDest 3, CFOP 7102)."""
    corpo = _saida_vinculada("7102", idDest="3", indFinal="0", **campos)
    corpo["destinatario"] = c.importacao()["destinatario"]
    return corpo


def test_817_na_exportacao():
    assert _817(exportacao()) == [1, 2]
    assert _817(exportacao(tpNF="0")) == []
    assert _817(c.importacao()) == []
    # A venda comum não é conferida, mesmo com a unidade diferente da planilha.
    assert _817(V()) == []


def test_817_so_na_nfe():
    corpo = c.nfce_pagamentos()
    corpo["itens"][0]["CFOP"] = "5502"
    assert not [regra for _, regra in _regras(corpo, "65") if "817" in regra]


def test_817_segue_a_vigencia_do_ncm():
    """85181020 entrou em 01/10/2026 (IT 2024.001 v2.40): antes disso a tabela não tem unidade para ele."""
    unidade, inicio = _unidades_da_planilha()["85181020"]
    assert inicio == date(2026, 10, 1)
    assert tabelas_nfe.unidade_do_comercio_exterior("85181020", inicio) == unidade
    assert tabelas_nfe.unidade_do_comercio_exterior("85181020", inicio - timedelta(1)) is None
    assert tabelas_nfe.unidade_do_comercio_exterior("00000000", inicio) is None

    corpo = _saida_vinculada("5502", "CX", dhEmi="2026-10-01T00:00:00-03:00")
    for item in corpo["itens"]:
        item["NCM"] = "85181020"
    assert _817(corpo) == [1, 2]
    corpo["dhEmi"] = "2026-10-01T02:59:59+00:00"  # 30/09 em Brasília
    assert _817(corpo) == []


def test_unidade_deixa_de_valer_no_dia_seguinte_ao_fim(monkeypatch):
    tabela = {"01012100": ("UN", date(2026, 1, 1), date(2026, 9, 30))}
    monkeypatch.setattr(tabelas_nfe, "_unidades", lambda: tabela)
    unidade = tabelas_nfe.unidade_do_comercio_exterior
    assert unidade("01012100", date(2026, 9, 30)) == "UN"
    assert unidade("01012100", date(2026, 10, 1)) is None


async def test_817_pela_rota(cliente, tenant_pronto):
    erro = await _recusa(cliente, tenant_pronto, _saida_vinculada("5502"), "nfe")
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert {d["esperado"] for d in erro["detalhes"]} == {"LT"}


# ------------------------------------------------------------------ avisos: regime especial (941)


def _avisos(corpo: dict) -> list[AvisoV2Out]:
    return avisos_do_pedido(PedidoV2In.model_validate(corpo))


def _codigos(corpo: dict) -> list[tuple[str, int | None]]:
    return [(a.codigo, a.item) for a in _avisos(corpo)]


def _processo(numero: str, ato: str | None = "08", uf: str = "PR") -> dict:
    corpo = _com(V(), procRef=[{"nProc": numero, "indProc": "0"}])
    if ato is not None:
        corpo["procRef"][0]["tpAto"] = ato
    return _emitente(corpo, uf=uf)


def test_941_a_planilha_so_tem_o_parana():
    titulo, _, linha = [list(p.values()) for p in linhas_brutas(REGIME)]
    assert "Z13-10" in titulo[0]
    uf, padrao, exemplos, expressao = linha
    assert (uf, padrao) == ("PR", "NNNNN/AAAA")
    for exemplo in re.split(r"\s*;\s*", exemplos):
        assert _codigos(_processo(exemplo)) == [], exemplo
        # A daqui e a da planilha concordam também no que recusam.
        assert re.fullmatch(expressao.strip('"').replace("\\/", "/"), exemplo)


def linhas_brutas(arquivo) -> list[dict[str, str]]:
    """Como `planilha_oficial.linhas`, sem tomar a primeira linha (aqui, o título) por cabeçalho."""
    return extrator.ler_planilha(arquivo, HASHES[arquivo], "Plan1")


@pytest.mark.parametrize(
    "numero",
    [
        "123456/2009",
        "/2009",
        "123/1979",
        "123/2100",
        "123/209",
        "123-2009",
        "x123/2009",
        "123/2009x",
        "123/2009\n",
        "TA 123/2009",
    ],
)
@pytest.mark.parametrize("ato", ["08", "10"])
def test_941_avisa_o_numero_fora_do_padrao(numero, ato):
    [aviso] = _avisos(_processo(numero, ato))
    assert (aviso.codigo, aviso.tag) == ("REGIME_ESPECIAL_FORA_DO_PADRAO", "infAdic/procRef[1]")
    assert "Z13-10 (941)" in aviso.regra


def test_941_limites_do_ano():
    for numero in ("1/1980", "1/1999", "1/2000", "1/2099"):
        assert _codigos(_processo(numero)) == []


def test_941_so_no_ato_e_na_uf_da_tabela():
    for ato in (None, "12", "14", "15"):
        assert _codigos(_processo("fora", ato)) == []
    assert _codigos(_processo("fora", uf="GO")) == []


def test_941_aponta_o_processo():
    corpo = _processo("1/2020")
    corpo["procRef"].append({"nProc": "fora", "indProc": "0", "tpAto": "10"})
    assert [a.tag for a in _avisos(corpo)] == ["infAdic/procRef[2]"]


# ------------------------------------------------------------------ avisos: agropecuario

DEFENSIVO = "38085200"
RECEITA = {"defensivo": [{"nReceituario": "1", "CPFRespTec": CPF}]}


def _guia(tipo: str) -> dict:
    return {"guiaTransito": {"tpGuia": tipo, "UFGuia": "GO", "nGuia": "1"}}


def _com_ncm(codigo: str, **campos) -> dict:
    """O segundo item, cerveja, não é de nenhuma das regras."""
    return _item(_com(V(), **campos), NCM=codigo)


NCM_DEFENSIVO = {
    "38085200",
    *(f"3808592{x}" for x in range(10)),
    *(f"38086{x:03d}" for x in range(1000)),
    *(f"3808919{x}" for x in range(10)),
    "38089220",
    *(f"3808929{x}" for x in range(10)),
    *(f"3808932{x}" for x in range(10)),
    *(f"3808933{x}" for x in range(10)),
    *(f"3808935{x}" for x in range(10)),
    "38089920",
    *(f"3808999{x}" for x in range(10)),
}
BIOLOGICO_OU_SANEANTE = {
    "38085929", "38086100", "38086290", "38086990", "38089191", "38089192", "38089193", "38089194",
    "38089196", "38089197", "38089199", "38089294", "38089299", "38089329", "38089333", "38089359",
    "38089991", "38089993", "38089995", "38089996", "38089999", "38086210",
}  # fmt: skip


def test_835_e_309_usam_a_lista_da_nota():
    """Todo NCM da posição 3808 da tabela, mais os curingas da nota que a tabela não tem."""
    codigos = {i for i in _unidades_da_planilha() if i.startswith("3808")} | NCM_DEFENSIVO
    for codigo in codigos | {"22030000"}:
        sem = [("DEFENSIVO_SEM_RECEITUARIO", 1)]
        exigido = codigo in NCM_DEFENSIVO - BIOLOGICO_OU_SANEANTE
        assert _codigos(_com_ncm(codigo)) == (sem if exigido else []), codigo
        indevido = [("RECEITUARIO_SEM_DEFENSIVO", None)]
        assert _codigos(_com_ncm(codigo, agropecuario=RECEITA)) == (
            [] if codigo in NCM_DEFENSIVO else indevido
        ), codigo


def test_835_so_na_nota_normal_a_consumidor_final():
    assert _codigos(_com_ncm(DEFENSIVO, indFinal="0")) == []
    assert _codigos(_com_ncm(DEFENSIVO, finNFe="3")) == []
    assert [a.regra for a in _avisos(_com_ncm(DEFENSIVO))] == ["NT 2024.003 v1.10, ZF02-10 (835)"]


def test_835_dispensa_retorno_transferencia_e_entrega_futura():
    dispensados = {"5151", "5152", "5155", "5156", "6151", "6152", "6155", "6156", "5922", "6922"}
    dispensados |= {i.codigo for i in cfop.todos() if cfop.indicador(i.codigo, "indRetor") == 1}
    assert {"5916", "1916", "5902"} <= dispensados
    for item in cfop.todos():
        if item.grupo:
            continue
        corpo = _com_ncm(DEFENSIVO)
        corpo["itens"][0] |= {"CFOP": item.codigo, "comb": c.LUBRIFICANTE}
        esperado = [] if item.codigo in dispensados else [("DEFENSIVO_SEM_RECEITUARIO", 1)]
        assert _codigos(corpo) == esperado, item.codigo


GADO = "01022911"
SEM_GUIA_ANIMAL = {
    "105", "106", "111", "112", "113", "114", "115", "155", "156", "907", "949", "454", "922",
}  # fmt: skip


@pytest.mark.parametrize("uf", ["BA", "GO", "MA", "MT"])
def test_836_nas_ufs_da_tabela_4_1(uf):
    corpo = _emitente(_com_ncm(GADO), uf=uf)
    assert ("ANIMAL_SEM_GUIA", 1) in _codigos(corpo)
    for tipo in "123":
        assert _codigos(corpo | {"agropecuario": _guia(tipo)}) == []


def test_836_condicoes():
    assert [a.regra for a in _avisos(_com_ncm(GADO))] == [
        "NT 2024.003 v1.10, ZF05-10 (836) e tabela 4.1"
    ]
    assert _codigos(_emitente(_com_ncm(GADO), uf="SP")) == []
    assert _codigos(_com_ncm("01031000")) == []  # suíno: a tabela só ativou 0102
    assert _codigos(_com_ncm(GADO, finNFe="4")) == []
    for item in cfop.todos():
        if item.grupo:
            continue
        corpo = _com_ncm(GADO)
        corpo["itens"][0] |= {"CFOP": item.codigo, "comb": c.LUBRIFICANTE}
        esperado = [] if item.codigo[1:] in SEM_GUIA_ANIMAL else [("ANIMAL_SEM_GUIA", 1)]
        assert _codigos(corpo) == esperado, item.codigo


@pytest.mark.parametrize(
    ("tipos", "proprios", "alheios", "codigo", "regra"),
    [
        ("123", ["01022911", "01051110", "03011110"], ["03021100", "06011000"], "GUIA_ANIMAL_SEM_ANIMAL", "ZF05-14 (310)"),
        ("456", ["06011000", "07011000", "08011100", "12019000"], ["01022911", "11010010"], "GUIA_VEGETAL_SEM_VEGETAL", "ZF05-24 (312)"),
    ],
    ids=["310", "312"],
)  # fmt: skip
def test_guia_sem_o_produto_dela(tipos, proprios, alheios, codigo, regra):
    for tipo in tipos:
        for item in proprios:
            assert _codigos(_emitente(_com_ncm(item, agropecuario=_guia(tipo)), uf="SP")) == []
        for item in alheios:
            [aviso] = _avisos(_emitente(_com_ncm(item, agropecuario=_guia(tipo)), uf="SP"))
            assert (aviso.codigo, aviso.item, aviso.tag) == (
                codigo,
                None,
                "agropecuario/guiaTransito",
            )
            assert regra in aviso.regra


def test_guia_florestal_nao_e_conferida():
    assert _codigos(_com_ncm("44031100", agropecuario=_guia("7"))) == []


def test_regras_do_agropecuario_nao_valem_na_nfce():
    for codigo in (DEFENSIVO, GADO):
        assert _codigos(_item(c.nfce_pagamentos(), NCM=codigo)) == []


def test_tpimp_6_e_nfe_e_recebe_os_avisos():
    from tests.test_nfe_campos_comuns import tipo_2

    corpo = _item(tipo_2() | {"nfce": c.nfce_pagamentos()["nfce"]}, NCM=DEFENSIVO)
    assert ("DEFENSIVO_SEM_RECEITUARIO", 1) in _codigos(corpo)


def test_destinatario_de_outra_uf_nao_muda_a_tabela_4_1():
    """A tabela é da UF que autoriza a nota, a do emitente."""
    corpo = _dest(_emitente(_com_ncm(GADO), uf="SP"), uf="GO")
    assert _codigos(corpo) == []
