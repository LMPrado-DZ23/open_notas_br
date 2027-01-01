# Teste da NFS-e nacional 1.02 com o seu certificado

Um comando, no Windows. O padrão é o **ensaio**: ele usa o seu certificado e **não envia nada a ninguém**. Monta a nota,
a substituição e o cancelamento no leiaute 1.02, assina, confere no esquema oficial e gera o PDF com a faixa
"SEM VALOR FISCAL". A rede fica fechada do começo ao fim.

## Comando

Na pasta do projeto, dê dois cliques em `scripts\teste-restrita.cmd`, ou rode:

```
scripts\teste-restrita.cmd
```

O computador precisa do `uv` (o roteiro avisa se faltar; instala com `winget install astral-sh.uv`). Na primeira vez, o
`uv` baixa as bibliotecas do projeto pela internet, antes de o ensaio começar. O ensaio não usa Docker nem banco.

## Tenha em mãos

| Dado | Observação |
|---|---|
| e-CNPJ A1 | instalado no seu usuário do Windows, ou o arquivo `.pfx` com a senha |
| Cidade e regime | Simples, MEI ou não optante; fora do Simples, a cidade tem de usar o emissor nacional |
| Inscrição municipal | só se a prefeitura a cadastrou no sistema nacional (regras E0116 e E0120) |
| Código de tributação nacional | 6 dígitos; o grupo 99 fica fora deste roteiro |
| NBS | 9 dígitos; o roteiro procura por palavra |
| Operação e classificação do IBS/CBS | obrigatórias desde 01/10/2026 (regra E0855); na dúvida, pergunte ao contador |

**Cliente (tomador).** Não achamos fonte oficial que aceite CPF ou CNPJ fictício: o sistema confere o cadastro (regras
E0190 e E0207). Quando o imposto é do endereço do cliente, a nota exige cliente (regra E0239): use dados verdadeiros de
quem concorda, como o seu próprio CPF. Nos outros casos, o cliente pode ficar em branco.

## O certificado

- **Instalado no Windows:** o roteiro lista só os ICP-Brasil com chave e dentro da validade, com o nome mascarado. Lê o
  escolhido direto para a memória e não muda nada no Windows. Se ele foi instalado sem permitir a cópia da chave, o
  roteiro avisa e pede o arquivo `.pfx`.
- **Arquivo `.pfx`:** a senha é digitada sem aparecer na tela e não é guardada.
- Faltando 30 dias ou menos para vencer, o roteiro avisa. Vencido, ele para.

## O que fica no computador

A pasta `teste-restrita-local`, que o git ignora, guarda as respostas e, em cada execução, os XMLs, o PDF e o relatório.

- `relatorio.md` e `relatorio.json` podem ser mostrados: não têm CNPJ, CPF, nome, chave, senha nem XML.
- **O resto tem dados da empresa e do cliente:** não publique nem mande a estranhos. Apague a pasta quando quiser.

## O que o ensaio não prova

- que o certificado não foi revogado: a consulta usa a rede;
- o que só o sistema do governo decide: cadastro, convênio, serviço liberado pela cidade e inscrição municipal;
- que a Produção Restrita aceita a nota. Isso exige o envio, que este roteiro ainda não faz.
