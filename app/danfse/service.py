"""Serviço do DANFSe: o oficial do ADN quando ele responde, a geração própria como reserva.

O manual do ADN v2.1 (seção 1.5, `GET /danfse/{chaveAcesso}`) documenta o DANFSe gerado pelo Sistema Nacional para
qualquer NFS-e que conste no ADN. Ele é a representação oficial; a geração própria (`gerar_pdf_do_documento`)
continua sendo a reserva quando o ADN falha, não tem a nota ou não há cliente para consultá-lo. Quem chama sabe qual
saiu (`DanfseObtido.origem`) e, na reserva, por quê.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from app.danfe.deterministico import com_momento_do_xml
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from app.db.models.invoice import FiscalDocument
from app.nfse.errors import ErroSefin

OrigemDanfse = Literal["adn", "propria"]


class ErroDanfse(Exception):
    """Não foi possível gerar o DANFSe."""


def gerar_pdf_do_documento(documento: FiscalDocument) -> bytes:
    """Gera o PDF a partir do XML autorizado do documento.

    Só o XML **autorizado** serve: o DANFSe representa documento autorizado, não
    rascunho. Se o documento ainda não foi autorizado, o erro diz isso em vez de
    gerar PDF de nota inexistente.
    """
    xml = documento.xml_autorizado
    if not xml:
        raise ErroDanfse(
            "documento sem XML autorizado: o DANFSe representa a NFS-e autorizada, "
            "não a DPS enviada"
        )
    dados = parse_danfse(xml)
    with com_momento_do_xml(xml):
        return gerar_danfse(dados)


class FonteDanfse(Protocol):
    """O cliente do ADN (ou o dublê) que sabe buscar o DANFSe oficial pela chave."""

    def danfse(self, chave: str) -> bytes | None: ...


@dataclass(frozen=True, slots=True)
class DanfseObtido:
    """O PDF e de onde ele veio; `motivo_reserva` diz por que não foi o do ADN.

    O motivo é um código curto em ASCII porque viaja em cabeçalho HTTP: `sem-cliente-adn`, `sem-chave`, `adn-sem-nfse`
    ou `adn-<tipo do erro>` (`adn-indisponivel`, `adn-autenticacao`, `adn-rejeicao`, `adn-resposta_invalida`...).
    """

    pdf: bytes
    origem: OrigemDanfse
    motivo_reserva: str | None = None


def obter_danfse(documento: FiscalDocument, fonte: FonteDanfse | None) -> DanfseObtido:
    """O DANFSe do ADN; se ele falhar ou não tiver a nota, o gerado aqui a partir do XML autorizado.

    Só a recusa do ADN (`ErroSefin`: indisponível, autenticação, rejeição ou resposta sem PDF) cai na reserva. Falha
    da geração própria continua sendo `ErroDanfse`, como antes.
    """
    if fonte is None:
        motivo = "sem-cliente-adn"
    elif not documento.chave:
        motivo = "sem-chave"
    else:
        try:
            oficial = fonte.danfse(documento.chave)
        except ErroSefin as exc:
            motivo = f"adn-{exc.tipo.value}"
        else:
            if oficial is not None:
                return DanfseObtido(oficial, "adn")
            motivo = "adn-sem-nfse"
    return DanfseObtido(gerar_pdf_do_documento(documento), "propria", motivo)
