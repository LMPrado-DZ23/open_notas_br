"""Número do documento no contrato v2: reaproveitamento depois de rejeição e número explícito (ONB-022/023).

**O que a fonte diz.** MOC 7.0 (NF-e e NFC-e), §5.1.6 "Final do Processamento do Lote": a validação pode
resultar em *rejeição* — "a NF-e será descartada, não sendo armazenada no Banco de Dados podendo ser corrigida
e novamente transmitida" —, *autorização* ou *denegação* — "a NF-e será armazenada no Banco de Dados". Número
rejeitado, portanto, **não** foi consumido no autorizador e pode ir de novo numa nota corrigida; número
denegado foi consumido e não volta. O Anexo I (regra 3B08-100 e tabela de códigos) completa: número
inutilizado é recusado com 206 ("NF-e já está inutilizada"), 205 diz que a NF-e está denegada e 218 que está
cancelada ("NF-e já está cancelada na base de dados da SEFAZ", `data/rejeicoes.json`, fonte `nfe`) — nesses três
casos o autorizador guardou o número, que também não está livre. O 539 ("Duplicidade de NF-e com diferença na
Chave de Acesso") vai além: o número é de outra nota, e a reconsulta da nossa chave (217) não o liberta; a marca
fica em `rejeicao` e a reconsulta não a apaga (`manter_marca_do_numero`). A consulta que responde 217 ("NF-e não consta") é a mesma situação da
rejeição: o autorizador não tem a chave.

Daí as regras daqui:

- **reaproveitamento** (ONB-022): a tentativa nova que aponta para uma anterior `rejeitado`/`erro_envio`
  (`substitui_referencia`) reusa o número dela, se a anterior chegou a ter número, na mesma série, sem protocolo,
  sem 205/206/218/539 e sem outra tentativa que já o tenha reaproveitado. Sem isso o número vira lacuna que exigiria
  inutilização (MOC 7.0 §5.3);
- **número explícito** (ONB-023): só em `regularizacao` e `migracao`, e só se ninguém o usou (documento do
  mesmo emitente, na série e no ambiente) nem ele está numa faixa inutilizada;
- tudo sob **trava** transacional por tenant/modelo/série/ambiente e com a linha da numeração travada antes da
  conferência, para duas requisições simultâneas nunca usarem o mesmo número nem deixarem número perdido.

O contador continua sendo o de `app/nfe/numeracao.py` (o serviço de emissão sempre reserva um número). Para usar
um número escolhido, o contador é ajustado na mesma transação para `max(próximo, número + 1) - 1`: a reserva do
serviço volta a deixá-lo em `max(próximo, número + 1)`. Saldo: nenhum número reservado à toa, e o contador
nunca fica atrás de um número já usado.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import Integer, cast, func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.complementos import (
    ComplementosDoDestinatario,
    ComplementosDoDocumento,
    ComplementosDoItem,
    EmitenteV2In,
)
from app.contrato_v2.contingencia import estado_vigente, sem_campos_de_contingencia
from app.contrato_v2.pedido import PedidoV2In
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.idempotencia_corpo import sem_nulos
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.nfe import numeracao
from app.nfe.pedido import EmitenteIn
from notasbr.chave import cnpj_da_chave

#: Rejeições que dizem que o número **não** está livre no autorizador (Anexo I do MOC 7.0): 205 denegada, 206
#: inutilizada, 218 "NF-e já está cancelada na base de dados da SEFAZ" e 539 "Duplicidade de NF-e com diferença na
#: Chave de Acesso" (`data/rejeicoes.json`, fonte `nfe`). No 539 o número é de **outra** nota: a reconsulta da nossa
#: chave responde 217, mas isso não o devolve. (O 204, duplicidade com a mesma chave, não prende: a chave era a nossa.)
CSTAT_NUMERO_PRESO = frozenset({"205", "206", "218", "539"})
#: Inutilização homologada (102) ou já existente no autorizador (256): a faixa está fora de uso.
CSTAT_INUTILIZADA = ("102", "256")


class PedidoV2NumeradoIn(PedidoV2In):
    """Pedido v2 com número explícito opcional (ONB-023). Emissão normal não manda número."""

    numero: int | None = Field(
        default=None,
        ge=1,
        le=999_999_999,
        description=(
            "número escolhido pelo cliente; só com `finalidade_numero` (regularização de contingência ou "
            "migração de outro emissor). Número já usado ou inutilizado → 409 NUMERO_EM_USO"
        ),
    )
    finalidade_numero: Literal["regularizacao", "migracao"] | None = Field(
        default=None, description="obrigatório com `numero`; proibido sem ele"
    )


#: Já existiam no contrato (respondiam 409) e sempre entraram no hash como `null`: continuam entrando.
CAMPOS_SEMPRE_NO_HASH = frozenset({"entrega", "autXML", "compra", "DFeReferenciado"})
#: Campos acrescentados ao pedido depois de haver referências gravadas (ONB-023, ONB-102 e ONB-103). Ausentes, não
#: entram no hash de idempotência.
CAMPOS_OPCIONAIS = (
    "numero",
    "finalidade_numero",
    "gPgtoVinc",
    "cana",
    "cIndOp",
    *(c for c in ComplementosDoDocumento.model_fields if c not in CAMPOS_SEMPRE_NO_HASH),
)
#: Idem, dentro do emitente, do destinatário, de cada item e do total (NT 2026.005 v1.01, NT 2026.008 v1.02 e
#: `app.contrato_v2.complementos`).
CAMPOS_OPCIONAIS_DO_EMITENTE = (
    "tpRegimeIBSCBS",
    *(campo for campo in EmitenteV2In.model_fields if campo not in EmitenteIn.model_fields),
)
CAMPOS_OPCIONAIS_DO_DESTINATARIO = tuple(ComplementosDoDestinatario.model_fields)
CAMPOS_OPCIONAIS_DO_ITEM = (
    "vUnComLiq_dec",
    "cAtivSN",
    "ICMSPrevistoPagtoAntecip",
    "infProdNFF",
    *(c for c in ComplementosDoItem.model_fields if c not in CAMPOS_SEMPRE_NO_HASH),
)
CAMPOS_OPCIONAIS_DO_TOTAL = ("vProdLiqTot_cents", "retTrib")


def _sem_ausentes(dados: dict[str, Any], opcionais: tuple[str, ...]) -> dict[str, Any]:
    return {c: v for c, v in dados.items() if not (c in opcionais and v is None)}


def representacao_canonica(dados: dict[str, Any]) -> dict[str, Any]:
    """O pedido como entra no hash: sem os campos que o contrato ganhou depois, quando não foram informados.

    Referências gravadas antes desta versão têm o hash do pedido sem essas chaves; com elas em `None` a mesma
    repetição viraria `IDEMPOTENCIA_CONFLITO`. Informado, o campo entra no hash e muda o pedido.
    """
    canonica = _sem_ausentes(sem_campos_de_contingencia(dados), CAMPOS_OPCIONAIS)
    canonica["emitente"] = _sem_ausentes(dados["emitente"], CAMPOS_OPCIONAIS_DO_EMITENTE)
    if dados.get("destinatario") is not None:
        canonica["destinatario"] = _sem_ausentes(
            dados["destinatario"], CAMPOS_OPCIONAIS_DO_DESTINATARIO
        )
    canonica["total"] = _sem_ausentes(dados["total"], CAMPOS_OPCIONAIS_DO_TOTAL)
    canonica["itens"] = [_sem_ausentes(i, CAMPOS_OPCIONAIS_DO_ITEM) for i in dados["itens"]]
    return canonica


def representacao_anterior(dados: dict[str, Any]) -> dict[str, object]:
    """O mesmo pedido como era gravado quando `transp`, `pag` e `indIEDest` podiam faltar.

    Faltando, o motor escrevia `modFrete` 9, `tPag` 01 no valor da nota e `indIEDest` pela presença da IE. O cliente que
    repete a referência, agora com os campos declarados nesses mesmos valores, está repetindo o mesmo pedido.
    """
    anterior = {**dados}
    if sem_nulos(dados["transp"]) == {"modFrete": "9"}:
        anterior["transp"] = None
    if sem_nulos(dados["pag"]) == {
        "detPag": [{"tPag": "01", "vPag_cents": dados["total"]["vNF_cents"]}]
    }:
        anterior["pag"] = None
    destinatario = dados["destinatario"]
    if destinatario is not None and destinatario["indIEDest"] == (
        "1" if destinatario["IE"] else "9"
    ):
        anterior["destinatario"] = {**destinatario, "indIEDest": None}
    return anterior


def conferir_numero_explicito(pedido: PedidoV2NumeradoIn) -> None:
    if (pedido.numero is None) != (pedido.finalidade_numero is None):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="`numero` e `finalidade_numero` vão juntos: número explícito só em regularização ou migração",
            detalhes=[
                {
                    "campo": "numero" if pedido.numero is None else "finalidade_numero",
                    "esperado": "presente junto com o outro",
                    "recebido": None,
                }
            ],
        )


def manter_marca_do_numero(
    anterior: dict[str, object] | None, nova: dict[str, object]
) -> dict[str, object]:
    """`rejeicao` que fica depois de uma reconsulta 217: a nova, salvo se a anterior prende o número (539, etc.)."""
    if (anterior or {}).get("cStat") in CSTAT_NUMERO_PRESO:
        return anterior or nova
    return nova


async def numero_reaproveitavel(
    db: AsyncSession,
    *,
    anterior: DocumentoV2,
    documento_anterior: FiscalDocument | None,
    emitente: str,
    tp_amb: str,
    serie: int,
) -> int | None:
    """Número da tentativa anterior, se a fonte permite usá-lo de novo (MOC 7.0 §5.1.6) na mesma sequência."""
    if documento_anterior is None or documento_anterior.protocolo or not documento_anterior.numero:
        return None
    if (
        int(documento_anterior.serie or 0) != serie
        or cnpj_da_chave(documento_anterior.chave) != emitente
        or tp_amb_do_contrato_v2(anterior.ambiente) != tp_amb
    ):
        return None
    if (anterior.rejeicao or {}).get("cStat") in CSTAT_NUMERO_PRESO:
        return None
    ja_reaproveitado = await db.scalar(
        select(DocumentoV2.id).where(
            DocumentoV2.tenant_id == anterior.tenant_id,
            DocumentoV2.modelo == anterior.modelo,
            DocumentoV2.substitui_referencia == anterior.referencia,
        )
    )
    if ja_reaproveitado is not None:
        return None
    return int(documento_anterior.numero)


#: Tentativas que terminaram sem nota (MOC 7.0 §5.1.6): o número delas não foi consumido no autorizador.
DESCARTADAS = frozenset({"rejeitado", "erro_envio"})


async def documentos_descartados_da_cadeia(
    db: AsyncSession, anterior: DocumentoV2
) -> tuple[uuid.UUID, ...]:
    """Documentos das tentativas descartadas da cadeia de substituição que termina em `anterior`.

    A rejeitada A cede o número à substituta B; se B também é rejeitada, a substituta C reaproveita o mesmo
    número — e o documento de A, ainda com ele, não pode contar como uso. Só entram tentativas `rejeitado` ou
    `erro_envio` sem protocolo e sem marca de número preso (205/206/218/539: o número é do autorizador ou de outra nota): documento autorizado, em processamento ou fora da cadeia continua bloqueando.
    """
    descartados: list[uuid.UUID] = []
    vistas: set[uuid.UUID] = set()
    atual: DocumentoV2 | None = anterior
    while atual is not None and atual.id not in vistas:
        vistas.add(atual.id)
        documento = (
            await db.get(FiscalDocument, atual.fiscal_document_id)
            if atual.fiscal_document_id
            else None
        )
        preso = (atual.rejeicao or {}).get("cStat") in CSTAT_NUMERO_PRESO
        if (
            estado_vigente(atual) in DESCARTADAS
            and documento is not None
            and not documento.protocolo
            and not preso
        ):
            descartados.append(documento.id)
        atual = (
            await db.scalar(
                select(DocumentoV2).where(
                    DocumentoV2.tenant_id == atual.tenant_id,
                    DocumentoV2.modelo == atual.modelo,
                    DocumentoV2.referencia == atual.substitui_referencia,
                )
            )
            if atual.substitui_referencia
            else None
        )
    return tuple(descartados)


async def _numero_livre(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    emitente: str,
    tp_amb: str,
    tipo_documento: str,
    modelo: str,
    serie: int,
    numero: int,
    exceto: tuple[uuid.UUID, ...],
) -> bool:
    usado = await db.scalar(
        select(FiscalDocument.id)
        .where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento == tipo_documento,
            FiscalDocument.serie == str(serie),
            FiscalDocument.numero == str(numero),
            numeracao.documento_da_identidade(emitente=emitente, ambiente=tp_amb),
            FiscalDocument.id.not_in(exceto or (uuid.UUID(int=0),)),
        )
        .limit(1)
    )
    if usado is not None:
        return False
    return not await numero_inutilizado(
        db,
        tenant_id=tenant_id,
        emitente=emitente,
        tp_amb=tp_amb,
        modelo=modelo,
        serie=serie,
        numero=numero,
    )


async def numero_inutilizado(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    emitente: str,
    tp_amb: str,
    modelo: str,
    serie: int,
    numero: int,
) -> bool:
    """O número está numa faixa inutilizada pela identidade (homologada ou já existente no autorizador)."""
    inutilizado = await db.scalar(
        select(NfeInutilizacao.id)
        .where(
            NfeInutilizacao.tenant_id == tenant_id,
            NfeInutilizacao.modelo == modelo,
            cast(NfeInutilizacao.serie, Integer) == serie,
            NfeInutilizacao.cstat.in_(CSTAT_INUTILIZADA),
            numeracao.inutilizacao_da_identidade(emitente=emitente, ambiente=tp_amb),
            cast(NfeInutilizacao.numero_inicial, Integer) <= numero,
            cast(NfeInutilizacao.numero_final, Integer) >= numero,
        )
        .limit(1)
    )
    return inutilizado is not None


async def preparar(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    emitente: str,
    tipo_documento: str,
    modelo: str,
    serie: int,
    tp_amb: str,
    numero: int,
    explicito: bool,
    exceto: tuple[uuid.UUID, ...] = (),
) -> int | None:
    """Trava a série, confere o número e ajusta o contador. Chamar na transação da emissão, logo antes dela.

    Devolve o número a usar, ou `None` quando o reaproveitamento não é mais possível (outra tentativa o
    tomou): aí a emissão segue com a reserva normal. Número explícito ocupado é `409 NUMERO_EM_USO`.
    """
    await travar(db, tenant_id, f"v2num:{modelo}:{serie}:{tp_amb}")
    # Trava a linha do contador antes de conferir: uma reserva concorrente que já pegou o número ainda não
    # gravou o documento, mas segura a linha até o commit.
    await numeracao.travar_contador(
        db, tenant_id, emitente=emitente, ambiente=tp_amb, serie=serie, modelo=int(modelo)
    )
    livre = await _numero_livre(
        db,
        tenant_id=tenant_id,
        emitente=emitente,
        tp_amb=tp_amb,
        tipo_documento=tipo_documento,
        modelo=modelo,
        serie=serie,
        numero=numero,
        exceto=exceto,
    )
    if not livre:
        if explicito:
            raise ErroDeCliente(
                CodigoErro.NUMERO_EM_USO,
                detalhe=f"o número {numero} da série {serie} já foi usado ou está inutilizado",
                numero=numero,
                serie=serie,
            )
        return None
    coluna = NumeracaoIdentidade.__table__.c.proximo_numero
    await db.execute(
        update(NumeracaoIdentidade)
        .where(
            NumeracaoIdentidade.tenant_id == tenant_id,
            NumeracaoIdentidade.cnpj_emitente == emitente,
            NumeracaoIdentidade.ambiente == tp_amb,
            NumeracaoIdentidade.serie == serie,
            NumeracaoIdentidade.modelo == int(modelo),
        )
        .values(proximo_numero=func.greatest(coluna, literal(numero + 1)) - 1)
    )
    return numero


__all__ = [
    "CSTAT_NUMERO_PRESO",
    "PedidoV2NumeradoIn",
    "conferir_numero_explicito",
    "manter_marca_do_numero",
    "numero_inutilizado",
    "numero_reaproveitavel",
    "preparar",
]
