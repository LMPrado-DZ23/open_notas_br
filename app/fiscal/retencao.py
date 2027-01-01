"""Motor de retenção fiscal: política **versionada**, com base legal e bloqueios — nunca "apaga após 5 anos".

O `app/core/retencao.py` respondia uma pergunta só ("quando posso apagar?"). Este módulo responde o que a operação
real exige, e o Adendo F7 pediu:

- **base legal** da retenção, com dispositivo e arquivo (hash) da fonte;
- **marco inicial** da contagem;
- **prazo** aplicável, e o que acontece com decadência/prescrição;
- **data estimada de elegibilidade** para eliminação;
- **legal hold** (fiscalização, processo, litígio) que **bloqueia** eliminação;
- **suspensão/interrupção** quando pertinente;
- **revisão fiscal obrigatória** quando o prazo não puder ser determinado — o motor **não inventa** prazo;
- **piso legal**: configuração administrativa nunca reduz prazo obrigatório.

As fontes foram lidas dos arquivos em `sources/` e registradas em `sources/manifest.yaml`:

| Dispositivo | Texto relevante (lido do arquivo) |
|---|---|
| CTN art. 150, § 4º | homologação em **cinco anos**, contados do **fato gerador** |
| CTN art. 150, § 5º | dolo/fraude/simulação: conta na forma do art. 173, I |
| CTN art. 173 | direito de constituir o crédito extingue-se após **5 (cinco) anos** |
| CTN art. 174 | cobrança prescreve em **cinco anos** da constituição definitiva |
| CTN art. 195 | não há limite ao exame de "livros, arquivos, documentos" |
| Ajuste SINIEF 07/05, cláusula décima | emitente mantém a NF-e em arquivo digital "pelo prazo estabelecido na legislação tributária" |
| Ajuste SINIEF 07/05, cl. 4ª, § 3º, II | a chave identifica a NF-e "pelo prazo decadencial" |
| LGPD art. 16 | dados eliminados após o término do tratamento, **autorizada a conservação** nas hipóteses legais |

**O que este módulo NÃO faz:** exclusão automática. Ele calcula elegibilidade e bloqueios; a eliminação é ato
posterior, auditado, e só passa quando `pode_eliminar` devolve `True` com motivo vazio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from app.core.fiscal import hoje_em_brasilia

#: Fontes, com hash do conteúdo normalizado (o git reescreve fim de linha no checkout).
FONTES: dict[str, tuple[str, str]] = {
    "ctn": (
        "sources/oficiais/insumos-2026-12-03/legislacao/ctn-l5172-compilado.htm",
        "2f28b149c4bb5b1ae40d7ba31a0e90b5e9fca1cf95768b374b5d09f67d805f25",
    ),
    "lgpd": (
        "sources/oficiais/insumos-2026-12-04/lgpd-l13709-compilado.htm",
        "9818998f65a691935fa40d09adea6cff546ff156a9779f3d404cdae275a9ffe2",
    ),
    "ajuste_sinief_07_05": (
        "sources/oficiais/insumos-2026-12-04/ajuste-sinief-07-2005.htm",
        "124a344d8d806070b33cb699fe4630823d213380ca25759d048e5b277c4f248a",
    ),
    "moc_nfe": (
        "sources/oficiais/insumos-2026-12-03/nfe/manuais/MOC-MOC-verso-7.0-NF-e-e-NFC-e.pdf",
        "f812d229cc3cb9c237fecdfdf9577b8b6884efaab541a8ad2a0633d9eed4194a",
    ),
}


class MarcoInicial(StrEnum):
    """De onde a contagem começa. O dispositivo escolhe o marco, não o gosto de quem configura."""

    EMISSAO = "emissao"  #: fato gerador — CTN art. 150, § 4º
    EXERCICIO_SEGUINTE = "exercicio_seguinte"  #: art. 173, I — dolo/fraude/simulação
    CONSTITUICAO_DEFINITIVA = "constituicao_definitiva"  #: art. 174 — prescrição da cobrança
    AUTORIZACAO = "autorizacao"  #: data do protocolo de autorização


class TipoObrigacao(StrEnum):
    FISCAL = "fiscal"
    TRABALHISTA = "trabalhista"
    PREVIDENCIARIA = "previdenciaria"
    CIVIL = "civil"


class RevisaoFiscalNecessaria(Exception):
    """O motor **não** sabe o prazo para este caso. Vai para revisão humana, não para um número inventado."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class PoliticaRetencao:
    """Uma política versionada. `versao` muda quando a regra muda — e o histórico é append-only no banco."""

    identificador: str
    versao: int
    documento: str
    tributo: str
    jurisdicao: str
    tipo_obrigacao: TipoObrigacao
    base_legal: str
    dispositivos: tuple[str, ...]
    fontes: tuple[str, ...]
    marco_inicial: MarcoInicial
    prazo_anos: int
    #: `True` quando o prazo decorre de lei e **não pode** ser reduzido por configuração.
    piso_legal: bool = True
    vigencia_inicio: date = date(2026, 1, 1)
    vigencia_fim: date | None = None

    def __post_init__(self) -> None:
        if self.prazo_anos < 1:
            raise ValueError("prazo de retenção precisa ser de ao menos 1 ano")
        if not self.dispositivos:
            raise ValueError("política sem dispositivo citado é regra inventada")
        if not self.fontes:
            raise ValueError("política sem fonte registrada é regra inventada")
        for chave in self.fontes:
            if chave not in FONTES:
                raise ValueError(f"fonte desconhecida: {chave}")

    def vigente_em(self, quando: date) -> bool:
        if quando < self.vigencia_inicio:
            return False
        return self.vigencia_fim is None or quando <= self.vigencia_fim


