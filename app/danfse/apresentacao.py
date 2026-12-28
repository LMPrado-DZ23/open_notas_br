"""Como o DANFSe escreve o que está no XML: descrição no lugar do código e máscaras brasileiras (NT 008 v1.03.01, 2.4.5).

A NT manda "utilizar a descrição das opções previstas no leiaute". As descrições abaixo são as do Anexo I da NFS-e
nacional v1.02 (`sources/oficiais/nfse-nacional-v102-2026-12-14/`, aba "LEIAUTE DPS_NFS-e 1.02"). **Código que não está
na tabela sai como veio**: o impresso não inventa descrição. Valor fora do formato esperado também sai como veio.

As reticências depois de 37, 77 ou 167 caracteres são sugestão para o campo que "não suportar a totalidade" (NT 008,
item 2.1); aqui o texto quebra de linha dentro da célula e sai inteiro.
"""

from __future__ import annotations

import re

from app.danfe.comum import data_hora_completa
from app.danfe.formatos import como_veio, decimal_do_xml
from notasbr.cadastros import formatar_documento

SITUACAO = {
    "100": "NFS-e Gerada",
    "102": "NFS-e de Decisão Judicial ou Administrativa",
    "103": "NFS-e Avulsa",
    "107": "NFS-e MEI",
}
FINALIDADE = {"0": "NFS-e regular", "1": "NFS-e de crédito", "2": "NFS-e de débito"}
EMITENTE = {"1": "Prestador", "2": "Tomador", "3": "Intermediário"}
AMBIENTE_GERADOR = {"1": "Sistema Próprio do Município", "2": "Sefin Nacional NFS-e"}
TIPO_AMBIENTE = {"1": "Produção", "2": "Homologação"}
SIMPLES_NACIONAL = {
    "1": "Não Optante",
    "2": "Optante - Microempreendedor Individual (MEI)",
    "3": "Optante - Microempresa ou Empresa de Pequeno Porte (ME/EPP)",
}
REGIME_DO_SIMPLES = {
    "1": "Regime de apuração dos tributos federais e municipal pelo SN",
    "2": "Regime de apuração dos tributos federais pelo SN e o ISSQN pela NFS-e conforme respectiva legislação "
    "municipal do tributo",
    "3": "Regime de apuração dos tributos federais e municipal pela NFS-e conforme respectivas legislações federal e "
    "municipal de cada tributo",
}
TRIBUTACAO_ISSQN = {
    "1": "Operação tributável",
    "2": "Imunidade",
    "3": "Exportação de serviço",
    "4": "Não Incidência",
}
REGIME_ESPECIAL = {
    "0": "Nenhum",
    "1": "Ato Cooperado (Cooperativa)",
    "2": "Estimativa",
    "3": "Microempresa Municipal",
    "4": "Notário ou Registrador",
    "5": "Profissional Autônomo",
    "6": "Sociedade de Profissionais",
    "9": "Outros",
}
IMUNIDADE = {
    "0": "Imunidade (tipo não informado na nota de origem)",
    "1": "Patrimônio, renda ou serviços, uns dos outros (CF88, Art 150, VI, a)",
    "2": "Entidades religiosas e templos de qualquer culto, inclusive suas organizações assistenciais e beneficentes "
    "(CF88, Art 150, VI, b)",
    "3": "Patrimônio, renda ou serviços dos partidos políticos, inclusive suas fundações, das entidades sindicais dos "
    "trabalhadores, das instituições de educação e de assistência social, sem fins lucrativos, atendidos os "
    "requisitos da lei (CF88, Art 150, VI, c)",
    "4": "Livros, jornais, periódicos e o papel destinado a sua impressão (CF88, Art 150, VI, d)",
    "5": "Fonogramas e videofonogramas musicais produzidos no Brasil contendo obras musicais ou literomusicais de "
    "autores brasileiros e/ou obras em geral interpretadas por artistas brasileiros bem como os suportes materiais ou "
    "arquivos digitais que os contenham, salvo na etapa de replicação industrial de mídias ópticas de leitura a laser. "
    "(CF88, Art 150, VI, e)",
}
#: Texto da própria NT 008 v1.03.01 (2.4.5, página 19), que difere do Anexo I ("Exigibilidade do ISSQN Suspensa por...").
SUSPENSAO = {
    "1": "Exigibilidade Suspensa por Decisão Judicial",
    "2": "Exigibilidade Suspensa por Processo Administrativo",
}
#: O Anexo I põe na descrição marcadores de campos (`'ppBM'`, `'vInfoBM'`, `'aliqDifBM'`) que são parâmetros do
#: município e não estão no XML: a descrição sai sem eles, e o valor do benefício está na célula ao lado.
BENEFICIO_MUNICIPAL = {
    "1": "Isenção",
    "2": "Redução da BC em %",
    "3": "Redução da BC em R$",
    "4": "Alíquota Diferenciada",
}
RETENCAO_ISSQN = {
    "1": "Não Retido",
    "2": "Retido pelo tomador",
    "3": "Retido pelo Intermediário",
}
RETENCAO_PIS_COFINS = {
    "0": "PIS/COFINS/CSLL Não Retidos",
    "1": "PIS/COFINS Retido",
    "2": "PIS/COFINS Não Retido",
    "3": "PIS/COFINS/CSLL Retidos",
    "4": "PIS/COFINS Retidos, CSLL Não Retido",
    "5": "PIS Retido, COFINS/CSLL Não Retido",
    "6": "COFINS Retido, PIS/CSLL Não Retido",
    "7": "PIS Não Retido, COFINS/CSLL Retidos",
    "8": "PIS/COFINS Não Retidos, CSLL Retido",
    "9": "COFINS Não Retido, PIS/CSLL Retidos",
}

