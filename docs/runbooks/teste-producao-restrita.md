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
`uv` baixa as bibliotecas do projeto pela internet, antes de o ensaio começar. Se a internet cair, ele tenta três vezes e
explica; rodar de novo retoma o download. O ensaio não usa Docker nem banco.

## Enviar à Produção Restrita

Só depois de um ensaio aprovado, e só se você quiser testar com o sistema do governo:

```
scripts\teste-restrita.cmd --enviar
```

Precisa do **Docker Desktop instalado e aberto**: o roteiro cria, usa e apaga um banco próprio, sem você mexer no Docker. Na
primeira vez ele baixa o PostgreSQL.

O roteiro repete o ensaio, mostra o resumo (ambiente, cidade, serviço e valor) e só envia se você digitar `ENVIAR`. Então
emite uma nota de teste, consulta, baixa o XML e o PDF, substitui a nota (muda só a descrição) e cancela a substituta. Na
primeira recusa ele para e mostra o código do sistema nacional.

- **Produção não é opção:** o ambiente é fixo, e o roteiro confere o endereço, a configuração e cada XML.
- **Caiu no meio?** Rode o mesmo comando com o mesmo certificado. Ele pergunta ao sistema o que já existe e continua, sem
  emitir a nota de novo. Se a resposta não veio, pede para esperar 10 minutos.
- **O Docker dos outros fica intacto:** o roteiro marca o que cria e só liga, altera ou apaga o que tem a marca dele. Se
  achar outro contêiner ou volume com o mesmo nome, ele para.
- **Uma janela por vez.** Com o envio aberto em uma, a segunda para antes de perguntar qualquer coisa.
- **Não apague** a pasta `teste-restrita-local` nem o contêiner `teste-restrita-notasbr` com um teste pela metade: sem
  eles o roteiro não sabe continuar. Se faltar um dos dois, ele para antes de enviar.

### Recomeçar do zero

Só se a pasta ou o banco do teste se perdeu e não volta. A nota anterior fica no ambiente de teste do governo, sem valor
fiscal, e o próximo teste emite outra. No Docker Desktop, apague o contêiner `teste-restrita-notasbr` e, em *Volumes*, o
volume de mesmo nome. Depois apague o arquivo `teste-restrita-local\andamento.json`, se ainda existir, e rode o comando.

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
- **No envio**, ele entra no banco do teste cifrado com uma chave que só existe na memória, e é apagado no fim, também
  quando algo falha. Se o computador desligar no meio, a chave se perde, e a próxima execução apaga o que restou.
- **A cada conexão do envio**, a chave privada passa por um arquivo temporário, porque o Python só a carrega de um arquivo.
  Ela vai cifrada com uma senha sorteada que só existe na memória, e o arquivo é apagado em seguida.
- Faltando 30 dias ou menos para vencer, o roteiro avisa. Vencido, ele para.

## O que fica no computador

A pasta `teste-restrita-local`, que o git ignora, guarda as respostas e, em cada execução, os XMLs, o PDF e o relatório.

- `relatorio.md` e `relatorio.json` podem ser mostrados: não têm CNPJ, CPF, nome, chave, senha nem XML.
- **O resto tem dados da empresa e do cliente:** não publique nem mande a estranhos. Apague a pasta
  quando quiser, **desde que não haja um envio pela metade** (enquanto há, existe nela o arquivo `andamento.json`).

## O que só o envio prova

- que o certificado não foi revogado: a consulta usa a rede e acontece antes da primeira nota. Se a lista do emissor não
  responder, o teste continua e o relatório diz "NÃO CONFERIDA";
- o que só o sistema do governo decide: cadastro, convênio, serviço liberado pela cidade e inscrição municipal;
- que a Produção Restrita aceita a nota, a substituição e o cancelamento no leiaute 1.02.
