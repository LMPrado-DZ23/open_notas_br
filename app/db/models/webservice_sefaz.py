"""Endpoints de webservice da SEFAZ por UF, ambiente e serviço.

Seção 2.1 item 3 do v10.0. Tabela, não constante no código: cada UF tem endpoint
próprio, e hardcodar URL é exatamente o que a R3/P2 proíbe.

`fonte_url` é NOT NULL porque um endpoint por UF só é confiável se der para mostrar de
onde veio. Sem isso, uma URL errada vira rejeição fiscal sem causa identificável.
"""

from __future__ import annotations

import enum

from sqlalchemy import CheckConstraint, Enum, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinTimestamps


class ServicoSefaz(enum.StrEnum):
    """Serviços que o gateway consome. Extensível por natureza."""

    NFE_AUTORIZACAO = "NFeAutorizacao"
    NFE_RET_AUTORIZACAO = "NFeRetAutorizacao"
    NFE_CONSULTA_PROTOCOLO = "NFeConsultaProtocolo"
    NFE_STATUS = "NFeStatusServico"
    NFE_DISTRIBUICAO = "NFeDistribuicaoDFe"
    NFE_RECEPCAO_EVENTO = "NFeRecepcaoEvento"
    NFE_INUTILIZACAO = "NFeInutilizacao"
    #: Autorização e status na **SVC** que atende a UF (MOC 7.0 Anexo III §2.1.3). A linha fica na UF do emitente,
    #: com `autorizador` = `SVC-AN`/`SVC-RS`: a UF já tem `NFeAutorizacao` própria, e a chave única é
    #: UF + modelo + ambiente + serviço. Sem migration: coluna `VARCHAR(32)` sem CHECK de valores.
    NFE_AUTORIZACAO_SVC = "NFeAutorizacaoSVC"
    NFE_STATUS_SVC = "NFeStatusServicoSVC"
    #: Consulta da situação e registro do evento de cancelamento **na SVC**, só para a NF-e que a própria SVC
    #: autorizou (MOC 7.0 Anexo III §2.1.3.4 c e f). Mesma convenção: linha na UF do emitente, `autorizador`
    #: `SVC-AN`/`SVC-RS`. Sem migration: `VARCHAR(32)` sem CHECK de valores.
    NFE_CONSULTA_PROTOCOLO_SVC = "NFeConsultaProtocoloSVC"
    NFE_RECEPCAO_EVENTO_SVC = "NFeRecepcaoEventoSVC"
    CTE_RECEPCAO_SINC = "CTeRecepcaoSinc"
    CTE_RECEPCAO_EVENTO = "CTeRecepcaoEvento"
    CTE_STATUS = "CTeStatusServico"
    CTE_CONSULTA_PROTOCOLO = "CTeConsultaV4"
    #: Recepção do CT-e OS (modelo 67), MOC 4.00 item 4.3 (`CTeRecepcaoOSV4`). Linhas com `modelo='67'`
    #: (CHECK ampliado na migration 0035).
    CTE_RECEPCAO_OS = "CTeRecepcaoOS"
    #: Recepção do CT-e Simplificado (modelo 57, `CTeSimp`), NT CT-e 2024.002 v1.05 §2 (`CTeRecepcaoSimpV4`). Linhas
    #: com `modelo='57'`; sem migration: a coluna é `VARCHAR(32)` sem CHECK de valores.
    CTE_RECEPCAO_SIMP = "CTeRecepcaoSimp"
    #: Distribuição de DF-e de interesse dos atores do CT-e (NT CT-e 2015.002 v1.00a, `CTeDistribuicaoDFe`), no
    #: Ambiente Nacional (`uf='AN'`, `modelo='57'`). Sem migration: a coluna não tem CHECK de valores.
    CTE_DISTRIBUICAO = "CTeDistribuicaoDFe"
    MDFE_RECEPCAO_SINC = "MDFeRecepcaoSinc"
    MDFE_RECEPCAO_EVENTO = "MDFeRecepcaoEvento"
    MDFE_STATUS = "MDFeStatusServico"
    MDFE_CONSULTA_PROTOCOLO = "MDFeConsulta"
    #: Consulta de MDF-e não encerrados (MOC MDF-e 3.00b §4.4, `MDFeConsNaoEnc`). Sem migration: a coluna é
    #: `VARCHAR(32)` sem CHECK de valores (`native_enum=False`), e o nome cabe.
    MDFE_CONS_NAO_ENC = "MDFeConsNaoEnc"
    #: Distribuição de DF-e de interesse dos atores do MDF-e (NT MDF-e 2015.002 v1.03, `MDFeDistribuicaoDFe`).
    MDFE_DISTRIBUICAO = "MDFeDistribuicaoDFe"
    #: BP-e (modelo 63), MOC BP-e 1.00b §4.1 a §4.3 e §6: recepção síncrona, consulta, status e eventos. Linhas com
    #: `modelo='63'` (CHECK ampliado na migration 0052).
    BPE_RECEPCAO = "BPeRecepcao"
    BPE_CONSULTA = "BPeConsulta"
    BPE_RECEPCAO_EVENTO = "BPeRecepcaoEvento"
    BPE_STATUS = "BPeStatusServico"
    #: Recepção do BP-e TM (NT BP-e 2020.002 v1.01 §1, `bpeRecepcaoTM`; só MG e SVRS) e do BP-e TA (NT BP-e TA 2025.002
    #: v2.00 §4.1, `bpeRecepcaoTA`; só SVRS). Sem migration: a coluna é `VARCHAR(32)` sem CHECK de valores.
    BPE_RECEPCAO_TM = "BPeRecepcaoTM"
    BPE_RECEPCAO_TA = "BPeRecepcaoTA"
    #: NFCom (modelo 62), MOC NFCom 1.00a §4.2 a §4.4 e §5: recepção síncrona, consulta, eventos e status.
    #: Linhas com `modelo='62'` (CHECK ampliado na migration 0049).
    NFCOM_RECEPCAO = "NFComRecepcao"
    NFCOM_CONSULTA = "NFComConsulta"
    NFCOM_RECEPCAO_EVENTO = "NFComRecepcaoEvento"
    NFCOM_STATUS = "NFComStatusServico"
    #: NFAg (modelo 75), MOC NFAg 1.00l §4.2 a §4.4 e §5. Linhas com `modelo='75'` (CHECK ampliado na migration
    #: 0053).
    NFAG_RECEPCAO = "NFAgRecepcao"
    NFAG_CONSULTA = "NFAgConsulta"
    NFAG_RECEPCAO_EVENTO = "NFAgRecepcaoEvento"
    NFAG_STATUS = "NFAgStatusServico"
    #: NFGás (modelo 76), MOC NFGas 1.00g (serviços de recepção, consulta, status e §5). Linhas com `modelo='76'`
    #: (CHECK ampliado na migration 0054).
    NFGAS_RECEPCAO = "NFGasRecepcao"
    NFGAS_CONSULTA = "NFGasConsulta"
    NFGAS_RECEPCAO_EVENTO = "NFGasRecepcaoEvento"
    NFGAS_STATUS = "NFGasStatusServico"
    #: NF3e (modelo 66), MOC NF3e 1.00a, Visão Geral §4.3, §4.5, §4.6 e §5. Sem migration para o nome: a coluna não tem
    #: CHECK de valores; o `modelo='66'` é que exige a 0050.
    NF3E_RECEPCAO_SINC = "NF3eRecepcaoSinc"
    NF3E_CONSULTA = "NF3eConsulta"
    NF3E_STATUS = "NF3eStatusServico"
    NF3E_RECEPCAO_EVENTO = "NF3eRecepcaoEvento"
    #: DC-e (modelo 99): autorização, para o perfil de transmissão posterior da contingência. O endereço não fica
    #: nesta tabela (autorizador nacional único, ADR 0030): sai de `data/dce_servicos.json`.
    DCE_AUTORIZACAO = "DCeAutorizacao"


