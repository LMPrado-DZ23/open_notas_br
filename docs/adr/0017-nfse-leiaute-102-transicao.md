# ADR 0017 — NFS-e nacional: leiaute 1.02 por envio e transição do 1.01

- **Estado:** aceito
- **Escopo:** `app/nfse/constants.py` (registro de endpoints por versão), `app/nfse/leiaute.py` (decisão e perfis),
  `app/nfse/leitura.py` (chave nova e `emitRepres`), `app/nfse/dps.py`, `app/nfse/evento.py`,
  `app/nfse/eventos_tipos.py`, `app/nfse/adapter.py`, `app/nfse/servico.py`, `app/nfse/cancelamento.py`,
  `app/nfse/eventos.py`, `app/core/config.py` (`NFSE_VERSAO_LEIAUTE_PRODUCAO`), `src/notasbr/schemas/nfse-1.02/`
- **Data:** 2026-12-14; corrigido em 2026-12-31 (homologação no 1.02)

## Correção de 31/12/2026: a homologação trabalha no 1.02

**O erro.** Este ADR dizia que a Produção Restrita só publicava o 1.01, e o motor emitia nela em 1.01. A página oficial de
endereços tem três colunas: SISTEMA, PRODUÇÃO RESTRITA e PRODUÇÃO. Os rótulos "Ambiente 1 · v1.01" e "Ambiente 2 · v1.02"
estão só na coluna PRODUÇÃO. A leitura os atribuiu à Produção Restrita, que lista um endereço por serviço, sem versão e sem
`/v2` (`F-ADN-APIS-ENDERECOS-20261231`, página modificada em 18/12/2026). O texto original segue abaixo, com o que caiu riscado.

**O que as fontes oficiais dizem**

- Notícia do Portal da NFS-e de 08/12/2026, 22h45 (`F-NFSE-NT009-RELEASES-PRODUCAO`): a Release 3 da NT 009 está na Produção
  Restrita desde 07/12/2026; as Releases 1, 2 e 3 entraram em produção em 08/12/2026, por volta das 20h; os endpoints v2
  aceitam só o 1.02, e os antigos de produção seguem no 1.01, sem data de fim.
- Manuais das APIs (`F-ADN-MANUAL-MUNICIPIOS-2.0`, produção, e `F-ADN-MANUAL-MUNICIPIOS-2.1-PRODREST`, §1.2.1 e §1.2.2): o
  parâmetro de `/dps/{id}` é município (7), tipo de inscrição (1), inscrição (14), série (5) e número (15): 42 posições, sem o
  literal `DPS`, que é só do atributo `Id` do XML. Os manuais de dezembro (`F-ADN-MANUAL-MUNICIPIOS-3.0` e
  `F-ADN-MANUAL-EMISSOR-PUBLICO-1.3`, de 14/12/2026) repetem o formato, as rotas de evento e a consulta. No ADN, `/v2` é só da
  produção (`F-ADN-MANUAL-CONTRIBUINTES-1.2`, de 09/12/2026).

**O que é relato de terceiro, não fonte oficial** (CHANGELOG do pacote Python `PyNFSeNacionalGT`, versão 1.11.0 de 07/12/2026
e seguintes; lido em 31/12/2026, não versionado aqui)

- desde 07/12/2026 a Produção Restrita recusa DPS e pedido de evento 1.01 com E1235, no endereço de sempre, e aceita 1.02;
- ela recusa `/dps/{id}` com o prefixo `DPS` (HTTP 400, E2400, "deve conter 42 números"), e a produção aceita as duas formas;
- em produção, o `/v2` cancelou nota emitida em 1.01.

**Ninguém reproduziu essas recusas com este motor**, e nenhum documento 1.02 dele foi transmitido.

**O que passou a valer**

1. Homologação: DPS, eventos e consultas sempre em 1.02 (`versao_para_emissao`, `versao_no_ambiente`), nos endereços de
   sempre. O par (homologação, 1.01) saiu de `ENDERECOS`: nenhum caminho lê nele.
2. Evento de nota de teste antiga (1.01) sai em 1.02. A chave de 50 dígitos do 1.01 cabe no `TSChaveNFSe` do 1.02. A que
   tem letra nas posições 7 a 9, que só o 1.01 aceita, é recusada antes da rede.
