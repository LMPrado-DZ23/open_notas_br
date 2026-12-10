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
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - só tipagem
    from app.nfe.reforma import TributoReforma

from notasbr.cadastros import cnpj_valido, cpf_valido

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
VERSAO = "4.00"


class ErroDeNFe(Exception):
    """Dados insuficientes ou inconsistentes para montar a NF-e."""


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


@dataclass(frozen=True, slots=True)
class TributosProntos:
    """Tributos do item **já calculados por quem chama** (contrato v2, ONB-010).

    O gerador escreve estes valores como vieram: não escolhe CST, não recalcula base nem valor. A
    conferência (totais e `v = base x alíquota`) acontece antes, em `app.contrato_v2.pedido`.
    Percentuais em pontos percentuais (`17.0000`), valores em reais com 2 casas.
    """

    icms_orig: str
    icms_cst: str | None
    icms_csosn: str | None
    icms_mod_bc: str | None
    icms_v_bc: Decimal | None
    icms_p_red_bc: Decimal | None
    icms_p: Decimal | None
    icms_v: Decimal | None
    pis_cst: str
    pis_v_bc: Decimal | None
    pis_p: Decimal | None
    pis_v: Decimal | None
    cofins_cst: str
    cofins_v_bc: Decimal | None
    cofins_p: Decimal | None
    cofins_v: Decimal | None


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
    cst: str
    #: Desconto comercial do item. `valor_total` continua sendo o **bruto** (`vProd`); o desconto vira
    #: `vDesc` no item e é somado em `ICMSTot.vDesc`, com `vNF = vProd - vDesc`.
    desconto: Decimal = Decimal("0")
    icms_situacao: str = "00"  # CST ou CSOSN
    #: Alíquota do ICMS em percentual (ex.: 18.00). Zero para isento/ST.
    aliquota_icms: Decimal = Decimal("0")
    valor_icms: Decimal = Decimal("0")
    #: IBS/CBS do item (reforma tributária). `None` = item sem grupo de reforma, que continua válido no leiaute.
    reforma: TributoReforma | None = None
    #: Tributos prontos do contrato v2. `None` preserva o comportamento do contrato v1.
    tributos: TributosProntos | None = None


