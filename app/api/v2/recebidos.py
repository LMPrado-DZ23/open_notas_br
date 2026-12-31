"""`/v2/recebidos` — documentos recebidos pela distribuição DF-e (ONB-220 a ONB-224; V7 E12).

Têm motor a NF-e (`NFeDistribuicaoDFe`, NT 2014.002 v1.40), o MDF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002
v1.03) e o CT-e (`CTeDistribuicaoDFe`, NT CT-e 2015.002 v1.00a; o CT-e OS que vier na mesma distribuição entra
como `modelo=cte`), com as mesmas regras (`app.recebidos.distribuicao`). `modelo` de outro documento responde
`501 MODELO_SEM_MOTOR` em toda rota (nenhuma rota finge funcionar): a NFS-e tomada espera a distribuição do ADN.

- `POST /v2/recebidos/sincronizar` — um lote: `distNSU` a partir do controle, ou `consNSU` de uma lacuna. Espera
  gravada ainda valendo é `429 DISTRIBUICAO_EM_ESPERA` **sem tocar o transporte**; resposta fora do XSD é `504`
  e lote incoerente é `422 LOTE_DFE_INCONSISTENTE`, os dois sem gravar nada. Cada documento novo vira um aviso
  `recebido.novo` (webhook). No CT-e, `uf_autor` (sigla) é obrigatória: o `distDFeInt` do CT-e exige `cUFAutor`;
- `GET /v2/recebidos` — um item por chave, em ordem de NSU, com cursor opaco, filtros, `lacunas` e `completo`;
- `GET /v2/recebidos/controle` — último NSU, maior NSU, lacunas e espera de cada interessado e ambiente;
- `GET /v2/recebidos/{chave}` — detalhe estruturado, com os eventos distribuídos para a chave (de qualquer modelo
  com motor: a chave de acesso já diz o modelo);
- `GET /v2/recebidos/{chave}/xml` e `.../pdf` — o documento completo (`nfeProc`, `mdfeProc`, `cteProc`,
  `cteSimpProc`, `cteOSProc`) e a representação gerada dele (DANFE, DAMDFE, DACTE ou DACTE OS, pelo modelo da chave). Só resumo
  (NF-e antes da ciência) é `409 RECEBIDO_SEM_XML_COMPLETO`: nunca PDF em branco;
- `POST /v2/recebidos/{chave}/manifestacao` — ciência, confirmação, desconhecimento ou operação não realizada,
  ligada à NF-e recebida (`app.recebidos.manifestacao_nfe`). O MDF-e e o CT-e não têm manifestação do
  destinatário: `422 EVENTO_INEXISTENTE_NO_MODELO`. O desacordo do tomador do CT-e e os eventos do tenant sobre o
  documento, com a prova, estão em `/v2/recebidos/{chave}/eventos` (`app.api.v2.recebidos_eventos`).

O tenant é sempre o da credencial: chave recebida por outro tenant responde exatamente como chave inexistente.
`ambiente=producao` passa pela mesma trava do envelope de emissão (habilitação do operador, escopo `producao` e,
por fim, `CAPACIDADE_INDISPONIVEL` até a homologação real): nada deste módulo fala com produção.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from lxml import etree
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_autenticado
from app.api.v1.nfe_dfe import _url_distribuicao
from app.api.v1.transportes_mdfe_nao_encerrados import MODELO_MDFE
from app.api.v2.documentos import ProvaEventoOut, _exigir_producao
from app.cadastro.logos import logo_do_emitente
from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.prova import PARSER_SEGURO
from app.contrato_v2.tipos import Estrito
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.erro_seguro import cnpj_recebido
from app.core.idempotencia import travar
from app.core.identificadores import ChaveDeAcesso, CnpjOuCpf, cnpj_do_leiaute_numerico
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import simulacao_do_recebido, situacao_do_recebido
from app.db.models.distribuicao_dfe import NSU_ZERO, DistribuicaoDfeControle
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import NfeManifestacao
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe.identidade import exigir_cpf_cadastrado, mascarar
from app.nfe.manifestacao import (
    DESCRICOES,
    ErroManifestacao,
    ErroManifestacaoCnpjAlfa,
    ultimo_dia_das_finais,
)
from app.nfe.manifestacao_servico import (
    CSTAT_REGISTRADO,
    ManifestacaoRecusada,
    orientacao_da_recusa,
    proxima_acao,
)
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.recebidos import (
    distribuicao,
    distribuicao_cte,
    distribuicao_mdfe,
    distribuicao_nfe,
    intervalos,
    leitura_cte,
    repositorio,
    uso_do_an,
)
from app.recebidos.distribuicao import Motor
from app.recebidos.intervalos import IntervaloPuladoOut
from app.recebidos.manifestacao_nfe import incertas, manifestar_recebido, registrada_em
from app.recebidos.repositorio import SEM_MANIFESTACAO, CursorInvalido, Escopo, Filtros
from app.recebidos.uso_do_an import Interessado, recusa_da_espera
from notasbr.cadastros import MENSAGEM_CNPJ_INVALIDO, forma_cnpj, mesma_raiz, normalizar_cnpj

router = APIRouter(prefix="/recebidos", tags=["contrato-v2"])

#: Operação registrada em `certificado_usos` quando o A1 abre a conexão das rotas de recebidos.
OPERACAO = "recebidos_dfe"
#: Modelos com motor de distribuição, na ordem em que a chave é procurada.
MOTORES: dict[ModeloV2, Motor] = {
    ModeloV2.NFE: distribuicao_nfe.MOTOR,
    ModeloV2.MDFE: distribuicao_mdfe.MOTOR,
    ModeloV2.CTE: distribuicao_cte.MOTOR,
}
#: Representação de cada modelo em `GET /{chave}/pdf?formato=a4`: `(documento, formato)` do registro de
#: `app.danfe`. O CT-e vale pelo modelo da chave: o CT-e OS (67) da mesma distribuição tem o DACTE OS.
REPRESENTACAO_A4 = {
    repositorio.MODELO_NFE: ("nfe", "danfe"),
    repositorio.MODELO_MDFE: ("mdfe", "damdfe"),
    repositorio.MODELO_CTE: ("cte", "dacte"),
}
REPRESENTACAO_A4_CTE_OS = ("cteos", "dacte_os")
MODELO_CHAVE_CTE_OS = "67"
#: Por que a manifestação do destinatário não existe no modelo, com a fonte.
SEM_MANIFESTACAO_NO_MODELO = {
    repositorio.MODELO_MDFE: (
        "NT MDF-e 2015.002: só MDF-e, cancelamento, encerramento e inclusão de condutor"
    ),
    repositorio.MODELO_CTE: (
        "MOC CT-e 4.00 §3.7.1: o tomador do CT-e tem a prestação do serviço em desacordo (610110), que não é "
        "manifestação do destinatário: peça em POST /v2/recebidos/{chave}/eventos"
    ),
}
LIMITE_PADRAO = 50
LIMITE_MAXIMO = 100
UF_AMBIENTE_NACIONAL = "AN"
MODELO_NFE = "55"
MODELO_CTE = "57"

AmbienteV2 = Literal["homologacao", "producao"]
Situacao = Literal["autorizada", "denegada", "cancelada"]
TipoConteudo = Literal["resumo", "completo"]
Manifestacao = Literal["ciencia", "confirmacao", "desconhecimento", "nao_realizada"]
UfAutor = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA",
    "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte do tenant (mTLS com o A1 do cofre), aberto só na chamada de rede. Testes sobrescrevem."""
    return TransporteDoTenant(db, tenant.id, operacao=OPERACAO)


