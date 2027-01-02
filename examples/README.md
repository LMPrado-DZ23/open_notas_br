# Exemplos

## `quickstart.ipynb`

Tutorial executável: cria tenant, configura o fiscal, sobe o A1 de teste, emite uma NFS-e
no **adaptador mock** (sem rede), reenvia para ver a idempotência, consulta, baixa o DANFSe e cancela.

**Nada aqui emite nota fiscal real.** O adaptador `mock` responde em memória e `ambiente` é
`homologacao` (`tpAmb=2`).

### Atenção ao adaptador

O **padrão do repositório é `sefin`** (adaptador real), por decisão documentada em `.env.example`. Para
este tutorial, troque no `.env`:

```bash
NFSE_ADAPTER=mock
docker compose up -d --force-recreate api worker
```

O notebook **verifica isso sozinho**: lê `nfse_adapter` do `/health` e recusa continuar se a API estiver
com o adaptador real. A trava existe porque a alternativa — descobrir depois — é pior: uma emissão do
tutorial sairia para a SEFIN.

### Como rodar

```bash
python -m scripts.gerar_a1_de_teste --cnpj 11222333000181   # o A1 é exigido também na simulação
export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat a1-de-teste/raiz.pem)"
export NFSE_ADAPTER=mock
export ADMIN_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"   # cria a empresa
docker compose up -d postgres redis migrate api
python -m pip install jupyter httpx     # ou use a venv do bootstrap_dev.sh
jupyter notebook examples/quickstart.ipynb
```

Se você só quer ver funcionar sem abrir notebook, o mesmo fluxo está em
`python -m scripts.demo_e2e` (18 verificações, sem Jupyter).

### Validação deste exemplo (2026-11-29)

O código das células foi executado contra a stack local com `NFSE_ADAPTER=mock`, nesta ordem, com saída
real: `/health` 200 → tenant 201 → config fiscal 200 → certificado 201 → emissão **201 `authorized`** →
reenvio **200 com o mesmo `invoice_id`** → DANFSe **200, 4.013 bytes** → cancelamento **200 `cancelled`**.

**O notebook em si não foi aberto no Jupyter** nesta validação (Jupyter não está instalado no ambiente).
O que rodou foi o mesmo código, célula por célula, como script — o JSON do notebook também foi validado
(`nbformat 4`, 18 células).

### O que o notebook não prova

Que a SEFAZ aceita a nota. Isso é `L3` na [`docs/MATRIZ-COBERTURA.md`](../docs/MATRIZ-COBERTURA.md):
exige certificado A1 do emitente e Produção Restrita.

## Quer adicionar um exemplo?

Exemplo é a porta de entrada mais segura para contribuir: não toca em regra fiscal. Um bom exemplo novo
mostra **um** fluxo de ponta a ponta, roda contra o mock e diz no fim o que ele prova e o que não prova.
