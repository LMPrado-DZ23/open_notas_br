"""Leitura da NFS-e nacional autorizada, nas duas versões do leiaute (ADR 0016).

O que o leiaute 1.02 acrescenta à leitura:

- **chave nova** (NT 009 v1.02, item 2.17): "NFS" + Cód.Mun. (7) + Amb.Ger. (1) + Tipo de Inscrição (1) +
  Inscrição (14) + nNFSe (13) + AnoMes (4) + **Série da DPS (5)** + **Cód.AlfaNum. (4)** + DV (1). No 1.01 as nove
  posições antes do DV eram um código numérico aleatório. `decompor_chave` separa as partes de cada versão;
- **`emitRepres`** (item 2.18): gerado pela SEFIN quando a nota foi emitida por representante legal, pela raiz do
  CNPJ ou por procurador. O XSD chama o indicador de `indRepresentacao` (a NT escreve `indRepres` e o Anexo I,
  `indReprentacao`): vale o XSD, que é o que a SEFIN valida;
- **`verCalcIBSCBS`** (item 2.9): versão da calculadora que gerou a NFS-e. Já existia no XSD 1.01 publicado em
  24/11/2026 e continua no 1.02.

O dígito verificador **não** é recalculado: o Anexo I v1.02 diz só que o módulo 11 "admite o tratamento de
caracteres alfanuméricos por meio de sua representação numérica", sem dar a tabela. Sem a tabela, conferir o DV
seria inventar regra.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.nfse.constants import VersaoLeiaute
from app.nfse.leiaute import perfil, versao_do_xml
from notasbr.xml_util import navegar, parse_seguro, texto_em

#: `indRepresentacao` de `TCEmitRepres` (XSD 1.02): 1 representante legal, 2 CNPJ raiz, 3 procurador.
INDICADORES_REPRESENTACAO = {
    "1": "Emissão por Representante Legal",
    "2": "Emissão por CNPJ Raiz",
    "3": "Emissão por Procurador",
}


class ChaveInvalida(ValueError):
    """Chave fora do padrão `TSChaveNFSe` da versão informada."""


@dataclass(frozen=True, slots=True)
class ChaveNFSe:
    """Partes da chave de acesso da NFS-e (50 posições)."""

    versao: VersaoLeiaute
    c_mun: str
    amb_ger: str
    tp_insc: str
    inscricao: str
    n_nfse: str
    ano_mes: str
    #: Série da DPS (5 posições): só existe na chave 1.02.
    serie_dps: str | None
    #: Código aleatório: 9 dígitos no 1.01, 4 alfanuméricos no 1.02.
    codigo: str
    dv: str


def decompor_chave(chave: str, versao: VersaoLeiaute) -> ChaveNFSe:
    """Separa a chave nas partes do leiaute; `ChaveInvalida` se ela não casa o padrão da versão."""
    regra = perfil(versao)
    if not regra.chave_valida(chave):
        raise ChaveInvalida(
            f"chave fora do padrão do leiaute {regra.versao.value} (TSChaveNFSe): {regra.padrao_chave}"
        )
    nova = regra.versao is VersaoLeiaute.V1_02
    return ChaveNFSe(
        versao=regra.versao,
        c_mun=chave[0:7],
        amb_ger=chave[7],
        tp_insc=chave[8],
        inscricao=chave[9:23],
        n_nfse=chave[23:36],
        ano_mes=chave[36:40],
        serie_dps=chave[40:45] if nova else None,
        codigo=chave[45:49] if nova else chave[40:49],
        dv=chave[49],
    )


@dataclass(frozen=True, slots=True)
class EmitenteRepresentado:
    """`infNFSe/emitRepres`: quem emitiu em nome do emitente (NT 009 v1.02, item 2.18)."""

    indicador: str
    documento: str

    @property
    def descricao(self) -> str:
        return INDICADORES_REPRESENTACAO.get(self.indicador, "indicador fora do XSD 1.02")


@dataclass(frozen=True, slots=True)
class NfseLida:
    """O que o motor lê da NFS-e autorizada para conferir e registrar."""

    versao: VersaoLeiaute
    chave: str | None
    serie_dps: str | None
    emit_repres: EmitenteRepresentado | None
    ver_calc_ibscbs: str | None

    def como_dict(self) -> dict[str, object]:
        return {
            "versao_leiaute": self.versao.value,
            "chave": self.chave,
            "serie_dps": self.serie_dps,
            "ver_calc_ibscbs": self.ver_calc_ibscbs,
            "emit_repres": (
                None
                if self.emit_repres is None
                else {
                    "indicador": self.emit_repres.indicador,
                    "descricao": self.emit_repres.descricao,
                    "documento": self.emit_repres.documento,
                }
            ),
        }


def ler_nfse(xml: bytes) -> NfseLida:
    """Versão, chave, série da DPS, representação e versão da calculadora da NFS-e autorizada."""
    raiz = parse_seguro(xml)
    versao = versao_do_xml(xml)
    inf = navegar(raiz, "infNFSe")
    identificador = inf.get("Id") if inf is not None else None
    chave = identificador[3:] if identificador and identificador.startswith("NFS") else None

    representacao = navegar(inf, "emitRepres")
    emit_repres = None
    if representacao is not None:
        documento = texto_em(representacao, "CNPJ") or texto_em(representacao, "CPF") or ""
        emit_repres = EmitenteRepresentado(
            indicador=texto_em(representacao, "indRepresentacao") or "",
            documento=documento,
        )
    return NfseLida(
        versao=versao,
        chave=chave,
        serie_dps=texto_em(inf, "DPS/infDPS/serie"),
        emit_repres=emit_repres,
        ver_calc_ibscbs=texto_em(inf, "verCalcIBSCBS"),
    )


def conferir_serie_na_chave(lida: NfseLida) -> bool | None:
    """Na NFS-e 1.02, a série da chave é a série da DPS (item 2.17). `None` quando não há o que conferir."""
    if lida.versao is not VersaoLeiaute.V1_02 or not lida.chave or not lida.serie_dps:
        return None
    try:
        partes = decompor_chave(lida.chave, VersaoLeiaute.V1_02)
    except ChaveInvalida:
        return False
    return partes.serie_dps == lida.serie_dps.zfill(5)


__all__ = [
    "INDICADORES_REPRESENTACAO",
    "ChaveInvalida",
    "ChaveNFSe",
    "EmitenteRepresentado",
    "NfseLida",
    "conferir_serie_na_chave",
    "decompor_chave",
    "ler_nfse",
]