def agora() -> datetime:
    """Relógio das rotas (com fuso). Testes sobrescrevem para provar a espera sem dormir."""
    return datetime.now(UTC)


def relogio_da_resposta() -> Callable[[], datetime]:
    """Relido depois da resposta do autorizador: é dela que contam as esperas."""
    return lambda: datetime.now(UTC)


# ---------------------------------------------------------------------------------------------------------------
# Contrato
# ---------------------------------------------------------------------------------------------------------------


class EmitenteRecebidoOut(BaseModel):
    documento: str | None = Field(description="CNPJ ou CPF (mascarado) do emitente")
    CNPJ: str | None = Field(description="CNPJ do emitente; nulo quando ele é pessoa física")
    nome: str | None


class RecebidoOut(BaseModel):
    modelo: str
    direcao: Literal["recebido", "tomado"]
    chave: str
    nsu: str = Field(
        description="último NSU que alterou o documento (resumo, nota completa ou evento)"
    )
    ambiente: AmbienteV2
    interessado: str = Field(description="CNPJ que recebeu o documento na distribuição")
    tipo: TipoConteudo = Field(
        description=(
            "resumo (resNFe, só NF-e antes da ciência) ou completo (nfeProc, mdfeProc, cteProc, cteSimpProc, "
            "cteOSProc)"
        )
    )
    situacao: Situacao
    emitente: EmitenteRecebidoOut
    emissao: datetime | None
    valor_cents: int | None = Field(
        description=(
            "valor total em centavos: vNF da NF-e, vCarga (valor da carga) do MDF-e, vTPrest (valor total "
            "da prestação) do CT-e, do CT-e Simplificado e do CT-e OS"
        )
    )
    protocolo: str | None
    autorizado_em: datetime | None
    manifestacao: Manifestacao | None = Field(
        description="só NF-e; o MDF-e e o CT-e não têm manifestação do destinatário"
    )
    manifestacao_em: datetime | None
    manifestacao_incerta: bool = Field(
        description=(
            "true quando a última manifestação pedida não tem prova (sem resposta do autorizador, ou 573): "
            "`manifestacao` mostra a última com prova, que pode já não ser a que vale. Detalhe em "
            "GET /v2/recebidos/{chave}/eventos"
        )
    )
    prazo_manifestacao: date | None = Field(
        description=(
            "informativo: último dia do prazo geral da manifestação final, pela redação vigente na data da autorização "
            "(Ajuste SINIEF 07/05, cl. 15ª-C, caput: 90 dias desde 01/06/2026, 180 de 11/12/2020 a 31/05/2026). Não se "
            "aplica às situações do Anexo II (§1º), e a retificação tem prazo próprio (§3º): o serviço envia mesmo depois "
            "dele, e quem decide é o autorizador (596). Só NF-e, e nulo enquanto a data da autorização não chegou"
        )
    )
    xml_completo: bool = Field(
        description="true quando o documento inteiro já chegou (XML e PDF disponíveis)"
    )


class LacunaRecebidoOut(BaseModel):
    interessado: str
    ambiente: AmbienteV2
    nsu: str


class ListaRecebidosOut(BaseModel):
    itens: list[RecebidoOut]
    proximo_cursor: str | None = Field(description="passe em `cursor` para a página seguinte")
    lacunas: list[LacunaRecebidoOut] = Field(
        description="NSUs pendentes: peça cada um com `nsu` em /sincronizar"
    )
    completo: bool = Field(
        description=(
            "true só com ao menos um controle de NSU no filtro e, em todos eles, sem lacuna e sem NSU a "
            "buscar (ultimo_nsu = max_nsu); sem sincronização nenhuma é false"
        )
    )


class EsperaOut(BaseModel):
    motivo: Literal[
        "consumo_indevido", "sem_documentos", "limite_consultas", "consulta_em_andamento"
    ] = Field(
        description=(
            "`consumo_indevido` barra toda consulta; `sem_documentos`, a sem `nsu`; `limite_consultas`, a com `nsu`"
        )
    )
    ate: datetime


class NsuNegadoOut(BaseModel):
    """O AN negou o NSU inicial declarado. Declare outro em `/v2/recebidos/configurar` enquanto nada chegou da fila."""

    nsu_declarado: str
    cstat: str
    motivo: str | None
    max_nsu_do_an: str | None
    desde: datetime


def _negativa(controle: DistribuicaoDfeControle) -> NsuNegadoOut | None:
    if controle.nsu_negado_em is None:
        return None
    assert controle.nsu_negado_declarado is not None and controle.nsu_negado_cstat is not None
    return NsuNegadoOut(
        nsu_declarado=controle.nsu_negado_declarado,
        cstat=controle.nsu_negado_cstat,
        motivo=controle.nsu_negado_motivo,
        max_nsu_do_an=controle.nsu_negado_max,
        desde=controle.nsu_negado_em,
    )


class ControleRecebidosOut(BaseModel):
    interessado: str
    ambiente: AmbienteV2
    ultimo_nsu: str
    max_nsu: str
    lacunas: list[str]
    proxima_consulta_em: datetime | None
    motivo_espera: Literal["sem_documentos", "consumo_indevido"] | None
    ultimo_cstat: str | None
    completo: bool
    #: O que a retomada pelo `ultNSU` de um 656 deixou sem buscar.
    intervalos_pulados: list[IntervaloPuladoOut]
    ultima_consulta_em: datetime | None = Field(
        default=None, description="quando o AN respondeu o último `distNSU` deste tenant"
    )
    barrado_desde: datetime | None = Field(
        default=None,
        description="desde quando o pedido é recusado sem chegar ao AN, por consulta que não é deste tenant",
    )
    barrado_motivo: str | None = None
    nsu_inicial_negado: NsuNegadoOut | None = None
    #: O que barraria uma consulta deste interessado agora, seja de quem for a consulta que o causou.
    esperas: list[EsperaOut]


class ControlesRecebidosOut(BaseModel):
    controles: list[ControleRecebidosOut]