3. Tentativa de homologação gravada como 1.01 é consultada no endereço de hoje. Com a nota achada, ela é gravada. Se a SEFIN
   afirma que não há nota, a DPS 1.01 não é reenviada e a fatura termina `ERRO` com o motivo, para uma emissão nova em 1.02.
   Vale igual na repetição do pedido, em `POST /v1/emissoes/{id}/reconciliar`, no varredor e na reconsulta do `/v2`. Enquanto a
   tentativa está na reserva de 10 minutos, nada é encerrado. A DPS 1.02 sem nota segue `PROCESSANDO` na v1, porque a
   repetição reenvia a mesma DPS. A exceção é a substituição: nenhuma rota reenvia a DPS da substituta, e em aberto ela impede
   outra substituição da nota. Provado que não gerou nota, a substituta termina `ERRO`, e a original continua autorizada, livre
   para ser substituída ou cancelada. Só a tentativa consultada é encerrada: a que outra requisição iniciou durante a consulta
   (outro `evento_id`, relido com a fatura travada) fica como está.
4. Produção não mudou de versão nem de endereço de envio. O evento segue a versão da nota: o relato do `/v2` acima não é regra
   publicada. A virada passou de 07/12/2026 0h para 08/12/2026 20h.
5. A URL de `/dps/{id}` leva as 42 posições nos dois ambientes. Só o 404 com o envelope de erro da SEFIN e o código `E2404`
   (`docs/REFERENCIAS.md`, §11) prova que a DPS não gerou nota. Outro 404 (HTML, sem corpo, outro código) e qualquer outra
   resposta são erro sem desfecho. O 404 do `HEAD` não traz corpo: quem decide é o `GET`. Antes, um 404 de rota errada
   fechava a referência do `/v2` e a mesma venda podia gerar duas notas. Na consulta de **evento**, o 404 também só vale com o
   envelope da SEFIN, com qualquer código: o do evento inexistente nessa rota não está registrado em fonte (o E2240 é do ADN).
   Sem o envelope, o pedido segue sem desfecho e a consulta seguinte decide.
6. Nenhuma função que recebe versão tem mais o 1.01 como padrão.

**Endereço da SEFIN de homologação.** As fontes oficiais listam `https://sefin.producaorestrita.nfse.gov.br/API/SefinNacional/docs/index`,
que é página de documentação. O motor usa `https://sefin.producaorestrita.nfse.gov.br/SefinNacional`, base que respondeu com o
envelope de erro da SEFIN em 25/11/2026 (`docs/REFERENCIAS.md`, §11). A confirmar no primeiro teste real com o 1.02.

**Só o teste real na Produção Restrita prova**: que ela aceita o 1.02 deste motor, o cancelamento em 1.02 de nota emitida em 1.01 e a
consulta com as 42 posições.

## Contexto

Em 07/12/2026 o padrão nacional pôs em produção as Releases 1 a 3 da NT 009 (leiaute **1.02**) em endpoints novos.
A página oficial "APIs - Prod. Restrita e Produção" (fonte `F-ADN-APIS-ENDERECOS-20261213`, atualizada em
08/12/2026 22h44) lista, para **produção**, "Ambiente 1 · v1.01" (`/SefinNacional`, `/contribuintes`) e
"Ambiente 2 · v1.02 (Releases 1, 2 e 3)" (`https://sefin.nfse.gov.br/v2/docs/index`,
`https://adn.nfse.gov.br/v2/docs/index.html`); ~~para a **Produção Restrita**, só "Ambiente 1 · v1.01"~~ (leitura
errada, corrigida acima).

O XSD 1.02 (`F-NFSE-XSD-V1.02-20261208`) aceita `versao="1.02"` e nada mais (`TSVer`); o 1.01 aceita `1.00|1.01`.
O motor tinha uma constante global `VERSAO_LEIAUTE = "1.01"` usada na DPS e nos dois construtores de evento.

Fontes lidas por inteiro: NT 009 v1.02 (`F-NFSE-NT009-V1.02`), Anexo I v1.02 (`F-NFSE-ANEXO-I-V1.02-20261210`),
Anexo II v1.02 (`F-NFSE-ANEXO-II-V1.02-20261208`), NT 008 v1.03 (`F-NFSE-NT008-V1.03`) e o diff dos XSD.

## Decisão

1. **A versão é decidida por envio, junto com o endpoint.** `VersaoLeiaute` (`1.01`, `1.02`) substitui a
   constante. O registro `ENDERECOS[(ambiente, versão)]` guarda as bases da SEFIN e do ADN com a fonte; o par
   (homologação, ~~1.02~~ 1.01) não existe e é recusado (`LeiauteIndisponivel`). Nenhuma chamada real foi feita.
