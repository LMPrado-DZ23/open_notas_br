"""Versão do leiaute da NFS-e nacional por envio, e o que muda com ela (ADR 0017).

**Por que por envio.** Desde 08/12/2026 a produção tem dois leiautes no ar: o 1.01 nos endpoints antigos
(`/SefinNacional`, `/contribuintes`) e o 1.02 nos v2 (`sefin.nfse.gov.br/v2`, `adn.nfse.gov.br/v2`), que aceitam
**só** documento 1.02 (o `TSVer` de `tiposSimples_v1.02.xsd` casa `1\\.02` e nada mais). A Produção Restrita tem um
endereço por serviço, sem versão, e recebe o 1.02 (Release 3 da NT 009 desde 07/12/2026). Uma constante global de
versão mandaria documento 1.02 ao endpoint 1.01 ou o contrário — por isso a versão é escolhida junto com o endpoint,
e o cliente HTTP recusa documento de versão diferente da sua (`app.nfse.adapter`).

**O que muda do 1.01 para o 1.02** (diff dos XSD versionados em `src/notasbr/schemas/nfse-1.01` e `nfse-1.02`,
NT 009 v1.02):

- chave da NFS-e (`TSChaveNFSe`, item 2.17): a série da DPS (5) entra na chave e o código aleatório passa de 9
  dígitos a 4 alfanuméricos — `[0-9]{9}[0-9A-Z]{14}[0-9]{22}[0-9A-Z]{4}[0-9]`; o `Id` do pedido de evento
  (`PRE`…), do evento (`EVT`…) e a referência a evento (`TSIdNumEvento`) seguem a chave nova;
- grupo `emitRepres` gerado pela SEFIN na NFS-e e no evento (item 2.18), lido em `app.nfse.leitura`;
- `gAjusteBCLocImoveis` passa de até 1000 a até **10** ocorrências por unidade imobiliária;
- `xTpDesconto` vem antes de `vDesconto` em `condominios/gDesconto` (item 2.19);
- `valores/trib` da DPS passa a ser opcional (o motor continua informando).

O resto da NT 009 (vAjusteBC, CST/cClassTrib, fatos geradores 99.02 a 99.05, comExt, atvEvento/cMun, `dest`) já
estava no XSD 1.01 publicado em 24/11/2026 e não muda de forma no 1.02.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import cache

from lxml import etree

from app.core.schemas import raiz_schemas
from app.db.models.enums import AmbienteFiscal
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from notasbr.erros import XmlInvalido
from notasbr.xml_util import parse_seguro

_XS = "{http://www.w3.org/2001/XMLSchema}"

#: Entrada do leiaute 1.02 (Releases 1 a 3 da NT 009) em produção: "foram implantadas na data de hoje, 08/12/2026, por
#: volta das 20h" (notícia oficial, `F-NFSE-NT009-RELEASES-PRODUCAO`). O cronograma anterior previa 07/12/2026.
INICIO_V2_PRODUCAO = datetime(2026, 12, 8, 20, tzinfo=FUSO_BR)
# A data de desligamento dos endpoints 1.01 em produção **não foi publicada**: pendência nomeada no ADR 0017. Não
# há constante para ela de propósito — inventar uma data desligaria o 1.01 sozinho.


@dataclass(frozen=True, slots=True)
class PerfilLeiaute:
    """O que depende da versão. Os padrões de identificador são **lidos do XSD versionado** da versão.

    `TSChaveNFSe` do 1.01 oficial é `[0-9]{6}([0-9A-Z]{14})[0-9]{30}`: o bloco alfanumérico cai nas posições 7 a 20,
    e não nas da inscrição (10 a 23) que a composição da chave descreve. É o que o XSD publicado diz e o que a SEFIN
    valida; o 1.02 corrigiu. O motor não "conserta" padrão oficial — copia o do arquivo.
    """

    versao: VersaoLeiaute
    pasta_schemas: str
    #: Limite de `gAjusteBCLocImoveis` por unidade imobiliária (`TCRTCUnidadesImobiliarias`).
    max_ajustes_loc_imoveis: int
    #: Ordem dos campos de `condominios/gDesconto` (`TCRTCDescontoCondominio`).
    ordem_desconto_condominio: tuple[str, str, str]

    @property
    def sufixo(self) -> str:
        return f"v{self.versao.value}"

    def xsd(self, raiz: str) -> str:
        """Nome do XSD de entrada (`DPS`, `pedRegEvento`, `NFSe`, `evento`) desta versão."""
        return f"{raiz}_{self.sufixo}.xsd"

    @property
    def padrao_chave(self) -> str:
        """`TSChaveNFSe` do `tiposSimples` desta versão."""
        return _padrao_do_xsd(self.pasta_schemas, self.versao.value, "TSChaveNFSe")

    @property
    def padrao_id_num_evento(self) -> str:
        """`TSIdNumEvento` (referência a evento já registrado: `idEvManifRej`, `idBloqOfic`)."""
        return _padrao_do_xsd(self.pasta_schemas, self.versao.value, "TSIdNumEvento")

    def chave_valida(self, chave: str) -> bool:
        return re.fullmatch(self.padrao_chave, chave or "") is not None


@cache
def _padrao_do_xsd(pasta: str, versao: str, tipo: str) -> str:
    """`xs:pattern` de um tipo simples do XSD versionado (lido uma vez por processo)."""
    caminho = raiz_schemas() / pasta / f"tiposSimples_v{versao}.xsd"
    arvore = etree.parse(str(caminho), etree.XMLParser(resolve_entities=False, no_network=True))
    padrao = arvore.find(f"{_XS}simpleType[@name='{tipo}']/{_XS}restriction/{_XS}pattern")
    if padrao is None:
        raise LookupError(f"{tipo} sem xs:pattern em {caminho.name}")
    return str(padrao.get("value"))


PERFIS: dict[VersaoLeiaute, PerfilLeiaute] = {
    VersaoLeiaute.V1_01: PerfilLeiaute(
        versao=VersaoLeiaute.V1_01,
        pasta_schemas="nfse-1.01",
        max_ajustes_loc_imoveis=1000,
        ordem_desconto_condominio=("tpDesconto", "vDesconto", "xTpDesconto"),
    ),
    VersaoLeiaute.V1_02: PerfilLeiaute(
        versao=VersaoLeiaute.V1_02,
        pasta_schemas="nfse-1.02",
        max_ajustes_loc_imoveis=10,
        ordem_desconto_condominio=("tpDesconto", "xTpDesconto", "vDesconto"),
    ),
}


def perfil(versao: VersaoLeiaute | str) -> PerfilLeiaute:
    """Perfil da versão; `ValueError` para versão que o motor não conhece."""
    return PERFIS[VersaoLeiaute(versao)]


def versao_para_emissao(
    ambiente: AmbienteFiscal,
    quando: datetime | None = None,
    *,
    preferencia_producao: VersaoLeiaute | str | None = None,
) -> VersaoLeiaute:
    """Versão do leiaute de uma DPS nova (ADR 0017).

    - Produção Restrita (homologação): 1.02 — a Release 3 da NT 009 está lá desde 07/12/2026.
    - Produção antes de `INICIO_V2_PRODUCAO`: 1.01 — não havia endpoint v2.
    - Produção a partir dele: `preferencia_producao`; sem ela, `NFSE_VERSAO_LEIAUTE_PRODUCAO` (padrão 1.02). O
      1.01 só fica como escolha explícita enquanto o portal mantiver os endpoints antigos.

    Fonte única da configuração: quem não passa a preferência lê a mesma chave que o serviço de emissão lê.
    """
    if preferencia_producao is None:
        from app.core.config import get_settings

        preferencia_producao = get_settings().nfse_versao_leiaute_producao
    preferida = VersaoLeiaute(preferencia_producao)
    if AmbienteFiscal(ambiente) is AmbienteFiscal.HOMOLOGACAO:
        return VersaoLeiaute.V1_02
    momento = quando or datetime.now(FUSO_BR)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=FUSO_BR)
    if momento < INICIO_V2_PRODUCAO:
        return VersaoLeiaute.V1_01
    return preferida


def versao_no_ambiente(ambiente: AmbienteFiscal, do_documento: VersaoLeiaute) -> VersaoLeiaute:
    """Versão em que o ambiente atende um documento já emitido: a dos eventos e consultas dele, e a do endpoint.

    Produção tem os dois leiautes no ar e segue a versão da nota. A Produção Restrita só trabalha no 1.02, inclusive para
    nota e tentativa que saíram em 1.01.
    """
    if AmbienteFiscal(ambiente) is AmbienteFiscal.HOMOLOGACAO:
        return VersaoLeiaute.V1_02
    return do_documento


def versao_do_xml(xml: bytes | str | None) -> VersaoLeiaute:
    """Versão declarada no atributo `versao` do **elemento raiz** (DPS, NFS-e, pedido de evento, evento).

    Lido pelo parser seguro do projeto: comentário, instrução de processamento ou nó interno com `versao=` não
    contam. Documento vazio ou raiz sem `versao` é do leiaute 1.01 — é o que o motor gravou antes do 1.02 existir.
    XML ilegível e versão que o motor não conhece são `ValueError`: tratar 1.03 como 1.01 mandaria o documento ao
    endpoint errado.
    """
    if not xml:
        return VersaoLeiaute.V1_01
    bruto = xml.encode("utf-8") if isinstance(xml, str) else xml
    try:
        raiz = parse_seguro(bruto)
    except XmlInvalido as exc:
        raise ValueError(f"XML ilegível: não dá para saber a versão do leiaute ({exc})") from exc
    versao = raiz.get("versao")
    if versao is None:
        return VersaoLeiaute.V1_01
    return VersaoLeiaute(versao)


__all__ = [
    "INICIO_V2_PRODUCAO",
    "PERFIS",
    "PerfilLeiaute",
    "perfil",
    "versao_do_xml",
    "versao_no_ambiente",
    "versao_para_emissao",
]
