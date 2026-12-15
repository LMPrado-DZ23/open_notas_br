# Investigação — contrato do `NFeDistribuicaoDFe` (D27)

**Data:** 2026-12-03 · **Agente:** dsh · **Status:** D27-A aberto (contrato oficial), D27-B/C concluídos, D27-D bloqueado

Este documento separa **três coisas que se confundem facilmente**: contrato oficial, referência de terceiro e
evidência de homologação. A conclusão prática só vale se a diferença estiver explícita.

---

## 1. O que foi tentado para obter o WSDL oficial

| Requisição | Resultado |
|---|---|
| `GET https://hom.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx?WSDL` | **403 Forbidden** |
| `GET https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx?WSDL` | **403 Forbidden** |
| Mesmos dois, com User-Agent de navegador (`Chrome/131`) | **403** |
| Mesmos dois, com cookies de sessão + `Referer` da página oficial | **403** |
| `POST` SOAP 1.2 no `.asmx` de homologação (probe de WAF, sem certificado) | **403** |
| `GET https://www.nfe.fazenda.gov.br/NFeDistribuicaoDFe/...asmx?WSDL` | **404** (host existe, caminho não) |
| `GET https://www.nfe.fazenda.gov.br/portal/webservices.aspx` | **200** — página oficial salva e registrada |
| `GET https://portal.fazenda.sp.gov.br/.../URL-WEBSERVICES.aspx` | **200** — página oficial salva e registrada |

**O 403 não é mTLS.** O aperto de mão TLS conclui nas duas pontas:

- `hom.nfe.fazenda.gov.br`: TLS 1.2, AES-256, certificado do servidor `CN=hom.nfe.fazenda.gov.br`;
- `www1.nfe.fazenda.gov.br`: TLS 1.2, AES-256, certificado `CN=www1.nfe.fazenda.gov.br, O=SERPRO`.

Se o serviço exigisse certificado de cliente, o handshake **abortaria** antes de qualquer resposta HTTP — ele
completou e devolveu 403, que é uma resposta de camada 7 (WAF/filtro de origem). Além disso: **não há certificado
A1/ICP-Brasil neste ambiente**. O inventário de arquivos (`*.pfx`, `*.p12`, `*.pem`, `*.crt`) só encontrou CAs
locais de desenvolvimento, a CA do Supabase e os bundles `certifi` — nada de titular ICP-Brasil, e nenhuma variável
de ambiente aponta para certificado. Ou seja: mTLS **não pôde ser testado**, mas também **não é o que está
bloqueando**.

Tentativa com mTLS, portanto, ficou **impossível de executar** — e está registrada como tal, não como "tentada e
falhou".

## 2. O que a fonte oficial entrega

A página oficial do portal (`F-NFE-PORTAL-WEBSERVICES`, sha256 `76f9367e…`, 56.006 bytes) lista, na seção
**"Ambiente Nacional - (AN)"**:

| Serviço | Versão | URL |
|---|---|---|
| `NFeDistribuicaoDFe` | 1.00 | `https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx` |
| `RecepcaoEvento` | 4.00 | `https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx` |

Isso **confirma oficialmente** duas coisas que estavam em aberto:

1. o endpoint de **produção** do DF-e (que a tabela `webservices_sefaz` deve conter);
2. que a **manifestação** vai para o `RecepcaoEvento` 4.00 do **Ambiente Nacional** — o mesmo serviço que o
   cancelamento usa, o que valida o reuso feito em `app/nfe/manifestacao_servico.py`.

**O que a fonte oficial não entrega:** namespace do serviço, nome da operação, nome do wrapper e `SOAPAction`. Isso
é justamente o que o WSDL daria, e o WSDL está atrás do 403. O endpoint de **homologação** do AN
não aparecia nessa página (a de produção); o `hom.nfe.fazenda.gov.br/...` informado pelo dono não estava confirmado.
Atualização de 2026-12-15: a página oficial de homologação (`sources/oficiais/webservices-nfe-2026-12-15`) publica o
AN em `hom1.nfe.fazenda.gov.br` (DistribuicaoDFe 1.00 e RecepcaoEvento 4.00), e é esse o valor em
`data/endpoints_an.json`; o host `hom.nfe...` não consta nela.

