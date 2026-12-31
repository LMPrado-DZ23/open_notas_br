# ADR 0011 — Serialização da inutilização de faixa

- **Data:** 2026-12-05
- **Status:** substituído em 2026-12-29 pela reserva da faixa antes da rede (`docs/DECISOES.md`, "Um número nunca está em envio de emissão
  e de inutilização ao mesmo tempo")
- **Escopo:** D45

## Contexto

`inutilizacao_servico.inutilizar` consultava `NfeInutilizacao` para detectar uma faixa existente, transmitia o
pedido e só então fazia o `commit`. Em concorrência, duas sessões podiam observar ausência, transmitir duas vezes
e deixar uma falhar no `UNIQUE uq_nfe_inutilizacoes_faixa` depois da transmissão.

## Decisão

Antes da consulta, adquirir `app.core.idempotencia.travar(sessao, tenant_id, chave_trava)` na mesma transação.
A chave é determinística e normalizada com prefixo de domínio:

`inutilizacao:<cnpj>:<modelo>:<serie>:<ano>:<numero_inicial>:<numero_final>`

A trava cobre consulta, assinatura, validação, transporte, insert e commit. Faixas e tenants distintos não usam a
mesma chave. O handler global já transforma timeout em `IDEMPOTENCIA_EM_ANDAMENTO`/HTTP 409.

## Consequências

- A mesma faixa alcança o transporte sintético/oficial no máximo uma vez por transação concorrente.
- A segunda chamada, após o commit da primeira, encontra a linha e mantém o contrato atual de faixa já inutilizada.
- Não há `ON CONFLICT` como substituto: ele seria tarde demais, pois a transmissão já teria ocorrido.
- A prova é local, com transporte falso; nenhuma transmissão SEFAZ, homologação ou certificado real foi usada.

## Evidência

- `app/nfe/inutilizacao_servico.py`: trava antes do `select` da faixa.
- `tests/test_nfe_inutilizacao_rota.py`: duas requisições concorrentes, uma chamada ao transporte, `[200, 422]`.
- `python -m pytest --collect-only -q -p no:warnings`: 4106 testes coletados.
- `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d45-full`: exit 0, 6 warnings.
