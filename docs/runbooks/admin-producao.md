# Runbook — Chave de serviço (`nbs_`) vazada

**Quando:** a chave do sistema que administra consumidores apareceu onde não devia, ou `opennotas_servico_recusas_total` e a trilha mostram
uso que o dono do sistema não reconhece.

Quem faz: pessoa `SUPER_ADMIN` com MFA recente (`Authorization: Bearer`). Cada passo depende do anterior: não inverta.

## O que quebra

O sistema dono da chave para de administrar consumidores até receber outra. A emissão dos clientes **não** para com a revogação. Revogar a
chave também não desfaz o que foi feito com ela: isso são os passos 2 a 5.

## 1. Revogar, antes de investigar

1. `GET /v1/admin/servicos`: ache o serviço e a chave pelo prefixo.
2. `DELETE /v1/admin/servicos/{servico_id}/chaves/{chave_id}`. Vale na hora, e o pedido em curso com ela termina antes ou recebe `401`.
3. Sem saber qual das duas vazou, ou se vazou o servidor inteiro, revogue as duas.

**Ainda não emita a nova.** Ela iria para o mesmo lugar de onde a outra saiu.

## 2. Levantar o que foi feito

Não há rota para isso. No banco, só leitura, com o prefixo da chave:

```sql
select criado_em, acao, consumidor_id, tenant_id, recurso_id, resultado
from auditoria_eventos where ator = '<prefixo da chave>' order by criado_em;
```

Confira com o dono do sistema, a partir da data provável do vazamento. Na dúvida, trate como indevido.

| `acao` | O que tratar | Passo |
|---|---|---|
| `consumidor.criar` | consumidor que ninguém reconhece | 3 |
| `consumidor.credencial.emitir`, `consumidor.credencial.repor`, `consumidor.credenciais.substituir` | as credenciais do consumidor | 3 |
| `tenant.emitir_chave` | a chave da empresa, e o que foi configurado com ela | 4 |
| `consumidor.ajustar` | suspensão ou reativação indevida | 5 |
| `tenant.revogar_chave` | empresa que ficou sem acesso | 4 |

## 3. Consumidores

Consumidor não reconhecido: `PATCH /v1/admin/consumidores/{id}` com `{"status": "suspenso"}`. Suspenso pela plataforma, nenhuma chave de
serviço o reativa.

Para cada consumidor reconhecido da lista, `POST /v1/admin/consumidores/{id}/credenciais/substituir`, com `Idempotency-Key`:

- **`poupar_integracao: false`.** Com `true`, ficam de pé as credenciais que a própria chave de serviço emitiu.
- **`revogar_chaves_criadas`:** `true` corta já as chaves adicionais e de vínculo que as credenciais encerradas criaram, e para quem as usa. Com
  `false`, elas aparecem em `chaves` para decidir uma a uma.

Entregue a credencial nova ao dono por canal seguro e guarde a resposta. Ela diz o que ainda está de pé:

| Campo | O que fazer |
|---|---|
| `chaves`, `tipo` `principal` ou `anterior` | trocar a chave da empresa (passo 4) |
| `chaves`, outros tipos, com `revogada: false` | confirmar com o dono e revogar |
| `vinculos_deixados` | confirmar com o dono da empresa e encerrar (passo 4) |
| `webhooks_deixados`, `tipo: "consumidor"` | configurar de novo em `/v1/consumidor/webhook`, com `rotacionar_segredo: true` e credencial com `webhooks`, que só a plataforma dá |
| `webhooks_deixados`, `tipo: "empresa"` | configurar de novo (passo 4) |

`origem: "desconhecida"` é anterior ao registro de origem: confirme com o dono antes de cortar.

## 4. Empresas

Junte as de `tenant.emitir_chave` e `tenant.revogar_chave` (passo 2) com as que apareceram na resposta do passo 3. **As duas listas são
necessárias:** a resposta do passo 3 não mostra o que veio de chave de empresa emitida pela chave de serviço.

Combine a hora com o dono: a empresa para de emitir entre o item 1 e a entrega da chave nova.

1. `POST /v1/admin/tenants/{id}/revogar-chave`. A resposta traz `vinculos_ativos`. Se algum não é reconhecido, ou se não dá para confirmar agora,
   repita com `?encerrar_vinculos=true`: caem todos, e o dono autoriza de novo os que valem.
2. `POST /v1/admin/tenants/{id}/chave`, pela plataforma, com os escopos de que a empresa precisa. Inclua `producao` só para a que já emitia em
   produção com autorização sua.
3. Com a chave nova, `GET /v1/me/webhook`. Endereço não reconhecido, ou chave da empresa que esteve na lista do passo 2:
   `POST /v1/me/webhook` com o endereço certo e `rotacionar_segredo: true`. Depois que o receptor usar o segredo novo,
   `POST /v1/me/webhook/confirmar-rotacao` descarta o anterior.
4. Confira com o dono **tudo** o que a chave da empresa alcança, nas duas tabelas abaixo. Trocar a chave não desfaz nada disso.
   A trilha da empresa ajuda a achar o que mudou, mas não substitui a conferência:

   ```sql
   select criado_em, ator, acao, recurso_id, resultado
   from auditoria_eventos where tenant_id = '<id da empresa>' order by criado_em;
   ```

### O que fica gravado na empresa

Segredo não volta na consulta: se não dá para confirmar que é o do dono, grave de novo.

