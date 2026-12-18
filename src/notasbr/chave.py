"""Chave de acesso de 44 posições (NF-e, NFC-e, CT-e, MDF-e, CT-e OS).

Layout fixo, da esquerda para a direita::

    cUF(2) AAMM(4) CNPJ(14) mod(2) serie(3) nNF(9) tpEmis(1) cNF(8) DV(1)

Com o CNPJ alfanumérico, as 12 primeiras posições do CNPJ podem ter letras maiúsculas: a expressão do XSD passa a
``[0-9]{6}[A-Z0-9]{12}[0-9]{26}`` (Nota Técnica Conjunta DF-e 2025.001 v1.00, §5).

O DV é módulo 11 com pesos 2..9 aplicados da direita para a esquerda sobre as 43
primeiras posições, cada uma valendo ``código ASCII - 48`` (dígito vale ele mesmo, ``A`` vale 17, ``Z`` 42:
NT 2025.001 §5, "Cálculo do DV da Chave de Acesso", e Anexo II). Resto < 2 resulta em 0; caso contrário o DV é
``11 - resto``. Para chave só com dígitos o resultado é o de sempre.

Este módulo é o único lugar do projeto que interpreta a chave de acesso (`tests/test_cnpj_alfa_inventario.py`).
Não inventa: se um documento usar outro layout (a NFS-e, por exemplo, não usa esta chave), ele não é aceito aqui.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .cadastros import (
    CnpjAlfanumericoNaoAceito,
    apenas_digitos,
    normalizar_cnpj,
)
from .erros import ChaveInvalida

TAMANHO_CHAVE = 44

#: Expressão da chave de acesso nos XSD vigentes (`TChNFe`, `TChDFe`, ...; NT 2025.001 §5).
PADRAO_CHAVE = "[0-9]{6}[0-9A-Z]{12}[0-9]{26}"
#: Chave dos leiautes que ainda não aceitam letras (XSD com `[0-9]{44}`).
PADRAO_CHAVE_NUMERICA = "[0-9]{44}"

#: Mensagem única para chave fora da forma, usada por rotas, schemas e geradores.
MENSAGEM_CHAVE_INVALIDA = "chave de acesso deve ter 44 dígitos, com letras só nas 12 primeiras posições do CNPJ (CNPJ alfanumérico)"

_CHAVE = re.compile(PADRAO_CHAVE)
_CHAVE_NUMERICA = re.compile(PADRAO_CHAVE_NUMERICA)
_BASE_43 = re.compile("[0-9]{6}[0-9A-Z]{12}[0-9]{25}")
_ALFANUMERICO = re.compile("[0-9A-Z]+")

#: Códigos IBGE de UF usados na posição `cUF` da chave.
UFS: dict[str, str] = {
    "11": "RO",
    "12": "AC",
    "13": "AM",
    "14": "RR",
    "15": "PA",
    "16": "AP",
    "17": "TO",
    "21": "MA",
    "22": "PI",
    "23": "CE",
    "24": "RN",
    "25": "PB",
    "26": "PE",
    "27": "AL",
    "28": "SE",
    "29": "BA",
    "31": "MG",
    "32": "ES",
    "33": "RJ",
    "35": "SP",
    "41": "PR",
    "42": "SC",
    "43": "RS",
    "50": "MS",
    "51": "MT",
    "52": "GO",
    "53": "DF",
}


def codigo_uf(sigla: str) -> str:
    """Retorna o cUF IBGE de uma UF para composição da chave de acesso."""
    normalizada = sigla.strip().upper()
    for codigo, nome in UFS.items():
        if nome == normalizada:
            return codigo
    raise ValueError(f"UF sem código IBGE para chave de acesso: {sigla!r}")


#: Modelos de documento fiscal que usam a chave de 44 dígitos.
MODELOS: dict[str, str] = {
    "55": "NF-e",
    "65": "NFC-e",
    "57": "CT-e",
    "58": "MDF-e",
    "67": "CT-e OS",
}

#: Modelo -> tipo interno usado pelo auditor.
TIPO_POR_MODELO: dict[str, str] = {
    "55": "nfe",
    "65": "nfe",
    "57": "cte",
    "67": "cte",
}

#: Forma de emissão. 1 é o caso normal; os demais são contingência.
FORMAS_EMISSAO: dict[str, str] = {
    "1": "Normal",
    "2": "FS-IA (contingência)",
    "3": "SCAN",
    "4": "DPEC",
    "5": "FS-DA",
    "6": "SVC-AN",
    "7": "SVC-RS",
    "9": "Offline (NFC-e)",
}

#: Ambientes da SEFAZ.
AMBIENTES: dict[str, str] = {
    "1": "Produção",
    "2": "Homologação",
}

_PESOS_DV = (2, 3, 4, 5, 6, 7, 8, 9)


def normalizar_chave(valor: str | None) -> str:
    """Forma canônica da chave: sem espaço nem pontuação e em maiúsculas (as letras são do CNPJ alfanumérico)."""
    return normalizar_cnpj(valor)


def forma_chave(valor: str | None) -> bool:
    """True se `valor` já está na forma canônica do XSD (`[0-9]{6}[0-9A-Z]{12}[0-9]{26}`), sem conferir o DV."""
    return bool(valor) and _CHAVE.fullmatch(valor or "") is not None


def chave_alfanumerica(valor: str | None) -> bool:
    """True se a chave tem letra (emitente com CNPJ alfanumérico)."""
    num = normalizar_chave(valor)
    return _CHAVE.fullmatch(num) is not None and _CHAVE_NUMERICA.fullmatch(num) is None


def dv_modulo11(base: str) -> str:
    """Módulo 11 com pesos 2..9 da direita para a esquerda, cada posição valendo ``ASCII - 48``.

    É o DV da chave de acesso (NT 2025.001 §5 e Anexo II) e de outros identificadores que seguem a mesma regra
    (o `nDPI` da NF-e, por exemplo). Aceita só ``[0-9A-Z]``: minúscula valeria outro número.
    """
    if not _ALFANUMERICO.fullmatch(base):
        raise ValueError(f"o módulo 11 só aceita [0-9A-Z], recebeu {base!r}")
    soma = 0
    for posicao, caractere in enumerate(reversed(base)):
        soma += (ord(caractere) - 48) * _PESOS_DV[posicao % len(_PESOS_DV)]
    resto = soma % 11
    return "0" if resto < 2 else str(11 - resto)


def calcular_dv(primeiros_43: str) -> str:
    """Calcula o DV de uma chave a partir das 43 primeiras posições (CNPJ alfanumérico aceito)."""
    base = normalizar_chave(primeiros_43)
    if not _BASE_43.fullmatch(base):
        raise ValueError(
            f"o cálculo do DV espera {TAMANHO_CHAVE - 1} posições no formato da chave, recebeu {base!r}"
        )
    return dv_modulo11(base)


def chave_valida(valor: str | None) -> bool:
    """True se tem a forma da chave (dígitos, e letras só no CNPJ) e o DV confere."""
    num = normalizar_chave(valor)
    if not _CHAVE.fullmatch(num):
        return False
    return calcular_dv(num[:43]) == num[43]


def exigir_chave_numerica(valor: str | None, *, leiaute: str) -> str:
    """Devolve a chave canônica quando o leiaute só aceita dígitos; levanta `CnpjAlfanumericoNaoAceito`."""
    num = normalizar_chave(valor)
    if chave_alfanumerica(num):
        raise CnpjAlfanumericoNaoAceito(
            f"o leiaute {leiaute} ainda não aceita chave de acesso com CNPJ alfanumérico "
            f"(XSD vigente: {PADRAO_CHAVE_NUMERICA}); chave recebida: {num}"
        )
    return num


def cnpj_da_chave(valor: str | None) -> str:
    """CNPJ (ou CPF completado com zeros) do emitente gravado na chave, posições 7 a 20."""
    return normalizar_chave(valor)[6:20]


def modelo_da_chave(valor: str | None) -> str:
    """Modelo do documento gravado na chave, posições 21 e 22."""
    return normalizar_chave(valor)[20:22]


def montar_chave(
    *,
    c_uf: str,
    aamm: str,
    cnpj: str,
    modelo: str,
    serie: str | int,
    numero: str | int,
    tp_emis: str = "1",
    c_nf: str,
) -> str:
    """Monta uma chave de 44 posições com os campos preenchidos à esquerda por zero.

    O CNPJ pode ser alfanumérico; CPF (emitente pessoa física) é completado com zeros até 14.
    Útil para testes e para conferir uma chave calculada por outro sistema.
    """
    aamm = apenas_digitos(aamm)
    if len(aamm) != 4:
        raise ValueError(f"AAMM deve ter 4 dígitos, recebeu {len(aamm)!r}")
    partes = (
        apenas_digitos(c_uf).zfill(2),
        aamm,
        normalizar_cnpj(cnpj).zfill(14),
        apenas_digitos(modelo).zfill(2),
        apenas_digitos(str(serie)).zfill(3),
        apenas_digitos(str(numero)).zfill(9),
        apenas_digitos(tp_emis).zfill(1),
        apenas_digitos(c_nf).zfill(8),
    )
    base = "".join(partes)
    if not _BASE_43.fullmatch(base):
        raise ValueError(
            f"chave base deveria ter 43 posições no formato da chave, tem {len(base)}: {base!r}"
        )
    return base + calcular_dv(base)


@dataclass(frozen=True, slots=True)
class ChaveAcesso:
    """Chave de acesso decomposta.

    `valor` é sempre a string canônica de 44 posições. Construa com :meth:`parse` em vez de
    instanciar direto, para não manter uma chave inconsistente em memória.
    """

    valor: str
    c_uf: str
    aamm: str
    cnpj: str
    modelo: str
    serie: str
    numero: str
    tp_emis: str
    c_nf: str
    dv: str

    # -- construção ---------------------------------------------------
    @classmethod
    def parse(cls, valor: str) -> ChaveAcesso:
        """Decompõe a chave. Levanta :class:`ChaveInvalida` se a forma não bater."""
        num = normalizar_chave(valor)
        if len(num) != TAMANHO_CHAVE:
            raise ChaveInvalida(f"chave deve ter {TAMANHO_CHAVE} posições, recebeu {len(num)}")
        if not _CHAVE.fullmatch(num):
            raise ChaveInvalida(
                "chave fora do formato: dígitos, com letras só nas 12 primeiras posições do CNPJ "
                f"({PADRAO_CHAVE})"
            )
        if calcular_dv(num[:43]) != num[43]:
            raise ChaveInvalida(f"dígito verificador não confere para a chave {num}")
        return cls(
            valor=num,
            c_uf=num[0:2],
            aamm=num[2:6],
            cnpj=num[6:20],
            modelo=num[20:22],
            serie=num[22:25],
            numero=num[25:34],
            tp_emis=num[34:35],
            c_nf=num[35:43],
            dv=num[43:44],
        )

    # -- leitura ------------------------------------------------------
    @property
    def uf(self) -> str | None:
        """Sigla da UF ou ``None`` se o código IBGE não for conhecido."""
        return UFS.get(self.c_uf)

    @property
    def modelo_nome(self) -> str | None:
        """Nome do modelo (``NF-e``, ``CT-e``...) ou ``None``."""
        return MODELOS.get(self.modelo)

    @property
    def tipo(self) -> str | None:
        """Tipo interno do documento (``nfe``, ``cte``) ou ``None``."""
        return TIPO_POR_MODELO.get(self.modelo)

    @property
    def ambiente_emissao(self) -> str | None:
        return FORMAS_EMISSAO.get(self.tp_emis)

    @property
    def ano(self) -> int:
        """Ano com 4 dígitos (``25`` vira ``2025``)."""
        return 2000 + int(self.aamm[:2])

    @property
    def mes(self) -> int:
        return int(self.aamm[2:])

    @property
    def numero_int(self) -> int:
        return int(self.numero)

    @property
    def serie_int(self) -> int | None:
        try:
            return int(self.serie)
        except ValueError:
            return None

    # -- apresentação -------------------------------------------------
    def formatada(self) -> str:
        """Agrupa em blocos de 4 dígitos: ``3525 0111 2223 ...``."""
        return " ".join(self.valor[i : i + 4] for i in range(0, TAMANHO_CHAVE, 4))

    def to_dict(self) -> dict[str, object]:
        return {
            "chave": self.valor,
            "c_uf": self.c_uf,
            "uf": self.uf,
            "aamm": self.aamm,
            "ano": self.ano,
            "mes": self.mes,
            "cnpj": self.cnpj,
            "modelo": self.modelo,
            "modelo_nome": self.modelo_nome,
            "serie": self.serie,
            "numero": self.numero,
            "tp_emis": self.tp_emis,
            "forma_emissao": self.ambiente_emissao,
            "c_nf": self.c_nf,
            "dv": self.dv,
        }

    def __str__(self) -> str:  # pragma: no cover - conveniência
        return self.valor
