"""Cada ponto de `app/` que deixou `isdigit()` ou `\\d` pelo `0-9` ASCII, exercitado com dígito de outro alfabeto.

`tests/test_digitos_ascii_inventario.py` prova que não sobrou nenhum; este arquivo prova o efeito em cada um que foi
trocado na junção com o lote do CNPJ alfanumérico e da reforma (o inventário ficou sem exceções). O valor de controle
em ASCII passa; o mesmo valor com dígito árabe-índico (U+0660 a U+0669) ou de largura total (U+FF10 a U+FF19), que `isdigit()`,
`int()` e o `\\d` do Python e do Pydantic aceitam, é recusado ou deixa de ser lido como número.
"""

from __future__ import annotations

import re
from re import _constants as sre_constants  # o `sre_constants` público foi descontinuado no 3.12
from re import _parser as sre_parse
from types import SimpleNamespace
from typing import Annotated, Any

import pytest
from app.api.v1.bpe import _cstat_numerico
from app.api.v1.nf3e import cstat_publico
from app.api.v2.bpe import dados_do_envelope
from app.api.v2.nfse import numero_da_nfse
from app.api.v2.transportes import _resposta_gravada
from app.assessment import providers
from app.contrato_v2.prova import extrair_prova_nfse, prova_nfse_completa
from app.danfe.bpe import _data_e_hora
from app.danfe.comum import simbolos_code128_chave
from app.danfe.dce import numero_com_mascara
from app.db.models.enums import AmbienteFiscal
from app.dce import NS as NS_DCE
from app.dce.consulta import interpretar_status
from app.integra_contador.simulador_base import Recusa
from app.nfse.adapter import SefinMockAdapter, _chave_simulada, _pedido_para_o_duble
from app.nfse.constants import VersaoLeiaute
from app.nfse.dps import dps_para_bytes
from app.nfse.evento_em_voo import conferir_prova
from app.tributario import simples_previa
from lxml import etree
from pydantic import BaseModel, TypeAdapter, ValidationError

ARABE = str.maketrans("0123456789", "".join(chr(0x0660 + n) for n in range(10)))  # árabe-índico
LARGURA_TOTAL = str.maketrans("0123456789", "".join(chr(0xFF10 + n) for n in range(10)))
OUTROS_ALFABETOS = [ARABE, LARGURA_TOTAL]


def _outros(valor: str) -> list[str]:
    """O mesmo valor com os dígitos trocados pelos dos outros alfabetos (letras e pontuação ficam)."""
    return [valor.translate(tabela) for tabela in OUTROS_ALFABETOS]


def test_os_outros_alfabetos_enganam_isdigit_int_e_d() -> None:
    """O defeito existe: sem a troca, estes valores passariam por número."""
    for outro in _outros("123"):
        assert outro.isdigit() and int(outro) == 123
        assert re.fullmatch(r"\d+", outro)
        assert not outro.isascii()


# ---------------------------------------------------------------------------------------------
# `isdigit()` trocado por `isascii() and isdigit()`
# ---------------------------------------------------------------------------------------------
def test_cstat_numerico_do_bpe() -> None:
    assert _cstat_numerico("100")
    assert not any(_cstat_numerico(outro) for outro in _outros("100"))
    assert not _cstat_numerico(None)


def test_cstat_publico_da_nf3e_nao_devolve_codigo_de_outro_alfabeto() -> None:
    assert cstat_publico(SimpleNamespace(codigo_status="100", xml_autorizado=None)) == "100"
    for outro in _outros("100"):
        assert cstat_publico(SimpleNamespace(codigo_status=outro, xml_autorizado=None)) is None


def test_resposta_gravada_dos_transportes_so_com_cstat_ascii() -> None:
    assert _resposta_gravada(SimpleNamespace(codigo_status="100", mensagem_status="ok")) == {
        "cStat": "100",
        "xMotivo": "ok",
    }
    for outro in _outros("100"):
        assert _resposta_gravada(SimpleNamespace(codigo_status=outro, mensagem_status="ok")) is None


def test_dados_do_envelope_do_bpe_so_converte_centavos_ascii() -> None:
    assert dados_do_envelope({"vMulta_cents": "150", "xJust": "123"}) == {
        "vMulta_cents": 150,
        "xJust": "123",
    }
    for outro in _outros("150"):
        assert dados_do_envelope({"vMulta_cents": outro}) == {"vMulta_cents": outro}


