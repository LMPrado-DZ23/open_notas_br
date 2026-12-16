# ADR 0019 — NFCom: substituição, ajuste, cancelamento com prova e eventos do SN

- **Estado:** aceito (com duas interpretações pendentes do dono, abaixo)
- **Escopo:** `app/nfcom/pedido.py`, `app/nfcom/gerador.py`, `app/nfcom/servico.py`, `app/api/v1/nfcom.py`,
  `app/api/v2/nfcom.py`, `app/danfe/nfcom.py`
- **Data:** 2026-12-15

## Contexto

O lote NFCom (modelo 62) recusava `finNFCom` 3 e 4 com 409, marcava a nota cancelada só pelo `cStat` 101 da
consulta e ainda não decidia o que fazer com o evento de tributação do Simples Nacional da NT 2026.005. Fontes
lidas por inteiro: MOC NFCom 1.00a Anexo I (G43 a G66, layout dos campos 75 a 90) e Visão Geral (§5.1.7, §6.1.1,
L07), XSD do pacote PL_NFCOM_1.00 NT 2026.005 RTC SN 1.01, NT 2026.002 v1.01a (motSub 06) e NT 2026.005 v1.01 (§8
e §9). Nada foi transmitido.

## Decisão

1. **O 101 da consulta não prova o cancelamento.** Só o `procEventoNFCom` do 110111 (sequência 1), vinculado (135),
   cujo pedido **e** retorno têm a chave, o ambiente, o tipo e a sequência desta nota, marca `cancelado_em`. Sem ele a
   nota fica incerta (`situacao_incerta` no v1; `estado: situacao_incerta` no v2), deixa de valer como autorizada e
   o cancelamento novo é recusado até a reconsulta. Retorno de evento sem chave, tipo ou sequência não é prova
   (a tentativa fica pendente e a consulta fecha). Mesma régua da NF3e.
2. **Eventos do Fisco só valem vinculados.** MOC §5.1.7: 135 vincula à NFCom, 136 não vincula (NFCom inexistente
   quando o evento chegou), 134 vincula a nota em outra situação. O 136 não marca a nota substituída nem bloqueia o
   cancelamento; o 134 também não é aceito (exige-se o 135, o mesmo do cancelamento). *Interpretação:* aceitar o 134
   para os 2401xx seria plausível; ficou de fora por prudência, já que o autorizador rejeita o cancelamento de
   qualquer forma.
3. **NFCom de substituição (`finNFCom` 3) e de ajuste (4).** `gSub` (`chNFCom` **ou** `gNF`, `motSub` 01 a 06; o 06 é
   da NT 2026.002) depois de `assinante`; `chNFComAnt`/`nItemAnt` como atributos do `det`. Conferidas sem o
   autorizador: G43, G44, G45 (só recusa o mês que termina antes de hoje menos 5 anos: o dia da emissão é do
   autorizador), G46, G47 e G59 (motivo da chave, na ordem da regra), G53 e G64 (CNPJ da chave = emitente), G58 e G80.
   **L07 (524):** a NFCom de substituição não se cancela; recusado antes de gravar a intenção (no v2, sem deixar
   evento incerto na linha do tempo).
4. **Ficam com o autorizador**, porque dependem de ele conhecer a nota referenciada: G48, G49, G50, G51, G52, G54,
   G55, G60, G61, G62, G63, G66 e o tpFat da nota anterior da G65; G56 (data de obrigatoriedade por UF, sem tabela
   na fonte) e G57 (facultativa a critério da UF). A existência do item `nItemAnt` na anterior também.
5. **G65 × XSD:** a regra diz `tpFat=1` para o faturamento normal; no XSD (`TFatNFCom`) normal é 0 e 1 é
   centralizado. Vale o XSD. Como só `tpFat` 0 é emitido (cofaturamento e centralizado seguem 409), a G65 vale por
   construção do lado do ajuste.
6. **Evento de tributação do SN (412140) e seu cancelamento (412141): não se implementa.** NT 2026.005 v1.01 §8 e §9:
   "Autor do Evento: Administração Tributária"; o 412140 "será gerado automaticamente pela Administração
   Tributária". Matriz: `NOT_APPLICABLE` com o trecho, e teste que lê o PDF versionado.
7. **DANFE-COM:** o Anexo II não prevê campo para a referência. Sai o quadro "REFERÊNCIA A OUTRO DOCUMENTO" (NFCom ou
   NF em papel substituída, motivo, e o item com a NFCom anterior), só quando o XML traz. Acréscimo do motor.

## Pendências que dependem do dono

- **G78 × G80.** G78: tpFat 0 exige `gFat`. G80: a NFCom de ajuste **não** leva `gFat`. A G65 obriga o ajuste a
  ter tpFat normal, então as duas valem juntas e nenhuma nota de ajuste passaria. Adotado: a G80 (regra específica do
  ajuste) prevalece, e a G78 não se aplica ao ajuste. Se o autorizador publicar o contrário, é inverter uma condição
  em `app/nfcom/pedido.py` (`_conferir_cabecalho`).
- **`chNFComAnt`/`nItemAnt` fora do ajuste.** O Anexo I admite a chave anterior na nota normal (devolução de item de
  exercício anterior) e o XSD deixa os dois atributos opcionais; o motor repassa o que veio, sem exigir o par. Só o
  ajuste (G58) exige os dois.
