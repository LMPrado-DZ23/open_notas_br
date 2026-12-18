"""Visão por chave dos documentos recebidos: gravar sem duplicar, listar por cursor, ler o controle de NSU.

Regras de atualização de uma chave já gravada (escopo tenant + modelo + interessado + ambiente):

1. **resumo → completo**: a `nfeProc` que chega depois da ciência atualiza a mesma linha (`tipo = completo`,
   `xml_completo`, campos lidos da nota inteira). O resumo continua guardado em `xml_resumo`;
2. **resumo mais novo** (NSU maior) só atualiza os campos enquanto a linha ainda é resumo: a nota inteira é a
   fonte mais completa;
3. **cancelada é final**: `cSitNFe = 3` no resumo ou o evento 110111 registrado marcam a linha como cancelada, e
   nada a desfaz;
4. `nsu` é o maior NSU que alterou a linha — a listagem por cursor devolve de novo o documento que mudou.

Isolamento: toda consulta filtra por `tenant_id`; a chave de outro tenant é indistinguível de chave inexistente.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.distribuicao_dfe import (
    DistribuicaoDfeControle,
    DistribuicaoDfeDocumento,
    tipo_do_interessado,
)
from app.db.models.documento_recebido import DocumentoRecebido
from app.recebidos import leitura_cte, leitura_mdfe, leitura_nfe
from app.recebidos.conteudo import EventoRecebido, NotaRecebida

MODELO_NFE = "nfe"
MODELO_MDFE = "mdfe"
MODELO_CTE = "cte"
#: Leitor do conteúdo distribuído, por modelo: relê os eventos gravados para o detalhe.
LEITORES: dict[str, Callable[[bytes], NotaRecebida | EventoRecebido]] = {
    MODELO_NFE: leitura_nfe.ler,
    MODELO_MDFE: leitura_mdfe.ler,
    MODELO_CTE: leitura_cte.ler,
}
DIRECAO_RECEBIDO = "recebido"
#: Filtro de manifestação que pede as linhas ainda sem manifestação.
SEM_MANIFESTACAO = "nenhuma"


class CursorInvalido(ValueError):
    """O cursor não foi emitido por esta API (base64 ou conteúdo fora do formato)."""


@dataclass(frozen=True, slots=True)
class Escopo:
    """Escopo de um NSU no autorizador: interessado e ambiente, dentro do tenant."""

    tenant_id: uuid.UUID
    cnpj: str
    ambiente: str
    modelo: str = MODELO_NFE

    @property
    def tipo(self) -> str:
        """`CPF` (11 dígitos) ou `CNPJ` (14): o escopo é (tipo, documento), gravado em `tipo_interessado`."""
        return tipo_do_interessado(self.cnpj)


@dataclass(frozen=True, slots=True)
class Filtros:
    ambiente: str | None = None
    interessado: str | None = None
    emitente: str | None = None
    situacao: str | None = None
    manifestacao: str | None = None
    tipo: str | None = None
    emitido_de: datetime | None = None
    emitido_ate: datetime | None = None


async def _linha(
    sessao: AsyncSession, escopo: Escopo, chave: str, lote: dict[str, DocumentoRecebido]
) -> DocumentoRecebido | None:
    """A linha da chave: a do lote em andamento (ainda não gravada) ou a do banco."""
    if chave in lote:
        return lote[chave]
    achada = await sessao.scalar(
        select(DocumentoRecebido).where(
            DocumentoRecebido.tenant_id == escopo.tenant_id,
            DocumentoRecebido.modelo == escopo.modelo,
            DocumentoRecebido.tipo_interessado == escopo.tipo,
            DocumentoRecebido.cnpj == escopo.cnpj,
            DocumentoRecebido.ambiente == escopo.ambiente,
            DocumentoRecebido.chave == chave,
        )
    )
    if achada is not None:
        lote[chave] = achada
    return achada


def _copiar(linha: DocumentoRecebido, nota: NotaRecebida) -> None:
    linha.emitente_documento = nota.emitente_documento
    linha.emitente_nome = nota.emitente_nome
    linha.emissao = nota.emissao
    linha.valor = nota.valor
    linha.protocolo = nota.protocolo
    linha.autorizado_em = nota.autorizado_em


async def aplicar_nota(
    sessao: AsyncSession,
    escopo: Escopo,
    *,
    nsu: str,
    nota: NotaRecebida,
    xml: str,
    lote: dict[str, DocumentoRecebido],
) -> DocumentoRecebido | None:
    """Cria a linha da chave ou atualiza a existente. Devolve a linha quando ela é nova (`None` se mudou uma
    existente): é o ponto em que nasce o aviso `recebido.novo`."""
    linha = await _linha(sessao, escopo, nota.chave, lote)
    if linha is None:
        linha = DocumentoRecebido(
            tenant_id=escopo.tenant_id,
            modelo=escopo.modelo,
            direcao=DIRECAO_RECEBIDO,
            tipo_interessado=escopo.tipo,
            cnpj=escopo.cnpj,
            ambiente=escopo.ambiente,
            chave=nota.chave,
            nsu=nsu,
            tipo=nota.tipo,
            situacao=nota.situacao,
            xml_resumo=xml if nota.tipo == "resumo" else None,
            xml_completo=xml if nota.tipo == "completo" else None,
        )
        _copiar(linha, nota)
        sessao.add(linha)
        lote[nota.chave] = linha
        return linha

    mais_nova = int(nsu) > int(linha.nsu)
    if nota.tipo == "completo":
        linha.tipo = "completo"
        linha.xml_completo = xml
        _copiar(linha, nota)
    else:
        linha.xml_resumo = xml
        if linha.tipo == "resumo" and mais_nova:
            _copiar(linha, nota)
    if nota.situacao == "cancelada" or (mais_nova and linha.situacao != "cancelada"):
        linha.situacao = nota.situacao
    linha.nsu = max(linha.nsu, nsu)
    return None


async def aplicar_evento(
    sessao: AsyncSession,
    escopo: Escopo,
    *,
    nsu: str,
    evento: EventoRecebido,
    lote: dict[str, DocumentoRecebido],
) -> bool:
    """Evento que muda a nota (cancelamento registrado). Devolve `True` quando alterou uma linha.

    Evento de chave ainda sem linha fica só na distribuição (`dfe_distribuicao_documentos`): a NT distribui o
    resumo da NF-e antes de qualquer evento dela para o mesmo interessado (§3.6, NSU por ordem de recepção).
    """
    if not evento.cancela:
        return False
    linha = await _linha(sessao, escopo, evento.chave, lote)
    if linha is None:
        return False
    linha.situacao = "cancelada"
    linha.nsu = max(linha.nsu, nsu)
    return True


def codificar_cursor(linha: DocumentoRecebido) -> str:
    bruto = f"{linha.nsu}:{linha.id}".encode("ascii")
    return base64.urlsafe_b64encode(bruto).decode("ascii").rstrip("=")


def decodificar_cursor(cursor: str) -> tuple[str, uuid.UUID]:
    try:
        bruto = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        nsu, identificador = bruto.split(":", 1)
        if len(nsu) != 15 or not (nsu.isascii() and nsu.isdigit()):
            raise ValueError(nsu)
        return nsu, uuid.UUID(identificador)
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise CursorInvalido(
            "cursor inválido: use o `proximo_cursor` devolvido pela listagem"
        ) from exc


async def listar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    modelo: str,
    filtros: Filtros,
    depois_de: tuple[str, uuid.UUID] | None,
    limite: int,
) -> list[DocumentoRecebido]:
    """Linhas em ordem de NSU (e id, para desempatar entre interessados), depois do cursor."""
    consulta = select(DocumentoRecebido).where(
        DocumentoRecebido.tenant_id == tenant_id, DocumentoRecebido.modelo == modelo
    )
    if depois_de is not None:
        consulta = consulta.where(
            tuple_(DocumentoRecebido.nsu, DocumentoRecebido.id) > tuple_(*depois_de)
        )
    iguais = {
        DocumentoRecebido.ambiente: filtros.ambiente,
        DocumentoRecebido.cnpj: filtros.interessado,
        DocumentoRecebido.emitente_documento: filtros.emitente,
        DocumentoRecebido.situacao: filtros.situacao,
        DocumentoRecebido.tipo: filtros.tipo,
    }
    for coluna, valor in iguais.items():
        if valor is not None:
            consulta = consulta.where(coluna == valor)
    if filtros.manifestacao == SEM_MANIFESTACAO:
        consulta = consulta.where(DocumentoRecebido.manifestacao.is_(None))
    elif filtros.manifestacao is not None:
        consulta = consulta.where(DocumentoRecebido.manifestacao == filtros.manifestacao)
    if filtros.emitido_de is not None:
        consulta = consulta.where(DocumentoRecebido.emissao >= filtros.emitido_de)
    if filtros.emitido_ate is not None:
        consulta = consulta.where(DocumentoRecebido.emissao <= filtros.emitido_ate)
    resultado = await sessao.execute(
        consulta.order_by(DocumentoRecebido.nsu, DocumentoRecebido.id).limit(limite)
    )
    return list(resultado.scalars().all())


async def da_chave(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    chave: str,
    *,
    modelos: Sequence[str],
    ambiente: str | None = None,
    interessado: str | None = None,
) -> list[DocumentoRecebido]:
    """Linhas da chave no tenant (uma por modelo, interessado e ambiente), com os filtros que o cliente deu."""
    consulta = select(DocumentoRecebido).where(
        DocumentoRecebido.tenant_id == tenant_id,
        DocumentoRecebido.modelo.in_(modelos),
        DocumentoRecebido.chave == chave,
    )
    if ambiente is not None:
        consulta = consulta.where(DocumentoRecebido.ambiente == ambiente)
    if interessado is not None:
        consulta = consulta.where(DocumentoRecebido.cnpj == interessado)
    resultado = await sessao.execute(
        consulta.order_by(
            DocumentoRecebido.modelo, DocumentoRecebido.ambiente, DocumentoRecebido.cnpj
        )
    )
    return list(resultado.scalars().all())


async def eventos_da_chave(
    sessao: AsyncSession, linha: DocumentoRecebido
) -> list[tuple[str, EventoRecebido]]:
    """Eventos distribuídos para a chave no escopo da linha, por NSU. Todos já passaram pelo XSD ao entrar."""
    resultado = await sessao.execute(
        select(DistribuicaoDfeDocumento.nsu, DistribuicaoDfeDocumento.xml)
        .where(
            DistribuicaoDfeDocumento.tenant_id == linha.tenant_id,
            DistribuicaoDfeDocumento.documento == linha.modelo,
            DistribuicaoDfeDocumento.tipo_interessado == linha.tipo_interessado,
            DistribuicaoDfeDocumento.cnpj == linha.cnpj,
            DistribuicaoDfeDocumento.ambiente == linha.ambiente,
            DistribuicaoDfeDocumento.chave == linha.chave,
        )
        .order_by(DistribuicaoDfeDocumento.nsu)
    )
    ler = LEITORES[linha.modelo]
    eventos: list[tuple[str, EventoRecebido]] = []
    for nsu, xml in resultado.all():
        conteudo = ler(xml.encode("utf-8"))
        if isinstance(conteudo, EventoRecebido):
            eventos.append((nsu, conteudo))
    return eventos


async def controles(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    documento: str,
    ambiente: str | None = None,
    interessado: str | None = None,
) -> list[DistribuicaoDfeControle]:
    consulta = select(DistribuicaoDfeControle).where(
        DistribuicaoDfeControle.tenant_id == tenant_id,
        DistribuicaoDfeControle.documento == documento,
    )
    if ambiente is not None:
        consulta = consulta.where(DistribuicaoDfeControle.ambiente == ambiente)
    if interessado is not None:
        consulta = consulta.where(DistribuicaoDfeControle.cnpj == interessado)
    resultado = await sessao.execute(
        consulta.order_by(DistribuicaoDfeControle.cnpj, DistribuicaoDfeControle.ambiente)
    )
    return list(resultado.scalars().all())


__all__ = [
    "DIRECAO_RECEBIDO",
    "LEITORES",
    "MODELO_CTE",
    "MODELO_MDFE",
    "MODELO_NFE",
    "SEM_MANIFESTACAO",
    "CursorInvalido",
    "Escopo",
    "Filtros",
    "aplicar_evento",
    "aplicar_nota",
    "codificar_cursor",
    "controles",
    "da_chave",
    "decodificar_cursor",
    "eventos_da_chave",
    "listar",
]
