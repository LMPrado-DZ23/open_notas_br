# Brizu: notas de serviço e de produto

Como o Brizu (agenda e atendimento) emite, consulta, imprime, cancela e acompanha as notas de um atendimento.

**Este guia é executado.** Todo bloco de código roda, na ordem, em `tests/test_guia_brizu.py`, contra o motor com
dublês da SEFIN e da SEFAZ: se o contrato mudar e o guia não, o teste falha. Nada é enviado a órgão algum. Os dados
(empresa, CNPJ, CPF, valores, NCM e códigos tributários) são fictícios: os da sua empresa vêm do contador dela.

## Um atendimento, até duas notas

| O que foi vendido | Nota | Rota |
|---|---|---|
| serviço (corte, escova) | NFS-e | `POST /v1/emissoes` |
| produto para consumidor | NFC-e (modelo 65) | `POST /v2/nfce/documentos` |
| produto para empresa que quer NF-e | NF-e (modelo 55) | `POST /v2/nfe/documentos` |
| serviço **e** produto | **duas notas** | as duas chamadas, uma de cada |

Serviço e produto são documentos de autorizadores diferentes: não existe nota única aqui, nem emissão atômica. Cada
uma tem o seu desfecho, e uma pode sair autorizada com a outra recusada. O Brizu guarda, por atendimento, o
`invoice_id` da NFS-e e a `referencia` da NFC-e ou NF-e, e trata cada uma separadamente.

## Simulação, homologação e produção

| | NFS-e (serviço) | NFC-e e NF-e (produto) |
|---|---|---|
| **Simulação** (nada sai do motor) | instalação com `NFSE_ADAPTER=mock`; o pedido diz `ambiente: "homologacao"` | o pedido diz `ambiente: "simulacao"` |
| **Homologação** (ambiente de teste do governo, sem valor fiscal) | `ambiente: "homologacao"` sem o mock | `ambiente: "homologacao"` |
| **Produção** (nota de verdade) | `ambiente: "producao"` | `ambiente: "producao"` |

Este guia roda em simulação. Nenhum envio a governo foi testado por este projeto.

Depende da empresa, e o motor não resolve sozinho:

- **certificado digital A1** do CNPJ dela. É exigido até na simulação (sem ele, `422 CERTIFICADO_AUSENTE`); para
  desenvolver, gere um de teste (seção 1);
- **credenciamento** na SEFAZ da UF para NFC-e e NF-e, e endereços da UF cadastrados pela operação da instalação;
- **município aderente** ao Emissor Nacional da NFS-e, ou a integração municipal quando não for;
- **CSC**: só para o QR Code v2 da NFC-e pela rota `/v1`. O `/v2`, usado aqui, monta o QR Code v3, que não usa CSC;
- **produção habilitada** para a empresa pela operação da instalação (`PUT /v1/admin/tenants/{tenant_id}/producao`);
- **regime, NCM, CFOP, CSOSN/CST, código do serviço e alíquotas**: quem decide é o contador. Com eles, o motor calcula os
  impostos da nota de produto (seção 2.2); não troca código nem supõe alíquota que depende de lei estadual ou municipal.

## 1. Preparar a empresa (uma vez)

A conta da empresa é criada pela operação da instalação (`POST /v1/tenants`), que entrega a primeira chave. Todo
pedido leva `X-API-Key` (omitido nos blocos). Troque a chave inicial por uma com os escopos que o Brizu usa: `leitura`
para consultar e `emissao` para o que escreve. A resposta traz a chave nova, uma única vez; a anterior deixa de valer.

<!-- exemplo: status=200 guarda=api_key -->
```http
POST /v1/me/rotacionar-chave

{
  "escopos": [
    "leitura",
    "emissao"
  ]
}
```

Na instalação **de teste**, gere o A1 da empresa (no clone do motor). Um certificado autoassinado solto é recusado no
envio; o comando cria a cadeia de teste, e a instalação só confia nela com a raiz na variável, lida ao subir a API. A
variável é recusada em produção, e o certificado não vale em órgão algum.

<!-- exemplo: comando -->
```bash
python -m scripts.gerar_a1_de_teste --cnpj 11222333000181 --saida a1-de-teste
export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat a1-de-teste/raiz.pem)"
```

Reinicie a API depois disso. A senha gerada fica em `a1-de-teste/senha.txt`.

Envie o certificado A1 (formulário `multipart/form-data`: o campo `arquivo` é o `.pfx`; `senha` e `apelido` são
campos de texto):

<!-- exemplo: status=201 -->
```http
POST /v1/me/certificados
Content-Type: multipart/form-data

{
  "arquivo": "@a1-de-teste/11222333000181.pfx",
  "senha": "{senha_do_certificado}",
  "apelido": "a1"
}
```