2. **Regra de emissão** (`versao_para_emissao`):
   - Produção Restrita → ~~**1.01** (único leiaute com endpoint publicado para ela)~~ **1.02**;
   - produção antes de 08/12/2026, 20h → 1.01 (não havia v2);
   - produção a partir de 08/12/2026, 20h (~~07/12/2026, cronograma oficial, `F-NFSE-CRONOGRAMA-NT009`; corrigido em 23/12/2026,
     antes usava 08/12, que é só o "Atualizado em" da página de endereços~~; notícia oficial) → **1.02 por padrão**. O 1.01 fica disponível só como escolha explícita
     (`NFSE_VERSAO_LEIAUTE_PRODUCAO=1.01`) enquanto o portal mantiver os endpoints antigos.
3. **Em produção, evento e consulta seguem a versão da nota** (na homologação, sempre 1.02). O pedido de evento sai na versão da NFS-e a que se refere
   (`NFSe/@versao` do XML autorizado, ou a DPS assinada), para o endpoint daquela versão. A reconciliação de
   timeout usa a versão gravada com a tentativa (`requisicao.versao_leiaute`); tentativa antiga sem a chave é 1.01.
4. **O cliente HTTP recusa documento de outra versão** antes de abrir conexão (`TipoErroFiscal.VALIDACAO_LOCAL`).
   DPS 1.02 no endpoint 1.01 seria rejeição E0001/E1825 e gastaria a tentativa.

## O que mudou do 1.01 para o 1.02 (item da NT 009 v1.02 → código → teste)

| Item | Mudança no XSD | Código | Teste |
|---|---|---|---|
| 2.17 | `TSChaveNFSe` = cMun, ambGer, tpInsc (9) + inscrição (14 alfanum.) + nNFSe, AnoMes, **série da DPS** (22) + **código alfanumérico (4)** + DV; `Id` PRE/EVT e `TSIdNumEvento` derivados | `leiaute.PERFIS`, `leitura.decompor_chave`, `evento.id_pedido_evento`, `eventos_tipos.restricoes` | `test_nfse_leiaute_102.py` |
| 2.18 | `TCEmitRepres` (`indRepresentacao` + CNPJ/CPF) em `infNFSe` e `infEvento` | `leitura.ler_nfse`, registro em `servico._leitura_da_autorizacao` | idem |
| 2.19 | `gDesconto`: `tpDesconto`, `xTpDesconto`, `vDesconto` (era `vDesconto` antes de `xTpDesconto`) | `PerfilLeiaute.ordem_desconto_condominio`, `dps._condominios` | idem |
| — | `gAjusteBCLocImoveis` até 10 por unidade (era 1000) | `PerfilLeiaute.max_ajustes_loc_imoveis` | idem |
| — | `valores/trib` da DPS opcional | o motor continua informando (sem mudança) | idem (XSD) |
| — | `TSVer` só `1.02` | `DPS/@versao`, `pedRegEvento/@versao` pela versão | idem |

O resto da NT 009 já estava no XSD 1.01 de 24/11/2026 e não muda de forma no 1.02. A biblioteca passa a montar,
validados contra os dois XSD: `vAjusteBC` com documentos e `vAjusteBCIBSCBSComExt` (2.3 e 2.13), `atvEvento` com
`cMun` restrito aos subitens 12.13 e 17.10 (2.14), `imovel` com `gLocacao`/`gUnidImob` (2.6, 99.03), `bensMoveis`
(2.7, 99.04) e `condominios` com `imovel` obrigatório e as fórmulas de `vServ`, `vDescIncond` e `vDescCond`
(2.15, 99.05). `CST`/`cClassTrib` em `IBSCBS/valores/trib` (2.16), `comExt` refatorado (2.12), `dest` em `infDPS`
(2.11) e `cIndOp` do Anexo VII v1.03.00 já estavam no gerador. A ordem `end` antes de `email` em
`toma`/`dest`/`interm` foi corrigida: o XSD recusava a DPS com os dois (a validação de endereço do item 2.10
depende dela).

## Pendências nomeadas

- **Data de desligamento dos endpoints 1.01 em produção**: não publicada. Sem ela o 1.01 continua aceito como
  escolha explícita; nenhuma data foi inventada.
