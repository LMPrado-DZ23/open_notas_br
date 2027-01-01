"""Operações do Integra Contador com o banco: credencial, procuração, procurador, idempotência, prova e reconciliação.

Ciclo de uma escrita (`/Declarar` ou `/Emitir`), ADR 0042 item 5, o mesmo para todo serviço:

1. **sob trava** da chave de idempotência e do par (contribuinte, período) do grupo do serviço: chave repetida com
   o mesmo corpo devolve a operação gravada; com outro corpo é `IDEMPOTENCIA_CONFLITO`; operação sem desfecho do
   mesmo contribuinte, período e grupo é `INTEGRA_CONTADOR_OPERACAO_EM_ABERTO`. A linha nasce `enviando` e é
   commitada **antes** de qualquer chamada;
2. leitura do que a Receita já tem (`Reconciliacao.indice`): fica em `antes` e é o que permite, depois, reconhecer
   o número que esta operação criou;
3. o envio. O desfecho é gravado relendo a linha **com trava** (`reler_linha_com_trava`): se a reconciliação já
   decidiu enquanto a resposta viajava, o que ela gravou fica. Recusa → `recusada`; não saiu → `nao_enviada`
   (repetir a mesma chave envia de novo); resposta perdida → `indeterminada`;
4. `indeterminada` só sai pela **consulta** (`reconciliar`): número novo no índice = concluída, com a prova lida
   da Receita. Sem número novo a operação continua aberta, e só a decisão explícita de quem opera a libera;
5. `enviando` cujo processo caiu: passado `PRAZO_ENVIANDO` sem mudança (muito além da chamada mais longa
   possível), a reconciliação a declara `indeterminada` — com trilha — e segue a regra 4. Antes do prazo nada a
   libera, porque pode ser a chamada original em andamento.

Antes de qualquer chamada em nome de terceiro: o termo do procurador (quando o autor não é o contratante) e a
procuração no e-CAC pelo `OBTERPROCURACAO41` (quando o autor não é o contribuinte), porque o 403 é cobrado.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Final, Literal

import httpx
from lxml import etree
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.modelos_producao import MODELO_INTEGRA_CONTADOR
from app.core.rede_real import exigir_rede_real
from app.core.transmissao import exigir_producao_habilitada
from app.core.vault import ErroDeCriptografia, obter_cofre
from app.core.xml_seguro import ler_xml_externo
from app.db.documento_travado import reler_linha_com_trava
from app.db.models.enums import AmbienteFiscal
from app.db.models.integra_contador import (
    CredencialIntegraContador,
    OperacaoIntegraContador,
    ProcuradorIntegraContador,
)
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.integra_contador import catalogo, pgdasd
from app.integra_contador.cliente import (
    ESPERA_BASE_S,
    TENTATIVAS_LEITURA,
    TIPO_CNPJ,
    ClienteIntegraContador,
    Credencial,
    ErroIntegra,
    Identificacao,
    Inacessivel,
    LimiteExcedido,
    RecusaDefinitiva,
    Resposta,
    ResultadoIndeterminado,
)
from app.integra_contador.consumo import MedidorDoTenant
from app.integra_contador.simulador import SimuladorIntegraContador
from app.nfe.transporte_tenant import certificado_para_conexao, contexto_tls

Ambiente = Literal["simulacao", "producao"]
#: Slug em `tenant.producao_modelos` que habilita chamada ao Integra Contador real.
MODELO_PRODUCAO: Final = MODELO_INTEGRA_CONTADOR
OPERACAO_CERTIFICADO: Final = "integra_contador"
ABERTAS: Final = ("enviando", "indeterminada")
#: Mensagens do PGDAS-D que dizem "não há declaração no período" (`MSG_ISN_005` e `MSG_ISN_027`).
SEM_DECLARACAO: Final = ("MSG_ISN_005", "MSG_ISN_027")
#: Pior caso de uma escrita depois que a linha deixa o último `updated_at` antes do envio: autenticação e
#: renovação (2), preflight e índice com as tentativas de leitura, e o envio repetido uma vez pelo 401; cada
#: pedido pode gastar o teto de 30 s em cada fase do timeout do httpx (conexão, escrita, leitura e pool).
PEDIDOS_POR_ESCRITA: Final = 2 + 2 * TENTATIVAS_LEITURA + 2
PIOR_CASO_ESCRITA_S: Final = (
    PEDIDOS_POR_ESCRITA * 4 * catalogo.TIMEOUT_S
    + sum(ESPERA_BASE_S * 2**i for i in range(TENTATIVAS_LEITURA)) * 2
)
#: Prazo para declarar `enviando` como processo caído: quatro vezes o pior caso.
PRAZO_ENVIANDO: Final = timedelta(seconds=4 * PIOR_CASO_ESCRITA_S)
#: Validade da procuração confirmada pelo `OBTERPROCURACAO41` em memória: política do motor (a procuração pode
#: ser revogada no e-CAC a qualquer momento; a fonte não fixa prazo de cache).
VALIDADE_PROCURACAO_S: Final = 3600.0


def aad(tenant_id: uuid.UUID, contratante: str) -> bytes:
    return f"integra-contador:{tenant_id}:{contratante}".encode()


def aad_procurador(tenant_id: uuid.UUID, procurador: str) -> bytes:
    return f"integra-contador-procurador:{tenant_id}:{procurador}".encode()


def selar_credencial(
    settings: Settings, tenant_id: uuid.UUID, contratante: str, chave: str, segredo: str
) -> bytes:
    conteudo = json.dumps({"consumer_key": chave, "consumer_secret": segredo}).encode()
    return obter_cofre(settings).selar(conteudo, aad=aad(tenant_id, contratante))


async def credencial_do_tenant(db: AsyncSession, tenant: Tenant, settings: Settings) -> Credencial:
    registro = await db.scalar(
        select(CredencialIntegraContador).where(CredencialIntegraContador.tenant_id == tenant.id)
    )
    if registro is None:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_AUSENTE)
    try:
        aberto = json.loads(
            obter_cofre(settings).abrir(
                registro.credencial_selada, aad=aad(tenant.id, registro.contratante_cnpj)
            )
        )
    except ErroDeCriptografia as exc:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL) from exc
    return Credencial(registro.contratante_cnpj, aberto["consumer_key"], aberto["consumer_secret"])


# -- transporte ---------------------------------------------------------------------------------------------------

FabricaTransporte = Callable[
    [AsyncSession, Tenant, Credencial, Settings], Awaitable[httpx.AsyncBaseTransport]
]

#: Um simulador por tenant e credencial, vivo enquanto o processo viver (é estado de teste, não de produção).
_SIMULADORES: dict[tuple[uuid.UUID, str], SimuladorIntegraContador] = {}


def simulador_do_tenant(tenant_id: uuid.UUID, credencial: Credencial) -> SimuladorIntegraContador:
    """No `ambiente=simulacao` o contratante tem procuração de todo contribuinte (no real, D36)."""
    chave = (tenant_id, credencial.chave_do_cache())
    if chave not in _SIMULADORES:
        _SIMULADORES[chave] = SimuladorIntegraContador(
            consumer_key=credencial.consumer_key,
            consumer_secret=credencial.consumer_secret,
            contratante=credencial.contratante,
            procuracao_universal=True,
        )
    return _SIMULADORES[chave]


async def transporte_real(
    db: AsyncSession, tenant: Tenant, credencial: Credencial, settings: Settings
) -> httpx.AsyncBaseTransport:
    """Transporte com o e-CNPJ do contratante em mTLS (guia rápido: o mesmo certificado da contratação).

    O CNPJ do certificado tem de ser o do contratante: o gerenciador recusa a diferença (`ICGERENCIADOR-016`) e o
    403 é cobrado, então a conferência é aqui, antes de abrir conexão.
    """
    exigir_rede_real("Integra Contador (Serpro)")
    certificado = await certificado_para_conexao(
        db, tenant.id, operacao=OPERACAO_CERTIFICADO, ambiente="producao", settings=settings
    )
    if certificado.cnpj != credencial.contratante:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE)
    return httpx.AsyncHTTPTransport(verify=contexto_tls(certificado))


def exigir_ambiente(ambiente: Ambiente, tenant: Tenant, settings: Settings) -> None:
    if ambiente == "simulacao":
        if settings.is_production or not settings.simulacao_fiscal_habilitada:
            raise ErroDeCliente(CodigoErro.SIMULACAO_FISCAL_DESABILITADA)
        return
    exigir_producao_habilitada(tenant, modelo=MODELO_PRODUCAO, ambiente=AmbienteFiscal.PRODUCAO)


async def cliente_para(
    db: AsyncSession,
    tenant: Tenant,
    ambiente: Ambiente,
    settings: Settings,
    fabrica: FabricaTransporte,
    medidor: MedidorDoTenant | None = None,
) -> ClienteIntegraContador:
    """Cliente do tenant no ambiente pedido. Recusa sem credencial, sem habilitação ou sem simulação permitida.

    Em produção cada pedido passa pelo `medidor` (teto e orçamento do dono, D37); o simulador não cobra.
    """
    exigir_ambiente(ambiente, tenant, settings)
    credencial = await credencial_do_tenant(db, tenant, settings)
    if ambiente == "simulacao":
        simulador = simulador_do_tenant(tenant.id, credencial)
        return ClienteIntegraContador(
            credencial, transporte=simulador.transporte(), cache=simulador.cache
        )
    transporte = await fabrica(db, tenant, credencial, settings)
    return ClienteIntegraContador(
        credencial,
        transporte=transporte,
        medidor=medidor or MedidorDoTenant(tenant.id, obter_sessionmaker()),
    )


# -- erros ----------------------------------------------------------------------------------------------------


def _mensagens(erro: ErroIntegra) -> list[dict[str, str]]:
    return [{"codigo": m.codigo, "texto": m.texto} for m in erro.mensagens]


def erro_de_cliente(erro: ErroIntegra, **extras: Any) -> ErroDeCliente:
    return ErroDeCliente(
        erro.codigo,
        detalhe=erro.detalhe,
        http_status_serpro=erro.http_status,
        mensagens=_mensagens(erro),
        **extras,
    )


# -- procurador (Autentica Procurador) ---------------------------------------------------------------------------


def validar_termo(xml_base64: str) -> None:
    """O termo vai como veio (o motor não assina nem altera), mas só se for o que o serviço aceita: base64 de um
    XML com raiz `termoDeAutorizacao` (mensagens `EntradaIncorreta-AUTENTICAPROCURADOR-019` e `-020`)."""
    try:
        bruto = base64.b64decode(xml_base64, validate=True)
        raiz = ler_xml_externo(bruto)
    except (ValueError, etree.XMLSyntaxError) as exc:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_TERMO_INVALIDO) from exc
    if raiz.tag.rsplit("}", 1)[-1] != "termoDeAutorizacao":
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_TERMO_INVALIDO)


def _sem_validade(resposta: Resposta, motivo: str) -> Inacessivel:
    return Inacessivel(
        CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
        f"AUTENTICAPROCURADOR.ENVIOXMLASSINADO81: {motivo}",
        http_status=resposta.http_status,
    )


def _validade(valor: Any, *, rfc7231: bool) -> datetime | None:
    """Validade como `datetime` com fuso, ou `None` se ausente ou ilegível. A página do 200 mostra
    `yyyy-MM-dd'T'HH:mm:ss` sem fuso (horário de Brasília) e a do 304, `Sat, 15 Oct 2022 00:00:01 GMT` (RFC 7231):
    sem fuso marca Brasília; com fuso converte."""
    if not valor:
        return None
    try:
        data = parsedate_to_datetime(str(valor)) if rfc7231 else datetime.fromisoformat(str(valor))
    except (TypeError, ValueError):
        return None
    return data.replace(tzinfo=FUSO_BRASILIA) if data.tzinfo is None else data.astimezone(UTC)


def _token_do_termo(resposta: Resposta) -> tuple[str, datetime]:
    """Token e validade: no 200, `dados` (`data_hora_expiracao`); no 304, os cabeçalhos `etag`
    (`"autenticar_procurador_token:<token>"`) e `expires` — página `cache`. Resposta sem token ou sem validade legível
    é `Inacessivel` do catálogo, nunca erro de conversão."""
    if resposta.http_status == 304:
        etag = resposta.cabecalhos.get("etag", "").strip('"')
        token = etag.split(":", 1)[1] if ":" in etag else ""
        expira = _validade(resposta.cabecalhos.get("expires"), rfc7231=True)
    else:
        dados = resposta.dados if isinstance(resposta.dados, dict) else {}
        token = str(dados.get("autenticar_procurador_token") or "")
        expira = _validade(dados.get("data_hora_expiracao"), rfc7231=False)
    if not token:
        raise _sem_validade(resposta, "resposta sem o token do procurador")
    if expira is None:
        raise _sem_validade(resposta, "resposta sem validade legível do token do procurador")
    return token, expira


async def autenticar_procurador(
    db: AsyncSession,
    tenant: Tenant,
    settings: Settings,
    cliente: ClienteIntegraContador,
    *,
    procurador: Identificacao,
    contribuinte: Identificacao,
    xml_base64: str,
    antes_de_gravar: Callable[[], Awaitable[object]],
) -> ProcuradorIntegraContador:
    """Envia o termo assinado pelo procurador e guarda o token selado até a validade que o Serpro informar.

    `antes_de_gravar` roda depois da rede: é onde a rota reconfere a credencial.
    """
    validar_termo(xml_base64)
    try:
        resposta = await cliente.chamar(
            catalogo.ENVIAR_TERMO_PROCURADOR,
            contribuinte=contribuinte,
            autor=procurador,
            dados={"xml": xml_base64},
        )
        token, expira = _token_do_termo(resposta)
    except ErroIntegra as erro:
        raise erro_de_cliente(erro) from erro
    await antes_de_gravar()
    await travar(db, tenant.id, f"integra-contador:procurador:{procurador.numero}")
    registro = await db.scalar(
        select(ProcuradorIntegraContador).where(
            ProcuradorIntegraContador.tenant_id == tenant.id,
            ProcuradorIntegraContador.procurador == procurador.numero,
        )
    )
    if registro is None:
        registro = ProcuradorIntegraContador(tenant_id=tenant.id, procurador=procurador.numero)
        db.add(registro)
    registro.token_selado = obter_cofre(settings).selar(
        token.encode(), aad=aad_procurador(tenant.id, procurador.numero)
    )
    registro.expira_em = expira
    await auditoria.registrar(
        db,
        acao="integra_contador.procurador.termo",
        recurso_tipo="integra_contador_procurador",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=procurador.numero,
        resultado="autenticado" if resposta.http_status == 200 else "em_cache",
        detalhe={"motivo": f"token válido até {expira.isoformat()}"},
    )
    await db.commit()
    await db.refresh(registro)
    return registro


async def token_do_procurador(
    db: AsyncSession, tenant: Tenant, settings: Settings, procurador: str
) -> str:
    registro = await db.scalar(
        select(ProcuradorIntegraContador).where(
            ProcuradorIntegraContador.tenant_id == tenant.id,
            ProcuradorIntegraContador.procurador == procurador,
            ProcuradorIntegraContador.expira_em > datetime.now(UTC),
        )
    )
    if registro is None:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO, procurador=procurador)
    try:
        return (
            obter_cofre(settings)
            .abrir(registro.token_selado, aad=aad_procurador(tenant.id, procurador))
            .decode()
        )
    except ErroDeCriptografia as exc:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO, procurador=procurador
        ) from exc


# -- procuração no e-CAC (preflight) -----------------------------------------------------------------------------


@dataclass
class _Procuracao:
    sistemas: frozenset[str]
    vale_ate: float


#: Procurações confirmadas, por (tenant, contratante, outorgante, outorgado). Só o positivo fica: a negativa pode
#: deixar de ser verdade assim que o contribuinte outorgar no e-CAC.
_PROCURACOES: dict[tuple[uuid.UUID, str, str, str], _Procuracao] = {}


def _sistemas_vigentes(dados: Any, hoje: date) -> frozenset[str]:
    """Sistemas das procurações com `dtexpiracao` (AAAAMMDD) de hoje em diante."""
    vigentes: set[str] = set()
    for procuracao in dados if isinstance(dados, list) else []:
        expira = str(procuracao.get("dtexpiracao") or "")
        if expira >= hoje.strftime("%Y%m%d"):
            vigentes.update(str(s) for s in procuracao.get("sistemas") or [])
    return frozenset(vigentes)


@dataclass
class Chamada:
    """Uma chamada do tenant em nome de um contribuinte: confere termo e procuração antes de gastar."""

    tenant: Tenant
    cliente: ClienteIntegraContador
    contribuinte: Identificacao
    autor: Identificacao | None = None
    token_procurador: str | None = None
    relogio: Callable[[], float] = time.monotonic
    hoje: Callable[[], date] = field(
        default=lambda: datetime.now(UTC).astimezone(FUSO_BRASILIA).date()
    )

    @property
    def outorgado(self) -> Identificacao:
        return self.autor or Identificacao(self.cliente.contratante, TIPO_CNPJ)

    async def __call__(self, servico: catalogo.Servico, dados: dict[str, Any]) -> Resposta:
        await self._exigir_procuracao(servico)
        return await self.cliente.chamar(
            servico,
            contribuinte=self.contribuinte,
            dados=dados,
            autor=self.autor,
            token_procurador=self.token_procurador,
        )

    async def _exigir_procuracao(self, servico: catalogo.Servico) -> None:
        outorgado = self.outorgado
        if not servico.procuracao or outorgado.numero == self.contribuinte.numero:
            return
        chave = (
            self.tenant.id,
            self.cliente.contratante,
            self.contribuinte.numero,
            outorgado.numero,
        )
        guardada = _PROCURACOES.get(chave)
        if (
            guardada is None
            or guardada.vale_ate <= self.relogio()
            or not guardada.sistemas.intersection(servico.procuracao)
        ):
            # Guardada sem este sistema não basta para recusar: a procuração pode ter sido ampliada.
            guardada = await self._consultar(chave, outorgado)
        if not guardada.sistemas.intersection(servico.procuracao):
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE,
                f"{servico.id_sistema}.{servico.id_servico}: {outorgado.numero} não tem procuração vigente de "
                f"{self.contribuinte.numero} no e-CAC para {' ou '.join(servico.procuracao)} "
                "(conferido em PROCURACOES.OBTERPROCURACAO41 antes de enviar)",
            )

    async def _consultar(
        self, chave: tuple[uuid.UUID, str, str, str], outorgado: Identificacao
    ) -> _Procuracao:
        try:
            resposta = await self.cliente.chamar(
                catalogo.OBTER_PROCURACAO,
                contribuinte=self.contribuinte,
                autor=self.autor,
                token_procurador=self.token_procurador,
                dados={
                    "outorgante": self.contribuinte.numero,
                    "tipoOutorgante": str(self.contribuinte.tipo),
                    "outorgado": outorgado.numero,
                    "tipoOutorgado": str(outorgado.tipo),
                },
            )
            sistemas = _sistemas_vigentes(resposta.dados, self.hoje())
        except RecusaDefinitiva as erro:
            # "Não possui procuração ativa" (`Aviso-PROCURACOES-40400`) pode vir como 404.
            if not any("PROCURACOES-40400" in m.codigo for m in erro.mensagens):
                raise
            sistemas = frozenset()
        guardada = _Procuracao(sistemas, self.relogio() + VALIDADE_PROCURACAO_S)
        if sistemas:
            _PROCURACOES[chave] = guardada
        return guardada


async def chamada_para(
    db: AsyncSession,
    tenant: Tenant,
    settings: Settings,
    cliente: ClienteIntegraContador,
    contribuinte: Identificacao,
    autor: Identificacao | None = None,
) -> Chamada:
    """Chamada pronta: com procurador, só se houver termo válido (o 403 sem termo é cobrado)."""
    token = None
    if autor is not None and autor.numero != cliente.contratante:
        token = await token_do_procurador(db, tenant, settings, autor.numero)
    return Chamada(tenant, cliente, contribuinte, autor, token)


def _inesperado(onde: str, exc: Exception, *, saiu: bool) -> ErroIntegra:
    """Falha que o conector não previu (resposta do Serpro fora do formato, defeito). Só o **tipo** da exceção vai
    adiante: o texto pode trazer dado do contribuinte (CNPJ, número de documento) e não vai nem à resposta nem ao
    log. `saiu`: o pedido já foi enviado, então a escrita pode ter sido feita (indeterminada); sem envio é transitória."""
    detalhe = f"{onde}: resposta ou processamento inesperado ({type(exc).__name__})"
    if saiu:
        return ResultadoIndeterminado(CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO, detalhe)
    return Inacessivel(CodigoErro.INTEGRA_CONTADOR_INACESSIVEL, detalhe)


async def ler(chamada: Chamada, servico: catalogo.Servico, dados: dict[str, Any]) -> Resposta:
    """Pedido sem efeito na Receita (consulta, cálculo sem transmissão, relatório por protocolo): o erro do conector
    vira o do catálogo, e a resposta perdida é só falha de rede — não há o que reconciliar."""
    try:
        return await chamada(servico, dados)
    except ResultadoIndeterminado as erro:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
            detalhe=erro.detalhe,
            http_status_serpro=erro.http_status,
            mensagens=_mensagens(erro),
        ) from erro
    except ErroIntegra as erro:
        raise erro_de_cliente(erro) from erro
    except Exception as exc:
        raise erro_de_cliente(
            _inesperado(f"{servico.id_sistema}.{servico.id_servico}", exc, saiu=False)
        ) from None


# -- reconciliação por serviço ------------------------------------------------------------------------------------

Indice = dict[str, list[str]]


@dataclass(frozen=True, slots=True)
class Reconciliacao:
    """Como provar, pela consulta, o que uma escrita criou na Receita.

    `indice` lê os números que a Receita tem para o período (antes do envio e na reconciliação); `chave` é a lista
    do índice em que esta escrita aparece; `prova` lê o documento do número novo; `numero` tira o número da
    resposta de sucesso; `coluna` é onde ele fica na operação. `indice` e `prova` recebem também o `dados` do pedido
    gravado na operação, para o serviço que identifica o documento por mais que o período (a DCTFWeb, por categoria
    e processo); os demais usam `de_periodo`, que ignora o pedido.
    """

    chave: str
    coluna: Literal["numero_declaracao", "numero_das"]
    indice: Callable[[Chamada, str, dict[str, Any]], Awaitable[Indice]]
    prova: Callable[[Chamada, str, dict[str, Any]], Awaitable[Resposta]]
    numero: Callable[[Any], str | None]

    @classmethod
    def de_periodo(
        cls,
        chave: str,
        coluna: Literal["numero_declaracao", "numero_das"],
        indice: Callable[[Chamada, str], Awaitable[Indice]],
        prova: Callable[[Chamada, str], Awaitable[Resposta]],
        numero: Callable[[Any], str | None],
    ) -> Reconciliacao:
        async def por_periodo(chamada: Chamada, periodo: str, _pedido: dict[str, Any]) -> Indice:
            return await indice(chamada, periodo)

        async def prova_do_numero(
            chamada: Chamada, numero_novo: str, _pedido: dict[str, Any]
        ) -> Resposta:
            return await prova(chamada, numero_novo)

        return cls(chave, coluna, por_periodo, prova_do_numero, numero)


async def _indice_pgdasd(chamada: Chamada, periodo: str) -> Indice:
    """Declarações e DAS que a Receita já tem no período; "não há declaração" é índice vazio."""
    try:
        resposta = await chamada(catalogo.CONSULTAR_DECLARACOES, {"periodoApuracao": periodo})
    except RecusaDefinitiva as erro:
        if any(m.codigo.endswith(SEM_DECLARACAO) for m in erro.mensagens):
            return {"declaracoes": [], "das": []}
        raise
    declaracoes, das = pgdasd.numeros_do_indice(resposta.dados)
    return {"declaracoes": sorted(declaracoes), "das": sorted(das)}


async def _prova_declaracao_pgdasd(chamada: Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_DECLARACAO, {"numeroDeclaracao": numero})


async def _prova_das_pgdasd(chamada: Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_EXTRATO_DAS, {"numeroDas": numero})


def _id_declaracao(dados: Any) -> str | None:
    """`idDeclaracao` do TRANSDECLARACAO11 só na forma do `numeroDeclaracao` que a consulta aceita: 17 dígitos.

    A tabela de saída da entrega diz só "String"; o tamanho vem do exemplo dela (`00000000202104001`) e das páginas de
    consulta, que dão `numeroDeclaracao` como String (17). Fora disso não há número: a operação fica indeterminada, e
    o índice do período decide.
    """
    return pgdasd.numero_de_17(dados.get("idDeclaracao")) if isinstance(dados, dict) else None


DECLARACAO_PGDASD: Final = Reconciliacao.de_periodo(
    "declaracoes", "numero_declaracao", _indice_pgdasd, _prova_declaracao_pgdasd, _id_declaracao
)
DAS_PGDASD: Final = Reconciliacao.de_periodo(
    "das", "numero_das", _indice_pgdasd, _prova_das_pgdasd, pgdasd.numero_do_das
)

#: Serviços de escrita que travam juntos (mesmo contribuinte e período): a DAS depende da declaração do PA.
GRUPO_PGDASD: Final = tuple(
    s.id_servico for s in catalogo.SERVICOS if s.id_sistema == "PGDASD" and s.tipo.muda_estado
)


# -- escrita --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PedidoDeEscrita:
    ambiente: Ambiente
    chave: str
    hash_pedido: str
    servico: catalogo.Servico
    contribuinte: str
    periodo: str | None
    dados: dict[str, Any]
    #: Como a consulta prova o envio; `None` = o serviço não tem consulta que prove (decisão de quem opera).
    reconciliacao: Reconciliacao | None = None
    #: `idServico` que travam juntos com este (contribuinte e período); vazio = só ele.
    grupo: tuple[str, ...] = ()
    #: Só a entrega do PGDAS-D: "original" exige período sem declaração; "retificadora", com.
    tipo_declaracao: Literal["original", "retificadora"] | None = None
    confirmado: bool = False
    #: Explica, na reconciliação, por que não há consulta (só quando `reconciliacao` é `None`).
    sem_consulta: str = ""


def _agora() -> datetime:
    return datetime.now(UTC)


async def operacao_da_chave(
    db: AsyncSession, tenant: Tenant, chave: str, hash_pedido: str
) -> OperacaoIntegraContador | None:
    """Operação já registrada com esta chave; a mesma chave com outro corpo é conflito."""
    existente = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.chave_idempotencia == chave,
        )
    )
    if existente is not None and existente.hash_pedido != hash_pedido:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_CONFLITO,
            detalhe="esta `Idempotency-Key` já foi usada com outro corpo",
            operacao_id=str(existente.id),
        )
    return existente


async def _travar_e_registrar(
    db: AsyncSession, tenant: Tenant, pedido: PedidoDeEscrita, autor: str | None
) -> tuple[OperacaoIntegraContador, bool]:
    """Operação desta chave (nova ou existente) e se é para enviar agora."""
    await travar(db, tenant.id, f"integra-contador:{pedido.chave}")
    existente = await operacao_da_chave(db, tenant, pedido.chave, pedido.hash_pedido)
    if existente is not None and existente.situacao != "nao_enviada":
        return existente, False
    grupo = pedido.grupo or (pedido.servico.id_servico,)
    await travar(
        db, tenant.id, f"integra-contador:{pedido.contribuinte}:{pedido.periodo}:{grupo[0]}"
    )
    aberta = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.contribuinte == pedido.contribuinte,
            OperacaoIntegraContador.periodo_apuracao == pedido.periodo,
            OperacaoIntegraContador.id_servico.in_(grupo),
            OperacaoIntegraContador.situacao.in_(ABERTAS),
        )
    )
    if aberta is not None:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_OPERACAO_EM_ABERTO, operacao_id=str(aberta.id)
        )
    operacao = existente or OperacaoIntegraContador(
        tenant_id=tenant.id,
        chave_idempotencia=pedido.chave,
        hash_pedido=pedido.hash_pedido,
        ambiente=pedido.ambiente,
        id_servico=pedido.servico.id_servico,
        contribuinte=pedido.contribuinte,
        autor=autor,
        periodo_apuracao=pedido.periodo,
        pedido=json.loads(json.dumps(pedido.dados, default=str)),
        antes={},
    )
    # Linha de base ainda não capturada: `{}` (sem a chave do índice). Numa operação reaproveitada, a de antes não vale.
    operacao.antes = {}
    operacao.situacao = "enviando"
    if pedido.confirmado:
        operacao.confirmado_por = tenant.api_key_prefix
        operacao.confirmado_em = _agora()
    db.add(operacao)
    await auditoria.registrar(
        db,
        acao=f"integra_contador.{pedido.servico.id_servico.lower()}",
        recurso_tipo="integra_contador_operacao",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=pedido.chave,
        resultado="enviando",
        detalhe={"ambiente": pedido.ambiente},
    )
    await db.commit()
    return operacao, True


async def _gravar(
    db: AsyncSession,
    tenant: Tenant,
    operacao_id: uuid.UUID,
    atualizar: Callable[[OperacaoIntegraContador], None],
) -> OperacaoIntegraContador:
    """Relê com trava e só muda o que ainda está aberto: a reconciliação pode ter decidido antes."""
    linha = await reler_linha_com_trava(
        db, OperacaoIntegraContador, tenant.id, OperacaoIntegraContador.id == operacao_id
    )
    assert linha is not None  # a linha é do tenant e nunca é apagada pelo fluxo
    if linha.situacao in ABERTAS:
        atualizar(linha)
    await db.commit()
    return linha


def _desfecho(situacao: str, erro: ErroIntegra) -> Callable[[OperacaoIntegraContador], None]:
    def aplicar(linha: OperacaoIntegraContador) -> None:
        linha.situacao = situacao
        linha.codigo_erro = erro.codigo.value
        linha.http_status = erro.http_status
        linha.mensagens = _mensagens(erro)

    return aplicar


def _situacao_do_erro(erro: ErroIntegra) -> str:
    if isinstance(erro, ResultadoIndeterminado):
        return "indeterminada"
    if isinstance(erro, Inacessivel | LimiteExcedido):
        return "nao_enviada"
    return "recusada"


def _concluir(
    resposta: Resposta, reconciliacao: Reconciliacao | None
) -> Callable[[OperacaoIntegraContador], None]:
    def aplicar(linha: OperacaoIntegraContador) -> None:
        linha.situacao = "concluida"
        linha.http_status = resposta.http_status
        linha.codigo_erro = None
        linha.mensagens = [{"codigo": m.codigo, "texto": m.texto} for m in resposta.mensagens]
        linha.resposta = resposta.corpo
        linha.resposta_sha256 = resposta.corpo_sha256
        linha.concluido_em = _agora()
        if reconciliacao is not None:
            setattr(linha, reconciliacao.coluna, reconciliacao.numero(resposta.dados))

    return aplicar


def _forma(valor: Any) -> Any:
    """A estrutura do que veio, sem o conteúdo: dígito vira 9 e letra (ou dígito de outro alfabeto) vira A, em até
    40 posições."""
    if isinstance(valor, dict):
        return {chave: _forma(item) for chave, item in valor.items()}
    if isinstance(valor, list):
        return [_forma(item) for item in valor]
    if valor is None or isinstance(valor, bool):
        return valor
    texto = str(valor)
    mascara = "".join("9" if c in "0123456789" else "A" if c.isalnum() else c for c in texto[:40])
    return f"{type(valor).__name__}({len(texto)}): {mascara}"


def _aberta_com_resposta(
    resposta: Resposta, erro: ErroIntegra
) -> Callable[[OperacaoIntegraContador], None]:
    """Indeterminada com 200: guarda a forma dos `dados` e o sha256 do corpo que veio. O corpo traz PDF com dado pessoal,
    e a consulta que concluir a operação lê os documentos de novo."""

    def aplicar(linha: OperacaoIntegraContador) -> None:
        _desfecho("indeterminada", erro)(linha)
        linha.resposta = json.dumps(_forma(resposta.dados), ensure_ascii=False)
        linha.resposta_sha256 = resposta.corpo_sha256

    return aplicar


def _sem_prova_de_conclusao(
    pedido: PedidoDeEscrita, resposta: Resposta, reconciliacao: Reconciliacao | None
) -> ErroIntegra | None:
    """O 200 só conclui com a prova que a página dá: o aceite (`Servico.aceite`, MIT) e o número que a escrita cria
    (`Aviso-DASNSIMEI-1000x` vêm com HTTP 200 e sem declaração). Sem ela, indeterminada: só a consulta decide."""
    rotulo = f"{pedido.servico.id_sistema}.{pedido.servico.id_servico}"
    aceite = pedido.servico.aceite
    if aceite and not any(aceite in m.codigo for m in resposta.mensagens):
        detalhe = f"{rotulo}: 200 sem a mensagem de aceite {aceite}"
    elif reconciliacao is not None and reconciliacao.numero(resposta.dados) is None:
        detalhe = f"{rotulo}: 200 sem o número que a escrita cria"
    else:
        return None
    return ResultadoIndeterminado(
        CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
        detalhe,
        http_status=resposta.http_status,
        mensagens=resposta.mensagens,
    )


async def escrever(
    db: AsyncSession, tenant: Tenant, chamada: Chamada, pedido: PedidoDeEscrita
) -> OperacaoIntegraContador:
    """Executa (ou devolve, se já executada) a escrita da chave. Erro do Serpro sobe já como `ErroDeCliente`.

    Nada fica travado no banco durante a rede: a trava e a intenção (`enviando`, com o pedido) são commitadas antes de
    qualquer chamada, e a linha só é relida com trava depois da resposta. A linha `enviando` é a reserva: duas
    requisições com a mesma chave não chamam duas vezes (a segunda não envia e responde que há uma em andamento).
    """
    autor = chamada.autor.numero if chamada.autor is not None else None
    operacao, enviar = await _travar_e_registrar(db, tenant, pedido, autor)
    if not enviar:
        return operacao
    operacao_id = operacao.id
    rotulo = f"{pedido.servico.id_sistema}.{pedido.servico.id_servico}"
    reconciliacao = pedido.reconciliacao
    try:
        antes = (
            await reconciliacao.indice(chamada, pedido.periodo, pedido.dados)
            if reconciliacao is not None and pedido.periodo is not None
            else {}
        )
    except Exception as exc:
        erro = exc if isinstance(exc, ErroIntegra) else _inesperado(rotulo, exc, saiu=False)
        await _gravar(db, tenant, operacao_id, _desfecho("nao_enviada", erro))
        raise erro_de_cliente(erro, operacao_id=str(operacao_id)) from None
    if pedido.tipo_declaracao is not None:
        esperado = "retificadora" if antes["declaracoes"] else "original"
        if esperado != pedido.tipo_declaracao:
            recusa = RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE,
                f"o período {pedido.periodo} pede declaração {esperado}",
            )
            await _gravar(db, tenant, operacao_id, _desfecho("recusada", recusa))
            raise erro_de_cliente(recusa, operacao_id=str(operacao_id), tipo_esperado=esperado)

    def guardar_antes(linha: OperacaoIntegraContador) -> None:
        linha.antes = antes

    await _gravar(db, tenant, operacao_id, guardar_antes)
    try:
        resposta = await chamada(pedido.servico, pedido.dados)
        sem_prova = _sem_prova_de_conclusao(pedido, resposta, reconciliacao)
    except Exception as exc:
        erro = exc if isinstance(exc, ErroIntegra) else _inesperado(rotulo, exc, saiu=True)
        await _gravar(db, tenant, operacao_id, _desfecho(_situacao_do_erro(erro), erro))
        raise erro_de_cliente(erro, operacao_id=str(operacao_id)) from None
    if sem_prova is not None:
        await _gravar(db, tenant, operacao_id, _aberta_com_resposta(resposta, sem_prova))
        raise erro_de_cliente(sem_prova, operacao_id=str(operacao_id))
    return await _gravar(db, tenant, operacao_id, _concluir(resposta, reconciliacao))


async def operacao_do_tenant(
    db: AsyncSession, tenant: Tenant, operacao_id: uuid.UUID
) -> OperacaoIntegraContador:
    operacao = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.id == operacao_id,
        )
    )
    if operacao is None:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA)
    return operacao


async def _expirar_enviando(
    db: AsyncSession, tenant: Tenant, operacao: OperacaoIntegraContador
) -> OperacaoIntegraContador:
    """`enviando` parada além do prazo vira `indeterminada`, com trilha. O relógio é o do banco (`now()` contra o
    `updated_at` que o próprio banco gravou), sob a trava da linha: nenhuma escrita concorrente decide junto."""
    linha = await reler_linha_com_trava(
        db, OperacaoIntegraContador, tenant.id, OperacaoIntegraContador.id == operacao.id
    )
    assert linha is not None
    parada = await db.scalar(
        text("select now() - :desde > make_interval(secs => :prazo)"),
        {"desde": linha.updated_at, "prazo": PRAZO_ENVIANDO.total_seconds()},
    )
    if linha.situacao != "enviando" or not parada:
        await db.commit()
        return linha
    linha.situacao = "indeterminada"
    linha.codigo_erro = CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO.value
    await auditoria.registrar(
        db,
        acao="integra_contador.enviando_expirada",
        recurso_tipo="integra_contador_operacao",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=linha.chave_idempotencia,
        resultado="indeterminada",
        detalhe={
            "motivo": f"enviando sem mudança há mais de {int(PRAZO_ENVIANDO.total_seconds())} s"
        },
    )
    await db.commit()
    return linha


async def reconciliar(
    db: AsyncSession,
    tenant: Tenant,
    chamada: Chamada,
    operacao: OperacaoIntegraContador,
    reconciliacao: Reconciliacao | None,
    *,
    liberar_reenvio: bool = False,
    sem_consulta: str = "",
) -> OperacaoIntegraContador:
    """Decide a operação sem desfecho pela consulta à Receita; nunca reenvia.

    Número novo no índice do período prova o envio: a operação conclui com a prova lida da Receita. A
    **ausência** não prova o contrário — a política de timeout (`F-IC-TIMEOUT`) avisa que "pode haver persistência
    tardia de dados na RFB" e manda reenviar "apenas se for confirmado que a solicitação não foi recebida". Sem
    número novo a operação continua aberta; só `liberar_reenvio=True`, decisão explícita de quem opera e auditada,
    a passa a `nao_enviada`, e só a partir de `indeterminada`: `enviando` dentro do prazo pode ser a chamada
    original em andamento. Serviço sem consulta que prove (`reconciliacao=None`) só sai pela decisão de quem opera.
    """
    if operacao.situacao == "enviando":
        operacao = await _expirar_enviando(db, tenant, operacao)
    if operacao.situacao not in ABERTAS:
        return operacao
    prova: Resposta | None = None
    novos: list[str] = []
    if (
        reconciliacao is not None
        and operacao.periodo_apuracao is not None
        and reconciliacao.chave not in operacao.antes
    ):
        # Sem linha de base não há o que subtrair: o que a Receita já tem passaria por novo e a operação concluiria com a
        # prova de outro documento. O índice inicial é gravado antes do envio, então sem ele nada foi enviado, mas quem
        # decide o reenvio é quem opera.
        if not liberar_reenvio:
            raise ErroDeCliente(
                CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
                detalhe=(
                    "a operação não tem o índice de antes do envio: a consulta não prova nada. Confira no portal "
                    "da Receita; se nada foi enviado, libere o reenvio"
                ),
                operacao_id=str(operacao.id),
            )
    elif reconciliacao is not None and operacao.periodo_apuracao is not None:
        try:
            agora = await reconciliacao.indice(chamada, operacao.periodo_apuracao, operacao.pedido)
            novos = sorted(
                set(agora[reconciliacao.chave]) - set(operacao.antes.get(reconciliacao.chave, []))
            )
            if novos:
                prova = await reconciliacao.prova(chamada, novos[-1], operacao.pedido)
        except ErroIntegra as erro:
            raise erro_de_cliente(erro, operacao_id=str(operacao.id)) from erro
        except Exception as exc:
            raise erro_de_cliente(
                _inesperado(f"{operacao.id_servico}", exc, saiu=False), operacao_id=str(operacao.id)
            ) from None
    elif not liberar_reenvio:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
            detalhe=sem_consulta
            or "este serviço não tem consulta que prove o envio: confira no portal da Receita",
            operacao_id=str(operacao.id),
        )

    enviando: list[bool] = []

    def decidir(linha: OperacaoIntegraContador) -> None:
        if prova is None:
            if liberar_reenvio and linha.situacao == "indeterminada":
                linha.situacao = "nao_enviada"
            elif liberar_reenvio:
                enviando.append(True)
            return
        assert reconciliacao is not None
        linha.situacao = "concluida"
        linha.resposta = prova.corpo
        linha.resposta_sha256 = prova.corpo_sha256
        linha.concluido_em = _agora()
        setattr(linha, reconciliacao.coluna, novos[-1])

    resultado = await _gravar(db, tenant, operacao.id, decidir)
    if enviando:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_OPERACAO_EM_ABERTO,
            detalhe=(
                "a operação ainda está enviando (a chamada original pode estar em andamento): o reenvio não "
                f"pode ser liberado antes de {int(PRAZO_ENVIANDO.total_seconds() // 60)} minutos sem mudança"
            ),
            operacao_id=str(operacao.id),
        )
    liberada = liberar_reenvio and resultado.situacao == "nao_enviada"
    await auditoria.registrar(
        db,
        acao="integra_contador.liberar_reenvio" if liberada else "integra_contador.reconciliar",
        recurso_tipo="integra_contador_operacao",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave_idempotencia,
        resultado=resultado.situacao,
        detalhe={"motivo": "consulta" if reconciliacao is not None else "sem_consulta"},
    )
    await db.commit()
    return resultado


__all__ = [
    "GRUPO_PGDASD",
    "MODELO_PRODUCAO",
    "PRAZO_ENVIANDO",
    "Chamada",
    "PedidoDeEscrita",
    "Reconciliacao",
    "autenticar_procurador",
    "chamada_para",
    "cliente_para",
    "credencial_do_tenant",
    "escrever",
    "ler",
    "operacao_da_chave",
    "operacao_do_tenant",
    "reconciliar",
    "selar_credencial",
    "transporte_real",
]
