"""Serviços do modelo no contrato v2: inutilização, série, status do autorizador e contingência (ONB-042/043).

Tudo aqui **reaproveita** o motor do v1 — nada é reescrito:

- `POST /v2/{modelo}/inutilizacoes` chama `app.nfe.inutilizacao_servico.inutilizar` (o mesmo do
  `POST /v1/nfe/inutilizacao`) e acrescenta a idempotência por `referencia` e o bloco `prova`. Em AC, BA e SP o serviço
  acabou em 11/11/2026 (NT 2023.002 v1.02): recusa local, e a série não sugere inutilizar (ONB-042).
  Repetir a mesma referência depois de um timeout é seguro: o autorizador responde 256 ("já inutilizado"), que
  o serviço do v1 já trata como o mesmo fato registrado;
- `GET /v2/{modelo}/series/{serie}` lê o contador de `app/nfe/numeracao.py` e os documentos e inutilizações da
  série, que é do emitente e do ambiente onde a numeração tem os dois (NF-e e NFC-e): próximo número, último autorizado,
  denegados (número consumido no autorizador, MOC 7.0 §5.1.6) e as **lacunas** — números reservados que o autorizador
  não guardou (rejeitados) nem foram inutilizados. Nos modelos com motor próprio, a sequência é a de
  `app.contrato_v2.series`; a da NFS-e responde no router dela;
- `GET /v2/{modelo}/status-servico` monta o `consStatServ*` do modelo (`app.contrato_v2.status_servico`) no
  endpoint do modelo e da UF;
- `GET /v2/{modelo}/contingencia` expõe o que `app.nfe.contingencia` já sabe: as modalidades da fonte para o
  modelo, o autorizador de contingência da UF e se o motor transmite cada uma (emissão pelas rotas v1 e
  regularização por `/v1/contingencia`, pelo worker ou pela rota do `/v2`). Os modelos com motor próprio (ONB-043) saem de
  `app.contingencia.regras`. O EPEC do CT-e que a ONB-043 cita deixou de ser aceito pela NT CT-e 2026.004 v1.02 §6.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Integer, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import (
    MOTORES_PROPRIOS,
    _circuito,
    _modelo_com_motor,
    _url,
    exigir_ambiente,
)
from app.certificates import service as certificados
from app.contingencia import regras
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import prova as provas
from app.contrato_v2 import series as series_v2
from app.contrato_v2 import series_nfse
from app.contrato_v2 import status_servico as status_por_modelo
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import REFERENCIA, hash_canonico
from app.contrato_v2.simulador import SefazSimulada
from app.core import auditoria
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import LEITURA_SO_LE, CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.identificadores import Cnpj
from app.core.rejeicoes import com_orientacao
from app.core.resiliencia import executar, registro_padrao
from app.core.transmissao import exigir_escopo_de_transmissao
from app.core.ufs import UfDesconhecida, codigo_de, sigla_de
from app.db.models.contrato_v2 import InutilizacaoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.dce import servicos as servicos_dce
from app.nfe import contingencia, numeracao
from app.nfe.base import SERIES_EMITENTE_CPF
from app.nfe.identidade import mascarar, recusar_inutilizacao_de_cpf
from app.nfe.inutilizacao import (
    MAX_JUSTIFICATIVA,
    MIN_JUSTIFICATIVA,
    exigir_inutilizacao,
    montar_inutilizacao,
    tem_inutilizacao,
)
from app.nfe.inutilizacao_servico import FaixaJaInutilizada, InutilizacaoRecusada, inutilizar
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import CSTAT_SEM_PROVA

router = APIRouter(tags=["contrato-v2"])
#: Antes do `router`, cuja rota genérica de série só aceita número.
router_nfse = APIRouter(tags=["contrato-v2"])

NS = "http://www.portalfiscal.inf.br/nfe"
#: Inutilização com o fato registrado no autorizador: 102 homologada, 256 já inutilizada.
CSTAT_INUTILIZADA = ("102", "256")
#: Uso denegado: o autorizador guarda a NF-e e o número está consumido (MOC 7.0 §5.1.6).
CSTAT_DENEGADA = frozenset(provas.CSTAT_DENEGADA)
#: Sem veredito ainda (envio sem confirmação, lote em processamento, duplicidade, autorização sem prova): o número pode existir lá.
STATUS_EM_ABERTO = frozenset({"SEM_CONF", "103", "105", *provas.CSTAT_INCERTA, *CSTAT_SEM_PROVA})


def _tipo(modelo: str) -> TipoDocumento:
    return TipoDocumento.NFCE if modelo == "65" else TipoDocumento.NFE


def _com_motor(modelo: ModeloV2) -> None:
    """Modelo sem motor é 501 também nas rotas de série e de status, que valem para todos os outros."""
    if not MODELOS[modelo].motor_v2:
        _modelo_com_motor(modelo)


def _transporte(ambiente: str, real: TransporteSOAP) -> TransporteSOAP:
    return SefazSimulada() if ambiente == "simulacao" else real


# ---------------------------------------------------------------------------- inutilização


class InutilizacaoV2In(BaseModel):
    model_config = ConfigDict(extra="forbid")

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9]; chave de idempotência"
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    uf: str = Field(min_length=2, max_length=2, description="UF do emitente (autorizador)")
    serie: int = Field(ge=0, le=999)
    numero_inicial: int = Field(ge=1, le=999_999_999)
    numero_final: int = Field(ge=1, le=999_999_999)
    justificativa: str = Field(min_length=MIN_JUSTIFICATIVA, max_length=MAX_JUSTIFICATIVA)
    ano: str | None = Field(
        default=None,
        pattern=r"^[0-9]{2}$",
        description="ano da numeração (AA); padrão: o ano corrente",
    )


class ProvaInutilizacaoOut(BaseModel):
    cStat: str | None = None
    xMotivo: str | None = None
    nProt: str | None = None
    dhRecbto: str | None = None


class InutilizacaoV2Out(BaseModel):
    modelo: str
    referencia: str
    ambiente: str
    estado: str = Field(description="homologada, rejeitada ou situacao_incerta")
    ja_existia: bool = False
    serie: int
    numero_inicial: int
    numero_final: int
    prova: ProvaInutilizacaoOut
    rejeicao: dict[str, Any] | None = None


def _prova_inutilizacao(linha: NfeInutilizacao | None) -> ProvaInutilizacaoOut:
    if linha is None:
        return ProvaInutilizacaoOut()
    dh = None
    if linha.proc_inutilizacao:
        raiz = etree.fromstring(linha.proc_inutilizacao.encode("utf-8"), provas.PARSER_SEGURO)
        dh = (raiz.findtext(f".//{{{NS}}}dhRecbto") or "").strip() or None
    return ProvaInutilizacaoOut(
        cStat=linha.cstat, xMotivo=linha.motivo, nProt=linha.protocolo, dhRecbto=dh
    )


async def _saida_inutilizacao(
    db: AsyncSession, registro: InutilizacaoV2, pedido: InutilizacaoV2In, *, ja_existia: bool
) -> InutilizacaoV2Out:
    linha = (
        await db.get(NfeInutilizacao, registro.nfe_inutilizacao_id)
        if registro.nfe_inutilizacao_id
        else None
    )
    return InutilizacaoV2Out(
        modelo=registro.modelo,
        referencia=registro.referencia,
        ambiente=registro.ambiente,
        estado=registro.estado,
        ja_existia=ja_existia,
        serie=pedido.serie,
        numero_inicial=pedido.numero_inicial,
        numero_final=pedido.numero_final,
        prova=_prova_inutilizacao(linha),
        rejeicao=com_orientacao(MODELOS[ModeloV2(registro.modelo)].codigo, registro.rejeicao),
    )


def _estado_da_linha(linha: NfeInutilizacao) -> str:
    """Homologada só com prova: cStat 102/256 e protocolo de 15 dígitos."""
    prova = _prova_inutilizacao(linha)
    protocolo = prova.nProt or ""
    completa = (
        prova.cStat in CSTAT_INUTILIZADA
        and len(protocolo) == 15
        and (protocolo.isascii() and protocolo.isdigit())
    )
    return "homologada" if completa else "situacao_incerta"


async def _relido(db: AsyncSession, registro_id: Any) -> InutilizacaoV2:
    registro = await db.get(InutilizacaoV2, registro_id)
    assert registro is not None  # gravado e commitado antes do envio
    return registro


@router.post(
    "/{modelo}/inutilizacoes",
    response_model=InutilizacaoV2Out,
    status_code=201,
    summary="Inutiliza uma faixa de numeração, idempotente por referência, com prova",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo resultado, sem retransmitir"},
        409: {"description": "Referência com outro corpo"},
        504: {"description": "Autorizador sem resposta: repita a mesma referência"},
    },
)
async def inutilizar_faixa(
    modelo: ModeloV2,
    pedido: InutilizacaoV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> InutilizacaoV2Out:
    cfg = _modelo_com_motor(modelo)
    exigir_ambiente(pedido.ambiente, settings, tenant, modelo)
    exigir_escopo_de_transmissao(tenant)
    if pedido.numero_final < pedido.numero_inicial:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="numero_final menor que numero_inicial",
            detalhes=[{"campo": "numero_final", "esperado": f">= {pedido.numero_inicial}"}],
        )
    try:
        cuf = codigo_de(pedido.uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2inut:{modelo}:{pedido.referencia}")
    existente = await db.scalar(
        select(InutilizacaoV2).where(
            InutilizacaoV2.tenant_id == tenant.id,
            InutilizacaoV2.modelo == str(modelo),
            InutilizacaoV2.referencia == pedido.referencia,
        )
    )
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        if existente.estado != "situacao_incerta":
            response.status_code = 200
            return await _saida_inutilizacao(db, existente, pedido, ja_existia=True)
        # Sem resposta da vez anterior: repetir é seguro (256 = o mesmo fato já registrado).

    exigir_inutilizacao(pedido.uf)
    registro_cert = await certificados.ativo(db, tenant.id)
    if registro_cert is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a inutilização é assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro_cert, operacao="assinatura")
    recusar_inutilizacao_de_cpf(certificado, pedido.serie)
    url = await _url(
        db,
        ambiente=pedido.ambiente,
        modelo=str(cfg.codigo),
        uf=pedido.uf,
        servico=ServicoSefaz.NFE_INUTILIZACAO,
    )
    cnpj = getattr(certificado, "cnpj", None) or ""
    ano = pedido.ano or datetime.now(UTC).astimezone(FUSO_BRASILIA).strftime("%y")
    try:
        # Limites do leiaute conferidos antes de gravar qualquer coisa: o que falhar aqui é erro do pedido.
        montar_inutilizacao(
            cuf=cuf,
            ano=ano,
            cnpj=cnpj,
            modelo=str(cfg.codigo),
            serie=pedido.serie,
            numero_inicial=pedido.numero_inicial,
            numero_final=pedido.numero_final,
            justificativa=pedido.justificativa,
            tp_amb=tp_amb_do_contrato_v2(pedido.ambiente),
        )
    except ErroValidacaoNFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    registro = existente or InutilizacaoV2(
        tenant_id=tenant.id,
        modelo=str(modelo),
        referencia=pedido.referencia,
        hash_pedido=hash_pedido,
        ambiente=pedido.ambiente,
        estado="situacao_incerta",
    )
    db.add(registro)
    # Gravado como incerto antes do envio: um timeout deixa a referência reconhecível para a repetição.
    await db.commit()
    registro_id = registro.id
    tenant_id, ator = tenant.id, tenant.api_key_prefix

    try:
        resultado = await executar(
            registro_padrao,
            _circuito(pedido.ambiente, pedido.uf, "inutilizacao", str(cfg.codigo)),
            lambda: inutilizar(
                db,
                tenant_id=tenant_id,
                cnpj=cnpj,
                cuf=cuf,
                ano=ano,
                modelo=str(cfg.codigo),
                serie=pedido.serie,
                numero_inicial=pedido.numero_inicial,
                numero_final=pedido.numero_final,
                justificativa=pedido.justificativa,
                url=url,
                certificado=certificado,
                transporte=_transporte(pedido.ambiente, transporte_real),
                tp_amb=tp_amb_do_contrato_v2(pedido.ambiente),
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        # Nada saiu: a referência some e pode ser repetida.
        await db.delete(await _relido(db, registro_id))
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=pedido.referencia,
        ) from exc
    # SOAP Fault como a queda: não prova que a inutilização ficou de fora.
    except (ErroSefazDefinitivo, ErroTransporte, ErroValidacaoNFe) as exc:
        # Sem resposta, ou resposta que não se lê: o pedido saiu. Fica incerto; repetir é seguro (256).
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=str(exc) or "o autorizador não respondeu à inutilização",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc
    except InutilizacaoRecusada as exc:
        # O serviço do v1 desfaz a transação na recusa; o registro (já gravado) é relido.
        registro = await _relido(db, registro_id)
        registro.estado = "rejeitada"
        registro.rejeicao = {"cStat": exc.cstat, "xMotivo": exc.motivo}
        linha = None
    except FaixaJaInutilizada as exc:
        # A faixa já tem inutilização gravada (pelo v1 ou por outra referência): é o mesmo fato.
        registro = await _relido(db, registro_id)
        linha = exc.registro
        registro.nfe_inutilizacao_id = linha.id
        registro.estado = _estado_da_linha(linha)
    else:
        registro = await _relido(db, registro_id)
        linha = await db.scalar(
            select(NfeInutilizacao).where(
                NfeInutilizacao.tenant_id == tenant_id,
                NfeInutilizacao.modelo == str(cfg.codigo),
                NfeInutilizacao.serie == resultado.serie,
                NfeInutilizacao.ano == resultado.ano,
                NfeInutilizacao.numero_inicial == resultado.numero_inicial,
                NfeInutilizacao.numero_final == resultado.numero_final,
            )
        )
        assert linha is not None  # gravada pelo serviço antes de devolver
        registro.nfe_inutilizacao_id = linha.id
        registro.estado = _estado_da_linha(linha)
    await auditoria.registrar(
        db,
        acao=f"v2.{modelo}.inutilizar",
        recurso_tipo="inutilizacao_v2",
        ator=ator,
        tenant_id=tenant_id,
        recurso_id=f"{pedido.serie}-{pedido.numero_inicial}-{pedido.numero_final}",
        resultado=registro.estado,
        detalhe={
            "serie": str(pedido.serie),
            "numero": str(pedido.numero_inicial),
            "cstat": linha.cstat if linha else (registro.rejeicao or {}).get("cStat"),
            "idempotency_key": pedido.referencia,
        },
    )
    await db.commit()
    return await _saida_inutilizacao(db, registro, pedido, ja_existia=False)


# ---------------------------------------------------------------------------- série


class FaixaOut(BaseModel):
    inicio: int
    fim: int


class SerieOut(BaseModel):
    modelo: str
    serie: int
    emitente: str | None = Field(
        default=None,
        description="dono da sequência (CPF mascarado), quando a numeração do modelo é por emitente; nulo na série sem uso",
    )
    tp_amb: Literal["1", "2"] | None = Field(
        default=None, description="1 produção, 2 homologação e simulação"
    )
    proximo_numero: int = Field(description="o número que a próxima emissão normal vai reservar")
    ultimo_autorizado: int | None
    denegados: list[int] = Field(description="consumidos no autorizador (uso denegado)")
    em_aberto: list[int] = Field(description="sem veredito ainda: reconsulte antes de decidir")
    inutilizadas: list[FaixaOut]
    lacunas: list[FaixaOut] = Field(
        description=(
            "números reservados que o autorizador não guardou (rejeitados) e que não foram inutilizados: "
            "reaproveite com `substitui_referencia`; sobrando, inutilize só se `inutilizacao_disponivel`"
        )
    )
    inutilizacao_disponivel: bool | None = Field(
        description=(
            "a UF do emitente ainda tem o serviço; falso em AC, BA e SP desde 11/11/2026 (NT 2023.002 v1.02), onde o "
            "número pulado não exige pedido; nulo na série sem documento"
        )
    )


def _faixas(numeros: list[int]) -> list[tuple[int, int]]:
    faixas: list[tuple[int, int]] = []
    for numero in sorted(set(numeros)):
        if faixas and numero == faixas[-1][1] + 1:
            faixas[-1] = (faixas[-1][0], numero)
        else:
            faixas.append((numero, numero))
    return faixas


def _lacunas(ate: int, ocupadas: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Faixas de 1..`ate` fora das ocupadas, sem enumerar número a número."""
    lacunas: list[tuple[int, int]] = []
    seguinte = 1
    for inicio, fim in sorted(ocupadas):
        if inicio > seguinte:
            lacunas.append((seguinte, min(inicio - 1, ate)))
        seguinte = max(seguinte, fim + 1)
    if seguinte <= ate:
        lacunas.append((seguinte, ate))
    return [(inicio, fim) for inicio, fim in lacunas if inicio <= fim]


