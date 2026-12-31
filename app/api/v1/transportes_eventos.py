"""Eventos de CT-e por rota: cancelamento e carta de correção.

Duas rotas pequenas sobre o serviço `app.cte.evento_servico`. O que a rota **não** aceita, de propósito:

- `protocolo` no corpo: o protocolo vem do documento gravado. Aceitar do cliente deixaria alguém "cancelar" com
  número inventado;
- `cnpj` no corpo: sai do XML assinado do CT-e. O evento tem de ser do emitente que emitiu;
- `chave` fora do caminho: a chave é o recurso, e é o que a consulta de autorização usa. No caminho ela tem
  44 dígitos ASCII (`[0-9]`, não `\\d`, que aceita dígitos de outros alfabetos); fora disso é 422.

O registro é o mesmo do CT-e OS (`app.cte.evento_registro`, MOC CT-e 4.00): cancelamento sempre com
`nSeqEvento = 1`, duplicidade é 631, a intenção é gravada antes do envio e o pedido repetido não retransmite.
XML do evento fora do XSD é 422 `REGRA_LEIAUTE`; SOAP Fault é 504 `AUTORIZADOR_INACESSIVEL`, como a queda: não prova que o evento ficou de fora.
"""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path
from lxml import etree
from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import recusa_de_leiaute
from app.contrato_v2.prova import PARSER_SEGURO
from app.contrato_v2.tipos import Estrito
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.marca_simulada import SobreDocumento
from app.core.retorno_de_evento import recusa_em_duvida
from app.core.transmissao import exigir_escopo_de_transmissao
from app.cte import evento as construtor
from app.cte import evento_prestacao as prestacao
from app.cte import eventos_prestacao as ev
from app.cte.comum import decimal_formatado, dinheiro_opcional
from app.cte.evento_registro import (
    Cancelamento,
    CartaCorrecao,
    EventoRegistrado,
    PerfilEvento,
    Prestacao,
)
from app.cte.evento_servico import PERFIL as PERFIL_CTE
from app.cte.evento_servico import registrar
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.transporte import TransporteSOAP
from app.tributario.aviso_total_dfe import AvisoOut

router = APIRouter(prefix="/transportes", tags=["transporte"])

#: Chave de acesso do CT-e no caminho: 44 posições ASCII, letras só no CNPJ alfanumérico.
ChaveCTe = Annotated[ChaveDeAcesso, Path(description="chave de acesso do CT-e (44 posições)")]


def _ambiente() -> str | None:
    """Campo comum: o evento vai ao ambiente do CT-e gravado. Se vier, só confirma — divergente é 422."""
    return Field(
        default=None,
        pattern="^(homologacao|producao)$",
        description=(
            "opcional; o evento vai ao ambiente em que o CT-e foi autorizado, e valor divergente é recusado. "
            "Produção exige autorização escrita do dono (A6)"
        ),
    )


class CancelamentoIn(Estrito):
    justificativa: str = Field(
        min_length=construtor.JUSTIFICATIVA_MIN,
        max_length=construtor.JUSTIFICATIVA_MAX,
        description="motivo do cancelamento, de 15 a 255 caracteres",
    )
    ambiente: str | None = _ambiente()

    def para_servico(self) -> Cancelamento:
        return Cancelamento(justificativa=self.justificativa)


class CorrecaoIn(Estrito):
    grupo: str = Field(min_length=1, max_length=construtor.GRUPO_MAX)
    campo: str = Field(min_length=1, max_length=construtor.CAMPO_MAX)
    valor: str = Field(min_length=1, max_length=construtor.VALOR_MAX)
    item: int | None = Field(default=None, ge=1)


class CartaCorrecaoIn(Estrito):
    correcoes: list[CorrecaoIn] = Field(min_length=1, max_length=20)
    ambiente: str | None = _ambiente()

    def para_servico(self) -> CartaCorrecao:
        return CartaCorrecao(
            correcoes=tuple(
                construtor.Correcao(
                    grupo=item.grupo, campo=item.campo, valor=item.valor, item=item.item
                )
                for item in self.correcoes
            )
        )


