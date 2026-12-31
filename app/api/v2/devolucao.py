"""A devolução da chave: a consulta trouxe a chave de uma NF-e ou NFC-e autorizada para o XML de outra tentativa da venda.

É a tentativa anterior da cadeia de `substitui_referencia`, que cedeu a chave à nova (`documentos._cnf_da_mesma_chave`) e
que o autorizador tinha: o 204 da nova é a duplicidade com ela. A regra é uma só e mora aqui. Quem a chama é
`app.nfe.reconciliacao.reconciliar`, por onde passa toda consulta de situação que grava: a reconsulta do `/v2`, a consulta
da contingência antes de reenviar (`app.contingencia.consulta`), os dois workers e as rotas de reconciliação da `/v1`.
"""

from __future__ import annotations

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import documentos
from app.contingencia import desfecho
from app.contrato_v2 import contingencia as contrato
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.venda import tem_autorizacao_de_outro_xml, travar_cadeia
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro
from app.core.idempotencia import travar
from app.core.xml_seguro import parser_endurecido
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.reconciliacao import (
    DocumentoNaoEncontrado,
    ProtocoloDeOutraAssinatura,
    cstat_da_prova,
    digest_assinado,
    gravar_autorizacao,
    tem_autorizacao,
)


async def devolver_chave(
    db: AsyncSession,
    documento: FiscalDocument,
    prova: ProtocoloDeOutraAssinatura,
    *,
    ator: str | None,
) -> FiscalDocument:
    """A chave e a autorização voltam à tentativa que assinou o XML autorizado, com o `nfeProc` verificado contra ele.
    Devolve o documento dela, com tudo gravado numa transação só.

    A tentativa que tinha a chave termina sem nota (`rejeitado`, 204; a que já terminara fica como estava), e a linha da
    contingência que ela herdou volta com a chave e fecha autorizada. Se outra requisição resolveu o caso durante a
    consulta, devolve o documento que está com a prova. Se ninguém da cadeia assinou aquele XML, ou o `nfeProc` de quem
    assinou não confere, nada é autorizado: o protocolo recebido e a causa vão para `rejeicao`, a trilha registra, o
    primeiro caso avisa (`documento.autorizacao_divergente`) e sobe a própria `prova`. Documento só da `/v1` não tem
    cadeia: sobe a `prova`.
    """
    tenant_id = documento.tenant_id
    # A consulta deixou o documento travado (`reconciliar`): solta, e as travas vêm na ordem única
    # (`app.contrato_v2.venda.travar_cadeia`): venda, referência desta e da dona, contingência (consultivas), depois a linha da
    # contingência, os documentos e os registros.
    await db.commit()
    registro = await db.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == tenant_id, DocumentoV2.fiscal_document_id == documento.id
        )
    )
    if registro is None:
        raise prova
    tenant = await db.get(Tenant, tenant_id)
    assert tenant is not None  # chave estrangeira com CASCADE
    quem_pediu = ator or tenant.api_key_prefix
    modelo = ModeloV2(registro.modelo)
    await travar_cadeia(db, tenant, modelo, registro.referencia)
    await travar(db, tenant_id, f"v2:{modelo}:{registro.referencia}")
    achado = await _dono_da_assinatura(db, tenant, registro, prova.dig_val)
    if achado is not None:
        await travar(db, tenant_id, f"v2:{modelo}:{achado[0].referencia}")
    await travar(db, tenant_id, f"contingencia:{prova.chave}")
    linha = await contrato.linha_de(db, registro, travar=True)
    await db.refresh(documento, with_for_update=True)
    if achado is not None:
        await db.refresh(achado[1], with_for_update=True)
    await db.refresh(registro, with_for_update=True)
    if documento.chave != prova.chave or tem_autorizacao(documento):
        # Outra requisição resolveu o caso enquanto a consulta estava na rede.
        com_a_prova = await db.scalar(
            select(FiscalDocument)
            .where(FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave == prova.chave)
            .execution_options(populate_existing=True)
        )
        await db.commit()
        if com_a_prova is None or not tem_autorizacao(com_a_prova):
            raise DocumentoNaoEncontrado(prova.chave)
        return com_a_prova
    if achado is None:
        causa = f"nenhuma tentativa da cadeia assinou o XML do digVal {prova.dig_val}"
        await _anotar_divergencia(db, tenant, registro, prova, causa=causa, ator=quem_pediu)
        raise prova
    dono, documento_dono = achado
    await db.refresh(dono, with_for_update=True)
    try:
        if documento_dono.chave:
            raise NfeProcInvalido("chave_divergente", "ela já tem outra chave")
        # Verifica o `nfeProc` com o XML dela antes de gravar; o registro dela acompanha (`registrar_autorizacao`).
        await gravar_autorizacao(
            db,
            documento_dono,
            chave=prova.chave,
            protocolo_xml=prova.protocolo_xml,
            protocolo=prova.protocolo,
            motivo=prova.motivo_autorizador,
        )
    except NfeProcInvalido as erro:
        causa = f"a tentativa {dono.referencia} assinou esse XML, mas o nfeProc dela não confere ({erro.motivo})"
        await _anotar_divergencia(db, tenant, registro, prova, causa=causa, ator=quem_pediu)
        raise prova from erro
    documento.chave = None
    await db.flush()
    documento_dono.chave = prova.chave
    # A linha que a substituta herdou (`linha_refeita`) volta com a chave.
    if linha is not None:
        linha.fiscal_document_id = documento_dono.id
    await db.flush()
    anterior = registro.estado
    if anterior in documentos.A_RECONSULTAR | {contrato.EM_CONTINGENCIA}:
        registro.estado = "rejeitado"
        registro.rejeicao = {
            "cStat": "204",
            "xMotivo": (
                f"Duplicidade de NF-e: a chave {prova.chave} está autorizada para a tentativa {dono.referencia}, "
                "que chegou ao autorizador depois de dada como não enviada"
            ),
        }
        await documentos.avisar_mudanca(db, tenant, registro, anterior=anterior)
    for quem, resultado, motivo in (
        (
            dono,
            dono.estado,
            f"autorização trazida pela consulta da tentativa {registro.referencia}",
        ),
        (registro, registro.estado, f"chave devolvida à tentativa {dono.referencia}"),
    ):
        await auditoria.registrar(
            db,
            acao=f"v2.{modelo}.reconsultar",
            recurso_tipo="documento_v2",
            ator=quem_pediu,
            tenant_id=tenant_id,
            recurso_id=prova.chave,
            resultado=resultado,
            detalhe={
                "chave": prova.chave,
                "cstat": cstat_da_prova(documento_dono) if quem is dono else "204",
                "idempotency_key": quem.referencia,
                "motivo": motivo,
            },
        )
    if linha is not None:
        await desfecho.sincronizar(
            db, ator=quem_pediu, tenant_id=tenant_id, linha=linha, documento=documento_dono
        )
    await db.commit()
    return documento_dono


