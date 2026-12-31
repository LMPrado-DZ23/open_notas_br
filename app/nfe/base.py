"""Geração de NF-e 4.00 e assinatura, validada contra o XSD oficial.

Escopo desta fatia (F9.2): montar o XML da NF-e a partir de dados de negócio,
assinar no mesmo padrão do resto do projeto e provar que o resultado valida contra
o `nfe_v4.00.xsd` oficial. **Não** inclui transporte SOAP nem autorização — isso é
F9.3 em diante, e depende de credenciamento na SEFAZ da UF.

Layout: leiaute 4.00, o vigente. A ordem dos grupos segue o XSD; trocar a ordem é a
causa mais comum de recusa por schema, e o teste de validação existe para pegar isso.

O que o gerador **não** decide: regime tributário, CST/CSOSN, alíquotas, NCM e CFOP.
São dado fiscal de entrada — o sistema não inventa. Sem eles, a nota é recusada pela
SEFAZ por regra de negócio, e é assim que deve ser.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from app.core.fiscal import em_brasilia
from app.tax import cfop as tabela_cfop

if TYPE_CHECKING:  # pragma: no cover - só tipagem
    from app.nfe.csc import CscAberto
    from app.nfe.reforma import TributoReforma
    from app.nfe.responsavel_tecnico import ResponsavelTecnico

from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    PADRAO_CPF,
    CnpjAlfanumericoNaoAceito,
    cnpj_valido,
    cpf_valido,
    exigir_cnpj_alfa_vigente,
    forma_cnpj,
    forma_cnpj_ou_cpf,
)
from notasbr.chave import dv_modulo11

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "4.00"
#: `tpEmis` que o motor emite na NF-e (55): normal, EPEC, SVC-AN e SVC-RS.
TPEMIS_NFE = frozenset({"1", "4", "5", "6", "7"})


class ErroDeNFe(Exception):
    """Dados insuficientes ou inconsistentes para montar a NF-e."""


def tributo_confere(base: Decimal, aliquota: Decimal, valor: Decimal) -> bool:
    """`valor` = `base` x `aliquota`, com um centavo de tolerância."""
    return abs(centavos(base * aliquota / 100) - valor) <= Decimal("0.01")


def centavos(valor: Decimal) -> Decimal:
    """O valor como sai no XML: quem soma usa este, e o total fecha com os itens."""
    return Decimal(_t(valor))


def _t(valor: Decimal, casas: int = 2) -> str:
    """Formata decimal com o número de casas que o leiaute exige."""
    return f"{Decimal(valor).quantize(Decimal(1).scaleb(-casas)):.{casas}f}"


@dataclass(slots=True)
class Emitente:
    cnpj: str
    nome: str
    ie: str
    crt: str  # 1=Simples, 2=Simples excesso, 3=Normal
    logradouro: str
    numero: str
    bairro: str
    municipio: str
    codigo_municipio: str
    uf: str
    cep: str
    telefone: str | None = None
    #: Emitente pessoa física (produtor rural com IE): CPF no lugar do CNPJ, que fica vazio (NT 2018.001 v1.10 e,
    #: para a NFC-e, NT 2023.002 v1.00 "Emitente Pessoa Física (CPF) com Inscrição Estadual - NFC-e").
    cpf: str | None = None
    #: `ISUFEmit` (C22): inscrição do emitente na SUFRAMA.
    inscricao_suframa: str | None = None
    #: `tpRegimeIBSCBS` (C21a, NT 2026.005 v1.01): opção do Simples pelo regime regular do IBS e da CBS.
    tp_regime_ibscbs: str | None = None

    @property
    def identificador_chave(self) -> str:
        """CNPJ, ou o CPF precedido de zeros até 14 posições, como vai na chave de acesso (NT 2018.001, 2.1)."""
        return self.cpf.zfill(14) if self.cpf is not None else self.cnpj


#: Série do emitente CPF com aplicativo próprio (NT 2018.001 v1.10, 3.2 e B07; regras B26-10 e C02a-10).
SERIES_EMITENTE_CPF = range(920, 970)
#: Série do emitente CNPJ com aplicativo próprio (`procEmi` 0): 000 a 889 (NT 2018.001 v1.10, 3.2; B26-10).
SERIES_EMITENTE_CNPJ = range(0, 890)


@dataclass(slots=True)
class Destinatario:
    documento: str  # CPF (11) ou CNPJ (14)
    nome: str
    logradouro: str
    numero: str
    bairro: str
    municipio: str
    codigo_municipio: str
    uf: str
    cep: str
    ie: str | None = None
    email: str | None = None
    #: `indIEDest` (E16a), sempre declarado pelo chamador.
    ind_ie_dest: str | None = None
    #: Destinatário estrangeiro (`idEstrangeiro`, operação com o exterior); `documento` fica vazio.
    id_estrangeiro: str | None = None
    codigo_pais: str | None = None
    pais: str | None = None
    complemento: str | None = None
    fone: str | None = None
    suframa: str | None = None
    inscricao_municipal: str | None = None
    #: `cCIBObra`: cadastro imobiliário da obra.
    cib_obra: str | None = None
    #: `gIdentificacaoAdicional`: `CPFAdicional` ou `CNPJAdicional` (NT 2025.002-RTC v1.62).
    identificacao_adicional: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ConteudoPronto:
    """Conteúdo fiscal **já calculado por quem chama** (contrato v2, ONB-010/ONB-100), em árvore de tags.

    Cada mapeamento usa os nomes das tags do leiaute 4.00 e valores já convertidos para o XML: dinheiro e
    percentual em `Decimal` (o montador escolhe as casas que o tipo do XSD aceita, sem arredondar), códigos
    em texto. O gerador escreve como veio, na ordem do XSD (`app.nfe.leiaute`); quem confere totais, regras
    do MOC e aritmética é `app.contrato_v2`, antes.
    """

    #: Campos do `ide` decididos pelo chamador (`tpNF`, `idDest`, `finNFe`, `indFinal`, `indPres`,
    #: `indIntermed`, `tpImp`, datas e município do consumo), a lista `NFref` e o grupo `gCompraGov`.
    ide: Mapping[str, object]
    #: `None` só no modelo 65 (consumidor não identificado, MOC 7.0 Anexo I, regra E01-20 só para o 55).
    destinatario: Destinatario | None
    #: Um mapeamento por item: `prod`, `imposto` e, quando houver, `impostoDevol` e `infAdProd`.
    det: tuple[Mapping[str, object], ...]
    #: Grupo `total` já somado pelo motor (`app.nfe.totais`).
    total: Mapping[str, object]
    transp: Mapping[str, object]
    pag: Mapping[str, object]
    infIntermed: Mapping[str, object] | None = None
    #: Cobrança (grupo Y): fatura e duplicatas.
    cobr: Mapping[str, object] | None = None
    #: Vinculação com a transação de pagamento (grupo YC, NT 2026.006 v1.02).
    gPgtoVinc: Mapping[str, object] | None = None
    #: Tags do `emit` além das de `Emitente`; `enderEmit` soma `xCpl` e `fone` ao endereço.
    emit: Mapping[str, object] = field(default_factory=dict)
    #: `infAdFisco`, `obsCont`, `obsFisco` e `procRef`; o `infCpl` é o de `NotaFiscal.informacoes_adicionais`.
    infAdic: Mapping[str, object] | None = None
    agropecuario: Mapping[str, object] | None = None
    #: Local de entrega (grupo G), autorizados a baixar o XML (GA) e informações de compra (ZB).
    entrega: Mapping[str, object] | None = None
    autXML: Sequence[Mapping[str, object]] = ()
    compra: Mapping[str, object] | None = None


#: `modFrete` contratado pelo remetente (0, CIF) ou com transporte próprio dele (3).
FRETE_DO_REMETENTE = frozenset({"0", "3"})


#: CST de PIS e COFINS sem base, alíquota e valor (grupos `PISNT` e `COFINSNT` do leiaute 4.00).
CST_NAO_TRIBUTADO = frozenset({"04", "05", "06", "07", "08", "09"})


@dataclass(frozen=True, slots=True)
class PisCofins:
    """PIS ou COFINS do item, como o emissor declarou. Sem alíquota e valor só nos CST não tributados."""

    cst: str
    aliquota: Decimal | None = None
    valor: Decimal | None = None


@dataclass(slots=True)
class Item:
    codigo: str
    descricao: str
    ncm: str
    cfop: str
    unidade: str
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    # Os campos `None` abaixo são do contrato v1, que os exige; no v2 o tributo do item vem em `conteudo`.
    #: CST `00` ou CSOSN do grupo `ICMSSN102`.
    cst: str | None = None
    origem: str | None = None
    #: Desconto comercial do item. `valor_total` continua sendo o **bruto** (`vProd`); o desconto vira
    #: `vDesc` no item e é somado em `ICMSTot.vDesc`, com `vNF = vProd - vDesc`.
    desconto: Decimal = Decimal("0")
    #: Alíquota do ICMS em percentual (ex.: 18.00), só com CST `00`.
    aliquota_icms: Decimal | None = None
    valor_icms: Decimal | None = None
    pis: PisCofins | None = None
    cofins: PisCofins | None = None
    #: IBS/CBS do item (reforma tributária). `None` = item sem grupo de reforma, que continua válido no leiaute.
    reforma: TributoReforma | None = None
    #: `vFrete`, `vSeg` e `vOutro` do item. O total (`ICMSTot`) é a soma deles.
    frete: Decimal = Decimal("0")
    seguro: Decimal = Decimal("0")
    outras_despesas: Decimal = Decimal("0")

    def base_icms(self, modalidade_frete: str | None) -> Decimal:
        """`vBC` do CST 00. LC 87/1996, art. 13, § 1º, II: integram a base o seguro e as demais importâncias cobradas (a)
        e o frete, "caso o transporte seja efetuado pelo próprio remetente ou por sua conta e ordem" (b): `modFrete` 0 e
        3. O `vDesc` sai: a mesma alínea a só inclui o desconto condicionado, e o da nota já reduziu o `vNF`."""
        frete = self.frete if modalidade_frete in FRETE_DO_REMETENTE else Decimal("0")
        return self.valor_total - self.desconto + self.seguro + self.outras_despesas + frete

    @property
    def bases_contribuicao(self) -> tuple[Decimal, ...]:
        """As duas bases legais do PIS e da COFINS: a receita da operação, com os acréscimos e sem o desconto incondicional
        (Leis 10.637/2002 e 10.833/2003, art. 1º, § 3º, V, a; Lei 9.718/1998, art. 3º, § 2º, I), e ela sem o "valor do ICMS
        que tenha incidido sobre a operação" (Lei 10.637, art. 1º, § 3º, XIV; Lei 10.833, art. 1º, § 3º, XIII)."""
        acrescimos = self.frete + self.seguro + self.outras_despesas
        receita = self.valor_total - self.desconto + acrescimos
        icms = self.valor_icms or Decimal("0")
        return (receita, receita - icms) if 0 < icms < receita else (receita,)

    @property
    def bases_provadas(self) -> tuple[Decimal, ...]:
        """As bases legais que explicam o PIS e a COFINS declarados, a mesma para os dois, com um centavo de tolerância em
        cada um. Valor pequeno cabe nas duas: quem escolhe é a nota (`NotaFiscal.bases_das_contribuicoes`)."""
        declaradas = [
            (c.aliquota, c.valor)
            for c in (self.pis, self.cofins)
            if c is not None and c.aliquota is not None and c.valor is not None
        ]
        return tuple(
            base
            for base in self.bases_contribuicao
            if all(tributo_confere(base, aliquota, valor) for aliquota, valor in declaradas)
        )