_DATA = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_CEP = re.compile(r"([0-9]{2})([0-9]{3})([0-9]{3})")
_TRIBUTACAO_NACIONAL = re.compile(r"([0-9]{2})([0-9]{2})([0-9]{2})")
_NBS = re.compile(r"([0-9])([0-9]{4})([0-9]{2})([0-9]{2})")
_TELEFONE = re.compile(r"([0-9]{2})([0-9]{4,5})([0-9]{4})")


def descrever(tabela: dict[str, str], codigo: str) -> str:
    return tabela.get(codigo, codigo)


def data(valor: str) -> str:
    """`dCompet`: DD/MM/AAAA."""
    return _DATA.sub(r"\3/\2/\1", valor) if _DATA.fullmatch(valor) else valor


def data_hora(valor: str) -> str:
    """`dhProc` e `dhEmi`: DD/MM/AAAA hh:mm:ss, na hora local que o XML declara."""
    return data_hora_completa(valor)


def documento(valor: str) -> str:
    """CNPJ (inclusive alfanumérico) e CPF com máscara; NIF como está."""
    return formatar_documento(valor)


def cep(valor: str) -> str:
    return _mascarar(_CEP, r"\1.\2-\3", valor)


def tributacao_nacional(valor: str) -> str:
    return _mascarar(_TRIBUTACAO_NACIONAL, r"\1.\2.\3", valor)


def nbs(valor: str) -> str:
    return _mascarar(_NBS, r"\1.\2.\3.\4", valor)


def telefone(valor: str) -> str:
    """Com DDD, `(nn) nnnnn-nnnn`; a NT não fixa máscara, e esta é a do gerador oficial."""
    return _mascarar(_TELEFONE, r"(\1) \2-\3", valor)


def percentual(valor: str) -> str:
    """`5` e `0.05` viram `5,00%` e `0,05%`; casas além da segunda ficam."""
    numero = decimal_do_xml(valor)
    if numero is None:
        return como_veio(valor)
    casas = len(valor.partition(".")[2])
    return f"{numero:.{max(2, casas)}f}%".replace(".", ",")


def _mascarar(padrao: re.Pattern[str], mascara: str, valor: str) -> str:
    return padrao.sub(mascara, valor) if padrao.fullmatch(valor) else valor