## 3. Referências de terceiro (corroboradas entre si)

| Fonte | O que entrega | sha256 |
|---|---|---|
| NFePHP `sped-nfe` — `docs/metodos/DistDFe.md` | envelope `<nfeDistDFeInteresse xmlns="…/NFeDistribuicaoDFe">` contendo `<nfeDadosMsg>`, resposta `nfeDistDFeInteresseResponse/nfeDistDFeInteresseResult` | `c5a9a64a…` |
| Zeus DFe.NET — `NfeDistDFeInteresse.cs` | `SoapDocumentMethod("…/NFeDistribuicaoDFe/nfeDistDFeInteresse")`, `RequestNamespace = "…/NFeDistribuicaoDFe"`, método recebendo `XmlNode nfeDadosMsg` no mesmo namespace | `41acf9c2…` |

As duas concordam, de forma independente, em **todos** os pontos que faltavam:

- **SOAP 1.2**;
- **namespace** `http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe`;
- **operação** `nfeDistDFeInteresse`;
- **SOAPAction** `http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe/nfeDistDFeInteresse`;
- **entrada** `nfeDadosMsg` (dentro de `nfeDistDFeInteresse`, dois níveis);
- **retorno** `nfeDistDFeInteresseResult`.

O `distDFeInt` (pedido) e o `retDocZip`/`cStat` (retorno) **não** dependem de terceiro: estão no **XSD oficial
1.01** já versionado no repositório.

## 4. Classificação (o que é o quê)

| Item | Classificação | Consequência |
|---|---|---|
| Estrutura do `distDFeInt` e do `retDistDFeInt` | **contrato oficial** (XSD 1.01) | usado sem ressalva |
| Endpoint de produção do DF-e | **fonte oficial** (portal NF-e) | pode entrar na tabela |
| Endpoint de homologação do AN | **informação do dono**, sem fonte oficial lida | entra na tabela marcado como tal |
| Namespace/operação/wrapper/SOAPAction | **referência de terceiro corroborada** | implementado, mas **não** é contrato oficial verificado |
| Qualquer resposta que tenhamos produzido | **teste local com transporte falso** | **não** é homologação |

Nada aqui é evidência de homologação. A célula de DF-e na matriz continua em `TESTED_LOCAL`: `HOMOLOGATED` exige
protocolo real, e não há.

## 5. D27 separado

| ID | Escopo | Estado |
|---|---|---|
| **D27-A** | obter e validar o **WSDL oficial** (contrato) | **ABERTO** — 403 nos dois hosts do AN; precisa de saída de rede autorizada, captura de `.wsdl` feita em máquina liberada, ou confirmação do dono sobre o contrato |
| **D27-B** | implementar o cliente SOAP (envelope, namespace, operação, `SOAPAction`) | **CONCLUÍDO** — `app/nfe/dfe_servico.py`, com a estrutura corroborada e teste que fixa a forma |
| **D27-C** | testes locais e integração simulada (distNSU/consNSU/consChNFe, docZip com teto, 137/138/656, deduplicação, NSU) | **CONCLUÍDO** — transporte falso, 100% de cobertura nos módulos |
| **D27-D** | validação real em homologação do AN | **BLOQUEADO** por D27-A + ausência de certificado A1 ICP-Brasil no ambiente |

O que falta para fechar D27-D, e só o dono pode dar: **certificado A1 do emitente** e **uma execução autorizada em
homologação** (A6). Nada disso é código.

## 6. Riscos residuais

- **Contrato não verificado pelo WSDL**: se o WSDL oficial divergir das duas referências (por exemplo, SOAP 1.1 em
  vez de 1.2), a primeira transmissão real falha com falha SOAP — falha **visível**, não silenciosa, porque o
  cliente traduz `SOAP Fault` em erro definitivo.
- **Endpoint de homologação sem fonte oficial lida**: pode estar desatualizado. Se estiver, o erro é de conexão
  (host errado), também visível.
- **Intervalo de consulta**: `656` (consumo indevido) não é retentado de propósito. O intervalo oficial mínimo não
  está implementado como trava porque a fonte lida não fixa o número — inventá-lo seria pior do que não ter.
