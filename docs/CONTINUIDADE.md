# Continuidade — onde o projeto está e como retomar

> Documento de handoff vivo. **PLANO.md** é intenção; **docs/ESTADO.md** (e a matriz de capacidades) é
> estado medido; este arquivo diz **o que fazer agora**. Atualizar ao fim de cada fase.
>
> Última atualização: **2026-12-10** · Agente: **Claude** · plano vigente V7, SHA-256 `43AE8294EB60B903C88D7BFBA4C4A2C0EFB212E25D8E8432C963DA96CB6848D9`.
>
> Fechamento obrigatório de cada bloco: registrar somente o estado verificado em `docs/CONTINUIDADE.md` e na matriz afetada; atualizar `lab/painel/dados.json`, regenerar `painel-OpenNotas.html` com `OPEN_NOTAS_RAIZ` apontando para esta worktree e rodar os testes do painel. O painel é derivado; não alterar percentual sem recalcular a fonte.

## Agora — V7 / E1 — 2026-12-10 (Claude)

Agora: E1 matriz universal | branch `claude/v7-e1-matriz-universal` (parte de `codex/v7-e1-universal-matrix@9ab4797`) | PR e CI: ver o PR desta branch | aceite: matriz gerada, gate com drift e percentual publicado (31/193 = 16,06%) | próximo: E0 contrato `/v2` (branch local `dz23/contrato-v2`, outra sessão), eventos MDF-e e CT-e OS 67 em worktrees | bloqueios: WIP antigo (E2–E4) não está nesta máquina.

- Papéis desde 2026-12-10: Claude constrói e integra; Codex e DeepSeek só revisam. Ver `docs/MASTER_MISSION_V7-EMENDA-01.md`.
- Percentual: células concluídas / aplicáveis cadastradas. O recorte por UF, município e ambiente não multiplica o denominador (Emenda 01, seção 2).

## Histórico — V6/M0 — 2026-12-09

### Lote M0-A13 — override NFS-e restringido

- A auditoria independente confirmou que o `main@6a5d6d7` aceitava host override HTTPS arbitrário quando a flag estava ligada e permitia ativar essa flag em produção. A correção está no commit `9299913ad2e24aa7e1ac1d4ba199bfd7c56bda4e` da branch `codex/nfse-override-allowlist-20261209`.
- Produção agora recusa `SEFIN_PERMITIR_HOST_NAO_OFICIAL=true` no startup e no construtor do cliente. Hosts oficiais foram reduzidos a SEFIN/ADN concretos dos dois ambientes. Override exige HTTPS, hostname exato de `SEFIN_HOSTS_OVERRIDE_ALLOWLIST`, sem userinfo, porta inválida/vazia, trailing dot, IP ambíguo ou zona IPv6. IP literal só aceita endereço global canônico e explicitamente allowlisted. A validação ocorre antes de `client.request`.
- V5.1 e V6 foram incorporadas byte a byte em `docs/MASTER_MISSION_V5.md` e `docs/MASTER_MISSION_V6.md`; SHA-256: V5.1 `42E51CC40C4AE0AF7F80209AA2FA7ED9D676CD16F0732A7C7E2C4739D15126C8`; V6 `EBD09D949A0DD190E608D6D981A64698AFE4F68875D021B35FC05C7C90BF27BB`. O registro estruturado fica em `docs/LOT-M0-A13-20261209.json` e `docs/LOG.jsonl`.
- Gate local `scripts.check_ci --tudo`: **exit 0**, 4.373 passed, cobertura 100,00% (18.190 statements/3.750 branches), 6 warnings, Alembic sem drift. Banco de teste e de migrations foram exclusivos (`notasbr_codex_a13_gate3_20261209*`) no container `open-notas-ci-candidate-20261208`; `basetemp` também ficou fora do checkout. Gate rápido após commit: exit 0. PR/CI remotos ainda não executados.
- DZ23 não implementou nem testou: DeepSeek Flash devolveu `response_invalid`/sem conteúdo; fallback Gemini Flash Lite trouxe proposta incompleta que foi descartada; Z.AI GLM-5.3 retornou apenas `#`. A implementação e os testes foram feitos pelo Codex. O subagente Codex Wegener fez revisão somente leitura, que detectou subdomínios oficiais amplos e porta vazia; ambos foram corrigidos e cobertos.
- Limite não verificado: DNS de hostname allowlisted não foi resolvido/pinado nos testes. A configuração é administrativa para espelho e o cliente mantém TLS; não declarar segurança contra comprometimento do DNS. Nenhuma conexão fiscal, certificado ou transmissão ocorreu.
- Próximo: conferir árvore limpa, publicar branch como PR draft e acompanhar CI remoto até verde; manter M0 aberto e não integrar antes dos checks verdes.

EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` com bancos dedicados e `PYTEST_ADDOPTS=--basetemp=<diretório externo exclusivo>` -> exit 0; 4.373 passed, 100,00%, migrations sem drift.
EVIDENCE: `pytest tests/test_nfse_contrato.py tests/test_mock_em_producao.py tests/test_ultimos_ramos.py` no DB exclusivo -> 108 passed; Ruff e `git diff --check` -> exit 0.
EVIDENCE: `Get-FileHash docs/MASTER_MISSION_V5.md` e `docs/MASTER_MISSION_V6.md` -> hashes V5.1/V6 acima; cópias correspondem ao checkout preservado.

### Histórico — PR #155 e CI pós-merge

### Histórico — situação do PR #155 e CI pós-merge

- PR #155 foi squash-merged em `main@aba553de611ccaba2d0513b780ba35c2d1ba2149` às 10:33:41Z. CI do head `2319deb946b742a09f3165e38cc1eab379eba7e2`, run `48280297121`, terminou `success` nos três jobs: 4.343 testes passaram, 1 foi pulado, cobertura 100,00% e Alembic sem drift.
- CI pós-merge `48282392405`, no SHA `aba553de611ccaba2d0513b780ba35c2d1ba2149`, terminou **success** nos três jobs. Testes: 4.343 passaram, 1 foi pulado, 6 warnings; cobertura 100,00% (18.139 statements/3.728 branches); migrations sem drift. M0 permanece aberto pela reconciliação de branches e worktrees.
- Painel externo regenerado após o merge para refletir o estado verde; `tests/test_painel.py` passou 13/13.
- Próximo passo: continuar a reconciliação M0 agrupando branches e worktrees por SHA, PR, diff e migration graph; preservar os candidatos CT-e desacordo e MDF-e eventos por colisões entre worktrees.
- Nenhuma nota fiscal foi transmitida e nenhum certificado foi usado.

EVIDENCE: `gh pr view 155 --json state,mergedAt,mergeCommit,headRefOid` -> PR `MERGED`, merge `aba553de`, head `2319deb`.
EVIDENCE: `gh run view 48280297121 --repo LMPrado-DZ23/open_notas_br` -> `success`, 3/3 jobs, 4.343 passed, 1 skipped, 100,00%, migrations sem drift.
EVIDENCE: `gh run view 48282392405 --repo LMPrado-DZ23/open_notas_br --json status,conclusion,headSha` -> `completed/success`, head `aba553de`; log -> 4.343 passed, 1 skipped, cobertura 100,00%, migrations sem drift.
EVIDENCE: `Python312\python.exe -I -m pytest -q --basetemp <temp exclusivo> C:\Users\lmpra\Documents\deepseek-harness\default-workspace\lab\painel\tests\test_painel.py` -> 13 passed; `gerar-painel.py` -> exit 0, 36 tarefas renderizadas.

### Atualização — inaplicabilidade da inutilização CT-e 4.00

- Lote local `52d5aac8d3b09a76a7f84fcf392434b86f1951c3` classifica somente CT-e modelo 57, leiaute 4.00, como `NOT_APPLICABLE` para inutilização. MOC 4.00/NT 2023.001 v1.03 e pacote oficial PL_CTe 4.00 estão preservados com hashes em `sources/manifest.yaml`; a célula da matriz e `R-017` foram atualizados. NF-e/NFC-e não foram afetadas.
- O helper de testes agora aceita nomes PostgreSQL isolados por checkout (`TEST_DATABASE_NAME` e `BANCO_MIGRACOES`) e recusa identificadores inválidos, evitando reutilizar os bancos de outra worktree. Nenhum banco antigo foi apagado ou alterado.
- Verificação local: `scripts.check_ci` (gate rápido) passou; `alembic check` passou no banco isolado. `tests/test_suporte.py` + `tests/test_migration_roundtrip.py`: 11 passed. A suíte integral, antes da última correção do banco dedicado, terminou com 4.338 passed e 1 falha no roundtrip por revision antiga `0040`; o caso corrigido passou isoladamente. A suíte integral ainda não foi repetida depois dessa correção; CI remoto é necessário para confirmar o SHA final.
- DZ23 `gemini:gemini-3.1-flash-lite`, request `6e88fafc-0609-445a-9b86-620d15ad1cae`, recebeu papel backend e devolveu proposta textual parcial. Não editou arquivos nem executou testes; Codex aplicou e verificou o diff.
- Histórico de antes da integração: esta branch foi publicada como PR draft #155, teve CI verde e foi squash-merged; o estado vigente e o CI pós-merge estão registrados acima.

EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci` -> exit 0, todos os checks rápidos passaram no lote local.
EVIDENCE: `alembic check` com `DATABASE_URL` no banco exclusivo `notasbr_cte_m0_20261209` -> “No new upgrade operations detected”.
EVIDENCE: `pytest --basetemp ... tests/test_suporte.py tests/test_migration_roundtrip.py` -> 11 passed no banco de roundtrip exclusivo `notasbr_cte_m0_migrations_20261209`.
EVIDENCE: `scripts.check_ci --tudo` antes da correção de isolamento final -> 4.338 passed, 1 falhou (`test_migration_0016_e_reversivel`, DB fixo já em revision 0040), cobertura 100%; a correção foi validada focadamente, full rerun pendente.

