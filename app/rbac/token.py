"""Validação de token de identidade (OIDC/JWT) — o motor **verifica**, não autentica pessoas.

Escopo corrigido (ADR-015): os sistemas DZ23/consumidores têm o provedor de identidade; o motor fiscal recebe um
token e decide se ele é confiável. Este módulo é o portão.

Regras que valem sempre:

1. **Algoritmo vem de lista fechada** (`RS256`, `ES256`), nunca do header do token. `alg: none` e HS256 com chave
   pública são ataques conhecidos e recusados explicitamente.
2. **Assinatura é conferida** com a chave do provedor (JWKS ou chave estática configurada) antes de qualquer claim.
3. **`iss` e `aud` são obrigatórios e conferidos** — token de outro sistema não vale aqui.
4. **`exp`/`nbf`/`iat`** com tolerância pequena e explícita; token sem `exp` é recusado.
5. **Tenant vem do token, nunca de header** (`X-Tenant-Id` é ignorado). O claim é `tenant` (ou `tenant_id`).
6. **Evidência de MFA** vem de `amr`/`acr` com `auth_time`: dois fatores de tipos diferentes (RFC 8176) ou um `acr`
   que o operador cadastrou como MFA. Senha sozinha, por mais recente que seja, não é evidência.
7. **`aud`/`iss` de token de serviço** podem ser diferentes do token humano: serviço não faz MFA interativo.

Nada aqui inventa endpoint de provedor: o JWKS é configurado por ambiente.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

#: Algoritmos aceitos. Lista fechada: o `alg` do header **nunca** escolhe por nós.
ALGORITMOS = frozenset({"RS256", "ES256"})
#: Claims de evidência de autenticação forte, conforme OIDC (`amr`) e o padrão de `acr`.
CLAIMS_MFA = ("amr", "acr")
#: Valores de `amr` da RFC 8176 §2 por tipo de fator: conhecimento, posse e biometria. Os demais (`geo`, `rba`, `wia`,
#: `user`, `mca`) são contexto ou canal, não fator.
TIPOS_DE_FATOR = (
    frozenset({"pwd", "pin", "kba"}),
    frozenset({"hwk", "otp", "sc", "sms", "swk", "tel"}),
    frozenset({"face", "fpt", "iris", "retina", "vbm"}),
)


class TokenInvalido(Exception):
    """Token recusado. `motivo` é para log/auditoria; a resposta ao cliente é genérica."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class Identidade:
    """O que o token prova, depois de validado."""

    provedor: str
    sujeito: str
    tenant: str
    email: str | None = None
    nome: str | None = None
    #: Papéis declarados pelo provedor. São **dica**, não autoridade: o vínculo real está no banco.
    papeis_do_token: tuple[str, ...] = ()
    mfa_em: datetime | None = None
    mfa_contexto: dict[str, str] | None = None
    #: `True` quando o token é de serviço (client credentials) e não de pessoa.
    servico: bool = False
    expira_em: datetime | None = None


@dataclass(frozen=True, slots=True)
class ConfiguracaoProvedor:
    """Como validar o token deste provedor. Vem do ambiente, por tenant quando necessário."""

    emissor: str
    publico: str
    #: Chave pública PEM (estática) ou URL de JWKS. Exatamente uma das duas.
    chave_publica: str | None = None
    jwks_url: str | None = None
    #: Tolerância de relógio, em segundos. Pequena de propósito.
    tolerancia_s: int = 30
    #: Claim que carrega o tenant. Exploramos o caminho configurável porque provedores divergem.
    claim_tenant: str = "tenant"
    #: Valores de `acr` que, neste provedor, significam MFA. Cada provedor tem os seus: vazio não aceita nenhum.
    acr_mfa: frozenset[str] = frozenset()