class EventoRecebidoOut(BaseModel):
    nsu: str
    tipo_evento: str
    descricao: str | None
    sequencia: int
    autor: str
    ocorrido_em: datetime
    protocolo: str | None
    registrado: bool


class RecebidoDetalheOut(RecebidoOut):
    eventos: list[EventoRecebidoOut]


class SincronizarRecebidosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    modelo: ModeloV2 = ModeloV2.NFE
    ambiente: AmbienteV2 = "homologacao"
    interessado: CnpjOuCpf | None = Field(
        default=None,
        description=(
            "CNPJ consultado (mesma base do e-CNPJ ativo) ou CPF do e-CPF ativo, cadastrado em "
            "/v1/me/produtores-rurais; omitido, vale o titular do certificado ativo"
        ),
    )
    nsu: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,15}$",
        description="consNSU de uma lacuna; omitido, distNSU a partir do controle",
    )
    uf_autor: UfAutor | None = Field(
        default=None,
        description=(
            "sigla da UF do interessado (cUFAutor do distDFeInt do CT-e): obrigatória com modelo=cte e "
            "recusada nos outros modelos"
        ),
    )


class SincronizacaoRecebidosOut(BaseModel):
    modelo: str
    ambiente: AmbienteV2
    interessado: str
    modo: Literal["distNSU", "consNSU"]
    cstat: str
    motivo: str | None
    ultimo_nsu: str
    max_nsu: str
    nsus_gravados: int
    nsus_repetidos: int
    nsus_recusados: list[str] = Field(
        description="docZip ilegível ou fora do XSD oficial: virou lacuna"
    )
    documentos_novos: int
    documentos_atualizados: int
    lacunas: list[str]
    proxima_consulta_em: datetime | None
    motivo_espera: Literal["sem_documentos", "consumo_indevido"] | None
    deve_continuar: bool
    ultimo_nsu_do_an: str | None = Field(
        default=None,
        description=(
            "só no consumo indevido (656): o `ultNSU` que o AN devolveu (na NF-e, é dele que o controle retoma)"
        ),
    )
    intervalos_pulados: list[IntervaloPuladoOut] = Field(default_factory=list)


class ManifestacaoRecebidoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tipo: Manifestacao
    justificativa: str | None = Field(
        default=None,
        max_length=255,
        description="15 a 255: obrigatória em nao_realizada, opcional em desconhecimento e proibida nas outras",
    )
    registrar_nova_sequencia: bool = Field(
        default=False,
        description=(
            "decisão declarada do destinatário, aceita só quando este tipo está em 573 (o autorizador já tem o evento na "
            "sequência 1 e não devolve a prova): registra outro na sequência 2, sabendo que o primeiro pode existir. "
            "Gasta a segunda e última sequência do tipo (Ajuste SINIEF 07/05, cláusula 15-C, §2º) e fica na trilha de "
            "auditoria. Prazos da mesma cláusula: conclusiva em até 90 dias da autorização da NF-e (caput; "
            "não vale nas situações do Anexo II, §1º), "
            "retificação em até 30 dias da primeira manifestação (§3º) e ciência em até 10 dias (§4º)"
        ),
    )


class ProvaEventoRecebidoOut(ProvaEventoOut):
    """Prova do registro do evento (ONB-031), do `retEvento` da autoridade. Sem prova, todos os campos são nulos."""

    chave: str | None = None
    tpAmb: str | None = None


class ManifestacaoRecebidoOut(BaseModel):
    chave: str
    tipo: Manifestacao
    tipo_evento: str
    descricao: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    registrada_em: datetime = Field(description="`dhRegEvento` da autoridade, quando há prova")
    ja_estava_registrada: bool
    estado: Literal["registrado", "situacao_incerta"] = Field(
        description=(
            "situacao_incerta: o autorizador respondeu 573, ou seja, já há evento deste tipo nesta sequência, e "
            "não devolve o protocolo dele. Repetir o pedido não envia nada: seria o mesmo evento duas vezes. A saída "
            "está em `proxima_acao`"
        )
    )
    proxima_acao: str | None = Field(
        description="com 573, como registrar outra sequência por decisão declarada (`registrar_nova_sequencia`)"
    )
    nova_sequencia_declarada: bool = Field(
        description="esta sequência saiu com `registrar_nova_sequencia`, com a anterior em 573"
    )
    prova_evento: ProvaEventoRecebidoOut
    documento: RecebidoOut


# ---------------------------------------------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------------------------------------------


def _modelo_com_motor(modelo: ModeloV2) -> Motor:
    motor = MOTORES.get(modelo)
    if motor is None:
        raise ErroDeCliente(
            CodigoErro.MODELO_SEM_MOTOR,
            detalhe=(
                f"recebimento de {modelo} ainda não tem motor; nesta versão: "
                f"{', '.join(str(item) for item in MOTORES)}"
            ),
        )
    return motor


def _codigo(ambiente: AmbienteV2 | None) -> str | None:
    return None if ambiente is None else tp_amb_do_contrato_v2(ambiente)


def _nome_ambiente(codigo: str) -> AmbienteV2:
    # O vocabulário do v2 para recebidos é o próprio `AmbienteFiscal` (sem `simulacao`).
    return cast(AmbienteV2, ambiente_fiscal(codigo).value)


def centavos(valor: Decimal | None) -> int | None:
    return None if valor is None else int(valor * 100)


def _saida(linha: DocumentoRecebido, *, incerta: bool) -> RecebidoOut:
    return RecebidoOut.model_validate(_campos(linha, incerta=incerta))


def _campos(linha: DocumentoRecebido, *, incerta: bool) -> dict[str, object]:
    return {
        "modelo": linha.modelo,
        "direcao": linha.direcao,
        "chave": linha.chave,
        "nsu": linha.nsu,
        "ambiente": _nome_ambiente(linha.ambiente),
        "interessado": mascarar(linha.cnpj),
        "tipo": linha.tipo,
        "situacao": linha.situacao,
        "emitente": EmitenteRecebidoOut(
            documento=mascarar(linha.emitente_documento) if linha.emitente_documento else None,
            CNPJ=linha.emitente_documento if len(linha.emitente_documento or "") == 14 else None,
            nome=linha.emitente_nome,
        ),
        "emissao": linha.emissao,
        "valor_cents": centavos(linha.valor),
        "protocolo": linha.protocolo,
        "autorizado_em": linha.autorizado_em,
        "manifestacao": linha.manifestacao,
        "manifestacao_em": linha.manifestacao_em,
        "manifestacao_incerta": incerta,
        "prazo_manifestacao": (
            ultimo_dia_das_finais(linha.autorizado_em)
            if linha.modelo == ModeloV2.NFE and linha.autorizado_em is not None
            else None
        ),
        "xml_completo": linha.xml_completo is not None,
    }