- PR #152 foi integrado por squash em `20624a2def7edd254796d7a9d683abc489a2d6b0`. O CI do head e o CI pós-merge `48240725218` passaram em todos os três jobs. Resultado do pós-merge: 4.333 passed, 1 skipped, 6 warnings, cobertura 100,00% (18.139 statements/3.728 branches) e Alembic sem drift. O conteúdo integrado adiciona CNAE IBGE com hash, oráculo de teste DANFSe MIT, validações E0330 e documentação NFS-e; não houve transmissão fiscal ou uso de certificado.
- O painel externo `lab/painel/painel-OpenNotas.html` foi regenerado após cada bloco; última verificação: `tests/test_painel.py` 13 passed. O percentual universal V6 permanece não calculado.
- Snapshot M0 em 2026-12-09: 38 worktrees, 37 sujas e 1 limpa, 21 branches locais na captura; raiz `fix/painel-derivado-nao-envelhece` com 177 caminhos. Há 688 entradas de status em 426 caminhos únicos, 151 sobreposições (24 fingerprints base→working idênticos, 127 divergentes). O snapshot path-only e fingerprints estão preservados em `C:\Users\lmpra\Documents\deepseek-harness\default-workspace\_open_notas_br-preserved-2026-12-08\m0-inventory-20261209` com SHA nos arquivos `SHA256.txt`, `PATH-SHA256.txt` e `CONTENT-SHA256.txt`. A captura precede esta branch documental.
- Recontagem M0 capturada antes do merge do PR #153: 38 worktrees (37 sujas/1 limpa), 22 branches locais e 177 caminhos sujos na raiz. O mapa branch/worktree/PR foi capturado com HEAD `4bf37a5` e preservado em `branch-worktree-pr-map-20261209.csv` (SHA-256 `0FF829275371EBCCBE9BF5180D7A4B8FD301C4B160228E37C0F4DF7DEFE056B3`). Várias branches têm HEAD ancestral de `origin/main`, mas seus worktrees seguem sujos; não são descartáveis por esse critério.
- PR documental #153 foi squash-mergeado em `ac9f0ed69e2c1416a42bb37998914a6dd8f57211` após CI verde no head `c1643c2` (run `48248072890`, 3/3 jobs). O CI pós-merge `48249713864` foi iniciado no SHA `ac9f0ed` e ainda estava em execução nesta atualização.
- Auditoria detalhada das migrations: o CSV `alembic-revision-collisions-detail-20261209.csv` preservado no inventário tem 538 linhas e SHA-256 `6449412B55AE67383B3BB03D85CBFBDCC38DDB292FBF8766BCC9077D8BC39768`. O marcador `UNTRACKED_OR_ABSENT` não representa blob commitado. Excluindo-o, há um único blob commitado para revision `0033` (`0033_nfce_cancelamento_evento_preparado.py`, `0033 -> 0032`); as alternativas `0033` e os candidatos `0034`–`0040` vistos na varredura estão em working trees sem commit correspondente. Não houve acesso a bancos implantados, renumeração ou remoção de WIP.
- O WIP de rate limit `a02-ratelimit-final` permanece preservado, não promovido: 44 testes focados, Ruff, formatação, mypy e diff check passaram; o HEAD `7d52139` é ancestral e está cinco commits atrás de `origin/main@20624a2`, não tem `uv.lock` e ainda requer portabilidade e gate integral. Cópia/hash em `...\\m0-inventory-20261209\\preserved-worktrees\\a02-ratelimit-final`.
- DZ23: `deepseek:deepseek-flash` retornou `response_invalid`; fallback efetivo `gemini:gemini-3.1-flash-lite` deu parecer estático, sem editar/testar. Em migrações, `qwen_token_plan:qwen3.8-max` expirou duas vezes e fallback `gemini:gemini-3.1-flash-lite` recomendou aguardar o histórico dos bancos; não houve edição nem consulta externa. Codex conferiu os achados no código e descartou alegações sem comprovação.
- Próxima ação: confirmar CI pós-merge `48249713864`; seguir M0 agrupando WIPs por base, diff, PR e migration graph. Preservar todos os worktrees sujos; não remover por nome/ancestralidade apenas. Atualizar a matriz universal somente com evidência. Nenhuma transmissão ou certificado.

EVIDENCE: `gh pr view 152 --json state,mergeCommit` + `gh run view 48240725218` -> PR merged em `20624a2`; CI `success`, 4.333 passed/1 skipped, 100,00%, Alembic sem drift (`#152`, run `48240725218`).
EVIDENCE: `git worktree list --porcelain`, `git status --porcelain --untracked-files=all` por worktree e inventário externo -> 38 worktrees, 37 sujas/1 limpa; 21 branches na captura; raiz 177 caminhos (`worktree-reconciliation-20261209.csv`, SHA-256 `660C3D4FC53A696AC660D0B331480E1DA008B3E922BCB32939232B06FB5E1D1E`).
EVIDENCE: fingerprints path/base/working tree -> 151 paths sobrepostos; 24 pares iguais, 127 divergentes; `app/api/v1/nfce.py` varia em oito worktrees (`overlap-content-groups-20261209.csv`, SHA-256 `981AEFF1CD6F2115FB1FD1E0D8460A9959D7379AA879F1737858AE24CE3FDD8C`).
EVIDENCE: `gh pr view 153 --json state,mergeCommit` + `gh run view 48248072890` -> PR #153 integrado em `ac9f0ed`; CI do head terminou `success` (3/3). `gh run view 48249713864` -> CI pós-merge `in_progress` no mesmo SHA.
EVIDENCE: `Import-Csv alembic-revision-collisions-detail-20261209.csv` agrupado por revision, excluindo `head_blob=UNTRACKED_OR_ABSENT` -> um blob commitado para `0033`; candidatos `0033` alternativos e `0034`–`0040` sem migration commitada nas worktrees varridas. CSV SHA-256 `6449412B55AE67383B3BB03D85CBFBDCC38DDB292FBF8766BCC9077D8BC39768`.
EVIDENCE: `python -I gerar-painel.py` + `python -m pytest -q tests/test_painel.py` -> painel regenerado; 13 passed (`lab/painel`).

## 0.7. Lote CNAE/DANFSe e backlog fiscal (integrado ao main)