def test_numero_da_nfse_v2() -> None:
    assert numero_da_nfse("42") == 42
    assert numero_da_nfse(None) is None
    assert numero_da_nfse("") is None
    assert all(numero_da_nfse(outro) is None for outro in _outros("42"))


def test_numero_da_dce_com_mascara() -> None:
    assert numero_com_mascara("123456789") == "123.456.789"
    for outro in _outros("123456789"):
        assert numero_com_mascara(outro) == outro, "sem máscara: não é número do leiaute"


def test_tempo_medio_do_status_da_dce() -> None:
    def status(tempo: str):
        raiz = etree.fromstring(
            f'<retConsStatServDCe xmlns="{NS_DCE}"><tpAmb>2</tpAmb><cStat>107</cStat>'
            f"<xMotivo>Servico em operacao</xMotivo><tMed>{tempo}</tMed></retConsStatServDCe>"
        )
        return interpretar_status(raiz)

    assert status("12").tempo_medio_s == 12
    for outro in _outros("12"):
        assert status(outro).tempo_medio_s is None


def test_periodo_do_das_mei_no_simulador_do_integra_contador() -> None:
    from tests.test_integra_contador_simulador_servicos import CONTRIBUINTE, _sim

    sim = _sim()
    mensagens, _ = sim._das_mei(CONTRIBUINTE, {"periodoApuracao": "202601"})
    assert mensagens[0]["codigo"] == "Sucesso-PGMEI"
    for outro in _outros("202601"):
        with pytest.raises(Recusa) as erro:
            sim._das_mei(CONTRIBUINTE, {"periodoApuracao": outro})
        assert erro.value.codigo == "[EntradaIncorreta-PGMEI-MSG_23030]"


def test_codigo_de_barras_da_chave_so_com_digitos_e_maiusculas_ascii() -> None:
    chave = "35" + "0" * 4 + "12ABC34501DE35" + "1" * 24
    assert simbolos_code128_chave(chave)[0] == 105
    for outro in _outros(chave):
        with pytest.raises(ValueError, match="só codifica dígitos e letras maiúsculas"):
            simbolos_code128_chave(outro)


class _ResumoFalso:
    """`sha256(...)` cujo `hexdigest()` traz dígito de outro alfabeto no meio dos ASCII."""

    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    def hexdigest(self) -> str:
        return "1\u06623\uff145ab"


def test_digitos_do_provedor_da_apuracao_so_ascii(monkeypatch) -> None:
    monkeypatch.setattr(providers.hashlib, "sha256", _ResumoFalso)
    assert providers._digitos("semente", 5) == "13500"


def test_chave_simulada_do_duble_so_com_digitos_ascii(monkeypatch) -> None:
    import hashlib

    monkeypatch.setattr(hashlib, "sha256", _ResumoFalso)
    chave = _chave_simulada(None, versao=VersaoLeiaute.V1_01)
    assert chave.isascii() and len(chave) == 50
    assert chave.startswith("13500000")


def test_prova_da_nfse_v2_exige_numero_ascii() -> None:
    from tests.test_nfse_leiaute_102 import _entrada

    xml = (
        SefinMockAdapter()
        .emitir(dps_para_bytes(_entrada(ambiente=AmbienteFiscal.HOMOLOGACAO)))
        .nfse_xml.decode("utf-8")
    )
    prova = extrair_prova_nfse(xml)
    assert prova_nfse_completa(prova, xml=xml, tp_amb="2", prestador="", simulacao=True)
    assert prova["nNFSe"]
    for outro in _outros(prova["nNFSe"]):
        assert not prova_nfse_completa(
            {**prova, "nNFSe": outro}, xml=xml, tp_amb="2", prestador=None
        )


# ---------------------------------------------------------------------------------------------
# `\d` trocado por `[0-9]` em expressão regular do `re`
# ---------------------------------------------------------------------------------------------
def test_data_e_hora_do_dabpe() -> None:
    assert _data_e_hora("2026-12-18T10:30:00-03:00") == ("18/12/2026", "10:30")
    for outro in _outros("2026-12-18T10:30:00-03:00"):
        assert _data_e_hora(outro) == (outro, "")
    # Um campo só fora do ASCII já basta para não ler a data (ano, mês, dia, hora).
    for inicio, fim in ((0, 4), (5, 7), (8, 10), (11, 16)):
        for tabela in OUTROS_ALFABETOS:
            valor = "2026-12-18T10:30:00-03:00"
            valor = valor[:inicio] + valor[inicio:fim].translate(tabela) + valor[fim:]
            assert _data_e_hora(valor) == (valor, ""), valor


