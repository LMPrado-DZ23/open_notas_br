# ADR 0006 — SAST, auditoria de dependências e SBOM no CI

- **Status**: aceita e implementada
- **Data**: 2026-12-02
- **Contexto**: F0/C1 do novo objetivo exige "varredura de segredos, SAST e auditoria de dependências no
  CI, com ADR se adicionar ferramenta, e SBOM gerado na build". A ADR 0002 já fixava a regra: ferramenta de
  segurança nova entra com justificativa e gatilho de saída, não por entusiasmo.
- **Decisão pendente de**: nada — decisão técnica dentro do escopo do F0.

## Problema

O gate tinha **uma** verificação de segurança: `scripts/verificar_segredos.py` (segredos no índice do git).
Não havia análise estática de código (SAST) nem auditoria de vulnerabilidades conhecidas nas dependências
(`pip check` só detecta conflito de versão, não CVE), e não havia SBOM — sem inventário, resposta a
incidente de supply chain vira arqueologia.

## Decisão

Três ferramentas, todas em `[project.optional-dependencies].dev`:

| Ferramenta | Papel | Onde roda | Falha quando |
|---|---|---|---|
| **bandit** | SAST de Python: `exec`, `eval`, `subprocess`, XML inseguro, bind, `pickle`… | **gate** (offline) e CI | achado de severidade **média ou maior** |
| **pip-audit** | vulnerabilidades conhecidas (OSV/PyPI advisory) nas dependências instaladas | **CI** (precisa de rede) | qualquer vulnerabilidade conhecida |
| **cyclonedx-py** | SBOM CycloneDX do ambiente | **CI**, publicado como artefato | erro de geração |

Por que o `bandit` está no gate e o `pip-audit` não: SAST é offline e determinístico; auditoria de
dependência depende de base externa e deixaria o gate refém de rede. O CI cobre o que o gate não cobre.

## Justificativas no código (`# nosec`)

Achados legítimos que **não** são vulnerabilidade recebem `# nosec <ID>` na própria linha, com o motivo no
comentário imediatamente acima — nunca um `# nosec` genérico. Foram quatro no F0:

1. `app/core/config.py` — `api_host = "0.0.0.0"` (B104): bind dentro do container; a exposição é decidida
   pelo Compose/rede. Trocar para loopback quebraria o `docker compose`.
2. `app/nfse/dps.py` e `app/nfse/errors.py` — `ET.fromstring` (B314) em XML **gerado por este código**, não
   em entrada de terceiro.
3. `src/notasbr/xml_util.py` — `ET.fromstring` (B314) depois de recusar `DOCTYPE`/`ENTITY` e impor limite de
   tamanho: a guarda é a defesa.

Regra: se o motivo deixar de valer (o XML passar a vir de fora, o host virar público), o `nosec` sai.

## Consequências

- Positivo: PR passa a ser barrado por SAST e por CVE conhecida, não por disciplina.
- Positivo: SBOM permite responder "esta versão usa o pacote X?" sem adivinhação.
- Negativo: mais uma instalação no `dev` (três pacotes) e um passo de CI a mais.
- Negativo: `pip-audit` pode ficar vermelho por CVE recém-publicada em dependência transitiva. A resposta é
  atualizar ou registrar risco aceito com prazo — **não** desligar a checagem.

## Gatilho de saída

Se `pip-audit` ou `bandit` passarem a gerar ruído crônico (falso-positivo recorrente sem correção possível),
a decisão volta para ADR nova. Desligar por conveniência não é opção: a regra do projeto proíbe reduzir
controle para deixar o gate verde.

## Alternativas descartadas

- **Só Dependabot/CodeQL**: não é local, não roda no gate, e não produz SBOM.
- **`safety` em vez de `pip-audit`**: exige conta/credencial para a base completa; `pip-audit` usa OSV/PyPI
  sem cadastro.
- **SBOM só na release**: perderia o inventário de PRs de feature; o custo de gerar em cada CI é baixo.
