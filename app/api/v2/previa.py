"""`POST /v2/{modelo}/previa` — papel de treino: o PDF do documento, a partir do pedido da emissão.

O corpo é o mesmo de `POST /v2/{modelo}/documentos`, e o que se decide pelo pedido é conferido pelo mesmo código:
campos, regras, totais, montagem e XSD. Nada é transmitido, numerado, gravado, cobrado na cota nem avisado, e o A1 não é
aberto (`app.contrato_v2.previa`). O que depende de outro documento da casa (`referencia` já usada,
`substitui_referencia`) e da habilitação de produção não é olhado: é da emissão.

Antes de montar, assinar e desenhar, a rota encerra a transação e devolve a conexão: a prévia não faz a emissão nem o
cadastro esperarem. Montar e assinar NF-e, NFC-e, CT-e e MDF-e roda fora do laço de eventos, em vagas próprias, com os
mesmos limites por empresa e por consumidor dos PDFs (`PDF_GERACOES_*`).

O PDF é o do gerador da emissão, com a faixa "SEM VALOR FISCAL" em cada folha, o protocolo vazio, o número do pedido
(sem ele, 1), a chave com o mês 00 e o QR Code que não leva a consulta nenhuma.
"""

from collections.abc import Callable
from contextvars import copy_context
from functools import lru_cache, partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from lxml import etree
from pydantic import Discriminator, Tag
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import emissoes, nfe_emissao, transportes_transmissao
from app.api.v1.contingencia import xml_do_impresso
from app.api.v1.transportes import com_dados_do_tenant, recusa_de_leiaute
from app.api.v2 import nfse, transportes
from app.api.v2.documentos import _modelo_com_motor, preparar_pedido
from app.api.v2.previa_nfse import NfseNacionalPreviaV2In, emitente_impresso
from app.api.v2.representacao import escolher_formato
from app.cadastro.logos import logo_do_emitente
from app.certificates import service as certificados
from app.contingencia import regras
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.numeracao import PedidoV2NumeradoIn
from app.contrato_v2.previa import certificado_descartavel, para_impresso
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.transmissao import exigir_escopo_de_emissao
from app.core.xml_seguro import ler_xml_externo
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import EmThread, gerar_pdf
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.nfce_desenho import DESCRICAO_DA_LARGURA, LarguraDaBobina
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfse.service import ErroDanfse, gerar_do_xml
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.assinatura import gerar_e_assinar_nfe
from app.nfe.identidade import exigir_emitente_pf
from app.nfe.pedido import montar_nota
from app.nfe.responsavel_tecnico_servico import sem_csrt
from app.nfe.validacao import ErroValidacaoNFe, validar_xsd
from app.nfse import servico as servico_nfse
from app.nfse.constants import GRUPO_DO_EMITENTE
from app.nfse.dps import extrair_id
from app.nfse.nota_simulada import ano_mes_da_dps, chave_simulada, nfse_da_dps

router = APIRouter(tags=["contrato-v2"])

ESCOPO = "a prévia usa o escopo da emissão: `emissao` na chave de API"
RESPOSTAS: dict[int | str, dict[str, Any]] = {
    200: {
        "content": {"application/pdf": {}},
        "description": "PDF com a faixa SEM VALOR FISCAL; nada é gravado",
    },
    409: {"description": "O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA"},
    422: {"description": "Os mesmos erros de pedido da emissão"},
}


@lru_cache(maxsize=1)
def _montagens() -> EmThread:
    """As vagas de montagem e assinatura: separadas das do PDF, com os mesmos números."""
    conf = get_settings()
    return EmThread(
        conf.pdf_geracoes_simultaneas,
        0,
        por_empresa=conf.pdf_geracoes_por_empresa,
        por_consumidor=conf.pdf_geracoes_por_consumidor,
    )


async def _montar[T](funcao: Callable[[], T]) -> T:
    """`funcao()` numa thread, com o contexto da requisição."""
    return await _montagens().rodar(copy_context().run, funcao)


#: A prévia não é um documento que se possa buscar de novo.
SEM_CACHE = {"Cache-Control": "no-store"}


async def _desenhar(
    db: AsyncSession, funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any
) -> bytes:
    """O PDF pelas mesmas vagas dos impressos.

    A sessão é encerrada antes: o desenho não segura transação, trava nem conexão.
    """
    await db.close()
    try:
        return await gerar_pdf(funcao, *args, **kwargs)
    except (ErroRepresentacao, ErroDanfse) as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc


#: Os campos do emitente que o papel mostra e que o XSD deixa passar só com espaço não separável (U+00A0).
CAMPOS_DO_EMITENTE = ("xNome", "xLgr", "nro", "xBairro", "xMun")


def _exigir_emitente_legivel(xml: bytes) -> None:
    """Campo só com espaços, de qualquer tipo, é campo em branco no papel: 422, como o vazio."""
    emit = ler_xml_externo(xml).find(".//{*}emit")
    assert emit is not None
    em_branco = [
        etree.QName(e).localname
        for e in emit.iter()
        if etree.QName(e).localname in CAMPOS_DO_EMITENTE and not (e.text or "").strip()
    ]
    if em_branco:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"nome e endereço do emitente não podem ficar em branco: revise `emitente` ({', '.join(em_branco)})",
            campo="emitente",
        )