#: Validade do JWKS em cache, em segundos: passado isso, a próxima validação busca de novo no provedor.
JWKS_VIDA_S = 300
#: Intervalo mínimo entre buscas forçadas por `kid` desconhecido. Sem ele, cada token com `kid` inventado custaria
#: uma requisição ao provedor (o motor viraria amplificador contra o IdP e a validação, alvo de negação de serviço).
JWKS_INTERVALO_MINIMO_S = 30

_clientes_jwks: dict[str, jwt.PyJWKClient] = {}
_trava_jwks = threading.Lock()


def cliente_jwks(url: str) -> jwt.PyJWKClient:
    """Um cliente por URL de JWKS, vivo enquanto o processo viver: é ele que guarda o cache entre requisições.

    Criar um `PyJWKClient` por chamada (o que havia antes) jogava o cache fora a cada token: toda validação ia ao
    provedor. O cliente do PyJWT já serializa as buscas, guarda o JWKS por `JWKS_VIDA_S` e, com `kid`
    desconhecido, renova **uma** vez e só depois de `JWKS_INTERVALO_MINIMO_S` desde a última busca — a rotação de
    chave do provedor é absorvida sem abrir a porta para repetição.
    """
    with _trava_jwks:
        cliente = _clientes_jwks.get(url)
        if cliente is None:
            cliente = jwt.PyJWKClient(
                url,
                cache_jwk_set=True,
                lifespan=JWKS_VIDA_S,
                cooldown_duration=JWKS_INTERVALO_MINIMO_S,
            )
            _clientes_jwks[url] = cliente
        return cliente


def _chave_de_validacao(config: ConfiguracaoProvedor, token: str) -> object:
    if config.chave_publica:
        return config.chave_publica
    if config.jwks_url:
        try:
            return cliente_jwks(config.jwks_url).get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientError as exc:
            # `kid` desconhecido (depois da renovação permitida) ou provedor inacessível: o token não é conferível.
            raise TokenInvalido(f"chave do token não encontrada no JWKS: {exc}") from exc
    raise TokenInvalido("provedor sem chave pública nem JWKS configurado")


def _dois_fatores(amr: object) -> bool:
    """`mfa` declarado, ou métodos de dois tipos de fator diferentes (RFC 8176 §2). `["pwd"]` é um fator só."""
    metodos = {amr} if isinstance(amr, str) else {m for m in _lista(amr) if isinstance(m, str)}
    return "mfa" in metodos or sum(not metodos.isdisjoint(tipo) for tipo in TIPOS_DE_FATOR) >= 2


def _lista(valor: object) -> list[object]:
    return valor if isinstance(valor, list) else []


def _extrair_mfa(
    claims: dict[str, object], acr_mfa: frozenset[str]
) -> tuple[datetime | None, dict[str, str] | None]:
    """Hora do MFA, só quando o token prova dois fatores **e** diz quando a pessoa se autenticou.

    O contexto (`amr`/`acr` como vieram) é registrado sempre, para a trilha. `iat` não serve de hora: é a emissão, e
    token renovado em silêncio teria hora nova com um MFA antigo.
    """
    contexto = {
        claim: ",".join(map(str, valor)) if isinstance(valor, list) else str(valor)
        for claim in CLAIMS_MFA
        if (valor := claims.get(claim)) is not None
    }
    marca, acr = claims.get("auth_time"), claims.get("acr")
    provado = _dois_fatores(claims.get("amr")) or (isinstance(acr, str) and acr in acr_mfa)
    if provado and isinstance(marca, int | float) and not isinstance(marca, bool):
        return datetime.fromtimestamp(float(marca), tz=UTC), contexto
    return None, contexto or None


