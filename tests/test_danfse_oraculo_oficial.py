"""Oráculo oficial do DANFSe: o nosso DANFSe contra o gerador da Receita Federal.

O gerador oficial (`github.com/ReceitaFederal/calculadora-rtc-gerador-danfse`, MIT, em Go) é
construído por `scripts/oraculo_danfse_oficial.py` no commit fixado ali. O nosso extrator
(`tests/danfse_oracle_oficial/extrator/main.go`) roda o preparador e o apresentador dele e devolve
o `DocumentoDanfse` em JSON — exatamente o que o renderizador oficial desenha no PDF.

O que se compara são **valores fiscais por campo**, não pixels: cada campo do documento oficial
está em uma de cinco listas, e um teste garante que nenhum campo fica de fora.

- `CAMPOS`: comparados; divergência reprova.
- `CODIGOS`: o nosso PDF imprime o código do XML, o oficial a descrição da NT 008; compara-se o
  código decodificado pela tabela da NT, que pega caminho de extração errado.
- `LIMITACOES_DO_OFICIAL`: o gerador oficial (commit fixado) não lê o campo no leiaute da NT 009;
  o teste exige o valor que ele mostra hoje, para que a correção dele apareça como falha aqui.
- `ESCOLHAS_NOSSAS`: valores que o oficial deriva por cálculo e o nosso não (regra do produto:
  nenhum campo é recalculado; o XML prevalece).
- `NAO_IMPRESSOS` e `ESTRUTURA`: o que o nosso DANFSe ainda não imprime (lacuna de leiaute
  conhecida, em `docs/REFERENCIAS.md`) e o que é só diagramação (título, visibilidade, marca d'água).

Execução: o teste só é pulado quando `go` não existe na máquina. No CI (`CI=true`) o binário tem
de ter sido construído antes; se não foi, o teste falha.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404 - executa o binário do oráculo construído por nós
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from app.danfse.model import DanfseData, Pessoa
from app.danfse.parser import parse_danfse
from lxml import etree
from pypdf import PdfReader
from scripts.oraculo_danfse_oficial import binario, construir

RAIZ = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures")
XSD_NT009 = RAIZ / "src" / "notasbr" / "schemas" / "nfse-1.01" / "NFSe_v1.01.xsd"
ZIP_PRE_NT009 = RAIZ / "sources" / "oficiais" / "esquemas-xsd-v1.01-20260209.zip"

#: Fixture sintética por leiaute. As duas validam no XSD do próprio leiaute.
LEIAUTES = {
    "nt009": FIXTURES / "danfse_oracle.xml",
    "pre_nt009": FIXTURES / "danfse_oracle_pre_nt009.xml",
}


# --------------------------------------------------------------------------- oráculo


def _executavel() -> Path:
    if binario().is_file():
        return binario()
    if os.environ.get("CI") == "true":
        pytest.fail(
            "oráculo oficial do DANFSe não construído no CI: rode "
            "`python -m scripts.oraculo_danfse_oficial` antes do pytest"
        )
    if shutil.which("go") is None:
        pytest.skip("`go` não instalado: oráculo oficial do DANFSe não roda nesta máquina")
    return construir()


@dataclass(frozen=True)
class Execucao:
    leiaute: str
    oficial: dict[str, Any]
    pdf_oficial: bytes
    nosso: DanfseData


@pytest.fixture(scope="module", params=sorted(LEIAUTES))
def execucao(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Execucao:
    xml = LEIAUTES[request.param]
    pdf = tmp_path_factory.mktemp("danfse-oficial") / f"{request.param}.pdf"
    saida = subprocess.run(  # nosec B603 - binário nosso, argumentos fixos, sem shell
        [str(_executavel()), str(xml), str(pdf)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return Execucao(
        leiaute=request.param,
        oficial=json.loads(saida.stdout),
        pdf_oficial=pdf.read_bytes(),
        nosso=parse_danfse(xml.read_bytes()),
    )


def _valor(documento: dict[str, Any], caminho: str) -> Any:
    atual: Any = documento
    for parte in caminho.split("."):
        atual = atual[parte]
    return atual


def _folhas(documento: dict[str, Any], prefixo: str = "") -> set[str]:
    folhas: set[str] = set()
    for chave, valor in documento.items():
        caminho = f"{prefixo}{chave}"
        if isinstance(valor, dict):
            folhas |= _folhas(valor, f"{caminho}.")
        else:
            folhas.add(caminho)
    return folhas


# --------------------------------------------------------------------------- normalização


def _texto(valor: str) -> str:
    valor = valor.strip()
    return "" if valor == "-" else valor


def _digitos(valor: str) -> str:
    return re.sub(r"\D", "", _texto(valor))


def _numero(valor: str) -> Decimal:
    """`R$ 1.234,56`, `0,05%`, `5,00` (oficial) e `1234,56`, `0.05` (nosso) viram Decimal."""
    valor = _texto(valor).removeprefix("R$").removesuffix("%").strip()
    if not valor:
        return Decimal(0)
    if "," in valor:
        valor = valor.replace(".", "").replace(",", ".")
    return Decimal(valor)


def _data(valor: str) -> str:
    valor = _texto(valor)
    achado = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})(?: (\d{2}:\d{2}:\d{2}))?", valor)
    if achado:
        dia, mes, ano, hora = achado.groups()
        return f"{ano}-{mes}-{dia}" + (f"T{hora}" if hora else "")
    return valor[:19]


@dataclass(frozen=True)
class Campo:
    """Um campo do documento oficial e o valor correspondente no nosso modelo."""

    oficial: str
    nosso: Callable[[DanfseData], str]
    normalizar: Callable[[str], Any]
    #: Para campos oficiais que juntam vários valores com " / ".
    parte: int | None = None


def _tomador(dados: DanfseData) -> Pessoa:
    return dados.tomador or Pessoa()


CAMPOS: tuple[Campo, ...] = (
    Campo("Acesso.ChaveAcesso", lambda d: d.chave_acesso, _texto),
    Campo("Acesso.NumeroNFSe", lambda d: d.numero, _texto),
    Campo("Acesso.Competencia", lambda d: d.competencia, _data),
    Campo("Acesso.DataHoraEmissaoNFSe", lambda d: d.data_processamento, _data),
    Campo("Acesso.NumeroDPS", lambda d: d.numero_dps, _texto),
    Campo("Acesso.SerieDPS", lambda d: d.serie_dps, _texto),
    Campo("Acesso.DataHoraEmissaoDPS", lambda d: d.data_emissao_dps, _data),
    Campo("Partes.Emitente.CNPJCPFNIF", lambda d: d.prestador.documento, _digitos),
    Campo("Partes.Emitente.InscricaoMunicipal", lambda d: d.prestador.inscricao_municipal, _texto),
    Campo("Partes.Emitente.Telefone", lambda d: d.prestador.telefone, _digitos),
    Campo("Partes.Emitente.Nome", lambda d: d.prestador.nome, _texto),
    Campo("Partes.Emitente.Endereco", lambda d: d.prestador.endereco, _texto),
    Campo("Partes.Emitente.Email", lambda d: d.prestador.email, _texto),
    Campo("Partes.Tomador.CNPJCPFNIF", lambda d: _tomador(d).documento, _digitos),
    Campo("Partes.Tomador.InscricaoMunicipal", lambda d: _tomador(d).inscricao_municipal, _texto),
    Campo("Partes.Tomador.Telefone", lambda d: _tomador(d).telefone, _digitos),
    Campo("Partes.Tomador.Nome", lambda d: _tomador(d).nome, _texto),
    Campo("Partes.Tomador.Endereco", lambda d: _tomador(d).endereco, _texto),
    Campo("Partes.Tomador.Email", lambda d: _tomador(d).email, _texto),
    Campo("Servico.CodigoTribNacMun", lambda d: d.codigo_tributacao, _digitos),
    Campo("Servico.CodigoNBS", lambda d: d.codigo_nbs, _digitos),
    Campo("Servico.DescServ", lambda d: d.descricao_servico, _texto),
    Campo("Tributacoes.Municipal.BCISSQN", lambda d: d.issqn.base_calculo, _numero),
    Campo("Tributacoes.Municipal.AliqAplic", lambda d: d.issqn.aliquota, _numero),
    Campo("Tributacoes.Municipal.ISSQNApurado", lambda d: d.issqn.valor, _numero),
    Campo(
        "Tributacoes.Municipal.DescontoIncond",
        lambda d: d.totais.desconto_incondicionado,
        _numero,
    ),
    Campo("Tributacoes.Federal.IRRF", lambda d: d.federal.ret_irrf, _numero),
    Campo("Tributacoes.Federal.ContribPrevidRet", lambda d: d.federal.ret_cp, _numero),
    Campo("Tributacoes.Federal.ContribSocRet", lambda d: d.federal.ret_csll, _numero),
    Campo("Tributacoes.IBSCBS.BCPosExclusoes", lambda d: d.ibscbs.base_calculo, _numero),
    Campo(
        "Tributacoes.IBSCBS.AliqIBSUFIBSMun", lambda d: d.ibscbs.aliquota_ibs_uf, _numero, parte=0
    ),
    Campo(
        "Tributacoes.IBSCBS.AliqIBSUFIBSMun", lambda d: d.ibscbs.aliquota_ibs_mun, _numero, parte=1
    ),
    Campo("Tributacoes.IBSCBS.ValorEstIBS", lambda d: d.ibscbs.valor_ibs_uf, _numero),
    Campo("Tributacoes.IBSCBS.ValorMunIBS", lambda d: d.ibscbs.valor_ibs_mun, _numero),
    Campo("Tributacoes.IBSCBS.ValorTotalIBS", lambda d: d.ibscbs.total_ibs, _numero),
    Campo("Tributacoes.IBSCBS.AliqCBS", lambda d: d.ibscbs.aliquota_cbs, _numero),
    Campo("Tributacoes.IBSCBS.ValorTotalCBS", lambda d: d.ibscbs.valor_cbs, _numero),
    Campo("Totais.ValorOperacaoServico", lambda d: d.totais.valor_servico, _numero),
    Campo("Totais.DescontoIncond", lambda d: d.totais.desconto_incondicionado, _numero),
    Campo("Totais.DescontoCond", lambda d: d.totais.desconto_condicionado, _numero),
    Campo("Totais.TotalRetencoes", lambda d: d.totais.total_retencoes, _numero),
    Campo("Totais.ValorLiquido", lambda d: d.totais.valor_liquido, _numero),
    Campo("Totais.ValorLiquidoIBSCBS", lambda d: d.totais.valor_liquido_mais_ibs_cbs, _numero),
)

#: Campo oficial -> (código no nosso modelo, tabela da NT 008 com as descrições que as fixtures usam).
CODIGOS: dict[str, tuple[Callable[[DanfseData], str], dict[str, str]]] = {
    "Acesso.Situacao": (lambda d: d.situacao, {"100": "NFS-e Regular"}),
    "Cabecalho.AmbienteGerador": (lambda d: d.ambiente, {"2": "Ambiente de Homologação"}),
    "Tributacoes.Municipal.TribISSQN": (lambda d: d.issqn.trib_issqn, {"1": "Operação Tributável"}),
    "Tributacoes.Municipal.RetISSQN": (lambda d: d.issqn.retencao, {"1": "Não Retido"}),
}

#: O gerador oficial lê estes campos só nos caminhos anteriores à NT 009 (`DPS/.../IBSCBS/finNFSe`
#: e `IBSCBS/valores/trib/gIBSCBS/CST`). Num XML da NT 009 (XSD em `src/notasbr/schemas/nfse-1.01`)
#: ele imprime "-"; no leiaute anterior, o valor é comparado. Campo -> motivo.
LIMITACOES_DO_OFICIAL: dict[str, str] = {
    "Acesso.Finalidade": "finNFSe da NT 009 fica em `infDPS`; o oficial procura em `IBSCBS`",
    "Tributacoes.IBSCBS.CSTcClassTrib": "CST da NT 009 fica em `trib`; o oficial procura em `trib/gIBSCBS`",
}
FINALIDADE = {"0": "NFS-e regular"}

#: O oficial calcula; o nosso não recalcula nada (o XML prevalece). As parcelas são comparadas.
ESCOLHAS_NOSSAS: dict[str, str] = {
    "Totais.TotalIBSCBS": "soma vIBSTot + vCBS; o nosso imprime as duas parcelas",
    "Tributacoes.IBSCBS.ExclusoesReducoesBC": "soma descontos, ISSQN, deduções e PIS/COFINS",
}

#: Dado que o nosso DANFSe ainda não imprime (lacuna de leiaute conhecida, ver docs/REFERENCIAS.md).
NAO_IMPRESSOS: frozenset[str] = frozenset(
    {
        "Acesso.CodigoQR",
        "Acesso.TipoEmitente",
        "Cabecalho.Municipio",
        "Cabecalho.UF",
        "Cabecalho.TipoAmbiente",
        "Partes.Emitente.MunicipioUF",
        "Partes.Emitente.CodigoIBGECEP",
        "Partes.Emitente.SimplesNacional",
        "Partes.Emitente.RegimeApuracaoSN",
        "Partes.Tomador.MunicipioUF",
        "Partes.Tomador.CodigoIBGECEP",
        "Servico.LocalPrestacaoUF",
        "Servico.XTribNac",
        "Tributacoes.Municipal.MunicipioUFPAISIncid",
        "Tributacoes.Municipal.RegEspTrib",
        "Tributacoes.Municipal.TpImunidade",
        "Tributacoes.Municipal.SuspensaoExig",
        "Tributacoes.Municipal.NProcessoSusp",
        "Tributacoes.Municipal.BeneficioMunicipal",
        "Tributacoes.Municipal.CalculoBM",
        "Tributacoes.Municipal.TotalDeducoes",
        "Tributacoes.Federal.PISDebito",
        "Tributacoes.Federal.COFINSDebito",
        "Tributacoes.Federal.DescContribRet",
        "Tributacoes.IBSCBS.IndOpCodIBGELocalidadeUF",
        "Tributacoes.IBSCBS.RedAliqIBSRedAliqCBS",
        "Tributacoes.IBSCBS.AliqEfetMunIBS",
        "Tributacoes.IBSCBS.AliqEfetEstIBS",
        "Tributacoes.IBSCBS.AliqEfetCBS",
        "InformacoesComplementares.Conteudo",
    }
    | {
        f"Partes.{parte}.{campo}"
        for parte in ("Destinatario", "Intermediario")
        for campo in (
            "CNPJCPFNIF",
            "InscricaoMunicipal",
            "Telefone",
            "Nome",
            "MunicipioUF",
            "CodigoIBGECEP",
            "Endereco",
            "Email",
        )
    }
)


def _estrutura(caminho: str) -> bool:
    """Diagramação, cópia de outro campo ou campo que não existe para aquela parte."""
    folha = caminho.rsplit(".", 1)[-1]
    return (
        caminho.startswith(("MarcaDagua.", "Canhoto."))
        or folha in {"Titulo", "Visivel", "MensagemSupressao"}
        or caminho
        in {
            "Cabecalho.MarcaDagua",
            "Cabecalho.ExibicaoDescServ",  # cópia de Servico.DescServ
            "Servico.DescServOriginal",  # idem, sem truncar
            "Cabecalho.ExibicaoCompl",  # cópia de InformacoesComplementares.Conteudo
            "Cabecalho.ExibicaoLinhaTributos",
            "InformacoesComplementares.ConteudoOriginal",
            "InformacoesComplementares.LinhaTributos",
            "Tributacoes.Federal.ExibirPisCofins",  # regra de exibição por data
        }
        or (folha in {"SimplesNacional", "RegimeApuracaoSN"} and ".Emitente." not in caminho)
    )


# --------------------------------------------------------------------------- testes


def _xsd_pre_nt009(destino: Path) -> etree.XMLSchema:
    """XSD 1.01 de 09/02/2026, do ZIP oficial versionado.

    Uma correção, e só ela: o padrão de `TSSerieDPS` foi publicado como `^0{0,4}\\d{1,5}$`. Em XSD,
    `^` e `$` são literais, então o padrão como publicado não aceita série nenhuma.
    """
    with zipfile.ZipFile(ZIP_PRE_NT009) as pacote:
        for nome in pacote.namelist():
            if nome.startswith("Schemas/1.01/") and nome.endswith(".xsd"):
                conteudo = pacote.read(nome).replace(
                    b'value="^0{0,4}\\d{1,5}$"', b'value="0{0,4}\\d{1,5}"'
                )
                (destino / Path(nome).name).write_bytes(conteudo)
    return etree.XMLSchema(etree.parse(str(destino / "NFSe_v1.01.xsd")))


def test_fixtures_validam_no_xsd_do_proprio_leiaute(tmp_path: Path) -> None:
    """Fixture fora do XSD foi o que escondeu os caminhos inventados do parser até aqui."""
    nt009 = etree.XMLSchema(etree.parse(str(XSD_NT009)))
    pre = _xsd_pre_nt009(tmp_path)
    for esquema, xml, valido in (
        (nt009, LEIAUTES["nt009"], True),
        (pre, LEIAUTES["pre_nt009"], True),
        (nt009, LEIAUTES["pre_nt009"], False),
        (pre, LEIAUTES["nt009"], False),
    ):
        assert esquema.validate(etree.parse(str(xml))) is valido, (xml.name, esquema.error_log)


def test_classificacao_cobre_todo_campo_do_oficial(execucao: Execucao) -> None:
    """Campo novo no gerador oficial reprova até alguém decidir se é comparado ou não."""
    comparados = {campo.oficial for campo in CAMPOS} | set(CODIGOS)
    listas = (
        comparados,
        set(LIMITACOES_DO_OFICIAL),
        set(ESCOLHAS_NOSSAS),
        set(NAO_IMPRESSOS),
    )
    for i, lista in enumerate(listas):
        for outra in listas[i + 1 :]:
            assert not lista & outra, lista & outra
    folhas = _folhas(execucao.oficial)
    classificados = set().union(*listas)
    assert classificados <= folhas, classificados - folhas
    sobra = {f for f in folhas - classificados if not _estrutura(f)}
    assert sobra == set(), f"campos do DANFSe oficial sem classificação: {sorted(sobra)}"


@pytest.mark.parametrize("campo", CAMPOS, ids=lambda c: f"{c.oficial}[{c.parte}]")
def test_campo_igual_ao_oficial(execucao: Execucao, campo: Campo) -> None:
    oficial = _valor(execucao.oficial, campo.oficial)
    if campo.parte is not None:
        oficial = oficial.split(" / ")[campo.parte]
    nosso = campo.nosso(execucao.nosso)
    assert campo.normalizar(nosso) == campo.normalizar(oficial), (campo.oficial, nosso, oficial)


@pytest.mark.parametrize("caminho", sorted(CODIGOS))
def test_codigo_corresponde_a_descricao_oficial(execucao: Execucao, caminho: str) -> None:
    extrair, tabela = CODIGOS[caminho]
    codigo = extrair(execucao.nosso)
    assert tabela.get(codigo) == _valor(execucao.oficial, caminho), (caminho, codigo)


def test_campos_que_o_oficial_le_so_no_leiaute_anterior(execucao: Execucao) -> None:
    nosso = execucao.nosso
    finalidade = _valor(execucao.oficial, "Acesso.Finalidade")
    cst = _valor(execucao.oficial, "Tributacoes.IBSCBS.CSTcClassTrib")
    assert nosso.ibscbs.cst_class == "000 / 000001"
    assert nosso.finalidade == "0"
    if execucao.leiaute == "nt009":
        assert (finalidade, cst) == ("-", "-"), "o oficial passou a ler a NT 009: comparar direto"
    else:
        assert finalidade == FINALIDADE[nosso.finalidade]
        assert cst == nosso.ibscbs.cst_class


def test_pdf_oficial_gerado_com_os_mesmos_valores(execucao: Execucao) -> None:
    """O renderizador oficial também roda: o PDF dele tem o que o JSON do apresentador diz."""
    assert execucao.pdf_oficial.startswith(b"%PDF")
    texto = " ".join(
        pagina.extract_text() or "" for pagina in PdfReader(BytesIO(execucao.pdf_oficial)).pages
    )
    for caminho in ("Acesso.NumeroNFSe", "Partes.Emitente.Nome", "Totais.ValorLiquido"):
        assert _valor(execucao.oficial, caminho) in texto, caminho