def test_grupo_de_evento_do_pedido_no_duble_so_com_codigo_ascii() -> None:
    def codigo(grupo: str) -> str:
        pedido = (
            f'<pedRegEvento xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01"><infPedReg Id="PRE1">'
            f"<tpAmb>2</tpAmb><{grupo}/></infPedReg></pedRegEvento>"
        ).encode()
        return _pedido_para_o_duble("1" * 50, pedido, VersaoLeiaute.V1_01, "2")[0]

    assert codigo("e105102") == "105102"
    for outro in _outros("e105102"):
        assert codigo(outro) == "101101", "sem grupo reconhecido: o cancelamento mínimo do dublê"


def test_prova_do_evento_em_voo_nao_toma_elemento_de_outro_alfabeto_por_grupo() -> None:
    from app.certificates.cofre import CertificadoA1
    from app.nfse.evento import assinar_pedido_evento
    from app.nfse.eventos_tipos import construir_evento

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.test_nfse_leiaute_102 import CHAVE_101, CNPJ, DH, MOTIVO

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    pedido = construir_evento(
        "101101",
        campos={"cMotivo": "1", "xMotivo": MOTIVO},
        versao=VersaoLeiaute.V1_01,
        chave=CHAVE_101,
        cnpj_autor=CNPJ,
        ambiente="2",
        dh_evento=DH,
    )
    xml = (
        SefinMockAdapter()
        .registrar_evento(CHAVE_101, assinar_pedido_evento(pedido, certificado))
        .evento_xml
    )
    argumentos = {"chave": CHAVE_101, "codigo": "101101", "sequencia": 1, "tp_amb": "2"}
    assert conferir_prova(xml, **argumentos) == {"cMotivo": "1", "xMotivo": MOTIVO}
    for outro in _outros("e101102"):
        # Um elemento de nome `e` + seis dígitos de outro alfabeto ao lado do grupo não é grupo de evento.
        com_intruso = xml.replace(b"</e101101>", f"</e101101><{outro}/>".encode(), 1)
        assert conferir_prova(com_intruso, **argumentos) == {"cMotivo": "1", "xMotivo": MOTIVO}


def test_expressoes_da_lei_do_simples_so_leem_numero_ascii() -> None:
    parcela = "(Alíquota efetiva – 5,00%) x 33,50%"  # noqa: RUF001 - travessão do texto da lei
    assert simples_previa._RE_PARCELA.search(parcela)
    assert not any(simples_previa._RE_PARCELA.search(outro) for outro in _outros(parcela))
    for efetiva, partilha in zip(_outros("5,00"), _outros("33,50"), strict=True):
        assert not simples_previa._RE_PARCELA.search(parcela.replace("5,00", efetiva))
        assert not simples_previa._RE_PARCELA.search(parcela.replace("33,50", partilha))

    def nota(limiar: str, fixo: str) -> str:
        # Só os números lidos trocam de alfabeto: o "5a faixa" é literal da expressão.
        return (
            f"Sendo assim, na 5a faixa, quando a alíquota efetiva for superior a {limiar}%, a repartição será: "
            f"IRPJ 5a Faixa, com alíquota efetiva superior a {limiar}% x Percentual de ISS fixo em {fixo}%"
        )

    achado = simples_previa._RE_NOTA_TABELA.search(nota("14,92537", "5,00"))
    assert achado and (achado["limiar"], achado["fixo"]) == ("14,92537", "5,00")
    for limiar, fixo in zip(_outros("14,92537"), _outros("5,00"), strict=True):
        assert not simples_previa._RE_NOTA_TABELA.search(nota(limiar, "5,00"))
        assert not simples_previa._RE_NOTA_TABELA.search(nota("14,92537", fixo))


def test_limiar_da_nota_do_anexo_so_ascii() -> None:
    """`montar_tabelas_do_teto` lê o limiar da nota (*) da partilha: com dígito de outro alfabeto, a nota não diz."""
    tabela = SimpleNamespace(
        tributo_com_teto="ISS",
        teto_percentual=5,
        nota="superior a " + "14,92537".translate(ARABE) + "%",
    )
    with pytest.raises(simples_previa.FonteCorrompida, match="não diz a partir de que alíquota"):
        simples_previa.montar_tabelas_do_teto("", {"III": tabela})