@dataclass(slots=True)
class LegalHold:
    """Bloqueio por fiscalização, processo ou litígio. Enquanto ativo, **nada** é eliminado."""

    identificador: str
    motivo: str
    desde: date
    processo: str | None = None
    ativo: bool = True


@dataclass(frozen=True, slots=True)
class Elegibilidade:
    """Resposta do motor para um documento concreto."""

    eliminavel: bool
    data_elegivel: date | None
    marco: date | None
    motivo_bloqueio: str | None = None
    dispositivos: tuple[str, ...] = ()
    suspenso_por: str | None = None
    requer_revisao: bool = False
    detalhes: dict[str, str] = field(default_factory=dict)


def inicio_da_contagem(
    politica: PoliticaRetencao, *, emitido_em: date, autorizado_em: date | None = None
) -> date:
    """Data em que a contagem começa, conforme o **dispositivo** da política."""
    if politica.marco_inicial is MarcoInicial.EMISSAO:
        return emitido_em
    if politica.marco_inicial is MarcoInicial.AUTORIZACAO:
        if autorizado_em is None:
            raise RevisaoFiscalNecessaria(
                "política conta da autorização, e a data de autorização não está registrada"
            )
        return autorizado_em
    if politica.marco_inicial is MarcoInicial.EXERCICIO_SEGUINTE:
        return date(emitido_em.year + 1, 1, 1)
    # CONSTITUICAO_DEFINITIVA: sem data de constituição não há como contar. Revisão, não palpite.
    raise RevisaoFiscalNecessaria(
        "política conta da constituição definitiva do crédito e essa data não existe para este documento"
    )


def data_elegivel(politica: PoliticaRetencao, *, inicio: date) -> date:
    """Primeiro dia em que a eliminação é permitida, na leitura conservadora do dispositivo.

    Para prazo em anos contados de um marco, o dia elegível é 1º de janeiro do ano seguinte ao último ano do prazo:
    guardar um exercício a mais custa disco; eliminar antes é infração.
    """
    return date(inicio.year + politica.prazo_anos + 1, 1, 1)


