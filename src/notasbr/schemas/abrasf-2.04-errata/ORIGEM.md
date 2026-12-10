# ERRATA — cópia de trabalho derivada do XSD oficial ABRASF NFS-e 2.04

**Esta pasta não é o arquivo oficial.** É uma cópia derivada, gerada por script determinístico, para que o
schema compile no lxml. O oficial fica intacto em `sources/oficiais/abrasf-nfse-2.04/`.

## Fonte oficial

| Item | Valor |
|---|---|
| Órgão | ABRASF — Grupo de Trabalho da NFS-e (GT-01) |
| Documento | Schema XML NFS-e versão 2.04 (`schema xml nfs-e v2-04.zip`), revisão de 26/09/2018 |
| URL | https://abrasf.org.br/biblioteca/arquivos-publicos/schema-nfse-v2-04/download |
| Arquivo versionado | `sources/oficiais/abrasf-nfse-2.04/ABRASF-NFSe-2.04-schemas.zip` (5.976 bytes) |
| sha256 do ZIP | `fb072bd0711249211828e977bb6a09163a847c5536687ae454a79438725f349a` |
| MD5 do ZIP | `2a1efae6faaab4c0a837c9a377d43f31` — igual ao publicado pela ABRASF em "Relação de códigos de hash da NFS-e versão 2.04" |
| XSD dentro do ZIP | `schema nfse v2-04.xsd` (59.942 bytes) |
| sha256 do XSD oficial | `3ba59f309ac02d7a4b41712bec75974f201823fa4e31444d27062e4de37673de` |

## Defeito do oficial

Linhas 1355-1356 do oficial declaram `minOccurs`/`maxOccurs` no elemento **global** `CompNfse`. XML
Schema 1.0 não admite esses atributos em declaração global, e o lxml recusa compilar:

```
Element '{http://www.w3.org/2001/XMLSchema}element': The attribute 'minOccurs' is not allowed., line 1356
```

## Diferença exata (única alteração de conteúdo)

```diff
-	<xsd:element name="CompNfse" type="tcCompNfse" \r\n		minOccurs="1" maxOccurs="1"/>
+	<xsd:element name="CompNfse" type="tcCompNfse"/>
```

Sem efeito sobre o que o schema aceita: em declaração global os atributos não têm semântica, e toda
referência `ref="CompNfse"` declara a própria cardinalidade. Todo o resto do arquivo é byte a byte o oficial
(inclusive CRLF e o `schemaLocation="xmldsig-core-schema20020212.xsd"` do import).

## Arquivo acrescentado

O pacote oficial **não contém** o `xmldsig-core-schema20020212.xsd` que importa. A errata põe ao lado, com
esse nome, os bytes de `src/notasbr/schemas/nfse-1.01/xmldsig-core-schema.xsd` (sha256
`8c9792a056aedcadfc95bf16f2d7448a35da40df71533e20aea37d0329980c48`), o schema W3C XMLDSig
(`http://www.w3.org/2000/09/xmldsig#`) já versionado e idêntico ao pacote oficial da NFS-e Nacional de
2026-11-24 (`tests/test_xsd_paridade.py`).

## Como regenerar e conferir

```
python -m scripts.gerar_errata_abrasf_204 --apply   # grava
python -m scripts.gerar_errata_abrasf_204 --check   # sai 1 se divergir
```

| Arquivo derivado | sha256 |
|---|---|
| `nfse-v2-04-errata.xsd` | `0f98a13e31e40d3e9a868b33c8cb7d2ba01099e4af987ac740f854b90d73cc29` |
| `xmldsig-core-schema20020212.xsd` | `8c9792a056aedcadfc95bf16f2d7448a35da40df71533e20aea37d0329980c48` |

`tests/test_abrasf204_esquema.py` prova que o oficial não compila, que a errata é reprodutível a partir do
ZIP e que difere do oficial só no trecho acima.
