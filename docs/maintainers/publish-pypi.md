# Publicar no PyPI — procedimento (não automatizado ainda)

O workflow de release **não publica** no PyPI. Isso é decisão deliberada enquanto o Trusted Publisher não
existir do lado do PyPI: publicar exige conta, 2FA e configuração que **só o mantenedor** pode fazer.

## O que já está pronto neste repositório

| Item | Estado |
|---|---|
| `pyproject.toml` com `name`, `version`, `description`, `license`, `readme`, `classifiers`, `requires-python` | ✅ |
| Ambiente `pypi` no GitHub com **required reviewer** (`LMPrado-DZ23`) | ✅ criado via API |
| Versão ancorada no manifesto do release-please (`0.2.0` → próxima) | ✅ |
| Workflow de publicação | ✅ **existe e está desligado** — job `publish` em `release-please.yml`, atrás da variável `PUBLICAR_PYPI` |

## Passo 1 — registrar o pending publisher no PyPI

Em <https://pypi.org/manage/account/publishing/> (login com 2FA):

| Campo | Valor exato |
|---|---|
| PyPI Project Name | `notasbr` — é o `name` do `pyproject.toml`. **Não** é `open-notas-br` (nome do repositório) |
| Owner | `LMPrado-DZ23` |
| Repository name | `open_notas_br` |
| Workflow name | `release-please.yml` — **só o filename**, sem `.github/workflows/` |
| Environment name | `pypi` — minúsculo, igual ao `environment:` do job |

> O `name` do pacote é `notasbr`, não `open-notas-br`. Se o objetivo for publicar como `open-notas-br`,
> é preciso renomear `[project].name` **antes** do primeiro upload — o nome do PyPI é imutável depois.

## Passo 2 — ensaiar no TestPyPI

1. Conta separada em <https://test.pypi.org> (não é compartilhada com o PyPI).
2. Pending publisher com os mesmos valores, `Environment name: testpypi`.
3. Ambiente `testpypi` no GitHub (sem reviewer, para o ensaio fluir).
4. Rodar o job de ensaio (abaixo) e conferir `https://test.pypi.org/project/notasbr/`.
5. `pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ notasbr`

## Passo 3 — ligar o job de publicação (já existe)

O job `publish` está em `.github/workflows/release-please.yml` e **não roda por acidente**: depende de
`vars.PUBLICAR_PYPI == 'true'` **e** de o release-please ter criado um release de verdade.

Para ligar, na ordem:

```bash
# ensaio no TestPyPI
gh variable set PYPI_ENVIRONMENT       --body testpypi
gh variable set PYPI_REPOSITORY_URL    --body https://test.pypi.org/legacy/
gh variable set PUBLICAR_PYPI          --body true
gh workflow run release-please.yml --ref main

# produção (depois do ensaio verde)
gh variable set PYPI_ENVIRONMENT       --body pypi
gh variable set PYPI_REPOSITORY_URL    --body https://upload.pypi.org/legacy/
```

O job usa `permissions: id-token: write` e `pypa/gh-action-pypi-publish`, fixada pelo SHA do commit (v1.14.3, ramo `release/v1`; o Dependabot propõe
a troca): **nenhum token é
criado**. O `environment` pausa no reviewer configurado (hoje `LMPrado-DZ23`), então nada publica sem
aprovação.

Para desligar: `gh variable delete PUBLICAR_PYPI`.

### Publicar uma versão que já foi lançada

Se o publisher for registrado **depois** de um release, não é preciso criar outro release: o workflow tem
o input `publicar`, que libera o job sem depender de um release novo.

```bash
gh workflow run release-please.yml --ref main -f publicar=true
```

Ele constrói a partir do `main` atual e usa o índice configurado em `PYPI_REPOSITORY_URL`. Como a versão
vem do `pyproject.toml`, confira que ela é a que você quer publicar.

## Passo 4 — mergear o PR de release

Depois do TestPyPI verde, mergear o PR `chore(main): release X.Y.Z`. Isso cria tag e GitHub Release, e o
job de publish (se já estiver no workflow) publica via OIDC, pausando no ambiente `pypi` para aprovação.

## Por que não fiz isso agora

- O pending publisher exige **login com 2FA no PyPI** — credencial que eu não tenho e não devo pedir.
- Publicar é ação **externa e irreversível** (o nome do projeto e a versão ficam registrados).

Sem esses dois passos, o job de publicação falharia no primeiro release — e um release que falha na
publicação é pior que um release sem publicação.