@dataclass(slots=True)
class NotaFiscal:
    """Dados de uma NF-e pronta para virar XML."""

    numero: int
    serie: int
    emitente: Emitente
    #: `None` só na NFC-e de consumidor não identificado (contrato v2).
    destinatario: Destinatario | None
    itens: list[Item]
    #: `cNF`; `None` = sorteado na geração.
    codigo_numerico: str | None = field(default=None, kw_only=True)
    #: 55 = NF-e; 65 = NFC-e. O contrato de pedido da NF-e continua recusando
    #: 65 até que a rota NFC-e forneça os campos próprios do consumidor.
    modelo: str = "55"
    natureza_operacao: str = field(kw_only=True)
    #: `tpNF`, `finNFe`, `indFinal`, `indPres` e `tPag` do contrato v1; no v2 estão em `conteudo`.
    tipo_operacao: str | None = None
    finalidade: str | None = None
    consumidor_final: str | None = None
    presenca: str | None = None
    forma_pagamento: str | None = None
    #: `tpAmb`: 1=produção, 2=homologação. Sem padrão (só por nome): quem monta a nota decide o ambiente.
    ambiente: str = field(kw_only=True)
    #: URL pública que compõe o QR Code da UF. Obrigatória na nota com QR Code (`com_qrcode`).
    url_qrcode: str | None = None
    #: URL pública distinta para consulta da NFC-e pela chave de acesso.
    url_consulta: str | None = None
    #: Versão do QR Code da NFC-e (`app.nfe.qrcode_uf`): "3" sem CSC; "2" só on-line, com o CSC do cofre.
    versao_qrcode: str = "3"
    #: CSC aberto do cofre (`app.nfe.csc`), só para o QR Code v2. Fora do `repr`: nunca aparece em log ou erro.
    csc: CscAberto | None = field(default=None, repr=False)
    #: `tpEmis`: 1=normal; NF-e 4=EPEC, 6=SVC-AN, 7=SVC-RS; NFC-e 9=off-line. Faz parte da chave de acesso.
    tipo_emissao: str = "1"
    #: `dhCont` e `xJust` (B28/B29): obrigatórios fora da emissão normal (MOC 7.0 Anexo III §2.1.3.5 e §2.1.4;
    #: Anexo IV §3: "Nos casos de contingências 4 e 9 o contribuinte deverá preencher, obrigatoriamente").
    dh_contingencia: datetime | None = None
    justificativa_contingencia: str | None = None
    #: `modFrete` do contrato v1.
    modalidade_frete: str | None = None
    cnpj_transportadora: str | None = None
    nome_transportadora: str | None = None
    informacoes_adicionais: str | None = field(default=None)
    dh_emissao: datetime | None = None
    #: Exige que **todos** os itens tragam os dados da reforma (`Item.reforma`). Ligado, item sem `CST`/
    #: `cClassTrib` recusa a emissão em vez de sair silenciosamente sem o grupo. Desligado (padrão), item sem
    #: reforma continua válido — o leiaute trata o grupo como opcional.
    incluir_ibscbs: bool = False
    #: Validar o NCM contra a tabela oficial do Siscomex (`app/tax/ncm.py`), não só o formato de 8
    #: dígitos. Desligado por padrão porque muda o comportamento de notas que já passavam — ligar é
    #: decisão do integrador, e o teste cobre os dois modos.
    validar_ncm: bool = False
    #: Conteúdo fiscal pronto do contrato v2. `None` preserva o comportamento do contrato v1.
    conteudo: ConteudoPronto | None = None
    #: Grupo `infRespTec` configurado pelo tenant (NT 2018.005). `None` = tenant sem os dados: o grupo não sai.
    responsavel_tecnico: ResponsavelTecnico | None = None

    def bases_das_contribuicoes(self) -> list[Decimal]:
        """O `vBC` do PIS e da COFINS de cada item. Item que cabe nas duas bases segue a nota: sai sem o ICMS só quando
        outro item prova essa base e nenhum prova a receita inteira. Na dúvida, ou sem prova, a receita inteira."""
        provas = {
            item.bases_contribuicao.index(item.bases_provadas[0])
            for item in self.itens
            if len(item.bases_contribuicao) == 2 and len(item.bases_provadas) == 1
        }
        sem_icms = provas == {1}
        return [
            (item.bases_provadas or item.bases_contribuicao[:1])[-1 if sem_icms else 0]
            for item in self.itens
        ]

    @property
    def com_qrcode(self) -> bool:
        """NFC-e, ou NF-e com DANFE Simplificado Tipo 2 (NT 2026.002 v1.11, ZX02-10, 394)."""
        return self.modelo == "65" or (
            self.conteudo is not None and self.conteudo.ide.get("tpImp") == "6"
        )

    def validar(self) -> None:
        if self.modelo not in {"55", "65"}:
            raise ErroDeNFe("modelo deve ser '55' (NF-e) ou '65' (NFC-e)")
        nota = "NFC-e" if self.modelo == "65" else "NF-e com tpImp 6"
        if self.com_qrcode and not self.url_qrcode:
            raise ErroDeNFe(f"{nota} exige URL pública para o QR Code")
        if self.com_qrcode and not self.url_consulta:
            raise ErroDeNFe(f"{nota} exige URL pública de consulta pela chave")
        if self.modelo == "65" and self.tipo_emissao not in {"1", "4", "9"}:
            raise ErroDeNFe(
                "NFC-e aceita tpEmis 1 (normal), 9 (contingência offline) ou, só em SP, 4 (EPEC)"
            )
        if self.modelo == "65" and self.tipo_emissao == "4" and self.emitente.uf.upper() != "SP":
            # MOC 7.0 Anexo I, B22-60 (714): EPEC da NFC-e "a critério da UF"; só SP o mantém (NT 2016.002 v1.61).
            raise ErroDeNFe("EPEC da NFC-e (tpEmis 4) só existe em SP")
        if self.modelo == "55" and self.tipo_emissao not in TPEMIS_NFE:
            # Anexo IV §2: a off-line (9) é só da NFC-e. FS (2): só para o estoque de FS-IA do Convênio ICMS 58/95
            # (Anexo III §2.1.2, nota 1); o motor não a emite.
            raise ErroDeNFe(
                "NF-e aceita tpEmis 1 (normal), 4 (EPEC), 5 (FS-DA), 6 (SVC-AN) ou 7 (SVC-RS)"
            )
        self._validar_contingencia()
        if self.incluir_ibscbs and any(item.reforma is None for item in self.itens):
            from app.nfe.reforma import recusar_sem_fonte

            recusar_sem_fonte()
        if not self.itens:
            raise ErroDeNFe("a nota precisa de ao menos um item")
        if self.conteudo is None:
            self._exigir_declaracoes()
        elif len(self.conteudo.det) != len(self.itens):
            raise ErroDeNFe(
                f"conteúdo pronto com {len(self.conteudo.det)} item(ns) para {len(self.itens)} itens da nota"
            )
        if self.emitente.cpf is not None:
            self._validar_emitente_cpf()
        elif not forma_cnpj(self.emitente.cnpj):
            raise ErroDeNFe(f"CNPJ do emitente: {MENSAGEM_CNPJ_INVALIDO}")
        elif self.serie not in SERIES_EMITENTE_CNPJ:
            raise ErroDeNFe(
                f"série {self.serie} fora da faixa do emitente CNPJ com aplicativo próprio, 000 a 889 (NT 2018.001 "
                "v1.10, 3.2; B26-10, rejeição 244; C02-30, rejeição 503)"
            )
        self._validar_vigencia_cnpj_alfa()
        if self.destinatario is None:
            # MOC 7.0, Anexo I, E01-20 (719): a NF-e exige destinatário; a NFC-e aceita consumidor não
            # identificado.
            if self.modelo != "65":
                raise ErroDeNFe("NF-e sem a identificação do destinatário (MOC 7.0, regra 719)")
        else:
            self._validar_destinatario(self.destinatario)
        if self.ambiente not in ("1", "2"):
            raise ErroDeNFe("ambiente deve ser '1' (produção) ou '2' (homologação)")
        if not self.emitente.crt:
            raise ErroDeNFe("CRT do emitente é obrigatório")
        for indice, item in enumerate(self.itens, start=1):
            if item.desconto < 0:
                raise ErroDeNFe(f"item {indice}: desconto não pode ser negativo")
            if item.desconto > item.valor_total:
                raise ErroDeNFe(f"item {indice}: desconto maior que o valor do item")
            if not re.fullmatch(r"[0-9]{8}", item.ncm):
                raise ErroDeNFe(f"item {indice}: NCM deve ter 8 dígitos")
            if self.validar_ncm:
                from app.tax import ncm as tabela_ncm

                if not tabela_ncm.existe(item.ncm, _emissao(self).date()):
                    raise ErroDeNFe(
                        f"item {indice}: NCM inexistente na tabela oficial ({item.ncm})"
                    )
            if not re.fullmatch(r"[0-9]{4}", item.cfop):
                raise ErroDeNFe(f"item {indice}: CFOP deve ter 4 dígitos")
            motivo = tabela_cfop.recusa(item.cfop, _emissao(self).date(), exige="indNFe")
            # Com conteúdo pronto quem recusa é `contrato_v2/regras_cfop.py`: aqui o `dhEmi` do pedido ainda não chegou.
            if motivo is not None and self.conteudo is None:
                raise ErroDeNFe(
                    f"item {indice}: CFOP {item.cfop} {motivo} (MOC 7.0, Anexo I, I08-04, rejeição 770)"
                )

    def _exigir_declaracoes(self) -> None:
        """O que é declaração do emissor não tem padrão: falta, a nota não sai."""
        faltam = [
            campo
            for campo in (
                "tipo_operacao",
                "finalidade",
                "consumidor_final",
                "presenca",
                "forma_pagamento",
                "modalidade_frete",
            )
            if getattr(self, campo) is None
        ]
        for n, item in enumerate(self.itens, start=1):
            campos = ["origem", "cst", "pis", "cofins"]
            if item.cst == "00":
                campos += ["aliquota_icms", "valor_icms"]
            faltam += [f"itens[{n}].{c}" for c in campos if getattr(item, c) is None]
        if self.destinatario is not None and self.destinatario.ind_ie_dest is None:
            faltam.append("destinatario.indicador_ie")
        if faltam:
            raise ErroDeNFe(f"sem declaração do emissor: {', '.join(faltam)}")

    def _validar_emitente_cpf(self) -> None:
        """NT 2018.001 v1.10 (NF-e) e NT 2023.002 v1.00 da NFC-e: CPF válido, sem CNPJ, série 920-969, IE real."""
        cpf = self.emitente.cpf or ""
        if self.emitente.cnpj:
            raise ErroDeNFe(
                "emitente com CPF e CNPJ: informe só um (o leiaute é escolha entre C02 e C02a)"
            )
        if not re.fullmatch(PADRAO_CPF, cpf) or not cpf_valido(cpf):
            raise ErroDeNFe(
                "CPF do emitente (emitente.cpf) inválido: formato ou dígito verificador (regra C02a-20, rejeição 401)"
            )
        if self.serie not in SERIES_EMITENTE_CPF:
            raise ErroDeNFe(
                f"CPF do emitente com série {self.serie}: o aplicativo do contribuinte usa 920 a 969 "
                "(NT 2018.001 v1.10, B26-10 e C02a-10, rejeição 495)"
            )
        if self.emitente.ie.strip().upper() == "ISENTO":
            raise ErroDeNFe(
                "emitente CPF precisa da inscrição estadual de produtor: ISENTO só vale na série 890-919 do site "
                "do Fisco (NT 2018.001 v1.10, C17-30, rejeição 554)"
            )

    def _validar_contingencia(self) -> None:
        """`dhCont`/`xJust` existem se, e só se, a emissão não é normal."""
        informou = self.dh_contingencia is not None or self.justificativa_contingencia is not None
        if self.tipo_emissao == "1":
            if informou:
                raise ErroDeNFe(
                    "dhCont/xJust só existem em emissão de contingência (tpEmis diferente de 1)"
                )
            return
        if self.dh_contingencia is None or self.justificativa_contingencia is None:
            raise ErroDeNFe(
                f"tpEmis {self.tipo_emissao} exige dhCont e xJust (data, hora e motivo da entrada em contingência)"
            )
        tamanho = len(self.justificativa_contingencia.strip())
        if not 15 <= tamanho <= 256:
            raise ErroDeNFe("xJust da contingência tem de 15 a 256 caracteres")
        if self.dh_contingencia.tzinfo is None:
            raise ErroDeNFe("dhCont precisa de fuso horário (AAAA-MM-DDThh:mm:ssTZD)")
        emissao = self.dh_emissao or datetime.now(UTC)
        if emissao.tzinfo is not None and self.dh_contingencia > emissao:
            raise ErroDeNFe("dhCont (entrada em contingência) não pode ser posterior à emissão")

    def _validar_vigencia_cnpj_alfa(self) -> None:
        """NT 2025.001, cronograma e Nota aos Autorizadores do §4: antes da implantação no ambiente, a SEFAZ
        rejeita CNPJ alfanumérico por falha no DV. Recusar aqui evita gastar número com nota que volta rejeitada."""
        quando = _emissao(self).date()
        documentos = [self.emitente.cnpj]
        if self.destinatario is not None and self.destinatario.id_estrangeiro is None:
            documentos.append(self.destinatario.documento)
        try:
            for cnpj in documentos:
                exigir_cnpj_alfa_vigente(
                    cnpj, ambiente=self.ambiente, quando=quando, documento="NF-e/NFC-e"
                )
        except CnpjAlfanumericoNaoAceito as erro:
            raise ErroDeNFe(str(erro)) from erro

    @staticmethod
    def _validar_destinatario(destinatario: Destinatario) -> None:
        if destinatario.id_estrangeiro is not None:
            return  # formato conferido pelo XSD (`idEstrangeiro`)
        if not forma_cnpj_ou_cpf(destinatario.documento):
            raise ErroDeNFe("destinatário deve ser CPF (11) ou CNPJ (14, alfanumérico aceito)")
        # Formato não basta: CPF/CNPJ com DV errado é rejeição na SEFAZ. A validação já existe na
        # biblioteca (`notasbr.cadastros`) e não era usada aqui — 11 dígitos passavam como CPF válido.
        if len(destinatario.documento) == 11:
            if not cpf_valido(destinatario.documento):
                raise ErroDeNFe(
                    "CPF do destinatário (destinatario.documento) com dígito verificador inválido"
                )
        elif not cnpj_valido(destinatario.documento):
            # Sem o valor: um CPF com pontuação também tem 14 posições e cai neste ramo.
            raise ErroDeNFe(
                "CNPJ do destinatário com dígito verificador inválido "
                f"(recebido com {len(destinatario.documento)} posições)"
            )