# ---------------------------------------------------------------------------------------------
# `\d` trocado por `[0-9]` no `pattern` do Pydantic (engine do Rust, em que `\d` também é Unicode)
# ---------------------------------------------------------------------------------------------
_MARCA = "\x00"


def _amostra(no: Any) -> str:
    """Um valor mínimo que casa a expressão; cada posição de `[0-9]` sai como `_MARCA` para ser trocada depois."""
    saida = []
    for operador, argumento in no:
        if operador is sre_constants.LITERAL:
            saida.append(chr(argumento))
        elif operador is sre_constants.IN:
            faixas = [a for o, a in argumento if o is sre_constants.RANGE]
            if (sre_constants.CATEGORY, sre_constants.CATEGORY_DIGIT) in argumento:
                saida.append(_MARCA)  # `\\d`: o teste abaixo tem de reprová-lo
                continue
            literais = [a for o, a in argumento if o is sre_constants.LITERAL]
            if (ord("0"), ord("9")) in faixas:
                saida.append(_MARCA)
            else:
                saida.append(chr(faixas[0][0]) if faixas else chr(literais[0]))
        elif operador in (sre_constants.MAX_REPEAT, sre_constants.MIN_REPEAT):
            minimo, maximo, corpo = argumento
            saida.append(_amostra(corpo) * max(minimo, 1 if maximo else 0))
        elif operador is sre_constants.SUBPATTERN:
            saida.append(_amostra(argumento[-1]))
        elif operador is sre_constants.BRANCH:
            saida.append(_amostra(argumento[1][0]))
        elif operador is sre_constants.AT:
            continue
        else:  # forma nova de expressão quebra o teste, não passa calada
            raise AssertionError(f"expressão com {operador} sem amostra")
    return "".join(saida)


MODULOS_COM_PATTERN = (
    "app.contrato_v2.grupos",
    "app.contrato_v2.tipos",
    "app.cte.schemas",
    "app.cteos.schemas",
    "app.rtc.grupos",
)


def _padroes(metadados: list[Any], anotacao: Any) -> list[str]:
    """Os `pattern` do campo: os do próprio campo e os de dentro da anotação (`Decimal_ | None`, `list[Codigo]`...)."""
    from typing import get_args, get_origin

    achados = []
    for item in metadados:
        achados += _padroes(list(getattr(item, "metadata", [])), None)
        if isinstance(getattr(item, "pattern", None), str):
            achados.append(item.pattern)
    if get_origin(anotacao) is Annotated:
        base, *extra = get_args(anotacao)
        return achados + _padroes(extra, base)
    for argumento in get_args(anotacao):
        achados += _padroes([], argumento)
    return achados


def _campos_com_digito() -> list[tuple[str, str, TypeAdapter[Any], str]]:
    import importlib

    achados = []
    for nome in MODULOS_COM_PATTERN:
        modulo = importlib.import_module(nome)
        for classe in vars(modulo).values():
            if not (isinstance(classe, type) and issubclass(classe, BaseModel)):
                continue
            if classe.__module__ != nome:
                continue
            for campo, info in classe.model_fields.items():
                for padrao in dict.fromkeys(_padroes(info.metadata, info.annotation)):
                    if ("[0-9]" in padrao or "\\d" in padrao) and "A-Z" not in padrao:
                        adaptador = TypeAdapter(Annotated[info.annotation, info])
                        achados.append((classe.__name__, campo, adaptador, padrao))
    return achados


CAMPOS = _campos_com_digito()


def test_os_campos_trocados_estao_na_varredura() -> None:
    nomes = {(classe, campo) for classe, campo, _, _ in CAMPOS}
    assert {
        ("TribRegularIn", "CSTReg"),
        ("TribRegularIn", "cClassTribReg"),
    } <= nomes
    assert len(CAMPOS) >= 25
    assert not [p for *_, p in CAMPOS if "\\d" in p]


@pytest.mark.parametrize(
    ("classe", "campo", "adaptador", "padrao"),
    CAMPOS,
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_pattern_do_pydantic_recusa_digito_de_outro_alfabeto(
    classe: str, campo: str, adaptador: TypeAdapter[Any], padrao: str
) -> None:
    modelo = _amostra(sre_parse.parse(padrao))
    assert _MARCA in modelo, padrao
    adaptador.validate_python(modelo.replace(_MARCA, "7"))
    for digito in ("\u0667", "\uff17"):
        with pytest.raises(ValidationError):
            adaptador.validate_python(modelo.replace(_MARCA, digito))
