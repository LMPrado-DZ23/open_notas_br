# Publicar no PyPI — procedimento (não automatizado ainda)

O workflow de release **não publica** no PyPI. Isso é decisão deliberada enquanto o Trusted Publisher não
existir do lado do PyPI: publicar exige conta, 2FA e configuração que **só o mantenedor** pode fazer.

## O que já está pronto neste repositório

| Item | Estado |
|---|---|
| `pyproject.toml` com `name`, `version`, `description`, `license`, `readme`, `classifiers`, `requires-python` | ✅ |
| Ambiente `pypi` no GitHub com **required reviewer** (`LMPrado-DZ23`) | ✅ criado via API |
| Versão ancorada no manifesto do release-please (`0.2.0` → próxima) | ✅ |
| Workflow de publicação | ⛔ **não existe** — ver abaixo |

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

## Passo 3 — só então adicionar o job de publicação

Acrescentar ao `.github/workflows/release-please.yml`:

```yaml
  publish:
    needs: release-please
    if: needs.release-please.outputs.release_created == 'true'
    runs-on: ubuntu-latest
    environment: pypi            # pausa e exige aprovação do reviewer
    permissions:
      id-token: write            # OIDC: sem token, sem segredo
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install build
      - run: python -m build
      - uses: pypa/gh-action-pypi-publish@release/v1
        # NÃO configure PYPI_API_TOKEN: o OIDC dispensa token e não há segredo para vazar.
```

Para o ensaio no TestPyPI, duplicar o job com `environment: testpypi` e, no passo de publish,
`with: repository-url: https://test.pypi.org/legacy/`.

## Passo 4 — mergear o PR de release

Depois do TestPyPI verde, mergear o PR `chore(main): release X.Y.Z`. Isso cria tag e GitHub Release, e o
job de publish (se já estiver no workflow) publica via OIDC, pausando no ambiente `pypi` para aprovação.

## Por que não fiz isso agora

- O pending publisher exige **login com 2FA no PyPI** — credencial que eu não tenho e não devo pedir.
- Publicar é ação **externa e irreversível** (o nome do projeto e a versão ficam registrados).

Sem esses dois passos, o job de publicação falharia no primeiro release — e um release que falha na
publicação é pior que um release sem publicação.