async def _completo(sessao: AsyncSession, controle: DistribuicaoDfeControle) -> bool:
    """Só com resposta do AN que o comprove, e sem consulta do mesmo interessado depois dela (de qualquer tenant)."""
    if (
        controle.lacunas
        or controle.intervalos_pulados
        or controle.ultimo_nsu != controle.max_nsu
        or controle.consultado_em is None
        or controle.barrado_desde is not None
        or controle.nsu_negado_em is not None
    ):
        return False
    outra = await uso_do_an.respondida_em(
        sessao, Interessado(controle.documento, controle.cnpj, controle.ambiente)
    )
    return outra is None or outra <= controle.consultado_em


def _cpf_do_certificado(registro: TenantCertificate) -> str | None:
    """CPF do titular quando o A1 ativo é e-CPF (o registro guarda só o CNPJ do e-CNPJ).

    Lido em memória, sem gravar uso: nada é transmitido aqui. O uso é da abertura para a transmissão, que confere
    validade e revogação.
    """
    if registro.cnpj:
        return None
    return certificados.abrir_em_memoria(registro).cpf


async def _interessado(
    sessao: AsyncSession, tenant: Tenant, *, cnpj: str | None, motor: Motor
) -> str:
    """Interessado consultado. e-CNPJ: o CNPJ dele ou outro da mesma base (NT NF-e 2014.002 §3.4.2; NT MDF-e
    2015.002 §3: "a empresa será autenticada pelo CNPJ base"). e-CPF: só o próprio CPF (NT 2014.002 v1.40, regra H05,
    rejeição 472), cadastrado no tenant, e só na NF-e."""
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="a distribuição DF-e exige certificado A1 ativo (mTLS)",
        )
    cpf = _cpf_do_certificado(registro)
    if cpf is not None:
        if motor.documento != repositorio.MODELO_NFE:
            # O XSD do CT-e e do MDF-e também aceita CPF, mas este motor só liga o CPF na NF-e: não é restrição da NT.
            raise ErroDeCliente(
                CodigoErro.CAPACIDADE_INDISPONIVEL,
                detalhe=f"distribuição do {motor.documento} por e-CPF ainda não é feita por este motor; só a da NF-e",
            )
        if cnpj is not None and cnpj != cpf:
            raise ErroDeCliente(
                CodigoErro.CERTIFICADO_CPF_DIVERGENTE,
                detalhe=(
                    "o interessado consultado não é o CPF do e-CPF ativo (NT 2014.002 v1.40, H05, rejeição 472)"
                    if len(cnpj) == 11
                    else "o certificado ativo é de pessoa física e o interessado é CNPJ"
                ),
            )
        await exigir_cpf_cadastrado(sessao, tenant.id, cpf)
        return cpf
    if cnpj is not None and len(cnpj) == 11:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CPF_DIVERGENTE,
            detalhe=(
                "o interessado é CPF e o certificado ativo é e-CNPJ: a consulta por CPF exige o e-CPF dele "
                "(NT 2014.002 v1.40, H05, rejeição 472)"
            ),
        )
    do_certificado = normalizar_cnpj(registro.cnpj)
    if not forma_cnpj(do_certificado):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não tem CNPJ no titular: a distribuição DF-e consulta pelo CNPJ "
                f"({MENSAGEM_CNPJ_INVALIDO})"
            ),
        )
    interessado = cnpj or do_certificado
    if motor.leiaute_cnpj_numerico is not None:
        interessado = cnpj_do_leiaute_numerico(interessado, leiaute=motor.leiaute_cnpj_numerico)
    if not mesma_raiz(interessado, do_certificado):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"o CNPJ consultado {cnpj_recebido(interessado)} não tem a base do certificado ativo ({do_certificado}); "
                "o Ambiente Nacional recusaria a consulta"
            ),
        )
    return interessado


async def _url_distribuicao_mdfe(sessao: AsyncSession, *, ambiente: str) -> str:
    """`MDFeDistribuicaoDFe` é do Ambiente Nacional do MDF-e (SVRS, NT 2015.002 §4): o catálogo oficial o
    repete em toda UF com a mesma URL. Mais de uma URL distinta no ambiente é catálogo incoerente, não escolha."""
    urls = (
        await sessao.scalars(
            select(WebserviceSefaz.url)
            .where(
                WebserviceSefaz.modelo == MODELO_MDFE,
                WebserviceSefaz.ambiente == ambiente,
                WebserviceSefaz.servico == ServicoSefaz.MDFE_DISTRIBUICAO,
            )
            .distinct()
        )
    ).all()
    if len(urls) != 1:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"o catálogo tem {len(urls)} URL(s) de MDFeDistribuicaoDFe no ambiente {ambiente}, e o "
                "Ambiente Nacional do MDF-e tem uma: importe data/endpoints_mdfe_oficial.json com "
                "scripts.importar_catalogo"
            ),
        )
    return urls[0]


async def _url_distribuicao_cte(sessao: AsyncSession, *, ambiente: str) -> str:
    """`CTeDistribuicaoDFe` é do Ambiente Nacional do CT-e: a URL da "Relação de Serviços Web" do Portal do CT-e
    (NT CT-e 2015.002 §2.12), gravada por `scripts.registrar_endpoints_an` a partir de `data/endpoints_an.json`."""
    url = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.uf == UF_AMBIENTE_NACIONAL,
            WebserviceSefaz.modelo == MODELO_CTE,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.CTE_DISTRIBUICAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                "sem endpoint de CTeDistribuicaoDFe do Ambiente Nacional do CT-e no ambiente "
                f"{ambiente}: rode scripts.registrar_endpoints_an"
            ),
        )
    return url


async def _url(sessao: AsyncSession, motor: Motor, *, ambiente: str) -> str:
    if motor is distribuicao_mdfe.MOTOR:
        return await _url_distribuicao_mdfe(sessao, ambiente=ambiente)
    if motor is distribuicao_cte.MOTOR:
        return await _url_distribuicao_cte(sessao, ambiente=ambiente)
    return await _url_distribuicao(sessao, ambiente=ambiente)


def _motor_da_chamada(motor: Motor, pedido: SincronizarRecebidosIn) -> Motor:
    """O motor desta sincronização: o do CT-e leva o `cUFAutor`, que o leiaute exige e só o pedido conhece."""
    if motor is distribuicao_cte.MOTOR:
        if pedido.uf_autor is None:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=(
                    "modelo=cte exige uf_autor: o distDFeInt do CT-e (distDFeInt_v1.00.xsd) tem cUFAutor "
                    "obrigatório"
                ),
            )
        return distribuicao_cte.com_uf(pedido.uf_autor)
    if pedido.uf_autor is not None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"uf_autor é só do CT-e; o pedido do {pedido.modelo} não a leva",
        )
    return motor


