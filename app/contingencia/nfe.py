"""NF-e (55) e NFC-e (65) em contingência: emitir sem autorização prévia e registrar o EPEC.

Emissão **sem** autorização prévia (NFC-e off-line, tpEmis 9; NF-e EPEC, tpEmis 4):

1. **reserva um número novo** — "É vedada a reutilização, em contingência, de número de NFC-e transmitida com tipo
   de emissão 'Normal'" (MOC 7.0 Anexo IV §5); para o EPEC, "com número diferente de qualquer NF-e que tenha sido
   transmitida com outro tpEmis" (MOC 7.0 §3.3.1). A numeração é a mesma sequência do tenant + série + modelo, então
   o número nunca se repete;
2. gera com `tpEmis`, `dhCont` e `xJust` (a chave já nasce com o `tpEmis`), assina e valida no XSD 4.00;
3. grava o documento **e** a linha de contingência no mesmo commit — nenhum documento fica sem prazo registrado.

EPEC da NF-e: o evento 110140 vai ao Web Service de Registro de Eventos do **Ambiente Nacional** (MOC 7.0 §3.3,
"O EPEC deve ser enviado para o Ambiente Nacional (AN)"); o sucesso é `cStat 136` — "não existe a possibilidade do
retorno 135" (§5.12.4) — ou `573` (já registrado). O `485` (regra 3P12-10: "Verificar se já existe EPEC para a numeração
da NF-e") também não é recusa: há EPEC no AN, talvez o desta chave, e a linha fica pendente sem protocolo.

EPEC da NFC-e (só SP): mesmo fluxo, com o evento e o serviço da SEFAZ-SP (`app.contingencia.nfce_epec`).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import ErroCertificado
from app.contingencia import desfecho, nfce_epec
from app.contingencia import servico as contingencia
from app.contrato_v2.venda import conferir_documento_e_soltar
from app.core import auditoria, retorno_de_evento, servicos_soap
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_EPEC_RECUSADO,
    DocumentoContingencia,
)
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe import epec, numeracao, responsavel_tecnico_servico
from app.nfe.assinatura import gerar_e_assinar_nfe
from app.nfe.base import NotaFiscal
from app.nfe.pedido import PedidoNfceIn, PedidoNfeIn, _extrair_chave, montar_nota
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import validar_xsd

NS = {"n": "http://www.portalfiscal.inf.br/nfe"}


@dataclass(frozen=True, slots=True)
class EmitidoEmContingencia:
    documento: FiscalDocument
    linha: DocumentoContingencia
    assinada: bytes
    numero: int


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    valores = raiz.xpath(f"{caminho}/text()", namespaces=NS)
    return str(valores[0]).strip() if valores else None


async def emitir_sem_autorizacao(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID | None,
    pedido: PedidoNfeIn,
    certificado: object,
    ambiente: AmbienteFiscal,
    ator: str,
    numero: int | None = None,
    ajustar_nota: Callable[[NotaFiscal], None] | None = None,
    refeita: DocumentoContingencia | None = None,
    antes_de_auditar: Callable[[], Awaitable[None]] | None = None,
) -> EmitidoEmContingencia:
    """Reserva número, gera, assina, valida e grava documento + contingência. Não transmite e não faz commit.

    `antes_de_auditar` roda com o documento e a linha gravados e antes da trilha, que trava a cabeça da trilha do
    tenant e vem depois das outras travas (`app.core.auditoria.registrar`): no `/v2`, a venda conferida de novo com
    os documentos da cadeia travados.

    `numero` e `ajustar_nota` são os de `app.nfe.servico.emitir`. `refeita` é a linha da nota rejeitada na regularização
    que esta corrige com o mesmo número: a linha, com o EPEC que ela já tem, passa para o documento novo."""
    eh_nfce = isinstance(pedido, PedidoNfceIn)
    modelo = "65" if eh_nfce else "55"
    if numero is None:
        numero = await numeracao.reservar(
            sessao,
            tenant_id,
            emitente=pedido.emitente.identificador,
            ambiente=tp_amb(ambiente),
            serie=pedido.serie,
            modelo=int(modelo),
        )
    nota = montar_nota(pedido, numero=numero, serie=pedido.serie, permitir_nfce=eh_nfce)
    nota.ambiente = tp_amb(ambiente)
    # Contingência também leva o `infRespTec` do tenant, com o CSRT da UF (V7 §10.10, NT 2018.005).
    nota.responsavel_tecnico = await responsavel_tecnico_servico.do_tenant(
        sessao, tenant_id, uf=nota.emitente.uf
    )
    if ajustar_nota is not None:
        ajustar_nota(nota)
    assinada = gerar_e_assinar_nfe(nota, certificado)  # type: ignore[arg-type]
    validar_xsd(assinada)

    chave = _extrair_chave(assinada)
    raiz = etree.fromstring(assinada)
    emissao = datetime.fromisoformat(_texto(raiz, "//n:ide/n:dhEmi") or "")
    documento = FiscalDocument(
        tenant_id=tenant_id,
        invoice_id=invoice_id,
        tipo_documento=TipoDocumento.NFCE if eh_nfce else TipoDocumento.NFE,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(pedido.serie),
        xml_assinado=assinada.decode("utf-8"),
        emitido_em=emissao,
        mensagem_status=f"emitida em contingência (tpEmis {pedido.tipo_emissao}), sem autorização",
    )
    sessao.add(documento)
    await sessao.flush()
    # Inalcançável: `PedidoNfeIn._contingencia_coerente` recusa tpEmis diferente de 1 sem `contingencia` (422).
    assert pedido.contingencia is not None
    linha = contingencia.registrar(
        sessao,
        documento=documento,
        modelo=modelo,
        tp_emis=pedido.tipo_emissao,
        uf=pedido.emitente.uf,
        ambiente=nota.ambiente,
        emitido_em=emissao,
        dh_cont=pedido.contingencia.dh_cont,
        justificativa=pedido.contingencia.justificativa.strip(),
        refeita=refeita,
    )
    if antes_de_auditar is not None:
        await antes_de_auditar()
    # Trilha na mesma transação do documento: toda emissão em contingência fica registrada, seja qual for a rota.
    await auditoria.registrar(
        sessao,
        acao="contingencia.emitir",
        recurso_tipo=documento.tipo_documento,
        recurso_id=chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado=linha.status,
        detalhe={
            "chave": chave,
            "modelo": modelo,
            "tp_emis": pedido.tipo_emissao,
            "uf": pedido.emitente.uf.upper(),
            "serie": pedido.serie,
            "numero": numero,
        },
    )
    return EmitidoEmContingencia(documento=documento, linha=linha, assinada=assinada, numero=numero)


def montar_epec(assinada: bytes, *, id_lote: str, certificado: object) -> bytes:
    """`envEvento` do EPEC com os dados **da própria NF-e** (MOC 7.0 §3.3.1), assinado e validado no XSD."""
    raiz = etree.fromstring(assinada)
    chave = _extrair_chave(assinada)
    dest_cnpj = _texto(raiz, "//n:dest/n:CNPJ")
    evento = epec.montar_evento(
        chave=chave,
        cnpj=_texto(raiz, "//n:emit/n:CNPJ") or "",
        uf=_texto(raiz, "//n:emit/n:enderEmit/n:UF") or "",
        ie=_texto(raiz, "//n:emit/n:IE") or "",
        valor_nf=_texto(raiz, "//n:total/n:ICMSTot/n:vNF") or "0",
        valor_icms=_texto(raiz, "//n:total/n:ICMSTot/n:vICMS") or "0",
        valor_st=_texto(raiz, "//n:total/n:ICMSTot/n:vST") or "0",
        dest_uf=_texto(raiz, "//n:dest/n:enderDest/n:UF") or "",
        dest_cnpj=dest_cnpj,
        dest_cpf=None if dest_cnpj else _texto(raiz, "//n:dest/n:CPF"),
        dest_id_estrangeiro=_texto(raiz, "//n:dest/n:idEstrangeiro"),
        dest_ie=_texto(raiz, "//n:dest/n:IE"),
        tp_nf=_texto(raiz, "//n:ide/n:tpNF") or "1",
        ambiente=_texto(raiz, "//n:ide/n:tpAmb") or "",
        dh_emi=_texto(raiz, "//n:ide/n:dhEmi"),
        dh_evento=dh_emi(datetime.now(UTC)),
    )
    return epec.assinar_env_evento(
        epec.montar_env_evento((evento,), id_lote=id_lote),
        certificado,
    )


async def registrar_epec(
    linha: DocumentoContingencia,
    *,
    assinada: bytes,
    certificado: object,
    transporte: TransporteSOAP,
    url: str,
    antes_de_anotar: nfce_epec.AntesDeAnotar = nfce_epec.sem_preparo,
) -> epec.ResultadoEPEC:
    """Envia o EPEC ao AN e anota o resultado na linha. Erros de transporte sobem para a rota decidir.

    `antes_de_anotar` roda entre a resposta e a gravação: é onde a trava volta e a linha é relida.
    """
    pedido = montar_epec(
        assinada,
        id_lote=_texto(etree.fromstring(assinada), "//n:ide/n:nNF") or "1",
        certificado=certificado,
    )
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=pedido, servico=servicos_soap.NFE_RECEPCAO_EVENTO
    )
    resultado = epec.interpretar_retorno(resposta.elemento)
    await antes_de_anotar(resultado)
    cstat = resultado.cstat_evento or resultado.cstat_lote
    motivo = resultado.motivo_evento or resultado.motivo_lote
    ja_numerado = resultado.cstat_evento == epec.CSTAT_EPEC_DUPLICIDADE_DE_NUMERO
    if ja_numerado or resultado.cstat_evento in epec.CSTAT_EPEC_ACEITO:
        # 136/573 só valem com lote processado e chave, tipo, sequência e ambiente vindos e iguais ao enviado.
        falta = resultado.divergencia(chave=linha.chave, ambiente=linha.ambiente)
        if falta is None and ja_numerado:
            falta = "já há EPEC para esta numeração"
        if falta is not None:
            contingencia.anotar_epec_a_confirmar(linha, cstat=cstat, motivo=motivo, falta=falta)
            return resultado
        contingencia.anotar_epec(
            linha,
            aceito=True,
            cstat=cstat,
            motivo=motivo,
            protocolo=resultado.protocolo,
            registrado_em=contingencia.instante_do_registro(resultado.dh_registro),
        )
        return resultado
    contingencia.anotar_epec(linha, aceito=False, cstat=cstat, motivo=motivo, protocolo=None)
    return resultado


async def exigir_epec_disponivel(
    sessao: AsyncSession, *, modelo: str, ambiente: str, tenant_id: uuid.UUID, cnpj: str
) -> None:
    """Recusa o EPEC antes de gastar número: sem serviço para enviar o evento, ou com EPEC de NFC-e vencido.

    NF-e: endpoint de evento do Ambiente Nacional na tabela oficial. NFC-e: o RecepcaoEPEC da SEFAZ-SP com fonte
    completa e nenhum EPEC do emitente pendente além do prazo (NT 2014.003 §04.2).
    """
    if modelo == "65":
        nfce_epec.exigir_transmissivel(ambiente)
        await nfce_epec.exigir_sem_epec_vencido(sessao, tenant_id=tenant_id, cnpj=cnpj)
        return
    await contingencia.url_do_servico(
        sessao,
        uf="AN",
        modelo="55",
        ambiente=ambiente,
        servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
        rotulo="registro de eventos do Ambiente Nacional",
    )


async def registrar_epec_da_nfe(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    ator: str,
    linha: DocumentoContingencia,
    documento: FiscalDocument,
    certificado: object,
    transporte: TransporteSOAP,
    url: str | None = None,
) -> None:
    """Envia o EPEC ao AN e anota o resultado, com os erros do catálogo. `url` só na simulação do `/v2`.

    Queda e SOAP Fault (504; o Fault não prova que o EPEC ficou de fora) gravam o que já existe — o documento e a
    linha sem EPEC — e mandam repetir `POST /v1/contingencia/{chave}/epec`: o AN responde `573` se o primeiro envio tiver chegado. Na NFC-e, a
    repetição de um EPEC que chegou volta `485`, que deixa a linha pendente sem inventar protocolo.

    Nada fica travado durante a rede: o EPEC é marcado na linha e confirmado antes (`contingencia.reservar_epec`), e
    outro pedido de EPEC ou de transmissão da mesma nota responde 409 enquanto a marca vale.
    """
    chave, ambiente = linha.chave, linha.ambiente
    repetir = f"POST /v1/contingencia/{chave}/epec"
    autoridade = "a SEFAZ-SP (RecepcaoEPEC)" if linha.modelo == "65" else "o Ambiente Nacional"
    assinada = (documento.xml_assinado or "").encode("utf-8")

    async def reler(*, com_contador: bool = False) -> DocumentoContingencia:
        """A trava da chave e a linha relida: o objeto da sessão é o mesmo, com o que está gravado agora. `com_contador`:
        antes de reservar o envio."""
        await travar(sessao, tenant_id, f"contingencia:{chave}")
        if com_contador:
            await contingencia.travar_contador(
                sessao, tenant_id=tenant_id, chave=chave, ambiente=ambiente
            )
        relida = await contingencia.obter(
            sessao, tenant_id=tenant_id, chave=chave, para_atualizar=True
        )
        assert relida is not None  # só o CASCADE do tenant a apaga
        return relida

    simulada = url is not None
    # Endpoint antes da marca: sem ele a recusa é local, e nada é gravado.
    if url is None and linha.modelo != "65":
        url = await contingencia.url_do_servico(
            sessao,
            uf="AN",
            modelo="55",
            ambiente=linha.ambiente,
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            rotulo="registro de eventos do Ambiente Nacional",
        )
    linha = await reler(com_contador=True)
    contingencia.exigir_sem_envio_vigente(linha)
    if contingencia.epec_registro(linha) is not None:
        # EPEC registrado não sai de novo, e nada muda na linha: uma recusa do reenvio a tiraria da fila.
        return
    await contingencia.exigir_fora_de_inutilizacao(sessao, linha, simulada=simulada)
    reservado = contingencia.reservar_epec(
        linha, ate=retorno_de_evento.agora() + contingencia.RESERVA_DO_ENVIO
    )
    await sessao.commit()
    autorizada = False

    async def antes_de_anotar(resultado: epec.ResultadoEPEC) -> None:
        nonlocal autorizada
        atual = await reler()
        aceito = resultado.cstat_evento in epec.CSTAT_EPEC_ACEITO
        if not (aceito or contingencia.e_dono(atual, reservado.dono)):
            await sessao.commit()
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=(
                    "outra requisição retomou o EPEC desta nota enquanto esta aguardava a resposta; repita o pedido "
                    "para ver o desfecho"
                ),
            )
        autorizada = atual.status == STATUS_AUTORIZADA

    async def soltar(*, sem_resposta: bool = False) -> None:
        """Nada para anotar: a linha volta a ser o que era, se ainda é desta requisição. `sem_resposta`: o EPEC saiu, e a
        recusa de um envio anterior deixa de ser o desfecho: este pode estar registrado."""
        atual = await reler()
        if contingencia.e_dono(atual, reservado.dono):
            atual.epec_motivo = reservado.ultimo_motivo
            atual.proxima_tentativa = reservado.proxima_tentativa
            if sem_resposta and atual.status == STATUS_EPEC_RECUSADO:
                contingencia.reabrir_epec(atual)
                await desfecho.acompanhar_v2(sessao, atual, documento)
        await sessao.commit()

    try:
        # Uma venda, uma nota: a recusa daqui volta a linha ao que era, como a que não transmitiu nada.
        await conferir_documento_e_soltar(sessao, tenant_id, documento.id)
        if linha.modelo == "65":
            await nfce_epec.registrar(
                linha,
                assinada=assinada,
                certificado=certificado,
                transporte=transporte,
                antes_de_anotar=antes_de_anotar,
            )
        else:
            await registrar_epec(
                linha,
                assinada=assinada,
                certificado=certificado,
                transporte=transporte,
                url=url or "",
                antes_de_anotar=antes_de_anotar,
            )
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # O SOAP Fault não prova que o EPEC ficou de fora: como a queda, a linha fica sem desfecho e a repetição (ou a
        # consulta da regularização) decide.
        await soltar(sem_resposta=True)
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"{autoridade} não respondeu ao EPEC ou respondeu SOAP Fault; o documento está gravado e o EPEC "
                "ficou sem desfecho"
            ),
            motivo=str(exc) or None,
            proxima_acao=f"repita {repetir}",
            pode_ter_sido_processada=True,
        ) from exc
    except (ErroDeCliente, ErroCertificado):
        # EPEC da NFC-e sem fonte para transmitir, ou A1 que não abre para o mTLS: nada saiu.
        await soltar()
        raise
    if linha.proxima_tentativa == reservado.dono:
        linha.proxima_tentativa = reservado.proxima_tentativa
    if autorizada:
        # A nota foi autorizada enquanto o EPEC estava na rede: o protocolo do EPEC fica, e o estado não regride.
        linha.status = STATUS_AUTORIZADA
    await desfecho.acompanhar_v2(sessao, linha, documento)
    await auditoria.registrar(
        sessao,
        acao="contingencia.epec",
        recurso_tipo=documento.tipo_documento,
        recurso_id=linha.chave,
        ator=ator,
        tenant_id=tenant_id,
        resultado=linha.status,
        detalhe={
            "chave": linha.chave,
            "cstat": linha.epec_cstat,
            "protocolo": linha.epec_protocolo,
        },
    )


__all__ = [
    "EmitidoEmContingencia",
    "emitir_sem_autorizacao",
    "exigir_epec_disponivel",
    "montar_epec",
    "registrar_epec",
    "registrar_epec_da_nfe",
]