- CNAE IBGE: snapshot bruto de 1.332 subclasses com manifesto SHA-256 e verificador integrado ao CI.
- Oráculo DANFSe: `@notaas/danfse-viewer@1.0.13` MIT isolado em job Node; fixture XML sintética e teste de campos/renderização.
- Catálogo de rejeições NFS-e cobre orientações E1235, E0237, E0314 e E0330; as condições E0008/E0237/E0314/E0330 foram cotejadas com Anexo VI v1.04.02/NT009 v1.02. URLs/XSD ativos de v1.02 continuam não confirmados.
- E0330: `DpsInput` agora representa endereço estrangeiro, intermediário, `cPaisPrestacao` e `comExt`; a regra exige `comExt` para os quatro gatilhos oficiais quando `tpEmit=1`. Regra e XML foram validados apenas contra XSD oficial local 1.01, com dados sintéticos; isso não comprova aceitação por endpoint v1.02 nem pela SEFIN.
- EVIDENCE: `uv run --isolated --extra app --extra dev pytest -q --no-cov -o addopts='' tests/test_dps_validacao.py tests/test_schema_dps.py` -> 58 passed; cobre quatro gatilhos E0330 e DPS sintética com tomador estrangeiro, intermediário e `comExt` válida no XSD local.
- EVIDENCE: `check_ci --tudo` inicial após E0330 -> 4.317 testes passaram, mas cobertura total 99,94% (< 100%); `coverage report -m app/nfse/dps.py` identificou sete linhas/caminhos sem cobertura (`282, 287, 323, 357, 359, 361, 369`). Adicionadas regressões para tpEmit/país inválidos, cada campo obrigatório de `comExt` e endereço estrangeiro inválido; revisão independente confirmou a ordem de validação e o uso de `comExt` válido para alcançar os ramos de endereço.
- EVIDENCE: execução subsequente de `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` com PostgreSQL ativo de ponta a ponta -> exit 0, “Todas as checagens passaram”; 4.334 passed, 6 warnings, 100,00% de cobertura (18.139 statements, 3.728 branches), Alembic “No new upgrade operations detected”. Basetemp externo `_pytest-final-gate-20261209c`. Não houve transmissão ou uso de certificado fiscal.
- Anexo VI v1.04.02 baixado do link oficial RTC e agora versionado em `sources/oficiais/anexovi-leiautesrn_rtc_ibscbs-v1-04-02-nt009.xlsx` (297.879 bytes, SHA-256 `5c585d80f6c789bd0180131ae526829ced4a4833d89c7d0c323be8965c319697`), com entrada `F-ANEXO-VI-RN-1.04.02` no manifesto. `R-012` agora rastreia a versão nova; a antiga permanece registrada como histórica.
- O portal atual confirma NT009 v1.02 e Anexo VI v1.04.02 publicados. O comunicado previu os Releases 1–3 em Produção para 08/12, mas a página de atualizações consultada em 08/12 ainda listava Release 3 em Produção Restrita em 07/12; portanto, endpoints e XSD ativos em Produção permanecem não confirmados. Nenhum endpoint fiscal foi chamado.
- Gemini 3.1 Flash Lite via DZ23 recebeu a execução de registro do XLSX, mas retornou apenas uma proposta textual e não alterou a worktree. Codex aplicou a entrada no manifesto, referências e backlog, atualizou `scripts/rastreabilidade.py` e regenerou `docs/RASTREABILIDADE.md`.
- EVIDENCE: hash do XLSX conferido contra manifesto (297.879 bytes); leitura XML do XLSX confirmou E0237 na aba `RN DPS_NFS-e`, linha 357, E0314 linha 451 e E0330 linha 465.
- EVIDENCE: `python -m scripts.gerar_rastreabilidade --check`, validação YAML+hash, `git diff --check` e `python -m scripts.check_ci` -> exit 0; todas as checagens estruturais passaram.
- M-F11: plano diferencial iniciado; falta mapear casos normativos executáveis, capacidade do motor e integração real dos oráculos. O arquivo JSON sugerido por DZ23 não existe e a resposta não cobre a matriz solicitada, portanto foi rejeitada.
- EVIDENCE: `npm ci --ignore-scripts --prefix tests/danfse_oracle` e `npm test --prefix tests/danfse_oracle` -> exit 0, parser/HTML comparados com fixture sintética.
- EVIDENCE: `ruff check`, `ruff format --check`, `pytest -q --no-cov tests/test_cnae_manifest.py tests/test_danfse.py tests/test_nfse_errors.py`, `scripts.check_cnae_manifest` e `git diff --check` -> exit 0; CNAE 1.332 registros, hash conferido.
- EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` com `TEST_DATABASE_URL=postgresql+asyncpg://notasbr:notasbr@127.0.0.1:55435/notasbr` e `DATABASE_URL=postgresql+asyncpg://notasbr:notasbr@127.0.0.1:55435/notasbr_test` -> exit 0, “Todas as checagens passaram”; Alembic sem operações pendentes. PostgreSQL temporário isolado `open-notas-ci-candidate-20261208`.
- EVIDENCE: suíte integral -> 4.310 passed, 6 warnings, cobertura 100,00% (18.055 statements, 3.696 branches), 1.845,99 s. Dois `RuntimeWarning` de limpeza async observados no contexto da suíte foram reexecutados com `-W error::RuntimeWarning`: 2 passed, exit 0, sem reprodução. Permanecem avisos Starlette/testes de fixture nos logs da suíte.
- EVIDENCE: pytest deixou 104 fixtures temporárias (1.240.433 bytes) numa pasta top-level mutilada `Users...pytest-full-isolated...`; conteúdo foi movido para fora do checkout com hashes conferidos, manifesto SHA-256 `9F8098DB73EC97AD0C0A7DF493A1A14FDF8371413A5CE27150881E2B91BD082B`. `.gitignore` agora cobre `/.pytest-*/`, `/.pytest-codex-*/`, `/_pytest-*/`, `Users*Temp*/` e `Users*pytest*/`.
- EVIDENCE: snapshot M0 externo `codex-current-worktrees-20261208.csv` (SHA-256 `057B854D61D93D4DA47999FF795C7E60F922FCC860580D61CDC44FA6C9ECDD9B`) -> 38 worktrees/38 sujas, 18 detached, 21 branches; detalhamento expandido de 747 ocorrências/480 caminhos únicos e relação com PR/main preservados em CSVs adjacentes. O WIP da raiz tem 177 caminhos (104 modificados, 73 novos); não houve remoção de worktree.

## 0.6. Fatia NFC-e — preparação local assinada do evento 110111

- `POST /v1/nfce/{chave}/cancelamento/preparar` usa certificado A1 ativo do tenant para montar, assinar e validar
  localmente `envEvento` no XSD oficial; exige intenção prévia e protocolo autorizado, confere chave/CNPJ/ambiente,
  persiste o XML e o fingerprint SHA-256 do certificado.
- A operação não importa o serviço de transporte de eventos, não envia XML, não grava `NfeEvento` e não altera
  `FiscalDocument`. A resposta expõe somente a marca e o horário da preparação; autorização e protocolo permanecem
  falsos/nulos. Repetição preserva bytes e horário.
- Certificados de teste gerados em memória nos testes; nenhum certificado real foi aberto e nenhuma transmissão ocorreu.

EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` -> exit 0; 4299 passed,
6 warnings, cobertura linha/ramos 100,00% (18053 statements, 3694 branches), migration 0033 sem drift.
Ambiente de teste PostgreSQL/Redis temporário isolado em loopback.
EVIDENCE: suíte inclui assinatura RSA-SHA1 verificada independentemente com PKCS#12 sintético em memória, XSD,
idempotência e `FiscalDocument` inalterado. O SDK Python e TypeScript apontam para a nova rota.
EVIDENCE: PostgreSQL isolado `127.0.0.1:55439/open_notas_migration`: `alembic upgrade head` -> revisões 0001–0033
aplicadas; `alembic check` -> nenhuma operação pendente; `alembic heads` -> `0033 (head)`.

### DZ23

- DeepSeek Chat fez triagem QA estática sobre os erros anteriores de `tmp_path`, o teste de health e a chamada SDK.
  Não executou comandos nem alterou arquivos; seu diagnóstico não foi tratado como evidência. A reprodução confirmou
  que o erro de `tmp_path` vinha de `--basetemp` apontado a diretório inexistente/malformado; a suíte passou com um
  diretório de teste criado explicitamente. O health passou em execução isolada e na suíte integral com Redis próprio.
- Gemini 3.8 Flash revisou estaticamente segurança, tenant, chave/XML, certificado e ausência de transporte e retornou
  `NENHUM_ACHADO_COMPROVADO`. Não executou testes nem alterou arquivos.
- Codex implementou, auditou o diff e executou todos os gates e a suíte integral. Nenhum documento foi transmitido;
  nenhum certificado real foi utilizado.

## 0.5. Fatia NFC-e — endpoint de inutilização por modelo

- Corrigida a seleção do endpoint em `POST /v1/nfe/inutilizacao`: agora usa o modelo do pedido (`55` ou `65`).
  Antes, um pedido `65` podia selecionar o endpoint `55` apesar de existir registro separado para NFC-e.
- Teste de rota com transporte falso verifica URL de modelo 65 e `mod=65` no XML; o caso existente de modelo 55
  preserva a compatibilidade. Sem chamada SEFAZ ou certificado real.
- A matriz marca NFC-e/inutilização como `IMPLEMENTED · TESTED_LOCAL · CREDENCIAMENTO`: usa retorno sintético,
  portanto não é evidência de integração nem de homologação.

EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` -> exit 0;
4281 testes, 6 warnings, cobertura de linha e ramo 100,00%; migrações sem drift.
EVIDENCE: DZ23 DeepSeek Chat propôs diff do lookup por modelo; Gemini 3.8 Flash revisou o diff final e retornou
`NENHUM_ACHADO_COMPROVADO`. Codex aplicou, corrigiu a classificação da matriz e executou os gates.
EVIDENCE: `git diff --check` -> sem whitespace errors.

Limite: ainda sem CI remoto desta branch; aguardando hook normal, commit, PR e CI. O fluxo não foi exercido contra
autorizador, certificado A1 real ou produção.

## 0.4. Fatia D3 — integridade de reconciliação (self-verified local)

- O `procNFe` já era validado contra XSD/XMLDSig no `main`; esta fatia corrigiu ambiente consultado divergente do ambiente persistido, aplicação de recibo em modelo/tipo indevido, parse inseguro, ausência de limite de tamanho e isolamento de XML malformado por item.
- A revisão independente também comprovou que respostas tardias `217`/`204` podiam rebaixar o status após uma autorização persistida. `reconciliar` agora recusa reconsultar documento com protocolo/XML autorizado e `aplicar_recibo` ignora esses itens, preservando o artefato fiscal.
- `EVIDENCE: pytest focado pós-correções -> 73 passed, exit 0; suíte integral -> 4280 passed, 6 warnings, cobertura linhas/ramos 100,00%, exit 0`.
- `EVIDENCE: scripts.check_ci --tudo` -> lint, formatação, mypy (270 fontes), segredo (nenhum em 1273 arquivos), Bandit, pip check, OpenAPI, Postman, 174 XSD, DPS, catálogo fiscal, docs/matrizes, Alembic e suíte completa passaram no PostgreSQL descartável `127.0.0.1:55439`.
- O instalador do hook foi ajustado para worktrees (`git rev-parse --git-path hooks`) e prefere `uv run --isolated --extra app --extra dev`, mantendo todas as checagens. A execução anterior via `.venv` local ficou excessivamente lenta no Bandit; o gate isolado concluiu normalmente.
- Gemini 3.8 Flash e DeepSeek Chat revisaram a proteção monotônica e não encontraram falha comprovada; uma tentativa DeepSeek Flash foi inválida e o fallback OpenAI apontou a regressão, confirmada pelo Codex e corrigida. Nenhum subagente alterou arquivos ou executou testes.
- Nota operacional: a primeira execução focada ocorreu antes de definir `TEST_DATABASE_URL` e usou o padrão `55434/notasbr_test`, banco de testes distinto de `notasbr`, que o fixture limpa. O conteúdo de teste que existia nesse banco compartilhado pode ter sido apagado; todas as execuções posteriores usaram o PostgreSQL descartável exclusivo em `55439`.
- Nenhuma transmissão fiscal, certificado real ou alteração de migration/contrato. CI remoto ainda pendente; o gate local verde não substitui o CI do PR.

## 0.2. Fatia D7 fechada nesta branch

- `ConflitoCancelamento` agora possui código de catálogo próprio `CANCELAMENTO_NFCE_CONFLITO`, com HTTP 409.
- A rota NFC-e mantém entradas inválidas em `PEDIDO_INVALIDO`/422 e não inclui a justificativa anterior na resposta do conflito.
- O teste de replay com justificativa divergente exige status 409 e código estável; o replay com a mesma justificativa permanece idempotente.

EVIDENCE: `pytest tests/test_nfce_cancelamento.py::test_cancelamento_rejeita_justificativa_diferente_e_fk_cruzada tests/test_catalogo_erros.py tests/test_openapi_sincronizado.py tests/test_gerar_postman.py -q` -> 22 passed.
EVIDENCE: `ruff check app/core/catalogo_erros.py app/api/v1/nfce.py tests/test_nfce_cancelamento.py` -> all checks passed.

Nenhuma transmissão SEFAZ, certificado real ou alteração de D45 foi realizada nesta fatia.

## 0.1. Fatia D45 fechada nesta branch

- D45 corrigido: `inutilizacao_servico.inutilizar` adquire `travar` antes da consulta de existência, usando a chave
  canônica `inutilizacao:<cnpj>:<modelo>:<serie>:<ano>:<numero_inicial>:<numero_final>`.
- O teste concorrente com duas requisições e transporte sintético prova uma única transmissão e respostas `[200, 422]`;
  o caminho sequencial de faixa repetida continua sem transmissão.
- O handler global já mapeia `IDEMPOTENCIA_EM_ANDAMENTO` para HTTP 409; não foi necessário alterar a rota.
- Nenhuma migration, schema ou contrato de `cStat 256` foi alterado. Nenhum certificado real ou endpoint SEFAZ foi usado.
- DeepSeek Chat confirmou a causa e o patch. Qwen não estava registrado no DZ23 (`target_not_allowed`), portanto não foi
  contado como revisor.

EVIDENCE: `python -m pytest --collect-only -q -p no:warnings` -> 4106 testes coletados.
EVIDENCE: `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d45-full` -> exit 0, 6 warnings.

## 0. Fatia D43/D44 fechada nesta branch

- D43 corrigido: `eventos_rtc_servico.registrar` adquire a trava por `(tenant_id, chave)` antes de calcular
  `max(sequencia)+1` e passa a sequência calculada ao XML. O segundo evento do mesmo tipo é enviado com
  `nSeqEvento=2` e `Id` distinto.
- D44 corrigido com a mesma regra em `manifestacao_servico.manifestar`; o teste de rota captura os dois XMLs e exige
  `nSeqEvento=[1,2]`.
- A trava usa o mecanismo PostgreSQL já utilizado pela emissão; `cStat 573`, migrations e transmissão oficial não
  foram alterados. Nenhum certificado real ou endpoint SEFAZ foi usado.
- DeepSeek Chat forneceu análise técnica válida; Gemini Flash retornou `response_invalid` e a contraprova foi feita
  pelo fallback OpenAI GPT-5.6 Luna. Os agentes não editam nem executam: o Codex integrou e verificou.

EVIDENCE: `python -m pytest --collect-only -q -p no:warnings` -> 4105 testes coletados.
EVIDENCE: `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d43-d44-full` -> exit 0, 6 warnings.
EVIDENCE: `gh pr checks 132` -> checks obrigatórios pass; PR #132 integrado antes desta branch.

## 1. Fase atual

### Fatia atual — M1-NFCe-6 — autorização assíncrona e recibo local

- A emissão NFC-e agora aceita `sincrono=false`, monta `indSinc=0` e persiste o `nRec` de retornos de processamento
  no `FiscalDocument`, sem transformá-lo em protocolo ou autorização.
  EVIDENCE: `pytest tests/test_nfce_consulta_recibo.py::test_nfce_assincrona_persiste_recibo_e_simula_consulta` -> passed.
- A consulta local de recibo possui fila idempotente por tenant/chave, FK composta, estados sintéticos e rotas
  `POST/GET /v1/nfce/{chave}/recibo` e `POST .../recibo/simular`; nenhum caminho abre transporte oficial.
  EVIDENCE: `pytest tests/test_nfce_consulta_recibo.py` -> 5 passed.
