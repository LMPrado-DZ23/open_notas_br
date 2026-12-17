"""Validação de CNPJ e CPF pelo dígito verificador (módulo 11).

Suporta **CNPJ alfanumérico**, vigente para novas inscrições desde julho/2026:
12 posições alfanuméricas (0-9, A-Z) mais 2 dígitos verificadores numéricos.
A regra de valor do caractere é a oficial: ``valor = código ASCII - 48``, o que
mantém dígitos valendo o próprio algarismo e letras de A (17) a Z (42).
Referência: IN RFB nº 2.229/2024 e Nota Técnica Conjunta DF-e 2025.001 v1.00
(``sources/oficiais/insumos-2026-12-03/tabelas-e-informes/notas-tecnicas-conjuntas/
DFe-NTCJ-2025.001-CNPJ-Alfa-v1.00.pdf``), §2 (cálculo) e §4 (expressão ``[A-Z0-9]{12}[0-9]{2}``).

O CPF continua numérico.

Este módulo é o **único** lugar do projeto que interpreta CNPJ: normalizar, conferir a forma, conferir o DV,
comparar, tirar a raiz e decidir se um leiaute numérico aceita o valor. `tests/test_cnpj_alfa_inventario.py`
falha quando aparece expressão regular ou ``isdigit`` sobre CNPJ fora daqui e de `notasbr.chave`.

Só confere a **forma** (posições e DV). Não consulta a Receita Federal e não
prova que o documento existe, está ativo ou pertence a quem apresenta.
"""

from __future__ import annotations

import re
from datetime import date

#: Expressão do campo CNPJ nos XSD dos DF-e (NT 2025.001 §4; `TCnpj` do NF-e 4.00, CT-e 4.00, MDF-e 3.00):
#: 12 posições alfanuméricas maiúsculas e 2 dígitos verificadores.
PADRAO_CNPJ = "[0-9A-Z]{12}[0-9]{2}"
#: CPF: 11 dígitos, sem mudança.
PADRAO_CPF = "[0-9]{11}"
#: CNPJ (alfanumérico ou não) ou CPF, já na forma canônica.
PADRAO_CNPJ_OU_CPF = f"{PADRAO_CNPJ}|{PADRAO_CPF}"
#: CNPJ dos leiautes que ainda não aceitam letras (XSD com `[0-9]{14}`).
PADRAO_CNPJ_NUMERICO = "[0-9]{14}"

#: Implantação do CNPJ alfanumérico nos ambientes de autorização dos DF-e coordenados pelo ENCAT (NF-e, NFC-e,
#: CT-e, CT-e OS, MDF-e, ...): NT 2025.001, "Histórico de Alterações / Cronograma" (homologação 06/04/2026,
#: produção 06/07/2026). Antes dessa data a SEFAZ rejeita o CNPJ alfanumérico por falha no DV (Nota aos
#: Autorizadores do §4). Chave: `tpAmb` (1 produção, 2 homologação).
VIGENCIA_CNPJ_ALFA_DFE: dict[str, date] = {"1": date(2026, 7, 6), "2": date(2026, 4, 6)}

#: Mensagem única para CNPJ fora da forma.
MENSAGEM_CNPJ_INVALIDO = (
    "CNPJ deve ter 14 posições: 12 letras maiúsculas ou dígitos e 2 dígitos verificadores"
)