# ---------------------------------------------------------------------------- NFS-e nacional


def _cnpj_do_emitente(dps: bytes) -> str:
    """O CNPJ de quem a DPS diz que emite; vazio quando é pessoa física, que o cadastro não guarda."""
    inf = ler_xml_externo(dps).find("{*}infDPS")
    assert inf is not None
    grupo = GRUPO_DO_EMITENTE.get(inf.findtext("{*}tpEmit") or "", "prest")
    return inf.findtext(f"{{*}}{grupo}/{{*}}CNPJ") or ""


#: O corpo da emissão; no obsoleto, que não diz quem emite, mais `emitente_do_papel`.
CorpoDaPrevia = Annotated[
    Annotated[nfse.PedidoNfseV2In, Tag("dps")] | Annotated[NfseNacionalPreviaV2In, Tag("obsoleto")],
    Discriminator(nfse._formato),
]


@router.post(
    f"/{nfse.MODELO}/previa",
    summary="Papel de treino: o DANFSe do pedido, sem transmitir nem gravar",
    response_class=Response,
    responses=RESPOSTAS,
)
async def previa_nfse(
    corpo: CorpoDaPrevia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    exigir_escopo_de_emissao(tenant, detalhe=ESCOPO)
    papel = None
    pedido: nfse.PedidoNfseV2In | nfse.NfseNacionalV2In
    if isinstance(corpo, NfseNacionalPreviaV2In):
        papel = corpo.emitente_do_papel
        # Daqui em diante, o corpo da emissão: o campo da prévia não vai para a fatura.
        pedido = nfse.NfseNacionalV2In.model_validate(
            corpo.model_dump(exclude={"emitente_do_papel"}, exclude_unset=True)
        )
    else:
        pedido = corpo
    await nfse._conferir_rota(db, tenant, pedido, settings)
    dados = nfse._dados_da_emissao(pedido)
    fatura = emissoes.fatura_da_emissao(
        dados, nfse.chave_da_fatura(nfse.MODELO, pedido.referencia), tenant.id
    )
    # Só o CNPJ gravado com o A1 ativo, que vale de prestador quando a configuração não diz: o cofre não é aberto.
    ativo = await certificados.ativo(db, tenant.id)
    try:
        dps, versao = await servico_nfse.dps_de_previa(
            db,
            fatura,
            municipio_ibge=dados.municipio_ibge,
            prestador_cnpj=dados.prestador_cnpj,
            titular_cnpj=None if ativo is None else ativo.cnpj,
            certificado=certificado_descartavel(),
            settings=settings,
        )
    except servico_nfse.IndicadorOperacaoRecusado as exc:
        raise ErroDeCliente(
            CodigoErro.NFSE_CINDOP_INVALIDO,
            detalhe=str(exc),
            situacao=exc.situacao,
            c_ind_op=exc.c_ind_op,
            data_referencia=exc.data.isoformat(),
        ) from exc
    except servico_nfse.ErroDeEmissao as exc:
        raise nfse._recusa_local(exc, str(exc)) from exc
    # Mês 00 também na chave da NFS-e: a de uma nota emitida leva o mês do `dhEmi`.
    chave = chave_simulada(extrair_id(dps), versao, f"{ano_mes_da_dps(dps)[:2]}00")
    # O nome e o endereço de quem emite a DPS não leva: vêm do pedido ou, o nome, do cadastro.
    informado, grupo = (
        (pedido.emitente, "emitente")
        if isinstance(pedido, nfse.PedidoNfseV2In)
        else (papel, "emitente_do_papel")
    )
    emitente = await emitente_impresso(
        db, tenant.id, informado, cnpj=_cnpj_do_emitente(dps), grupo=grupo
    )
    xml = nfse_da_dps(dps, chave, versao, emitente_do_papel=emitente).decode()
    pdf = await _desenhar(
        db,
        gerar_do_xml,
        xml,
        situacao=SituacaoImpressa.VIGENTE,
        simulacao=True,
        previa=True,
        logo=await logo_do_emitente(db, tenant.id, xml),
    )
    return Response(content=pdf, media_type="application/pdf", headers=SEM_CACHE)


# ---------------------------------------------------------------------------- CT-e e MDF-e


def _rota_de_transporte(doc: transportes._Doc) -> None:
    Pedido = transportes._corpo(doc.em_tags, doc.pedido)

    @router.post(
        f"/{doc.modelo}/previa",
        summary=f"Papel de treino do {doc.nome}: o impresso do pedido, sem transmitir nem gravar",
        response_class=Response,
        responses=RESPOSTAS,
        operation_id=f"previa_{doc.modelo}".replace("-", "_"),
    )
    async def previa(
        pedido: Pedido,  # type: ignore[valid-type]
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        exigir_escopo_de_emissao(tenant, detalhe=ESCOPO)
        convertido = transportes.pedido_de_previa(doc, pedido)
        montagem = doc.montagem(convertido, AmbienteFiscal(convertido.ambiente))
        perfil, tp_emis = montagem["perfil"], montagem["tp_emis"]
        regra = regras.modalidade(perfil.modelo, tp_emis) if tp_emis != "1" else None
        transportes_transmissao._svc_da_uf(perfil, uf=montagem["uf"], tp_emis=tp_emis, regra=regra)
        if (conferir := montagem["conferir"]) is not None:
            conferir()
        para_dominio = await com_dados_do_tenant(montagem["para_dominio"], sessao=db, tenant=tenant)
        await db.close()
        assinar = partial(
            transportes_transmissao.assinar_com_recusas,
            perfil=perfil,
            assinar=montagem["assinar"],
            para_dominio=para_dominio,
            certificado=certificado_descartavel(),
        )
        impresso = await _montar(lambda: para_impresso(assinar()))
        _exigir_emitente_legivel(impresso)
        registrar_representacoes()
        tipo, formato = doc.representacao
        pdf = await _desenhar(
            db,
            gerar_representacao,
            tipo,
            xml_do_impresso(doc.codigo, impresso),
            formato=formato,
            situacao=SituacaoImpressa.VIGENTE,
            simulacao=True,
            previa=True,
            logo=await logo_do_emitente(db, tenant.id, impresso),
        )
        return Response(content=pdf, media_type="application/pdf", headers=SEM_CACHE)


for _doc in transportes.DOCUMENTOS:
    _rota_de_transporte(_doc)


# ---------------------------------------------------------------------------- NF-e e NFC-e


@router.post(
    "/{modelo}/previa",
    summary="Papel de treino: o DANFE ou o cupom do pedido, sem transmitir nem gravar",
    response_class=Response,
    responses=RESPOSTAS,
)
async def previa_nfe(
    modelo: ModeloV2,
    pedido: PedidoV2NumeradoIn,
    formato: Literal["a4", "simplificado", "cupom"] | None = Query(
        default=None, description="NF-e: a4 (padrão) ou simplificado; NFC-e: cupom"
    ),
    largura: LarguraDaBobina | None = Query(default=None, description=DESCRICAO_DA_LARGURA),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    cfg = _modelo_com_motor(modelo)
    codigo = str(cfg.codigo)
    representacao = escolher_formato(modelo, codigo, formato, largura)
    exigir_escopo_de_emissao(tenant, detalhe=ESCOPO)
    convertido = await preparar_pedido(db, tenant, pedido, codigo)
    ambiente = ambiente_do_contrato_v2(pedido.ambiente)
    if pedido.tpEmis == "4":
        destinatario = convertido.conteudo.destinatario
        await nfe_emissao.exigir_epec_possivel(
            db,
            tenant_id=tenant.id,
            pedido=convertido.pedido,
            destinatario=destinatario.documento if destinatario is not None else None,
            ambiente=ambiente,
        )
    # Só o que a SVC recusa pelo cadastro; se ela está no ar, é da emissão (a prévia não usa a rede).
    await nfe_emissao.enderecos_da_svc(db, pedido=convertido.pedido, ambiente=ambiente)
    await exigir_emitente_pf(
        db,
        tenant.id,
        cpf=pedido.emitente.cpf,
        uf=pedido.emitente.uf,
        ie=pedido.emitente.ie,
        serie=pedido.serie,
        tipo_emissao=pedido.tpEmis,
        modelo=int(codigo),
        travar=False,
    )
    # Sem o CSRT, que fica no cofre e não aparece no impresso.
    responsavel = await sem_csrt(db, tenant.id)
    await db.close()

    def _documento() -> bytes:
        nota = montar_nota(
            convertido.pedido,
            numero=pedido.numero or 1,
            serie=pedido.serie,
            permitir_nfce=codigo == "65",
        )
        nota.ambiente = tp_amb_do_contrato_v2(pedido.ambiente)
        nota.responsavel_tecnico = responsavel
        nota.dh_emissao = convertido.dh_emissao
        try:
            assinada = gerar_e_assinar_nfe(nota, certificado_descartavel())
            validar_xsd(assinada)
        except ErroValidacaoNFe as exc:
            raise recusa_de_leiaute(exc, regra="XSD oficial do leiaute 4.00") from exc
        return para_impresso(assinada)

    impresso = await _montar(_documento)
    _exigir_emitente_legivel(impresso)
    registrar_representacoes()
    pdf = await _desenhar(
        db,
        gerar_representacao,
        "nfce" if codigo == "65" else "nfe",
        xml_do_impresso(codigo, impresso),
        formato=representacao,
        situacao=SituacaoImpressa.VIGENTE,
        simulacao=True,
        previa=True,
        largura_mm=int(largura or 80),
        logo=await logo_do_emitente(db, tenant.id, impresso),
    )
    return Response(content=pdf, media_type="application/pdf", headers=SEM_CACHE)


__all__ = ["router"]