Cadastro fiscal, por município e ambiente. Dois campos que costumam faltar:

- `regime_inicio`: desde quando vale o regime atual. Sem ele, NFS-e com competência de mês anterior é recusada;
- `proximo_numero_dps`: se a empresa já emitia NFS-e por outro sistema, na mesma série, informe o próximo número
  livre. Omitido numa atualização, o contador continua como está.

<!-- exemplo: status=200 espera=serie_dps:1 espera=proximo_numero_dps:101 -->
```http
PUT /v1/me/config-fiscal

{
  "municipio_ibge": "5208707",
  "uf": "GO",
  "ambiente": "homologacao",
  "aderente_emissor_nacional": true,
  "simples_nacional": true,
  "optante_mei": false,
  "regime_tributario": 1,
  "regime_inicio": "2026-01-01",
  "codigo_tributacao_nacional": "060101",
  "serie_dps": "1",
  "proximo_numero_dps": 101
}
```

A numeração da NFC-e e da NF-e é do motor, por CNPJ, ambiente e série (`serie`, padrão 1). Quem vem de outro emissor
manda `numero` com `finalidade_numero: "migracao"` na primeira nota, ou usa outra série.

Webhook (seção 9): configure antes de emitir. O `segredo` aparece uma única vez.

<!-- exemplo: status=200 guarda=segredo -->
```http
POST /v1/me/webhook

{
  "url": "https://brizu.exemplo.com.br/webhooks/notas"
}
```

### Conferência prévia

`GET /v2/preflight` diz o que falta, sem reservar número nem enviar nada. `pronto: false` aponta os itens com
`bloqueia: true`, cada um com a ação. `acao_externa` não bloqueia, mas é ato da empresa fora do motor (credenciamento).

<!-- exemplo: status=200 espera=pronto:true -->
```http
GET /v2/preflight?modelo=nfse&ambiente=homologacao&cnpj=11222333000181&municipio=5208707
```

<!-- exemplo: status=200 espera=pronto:true -->
```http
GET /v2/preflight?modelo=nfce&ambiente=simulacao&cnpj=11222333000181&uf=GO
```

<!-- exemplo: status=200 espera=pronto:true -->
```http
GET /v2/preflight?modelo=nfe&ambiente=simulacao&cnpj=11222333000181&uf=GO
```

## 2. Atendimento com serviço e produto

O atendimento `ag-9876` teve um corte (R$ 90,00) e uma pomada (R$ 35,00). São duas chamadas, cada uma com o seu
valor, inclusive na forma de pagamento.

### 2.1 Serviço: NFS-e

A `Idempotency-Key` é obrigatória. Derive-a do atendimento (`brizu:{atendimento}`) e grave-a **antes** de chamar.
Sem `competencia`, vale o mês da emissão. Serviço de mês anterior leva `competencia` (`AAAA-MM`) e `data_competencia`
(`AAAA-MM-DD`, o dia do serviço).

<!-- exemplo: status=201 guarda=invoice_id espera=status:authorized -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9876

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9876"
}
```

O mesmo pedido de novo não gera segunda nota: devolve a primeira, com `200` e `ja_existia: true`. A mesma chave com
outro conteúdo é `409`, com `codigo: "IDEMPOTENCIA_CONFLITO"`.

<!-- exemplo: status=200 espera=ja_existia:true espera=invoice_id:{invoice_id} -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9876

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9876"
}
```

<!-- exemplo: status=409 espera=codigo:IDEMPOTENCIA_CONFLITO -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9876

{
  "valor": "95.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9876"
}
```

Produção é `ambiente: "producao"`, com três coisas: o cadastro fiscal **de produção** (outro `PUT`, igual ao da
seção 1), a habilitação da empresa pela operação e uma chave com o escopo `producao`. Faltando o cadastro, é `422`;
com ele e sem as outras duas, `403`. Nos dois casos nada é enviado.

> **`ambiente: "producao"` emite nota de verdade**, também nos atalhos. Quem já mandava esse campo e recebia nota de
> teste precisa tirá-lo antes de a empresa ter produção habilitada. Nenhum envio a governo foi testado ainda: não
> habilite produção antes de validar em homologação.

<!-- exemplo: status=200 -->
```http
PUT /v1/me/config-fiscal

{
  "municipio_ibge": "5208707",
  "uf": "GO",
  "ambiente": "producao",
  "aderente_emissor_nacional": true,
  "simples_nacional": true,
  "optante_mei": false,
  "regime_tributario": 1,
  "regime_inicio": "2026-01-01",
  "codigo_tributacao_nacional": "060101",
  "serie_dps": "1",
  "proximo_numero_dps": 101
}
```

<!-- exemplo: status=403 espera=codigo:AMBIENTE_PRODUCAO_NAO_HABILITADO -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9876:producao

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "producao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9876"
}
```