async def _dono_da_assinatura(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, dig_val: str
) -> tuple[DocumentoV2, FiscalDocument] | None:
    """Na cadeia de `substitui_referencia` que termina em `registro`, a tentativa que cedeu a chave e cujo XML
    assinado tem o `DigestValue` do protocolo."""
    async for anterior, dela in documentos.tentativas_anteriores(db, tenant, registro):
        if dela is not None and not dela.chave and digest_assinado(dela.xml_assinado) == dig_val:
            return anterior, dela
    return None


async def _anotar_divergencia(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    prova: ProtocoloDeOutraAssinatura,
    *,
    causa: str,
    ator: str,
) -> None:
    """A chave autorizada para um XML que não se devolve a ninguém: guarda o protocolo para o operador, registra na
    trilha e avisa no primeiro caso. O protocolo inteiro fica só no registro, que a conta
    dona lê; a trilha leva a chave. A chave do emitente pessoa física (produtor rural) traz o CPF dele."""
    primeira = not tem_autorizacao_de_outro_xml(registro)
    registro.rejeicao = {
        **(registro.rejeicao or {}),
        "codigo": CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value,
        "xMotivo": f"a chave {prova.chave} está autorizada (nProt {prova.protocolo}) para outro XML: {causa}",
        "nProt": prova.protocolo,
        "digVal": prova.dig_val,
        "protNFe": prova.protocolo_xml.decode("utf-8", "replace"),
    }
    if primeira:
        await documentos.avisar(
            db, tenant, registro, tipo_evento="documento.autorizacao_divergente"
        )
    await auditoria.registrar(
        db,
        acao=f"v2.{registro.modelo}.reconsultar",
        recurso_tipo="documento_v2",
        ator=ator,
        tenant_id=tenant.id,
        recurso_id=prova.chave,
        resultado="autorizacao_de_outro_xml",
        detalhe={
            "chave": prova.chave,
            "cstat": etree.fromstring(prova.protocolo_xml, parser_endurecido()).findtext(
                ".//{*}cStat"
            ),
            "idempotency_key": registro.referencia,
            "motivo": causa,
        },
    )
    await db.commit()


__all__ = ["devolver_chave"]