def _representacao(linha: DocumentoRecebido) -> tuple[str, str]:
    if (
        linha.modelo == repositorio.MODELO_CTE
        and leitura_cte.modelo_da_chave(linha.chave) == MODELO_CHAVE_CTE_OS
    ):
        return REPRESENTACAO_A4_CTE_OS
    return REPRESENTACAO_A4[linha.modelo]


async def _url_evento_an(sessao: AsyncSession, *, ambiente: str) -> str:
    url = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.uf == UF_AMBIENTE_NACIONAL,
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                "sem endpoint de NFeRecepcaoEvento do Ambiente Nacional no ambiente "
                f"{ambiente}: rode scripts.registrar_endpoints_an"
            ),
        )
    return url


async def certificado_do_interessado(
    sessao: AsyncSession, tenant: Tenant, linha: DocumentoRecebido, *, evento: str
) -> CertificadoA1:
    """O A1 de quem recebeu a nota, o único que assina o evento dela: mesma raiz de CNPJ, ou o e-CPF."""
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=f"{evento} é assinado por quem recebeu a nota: ative um certificado A1",
        )
    do_certificado = normalizar_cnpj(registro.cnpj)
    if linha.tipo_interessado == "CNPJ" and not mesma_raiz(do_certificado, linha.cnpj):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"a nota foi recebida por {linha.cnpj} e o certificado ativo é de {do_certificado}: "
                f"{evento} tem de ser assinado pela mesma base"
            ),
        )
    certificado = await certificados.abrir_para_uso(sessao, registro, operacao="assinatura")
    if linha.tipo_interessado == "CPF":
        # NT 2020.001 v1.60, P11 e 1.1: o evento da pessoa física é assinado pelo e-CPF dela.
        if getattr(certificado, "cpf", None) != linha.cnpj:
            raise ErroDeCliente(
                CodigoErro.CERTIFICADO_CPF_DIVERGENTE,
                detalhe="a nota foi recebida por um CPF e o certificado ativo não é o e-CPF dele",
            )
        await exigir_cpf_cadastrado(sessao, tenant.id, linha.cnpj)
    return certificado


async def _linha(
    sessao: AsyncSession,
    tenant: Tenant,
    chave: str,
    *,
    ambiente: AmbienteV2 | None,
    interessado: str | None,
) -> DocumentoRecebido:
    linhas = await repositorio.da_chave(
        sessao,
        tenant.id,
        chave,
        modelos=[motor.documento for motor in MOTORES.values()],
        ambiente=_codigo(ambiente),
        interessado=interessado,
    )
    if not linhas:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não está entre os documentos recebidos por esta credencial",
        )
    if len(linhas) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a chave foi recebida por mais de um interessado ou ambiente: informe os dois",
            detalhes=[
                {"interessado": mascarar(linha.cnpj), "ambiente": _nome_ambiente(linha.ambiente)}
                for linha in linhas
            ],
        )
    return linhas[0]


def _xml_completo(linha: DocumentoRecebido) -> str:
    if linha.xml_completo is None:
        raise ErroDeCliente(
            CodigoErro.RECEBIDO_SEM_XML_COMPLETO,
            detalhe=(
                "só o resumo (resNFe) desta NF-e chegou: o Ambiente Nacional entrega a nota inteira ao "
                "destinatário depois da manifestação (NT 2014.002 §2)"
            ),
        )
    return linha.xml_completo


def prova_do_evento(
    proc: str | None, *, manifestacao: NfeManifestacao | None = None
) -> ProvaEventoRecebidoOut:
    """A prova lida do `procEvento` gravado (NF-e, CT-e ou MDF-e: `retEvento*/infEvento`).

    A manifestação registrada antes da migration 0081 não tem o `procEventoNFe`: valem o `cStat` e o protocolo gravados.
    """
    if proc is not None:
        [inf] = etree.fromstring(proc.encode("utf-8"), PARSER_SEGURO).xpath(
            "./*[starts-with(local-name(), 'retEvento')]/*[local-name() = 'infEvento']"
        )
        dados = {etree.QName(no).localname: (no.text or "").strip() or None for no in inf}
        return ProvaEventoRecebidoOut(
            chave=next((dados[tag] for tag in ("chNFe", "chCTe", "chMDFe") if tag in dados), None),
            **{
                campo: dados.get(campo)
                for campo in ProvaEventoRecebidoOut.model_fields
                if campo != "chave"
            },
        )
    if manifestacao is None or manifestacao.cstat not in CSTAT_REGISTRADO:
        return ProvaEventoRecebidoOut()
    return ProvaEventoRecebidoOut(
        cStat=manifestacao.cstat,
        xMotivo=manifestacao.motivo,
        nProt=manifestacao.protocolo,
        tpEvento=manifestacao.tipo_evento,
        nSeqEvento=str(manifestacao.sequencia),
        chave=manifestacao.chave,
        tpAmb=manifestacao.ambiente,
    )


def _recusou(operacao: str, exc: ErroSefazDefinitivo) -> ErroDeCliente:
    """Recusa definitiva do autorizador (SOAP Fault): não retentável, com o código do Fault em `motivo`.

    Não há `cStat` num Fault, e o texto dele não chega aqui (`ErroSefazDefinitivo` só leva o código).
    """
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_RECUSOU,
        detalhe=f"{operacao}: o autorizador recusou o pedido (SOAP Fault)",
        motivo=str(exc),
    )


def _resposta_binaria(conteudo: bytes, media: str, if_none_match: str | None) -> Response:
    resumo = hashlib.sha256(conteudo).hexdigest()
    cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
    if if_none_match == cabecalhos["ETag"]:
        return Response(status_code=304, headers=cabecalhos)
    return Response(content=conteudo, media_type=media, headers=cabecalhos)


# ---------------------------------------------------------------------------------------------------------------
# Rotas (`/controle` antes de `/{chave}`: senão a palavra seria lida como chave)
# ---------------------------------------------------------------------------------------------------------------