| O que | Onde conferir | Como corrigir |
|---|---|---|
| Certificados | `GET /v1/me/certificados` | `POST /v1/me/certificados`, `POST /v1/me/certificados/{certificado_id}/ativar`, `DELETE /v1/me/certificados/{certificado_id}` |
| Configuração fiscal | `GET /v1/me/config-fiscal` | `PUT /v1/me/config-fiscal` |
| Regras de documento | `GET /v1/me/regras-documento` | `PUT /v1/me/regras-documento` (substitui a lista inteira) |
| Alíquotas de IBS/CBS | `GET /v1/me/aliquotas-ibscbs/{ano}` | `PUT /v1/me/aliquotas-ibscbs/{ano}`, `DELETE /v1/me/aliquotas-ibscbs/{ano}` |
| Séries de produtor rural | `GET /v1/me/produtores-rurais` | `PUT /v1/me/produtores-rurais/{serie}`, `DELETE /v1/me/produtores-rurais/{serie}` |
| Logotipos | `GET /v1/me/logos/{documento}`, e um impresso | `PUT /v1/me/logos/{documento}`, `DELETE /v1/me/logos/{documento}` |
| Responsável técnico e CSRT | `GET /v1/me/responsavel-tecnico` | `PUT /v1/me/responsavel-tecnico`, `PUT /v1/me/responsavel-tecnico/csrt`, `DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}` |
| CSC da NFC-e | `GET /v2/nfce/credenciais/csc` | `PUT /v2/nfce/credenciais/csc` |
| RNTRC, TAF e registro estadual | `GET /v2/transportador/credenciais` | `PUT /v2/transportador/credenciais` |
| Credenciais de prefeitura | `GET /v1/credenciais-municipais` | `POST /v1/credenciais-municipais`, `DELETE /v1/credenciais-municipais/{codigo_ibge}` |
| Credencial do Integra Contador | `GET /v1/me/integra-contador/credencial` | `PUT /v1/me/integra-contador/credencial`, `DELETE /v1/me/integra-contador/credencial` |
| Limites do Integra Contador | `GET /v1/me/integra-contador/limites` | `PUT /v1/me/integra-contador/limites` |
| Termo de procurador do Integra Contador | na trilha, `integra_contador.procurador.termo` | `POST /v1/integra-contador/procuradores/termo` com o termo certo; não há rota que apague, e ele vale até o prazo do Serpro |
| Conta de frete ligada | `GET /v1/fretes/status` | `DELETE /v1/fretes/credencial`; o dono autoriza de novo em `GET /v1/fretes/oauth/iniciar` |
| Ponto de partida dos documentos recebidos | `GET /v2/recebidos/controle` | `POST /v2/recebidos/configurar`, só enquanto não chegou documento; depois, busque o que faltou em `POST /v2/recebidos/sincronizar` |
| Webhook | `GET /v1/me/webhook` | item 3: `POST /v1/me/webhook`, `POST /v1/me/webhook/confirmar-rotacao` |
| Vínculos | `GET /v1/me/vinculos` | item 1, ou um a um: `DELETE /v1/me/vinculos/{vinculo_id}`; o dono autoriza os que valem em `POST /v1/me/vinculos` |
| Chave da empresa | | itens 1 e 2; depois, o dono pode trocá-la em `POST /v1/me/rotacionar-chave` |

### O que foi feito com a chave

Nada disto se desfaz sozinho. Documento fiscal não reconhecido: o dono decide se cancela, e o prazo é o do documento.

| O que | Onde conferir |
|---|---|
| Documentos, eventos e inutilizações | `POST /v1/exportacoes` traz documentos e eventos; o período é o da emissão, então comece antes, para achar evento em nota antiga. Inutilização: na trilha, `nfe.inutilizacao.registrada` e `v2.<modelo>.inutilizar` |
| Lotes e importações | `GET /v1/lotes`; a importação em andamento para em `POST /v2/{modelo}/importacoes/{importacao_id}/cancelar` |
| Vendas | os documentos que geraram, na exportação do período |
| Manifestação de documentos recebidos | `GET /v2/recebidos` e `GET /v2/recebidos/{chave}/eventos` |
| Declarações e guias no Integra Contador | `GET /v1/integra-contador/pgdasd/declaracoes` e `GET /v1/integra-contador/consumo` |
| Apurações e guias | `GET /v1/apuracoes` |
| Exportações | `GET /v1/exportacoes`; o arquivo não baixado sai com `DELETE /v1/exportacoes/{exportacao_id}` |

O que foi lido ou baixado não volta: informe ao dono o período e os dados alcançados.

## 5. Suspensões

Consumidor suspenso sem motivo: reative com `PATCH`, `{"status": "ativo"}`, depois do passo 3. Reativado sem motivo: suspenda.

## 6. Devolver o acesso ao sistema

Só depois de achar e fechar o lugar de onde a chave saiu:

1. Restrinja `ADMIN_SERVICO_ORIGENS` aos endereços do sistema.
2. `POST /v1/admin/servicos/{servico_id}/chaves`, com `dias_validade`. Os consumidores continuam no alcance: eles são do serviço, não da chave.
3. Guarde a chave no cofre de segredos do sistema, nunca em repositório, log ou navegador.

## Verificação

- `GET /v1/admin/servicos`: a chave vazada aparece revogada.
- Repita a consulta do passo 2: depois da revogação, só há `servico.recusa` com o prefixo dela.
- Cada consumidor e cada empresa das listas tem decisão anotada.
- Uma chamada do sistema com a chave nova passa, e uma nota de homologação de uma empresa tratada também.

## Exercitado em

Ensaiado do passo 1 ao 6 em 01/01/2027, em simulação. As tabelas do passo 4 são posteriores ao ensaio; `tests/test_roteiro_da_chave_vazada.py`
confere que nenhuma rota de escrita da empresa fica fora delas. As rotas estão cobertas por `tests/test_servicos_admin.py`, `tests/test_encerramento_credenciais.py` e
`tests/test_chave_servico.py`.