def validar_token(
    token: str,
    config: ConfiguracaoProvedor,
    *,
    agora: datetime
    | None = None,  # mantido na assinatura: quem chama passa o instante de referência
    exigir_mfa: bool = False,
) -> Identidade:
    """Valida assinatura, claims e (opcionalmente) evidência de MFA. Recusa com `TokenInvalido`.

    A janela de validade (`exp`/`nbf`/`iat`) é conferida pela biblioteca contra o relógio do processo, com a
    tolerância configurada. `agora` existe para quem quer **comparar** a hora do MFA depois, não para reescrever a
    validação do token.
    """
    _ = agora
    if not token or token.count(".") != 2:
        raise TokenInvalido("token mal formado")

    try:
        cabecalho = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:  # pragma: no cover - header quebrado cai no except abaixo
        raise TokenInvalido(f"header inválido: {exc}") from exc

    algoritmo = cabecalho.get("alg")
    if algoritmo not in ALGORITMOS:
        # Recusa explícita de `none` e de algoritmo fora da lista: é o ataque mais comum de JWT.
        raise TokenInvalido(f"algoritmo não permitido: {algoritmo!r}")

    chave = _chave_de_validacao(config, token)
    try:
        claims = jwt.decode(
            token,
            key=chave,  # type: ignore[arg-type]
            algorithms=sorted(ALGORITMOS),
            audience=config.publico,
            issuer=config.emissor,
            leeway=config.tolerancia_s,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenInvalido("token expirado") from exc
    except jwt.InvalidAudienceError as exc:
        raise TokenInvalido("audience não confere") from exc
    except jwt.InvalidIssuerError as exc:
        raise TokenInvalido("issuer não confere") from exc
    except jwt.MissingRequiredClaimError as exc:
        raise TokenInvalido(f"claim obrigatória ausente: {exc.claim}") from exc
    except jwt.ImmatureSignatureError as exc:
        # PyJWT compara `iat`/`nbf` com o relógio real: token emitido "no futuro" cai aqui.
        raise TokenInvalido("token emitido no futuro") from exc
    except jwt.PyJWTError as exc:
        raise TokenInvalido(f"assinatura ou claims inválidos: {exc}") from exc

    # `iat` no futuro e `sub` ausente já são recusados pelo `jwt.decode` (ImmatureSignatureError e
    # MissingRequiredClaimError); repetir aqui seria código morto que nenhum teste alcança.

    tenant = claims.get(config.claim_tenant) or claims.get("tenant_id")
    if not tenant or not isinstance(tenant, str):
        # Sem tenant no token não há como isolar; header do frontend **não** substitui (ADR-015).
        raise TokenInvalido(f"claim de tenant ausente ({config.claim_tenant!r})")

    sujeito = claims["sub"]

    mfa_em, contexto_mfa = _extrair_mfa(claims, config.acr_mfa)
    servico = str(claims.get("token_use") or claims.get("tipo") or "") in {"service", "servico"}

    identidade = Identidade(
        provedor=str(claims.get("iss", "")),
        sujeito=str(sujeito),
        tenant=tenant,
        email=str(claims["email"]) if claims.get("email") else None,
        nome=str(claims["name"]) if claims.get("name") else None,
        papeis_do_token=tuple(claims.get("roles") or ()),
        mfa_em=mfa_em,
        mfa_contexto=contexto_mfa,
        servico=servico,
        expira_em=datetime.fromtimestamp(float(claims["exp"]), tz=UTC),
    )

    if exigir_mfa and not servico and mfa_em is None:
        raise TokenInvalido("operação crítica exige evidência de MFA no token")

    return identidade


def mfa_recente(
    identidade: Identidade, *, janela_minutos: int, agora: datetime | None = None
) -> bool:
    """Evidência de MFA dentro da janela. Serviço não tem MFA interativo (ADR-015)."""
    if identidade.servico:
        return True
    if identidade.mfa_em is None:
        return False
    momento = agora or datetime.now(UTC)
    return momento - identidade.mfa_em <= timedelta(minutes=janela_minutos)


__all__ = [
    "ALGORITMOS",
    "CLAIMS_MFA",
    "ConfiguracaoProvedor",
    "Identidade",
    "TokenInvalido",
    "mfa_recente",
    "validar_token",
]