@dataclass(slots=True)
class NotaFiscal:
    """Dados de uma NF-e pronta para virar XML."""

    numero: int
    serie: int
    emitente: Emitente
    destinatario: Destinatario
    itens: list[Item]
    #: 55 = NF-e; 65 = NFC-e. O contrato de pedido da NF-e continua recusando
    #: 65 até que a rota NFC-e forneça os campos próprios do consumidor.
    modelo: str = "55"
    natureza_operacao: str = "VENDA DE MERCADORIA"
    #: 1=produção, 2=homologação.
    ambiente: str = "2"
    #: URL pública que compõe o QR Code da UF. Obrigatória somente para modelo 65.
    url_qrcode: str | None = None
    #: URL pública distinta para consulta da NFC-e pela chave de acesso.
    url_consulta: str | None = None
    #: 1=normal; 9=contingência offline para NFC-e. O default preserva NF-e/NFC-e online.
    tipo_emissao: str = "1"
    #: Assinatura já produzida pela camada de cofre para o QR Code offline. Nunca é chave privada.
    assinatura_qrcode: str | None = None
    #: Presencial=1, internet=2, teleatendimento=3, outros=9.
    modalidade_frete: str = "9"
    cnpj_transportadora: str | None = None
    nome_transportadora: str | None = None
    informacoes_adicionais: str | None = field(default=None)
    dh_emissao: datetime | None = None
    #: Frete, seguro e outras despesas acessórias. Entram em `ICMSTot` e no `vNF`
    #: (`vNF = vProd - vDesc + vFrete + vSeg + vOutro`), como o leiaute define. Zero preserva o
    #: comportamento anterior, e não há rateio por item: o leiaute aceita o valor no total.
    valor_frete: Decimal = Decimal("0")
    valor_seguro: Decimal = Decimal("0")
    outras_despesas: Decimal = Decimal("0")

    #: Exige que **todos** os itens tragam os dados da reforma (`Item.reforma`). Ligado, item sem `CST`/
    #: `cClassTrib` recusa a emissão em vez de sair silenciosamente sem o grupo. Desligado (padrão), item sem
    #: reforma continua válido — o leiaute trata o grupo como opcional.
    incluir_ibscbs: bool = False
    #: Validar o NCM contra a tabela oficial do Siscomex (`app/tax/ncm.py`), não só o formato de 8
    #: dígitos. Desligado por padrão porque muda o comportamento de notas que já passavam — ligar é
    #: decisão do integrador, e o teste cobre os dois modos.
    validar_ncm: bool = False

    def validar(self) -> None:
        if self.modelo not in {"55", "65"}:
            raise ErroDeNFe("modelo deve ser '55' (NF-e) ou '65' (NFC-e)")
        if self.modelo == "65" and not self.url_qrcode:
            raise ErroDeNFe("NFC-e exige URL pública para o QR Code")
        if self.modelo == "65" and not self.url_consulta:
            raise ErroDeNFe("NFC-e exige URL pública de consulta pela chave")
        if self.modelo == "65" and self.tipo_emissao not in {"1", "9"}:
            raise ErroDeNFe("NFC-e aceita tpEmis 1 (normal) ou 9 (contingência offline)")
        if self.modelo == "65" and self.tipo_emissao == "9" and not self.assinatura_qrcode:
            raise ErroDeNFe("NFC-e offline exige assinatura do QR Code")
        if self.modelo == "65" and self.tipo_emissao != "9" and self.assinatura_qrcode:
            raise ErroDeNFe("assinatura do QR Code só pode ser informada em NFC-e offline")
        if self.incluir_ibscbs and any(item.reforma is None for item in self.itens):
            from app.nfe.reforma import recusar_sem_fonte

            recusar_sem_fonte()
        if not self.itens:
            raise ErroDeNFe("a nota precisa de ao menos um item")
        if not re.fullmatch(r"\d{14}", self.emitente.cnpj):
            raise ErroDeNFe("CNPJ do emitente deve ter 14 dígitos")
        if not re.fullmatch(r"\d{11}|\d{14}", self.destinatario.documento):
            raise ErroDeNFe("destinatário deve ser CPF (11) ou CNPJ (14)")
        # Formato não basta: CPF/CNPJ com DV errado é rejeição na SEFAZ. A validação já existe na
        # biblioteca (`notasbr.cadastros`) e não era usada aqui — 11 dígitos passavam como CPF válido.
        if len(self.destinatario.documento) == 11:
            if not cpf_valido(self.destinatario.documento):
                raise ErroDeNFe(
                    f"CPF do destinatário com dígito verificador inválido: {self.destinatario.documento}"
                )
        elif not cnpj_valido(self.destinatario.documento):
            raise ErroDeNFe(
                f"CNPJ do destinatário com dígito verificador inválido: {self.destinatario.documento}"
            )
        if self.ambiente not in ("1", "2"):
            raise ErroDeNFe("ambiente deve ser '1' (produção) ou '2' (homologação)")
        if not self.emitente.crt:
            raise ErroDeNFe("CRT do emitente é obrigatório")
        for indice, item in enumerate(self.itens, start=1):
            if item.desconto < 0:
                raise ErroDeNFe(f"item {indice}: desconto não pode ser negativo")
            if item.desconto > item.valor_total:
                raise ErroDeNFe(f"item {indice}: desconto maior que o valor do item")
            if not re.fullmatch(r"\d{8}", item.ncm):
                raise ErroDeNFe(f"item {indice}: NCM deve ter 8 dígitos")
            if self.validar_ncm:
                from app.tax import ncm as tabela_ncm

                if not tabela_ncm.existe(item.ncm, (self.dh_emissao or datetime.now()).date()):
                    raise ErroDeNFe(
                        f"item {indice}: NCM inexistente na tabela oficial ({item.ncm})"
                    )
            if not re.fullmatch(r"\d{4}", item.cfop):
                raise ErroDeNFe(f"item {indice}: CFOP deve ter 4 dígitos")


def _chave_de_acesso(nota: NotaFiscal, cnf: str) -> str:
    """Monta a chave de 44 posições.

    `cDV` entra depois, como dígito verificador; aqui é só a base.
    """
    uf = _codigo_uf(nota.emitente.uf)
    emissao = nota.dh_emissao or datetime.now()
    return f"{uf}{emissao:%y%m}{nota.emitente.cnpj}{nota.modelo}{nota.serie:03d}{nota.numero:09d}{nota.tipo_emissao}{cnf}"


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
    """Módulo 11 da chave de acesso, pesos 2..9 da direita para a esquerda."""
    pesos = [2, 3, 4, 5, 6, 7, 8, 9]
    soma = 0
    for posicao, caractere in enumerate(reversed(chave43)):
        soma += int(caractere) * pesos[posicao % 8]
    resto = soma % 11
    dv = 11 - resto
    return "0" if dv >= 10 else str(dv)
