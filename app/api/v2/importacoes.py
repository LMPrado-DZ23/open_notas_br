"""Importação em lote da NFS-e do contrato v2 com prévia (`/v2/{nfse-nacional,nfse-municipal}/importacoes`).

Envia-se um CSV ou TXT com cabeçalho e recebe-se a **prévia**: cada linha válida ou recusada, com código, campo e
motivo. Nada é emitido. A confirmação cita o `hash_previa` e vale uma vez só; as linhas válidas são emitidas pelo worker,
cada uma pelo caminho da emissão unitária, com a `referencia` da linha como chave de idempotência.

Quem usa: a chave do tenant, que enxerga todas as importações dele, e o vínculo com escopo `emissao`, que só enxerga as
que pediu. Só NFS-e nesta versão: NF-e, NFC-e e os outros modelos não têm importação no `/v2`.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from app.api.deps import (
    reconferir_credencial,
    tenant_atual,
    tenant_reconferido,
    vinculo_da_requisicao,
)
from app.contrato_v2.nfse import EmitenteNfseIn
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.texto_limpo import exigir_formulario_limpo, texto_invalido
from app.core.transmissao import exigir_escopo_de_emissao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.importacao import servico
from app.importacao.vagas import VAGAS, receber_formulario

ModeloDaImportacao = Literal["nfse-nacional", "nfse-municipal"]
TAMANHO_MAXIMO = 5 * 1024 * 1024
_MAIOR_NOME = 255
_BASE = "/{modelo}/importacoes"

router = APIRouter(tags=["importacoes"])


class ErroDaLinhaOut(BaseModel):
    codigo: str = Field(description="código do catálogo de erros")
    campo: str | None = Field(
        description="coluna do arquivo ou, quando não há uma só, o campo do contrato; nulo quando é a linha inteira"
    )
    motivo: str


class DocumentoDaLinhaOut(BaseModel):
    """O documento da linha enviada, com o estado que `GET /v2/{modelo}/documentos/{referencia}` mostra agora."""

    estado: str
    chave: str | None = Field(description="chave de acesso da NFS-e nacional, quando já existe")
    motivo: ErroDaLinhaOut | None = Field(
        description="por que não há nota, em `rejeitado` e `erro_envio`"
    )


class LinhaOut(BaseModel):
    linha: int = Field(description="número da linha no arquivo")
    referencia: str | None
    situacao: Literal["recusada", "valida", "na_fila", "enviada", "nao_emitida"]
    valor_cents: int | None
    ja_existia: bool = Field(
        description="a referência já tinha documento com este mesmo conteúdo: confirmar não emite outro"
    )
    erros: list[ErroDaLinhaOut]
    documento: DocumentoDaLinhaOut | None = None

    @classmethod
    def de(
        cls, linha: ImportacaoLinha, achado: tuple[DocumentoV2, str, str | None] | None = None
    ) -> LinhaOut:
        documento = None
        if achado is not None:
            registro, estado, chave = achado
            motivo = (
                ErroDaLinhaOut(**servico.erro_do_documento(registro, estado))
                if estado in ("rejeitado", "erro_envio")
                else None
            )
            documento = DocumentoDaLinhaOut(estado=estado, chave=chave, motivo=motivo)
        return cls(
            linha=linha.linha,
            referencia=linha.referencia,
            situacao=linha.situacao,
            valor_cents=linha.valor_cents,
            ja_existia=linha.ja_existia,
            erros=[ErroDaLinhaOut(**e) for e in linha.erros],
            documento=documento,
        )


class ImportacaoOut(BaseModel):
    id: uuid.UUID
    modelo: ModeloDaImportacao
    ambiente: str
    estado: Literal["previa", "confirmada", "concluida", "expirada"] = Field(
        description=(
            "`previa` espera a confirmação; `confirmada` está em emissão; `expirada` venceu sem confirmação ou foi descartada"
        )
    )
    nome_arquivo: str
    arquivo_sha256: str
    codificacao: str
    separador: str
    colunas: list[str]
    colunas_ignoradas: list[str] = Field(
        description="colunas do CSV de recusadas aceitas no reenvio, sem efeito na emissão"
    )
    linhas_em_branco: int
    hash_previa: str = Field(description="o que a confirmação tem de citar")
    total_linhas: int
    validas: int
    recusadas: int
    valor_total_cents: int = Field(description="soma do valor do serviço das linhas válidas")
    situacoes: dict[str, int] = Field(description="linhas por situação agora")
    documentos: dict[str, int] = Field(
        description="linhas enviadas por estado do documento, com o que a reconsulta já decidiu"
    )
    nao_conferido: list[str] = Field(description="o que só a emissão confere")
    expira_em: datetime | None = Field(
        description=(
            "até quando a prévia pode ser confirmada; na `confirmada`, até quando as linhas esperam o envio (igual a "
            "`confirmada_em` se ela foi cancelada); na concluída, até quando há CSV de recusadas"
        )
    )
    criada_em: datetime
    confirmada_em: datetime | None
    concluida_em: datetime | None


class PreviaOut(ImportacaoOut):
    linhas: list[LinhaOut]


class LinhasOut(BaseModel):
    total: int
    limite: int
    deslocamento: int
    itens: list[LinhaOut]


class EnvioDaImportacaoIn(BaseModel):
    """Formulário do envio do arquivo: o emitente e o ambiente valem para todas as linhas."""

    # A rota o lê depois de autenticar; quem o põe no OpenAPI é `declarar_envio`.
    arquivo: UploadFile = Field(
        description="`.csv` (`,` ou `;`) ou `.txt` (`;`, tabulação ou `|`), com cabeçalho"
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    emitente_cnpj: str = Field(description="`emitente.CNPJ` do pedido unitário")
    emitente_municipio: str = Field(
        pattern=r"^[0-9]{7}$", description="`documento.cLocEmi`: município emissor (IBGE)"
    )
    emitente_simples: str = Field(description="`regTrib.opSimpNac`: 1 não optante, 2 MEI, 3 ME/EPP")
    emitente_regime_especial: str = Field(description="`regTrib.regEspTrib`: 0 é nenhum")
    emitente_simples_apuracao: str | None = Field(
        default=None, description="`regTrib.regApTribSN`, obrigatório com ME/EPP"
    )
    emitente_inscricao_municipal: str | None = Field(
        default=None, description="`emitente.IM`; a da configuração fiscal não a completa"
    )


def declarar_envio(esquema: dict[str, Any]) -> dict[str, Any]:
    """O FastAPI só documenta o corpo que ele mesmo lê, e o lê antes de autenticar."""
    nome = EnvioDaImportacaoIn.__name__
    componentes = esquema["components"]
    componentes["schemas"] = dict(
        sorted({**componentes["schemas"], nome: EnvioDaImportacaoIn.model_json_schema()}.items())
    )
    esquema["paths"][f"/v2{_BASE}"]["post"]["requestBody"] = {
        "required": True,
        "content": {"multipart/form-data": {"schema": {"$ref": f"#/components/schemas/{nome}"}}},
    }
    return esquema


class ConfirmacaoIn(Estrito):
    hash_previa: str = Field(pattern=r"^[0-9a-f]{64}$", description="o `hash_previa` da prévia")


async def _campos(db: AsyncSession, importacao: Importacao) -> dict[str, Any]:
    return {
        **{
            campo: getattr(importacao, campo)
            for campo in ImportacaoOut.model_fields
            if hasattr(Importacao, campo)
        },
        "recusadas": importacao.total_linhas - importacao.validas,
        "situacoes": await servico.situacoes(db, importacao),
        "documentos": await servico.estados_dos_documentos(db, importacao),
        "nao_conferido": list(servico.NAO_CONFERIDO),
        "criada_em": importacao.created_at,
    }


def _emitente(campos: dict[str, str | None]) -> dict[str, Any]:
    regime = {nome: campos.pop(nome) or None for nome in ("opSimpNac", "regApTribSN", "regEspTrib")}
    try:
        emitente = EmitenteNfseIn.model_validate(
            {**{nome: valor or None for nome, valor in campos.items()}, "regTrib": regime}
        )
    except ValidationError as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="dados do emitente recusados; veja `detalhes`",
            detalhes=[
                {"campo": f"emitente.{'.'.join(map(str, e['loc']))}", "motivo": e["msg"]}
                for e in exc.errors(include_input=False)
            ],
        ) from None
    return emitente.model_dump(mode="json", exclude_none=True)


def _exigir_campos_unicos(formulario: FormData) -> None:
    """Com dois arquivos (ou dois ambientes), só o último valeria, e o outro seria ignorado sem aviso."""
    repetidos = [
        nome for nome, vezes in Counter(n for n, _ in formulario.multi_items()).items() if vezes > 1
    ]
    if repetidos:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"mande um arquivo e um valor por campo; repetidos: {', '.join(repetidos)[:200]}",
        )


def _envio(formulario: FormData) -> EnvioDaImportacaoIn:
    """As conferências que o FastAPI faria no corpo, com as mesmas respostas. Campo vazio é campo ausente."""
    exigir_formulario_limpo(formulario)
    _exigir_campos_unicos(formulario)
    try:
        return EnvioDaImportacaoIn.model_validate(
            {nome: valor for nome, valor in formulario.multi_items() if valor != ""}
        )
    except ValidationError as exc:
        raise RequestValidationError(
            [{**erro, "loc": ("body", *erro["loc"])} for erro in exc.errors()]
        ) from None


async def _arquivo(arquivo: UploadFile) -> tuple[str, bytes]:
    """Nome e conteúdo, com o teto conferido antes de guardar mais do que ele na memória."""
    conteudo = await arquivo.read(TAMANHO_MAXIMO + 1)
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ErroDeCliente(
            CodigoErro.CORPO_GRANDE_DEMAIS, detalhe=f"arquivo acima de {TAMANHO_MAXIMO} bytes"
        )
    nome = arquivo.filename or ""
    if texto_invalido(nome) or len(nome) > _MAIOR_NOME:
        raise ErroDeCliente(
            CodigoErro.IMPORTACAO_ARQUIVO_INVALIDO,
            detalhe="nome do arquivo ilegível ou longo demais",
        )
    return nome, conteudo


@router.post(
    _BASE,
    response_model=PreviaOut,
    status_code=201,
    operation_id="criar_importacao_v2_importacoes_post",
    summary="Envia o CSV ou TXT e devolve a prévia por linha; nada é emitido",
    responses={
        400: {"description": "O formulário não pôde ser lido (IMPORTACAO_ENVIO_ILEGIVEL)"},
        408: {"description": "O arquivo não chegou inteiro no prazo (IMPORTACAO_ENVIO_LENTO)"},
        413: {"description": "Arquivo acima de 5 MiB"},
        422: {"description": "Arquivo ilegível, coluna desconhecida ou emitente inválido"},
        429: {
            "description": "O tenant já tem o máximo de importações abertas (IMPORTACAO_LIMITE), ou há envios demais agora "
            "(IMPORTACAO_FILA_CHEIA, com `Retry-After`)"
        },
    },
)
async def criar_importacao(
    modelo: ModeloDaImportacao,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PreviaOut:
    exigir_escopo_de_emissao(tenant)
    # A autenticação já confirmou a transação dela: daqui até a prévia, ninguém segura conexão do banco.
    with VAGAS.ocupar(tenant.id):
        formulario = await receber_formulario(request)
        try:
            return await _criar_previa(modelo, _envio(formulario), request, tenant, db, settings)
        finally:
            await formulario.close()


async def _criar_previa(
    modelo: ModeloDaImportacao,
    envio: EnvioDaImportacaoIn,
    request: Request,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
) -> PreviaOut:
    contexto = servico.Contexto(
        modelo=modelo,
        ambiente=envio.ambiente,
        emitente=_emitente(
            {
                "CNPJ": envio.emitente_cnpj,
                "IM": envio.emitente_inscricao_municipal,
                "opSimpNac": envio.emitente_simples,
                "regApTribSN": envio.emitente_simples_apuracao,
                "regEspTrib": envio.emitente_regime_especial,
            }
        ),
        municipio=envio.emitente_municipio,
    )
    nome, conteudo = await _arquivo(envio.arquivo)
    importacao, linhas = await servico.criar_previa(
        db,
        tenant,
        vinculo_da_requisicao(request),
        contexto,
        nome_arquivo=nome,
        conteudo=conteudo,
        settings=settings,
        antes_de_gravar=lambda: reconferir_credencial(request, db),
    )
    await db.commit()
    return PreviaOut(
        **await _campos(db, importacao), linhas=[LinhaOut.de(linha) for linha in linhas]
    )


@router.get(
    f"{_BASE}/{{importacao_id}}",
    response_model=ImportacaoOut,
    summary="Progresso da importação: linhas por situação e documentos por estado",
)
async def detalhar_importacao(
    modelo: ModeloDaImportacao,
    importacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ImportacaoOut:
    importacao = await servico.obter(
        db, tenant.id, vinculo_da_requisicao(request), modelo, importacao_id
    )
    return ImportacaoOut(**await _campos(db, importacao))


@router.get(
    f"{_BASE}/{{importacao_id}}/linhas",
    response_model=LinhasOut,
    summary="Resultado por linha: situação, motivo e documento",
)
async def listar_linhas_da_importacao(
    modelo: ModeloDaImportacao,
    importacao_id: uuid.UUID,
    request: Request,
    situacao: Literal["recusada", "valida", "na_fila", "enviada", "nao_emitida"] | None = None,
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: int = Query(default=0, ge=0, le=1_000_000),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> LinhasOut:
    importacao = await servico.obter(
        db, tenant.id, vinculo_da_requisicao(request), modelo, importacao_id
    )
    totais = await servico.situacoes(db, importacao)
    linhas = await servico.linhas_de(
        db, importacao, situacao, limite=limite, deslocamento=deslocamento
    )
    enviadas = {linha.referencia or "" for linha in linhas if linha.situacao == "enviada"}
    achados = await servico.documentos(db, tenant.id, modelo, enviadas)
    return LinhasOut(
        total=sum(totais.values()) if situacao is None else totais.get(situacao, 0),
        limite=limite,
        deslocamento=deslocamento,
        itens=[
            LinhaOut.de(
                linha,
                achados.get(linha.referencia or "") if linha.situacao == "enviada" else None,
            )
            for linha in linhas
        ],
    )


@router.post(
    f"{_BASE}/{{importacao_id}}/confirmar",
    response_model=ImportacaoOut,
    status_code=202,
    summary="Confirma a prévia, uma vez só: as linhas válidas vão para a fila do worker",
    responses={
        409: {"description": "Já confirmada, ou hash diferente do da prévia"},
        410: {"description": "Prévia vencida"},
        422: {"description": "Nenhuma linha válida"},
    },
)
async def confirmar_importacao(
    modelo: ModeloDaImportacao,
    importacao_id: uuid.UUID,
    dados: ConfirmacaoIn,
    request: Request,
    tenant: Tenant = Depends(tenant_reconferido),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ImportacaoOut:
    importacao = await servico.confirmar(
        db,
        tenant,
        vinculo_da_requisicao(request),
        modelo,
        importacao_id,
        dados.hash_previa,
        settings,
    )
    await db.commit()
    return ImportacaoOut(**await _campos(db, importacao))


@router.post(
    f"{_BASE}/{{importacao_id}}/cancelar",
    response_model=ImportacaoOut,
    status_code=202,
    summary="Cancela as linhas ainda não enviadas, ou descarta a prévia",
    description=(
        "A linha que já tem documento segue o curso dela. Se uma linha está em emissão agora, as outras saem da fila assim "
        "que ela terminar. Cada linha cancelada fica `nao_emitida`, com o motivo, e volta no CSV das recusadas. Repetir a "
        "chamada, ou cancelar a que já acabou, não muda nada."
    ),
)
async def cancelar_importacao(
    modelo: ModeloDaImportacao,
    importacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ImportacaoOut:
    importacao = await servico.cancelar(
        db, tenant, vinculo_da_requisicao(request), modelo, importacao_id
    )
    await db.commit()
    return ImportacaoOut(**await _campos(db, importacao))


@router.get(
    f"{_BASE}/{{importacao_id}}/recusadas",
    summary="CSV das linhas sem nota, com o motivo, pronto para corrigir e reenviar",
    response_class=Response,
    responses={
        200: {
            "content": {"text/csv": {}},
            "description": "Separador `;`, UTF-8 com BOM; célula que a planilha leria como fórmula vem com apóstrofo",
        },
        410: {"description": "O conteúdo das linhas passou do prazo de guarda e foi apagado"},
    },
)
async def baixar_recusadas_da_importacao(
    modelo: ModeloDaImportacao,
    importacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    importacao = await servico.obter(
        db, tenant.id, vinculo_da_requisicao(request), modelo, importacao_id
    )
    conteudo = await servico.recusadas_em_csv(db, importacao, tenant.api_key_prefix)
    await db.commit()
    return Response(
        conteudo,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="recusadas-{importacao.id}.csv"',
            "Cache-Control": "no-store",
        },
    )


__all__ = ["declarar_envio", "router"]