#: `avisos` das respostas de evento (também no CT-e OS e no /v2).
AVISOS_DO_CANCELAMENTO = (
    "só no cancelamento do CT-e enviado agora, e não impedem o envio. `CANCELAMENTO_CTE_FORA_DO_PRAZO`: pedido depois "
    "de 168 h da autorização, com o prazo final e a próxima ação. `CTE_EM_MDFE_A_CONFIRMAR`: MDF-e que lista o CT-e "
    "sem autorização ou cancelamento conhecido. `COMPROVANTE_ENTREGA_A_CONFIRMAR`: comprovante de entrega, ou o "
    "cancelamento dele, sem prova"
)


class EventoOut(SobreDocumento):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    aceito: bool = Field(
        description=(
            "true para 135, 134 e 136 (registrado) e para 631 (duplicidade) quando ele responde ao pedido: "
            "cancelamento, que é único, ou repetição de tentativa pendente de mesmo conteúdo"
        )
    )
    duplicado: bool = Field(
        default=False,
        description="true quando o evento já existia: 631 do autorizador ou evento igual já aceito aqui",
    )
    comprovado: bool = Field(
        default=False,
        description=(
            "true quando há protocolo de registro e procEventoCTe (validado no XSD) gravados. Cancelamento aceito sem "
            "prova (631) não cancela o documento aqui: chame GET /v1/transportes/consulta, que grava o evento com o "
            "protocolo desta autorização"
        ),
    )
    avisos: list[AvisoOut] = Field(default_factory=list, description=AVISOS_DO_CANCELAMENTO)


async def _registrar(**kwargs: Any) -> EventoOut:
    try:
        resultado: EventoRegistrado = await registrar(**kwargs)
    except construtor.ErroLeiauteEventoCTe as exc:
        # Fora do XSD do evento: nada foi gravado nem transmitido.
        raise recusa_de_leiaute(exc, regra=construtor.REGRA_XSD) from exc
    if resultado.desfecho_pendente:
        raise recusa_em_duvida(resultado.cstat, resultado.motivo)
    return EventoOut(**asdict(resultado))


@router.post(
    "/cte/{chave}/cancelar",
    response_model=EventoOut,
    summary="Cancela um CT-e autorizado (evento 110111)",
)
async def cancelar_cte(
    chave: ChaveCTe,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    exigir_escopo_de_transmissao(tenant)
    return await _registrar(
        db=db,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        tipo_evento=construtor.TIPO_CANCELAMENTO,
        ambiente=pedido.ambiente,
        justificativa=pedido.justificativa,
    )


@router.post(
    "/cte/{chave}/carta-correcao",
    response_model=EventoOut,
    summary="Registra carta de correção de um CT-e autorizado (evento 110110)",
)
async def carta_correcao_cte(
    chave: ChaveCTe,
    pedido: CartaCorrecaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    exigir_escopo_de_transmissao(tenant)
    return await _registrar(
        db=db,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        tipo_evento=construtor.TIPO_CARTA_CORRECAO,
        ambiente=pedido.ambiente,
        correcoes=tuple(
            construtor.Correcao(
                grupo=item.grupo, campo=item.campo, valor=item.valor, item=item.item
            )
            for item in pedido.correcoes
        ),
    )


# ---------------------------------------------------------------------------
# Eventos da prestação do emitente (MOC CT-e 4.00 §6.3, §6.7, §6.8 e §6.9; NT CT-e 2023.002 v1.01)
# ---------------------------------------------------------------------------

#: Protocolo de autorização de evento (`TProt`): 15 dígitos ASCII.
ProtocoloEvento = Annotated[str, Field(pattern=r"^[0-9]{15}$")]
#: Chave de acesso de NF-e (`TChDFe`): 44 posições, letras só nas 12 do CNPJ (NT 2025.001 §5).
ChaveNFe = ChaveDeAcesso


class PosicaoIn(Estrito):
    latitude: Decimal = Field(ge=-90, le=90, description="até 6 casas decimais")
    longitude: Decimal = Field(ge=-180, le=180, description="até 6 casas decimais")


def _posicao(posicao: PosicaoIn | None) -> ev.Posicao | None:
    return None if posicao is None else ev.Posicao(posicao.latitude, posicao.longitude)


def _imagem(valor: str) -> bytes:
    """A imagem chega em Base64 e só serve para calcular o hash do evento: não é guardada nem transmitida."""
    # `binascii.Error` é um `ValueError`; texto com acento levanta o `ValueError` puro.
    try:
        return base64.b64decode(valor, validate=True)
    except ValueError as exc:
        raise ValueError("imagem_base64 não é Base64 válido") from exc


class RegistroMultimodalIn(Estrito):
    registro: str = Field(
        min_length=15,
        max_length=1000,
        description="informações sobre o tipo de documento e ressalvas (Lei 9.611/98), de 15 a 1000 caracteres",
    )
    documento: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,44}$",
        description="número do documento lançado no CT-e multimodal (só dígitos)",
    )
    ambiente: str | None = _ambiente()

    def para_servico(self) -> Prestacao:
        return prestacao.registro_multimodal(self.registro, self.documento)


