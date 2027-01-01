"""Serviço do DANFSe: a geração própria e, só com a base configurada pelo operador, o PDF do ADN.

O manual do ADN v2.1 (seção 1.5, `GET /danfse/{chaveAcesso}`) documenta o DANFSe gerado pelo Sistema Nacional, mas a base
da rota não tem fonte versionada: por padrão nada é consultado (`app/nfse/danfse_adn.py`) e o PDF é o
`gerar_do_xml`. Quem chama sabe qual saiu (`DanfseObtido.origem`) e, na geração própria, por quê.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal, Protocol

from app.contrato_v2.previa import URL_QR_PREVIA
from app.danfe.deterministico import com_momento_do_xml
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.logo import com_logo
from app.danfe.marca_dagua import SituacaoImpressa, com_situacao, marca_de_simulacao
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from app.db.models.invoice import FiscalDocument
from app.nfse.errors import ErroSefin
from app.nfse.executor import em_thread
from notasbr.erros import XmlInvalido

OrigemDanfse = Literal["adn", "propria"]


class ErroDanfse(Exception):
    """Não foi possível gerar o DANFSe."""


def gerar_do_xml(
    xml: str | None,
    *,
    situacao: SituacaoImpressa = SituacaoImpressa.VIGENTE,
    simulacao: bool = False,
    logo: bytes | None = None,
    previa: bool = False,
) -> bytes:
    """Gera o PDF a partir do XML autorizado.

    Só o XML **autorizado** serve: o DANFSe representa documento autorizado, não
    rascunho. Se o documento ainda não foi autorizado, o erro diz isso em vez de
    gerar PDF de nota inexistente. `situacao` é a marca d'água (NT 008 v1.03.01, itens 2.5.1 e 2.5.2).
    `simulacao` vem do registro do documento, nunca do XML: põe a faixa "SEM VALOR FISCAL" no lugar do aviso de
    homologação, que a NT 008 (2.4.3) só exige da nota gerada em produção restrita. `previa` é o papel de treino: o QR
    Code não leva à consulta pública.
    """
    if not xml:
        raise ErroDanfse(
            "documento sem XML autorizado: o DANFSe representa a NFS-e autorizada, "
            "não a DPS enviada"
        )
    try:
        dados = parse_danfse(xml)
    except XmlInvalido as exc:
        raise ErroDanfse("o XML autorizado guardado é ilegível: não há DANFSe a gerar") from exc
    if previa:
        # Não é nota de ambiente algum: o campo sai com o traço da NT 008 para campo sem informação.
        dados = replace(dados, qr_code_url=URL_QR_PREVIA, tipo_ambiente="")
    with (
        com_momento_do_xml(xml),
        com_situacao(situacao),
        marca_de_simulacao(simulacao),
        com_logo(logo),
    ):
        return gerar_danfse(dados, simulacao=simulacao)


class FonteDanfse(Protocol):
    """O cliente do ADN (ou o dublê) que sabe buscar o DANFSe oficial pela chave."""

    def danfse(self, chave: str) -> bytes | None: ...


@dataclass(frozen=True, slots=True)
class DanfseObtido:
    """O PDF e de onde ele veio; `motivo_reserva` diz por que não foi o do ADN.

    O motivo é um código curto em ASCII porque viaja em cabeçalho HTTP: os de `app/nfse/danfse_adn.py` (sem consulta),
    `sem-chave`, `nota-nao-vigente`, `adn-sem-nfse` ou `adn-<tipo do erro>` (`adn-indisponivel`, `adn-autenticacao`, `adn-rejeicao`...).
    """

    pdf: bytes
    origem: OrigemDanfse
    motivo_reserva: str | None = None


async def obter_danfse(
    documento: FiscalDocument,
    fonte: FonteDanfse | None,
    *,
    sem_fonte: str = "",
    situacao: SituacaoImpressa = SituacaoImpressa.VIGENTE,
    simulacao: bool = False,
    logo: bytes | None = None,
) -> DanfseObtido:
    """O DANFSe do ADN; se ele falhar ou não tiver a nota, o gerado aqui a partir do XML autorizado.

    Só a recusa do ADN (`ErroSefin`: indisponível, autenticação, rejeição ou resposta sem PDF) cai na reserva. Falha
    da geração própria continua sendo `ErroDanfse`. `sem_fonte` é o motivo de não haver `fonte`.
    """
    if fonte is None:
        motivo = sem_fonte
    elif not documento.chave:
        motivo = "sem-chave"
    else:
        try:
            oficial = await em_thread(fonte.danfse, documento.chave)
        except ErroSefin as exc:
            motivo = f"adn-{exc.tipo.value}"
        else:
            if oficial is not None:
                return DanfseObtido(oficial, "adn")
            motivo = "adn-sem-nfse"
    pdf = await gerar_pdf(
        gerar_do_xml, documento.xml_autorizado, situacao=situacao, simulacao=simulacao, logo=logo
    )
    return DanfseObtido(pdf, "propria", motivo)
