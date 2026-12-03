# Dependências do dono — o que só você pode fornecer

> Regra (A7): falta de credencial **bloqueia apenas a célula afetada**. O código e os testes do que é
> possível sem ela continuam. Este documento é a lista viva; cada item diz o que destrava, o que fica
> bloqueado enquanto isso e qual fase é afetada.
>
> **Nunca** registre aqui senha, chave privada, CSC ou token — apenas o nome do item e o estado.

## 1. Credenciais e habilitações

| # | Dependência | O que destrava | O que fica bloqueado | Fase |
|---|---|---|---|---|
| D1 | **Certificado A1 (ICP-Brasil)** do emitente | assinatura e mTLS reais | nenhuma célula `HOMOLOGATED` | F1, F3, F4, F9, F10, F17 |
| D2 | **Credenciamento NF-e/CT-e/MDF-e** na SEFAZ da UF | transmissão real | `HOMOLOGATED` de NF-e (55), CT-e (57), MDF-e (58) | F1, F2, F4, F5 |
| D3 | **CSC / `idToken`** da NFC-e | QR Code e autorização | NFC-e em homologação; geração/Qr Code pode ser implementada e testada com CSC de teste | F3 |
| D4 | **Contrato/credencial municipal** de NFS-e (ABRASF e outros) | driver municipal | NFS-e municipal além do padrão nacional | F9 |
| D5 | **Gateway de cobrança** (escolha comercial) | planos e cobrança | F14 só planeja; nada integra | F14 |

## 2. Autorizações (não são credenciais, são decisões)

| # | Item | O que destrava | Observação |
|---|---|---|---|
| D6 | **Autorização escrita para `tpAmb=1`**, por emitente e por operação | primeira emissão real em produção | A6: sem isso, a flag fica desligada e a célula não passa de `TESTED_INTEGRATION` |
| D7 | **Autorização para publicar no PyPI** | release do pacote `notasbr` | o job pausa no environment `pypi` esperando aprovação |
| D8 | **Proteção de branch no `main`** | impede merge sem check | issue #52; se o nome do check divergir, trava todos os merges |
| D9 | **Pentest externo** (opcional, recomendado) | evidência independente | F16 recomenda; não bloqueia o restante |

## 3. Fontes oficiais (dependência de pesquisa, não de pessoa)

| # | Fonte | O que destrava | Estado |
|---|---|---|---|
| D10 | Pacote PL de IBS/CBS/IS para NF-e/NFC-e/CT-e/MDF-e | F6 (reforma no XML) | **não localizado com hash**; pesquisa registrada em `docs/RASTREABILIDADE.md` |
| D11 | NT de QR Code/CSC vigente por UF | F3 | a obter quando D3 for prioridade |
| D12 | Contratos/URLs municipais de NFS-e | F9 | depende de D4 |
| D13 | XSD/MOC de NFCom, NF3e, BP-e, NFAg, CT-e OS | F18 | pesquisa por documento |
| D17 | **Resolução CGSN 140/2018** (Anexos I a V, com parcela a deduzir) ou tabela equivalente do Simples | F11 (cálculo do Simples) | a LC 123 foi obtida e **não traz** a coluna de dedução; a URL do gov.br respondeu 404 em 2026-12-03 |
| D16 | Pacote oficial de **distribuição DF-e** (`distDFeInt` / `retDistDFeInt` v1.01) | F2 (DF-e / notas recebidas) | pesquisado em 2026-12-02 sem localizar (6 URLs, registradas em `sources/manifest.yaml`); o pacote 010d não traz a pasta |
| D15 | ~~XSD/MOC dos eventos de NF-e (cancelamento e CC-e)~~ **RESOLVIDO em 2026-12-02**: pacote 010d traz o envelope de evento e a MOC 7.0 (§4.9/§4.10) documenta os campos; ambos em `sources/oficiais/` com sha256 | F2 (eventos) | desbloqueado — implementação segue |
| D14 | ~~Pacote de schemas NF-e com `consSitNFe`/`retConsSitNFe`~~ **RESOLVIDO em 2026-12-02**: o dono baixou o pacote oficial **010d v1.03** (ZIP `exibirArquivo.aspx?conteudo=%20pBOYTXBtbk=`, 67.813 B, sha256 `45ceefe4…`) e entregou os três XSD (`consSitNFe`, `retConsSitNFe`, `leiauteConsSitNFe`); hashes conferem e os arquivos estão em `sources/oficiais/nfe/` e nas fixtures | consulta por chave e reconciliação (F1/F2) | desbloqueado — implementação segue em PR próprio |

## 4. Como cada dependência é registrada na matriz

Toda célula afetada aparece com:

- **Implementação**: `IMPLEMENTED` (quando o código existe e testa com transporte falso) — credencial não
  muda isso;
- **Validação**: no máximo `TESTED_INTEGRATION` enquanto não houver protocolo real;
- **Dependência**: `CERTIFICADO_A1`, `CREDENCIAMENTO`, `CSC`, `CONTRATO_MUNICIPAL`,
  `FONTE_OFICIAL_INDISPONIVEL` ou `AUTORIZACAO_DO_DONO`.

`HOMOLOGATED` só com protocolo real e caminho da evidência. `PRODUCTION_VALIDATED` só com emissão em
produção **autorizada por escrito**.

## 5. O que o dono NÃO precisa fazer

- Não precisa rodar comando: toda a verificação local é do agente (`check_ci`, `demo_e2e`, suíte).
- Não precisa fornecer XML autorizado nem dado pessoal: as fixtures são sintéticas e os XSDs oficiais.
- Não precisa decidir arquitetura: decisões vão para ADR e são apresentadas com trade-off.

## 6. Histórico

| Data | Mudança |
|---|---|
| 2026-12-02 | documento criado no F0; D6–D9 separadas de credenciais (são autorizações) |