class ComprovanteEntregaIn(Estrito):
    data_hora: AwareDatetime = Field(description="data e hora da entrega, com fuso")
    documento_recebedor: str = Field(min_length=2, max_length=20)
    nome_recebedor: str = Field(min_length=2, max_length=60)
    imagem_base64: str = Field(
        min_length=4,
        max_length=14_000_000,
        description=(
            "imagem do comprovante em Base64: o hash do evento (SHA-1 em Base64 da chave do CT-e mais a "
            "imagem em Base64) é calculado dela. A imagem não é guardada nem enviada ao autorizador"
        ),
    )
    data_hora_hash: AwareDatetime = Field(description="data e hora da geração do hash, com fuso")
    chaves_nfe: list[ChaveNFe] = Field(
        default_factory=list,
        max_length=ev.LIMITE_NFE,
        description="NF-e entregues; obrigatório quando o CT-e de serviço normal relaciona NF-e (rejeição 865)",
    )
    posicao: PosicaoIn | None = None
    ambiente: str | None = _ambiente()

    @field_validator("imagem_base64")
    @classmethod
    def _base64(cls, valor: str) -> str:
        _imagem(valor)
        return valor

    def dados(self) -> prestacao.DadosEntrega:
        return prestacao.DadosEntrega(
            data_hora=self.data_hora,
            documento_recebedor=self.documento_recebedor,
            nome_recebedor=self.nome_recebedor,
            imagem=_imagem(self.imagem_base64),
            data_hora_hash=self.data_hora_hash,
            chaves_nfe=tuple(self.chaves_nfe),
            posicao=_posicao(self.posicao),
        )

    def para_servico(self) -> Prestacao:
        return prestacao.comprovante_entrega(self.dados())


class CancelamentoComprovanteIn(Estrito):
    protocolo_comprovante: ProtocoloEvento = Field(
        description=(
            "protocolo do comprovante de entrega a cancelar, como devolvido por "
            "POST /cte/{chave}/comprovante-entrega; tem de ser de comprovante registrado e ativo deste CT-e"
        )
    )
    ambiente: str | None = _ambiente()

    def para_servico(self) -> Prestacao:
        return prestacao.cancelamento_comprovante(self.protocolo_comprovante)


class InsucessoEntregaIn(Estrito):
    data_hora_tentativa: AwareDatetime = Field(description="data e hora da tentativa, com fuso")
    motivo: Literal["1", "2", "3", "4"] = Field(
        description=(
            "1 recebedor não encontrado, 2 recusa do recebedor, 3 endereço inexistente, "
            "4 outros (exige `justificativa`)"
        )
    )
    justificativa: str | None = Field(default=None, min_length=15, max_length=256)
    tentativa: int | None = Field(default=None, ge=0, le=999)
    imagem_base64: str | None = Field(default=None, min_length=4, max_length=14_000_000)
    data_hora_hash: AwareDatetime | None = None
    chaves_nfe: list[ChaveNFe] = Field(default_factory=list, max_length=ev.LIMITE_NFE)
    posicao: PosicaoIn | None = None
    ambiente: str | None = _ambiente()

    @field_validator("imagem_base64")
    @classmethod
    def _base64(cls, valor: str | None) -> str | None:
        if valor is not None:
            _imagem(valor)
        return valor

    def dados(self) -> prestacao.DadosInsucesso:
        return prestacao.DadosInsucesso(
            data_hora_tentativa=self.data_hora_tentativa,
            motivo=self.motivo,
            justificativa=self.justificativa,
            tentativa=self.tentativa,
            imagem=None if self.imagem_base64 is None else _imagem(self.imagem_base64),
            data_hora_hash=self.data_hora_hash,
            chaves_nfe=tuple(self.chaves_nfe),
            posicao=_posicao(self.posicao),
        )

    def para_servico(self) -> Prestacao:
        return prestacao.insucesso_entrega(self.dados())