_NAO_ALNUM = re.compile(r"[^0-9A-Za-z]")
#: Só os dígitos ASCII: o `\d` do `re` casa qualquer dígito Unicode (U+FF13, U+0663), e `int()` lê todos eles, então
#: uma chave ou um CPF com dígitos de largura cheia passava como válido e chegava ao XML e ao banco assim.
_SO_DIGITOS = re.compile(r"[^0-9]")
_CNPJ_VALIDO = re.compile(PADRAO_CNPJ)
_CNPJ_NUMERICO = re.compile(PADRAO_CNPJ_NUMERICO)
_CNPJ_OU_CPF = re.compile(PADRAO_CNPJ_OU_CPF)
_CPF = re.compile(PADRAO_CPF)
#: Candidato a CNPJ dentro de um texto livre (CN do certificado, por exemplo), com ou sem máscara.
_CANDIDATO_CNPJ = re.compile(
    r"(?<![0-9A-Za-z])[0-9A-Za-z]{2}\.?[0-9A-Za-z]{3}\.?[0-9A-Za-z]{3}/?[0-9A-Za-z]{4}-?[0-9]{2}(?![0-9A-Za-z])"
)


class CnpjAlfanumericoNaoAceito(ValueError):
    """O leiaute vigente do documento ainda só aceita CNPJ (ou chave) numérico."""