@router.post(
    "/sincronizar",
    response_model=SincronizacaoRecebidosOut,
    summary="Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio",
)
async def sincronizar(
    pedido: SincronizarRecebidosIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    relogio: Annotated[datetime, Depends(agora)],
    depois: Annotated[Callable[[], datetime], Depends(relogio_da_resposta)],
) -> SincronizacaoRecebidosOut:
    do_modelo = _modelo_com_motor(pedido.modelo)
    motor = _motor_da_chamada(do_modelo, pedido)
    if pedido.ambiente == "producao":
        _exigir_producao(tenant, pedido.modelo)
    codigo = tp_amb_do_contrato_v2(pedido.ambiente)
    interessado = await _interessado(sessao, tenant, cnpj=pedido.interessado, motor=motor)
    url = await _url(sessao, do_modelo, ambiente=codigo)
    escopo = Escopo(tenant_id=tenant.id, cnpj=interessado, ambiente=codigo, modelo=motor.documento)
    if isinstance(transporte, TransporteDoTenant):
        await transporte.conferir_validade()
    try:
        resumo = await distribuicao.sincronizar(
            sessao,
            escopo,
            motor=motor,
            url=url,
            cliente=ClienteSefaz(transporte),
            agora=relogio,
            nsu=pedido.nsu,
            relogio=depois,
            # O A1 só é aberto (e o uso gravado) quando a consulta vai sair; o que não abre não gasta a cota.
            abrir=transporte.abrir if isinstance(transporte, TransporteDoTenant) else None,
        )
    except distribuicao.EmEspera as exc:
        await distribuicao.anotar_recusa(sessao, escopo, exc)
        raise recusa_da_espera(exc, agora=relogio) from exc
    except ErroSefazDefinitivo as exc:
        raise _recusou("distribuição DF-e", exc) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"distribuição DF-e: {exc}",
            pode_ter_sido_processada=False,
        ) from exc
    except distribuicao.RetornoForaDoLeiaute as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta fora do leiaute, nada gravado; {distribuicao.ESPERE_ANTES_DE_REPETIR}: {exc}",
            retry_after=distribuicao.ESPERA_DO_LOTE_RECUSADO_S,
            pode_ter_sido_processada=False,
        ) from exc
    except distribuicao.LoteIncoerente as exc:
        raise ErroDeCliente(
            CodigoErro.LOTE_DFE_INCONSISTENTE,
            detalhe=f"{exc}; {distribuicao.ESPERE_ANTES_DE_REPETIR}",
        ) from exc
    await sessao.commit()
    return SincronizacaoRecebidosOut(
        modelo=motor.documento,
        ambiente=pedido.ambiente,
        interessado=mascarar(interessado),
        modo="consNSU" if resumo.modo == "consNSU" else "distNSU",
        cstat=resumo.cstat,
        motivo=resumo.motivo,
        ultimo_nsu=resumo.ultimo_nsu,
        max_nsu=resumo.max_nsu,
        nsus_gravados=resumo.gravados,
        nsus_repetidos=resumo.repetidos,
        nsus_recusados=list(resumo.recusados),
        documentos_novos=resumo.documentos_novos,
        documentos_atualizados=resumo.documentos_atualizados,
        lacunas=list(resumo.lacunas),
        proxima_consulta_em=resumo.proxima_consulta_em,
        motivo_espera=_motivo(resumo.motivo_espera),
        deve_continuar=resumo.deve_continuar,
        ultimo_nsu_do_an=resumo.ultimo_nsu_do_an,
        intervalos_pulados=intervalos.saida(list(resumo.intervalos_pulados)),
    )


class ConfigurarDistribuicaoIn(Estrito):
    modelo: ModeloV2 = ModeloV2.NFE
    ambiente: AmbienteV2 = "homologacao"
    interessado: CnpjOuCpf | None = Field(
        default=None, description="como em `/v2/recebidos/sincronizar`"
    )
    nsu_inicial: str = Field(
        pattern=r"^0*[1-9][0-9]*$",
        max_length=15,
        description=(
            "último NSU que o sistema anterior já recebeu: a distribuição contínua parte dele. É declaração do "
            "cliente. Se estiver acima do que o AN tem, a negativa aparece em `nsu_inicial_negado`; um número acima do "
            "real que o AN nunca chegue a negar (a fila passou dele antes da primeira consulta) não é detectável, e os "
            "documentos até ele não vêm pela distribuição"
        ),
    )


@router.post(
    "/configurar",
    response_model=ControleRecebidosOut,
    summary="Informa o último NSU que o interessado já recebeu em outro sistema",
)
async def configurar(
    pedido: ConfigurarDistribuicaoIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    relogio: Annotated[datetime, Depends(agora)],
) -> ControleRecebidosOut:
    motor = _modelo_com_motor(pedido.modelo)
    if pedido.ambiente == "producao":
        _exigir_producao(tenant, pedido.modelo)
    codigo = tp_amb_do_contrato_v2(pedido.ambiente)
    interessado = await _interessado(sessao, tenant, cnpj=pedido.interessado, motor=motor)
    escopo = Escopo(tenant_id=tenant.id, cnpj=interessado, ambiente=codigo, modelo=motor.documento)
    await travar(sessao, tenant.id, f"dfe:{escopo.modelo}:{escopo.cnpj}:{escopo.ambiente}")
    estado = await distribuicao.controle_ou_novo(sessao, escopo)
    anterior = estado.ultimo_nsu
    # Declaração corrigível até o primeiro documento da fila; depois, o cursor é o que o AN entregou.
    if not distribuicao.pode_declarar(estado):
        raise ErroDeCliente(
            CodigoErro.DISTRIBUICAO_JA_CONFIGURADA,
            detalhe=(
                f"a distribuição deste interessado já está no NSU {anterior} e não volta: busque um NSU anterior "
                "com `nsu` em /v2/recebidos/sincronizar"
            ),
        )
    distribuicao.declarar(estado, pedido.nsu_inicial.zfill(15), instante=relogio)
    await auditoria.registrar(
        sessao,
        acao="configurar_nsu_inicial",
        recurso_tipo="distribuicao_dfe",
        recurso_id=mascarar(interessado),
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="configurado",
        detalhe={
            "modelo": motor.documento,
            "ambiente": codigo,
            "numero": estado.ultimo_nsu,
            "motivo": f"anterior {anterior}",
        },
    )
    await sessao.commit()
    await sessao.refresh(estado)
    return await _controle_out(sessao, estado, relogio=relogio, pode_ver_esperas=True)


async def _controle_out(
    sessao: AsyncSession,
    controle: DistribuicaoDfeControle,
    *,
    relogio: datetime,
    pode_ver_esperas: bool,
) -> ControleRecebidosOut:
    quem = Interessado(controle.documento, controle.cnpj, controle.ambiente)
    esperas = await uso_do_an.esperas(sessao, quem, agora=relogio) if pode_ver_esperas else []
    return ControleRecebidosOut(
        interessado=mascarar(controle.cnpj),
        ambiente=_nome_ambiente(controle.ambiente),
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
        lacunas=list(controle.lacunas),
        proxima_consulta_em=controle.proxima_consulta_em,
        motivo_espera=_motivo(controle.motivo_espera),
        ultimo_cstat=controle.ultimo_cstat,
        completo=await _completo(sessao, controle),
        ultima_consulta_em=controle.an_respondeu_em,
        nsu_inicial_negado=_negativa(controle),
        barrado_desde=controle.barrado_desde,
        barrado_motivo=controle.barrado_motivo,
        intervalos_pulados=intervalos.saida(controle.intervalos_pulados),
        esperas=[EsperaOut.model_validate({"motivo": e.motivo, "ate": e.ate}) for e in esperas],
    )


