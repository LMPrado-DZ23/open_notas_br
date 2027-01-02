"""`/v2/vendas` — venda/pedido → documento, com gatilho idempotente (V7 §10.2, ADR 0016).

O que cada rota garante:

- **registrar** (`POST /v2/vendas`) — idempotente por escopo e payload: `(tenant, referencia)` com o hash canônico
  do corpo; mesma referência e mesmo corpo devolvem a mesma venda (200) sem emitir de novo; corpo diferente é
  `409 IDEMPOTENCIA_CONFLITO`. Duas requisições simultâneas são serializadas por trava no banco antes da leitura.
  As regras do gatilho `venda_registrada` são avaliadas na hora.
- **pagamento confirmado** (`POST /v2/vendas/{referencia}/pagamento-confirmado`) — avalia as regras do gatilho
  `pagamento_confirmado`. Repetir depois de o documento ter sido pedido devolve a venda como está.
- **consultar** (`GET /v2/vendas/{referencia}`) — a venda, a regra que decidiu e o estado do documento.

A emissão é a que já existe, chamada como está: NF-e e NFC-e pelo `POST /v2/{modelo}/documentos` (referência do
documento = referência da venda), NFS-e pelo `POST /v1/emissoes` (chave `venda:<referencia>`). Número, assinatura,
XSD, transmissão, prova e idempotência do documento são os deles; nenhum número é reservado aqui. Se a emissão
falhar antes de gravar o documento, a transação inteira volta — a venda também — e o mesmo pedido pode ser repetido.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Path, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import emissoes, nfe_emissao
from app.api.v1.regras_documento import regras_do_tenant
from app.api.v2 import documentos
from app.contrato_v2.contingencia import estado_vigente
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.numeracao import PedidoV2NumeradoIn
from app.contrato_v2.pedido import REFERENCIA, hash_canonico
from app.contrato_v2.repeticao import com_inteiros, exigir_inteiros, tolerar_texto
from app.contrato_v2.tipos import lendo_texto
from app.contrato_v2.vendas import (
    CORPO_DO_MODELO,
    MODELO_DA_ACAO,
    PagamentoConfirmadoIn,
    VendaIn,
    decidir,
)
from app.core import auditoria
from app.core.auditoria_cadeia import resumo_do_chamador
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import hoje_em_brasilia
from app.core.idempotencia import travar
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.models.vendas import Venda
from app.db.session import get_session
from app.nfe.transporte import TransporteSOAP
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.competencia import CAMPO, ErroCompetencia, conferir_mes, data_da_nota, mes
from app.nfse.schemas import EmissaoIn
from app.tributario.aviso_total_dfe import AvisoOut, aviso_sem_tributos

router = APIRouter(tags=["vendas"])

HTTP_200 = 200
#: Campos que a venda decide e o corpo do documento não pode trazer.
_DA_VENDA = {
    "mercadoria": ("referencia", "substitui_referencia", "nfce"),
    "servico": ("idempotency_key",),
}


class DocumentoDaVendaOut(BaseModel):
    modelo: str = Field(description="`nfe`, `nfce` ou `nfse`")
    referencia: str = Field(
        description="referência v2 (NF-e/NFC-e) ou chave de idempotência (NFS-e)"
    )
    estado: str = Field(description="estado do documento no contrato do modelo")
    chave: str | None = None
    numero: int | None = None
    serie: int | None = None
    invoice_id: str | None = Field(
        default=None,
        description="só na NFS-e: o id das rotas `/v1/emissoes/{invoice_id}` (PDF, substituição, cancelamento)",
    )
    avisos: list[AvisoOut] = Field(
        default_factory=list,
        description=(
            "não impedem a emissão. Na NFS-e, `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`, como em `/v1/emissoes`"
        ),
    )


class VendaOut(BaseModel):
    referencia: str
    estado: str = Field(description="`aguardando_gatilho`, `sem_regra` ou `documento_solicitado`")
    ja_existia: bool = False
    gatilho: str | None = Field(default=None, description="gatilho que disparou a emissão")
    regra: dict[str, Any] | None = Field(
        default=None, description="cópia da regra que decidiu, com a posição na lista"
    )
    regras_versao: int | None = None
    pagamento_confirmado_em: datetime | None = None
    documento: DocumentoDaVendaOut | None = None


def chave_nfse(referencia: str) -> str:
    """Chave de idempotência da NFS-e da venda: nunca colide com a de uma emissão direta sem o prefixo."""
    return f"venda:{referencia}"


def _trava(referencia: str) -> str:
    return f"v2:venda:{referencia}"


def _erros(exc: ValidationError, prefixo: str) -> list[dict[str, str]]:
    return [
        {"campo": ".".join((prefixo, *(str(p) for p in erro["loc"]))), "esperado": erro["msg"]}
        for erro in exc.errors()
    ]


class _VendaForaDoContrato(ErroDeCliente):
    """O corpo gravado de uma venda antiga não passa mais no contrato: recusa do catálogo, com o campo."""

    def __init__(self, exc: ValidationError, prefixo: str) -> None:
        super().__init__(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a venda foi registrada sem campos que hoje são obrigatórios: registre-a com outra referência",
            detalhes=_erros(exc, prefixo),
        )


def _validar_corpos(venda: VendaIn) -> None:
    """Confere os corpos ao registrar: a venda que só emite no pagamento não pode guardar corpo inválido."""
    erros: list[dict[str, str]] = []
    corpos = {"mercadoria": venda.mercadoria, "servico": venda.servico}
    # A natureza diz qual corpo a venda tem: mercadoria → NF-e/NFC-e, serviço → NFS-e. O outro não vem.
    for nome, corpo in corpos.items():
        if nome == venda.natureza and corpo is None:
            erros.append({"campo": nome, "esperado": f"obrigatório na natureza {venda.natureza}"})
        if nome != venda.natureza and corpo is not None:
            erros.append({"campo": nome, "esperado": f"ausente na natureza {venda.natureza}"})
    if venda.natureza == "servico" and venda.nfce is not None:
        erros.append({"campo": "nfce", "esperado": "ausente na natureza servico"})
    for nome, corpo in corpos.items():
        if corpo is None:
            continue
        erros += [
            {"campo": f"{nome}.{campo}", "esperado": "ausente: a venda decide este campo"}
            for campo in _DA_VENDA[nome]
            if campo in corpo
        ]
        try:
            if nome == "mercadoria":
                PedidoV2NumeradoIn.model_validate({**corpo, "referencia": venda.referencia})
            else:
                EmissaoIn.model_validate(corpo)
        except ValidationError as exc:
            erros += _erros(exc, nome)
    if erros:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="venda inválida", detalhes=erros)


#: A venda adiada guarda o corpo; o mês só vale para a nota no próprio mês, e o pagamento pode vir depois.
PROXIMA_ACAO_DATA = (
    "informe `servico.data_competencia` (AAAA-MM-DD, a data do serviço) ou omita `servico.competencia` para a nota "
    "sair no mês da emissão"
)


def _conferir_adiada(venda: VendaIn, registro: Venda) -> None:
    """Venda de serviço que não emitiu ao registrar não pode guardar só o mês: no mês seguinte ele não serve mais."""
    if venda.natureza != "servico" or registro.estado == "documento_solicitado":
        return
    servico = EmissaoIn.model_validate(venda.servico)
    if servico.competencia and servico.data_competencia is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "venda de serviço com emissão adiada (nenhuma regra emite no registro) não pode guardar só "
                "`competencia`: se o pagamento vier em outro mês, a nota não teria data de competência"
            ),
            detalhes=[{"campo": f"servico.{CAMPO}", "esperado": PROXIMA_ACAO_DATA}],
            proxima_acao=PROXIMA_ACAO_DATA,
        )


def _completar_data(registro: Venda, venda: VendaIn, dados: PagamentoConfirmadoIn) -> VendaIn:
    """A data do serviço informada na confirmação, para a venda gravada sem ela (antes da regra que a exige).

    Sem ela e com o mês gravado já vencido, recusa: a nota sairia com competência diferente da pedida.
    """
    data = dados.data_competencia
    servico = venda.servico or {}
    if venda.natureza != "servico" or servico.get(CAMPO) is not None:
        if data is not None:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe="`data_competencia` na confirmação só vale para venda de serviço gravada sem ela",
            )
        return venda
    competencia = servico.get("competencia")
    if data is None:
        if competencia and competencia != mes(hoje_em_brasilia()):
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    f"a venda foi gravada com `competencia` {competencia} e sem a data do serviço, e o mês da "
                    "emissão já é outro: confirme o pagamento informando `data_competencia`"
                ),
                detalhes=[
                    {"campo": CAMPO, "esperado": "AAAA-MM-DD, do mês da competência gravada"}
                ],
                proxima_acao=(
                    'repita a confirmação com o corpo {"data_competencia": "AAAA-MM-DD"}, a data do serviço no '
                    f"mês {competencia}"
                ),
            )
        return venda
    try:
        conferir_mes(competencia, data)
    except ErroCompetencia as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=str(exc),
            detalhes=[{"campo": CAMPO, "esperado": str(exc)}],
        ) from exc
    corpo = {**registro.corpo, "servico": {**servico, CAMPO: data.isoformat()}}
    # O corpo guardado passa a ter a data com que a nota sai; a impressão do pedido original fica como era.
    registro.corpo = corpo
    return VendaIn.model_validate(corpo)


def _conferir_competencia(venda: VendaIn) -> None:
    """Serviço de outro mês sem `data_competencia` é recusado ao registrar: o corpo da venda não muda depois."""
    if venda.natureza != "servico":
        return
    servico = EmissaoIn.model_validate(venda.servico)
    try:
        data_da_nota(servico.competencia, servico.data_competencia, hoje_em_brasilia())
    except ErroCompetencia as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="venda inválida",
            detalhes=[{"campo": f"servico.{CAMPO}", "esperado": str(exc)}],
        ) from exc


async def _venda(db: AsyncSession, tenant: Tenant, referencia: str) -> Venda | None:
    return await db.scalar(
        select(Venda).where(Venda.tenant_id == tenant.id, Venda.referencia == referencia)
    )


async def _documento(db: AsyncSession, tenant: Tenant, venda: Venda) -> DocumentoDaVendaOut | None:
    if venda.modelo is None:
        return None
    invoice_id: str | None = None
    avisos: list[AvisoOut] = []
    if venda.modelo == "nfse":
        invoice = (
            await db.scalars(
                select(Invoice).where(
                    Invoice.tenant_id == tenant.id,
                    Invoice.idempotency_key == chave_nfse(venda.referencia),
                )
            )
        ).one()
        fiscal = await emissoes._documento_da_fatura(db, invoice)
        estado: str = invoice.status.value
        referencia = invoice.idempotency_key
        invoice_id = str(invoice.id)
        avisos = aviso_sem_tributos(fiscal.xml_autorizado if fiscal else None, invoice.payload)
    else:
        registro = (
            await db.scalars(
                select(DocumentoV2).where(
                    DocumentoV2.tenant_id == tenant.id,
                    DocumentoV2.modelo == venda.modelo,
                    DocumentoV2.referencia == venda.referencia,
                )
            )
        ).one()
        fiscal = await documentos._documento(db, registro)
        estado = estado_vigente(registro)
        referencia = registro.referencia
    return DocumentoDaVendaOut(
        modelo=venda.modelo,
        referencia=referencia,
        estado=estado,
        chave=fiscal.chave if fiscal else None,
        numero=int(fiscal.numero) if fiscal and fiscal.numero else None,
        serie=int(fiscal.serie) if fiscal and fiscal.serie else None,
        invoice_id=invoice_id,
        avisos=avisos,
    )


async def _saida(
    db: AsyncSession, tenant: Tenant, venda: Venda, *, ja_existia: bool = False
) -> VendaOut:
    return VendaOut(
        referencia=venda.referencia,
        estado=venda.estado,
        ja_existia=ja_existia,
        gatilho=venda.gatilho,
        regra=venda.regra,
        regras_versao=venda.regras_versao,
        pagamento_confirmado_em=venda.pagamento_confirmado_em,
        documento=await _documento(db, tenant, venda),
    )


class _Emissao:
    """As dependências da emissão que já existe, para repassar sem reabrir nada."""

    def __init__(
        self,
        settings: Settings = Depends(get_settings),
        transporte: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
        cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
        transporte_municipal: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
    ) -> None:
        self.settings = settings
        self.transporte = transporte
        self.cota = cota
        self.transporte_municipal = transporte_municipal


async def _emitir(
    db: AsyncSession, tenant: Tenant, venda: VendaIn, modelo: str, emissao: _Emissao
) -> None:
    """Chama a rota de emissão do modelo como ela é; o desfecho é lido depois, do banco."""
    if modelo == "nfse":
        # Já conferido por quem chama, ao registrar e ao confirmar o pagamento.
        servico = EmissaoIn.model_validate(venda.servico)
        # Recusa local desfaz a transação inteira (a venda também): sem documento, a venda segue reprocessável.
        await emissoes.emitir_nfse(
            servico,
            chave_nfse(venda.referencia),
            tenant=tenant,
            db=db,
            settings=emissao.settings,
            transporte_municipal=emissao.transporte_municipal,
            confirmar_falha_local=False,
        )
        return
    nfce = venda.nfce.model_dump(mode="json") if modelo == "nfce" and venda.nfce else None
    # O corpo foi conferido ao registrar; o gravado com texto em `_cents` emite o que foi registrado.
    try:
        with lendo_texto():
            pedido = PedidoV2NumeradoIn.model_validate(
                {**(venda.mercadoria or {}), "referencia": venda.referencia, "nfce": nfce}
            )
    except ValidationError as exc:
        # Venda registrada antes de o contrato exigir um campo: o documento não sai com o padrão de então.
        raise _VendaForaDoContrato(exc, "mercadoria") from exc
    await documentos.emitir_documento(
        modelo=ModeloV2(modelo),
        pedido=pedido,
        response=Response(),
        idempotency_key=venda.referencia,
        tenant=tenant,
        db=db,
        settings=emissao.settings,
        transporte_real=emissao.transporte,
        cota=emissao.cota,
    )


async def _auditar(db: AsyncSession, tenant: Tenant, registro: Venda, acao: str) -> None:
    """Toda escrita da venda vai para a trilha, com o estado em que ela ficou (sem o corpo, que tem PII)."""
    await auditoria.registrar(
        db,
        acao=acao,
        recurso_tipo="venda",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resumo_do_chamador(tenant.id, registro.referencia),
        resultado=registro.estado,
    )


async def _disparar(
    db: AsyncSession,
    tenant: Tenant,
    registro: Venda,
    venda: VendaIn,
    gatilho: str,
    emissao: _Emissao,
) -> None:
    """Avalia as regras do gatilho e, se uma casar, pede o documento dela."""
    regras = await regras_do_tenant(db, tenant)
    lista, versao = (regras.regras, regras.versao) if regras else ([], 0)
    decisao = decidir(lista, gatilho, venda.atributos())
    if decisao is None:
        if gatilho == "pagamento_confirmado":
            registro.estado = "sem_regra"
        return
    posicao, regra = decisao
    modelo = MODELO_DA_ACAO[regra["acao"]]
    if CORPO_DO_MODELO[modelo] != venda.natureza:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"a regra {posicao} ({regra['nome']}) decidiu {modelo}, que não serve para venda de "
                f"{venda.natureza} (corpo `{CORPO_DO_MODELO[modelo]}` ausente); nada foi gravado"
            ),
        )
    registro.estado = "documento_solicitado"
    registro.modelo = modelo
    registro.gatilho = gatilho
    registro.regra = {"posicao": posicao, **regra}
    registro.regras_versao = versao
    # A trilha entra **depois** da emissão: `registrar` trava a cabeça da cadeia do tenant até o commit, e a emissão
    # chama a rede (SEFAZ, SEFIN ou prefeitura). Registrar antes seguraria a trava durante a espera, e um autorizador
    # lento pararia toda operação do tenant que audita. Recusa local da emissão desfaz a venda e este evento juntos;
    # nota autorizada já foi confirmada no banco pela própria emissão, e falha daqui em diante não a desfaz.
    await _emitir(db, tenant, venda, modelo, emissao)
    await auditoria.registrar(
        db,
        acao="v2.venda.documento",
        recurso_tipo="venda",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resumo_do_chamador(tenant.id, registro.referencia),
        resultado=f"{modelo}:{gatilho}:r{posicao}",
        detalhe={"modelo": modelo},
    )


@router.post(
    "/vendas",
    dependencies=[Depends(tolerar_texto)],
    response_model=VendaOut,
    status_code=201,
    summary="Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: a mesma venda, sem emitir de novo"},
        409: {
            "description": "Referência com outro corpo, ou outra requisição da mesma venda em andamento"
        },
        422: {"description": "Venda inválida, ou a regra decidiu um modelo cujo corpo não veio"},
    },
)
async def registrar_venda(
    venda: VendaIn,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    emissao: _Emissao = Depends(),
) -> VendaOut:
    if idempotency_key != venda.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    # A repetição de venda gravada quando `_cents` aceitava texto devolve a gravada; a venda nova só com inteiro.
    with lendo_texto():
        _validar_corpos(venda)
    dados = venda.model_dump(mode="json")
    hash_pedido = hash_canonico(dados)
    await travar(db, tenant.id, _trava(venda.referencia))
    existente = await _venda(db, tenant, venda.referencia)
    if existente is not None:
        # `mercadoria` é guardada como veio: `"10000"` e `10000` são a mesma venda, não outro corpo.
        if existente.hash_pedido != hash_pedido and com_inteiros(existente.corpo) != com_inteiros(
            dados
        ):
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        return await _saida(db, tenant, existente, ja_existia=True)

    exigir_inteiros(venda)
    _validar_corpos(venda)
    _conferir_competencia(venda)
    registro = Venda(
        tenant_id=tenant.id,
        referencia=venda.referencia,
        hash_pedido=hash_pedido,
        estado="aguardando_gatilho",
        corpo=dados,
    )
    db.add(registro)
    await db.flush()
    await _disparar(db, tenant, registro, venda, "venda_registrada", emissao)
    _conferir_adiada(venda, registro)
    await _auditar(db, tenant, registro, "v2.venda.registrar")
    await db.commit()
    return await _saida(db, tenant, registro)


async def _venda_obrigatoria(db: AsyncSession, tenant: Tenant, referencia: str) -> Venda:
    registro = await _venda(db, tenant, referencia)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.VENDA_NAO_ENCONTRADA,
            detalhe=f"referência {referencia} não tem venda registrada neste tenant",
        )
    return registro


@router.post(
    "/vendas/{referencia}/pagamento-confirmado",
    response_model=VendaOut,
    summary="Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente)",
    responses={
        404: {"description": "VENDA_NAO_ENCONTRADA"},
        422: {
            "description": (
                "A regra decidiu um modelo cujo corpo não veio na venda, ou a venda de serviço gravada só com o mês "
                "precisa de `data_competencia` porque o mês virou"
            )
        },
    },
)
async def confirmar_pagamento(
    referencia: str = Path(pattern=REFERENCIA),
    dados: PagamentoConfirmadoIn = Body(default_factory=PagamentoConfirmadoIn),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    emissao: _Emissao = Depends(),
) -> VendaOut:
    await travar(db, tenant.id, _trava(referencia))
    registro = await _venda_obrigatoria(db, tenant, referencia)
    if registro.estado == "documento_solicitado":
        return await _saida(db, tenant, registro, ja_existia=True)
    if registro.pagamento_confirmado_em is None:
        registro.pagamento_confirmado_em = datetime.now(UTC)
    try:
        try:
            gravada = VendaIn.model_validate(registro.corpo)
        except ValidationError as exc:
            raise _VendaForaDoContrato(exc, "venda") from exc
        if gravada.natureza == "servico":
            # A competência gravada antes das regras de 13/12 e 19/12 pode não ser um mês válido: a recusa vem antes de
            # qualquer conta com ela.
            try:
                EmissaoIn.model_validate(gravada.servico)
            except ValidationError as exc:
                raise _VendaForaDoContrato(exc, "servico") from exc
        venda = _completar_data(registro, gravada, dados)
        await _disparar(db, tenant, registro, venda, "pagamento_confirmado", emissao)
    except _VendaForaDoContrato:
        # O pagamento informado fica: o que mais a confirmação mudou volta, e a venda antiga responde a recusa.
        confirmado_em = registro.pagamento_confirmado_em
        await db.rollback()
        # O rollback expira a sessão inteira: o tenant é relido antes de qualquer uso.
        await db.refresh(tenant)
        await travar(db, tenant.id, _trava(referencia))
        registro = await _venda_obrigatoria(db, tenant, referencia)
        registro.pagamento_confirmado_em = registro.pagamento_confirmado_em or confirmado_em
        await _auditar(db, tenant, registro, "v2.venda.pagamento")
        await db.commit()
        raise
    await _auditar(db, tenant, registro, "v2.venda.pagamento")
    await db.commit()
    return await _saida(db, tenant, registro)


@router.get(
    "/vendas/{referencia}",
    response_model=VendaOut,
    summary="A venda, a regra que decidiu e o estado do documento",
    responses={404: {"description": "VENDA_NAO_ENCONTRADA"}},
)
async def consultar_venda(
    referencia: str = Path(pattern=REFERENCIA),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> VendaOut:
    return await _saida(db, tenant, await _venda_obrigatoria(db, tenant, referencia))


__all__ = ["chave_nfse", "router"]