async def _sequencia(
    db: AsyncSession,
    tenant: Tenant,
    *,
    modelo: int,
    serie: int,
    cnpj: str | None,
    tp_amb: str | None,
) -> tuple[str, str] | None:
    """O emitente e o ambiente da sequência pedida. Sem os dois no pedido, só responde se a série tiver uma só."""
    filtros = [
        NumeracaoIdentidade.tenant_id == tenant.id,
        NumeracaoIdentidade.modelo == modelo,
        NumeracaoIdentidade.serie == serie,
    ]
    if cnpj is not None:
        filtros.append(NumeracaoIdentidade.cnpj_emitente == cnpj)
    if tp_amb is not None:
        filtros.append(NumeracaoIdentidade.ambiente == tp_amb)
    achadas = (
        await db.execute(
            select(NumeracaoIdentidade.cnpj_emitente, NumeracaoIdentidade.ambiente)
            .where(*filtros)
            .order_by(NumeracaoIdentidade.cnpj_emitente, NumeracaoIdentidade.ambiente)
        )
    ).all()
    if len(achadas) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} tem mais de uma sequência: informe `cnpj` e `ambiente`",
            detalhes=[
                {"campo": "cnpj, ambiente", "cnpj": _emitente(serie, c), "tp_amb": a}
                for c, a in achadas
            ],
        )
    if achadas:
        return achadas[0][0], achadas[0][1]
    return (cnpj, tp_amb) if cnpj is not None and tp_amb is not None else None


