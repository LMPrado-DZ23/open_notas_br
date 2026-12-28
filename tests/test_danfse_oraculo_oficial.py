"""Oráculo oficial do DANFSe: o nosso DANFSe contra o gerador da Receita Federal.

O gerador oficial (`github.com/ReceitaFederal/calculadora-rtc-gerador-danfse`, MIT, em Go) é
construído por `scripts/oraculo_danfse_oficial.py` no commit fixado ali. O nosso extrator
(`tests/danfse_oracle_oficial/extrator/main.go`) roda o preparador e o apresentador dele e devolve
o `DocumentoDanfse` em JSON — exatamente o que o renderizador oficial desenha no PDF.

O que se compara são **valores fiscais por campo**, não pixels: cada campo do documento oficial
está em uma das listas abaixo, e um teste garante que nenhum campo fica de fora.

- `CAMPOS`: comparados nos dois leiautes; divergência reprova.
- `CODIGOS`: o modelo guarda o código do XML e o oficial traz a descrição; compara-se o código
  decodificado pela tabela do oficial, que pega caminho de extração errado. No nosso PDF sai a
  descrição do Anexo I v1.02 (`app.danfse.apresentacao`), que em `REDACAO_DIFERENTE` não é a do oficial.
- `LIMITACOES_DO_OFICIAL`: o gerador oficial (commit fixado) não lê o campo no leiaute da NT 009;
  o teste exige o valor vazio que ele mostra hoje (a correção dele aparece como falha aqui) e
  compara o valor na fixture do leiaute anterior.
- `ESCOLHAS_NOSSAS`: valores que o oficial deriva por cálculo e o nosso não (regra do produto:
  nenhum campo é recalculado; o XML prevalece). As parcelas são comparadas.
- `COMPARADOS_A_PARTE`: campo composto que tem teste próprio (informações complementares).
- `_estrutura`: o que é só diagramação (título, visibilidade, marca d'água) ou cópia de outro campo.

Além disso, todo valor comparado tem de sair no texto do **nosso** PDF **no formato do oficial** (data,
valor, alíquota, CNPJ, CPF, CEP, telefone e códigos), e todo código, com a descrição; e
três casos que as fixtures não exercitam rodam o oficial sobre uma variante da fixture, para que a
regra (e a diferença, quando há) fique explícita e testada: PIS/COFINS retidos (`tpRetPisCofins = 1`), nota sem
valor de tributos aproximados (`indTotTrib`) e destinatário igual ao tomador.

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
from app.danfse import apresentacao as nt
from app.danfse.model import DanfseData, Pessoa
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from lxml import etree
from pypdf import PdfReader
from scripts.oraculo_danfse_oficial import binario, construir

from tests.impressos_comum import descricao_impressa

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


def _rodar_oficial(xml: Path, pdf: Path | None = None) -> dict[str, Any]:
    argumentos = [str(_executavel()), str(xml)] + ([str(pdf)] if pdf else [])
    saida = subprocess.run(  # nosec B603 - binário nosso, argumentos fixos, sem shell
        argumentos, check=True, capture_output=True, timeout=120
    )
    resultado: dict[str, Any] = json.loads(saida.stdout)
    return resultado


def _texto_pdf(pdf: bytes) -> str:
    """Texto do PDF com todo espaço e quebra de linha colapsados em um espaço."""
    texto = " ".join(pagina.extract_text() or "" for pagina in PdfReader(BytesIO(pdf)).pages)
    return " ".join(texto.split())


@dataclass(frozen=True)
class Execucao:
    leiaute: str
    oficial: dict[str, Any]
    pdf_oficial: bytes
    nosso: DanfseData
    texto_nosso_pdf: str


@pytest.fixture(scope="module", params=sorted(LEIAUTES))
def execucao(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Execucao:
    xml = LEIAUTES[request.param]
    pdf = tmp_path_factory.mktemp("danfse-oficial") / f"{request.param}.pdf"
    nosso = parse_danfse(xml.read_bytes())
    return Execucao(
        leiaute=request.param,
        oficial=_rodar_oficial(xml, pdf),
        pdf_oficial=pdf.read_bytes(),
        nosso=nosso,
        texto_nosso_pdf=_texto_pdf(gerar_danfse(nosso)),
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

    def valor_oficial(self, documento: dict[str, Any]) -> str:
        valor: str = _valor(documento, self.oficial)
        if self.parte is None:
            return valor
        if _texto(valor) == "":
            return ""
        partes = valor.split(" / ")
        return partes[self.parte] if self.parte < len(partes) else ""


def _tomador(dados: DanfseData) -> Pessoa:
    return dados.tomador or Pessoa()


def _destinatario(dados: DanfseData) -> Pessoa:
    return dados.destinatario or Pessoa()


def _intermediario(dados: DanfseData) -> Pessoa:
    return dados.intermediario or Pessoa()


#: (campo oficial da parte, atributo de `Pessoa`, normalização, parte do valor oficial)
_CAMPOS_DE_PESSOA: tuple[tuple[str, str, Callable[[str], Any], int | None], ...] = (
    ("CNPJCPFNIF", "documento", _digitos, None),
    ("InscricaoMunicipal", "inscricao_municipal", _texto, None),
    ("Telefone", "telefone", _digitos, None),
    ("Nome", "nome", _texto, None),
    ("MunicipioUF", "municipio", _texto, 0),
    ("MunicipioUF", "uf", _texto, 1),
    ("CodigoIBGECEP", "codigo_municipio", _digitos, 0),
    ("CodigoIBGECEP", "cep", _digitos, 1),
    ("Endereco", "endereco", _texto, None),
    ("Email", "email", _texto, None),
)


def _campos_de_pessoa(
    parte: str, extrair: Callable[[DanfseData], Pessoa], *, so: frozenset[str] | None = None
) -> tuple[Campo, ...]:
    return tuple(
        Campo(
            f"Partes.{parte}.{campo}",
            lambda d, atributo=atributo: str(getattr(extrair(d), atributo)),
            normalizar,
            indice,
        )
        for campo, atributo, normalizar, indice in _CAMPOS_DE_PESSOA
        if so is None or campo in so
    )


CAMPOS: tuple[Campo, ...] = (
    Campo("Acesso.ChaveAcesso", lambda d: d.chave_acesso, _texto),
    Campo("Acesso.CodigoQR", lambda d: d.qr_code_url, _texto),
    Campo("Acesso.NumeroNFSe", lambda d: d.numero, _texto),
    Campo("Acesso.Competencia", lambda d: d.competencia, _data),
    Campo("Acesso.DataHoraEmissaoNFSe", lambda d: d.data_processamento, _data),
    Campo("Acesso.NumeroDPS", lambda d: d.numero_dps, _texto),
    Campo("Acesso.SerieDPS", lambda d: d.serie_dps, _texto),
    Campo("Acesso.DataHoraEmissaoDPS", lambda d: d.data_emissao_dps, _data),
    Campo("Cabecalho.Municipio", lambda d: d.local_emissao, _texto),
    Campo("Cabecalho.UF", lambda d: d.prestador.uf, _texto),
    *_campos_de_pessoa("Emitente", lambda d: d.prestador),
    *_campos_de_pessoa("Tomador", _tomador),
    *_campos_de_pessoa("Intermediario", _intermediario),
    # O destinatário não tem inscrição municipal no leiaute: os dois lados ficam vazios.
    *_campos_de_pessoa("Destinatario", _destinatario, so=frozenset({"InscricaoMunicipal"})),
    Campo("Servico.CodigoTribNacMun", lambda d: d.codigo_tributacao, _digitos, parte=0),
    Campo("Servico.CodigoTribNacMun", lambda d: d.codigo_tributacao_municipal, _digitos, parte=1),
    Campo("Servico.CodigoNBS", lambda d: d.codigo_nbs, _digitos),
    Campo("Servico.LocalPrestacaoUF", lambda d: d.local_prestacao_nome, _texto, parte=0),
    Campo("Servico.LocalPrestacaoUF", lambda d: d.local_prestacao_uf, _texto, parte=1),
    Campo("Servico.LocalPrestacaoUF", lambda d: d.local_prestacao_pais, _texto, parte=2),
    Campo("Servico.XTribNac", lambda d: d.descricao_tributacao, _texto),
    Campo("Servico.DescServ", lambda d: d.descricao_servico, _texto),
    Campo(
        "Tributacoes.Municipal.MunicipioUFPAISIncid",
        lambda d: d.issqn.municipio_incidencia,
        _texto,
        parte=0,
    ),
    Campo("Tributacoes.Municipal.MunicipioUFPAISIncid", lambda d: d.issqn.uf_incidencia, _texto, 1),
    Campo(
        "Tributacoes.Municipal.MunicipioUFPAISIncid", lambda d: d.issqn.pais_incidencia, _texto, 2
    ),
    Campo("Tributacoes.Municipal.NProcessoSusp", lambda d: d.issqn.processo_suspensao, _texto),
    Campo("Tributacoes.Municipal.CalculoBM", lambda d: d.issqn.calculo_bm, _numero),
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
    Campo("Tributacoes.Federal.ContribSocRet", lambda d: d.federal.contribuicoes_retidas, _numero),
    Campo("Tributacoes.Federal.PISDebito", lambda d: d.federal.pis_debito, _numero),
    Campo("Tributacoes.Federal.COFINSDebito", lambda d: d.federal.cofins_debito, _numero),
    Campo(
        "Tributacoes.IBSCBS.IndOpCodIBGELocalidadeUF",
        lambda d: d.ibscbs.indicador_operacao,
        _texto,
        parte=0,
    ),
    Campo(
        "Tributacoes.IBSCBS.IndOpCodIBGELocalidadeUF",
        lambda d: d.ibscbs.codigo_localidade_incidencia,
        _digitos,
        parte=1,
    ),
    Campo(
        "Tributacoes.IBSCBS.IndOpCodIBGELocalidadeUF",
        lambda d: d.ibscbs.nome_localidade_incidencia,
        _texto,
        parte=2,
    ),
    Campo(
        "Tributacoes.IBSCBS.IndOpCodIBGELocalidadeUF",
        lambda d: d.ibscbs.uf_localidade_incidencia,
        _texto,
        parte=3,
    ),
    Campo("Tributacoes.IBSCBS.BCPosExclusoes", lambda d: d.ibscbs.base_calculo, _numero),
    Campo(
        "Tributacoes.IBSCBS.RedAliqIBSRedAliqCBS",
        lambda d: d.ibscbs.reducao_aliquota_uf,
        _numero,
        0,
    ),
    Campo(
        "Tributacoes.IBSCBS.RedAliqIBSRedAliqCBS",
        lambda d: d.ibscbs.reducao_aliquota_mun,
        _numero,
        parte=1,
    ),
    Campo(
        "Tributacoes.IBSCBS.RedAliqIBSRedAliqCBS",
        lambda d: d.ibscbs.reducao_aliquota_cbs,
        _numero,
        parte=2,
    ),
    Campo(
        "Tributacoes.IBSCBS.AliqIBSUFIBSMun", lambda d: d.ibscbs.aliquota_ibs_uf, _numero, parte=0
    ),
    Campo(
        "Tributacoes.IBSCBS.AliqIBSUFIBSMun", lambda d: d.ibscbs.aliquota_ibs_mun, _numero, parte=1
    ),
    Campo("Tributacoes.IBSCBS.AliqEfetEstIBS", lambda d: d.ibscbs.aliquota_efetiva_uf, _numero),
    Campo("Tributacoes.IBSCBS.AliqEfetMunIBS", lambda d: d.ibscbs.aliquota_efetiva_mun, _numero),
    Campo("Tributacoes.IBSCBS.ValorEstIBS", lambda d: d.ibscbs.valor_ibs_uf, _numero),
    Campo("Tributacoes.IBSCBS.ValorMunIBS", lambda d: d.ibscbs.valor_ibs_mun, _numero),
    Campo("Tributacoes.IBSCBS.ValorTotalIBS", lambda d: d.ibscbs.total_ibs, _numero),
    Campo("Tributacoes.IBSCBS.AliqCBS", lambda d: d.ibscbs.aliquota_cbs, _numero),
    Campo("Tributacoes.IBSCBS.AliqEfetCBS", lambda d: d.ibscbs.aliquota_efetiva_cbs, _numero),
    Campo("Tributacoes.IBSCBS.ValorTotalCBS", lambda d: d.ibscbs.valor_cbs, _numero),
    Campo("Totais.ValorOperacaoServico", lambda d: d.totais.valor_servico, _numero),
    Campo("Totais.DescontoIncond", lambda d: d.totais.desconto_incondicionado, _numero),
    Campo("Totais.DescontoCond", lambda d: d.totais.desconto_condicionado, _numero),
    Campo("Totais.TotalRetencoes", lambda d: d.totais.total_retencoes, _numero),
    Campo("Totais.ValorLiquido", lambda d: d.totais.valor_liquido, _numero),
    Campo("Totais.ValorLiquidoIBSCBS", lambda d: d.totais.valor_liquido_mais_ibs_cbs, _numero),
)

#: Campo oficial -> (código no nosso modelo, tabela da NT 008 com as descrições que as fixtures usam).
#: `""` -> `"-"`: campo ausente no XML, que o oficial preenche com traço (NT 008 v1.03.01, nota 14).
CODIGOS: dict[str, tuple[Callable[[DanfseData], str], dict[str, str]]] = {
    "Acesso.Situacao": (lambda d: d.situacao, {"100": "NFS-e Regular"}),
    "Acesso.TipoEmitente": (lambda d: d.emitente, {"1": "Prestador"}),
    "Cabecalho.AmbienteGerador": (lambda d: d.ambiente, {"2": "Ambiente de Homologação"}),
    "Cabecalho.TipoAmbiente": (lambda d: d.tipo_ambiente, {"2": "Homologação"}),
    "Partes.Emitente.SimplesNacional": (
        lambda d: d.prestador.opcao_simples,
        {"1": "1 - Não Optante", "3": "3 - Optante - ME/EPP"},
    ),
    "Partes.Emitente.RegimeApuracaoSN": (
        lambda d: d.prestador.regime_simples,
        {
            "": "-",
            "2": "2 - Regime de apuração dos tributos federais pelo SN e ISSQN por fora do SN",
        },
    ),
    "Tributacoes.Municipal.TribISSQN": (
        lambda d: d.issqn.trib_issqn,
        {"1": "Operação Tributável", "2": "Imunidade"},
    ),
    "Tributacoes.Municipal.RegEspTrib": (lambda d: d.issqn.regime_especial, {"0": "Nenhum"}),
    "Tributacoes.Municipal.TpImunidade": (
        lambda d: d.issqn.tipo_imunidade,
        {
            "": "-",
            "3": (
                "Patrimônio, renda ou serviços dos partidos políticos, inclusive suas fundações, das "
                "entidades sindicais dos trabalhadores, das instituições de educação e de assistência "
                "social, sem fins lucrativos, atendidos os requisitos da lei (CF88, Art 150, VI, c)"
            ),
        },
    ),
    "Tributacoes.Municipal.SuspensaoExig": (
        lambda d: d.issqn.tipo_suspensao,
        {"": "-", "2": "Exigibilidade Suspensa por Processo Administrativo"},
    ),
    # A descrição do oficial traz o marcador `'vInfoBM'` sem interpolar (é assim no commit fixado).
    "Tributacoes.Municipal.BeneficioMunicipal": (
        lambda d: d.issqn.beneficio_municipal,
        {"": "-", "3": "Redução da BC em R$ 'vInfoBM'"},
    ),
    "Tributacoes.Municipal.RetISSQN": (lambda d: d.issqn.retencao, {"1": "Não Retido"}),
    "Tributacoes.Federal.DescContribRet": (
        lambda d: d.federal.ret_pis_cofins,
        {"": "-", "2": "PIS/COFINS Não Retidos"},
    ),
}

#: O gerador oficial lê estes campos só nos caminhos anteriores à NT 009. Num XML da NT 009 (XSD em
#: `src/notasbr/schemas/nfse-1.01`) ele imprime vazio ou "-"; no leiaute anterior, o valor é
#: comparado. Campo -> motivo.
LIMITACOES_DO_OFICIAL: dict[str, str] = {
    "Acesso.Finalidade": "finNFSe da NT 009 fica em `infDPS`; o oficial procura em `IBSCBS`",
    "Tributacoes.IBSCBS.CSTcClassTrib": "CST da NT 009 fica em `trib`; o oficial procura em `trib/gIBSCBS`",
    "Tributacoes.Municipal.TotalDeducoes": (
        "a NT 009 troca `vDedRed/vDR` por `vAjusteBC/vAjusteBCISSQN`; o oficial só lê `vDedRed`"
    ),
    **{
        f"Partes.Destinatario.{campo}": (
            "o destinatário da NT 009 fica em `infDPS/dest`; o oficial procura em `infDPS/IBSCBS/dest`"
        )
        for campo in (
            "CNPJCPFNIF",
            "Telefone",
            "Nome",
            "MunicipioUF",
            "CodigoIBGECEP",
            "Endereco",
            "Email",
        )
    },
}
FINALIDADE = {"0": "NFS-e regular"}
#: CST / cClassTrib que cada fixture traz (o oficial só lê o da fixture anterior à NT 009).
CST_POR_LEIAUTE = {"nt009": "000 / 000001", "pre_nt009": "200 / 200028"}

#: Comparação genérica das limitações acima (as duas primeiras têm teste próprio, mais abaixo).
CAMPOS_SO_NO_LEIAUTE_ANTERIOR: tuple[Campo, ...] = (
    Campo("Tributacoes.Municipal.TotalDeducoes", lambda d: d.issqn.total_deducoes, _numero),
    *(
        campo
        for campo in _campos_de_pessoa("Destinatario", _destinatario)
        if campo.oficial != "Partes.Destinatario.InscricaoMunicipal"
    ),
)

#: O oficial calcula; o nosso não recalcula nada (o XML prevalece). As parcelas são comparadas.
ESCOLHAS_NOSSAS: dict[str, str] = {
    "Totais.TotalIBSCBS": "soma vIBSTot + vCBS; o nosso imprime as duas parcelas",
    "Tributacoes.IBSCBS.ExclusoesReducoesBC": "soma descontos, ISSQN, deduções e PIS/COFINS",
}

#: Campo composto com teste próprio (`test_informacoes_complementares_*`).
COMPARADOS_A_PARTE: dict[str, str] = {
    "InformacoesComplementares.Conteudo": (
        "itens rotulados da NT 008 unidos por ` | ` mais a linha da Lei 12.741; comparado item a item"
    ),
}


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
        set(COMPARADOS_A_PARTE),
    )
    for i, lista in enumerate(listas):
        for outra in listas[i + 1 :]:
            assert not lista & outra, lista & outra
    folhas = _folhas(execucao.oficial)
    classificados = set().union(*listas)
    assert classificados <= folhas, classificados - folhas
    sobra = {f for f in folhas - classificados if not _estrutura(f)}
    assert sobra == set(), f"campos do DANFSe oficial sem classificação: {sorted(sobra)}"


def test_toda_limitacao_do_oficial_tem_comparacao() -> None:
    """Limitação sem comparação no leiaute anterior seria exclusão silenciosa."""
    genericas = {campo.oficial for campo in CAMPOS_SO_NO_LEIAUTE_ANTERIOR}
    especificas = {"Acesso.Finalidade", "Tributacoes.IBSCBS.CSTcClassTrib"}
    assert genericas | especificas == set(LIMITACOES_DO_OFICIAL)


@pytest.mark.parametrize("campo", CAMPOS, ids=lambda c: f"{c.oficial}[{c.parte}]")
def test_campo_igual_ao_oficial(execucao: Execucao, campo: Campo) -> None:
    oficial = campo.valor_oficial(execucao.oficial)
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
    assert nosso.ibscbs.cst_class == CST_POR_LEIAUTE[execucao.leiaute]
    assert nosso.finalidade == "0"
    if execucao.leiaute == "nt009":
        assert (finalidade, cst) == ("-", "-"), "o oficial passou a ler a NT 009: comparar direto"
    else:
        assert finalidade == FINALIDADE[nosso.finalidade]
        assert cst == nosso.ibscbs.cst_class


@pytest.mark.parametrize(
    "campo", CAMPOS_SO_NO_LEIAUTE_ANTERIOR, ids=lambda c: f"{c.oficial}[{c.parte}]"
)
def test_campo_que_o_oficial_le_so_no_leiaute_anterior(execucao: Execucao, campo: Campo) -> None:
    oficial = campo.valor_oficial(execucao.oficial)
    nosso = campo.nosso(execucao.nosso)
    if execucao.leiaute == "nt009":
        assert _texto(oficial) == "", (campo.oficial, "o oficial passou a ler a NT 009: comparar")
        assert nosso, (campo.oficial, "a fixture da NT 009 traz o dado: o nosso tem de ler")
    else:
        assert campo.normalizar(nosso) == campo.normalizar(oficial), (campo.oficial, nosso, oficial)


def test_todo_valor_comparado_sai_no_nosso_pdf(execucao: Execucao) -> None:
    """Não basta o parser ler: o que o oficial imprime tem de estar no nosso DANFSe, escrito igual."""
    texto = execucao.texto_nosso_pdf
    valores = []
    for campo in (*CAMPOS, *CAMPOS_SO_NO_LEIAUTE_ANTERIOR):
        nosso = campo.nosso(execucao.nosso)
        oficial = _texto(campo.valor_oficial(execucao.oficial)).removeprefix("R$").strip()
        # Sem o valor do oficial (limitação dele na NT 009), exige-se o nosso, já comparado no outro leiaute.
        # O endereço do QR code só vai dentro dele (NT 008, Anexo I): conferido em `tests/test_danfse_modelo.py`.
        if nosso and campo.oficial != "Acesso.CodigoQR":
            valores.append((campo.oficial, oficial or _formatado(campo, nosso)))
    assert len(valores) > 60
    faltando = [(caminho, v) for caminho, v in valores if " ".join(v.split()) not in texto]
    assert faltando == []


def _formatado(campo: Campo, valor: str) -> str:
    folha = campo.oficial.rsplit(".", 1)[-1]
    if folha == "CNPJCPFNIF":
        return nt.documento(valor)
    if folha == "Telefone":
        return nt.telefone(valor)
    if folha.startswith("Aliq"):
        return nt.percentual(valor)
    return nt.cep(valor) if folha == "CodigoIBGECEP" and campo.parte == 1 else valor


#: Campo oficial -> tabela do Anexo I v1.02 que o nosso PDF usa.
TABELAS: dict[str, dict[str, str]] = {
    "Acesso.Situacao": nt.SITUACAO,
    "Acesso.TipoEmitente": nt.EMITENTE,
    "Cabecalho.AmbienteGerador": nt.AMBIENTE_GERADOR,
    "Cabecalho.TipoAmbiente": nt.TIPO_AMBIENTE,
    "Partes.Emitente.SimplesNacional": nt.SIMPLES_NACIONAL,
    "Partes.Emitente.RegimeApuracaoSN": nt.REGIME_DO_SIMPLES,
    "Tributacoes.Municipal.TribISSQN": nt.TRIBUTACAO_ISSQN,
    "Tributacoes.Municipal.RegEspTrib": nt.REGIME_ESPECIAL,
    "Tributacoes.Municipal.TpImunidade": nt.IMUNIDADE,
    "Tributacoes.Municipal.SuspensaoExig": nt.SUSPENSAO,
    "Tributacoes.Municipal.BeneficioMunicipal": nt.BENEFICIO_MUNICIPAL,
    "Tributacoes.Municipal.RetISSQN": nt.RETENCAO_ISSQN,
    "Tributacoes.Federal.DescContribRet": nt.RETENCAO_PIS_COFINS,
}

#: Onde a descrição do gerador oficial não é a do Anexo I v1.02, que é a que a NT 008 (2.4.5) manda usar.
REDACAO_DIFERENTE = {
    ("Acesso.Situacao", "100"),
    ("Cabecalho.AmbienteGerador", "2"),
    ("Partes.Emitente.SimplesNacional", "1"),
    ("Partes.Emitente.SimplesNacional", "3"),
    ("Partes.Emitente.RegimeApuracaoSN", "2"),
    ("Tributacoes.Municipal.TribISSQN", "1"),
    ("Tributacoes.Municipal.BeneficioMunicipal", "3"),
    ("Tributacoes.Federal.DescContribRet", "2"),
}


def test_todo_codigo_sai_com_a_descricao(execucao: Execucao) -> None:
    assert set(TABELAS) == set(CODIGOS)
    for caminho, (extrair, _) in CODIGOS.items():
        codigo = extrair(execucao.nosso)
        if codigo:
            assert descricao_impressa(execucao.texto_nosso_pdf, TABELAS[caminho][codigo]), caminho


def test_descricao_so_difere_do_oficial_onde_o_anexo_i_difere() -> None:
    diferentes = {
        (caminho, codigo)
        for caminho, (_, tabela) in CODIGOS.items()
        for codigo, descricao in tabela.items()
        if codigo and TABELAS[caminho][codigo] != descricao
    }
    assert diferentes == REDACAO_DIFERENTE


# --------------------------------------------------------------------------- informações complementares

_ROTULO_ITEM_PEDIDO = "Item Ped.:"
_ROTULO_ADM_TRIBUTARIA = "Inf. A. T. Mun.:"
_ROTULO_OBRA = "Inf. Obra - Cód. Obra:"
_ROTULO_OBRA_DO_OFICIAL = "Cod. Obra:"


def _linha_tributos(texto: str) -> tuple[Decimal, Decimal, Decimal]:
    achado = re.search(r"Federais: ([^;]+); Estaduais: ([^;]+); Municipais: ([^;]+);", texto)
    assert achado, texto
    federal, estadual, municipal = (_numero(valor) for valor in achado.groups())
    return federal, estadual, municipal


def _tributos_nossos(dados: DanfseData) -> tuple[Decimal, Decimal, Decimal]:
    aproximados = dados.tributos_aproximados
    return (
        _numero(aproximados.federal),
        _numero(aproximados.estadual),
        _numero(aproximados.municipal),
    )


def test_informacoes_complementares_item_a_item(execucao: Execucao) -> None:
    """Mesmos rótulos e mesma ordem da NT 008, com três limitações do oficial explícitas.

    - `xOutInf`: o XSD põe em `infNFSe/xOutInf`; o oficial procura em `serv/infoCompl` e nunca mostra.
    - `gItemPed/xItemPed` repete até 99 vezes; o oficial lê o grupo como lista de um item e fica com o
      último. O nosso imprime todos, separados por vírgula.
    - Obra: a NT 008 v1.03.01 (página 23, nota 9) trocou o rótulo "Cod. Obra:" por "Inf. Obra - Cód. Obra:"; o oficial
      fixado ainda usa o anterior. O valor tem de ser o mesmo.
    """
    oficial = _valor(execucao.oficial, "InformacoesComplementares.Conteudo").split(" | ")
    *itens_oficiais, linha_oficial = oficial
    nossos = execucao.nosso.informacoes_complementares

    esperados: list[str] = []
    for item in nossos:
        if item.startswith(_ROTULO_ADM_TRIBUTARIA):
            continue
        if item.startswith(_ROTULO_ITEM_PEDIDO):
            ultimo = item.removeprefix(_ROTULO_ITEM_PEDIDO).split(",")[-1].strip()
            esperados.append(f"{_ROTULO_ITEM_PEDIDO} {ultimo}")
            continue
        if item.startswith(_ROTULO_OBRA):
            esperados.append(f"{_ROTULO_OBRA_DO_OFICIAL}{item.removeprefix(_ROTULO_OBRA)}")
            continue
        esperados.append(item)
    assert itens_oficiais == esperados
    assert _linha_tributos(linha_oficial) == _tributos_nossos(execucao.nosso)
    for item in nossos:
        assert " ".join(item.split()) in execucao.texto_nosso_pdf, item

    if execucao.leiaute == "nt009":
        assert (
            f"{_ROTULO_ADM_TRIBUTARIA} Mensagem fictícia da administração tributária municipal."
            in (nossos)
        )
        assert f"{_ROTULO_ITEM_PEDIDO} 1, 2" in nossos


# --------------------------------------------------------------------------- variantes

FIXTURE_NT009 = LEIAUTES["nt009"].read_text(encoding="utf-8")
FIXTURE_PRE = LEIAUTES["pre_nt009"].read_text(encoding="utf-8")


def _variante(tmp_path: Path, nome: str, xml: str) -> tuple[dict[str, Any], DanfseData, str]:
    arquivo = tmp_path / f"{nome}.xml"
    arquivo.write_text(xml, encoding="utf-8")
    nosso = parse_danfse(xml)
    return _rodar_oficial(arquivo), nosso, _texto_pdf(gerar_danfse(nosso))


def test_pis_cofins_retidos_somam_nas_contribuicoes_como_no_oficial(tmp_path: Path) -> None:
    """NT 008 v1.03.01 (2.4.5, página 20), `tpRetPisCofins = 1`: CSLL + PIS + COFINS num campo só, e débito próprio zero."""
    xml = FIXTURE_PRE.replace(
        "<tpRetPisCofins>2</tpRetPisCofins>", "<tpRetPisCofins>1</tpRetPisCofins>"
    )
    assert xml != FIXTURE_PRE
    oficial, nosso, texto = _variante(tmp_path, "retidos", xml)
    federal = nosso.federal
    assert federal.contribuicoes_retidas == "8,84"  # 1,90 + 1,24 + 5,70
    assert federal.pis_debito == federal.cofins_debito == "0,00"
    for campo, valor in (
        ("ContribSocRet", federal.contribuicoes_retidas),
        ("PISDebito", federal.pis_debito),
        ("COFINSDebito", federal.cofins_debito),
    ):
        assert _numero(_valor(oficial, f"Tributacoes.Federal.{campo}")) == _numero(valor)
    assert "Contribuições Sociais - Retidas R$ 8,84" in texto
    assert "PIS - Débito Apuração Própria R$ 0,00" in texto
    assert "COFINS - Débito Apuração Própria R$ 0,00" in texto


def test_sem_valor_de_tributos_o_oficial_imprime_zero_o_nosso_traco(tmp_path: Path) -> None:
    """`indTotTrib = 0` (não informar): o oficial imprime R$ 0,00; o nosso, traço (NT 008 v1.03.01, nota 14)."""
    xml = re.sub(
        r"<vTotTrib>.*?</vTotTrib>", "<indTotTrib>0</indTotTrib>", FIXTURE_NT009, flags=re.S
    )
    assert xml != FIXTURE_NT009
    oficial, nosso, texto = _variante(tmp_path, "sem-tributos", xml)
    assert _linha_tributos(_valor(oficial, "InformacoesComplementares.LinhaTributos")) == (
        Decimal(0),
        Decimal(0),
        Decimal(0),
    )
    aproximados = nosso.tributos_aproximados
    assert (aproximados.federal, aproximados.estadual, aproximados.municipal) == ("", "", "")
    assert "Federais: -; Estaduais: -; Municipais: -;" in texto


def test_destinatario_igual_ao_tomador_sai_so_a_mensagem(tmp_path: Path) -> None:
    """NT 008, nota 3: os dois imprimem só "O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE"."""
    tomador = (
        "<toma><CPF>33366699957</CPF><xNome>ALUNO EXEMPLO DE SOUZA</xNome></toma>\n        <interm>"
    )
    xml = FIXTURE_PRE.replace("<interm>", tomador, 1)
    assert xml != FIXTURE_PRE
    oficial, nosso, texto = _variante(tmp_path, "destinatario-tomador", xml)
    mensagem = "O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE DA OPERAÇÃO"
    assert _valor(oficial, "Partes.Destinatario.MensagemSupressao") == mensagem
    assert _valor(oficial, "Partes.Destinatario.Nome") == ""
    assert nosso.destinatario is None
    assert nosso.destinatario_e_tomador is True
    assert mensagem in texto


def test_pdf_oficial_gerado_com_os_mesmos_valores(execucao: Execucao) -> None:
    """O renderizador oficial também roda: o PDF dele tem o que o JSON do apresentador diz."""
    assert execucao.pdf_oficial.startswith(b"%PDF")
    texto = " ".join(
        pagina.extract_text() or "" for pagina in PdfReader(BytesIO(execucao.pdf_oficial)).pages
    )
    for caminho in ("Acesso.NumeroNFSe", "Partes.Emitente.Nome", "Totais.ValorLiquido"):
        assert _valor(execucao.oficial, caminho) in texto, caminho
