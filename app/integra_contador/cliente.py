"""Cliente comum do Integra Contador: autenticação, envelope, erros e repetição segura (ADR 0042, itens 1 a 5).

O transporte HTTP é **injetado** (`httpx.AsyncBaseTransport`): em teste e em `ambiente=simulacao` é o simulador
em processo (`app.integra_contador.simulador`); em produção é o transporte com o e-CNPJ do contratante em mTLS
(`app.integra_contador.servico.transporte_real`). Este módulo não abre rede por conta própria.

Fontes (todas em `sources/oficiais/integra-contador-2026-12-13/`):

- autenticação: guia rápido (`pt/quick_start/`, arquivo de páginas): `POST /authenticate` com
  `Authorization: Basic base64(consumerKey:consumerSecret)`, `Role-Type: TERCEIROS`, corpo
  `grant_type=client_credentials`; a resposta traz `access_token`, `jwt_token` e `expires_in`;
- envelope: OpenAPI (`api-integra-contador-sp.yaml`, `DadosEntrada`) e `doc-integra-contador-envelope.html`;
- códigos HTTP: `doc-codigos-de-retorno.html`; mensagens do gerenciador: `doc-mensagens-do-gerenciador.html`;
- 504 indeterminado e teto de 30 s: `doc-timeout.html`.

Regras do conector:

1. **segredo fora de tudo**: consumer key e secret, `access_token` e `jwt_token` não entram em `repr`, mensagem de
   erro, log nem resposta. O token vive só na memória do processo (`CacheDeTokens`), com a validade menos uma
   folga;
2. **401 renova uma vez**: o gateway recusa na entrada, antes do serviço processar; o conector renova o token sob
   trava por contratante e repete **uma** vez, em qualquer tipo de caminho. O segundo 401 é credencial inválida;
3. **só leitura repete sozinha**: `/Consultar`, `/Monitorar` e `/Apoiar` repetem 429, 500, 503, 504 e queda de
   rede, com espera crescente e número de tentativas limitado. Em `/Declarar` e `/Emitir` qualquer falha
   **depois** do envio é `ResultadoIndeterminado` — a Receita pode ter concluído (`F-IC-TIMEOUT`); quem chamou
   consulta antes de qualquer nova tentativa. Conexão que nem abriu (`ConnectError`) não enviou nada;
4. **recusa é definitiva**: 400, 403, 404 e mensagem `EntradaIncorreta-*` não mudam nada na Receita (a regra b
   da entrega do PGDAS-D: "No caso de qualquer erro encontrado, nenhum dado será salvo") e não se repetem.
   Mensagem `Erro-*` com 200 numa escrita é indeterminada: a fonte não garante que nada foi gravado.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final, Protocol

import httpx

from app.core.catalogo_erros import CodigoErro
from app.integra_contador.catalogo import TIMEOUT_S, URL_AUTENTICACAO, URL_GATEWAY, Servico

logger = logging.getLogger(__name__)

#: Folga antes do vencimento do token: renova antes, para não gastar uma chamada com 401.
FOLGA_TOKEN_S: Final = 60.0
#: Tentativas de leitura (a primeira incluída) e espera base entre elas, dobrando a cada tentativa.
TENTATIVAS_LEITURA: Final = 3
ESPERA_BASE_S: Final = 0.5
#: HTTP que, numa leitura, é falha transitória (`doc-codigos-de-retorno.html`: 429, 500, 503 e 504, não bilhetados).
TRANSITORIOS: Final = frozenset({429, 500, 503, 504})
#: Bilhetados (`doc-codigos-de-retorno.html`: 204, 304, 400, 401, 404, 429, 500, 503 e 504 não são).
BILHETADOS: Final = frozenset({200, 202, 403})
#: Classe da mensagem (o prefixo antes do primeiro hífen). A página de mensagens do PROCURACOES grafa
#: "EntrataIncorreta" e a do DEFIS usa "NãoAutorizado": as duas são recusa de entrada como "EntradaIncorreta".
CLASSES_DE_RECUSA: Final = frozenset({"EntradaIncorreta", "EntrataIncorreta", "NãoAutorizado"})
#: Mensagens do gerenciador que dizem "falta procuração ou termo de autorização" (`doc-mensagens-do-gerenciador`).
CODIGOS_PROCURACAO: Final = (
    "ICGERENCIADOR-019",
    "ICGERENCIADOR-020",
    "ICGERENCIADOR-022",
    "ICGERENCIADOR-032",
    "ICGERENCIADOR-053",
    "ICGERENCIADOR-054",
)

#: Tipo de NI no envelope (`TipoNi` do OpenAPI): 1 = CPF, 2 = CNPJ.
TIPO_CPF: Final = 1
TIPO_CNPJ: Final = 2


@dataclass(frozen=True, slots=True)
class Credencial:
    """Par de chaves do contrato e o CNPJ do contratante. As chaves nunca aparecem em `repr`."""

    contratante: str
    consumer_key: str = field(repr=False)
    consumer_secret: str = field(repr=False)

    def chave_do_cache(self) -> str:
        """Identifica o par sem expor a chave: contratante e resumo da consumer key e do secret."""
        par = f"{self.consumer_key}:{self.consumer_secret}"
        resumo = hashlib.sha256(par.encode()).hexdigest()[:16]
        return f"{self.contratante}:{resumo}"


@dataclass(frozen=True, slots=True)
class Identificacao:
    numero: str
    tipo: int = TIPO_CNPJ

    def envelope(self) -> dict[str, Any]:
        return {"numero": self.numero, "tipo": self.tipo}


@dataclass(frozen=True, slots=True)
class Mensagem:
    codigo: str
    texto: str

    @property
    def classe(self) -> str:
        """`Sucesso`, `Aviso`, `EntradaIncorreta`, `AcessoNegado`, `Erro`...; alguns serviços põem o código entre
        colchetes (`[Sucesso-PROCURACOES]`), outros não (`Sucesso-PGDASD`)."""
        return self.codigo.strip().strip("[]").split("-", 1)[0]


@dataclass(frozen=True, slots=True)
class Resposta:
    """Resposta aceita pelo serviço: `dados` já decodificado do JSON em string, com números em `Decimal`."""

    http_status: int
    mensagens: tuple[Mensagem, ...]
    dados: Any
    #: Corpo como chegou (prova) e o sha256 dos bytes.
    corpo: str
    corpo_sha256: str
    #: Cabeçalhos da resposta em minúsculas (o 304 do termo de autorização traz o token só no `etag`).
    cabecalhos: dict[str, str] = field(default_factory=dict)


class ErroIntegra(Exception):
    """Falha do Integra Contador já traduzida para o catálogo de erros do motor."""

    def __init__(
        self,
        codigo: CodigoErro,
        detalhe: str,
        *,
        http_status: int | None = None,
        mensagens: tuple[Mensagem, ...] = (),
    ) -> None:
        super().__init__(detalhe)
        self.codigo = codigo
        self.detalhe = detalhe
        self.http_status = http_status
        self.mensagens = mensagens


class RecusaDefinitiva(ErroIntegra):
    """O gateway ou o serviço recusou: nada mudou na Receita e repetir o mesmo pedido dá a mesma recusa."""


class Inacessivel(ErroIntegra):
    """Falha transitória sem efeito na Receita: leitura esgotou as tentativas, ou a escrita nem saiu."""


class ResultadoIndeterminado(ErroIntegra):
    """`/Declarar` ou `/Emitir` falhou depois do envio: a Receita pode ter concluído. Consultar antes de repetir."""


class LimiteExcedido(ErroIntegra):
    """O teto de requisições ou o orçamento do tenant (D37) não comporta esta chamada: nada foi enviado."""


class Medidor(Protocol):
    """Conta cada pedido ao gateway contra o teto e o orçamento do tenant (`app.integra_contador.consumo`).

    `reservar` vem **antes** do envio e levanta `LimiteExcedido` se não couber; `devolver` desfaz o custo de um
    pedido que o Serpro não bilhetou (resposta fora de `BILHETADOS` ou que nem chegou).
    """

    async def reservar(self, servico: Servico) -> None: ...

    async def devolver(self, servico: Servico) -> None: ...


@dataclass
class _Token:
    access_token: str = field(repr=False)
    jwt_token: str = field(repr=False)
    vale_ate: float


class CacheDeTokens:
    """Tokens por par de credencial e endereços, só em memória, com uma trava por par para renovar uma vez só."""

    def __init__(self) -> None:
        self._tokens: dict[str, _Token] = {}
        self._travas: dict[str, asyncio.Lock] = {}

    def trava(self, chave: str) -> asyncio.Lock:
        return self._travas.setdefault(chave, asyncio.Lock())

    def valido(self, chave: str, agora: float) -> _Token | None:
        token = self._tokens.get(chave)
        return token if token is not None and token.vale_ate > agora else None

    def guardar(self, chave: str, token: _Token) -> None:
        self._tokens[chave] = token

    def descartar(self, chave: str, token: _Token) -> None:
        """Descarta só se ainda for o mesmo token: outra corrotina pode já ter renovado."""
        if self._tokens.get(chave) is token:
            del self._tokens[chave]

    def limpar(self) -> None:
        self._tokens.clear()


#: Cache do processo. Cada réplica autentica por conta própria; nada vai para banco ou Redis.
CACHE: Final = CacheDeTokens()


def _numero_json(valor: object) -> float:
    """`Decimal` do motor vira número JSON (o contrato pede `Number`); valores monetários têm 2 casas."""
    if isinstance(valor, Decimal):
        return float(valor)
    raise TypeError(f"tipo sem serialização no envelope: {type(valor).__name__}")


def serializar_dados(dados: dict[str, Any]) -> str:
    """O campo `dados` do `pedidoDados` é JSON **em string** (OpenAPI: `dados: type string`)."""
    return json.dumps(dados, ensure_ascii=False, separators=(",", ":"), default=_numero_json)


def _mensagens(corpo: Any) -> tuple[Mensagem, ...]:
    if not isinstance(corpo, dict) or not isinstance(corpo.get("mensagens"), list):
        return ()
    return tuple(
        Mensagem(str(item.get("codigo", "")), str(item.get("texto", "")))
        for item in corpo["mensagens"]
        if isinstance(item, dict)
    )


def _json_ou_none(texto: str) -> Any:
    try:
        return json.loads(texto, parse_float=Decimal)
    except ValueError:
        return None


def _resumo(mensagens: tuple[Mensagem, ...]) -> str:
    return "; ".join(f"{m.codigo}: {m.texto}" for m in mensagens) or "sem mensagem"


class ClienteIntegraContador:
    """Um contratante, um transporte. Sem estado além do cache de tokens compartilhado."""

    def __init__(
        self,
        credencial: Credencial,
        *,
        transporte: httpx.AsyncBaseTransport,
        cache: CacheDeTokens = CACHE,
        relogio: Callable[[], float] = time.monotonic,
        esperar: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tentativas_leitura: int = TENTATIVAS_LEITURA,
        timeout_s: float = TIMEOUT_S,
        url_autenticacao: str = URL_AUTENTICACAO,
        url_gateway: str = URL_GATEWAY,
        medidor: Medidor | None = None,
    ) -> None:
        self._credencial = credencial
        self._medidor = medidor
        self._transporte = transporte
        self._cache = cache
        self._relogio = relogio
        self._esperar = esperar
        self._tentativas = tentativas_leitura
        self._timeout = timeout_s
        self._url_autenticacao = url_autenticacao
        self._url_gateway = url_gateway.rstrip("/")

    # -- autenticação ---------------------------------------------------------------------------------------

    async def _autenticar(self, http: httpx.AsyncClient) -> _Token:
        par = f"{self._credencial.consumer_key}:{self._credencial.consumer_secret}".encode()
        try:
            resposta = await http.post(
                self._url_autenticacao,
                headers={
                    "Authorization": "Basic " + base64.b64encode(par).decode(),
                    "Role-Type": "TERCEIROS",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                content=b"grant_type=client_credentials",
            )
        except httpx.TransportError as exc:
            raise Inacessivel(
                CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                f"autenticação no Serpro sem resposta ({type(exc).__name__})",
            ) from exc
        if resposta.status_code in (400, 401, 403):
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA,
                f"a autenticação no Serpro recusou a credencial (HTTP {resposta.status_code})",
                http_status=resposta.status_code,
            )
        corpo = _json_ou_none(resposta.text) if resposta.status_code == 200 else None
        campos = (
            [corpo.get("access_token"), corpo.get("jwt_token"), corpo.get("expires_in")]
            if isinstance(corpo, dict)
            else [None]
        )
        if not all(campos):
            # Nunca o corpo na mensagem: ele traria os tokens.
            raise Inacessivel(
                CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                f"autenticação no Serpro fora do contrato (HTTP {resposta.status_code})",
                http_status=resposta.status_code,
            )
        access, jwt, validade = campos
        return _Token(str(access), str(jwt), self._relogio() + float(str(validade)) - FOLGA_TOKEN_S)

    async def _token(self, http: httpx.AsyncClient, *, vencido: _Token | None = None) -> _Token:
        chave = "|".join(
            (self._credencial.chave_do_cache(), self._url_autenticacao, self._url_gateway)
        )
        async with self._cache.trava(chave):
            if vencido is not None:
                self._cache.descartar(chave, vencido)
            token = self._cache.valido(chave, self._relogio())
            if token is None:
                token = await self._autenticar(http)
                self._cache.guardar(chave, token)
            return token

    # -- chamada --------------------------------------------------------------------------------------------

    @property
    def contratante(self) -> str:
        return self._credencial.contratante

    def envelope(
        self,
        servico: Servico,
        contribuinte: Identificacao,
        autor: Identificacao,
        dados: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "contratante": Identificacao(self._credencial.contratante, TIPO_CNPJ).envelope(),
            "autorPedidoDados": autor.envelope(),
            "contribuinte": contribuinte.envelope(),
            "pedidoDados": {
                "idSistema": servico.id_sistema,
                "idServico": servico.id_servico,
                "versaoSistema": servico.versao,
                # Serviço sem parâmetro (CONSDECLARACAO142, CONSULTARANOSCALENDARIOS102) recebe o campo vazio,
                # como no exemplo da página: o DEFIS recusa qualquer valor (`MSG_0043`).
                "dados": serializar_dados(dados) if dados else "",
            },
        }

    async def chamar(
        self,
        servico: Servico,
        *,
        contribuinte: Identificacao,
        dados: dict[str, Any],
        autor: Identificacao | None = None,
        token_procurador: str | None = None,
    ) -> Resposta:
        """Envia o pedido e devolve a resposta aceita, ou levanta `ErroIntegra` com o código do catálogo."""
        autor = autor or Identificacao(self._credencial.contratante, TIPO_CNPJ)
        corpo = self.envelope(servico, contribuinte, autor, dados)
        tag = etiqueta(servico, autor, contribuinte)
        async with httpx.AsyncClient(transport=self._transporte, timeout=self._timeout) as http:
            token = await self._token(http)
            renovado = False
            tentativa = 0
            while True:
                tentativa += 1
                if self._medidor is not None:
                    await self._medidor.reservar(servico)
                try:
                    resposta = await self._enviar(
                        http, servico, corpo, token, token_procurador, tag
                    )
                except httpx.TransportError as exc:
                    # Só é certo que o pedido não saiu quando a conexão nem abriu (ou não houve conexão no pool);
                    # `ReadTimeout`, `WriteError`, `RemoteProtocolError` etc. podem ter chegado ao Serpro.
                    if isinstance(
                        exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout
                    ):
                        await self._devolver(servico)
                    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
                        motivo = f"conexão com o Integra Contador não abriu ({type(exc).__name__})"
                        if servico.tipo.muda_estado:
                            raise Inacessivel(
                                CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                                motivo + "; nada foi enviado",
                            ) from exc
                    else:
                        motivo = f"falha de rede depois do envio ({type(exc).__name__})"
                        if servico.tipo.muda_estado:
                            raise ResultadoIndeterminado(
                                CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO, motivo
                            ) from exc
                    if tentativa >= self._tentativas:
                        raise Inacessivel(CodigoErro.INTEGRA_CONTADOR_INACESSIVEL, motivo) from exc
                    await self._esperar(ESPERA_BASE_S * 2 ** (tentativa - 1))
                    continue
                if resposta.status_code not in BILHETADOS:
                    await self._devolver(servico)
                if resposta.status_code == 401 and not renovado:
                    renovado = True
                    token = await self._token(http, vencido=token)
                    continue
                if (
                    resposta.status_code in TRANSITORIOS
                    and not servico.tipo.muda_estado
                    and tentativa < self._tentativas
                ):
                    await self._esperar(ESPERA_BASE_S * 2 ** (tentativa - 1))
                    continue
                return self._interpretar(servico, resposta)

    async def _devolver(self, servico: Servico) -> None:
        """Desfaz o custo. Falha aqui não troca o resultado do pedido: o custo fica contado a mais, e o log diz."""
        if self._medidor is None:
            return
        try:
            await self._medidor.devolver(servico)
        except Exception as exc:
            logger.error(
                "integra_contador_custo_nao_devolvido",
                extra={"servico": servico.id_servico, "erro": type(exc).__name__},
            )

    async def _enviar(
        self,
        http: httpx.AsyncClient,
        servico: Servico,
        corpo: dict[str, Any],
        token: _Token,
        token_procurador: str | None,
        tag: str,
    ) -> httpx.Response:
        cabecalhos = {
            "Authorization": f"Bearer {token.access_token}",
            "jwt_token": token.jwt_token,
            "Content-Type": "application/json",
            "X-Request-Tag": tag,
        }
        if token_procurador is not None:
            cabecalhos["autenticar_procurador_token"] = token_procurador
        return await http.post(
            f"{self._url_gateway}/{servico.tipo}", json=corpo, headers=cabecalhos
        )

    def _interpretar(self, servico: Servico, resposta: httpx.Response) -> Resposta:
        status = resposta.status_code
        texto = resposta.text
        corpo = _json_ou_none(texto)
        mensagens = _mensagens(corpo)
        rotulo = f"{servico.id_sistema}.{servico.id_servico}"
        if status == 401:
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA,
                f"{rotulo}: token recusado depois da renovação",
                http_status=status,
                mensagens=mensagens,
            )
        if status == 403:
            procuracao = any(c in m.codigo for m in mensagens for c in CODIGOS_PROCURACAO)
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE
                if procuracao
                else CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO,
                f"{rotulo}: acesso negado ({_resumo(mensagens)})",
                http_status=status,
                mensagens=mensagens,
            )
        if status in (400, 404):
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_ENTRADA_INVALIDA,
                f"{rotulo}: pedido recusado na entrada ({_resumo(mensagens)})",
                http_status=status,
                mensagens=mensagens,
            )
        if status in (204, 304) and status in servico.sucessos:
            # Sem corpo por definição: o que importa vem nos cabeçalhos (`etag`, `expires`).
            return Resposta(
                http_status=status,
                mensagens=(),
                dados=None,
                corpo=texto,
                corpo_sha256=hashlib.sha256(resposta.content).hexdigest(),
                cabecalhos={k.lower(): v for k, v in resposta.headers.items()},
            )
        if status not in servico.sucessos or not isinstance(corpo, dict):
            detalhe = f"{rotulo}: HTTP {status} fora do contrato ({_resumo(mensagens)})"
            if servico.tipo.muda_estado:
                raise ResultadoIndeterminado(
                    CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
                    detalhe,
                    http_status=status,
                    mensagens=mensagens,
                )
            raise Inacessivel(
                CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                detalhe,
                http_status=status,
                mensagens=mensagens,
            )
        if any(m.classe == "AcessoNegado" for m in mensagens):
            procuracao = any(c in m.codigo for m in mensagens for c in CODIGOS_PROCURACAO)
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE
                if procuracao
                else CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO,
                f"{rotulo}: acesso negado ({_resumo(mensagens)})",
                http_status=status,
                mensagens=mensagens,
            )
        if any(m.classe in CLASSES_DE_RECUSA for m in mensagens):
            raise RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO,
                f"{rotulo}: recusa do serviço ({_resumo(mensagens)})",
                http_status=status,
                mensagens=mensagens,
            )
        if any(m.classe == "Erro" for m in mensagens):
            detalhe = f"{rotulo}: erro interno do serviço ({_resumo(mensagens)})"
            if servico.tipo.muda_estado:
                # A regra b da entrega ("nenhum dado será salvo") fala de erro de validação; `MSG_ISN_031` ("Houve
                # um problema na transmissão") e o `/Emitir` não garantem ausência de efeito: consultar antes.
                raise ResultadoIndeterminado(
                    CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
                    detalhe,
                    http_status=status,
                    mensagens=mensagens,
                )
            raise Inacessivel(
                CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                detalhe,
                http_status=status,
                mensagens=mensagens,
            )
        dados = corpo.get("dados")
        if isinstance(dados, str):
            try:
                dados = json.loads(dados, parse_float=Decimal) if dados.strip() else None
            except ValueError:
                # Resposta truncada não é "sem dados": lida como vazia, um índice da Receita esconderia o que já existe.
                # O conteúdo fica fora da mensagem, porque é dado do contribuinte.
                detalhe = f"{rotulo}: HTTP {status} com `dados` ilegível ({_resumo(mensagens)})"
                if servico.tipo.muda_estado:
                    raise ResultadoIndeterminado(
                        CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
                        detalhe,
                        http_status=status,
                        mensagens=mensagens,
                    ) from None
                raise Inacessivel(
                    CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
                    detalhe,
                    http_status=status,
                    mensagens=mensagens,
                ) from None
        return Resposta(
            http_status=status,
            mensagens=mensagens,
            dados=dados,
            corpo=texto,
            corpo_sha256=hashlib.sha256(resposta.content).hexdigest(),
            cabecalhos={k.lower(): v for k, v in resposta.headers.items()},
        )


def etiqueta(servico: Servico, autor: Identificacao, contribuinte: Identificacao) -> str:
    """`X-Request-Tag` no formato sugerido (`pt/identificador_requisicoes/`): tipo e NI do autor, tipo e NI do
    contribuinte (14 posições, zeros à esquerda) e o sequencial do serviço no catálogo em 2 posições. O campo tem
    até 32 caracteres: sequencial acima de 99 não cabe e fica de fora (a página diz "caso necessário")."""
    tag = f"{autor.tipo}{autor.numero.zfill(14)}{contribuinte.tipo}{contribuinte.numero.zfill(14)}"
    if 0 < servico.sequencial <= 99:
        tag += f"{servico.sequencial:02d}"
    return tag


__all__ = [
    "CACHE",
    "CacheDeTokens",
    "ClienteIntegraContador",
    "Credencial",
    "ErroIntegra",
    "Identificacao",
    "Inacessivel",
    "LimiteExcedido",
    "Medidor",
    "Mensagem",
    "RecusaDefinitiva",
    "Resposta",
    "ResultadoIndeterminado",
    "etiqueta",
    "serializar_dados",
]