### 2.2 Produto: calcular os impostos

Mande a venda com a classificação que o contador deu a cada produto. O motor devolve os grupos de imposto de cada item, o
total e a identificação do cálculo, prontos para o pedido da nota. Nada é gravado nem enviado à SEFAZ.

<!-- exemplo: status=200 espera=situacao:calculado espera=valor_da_nota_cents:3500 espera=total_a_pagar_cents:3500 espera=v2.itens.0.ICMS.CSOSN:102 -->
```http
POST /v1/tributario/venda/calcular

{
  "modelo": "65",
  "regime": "simples_nacional",
  "simples_regime_regular": false,
  "data_emissao": "2027-01-15",
  "uf_emitente": "GO",
  "itens": [
    {
      "NCM": "33059000",
      "CFOP": "5102",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 3500,
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49"
      },
      "COFINS": {
        "CST": "49"
      }
    }
  ]
}
```

- `data_emissao` é o dia da nota em Brasília: a regra muda com a data;
- desconto, frete, seguro e outras despesas da venda inteira vão no cabeçalho (`vDesc_cents`, `vFrete_cents`, `vSeg_cents`,
  `vOutro_cents`): o motor rateia entre os itens, e a soma fecha no centavo;
- `total_a_pagar_cents` é o que `pag.detPag` tem de somar;
- na NF-e (`"modelo": "55"`), mande também `uf_destino`, `indFinal` e `indIEDest`, iguais aos do pedido da nota;
- na devolução, a rota é `POST /v1/tributario/devolucao/calcular`, com os valores da nota original.

Faltou um dado, `situacao` volta `pendente`, `v2` volta nulo, e `pendencias` diz o campo e onde achá-lo. Aqui o CSOSN 101, que
dá crédito ao comprador, foi sem a alíquota do crédito. Não emita antes de resolver:

<!-- exemplo: status=200 espera=situacao:pendente espera=v2:none espera=itens.0.pendencias.0.campo:itens[1].ICMS.pCredSN_ppm -->
```http
POST /v1/tributario/venda/calcular

{
  "modelo": "55",
  "regime": "simples_nacional",
  "simples_regime_regular": false,
  "data_emissao": "2027-01-15",
  "uf_emitente": "GO",
  "uf_destino": "GO",
  "indFinal": "0",
  "indIEDest": "1",
  "itens": [
    {
      "NCM": "33059000",
      "CFOP": "5102",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 3500,
      "ICMS": {
        "orig": "0",
        "CSOSN": "101"
      },
      "PIS": {
        "CST": "49"
      },
      "COFINS": {
        "CST": "49"
      }
    }
  ]
}
```

Com `recusado`, o código não serve àquele regime, modelo ou data, e `recusas` diz a regra. Com `calculado`, junte a resposta ao
pedido da nota:

<!-- exemplo: python -->
```python
def com_tributos(pedido: dict, resposta: dict) -> dict:
    """O pedido da nota com os impostos calculados: só existe quando `situacao` é `calculado`."""
    v2 = resposta["v2"]
    return {
        **pedido,
        "emitente": {**pedido["emitente"], **v2["emitente"]},
        "itens": [
            {**item, **tributos}
            for item, tributos in zip(pedido["itens"], v2["itens"], strict=True)
        ],
        "total": v2["total"],
        "calculo": v2["calculo"],
    }
```

Venda com mais de 20 itens pode receber `503 CALCULO_OCUPADO`: repita depois do tempo de `Retry-After`.

### 2.3 Produto: NFC-e

A `referencia` tem exatamente 32 letras ou números, vai no corpo e repetida no cabeçalho `Idempotency-Key`, e é o nome
da nota nas outras rotas. Derive-a do atendimento, para a repetição achar a mesma:

<!-- exemplo: python -->
```python
import hashlib


def referencia(atendimento: str) -> str:
    """32 caracteres [A-Za-z0-9], sempre os mesmos para o mesmo atendimento."""
    return hashlib.sha256(f"brizu:{atendimento}:produtos".encode()).hexdigest()[:32]
```

Os pontos que costumam travar na primeira tentativa:

