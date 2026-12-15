# ADR 0040 — Cofre do A1: cadeia ICP-Brasil e revogação por LCR, no envio e antes de cada uso

- **Estado:** aceito
- **Escopo:** `app/certificates/icp_brasil.py` (repositório de confiança e cadeia), `app/certificates/revogacao.py`
  (LCR), `app/certificates/conferencia.py` (política e cache), `app/certificates/service.py` (envio e uso),
  `app/certificates/cofre.py` (`para_conferencia`), `app/core/config.py` (`CERTIFICADO_*`),
  `app/core/catalogo_erros.py` (`CERTIFICADO_CADEIA_INVALIDA`, `CERTIFICADO_REVOGADO`), `Dockerfile`/`.dockerignore`
- **Data:** 2026-12-15
- **Origem:** auditoria da MASTER_MISSION_V7 §11 ("Cofre de A1/CSC/CSRT cifrado com AAD, cadeia ICP-Brasil e
  revogação")

## Contexto

O cofre abria o PKCS#12 com a senha e guardava. Não conferia quem emitiu o certificado nem se ele foi revogado: um
autoassinado com o CNPJ de outra empresa no SAN era aceito e assinava nota; um A1 revogado pela AC continuava
assinando até vencer.

O repositório já tinha o pacote oficial das ACs credenciadas, conferido (`sources/manifest.yaml`, entradas
`F-ICPB-AC-COMPACTADO` e `F-ICPB-HASHSHA512`):

- `sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/ACcompactado.zip` — baixado de
  `https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/ACcompactado.zip`;
- `hashsha512.txt` ao lado — de `https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/hashsha512.txt`.
  O SHA-512 do ZIP confere com ele (`49c27502…ae73040`).

Medido no pacote (186 certificados, todos PEM): **6 raízes** autoassinadas (AC Raiz Brasileira v5, v6, v7, v10,
v11 e v12); **186 de 186** com `cRLDistributionPoints` em `http://`; **0** com OCSP no `authorityInfoAccess`; 181
chaves RSA, 4 Ed448 e 1 (a raiz v7) com algoritmo de OID próprio (`1.3.6.1.4.1.44588.2.1`) que a biblioteca não lê.

## Decisão

1. **Repositório de confiança = pacote oficial com hash conferido.** `CERTIFICADO_ICP_PACOTE` (caminho) e
   `CERTIFICADO_ICP_PACOTE_SHA512` (valor do `hashsha512.txt` oficial) são configuráveis; o padrão aponta o pacote
   acima. O SHA-512 é conferido antes de ler qualquer certificado, e o ZIP é aberto dos mesmos bytes: pacote divergente, ausente ou sem raiz utilizável é
   `ErroRepositorioICP` (falha de operação, 500 — não há como conferir nada). Autoassinados viram âncoras; os demais,
   o conjunto de intermediárias. Certificado com chave ilegível fica de fora, com contagem no log. O pacote entra na
   imagem Docker (é o único ZIP de `sources/` lido em runtime; `tests/test_imagem_docker.py` sabe disso).
2. **Raiz sintética só por configuração explícita.** `CERTIFICADO_RAIZES_SINTETICAS_PEM` acrescenta âncoras para
   desenvolvimento e teste; com `ENVIRONMENT=production` o repositório recusa (`ErroRepositorioICP`). A suíte põe a
   raiz da ICP sintética (`tests/icp_sintetica.py`) no ambiente, no `conftest`. Cadeia que sobe a raiz sintética é
   avisada no log (`certificado_com_raiz_sintetica`).
3. **Cadeia conferida** (`icp_brasil.conferir_cadeia`):
   - a chave privada do PFX corresponde ao certificado (SPKI derivado da chave privada = SPKI do certificado);
   - o titular não é AC; declara `keyUsage` com assinatura digital; se declara `extendedKeyUsage`, inclui
     autenticação de cliente (exigida no mTLS com o autorizador); traz CNPJ válido (DV) no `otherName`
     2.16.76.1.3.3 do SAN, lido pelo DER (numérico ou alfanumérico);
   - a cadeia sobe até uma raiz do repositório, com assinatura conferida em cada elo; intermediária vem do PFX ou do
     pacote; **raiz trazida no PFX não é âncora**; profundidade máxima 6;
   - cada AC tem `basicConstraints` com `ca=true`, respeita `pathLen` e, se declara `keyUsage`, tem
     `keyCertSign`; cada elo está dentro da validade. O titular **vencido** segue a regra anterior: entra no envio
     sinalizado e é recusado no uso com `CERTIFICADO_VENCIDO`.
4. **Revogação por LCR, não por OCSP.** Pelo levantamento acima, LCR é o único mecanismo que toda AC credenciada
   publica; OCSP seria código sem caminho real na fonte. Cada elo abaixo da raiz é consultado na LCR do elo de cima,
   pelos endereços `http(s)` do **próprio certificado**. A consulta:
   - passa pela proteção contra SSRF dos webhooks (`app/webhooks/service.validar_destino_resolvido`): endereço
     interno, loopback, link-local, CGNAT e nome que resolve para eles são recusados antes de conectar;
   - tem teto de tempo (`CERTIFICADO_REVOGACAO_TIMEOUT_S`, 5 s) e de tamanho (`CERTIFICADO_REVOGACAO_LIMITE_BYTES`,
     30 MB, abortado durante o download), sem seguir redirecionamento;
   - só aceita LCR do emissor certo, com assinatura válida pela chave dele, `thisUpdate` não futuro e dentro do
     `nextUpdate`;
   - LCR delta, LCR com extensão crítica desconhecida, LCR indireta, parcial por motivo, ou cujo
     `issuingDistributionPoint` não cobre o certificado (só AC, só usuário final, só atributo, outro ponto de
     distribuição) não responde "não revogado": vira indeterminada com o motivo;
   - fica em cache por (endereço, emissor) até o `nextUpdate`, com teto (`CERTIFICADO_REVOGACAO_CACHE_MAX_S`, 6 h);
     falha fica em cache curto (`CERTIFICADO_REVOGACAO_CACHE_FALHA_S`, 5 min);
   - usa transporte injetável (`revogacao.transporte`); os testes trocam por dublê e nenhum fala com a rede.
5. **Política quando a revogação não pode ser consultada.**

   | Situação | Envio (`POST /v1/me/certificados`) | Uso (`abrir_para_uso`, antes de assinar ou conectar) |
   |---|---|---|
   | cadeia inválida | 422 `CERTIFICADO_CADEIA_INVALIDA`, nada é guardado | 422 `CERTIFICADO_CADEIA_INVALIDA`, uso com falha em `certificado_usos` |
   | certificado ou AC na LCR | 422 `CERTIFICADO_REVOGADO`, nada é guardado | 422 `CERTIFICADO_REVOGADO`, uso com falha |
   | LCR fora do ar, grande demais, inválida, vencida, sem endereço, endereço interno | **aceita**; aviso `certificado_revogacao_indeterminada` no log e evento `certificado.conferencia_envio` com `INDETERMINADA` e o motivo | **segue**; o mesmo aviso e evento `certificado.conferencia_uso`, uma vez por conferência executada |
   | LCR consultada, fora dela | aceita; evento `certificado.conferencia_envio` com `BOA` | segue; sem evento (o uso já fica em `certificado_usos`) |

   Por quê: recusar por indisponibilidade de um terceiro (o servidor de LCR de uma AC) derrubaria a emissão de todos
   os clientes daquela AC sem que nenhum deles tivesse feito nada errado; aceitar sem registro seria fingir que houve
   verificação. A saída é seguir, com o motivo no log e na trilha de auditoria — que o operador consulta e alerta — e
   tentar de novo a cada 5 minutos (o cache de falha), não a cada emissão.
6. **Cache da conferência** por fingerprint do certificado, até o menor prazo entre o resultado da revogação e a
   validade das ACs da cadeia. O envio sempre confere de novo (sem cache).

## Certificado já guardado

Não há coluna nova nem migration: a conferência não depende de estado persistido. Na prática:

- até a implantação, o A1 guardado assina como antes;
- **na primeira abertura para uso depois da implantação** (`abrir_para_uso`, ponto único de toda assinatura e de toda
  conexão mTLS), ele é conferido como um recém-enviado. Se a cadeia for ICP-Brasil, segue (com o resultado da LCR
  em cache); se não for — autoassinado, AC desconhecida, sem CNPJ no SAN, par trocado — a operação falha com
  `CERTIFICADO_CADEIA_INVALIDA`, o uso com falha fica em `certificado_usos` e o cliente precisa enviar um A1 válido;
- revogação indeterminada no primeiro uso não bloqueia: vale a tabela acima.

Provado em `tests/test_cofre_icp_brasil.py::TestUso` com linha gravada como antes (selada direto, sem conferência).

## Consequências

- Todo A1 de teste passou a ser emitido pela AC sintética (`tests/test_fase2_certificado.gerar_pfx`) e a AC do mTLS
  local (`tests/mtls_local.py`) ganhou `keyUsage` e entra como raiz sintética em `confiar_na_ac`.
- A rota de envio devolve o corpo do catálogo (com `codigo`) quando a recusa tem código; o resto segue o 422 antigo.
- Dois códigos novos no catálogo de erros.

## Adendo (2026-12-15): e-CPF e titular pelo serialNumber

Fonte: DOC-ICP-04 v8.4 compilado (ITI), `sources/oficiais/iti-doc-icp-04-2026-12-15/` (`F-ITI-DOC-ICP-04-V8.4`). O
titular passa a ser lido por `app/certificates/titular.titular_do_certificado(x509.Certificate) -> Titular | None`
(`Titular.tipo` = `"CNPJ"` ou `"CPF"`, `Titular.documento`), também exposto como `CertificadoA1.titular` e
`CertificadoA1.cpf`:

1. `otherName` 2.16.76.1.3.3 (e-CNPJ);
2. `otherName` 2.16.76.1.3.1 (e-CPF): das 55 posições (nascimento ddmmaaaa, CPF, NIS, RG, órgão/UF), só as posições 9
   a 19 — o CPF — são lidas; o resto é descartado na própria leitura e não vai para banco, log nem resposta;
3. `serialNumber` (OID 2.5.4.5) do DN do titular, que substitui os dois `otherName` depois de 31/12/2028 (nota (*)
   do DOC-ICP-04: "provisória, até 31/12/2028"; depois, "opcional").

CNPJ e CPF conferidos pelo DV. O cofre aceita e-CPF; `CertificadoA1.cnpj` fica `None` nele. A emissão por CPF nas
rotas é do lote `claude/nfe-conteudo-2`.

## Pendências

- **Atualização do pacote**: o ITI republica o `ACcompactado.zip` quando credencia ou descredencia AC; a raiz v5 vence
  em 2029-03-02. Trocar o pacote exige trocar `CERTIFICADO_ICP_PACOTE_SHA512` junto (o SHA-512 é o do
  `hashsha512.txt` da mesma página). Sem rotina automática: baixar da rede em runtime ampliaria a superfície.
- **Recusa no arranque**: feita em `validar_ambiente_de_execucao` (além da recusa na conferência).
- **OCSP**: entra se uma AC credenciada passar a publicá-lo e o pacote oficial mostrar isso.