def _do_certificado(registro: TenantCertificate | None, interessado: str, agora_: datetime) -> bool:
    """O A1 ativo e válido do tenant alcança o interessado: CNPJ da mesma base no e-CNPJ, o próprio CPF no e-CPF."""
    if registro is None or (registro.valido_ate is not None and registro.valido_ate <= agora_):
        return False
    if not registro.cnpj:
        # Só o titular: outro CPF mostraria a quem não tem o certificado dele que alguém o consulta.
        return len(interessado) == 11 and interessado == _cpf_do_certificado(registro)
    # Um CPF com as oito primeiras posições iguais à base não é do certificado: o tipo é conferido antes.
    return len(interessado) == 14 and mesma_raiz(interessado, normalizar_cnpj(registro.cnpj))


def _motivo(valor: str | None) -> Literal["sem_documentos", "consumo_indevido"] | None:
    if valor == distribuicao.CONSUMO_INDEVIDO:
        return "consumo_indevido"
    if valor == distribuicao.SEM_DOCUMENTOS:
        return "sem_documentos"
    return None


@router.get(
    "",
    response_model=ListaRecebidosOut,
    summary="Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas",
)
async def listar(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    modelo: Annotated[ModeloV2, Query()] = ModeloV2.NFE,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limite: Annotated[int, Query(ge=1, le=LIMITE_MAXIMO)] = LIMITE_PADRAO,
    ambiente: Annotated[AmbienteV2 | None, Query()] = None,
    interessado: Annotated[CnpjOuCpf | None, Query()] = None,
    emitente: Annotated[CnpjOuCpf | None, Query(description="CNPJ ou CPF")] = None,
    situacao: Annotated[Situacao | None, Query()] = None,
    manifestacao: Annotated[
        Manifestacao | Literal["nenhuma"] | None,
        Query(description="`nenhuma` = ainda sem manifestação"),
    ] = None,
    tipo: Annotated[TipoConteudo | None, Query()] = None,
    emitido_de: Annotated[AwareDatetime | None, Query(description="emissão a partir de")] = None,
    emitido_ate: Annotated[AwareDatetime | None, Query(description="emissão até")] = None,
) -> ListaRecebidosOut:
    escolhido = _modelo_com_motor(modelo).documento
    try:
        depois_de = None if cursor is None else repositorio.decodificar_cursor(cursor)
    except CursorInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    codigo = _codigo(ambiente)
    linhas = await repositorio.listar(
        sessao,
        tenant.id,
        modelo=escolhido,
        filtros=Filtros(
            ambiente=codigo,
            interessado=interessado,
            emitente=emitente,
            situacao=situacao,
            manifestacao=SEM_MANIFESTACAO if manifestacao == "nenhuma" else manifestacao,
            tipo=tipo,
            emitido_de=emitido_de,
            emitido_ate=emitido_ate,
        ),
        depois_de=depois_de,
        limite=limite + 1,
    )
    pagina = linhas[:limite]
    duvidosas = await incertas(sessao, pagina)
    controles = await repositorio.controles(
        sessao,
        tenant.id,
        documento=escolhido,
        ambiente=codigo,
        interessado=interessado,
    )
    return ListaRecebidosOut(
        itens=[_saida(linha, incerta=linha.id in duvidosas) for linha in pagina],
        proximo_cursor=repositorio.codificar_cursor(pagina[-1]) if len(linhas) > limite else None,
        lacunas=[
            LacunaRecebidoOut(
                interessado=mascarar(controle.cnpj),
                ambiente=_nome_ambiente(controle.ambiente),
                nsu=nsu,
            )
            for controle in controles
            for nsu in controle.lacunas
        ],
        # Sem controle nenhum (nunca sincronizou) nada prova a lista: `all([])` seria verdadeiro por vacuidade.
        completo=bool(controles)
        and all([await _completo(sessao, controle) for controle in controles]),
    )


@router.get(
    "/controle",
    response_model=ControlesRecebidosOut,
    summary="Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente",
)
async def controle(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    relogio: Annotated[datetime, Depends(agora)],
    modelo: Annotated[ModeloV2, Query()] = ModeloV2.NFE,
    ambiente: Annotated[AmbienteV2 | None, Query()] = None,
    interessado: Annotated[CnpjOuCpf | None, Query()] = None,
) -> ControlesRecebidosOut:
    """`completo` só é verdadeiro com prova do AN e sem consulta posterior do mesmo CNPJ.

    Limitação atual: a sequência de NSU é por tenant, e o Ambiente Nacional a controla por CNPJ. Com dois tenants no
    mesmo CNPJ, um deles pode não receber nada pela distribuição; o que o controle faz é não escondê-lo.
    """
    controles = await repositorio.controles(
        sessao,
        tenant.id,
        documento=_modelo_com_motor(modelo).documento,
        ambiente=_codigo(ambiente),
        interessado=interessado,
    )
    registro: TenantCertificate | None
    try:
        registro = await certificados.ativo(sessao, tenant.id)
    except certificados.CertificadoAmbiguo:
        # O certificado só autoriza ver as esperas do interessado; o cursor guardado é do tenant.
        registro = None
    saida = [
        await _controle_out(
            sessao,
            item,
            relogio=relogio,
            pode_ver_esperas=_do_certificado(registro, item.cnpj, relogio),
        )
        for item in controles
    ]
    # Sem linha própria o tenant também precisa saber por que está barrado: o CNPJ do certificado dele, nos ambientes
    # pedidos, entra quando há espera.
    titular = interessado or normalizar_cnpj(registro.cnpj if registro else None)
    if titular and _do_certificado(registro, titular, relogio):
        documento = _modelo_com_motor(modelo).documento
        for codigo in (_codigo(ambiente),) if ambiente else ("1", "2"):
            if any(c.cnpj == titular and c.ambiente == codigo for c in controles):
                continue
            vazio = DistribuicaoDfeControle(
                documento=documento,
                cnpj=titular,
                ambiente=codigo,
                ultimo_nsu=NSU_ZERO,
                max_nsu=NSU_ZERO,
                lacunas=[],
                intervalos_pulados=[],
            )
            item = await _controle_out(sessao, vazio, relogio=relogio, pode_ver_esperas=True)
            if item.esperas:
                saida.append(item)
    return ControlesRecebidosOut(controles=saida)


ChaveRecebida = Annotated[
    ChaveDeAcesso, Path(description="chave de acesso (44 posições; CNPJ alfanumérico aceito)")
]
AmbienteDaChave = Annotated[
    AmbienteV2 | None, Query(description="obrigatório só se a chave veio em mais de um ambiente")
]
InteressadoDaChave = Annotated[
    CnpjOuCpf | None,
    Query(description="obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF)"),
]


