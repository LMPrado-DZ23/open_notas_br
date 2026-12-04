"""Tokens de identidade: assinatura, claims e evidência de MFA — com os ataques no teste.

O que este arquivo prova, e que um teste "feliz" não provaria:

- assinatura com **outra chave** é recusada;
- `alg: none` e algoritmo fora da lista são recusados **antes** de olhar claims;
- token **expirado**, emitido no futuro, com `aud`/`iss` errados ou sem `exp`/`sub` é recusado;
- **tenant não vem de header**: se o token não tem o claim, recusa — não adivinha;
- operação crítica **sem evidência de MFA** é recusada; com `amr`/`acr` e `auth_time` recente, passa;
- token de **serviço** não faz MFA interativo (ADR-015), mas também não finge ser pessoa.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.rbac.token import (
    ALGORITMOS,
    ConfiguracaoProvedor,
    Identidade,
    TokenInvalido,
    mfa_recente,
    validar_token,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa


def agora() -> datetime:
    """Referência **por chamada**, não de importação.

    Instante calculado no import do módulo envelhece: na suíte completa, entre importar e rodar, o token de 10
    minutos expira — e o teste passa sozinho e falha no conjunto. Foi exatamente o que aconteceu.
    """
    return datetime.now(UTC)


ISSUER = "https://sso.dz23.test"
AUDIENCE = "open-notas-br"
TENANT = "t-1"


def gerar_rsa() -> tuple[object, str]:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    publica = chave.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return chave, publica.decode()


CHAVE, PUBLICA = gerar_rsa()
OUTRA_CHAVE, _ = gerar_rsa()


def config(**extra: object) -> ConfiguracaoProvedor:
    base: dict[str, object] = {"emissor": ISSUER, "publico": AUDIENCE, "chave_publica": PUBLICA}
    base.update(extra)
    return ConfiguracaoProvedor(**base)  # type: ignore[arg-type]


def token(
    *,
    chave: object = CHAVE,
    algoritmo: str = "RS256",
    claims: dict[str, object] | None = None,
    emitido_em: datetime | None = None,
) -> str:
    emitido_em = emitido_em or agora()
    base: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "usuario-1",
        "tenant": TENANT,
        "iat": int(emitido_em.timestamp()),
        "exp": int((emitido_em + timedelta(minutes=10)).timestamp()),
    }
    base.update(claims or {})
    return jwt.encode(base, chave, algorithm=algoritmo)  # type: ignore[arg-type]


class TestAssinatura:
    def test_token_valido(self) -> None:
        identidade = validar_token(token(), config(), agora=agora())
        assert isinstance(identidade, Identidade)
        assert identidade.sujeito == "usuario-1"
        assert identidade.tenant == TENANT

    def test_assinatura_de_outra_chave_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="assinatura"):
            validar_token(token(chave=OUTRA_CHAVE), config(), agora=agora())

    def test_alg_none_recusa(self) -> None:
        """Ataque clássico: `alg: none` com claims livres."""
        sem_assinatura = jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "tenant": TENANT, "iat": 1, "exp": 2},
            key="",
            algorithm="none",
        )
        with pytest.raises(TokenInvalido, match="algoritmo não permitido"):
            validar_token(sem_assinatura, config(), agora=agora())

    def test_algoritmo_fora_da_lista_recusa(self) -> None:
        token_hs = jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "tenant": TENANT, "iat": 1, "exp": 2},
            key="segredo",
            algorithm="HS256",
        )
        with pytest.raises(TokenInvalido, match="algoritmo não permitido"):
            validar_token(token_hs, config(), agora=agora())

    def test_lista_de_algoritmos_e_fechada(self) -> None:
        assert {"RS256", "ES256"} == ALGORITMOS

    def test_es256_tambem_e_aceito(self) -> None:
        chave = ec.generate_private_key(ec.SECP256R1())
        publica = chave.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        token_es = token(chave=chave, algoritmo="ES256")
        identidade = validar_token(token_es, config(chave_publica=publica.decode()), agora=agora())
        assert identidade.tenant == TENANT


class TestClaims:
    def test_expirado_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="expirado"):
            validar_token(token(emitido_em=agora() - timedelta(hours=2)), config(), agora=agora())

    def test_tolerancia_de_relogio(self) -> None:
        """Token que expirou 10 s atrás passa com tolerância de 30 s — e falha sem ela."""
        quase = token(emitido_em=agora() - timedelta(minutes=10, seconds=10))
        validar_token(quase, config(), agora=agora())
        with pytest.raises(TokenInvalido, match="expirado"):
            validar_token(quase, config(tolerancia_s=0), agora=agora())

    def test_emitido_no_futuro_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="futuro"):
            validar_token(token(emitido_em=agora() + timedelta(hours=2)), config(), agora=agora())

    def test_audience_errada_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="audience"):
            validar_token(token(claims={"aud": "outro-sistema"}), config(), agora=agora())

    def test_issuer_errado_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="issuer"):
            validar_token(token(claims={"iss": "https://outro.test"}), config(), agora=agora())

    def test_sem_exp_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="claim obrigatória ausente"):
            validar_token(token(claims={"exp": None}), config(), agora=agora())

    def test_sem_sub_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="claim obrigatória ausente"):
            validar_token(token(claims={"sub": None}), config(), agora=agora())

    def test_sem_tenant_recusa(self) -> None:
        """Header do frontend não substitui claim: sem tenant no token, não há isolamento confiável."""
        with pytest.raises(TokenInvalido, match="claim de tenant ausente"):
            validar_token(token(claims={"tenant": None}), config(), agora=agora())

    def test_tenant_alternativo(self) -> None:
        identidade = validar_token(
            token(claims={"tenant": None, "tenant_id": "t-9"}), config(), agora=agora()
        )
        assert identidade.tenant == "t-9"

    def test_claim_de_tenant_configuravel(self) -> None:
        identidade = validar_token(
            token(claims={"tenant": None, "org": "t-7"}), config(claim_tenant="org"), agora=agora()
        )
        assert identidade.tenant == "t-7"

    def test_malformado_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="mal formado"):
            validar_token("nao-e-token", config(), agora=agora())

    def test_vazio_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="mal formado"):
            validar_token("", config(), agora=agora())

    def test_jwks_e_usado_quando_nao_ha_chave_estatica(self, monkeypatch) -> None:
        """Com JWKS configurado, a chave vem do provedor — e o cliente é acionado, não ignorado."""
        import jwt as pyjwt

        chamadas: list[str] = []

        class ClienteFalso:
            def __init__(self, url: str) -> None:
                chamadas.append(url)

            def get_signing_key_from_jwt(self, token: str):
                class Chave:
                    key = PUBLICA

                return Chave()

        monkeypatch.setattr(pyjwt, "PyJWKClient", ClienteFalso)
        token_gerado = token()
        identidade = validar_token(
            token_gerado,
            config(chave_publica=None, jwks_url="https://sso.dz23.test/jwks"),
            agora=agora(),
        )
        assert identidade.tenant == TENANT
        assert chamadas == ["https://sso.dz23.test/jwks"]

    def test_mfa_sem_marca_temporal(self) -> None:
        """`amr` sem `auth_time`/`iat` numérico: registra a evidência, mas sem hora — e sem hora não conta como recente."""
        from app.rbac.token import _extrair_mfa

        momento, contexto = _extrair_mfa({"amr": ["otp"], "iat": "nao-numerico"})
        assert momento is None
        assert contexto == {"amr": "otp"}

    def test_sem_chave_configurada_recusa(self) -> None:
        with pytest.raises(TokenInvalido, match="sem chave pública"):
            validar_token(token(), config(chave_publica=None), agora=agora())


class TestMFA:
    def test_sem_evidencia_nao_entra_em_operacao_critica(self) -> None:
        with pytest.raises(TokenInvalido, match="evidência de MFA"):
            validar_token(token(), config(), agora=agora(), exigir_mfa=True)

    def test_com_amr_passa(self) -> None:
        identidade = validar_token(
            token(claims={"amr": ["pwd", "otp"], "auth_time": int(agora().timestamp())}),
            config(),
            agora=agora(),
            exigir_mfa=True,
        )
        assert identidade.mfa_em is not None
        assert identidade.mfa_contexto == {"amr": "pwd,otp"}

    def test_com_acr_passa(self) -> None:
        identidade = validar_token(
            token(claims={"acr": "urn:mace:incommon:iap:silver", "iat": int(agora().timestamp())}),
            config(),
            agora=agora(),
            exigir_mfa=True,
        )
        assert identidade.mfa_contexto == {"acr": "urn:mace:incommon:iap:silver"}

    def test_servico_nao_exige_mfa(self) -> None:
        identidade = validar_token(
            token(claims={"token_use": "service"}), config(), agora=agora(), exigir_mfa=True
        )
        assert identidade.servico is True

    def test_servico_sem_evidencia_nao_tem_mfa(self) -> None:
        identidade = validar_token(token(claims={"token_use": "service"}), config(), agora=agora())
        assert identidade.mfa_em is None

    def test_mfa_recente(self) -> None:
        """Referência única por teste: `AGORA` é do import e envelhece na suíte longa (aqui, 5 min de janela)."""
        instante = agora()
        identidade = Identidade(
            provedor=ISSUER,
            sujeito="u",
            tenant=TENANT,
            mfa_em=instante - timedelta(minutes=5),
        )
        assert mfa_recente(identidade, janela_minutos=15, agora=instante) is True
        assert mfa_recente(identidade, janela_minutos=1, agora=instante) is False

    def test_mfa_ausente_nao_e_recente(self) -> None:
        identidade = Identidade(provedor=ISSUER, sujeito="u", tenant=TENANT)
        assert mfa_recente(identidade, janela_minutos=15, agora=agora()) is False

    def test_servico_e_sempre_recente(self) -> None:
        identidade = Identidade(provedor=ISSUER, sujeito="s", tenant=TENANT, servico=True)
        assert mfa_recente(identidade, janela_minutos=1, agora=agora()) is True


class TestOutrosCampos:
    def test_email_nome_e_papeis(self) -> None:
        identidade = validar_token(
            token(claims={"email": "a@b.test", "name": "Ana", "roles": ["FISCAL_OPERATOR"]}),
            config(),
            agora=agora(),
        )
        assert identidade.email == "a@b.test"
        assert identidade.nome == "Ana"
        assert identidade.papeis_do_token == ("FISCAL_OPERATOR",)
        assert identidade.expira_em is not None
