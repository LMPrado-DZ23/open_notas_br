"""Confirmação do serviço de transporte (110117) pelo **contratante** do MDF-e recebido.

O autor é o contratante do MDF-e (MOC MDF-e 3.00b §6.6: "O autor é o contratante do MDFe"), não o emitente: o
documento que ele conhece é o que chegou pela distribuição DF-e (`documentos_recebidos`), e o evento mora em
`eventos_recebido` (migration 0070), como o desacordo do tomador do CT-e (`app.cte.evento_tomador`).

Regras do evento (§6.6.1, códigos conferidos pelas coordenadas do texto no PDF): 636 (sequência de 1 a 99), 222
(protocolo diferente do cadastrado: o protocolo vem do documento recebido), 218 (cancelado), **747** (MDF-e do modal
rodoviário) e **748** (o autor é um dos contratantes do MDF-e: o CNPJ base do certificado é o de um
`infANTT/infContratante`). A observação do §6.6.1 vale aqui: o `nSeqEvento` é controlado pelo autor, e a duplicidade
(631) de outro autor volta como recusa (409) para o próximo pedido sair na sequência seguinte.

Contratante pessoa física ou estrangeiro não passa por aqui: o evento é assinado com certificado de CNPJ.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria, xml_seguro
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.retorno_de_evento import (
    Duvida,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    sem_os_de_outra_origem,
    transmitir,
)
from app.core.transmissao import MODELO_MDFE, exigir_producao_habilitada
from app.core.ufs import sigla_de
from app.cte.evento_tomador import documento_recebido
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido
from app.db.models.tenant import Tenant
from app.mdfe import evento as construtor
from app.mdfe.evento import SEQUENCIA_MAX_DO_TIPO, ErroEventoMDFe
from app.mdfe.evento_retorno import ResultadoEventoMDFe
from app.mdfe.evento_servico import (
    NS,
    EventoRegistrado,
    enviar_e_ler,
    repete,
    resposta_do_evento,
    url_evento,
)
from app.nfe.transporte import TransporteSOAP
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

TIPO_DOCUMENTO = "mdfe"
CSTAT_OCUPA = frozenset({"134", "135", "136", "631"})


def _exigir_vivo(linha: DocumentoRecebido) -> None:
    problema = (
        ("218", "cancelado")
        if linha.situacao == "cancelada"
        else None
        if linha.protocolo
        else ("222", "sem protocolo de autorização gravado")
    )
    if problema is not None:
        regra, motivo = problema
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o MDF-e está {motivo} (rejeição {regra}): o autorizador recusa o evento; nada foi enviado",
        )


def _exigir_rodoviario(raiz: etree._Element) -> None:
    """747 (§6.6.1 K04): o MDF-e é do modal rodoviário."""
    if not raiz.xpath("//mdfe:infMDFe/mdfe:infModal/mdfe:rodo", namespaces=NS):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "rejeição 747: o MDF-e deve ser do modal rodoviário para o evento de confirmação do serviço "
                "(MOC MDF-e 3.00b §6.6.1 K04); nada foi enviado"
            ),
        )


def _contratante_do_certificado(raiz: etree._Element, certificado) -> str:
    """CNPJ do contratante cujo CNPJ base é o do certificado (748)."""
    contratantes = [
        texto.strip()
        for texto in raiz.xpath(
            "//mdfe:rodo/mdfe:infANTT/mdfe:infContratante/mdfe:CNPJ/text()", namespaces=NS
        )
    ]
    do_certificado = normalizar_cnpj(getattr(certificado, "cnpj", None))
    achado = next((cnpj for cnpj in contratantes if mesma_raiz(cnpj, do_certificado)), None)
    if achado is None or not do_certificado:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                "rejeição 748: o autor do evento deve ser um dos contratantes do MDF-e (CNPJ base do "
                f"certificado: {do_certificado or 'sem CNPJ'}; contratantes com CNPJ no XML: "
                f"{', '.join(contratantes) or 'nenhum'}); nada foi enviado"
            ),
        )
    return achado


#: O `detEvento` de `evConfirmaServMDFe_v3.00.xsd` tem só `descEvento` e `nProt`: o CNPJ do autor fica em
#: `infEvento`, fora da identidade do pedido (`detalhe_canonico`). A repetição é achada antes do certificado, com
#: este valor no lugar dele, e `test_mdfe_evento.py::test_detalhe_da_confirmacao_nao_depende_do_cnpj` prova que o
#: resultado é o mesmo com o CNPJ real.
CNPJ_PROVISORIO = "00000000000000"


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    ambiente: str | None = None,
) -> EventoRegistrado:
    """Registra a confirmação do serviço (110117) e persiste a prova (evento assinado e `procEventoMDFe`)."""
    tipo = construtor.TIPO_CONFIRMACAO_SERVICO
    tenant_id = tenant.id
    linha = await documento_recebido(
        db, rotulo="MDF-e", modelo="mdfe", tenant_id=tenant_id, chave=chave, ambiente=ambiente
    )
    linha_id = linha.id
    ambiente_documento = ambiente_fiscal(linha.ambiente)
    tp_amb_evento = tp_amb(ambiente_documento)
    _exigir_vivo(linha)
    try:
        raiz = xml_seguro.ler_xml_externo((linha.xml_completo or "").encode("utf-8"))
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd) as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"o XML recebido gravado não é legível ({exc}): não é possível identificar o autor",
        ) from exc

    trava = f"evento-recebido:{TIPO_DOCUMENTO}:{chave}:{tipo}"
    await travar(db, tenant_id, trava)
    anteriores = list(
        (
            await db.execute(
                select(EventoRecebido)
                .where(
                    EventoRecebido.documento_recebido_id == linha_id,
                    EventoRecebido.tipo_evento == tipo,
                )
                .order_by(EventoRecebido.sequencia)
            )
        )
        .scalars()
        .all()
    )

    def montar(n_seq: int, cnpj: str = CNPJ_PROVISORIO) -> bytes:
        try:
            return construtor.montar_confirmacao_servico(
                chave=chave,
                cnpj=cnpj,
                protocolo=linha.protocolo or "",
                n_seq=n_seq,
                ambiente=tp_amb_evento,
            )
        except ErroEventoMDFe as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    detalhe = construtor.detalhe_canonico(montar(1))
    # O 631 de tentativa nossa conta (está no autorizador, sem a prova); o de outra origem fica sem XML.
    registradas = [
        item
        for item in await sem_os_de_outra_origem(db, anteriores, chave=chave)
        if item.cstat in CSTAT_OCUPA and (item.cstat != "631" or item.xml_evento)
    ]
    if registradas and repete(registradas[-1], detalhe):
        return resposta_do_evento(registradas[-1], chave=chave, aceito=True, duplicado=True)
    # Produção (E9) depois da repetição, que só devolve o gravado, e antes do certificado e da rede.
    exigir_producao_habilitada(tenant, modelo=MODELO_MDFE, ambiente=ambiente_documento)
    _exigir_rodoviario(raiz)
    registro_cert = await certificados.ativo(db, tenant_id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: o evento precisa ser assinado pelo contratante",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    cnpj = _contratante_do_certificado(raiz, certificado)

    pendentes = [item for item in anteriores if item.cstat is None]
    repetida = next((item for item in pendentes if repete(item, detalhe)), None)
    if repetida is not None:
        sequencia = repetida.sequencia
    else:
        ocupadas = [item for item in anteriores if item.cstat in CSTAT_OCUPA]
        sequencia = max((item.sequencia for item in ocupadas + pendentes), default=0) + 1
        if sequencia > SEQUENCIA_MAX_DO_TIPO[tipo]:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    f"a sequência do evento {tipo} deste MDF-e chegou a {SEQUENCIA_MAX_DO_TIPO[tipo]}, "
                    "o máximo do MOC (§6.6.1 K01, rejeição 636)"
                ),
            )
    assinado = construtor.assinar(montar(sequencia, cnpj), certificado)

    uf = sigla_de(chave[:2])
    url = await url_evento(db, uf=uf, ambiente=ambiente_documento)

    registro = next((item for item in anteriores if item.sequencia == sequencia), None)
    exigir_sem_reserva_vigente(registro)
    nova = registro is None
    # Tentativa anterior nossa nesta sequência, sem resposta: pode estar registrada.
    duvida = Duvida(pode_estar_registrado(registro))
    recusada: dict[str, Any] | None = None
    if registro is None:
        registro = EventoRecebido(
            tenant_id=tenant_id,
            documento_recebido_id=linha_id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        db.add(registro)
    elif not duvida.existe:
        recusada = foto_do_desfecho(registro)
        registro.cstat = None
        registro.motivo = None
        registro.protocolo_evento = None
        registro.proc_evento = None
        registro.xml_evento = assinado.decode("utf-8")
    dono = reservar(registro)
    await db.commit()

    # Sem trava durante a rede: a tentativa fica reservada e a trava volta depois, com a linha relida.
    async def enviar() -> tuple[ResultadoEventoMDFe, bytes | None]:
        return await enviar_e_ler(
            transporte,
            uf=uf,
            url=url,
            assinado=assinado,
            ambiente=tp_amb_evento,
            chave=chave,
            tipo=tipo,
            sequencia=sequencia,
        )

    resultado, proc = await transmitir(
        db,
        registro,
        retomar_trava=lambda: travar(db, tenant_id, trava),
        enviar=enviar,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    async with concluindo(db, registro, lambda: travar(db, tenant_id, trava), dono):
        aceito = resultado.registrado or (resultado.duplicado and duvida.existe)
        # A recusa de uma nova tentativa não diz se a anterior, sem resposta, foi registrada: a linha segue pendente.
        em_duvida = duvida.existe and not aceito
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = proc.decode("utf-8") if proc is not None else None
            if not resultado.duplicado:
                registro.xml_evento = assinado.decode("utf-8")
            elif not aceito:
                # O evento desta sequência é de outra origem: o conteúdo dele não é o que este pedido enviou.
                registro.xml_evento = None

        await auditoria.registrar(
            db,
            acao="mdfe.evento_contratante",
            recurso_tipo=TIPO_DOCUMENTO,
            recurso_id=chave,
            ator=tenant.api_key_prefix,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": tipo,
                "sequencia": sequencia,
                "cstat": resultado.cstat,
                "aceito": aceito,
            },
        )
        await db.commit()

    if resultado.duplicado and not aceito:
        raise ErroDeCliente(
            CodigoErro.EVENTO_SEQUENCIA_EM_USO,
            detalhe=(
                f"o autorizador acusou duplicidade na sequência {sequencia} do evento {tipo}, e não há "
                "tentativa pendente deste sistema com o mesmo conteúdo: outro contratante pode já ter usado "
                "esta sequência (MOC §6.6.1). O evento deste pedido NÃO foi registrado; o próximo pedido "
                "sai na sequência seguinte"
            ),
        )
    resposta = resposta_do_evento(
        registro, chave=chave, aceito=aceito, duplicado=resultado.duplicado
    )
    if em_duvida:
        return replace(
            resposta, cstat=resultado.cstat, motivo=resultado.motivo, desfecho_pendente=True
        )
    return resposta


__all__ = ["registrar"]
