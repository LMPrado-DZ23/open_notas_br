# Checklist de lançamento

Documento de trabalho do mantenedor. **Nada aqui foi publicado** — é o roteiro e o rascunho, para revisão
antes de qualquer ação externa.

## 0. Antes de divulgar (bloqueadores reais)

Sem estes itens, divulgar gera issue que não dá para responder e expectativa que o projeto não cumpre.

- [ ] `README.md` abre com o que o projeto **faz** e o que **não faz** (hoje: seção Production readiness)
- [ ] `docs/ROADMAP.md` com os três blocos e a dívida técnica medida
- [ ] Templates de issue funcionando (bug + melhoria + config com canal de segurança)
- [ ] `SECURITY.md` com prazos e canal privado
- [ ] `CONTRIBUTING.md` com setup verificado — **rodar `bash scripts/bootstrap_dev.sh` numa máquina limpa**
- [ ] Discussões habilitadas (`docs/maintainers/enable_discussions.md`)
- [ ] Pelo menos **5 good first issues** publicadas (`docs/maintainers/good_first_issues.md`)
- [ ] Release `0.2.0` com tag e GitHub Release (o `release-please` cria ao mergear o PR de release)
- [ ] CI verde no `main` **e** no PR que introduz tudo isto
- [ ] Nenhum segredo, `.env` ou certificado no histórico (`git log --all -- .env '*.pfx'`)

## 1. Onde divulgar

| Canal | Formato | Por que ali | Risco |
|---|---|---|---|
| **r/brdev** | post técnico, tom de relato | público exato: dev brasileiro que sofre com nota fiscal | moderado; leia as regras de self-promotion |
| **r/Python** | "Showcase" / texto técnico | alcance internacional em Python | alto ruído; só funciona com ângulo técnico |
| **r/brdevfiscal** (se existir; conferir) | post curto | nicho fiscal | público pequeno |
| **Hacker News — Show HN** | título seco + comentário do autor | curiosidade técnica (XMLDSig, C14N, multi-tenant) | pode passar em branco; postar uma vez |
| **PyCoder's Weekly** | sugestão por formulário | newsletter com curadoria; aceita projeto open source | exige material pronto |
| **Python Weekly** | idem | idem | idem |
| **LinkedIn** | post com foco no diferencial | rede do mantenedor; conversão para usuário | menos técnico, mais alcance comercial |
| **Awesome Lists** (ex.: awesome-python-brazil) | PR adicionando o projeto | tráfego permanente | exige que o projeto cumpra o critério da lista |

**Não divulgar em:** grupo de contabilidade sem contexto técnico, fórum de concorrente, ou qualquer lugar
onde "emite nota fiscal" seja lido como "substitui seu emissor" — o projeto **não** emite em produção.

## 2. O que dizer (e o que não dizer)

Regras que valem para todos os canais:

- **Diga o que é:** motor e microserviço open source (MIT) para documentos fiscais brasileiros, com
  multi-tenant, assinatura XMLDSig e cobertura de testes 100%.
- **Diga o que não é:** não é emissor homologado em produção. NFS-e foi autorizada **uma vez** em
  Produção Restrita; NF-e/CT-e/MDF-e têm geração e validação, sem transmissão.
- **Nunca** prometa "pronto para produção", "10/10", "substitui gateway pago" ou "homologado".
- **Nunca** use CNPJ de cliente, XML autorizado ou dado fiscal real em print, vídeo ou post.

## 3. Rascunho — r/brdev

