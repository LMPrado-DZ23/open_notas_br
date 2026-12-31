"""Vigência do leiaute por modelo, ambiente e dia de transmissão (ONB-013 item 5, ONB-090).

As datas são as de **implantação do schema no autorizador**, que é como as notas técnicas as publicam: vale o pacote que o
serviço valida no dia em que recebe o documento, qualquer que seja o `dhEmi` (`docs/DECISOES.md`, 2026-12-23). Na NF-e e
na NFC-e, dia de transmissão sem pacote instalado é `CodigoErro.LEIAUTE_INDISPONIVEL_NA_DATA`
(`app.nfe.validacao.validar_xsd`).

Só entra data que a fonte oficial em `sources/` publica; `tests/test_leiaute_vigencia.py` relê cada uma no trecho
citado. Início sem data publicada fica `None`, com a pendência nomeada, e **não** serve para recusar documento.

A tabela tem os pacotes que o motor valida. Pacote anterior ao primeiro não está instalado: data antes do início dele
não tem leiaute aqui.

Este módulo não importa os motores, porque a validação da NF-e o importa. As chaves são os slugs de `ModeloV2`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final

from app.db.models.enums import AmbienteFiscal
from app.nfse.constants import VersaoLeiaute
from app.nfse.leiaute import INICIO_V2_PRODUCAO, versao_para_emissao

_INSUMOS: Final = "sources/oficiais/insumos-2026-12-03"
_PRODUCAO = AmbienteFiscal.PRODUCAO
_HOMOLOGACAO = AmbienteFiscal.HOMOLOGACAO
_14_DEZ_2026: Final = date(2026, 12, 14)


@dataclass(frozen=True, slots=True)
class Fonte:
    #: Caminho em `sources/`, registrado em `sources/manifest.yaml`.
    arquivo: str
    #: Documento e lugar da data, para quem lê a resposta.
    onde: str
    #: O texto da fonte que traz a data, na coluna do ambiente; o teste o procura.
    trecho: str
    #: Página do PDF; `None` em página HTML.
    pagina: int | None = None


@dataclass(frozen=True, slots=True)
class Vigencia:
    versao: str
    pacote: str
    #: Primeiro dia (Brasília) do pacote no ambiente; `None` = a fonte não publica a data.
    inicio: date | None
    fonte: Fonte | None = None
    pendencia: str | None = None

    @property
    def leiaute(self) -> dict[str, str]:
        return {"versao": self.versao, "pacote": self.pacote}


#: Homologação e produção, nesta ordem, no cronograma das NTs do SVRS.
_IMPLANTADA_E_14_DEZ: Final = "Implantada 14/12/2026"

PorAmbiente = dict[AmbienteFiscal, tuple[Vigencia, ...]]


def _implantada_sem_data(nota: str) -> str:
    return f'{nota}: o cronograma diz "Implantada" em homologação, sem a data'


def _desde_14_dez(versao: str, pacote: str, fonte: Fonte, nota: str) -> PorAmbiente:
    """Pacote das NTs de 2026 dos modelos do SVRS: produção em 14/12/2026 e homologação "Implantada", sem data."""
    return {
        _PRODUCAO: (Vigencia(versao, pacote, _14_DEZ_2026, fonte),),
        _HOMOLOGACAO: (
            Vigencia(versao, pacote, None, fonte, pendencia=_implantada_sem_data(nota)),
        ),
    }


#: Teste e produção, nesta ordem.
_LINHA_V1_60 = "Até 07/12/2026 14/12/2026"
_NT_NFE = (
    "sources/oficiais/leva-dfe-2026-12-23/nfe-nt-2025.002-v1.62-rtc-nf-e-ibs-cbs-is-261223-1900.pdf"
)
#: Na NT, o schema da v1.60 entra em homologação "Até 07/12/2026" (a UF pode antecipar): vale o prazo final.
_NFE: Final[PorAmbiente] = {
    _PRODUCAO: (
        Vigencia(
            "4.00",
            "PL_010i",
            _14_DEZ_2026,
            Fonte(_NT_NFE, "NT 2025.002-RTC v1.62, cronograma da v1.60, página 6", _LINHA_V1_60, 6),
        ),
    ),
    _HOMOLOGACAO: (
        Vigencia(
            "4.00",
            "PL_010i",
            date(2026, 12, 7),
            Fonte(
                _NT_NFE,
                "NT 2025.002-RTC v1.62, cronograma da v1.60 (até), página 6",
                _LINHA_V1_60,
                6,
            ),
        ),
    ),
}
_CTE: Final = _desde_14_dez(
    "4.00",
    "PL_CTe_400 NT 2026.005 RTC SN 1.01",
    Fonte(
        "sources/oficiais/cte-nts-2026-12-15/CTe_Nota_Tecnica_2026_005_SN_v1.01.pdf",
        "NT CT-e 2026.005 SN v1.01, cronograma, página 3",
        _IMPLANTADA_E_14_DEZ,
        3,
    ),
    "NT CT-e 2026.005 SN v1.01",
)
_BPE: Final = _desde_14_dez(
    "1.00",
    "PL_BPe_100b NT2026.005 RTC SN 1.01",
    Fonte(
        f"{_INSUMOS}/bpe/notas-tecnicas/BPe-Nota-Tecnica-2026-005-SN-v1.01.pdf",
        "NT BP-e 2026.005 SN v1.01, cronograma, página 3",
        _IMPLANTADA_E_14_DEZ,
        3,
    ),
    "NT BP-e 2026.005 SN v1.01",
)
_PENDENCIA_MDFE: Final = (
    "o pacote 1.04 (25/04/2026, procEmi 4 do PAA) não tem data de implantação publicada em sources/: a NT 2025.001 "
    "v1.03 só data a v1.00, e a NT MDF-e 2022.002 v1.02 (PAA) não está versionada"
)
_MDFE: Final = Vigencia("3.00", "PL_MDFe_300b NT 2025.001 1.04", None, pendencia=_PENDENCIA_MDFE)
_NT_DCE: Final = Fonte(
    f"{_INSUMOS}/dce/notas-tecnicas/NT2024.001-v1.40-Alterao-de-Leiaute-e-Correes.pdf",
    "NT DC-e 2024.001 v1.40, cronograma da v1.00, página 4",
    "1.00 Alteração de Leiaute e Correções 30/10/2024 -",
    4,
)
_DCE_LEIAUTE: Final = ("1.00", "PL_DCe_v1.00a NT2024.001 v1.00")
_NOTICIA_NT009: Final = "sources/oficiais/nfse-102-2026-12-31/releases-1-2-e-3-em-producao.html"
_NFSE_1_01: Final = Vigencia(
    "1.01",
    "esquemas XSD 1.01 da NFS-e nacional",
    None,
    pendencia="início do leiaute 1.01 sem data em fonte versionada (ADR 0017)",
)
_NFSE_1_02: Final = Vigencia(
    "1.02",
    "esquemas XSD 1.02 da NFS-e nacional (NT 009)",
    INICIO_V2_PRODUCAO.date(),
    Fonte(
        _NOTICIA_NT009,
        "Portal da NFS-e, notícia de 08/12/2026: Releases 1, 2 e 3 da NT 009 em produção (ADR 0017)",
        "foram implantadas na data de hoje, 08/12/2026, por volta das 20h",
    ),
)
_NFSE_1_02_RESTRITA: Final = Vigencia(
    "1.02",
    _NFSE_1_02.pacote,
    None,
    Fonte(
        _NOTICIA_NT009,
        "Portal da NFS-e, notícia de 08/12/2026: Release 3 da NT 009 na Produção Restrita (ADR 0017)",
        "foi disponibilizada no ambiente de Produção Restrita no dia 07 de dezembro",
    ),
    pendencia=(
        "a Release 3 está na Produção Restrita desde 07/12/2026; nenhuma fonte oficial diz a data em que o ambiente "
        "deixou de receber o 1.01 (ADR 0017)"
    ),
)

#: ABRASF 2.04: o leiaute é o do padrão, e cada prefeitura decide quando o adota; nenhuma data em fonte versionada.
_NFSE_MUNICIPAL: Final = Vigencia(
    "2.04",
    "ABRASF NFS-e 2.04, com a errata do XSD",
    None,
    pendencia="ABRASF 2.04: o início é o de cada prefeitura, e nenhuma o publica em fonte versionada",
)

TABELA: Final[dict[str, PorAmbiente]] = {
    "nfe": _NFE,
    "nfce": _NFE,
    "nfse-nacional": {_PRODUCAO: (_NFSE_1_01, _NFSE_1_02), _HOMOLOGACAO: (_NFSE_1_02_RESTRITA,)},
    "nfse-municipal": {_PRODUCAO: (_NFSE_MUNICIPAL,), _HOMOLOGACAO: (_NFSE_MUNICIPAL,)},
    "cte": _CTE,
    "cteos": _CTE,
    "cte-simplificado": _CTE,
    "mdfe": {_PRODUCAO: (_MDFE,), _HOMOLOGACAO: (_MDFE,)},
    "dce": {
        _PRODUCAO: (
            Vigencia(
                *_DCE_LEIAUTE,
                None,
                _NT_DCE,
                pendencia='NT DC-e 2024.001 v1.40: o cronograma traz "-" na data de produção da v1.00',
            ),
        ),
        _HOMOLOGACAO: (Vigencia(*_DCE_LEIAUTE, date(2024, 10, 30), _NT_DCE),),
    },
    "nfcom": _desde_14_dez(
        "1.00",
        "PL_NFCOM_1.00 NT2026.005 RTC SN 1.01",
        Fonte(
            "sources/oficiais/nfcom-2026-12-13/NT-2026.005-v1.01.pdf",
            "NT NFCom 2026.005 v1.01, cronograma, página 3",
            _IMPLANTADA_E_14_DEZ,
            3,
        ),
        "NT NFCom 2026.005 v1.01",
    ),
    "nfgas": _desde_14_dez(
        "1.00",
        "PL_NFGas NT2026.004 RTC 1.02",
        Fonte(
            f"{_INSUMOS}/nfgas/notas-tecnicas/NT-2026.004-v1.02.pdf",
            "NT NFGas 2026.004 v1.02, cronograma, página 3",
            _IMPLANTADA_E_14_DEZ,
            3,
        ),
        "NT NFGas 2026.004 v1.02",
    ),
    "nf3e": _desde_14_dez(
        "1.00",
        "PL_NF3E_1.00a NT 2026.004 v1.02",
        Fonte(
            f"{_INSUMOS}/nf3e/notas-tecnicas/NT-2026.004-v1.02.pdf",
            "NT NF3e 2026.004 v1.02, cronograma, página 3",
            _IMPLANTADA_E_14_DEZ,
            3,
        ),
        "NT NF3e 2026.004 v1.02",
    ),
    "nfag": _desde_14_dez(
        "1.00",
        "PL_NFAg NT2026.004 RTC 1.02",
        Fonte(
            f"{_INSUMOS}/nfag/notas-tecnicas/NT-2026.004-v1.02.pdf",
            "NT NFAg 2026.004 v1.02, cronograma, página 3",
            _IMPLANTADA_E_14_DEZ,
            3,
        ),
        "NT NFAg 2026.004 v1.02",
    ),
    "bpe": _BPE,
    "bpe-tm": _BPE,
    "bpe-ta": _BPE,
}


def vigente(modelo: str, ambiente: AmbienteFiscal, quando: date) -> Vigencia | None:
    """O leiaute que o motor usa em documento do `modelo` transmitido em `quando`; `None` se não há um vigente.

    Na NFS-e quem decide é `versao_para_emissao`, a mesma regra da emissão: a instalação pode escolher o 1.01 em
    produção durante a transição (ADR 0017). O dia da virada, às 20h, já conta como do leiaute novo.
    """
    linhas = TABELA.get(modelo, {}).get(ambiente, ())
    if modelo == "nfse-nacional":
        versao = versao_para_emissao(ambiente, datetime.combine(quando, time.max))
        return next(linha for linha in linhas if linha.versao == versao)
    return next(
        (linha for linha in reversed(linhas) if linha.inicio is None or linha.inicio <= quando),
        None,
    )


def leiaute_da_nfse(versao: VersaoLeiaute) -> dict[str, str]:
    """O leiaute da NFS-e nacional pela versão que o documento declara."""
    return (_NFSE_1_01 if versao is VersaoLeiaute.V1_01 else _NFSE_1_02).leiaute
