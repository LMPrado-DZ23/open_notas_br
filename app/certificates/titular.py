"""Quem é o titular do certificado ICP-Brasil: CNPJ (e-CNPJ) ou CPF (e-CPF), e nada além disso.

Fonte: DOC-ICP-04 v8.4 compilado (ITI), `sources/oficiais/iti-doc-icp-04-2026-12-15/` (manifesto
`F-ITI-DOC-ICP-04-V8.4`):

- **e-CNPJ:** `otherName` 2.16.76.1.3.3 do SAN com o CNPJ;
- **e-CPF:** `otherName` 2.16.76.1.3.1 do SAN — 8 posições da data de nascimento (ddmmaaaa), **11 do CPF**, 11 do
  NIS, 15 do RG e 10 do órgão expedidor e UF;
- os dois `otherName` são provisórios "até 31/12/2028"; depois ficam opcionais e a informação vem do atributo
  **serialNumber (OID 2.5.4.5)** do DN do titular (`serialNumber = <número CPF>` ou `<número CNPJ>`).

Ordem de leitura: `otherName` do CNPJ, `otherName` do CPF, `serialNumber`. Do campo do e-CPF só sai o CPF: data de
nascimento, NIS e RG são cortados aqui, na leitura, e não existem em nenhum objeto que este módulo devolve — não têm
como ir para banco, log ou resposta.

**Interface para quem emite por CPF:** `titular_do_certificado(certificado) -> Titular | None`, sobre o
`x509.Certificate` (de `CertificadoA1.para_conferencia()[0]`), ou `CertificadoA1.titular`, já pronto.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from cryptography import x509
from cryptography.x509.oid import NameOID

from notasbr.cadastros import cnpj_valido, cpf_valido, forma_cnpj

#: e-CNPJ: CNPJ do titular (pessoa jurídica).
OID_CNPJ = x509.ObjectIdentifier("2.16.76.1.3.3")
#: e-CPF: data de nascimento + CPF + NIS + RG + órgão expedidor/UF do titular (pessoa física).
OID_DADOS_PF = x509.ObjectIdentifier("2.16.76.1.3.1")

_TAGS_DE_TEXTO = {0x04, 0x0C, 0x13, 0x16}  # OCTET STRING, UTF8String, PrintableString, IA5String
_RE_CPF = re.compile(r"[0-9]{11}")
#: Posições do CPF no campo do e-CPF (DOC-ICP-04, 8.5): depois das 8 da data de nascimento.
_INICIO_CPF, _FIM_CPF = 8, 19


@dataclass(frozen=True)
class Titular:
    tipo: Literal["CNPJ", "CPF"]
    #: Só dígitos (CPF) ou as 14 posições do CNPJ, inclusive alfanumérico. Fora do `repr`: o CPF é dado pessoal.
    documento: str = field(repr=False)


def _texto_do_other_name(valor: bytes) -> str | None:
    """Valor DER de `otherName` como o SAN ICP-Brasil carrega: tag de texto + tamanho curto + bytes."""
    if len(valor) < 2 or valor[0] not in _TAGS_DE_TEXTO or valor[1] != len(valor) - 2:
        return None
    return valor[2:].decode("ascii", errors="replace")


def _other_names(certificado: x509.Certificate, oid: x509.ObjectIdentifier) -> list[str]:
    try:
        san = certificado.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    textos = (
        _texto_do_other_name(o.value)
        for o in san.get_values_for_type(x509.OtherName)
        if o.type_id == oid
    )
    return [t for t in textos if t is not None]


def _cnpj(texto: str) -> str | None:
    limpo = texto.strip().upper()
    return limpo if forma_cnpj(limpo) and cnpj_valido(limpo) else None


def _cpf(texto: str) -> str | None:
    return texto if _RE_CPF.fullmatch(texto) and cpf_valido(texto) else None


def titular_do_certificado(certificado: x509.Certificate) -> Titular | None:
    """CNPJ ou CPF do titular, conferidos pelo DV; `None` se o certificado não identifica o titular por nenhum."""
    for texto in _other_names(certificado, OID_CNPJ):
        if (cnpj := _cnpj(texto)) is not None:
            return Titular("CNPJ", cnpj)
    for texto in _other_names(certificado, OID_DADOS_PF):
        # Fatia antes de qualquer outra coisa: o resto do campo (nascimento, NIS, RG) não sai desta linha.
        if (cpf := _cpf(texto[_INICIO_CPF:_FIM_CPF])) is not None:
            return Titular("CPF", cpf)
    for atributo in certificado.subject.get_attributes_for_oid(NameOID.SERIAL_NUMBER):
        numero = str(atributo.value).strip()
        if (cnpj := _cnpj(numero)) is not None:
            return Titular("CNPJ", cnpj)
        if (cpf := _cpf(numero)) is not None:
            return Titular("CPF", cpf)
    return None


__all__ = ["OID_CNPJ", "OID_DADOS_PF", "Titular", "titular_do_certificado"]