- `nfce` é **obrigatório**, mesmo vazio (`{}`: o motor usa as URLs oficiais da UF);
- dinheiro é inteiro em centavos (`_cents`), alíquota em partes por milhão (`_ppm`), quantidade em texto (`_dec`);
- os totais são seus: o motor soma de novo e recusa divergência (`TOTAL_DIVERGENTE`);
- `pag` é obrigatório; cartão e PIX levam `card`, com `tpIntegra: "2"` quando o pagamento não é integrado ao emissor;
- consumidor não identificado vai sem `destinatario`;
- `calculo` identifica quem calculou o tributo: o da resposta da seção 2.2, ou o seu, se o Brizu calcular por conta própria;
- a UF pode exigir a vinculação do pagamento eletrônico à nota. Em Goiás, veja "Pagamento depois da emissão (ECONF)" em
  [`contrato-v2.md`](contrato-v2.md) e confirme com o contador.

<!-- exemplo: status=201 guarda=nfce:referencia espera=estado:autorizado espera=autoridade:simulador -->
```http
POST /v2/nfce/documentos
Idempotency-Key: c15748055f0ae6ae54d01e0b593f9ccb

{
  "referencia": "c15748055f0ae6ae54d01e0b593f9ccb",
  "ambiente": "simulacao",
  "calculo": {
    "id": "ag-9876",
    "motor": "brizu",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "natOp": "VENDA DE MERCADORIA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Salao Exemplo",
    "ie": "1234567890",
    "crt": "1",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "POMADA1",
      "xProd": "Pomada modeladora",
      "NCM": "33059000",
      "CFOP": "5102",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 3500,
      "vProd_cents": 3500,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 3500,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 3500
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "17",
        "vPag_cents": 3500,
        "card": {
          "tpIntegra": "2"
        }
      }
    ]
  },
  "infCpl": "Atendimento ag-9876",
  "nfce": {}
}
```

**Confira `estado`, não só o código HTTP:** nota recusada pela SEFAZ também volta `201`, com `estado: "rejeitado"` e o
motivo em `rejeicao`. A resposta traz `avisos`, que não impedem a autorização.

Repetir o mesmo corpo devolve a mesma nota (`200`, `ja_existia: true`):

<!-- exemplo: status=200 espera=ja_existia:true -->
```http
POST /v2/nfce/documentos
Idempotency-Key: c15748055f0ae6ae54d01e0b593f9ccb

{
  "referencia": "c15748055f0ae6ae54d01e0b593f9ccb",
  "ambiente": "simulacao",
  "calculo": {
    "id": "ag-9876",
    "motor": "brizu",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "natOp": "VENDA DE MERCADORIA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Salao Exemplo",
    "ie": "1234567890",
    "crt": "1",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "POMADA1",
      "xProd": "Pomada modeladora",
      "NCM": "33059000",
      "CFOP": "5102",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 3500,
      "vProd_cents": 3500,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 3500,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 3500
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "17",
        "vPag_cents": 3500,
        "card": {
          "tpIntegra": "2"
        }
      }
    ]
  },
  "infCpl": "Atendimento ag-9876",
  "nfce": {}
}
```

## 3. Quando o comprador é empresa: NF-e

Mesmo corpo da NFC-e, **sem** `nfce`, com `destinatario` completo (endereço incluído), na rota da NF-e. `indIEDest`
é `9` para quem não é contribuinte do ICMS; contribuinte vai com `1` e a `IE`.

<!-- exemplo: status=201 guarda=nfe:referencia espera=estado:autorizado -->
```http
POST /v2/nfe/documentos
Idempotency-Key: 9678a5c4557737f334f6ca97433a4dea

{
  "referencia": "9678a5c4557737f334f6ca97433a4dea",
  "ambiente": "simulacao",
  "calculo": {
    "id": "ag-9877",
    "motor": "brizu",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "natOp": "VENDA DE MERCADORIA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Salao Exemplo",
    "ie": "1234567890",
    "crt": "1",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "POMADA1",
      "xProd": "Pomada modeladora",
      "NCM": "33059000",
      "CFOP": "5102",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 3500,
      "vProd_cents": 3500,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 3500,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 3500
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "17",
        "vPag_cents": 3500,
        "card": {
          "tpIntegra": "2"
        }
      }
    ]
  },
  "infCpl": "Atendimento ag-9877",
  "destinatario": {
    "documento": "11222333000262",
    "indIEDest": "9",
    "nome": "Empresa Cliente Exemplo",
    "logradouro": "Rua B",
    "numero": "2",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  }
}
```

O serviço prestado a uma empresa é a mesma chamada de 2.1, com o CNPJ em `tomador_documento`.

## 4. Consultar, PDF e XML

NFS-e, pelo `invoice_id`. `status` é `authorized`, `cancelled`, `rejected`, `processing` (sem desfecho ainda) ou
`error`. O XML autorizado vem em `xml_autorizado`, e o PDF é o DANFSe.

