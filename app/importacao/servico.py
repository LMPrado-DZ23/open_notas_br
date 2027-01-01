"""Prévia e confirmação da importação em lote da NFS-e do contrato v2.

**A prévia valida com o que a emissão unitária valida**: o mesmo esquema (`PedidoNfseV2In`, `PedidoNfseMunicipalV2In`),
o mesmo hash, a mesma busca da referência e as mesmas conferências (`app.api.v2.nfse` e `nfse_municipal`). Aqui não há
regra fiscal. Ela não emite, não abre certificado, não reserva número e não usa a rede; o que só a emissão sabe está em
`NAO_CONFERIDO` e volta na resposta.

**A confirmação vale uma vez**, com a linha da importação travada, e cita o hash do que a prévia mostrou. Quem emite é
o worker (`app.importacao.processamento`).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import nfse, nfse_municipal
from app.api.v2.documentos import (
    cancelamentos_incertos,
    exigir_ambiente,
    registro_da_emissao,
)
from app.api.v2.transportes import conferir_hash
from app.contrato_v2 import nfse_municipal as corpo_municipal
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.nfse import PedidoNfseV2In
from app.contrato_v2.nfse_municipal import PedidoNfseMunicipalV2In
from app.contrato_v2.pedido import hash_canonico
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, definicao
from app.core.config import Settings
from app.core.idempotencia import travar
from app.core.transmissao import exigir_escopo_de_emissao
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.importacao import ESTADOS_ABERTOS, Importacao, ImportacaoLinha
from app.db.models.tenant import Tenant
from app.importacao import colunas, leitura
from app.importacao.colunas import ErroDaLinha, campo_do_caminho, erro
from app.nfse import tentativa

type PedidoDaLinha = PedidoNfseV2In | PedidoNfseMunicipalV2In
CONTRATOS: Final[dict[str, type[PedidoNfseV2In] | type[PedidoNfseMunicipalV2In]]] = {
    str(ModeloV2.NFSE_NACIONAL): PedidoNfseV2In,
    str(ModeloV2.NFSE_MUNICIPAL): PedidoNfseMunicipalV2In,
}
#: O que a prévia não tem como dizer. A emissão confere tudo de novo, inclusive o que a prévia já conferiu.
NAO_CONFERIDO: Final = (
    "certificado A1: existência, validade, cadeia e titular",
    "cota de emissão por minuto e disponibilidade da autoridade",
    "série e número, reservados só na emissão",
    "regras que só a autoridade aplica (cadastro do município, situação cadastral do tomador, benefícios e convênios)",
    "mudança de cadastro, de escopo da credencial, de data ou de outra emissão entre a prévia e a emissão da linha",
)
#: `calculo` do pedido: o arquivo já traz os valores calculados, e o rastreio aponta para a linha.
MOTOR: Final = "importacao-arquivo:v1"
ARREDONDAMENTO: Final = "informado-no-arquivo"
_MAIOR_REFERENCIA: Final = 64
#: Arquivos lidos e validados ao mesmo tempo por processo. Os outros esperam a vez, sem conexão do banco presa.
LEITURAS_SIMULTANEAS: Final = 2
_LEITURAS: Final = ThreadPoolExecutor(LEITURAS_SIMULTANEAS, thread_name_prefix="importacao")
#: Linhas montadas e gravadas por vez: as duas coisas rodam no laço de eventos, que atende os outros entre os blocos.
_POR_GRAVACAO: Final = 100
#: Por que a linha confirmada saiu da fila sem ser enviada.
CANCELADA: Final = "importação cancelada antes do envio desta linha; nada foi enviado"
SEM_PRAZO: Final = (
    "a linha passou do prazo máximo de espera sem poder ser enviada; nada foi enviado"
)


async def _fora_do_laco[**P, T](funcao: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """O trabalho de CPU do arquivo inteiro. No laço de eventos, ele pararia a API para todas as empresas."""
    return await asyncio.get_running_loop().run_in_executor(
        _LEITURAS, functools.partial(funcao, *args, **kwargs)
    )


@dataclass(frozen=True, slots=True)
class Contexto:
    """O que vale para o arquivo inteiro e não vem nas linhas."""

    modelo: str
    ambiente: str
    emitente: dict[str, Any]
    municipio: str

    @classmethod
    def de(cls, importacao: Importacao) -> Contexto:
        return cls(
            importacao.modelo, importacao.ambiente, importacao.emitente, importacao.municipio
        )


# ------------------------------------------------------------------------------------------- a linha


def montar_pedido(
    contexto: Contexto, celulas: dict[str, str]
) -> tuple[PedidoDaLinha | None, list[ErroDaLinha]]:
    """O pedido unitário da linha, validado pelo esquema do contrato, ou tudo o que o impede de existir."""
    dados, erros = colunas.montar(contexto.modelo, celulas)
    dados["documento"]["cLocEmi"] = contexto.municipio
    dados |= {
        "ambiente": contexto.ambiente,
        "emitente": contexto.emitente,
        "calculo": {
            "id": celulas.get("referencia", "")[:_MAIOR_REFERENCIA] or "-",
            "motor": MOTOR,
            "arredondamento": ARREDONDAMENTO,
        },
    }
    try:
        pedido = CONTRATOS[contexto.modelo].model_validate(dados)
    except ValidationError as exc:
        ja_ditos = {e["campo"] for e in erros}
        for item in exc.errors(include_input=False, include_url=False):
            campo = campo_do_caminho(".".join(str(parte) for parte in item["loc"]))
            if campo not in ja_ditos:
                motivo = "campo obrigatório" if item["type"] == "missing" else item["msg"]
                erros.append(erro(CodigoErro.PEDIDO_INVALIDO, campo, motivo))
        return None, erros
    return (None if erros else pedido), erros


def _motivo(detalhe: dict[str, Any], exc: ErroDeCliente) -> str:
    if detalhe.get("motivo"):
        motivo = str(detalhe["motivo"])
    elif "esperado" in detalhe:
        motivo = f"esperado {detalhe['esperado']}, recebido {detalhe['recebido']}"
    else:
        motivo = str(exc)
    return f"{detalhe['regra']}: {motivo}" if detalhe.get("regra") else motivo


def erros_do_contrato(exc: ErroDeCliente) -> list[ErroDaLinha]:
    """A recusa do contrato v2 por coluna: um erro por item de `detalhes`, ou um só para a linha."""
    detalhes = exc.extras.get("detalhes")
    itens = [
        erro(
            exc.codigo,
            campo_do_caminho(str(detalhe.get("campo") or detalhe["tag"])),
            _motivo(detalhe, exc),
        )
        for detalhe in (detalhes if isinstance(detalhes, list) else [])
        if detalhe.get("campo") or detalhe.get("tag")
    ]
    return itens or [erro(exc.codigo, None, str(exc))]


async def _conferir(
    db: AsyncSession, tenant: Tenant, contexto: Contexto, pedido: PedidoDaLinha, settings: Settings
) -> bool:
    """As conferências da emissão unitária, na ordem dela. `True`: a referência já tem este mesmo documento."""
    modelo = ModeloV2(contexto.modelo)
    existente = await registro_da_emissao(db, tenant, modelo, pedido.referencia)
    if existente is not None:
        conferir_hash(existente.hash_pedido, nfse.hash_do_pedido(pedido))
        return True
    if pedido.substitui_referencia is not None:
        await nfse._conferir_anterior(
            db, tenant, modelo, pedido.substitui_referencia, ambiente=contexto.ambiente
        )
    if modelo is ModeloV2.NFSE_NACIONAL:
        await nfse._conferir_rota(db, tenant, pedido, settings)
    else:
        corpo_municipal.conferir(pedido)
        corpo_municipal.emissao(pedido)
        await nfse_municipal.conferir_municipio(db, tenant, contexto.ambiente, [pedido])
    return False


def _repetidas(linhas: list[leitura.LinhaLida]) -> None:
    """Referência repetida no arquivo: não há como saber qual é a certa, e as duas (ou mais) são recusadas."""
    for coluna in ("referencia", "substitui_referencia"):
        onde: dict[str, list[leitura.LinhaLida]] = {}
        for linha in linhas:
            if valor := linha.celulas.get(coluna, ""):
                onde.setdefault(valor, []).append(linha)
        for iguais in onde.values():
            if len(iguais) == 1:
                continue
            numeros = ", ".join(str(linha.numero) for linha in iguais[:10])
            for linha in iguais:
                linha.erros.append(
                    erro(
                        CodigoErro.PEDIDO_INVALIDO, coluna, f"repetida no arquivo, linhas {numeros}"
                    )
                )


@dataclass(frozen=True, slots=True)
class _Preparado:
    """O que se sabe do arquivo sem consultar o banco."""

    arquivo: leitura.Arquivo
    sha256: str
    #: Na ordem das linhas do arquivo.
    pedidos: list[tuple[PedidoDaLinha | None, list[ErroDaLinha]]]


def _preparar(contexto: Contexto, nome: str, conteudo: bytes, max_linhas: int) -> _Preparado:
    arquivo = leitura.ler(nome, conteudo, modelo=contexto.modelo, max_linhas=max_linhas)
    _repetidas(arquivo.linhas)
    return _Preparado(
        arquivo,
        hashlib.sha256(conteudo).hexdigest(),
        [montar_pedido(contexto, lida.celulas) for lida in arquivo.linhas],
    )


async def _linha_da_previa(
    db: AsyncSession,
    tenant: Tenant,
    contexto: Contexto,
    lida: leitura.LinhaLida,
    pedido: PedidoDaLinha | None,
    erros: list[ErroDaLinha],
    settings: Settings,
) -> ImportacaoLinha:
    linha = ImportacaoLinha(
        tenant_id=tenant.id,
        linha=lida.numero,
        referencia=lida.celulas.get("referencia", "")[:_MAIOR_REFERENCIA] or None,
        situacao="recusada",
        ja_existia=False,
        celulas=lida.celulas,
        erros=[],
    )
    erros = [*lida.erros, *(e for e in erros if e["campo"] not in {o["campo"] for o in lida.erros})]
    if pedido is not None and not erros:
        try:
            linha.ja_existia = await _conferir(db, tenant, contexto, pedido, settings)
            linha.situacao = "valida"
            linha.valor_cents = pedido.documento.valores.vServPrest.vServ_cents
            linha.hash_pedido = nfse.hash_do_pedido(pedido)
        except ErroDeCliente as exc:
            if definicao(exc.codigo).retryable:
                raise  # passageiro (outra requisição com a mesma referência): não é defeito da linha
            erros = erros_do_contrato(exc)
        if pedido.substitui_referencia is not None:
            # Solta a trava da referência anterior: a prévia não segura a emissão unitária de ninguém.
            await db.commit()
    linha.erros = [dict(e) for e in erros]
    return linha


# ------------------------------------------------------------------------------------------- prévia


def _hash_da_previa(contexto: Contexto, sha256: str, linhas: list[ImportacaoLinha]) -> str:
    return hash_canonico(
        {
            "modelo": contexto.modelo,
            "ambiente": contexto.ambiente,
            "emitente": contexto.emitente,
            "municipio": contexto.municipio,
            "arquivo_sha256": sha256,
            "linhas": [
                {
                    "linha": linha.linha,
                    "referencia": linha.referencia,
                    "situacao": linha.situacao,
                    "valor_cents": linha.valor_cents,
                    "hash_pedido": linha.hash_pedido,
                    "ja_existia": linha.ja_existia,
                    "erros": linha.erros,
                }
                for linha in linhas
            ],
        }
    )


async def auditar(
    db: AsyncSession, importacao: Importacao, acao: str, ator: str, itens: int, **detalhe: object
) -> None:
    await auditoria.registrar(
        db,
        acao=f"importacao.{acao}",
        recurso_tipo="importacao",
        recurso_id=str(importacao.id),
        tenant_id=importacao.tenant_id,
        ator=ator,
        resultado=importacao.estado,
        detalhe={
            "modelo": importacao.modelo,
            "ambiente": importacao.ambiente,
            "itens": itens,
            **detalhe,
        },
    )


async def criar_previa(
    db: AsyncSession,
    tenant: Tenant,
    vinculo: VinculoConsumidor | None,
    contexto: Contexto,
    *,
    nome_arquivo: str,
    conteudo: bytes,
    settings: Settings,
    antes_de_gravar: Callable[[], Awaitable[Tenant]],
) -> tuple[Importacao, list[ImportacaoLinha]]:
    """`antes_de_gravar` confere de novo a credencial, com a empresa travada: a leitura do arquivo demora."""
    exigir_ambiente(contexto.ambiente, settings, tenant, ModeloV2(contexto.modelo))
    # A autenticação já confirmou a transação dela: quem espera a vez aqui não segura conexão do banco.
    preparado = await _fora_do_laco(
        _preparar, contexto, nome_arquivo, conteudo, settings.importacao_max_linhas
    )
    arquivo, sha256 = preparado.arquivo, preparado.sha256
    linhas: list[ImportacaoLinha] = []
    for lida, (pedido, erros) in zip(arquivo.linhas, preparado.pedidos, strict=True):
        linhas.append(await _linha_da_previa(db, tenant, contexto, lida, pedido, erros, settings))
        if len(linhas) % _POR_GRAVACAO == 0:
            await asyncio.sleep(0)
    await db.commit()  # nada gravado até aqui: devolve a conexão antes de esperar a thread
    hash_previa = await _fora_do_laco(_hash_da_previa, contexto, sha256, linhas)
    validas = [linha for linha in linhas if linha.situacao == "valida"]
    tenant = await antes_de_gravar()
    # Uma trava por tenant: envios simultâneos contam o limite em fila.
    await travar(db, tenant.id, "importacao:previa")
    abertas = await db.scalar(
        select(func.count())
        .select_from(Importacao)
        .where(
            Importacao.tenant_id == tenant.id,
            Importacao.estado.in_(ESTADOS_ABERTOS),
            (Importacao.estado == "confirmada") | (Importacao.expira_em > func.now()),
        )
    )
    if (abertas or 0) >= settings.importacao_max_abertas_por_tenant:
        raise ErroDeCliente(
            CodigoErro.IMPORTACAO_LIMITE,
            detalhe=f"limite de {settings.importacao_max_abertas_por_tenant} importações abertas",
        )
    importacao = Importacao(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        vinculo_id=vinculo.id if vinculo is not None else None,
        solicitante=tenant.api_key_prefix,
        modelo=contexto.modelo,
        ambiente=contexto.ambiente,
        emitente=contexto.emitente,
        municipio=contexto.municipio,
        nome_arquivo=nome_arquivo,
        arquivo_sha256=sha256,
        formato=arquivo.formato,
        codificacao=arquivo.codificacao,
        separador=arquivo.separador,
        colunas=arquivo.colunas,
        colunas_ignoradas=arquivo.colunas_ignoradas,
        linhas_em_branco=arquivo.linhas_em_branco,
        hash_previa=hash_previa,
        total_linhas=len(linhas),
        validas=len(validas),
        valor_total_cents=sum(linha.valor_cents or 0 for linha in validas),
        estado="previa",
        expira_em=func.now() + timedelta(hours=settings.importacao_previa_validade_horas),
    )
    db.add(importacao)
    await db.flush()
    await db.refresh(importacao)
    for linha in linhas:
        linha.importacao_id = importacao.id
    for inicio in range(0, len(linhas), _POR_GRAVACAO):
        db.add_all(linhas[inicio : inicio + _POR_GRAVACAO])
        await db.flush()
    await auditar(
        db,
        importacao,
        "previa",
        tenant.api_key_prefix,
        len(linhas),
        sha256=sha256,
        bytes=len(conteudo),
    )
    return importacao, linhas


# ------------------------------------------------------------------------------------------- leitura


def _alcance(
    tenant_id: uuid.UUID, vinculo: VinculoConsumidor | None, modelo: str
) -> Select[Importacao]:
    """O que a credencial enxerga: o dono, tudo do tenant; o vinculado, só o que o vínculo dele pediu."""
    consulta = select(Importacao).where(
        Importacao.tenant_id == tenant_id, Importacao.modelo == modelo
    )
    if vinculo is not None:
        consulta = consulta.where(Importacao.vinculo_id == vinculo.id)
    return consulta


async def obter(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    vinculo: VinculoConsumidor | None,
    modelo: str,
    importacao_id: uuid.UUID,
    *,
    travar_linha: bool = False,
) -> Importacao:
    consulta = _alcance(tenant_id, vinculo, modelo).where(Importacao.id == importacao_id)
    importacao = await db.scalar(consulta.with_for_update() if travar_linha else consulta)
    if importacao is None:
        raise ErroDeCliente(CodigoErro.IMPORTACAO_NAO_ENCONTRADA)
    return importacao


async def documentos(
    db: AsyncSession, tenant_id: uuid.UUID, modelo: str, referencias: Collection[str]
) -> dict[str, tuple[DocumentoV2, str, str | None]]:
    """`referencia -> (registro, estado, chave)`, com o estado que a fatura prova **agora** (o da leitura unitária)."""
    registros = list(
        await db.scalars(
            select(DocumentoV2).where(
                DocumentoV2.tenant_id == tenant_id,
                DocumentoV2.modelo == modelo,
                DocumentoV2.referencia.in_(referencias),
            )
        )
    )
    faturas = await nfse.faturas(db, tenant_id, registros)
    tentativas = await tentativa.ultimas(
        db, [f.id for f, _ in faturas.values() if f.status is StatusFatura.PROCESSANDO]
    )
    incertos = await cancelamentos_incertos(db, [registro.id for registro in registros])
    achados = {}
    for registro in registros:
        fatura, documento = faturas.get(registro.id, (None, None))
        estado = nfse.estado_de(
            registro,
            fatura,
            documento,
            tentativa_em_voo=fatura is not None and nfse.em_voo(tentativas.get(fatura.id)),
            cancelamento_incerto=registro.id in incertos,
        )
        # A chave da municipal é interna do motor: a leitura unitária também não a mostra.
        nacional = modelo == ModeloV2.NFSE_NACIONAL
        chave = documento.chave if documento is not None and nacional else None
        achados[registro.referencia] = (registro, estado, chave)
    return achados


async def situacoes(db: AsyncSession, importacao: Importacao) -> dict[str, int]:
    linhas = await db.execute(
        select(ImportacaoLinha.situacao, func.count())
        .where(ImportacaoLinha.importacao_id == importacao.id)
        .group_by(ImportacaoLinha.situacao)
    )
    return {situacao: total for situacao, total in linhas}


async def linhas_de(
    db: AsyncSession,
    importacao: Importacao,
    situacao: str | None = None,
    *,
    limite: int | None = None,
    deslocamento: int = 0,
) -> list[ImportacaoLinha]:
    consulta = select(ImportacaoLinha).where(ImportacaoLinha.importacao_id == importacao.id)
    if situacao is not None:
        consulta = consulta.where(ImportacaoLinha.situacao == situacao)
    return list(
        await db.scalars(
            consulta.order_by(ImportacaoLinha.linha).limit(limite).offset(deslocamento)
        )
    )


async def estados_dos_documentos(db: AsyncSession, importacao: Importacao) -> dict[str, int]:
    """Quantas linhas enviadas estão em cada estado do documento, lido agora: a `/v1` muda a fatura, e não o registro."""
    referencias = (
        await db.scalars(
            select(DocumentoV2.referencia)
            .join(
                ImportacaoLinha,
                (ImportacaoLinha.tenant_id == DocumentoV2.tenant_id)
                & (ImportacaoLinha.referencia == DocumentoV2.referencia),
            )
            .where(
                ImportacaoLinha.importacao_id == importacao.id,
                ImportacaoLinha.situacao == "enviada",
                DocumentoV2.modelo == importacao.modelo,
            )
        )
    ).all()
    agora = await documentos(db, importacao.tenant_id, importacao.modelo, referencias)
    return dict(Counter(estado for _, estado, _ in agora.values()))


# ------------------------------------------------------------------------------------------- confirmação


def exigir_celulas(importacao: Importacao) -> None:
    """O conteúdo das linhas ainda está guardado? O prazo vale na hora, sem esperar o worker apagar.

    Na `confirmada` o prazo é o da espera, e não o da guarda: as células ficam até a conclusão.
    """
    if importacao.estado == "expirada" or (
        importacao.estado != "confirmada"
        and importacao.expira_em is not None
        and importacao.expira_em <= datetime.now(UTC)
    ):
        raise ErroDeCliente(CodigoErro.IMPORTACAO_EXPIRADA)


async def confirmar(
    db: AsyncSession,
    tenant: Tenant,
    vinculo: VinculoConsumidor | None,
    modelo: str,
    importacao_id: uuid.UUID,
    hash_previa: str,
    settings: Settings,
) -> Importacao:
    """Põe as linhas válidas na fila do worker, uma vez só: a segunda confirmação espera a trava e é recusada."""
    importacao = await obter(db, tenant.id, vinculo, modelo, importacao_id, travar_linha=True)
    if importacao.estado in ("confirmada", "concluida"):
        raise ErroDeCliente(CodigoErro.IMPORTACAO_JA_CONFIRMADA)
    exigir_celulas(importacao)
    if hash_previa != importacao.hash_previa:
        raise ErroDeCliente(CodigoErro.IMPORTACAO_HASH_DIVERGENTE)
    if not importacao.validas:
        raise ErroDeCliente(CodigoErro.IMPORTACAO_SEM_LINHA_VALIDA)
    exigir_ambiente(importacao.ambiente, settings, tenant, ModeloV2(modelo))
    exigir_escopo_de_emissao(tenant)
    await db.execute(
        update(ImportacaoLinha)
        .where(ImportacaoLinha.importacao_id == importacao.id, ImportacaoLinha.situacao == "valida")
        .values(situacao="na_fila")
    )
    if importacao.vinculo_id is None:
        # A credencial que responde pela emissão é a que confirmou: o worker confere se ela ainda vale.
        importacao.solicitante = tenant.api_key_prefix
    importacao.estado = "confirmada"
    importacao.confirmada_em = func.now()
    importacao.expira_em = func.now() + timedelta(hours=settings.importacao_espera_max_horas)
    await db.flush()
    await db.refresh(importacao)
    await auditar(db, importacao, "confirmar", tenant.api_key_prefix, importacao.validas)
    return importacao


# ------------------------------------------------------------------------------------------- fim da espera


def motivo_do_fim(importacao: Importacao) -> str:
    """O cancelamento zera o prazo da espera; o que venceu sozinho é posterior à confirmação."""
    return CANCELADA if importacao.expira_em == importacao.confirmada_em else SEM_PRAZO


async def encerrar_fila(
    db: AsyncSession, importacao: Importacao, erros: Collection[ErroDaLinha]
) -> int:
    """Tira da fila, como `nao_emitida`, as linhas sem documento. Só com nenhuma linha da importação em emissão.

    O documento é gravado antes da rede: a linha que o tem pode ter sido enviada e fica, para a repetição achar a nota.
    """
    encerradas = await db.scalars(
        update(ImportacaoLinha)
        .where(
            ImportacaoLinha.importacao_id == importacao.id,
            ImportacaoLinha.situacao == "na_fila",
            ~select(DocumentoV2.id)
            .where(
                DocumentoV2.tenant_id == importacao.tenant_id,
                DocumentoV2.modelo == importacao.modelo,
                DocumentoV2.referencia == ImportacaoLinha.referencia,
            )
            .exists(),
        )
        .values(situacao="nao_emitida", erros=[dict(e) for e in erros])
        .returning(ImportacaoLinha.id)
    )
    return len(encerradas.all())


async def cancelar(
    db: AsyncSession,
    tenant: Tenant,
    vinculo: VinculoConsumidor | None,
    modelo: str,
    importacao_id: uuid.UUID,
) -> Importacao:
    """Desiste das linhas ainda não enviadas (ou da prévia inteira). Repetir, ou cancelar a que já acabou, não muda nada.

    Com uma linha em emissão agora, ninguém sabe se ela já foi à rede: o prazo zerado manda o worker encerrar a fila
    assim que ela terminar.
    """
    importacao = await obter(db, tenant.id, vinculo, modelo, importacao_id, travar_linha=True)
    if importacao.estado not in ESTADOS_ABERTOS:
        return importacao
    itens = 0
    if importacao.estado == "previa":
        importacao.estado = "expirada"
        importacao.expira_em = func.now()
    else:
        importacao.expira_em = importacao.confirmada_em
        importacao.retomar_em = None
        em_emissao = await db.scalar(
            select(Importacao.travada_ate >= func.now()).where(Importacao.id == importacao.id)
        )
        if not em_emissao:
            itens = await encerrar_fila(
                db, importacao, [erro(CodigoErro.IMPORTACAO_LINHA_NAO_EMITIDA, None, CANCELADA)]
            )
    await db.flush()
    await db.refresh(importacao)
    await auditar(db, importacao, "cancelar", tenant.api_key_prefix, itens)
    return importacao


# ------------------------------------------------------------------------------------------- recusadas


def _nova_referencia(linha: ImportacaoLinha) -> str:
    """Referência da nova tentativa: a mesma a cada download, para o arquivo corrigido não emitir duas vezes."""
    return hashlib.sha256(f"{linha.id}:nova-tentativa".encode()).hexdigest()[:32]


async def recusadas_em_csv(db: AsyncSession, importacao: Importacao, ator: str) -> bytes:
    """As linhas sem nota, com o motivo, nas colunas do arquivo: corrigir e enviar de novo.

    - A que não chegou à autoridade (recusada na prévia ou não emitida) mantém a `referencia`.
    - A que a autoridade recusou ou não recebeu já gastou a referência: sai com uma nova e com a antiga em
      `substitui_referencia`, como o contrato unitário pede. A de desfecho incerto **não** sai: a reconsulta decide.
    """
    exigir_celulas(importacao)
    linhas = await linhas_de(db, importacao)
    enviadas = [linha.referencia or "" for linha in linhas if linha.situacao == "enviada"]
    achados = await documentos(db, importacao.tenant_id, importacao.modelo, enviadas)
    await db.commit()  # só leitura até aqui: devolve a conexão antes de esperar a thread
    itens, conteudo = await _fora_do_laco(_csv_das_recusadas, importacao.colunas, linhas, achados)
    await auditar(db, importacao, "baixar_recusadas", ator, itens)
    return conteudo


def _csv_das_recusadas(
    colunas_do_arquivo: list[str],
    linhas: list[ImportacaoLinha],
    achados: dict[str, tuple[DocumentoV2, str, str | None]],
) -> tuple[int, bytes]:
    saida: list[dict[str, str]] = []
    for linha in linhas:
        celulas = dict(linha.celulas or {})
        erros: list[dict[str, Any]] = linha.erros
        if linha.situacao == "enviada":
            registro, estado, _ = achados[linha.referencia or ""]
            if estado not in ("rejeitado", "erro_envio"):
                continue
            celulas["substitui_referencia"] = registro.referencia
            celulas["referencia"] = _nova_referencia(linha)
            erros = [dict(erro_do_documento(registro, estado))]
        elif linha.situacao not in ("recusada", "nao_emitida"):
            continue
        saida.append(
            {
                **celulas,
                "recusa_linha": str(linha.linha),
                "recusa_codigo": " | ".join(str(e["codigo"]) for e in erros),
                "recusa_campo": " | ".join(str(e["campo"] or "") for e in erros),
                "recusa_motivo": " | ".join(str(e["motivo"]) for e in erros),
            }
        )
    nomes = list(colunas_do_arquivo)
    if "substitui_referencia" not in nomes:
        nomes.append("substitui_referencia")
    return len(saida), leitura.escrever([*nomes, *colunas.COLUNAS_DA_RECUSA], saida)


def erro_do_documento(registro: DocumentoV2, estado: str) -> ErroDaLinha:
    """O motivo literal da autoridade, quando ela respondeu; no envio que não chegou a ela, o código do catálogo."""
    if estado == "rejeitado":
        rejeicao = registro.rejeicao or {}
        return erro(
            CodigoErro.AUTORIZADOR_RECUSOU,
            None,
            f"{rejeicao.get('cStat', 'sem código')}: {rejeicao.get('xMotivo', 'veja o documento pela referência')}",
        )
    return erro(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        None,
        "a autoridade não recebeu o documento; nada foi autorizado",
    )


__all__ = [
    "ARREDONDAMENTO",
    "CANCELADA",
    "MOTOR",
    "NAO_CONFERIDO",
    "SEM_PRAZO",
    "Contexto",
    "auditar",
    "cancelar",
    "confirmar",
    "criar_previa",
    "documentos",
    "encerrar_fila",
    "erro_do_documento",
    "erros_do_contrato",
    "estados_dos_documentos",
    "exigir_celulas",
    "linhas_de",
    "montar_pedido",
    "motivo_do_fim",
    "obter",
    "recusadas_em_csv",
    "situacoes",
]