@router.get(
    "/{chave}",
    response_model=RecebidoDetalheOut,
    summary="Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave",
)
async def detalhar(
    chave: ChaveRecebida,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> RecebidoDetalheOut:
    linha = await _linha(sessao, tenant, chave, ambiente=ambiente, interessado=interessado)
    eventos = await repositorio.eventos_da_chave(sessao, linha)
    return RecebidoDetalheOut.model_validate(
        {
            **_campos(linha, incerta=bool(await incertas(sessao, [linha]))),
            "eventos": [
                EventoRecebidoOut(
                    nsu=nsu,
                    tipo_evento=evento.tipo_evento,
                    descricao=evento.descricao,
                    sequencia=evento.sequencia,
                    autor=evento.autor_documento,
                    ocorrido_em=evento.ocorrido_em,
                    protocolo=evento.protocolo,
                    registrado=evento.registrado,
                )
                for nsu, evento in eventos
            ],
        }
    )


@router.get(
    "/{chave}/xml",
    summary="XML completo (nfeProc, mdfeProc, cteProc, cteSimpProc, cteOSProc) recebido, com ETag e X-Sha256; "
    "só resumo é 409",
    response_class=Response,
    responses={
        200: {"content": {"application/xml": {}}, "description": "o XML como veio no docZip"},
        304: {"description": "If-None-Match igual ao ETag: o XML não mudou"},
        409: {"description": "Só o resumo chegou: manifeste ciência e sincronize de novo"},
    },
)
async def xml_recebido(
    chave: ChaveRecebida,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> Response:
    linha = await _linha(sessao, tenant, chave, ambiente=ambiente, interessado=interessado)
    return _resposta_binaria(_xml_completo(linha).encode("utf-8"), "application/xml", if_none_match)


@router.get(
    "/{chave}/pdf",
    summary="DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 "
    "(nunca PDF em branco)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Só o resumo chegou: manifeste ciência e sincronize de novo"},
    },
)
async def pdf_recebido(
    chave: ChaveRecebida,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
    formato: Annotated[
        Literal["a4", "simplificado"],
        Query(description="simplificado = DANFE simplificado, só NF-e"),
    ] = "a4",
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> Response:
    linha = await _linha(sessao, tenant, chave, ambiente=ambiente, interessado=interessado)
    xml = _xml_completo(linha)
    if formato == "simplificado" and linha.modelo != repositorio.MODELO_NFE:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"o formato simplificado é do DANFE da NF-e; o {linha.modelo} só tem a4",
        )
    registrar_representacoes()
    documento, representacao = (
        _representacao(linha) if formato == "a4" else (linha.modelo, "danfe_simplificado")
    )
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            documento,
            xml.encode("utf-8"),
            formato=representacao,
            simulacao=await simulacao_do_recebido(sessao, linha),
            situacao=await situacao_do_recebido(sessao, linha),
            logo=await logo_do_emitente(sessao, linha.tenant_id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return _resposta_binaria(pdf, "application/pdf", if_none_match)


@router.post(
    "/{chave}/manifestacao",
    response_model=ManifestacaoRecebidoOut,
    summary="Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, "
    "não realizada)",
    description=(
        "Até 2 eventos de cada tipo por NF-e, e vale a última conclusiva. Repetir a que vale não envia nada. Repetir uma "
        "que tem outra depois dela envia de novo e gasta a segunda sequência do tipo, mesmo que a outra esteja sem "
        "resposta e nunca tenha chegado: só assim a pedida volta a ser a mais recente."
    ),
)
async def manifestar(
    chave: ChaveRecebida,
    pedido: ManifestacaoRecebidoIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    relogio: Annotated[datetime, Depends(agora)],
    ambiente: AmbienteDaChave = None,
    interessado: InteressadoDaChave = None,
) -> ManifestacaoRecebidoOut:
    linha = await _linha(sessao, tenant, chave, ambiente=ambiente, interessado=interessado)
    if linha.modelo != repositorio.MODELO_NFE:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=(
                f"manifestação do destinatário é evento da NF-e; o {linha.modelo} recebido não tem "
                f"({SEM_MANIFESTACAO_NO_MODELO[linha.modelo]})"
            ),
        )
    if ambiente_fiscal(linha.ambiente) is AmbienteFiscal.PRODUCAO:
        _exigir_producao(tenant, ModeloV2.NFE)
    certificado = await certificado_do_interessado(
        sessao, tenant, linha, evento="o evento de manifestação"
    )
    url = await _url_evento_an(sessao, ambiente=linha.ambiente)
    try:
        manifestada, ja_estava = await manifestar_recebido(
            sessao,
            linha,
            tipo=pedido.tipo,
            justificativa=pedido.justificativa,
            url=url,
            certificado=certificado,
            transporte=transporte,
            quando=relogio,
            ator=tenant.api_key_prefix,
            nova_sequencia=pedido.registrar_nova_sequencia,
        )
    except ErroManifestacaoCnpjAlfa as exc:
        raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc
    except ErroManifestacao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    except ManifestacaoRecusada as exc:
        raise ErroDeCliente(
            CodigoErro.MANIFESTACAO_RECUSADA,
            detalhe=f"o Ambiente Nacional recusou a manifestação: {exc.cstat} {exc.motivo or ''}".strip(),
            cstat=exc.cstat,
            motivo=exc.motivo,
            orientacao=orientacao_da_recusa(exc.cstat),
        ) from exc
    except ErroSefazDefinitivo as exc:
        # O SOAP Fault não prova que a manifestação ficou de fora: a tentativa fica sem resposta, como na queda.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "manifestação: o Ambiente Nacional respondeu SOAP Fault, que não prova que ela ficou de fora; "
                "repita a mesma manifestação, que sai na mesma sequência (se já estiver registrada, a resposta é 573)"
            ),
            motivo=str(exc),
            pode_ter_sido_processada=True,
            proxima_acao="repita o mesmo pedido, com a mesma justificativa",
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"manifestação: {exc}; repita o mesmo pedido, que sai na mesma sequência",
            pode_ter_sido_processada=True,
            proxima_acao="repita o mesmo pedido, com a mesma justificativa",
        ) from exc
    return ManifestacaoRecebidoOut(
        chave=linha.chave,
        tipo=pedido.tipo,
        tipo_evento=manifestada.tipo_evento,
        descricao=DESCRICOES[manifestada.tipo_evento],
        sequencia=manifestada.sequencia,
        cstat=manifestada.cstat or "",
        motivo=manifestada.motivo,
        protocolo=manifestada.protocolo,
        registrada_em=registrada_em(manifestada),
        ja_estava_registrada=ja_estava,
        estado="registrado" if manifestada.cstat in CSTAT_REGISTRADO else "situacao_incerta",
        proxima_acao=proxima_acao(manifestada),
        nova_sequencia_declarada=manifestada.sequencia_declarada,
        prova_evento=prova_do_evento(manifestada.proc_evento, manifestacao=manifestada),
        documento=_saida(linha, incerta=bool(await incertas(sessao, [linha]))),
    )


__all__ = ["agora", "centavos", "obter_transporte", "prova_do_evento", "router"]