<!-- exemplo: status=200 espera=status:authorized espera=documento.tem_xml_autorizado:true -->
```http
GET /v1/emissoes/{invoice_id}
```

<!-- exemplo: status=200 espera=tipo:application/pdf -->
```http
GET /v1/emissoes/{invoice_id}/danfse
```

Perdeu o `invoice_id`? Liste e procure pela sua `idempotency_key` (mais novas primeiro; `limite` até 200 e
`deslocamento` para paginar). Não há filtro pela chave.

<!-- exemplo: status=200 espera=0.idempotency_key:brizu:ag-9876 -->
```http
GET /v1/emissoes?limite=50
```

NFC-e e NF-e, pela `referencia` (consultar não vai à SEFAZ):

<!-- exemplo: status=200 espera=estado:autorizado -->
```http
GET /v2/nfce/documentos/{nfce}
```

<!-- exemplo: status=200 espera=tipo:application/pdf -->
```http
GET /v2/nfce/documentos/{nfce}/pdf
```

<!-- exemplo: status=200 espera=tipo:application/xml -->
```http
GET /v2/nfce/documentos/{nfce}/xml
```

<!-- exemplo: status=200 espera=tipo:application/pdf -->
```http
GET /v2/nfe/documentos/{nfe}/pdf
```

<!-- exemplo: status=200 espera=tipo:application/xml -->
```http
GET /v2/nfe/documentos/{nfe}/xml
```

## 5. Substituir a NFS-e que saiu errada

Substituir emite uma NFS-e nova (a substituta) que cancela a antiga no mesmo ato. A substituta tem a **mesma
competência** da antiga.

**Empresa do Simples Nacional (MEI incluído) não troca o valor nem o cliente pela substituição** (`422`, regras
E0061/E0063): valor ou cliente errado se resolve cancelando (seção 6) e emitindo de novo, com outra chave. A
substituição serve para o resto, como a descrição. `codigo_cancelamento`: `01` desenquadramento do Simples, `02` enquadramento no Simples,
`03`/`04` inclusão/exclusão retroativa de imunidade ou isenção, `05` rejeição pelo tomador, `99` outros (com `motivo`
de 15 a 255 caracteres). A `Idempotency-Key` é obrigatória e é **outra**, não a da emissão.

Trocar o valor é recusado, sem enviar nada:

<!-- exemplo: status=422 -->
```http
POST /v1/emissoes/{invoice_id}/substituicao
Idempotency-Key: brizu:ag-9876:substituicao-valor

{
  "valor": "110.00",
  "descricao": "Corte feminino e hidratacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "codigo_cancelamento": "99",
  "motivo": "Descricao do servico saiu incompleta na primeira nota"
}
```

Corrigindo a descrição:

<!-- exemplo: status=201 guarda=substituta_id:invoice_id espera=status:authorized -->
```http
POST /v1/emissoes/{invoice_id}/substituicao
Idempotency-Key: brizu:ag-9876:substituicao

{
  "valor": "90.00",
  "descricao": "Corte feminino e hidratacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "codigo_cancelamento": "99",
  "motivo": "Descricao do servico saiu incompleta na primeira nota"
}
```

A antiga fica `cancelled`, e a substituta aponta para ela:

<!-- exemplo: status=200 espera=status:cancelled espera=substituicao.situacao:substituida -->
```http
GET /v1/emissoes/{invoice_id}
```

<!-- exemplo: status=200 espera=substituicao.substitui_invoice_id:{invoice_id} -->
```http
GET /v1/emissoes/{substituta_id}
```

Nota já cancelada ou substituída não se substitui de novo:

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{invoice_id}/substituicao
Idempotency-Key: brizu:ag-9876:substituicao-2

{
  "valor": "110.00",
  "descricao": "Corte feminino e hidratacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "codigo_cancelamento": "99",
  "motivo": "Descricao do servico saiu incompleta na primeira nota"
}
```

NFC-e e NF-e não têm essa substituição: cancele e emita outra.

## 6. Cancelar cada nota

Cancelar uma não cancela a outra: se o atendimento inteiro caiu, faça as duas chamadas. Há prazo legal, que varia por
documento: cancele assim que souber.

NFS-e: `c_motivo` é `1` (erro na emissão), `2` (serviço não prestado) ou `9` (outros); `x_motivo`, de 15 a 255
caracteres. Cancelar de novo é `409`.

<!-- exemplo: status=200 espera=status:cancelled -->
```http
POST /v1/emissoes/{substituta_id}/cancelamento

{
  "c_motivo": "2",
  "x_motivo": "Cliente nao compareceu ao atendimento"
}
```

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{substituta_id}/cancelamento

{
  "c_motivo": "2",
  "x_motivo": "Cliente nao compareceu ao atendimento"
}
```