def _emissao(nota: NotaFiscal) -> datetime:
    """Instante da emissão no fuso do `dhEmi`: a chave (AAMM) e as vigências usam o mesmo mês e dia que ele."""
    return em_brasilia(nota.dh_emissao or datetime.now(UTC))


#: B03-10 (NT 2019.001 v1.70, rejeição 897): `cNF` que o autorizador recusa, além do igual ao `nNF`.
CNF_PROIBIDOS = frozenset(
    {*(str(d) * 8 for d in range(10)), "12345678", "23456789", "34567890", "45678901", "56789012"}
    | {"67890123", "78901234", "89012345", "90123456", "01234567"}
)


def sortear_cnf(numero: int, *, sortear: Callable[[int], int] = secrets.randbelow) -> str:
    """Código numérico da chave. Aleatório também porque homologação e produção têm sequências próprias: o mesmo número
    nos dois ambientes, com `cNF` derivado dele, daria a mesma chave a dois documentos."""
    while True:
        cnf = f"{sortear(10**8):08d}"
        if cnf not in CNF_PROIBIDOS and int(cnf) != numero:
            return cnf


def _chave_de_acesso(nota: NotaFiscal, cnf: str) -> str:
    """Monta a chave de 44 posições.

    `cDV` entra depois, como dígito verificador; aqui é só a base.
    """
    uf = _codigo_uf(nota.emitente.uf)
    return f"{uf}{_emissao(nota):%y%m}{nota.emitente.identificador_chave}{nota.modelo}{nota.serie:03d}{nota.numero:09d}{nota.tipo_emissao}{cnf}"


UF_CODIGO = {
    "RO": "11",
    "AC": "12",
    "AM": "13",
    "RR": "14",
    "PA": "15",
    "AP": "16",
    "TO": "17",
    "MA": "21",
    "PI": "22",
    "CE": "23",
    "RN": "24",
    "PB": "25",
    "PE": "26",
    "AL": "27",
    "SE": "28",
    "BA": "29",
    "MG": "31",
    "ES": "32",
    "RJ": "33",
    "SP": "35",
    "PR": "41",
    "SC": "42",
    "RS": "43",
    "MS": "50",
    "MT": "51",
    "GO": "52",
    "DF": "53",
}


def _codigo_uf(uf: str) -> str:
    codigo = UF_CODIGO.get((uf or "").upper())
    if codigo is None:
        raise ErroDeNFe(f"UF desconhecida: {uf!r}")
    return codigo


def digito_verificador(chave43: str) -> str:
    """Módulo 11 da chave de acesso, pesos 2..9 da direita para a esquerda, letra valendo ``ASCII - 48``.

    A regra mora em `notasbr.chave.dv_modulo11` (NT Conjunta 2025.001 §5); este nome fica para quem já o usa.
    """
    return dv_modulo11(chave43)
