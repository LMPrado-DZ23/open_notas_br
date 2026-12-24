# Administração da plataforma em produção

**Missão E9.** A chave estática de administração sai do caminho produtivo; em produção, quem administra é uma
pessoa identificada pelo provedor de identidade (OIDC/JWT) com o papel `SUPER_ADMIN`.

## O que muda com `ENVIRONMENT=production`

| Configuração | Antes | Agora |
|---|---|---|
| `ADMIN_BOOTSTRAP_ABERTO=true` | aceito (só aviso no log) | a aplicação **não sobe**; na requisição a flag é ignorada |
| `ADMIN_API_KEY` (`X-Admin-Key`) | aceita nas rotas `/v1/admin/...` | a aplicação **não sobe** com ela definida; na requisição a chave não é lida |
| `ADMIN_HABILITADO` | liga as rotas `/v1/admin/...` | igual: desligado, as rotas respondem 404 para todos |
| `ADMIN_API_TOKEN` (`X-Admin-Token`) | cria e lista empresas (`/v1/tenants`) | igual; serve para criar a **primeira** empresa |

Código: `app/core/config.py::validar_ambiente_de_execucao` (arranque), `app/api/admin_operador.py` (rotas),
`app/api/admin_auth.py` (bootstrap). Testes: `tests/test_admin_producao.py`.

## Como o operador administra em produção

1. **Primeira empresa**: `POST /v1/tenants` com `X-Admin-Token` (`ADMIN_API_TOKEN`). Ela é a empresa da operação.
2. **Provedor de identidade**: configure `OIDC_ISSUER`, `OIDC_AUDIENCE` e `OIDC_JWKS_URL` (ou `OIDC_CHAVE_PUBLICA`).
   O token da pessoa traz o tenant no claim `OIDC_CLAIM_TENANT` (padrão `tenant`) = id da empresa da operação.
3. **Papel `SUPER_ADMIN`**: na primeira vez que o operador chama a API com o token, o usuário é criado em
   `usuarios`. O vínculo com o papel de sistema `SUPER_ADMIN` (tabela `usuario_papeis`) é ato de banco, feito
   uma vez por quem opera o banco — papel de plataforma só `SUPER_ADMIN` concede pela API
   (`app/rbac/autorizacao.py::pode_conceder`).
4. **Administrar**: chame as rotas de plataforma com `Authorization: Bearer <token>` — replay de DLQ, revogar chave,
   habilitar produção por modelo (`PUT /v1/admin/tenants/{id}/producao`), papéis do tenant na DC-e
   (`PUT /v1/admin/tenants/{id}/papeis-dce`), credenciais e situação de consumidores,
   criar e listar empresas. Token sem `SUPER_ADMIN` ativo recebe 403 `ESCOPO_INSUFICIENTE`; o `TENANT_ADMIN` também,
   inclusive para ligar a produção da própria empresa.
   - **MFA recente** (ADR-014, `docs/DECISOES.md`): toda rota de plataforma grava ou lê dado de outras empresas, então
     o token precisa provar dois fatores e trazer `auth_time` dentro de `ADMIN_MFA_JANELA_MINUTOS` (padrão 15). Sem
     isso, 403 `ESCOPO_INSUFICIENTE` com "operação crítica exige autenticação forte recente".
   - **O que prova dois fatores:** `amr` com `mfa`, ou com métodos de dois tipos diferentes (RFC 8176: conhecimento,
     posse ou biometria), como `["pwd","otp"]`. `["pwd"]` é um fator só e é recusado. Provedor que informa MFA por
     `acr`: cadastre os valores dele em `OIDC_ACR_MFA` (separados por vírgula); sem cadastro, `acr` não vale.
   - **`iat` não substitui `auth_time`:** token renovado em silêncio teria hora nova com um MFA antigo.
   - Com `ADMIN_HABILITADO=false`, todas as rotas de plataforma respondem 404, também para o `SUPER_ADMIN` e também
     em `/v1/tenants`. O `X-Admin-Token` não abre rota `/v1/admin/...` (404).
5. Com o `SUPER_ADMIN` funcionando, o `ADMIN_API_TOKEN` pode ser apagado do ambiente: `/v1/tenants` passa a aceitar
   só o token de identidade.

## Desenvolvimento e teste

Nada muda fora de produção: `X-Admin-Key` com `ADMIN_HABILITADO=true` e `ADMIN_API_KEY`, e
`ADMIN_BOOTSTRAP_ABERTO=true` (o `tests/conftest.py` liga a flag) continuam valendo. O `SUPER_ADMIN` pelo token
também vale fora de produção, para ensaiar o caminho de produção.

## Produção desligada depois de emitir

Desligar um modelo em `PUT /v1/admin/tenants/{id}/producao` barra tudo que **transmite** daquele modelo em produção:
emissão nova, cancelamento, carta de correção, encerramento, demais eventos, inutilização e contingência. É a mesma
regra da NFS-e, mantida de propósito: com a produção desligada, cancelar ou corrigir uma nota de produção também
espera o operador religar. O que **não** é barrado é a repetição de um pedido já resolvido (mesma
`Idempotency-Key`, mesma chave, evento já registrado, contingência já autorizada): devolver o resultado gravado não
transmite nada (`tests/test_producao_trava.py::test_repeticao_devolve_o_gravado_com_a_producao_desligada`).

## Limites conhecidos

- O vínculo `SUPER_ADMIN` inicial não tem rota de API (de propósito: quem concede papel de plataforma já precisa
  tê-lo).
