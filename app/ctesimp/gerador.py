"""Gerador do CT-e Simplificado 4.00 (`CTeSimp`, modelo 57, `tpCTe` 5 e 6), validado no XSD oficial.

**Nenhum valor fiscal é decidido aqui.** CFOP, natureza, tipo do CT-e e do serviço, modal, UF de início e fim, papel e
indicador de IE do tomador, entregas (`det`) com municípios, valores, componentes e IBS/CBS, documentos de cada entrega,
ICMS, carga e totais vêm do pedido. A única conta feita aqui é a do grupo `total/IBSCBSTot`, que a NT manda ser a
**soma** do que os itens declaram (NT CT-e 2026.004 v1.02 §8, regras 003 a 014; NT CT-e 2026.005 SN v1.01 §7): ele é
montado somando os itens, e por isso as rejeições 348 a 359, 305, 306 e 1110 a 1112 não têm como acontecer.

Ordem dos elementos: a do `TCTeSimp` em `cteTiposBasico_v4.00.xsd`. As regras de `validar_regras` são as do grupo G
da NT CT-e 2024.002 v1.05 §2.3 (com as alterações das NT 2026.004 §6 e §8, 2025.001 §5 e §7 e 2026.005 §4 e §6)
que dão para conferir **sem** a base do autorizador; cada mensagem cita o código de rejeição e, quando a regra é de
um item, o `[nItem]`.

Ficam com o autorizador, por dependerem da base dele, de cadastro ou de tabela que o repositório não tem:

- 252 (ambiente do Web Service), 212 e 228 (data de recebimento), 410/513/114 (UF atendida e SVC ativa: a SVC é
  conferida antes pelo status 113 no fluxo de transmissão);
- 209, 614, 230, 231, 203, 585 (IE do emitente: dígito e cadastro), 448, 489, 490, 719 (IE do tomador), 235 (dígito
  da inscrição SUFRAMA);
- 661, 662, 652, 748, 749, 750, 832, 951, 952, 953 (NF-e e CT-e anteriores na base: facultativas);
- 539, 204, 218 (duplicidade e cancelamento na base);
- 834, 563, 738, 742, 955, 553, 559, 560, 734, 956 e a do evento de desacordo (o CT-e substituído é lido na base);
- 867 (responsável técnico obrigatório "a critério da UF"), 868 (CSRT, "implementação futura");
- 1054 só quando `vTPrestLiq` é informado (é o que a regra compara).

Não são montados por este motor (o pedido não os tem): `gCompraGov`, `tpPagAnt`/`gPagAntecipado`, `gMultaJuros`,
`fluxo`, `cobr`, `pgtoVinc`, unidades de carga e de transporte da NF-e (`infUnidCarga`/`infUnidTransp`), `infSolicNFF`
(só no regime especial NFF, `tpEmis` 3, regra 902) e `infPAA`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import cast

from lxml import etree

from app.contingencia.assinatura import assinar_chave
from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.cte import EMISSAO_OFFLINE, NS, PapelTomador, conferir_dhcont_xjust, modais, qrcode
from app.cte import ibscbs as reforma
from app.cte.comum import (
    LIMITE_VALOR_PRESTACAO,
    SERIES_RESERVADAS,
    UF_EXTERIOR,
    Componente,
    Icms,
    IcmsUFFim,
    conferir_autorizados,
    conferir_cfop,
    conferir_chave,
    conferir_chaves,
    conferir_cnpj_vigente,
    conferir_municipio,
    decimal_formatado,
    dinheiro,
    dinheiro_opcional,
    endereco_xml,
    icms_xml,
    opcional,
    sub,
    validar_icms,
)
from app.cte.gerador import Carga, DocumentoNFe, Emitente, Observacao, Pessoa, Substituicao
from app.ctesimp import VERSAO, validar
from app.danfse.localidades import municipio as municipio_ibge
from app.db.models.enums import AmbienteFiscal
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from notasbr.cadastros import cnpj_valido, cpf_valido, mesma_raiz
from notasbr.chave import ChaveAcesso

NT = "NT CT-e 2024.002 v1.05"
#: `tpAmb`: "1" produção, "2" homologação; quem chama decide (o mesmo valor escolhe o endpoint).
AMBIENTES = ("1", "2")
#: `TFinCTeSimp`: 5 simplificado, 6 substituição do simplificado (NT 2024.002 v1.02).
TIPO_SIMPLIFICADO, TIPO_SUBSTITUICAO = "5", "6"
#: `TModTranspSimp`: 01 rodoviário, 02 aéreo, 03 aquaviário.
MODAIS = (modais.MODAL_RODOVIARIO, modais.MODAL_AEREO, modais.MODAL_AQUAVIARIO)
#: `ide/tpServ` do `TCTeSimp`: 0 normal, 1 subcontratação, 2 redespacho.
SERVICO_NORMAL = "0"
SERVICOS_COM_DOCUMENTO_ANTERIOR = ("1", "2")
SERVICO_SUBCONTRATACAO = "1"
#: `det/@nItem` aceita 1 a 990 no XSD (o `maxOccurs` de `det` é 999, o padrão do `nItem` para em 990).
LIMITE_ENTREGAS = 990
#: `infDocAnt/tpPrest`: 1 total, 2 parcial (G033/G034).
PRESTACAO_TOTAL, PRESTACAO_PARCIAL = "1", "2"
#: G003 (938): razão social do tomador em homologação.
NOME_HOMOLOGACAO = "CTE EMITIDO EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
#: G015 (617): UFs que não aceitam tomador isento de inscrição (lista da NT 2024.002 §2.3).
UFS_SEM_TOMADOR_ISENTO = frozenset(
    {"AM", "BA", "CE", "GO", "MG", "MS", "MT", "PE", "RN", "SE", "SP"}
)
ISENTO = "ISENTO"
#: G092 (251): UFs da SUFRAMA e, no Amapá, só Macapá e Santana.
UFS_SUFRAMA = frozenset({"AC", "AM", "RO", "RR"})
MUNICIPIOS_SUFRAMA_AP = frozenset({"1600303", "1600600"})
#: G021, G028 e G037 (943, 945 e 950): chave "anterior a 6 meses da Data de Autorização do CTe".
MESES_DA_CHAVE = 6
#: SVC só aceita o CT-e Simplificado (G009, 940).
EMISSAO_SVC = ("7", "8")


# ---------------------------------------------------------------------------
# Domínio
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Municipio:
    """`cMunIni/xMunIni` ou `cMunFim/xMunFim` de uma entrega (a UF é a do `ide`)."""

    municipio_ibge: str
    municipio: str


@dataclass(frozen=True, slots=True)
class DocumentoAnterior:
    """`det/infDocAnt`: CT-e anterior, prestação total (1) ou parcial (2) e as NF-e entregues na parcial."""

    chave: str
    tipo_prestacao: str
    nfes_parciais: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Entrega:
    """Um `det`: uma prestação (viagem) do simplificado, com os documentos dela."""

    inicio: Municipio
    fim: Municipio
    valor: Decimal
    valor_receber: Decimal
    valor_liquido: Decimal | None = None
    componentes: tuple[Componente, ...] = ()
    ibscbs: reforma.IbsCbs | None = None
    documentos_nfe: tuple[DocumentoNFe, ...] = ()
    documentos_anteriores: tuple[DocumentoAnterior, ...] = ()


@dataclass(frozen=True, slots=True)
class DadosCTeSimp:
    numero: int
    serie: int
    chave: str
    #: `tpAmb`: "1" produção, "2" homologação. Obrigatório, sem padrão.
    ambiente: str
    tipo_cte: str
    cfop: str
    natureza_operacao: str
    data_emissao: datetime
    modal: str
    tipo_servico: str
    uf_inicio: str
    uf_fim: str
    #: `retira`: 0 sim, 1 não.
    retira: str
    ind_ie_tomador: str
    papel_tomador: PapelTomador
    emitente: Emitente
    tomador: Pessoa
    carga: Carga
    entregas: tuple[Entrega, ...]
    valor_total: Decimal
    valor_receber: Decimal
    icms: Icms
    detalhe_retira: str | None = None
    valor_liquido: Decimal | None = None
    icms_uf_fim: IcmsUFFim | None = None
    valor_total_tributos: Decimal | None = None
    informacoes_fisco: str | None = None
    valor_total_dfe: Decimal | None = None
    #: RNTRC do modal rodoviário (01); os modais 02 e 03 levam `modal_dados`.
    rntrc: str | None = None
    modal_dados: modais.Aereo | modais.Aquaviario | None = None
    #: `infCteSub`: só no `tpCTe` 6.
    substituicao: Substituicao | None = None
    caracteristica_transporte: str | None = None
    caracteristica_servico: str | None = None
    observacoes: str | None = None
    observacoes_contribuinte: tuple[Observacao, ...] = ()
    observacoes_fisco: tuple[Observacao, ...] = ()
    autorizados_xml: tuple[str, ...] = ()
    #: `infRespTec` do tenant, só com o contato: o CSRT do CT-e é "implementação futura" (NT 2024.002 §3, itens
    #: 228 e 229; MOC CT-e 4.00 Anexo I, regra 868).
    responsavel_tecnico: ResponsavelTecnico | None = None
    formato_impressao: str = "1"
    tipo_emissao: str = "1"
    sign_qrcode: str | None = None
    dh_cont: datetime | None = None
    justificativa: str | None = None


# ---------------------------------------------------------------------------
# Regras locais (NT 2024.002 §2.3, grupo G)
# ---------------------------------------------------------------------------


def _item(numero: int) -> str:
    return f"[nItem: {numero}]"


def _conferir_existe(codigo: str, uf: str, *, regra: str, papel: str) -> None:
    """Município na Tabela de Municípios do IBGE (`data/ibge_municipios.json`): 713, 536, 537, 541, 542."""
    if uf != UF_EXTERIOR and municipio_ibge(codigo) is None:
        raise ValueError(
            f"rejeição {regra}: município {codigo} inexistente na tabela do IBGE ({papel})"
        )


def _meses(chave: str) -> int:
    """Ano e mês (`AAMM`, posições 3 a 6) da chave em meses corridos."""
    return (2000 + int(chave[2:4])) * 12 + int(chave[4:6])


def _conferir_antiga(chave: str, emissao: datetime, *, regra: str, item: int) -> None:
    """943/945/950: chave mais de 6 meses antes da autorização. A emissão vem antes da autorização, então o que é
    antigo para ela é antigo para o autorizador: a conferência local não recusa nada que ele aceitaria."""
    if _meses(chave) < emissao.year * 12 + emissao.month - MESES_DA_CHAVE:
        raise ValueError(
            f"rejeição {regra}: chave de acesso muito antiga (mais de 6 meses antes da emissão) "
            f"[chave: {chave}] {_item(item)}"
        )


def _emissao(dados: DadosCTeSimp) -> datetime:
    """Emissão com fuso: sem fuso é a hora de Brasília, como o `dhEmi` (`app.core.fiscal.dh_emi`)."""
    emissao = dados.data_emissao
    return emissao if emissao.tzinfo is not None else emissao.replace(tzinfo=FUSO_BRASILIA)


def _validar_tipo(dados: DadosCTeSimp) -> None:
    """`tpCTe` 5 e 6: G009 (940), G048 (503), G049 (505), G050 (847) e 510."""
    tipo = dados.tipo_cte
    if tipo not in (TIPO_SIMPLIFICADO, TIPO_SUBSTITUICAO):
        raise ValueError(f"tipo do CT-e Simplificado (tpCTe) {tipo!r} inválido: 5 ou 6")
    if tipo == TIPO_SIMPLIFICADO:
        if dados.substituicao is not None:
            raise ValueError(
                "substituicao (infCteSub) só no tpCTe 6 (substituição do simplificado)"
            )
        return
    if dados.tipo_emissao in EMISSAO_SVC:
        raise ValueError(f"{NT}, rejeição 940: a SVC só aceita o tipo de CT-e 5 (simplificado)")
    if dados.tipo_emissao != "1":
        raise ValueError(
            f"{NT}, rejeição 503: CT-e substituto deve ter tipo de emissão normal (tpEmis 1)"
        )
    substituicao = dados.substituicao
    if substituicao is None:
        raise ValueError(
            f"{NT}, rejeição 505: grupo de substituição (substituicao) não informado para o tpCTe 6"
        )
    conferir_chaves((substituicao.chave,), modelo="57", duplicada="847", invalida="847")
    if ChaveAcesso.parse(substituicao.chave).cnpj != dados.emitente.cnpj:
        raise ValueError(
            f"{NT}, rejeição 510: CNPJ do emitente do CT-e substituto deve ser igual ao do substituído"
        )


def _validar_tomador(dados: DadosCTeSimp) -> None:
    """G003 (938), G013 a G015 (481, 482, 617), G083 a G086 (444, 445, 447, 536) e G092 (251)."""
    tomador = dados.tomador
    if dados.ambiente == tp_amb(AmbienteFiscal.HOMOLOGACAO) and tomador.nome != NOME_HOMOLOGACAO:
        raise ValueError(
            f"{NT}, rejeição 938: em homologação a razão social do tomador deve ser {NOME_HOMOLOGACAO!r}"
        )
    if (tomador.cnpj is None) == (tomador.cpf is None):
        raise ValueError("tomador exige exatamente um documento: CNPJ ou CPF")
    if tomador.cnpj is not None and not cnpj_valido(tomador.cnpj):
        raise ValueError(f"{NT}, rejeição 444: CNPJ do tomador inválido")
    conferir_cnpj_vigente(tomador.cnpj, ambiente=dados.ambiente, emissao=dados.data_emissao)
    if tomador.cpf is not None and not cpf_valido(tomador.cpf):
        raise ValueError(f"{NT}, rejeição 445: CPF do tomador inválido")
    if tomador.nome_fantasia is not None:
        raise ValueError("o tomador do CT-e Simplificado não tem nome fantasia (xFant) no leiaute")
    endereco = tomador.endereco
    conferir_municipio(endereco.municipio_ibge, endereco.uf, regra="447", papel="tomador")
    _conferir_existe(endereco.municipio_ibge, endereco.uf, regra="536", papel="tomador")
    if dados.ind_ie_tomador == "1" and (not tomador.ie or tomador.ie == ISENTO):
        raise ValueError(
            f"{NT}, rejeição 481: IE deve ser informada para tomador contribuinte (indIEToma 1)"
        )
    if dados.ind_ie_tomador == "2":
        if tomador.ie != ISENTO:
            raise ValueError(
                f"{NT}, rejeição 482: IE do tomador isento de inscrição (indIEToma 2) deve ser ISENTO"
            )
        if endereco.uf in UFS_SEM_TOMADOR_ISENTO:
            raise ValueError(
                f"{NT}, rejeição 617: UF do tomador ({endereco.uf}) não aceita contribuinte isento de inscrição"
            )
    if tomador.inscricao_suframa is not None and not (
        endereco.uf in UFS_SUFRAMA
        or (endereco.uf == "AP" and endereco.municipio_ibge in MUNICIPIOS_SUFRAMA_AP)
    ):
        raise ValueError(f"{NT}, rejeição 251: UF/município do tomador não pertence à SUFRAMA")


def _validar_documentos(dados: DadosCTeSimp, emissao: datetime) -> None:
    """Documentos de cada entrega: G016/G017 (941/942), G019 a G021 (527, 843, 943), G025 a G028 (543, 944, 844,
    945) e G033 a G037 (946 a 950). As duplicidades valem para o CT-e inteiro, "independente do item"."""
    nfes: list[str] = []
    anteriores: list[str] = []
    parciais: list[str] = []
    tomador = dados.tomador
    for numero, entrega in enumerate(dados.entregas, start=1):
        if entrega.documentos_nfe and entrega.documentos_anteriores:
            raise ValueError(
                f"a entrega leva NF-e (infNFe) ou documentos anteriores (infDocAnt), não os dois {_item(numero)}"
            )
        if dados.tipo_servico == SERVICO_NORMAL and not entrega.documentos_nfe:
            raise ValueError(
                f"{NT}, rejeição 941: o grupo de NF-e (infNFe) deve ser informado para tipo de serviço normal "
                f"{_item(numero)}"
            )
        if (
            dados.tipo_servico in SERVICOS_COM_DOCUMENTO_ANTERIOR
            and not entrega.documentos_anteriores
        ):
            raise ValueError(
                f"{NT}, rejeição 942: os documentos anteriores (infDocAnt) devem ser informados para "
                f"subcontratação e redespacho {_item(numero)}"
            )
        for documento in entrega.documentos_nfe:
            conferir_chaves((documento.chave,), modelo="55", duplicada="527", invalida="843")
            if documento.chave in nfes:
                raise ValueError(
                    f"{NT}, rejeição 527: NF-e duplicada no CT-e [chNFe: {documento.chave}] {_item(numero)}"
                )
            _conferir_antiga(documento.chave, emissao, regra="943", item=numero)
            nfes.append(documento.chave)
        for anterior in entrega.documentos_anteriores:
            conferir_chaves((anterior.chave,), modelo="57", duplicada="543", invalida="844")
            if anterior.chave in anteriores:
                raise ValueError(
                    f"{NT}, rejeição 543: chave de CT-e duplicada em documentos anteriores "
                    f"[chCTe: {anterior.chave}] {_item(numero)}"
                )
            emissor = anterior.chave[6:20]
            if (tomador.cnpj is not None and not mesma_raiz(emissor, tomador.cnpj)) or (
                tomador.cpf is not None and emissor != tomador.cpf.rjust(14, "0")
            ):
                raise ValueError(
                    f"{NT}, rejeição 944: CPF/CNPJ base do tomador deve ser igual ao do emitente dos CT-e "
                    f"relacionados [chCTe: {anterior.chave}] {_item(numero)}"
                )
            _conferir_antiga(anterior.chave, emissao, regra="945", item=numero)
            anteriores.append(anterior.chave)
            if anterior.tipo_prestacao == PRESTACAO_PARCIAL and not anterior.nfes_parciais:
                raise ValueError(
                    f"{NT}, rejeição 946: prestação parcial exige as NF-e entregues (infNFeTranspParcial) "
                    f"{_item(numero)}"
                )
            if anterior.tipo_prestacao == PRESTACAO_TOTAL and anterior.nfes_parciais:
                raise ValueError(
                    f"{NT}, rejeição 947: prestação total não permite relacionar NF-e de prestação parcial "
                    f"{_item(numero)}"
                )
            for chave in anterior.nfes_parciais:
                conferir_chaves((chave,), modelo="55", duplicada="948", invalida="949")
                if chave in parciais:
                    raise ValueError(
                        f"{NT}, rejeição 948: NF-e duplicada na prestação parcial [chNFe: {chave}] "
                        f"{_item(numero)}"
                    )
                _conferir_antiga(chave, emissao, regra="950", item=numero)
                parciais.append(chave)


def _validar_municipios(dados: DadosCTeSimp) -> None:
    """Emitente (712, 713) e início e término de cada entrega na UF do `ide` (456, 541, 414, 542)."""
    endereco = dados.emitente.endereco
    conferir_municipio(endereco.municipio_ibge, endereco.uf, regra="712", papel="emitente")
    _conferir_existe(endereco.municipio_ibge, endereco.uf, regra="713", papel="emitente")
    for numero, entrega in enumerate(dados.entregas, start=1):
        for local, uf, regra_uf, regra_existe, papel in (
            (entrega.inicio, dados.uf_inicio, "456", "541", "início"),
            (entrega.fim, dados.uf_fim, "414", "542", "término"),
        ):
            rotulo = f"{papel} da prestação {_item(numero)}"
            conferir_municipio(local.municipio_ibge, uf, regra=regra_uf, papel=rotulo)
            _conferir_existe(local.municipio_ibge, uf, regra=regra_existe, papel=rotulo)


def _validar_modal(dados: DadosCTeSimp) -> None:
    if dados.modal not in MODAIS:
        raise ValueError(
            f"modal {dados.modal!r} inválido no CT-e Simplificado: 01 rodoviário, 02 aéreo, 03 aquaviário"
        )
    if dados.carga.valor is None:
        raise ValueError(
            "valor da carga (infCarga/vCarga) é obrigatório no CT-e Simplificado (XSD)"
        )
    if dados.modal == modais.MODAL_RODOVIARIO:
        if dados.modal_dados is not None:
            raise ValueError("modal 01 (rodoviário) leva só o rntrc: retire modal_dados")
        if not dados.rntrc:
            raise ValueError("CT-e Simplificado rodoviário exige RNTRC do emitente")
        return
    if dados.rntrc:
        raise ValueError(f"rntrc é do modal rodoviário (01): retire do modal {dados.modal}")
    grupo = modais.TAGS[dados.modal]
    if dados.modal_dados is None or modais.MODAL_DO_DADO[type(dados.modal_dados)] != dados.modal:
        raise ValueError(f"modal {dados.modal} exige o grupo {grupo} (infModal/{grupo}) do pedido")


def totais_ibscbs(entregas: tuple[Entrega, ...]) -> reforma.TotaisIbsCbs | None:
    """`total/IBSCBSTot` pela soma dos itens (NT 2026.004 §8; NT 2026.005 §7); `None` sem IBS/CBS nos itens (348)."""
    tributos = [entrega.ibscbs for entrega in entregas if entrega.ibscbs is not None]
    if not tributos:
        return None
    return reforma.TotaisIbsCbs.somar(tributos)


def _validar_valores(dados: DadosCTeSimp, emissao: datetime) -> None:
    """G041 (650), G042 (675), G043 (531), 1054 e o IBS/CBS por item (NT 2026.004 §8)."""
    if dados.valor_total > LIMITE_VALOR_PRESTACAO:
        raise ValueError(
            f"{NT}, rejeição 650: valor total do serviço superior ao limite de R$ 9.999.999,99"
        )
    validar_icms(dados.icms)
    if dados.icms_uf_fim is not None and (
        dados.uf_inicio == dados.uf_fim or dados.ind_ie_tomador != "9"
    ):
        raise ValueError(
            "ICMSUFFim (partilha com a UF de término) só na prestação interestadual a tomador não contribuinte "
            f"(indIEToma 9): {NT} §3, item 208"
        )
    if dados.valor_liquido is not None:
        soma = sum((e.valor_liquido or Decimal(0) for e in dados.entregas), Decimal(0))
        if dados.valor_liquido != soma:
            raise ValueError(
                f"NT CT-e 2026.004 v1.02 §2, rejeição 1054: vTPrestLiq ({dados.valor_liquido}) difere da soma do "
                f"vPrestLiq dos itens ({soma})"
            )
    emitente = dados.emitente
    tomador = dados.tomador.cnpj or dados.tomador.cpf
    for numero, entrega in enumerate(dados.entregas, start=1):
        tributos = entrega.ibscbs
        if tributos is None:
            continue
        try:
            reforma.validar_regime(tributos, crt=emitente.crt, regime=emitente.regime_ibscbs)
            reforma.validar(
                tributos,
                emissao=emissao.date(),
                homologacao=dados.ambiente == tp_amb(AmbienteFiscal.HOMOLOGACAO),
            )
        except ValueError as exc:
            raise ValueError(f"{exc} {_item(numero)}") from exc
        if tributos.doacao and emitente.cnpj == tomador:
            raise ValueError(
                "NT CT-e 2026.004 §3, rejeição 1055: doação com CNPJ/CPF do emitente igual ao do tomador "
                f"{_item(numero)}"
            )
    totais = totais_ibscbs(dados.entregas)
    if totais is None:
        # Sem IBS/CBS nos itens, só as combinações de CRT e regime (NT 2026.005 §4, 1090 a 1092).
        reforma.validar_regime(None, crt=emitente.crt, regime=emitente.regime_ibscbs)
    elif dados.valor_total_dfe is None:
        raise ValueError(
            f"{reforma.NT} §7, rejeição 360: vTotDFe (valor_total_dfe) é obrigatório com IBS/CBS nos itens"
        )
    if dados.valor_total_dfe is not None:
        # NT 2025.001 §7 e NT 2026.004 §4: em 2026 o total do DF-e é o vTPrest; a partir de 2027 soma IBS e CBS.
        esperado = dados.valor_total
        if totais is not None and emissao.year >= 2027:
            esperado += totais.valor_ibs + totais.cbs.valor
        if dados.valor_total_dfe != esperado:
            raise ValueError(
                f"rejeição 365: vTotDFe ({dados.valor_total_dfe}) difere de vTPrest + IBS + CBS ({esperado})"
            )
    teto = dados.valor_total_dfe if dados.valor_total_dfe is not None else dados.valor_total
    if dados.valor_receber > teto:
        raise ValueError(
            f"{NT}, rejeição 531: valor total a receber (vTRec) deve ser menor ou igual ao valor da prestação "
            "(ou ao vTotDFe, NT 2026.004)"
        )


def validar_regras(dados: DadosCTeSimp) -> ChaveAcesso:
    """Aplica as regras locais e devolve a chave interpretada. Levanta `ValueError` com a rejeição."""
    if dados.ambiente not in AMBIENTES:
        raise ValueError(
            f"ambiente do CT-e precisa ser '1' ou '2' (1 produção, 2 homologação): {dados.ambiente!r}"
        )
    # G005 (247), G010 (732), G011/G012 (227, 253) e a forma de emissão; G006/G007 pela NT 2026.004 §6.
    chave = conferir_chave(
        dados.chave,
        tipo_emissao=dados.tipo_emissao,
        serie=dados.serie,
        numero=dados.numero,
        cnpj=dados.emitente.cnpj,
        uf=dados.emitente.endereco.uf,
        ambiente=dados.ambiente,
        emissao=dados.data_emissao,
    )
    conferir_dhcont_xjust(
        tipo_emissao=dados.tipo_emissao,
        dh_cont=dados.dh_cont,
        justificativa=dados.justificativa,
        emissao=dados.data_emissao,
    )
    if dados.serie in SERIES_RESERVADAS:
        raise ValueError(f"{NT}, rejeição 670: série 890-899 é reservada")
    if not cnpj_valido(dados.emitente.cnpj):
        raise ValueError(f"{NT}, rejeição 207: CNPJ do emitente inválido")
    if not dados.entregas or len(dados.entregas) > LIMITE_ENTREGAS:
        raise ValueError(f"o CT-e Simplificado tem de 1 a {LIMITE_ENTREGAS} entregas (det/nItem)")
    if dados.tipo_servico not in (SERVICO_NORMAL, *SERVICOS_COM_DOCUMENTO_ANTERIOR):
        raise ValueError(
            f"tipo de serviço (tpServ) inválido no CT-e Simplificado: {dados.tipo_servico!r}"
        )
    _validar_tipo(dados)
    _validar_modal(dados)
    emissao = _emissao(dados)
    _validar_municipios(dados)
    conferir_cfop(
        dados.cfop,
        uf_inicio=dados.uf_inicio,
        uf_fim=dados.uf_fim,
        uf_emitente=dados.emitente.endereco.uf,
        regra_uf_diversa_indevida="954",
    )
    _validar_tomador(dados)
    _validar_documentos(dados, emissao)
    _validar_valores(dados, emissao)
    conferir_autorizados(
        dados.autorizados_xml,
        atores={dados.tomador.cnpj or dados.tomador.cpf or ""},
        ambiente=dados.ambiente,
        emissao=dados.data_emissao,
    )
    responsavel = dados.responsavel_tecnico
    if responsavel is not None:
        if not cnpj_valido(responsavel.cnpj):
            raise ValueError(
                f"{NT}, rejeição 836: CNPJ do responsável técnico inválido (PUT /v1/me/responsavel-tecnico)"
            )
        if not (responsavel.fone.isdigit() and 7 <= len(responsavel.fone) <= 12):
            # O cadastro aceita o telefone da NF-e (6 a 14 dígitos); o `infRespTec` do CT-e só 7 a 12 (§3, item 226).
            raise ValueError(
                f"{NT} §3, item 226: o telefone do responsável técnico no CT-e tem de 7 a 12 dígitos "
                f"(cadastrado: {len(responsavel.fone)}); ajuste em PUT /v1/me/responsavel-tecnico"
            )
    return chave


# ---------------------------------------------------------------------------
# Montagem do XML (ordem do `TCTeSimp`)
# ---------------------------------------------------------------------------


def _ide(inf: etree._Element, dados: DadosCTeSimp, chave: ChaveAcesso) -> None:
    ide = sub(inf, "ide")
    sub(ide, "cUF", chave.c_uf)
    sub(ide, "cCT", chave.c_nf)
    sub(ide, "CFOP", dados.cfop)
    sub(ide, "natOp", dados.natureza_operacao)
    sub(ide, "mod", "57")
    sub(ide, "serie", dados.serie)
    sub(ide, "nCT", dados.numero)
    sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    sub(ide, "tpImp", dados.formato_impressao)
    sub(ide, "tpEmis", dados.tipo_emissao)
    sub(ide, "cDV", chave.dv)
    sub(ide, "tpAmb", dados.ambiente)
    sub(ide, "tpCTe", dados.tipo_cte)
    sub(ide, "procEmi", "0")
    sub(ide, "verProc", "open-notas-br")
    # Município de envio = o do emitente (de onde o documento é transmitido), como no CT-e e no CT-e OS.
    sub(ide, "cMunEnv", dados.emitente.endereco.municipio_ibge)
    sub(ide, "xMunEnv", dados.emitente.endereco.municipio)
    sub(ide, "UFEnv", dados.emitente.endereco.uf)
    sub(ide, "modal", dados.modal)
    sub(ide, "tpServ", dados.tipo_servico)
    sub(ide, "UFIni", dados.uf_inicio)
    sub(ide, "UFFim", dados.uf_fim)
    sub(ide, "retira", dados.retira)
    opcional(ide, "xDetRetira", dados.detalhe_retira)
    if dados.dh_cont is not None:
        sub(ide, "dhCont", dh_emi(dados.dh_cont))
        sub(ide, "xJust", dados.justificativa)


def _compl(inf: etree._Element, dados: DadosCTeSimp) -> None:
    if (
        dados.caracteristica_transporte is None
        and dados.caracteristica_servico is None
        and dados.observacoes is None
        and not (dados.observacoes_contribuinte or dados.observacoes_fisco)
    ):
        return
    compl = sub(inf, "compl")
    opcional(compl, "xCaracAd", dados.caracteristica_transporte)
    opcional(compl, "xCaracSer", dados.caracteristica_servico)
    opcional(compl, "xObs", dados.observacoes)
    for tag, observacoes in (
        ("ObsCont", dados.observacoes_contribuinte),
        ("ObsFisco", dados.observacoes_fisco),
    ):
        for obs in observacoes:
            el = sub(compl, tag)
            el.set("xCampo", obs.campo)
            sub(el, "xTexto", obs.texto)


def _emitente(inf: etree._Element, emitente: Emitente) -> None:
    emit = sub(inf, "emit")
    sub(emit, "CNPJ", emitente.cnpj)
    sub(emit, "IE", emitente.ie)
    opcional(emit, "IEST", emitente.ie_st)
    sub(emit, "xNome", emitente.nome)
    opcional(emit, "xFant", emitente.nome_fantasia)
    ender = endereco_xml(emit, "enderEmit", emitente.endereco)
    opcional(ender, "fone", emitente.fone)
    sub(emit, "CRT", emitente.crt)
    opcional(emit, "tpRegimeIBSCBS", emitente.regime_ibscbs)


def _tomador(inf: etree._Element, dados: DadosCTeSimp) -> None:
    tomador = dados.tomador
    toma = sub(inf, "toma")
    sub(toma, "toma", dados.papel_tomador.value)
    sub(toma, "indIEToma", dados.ind_ie_tomador)
    opcional(toma, "CNPJ", tomador.cnpj)
    opcional(toma, "CPF", tomador.cpf)
    opcional(toma, "IE", tomador.ie)
    sub(toma, "xNome", tomador.nome)
    opcional(toma, "ISUF", tomador.inscricao_suframa)
    opcional(toma, "fone", tomador.fone)
    endereco_xml(toma, "enderToma", tomador.endereco)
    opcional(toma, "email", tomador.email)


def _carga(inf: etree._Element, carga: Carga) -> None:
    el = sub(inf, "infCarga")
    # `_validar_modal` garantiu o `vCarga`, obrigatório no `TCTeSimp`.
    sub(el, "vCarga", dinheiro(cast(Decimal, carga.valor), "infCarga/vCarga"))
    sub(el, "proPred", carga.produto_predominante)
    opcional(el, "xOutCat", carga.outras_caracteristicas)
    for quantidade in carga.quantidades:
        inf_q = sub(el, "infQ")
        sub(inf_q, "cUnid", quantidade.unidade)
        sub(inf_q, "tpMed", quantidade.tipo_medida)
        sub(inf_q, "qCarga", decimal_formatado(quantidade.quantidade, 4, campo="infQ/qCarga"))
    opcional(el, "vCargaAverb", dinheiro_opcional(carga.valor_averbacao, "vCargaAverb"))


def _entregas(inf: etree._Element, dados: DadosCTeSimp) -> None:
    for numero, entrega in enumerate(dados.entregas, start=1):
        det = sub(inf, "det")
        det.set("nItem", str(numero))
        sub(det, "cMunIni", entrega.inicio.municipio_ibge)
        sub(det, "xMunIni", entrega.inicio.municipio)
        sub(det, "cMunFim", entrega.fim.municipio_ibge)
        sub(det, "xMunFim", entrega.fim.municipio)
        sub(det, "vPrest", dinheiro(entrega.valor, "det/vPrest"))
        opcional(det, "vPrestLiq", dinheiro_opcional(entrega.valor_liquido, "det/vPrestLiq"))
        sub(det, "vRec", dinheiro(entrega.valor_receber, "det/vRec"))
        for componente in entrega.componentes:
            comp = sub(det, "Comp")
            sub(comp, "xNome", componente.nome)
            sub(comp, "vComp", dinheiro(componente.valor, "det/Comp/vComp"))
        if entrega.ibscbs is not None:
            reforma.xml(det, entrega.ibscbs)
        for documento in entrega.documentos_nfe:
            el = sub(det, "infNFe")
            sub(el, "chNFe", documento.chave)
            opcional(el, "PIN", documento.pin_suframa)
            opcional(
                el,
                "dPrev",
                None if documento.data_prevista is None else documento.data_prevista.isoformat(),
            )
        for anterior in entrega.documentos_anteriores:
            el = sub(det, "infDocAnt")
            sub(el, "chCTe", anterior.chave)
            sub(el, "tpPrest", anterior.tipo_prestacao)
            for chave in anterior.nfes_parciais:
                sub(sub(el, "infNFeTranspParcial"), "chNFe", chave)


def _modal(inf: etree._Element, dados: DadosCTeSimp) -> None:
    inf_modal = sub(inf, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    # O `ide/modal` decide o grupo (uma fonte só, como no CT-e): `_validar_modal` garantiu RNTRC e nada de
    # `modal_dados` no rodoviário, e o grupo do próprio modal nos demais.
    if dados.modal == modais.MODAL_RODOVIARIO:
        sub(sub(inf_modal, "rodo"), "RNTRC", dados.rntrc)
    else:
        modais.montar(inf_modal, cast(modais.Aereo | modais.Aquaviario, dados.modal_dados))


def _impostos_e_totais(inf: etree._Element, dados: DadosCTeSimp) -> None:
    imp = sub(inf, "imp")
    icms_xml(imp, dados.icms)
    opcional(imp, "vTotTrib", dinheiro_opcional(dados.valor_total_tributos, "vTotTrib"))
    opcional(imp, "infAdFisco", dados.informacoes_fisco)
    if dados.icms_uf_fim is not None:
        dados.icms_uf_fim.xml(imp)
    total = sub(inf, "total")
    sub(total, "vTPrest", dinheiro(dados.valor_total, "total/vTPrest"))
    opcional(total, "vTPrestLiq", dinheiro_opcional(dados.valor_liquido, "total/vTPrestLiq"))
    sub(total, "vTRec", dinheiro(dados.valor_receber, "total/vTRec"))
    totais = totais_ibscbs(dados.entregas)
    if totais is not None:
        totais.xml(total)
    opcional(total, "vTotDFe", dinheiro_opcional(dados.valor_total_dfe, "total/vTotDFe"))


def gerar(dados: DadosCTeSimp) -> etree._Element:
    """Monta o `CTeSimp` **sem** assinatura. O XSD exige `Signature`: use `gerar_assinado` para o documento."""
    chave = validar_regras(dados)

    cte = etree.Element(f"{{{NS}}}CTeSimp", nsmap={None: NS})
    inf = sub(cte, "infCte")
    inf.set("Id", f"CTe{dados.chave}")
    inf.set("versao", VERSAO)

    _ide(inf, dados, chave)
    _compl(inf, dados)
    _emitente(inf, dados.emitente)
    _tomador(inf, dados)
    _carga(inf, dados.carga)
    _entregas(inf, dados)
    _modal(inf, dados)
    if dados.substituicao is not None:
        sub_el = sub(inf, "infCteSub")
        sub(sub_el, "chCte", dados.substituicao.chave)
        if dados.substituicao.altera_tomador:
            sub(sub_el, "indAlteraToma", "1")
    _impostos_e_totais(inf, dados)
    for documento in dados.autorizados_xml:
        sub(sub(inf, "autXML"), "CNPJ" if len(documento) == 14 else "CPF", documento)
    responsavel = dados.responsavel_tecnico
    if responsavel is not None:
        resp = sub(inf, "infRespTec")
        for tag, valor in responsavel.campos_sem_csrt().items():
            sub(resp, tag, valor)

    # G117 (850): `infCTeSupl` depois de `infCte` e antes da assinatura; G118/G119 (851, 852) e G120/G121 (853,
    # 854; NT 2026.004 §6, G215): URL do autorizador, chave e `sign` só no off-line, como no CT-e.
    sub(
        sub(cte, "infCTeSupl"),
        "qrCodCTe",
        qrcode.montar(
            chave=dados.chave,
            ambiente=dados.ambiente,
            uf=dados.emitente.endereco.uf,
            sign=dados.sign_qrcode,
        ),
    )
    return cte


def gerar_assinado(dados: DadosCTeSimp, certificado) -> bytes:
    """Gera, assina e **valida** (documento e modal). É o caminho que deve ser usado em produção."""
    from app.nfe.assinatura import assinar_nfe

    if dados.tipo_emissao == EMISSAO_OFFLINE:
        # O `sign` é do mesmo certificado que assina o CT-e (MOC CT-e 4.00 §9.2.2).
        dados = replace(dados, sign_qrcode=assinar_chave(dados.chave, certificado))
    raiz = gerar(dados)
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    assinado = assinar_nfe(xml, certificado)
    validar(assinado)
    return assinado


__all__ = [
    "AMBIENTES",
    "MODAIS",
    "NOME_HOMOLOGACAO",
    "DadosCTeSimp",
    "DocumentoAnterior",
    "Entrega",
    "Municipio",
    "gerar",
    "gerar_assinado",
    "totais_ibscbs",
    "validar_regras",
]
