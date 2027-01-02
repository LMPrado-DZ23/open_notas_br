"""Interface unificada de representação impressa.

Um documento fiscal não tem "um PDF": tem representações distintas. Modelar como
um único gerador produz layout errado em produção, porque DANFE de NF-e, DANFSe,
cupom de NFC-e e etiqueta de envio têm campos obrigatórios diferentes.

Aqui a representação é escolhida pelo **tipo de documento** e pelo **tipo de
representação** pedido. Quem pede um tipo não implementado recebe erro explícito
de domínio — não um PDF vazio nem um placeholder silencioso.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.danfe.comum import InfoContingencia
from app.danfe.marca_dagua import (
    SituacaoImpressa,
    com_situacao,
    marca_de_previa,
    marca_de_simulacao,
    xml_do_simulador,
)


class ErroRepresentacao(Exception):
    """Base dos erros de representação impressa."""


class ChaveForaDoPadrao(ErroRepresentacao, ValueError):
    """A chave (o `Id` do XML) não dá para virar código de barras."""


class RepresentacaoNaoImplementada(ErroRepresentacao):
    """O tipo de representação ainda não existe para este documento.

    Erro explícito, com o nome do que falta. Nunca devolve documento incompleto:
    representação impressa incompleta é pior que ausência, porque parece válida.
    """


@dataclass(frozen=True, slots=True)
class TipoRepresentacao:
    """Identifica uma representação impressa."""

    documento: str  # nfe | nfce | nfse | cte | mdfe
    formato: str  # danfe | danfe_simplificado | danfse | cupom | dacte | damdfe


@runtime_checkable
class RepresentacaoImpressa(Protocol):
    """Contrato de um gerador de representação."""

    tipo: TipoRepresentacao

    def gerar(self, xml: bytes) -> bytes:
        """Devolve o PDF da representação a partir do XML autorizado."""
        ...


_REGISTRO: dict[TipoRepresentacao, RepresentacaoImpressa] = {}


def registrar(representacao: RepresentacaoImpressa) -> RepresentacaoImpressa:
    """Registra uma representação no catálogo."""
    _REGISTRO[representacao.tipo] = representacao
    return representacao


def disponiveis() -> list[TipoRepresentacao]:
    """Representações registradas, para diagnóstico e OpenAPI."""
    return sorted(_REGISTRO, key=lambda t: (t.documento, t.formato))


def obter(documento: str, formato: str) -> RepresentacaoImpressa:
    """Representação registrada, ou erro explícito do que falta."""
    chave = TipoRepresentacao(documento=documento, formato=formato)
    achada = _REGISTRO.get(chave)
    if achada is None:
        existentes = ", ".join(f"{t.documento}/{t.formato}" for t in disponiveis()) or "nenhuma"
        raise RepresentacaoNaoImplementada(
            f"não existe representação {documento}/{formato}. Disponíveis: {existentes}. "
            "DANFE A4 de NF-e e DACTE/DAMDFE entram nas fases 7 e 8."
        )
    return achada


def _faixa(xml: bytes, simulacao: bool | None) -> bool:
    return xml_do_simulador(xml) if simulacao is None else simulacao


def gerar_com_situacao(
    representacao: RepresentacaoImpressa,
    xml: bytes,
    *,
    situacao: SituacaoImpressa,
    largura_mm: int = 80,
    simulacao: bool | None = None,
    logo: bytes | None = None,
) -> bytes:
    """`representacao.gerar` com a marca d'água da `situacao`. Função de módulo: vai para outra thread ou processo.

    `simulacao` é o mesmo de `gerar`.
    """
    from app.danfe.logo import com_logo
    from app.danfe.nfce_desenho import com_largura

    with (
        com_situacao(situacao),
        marca_de_simulacao(_faixa(xml, simulacao)),
        com_logo(logo),
        com_largura(largura_mm),
    ):
        return representacao.gerar(xml)


def gerar(
    documento: str,
    xml: bytes,
    *,
    formato: str,
    simulacao: bool | None = None,
    contingencia: InfoContingencia | None = None,
    situacao: SituacaoImpressa = SituacaoImpressa.VIGENTE,
    logo: bytes | None = None,
    largura_mm: int = 80,
    previa: bool = False,
) -> bytes:
    """Atalho: gera a representação pedida, com a data do PDF tirada do próprio XML (bytes estáveis).

    `simulacao` é o que o **registro** do documento diz (ambiente `simulacao` do contrato v2): `True` põe a faixa "SEM
    VALOR FISCAL" em cada folha, no lugar da marca de homologação. Toda rota que tem o registro o passa. `None` é só para
    o XML sem registro, em que decide o protocolo dele (`app.danfe.marca_dagua.xml_do_simulador`).
    `contingencia` leva o que o impresso em contingência exige e o XML não traz (protocolo do EPEC, 2ª via da NFC-e
    off-line). `situacao` estampa a marca d'água do documento cancelado,
    substituído ou de situação incerta (`app.danfe.situacao` a decide pelo que está gravado).
    `logo` é o logotipo do emitente (PNG ou JPEG), que só o DANFE A4 imprime. `largura_mm` é a bobina do cupom da
    NFC-e, 80 ou 58 mm; os outros impressos não a usam. `previa` é o papel de treino: sem o texto de "sem protocolo".
    """
    from app.danfe.comum import dados_de_contingencia
    from app.danfe.deterministico import com_momento_do_xml
    from app.danfe.logo import com_logo
    from app.danfe.nfce_desenho import com_largura

    representacao = obter(documento, formato)
    with (
        com_momento_do_xml(xml),
        marca_de_simulacao(_faixa(xml, simulacao)),
        marca_de_previa(previa),
        dados_de_contingencia(contingencia),
        com_situacao(situacao),
        com_logo(logo),
        com_largura(largura_mm),
    ):
        return representacao.gerar(xml)