class VersaoSOAP(enum.StrEnum):
    SOAP_11 = "1.1"
    SOAP_12 = "1.2"


class WebserviceSefaz(Base, MixinTimestamps):
    """Um endpoint por UF, ambiente e serviço."""

    __tablename__ = "webservices_sefaz"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    #: cUF do IBGE. 52 = SVRS (virtual, atende GO e mais 13 UFs).
    uf: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    #: 1 = produção, 2 = homologação.
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    servico: Mapped[ServicoSefaz] = mapped_column(
        Enum(ServicoSefaz, name="servico_sefaz", native_enum=False, length=32),
        nullable=False,
        index=True,
    )
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    versao_soap: Mapped[VersaoSOAP] = mapped_column(
        Enum(VersaoSOAP, name="versao_soap", native_enum=False, length=8),
        nullable=False,
        default=VersaoSOAP.SOAP_12,
        server_default=VersaoSOAP.SOAP_12.value,
    )
    versao_layout: Mapped[str | None] = mapped_column(String(16))
    #: Portal oficial de origem (R3/P2). Obrigatório.
    fonte_url: Mapped[str] = mapped_column(String(512), nullable=False)
    #: Autorizador que responde de fato (ex.: "SVRS", "SP", "MG"). Útil na operação.
    autorizador: Mapped[str | None] = mapped_column(String(32))

    #: Modelo do documento: "55" (NF-e), "65" (NFC-e), "57" (CT-e), "58" (MDF-e), "67" (CT-e OS), "66" (NF3e), "62"
    #: (NFCom), "75" (NFAg) ou "76" (NFGás); CHECK ampliado nas migrations 0050, 0049, 0053 e 0054. Entra na chave porque o mesmo
    #: serviço (`NFeAutorizacao`) tem hosts **diferentes** em algumas UFs: em SP, NF-e usa
    #: `nfe.fazenda.sp.gov.br` e NFC-e usa `nfce.fazenda.sp.gov.br`. Sem esta coluna,
    #: cadastrar NFC-e sobrescreveria o endpoint de NF-e e a nota iria para o host errado.
    modelo: Mapped[str] = mapped_column(String(2), nullable=False, server_default="55")

    __table_args__ = (
        UniqueConstraint(
            "uf", "modelo", "ambiente", "servico", name="uq_webservices_sefaz_endpoint"
        ),
        CheckConstraint("ambiente IN ('1','2')", name="ck_webservices_sefaz_ambiente"),
        CheckConstraint(
            "modelo IN ('55','65','57','58','67','63','66','62','75','76')",
            name="ck_webservices_sefaz_modelo",
        ),
        CheckConstraint("url LIKE 'https://%'", name="ck_webservices_sefaz_url_https"),
        CheckConstraint("fonte_url LIKE 'https://%'", name="ck_webservices_sefaz_fonte_https"),
    )

    def __repr__(self) -> str:  # pragma: no cover - diagnóstico
        return f"<WebserviceSefaz {self.uf}/{self.ambiente} {self.servico}>"