NFC-e e NF-e: um evento `cancelamento`. O campo é `dados.justificativa`, e `idempotencia` (8 a 64 caracteres)
identifica o pedido: na queda, repita o mesmo.

<!-- exemplo: status=201 espera=estado:registrado -->
```http
POST /v2/nfce/documentos/{nfce}/eventos

{
  "tipo": "cancelamento",
  "idempotencia": "ag-9876-cancelar",
  "dados": {
    "justificativa": "Cliente desistiu da compra no balcao"
  }
}
```

<!-- exemplo: status=200 espera=estado:cancelado -->
```http
GET /v2/nfce/documentos/{nfce}
```

<!-- exemplo: status=201 espera=estado:registrado -->
```http
POST /v2/nfe/documentos/{nfe}/eventos

{
  "tipo": "cancelamento",
  "idempotencia": "ag-9877-cancelar",
  "dados": {
    "justificativa": "Cliente desistiu da compra no balcao"
  }
}
```

## 7. A rede caiu: nunca emita outra nota

A regra é uma só: **repita com a mesma chave ou referência e descubra o desfecho.** Chave nova para a mesma venda é
como se emite em duplicidade.

### 7.1 Serviço

Se só a resposta do envio se perde, o motor consulta a nota na mesma chamada e responde `201` normalmente (`ag-9881`):

<!-- exemplo: status=201 queda=resposta espera=status:authorized -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9881

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9881"
}
```

Se a consulta também falha, o desfecho fica desconhecido (`ag-9878`). A resposta é `502` com
`pode_ter_sido_processada: true`, sem `invoice_id`:

<!-- exemplo: status=502 queda=rede espera=pode_ter_sido_processada:true -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9878

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9878"
}
```

Repetir o mesmo pedido devolve a emissão em `processing`, com o `invoice_id`, sem reenviar:

<!-- exemplo: status=200 guarda=presa:invoice_id espera=status:processing -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9878

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9878"
}
```

Reconcilie: o motor pergunta pela nota e a grava se ela existir. Se o governo disser que não a conhece, a emissão
continua `processing`; passados 10 minutos, repetir o mesmo pedido consulta de novo e só então reenvia o mesmo
documento. Reconciliar o que já tem desfecho é `409`.

<!-- exemplo: status=200 espera=status:authorized -->
```http
POST /v1/emissoes/{presa}/reconciliar
```

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{presa}/reconciliar
```

Recusa certa não é queda: o município ou a SEFIN disseram não, a resposta é `502` **sem**
`pode_ter_sido_processada`, e sai o aviso `nfse.rejeitada`. Corrija o dado e emita com outra chave.

<!-- exemplo: status=502 queda=recusa -->
```http
POST /v1/emissoes
Idempotency-Key: brizu:ag-9890

{
  "valor": "90.00",
  "descricao": "Corte feminino",
  "ambiente": "homologacao",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "referencia_externa": "ag-9890"
}
```

### 7.2 Produto

Na simulação, `cenario_simulacao: "sem_resposta"` reproduz a queda. A resposta é `504`. Abaixo, "corpo de 2.3" é o
JSON da NFC-e daquela seção; o bloco mostra só os campos que mudam.

<!-- exemplo: status=504 corpo=nfce espera=pode_ter_sido_processada:true -->
```http
POST /v2/nfce/documentos
Idempotency-Key: 175c2486fad03f2112c3a68c2fee0d7a

{
  "referencia": "175c2486fad03f2112c3a68c2fee0d7a",
  "cenario_simulacao": "sem_resposta"
}
```

Repetir não reenvia; devolve a nota como está:

<!-- exemplo: status=200 corpo=nfce espera=estado:situacao_incerta -->
```http
POST /v2/nfce/documentos
Idempotency-Key: 175c2486fad03f2112c3a68c2fee0d7a

{
  "referencia": "175c2486fad03f2112c3a68c2fee0d7a",
  "cenario_simulacao": "sem_resposta"
}
```

Pergunte à SEFAZ com `reconsultar`:

<!-- exemplo: status=200 espera=estado:erro_envio -->
```http
POST /v2/nfce/documentos/175c2486fad03f2112c3a68c2fee0d7a/reconsultar
```

Há dois desfechos. `autorizado`: a nota existe, entregue-a. `erro_envio` (o simulado, acima): a SEFAZ não a tem; só
então envie outra **referência** com `substitui_referencia` apontando para a anterior, e o número é reaproveitado.
O mesmo vale para `rejeitado`, depois de corrigir o que `rejeicao` aponta.