def avaliar(
    politica: PoliticaRetencao,
    *,
    emitido_em: date,
    hoje: date | None = None,
    autorizado_em: date | None = None,
    holds: tuple[LegalHold, ...] = (),
    suspensao: tuple[date, date] | None = None,
    dolo_fraude_simulacao: bool = False,
) -> Elegibilidade:
    """Decide se o documento pode ser eliminado **hoje**, com o motivo de cada bloqueio."""
    referencia = hoje or hoje_em_brasilia()

    if dolo_fraude_simulacao and politica.marco_inicial is MarcoInicial.EMISSAO:
        # CTN art. 150, § 5º: nesse caso conta na forma do art. 173, I — o exercício seguinte, não o fato gerador.
        politica = PoliticaRetencao(
            identificador=politica.identificador,
            versao=politica.versao,
            documento=politica.documento,
            tributo=politica.tributo,
            jurisdicao=politica.jurisdicao,
            tipo_obrigacao=politica.tipo_obrigacao,
            base_legal=politica.base_legal + " c/c CTN art. 150, § 5º",
            dispositivos=(*politica.dispositivos, "CTN art. 150, § 5º"),
            fontes=politica.fontes,
            marco_inicial=MarcoInicial.EXERCICIO_SEGUINTE,
            prazo_anos=politica.prazo_anos,
            piso_legal=politica.piso_legal,
            vigencia_inicio=politica.vigencia_inicio,
            vigencia_fim=politica.vigencia_fim,
        )

    inicio = inicio_da_contagem(politica, emitido_em=emitido_em, autorizado_em=autorizado_em)
    limite = data_elegivel(politica, inicio=inicio)

    if suspensao is not None:
        # Suspensão/interrupção empurra o limite pelos dias suspensos — nunca para trás.
        dias = (suspensao[1] - suspensao[0]).days
        if dias > 0:
            limite = date.fromordinal(limite.toordinal() + dias)

    ativos = tuple(item for item in holds if item.ativo)
    if ativos:
        return Elegibilidade(
            eliminavel=False,
            data_elegivel=limite,
            marco=inicio,
            motivo_bloqueio="legal hold ativo: eliminação bloqueada até a liberação",
            dispositivos=politica.dispositivos,
            suspenso_por=ativos[0].identificador,
            detalhes={"processo": ativos[0].processo or "", "motivo": ativos[0].motivo},
        )

    if referencia < limite:
        return Elegibilidade(
            eliminavel=False,
            data_elegivel=limite,
            marco=inicio,
            motivo_bloqueio=(
                f"prazo de guarda legal em curso ({politica.base_legal}): "
                f"elegível a partir de {limite.isoformat()}"
            ),
            dispositivos=politica.dispositivos,
        )

    return Elegibilidade(
        eliminavel=True,
        data_elegivel=limite,
        marco=inicio,
        dispositivos=politica.dispositivos,
    )


#: Catálogo inicial de políticas. Cada uma cita dispositivo e fonte; sem isso, `PoliticaRetencao` recusa.
POLITICAS: tuple[PoliticaRetencao, ...] = (
    PoliticaRetencao(
        identificador="nfe-55-federal",
        versao=1,
        documento="NF-e (modelo 55)",
        tributo="ICMS",
        jurisdicao="BR",
        tipo_obrigacao=TipoObrigacao.FISCAL,
        base_legal="CTN art. 150, § 4º (homologação em cinco anos do fato gerador)",
        dispositivos=(
            "CTN art. 150, § 4º",
            "CTN art. 173",
            "Ajuste SINIEF 07/05, cláusula décima",
            "Ajuste SINIEF 07/05, cláusula quarta, § 3º, II",
        ),
        fontes=("ctn", "ajuste_sinief_07_05"),
        marco_inicial=MarcoInicial.EMISSAO,
        prazo_anos=5,
    ),
    PoliticaRetencao(
        identificador="nfse-nacional",
        versao=1,
        documento="NFS-e (padrão nacional)",
        tributo="ISS",
        jurisdicao="BR",
        tipo_obrigacao=TipoObrigacao.FISCAL,
        base_legal="CTN art. 173 (constituição do crédito em cinco anos)",
        dispositivos=("CTN art. 173", "CTN art. 195"),
        fontes=("ctn",),
        marco_inicial=MarcoInicial.EMISSAO,
        prazo_anos=5,
    ),
)


def politica_para(documento: str, *, quando: date | None = None) -> PoliticaRetencao:
    """A política vigente para o documento. Sem política vigente, é **revisão fiscal**, não chute."""
    referencia = quando or hoje_em_brasilia()
    candidatas = [
        item for item in POLITICAS if item.documento == documento and item.vigente_em(referencia)
    ]
    if not candidatas:
        raise RevisaoFiscalNecessaria(
            f"sem política de retenção vigente para {documento!r} em {referencia.isoformat()}: "
            "encaminhado à revisão fiscal responsável"
        )
    return max(candidatas, key=lambda item: item.versao)


def prazo_efetivo(politica: PoliticaRetencao, *, configurado_anos: int | None = None) -> int:
    """Aplica o piso legal: configuração administrativa **não** reduz prazo obrigatório."""
    if configurado_anos is None:
        return politica.prazo_anos
    if politica.piso_legal:
        return max(configurado_anos, politica.prazo_anos)
    return configurado_anos


__all__ = [
    "FONTES",
    "POLITICAS",
    "Elegibilidade",
    "LegalHold",
    "MarcoInicial",
    "PoliticaRetencao",
    "RevisaoFiscalNecessaria",
    "TipoObrigacao",
    "avaliar",
    "data_elegivel",
    "inicio_da_contagem",
    "politica_para",
    "prazo_efetivo",
]