def _emitente(serie: int, documento: str) -> str:
    """O CPF (séries 920 a 969) vai na chave com zeros à esquerda; na resposta, mascarado."""
    return mascarar(documento[3:]) if serie in SERIES_EMITENTE_CPF else documento


@router.get(
    "/{modelo}/series/{serie}",
    response_model=SerieOut,
    summary="Próximo número, último autorizado e lacunas conhecidas da série",
    description=(
        "Vale para todo modelo com motor. Só NF-e e NFC-e têm inutilização: nos outros, o número em `lacunas` fica sem "
        "uso."
    ),
    responses={
        422: {"description": "A série tem mais de uma sequência: faltam `cnpj` e `ambiente`"}
    },
)
async def serie_do_modelo(
    modelo: ModeloV2,
    serie: int = Path(ge=0, le=999),
    cnpj: Cnpj | None = Query(
        default=None,
        description="emitente; dispensável quando só um usa a série",
    ),
    ambiente: Literal["simulacao", "homologacao", "producao"] | None = Query(
        default=None,
        description="dispensável quando a série só tem uso num deles",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> SerieOut:
    _com_motor(modelo)
    codigo = str(MODELOS[modelo].codigo)
    pedido_tp_amb = tp_amb_do_contrato_v2(ambiente) if ambiente is not None else None
    da_inutilizacao: tuple[Any, ...] = ()
    if modelo in MOTORES_PROPRIOS:
        sequencia = await series_v2.sequencia(
            db, tenant.id, codigo=codigo, serie=serie, cnpj=cnpj, tp_amb=pedido_tp_amb
        )
    else:
        # NF-e e NFC-e: a numeração é do emitente e do ambiente (`numeracao_identidades`).
        identidade = await _sequencia(
            db, tenant, modelo=int(codigo), serie=serie, cnpj=cnpj, tp_amb=pedido_tp_amb
        )
        # Sem sequência, vale o que foi pedido, mesmo só um dos dois: nada de outro emitente ou ambiente aparece.
        dono, tp_amb = identidade or (cnpj, pedido_tp_amb)
        sequencia = series_v2.Sequencia(
            await numeracao.proximo(
                db, tenant.id, emitente=dono, ambiente=tp_amb, serie=serie, modelo=int(codigo)
            ),
            _emitente(serie, identidade[0]) if identidade else None,
            identidade[1] if identidade else None,
            (
                FiscalDocument.tipo_documento == _tipo(codigo),
                numeracao.documento_da_identidade(emitente=dono, ambiente=tp_amb),
            ),
        )
        da_inutilizacao = (numeracao.inutilizacao_da_identidade(emitente=dono, ambiente=tp_amb),)
    proximo = sequencia.proximo
    linhas = (
        await db.execute(
            select(
                FiscalDocument.numero,
                FiscalDocument.protocolo,
                FiscalDocument.codigo_status,
                FiscalDocument.chave,
            ).where(
                FiscalDocument.tenant_id == tenant.id,
                FiscalDocument.serie == str(serie),
                FiscalDocument.numero.is_not(None),
                *sequencia.filtro,
            )
        )
    ).all()
    autorizados = [int(n or 0) for n, protocolo, *_ in linhas if protocolo]
    denegados = [
        int(n or 0) for n, protocolo, s, _ in linhas if not protocolo and s in CSTAT_DENEGADA
    ]
    em_aberto = [
        int(n or 0)
        for n, protocolo, s, _ in linhas
        if not protocolo and (s is None or s in STATUS_EM_ABERTO)
    ]
    inutilizadas = [
        (int(inicio), int(fim))
        for inicio, fim in (
            await db.execute(
                select(NfeInutilizacao.numero_inicial, NfeInutilizacao.numero_final).where(
                    NfeInutilizacao.tenant_id == tenant.id,
                    NfeInutilizacao.modelo == codigo,
                    cast(NfeInutilizacao.serie, Integer) == serie,
                    NfeInutilizacao.cstat.in_(CSTAT_INUTILIZADA),
                    *da_inutilizacao,
                )
            )
        ).all()
    ]
    # A inutilização é só da NF-e e da NFC-e; nos outros modelos o número em `lacunas` fica sem uso.
    uf = next((sigla_de(chave[:2]) for *_, chave in linhas if chave), None)
    ocupadas = _faixas([*autorizados, *denegados, *em_aberto]) + inutilizadas
    return SerieOut(
        modelo=str(modelo),
        serie=serie,
        emitente=sequencia.emitente,
        tp_amb=sequencia.tp_amb,
        proximo_numero=proximo,
        ultimo_autorizado=max(autorizados, default=None),
        denegados=sorted(denegados),
        em_aberto=sorted(em_aberto),
        inutilizadas=[FaixaOut(inicio=i, fim=f) for i, f in sorted(inutilizadas)],
        lacunas=[FaixaOut(inicio=i, fim=f) for i, f in _lacunas(proximo - 1, ocupadas)],
        inutilizacao_disponivel=(
            tem_inutilizacao(uf) if uf and modelo not in MOTORES_PROPRIOS else None
        ),
    )


class SerieNfseOut(BaseModel):
    modelo: str
    serie: str
    municipio: str
    ambiente: str
    proximo_numero: int = Field(description="o número que a próxima DPS ou RPS vai reservar")
    ultimo_autorizado: int | None
    em_aberto: list[int] = Field(description="sem veredito ainda: reconsulte antes de decidir")
    lacunas: list[FaixaOut] = Field(
        description="números que não viraram NFS-e; ficam sem uso: o documento não tem inutilização"
    )


SerieDaNfse = Annotated[
    str, Path(pattern=r"^[0-9A-Za-z]{1,5}$", description="a da configuração fiscal")
]
CnpjDaSerie = Annotated[
    Cnpj | None,
    Query(description="prestador; dispensável quando só uma configuração do município usa a série"),
]
MunicipioDaSerie = Annotated[
    str | None,
    Query(
        pattern=r"^[0-9]{7}$",
        description="código IBGE; dispensável quando só um município usa a série",
    ),
]


async def _serie_da_nfse(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    serie: str,
    municipio: str | None,
    ambiente: str,
    cnpj: str | None,
) -> SerieNfseOut:
    lida = await series_nfse.ler(
        db, tenant.id, serie=serie, municipio=municipio, ambiente=ambiente, cnpj=cnpj
    )
    ocupadas = _faixas([*lida.autorizados, *lida.em_aberto])
    return SerieNfseOut(
        modelo=str(modelo),
        serie=serie,
        municipio=lida.municipio,
        ambiente=ambiente,
        proximo_numero=lida.proximo,
        ultimo_autorizado=max(lida.autorizados, default=None),
        em_aberto=sorted(lida.em_aberto),
        lacunas=[FaixaOut(inicio=i, fim=f) for i, f in _lacunas(lida.proximo - 1, ocupadas)],
    )


@router_nfse.get(
    "/nfse-nacional/series/{serie}",
    response_model=SerieNfseOut,
    summary="Próximo número, último autorizado e lacunas da série da DPS",
    responses={
        422: {
            "description": "Série sem configuração fiscal, de mais de um município ou de mais de um prestador"
        }
    },
)
async def serie_da_dps(
    serie: SerieDaNfse,
    municipio: MunicipioDaSerie = None,
    cnpj: CnpjDaSerie = None,
    ambiente: Literal["simulacao", "homologacao", "producao"] = "homologacao",
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> SerieNfseOut:
    return await _serie_da_nfse(
        db, tenant, ModeloV2.NFSE_NACIONAL, serie, municipio, ambiente, cnpj
    )


@router_nfse.get(
    "/nfse-municipal/series/{serie}",
    response_model=SerieNfseOut,
    summary="Próximo número, último autorizado e lacunas da série do RPS",
    responses={
        422: {
            "description": "Série sem configuração fiscal, de mais de um município ou de mais de um prestador"
        }
    },
)
async def serie_do_rps(
    serie: SerieDaNfse,
    municipio: MunicipioDaSerie = None,
    cnpj: CnpjDaSerie = None,
    ambiente: Literal["simulacao", "homologacao", "producao"] = "homologacao",
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> SerieNfseOut:
    return await _serie_da_nfse(
        db, tenant, ModeloV2.NFSE_MUNICIPAL, serie, municipio, ambiente, cnpj
    )


# ---------------------------------------------------------------------------- status do serviço


class StatusServicoOut(BaseModel):
    modelo: str
    uf: str
    ambiente: str
    autoridade: Literal["sefaz", "simulador"]
    cStat: str | None
    xMotivo: str | None
    dhRecbto: str | None
    circuito: str


@router.get(
    "/{modelo}/status-servico",
    response_model=StatusServicoOut,
    summary="Status do autorizador da UF (consStatServ); nunca emite",
)
async def status_servico(
    modelo: ModeloV2,
    uf: str = Query(min_length=2, max_length=2),
    ambiente: Literal["simulacao", "homologacao", "producao"] = "homologacao",
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> StatusServicoOut:
    _com_motor(modelo)
    consulta = status_por_modelo.CONSULTAS.get(modelo)
    if consulta is None:
        raise ErroDeCliente(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            detalhe=(
                f"não há serviço de status para o modelo {modelo}: nem as APIs versionadas do Sistema Nacional da "
                "NFS-e nem o WSDL ABRASF 2.04 o trazem"
            ),
            capacidade="status_servico",
        )
    exigir_ambiente(ambiente, settings, tenant, modelo)
    try:
        codigo_de(uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    tp = tp_amb_do_contrato_v2(ambiente)
    codigo = str(MODELOS[modelo].codigo)
    if consulta.no_catalogo is None:
        url = servicos_dce.url(servicos_dce.STATUS, tp_amb=tp)
    else:
        servico, codigo = consulta.no_catalogo
        url = await _url(db, ambiente=ambiente, modelo=codigo, uf=uf, servico=servico)
    circuito = _circuito(ambiente, uf, "status", codigo)
    transporte = (
        status_por_modelo.AutorizadorSimulado(consulta.servico)
        if ambiente == "simulacao"
        else transporte_real
    )
    try:
        resposta = await executar(
            registro_padrao,
            circuito,
            lambda: ClienteSefaz(transporte).chamar(
                url=url, xml_fiscal=consulta.montar(uf.upper(), tp), servico=consulta.servico
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except (CircuitoAberto, ErroTransporte) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"status de {uf.upper()} indisponível: {exc}",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault no status: ele só lê, nada muda; repetir é seguro.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"status de {uf.upper()}: o autorizador recusou o pedido (SOAP Fault)",
            motivo=str(exc),
            retryable=True,
            proxima_acao=LEITURA_SO_LE,
        ) from exc
    return StatusServicoOut(
        modelo=str(modelo),
        uf=uf.upper(),
        ambiente=ambiente,
        autoridade="simulador" if ambiente == "simulacao" else "sefaz",
        cStat=resposta.texto("cStat"),
        xMotivo=resposta.texto("xMotivo"),
        dhRecbto=resposta.texto("dhRecbto"),
        circuito=str(registro_padrao.obter(circuito).estado),
    )


# ---------------------------------------------------------------------------- contingência


#: Modalidades da fonte por modelo (ONB-043: MOC 7.0 Anexos III e IV; NT 2014.001) e o que o motor tem.
_MODALIDADES: dict[str, tuple[tuple[contingencia.ModoEmissao, str, str], ...]] = {
    "55": (
        (
            contingencia.ModoEmissao.CONTINGENCIA_SVC_AN,
            "contingencia.svc_an",
            "POST /v1/nfe/emitir com tipo_emissao 6: status 107 da SVC e autorização na SVC-AN",
        ),
        (
            contingencia.ModoEmissao.CONTINGENCIA_SVC_RS,
            "contingencia.svc_rs",
            "POST /v1/nfe/emitir com tipo_emissao 7: status 107 da SVC e autorização na SVC-RS",
        ),
        (
            contingencia.ModoEmissao.CONTINGENCIA_DPEC,
            "contingencia.epec",
            "POST /v1/nfe/emitir com tipo_emissao 4: EPEC 110140 no AN (app/nfe/epec.py) e transmissão posterior "
            "por POST /v1/contingencia/{chave}/transmitir",
        ),
        (
            contingencia.ModoEmissao.CONTINGENCIA_FSDA,
            "contingencia.fs_da",
            "POST /v1/nfe/emitir com tipo_emissao 5: DANFE para formulário de segurança (MOC 7.0 Anexo II §3.9.2) e "
            "transmissão posterior por POST /v1/contingencia/{chave}/transmitir",
        ),
    ),
    "65": (
        (
            contingencia.ModoEmissao.CONTINGENCIA_OFFLINE,
            "contingencia.offline",
            "POST /v1/nfce/emitir com tipo_emissao 9 (dhCont/xJust, número novo) e transmissão posterior pelo "
            "worker (fila com reserva e consulta antes de reenviar, app/contingencia/regularizacao_nfce.py) ou por "
            "POST /v1/contingencia/{chave}/transmitir",
        ),
        (
            contingencia.ModoEmissao.CONTINGENCIA_DPEC,
            "contingencia.epec",
            "só SP (NT 2014.003 da SEFAZ-SP): o evento é montado, assinado e validado (app/contingencia/nfce_epec.py), "
            "e o envio espera a fonte do serviço (GET /v1/nfce/epec/servicos)",
        ),
    ),
}


#: Contingência dos modelos com motor próprio (ONB-043): modelo da chave e a emissão pela v1.
_MOTOR_PROPRIO: dict[ModeloV2, str] = {
    ModeloV2.CTE: "POST /v1/transportes/cte/emitir com tipo_emissao {tp}",
    ModeloV2.CTEOS: "POST /v1/transportes/cte-os/emitir com tipo_emissao {tp}",
    ModeloV2.CTE_SIMPLIFICADO: "POST /v1/transportes/cte-simplificado/emitir com tipo_emissao {tp}",
    ModeloV2.MDFE: "POST /v1/transportes/mdfe/emitir com tipo_emissao {tp}",
    # NF3e: só o off-line (tpEmis 2, MOC NF3e 1.00a Visão Geral §11); não há SVC.
    ModeloV2.NF3E: "POST /v1/nf3e/emitir com tipo_emissao {tp}",
    ModeloV2.NFCOM: "POST /v1/nfcom/emitir com tipo_emissao {tp}",
    ModeloV2.NFAG: "POST /v1/nfag/emitir com tipo_emissao {tp}",
    ModeloV2.NFGAS: "POST /v1/nfgas/emitir com tipo_emissao {tp}",
    ModeloV2.DCE: "POST /v1/dce/emitir com contingencia_offline",
}
#: Regularização do que nasceu no `/v2`: o worker transmite sozinho, e a rota dá o passo na hora.
_REGULARIZACAO_V2 = "pelo worker ou por POST /v2/{modelo}/documentos/{{referencia}}/regularizar"
#: Identificador estável da capacidade por `tpEmis` (o mesmo vocabulário da NF-e/NFC-e acima), nunca o nome de
#: exibição da modalidade.
_CAPACIDADE = {"2": "offline", "7": "svc_rs", "8": "svc_sp"}


class ModalidadeOut(BaseModel):
    tpEmis: str
    descricao: str
    capacidade: str
    transmite: bool = Field(description="o motor transmite e regulariza esta modalidade")
    no_motor: str = Field(description="o que já existe localmente (v1)")
    motivo: str


class ContingenciaOut(BaseModel):
    modelo: str
    uf: str
    autorizador_contingencia: str | None
    modalidades: list[ModalidadeOut]


@router.get(
    "/{modelo}/contingencia",
    response_model=ContingenciaOut,
    summary="Modalidades de contingência do modelo e o que o motor faz em cada uma",
)
async def contingencia_do_modelo(
    modelo: ModeloV2,
    uf: str = Query(min_length=2, max_length=2),
    ambiente: Literal["homologacao", "producao"] | None = Query(
        default=None,
        description="a SVC da NF-e pode mudar de um ambiente para o outro (PI); sem ele, a de produção",
    ),
    tenant: Tenant = Depends(tenant_atual),
) -> ContingenciaOut:
    if modelo in _MOTOR_PROPRIO:
        return _contingencia_do_motor_proprio(modelo, uf)
    cfg = _modelo_com_motor(modelo)
    codigo = str(cfg.codigo)
    try:
        # A NFC-e (65) não tem SVC: fica sem autorizador, como a UF fora do mapa.
        tp_amb = tp_amb_do_contrato_v2(ambiente) if ambiente else None
        autorizador: str | None = regras.svc_da_uf(codigo, uf, tp_amb)[0]
    except regras.ContingenciaInvalida:
        autorizador = None
    modalidades = []
    for modo, capacidade, no_motor in _MODALIDADES[codigo]:
        classificado = contingencia.classificar(modo.value)
        falta = contingencia_v2.pendencias(codigo, modo.value)
        posterior = regras.modalidade(codigo, modo.value).transmissao_posterior
        modalidades.append(
            ModalidadeOut(
                tpEmis=modo.value,
                descricao=classificado.descricao,
                capacidade=capacidade,
                transmite=not falta,
                no_motor=(
                    f"{no_motor}. Pelo /v2: POST /v2/{modelo}/documentos com tpEmis {modo.value}"
                    + (
                        f", e regularização {_REGULARIZACAO_V2.format(modelo=modelo)}"
                        if posterior
                        else ""
                    )
                ),
                motivo="; ".join(falta) or classificado.motivo,
            )
        )
    return ContingenciaOut(
        modelo=str(modelo),
        uf=uf.upper(),
        autorizador_contingencia=autorizador,
        modalidades=modalidades,
    )


def _contingencia_do_motor_proprio(modelo: ModeloV2, uf: str) -> ContingenciaOut:
    """As modalidades de `app.contingencia.regras`, todas emitidas e regularizadas pelo motor."""
    codigo = str(MODELOS[modelo].codigo)
    try:
        autorizador: str | None = regras.svc_da_uf(codigo, uf)[0]
    except regras.ContingenciaInvalida:
        autorizador = None
    rota = _MOTOR_PROPRIO[modelo]
    no_v2 = modelo in contingencia_v2.MODELOS_EM_CONTINGENCIA
    modalidades = [
        ModalidadeOut(
            tpEmis=regra.tp_emis,
            descricao=regra.nome,
            capacidade=f"contingencia.{_CAPACIDADE[regra.tp_emis]}",
            transmite=True,
            no_motor=(
                rota.format(tp=regra.tp_emis)
                + (
                    f" ou POST /v2/{modelo}/documentos com a mesma forma de emissão"
                    if no_v2
                    else ""
                )
                + (
                    ": sign no QR Code (e dhCont/xJust onde o leiaute os tem), sem transmitir; transmissão posterior por "
                    "POST /v1/contingencia/{chave}/transmitir"
                    + (f", {_REGULARIZACAO_V2.format(modelo=modelo)}" if no_v2 else "")
                    if regra.transmissao_posterior
                    else ": status 113 da SVC da UF e autorização na SVC"
                )
            ),
            motivo=regra.fonte,
        )
        for (cod, _tp), regra in regras.MODALIDADES.items()
        if cod == codigo
    ]
    return ContingenciaOut(
        modelo=str(modelo),
        uf=uf.upper(),
        autorizador_contingencia=autorizador,
        modalidades=modalidades,
    )


__all__ = ["router", "router_nfse"]