> **Título:** Fiz um motor open source (MIT) de NFS-e/NF-e/CT-e/MDF-e em Python — e passei mais tempo
> provando o que ele *não* faz
>
> **Corpo:**
>
> Trabalho com emissão fiscal há tempo e a parte que sempre me incomodou não é gerar XML — é saber se o
> que você gerou está certo. Então o projeto foi construído em volta de evidência:
>
> - 2.527 testes, cobertura de 100% de linha **e** ramo (piso no CI, não sugestão)
> - um gate de 9 verificações, incluindo manifesto SHA-256 dos 115 XSD oficiais
> - cada capacidade marcada como `PASS` / `PARTIAL` / `NOT_TESTED` / `BLOCKED`, com a limitação escrita
>
> O que está provado: NFS-e padrão nacional (DPS → SEFIN) com mTLS, assinatura XMLDSig, cofre A1 em
> AES-256-GCM, multi-tenant com isolamento testado — e **uma** NFS-e autorizada em Produção Restrita, com
> chave e `cStat` documentados.
>
> O que **não** está: emissão em produção (proibida no projeto até haver credenciamento), transmissão de
> NF-e/CT-e/MDF-e, NFC-e sem CSC. Está tudo em `docs/MATRIZ-COBERTURA.md`, item por item.
>
> Dois achados que valeram o projeto: `dhEmi` saía com +3 h de fuso (invalidaria toda NF-e) e o
> `<infAdic>` duplicado. Ambos passavam nos testes que existiam.
>
> Link: github.com/LMPrado-DZ23/open_notas_br — feedback de quem emite nota de verdade é o que mais ajuda
> agora.

## 4. Rascunho — Show HN

> **Título:** Show HN: Motor fiscal brasileiro em Python com 100% de cobertura e postura de evidência
>
> **Comentário do autor (obrigatório, é o que a comunidade lê):**
>
> O projeto emite NFS-e (padrão nacional), e gera/valida NF-e, CT-e e MDF-e. O que o torna diferente não
> é a lista de features, é o que ele se recusa a afirmar.
>
> Cada capacidade tem um de quatro estados, com evidência: `PASS`, `PARTIAL`, `NOT_TESTED`, `BLOCKED`.
> "Valida no XSD" é verificado contra o pacote oficial com hash no manifesto — e quando comparei fixture
> com pacote, descobri que estava comparando contra uma árvore extraída velha e publiquei uma conclusão
> errada. Corrigi, e escrevi um teste que lê o ZIP para não repetir.
>
> Detalhes técnicos que podem interessar: XMLDSig com C14N inclusivo (o `ElementTree.tostring` reescreve
> namespace e quebra a assinatura — a solução foi assinar sobre os bytes originais), cofre de certificado
> com AES-GCM e `aad` por tenant, e um gate de CI que confere 115 XSD por SHA-256.
>
> O que ele **não** faz: emitir em produção. Isso exige credenciamento por UF/emitente, e está fora do
> escopo declarado.

## 5. Rascunho — LinkedIn

> Não é "mais um emissor de nota". É um motor open source (MIT) que trata documento fiscal como
> documento: 100% de cobertura de linha e ramo, 115 XSD oficiais conferidos por hash no CI, e uma regra
> editorial dura — o que não foi testado aparece como não testado.
>
> Feito para plugar em ERP, CRM, e-commerce ou plataforma de serviços, com multi-tenant e certificado A1
> selado por tenant.
>
> O que ele não faz, e está escrito no README: emitir em produção. Uma NFS-e foi autorizada em Produção
> Restrita; o resto depende de credenciamento do emitente.
>
> Se você integra nota fiscal e quer contribuir: github.com/LMPrado-DZ23/open_notas_br

## 6. Textos finais

Os rascunhos das seções 3 a 5 acima estão consolidados, revisados e prontos para colar em
[`launch_posts.md`](launch_posts.md) — um texto por canal (r/brdev, r/Python, Show HN, LinkedIn) mais o
texto de submissão para newsletters, cada um com a lista do que **não** dizer.

**Nada foi publicado.** A publicação é feita pelo mantenedor, nos canais onde ele tem conta.

## 7. Depois do lançamento

- [ ] Responder **todas** as issues em 48 h na primeira semana — silêncio mata projeto novo
- [ ] Converter as dúvidas recorrentes em FAQ no README (não em resposta solta)
- [ ] Se aparecer contribuidor com PR real, aplicar `GOVERNANCE.md`: 1 PR aceito → contribuidor; 3 na
      mesma área → candidato a reviewer
- [ ] Reavaliar o roadmap em 30 dias com o que a comunidade pediu, não com o que eu imaginei
