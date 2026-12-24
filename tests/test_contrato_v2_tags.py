"""ONB-010/011/012/140/150/160/170: o corpo em tags vira o XML com a mesma tag, o mesmo lugar e o mesmo valor.

Sem banco: pedido → conversão → gerador do documento → leitura do XML de volta para o formato do pedido. As regras do
MOC ficam de fora aqui (os corpos juntam grupos que elas separam); pela rota, com regras e XSD, é
`tests/test_contrato_v2_tags_rotas.py`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from app.api.v1.transportes_transmissao import com_contingencia
from app.api.v2.transportes import DOCUMENTOS
from app.contrato_v2 import exemplos_transporte as exemplos
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.pedido import CalculoIn
from app.contrato_v2.tags_base import Conferido, Indisponivel, Somente, destinos
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.cte import gerador as gerador_cte
from app.cteos import gerador as gerador_cteos
from app.ctesimp import gerador as gerador_ctesimp
from app.mdfe import gerador as gerador_mdfe
from app.rtc import grupos as rtc
from lxml import etree
from pydantic import ValidationError

from notasbr.chave import ChaveAcesso, montar_chave
from tests import contrato_v2_tags_comum as tags
from tests.contrato_v2_tags_comum import com

DOC = {str(doc.modelo): doc for doc in DOCUMENTOS}
GERADOR = {
    "cte": gerador_cte,
    "cteos": gerador_cteos,
    "cte-simplificado": gerador_ctesimp,
    "mdfe": gerador_mdfe,
}
CORPOS: dict[str, tuple[str, Callable[[], dict[str, Any]]]] = {
    **{f"cte-{modal}": ("cte", lambda m=modal: tags.cte(modal=m)) for modal in tags.MODAIS},
    **{f"cte-{icms}": ("cte", lambda i=icms: tags.cte(icms=i)) for icms in tags.ICMS},
    "cte-complementar": ("cte", tags.cte_complementar),
    "cte-outro-documento": ("cte", lambda: tags.com_documento_trocado(tags.cte())),
    "cteos-outro-documento": ("cteos", lambda: tags.com_documento_trocado(tags.cteos())),
    "simplificado-outro-documento": (
        "cte-simplificado",
        lambda: tags.com_documento_trocado(tags.cte_simplificado()),
    ),
    **{
        f"simplificado-{icms}": ("cte-simplificado", lambda i=icms: tags.cte_simplificado(icms=i))
        for icms in tags.ICMS
    },
    **{
        f"cteos-{icms}": ("cteos", lambda i=icms: tags.cteos(icms=i))
        for icms in tags.ICMS
        if icms != "ICMS60"
    },
    "cteos-registro-estadual": ("cteos", lambda: tags.cteos(registro="NroRegEstadual")),
    **{
        f"simplificado-{modal}": ("cte-simplificado", lambda m=modal: tags.cte_simplificado(m))
        for modal in ("rodo", "aereo", "aquav")
    },
    "cteos-complementar": ("cteos", tags.cteos_complementar),
    "mdfe-cep": ("mdfe", tags.mdfe),
    "mdfe-carregamento-posterior": (
        "mdfe",
        lambda: com(tags.mdfe(), "documento.ide.indCarregaPosterior", "1"),
    ),
    "mdfe-coordenadas": (
        "mdfe",
        lambda: tags.mdfe({"latitude": "-16.686900", "longitude": "-49.264800"}),
    ),
}


#: Contagem, ordem e medida inteira do leiaute: sem dinheiro nem percentual.
INTEIROS_SEM_UNIDADE = {"serie", "nParcela", "tara", "capKG", "capM3", "qCTe", "qNFe"}


def converter(modelo: str, corpo: dict[str, Any]) -> Any:
    doc = DOC[modelo]
    return doc.em_tags.model_validate(corpo).converter(doc.pedido)


def recusa(modelo: str, corpo: dict[str, Any]) -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as erro:
        converter(modelo, corpo)
    return erro.value


def xml_de(modelo: str, corpo: dict[str, Any], monkeypatch) -> etree._Element:
    """O XML sem assinatura, com as regras do MOC desligadas: o que se confere é a montagem."""
    gerador = GERADOR[modelo]
    if modelo == "mdfe":
        monkeypatch.setattr(gerador, "_conferir_documento", lambda dados: None)
    else:
        monkeypatch.setattr(gerador, "validar_regras", lambda dados: ChaveAcesso.parse(dados.chave))
    v1 = converter(modelo, corpo)
    chave = montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=v1.emitente.cnpj,
        modelo=DOC[modelo].codigo,
        serie=str(v1.serie),
        numero="1",
        tp_emis=v1.tipo_emissao,
        c_nf="23456789",
    )
    dados = v1.model_copy(update={"numero": 1, "chave": chave}).para_dominio(ambiente="2")
    if modelo != "mdfe":
        dados = replace(
            com_contingencia(dados, v1.tipo_emissao, v1.contingencia),
            sign_qrcode="YXNzaW5hdHVyYQ==",
        )
    return gerador.gerar(dados)[0]


def _conferir(lido: Any, pedido: Any, onde: str, sobras: set[str]) -> None:
    if isinstance(pedido, dict):
        assert pedido.keys() <= lido.keys(), (onde, pedido.keys() - lido.keys())
        sobras |= {f"{onde}.{k}" for k in lido.keys() - pedido.keys()}
        for nome, valor in pedido.items():
            _conferir(lido[nome], valor, f"{onde}.{nome}", sobras)
        return
    if isinstance(pedido, list):
        assert len(lido) == len(pedido), onde
        for n, (a, b) in enumerate(zip(lido, pedido, strict=True)):
            _conferir(a, b, f"{onde}[{n}]", sobras)
        return
    assert lido == pedido, onde


@pytest.mark.parametrize("nome", CORPOS)
def test_onb_010_011_012_cada_campo_sai_na_tag_do_seu_nome_com_o_valor_do_pedido(
    nome, monkeypatch
) -> None:
    """Nada some, nada muda de lugar e nada é recalculado: o XML lido de volta é o pedido."""
    modelo, montar = CORPOS[nome]
    corpo = montar()
    doc = DOC[modelo].em_tags
    inf = xml_de(modelo, corpo, monkeypatch)
    sobras: set[str] = set()
    documento = doc.model_fields["documento"].annotation
    lido = tags.do_xml(_sem(inf, "emit"), documento)
    _conferir(lido, tags.normal(corpo["documento"]), "documento", sobras)
    emit = next(f for f in inf if etree.QName(f).localname == "emit")
    lido = tags.do_xml(emit, doc.model_fields["emitente"].annotation)
    _conferir(lido, tags.normal(corpo["emitente"]), "emitente", sobras)
    assert inf.findtext("{*}ide/{*}dhEmi") == corpo["dhEmi"]
    assert sobras == set(), "o XML tem campo do pedido que o pedido não informou"


def _sem(inf: etree._Element, tag: str) -> etree._Element:
    copia = etree.fromstring(etree.tostring(inf))
    for atributo in ("Id", "versao"):
        del copia.attrib[atributo]
    copia.remove(next(f for f in copia if etree.QName(f).localname == tag))
    return copia


@pytest.mark.parametrize("modelo", DOC)
def test_onb_012_todo_campo_do_pedido_foi_lido_no_xml(modelo) -> None:
    """Campo novo sem corpo que o exercite reprova aqui: o teste de ida e volta acima cobre o leiaute inteiro."""
    informados = {
        (classe, campo)
        for m, montar in CORPOS.values()
        if m == modelo
        for classe, campo, _ in tags.visitar(DOC[modelo].em_tags.model_validate(montar()))
    }
    faltam = {
        f"{classe.__name__}.{campo}"
        for classe in tags.classes(DOC[modelo].em_tags)
        if classe.__name__ not in ("CalculoIn", "TribCompraGovIn")
        for campo, marca in destinos(classe).items()
        if not isinstance(marca, Indisponivel) and (classe, campo) not in informados
    }
    assert faltam == {
        f"{DOC[modelo].em_tags.__name__}.{c}" for c in ("substitui_referencia", "cenario_simulacao")
    }


@pytest.mark.parametrize("modelo", DOC)
def test_onb_011_campo_com_valor_tem_unidade_e_todo_campo_tem_destino(modelo) -> None:
    """Valor e percentual terminam em `_cents`, `_ppm` ou `_dec`, sem `float`; nenhum campo fica sem destino."""
    esquema = DOC[modelo].em_tags.model_json_schema()
    assert '"number"' not in json.dumps(esquema)
    convertidas = tags.classes(DOC[modelo].em_tags, convertidas=True) - {
        DOC[modelo].em_tags,
        CalculoIn,
    }
    for classe in tags.classes(DOC[modelo].em_tags) - {DOC[modelo].em_tags}:
        assert issubclass(classe, Estrito), classe
        propriedades = classe.model_json_schema()["properties"]
        for nome, campo in classe.model_fields.items():
            tipos = {
                p.get("type") for p in (propriedades[nome], *propriedades[nome].get("anyOf", ()))
            }
            com_unidade = nome.endswith(("_cents", "_ppm"))
            assert not com_unidade or "integer" in tipos, nome
            assert com_unidade or "integer" not in tipos or nome in INTEIROS_SEM_UNIDADE, nome
            if classe in convertidas and destinos(classe)[nome] is None:
                grupo, _ = tags._modelo_do_campo(campo.annotation)
                assert grupo is not None, f"{classe.__name__}.{nome} não vai a lugar nenhum"


@pytest.mark.parametrize("nome", ["cte-rodo", "cteos-ICMS20", "simplificado-rodo", "mdfe-cep"])
def test_onb_012_grupo_que_o_motor_nao_monta_e_recusado_com_o_nome(nome) -> None:
    """`pgtoVinc` e os outros grupos do leiaute fora do motor: 409 com a tag, nunca descartados em silêncio."""
    modelo, montar = CORPOS[nome]
    pedido = DOC[modelo].em_tags.model_validate(montar())
    vistos = set()
    for grupo in {id(g): g for _, _, g in tags.visitar(pedido)}.values():
        for campo, marca in destinos(type(grupo)).items():
            if not isinstance(marca, Indisponivel | Somente) or (type(grupo), campo) in vistos:
                continue
            vistos.add((type(grupo), campo))
            antes = getattr(grupo, campo)
            setattr(grupo, campo, "9")
            with pytest.raises(ErroDeCliente) as erro:
                pedido.converter(DOC[modelo].pedido)
            setattr(grupo, campo, antes)
            assert erro.value.codigo is CodigoErro.CAPACIDADE_INDISPONIVEL, campo
            (detalhe,) = erro.value.extras["detalhes"]
            assert detalhe["capacidade"] == campo and detalhe["tag"].endswith(f".{campo}")
            assert detalhe["motivo"] == marca.motivo
    esperados = {
        (classe, campo)
        for classe in {type(g) for _, _, g in tags.visitar(pedido)}
        for campo, marca in destinos(classe).items()
        if isinstance(marca, Indisponivel | Somente)
    }
    assert vistos == esperados and vistos
    assert (modelo == "mdfe") is ("pgtoVinc" not in {campo for _, campo in vistos})


def _detalhes(erro: ErroDeCliente) -> list[tuple[Any, Any]]:
    assert erro.codigo is CodigoErro.PEDIDO_INVALIDO
    return [(d["campo"], d["regra"]) for d in erro.extras["detalhes"]]


@pytest.mark.parametrize(
    ("caminho", "valor", "campo", "trecho"),
    [
        # 12,0001 % não cabe nas duas casas do `TDec_0302`: recusado, não arredondado.
        ("documento.imp.ICMS.ICMS00.pICMS_ppm", 120001, None, "digits in total"),
        ("documento.infCTeNorm.infCarga.infQ.0.qCarga_dec", "1.00001", None, "4 decimal places"),
        ("documento.vPrest.vTPrest_cents", 0, None, "greater than 0"),
        ("documento.ide.tpServ", "9", None, "Input should be"),
        ("documento.ide.tpCTe", "5", "documento", "/v1/transportes/cte-simplificado"),
        ("documento.rem.CNPJ", ..., "documento.rem", "exatamente um documento"),
        ("documento.rem.CPF", "12345678909", "documento.rem", "CNPJ ou CPF"),
        ("emitente.CNPJ", ..., "emitente.CNPJ", "Field required"),
        ("documento.ide.cUF", "53", None, "deve ser 52"),
        ("documento.ide.UFEnv", "DF", None, "deve ser GO"),
        ("documento.ide.cMunEnv", "5300108", None, "deve ser 5208707"),
        ("documento.rem.enderReme.cMun", "9999999", None, "tabela do IBGE"),
    ],
)
def test_onb_012_recusa_cita_a_tag_do_pedido(caminho, valor, campo, trecho) -> None:
    detalhes = _detalhes(recusa("cte", com(exemplos.CTE, caminho, valor)))
    esperado = campo or caminho.replace("infQ.0", "infQ[1]")
    assert [d[0] for d in detalhes] == [esperado]
    assert trecho in detalhes[0][1]


def test_onb_012_falta_dentro_de_grupo_aninhado_cita_a_tag() -> None:
    corpo = com(exemplos.CTE, "documento.imp.ICMS", {"ICMS45": {"CST": "40", "cBenef": "GO123456"}})
    assert _detalhes(recusa("cte", corpo)) == [
        ("documento.imp.ICMS.ICMS45.vICMSDeson_cents", "Field required")
    ]
    com_os_dois = com(
        exemplos.CTEOS, "documento.infCTeNorm.infModal.rodoOS.NroRegEstadual", "1" * 25
    )
    assert _detalhes(recusa("cteos", com_os_dois)) == [
        (
            "documento.infCTeNorm.infModal.rodoOS",
            "Value error, modal leva só um: TAF ou NroRegEstadual",
        )
    ]


def test_recusa_nao_repete_o_valor_recebido() -> None:
    erro = recusa("cte", com(exemplos.CTE, "documento.rem.email", "fulano-sem-arroba"))
    assert "fulano" not in str(erro) + str(erro.extras)
    assert erro.__cause__ is None and erro.__suppress_context__


@pytest.mark.parametrize(
    ("caminho", "valor", "escolha"),
    [
        ("documento.ide.toma3", ..., "toma3, toma4"),
        ("documento.ide.toma4", tags.cte()["documento"]["ide"]["toma4"], "toma3, toma4"),
        ("documento.imp.ICMS.ICMSSN", {"CST": "90", "indSN": "1"}, "ICMS00"),
        ("documento.imp.ICMS", {}, "ICMS00"),
        ("documento.autXML", [{}], "CNPJ, CPF"),
        ("documento.autXML", [{"CNPJ": tags.CNPJ_3, "CPF": tags.CPF}], "CNPJ, CPF"),
    ],
)
def test_onb_012_escolha_do_leiaute_e_exatamente_um(caminho, valor, escolha) -> None:
    with pytest.raises(ValidationError, match="exatamente um de") as erro:
        DOC["cte"].em_tags.model_validate(com(exemplos.CTE, caminho, valor))
    assert escolha in str(erro.value)


@pytest.mark.parametrize(
    ("caminho", "valor"),
    [
        ("documento.vPrest.vTPrest_cents", 100.5),
        ("documento.vPrest.vTPrest_cents", 100.0),
        ("documento.vPrest.vTPrest_cents", True),
        ("documento.imp.IBSCBS.gIBSCBS.gIBSUF.vIBSUF_cents", "9.00"),
        ("documento.vPrest.Comp.0.vComp_cents", "100"),
        ("documento.vPrest.vTPrest_cents", "100.00"),
        ("documento.vPrest.vTPrest_cents", -1),
        ("documento.imp.ICMS.ICMS00.pICMS_ppm", 1_000_001),
        ("documento.infCTeNorm.infCarga.infQ.0.qCarga_dec", 10.5),
        ("documento.infCTeNorm.infCarga.infQ.0.qCarga_dec", "1e3"),
        ("documento.vPrest.vTPrest", 100),
        ("documento.ide.nCT", "1"),
        ("documento.emit", {}),
        ("emitente.enderEmit.logradouro", "RUA"),
        ("dhEmi", "2026-12-10T14:30:00"),
    ],
)
def test_onb_011_012_fora_da_unidade_ou_do_nome_e_recusado(caminho, valor) -> None:
    with pytest.raises(ValidationError):
        DOC["cte"].em_tags.model_validate(com(exemplos.CTE, caminho, valor))


@pytest.mark.parametrize(
    ("qtd", "aceita"), [("12.3456", True), ("12.34560", False), ("12.34567", False)]
)
def test_onb_011_170_quantidade_da_carga_do_mdfe_nao_e_arredondada(qtd, aceita) -> None:
    corpo = com(exemplos.MDFE, "documento.tot.qCarga_dec", qtd)
    if not aceita:
        with pytest.raises(ValidationError):
            DOC["mdfe"].em_tags.model_validate(corpo)
        return
    assert str(converter("mdfe", corpo).peso) == qtd


def test_municipio_sem_nome_sai_da_tabela_do_ibge_e_o_informado_prevalece() -> None:
    v1 = converter("cte", exemplos.CTE)
    assert (v1.inicio.municipio, v1.fim.municipio) == ("Goiânia", "Brasília")
    informado = com(exemplos.CTE, "documento.ide.xMunIni", "GOIANIA")
    assert converter("cte", informado).inicio.municipio == "GOIANIA"
    exterior = com(exemplos.CTE, "documento.ide.cMunIni", "9999999")
    exterior["documento"]["ide"] |= {"xMunIni": "EXTERIOR", "UFIni": "EX"}
    assert converter("cte", exterior).inicio.municipio == "EXTERIOR"


# ---------------------------------------------------------------------------- totais


def _divergentes(erro: ErroDeCliente) -> dict[str, tuple[Any, Any]]:
    assert erro.codigo is CodigoErro.TOTAL_DIVERGENTE
    return {d["tag"]: (d["esperado"], d["recebido"]) for d in erro.extras["detalhes"]}


def test_onb_160_totais_do_simplificado_sao_a_soma_das_entregas() -> None:
    corpo = com(exemplos.CTE_SIMPLIFICADO, "documento.total.vTPrest_cents", 10001)
    corpo["documento"]["total"]["vTRec_cents"] = 9999
    assert _divergentes(recusa("cte-simplificado", corpo)) == {
        "documento/total/vTPrest": (10000, 10001),
        "documento/total/vTRec": (10000, 9999),
    }


def test_onb_160_ibscbstot_informado_e_conferido_campo_a_campo() -> None:
    corpo = com(tags.cte_simplificado(), "documento.total.IBSCBSTot.gIBS.gIBSUF.vDif_cents", 1)
    assert _divergentes(recusa("cte-simplificado", corpo)) == {
        "documento/total/IBSCBSTot/gIBS/gIBSUF/vDif": (22, 1)
    }
    sem_itens = tags.cte_simplificado()
    for entrega in sem_itens["documento"]["det"]:
        del entrega["IBSCBS"]
    divergentes = _divergentes(recusa("cte-simplificado", sem_itens))
    assert divergentes["documento/total/IBSCBSTot/vBCIBSCBS"] == (None, 17602)


@pytest.mark.parametrize(
    ("q_cte", "q_nfe", "esperado"),
    [
        (2, 1, {}),
        (None, None, {"documento/tot/qCTe": ("2", None), "documento/tot/qNFe": ("1", None)}),
        (3, 1, {"documento/tot/qCTe": ("2", "3")}),
    ],
)
def test_onb_170_totais_do_mdfe_contam_os_documentos(q_cte, q_nfe, esperado) -> None:
    corpo = tags.mdfe()
    corpo["documento"]["tot"] |= {"qCTe": q_cte, "qNFe": q_nfe}
    if not esperado:
        assert converter("mdfe", corpo).unidade_carga == "02"
        return
    assert _divergentes(recusa("mdfe", corpo)) == esperado


def test_onb_170_cuf_do_mdfe_e_conferida_com_o_emitente() -> None:
    assert _detalhes(recusa("mdfe", com(exemplos.MDFE, "documento.ide.cUF", "53"))) == [
        ("documento.ide.cUF", "deve ser 52")
    ]


def test_grupos_do_ibscbs_sao_as_mesmas_classes_da_nfe() -> None:
    usadas = tags.classes(DOC[str(ModeloV2.CTE)].em_tags)
    assert {rtc.IbsUfIn, rtc.IbsMunIn, rtc.DifIn, rtc.RedIn, rtc.DevTribIn} <= usadas


def test_marca_conferida_fixa_no_tipo_nao_aceita_outro_valor() -> None:
    assert isinstance(
        destinos(
            DOC["cte"].em_tags.model_fields["documento"].annotation.model_fields["ide"].annotation
        )["mod"],
        Conferido,
    )
    with pytest.raises(ValidationError):
        DOC["cte"].em_tags.model_validate(com(exemplos.CTE, "documento.ide.mod", "67"))


def test_unidade_errada_dentro_de_lista_cita_a_posicao() -> None:
    corpo = com(exemplos.CTE, "documento.vPrest.Comp.0.vComp_cents", "100.00")
    with pytest.raises(ValidationError, match=r"documento\.vPrest\.Comp\[1\]\.vComp_cents"):
        DOC["cte"].em_tags.model_validate(corpo)


@pytest.mark.parametrize(
    ("centavos", "reais"), [(10000, "100"), (1000, "10"), (100, "1"), (10050, "100.5"), (1, "0.01")]
)
def test_valor_redondo_sai_sem_notacao_cientifica(centavos, reais) -> None:
    """O valor aparece em mensagem de recusa do gerador: `100`, não `1E+2`."""
    v1 = converter("cte", com(exemplos.CTE, "documento.vPrest.vTPrest_cents", centavos))
    assert str(v1.valor_total) == reais