<!-- exemplo: status=201 corpo=nfce espera=estado:autorizado -->
```http
POST /v2/nfce/documentos
Idempotency-Key: 3ea91ca86b9883143bab867a1e91be2b

{
  "referencia": "3ea91ca86b9883143bab867a1e91be2b",
  "substitui_referencia": "175c2486fad03f2112c3a68c2fee0d7a"
}
```

## 8. O atalho `/v1/integracoes/brizu/atendimentos`

A rota feita para o Brizu recebe o evento de atendimento pago e monta a NFS-e. **Sem `ambiente`, emite em
homologação**, sem valor fiscal. Com `ambiente: "producao"`, valem as mesmas três coisas da seção 2.1 (cadastro fiscal
de produção, habilitação pela operação e chave com o escopo `producao`). Substituição, consulta, PDF e cancelamento
são as rotas `/v1/emissoes`, pelo `invoice_id` da resposta. Use um caminho só por atendimento: a chave dela é
`brizu:{evento_id}`, a mesma que `/v1/emissoes` usa neste guia.

| Campo | Obrigatório | Regra |
|---|---|---|
| `evento_id` | **sim** | chave de idempotência (gravada como `brizu:{evento_id}`) |
| `valor` | **sim** | maior que zero |
| `servico` | **sim** | **não** é `descricao` |
| `competencia` | não | `AAAA-MM`; padrão é o mês corrente |
| `data_competencia` | se `competencia` não for o mês corrente | `AAAA-MM-DD`, o dia do serviço |
| `cliente` | não | objeto com `nome`, `documento`, `email` |
| `agendamento_id` | não | referência do agendamento |
| `ambiente` | não | `homologacao` (padrão) ou `producao`; o mesmo `evento_id` não muda de ambiente |

A resposta traz `ambiente`: aquele em que a nota saiu. Só `producao` tem efeito fiscal; num evento antigo, o valor pode
ser diferente do que o pedido diz.

<!-- exemplo: status=201 espera=parceiro:brizu espera=status:authorized espera=ambiente:homologacao -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9879",
  "valor": 90.0,
  "servico": "Corte feminino",
  "cliente": {
    "nome": "Cliente Exemplo",
    "documento": "11144477735"
  },
  "agendamento_id": "AG-1"
}
```

<!-- exemplo: status=200 espera=ja_existia:true -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9879",
  "valor": 90.0,
  "servico": "Corte feminino",
  "cliente": {
    "nome": "Cliente Exemplo",
    "documento": "11144477735"
  },
  "agendamento_id": "AG-1"
}
```

Produção sem a habilitação é recusada antes de qualquer envio:

<!-- exemplo: status=403 -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9882",
  "valor": 90.0,
  "servico": "Corte feminino",
  "ambiente": "producao"
}
```

A queda aqui responde **`504`** (`AUTORIZADOR_TIMEOUT`), com o `invoice_id` e `pode_ter_sido_processada: true`. Recusa
certa é `422`, também com o `invoice_id` quando a nota ficou registrada. **Reenvie o mesmo `evento_id`**: o motor
pergunta pela nota antes de qualquer reenvio e nunca emite outra. Enquanto o primeiro envio ainda espera a resposta,
ou quando não dá para consultar, é `409 IDEMPOTENCIA_EM_ANDAMENTO`.

Se a repetição esbarrar em outro problema (certificado vencido, cadastro alterado, chave sem permissão, falha do motor),
a resposta continua trazendo `invoice_id` e `pode_ter_sido_processada: true`: **corrija o que ela apontar e repita o
mesmo `evento_id`; não emita outra.** Para um pedido bem formado
(um objeto JSON), só um `422` sem `pode_ter_sido_processada` garante que não há nota. **O sinal confiável é essa marca,
não o `codigo`**: a dúvida também chega com outro código, ou sem nenhum.

<!-- exemplo: status=504 queda=rede guarda=do_atalho:invoice_id espera=pode_ter_sido_processada:true -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9880",
  "valor": 90.0,
  "servico": "Corte feminino",
  "cliente": {
    "nome": "Cliente Exemplo",
    "documento": "11144477735"
  },
  "agendamento_id": "AG-1"
}
```

Minutos depois, o mesmo evento traz a nota:

