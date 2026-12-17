"""Modal rodoviário do MDF-e 3.00 (`infModal/rodo`): dados, regras do MOC conferíveis sem o autorizador e XML.

Fontes, e só elas:

- `src/notasbr/schemas/mdfe-3.00/mdfeModalRodoviario_v3.00.xsd` — ordem, cardinalidade e escolhas de cada grupo
  (`infANTT`, `veicTracao`, `veicReboque`, `codAgPorto`, `lacRodo`). `montar()` segue a `xs:sequence` à risca.
- MOC MDF-e 3.00b, Anexo I (`sources/oficiais/insumos-2026-12-03/mdfe/manuais/`
  `MOC-MDFe-Anexo-I-Leiaute-e-Regras-Validao-v3.00b.pdf`), regras de validação do modal rodoviário que dá para
  conferir sem a base do autorizador nem a da ANTT: F52 a F66 (pagamento, proprietário e contratante), F89 (placa
  no formato nacional), F95 a F104 (vale-pedágio, condutor, CIOT, contratante e proprietário) e F108 (RNTRC na
  operação interestadual). Cada recusa cita a regra e o código de rejeição do MOC.
- NT MDF-e 2024.001 v1.02 (`.../mdfe/notas-tecnicas/MDFe-Nota-Tecnica-2024-001-v1.02.pdf`): F89c (cavalo mecânico
  sem reboque, rejeição 523).

Nada aqui tem valor padrão fiscal: placa, condutor, tara, tipo de rodado e de carroceria e RNTRC vêm do pedido. O que
é opcional no leiaute é `None`/tupla vazia e simplesmente não sai no XML.

O tipo de emitente vem do pedido (`app.mdfe.documento`). As regras do pagamento (F52 a F63) valem com "regras de
prestador" (`documento.exige_regras_de_prestador`: `tpEmit` 1 ou 3, ou 2 com `tpTransp`); o RNTRC da operação
interestadual (F108), só com `tpEmit` 1 ou 3, como o MOC escreve. As demais regras do modal valem para qualquer
emitente ("Se modal rodoviário").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from lxml import etree

from app.core.erro_seguro import cnpj_recebido
from app.mdfe import ErroMDFe
from notasbr.cadastros import cnpj_valido, cpf_valido

#: F89: placa no formato nacional (antigo e Mercosul), exigida quando nem o carregamento nem a descarga são no
#: exterior. Expressão regular copiada do MOC.
PLACA_NACIONAL = re.compile(r"[A-Z]{3}[0-9][0-9A-Z][0-9]{2}")
#: F58 e F62: o autorizador tolera R$ 0,01 a mais ou a menos nas somas do pagamento.
TOLERANCIA = Decimal("0.01")
UF_EXTERIOR = "EX"
#: `tpRod` 03: cavalo mecânico, que não anda sem reboque (F89c).
CAVALO_MECANICO = "03"
#: `tpEmit` sujeitos ao F108: prestador de serviço de transporte e prestador que emitirá CT-e globalizado.
EMITENTES_COM_RNTRC = ("1", "3")


@dataclass(frozen=True, slots=True)
class Condutor:
    nome: str
    cpf: str


@dataclass(frozen=True, slots=True)
class Proprietario:
    """`prop`: proprietário ou possuidor, só quando o veículo não é do emitente. CPF **ou** CNPJ."""

    rntrc: str
    nome: str
    #: `tpProp`: 0 TAC agregado, 1 TAC independente, 2 outros.
    tipo: str
    cpf: str | None = None
    cnpj: str | None = None
    #: IE e UF andam juntas no leiaute (`xs:sequence minOccurs="0"`).
    ie: str | None = None
    uf: str | None = None


@dataclass(frozen=True, slots=True)
class VeiculoTracao:
    placa: str
    tara: int
    #: `tpRod`: 01 truck, 02 toco, 03 cavalo mecânico, 04 VAN, 05 utilitário, 06 outros.
    tipo_rodado: str
    #: `tpCar`: 00 não aplicável, 01 aberta, 02 fechada/baú, 03 granelera, 04 porta container, 05 sider.
    tipo_carroceria: str
    condutores: tuple[Condutor, ...]
    codigo_interno: str | None = None
    renavam: str | None = None
    capacidade_kg: int | None = None
    capacidade_m3: int | None = None
    proprietario: Proprietario | None = None
    uf: str | None = None


@dataclass(frozen=True, slots=True)
class Reboque:
    """`veicReboque`: no reboque a capacidade em kg é obrigatória e não há condutor nem tipo de rodado."""

    placa: str
    tara: int
    capacidade_kg: int
    tipo_carroceria: str
    codigo_interno: str | None = None
    renavam: str | None = None
    capacidade_m3: int | None = None
    proprietario: Proprietario | None = None
    uf: str | None = None


@dataclass(frozen=True, slots=True)
class Ciot:
    """`infCIOT`: responsável pela geração do CIOT (CPF **ou** CNPJ) e, se houver, o código."""

    codigo: str | None = None
    cpf: str | None = None
    cnpj: str | None = None


@dataclass(frozen=True, slots=True)
class DispositivoValePedagio:
    cnpj_fornecedor: str
    valor: Decimal
    #: Responsável pelo pagamento, só quando não é o emitente: CNPJ **ou** CPF, ou nenhum.
    cnpj_pagador: str | None = None
    cpf_pagador: str | None = None
    numero_compra: str | None = None
    #: `tpValePed`: 01 TAG, 04 leitura de placa.
    tipo: str | None = None


@dataclass(frozen=True, slots=True)
class ValePedagio:
    dispositivos: tuple[DispositivoValePedagio, ...]
    #: `categCombVeic`; o MOC (F95) exige quando há vale-pedágio.
    categoria_combinacao: str | None = None


@dataclass(frozen=True, slots=True)
class Contrato:
    numero: str
    valor_global: Decimal


@dataclass(frozen=True, slots=True)
class Contratante:
    """`infContratante`: CPF, CNPJ **ou** identificador estrangeiro."""

    nome: str | None = None
    cpf: str | None = None
    cnpj: str | None = None
    id_estrangeiro: str | None = None
    contrato: Contrato | None = None


@dataclass(frozen=True, slots=True)
class ComponentePagamento:
    #: `tpComp`: 01 vale-pedágio, 02 impostos, taxas e contribuições, 03 despesas, 04 frete, 99 outros.
    tipo: str
    valor: Decimal
    descricao: str | None = None


@dataclass(frozen=True, slots=True)
class Parcela:
    numero: int
    vencimento: date
    valor: Decimal


@dataclass(frozen=True, slots=True)
class Pagamento:
    """`infPag`: responsável (CPF, CNPJ **ou** estrangeiro), componentes, forma e dados bancários.

    Dados bancários são uma escolha do leiaute: banco e agência, **ou** CNPJ da instituição de pagamento eletrônico
    do frete, **ou** chave PIX.
    """

    componentes: tuple[ComponentePagamento, ...]
    valor_contrato: Decimal
    #: `indPag`: 0 à vista, 1 a prazo.
    forma_pagamento: str
    nome: str | None = None
    cpf: str | None = None
    cnpj: str | None = None
    id_estrangeiro: str | None = None
    alto_desempenho: bool = False
    valor_adiantamento: Decimal | None = None
    antecipa_adiantamento: bool = False
    parcelas: tuple[Parcela, ...] = ()
    #: `tpAntecip`: 0 não permite, 1 permite, 2 permite mediante confirmação.
    tipo_antecipacao: str | None = None
    codigo_banco: str | None = None
    codigo_agencia: str | None = None
    cnpj_ipef: str | None = None
    pix: str | None = None


@dataclass(frozen=True, slots=True)
class InformacoesANTT:
    """`infANTT`: todo o grupo e cada filho são opcionais no XSD."""

    rntrc: str | None = None
    ciots: tuple[Ciot, ...] = ()
    vale_pedagio: ValePedagio | None = None
    contratantes: tuple[Contratante, ...] = ()
    pagamentos: tuple[Pagamento, ...] = ()


@dataclass(frozen=True, slots=True)
class ModalRodoviario:
    veiculo_tracao: VeiculoTracao
    antt: InformacoesANTT | None = None
    reboques: tuple[Reboque, ...] = ()
    codigo_agendamento_porto: str | None = None
    lacres: tuple[str, ...] = ()


# --------------------------------------------------------------------------------------------- regras do MOC


def _recusa(regra: str, rejeicao: str, mensagem: str) -> ErroMDFe:
    return ErroMDFe(
        f"rejeição {rejeicao}: {mensagem}",
        regra=f"MOC MDF-e 3.00b, Anexo I, regra {regra} (rejeição {rejeicao})",
    )


def _documento_invalido(quem: str, documento: str) -> str:
    """Mensagem de CPF/CNPJ inválido: diz o campo e a regra, nunca o valor (pode ser CPF de pessoa)."""
    return (
        f"CPF/CNPJ {quem} inválido: precisa ser CPF (11 dígitos) ou CNPJ (14) com dígito verificador "
        f"correto (recebido com {len(documento)} posições)"
    )


def _documento_valido(documento: str) -> bool:
    return cpf_valido(documento) if len(documento) == 11 else cnpj_valido(documento)


def _conferir_proprietario(
    proprietario: Proprietario | None, *, regra: str, rejeicao: str, veiculo: str
) -> None:
    if proprietario is None:
        return
    documento = proprietario.cpf or proprietario.cnpj or ""
    if not _documento_valido(documento):
        raise _recusa(
            regra, rejeicao, _documento_invalido(f"do proprietário do {veiculo}", documento)
        )


def conferir_pagamento(pagamento: Pagamento, *, data_emissao: date) -> None:
    documento = pagamento.cpf or pagamento.cnpj
    if documento is not None and not _documento_valido(documento):
        raise _recusa(
            "F56", "727", _documento_invalido("do responsável pelo pagamento do frete", documento)
        )
    if pagamento.cnpj_ipef is not None and not cnpj_valido(pagamento.cnpj_ipef):
        raise _recusa(
            "F57",
            "728",
            f"CNPJ da instituição de pagamento eletrônico inválido {cnpj_recebido(pagamento.cnpj_ipef)}",
        )
    componentes = sum((c.valor for c in pagamento.componentes), Decimal("0"))
    if abs(componentes - pagamento.valor_contrato) > TOLERANCIA:
        raise _recusa(
            "F58",
            "746",
            f"soma dos componentes ({componentes}) diferente do valor do contrato ({pagamento.valor_contrato})",
        )
    if pagamento.forma_pagamento == "0":
        if pagamento.parcelas:
            raise _recusa("F53", "729", "pagamento à vista não leva parcelas (infPrazo)")
        if pagamento.valor_adiantamento is not None:
            raise _recusa(
                "F63", "739", "pagamento à vista não leva valor de adiantamento (vAdiant)"
            )
        return
    if not pagamento.parcelas:
        raise _recusa("F52", "724", "pagamento a prazo exige as parcelas (infPrazo)")
    anterior: date | None = None
    for posicao, parcela in enumerate(pagamento.parcelas, start=1):
        if parcela.numero != posicao:
            raise _recusa(
                "F59",
                "735",
                f"parcelas numeradas em sequência a partir de 001 [nParcela:{parcela.numero:03d}]",
            )
        if parcela.vencimento < data_emissao:
            raise _recusa(
                "F60",
                "736",
                f"vencimento anterior à emissão do MDF-e [nParcela:{parcela.numero:03d}]",
            )
        if anterior is not None and parcela.vencimento < anterior:
            raise _recusa(
                "F61",
                "737",
                f"vencimento anterior ao da parcela anterior [nParcela:{parcela.numero:03d}]",
            )
        anterior = parcela.vencimento
    parcelado = sum((p.valor for p in pagamento.parcelas), Decimal("0"))
    total = parcelado + (pagamento.valor_adiantamento or Decimal("0"))
    if abs(total - pagamento.valor_contrato) > TOLERANCIA:
        raise _recusa(
            "F62",
            "738",
            f"parcelas mais adiantamento ({total}) diferente do valor do contrato ({pagamento.valor_contrato})",
        )


def _conferir_antt(antt: InformacoesANTT, *, data_emissao: date, regras_de_prestador: bool) -> None:
    for ciot in antt.ciots:
        documento = ciot.cpf or ciot.cnpj or ""
        if not _documento_valido(documento):
            raise _recusa(
                "F101", "716", _documento_invalido("do responsável pela geração do CIOT", documento)
            )
    vale = antt.vale_pedagio
    if vale is not None:
        if vale.categoria_combinacao is None:
            raise _recusa(
                "F95",
                "731",
                "vale-pedágio exige a categoria de combinação veicular (categCombVeic)",
            )
        for dispositivo in vale.dispositivos:
            if not cnpj_valido(dispositivo.cnpj_fornecedor):
                raise _recusa(
                    "F96",
                    "732",
                    f"CNPJ do fornecedor do vale-pedágio inválido {cnpj_recebido(dispositivo.cnpj_fornecedor)}",
                )
            pagador = dispositivo.cnpj_pagador or dispositivo.cpf_pagador
            if pagador is not None and not _documento_valido(pagador):
                raise _recusa(
                    "F98",
                    "734",
                    _documento_invalido("do responsável pelo pagamento do vale-pedágio", pagador),
                )
    vistos: set[str] = set()
    for indice, contratante in enumerate(antt.contratantes, start=1):
        documento_contratante = contratante.cpf or contratante.cnpj
        if documento_contratante is not None and not _documento_valido(documento_contratante):
            raise _recusa(
                "F102", "717", _documento_invalido("do contratante", documento_contratante)
            )
        identificacao = documento_contratante or contratante.id_estrangeiro or ""
        if identificacao in vistos:
            # Sem o identificador: pode ser CPF de pessoa. O número do contratante na lista basta para achar.
            raise _recusa(
                "F66", "742", f"contratante informado duplicado [Contratante nº {indice}]"
            )
        vistos.add(identificacao)
    if regras_de_prestador:
        # F52 a F63 só valem com "regras de prestador": no carga própria sem `tpTransp` o MOC não as aplica.
        for pagamento in antt.pagamentos:
            conferir_pagamento(pagamento, data_emissao=data_emissao)


def conferir(
    modal: ModalRodoviario,
    *,
    cnpj_emitente: str,
    uf_inicio: str,
    uf_fim: str,
    data_emissao: date,
    tipo_emitente: str,
    regras_de_prestador: bool,
) -> None:
    """Aplica as regras do MOC que não dependem do autorizador. Levanta `ErroMDFe` com a regra violada.

    Fica de fora o que só o autorizador ou a ANTT sabem: MDF-e não encerrado para a placa (611, 662), RNTRC
    existente, ativo e vinculado à placa (681 a 687), CIOT obrigatório para o RNTRC (684) e fornecedor do
    vale-pedágio na base da ANTT (733).
    """
    tracao = modal.veiculo_tracao
    if UF_EXTERIOR not in (uf_inicio, uf_fim):
        placas = [tracao.placa, *(reboque.placa for reboque in modal.reboques)]
        for placa in placas:
            if not PLACA_NACIONAL.fullmatch(placa):
                raise _recusa("F89", "646", f"placa fora do formato nacional: {placa}")
    if tracao.tipo_rodado == CAVALO_MECANICO and not modal.reboques:
        raise ErroMDFe(
            "rejeição 523: pelo menos um reboque deve ser colocado na composição em um transporte com cavalo "
            "mecânico (tpRod=03)",
            regra="NT MDF-e 2024.001 v1.02, regra F89c (rejeição 523)",
        )
    cpfs = [condutor.cpf for condutor in tracao.condutores]
    for cpf in cpfs:
        if not cpf_valido(cpf):
            raise _recusa(
                "F100",
                "645",
                f"CPF do condutor inválido: precisa ser um CPF com dígito verificador correto "
                f"(recebido com {len(cpf)} posições)",
            )
    if len(set(cpfs)) != len(cpfs):
        raise _recusa("F99", "577", "CPF de condutor repetido no veículo de tração")
    _conferir_proprietario(
        tracao.proprietario, regra="F103", rejeicao="718", veiculo="veículo de tração"
    )
    for reboque in modal.reboques:
        _conferir_proprietario(
            reboque.proprietario, regra="F104", rejeicao="719", veiculo="reboque"
        )

    antt = modal.antt
    if tracao.proprietario is not None:
        if tracao.proprietario.cnpj == cnpj_emitente:
            raise _recusa(
                "F64", "740", "o proprietário do veículo de tração deve ser diferente do emitente"
            )
        contratantes = antt.contratantes if antt is not None else ()
        if len(contratantes) != 1 or contratantes[0].cnpj != cnpj_emitente:
            raise _recusa(
                "F65",
                "741",
                "com proprietário do veículo informado, o único contratante deve ser o emitente do MDF-e",
            )
    if (
        tipo_emitente in EMITENTES_COM_RNTRC
        and uf_inicio != uf_fim
        and (antt is None or antt.rntrc is None)
    ):
        raise _recusa(
            "F108", "688", "operação interestadual exige o RNTRC do emitente (infANTT/RNTRC)"
        )
    if antt is not None:
        _conferir_antt(antt, data_emissao=data_emissao, regras_de_prestador=regras_de_prestador)


# --------------------------------------------------------------------------------------------- XML


def _sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, tag)
    if texto is not None:
        el.text = str(texto)
    return el


def _opcional(pai: etree._Element, tag: str, valor: object | None) -> None:
    if valor is not None:
        _sub(pai, tag, valor)


def _dinheiro(valor: Decimal) -> str:
    return f"{valor:.2f}"


def _identificacao(
    pai: etree._Element,
    *,
    cpf: str | None,
    cnpj: str | None,
    id_estrangeiro: str | None = None,
) -> None:
    """A escolha CPF | CNPJ | idEstrangeiro do leiaute. A borda garante que só um veio."""
    if cpf is not None:
        _sub(pai, "CPF", cpf)
    elif cnpj is not None:
        _sub(pai, "CNPJ", cnpj)
    else:
        _opcional(pai, "idEstrangeiro", id_estrangeiro)


def _proprietario(pai: etree._Element, proprietario: Proprietario | None) -> None:
    if proprietario is None:
        return
    prop = _sub(pai, "prop")
    _identificacao(prop, cpf=proprietario.cpf, cnpj=proprietario.cnpj)
    _sub(prop, "RNTRC", proprietario.rntrc)
    _sub(prop, "xNome", proprietario.nome)
    if proprietario.ie is not None:
        _sub(prop, "IE", proprietario.ie)
        _sub(prop, "UF", proprietario.uf)
    _sub(prop, "tpProp", proprietario.tipo)


def xml_pagamento(pai: etree._Element, pagamento: Pagamento) -> None:
    pag = _sub(pai, "infPag")
    _opcional(pag, "xNome", pagamento.nome)
    _identificacao(
        pag, cpf=pagamento.cpf, cnpj=pagamento.cnpj, id_estrangeiro=pagamento.id_estrangeiro
    )
    for componente in pagamento.componentes:
        comp = _sub(pag, "Comp")
        _sub(comp, "tpComp", componente.tipo)
        _sub(comp, "vComp", _dinheiro(componente.valor))
        _opcional(comp, "xComp", componente.descricao)
    _sub(pag, "vContrato", _dinheiro(pagamento.valor_contrato))
    if pagamento.alto_desempenho:
        _sub(pag, "indAltoDesemp", "1")
    _sub(pag, "indPag", pagamento.forma_pagamento)
    if pagamento.valor_adiantamento is not None:
        _sub(pag, "vAdiant", _dinheiro(pagamento.valor_adiantamento))
    if pagamento.antecipa_adiantamento:
        _sub(pag, "indAntecipaAdiant", "1")
    for parcela in pagamento.parcelas:
        prazo = _sub(pag, "infPrazo")
        _sub(prazo, "nParcela", f"{parcela.numero:03d}")
        _sub(prazo, "dVenc", parcela.vencimento.isoformat())
        _sub(prazo, "vParcela", _dinheiro(parcela.valor))
    _opcional(pag, "tpAntecip", pagamento.tipo_antecipacao)
    banco = _sub(pag, "infBanc")
    if pagamento.codigo_banco is not None:
        _sub(banco, "codBanco", pagamento.codigo_banco)
        _sub(banco, "codAgencia", pagamento.codigo_agencia)
    elif pagamento.cnpj_ipef is not None:
        _sub(banco, "CNPJIPEF", pagamento.cnpj_ipef)
    else:
        _opcional(banco, "PIX", pagamento.pix)


def _antt(pai: etree._Element, antt: InformacoesANTT) -> None:
    inf = _sub(pai, "infANTT")
    _opcional(inf, "RNTRC", antt.rntrc)
    for ciot in antt.ciots:
        grupo = _sub(inf, "infCIOT")
        _opcional(grupo, "CIOT", ciot.codigo)
        _identificacao(grupo, cpf=ciot.cpf, cnpj=ciot.cnpj)
    if antt.vale_pedagio is not None:
        vale = _sub(inf, "valePed")
        for dispositivo in antt.vale_pedagio.dispositivos:
            disp = _sub(vale, "disp")
            _sub(disp, "CNPJForn", dispositivo.cnpj_fornecedor)
            _opcional(disp, "CNPJPg", dispositivo.cnpj_pagador)
            _opcional(disp, "CPFPg", dispositivo.cpf_pagador)
            _opcional(disp, "nCompra", dispositivo.numero_compra)
            _sub(disp, "vValePed", _dinheiro(dispositivo.valor))
            _opcional(disp, "tpValePed", dispositivo.tipo)
        _opcional(vale, "categCombVeic", antt.vale_pedagio.categoria_combinacao)
    for contratante in antt.contratantes:
        grupo = _sub(inf, "infContratante")
        _opcional(grupo, "xNome", contratante.nome)
        _identificacao(
            grupo,
            cpf=contratante.cpf,
            cnpj=contratante.cnpj,
            id_estrangeiro=contratante.id_estrangeiro,
        )
        if contratante.contrato is not None:
            contrato = _sub(grupo, "infContrato")
            _sub(contrato, "NroContrato", contratante.contrato.numero)
            _sub(contrato, "vContratoGlobal", _dinheiro(contratante.contrato.valor_global))
    for pagamento in antt.pagamentos:
        xml_pagamento(inf, pagamento)


def montar(inf_modal: etree._Element, modal: ModalRodoviario) -> etree._Element:
    """Escreve `rodo` dentro de `infModal`, na ordem da `xs:sequence` do XSD do modal."""
    rodo = _sub(inf_modal, "rodo")
    if modal.antt is not None:
        _antt(rodo, modal.antt)

    tracao = modal.veiculo_tracao
    veic = _sub(rodo, "veicTracao")
    _opcional(veic, "cInt", tracao.codigo_interno)
    _sub(veic, "placa", tracao.placa)
    _opcional(veic, "RENAVAM", tracao.renavam)
    _sub(veic, "tara", tracao.tara)
    _opcional(veic, "capKG", tracao.capacidade_kg)
    _opcional(veic, "capM3", tracao.capacidade_m3)
    _proprietario(veic, tracao.proprietario)
    for condutor in tracao.condutores:
        grupo = _sub(veic, "condutor")
        _sub(grupo, "xNome", condutor.nome)
        _sub(grupo, "CPF", condutor.cpf)
    _sub(veic, "tpRod", tracao.tipo_rodado)
    _sub(veic, "tpCar", tracao.tipo_carroceria)
    _opcional(veic, "UF", tracao.uf)

    for reboque in modal.reboques:
        grupo = _sub(rodo, "veicReboque")
        _opcional(grupo, "cInt", reboque.codigo_interno)
        _sub(grupo, "placa", reboque.placa)
        _opcional(grupo, "RENAVAM", reboque.renavam)
        _sub(grupo, "tara", reboque.tara)
        _sub(grupo, "capKG", reboque.capacidade_kg)
        _opcional(grupo, "capM3", reboque.capacidade_m3)
        _proprietario(grupo, reboque.proprietario)
        _sub(grupo, "tpCar", reboque.tipo_carroceria)
        _opcional(grupo, "UF", reboque.uf)

    _opcional(rodo, "codAgPorto", modal.codigo_agendamento_porto)
    for lacre in modal.lacres:
        _sub(_sub(rodo, "lacRodo"), "nLacre", lacre)
    return rodo


__all__ = [
    "Ciot",
    "ComponentePagamento",
    "Condutor",
    "Contratante",
    "Contrato",
    "DispositivoValePedagio",
    "InformacoesANTT",
    "ModalRodoviario",
    "Pagamento",
    "Parcela",
    "Proprietario",
    "Reboque",
    "ValePedagio",
    "VeiculoTracao",
    "conferir",
    "conferir_pagamento",
    "montar",
    "xml_pagamento",
]