- ~~**Endpoint 1.02 da Produção Restrita**: a página de endereços não lista; a homologação segue no 1.01.~~ Leitura errada.
- **Desde quando a Produção Restrita recusa o 1.01**: nenhuma fonte oficial diz; há só o relato de terceiro.
- **Rotas relativas da API v2** (`/nfse`, `/dps/{id}`, `/nfse/{chave}/eventos`, `/DFe/{nsu}`): inferidas das do
  1.01. O Swagger v2 exige certificado de cliente e não foi lido (`PENDENCIA_ROTAS_V2`).
- **Evento cruzado** (nota 1.01 no endpoint v2 ou o contrário): sem regra publicada; o motor evita depender dela.
- **DV da chave 1.02**: o Anexo I diz que o módulo 11 trata alfanuméricos "por meio de sua representação numérica",
  sem a tabela. O motor não recalcula o DV.
- **Release 4 — Simples Nacional (item 2.4, produção em 24/12/2026)**: a NT 009 v1.02 descreve os campos
  (`opSimpNac` 4, `regApIBSCBSSN`, `cAtvSN`, `vReceitaBrutaSN`, `gTribSN`), mas o XSD v1.02 e o Anexo I v1.02 não os
  têm (`TSOpSimpNac` = 1, 2, 3). Implementar agora seria emitir XML que o XSD publicado recusa. Depende da
  publicação do XSD/Anexo da Release 4. Idem `gPgtoVinc` (2.8) e as notas de ajuste `gIBSCBSAjuste`/
  `tpNFSeDebito`/`tpNFSeCredito` (2.2).
- ~~**Exposição dos grupos da NT 009 em `/v1/emissoes`**~~ **Feita**: `ajuste_bc`, `atividade_evento`, `imovel`,
  `bens_moveis` e `condominios` no contrato (`GruposNt009In`, `app/nfse/grupos_nt009.py`), conferidos na montagem
  antes da reserva de número; a rota municipal ABRASF os recusa.
- **Regras de validação da SEFIN** que dependem de cadastro (endereço do tomador/destinatário contra o CNPJ/CPF,
  local de incidência do 17.05 pelo item 2.10) e de arredondamento não especificado (99.03: `vServ` =
  `pCopropriedade` × `vTotOper`): ficam com a SEFIN.

## DANFSe (NT 008 v1.03)

O gerador e o oráculo (`calculadora-rtc-gerador-danfse`, tag 1.0.0 de 22/10/2026) são anteriores à NT 008 v1.03
(02/12/2026). O que a v1.03 muda e o estado no motor está em `docs/REFERENCIAS.md` (seção do DANFSe): o bloco do
Simples Nacional depende dos campos da Release 4 (pendência acima) e o DANFSe Especial (seção 3, novos fatos
geradores) depende de nova versão do gerador oficial.

## Contraprova (Codex + DeepSeek, 2026-12-14)

- `NFSE_VERSAO_LEIAUTE_PRODUCAO` é fonte única: `versao_para_emissao` sem preferência lê a configuração, então a
  DPS montada sem versão fixada, o cliente (endpoint) e os eventos (versão da nota) concordam com 1.01 configurado.
- Os padrões `TSChaveNFSe`/`TSIdNumEvento` são lidos do XSD versionado. O `TSChaveNFSe` do 1.01 publicado põe o
  bloco alfanumérico nas posições 7 a 20, não nas da inscrição: é o XSD oficial e o motor o segue (o 1.02 corrigiu).
  Não há chave 1.01 real de 50 posições no repositório (a de §15 de `docs/REFERENCIAS.md` foi transcrita com 48);
  a concordância é provada contra o próprio XSD.
- `versao_do_xml` lê o atributo da raiz pelo parser seguro (comentário, PI e nó interno não contam).
- A escolha da versão nacional só roda na rota nacional; a leitura auxiliar da NFS-e autorizada nunca impede a
  gravação; versão gravada desconhecida na reconciliação vira `reconciliacao_inconclusiva` sem consultar.

## Consequências

- Contrato HTTP inalterado. Configuração nova e aditiva (`NFSE_VERSAO_LEIAUTE_PRODUCAO`, padrão `1.02`).
- `SefinNacionalClient(..., versao_leiaute=...)` exige a versão (tinha padrão `1.01` até 31/12/2026).
- O evento `autorizada` da fatura registra `leiaute` (versão, série da DPS, `emitRepres`, `verCalcIBSCBS` e se a
  série da chave confere com a da DPS).