<!-- exemplo: status=200 espera=status:authorized espera=invoice_id:{do_atalho} espera=ja_existia:true -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9880",
  "valor": 90.0,
  "servico": "Corte feminino",
  "cliente": {
    "nome": "Cliente Exemplo",
    "documento": "11144477735"
  },
  "agendamento_id": "AG-1"
}
```

## 9. Webhooks

Cada aviso é um `POST` JSON para a sua URL. Responda `2xx` depressa; falha de rede, `408`, `429` e `5xx` são
reenviados por até 72 horas, e outro `4xx` encerra a entrega. O mesmo aviso pode chegar mais de uma vez
(deduplique pelo `webhook-id`) e fora de ordem: use-o como sinal e **consulte a nota** antes de agir.

| `webhook-event` | Quando | Campos para achar a nota |
|---|---|---|
| `nfse.autorizada` | NFS-e autorizada, inclusive a substituta | `invoice_id`, `idempotency_key` |
| `nfse.substituida` | a NFS-e antiga foi substituída (não sai `nfse.cancelada` para ela) | `invoice_id` |
| `nfse.cancelada` | a NFS-e foi cancelada | `invoice_id`, `idempotency_key` |
| `nfse.rejeitada` | o município ou a SEFIN recusou a NFS-e | `invoice_id`, `idempotency_key`, `codigos` |
| `documento.estado_alterado` | NFC-e ou NF-e mudou de estado | `modelo`, `referencia`, `estado` |
| `evento.registrado` | evento (cancelamento) registrado | `modelo`, `referencia`, `evento` |

Cada fato avisa uma vez, venha o desfecho da chamada, da reconciliação ou da varredura do motor.

A assinatura segue o Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature`). Atenção: o `segredo`
devolvido por `/v1/me/webhook` é um texto sem o prefixo `whsec_`; a chave do HMAC são os bytes desse texto. Numa
biblioteca do padrão, informe `whsec_` seguido do base64 dele. Verifique sobre o corpo **cru**, antes de interpretar o
JSON:

<!-- exemplo: python -->
```python
import base64
import hashlib
import hmac
import time


def verificar_webhook(segredo: str, cabecalhos: dict[str, str], corpo: bytes) -> bool:
    """`cabecalhos` com os nomes em minúsculas; `corpo` são os bytes recebidos."""
    try:
        entrega = cabecalhos["webhook-id"]
        momento = int(cabecalhos["webhook-timestamp"])
        assinaturas = cabecalhos["webhook-signature"].split(" ")
    except (KeyError, ValueError):
        return False
    if abs(time.time() - momento) > 300:  # aviso velho: pode ser repetição maliciosa
        return False
    mensagem = f"{entrega}.{momento}.".encode() + corpo
    digest = hmac.new(segredo.encode(), mensagem, hashlib.sha256).digest()
    esperada = f"v1,{base64.b64encode(digest).decode()}".encode()
    # Na troca de segredo vêm duas assinaturas: basta uma conferir.
    return any([hmac.compare_digest(esperada, recebida.encode()) for recebida in assinaturas])
```

Detalhes, rotação de segredo e reenvio: [`../WEBHOOKS.md`](../WEBHOOKS.md).

## 10. Erros comuns

| Sintoma | Causa e o que fazer |
|---|---|
| `422 PEDIDO_INVALIDO` com `nfce` em `detalhes` | faltou `"nfce": {}` na NFC-e, ou veio na NF-e |
| `422 REGRA_LEIAUTE` com `pag/detPag[1]/card` | cartão ou PIX sem o grupo `card` |
| `422 TOTAL_DIVERGENTE` ou `TRIBUTO_INCONSISTENTE` | a conta enviada não fecha; `detalhes` mostra o campo |
| `201` com `estado: "rejeitado"` | recusa da SEFAZ: leia `rejeicao`, corrija e envie outra referência com `substitui_referencia` |
| `409 TENTATIVA_ANTERIOR_NAO_FINAL` | a anterior ainda pode existir: reconsulte antes |
| `409` que diz que a chave já foi usada (`IDEMPOTENCIA_CONFLITO` no `/v2`) | a mesma chave ou referência com outro conteúdo |
| `504` (produto) ou `502` (serviço) com `pode_ter_sido_processada` | seção 7: não emita outra |
| `504` no atalho | o mesmo: desfecho desconhecido; reenvie o mesmo `evento_id` |
| `422` no atalho pedindo `servico` | mandou `descricao` |
| `403 ESCOPO_INSUFICIENTE` | chave sem `emissao` |
| `403 AMBIENTE_PRODUCAO_NAO_HABILITADO` | a operação ainda não habilitou a produção |

## E a rota de vendas?

`POST /v2/vendas` registra a venda e deixa uma regra da empresa decidir o documento e a hora (no registro ou no
pagamento confirmado). Cada venda tem uma natureza só, então serviço e produto continuam sendo duas vendas. Para o
serviço, o documento da resposta traz o `invoice_id` (além da chave `venda:{referencia}`), que é o das rotas de PDF,
substituição e cancelamento. Este guia usa as rotas diretas.