- A implementação foi desenhada contra o leiaute oficial `consReciNFe/retConsReciNFe`: `nRec` tem 1–15 dígitos;
  a transmissão real, consulta SEFAZ e homologação continuam fora da autorização desta missão.
  EVIDENCE: [MOC 7.0 do CONFAZ](https://www.confaz.fazenda.gov.br/legislacao/arquivo-manuais/moc7-visao-geral.pdf#page=75).

### Auditoria DSH D1–D9 — estado verificável

- D1, D2, D4, D5, D6, D7, D8 e D9 foram corrigidos ou comprovados nesta branch. A implementação principal D3 entrou antes; as lacunas D3-A/B/C foram fechadas na fatia 0.4 acima, aguardando CI remoto.
- D4 também possui bloqueio no gate de arranque: `production` com `simulacao_fiscal_habilitada=True` é recusado.
- A auditoria independente adicionou D10–D12; os patches de retry/replay foram aplicados e passaram nos testes focados.
  EVIDENCE: `pytest tests/test_nfe_retry_apos_timeout.py tests/test_transportes_replay.py tests/test_nfce_consulta_recibo.py tests/test_mock_em_producao.py -q --no-cov` -> 16 passed.
- O DZ23 forneceu pareceres estáticos. Nenhum subagente editou arquivos, executou testes ou chamou SEFAZ.
- A suíte focada de tempo/eventos/NFC-e passou com 139 testes; os testes de fronteira D9 passaram com 59 casos;
  a suíte completa local atual passou com 4104 testes; uma execução anterior com cobertura registrou 100%.
  O gate de qualidade também passou.
  EVIDENCE: `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d5-full-20261205` -> 4104 passed, 6 warnings, exit 0.
  EVIDENCE: execução completa com cobertura anterior -> 4100 passed, 100% coverage.
  EVIDENCE: `python -m scripts.check_ci` -> todas as checagens passaram.

- D5 agora persiste `solicitado_por` e `origem` na intenção `nfce_cancelamentos`; a rota deriva ambos da API key autenticada,
  o corpo não pode forjar a autoria, e linhas históricas recebem a marca explícita `legado`.
  EVIDENCE: `pytest tests/test_nfce_cancelamento.py tests/test_openapi_sincronizado.py -q --no-cov --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d5-contract-2` -> 8 passed.
  EVIDENCE: `alembic upgrade head` + `alembic check` -> 0029→0030 aplicada; nenhuma operação pendente.
- DeepSeek Chat entregou plano backend válido; Gemini Flash entregou contraprova de segurança. DeepSeek Flash teve resposta inválida
  nesta chamada e não foi contado como evidência; nenhum agente editou arquivos ou transmitiu documentos.

### Próxima fatia — M1-NFCe-5 — reconciliação segura e contrato de conflito

- O cancelamento NFC-e foi separado do evento NF-e 55: a rota local exige documento modelo 65 com protocolo,
  persiste uma intenção idempotente por tenant/chave e oferece retorno sintético sem transporte.
- O MOC 7.0 §4.9 registra o evento 110111, `nProt` e `xJust` de 15–255; o CSC permanece restrito ao QR Code.
  A integração oficial, assinatura/envio e homologação não fazem parte desta execução.
- EVIDENCE: `tests/test_nfce_cancelamento.py` -> 7 testes focados da intenção e simulação; gate local de contrato passou.
- Próxima ação após CI verde: auditar a próxima capacidade NFC-e ainda `IN_PROGRESS`/`NOT_STARTED` na matriz atual; seleção da capacidade pendente dessa revisão.

### Checkpoint atual — M1-NFCe-4 — 2026-12-05

- A fila local `nfce_regularizacoes` agora registra a intenção de regularização de NFC-e modelo 65 emitida
  offline (`tpEmis=9`), com estados operacionais separados da prova fiscal em `FiscalDocument`.
  EVIDENCE: `tests/test_nfce_regularizacao.py` -> 13 testes focados passaram.
- O contrato expõe `POST/GET /v1/nfce/{chave}/regularizacao` e
  `POST /v1/nfce/{chave}/regularizacao/simular`; o retorno sintético nunca grava protocolo ou XML autorizado,
  e a rota não abre transporte nem certificado.
  EVIDENCE: `tests/test_nfce_regularizacao.py::test_simulacao_100_nunca_autoriza_documento` -> passed.
- A fila é idempotente por `tenant_id+chave`, e a migration `0027` adiciona FK composta
  `(tenant_id, fiscal_document_id)` para impedir vínculo cruzado mesmo em inserção direta no banco.
  EVIDENCE: `tests/test_nfce_regularizacao.py::test_fk_da_fila_impede_vinculo_cruzado_entre_tenants` e
  `alembic check` -> passed.
- Evidência local final: `python -m scripts.check_ci` -> todas as checagens rápidas passaram; suíte integral
  com `--basetemp` -> **4078 passed, 6 warnings, cobertura 100.00%, exit 0**.
- Nenhuma transmissão à SEFAZ foi feita, nenhum certificado real foi usado para envio e não há
  `HOMOLOGATED`/`PRODUCTION_VALIDATED`. Reenvio oficial e regularização por UF continuam fora desta fatia.

### Checkpoint anterior — M1-NFCe-3 — 2026-12-05

- A consulta/reconciliação NFC-e modelo 65 foi adicionada reutilizando o leiaute oficial de consulta da NF-e,
  mas com endpoint `webservices_sefaz.modelo == "65"`, chave modelo 65 e `FiscalDocument.tipo_documento == NFCE`.
  EVIDENCE: `tests/test_nfce_consulta.py` -> 15 testes focados passaram com PostgreSQL e transporte sintético.
- O caminho não autoriza por `cStat` sozinho: só grava `AUTORIZADA` quando há `protNFe` para a mesma chave e XML
  assinado local; resposta 217 grava `NAO_CONSTA`, e retorno 105 permanece sem autorização.
  EVIDENCE: `tests/test_nfce_consulta.py::test_reconciliar_nfce_autoriza_com_protocolo` e
  `test_reconciliar_nfce_recusa_protocolo_de_outra_chave` -> passed.
- As rotas novas são `GET /v1/nfce/{chave}/situacao` (somente consulta) e
  `POST /v1/nfce/{chave}/reconciliar` (exige escopo e persiste auditoria). Chave modelo 55, tenant alheio,
  tipo de documento divergente e endpoint ausente são rejeitados sem chamada fiscal real.
  EVIDENCE: `tests/test_nfce_consulta.py` -> casos de endpoint, chave, tenant, tipo e auditoria -> passed.
- Nenhuma transmissão à SEFAZ foi feita. Os testes usam somente certificado sintético/fixtures e transporte falso;
  não há `HOMOLOGATED` nem `PRODUCTION_VALIDATED`. Contingência NFC-e e regularização continuam pendentes.
- A falha do CI no teste `test_gerador_nfce_offline_monta_tpemis_chave_e_qrcode_assinado` era uma asserção fixa
  contra `datetime.now()`: o QR mudou do dia 04 para o dia 05. O teste agora injeta `dh_emissao` determinístico;
  o motor fiscal não foi alterado nesta correção.
  EVIDENCE: `python -m scripts.check_ci --tudo` -> todos os gates passaram; `4065 passed`, `6 warnings`,
  cobertura `100.00%`, exit 0.

### Checkpoint anterior — M1-NFCe-2 — 2026-12-05

- A correção da virada de dia foi reproduzida no CI do PR #126: `47450255298` falhou no caso de QR offline porque o QR usava o dia UTC, enquanto `dhEmi` usava Brasília. O gerador agora deriva ambos do mesmo fuso fiscal.
  EVIDENCE: teste determinístico `tests/test_nfe_gerador.py::TestVariantes::test_nfce_qrcode_offline_usa_o_dia_do_fuso_fiscal` -> passed.
- A API agora possui `POST /v1/nfce/emitir`, filtrando explicitamente modelo `65` na tabela `webservices_sefaz`, com escopo explícito, cota, trava/idempotência, certificado do tenant, circuito, auditoria, persistência `Invoice`/`FiscalDocument` e transporte injetável para testes.
  EVIDENCE: `pytest tests/test_nfce_emitir_rota.py tests/test_nfe_pedido.py::TestRotaNfce --cov=app.api.v1.nfce --cov-branch` -> 15 passed, 100%.
- A mesma `Idempotency-Key` vinculada a NF-e 55 é recusada; uma intenção NFC-e sem documento associado retorna `IDEMPOTENCIA_EM_ANDAMENTO` e não reenvia às cegas. Timeout agora persiste o `FiscalDocument` já ligado à `Invoice` em `PROCESSANDO`; circuito aberto grava `ERRO` sem documento e permite retomar a mesma `Invoice` após recuperação.
  EVIDENCE: `pytest tests/test_nfce_emitir_rota.py --no-cov` -> 13 passed, incluindo timeout ambíguo sem reenvio e reprocessamento após circuito aberto.
- Gate estrutural final: lint, formatação, mypy, secret scan, Bandit, pip check, OpenAPI, Postman, XSD, estado, matriz, rastreabilidade e cobertura passaram.
  EVIDENCE: `python -m scripts.check_ci` -> todas as checagens passaram.
- Suíte integral no banco/Redis exclusivos `127.0.0.1:58973`/`58983`: **4049 passed, 6 warnings, 100%, exit 0**.
  EVIDENCE: `C:\Users\lmpra\AppData\Local\Temp\open-notas-br-ci-20261205-0100\Scripts\python.exe -m pytest --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-pytest-20261205-0101 --cov=app --cov=notasbr --cov-report=term-missing --tb=line` -> 4049 passed, 100%, exit 0.
- Delegação DZ23: DeepSeek Flash (`4e50b8b5-adf6-4834-b242-c2852f7559aa`) forneceu a extensão inicial do serviço; Gemini (`b844d1b3-838d-447d-ba7b-0a2cbbd05ca6`) forneceu testes positivos; Qwen (`9bce6db0-2ea3-4b1c-a2fc-516449773043`) forneceu testes negativos. Codex completou persistência, API, fuso, idempotência e gates. Na revisão desta correção, o alvo `deepseek:deepseek-flash` falhou com `response_invalid` e caiu em `openai:gpt-5.6-luna` (`4b3fe4f0-10c6-409a-a7ce-288a368a64b0`), portanto esse parecer não é autoria DeepSeek. A chamada efetiva `deepseek:deepseek-chat` (`c7b66271-152e-4b33-88eb-ee1607f753ba`) fez a revisão estática sem editar; Codex confirmou os achados, corrigiu e executou as contraprovas. O alvo `gemini:gemini-2.5-flash` está indisponível; a revisão efetiva 3.8 foi truncada e não é evidência de revisão crítica.
- Nenhuma chamada fiscal real foi feita. Os testes usam certificado sintético e transporte falso; a matriz permanece sem `HOMOLOGATED` e sem `PRODUCTION_VALIDATED`. Próximo lote: consulta/reconciliação de retorno desconhecido, contingência NFC-e e variantes oficiais de QR/endpoint por UF com fontes verificadas.

### Checkpoint de execução DZ23 — 2026-12-04

- CI do PR #126 no commit `bc365ce` aprovado no run `47443614182`.
  EVIDENCE: gh run view 47443614182 --log -> 4001 passed, 1 skipped, cobertura 100%, jobs success.
- `fef5670` rejeita protocolo CT-e/MDF-e vinculado a chave diferente da consulta.
  EVIDENCE: suíte completa em PostgreSQL/Redis exclusivos -> 4006 passed, cobertura 100%, exit 0.
- Lote seguinte exige número de protocolo preenchido antes de afirmar autorização.
  DeepSeek Flash forneceu o patch (`642e6f6e-8a66-4d02-afdb-ebf4c817a435`).
  Gemini 3.8 Flash forneceu a regressão (`29528bad-c3b8-4aca-8bb9-8b27b80b7fbf`).
  EVIDENCE: quatro casos de nProt ausente/vazio falham antes do patch e passam depois.
- Qwen4 Max escreveu o teste de persistência de rejeição
  (`5aa0cccf-37d1-40d2-9e51-b325e4a77015`).
  Z.ai GLM 5.3 escreveu o teste de isolamento de tenant
  (`e3b4c8d3-3810-41a8-9c1d-40186eae43fa`).
  Codex corrigiu os imports, parametrizou CT-e/MDF-e e executou o código.
  EVIDENCE: pytest tests/test_reconciliacao_transportes_integracao.py tests/test_transportes_consulta_situacao.py -> 24 passed, exit 0.
- DZ23 fornece patches em texto. Codex aplicou e verificou os arquivos.
  As primeiras respostas de Qwen e Z.ai foram truncadas e substituídas pelas chamadas identificadas acima.
- O lote de protocolo preenchido e persistência virou `713e868` e foi publicado após o gate completo.
  EVIDENCE: pytest --cov=app --cov=notasbr --cov-report=term-missing -> 4014 passed, 100%, exit 0.
  EVIDENCE: gh run view 47445347366 -> success no SHA fef5670.
  CI de `713e868`: run `47447524663`; consultar conclusão antes de merge.
  Próxima capacidade independente de M1 continua sendo emissão NFC-e integrada com transporte simulado.
  Todas estas verificações usam dados sintéticos.

### Fatia M1-P1 — confirmação da emissão NF-e

- Antes de expandir NFC-e, corrigida confirmação de NF-e sem prova: agora exige protocolo único,
  `infProt` único, chave do pedido e número de protocolo preenchido. Lote 104 usa o resultado da nota;
  rejeição 204 interna não vira autorização nem fica escondida pelo status do lote.
- Testes positivos passaram a derivar a chave do pedido atual, eliminando a sonda de outra emissão.
  A montagem do procNFe copia o protocolo sem remover o nó da resposta original.
  EVIDENCE: contraprova antes do patch -> quatro falsas autorizações e um falso negativo no lote 104.
  EVIDENCE: pytest de serviço, protocolos, API e auditoria -> 59 passed, cobertura do serviço 100%, exit 0.
  Os casos positivos também verificam a assinatura com XMLVerifier e certificado sintético.
- Identidade DZ23 desta rodada (solicitação não equivale a execução pelo modelo desejado):
  - Gemini 3.8 Flash: teste lote104/protocolo100 ou150 (`3e904f77-5ef3-4744-bdb8-cc540f918520`).
  - DeepSeek Flash: teste de protocolo ambíguo/único (`c1e5220f-f538-4b13-8e99-c799922beca1`),
    executado por Codex com exit 0; patch do build (`105d7969-d422-48cc-8b63-9153b59f5a2a`).
  - Qwen4 Max: caso negativo de protocolo dentro de wrapper inválido
    (`8d9488b7-aebe-4929-a2b2-471b10e0965b`), executado por Codex com exit 0.
  - Z.ai GLM 5.3: três respostas sem código utilizável nesta fatia (apenas abertura de bloco).
    Não contar como implementação concluída. Diagnóstico isolado de limite de saída em andamento.
  - Fallbacks automáticos do DZ23: DeepSeek Chat (`29705a49-fbc4-49b3-bba4-73bd6a281f0c`),
    OpenAI gpt-5.6-luna (`e7e8babb-3238-416b-8109-8c3463d00f2e`, `e2c073dd-34cc-4359-bd2a-52840cce547f`)
    e Anthropic claude-opus-5-5 (`cbc1b4ab-ab13-4cef-86ed-15be9535beb9`). Identidades reportadas pelo gateway.
    Codex corrigiu função de cópia inexistente, cardinalidade, status de rejeição, fixtures, imports e nomes
    de campos inventados. Não atribuir esses patches a Gemini/DeepSeek Flash/Qwen solicitados originalmente.
- Build revelou inclusão duplicada dos schemas via packages e force-include. DeepSeek propôs excluir
  a árvore da coleta normal, preservando force-include; Codex aplicou e conferiu o pacote.
  EVIDENCE: uv build --wheel --out-dir .pytest_cache/wheels -> exit 0; 174 arquivos do manifesto com
  hashes iguais, zero caminhos duplicados; wheel instalado em venv isolado resolve os schemas.
  EVIDENCE: pytest tests/test_schemas_empacotados.py --no-cov -> 5 passed, exit 0.
  Referência: https://hatch.pypa.io/latest/config/build/#forced-inclusion.
- Worktree `open-notas-nfe-protocolo`, branch `codex/nfe-protocolo-autorizacao`.
  Suíte completa ainda pendente; log local `.pytest_cache/nfe-protocolo-full.log`. Não publicar sem aprovação
  dos gates nem promover como homologado. Nenhum certificado real foi usado.

**F0 — Auditoria inicial, reorientação e fundações.** **CONCLUÍDA** em 2026-12-02.

| Entregável do F0 | Estado |
|---|---|
| Relatório de auditoria (`docs/AUDITORIA-F0.md`) | ✅ escrito |
| ADR substituindo a ADR-001 (`docs/DECISOES.md` → ADR-008) | ✅ |
| Revisão do escopo negativo (`docs/ESCOPO-NEGATIVO.md`) | ✅ |
| `docs/DEPENDENCIAS-DO-DONO.md` | ✅ |
| `docs/CONTINUIDADE.md` (este) | ✅ |
| Limpeza de artefatos + `.gitignore` | ✅ (`pip-*`, `*.log`, `resultado.xml`) |
| Modelo de ameaças (`docs/SEGURANCA/AMEACAS.md`) | ✅ |
| Matriz de 3 dimensões gerada por script (B1) | ✅ 102 células, gate `--check` |
| `docs/RASTREABILIDADE.md` gerada (B2) | ✅ 15 requisitos, gate `--check` |
| SAST + SBOM no CI (C1) | ✅ bandit no gate, pip-audit + CycloneDX no CI (ADR 0006) |
| Relatório separando cobertura de teste × funcional × fiscal (B3) | ✅ `docs/COBERTURA.md`, gate `--check` |

## 2. Fase atual — M1 (documentos fiscais e persistência local)

Entregas recentes verificadas no PR #126:

1. NFC-e modelo 65 com geração, assinatura, QR Code v3 online/offline, numeração por tenant+série+modelo e persistência local, sem transmissão;
2. matriz de capacidades reconciliada com o código: NFC-e local não é bloqueada por CSC; transmissão/autorização continuam não iniciadas;
3. CT-e e MDF-e locais com persistência do XML assinado e `emitido_em`, numeração atômica por tenant+série+modelo,
   composição opcional da chave de acesso, sem protocolo e sem transmissão;
4. CI local completo aprovado a cada commit publicado; CI remoto do SHA atual deve terminar antes do merge.

5. A numeração própria de CT-e/MDF-e foi fechada localmente: `numero`/`chave` continuam aceitos para compatibilidade,
   mas podem ser omitidos e o motor reserva a sequência e compõe a chave validada.

6. A aplicação local do retorno de consulta de CT-e/MDF-e foi isolada em `app/transportes/reconciliacao.py`:
   exige tenant + modelo + chave, rejeita protocolo de outra chave e só grava `AUTORIZADA` com protocolo XML,
   XML assinado e validação do `cteProc`/`mdfeProc`. O módulo não abre transporte nem transmite; sua evidência é
   `tests/test_reconciliacao_transportes_local.py`. A reconciliação agora também é monotônica: prova autorizada
   existente não pode ser degradada ou substituída por protocolo divergente, e replay idempotente não remonta o XML.

7. Os pedidos e parsers locais de consulta por chave foram adicionados para CT-e e MDF-e, com validação dos
   pedidos nos XSD oficiais e preservação do protocolo retornado. A matriz foi corrigida para não chamar isso de
   integração: a rota que consulta o autorizador ainda está pendente e não foi exercitada contra a SEFAZ.

Próxima lacuna independente: contingência e reconciliação de CT-e/MDF-e, começando por contratos locais e sem
transmissão. Não promover autorização nem homologação sem credenciamento e autorização específica.

## 3. Histórico — F1 (NF-e modelo 55: transmissão ponta a ponta)

Feito e verificado:

1. numeração por `tenant+série+modelo` reservada no banco (migration `0016`, teste de roundtrip);
2. `servico.emitir()`: gera → assina → valida XSD → reserva → persiste `PROCESSANDO` antes de enviar →
   transmite → persiste protocolo e `procNFe`; timeout deixa `SEM_CONF`;
3. `POST /v1/nfe/emitir` com escopo explícito, `Idempotency-Key`, URL só da tabela oficial (SSRF) e
   concorrência de dois clientes sem repetir número;
4. frete/seguro/outras despesas no total, com `vNF` fechando no centavo e XSD validado;
5. circuito por UF (`executar`) e `GET /v1/nfe/status` (consStatServ, sem confundir com autorização);
6. métricas de emissão por autorizador e desfecho (`autorizada`, `rejeitada`, `ambigua`, `indisponivel`)

Falta para fechar a F1:

1. **reconciliação** de retorno desconhecido: consulta por chave/recibo para resolver `SEM_CONF` antes de
   qualquer reenvio (a rota de consulta é F2, mas o fluxo de reconciliação é exigência da F1);
2. **circuit breaker e health check por autorizador** ligados ao envio de NF-e (o módulo `app/core/circuit.py`
   existe; hoje não é usado nesta rota);
3. **devoluções, remessas, complementares e interestaduais** — finalidade/CFOP por operação, com fonte;
4. **catálogo de rejeições** com orientação por `cStat` (hoje o motivo vem do leiaute, sem tradução).

## 4. Comandos do dia a dia

```powershell
# ambiente (Windows, PowerShell)
$env:PYTHONPATH="src;."
$env:DATABASE_URL="postgresql+asyncpg://notasbr:notasbr@localhost:55434/notasbr"

# gate (10 checagens)
& .venv\Scripts\python.exe -m scripts.check_ci

# demonstração ponta a ponta (20 verificações, sem rede)
& .venv\Scripts\python.exe -m scripts.demo_e2e

# suíte completa com cobertura
& .venv\Scripts\python.exe -m pytest -q --cov=app --cov=src/notasbr

# estado (nunca editar à mão)
& .venv\Scripts\python.exe -m scripts.gerar_estado
```

Docker: `docker compose up -d api worker postgres redis`. O serviço `migrate` do Compose usa
`DATABASE_URL` com `localhost` dentro do container e falha — subir o worker com `--no-deps` é o contorno
conhecido e está registrado como dívida.

## 5. Regras que não podem ser esquecidas

- **A6**: nunca `tpAmb=1` nem operação com custo sem autorização escrita do dono, por emitente e operação.
- **A4**: nada de alíquota/CFOP/CST/protocolo inventado; fonte oficial com hash em `sources/`.
- **A5**: autorização só com protocolo real persistido; mock não é evidência.
- **A2**: `/v1` do DZ23/Brizu não quebra; evolução incompatível só em `/v2`.
- Cobertura de linha e ramo permanece **100%**; proibido skip/xfail para passar gate.
- Um assunto por commit; sem force push em `main`; merge só com os dois checks `pass` registrados
  (`gh pr checks <n> --watch`).

## 6. Branches e PRs

- `main` = `69cf3ba` (release 0.6.0 publicada).
- F0 em branch própria (`feat/f0-*`), PR para `main`.
- Nenhum PR aberto no momento da escrita (fora o desta fase).

## 7. Onde está o conhecimento

| Assunto | Documento |
|---|---|
| O que pode e o que não pode | `docs/ESTADO.md` (matriz atual) e, a partir do F0, `docs/MATRIZ-CAPACIDADES.md` |
| Decisões | `docs/DECISOES.md` (ADR-001…008) + `docs/adr/` |
| Dependências do dono | `docs/DEPENDENCIAS-DO-DONO.md` |
| Segurança | `docs/SEGURANCA/AMEACAS.md`, `SECURITY.md` |
| Contrato DZ23 | `docs/integrations/dz23.md`, `docs/ENTREGA-DZ23.md` |
| Operação | `docs/runbooks/primeira-emissao-producao.md` |
| Histórico (não é estado) | `docs/auditoria_inicial.md`, `docs/RELATORIO-FINAL.md` |

## 8. Vault de memória

`C:\Users\lmpra\DZ23-Memoria` — handoffs em `50-handoffs/`, decisões em `10-decisoes/`.
Ao fim de cada fase: escrever handoff com front-matter (`tipo`, `data`, `agente`, `tags`), sem segredos.

## Plano de fases

O mapa completo (F0 a F25, com grafo de dependências e critério de encerramento) está em
`docs/PLANO-FASES.md`. A paridade funcional com Emitte, Spedy e Focus NFe está em
`docs/PARIDADE-MERCADO.md`, mantida junto da matriz.

F19–F25 entraram no grafo por adendo do dono (2026-12-03): recebimento completo, emissão automática por venda,
módulo do contador, app móvel, integração com IA, cobrança dos clientes dos nossos clientes e operação fiscal
visível. Nenhuma delas começa antes das dependências indicadas.

## Fronteira com o DZ23 (Adendo 2, 2026-12-03)

Este repositório é o **motor fiscal** do DZ23, **API-first**: o usuário final nunca vê o motor. As telas, o
cadastro de clientes/produtos/vendas, o financeiro e a cobrança são do DZ23.

- **DZ23:** telas, clientes, produtos, vendas, financeiro, cobrança (boleto/Pix/link), tela do contador, app.
- **motor:** cofre de certificados, séries e numeração, motor tributário, geração/assinatura/validação/
  transmissão, eventos, contingência, notas recebidas (F19), DANFE/DACTE/DAMDFE/DANFSe, armazenamento fiscal,
  regras por UF e município.
- **Sem cadastro mestre duplicado:** o DZ23 envia os dados em cada emissão; o motor guarda o snapshot fiscal.

**Adiado no motor:** F8 (painel próprio), telas da F14, F21 (tela), F22, editor visual da F20, páginas públicas
da F25. **F24 saiu do motor** — vira funcionalidade do DZ23; o motor expõe o gatilho "pagamento confirmado →
emitir".

**Fila do motor agora:** F12 completa (o que o DZ23 consome para montar as telas), depois F19, F5, F6 e F7.
Dentro da F12: empresa e upload de certificado, séries, emissão, cancelamento, CC-e, inutilização, consulta,
download XML/PDF, notas recebidas e manifestação, webhooks assinados, rejeições com código + causa + ação,
cálculo com memória para pré-visualização, credenciamento por UF e situação da NFS-e por município.

## Histórico — V7 / E1 — 2026-12-10 (Codex, PR #159 fechado sem integrar)

- Plano vigente: `docs/MASTER_MISSION_V7.md`, cópia conferida, SHA-256 `43ae8294eb60b903c88d7bfba4c4a2c0efb212e25d8e8432c963da96cb6848d9`. Fase: M1/E1; revisão do mapeamento de escopo em andamento.
- Branch de execução: `codex/v7-e1-universal-matrix`, worktree `C:\Users\lmpra\.codex\worktrees\v7-e1-universal-matrix\open_notas_br`; HEAD local/remoto `0c2fdde8955c72f425fe9642c3873d464c03a141` (checkpoint documental), pai de código `9e8764394e8ba5c507dea525decef13855c93693` (tree `98fef9d7ca38e2d79614a673b1ca716ccc371139`), base `origin/main@a8d5f96e3afc407b668d29220465f81174488c8e`. Draft PR #159 permanece fechado antes de qualquer merge porque o aceite E1 segue incompleto. CI remoto `48532579607` terminou SUCCESS nos três jobs para o SHA de código `9e876439`; o commit documental `0c2fdde` não tem execução própria de CI.
- A base `main@ed835ff5c5847847f921780dc19424786ee8df9d` passou o gate integral: 4.373 testes, 100,00%, 6 warnings. Isso é evidência dessa base, não substitui gates no SHA E1. CI pós-merge de `a8d5f96` já constava verde no handoff.
- E1 registra 204 linhas (193 aplicáveis e 11 N/A com fonte). As 31 linhas integradas em `31/193 = 16,06%` são apenas inventário provisório. **Cobertura universal: NÃO CALCULÁVEL** porque 204/204 linhas ainda estão `PENDENTE` no mapeamento completo de escopo. Não usar 16,06% como percentual de conclusão do motor.
- Achado confirmado pela revisão Codex Schrodinger: eixos agregados deixam a matriz universal sem denominador comprovado. Correção aplicada: estado separado `MapeamentoEscopo`, cobertura universal não calculável enquanto houver pendências, rótulo explícito de inventário provisório e teste contra células universais sem chave/mapeamento completo.
- Verificação nesta worktree: `scripts.check_ci --tudo` passou com saída 0 em PostgreSQL dedicado ao E1 e `basetemp` exclusivo: **4.402 passed, 6 warnings, 100,00% de cobertura** (18.192 statements, 3.752 branches). Alembic reportou `No new upgrade operations detected`; lint, formato, mypy, Bandit, dependências, OpenAPI, Postman, 174 XSD, CNAE, schema DPS, catálogo fiscal, estado, matriz, rastreabilidade, cobertura em três eixos e painel passaram. O hook do commit `9e876439` também passou lint, formatação, mypy (270 fontes), secrets (1.295 arquivos), Bandit, dependências e todos os verificadores de contrato/esquemas/estado/matriz/painel.
- Duas falhas de ambiente em execuções anteriores foram esclarecidas: a primeira checagem Alembic herdou o `DATABASE_URL` padrão e comparou um banco local diferente; `alembic check` explícito no DB E1 passou. O pytest da execução anterior concluiu os testes, mas a finalização falhou ao limpar `pytest-current` do temp global; a repetição completa com `PYTEST_ADDOPTS=--basetemp=<diretório exclusivo>` terminou normalmente. Não houve alteração em banco de produção.
- DZ23 consensus planejou Gemini/DeepSeek/Qwen/Z.AI: 4 chamadas recebidas, porém só Gemini produziu texto (3 respostas por fallback); DeepSeek `response_invalid`, Qwen timeout, Z.AI retornou `#`. Não contar como quatro revisões independentes. Acesso direto à worktree segue negado pelo processo MCP apesar da raiz constar no TOML; snapshot aprovado em `default-workspace/_v7_e1_audit_snapshot` usado para a consulta.
- Execuções paralelas ainda ativas na última verificação: gate completo E2 MDF-e na worktree `codex/v7-e2-mdfe-events` (sessão 83259) e gate E3 reconciliação NF-e na worktree `codex/v7-e3-nfe-reconciliation` (sessão 60590). Worktree E2 CT-e `codex/v7-e2-cte-contingency` permanece separada; WIP fonte `cte-contingencia-offline@7d52139` não foi alterado por esta sessão. Sem certificado, credencial fiscal ou transmissão. Próximo: completar a enumeração do denominador E1, fechar os gates ativos e revisar os lotes; atualizar o painel no fechamento da sessão. Não reabrir/publicar PR E1 antes do aceite demonstrado.

EVIDENCE: `git rev-parse HEAD; git branch --show-current; git rev-parse 'HEAD^{tree}'` -> `0c2fdde8955c72f425fe9642c3873d464c03a141`; `codex/v7-e1-universal-matrix`; pai de código `9e8764394e8ba5c507dea525decef13855c93693`, tree `98fef9d7ca38e2d79614a673b1ca716ccc371139`.
EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` com DB PostgreSQL E1 e `basetemp` exclusivos -> exit 0; 4.402 passed, 100,00%, 6 warnings; `[OK] suite completa` e `Todas as checagens passaram`.
EVIDENCE: `gh pr view 159 --repo LMPrado-DZ23/open_notas_br --json state,isDraft,headRefOid,statusCheckRollup` + `gh api repos/LMPrado-DZ23/open_notas_br/git/ref/heads/codex/v7-e1-universal-matrix --jq .object.sha` -> PR CLOSED/draft, PR no SHA `9e876439`; três checks SUCCESS nesse SHA; branch remota em `0c2fdde8955c72f425fe9642c3873d464c03a141`.
EVIDENCE: `uv run --isolated --extra app --extra dev python -m alembic check` com `DATABASE_URL` apontado ao DB E1 -> `No new upgrade operations detected` (exit 0).
EVIDENCE: `pytest tests/test_nfse_thread_offload.py tests/test_emissoes_ramos.py` -> 65 passed; `pytest lab/painel/tests/test_painel.py` -> 13 passed.
EVIDENCE: `docs/MATRIZ-CAPACIDADES.md:8-9`, `docs/ESTADO.md:20`, `docs/PAINEL.md:15` -> cobertura universal não calculável; inventário 31/193 explicitamente provisório.

