"""Gera `docs/integrations/contrato-v2.md` a partir do código (ONB-001).

A página de integração do contrato v2 envelhecia escrita à mão: rota nova sem linha na tabela, código de erro
novo sem menção. Aqui tudo sai do que roda:

- **rotas**: o OpenAPI do app vivo (`criar_app().openapi()`), só `/v2`, com método, resumo e parâmetros;
- **corpos**: os campos de cada corpo de entrada (`requestBody` → schema), com tipo e obrigatoriedade;
- **erros**: os `CodigoErro` citados pelo código do v2 (`app/api/v2`, `app/contrato_v2`), com status e próxima
  ação do catálogo (`app/core/catalogo_erros.py`);
- **estados**: o vocabulário de `app/api/v2/documentos.py` (`ESTADOS_DOCUMENTO`) e o `Literal` do evento;
- **avisos**: os tipos de webhook que o código do v2 enfileira.

Uso:
    python -m scripts.gerar_integracao_v2            # imprime
    python -m scripts.gerar_integracao_v2 --apply    # grava
    python -m scripts.gerar_integracao_v2 --check    # falha (exit 1) se a página divergir — usado no gate
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import typing
from pathlib import Path
from typing import Any, Final

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "docs" / "integrations" / "contrato-v2.md"
FONTES = (
    "app/api/v2",
    "app/contrato_v2",
    "app/danfe/fora_do_laco.py",
    "app/webhooks/avisos.py",
    "app/webhooks/proativos.py",
    "app/contingencia/regularizacao_nfce.py",
    "app/recebidos/uso_do_an.py",
)
METODOS = ("get", "post", "put", "delete", "patch")


def _arquivos() -> list[Path]:
    arquivos: list[Path] = []
    for fonte in FONTES:
        caminho = RAIZ / fonte
        arquivos.extend(sorted(caminho.rglob("*.py")) if caminho.is_dir() else [caminho])
    return arquivos


def _texto_fontes() -> str:
    return "\n".join(arquivo.read_text(encoding="utf-8") for arquivo in _arquivos())


def _tipo(spec: dict[str, Any], schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "enum" in schema:
        return " \\| ".join(f"`{valor}`" for valor in schema["enum"])
    if "anyOf" in schema:
        return " ou ".join(_tipo(spec, parte) for parte in schema["anyOf"])
    if schema.get("type") == "array":
        return f"lista de {_tipo(spec, schema.get('items', {}))}"
    if "const" in schema:
        return f"`{schema['const']}`"
    return str(schema.get("type", "objeto"))


def _rotas(spec: dict[str, Any]) -> list[str]:
    linhas = ["| Método | Rota | Para quê | Parâmetros |", "|---|---|---|---|"]
    for caminho, operacoes in sorted(spec["paths"].items()):
        if not caminho.startswith("/v2"):
            continue
        for metodo in METODOS:
            operacao = operacoes.get(metodo)
            if operacao is None:
                continue
            parametros = ", ".join(
                f"`{p['name']}` ({p['in']}{', obrigatório' if p.get('required') else ''})"
                for p in operacao.get("parameters", [])
                if p["name"] != "X-API-Key"
            )
            resumo = (operacao.get("summary") or "").replace("|", "\\|")
            linhas.append(f"| `{metodo.upper()}` | `{caminho}` | {resumo} | {parametros or '—'} |")
    return linhas


def _corpos(spec: dict[str, Any]) -> list[str]:
    linhas: list[str] = []
    vistos: set[str] = set()
    for caminho, operacoes in sorted(spec["paths"].items()):
        if not caminho.startswith("/v2"):
            continue
        for metodo in METODOS:
            corpo = (operacoes.get(metodo) or {}).get("requestBody")
            if not corpo:
                continue
            # JSON, ou o formulário (`multipart/form-data`) da rota que recebe arquivo.
            raiz = next(iter(corpo["content"].values()))["schema"]
            for parte in raiz.get("oneOf") or raiz.get("anyOf") or [raiz]:
                nome = _tipo(spec, parte)
                if nome not in vistos:
                    vistos.add(nome)
                    linhas += _corpo(spec, nome, f"{metodo.upper()} {caminho}")
    return linhas


def _corpo(spec: dict[str, Any], nome: str, rota: str) -> list[str]:
    """Um formato de corpo: os campos, o exemplo publicado no OpenAPI e, se for obsoleto, a descrição que o diz."""
    schema = spec["components"]["schemas"][nome]
    obrigatorios = set(schema.get("required", []))
    linhas = ["", f"### `{nome}` — `{rota}`", ""]
    if schema.get("deprecated"):
        linhas += [f"{schema.get('description', 'Formato obsoleto, ainda aceito')}.", ""]
    linhas += ["| Campo | Tipo | Obrigatório |", "|---|---|---|"]
    for campo, propriedade in schema.get("properties", {}).items():
        obrigatorio = "sim" if campo in obrigatorios else "não"
        linhas.append(f"| `{campo}` | {_tipo(spec, propriedade)} | {obrigatorio} |")
    if "example" in schema:
        exemplo = json.dumps(schema["example"], ensure_ascii=False, indent=2)
        linhas += ["", "```json", *exemplo.splitlines(), "```"]
    return linhas


def _colunas_da_importacao() -> list[str]:
    from app.importacao.colunas import COLUNAS

    formatos = {
        "texto": "texto",
        "data": "`AAAA-MM-DD`",
        "centavos": "reais, com até 2 casas",
        "percentual": "percentual (`5` é 5%)",
    }
    return [
        "CSV (`,` ou `;`) ou TXT delimitado (`;`, tabulação ou `|`), com cabeçalho, em UTF-8, cp1252 ou UTF-16 com BOM (o",
        '"Texto Unicode" do Excel). Coluna fora desta lista é recusada. `1.234` é ambíguo e recusado: use `1234`, `1234,56` ou `1.234,56`. Cada coluna é o campo do',
        "pedido unitário ao lado; as regras são as dele.",
        "",
        "**Zero à esquerda.** A planilha tira o zero do começo quando a célula é número. CPF, CNPJ, CEP e código de tributação",
        "encurtados são recusados, porque têm tamanho certo. Campo livre, como `tomador_inscricao_municipal` e",
        "`codigo_interno`, não tem: `00123` chega como `123` e a nota sai assim. Formate a coluna como texto antes de preencher.",
        "",
        "O arquivo tem até 5 MiB, 100 mil caracteres por linha e 10 linhas em branco para cada linha do teto de linhas.",
        "",
        "| Coluna | Campo do contrato | Formato | No cabeçalho |",
        "|---|---|---|---|",
        *(
            f"| `{c.nome}` | `{c.caminho}` | {formatos[c.tipo]} | "
            f"{'obrigatória' if c.obrigatoria else 'opcional'}{', só municipal' if c.so_municipal else ''} |"
            for c in COLUNAS
        ),
    ]


def _erros(fontes: str) -> list[str]:
    from app.core.catalogo_erros import CodigoErro, definicao

    citados = sorted(set(re.findall(r"CodigoErro\.([A-Z_]+)", fontes)))
    linhas = ["| Código | HTTP | `retryable` | Próxima ação |", "|---|---|---|---|"]
    for nome in citados:
        item = definicao(CodigoErro[nome])
        retry = "sim" if item.retryable else "não"
        acao = item.proxima_acao.replace("|", "\\|")
        linhas.append(f"| `{nome}` | {item.status} | {retry} | {acao} |")
    return linhas


def _estados() -> list[str]:
    from app.api.v2.documentos import ESTADOS_DOCUMENTO, EventoV2Out

    eventos = typing.get_args(EventoV2Out.model_fields["estado"].annotation)
    return [
        "**Documento:** " + ", ".join(f"`{e}`" for e in ESTADOS_DOCUMENTO) + ".",
        "",
        "`em_contingencia`: documento emitido em contingência, até a transmissão. `cancelamento_pendente` (todo modelo):",
        "o cancelamento foi pedido e ainda não há desfecho provado; reconsulte o documento ou o evento.",
        "",
        "**Evento:** " + ", ".join(f"`{e}`" for e in eventos) + ".",
    ]


def _avisos(fontes: str) -> list[str]:
    tipos = sorted(
        set(
            re.findall(
                # Só o que vai no `tipo_evento` do aviso: capacidade e ação de auditoria têm a mesma forma.
                r"(?:tipo_evento\"?|AVISO_\w+)\s*[=,]\s*\"([a-z]+\.[a-z_]+)\"",
                fontes,
            )
        )
    )
    return [
        "Tipos de aviso enfileirados pelo código do v2: "
        + ", ".join(f"`{t}`" for t in tipos)
        + ".",
        "",
        "`servico.degradado` sai no máximo uma mudança por tenant e circuito a cada 15 minutos: o último aviso pode estar",
        "atrasado por essa janela. Vale o de maior `sequencia_aviso`, porque uma nova tentativa de um aviso antigo pode",
        "chegar depois do mais novo (ver [`WEBHOOKS.md`](../WEBHOOKS.md)).",
    ]


def _processamento() -> list[str]:
    from app.contrato_v2.processamento import CAMPO

    return [
        f"## `{CAMPO}`",
        "",
        "**Todo** problema do `/v2` (`application/problem+json`) traz este booleano, inclusive o `404`, o `401`, o `422`,",
        "o `429` e o `500`. Fala da referência do pedido (no evento, da `idempotencia` dele).",
        "",
        "| Valor | O que quer dizer | O que fazer |",
        "|---|---|---|",
        "| `false` | há prova de que ela nunca foi recebida nesta conta e neste modelo, ou de que nada saiu | pode "
        "repetir **com a mesma referência** |",
        "| `true` | foi recebida, está em andamento, já existiu, ou não dá para provar | reconsultar antes de "
        "qualquer outro envio |",
        "",
        "Um pedido ainda a caminho não aparece na consulta: repetir com a mesma referência é seguro porque os dois se",
        "encontram na trava e viram um documento só. Com referência nova não há essa garantia.",
    ]


#: Pedidos do guia, aceitos pelo modelo da rota em `tests/test_gerar_integracao_v2.py`.
EXEMPLO_CONCILIACAO: Final = """{
  "tipo": "conciliacao_financeira",
  "idempotencia": "crediario-1001-parcela-1",
  "dados": {
    "detPag": [
      {"indPag": "1", "tPag": "17", "vPag_cents": 15000, "dPag": "2027-01-10"}
    ]
  }
}"""
EXEMPLO_CANCELAMENTO: Final = """{
  "tipo": "cancelamento_conciliacao",
  "idempotencia": "crediario-1001-parcela-1-estorno",
  "dados": {"nProtEvento": "342270000000001"}
}"""

ECONF: Final = (
    "## Pagamento depois da emissão (ECONF)",
    "",
    "O pagamento que acontece depois da nota autorizada é informado pelo evento de conciliação financeira (110750, NT",
    "2024.002 v1.00), na NF-e e na NFC-e, em `POST /v2/{modelo}/documentos/{referencia}/eventos`. A nota não muda.",
    "",
    "Exemplo: venda de R$ 300,00 no crediário, com a nota emitida com `tPag` `05` (crédito da loja). O cliente paga a",
    "primeira parcela, R$ 150,00, por PIX em 10/01/2027. No dia do pagamento, registre:",
    "",
    "```json",
    *EXEMPLO_CONCILIACAO.splitlines(),
    "```",
    "",
    "A resposta é a dos outros eventos: `estado` `registrado`, `sequencia` e `prova_evento.nProt`, que o cancelamento",
    "usa. A segunda parcela é outro pedido, com outra `idempotencia`, e sai na sequência seguinte (até 99 por nota).",
    "Vários pagamentos podem ir juntos: `detPag` leva de 1 a 100.",
    "",
    "- `dPag` é a data em que o pagamento se efetivou, `AAAA-MM-DD`, sem hora; futura é recusada (657). Pagamento",
    "  agendado se informa depois de efetivado.",
    "- `tPag` é o código da tabela de meios de pagamento do Portal da NF-e; `99` pede `xPag`.",
    "- `CNPJPag` e `UFPag` são o estabelecimento que recebeu, quando não é o emitente. No XSD oficial, `CNPJIF`, `tBand` e",
    "  `cAut` só cabem depois deles: para informar a bandeira ou a autorização do cartão, informe também os dois.",
    "- `CNPJReceb` e `UFReceb` são o beneficiário, quando não é o emitente.",
    "- CNPJ com letras não cabe neste leiaute: 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`.",
    "",
    "`prova_evento.cStat` é `135` ou `136`, e nos dois o evento está registrado. O `136` diz que o autorizador do evento ainda",
    "não tinha a nota na base dele. **Não envie de novo**: com outra `idempotencia`, o pagamento sairia em dobro. Vale para todos",
    "os eventos desta seção e das seguintes.",
    "",
    "Pagamento registrado errado se cancela pelo protocolo e se registra de novo:",
    "",
    "```json",
    *EXEMPLO_CANCELAMENTO.splitlines(),
    "```",
    "",
    "`nSeqEvento` (1 a 99) só é preciso se a conciliação foi registrada por outro sistema.",
    "",
    "Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), o evento fica",
    "`situacao_incerta`. Repita o mesmo pedido, com a mesma `idempotencia`. Se a resposta já foi gravada, ela volta com o",
    "protocolo, sem novo envio. Se não, sai o mesmo evento, na mesma sequência, e o que já estava registrado volta 573. Com o",
    "mesmo pedido ainda em andamento, a resposta é 409 `IDEMPOTENCIA_EM_ANDAMENTO`: espere e repita. Não troque a",
    "`idempotencia`: seria outro pagamento. A reconsulta também fecha o evento quando o autorizador da nota o lista. Na NF-e quem registra é a SVRS e quem responde",
    "a consulta é a UF; se ela não listar o evento, ele continua `situacao_incerta`.",
    "`nao_registrado` com `rejeicao.cStat` `573` é a sequência já usada por outro sistema: repita, e sai na próxima.",
    "",
    "Pela NT o evento é facultativo, mas norma estadual pode exigi-lo. Em **Goiás**, o pagamento registrado depois da",
    "emissão é informado por ECONF, nos termos da NT 2024.002 (IN 1.608/2025-GSE, art. 4º, parágrafo único):",
    "",
    "- vale para operações com mercadorias em NF-e e NFC-e pagas por meio eletrônico: cartão, PIX e demais do Sistema de",
    "  Pagamentos Brasileiro (arts. 1º e 2º). O MEI está fora (art. 1º, § 2º);",
    "- a vinculação é por interligação tecnológica: comunicação direta, imediata e integrada entre o sistema de pagamento e o",
    "  emissor, sem intervenção manual ou comando externo (art. 1º, § 1º). A ligação é do sistema que integra: o motor recebe o",
    "  evento por API, sem passo manual, e atender a norma depende também do sistema de pagamento;",
    "- é vedado usar ou manter, no recinto de atendimento ao público, equipamento que registre ou processe operações com",
    "  mercadorias sem a vinculação com o documento fiscal (art. 5º);",
    "- o ECONF de forma não integrada (art. 6º-A, incluído pela IN 1.640/2026-GSE) só era autorizado quando o pagamento vinha",
    "  depois da emissão da NF-e ou NFC-e, e valeu de 17/07/2026 a 31/12/2026. Está encerrado: em 01/01/2027 a página oficial",
    "  não trazia prorrogação;",
    "- início, pela receita bruta de 2024 (IN 1.644/2026-GSE): acima de R$ 4,8 milhões, 01/11/2025 para os CNAE listados na",
    "  norma e 01/06/2026 para os demais; de R$ 360 mil a R$ 4,8 milhões, 01/11/2026; até R$ 360 mil, 01/02/2027.",
    "",
    "A API não conhece a receita nem o CNAE da empresa e não confere essa obrigação: não recusa nem exige nada por ela.",
    "",
)

EXEMPLO_INSUCESSO: Final = """{
  "tipo": "insucesso_entrega",
  "idempotencia": "pedido-1001-tentativa-2",
  "dados": {
    "dhTentativaEntrega": "2027-01-10T15:20:00-03:00",
    "nTentativa": 2,
    "tpMotivo": "1",
    "hashTentativaEntrega": "qUqP5cyxm6YcTAhz05Hph5gvu9M="
  }
}"""

EXEMPLO_COMPROVANTE: Final = """{
  "tipo": "comprovante_entrega",
  "idempotencia": "pedido-1001-entrega",
  "dados": {
    "dhEntrega": "2027-01-11T10:05:00-03:00",
    "nDoc": "1234567",
    "xNome": "Recebedor de Exemplo",
    "hashComprovante": "qUqP5cyxm6YcTAhz05Hph5gvu9M="
  }
}"""

#: Vale para os eventos com `dados` tipado, menos onde a seção do evento diz outra coisa.
REENVIO: Final = (
    "Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), repita o mesmo pedido com a",
    "mesma `idempotencia`, como no ECONF: ela devolve a resposta já gravada ou reenvia o mesmo evento, na mesma sequência.",
)

ENTREGA: Final = (
    "## Entrega da NF-e: comprovante e insucesso",
    "",
    "O canhoto assinado é informado pelo evento 110130 (NT 2021.001 v1.01), no mesmo caminho e com as mesmas regras de hash, data",
    "e coordenada do insucesso, abaixo:",
    "",
    "```json",
    *EXEMPLO_COMPROVANTE.splitlines(),
    "```",
    "",
    "`nDoc` (2 a 20 caracteres) e `xNome` (2 a 60) são de quem assinou. São dado pessoal: a API só os põe no XML do evento. O",
    "`cancelamento_comprovante` (110131) usa o protocolo dele. Quem recebe os dois é o Ambiente Nacional.",
    "",
    "A tentativa de entrega que falhou é informada pelo evento 110192 (NT 2023.005 v1.02), em",
    "`POST /v2/{modelo}/documentos/{referencia}/eventos`. Só a NF-e tem, quem gera é o emitente, e é para entrega sem CT-e: com",
    "transportadora, o evento é o do CT-e. Pela NT é facultativo.",
    "",
    "```json",
    *EXEMPLO_INSUCESSO.splitlines(),
    "```",
    "",
    "- `tpMotivo`: 1 recebedor não encontrado, 2 recusa do recebedor, 3 endereço inexistente, 4 outros. Só o 4 leva",
    "  `xJustMotivo` (25 a 250 caracteres), e nele ela é obrigatória.",
    "- `hashTentativaEntrega` é a prova da imagem (foto, assinatura). **A imagem não é enviada nem guardada pela API**: o seu",
    "  sistema calcula o hash e guarda a imagem. A conta é SHA-1, em Base64, do texto formado pela chave de acesso seguida da",
    "  imagem em Base64. Em Python:",
    "  `base64.b64encode(hashlib.sha1((chave + base64.b64encode(imagem).decode()).encode()).digest()).decode()`.",
    '- `latGPS` e `longGPS` são opcionais, em texto com seis casas (`"-16.686891"`). São dado pessoal: a API só os põe no XML',
    "  do evento, nunca em log nem na trilha.",
    "- `dhTentativaEntrega` e `dhHashTentativaEntrega` (opcional) levam fuso, e ficam entre a emissão da nota e agora (821 a",
    "  824).",
    "",
    "Enquanto um insucesso ou um comprovante vale, o autorizador recusa outro igual (825) e **recusa o cancelamento da NF-e (826)**. O",
    '`cancelamento_insucesso` (110193) usa o protocolo dele, `{"nProtEvento": "..."}`; o próximo insucesso sai na sequência',
    "seguinte (até 99 por nota).",
    "",
    *REENVIO,
    "",
)

EXEMPLO_ATOR: Final = """{
  "tipo": "ator_interessado",
  "idempotencia": "pedido-1001-transportadora",
  "dados": {"autXML": {"CNPJ": "11444777000161"}, "tpAutorizacao": "0"}
}"""

ATOR: Final = (
    "## Transportadora escolhida depois da emissão (ator interessado)",
    "",
    "O evento 110150 (NT 2020.007 v1.10) autoriza um transportador a baixar o XML de uma NF-e já autorizada, pela distribuição",
    "de DF-e do Ambiente Nacional. Só a NF-e tem, e pela NT é facultativo.",
    "",
    "```json",
    *EXEMPLO_ATOR.splitlines(),
    "```",
    "",
    "- `autXML` leva um `CNPJ` ou um `CPF`, um só. Cada transportador é um pedido, até 20 por nota. Não pode ser o emitente",
    "  (421), o destinatário (422) nem quem já está autorizado (423).",
    "- `tpAutorizacao` `1` permite que ele autorize subcontratado ou redespachado. **Com `1`, o evento sai com a declaração do",
    "  emitente que o leiaute exige (`xCondUso`)**; com `0`, não permite.",
    "- Não existe cancelamento: autorizado, fica autorizado.",
    "- O CNPJ precisa ser de emitente de CT-e ativo na UF: quem confere é o autorizador (371).",
    "- Aqui o autor é o emitente da nota.",
    "",
    *REENVIO,
    "",
    "**Sobre nota recebida**, o mesmo evento sai em `POST /v2/recebidos/{chave}/eventos`, com o XML completo já recebido. O autor",
    "é o CNPJ que a recebeu, e o motor lê da nota se ele é o destinatário ou outro:",
    "",
    "- **destinatário**: só com frete por conta dele (`modFrete` 1 ou 4; 449), e com `tpAutorizacao`, como acima;",
    "- **transportador contratado**, que autoriza o subcontratado ou o redespachado: **sem** `tpAutorizacao` (828) e com `ufAutor`",
    "  se a nota não traz a UF dele. Quem recebeu a nota sem ser emitente nem destinatário assina como transportador: não use",
    "  se você a recebeu por outro motivo (contador, por exemplo). O autorizador confere se ele é emitente de CT-e (448) e se quem",
    "  o autorizou deixou (831).",
    "",
    "Repetir o pedido sem resposta reenvia o mesmo evento, na mesma sequência. Se o autorizador responde 573 a essa repetição, o",
    "evento fica `situacao_incerta`, nada mais é enviado, e a reconsulta o fecha quando a consulta da nota o lista.",
    "",
)

EXEMPLO_PRORROGACAO: Final = """{
  "tipo": "prorrogacao_1_prazo",
  "idempotencia": "remessa-2001-prazo-1",
  "dados": {
    "itemPedido": [
      {"numItem": 1, "qtdeItem_dec": "10"},
      {"numItem": 2, "qtdeItem_dec": "3.5"}
    ]
  }
}"""

PRORROGACAO: Final = (
    "## Prorrogação da suspensão do ICMS na remessa para industrialização",
    "",
    "A remessa para industrialização por encomenda sai com o ICMS suspenso, e o emitente pode pedir mais 180 dias duas vezes",
    "(NT 2015.001 v1.30): `prorrogacao_1_prazo` (111500) e `prorrogacao_2_prazo` (111501). Só a NF-e tem, e **só São Paulo e",
    "Minas Gerais atendem**: nota de outra UF é recusada antes do envio.",
    "",
    "```json",
    *EXEMPLO_PRORROGACAO.splitlines(),
    "```",
    "",
    "- `numItem` é o número do item na NF-e, e `qtdeItem_dec`, a quantidade dele a prorrogar, até a da nota.",
    "- Em **Minas Gerais** o pedido leva todos os itens com a quantidade toda; o parcial é recusado antes do envio.",
    "- O protocolo da NF-e vai sozinho, lido da autorização. Os pedidos se somam: cada um é um evento. O limite é",
    "  de 99 por nota, contados juntos os pedidos de 1º e de 2º prazo e os cancelamentos.",
    "",
    "**Evento registrado não é pedido deferido.** O Fisco responde depois, com um evento que ele assina (411500 a 411503), e a",
    "última resposta é a que vale. Ela chega pela distribuição de DF-e: sincronize com `POST /v2/recebidos/sincronizar`, e",
    "`GET /v2/nfe/documentos/{referencia}/eventos` a mostra em `respostas_fisco`, dentro do evento respondido:",
    "",
    "- no pedido, `statPrazo` (0 fora do prazo; 1 dentro) e, por item, `statPedido` (1 deferido; 2 indeferido) e `justStatus`;",
    "- no cancelamento, `statCancPedido` (1 deferido; 2 indeferido) e `justStatus`.",
    "",
    "Lista vazia é resposta que ainda não chegou aqui, e não indeferimento. Pedido deferido impede o cancelamento da NF-e (811).",
    "",
    'Para desistir, `cancelamento_prorrogacao_1` (111502) ou `cancelamento_prorrogacao_2` (111503), com `{"nProtEvento": "..."}`,',
    "o protocolo do pedido. Pedido feito por outro sistema leva também `nSeqEvento`. **Cada pedido tem um cancelamento só**: depois",
    "de registrado, outro para o mesmo pedido é 409, mesmo que o Fisco indefira o primeiro. O do 1º prazo só é deferido depois do",
    "cancelamento do 2º.",
    "",
    *REENVIO,
    "Quem recebe é a SEFAZ da nota, e por isso a reconsulta do evento também resolve a dúvida.",
    "",
)


#: Item da NFC-e de um botijão de 13 kg a R$ 110,00, em 2026: 13 kg x R$ 1,47 = R$ 19,11 de ICMS cobrado antes.
ITEM_BOTIJAO: dict[str, Any] = {
    "cProd": "P13",
    "xProd": "BOTIJAO DE GAS 13 KG",
    "NCM": "27111910",
    "CEST": "0601100",
    "CFOP": "5656",
    "uCom": "UN",
    "qCom_dec": "1.0000",
    "vUnCom_dec": "110.00",
    "vProd_cents": 11000,
    "uTrib": "KG",
    "qTrib_dec": "13.0000",
    "vUnTrib_dec": "8.4615384615",
    "indTot": "1",
    "comb": {"cProdANP": "210203001", "descANP": "GLP", "pGLP_ppm": 1_000_000, "UFCons": "GO"},
    "ICMS": {
        "orig": "0",
        "CST": "61",
        "qBCMonoRet_dec": "13.0000",
        "adRemICMSRet_dec": "1.4700",
        "vICMSMonoRet_cents": 1911,
    },
    "PIS": {"CST": "04"},
    "COFINS": {"CST": "04"},
}


def _combustivel() -> list[str]:
    return [
        "## Combustíveis e botijão de gás",
        "",
        "`itens[].comb` leva o grupo de combustíveis e lubrificantes na NF-e e na NFC-e. Item de um botijão de 13 kg na NFC-e, com o",
        "ICMS monofásico cobrado antes (CST 61, que vale também no Simples):",
        "",
        "```json",
        *json.dumps(ITEM_BOTIJAO, ensure_ascii=False, indent=2).splitlines(),
        "```",
        "",
        "- O botijão é vendido por unidade e tributado em quilogramas: `uTrib` é a da tabela do ICMS monofásico (rejeição 854).",
        "- No total vão `qBCMonoRet_dec` e `vICMSMonoRet_cents`, a soma dos itens. O valor não entra no `vNF`.",
        "- A quantidade do item tem até quatro casas. A do total é a soma arredondada para duas, com um centésimo de tolerância; o XML",
        "  leva a soma do motor.",
        "- `pGLP_ppm`, `pGNn_ppm` e `pGNi_ppm` somam 1000000 (855). Com gás natural, a NF-e para revenda leva também `origComb` (909).",
        "- CST 02, 15, 53 ou 61 sem `comb` é recusado (959), e produto da tabela com outro CST também (960). Lubrificante não está nela:",
        "  use o CST ou o CSOSN dele, com `comb`.",
        "- As alíquotas monofásicas do IBS e da CBS são as que você informar: a tabela oficial delas ainda não foi publicada.",
    ]


#: Entrega em endereço diferente do destinatário, contador autorizado a baixar o XML e venda com nota de empenho.
GRUPOS_DA_NOTA: dict[str, Any] = {
    "entrega": {
        "CNPJ": "12345678000195",
        "xNome": "DEPOSITO DA OBRA",
        "xLgr": "Avenida das Industrias",
        "nro": "500",
        "xBairro": "Distrito Industrial",
        "cMun": "5201405",
        "xMun": "Aparecida de Goiania",
        "UF": "GO",
    },
    "autXML": [{"CNPJ": "11222333000181"}],
    "compra": {"xNEmp": "2026NE000123", "xPed": "PC-4567", "xCont": "CT-89/2026"},
}
#: Item de devolução que aponta o item da nota devolvida, no lugar do `NFref`.
REFERENCIA_NO_ITEM: dict[str, Any] = {
    "DFeReferenciado": [
        {"chaveAcesso": "52261112345678000195550010000003211000003219", "nItem": "1"}
    ]
}


def _grupos_da_nota() -> list[str]:
    return [
        "## Local de entrega, autorizados do XML, compra e documento referenciado no item",
        "",
        "Na raiz do pedido, `entrega` e `autXML` valem na NF-e e na NFC-e, e `compra` só na NF-e:",
        "",
        "```json",
        *json.dumps(GRUPOS_DA_NOTA, ensure_ascii=False, indent=2).splitlines(),
        "```",
        "",
        "`itens[].DFeReferenciado` (só na NF-e) aponta o documento, e o item dele, a que o item se refere:",
        "",
        "```json",
        *json.dumps(REFERENCIA_NO_ITEM, ensure_ascii=False, indent=2).splitlines(),
        "```",
        "",
        "- `entrega` só vai quando o local é diferente do endereço do destinatário. No exterior, `UF` EX, `cMun` 9999999 e `CNPJ` vazio.",
        "- Com `entrega/UF` diferente da UF do emitente, a operação interna leva CFOP e `idDest` internos sem a recusa 772, e o",
        "  contrário sem a 773; o grupo da UF de destino segue a mesma exceção (NA01-20, NA01-30 e NA09-30).",
        "- `autXML` aceita até 10 itens, cada um com `CNPJ` ou `CPF`, diferente do destinatário (323 a 326).",
        "- Não use `NFref` e `DFeReferenciado` na mesma nota (1010). Na devolução sem `NFref`, todo item leva a referência (321).",
        "- A `chaveAcesso` é a do documento; o `nItem` é o número do item nele, como texto.",
    ]


def _situacoes() -> list[str]:
    from app.contrato_v2.exemplos_situacoes import SITUACOES

    linhas = [
        "## Situações fiscais além da venda comum",
        "",
        "Um pedido por situação, com dados fictícios. CFOP, CSOSN, CST, natureza e CIOT são **escolha do contribuinte**, com o",
        "contador: o exemplo mostra o caminho no contrato, não a regra tributária da sua operação. Os de NF-e são de emitente do",
        "Simples Nacional, sem destaque de imposto. Troque `referencia`, `dhEmi`, as partes e as chaves de `NFref` e, no MDF-e,",
        "as `chNFe` de `infDoc` pelas suas.",
        "",
        "**As chaves são fictícias, de novembro de 2026, e envelhecem.** O MDF-e recusa NF-e relacionada com mais de 6 meses (519):",
        "copiar o exemplo muito depois, trocando só o `dhEmi`, é recusado. As partes, inscrições e o CIOT também são inventados.",
        "O motor não controla saldo de entrega futura, consignação ou carga de venda fora do estabelecimento.",
    ]
    for situacao in SITUACOES:
        linhas += [
            "",
            f"### {situacao.titulo}",
            "",
            f"`POST /v2/{situacao.modelo}/documentos`. Escolha sua: {situacao.escolhas}.",
            "",
            "```json",
            *json.dumps(situacao.pedido, ensure_ascii=False, indent=2).splitlines(),
            "```",
        ]
    return linhas


def montar() -> str:
    from app.main import criar_app

    spec = criar_app().openapi()
    fontes = _texto_fontes()
    partes = [
        "# Contrato v2 — página gerada do código",
        "",
        "> **Gerado** por `python -m scripts.gerar_integracao_v2 --apply`. Não edite à mão: o gate",
        "> (`scripts/check_ci.py`) falha quando esta página diverge do código.",
        "",
        "## Rotas",
        "",
        *_rotas(spec),
        "",
        "## Corpos de entrada",
        *_corpos(spec),
        "",
        "## Colunas da importação em lote da NFS-e",
        "",
        *_colunas_da_importacao(),
        "",
        "## Estados",
        "",
        *_estados(),
        "",
        "## Uma venda, uma nota",
        "",
        "- Vale em todo modelo que aceita `substitui_referencia` (o lote da NFS-e municipal não aceita). A venda é a cadeia",
        "  desse campo, no mesmo ambiente: se ela já tem tentativa autorizada, sem desfecho ou com a chave autorizada",
        "  para outro XML, o 409 traz a referência dela. Duas substitutas simultâneas da mesma venda dão uma `201` e",
        "  uma `409`.",
        "- `simulacao` e `homologacao` não se substituem: `substitui_referencia` entre as duas recebe 422 `PEDIDO_INVALIDO`.",
        "- Se o autorizador autorizar duas tentativas da mesma venda (a anterior chegou depois que a substituta já",
        "  tinha saído), a leitura de cada uma traz `outra_nota_da_venda`. Cancele a que não acobertou a operação. O",
        "  campo não aparece com a substituta ainda `em_contingencia`: os dois lados vêm nulos, e a reconsulta da",
        "  anterior mostra se ela foi autorizada. Na NF-e e na NFC-e, com o aviso `OUTRA_NOTA_SEM_RESPOSTA`, só a",
        "  substituta está autorizada, e a anterior segue sem resposta: reconsulte-a, e cancele-a se vier autorizada.",
        "- Documento fiscal novo, sem `substitui_referencia` (substituição fiscal, complemento, ajuste, estorno), não é",
        "  tentativa da venda e sai com a original autorizada. Na NFS-e e na NFC-e, a nota que entrou no lugar da original",
        "  passa a ser a da venda: ela barra outra tentativa e aparece em `outra_nota_da_venda`.",
        "- As rotas `/v1` não têm identificador de venda: o documento emitido só por elas não é conferido.",
        "- Dois pedidos de cancelamento ao mesmo tempo: um evento só vai ao autorizador, e o outro pedido recebe 409, para",
        "  repetir, ou `ja_existia: true` com o evento já enviado. Nesse caso vale a justificativa registrada, a do evento",
        "  em `prova_evento`, e não a do segundo pedido.",
        "- A venda é conferida de novo na hora do envio. Barrada ali, a tentativa termina `erro_envio` e nada vai ao",
        "  autorizador. O documento já emitido em contingência continua `em_contingencia` e na fila: cancele a outra",
        "  nota, e ele é transmitido. Já foi entregue, e por isso sai em dois casos: a NFC-e off-line com a NFC-e normal da",
        "  venda autorizada, que só então pode ser cancelada por substituição; e a NF-e ou NFC-e nas últimas 6 horas do",
        "  prazo dela, se a anterior continua sem resposta.",
        '- "Não consta" (217) não é definitivo: `/reconsultar` em `erro_envio` pergunta de novo ao autorizador (menos na NFS-e).',
        "- Se uma queda deixar duas substitutas da mesma venda sem desfecho, `/regularizar` responde 409 nas duas: cada",
        "  uma barra a outra. Chame `/reconsultar` em cada uma: a que o autorizador não conhece deixa de barrar, e a",
        "  outra pode sair.",
        "- Com a substituta emitida em contingência (`tpEmis` 4, 5 ou 9), foi ela que acobertou: cancele a anterior.",
        "  Na NFC-e, o caminho é o cancelamento por substituição (`tipo: cancelamento_substituicao`, evento 110112),",
        "  referenciando a de contingência, em até 168 horas da autorização, prazo que a UF pode reduzir (MOC 7.0",
        "  §3.5; NT 2018.004 §2). O autorizador só o aceita com a anterior em `tpEmis` 1 e a substituta em `tpEmis`",
        "  9, a off-line (rejeição 920, regra P12-48), e com as duas emitidas a no máximo 2 horas uma da outra",
        "  (rejeição 914, regra 5P31-20; NT 2018.004 §2.7). Fora disso, e na NF-e, use o cancelamento comum (110111).",
        "- Com as duas emitidas na hora (`tpEmis` 1, 6 ou 7), cancele a que não foi entregue ao destinatário.",
        "",
        "## Papel de treino",
        "",
        "- `POST /v2/{modelo}/previa` (e as rotas `previa` da NFS-e nacional e dos transportes) devolve o PDF do documento",
        "  a partir do pedido da emissão, com a faixa SEM VALOR FISCAL em cada folha. Nada é transmitido, numerado nem",
        "  gravado.",
        "- A chave impressa leva o mês `00`, de propósito: a chave de um documento real leva o ano e o mês da emissão, e",
        "  não existe mês 00. Assim ela nunca coincide com a de uma nota de verdade. O dígito verificador é o certo, o",
        "  protocolo sai vazio e o QR Code aponta para um endereço `.invalid`, que não existe.",
        "",
        "## Transportes",
        "",
        "- RNTRC (CT-e, Simplificado e MDF-e de prestador) e TAF ou registro estadual (CT-e OS) podem faltar no pedido:",
        "  vale o que está no cofre para o CNPJ do emitente (`PUT /v2/transportador/credenciais`, tipos `rntrc`, `taf` e",
        "  `registro_estadual`). O do pedido prevalece. Sem nenhum dos dois é 422 `RNTRC_AUSENTE` ou `TAF_AUSENTE`, antes",
        "  de numerar. `GET /v2/capacidades` traz `transportador.rntrcConfigurado`, um mapa por CNPJ só com os que têm",
        "  RNTRC no cofre.",
        "- O RNTRC do cofre entra também no MDF-e interno de prestador. Informado, ele sujeita o documento às regras da",
        "  ANTT que o autorizador pode aplicar (681 a 684 e 687).",
        "- CT-e OS de pessoas exige também `infFretamento`: `rodoOS` vazio, com o TAF no cofre, ainda é 422 sem ele.",
        "- CT-e OS de transporte de valores: `infCTeNorm.infGTVe` é obrigatório no normal e na substituição (rejeição",
        "  927), com a chave de cada GTV-e e os componentes do valor. O evento `gtv` (110170) foi revogado pela NT CT-e",
        "  2023.001 e responde 422 `EVENTO_REVOGADO`; em `/v2/capacidades` ele aparece com `implementado: false`.",
        '- Carregamento posterior do MDF-e: `ide.indCarregaPosterior` `"1"`, `infMunDescarga` sem `infCTe` nem `infNFe`;',
        "  as notas entram pelo evento `inclusao_dfe`.",
        "- Chaves referenciadas antigas são recusadas: BP-e, GTV-e, CT-e OS cancelado, e CT-e ou NF-e do MDF-e com mais",
        "  de 6 meses; CT-e OS complementado com mais de 12.",
        "- `GET /v2/mdfe/nao-encerrados?uf=&ambiente=&cnpj=` pergunta ao autorizador os manifestos não encerrados do",
        "  emitente. A simulação responde sempre `nenhum`.",
        "- Grupo do leiaute que o motor não monta (`pgtoVinc`, `cobr` do CT-e e do Simplificado e outros) é 409",
        "  `CAPACIDADE_INDISPONIVEL` com a tag.",
        "",
        "## Leiaute do dia",
        "",
        "A NF-e e a NFC-e são conferidas no XSD oficial vigente no dia da transmissão; sem leiaute instalado para o dia, 422",
        "`LEIAUTE_INDISPONIVEL_NA_DATA`. O de cada dia está em `GET /v2/capacidades?data=AAAA-MM-DD`.",
        "",
        "## NFS-e",
        "",
        "- O corpo é o envelope com `dhEmi`, `emitente` (o grupo `prest`) e `documento` (os outros filhos de `infDPS`),",
        "  com as tags da DPS e `_cents`/`_ppm`. Código do serviço, local da prestação, ISS, retenções, totais",
        "  aproximados, IBS/CBS, regime e inscrição municipal vêm só do pedido: a configuração do tenant entra com a",
        "  série, o número, o ambiente, a adesão do município e a filial (`emitente.CNPJ`, ONB-071). Alíquota com mais",
        "  de 2 casas (`_ppm` que não é múltiplo de 100) é recusada. `emitente.xNome` e `emitente.end` são aceitos e não",
        "  vão na DPS (E0121 e E0128). ME/EPP e não optante não mandam `totTrib.indTotTrib` (E0712 e E0713).",
        "- O corpo anterior, com os campos de `POST /v1/emissoes` e os tributos da configuração, é aceito e está",
        "  obsoleto; os dois não se misturam, e a mesma `referencia` no outro formato é `IDEMPOTENCIA_CONFLITO`.",
        "- `apurado_pela_autoridade` traz o que a SEFIN calculou, na emissão e na consulta: `vBC_cents` (base do",
        "  ISSQN), `pAliqAplic_ppm`, `vISSQN_cents`, `vTotalRet_cents`, `vLiq_cents`, `vIBSUF_cents`, `vIBSMun_cents`,",
        "  `vIBSTot_cents`, `vCBS_cents` e `vTotNF_cents`; em `IBSCBS`, o grupo inteiro, com a base do IBS e da CBS em",
        "  `IBSCBS.valores.vBC_cents`. O que a nota não traz é `null`, nunca zero. Não muda o estado.",
        "- `vTotNF` é igual a `vLiq` nas competências de 2026 e soma `vCBS` e `vIBSTot` a partir de 2027 (Anexo I v1.02,",
        "  E1555). `vLiq` já vem sem o ISSQN retido. Até a competência 28/02/2027, o valor a cobrar é o `vLiq`: ver Avisos",
        "  na resposta.",
        "- `GET /v2/capacidades`, em `conteudo_fiscal` da `nfse-nacional`, diz o que o pedido aceita. `gTribSN` e",
        "  `opSimpNac` 4 não são aceitos.",
        "- Construção civil: `documento.serv.obra` é obrigatório nos 13 subitens da E0370 (07.02 a 07.08, 07.17, 07.19 e",
        "  14.14.03 e 14.14.04), com um entre `cObra` (CNO ou CEI), `cCIB` e `end`. Nos do item 7, `IBSCBS.imovel` não é",
        "  informado (E0931). Obra no exterior só leva `end.endExt`.",
        "- Importação de serviço: com `documento.tpEmit` 2 (tomador) ou 3 (intermediário), o `emitente` é quem importa, e",
        "  `documento.prest` é o prestador do exterior. Exige `cMotivoEmisTI` 1, `cNBS`, `comExt`, `infoCompl.docRef` e o",
        "  ISSQN tributável e retido por quem emite (`tribISSQN` 1, `tpRetISSQN` igual ao `tpEmit`). Não informe `toma` (2)",
        "  nem `interm` (3): saem do `emitente`.",
        "- Na simulação, a nota sai da DPS enviada e as contas são as do Anexo I pela competência. O que a DPS não traz (a",
        "  alíquota do ISSQN que o município parametriza, o redutor da compra governamental) fica fora da nota.",
        "- Substituição: `POST /v2/nfse-nacional/documentos/{referencia}/substituicao`, com a `referencia` da nota nova",
        "  no corpo e no `Idempotency-Key`, `cMotivo`, `xMotivo` e o mesmo conteúdo da emissão; `documento.dCompet` é",
        "  a competência da substituída. `substituicao` mostra as duas pontas; a antiga fica `cancelado` quando a SEFIN",
        "  confirma a troca.",
        "- Competência retroativa: o regime é o da data de competência. `regTrib.opSimpNac` do pedido é conferido com o",
        "  cadastro (`regime_inicio` e `regimes_anteriores` em `PUT /v1/me/config-fiscal`); divergência é 422 E0160.",
        "- A prova não tem `nProt`: traz `chave` (50 posições, com a inscrição de quem emite a DPS), `nNFSe`, `dhProc`",
        "  e `tpAmb`. Município de rota municipal: 422 `MUNICIPIO_NAO_ADERENTE`, que aponta para",
        "  `POST /v2/nfse-municipal/documentos`; sem driver registrado, é lá que sai 422 `MUNICIPIO_SEM_DRIVER`.",
        "- Evento sem desfecho provado (queda, tempo esgotado ou SOAP Fault do município depois do envio) é `situacao_incerta`, com 504",
        "  `AUTORIZADOR_INACESSIVEL` e `pode_ter_sido_processada`. Só a consulta feita depois do último envio, que não",
        "  acha o evento, o torna `nao_registrado`.",
        "",
        *ECONF,
        *ENTREGA,
        *ATOR,
        *PRORROGACAO,
        *_situacoes(),
        "",
        "## DC-e e valores inteiros",
        "",
        "- O item `dce` de `GET /v2/capacidades` traz `papeis` (`marketplace`, `transportadora`, `emissao_propria`),",
        "  declarados pelo operador em `PUT /v1/admin/tenants/{tenant_id}/papeis-dce`. `null` é não declarado; papel fora",
        "  da lista é `409 CAPACIDADE_INDISPONIVEL` na emissão (ONB-181).",
        "- `_cents` e `_ppm` são inteiros JSON no corpo da emissão e da venda, em todo modelo; texto ou número com casas é",
        '  422. Nos eventos é o contrário: `dados` só leva texto, e centavos vão como `"5000"`. A exceção são os',
        "  eventos com `dados` tipado da NF-e e da NFC-e (`vPag_cents` e `nTentativa` são inteiros).",
        "",
        "## Avisos na resposta",
        "",
        "`avisos` (`codigo`, `mensagem`, `fonte`) não impede a emissão. De 01/01 a 28/02/2027 (data de Brasília),",
        "NF-e, NFC-e e NFS-e nacional (pela competência) com IBS e CBS trazem `TOTAL_COM_CBS_IBS_DE_TESTE`: o total (`vNFTot`",
        "ou `vTotNF`) soma IBS e CBS",
        "porque a norma vigente manda, mas nada disso é cobrado. Cobre o valor sem esses tributos: o `vNF` na NF-e e na",
        "NFC-e, o `vLiq` na NFS-e. Documento em que os dois valem zero não traz o aviso. Vem na emissão, na consulta, na",
        "repetição e na simulação.",
        "Na NFC-e com `vNFTot`, o autorizador exige pagamento que cubra o `vNFTot` (865). Para registrar só o `vNF`, emita",
        "sem `vItem` e sem `vNFTot`, aceitos até a data em `obrigatorio_desde`. Na NF-e a 865 não tem data e não é aplicada.",
        "Até 28/02/2027 a NF-e e a NFC-e aceitam as alíquotas de 2026 e as de 2027: IBS da UF de 0,1% ou 0,05%, IBS do",
        "município de 0% ou 0,05% e CBS de 0,9% ou 10,4% (NT 2025.002-RTC v1.62, p. 7). Desde 01/03/2027, só as de 2027.",
        "Na NF-e com `gCompraGov` de União, Estado, Distrito Federal ou Município (`tpEnteGov` 1 a 4), a resposta da emissão",
        "traz `COMPRA_GOV_FORA_DO_ART_473` por item e alíquota que contraria o art. 473 da LC 214/2025 sem que a nota",
        "técnica a recuse: o IBS até a data em `obrigatorio_desde` (em 2027), e de 2029 em diante o IBS e, desde 2033, a CBS",
        "do ente que deveria estar zerado. A `mensagem` diz qual ente é. A compra presencial dispensada de licitação (§ 2º)",
        "não segue o artigo, e o pedido não informa esse caso: nela, desconsidere o aviso.",
        "Em BP-e, CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg e NFGás, o `vTotDFe` soma IBS e CBS só a partir de",
        "01/03/2027 (data de Brasília), e por isso não há aviso do total.",
        "Nas rotas da v1 que devolvem só o XML gerado (BP-e e variantes, NFCom, NFAg, NFGás, CT-e, CT-e OS e CT-e",
        "Simplificado), os mesmos códigos vêm no cabeçalho `X-Aviso`, separados por vírgula.",
        "`TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: a NFS-e nacional de ME/EPP ou de não optante saiu com os tributos",
        "aproximados (Lei 12.741/2012) em 0,00 nas três esferas porque o pedido não os informou, e o leiaute não deixa",
        "omitir: a nota diz ao consumidor que a carga é zero. O motor não calcula percentual. Informe",
        "`documento.valores.trib.totTrib` (`vTotTrib`, `pTotTrib` ou, na ME/EPP, `pTotTribSN_ppm`); zero informado no pedido",
        "não avisa, e o MEI, para quem a informação é facultativa (Decreto 8.264/2014, art. 8º), também não. Vem na emissão,",
        "na consulta e na repetição do `/v2`, em `/v1/emissoes` e em `documento.avisos` de `/v2/vendas`. Sem a nota da",
        "SEFIN (emissão sem resposta), só aparece na consulta que a trouxer.",
        "",
        "### Alertas da SEFAZ (`cStat` 120)",
        "",
        'Desde 05/10/2026 a SEFAZ pode responder 120, "Autorizado o uso da NF-e, com alerta" (NT 2026.002 v1.11, §2). A nota',
        "está autorizada: o estado é `autorizado`, com `prova.cStat` 120. Não a corrija nem emita de novo. Cada alerta (até 5)",
        "vem em `avisos`, com `codigo` `ALERTA_SEFAZ_<cMsg>` (`ALERTA_SEFAZ` quando a SEFAZ não manda o código) e o texto da",
        "SEFAZ em `mensagem`, até 255 caracteres; compare pelo prefixo, porque a lista de códigos é da SEFAZ. Vem na emissão,",
        "na repetição, na consulta e na reconsulta. A rejeição também pode trazer alertas, e continua rejeição. O aviso de",
        "webhook tem o corpo mínimo de sempre: leia o documento para ver os alertas. Na `/v1` não há campo novo: `cstat` traz",
        "120 e os alertas estão no `protNFe` do `xml_autorizado`.",
        "Autorização que chega sem o protocolo desta nota, de outro ambiente ou de outro XML fica em `situacao_incerta`, nunca",
        "`rejeitado`: reconsulte.",
        "NF-e ou NFC-e que uma versão anterior gravou como `rejeitado` com `cStat` 120 aparece agora em `situacao_incerta` e em",
        "`GET /v2/pendentes`. Chame `/reconsultar`: ela vira `autorizado` com a prova, sem nova emissão. Até lá a venda não",
        "aceita outra nota (409 `TENTATIVA_ANTERIOR_NAO_FINAL`). Se a venda já tinha sido reemitida com a mesma chave, reconsulte",
        "qualquer das duas: a autorizada fica com a chave, e a outra termina `rejeitado` com 204. A substituta em contingência que",
        "ainda não saiu espera a primeira: sem resposta sobre ela, `/regularizar` devolve 504 com a referência e a chave da",
        "primeira, e nada é transmitido. Quando faltam 6 horas ou menos para o prazo de transmissão da substituta, ou ele já",
        "venceu, ela sai mesmo assim, com a primeira em `outra_nota_da_venda` e o aviso `OUTRA_NOTA_SEM_RESPOSTA`: reconsulte a",
        "primeira, e cancele-a se vier autorizada. A EPEC sem o evento registrado, que não tem impresso, continua esperando,",
        "salvo se o autorizador respondeu 573 ou 485 ao evento (ele já o tem).",
        "Com a primeira já autorizada, essa EPEC só sai quando a consulta da chave dela traz o registro do evento: até lá,",
        "504 com a referência da primeira. Se duas consultas, com uma hora ou mais entre elas, não acham nem a nota nem o evento",
        "(217), ela termina `rejeitado`, sem nada transmitido, com a que vale em `outra_nota_da_venda` e a explicação em",
        "`rejeicao.motivo`: não há o que cancelar, e o número fica livre. O serviço ainda a consulta uma vez por dia até o fim das",
        "168 horas. Se o evento aparecer com o protocolo, ela volta a `em_contingencia`, com aviso, e é transmitida: cancele então uma",
        "das duas. Se a consulta trouxer a própria nota, ela termina `autorizado`, `cancelado` ou `denegado`, com a prova.",
        "`contingencia.proxima_acao` vem preenchido quando só a SEFAZ destrava o EPEC: a consulta responde 124 sem o protocolo do",
        "evento, ou a nota foi recusada com 206 (número inutilizado). Peça então à SEFAZ da sua UF a liberação do EPEC, com a",
        "chave de acesso (MOC 7.0, Visão Geral, §3.3.17.2): sem ela, a contingência EPEC pode ficar bloqueada para o emitente.",
        "Um número nunca está em envio de emissão e de inutilização ao mesmo tempo. Inutilizar faixa com número de nota ainda",
        "sem desfecho (na rede, sem resposta, gerada e não transmitida ou em contingência) recebe 409 `NUMERO_EM_USO`, sem ir",
        "ao autorizador: reconsulte a nota antes. A faixa pedida fica reservada até o desfecho: a emissão pula os números dela,",
        "e `GET /v2/{modelo}/series/{serie}` a mostra em `em_inutilizacao`, com `estado` e `proxima_acao`. Sem resposta (504),",
        "repita o mesmo pedido: é a repetição que prova se o primeiro foi registrado. Depois de 24 horas sem resposta, sai um",
        "aviso `numeracao.lacuna` da faixa, com essa orientação.",
        "Só o 102 e o 563 (pedido igual já registrado) provam a faixa. O 256 é recusa: algum número já pertencia a outra faixa, e",
        "nenhum foi inutilizado agora. `estado` vem `rejeitada`, com `proxima_acao`: peça só os números que faltam. Quando o",
        "motor conhece a outra faixa, o pedido nem sai: 409 `NUMERO_EM_USO`, com `faltam`; se ela ainda está sem desfecho, 409",
        "`IDEMPOTENCIA_EM_ANDAMENTO`: repita primeiro o pedido dela.",
        "Para testar, use `cenario_simulacao` `autorizar_com_alerta`.",
        "",
        "Três avisos falam de rejeição pelo autorizador:",
        "",
        "- `CBS_ZERO_SEM_REGRA`: NFAg ou NFGás de 01/01/2027 em diante com CBS zero (rejeição 326). Com o regime do emitente em",
        "  `PUT /v1/me/config-fiscal`, com `regime_inicio`, regime normal, Simples e MEI passam a receber 422.",
        "- `SIMPLES_SEM_GTRIBSN`: NFCom ou BP-e do Simples sem regime regular com item sem o grupo `IBSCBS`, que leva o",
        "  `gTribSN` (rejeições 1101 e 1103).",
        "- `SIMPLES_REGRA_ADIADA`: NFCom, BP-e ou CT-e em produção até 28/02/2027 com `gTribSN` que não corresponde ao",
        "  regime do emitente (rejeições 1101 e 1103 a 1106). O documento sai agora e é recusado a partir de 01/03/2027.",
        "",
        "Na NF-e, em qualquer data, estes avisos falam do próprio pedido:",
        "",
        "- `LIMITE_DO_VAREJO`: `vNF` acima de R$ 200.000,00 na NFC-e e na NF-e com `tpImp` 6 (rejeição 780). É o valor padrão;",
        "  a UF pode ter outro, e a SEFAZ pode rejeitar a nota.",
        "- `DANFE_DIFERE_DO_TPIMP`: o XML leva o `tpImp` pedido, mas o PDF daqui não segue o campo. O `a4` sai sempre em",
        "  paisagem, e o DANFE Simplificado Tipo 2 (`tpImp` 6) ainda não tem impresso.",
        "- `DHSAIENT_FORA_DO_ACEITO`: `dhSaiEnt` a mais de 30 dias da emissão, ou saída antes dela (rejeições 504 a 506).",
        "- `IEST_EM_OPERACAO_INTERNA`: `emitente.IEST` com `idDest` 1 (rejeição 347, com exceção em algumas UFs).",
        "- `SUFRAMA_SEM_INSCRICAO`: `motDesICMS` 7 sem `destinatario.ISUF` (rejeição 625).",
        "- `REGIME_ESPECIAL_FORA_DO_PADRAO`: `procRef` com `tpAto` 08 ou 10 e `nProc` fora do padrão da UF do emitente, também",
        "  na NFC-e (rejeição 941; hoje só o PR publicou o padrão, `NNNNN/AAAA`).",
        "- `DEFENSIVO_SEM_RECEITUARIO` e `RECEITUARIO_SEM_DEFENSIVO`: item de defensivo agrícola sem o receituário, ou o",
        "  contrário (rejeições 835 e 309).",
        "- `ANIMAL_SEM_GUIA`: gado bovino sem guia de trânsito, com emitente na BA, em GO, no MA ou em MT (rejeição 836).",
        "- `GUIA_ANIMAL_SEM_ANIMAL` e `GUIA_VEGETAL_SEM_VEGETAL`: guia sem o produto dela (rejeições 310 e 312).",
        "- `GTIN_14_COM_ZERO_A_FRENTE`: `cEAN` ou `cEANTrib` de 14 dígitos que começa com zero, também na NFC-e. A nota sai.",
        "- `UNIDADE_TRIBUTAVEL_DIVERGENTE`: `vUnTrib` x `qTrib` diferente do `vProd`, também na NFC-e (rejeição 630).",
        "- `RECOPI_INVALIDO`: `nRECOPI` fora da estrutura ou com dígito errado (rejeição 350).",
        "- `IDENTPROD_FORA_DO_LEIAUTE`: `identProd` sem `cIdentProd`, ou NCM 85171300 sem o tipo 04 (inclusive sem",
        "  `identProd` ou sem `tpIdentProd`), também na NFC-e.",
        "  O leiaute pede, mas nenhuma regra recusa.",
        "- `TPATO_FORA_DA_SEFAZ`: `procRef` com `tpAto` e `indProc` diferente de 0, também na NFC-e. O leiaute pede, mas nenhuma",
        "  regra recusa.",
        "- `REFERENCIA_NAO_CONFERIDA`: a NF-e de saída referencia uma nota sem XML autorizado na conta, ou uma `refNFeSig`. Se for",
        "  NFC-e, CF-e ou NF-e com DANFE Simplificado Tipo 2, a SEFAZ recusa (rejeição 679).",
        "- `REFERENCIA_CANCELADA`: o documento referenciado no cabeçalho ou no item é desta conta e está cancelado, fora dos",
        "  casos que recusam, ou tem cancelamento sem confirmação do autorizador. Recusam (422): NF-e complementar (686),",
        "  `refDFeAnt` (1214) e referência no item (1343), com a chave da UF do emitente e desde a data de cada regra.",
        "- `CFOP_DE_COMBUSTIVEL_SEM_COMB`: CFOP de combustível ou lubrificante sem o grupo `comb`, também na NFC-e (rejeição 660).",
        "- `COMBUSTIVEL_SEM_ENCERRANTE`: produto vendido na bomba, na NFC-e ou na NF-e com `tpImp` 6, sem `comb.encerrante`",
        "  (rejeição 378).",
        "- `ALIQUOTA_MONOFASICA_DIFERENTE`: alíquota do ICMS monofásico diferente da tabela do Portal na data da emissão, também na",
        "  NFC-e. Nenhuma regra recusa; confira se o imposto foi retido em outra vigência.",
        "- `ICMS_RETIDO_DIVERGENTE`: no CST 61, `vICMSMonoRet` diferente de `qBCMonoRet` x `adRemICMSRet`, também na NFC-e. Nenhuma",
        "  regra recusa.",
        "- `CST_NO_SIMPLES_NACIONAL`: emitente com CRT 1 e CST no lugar do CSOSN, também na NFC-e (rejeição 590). Os CST do ICMS",
        "  monofásico (02, 15, 53 e 61) não avisam. No CRT 4 (MEI) o CST comum é recusado (782), menos com `idDest` 3,",
        "  em que também só avisa.",
        "- `ALIQUOTA_IBS_CBS_SEM_TABELA`: desde 2027, item com `gIBSCBSMono`, também na NFC-e. A tabela oficial das alíquotas não foi",
        "  publicada: confira a alíquota e o valor cobrado antes.",
        "- `TOTAL_MONOFASICO_DIVERGENTE`: desde 2027, `vTotIBSMonoItem` ou `vTotCBSMonoItem` diferente do valor próprio mais o da",
        "  retenção, também na NFC-e (rejeições 1070 e 1071, ainda sem data).",
        "- `ENTREGA_NA_NFCE`: `entrega` na NFC-e ou na NF-e com `tpImp` 6 (rejeição 670, de implementação futura).",
        "- `ENTREGA_CNPJ_INVALIDO` e `ENTREGA_CPF_INVALIDO`: documento de quem recebe com dígito errado (rejeições 514 e 541).",
        "- `ORGAO_PUBLICO_SEM_EMPENHO`: item com `motDesICMS` 8 sem `compra.xNEmp` (rejeição 359).",
        "- `DFE_REFERENCIADO_DUPLICADO` e `DFE_REFERENCIADO_SEM_NITEM`: `DFeReferenciado` repetido ou sem `nItem` (rejeições",
        "  1072 e 1048, de implementação futura).",
        "- `DEVOLUCAO_EMITENTE_DIFERENTE`: de 22/03 a 25/04/2027 em produção, devolução de saída cujo item aponta nota que não é do",
        "  destinatário nem do emitente (rejeição 1194). Desde 26/04/2027 é recusada (1194 e 1330).",
        "- `CSOSN_FORA_DO_SIMPLES`: emitente com CRT 2 ou 3 e CSOSN, também na NFC-e (rejeição 591, facultativa).",
        "- `MEI_CFOP_NA_NFCE`: NFC-e de MEI com CST monofásico e CFOP diferente de 5102 (rejeição 337).",
        "",
        *_grupos_da_nota(),
        "",
        *_combustivel(),
        "",
        "## O que a NF-e passou a recusar",
        "",
        "Recusas com `422 REGRA_LEIAUTE` de pedidos que o motor aceitava e a SEFAZ rejeita. Quem decide a data é o `dhEmi`, em",
        "Brasília; `simulacao` segue a data de homologação. A repetição de uma referência já gravada devolve a mesma nota.",
        "",
        "| Rejeição | O que recusa | Homologação | Produção |",
        "|---|---|---|---|",
        "| 681 | `NFref.refNF` (modelos 1 e 2) | 01/09/2026 | 05/10/2026 |",
        "| 682 | `NFref.refNFP`; a contranota referencia a NF-e do produtor em `refNFe` | 01/09/2026 | 05/10/2026 |",
        "| 924 | `NFref.refECF` | 01/09/2026 | 05/10/2026 |",
        "| 679 | NF-e de saída, com `finNFe` 1 ou 3, que referencia NFC-e, CF-e ou NF-e da conta com `tpImp` 6 | 01/09/2026 | 14/12/2026 |",
        "| 375 | CFOP 5.929 ou 6.929 com `refNFe` de NFC-e | 01/09/2026 | 14/12/2026 |",
        "| 817 | `uTrib` (ou `uCom`, sem ela) diferente da unidade do NCM na exportação e nos CFOP vinculados a ela | sempre | sempre |",
        "| 255 | `finNFe` 4 com mais de um `NFref` | sempre | sempre |",
        "",
        "Na NFC-e, e na NF-e com `tpImp` 6, também é recusado o `indTot` 0 (774). A 704,",
        "`dhEmi` mais de 5 minutos antes da recepção, quem confere é a SEFAZ.",
        "",
        "Os campos `gIdentificacaoAdicional` e `gContranotaPR` só são conferidos (1291 a 1302) na nota emitida desde 22/02/2027 em",
        "homologação e 22/03/2027 em produção.",
        "",
        "## Avisos de webhook",
        "",
        *_avisos(fontes),
        "",
        *_processamento(),
        "",
        "## Limites da distribuição DF-e",
        "",
        "- `nsu_inicial` (`POST /v2/recebidos/configurar`) é declaração do cliente. Acima do que o AN tem, a negativa",
        "  aparece em `nsu_inicial_negado`. Um número acima do real que o AN nunca chegue a negar (a fila passou dele",
        "  antes da primeira consulta) não é detectável: os documentos até ele não vêm pela distribuição.",
        "- Depois de uma negativa, declarar um número menor a suspende; declarar em seguida outro acima do que o AN",
        "  informou a traz de volta sem nova consulta. Consulte entre as duas declarações para o controle saber até onde o",
        "  AN já tem.",
        "- Um intervalo pulado se busca um NSU por vez (20 por hora, só os últimos 90 dias); o que o AN não entrega mais",
        "  fica no intervalo, e o controle não afirma `completo`.",
        "- A sequência de NSU é por tenant, e o AN a controla por CNPJ: com dois tenants no mesmo CNPJ, um deles pode não",
        "  receber nada pela distribuição.",
        "",
        "## Mudança de contrato no `/v1` (`POST /v1/nfe/dfe/consultar`)",
        "",
        "`nsu` (consNSU) e `chave` gravam o documento e **não andam mais `ultimo_nsu`**. Quem fazia laço com",
        "`nsu = ultimo_nsu + 1` passa a receber sempre o mesmo número. Siga a fila com `ult_nsu = ultimo_nsu`",
        "(distNSU), enquanto `deve_continuar`; use `nsu` só para os números de `lacunas` e `intervalos_pulados`.",
        "",
        "O NSU é do interessado (o CNPJ do A1 ativo) e do ambiente. Cursor, `max_nsu`, lacunas, intervalos pulados,",
        "intervalo mínimo entre consultas e `barrado_desde` valem para esse par. `GET /v1/nfe/dfe/controle` mostra o do",
        "CNPJ do A1 ativo, no ambiente consultado por último, ou no de `?ambiente=1|2`. `GET /v1/nfe/dfe/recebidos`",
        "lista os documentos de todos os pares do tenant; dois documentos podem ter o mesmo `nsu`.",
        "O tenant de antes dessa separação vê o `ultimo_nsu` antigo até o primeiro `ult_nsu` aceito; esse aceite, de um",
        "par, zera a vista dos outros que ainda não têm cursor: quem usa dois pares parte, em cada um, do último NSU que",
        "guardou. Na consulta por `chave`, o documento sem `NSU` é gravado com `000000000000000` (sem número) e se lê por",
        "`GET /v1/nfe/dfe/recebidos?chave=`, que traz todos os documentos da chave. Na consulta por `nsu`, o documento",
        "único sem `NSU` é gravado com o número pedido.",
        "",
        "## Chave de idempotência da `/v1` anterior à declaração obrigatória (NF-e e NFC-e)",
        "",
        "A nota gravada sem `tipo_operacao`, `origem`, `forma_pagamento`, `pis`, `cofins` e os outros campos que",
        "passaram a ser obrigatórios saiu com valores fixos. Repetir a chave declarando outro valor é `409",
        "IDEMPOTENCIA_CONFLITO`. Antes de usar chave nova, consulte o documento da chave antiga: se ele foi",
        "autorizado, uma chave nova emite a segunda nota da mesma venda.",
        "",
        "## Referência com o registro apagado",
        "",
        "A `referencia` já usada cujo registro foi apagado no serviço não emite de novo: `409 IDEMPOTENCIA_CONFLITO`, mesmo",
        "com o corpo igual. Confira no autorizador se o documento saiu antes de emitir com outra `referencia`.",
        "",
        "## Códigos de erro usados pelo v2",
        "",
        *_erros(fontes),
        "",
    ]
    return "\n".join(partes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="grava a página")
    parser.add_argument("--check", action="store_true", help="falha se a página estiver defasada")
    args = parser.parse_args(argv)
    texto = montar()
    if args.apply:
        DESTINO.write_text(texto, encoding="utf-8")
        print(f"página gravada: {DESTINO}")
        return 0
    if args.check:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.is_file() else ""
        if atual != texto:
            print(
                "docs/integrations/contrato-v2.md defasada: rode "
                "`python -m scripts.gerar_integracao_v2 --apply` e revise o diff",
                file=sys.stderr,
            )
            return 1
        print("página de integração do v2 confere com o código")
        return 0
    print(texto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