class CancelamentoInsucessoIn(Estrito):
    protocolo_insucesso: ProtocoloEvento = Field(
        description=(
            "protocolo do insucesso de entrega a cancelar, como devolvido por "
            "POST /cte/{chave}/insucesso-entrega; tem de ser de insucesso registrado e ativo deste CT-e"
        )
    )
    ambiente: str | None = _ambiente()

    def para_servico(self) -> Prestacao:
        return prestacao.cancelamento_insucesso(self.protocolo_insucesso)


class EspecieGTVIn(Estrito):
    tipo: Literal["1", "2", "3", "4"] = Field(
        description="1 numerário, 2 cheque, 3 moeda, 4 outros"
    )
    valor: Decimal | None = Field(default=None, ge=0)


class ParteGTVIn(Estrito):
    nome: str = Field(min_length=2, max_length=60)
    uf: str = Field(pattern=r"^[A-Z]{2}$")
    cnpj: Cnpj | None = None
    #: CPF só com dígitos ASCII (`TCpf`, `[0-9]{11}`).
    cpf: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    ie: str | None = Field(default=None, min_length=2, max_length=14)


class GuiaGTVIn(Estrito):
    numero: str = Field(min_length=1, max_length=20)
    identificador: str = Field(min_length=1, max_length=20)
    data_emissao: date
    digito: str = Field(min_length=1, max_length=1)
    quantidade: Decimal = Field(ge=0)
    especies: list[EspecieGTVIn] = Field(min_length=1)
    remetente: ParteGTVIn
    destinatario: ParteGTVIn
    serie: str | None = Field(default=None, min_length=1, max_length=3)
    subserie: str | None = Field(default=None, min_length=1, max_length=3)
    placa: str | None = Field(default=None, min_length=7, max_length=7)
    uf_veiculo: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    rntrc: str | None = Field(default=None, min_length=1, max_length=8)

    def campos(self) -> list[tuple[str, str]]:
        """Os campos da guia na ordem do `infGTV` (`evGTV_v4.00.xsd`), como o motor os gravava."""
        valores: list[tuple[str, object | None]] = [
            ("nDoc", self.numero),
            ("id", self.identificador),
            ("serie", self.serie),
            ("subserie", self.subserie),
            ("dEmi", self.data_emissao.isoformat()),
            ("nDV", self.digito),
            ("qCarga", decimal_formatado(self.quantidade, 4, campo="infGTV/qCarga")),
        ]
        for especie in self.especies:
            valores += [
                ("tpEspecie", especie.tipo),
                ("vEspecie", dinheiro_opcional(especie.valor, "infEspecie/vEspecie")),
            ]
        for parte in (self.remetente, self.destinatario):
            valores += [
                ("CNPJ", parte.cnpj),
                ("CPF", parte.cpf),
                ("IE", parte.ie),
                ("UF", parte.uf),
                ("xNome", parte.nome),
            ]
        valores += [("placa", self.placa), ("UF", self.uf_veiculo), ("RNTRC", self.rntrc)]
        return [(tag, str(valor)) for tag, valor in valores if valor is not None]


