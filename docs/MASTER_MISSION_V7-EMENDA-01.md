# MASTER MISSION V7 — Emenda 01 (2026-12-10)

Emenda separada, como a V7 manda (seção 1: "Propor emendas separadamente; não editar a missão").
A V7 continua valendo inteira. Esta emenda muda só o que está escrito aqui. Autorização do dono: mensagens
de 2026-12-10 ("Sim, assuma"; "delegue funções e use a IA adequada para cada execução e DeepSeek e Codex
como agentes revisores").

## 1. Papéis (substitui a seção 7 da V7)

| Papel | Quem | Faz | Não faz |
|---|---|---|---|
| Construtor e dono do Git | Claude | arquitetura, implementação, testes, PR, merge com CI verde | não é a única aprovação do próprio diff crítico |
| Revisor independente | Codex | contraprova somente leitura de lote CRÍTICO | não escreve no repositório |
| Revisor independente | DeepSeek | segunda contraprova de lote CRÍTICO | não escreve no repositório |
| Apoio | subagentes do Claude, Gemini | pesquisa de norma, leitura ampla, implementação delegada em worktree própria | merge, deploy, migration compartilhada, transmissão |

Onde a V7 diz "Codex" como executor, leia-se "Claude". A regra "Codex nunca é a única aprovação do próprio
diff crítico" passa a valer para o Claude. Revisor que falhar (resposta vazia, inválida, timeout) não conta;
sem contraprova válida o lote crítico fica `BLOCKED_REVIEW` e a fila segue (V7 4.1).

## 2. Percentual da matriz (esclarece a seção 2 e o aceite do E1)

O percentual da missão é **células concluídas / células aplicáveis cadastradas**, com numerador e
denominador publicados. Célula = documento × capacidade, mais as células dos domínios universais
(NFS-e municipal por padrão, recebidas e tomadas, motor tributário por regime × tributo, multiconsumidor,
capacidades da seção 10). `NOT_APPLICABLE` com fonte sai do denominador.

O recorte por UF, município, ambiente e identidade **não multiplica o denominador**. Ele é prova de
homologação e fica registrado célula a célula quando houver protocolo. Motivo: exigir esse recorte antes de
publicar o número deixou a matriz em "NÃO CALCULÁVEL" (PR #159, fechado sem integrar), contra o aceite do E1.

## 3. Contrato `/v2` do DZ23 entra na fila (DEC-69 do DZ23, 2026-12-10)

O requisito `D:\IA-Workspace\DZ23\planos\open-notas-br-requisitos-dz23.md` (ids `ONB-NNN`) vira parte da
missão. Ele não cria regra por consumidor: o `/v2` é o envelope único do motor para qualquer consumidor
(mesmas rotas para todo modelo, idempotência por referência, estado com prova, tributos já calculados
aceitos no pedido). O `/v1` continua até os consumidores saírem dele.

- **E0 (novo, antes do E2):** integrar o P0 do contrato `/v2` (NF-e e NFC-e), já implementado na branch
  `dz23/contrato-v2` por outra sessão. Classe CRÍTICO (contrato, migration `0034`, numeração).
- Cada item E5–E8, E12, E13 e E17 passa a ter mais um aceite: o modelo responde pelo `/v2` com os `ONB`
  aplicáveis, com teste que cita o id.

## 4. WIP antigo (ajusta E2–E4)

Em 2026-12-10 o checkout histórico, os bundles de `_open_notas_br-preserved-2026-12-07` e as worktrees do
Codex **não foram encontrados** nesta máquina (busca em `C:\Users\lmpra` e `D:\` até 6 níveis). No GitHub só
existem `main` e 7 branches já integradas ou do E1.

- Se o dono ou o Codex indicarem onde está o WIP (ou empurrarem as branches `arquivo/*` e `codex/v7-e2-*`,
  `codex/v7-e3-*`), E2–E4 seguem como a V7 descreve.
- Enquanto não aparecer, E2–E4 **não bloqueiam**: o escopo deles (contingência CT-e, eventos MDF-e, eventos
  RTC, manifestação, DF-e) é reconstruído dentro de E7, E8 e E12 com os mesmos aceites. Nada é dado como
  perdido sem confirmação do dono.

## 5. O que não muda

R01–R14, gates, cobertura 100% de linha e ramo, proibição de transmitir sem AUT-x, estados finais e a
definição de `ENGINEERING_COMPLETE_EXTERNAL_VALIDATION_PENDING` como teto sem credenciamento.