_PESOS_CNPJ_1 = (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
_PESOS_CNPJ_2 = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
_PESOS_CPF_1 = (10, 9, 8, 7, 6, 5, 4, 3, 2)
_PESOS_CPF_2 = (11, 10, 9, 8, 7, 6, 5, 4, 3, 2)


def apenas_digitos(valor: str | None) -> str:
    """Remove tudo que não é dígito. `None` vira string vazia."""
    if not valor:
        return ""
    return _SO_DIGITOS.sub("", valor)


def normalizar_cnpj(valor: str | None) -> str:
    """Remove máscara e passa para maiúsculas (CNPJ alfanumérico é caixa alta)."""
    if not valor:
        return ""
    return _NAO_ALNUM.sub("", valor).upper()


def normalizar_cpf(valor: str | None) -> str:
    """Remove máscara do CPF."""
    return apenas_digitos(valor)


def _valor_caractere(caractere: str) -> int:
    """Valor numérico de uma posição do CNPJ.

    ``ord(c) - 48``: '0'..'9' → 0..9; 'A' → 17; 'Z' → 42.
    """
    return ord(caractere) - 48


def _digito_mod11(digitos: str, pesos: tuple[int, ...]) -> str:
    """Calcula um DV módulo 11 com os pesos informados.

    Regra usada por CNPJ e CPF: resto < 2 resulta em 0, senão ``11 - resto``.
    """
    soma = sum(_valor_caractere(d) * p for d, p in zip(digitos, pesos, strict=True))
    resto = soma % 11
    return "0" if resto < 2 else str(11 - resto)


def dv_cnpj(base: str) -> str:
    """Devolve os 2 dígitos verificadores para uma base de 12 posições.

    A base pode conter letras (CNPJ alfanumérico); o DV é sempre numérico.
    """
    base = normalizar_cnpj(base)
    if len(base) != 12:
        raise ValueError(f"base de CNPJ deve ter 12 posições, recebeu {len(base)}")
    # Inalcançável por construção: `normalizar_cnpj` só deixa passar [0-9A-Za-z], e todo caractere
    # desse conjunto passa em `isdigit() or isalpha()`. Verificado por varredura dos 0x110000 code
    # points (nenhum sobrevive ao regex e falha no teste). Fica como defesa para o dia em que a
    # normalização mudar; excluída da medição por ser ramo morto, não ramo não testado.
    if not all(c.isdigit() or c.isalpha() for c in base):  # pragma: no cover
        raise ValueError(f"base de CNPJ com caractere inválido: {base!r}")
    d1 = _digito_mod11(base, _PESOS_CNPJ_1)
    d2 = _digito_mod11(base + d1, _PESOS_CNPJ_2)
    return d1 + d2


def dv_cpf(base: str) -> str:
    """Devolve os 2 dígitos verificadores para uma base de 9 dígitos."""
    base = apenas_digitos(base)
    if len(base) != 9:
        raise ValueError(f"base de CPF deve ter 9 dígitos, recebeu {len(base)}")
    d1 = _digito_mod11(base, _PESOS_CPF_1)
    d2 = _digito_mod11(base + d1, _PESOS_CPF_2)
    return d1 + d2


def cnpj_valido(valor: str | None) -> bool:
    """True se tem 14 posições válidas, não é repetição e o DV confere.

    Aceita o formato numérico tradicional e o alfanumérico.
    """
    num = normalizar_cnpj(valor)
    if not _CNPJ_VALIDO.fullmatch(num):
        return False
    if len(set(num)) == 1:  # 00000000000000 e afins passam no cálculo, mas não existem
        return False
    return num[12:] == dv_cnpj(num[:12])


def cpf_valido(valor: str | None) -> bool:
    """True se `valor` tem 11 dígitos, não é repetição e o DV confere."""
    num = apenas_digitos(valor)
    if len(num) != 11:
        return False
    if len(set(num)) == 1:
        return False
    return num[9:] == dv_cpf(num[:9])


def cnpj_alfanumerico(valor: str | None) -> bool:
    """True se o CNPJ usa ao menos uma letra (formato novo)."""
    num = normalizar_cnpj(valor)
    return len(num) == 14 and not _CNPJ_NUMERICO.fullmatch(num)


def forma_cnpj(valor: str | None) -> bool:
    """True se `valor` já está na forma canônica de CNPJ (`[0-9A-Z]{12}[0-9]{2}`), sem conferir o DV.

    É a mesma regra do `TCnpj` dos XSD. Não normaliza: quem recebe entrada do cliente normaliza antes com
    :func:`normalizar_cnpj`; aqui se confere o que vai para o XML.
    """
    return bool(valor) and _CNPJ_VALIDO.fullmatch(valor or "") is not None


def forma_cnpj_ou_cpf(valor: str | None) -> bool:
    """True se `valor` é CNPJ (alfanumérico ou não) ou CPF na forma canônica, sem conferir o DV."""
    return bool(valor) and _CNPJ_OU_CPF.fullmatch(valor or "") is not None


def normalizar_documento(valor: str | None) -> str:
    """Forma canônica de CNPJ ou CPF: sem máscara e em maiúsculas. CPF continua só com dígitos."""
    return normalizar_cnpj(valor)


def mesmo_cnpj(a: str | None, b: str | None) -> bool:
    """True se os dois valores são o mesmo CNPJ (ou CPF), ignorando máscara e caixa. Vazio nunca é igual."""
    na, nb = normalizar_cnpj(a), normalizar_cnpj(b)
    return bool(na) and na == nb


def raiz_cnpj(valor: str | None) -> str:
    """Raiz (base) do CNPJ: as 8 primeiras posições da forma canônica, que podem ter letras."""
    return normalizar_cnpj(valor)[:8]


def mesma_raiz(a: str | None, b: str | None) -> bool:
    """True se os dois CNPJ têm a mesma raiz (mesma empresa, estabelecimentos diferentes)."""
    ra, rb = raiz_cnpj(a), raiz_cnpj(b)
    return len(ra) == 8 and ra == rb


def cnpj_alfa_vigente(valor: str | None, *, ambiente: str, quando: date) -> bool:
    """False só para CNPJ alfanumérico usado antes da implantação no ambiente (NT 2025.001, cronograma).

    CNPJ numérico (e CPF) é sempre aceito. Ambiente desconhecido usa a data de produção, a mais tardia.
    """
    if not cnpj_alfanumerico(valor):
        return True
    inicio = VIGENCIA_CNPJ_ALFA_DFE.get(ambiente, VIGENCIA_CNPJ_ALFA_DFE["1"])
    return quando >= inicio


def exigir_cnpj_alfa_vigente(
    valor: str | None, *, ambiente: str, quando: date, documento: str
) -> None:
    """Levanta :class:`CnpjAlfanumericoNaoAceito` para CNPJ alfanumérico antes da implantação no ambiente."""
    if cnpj_alfa_vigente(valor, ambiente=ambiente, quando=quando):
        return
    inicio = VIGENCIA_CNPJ_ALFA_DFE.get(ambiente, VIGENCIA_CNPJ_ALFA_DFE["1"])
    raise CnpjAlfanumericoNaoAceito(
        f"CNPJ alfanumérico {normalizar_cnpj(valor)} só é aceito em {documento} emitido a partir de "
        f"{inicio:%d/%m/%Y} neste ambiente (NT Conjunta 2025.001, cronograma); emissão em {quando:%d/%m/%Y}"
    )


def exigir_cnpj_numerico(valor: str | None, *, leiaute: str) -> str:
    """Devolve o CNPJ canônico quando o leiaute só aceita dígitos; levanta :class:`CnpjAlfanumericoNaoAceito`.

    Para os leiautes cujo XSD vigente ainda tem `[0-9]{14}` no CNPJ (distribuição DF-e do CT-e e do MDF-e,
    EPEC e manifestação do destinatário da NF-e). A mensagem diz o leiaute, para o cliente saber que a recusa
    é do leiaute oficial e não do CNPJ.
    """
    num = normalizar_cnpj(valor)
    if cnpj_alfanumerico(num):
        raise CnpjAlfanumericoNaoAceito(
            f"o leiaute {leiaute} ainda não aceita CNPJ alfanumérico (XSD vigente: {PADRAO_CNPJ_NUMERICO}); "
            f"CNPJ recebido: {num}"
        )
    return num


def buscar_cnpj(texto: str | None) -> str | None:
    """Primeiro CNPJ de um texto livre (CN ou O do certificado, por exemplo), na forma canônica.

    O numérico vale pela forma, como sempre valeu; o alfanumérico só vale com DV correto, para uma palavra de
    14 letras e dígitos qualquer não virar CNPJ.
    """
    for achado in _CANDIDATO_CNPJ.finditer(texto or ""):
        num = normalizar_cnpj(achado.group(0))
        if _CNPJ_NUMERICO.fullmatch(num) or cnpj_valido(num):
            return num
    return None


def documento_valido(valor: str | None) -> bool:
    """True se o valor é um CNPJ (14) ou CPF (11) com DV válido."""
    if not valor:
        return False
    cnpj = normalizar_cnpj(valor)
    if len(cnpj) == 14:
        return cnpj_valido(cnpj)
    cpf = apenas_digitos(valor)
    if len(cpf) == 11:
        return cpf_valido(cpf)
    return False


def formatar_cnpj(valor: str | None) -> str:
    """Formata 14 posições como ``00.000.000/0000-00``. Devolve o bruto se não couber."""
    num = normalizar_cnpj(valor)
    if len(num) != 14:
        return num
    return f"{num[:2]}.{num[2:5]}.{num[5:8]}/{num[8:12]}-{num[12:]}"


def formatar_cpf(valor: str | None) -> str:
    """Formata 11 dígitos como ``000.000.000-00``. Devolve o bruto se não couber."""
    num = apenas_digitos(valor)
    if len(num) != 11:
        return num
    return f"{num[:3]}.{num[3:6]}.{num[6:9]}-{num[9:]}"


def formatar_documento(valor: str | None) -> str:
    """Formata CNPJ (alfanumérico ou não) ou CPF para impressão; o que não for nenhum dos dois volta como veio."""
    num = normalizar_cnpj(valor)
    if _CNPJ_VALIDO.fullmatch(num):
        return formatar_cnpj(num)
    if _CPF.fullmatch(num):
        return formatar_cpf(num)
    return valor or ""


def mascarar(valor: str | None) -> str:
    """Mascara um documento para log/relatório, mantendo os 2 últimos caracteres."""
    num = normalizar_cnpj(valor) or apenas_digitos(valor)
    if len(num) < 4:
        return "*" * len(num)
    return "*" * (len(num) - 2) + num[-2:]