class GTVIn(Estrito):
    """Corpo do evento 110170, revogado: fica pelo contrato e por reconhecer o pedido já registrado."""

    guias: list[GuiaGTVIn] = Field(min_length=1, max_length=99)
    ambiente: str | None = _ambiente()

    def repete(self, xml_evento: str) -> bool:
        """O evento gravado leva exatamente estas guias, na mesma ordem."""
        raiz = etree.fromstring(xml_evento.encode("utf-8"), PARSER_SEGURO)
        gravadas = [
            [
                (etree.QName(campo).localname, campo.text or "")
                for campo in guia.iter()
                if not len(campo)
            ]
            for guia in raiz.iter("{*}infGTV")
        ]
        try:
            pedidas = [guia.campos() for guia in self.guias]
        except ValueError:
            # Casas decimais que o leiaute não tem: não é o que está gravado.
            return False
        return gravadas == pedidas


async def registrar_prestacao(
    *,
    perfil: PerfilEvento,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Prestacao,
    ambiente: str | None,
) -> EventoRegistrado:
    """Registro de um evento da prestação; fora do XSD do evento é 422 `REGRA_LEIAUTE`, sem gravar nem enviar."""
    exigir_escopo_de_transmissao(tenant)
    try:
        return await prestacao.registrar(
            db,
            perfil=perfil,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido,
            ambiente=ambiente,
        )
    except construtor.ErroLeiauteEventoCTe as exc:
        raise recusa_de_leiaute(exc, regra=construtor.REGRA_XSD) from exc


def _evento_da_prestacao(resultado: EventoRegistrado) -> EventoOut:
    if resultado.desfecho_pendente:
        raise recusa_em_duvida(resultado.cstat, resultado.motivo)
    return EventoOut(**asdict(resultado))


@router.post(
    "/cte/{chave}/registro-multimodal",
    response_model=EventoOut,
    summary="Registra informações do multimodal num CT-e multimodal autorizado (evento 110160)",
)
async def registro_multimodal_cte(
    chave: ChaveCTe,
    pedido: RegistroMultimodalIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return _evento_da_prestacao(
        await registrar_prestacao(
            perfil=PERFIL_CTE,
            db=db,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido.para_servico(),
            ambiente=pedido.ambiente,
        )
    )


@router.post(
    "/cte/{chave}/comprovante-entrega",
    response_model=EventoOut,
    summary="Registra o comprovante de entrega de um CT-e autorizado (evento 110180)",
)
async def comprovante_entrega_cte(
    chave: ChaveCTe,
    pedido: ComprovanteEntregaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return _evento_da_prestacao(
        await registrar_prestacao(
            perfil=PERFIL_CTE,
            db=db,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido.para_servico(),
            ambiente=pedido.ambiente,
        )
    )


@router.post(
    "/cte/{chave}/comprovante-entrega/cancelar",
    response_model=EventoOut,
    summary="Cancela o comprovante de entrega de um CT-e (evento 110181)",
)
async def cancelar_comprovante_entrega_cte(
    chave: ChaveCTe,
    pedido: CancelamentoComprovanteIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return _evento_da_prestacao(
        await registrar_prestacao(
            perfil=PERFIL_CTE,
            db=db,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido.para_servico(),
            ambiente=pedido.ambiente,
        )
    )


@router.post(
    "/cte/{chave}/insucesso-entrega",
    response_model=EventoOut,
    summary="Registra o insucesso na entrega de um CT-e autorizado (evento 110190)",
)
async def insucesso_entrega_cte(
    chave: ChaveCTe,
    pedido: InsucessoEntregaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return _evento_da_prestacao(
        await registrar_prestacao(
            perfil=PERFIL_CTE,
            db=db,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido.para_servico(),
            ambiente=pedido.ambiente,
        )
    )


@router.post(
    "/cte/{chave}/insucesso-entrega/cancelar",
    response_model=EventoOut,
    summary="Cancela o insucesso na entrega de um CT-e (evento 110191)",
)
async def cancelar_insucesso_entrega_cte(
    chave: ChaveCTe,
    pedido: CancelamentoInsucessoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return _evento_da_prestacao(
        await registrar_prestacao(
            perfil=PERFIL_CTE,
            db=db,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido.para_servico(),
            ambiente=pedido.ambiente,
        )
    )


__all__ = ["router"]
