"""Ferramentas do servidor MCP: cada uma é uma rota da API com os argumentos que ela aceita.

A lista confere com o OpenAPI (`tests/test_mcp.py`): ferramenta cuja rota deixou de existir reprova o teste, e o
contrato publicado (`docs/MCP-CONTRATO.json`, `scripts/gerar_contrato_mcp.py --check`) reprova a divergência entre
o código e o arquivo versionado. Escrita é toda ferramenta que não é `GET`, menos as prévias de cálculo
(`sem_efeito`), que a API recebe por `POST` mas não gravam nada. O escopo exigido é o da rota
(`app.api.deps.escopos_aceitos`): a ferramenta não tem regra de acesso própria.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from app.api.deps import escopos_aceitos
from app.contrato_v2.modelos import MODELOS as CATALOGO_V2
from app.contrato_v2.modelos import ModeloV2
from app.core.identificadores import REGEX_CHAVE, REGEX_CNPJ, REGEX_CNPJ_OU_CPF

CHAVE = {
    "type": "string",
    "pattern": REGEX_CHAVE,
    "description": "chave de acesso de 44 posições (CNPJ alfanumérico aceito)",
}
MODELO_RECEBIDO = {
    "type": "string",
    "enum": ["nfe", "cte", "mdfe"],
    "description": "documento recebido",
}
MODELO_REJEICAO = {
    "type": "string",
    "enum": ["55", "65", "57", "67", "58", "62", "63", "75", "76", "99", "nfse-nacional"],
}
AMBIENTE = {"type": "string", "enum": ["homologacao", "producao"]}
CNPJ = {"type": "string", "pattern": REGEX_CNPJ}
#: O máximo de cada ferramenta é o da rota que ela chama (`le` do `limite`); `tests/test_mcp.py` confere.
LIMITE_CATALOGO = {"type": "integer", "minimum": 1, "maximum": 500}
LIMITE_RECEBIDOS = {"type": "integer", "minimum": 1, "maximum": 100}
LIMITE_LOTES = {"type": "integer", "minimum": 1, "maximum": 200}
#: Modelos com motor no contrato v2 que as ferramentas do dia a dia operam (emitir, consultar, eventos, PDF).
MODELOS_OPERACIONAIS: Final = (
    "nfe",
    "nfce",
    "nfse-nacional",
    "cte",
    "cteos",
    "cte-simplificado",
    "mdfe",
)
MODELO_OPERACIONAL = {"type": "string", "enum": list(MODELOS_OPERACIONAIS)}
REFERENCIA = {
    "type": "string",
    "pattern": "^[0-9A-Za-z_-]{8,64}$",
    "description": "referência do documento no contrato v2 (a chave de idempotência da emissão)",
}
IDEMPOTENCIA = {
    "type": "string",
    "pattern": "^[0-9A-Za-z_-]{8,64}$",
    "description": (
        "chave de idempotência do evento: repetir a mesma chave com os mesmos dados devolve o evento já "
        "registrado, sem transmitir de novo; com outros dados, conflito"
    ),
}
DADOS_EVENTO = {
    "type": "object",
    "description": (
        "campos do evento, os mesmos da rota (ex.: `justificativa` no cancelamento da NF-e, `correcao` na carta "
        "de correção); `consultar_capacidades` lista os eventos de cada modelo. Na `conciliacao_financeira` é "
        "`{detPag: [{tPag, vPag_cents, dPag, ...}]}`, com `vPag_cents` inteiro e `dPag` em AAAA-MM-DD; no "
        "`cancelamento_conciliacao`, `{nProtEvento}`. No `insucesso_entrega` da NF-e, `{dhTentativaEntrega, "
        "tpMotivo, hashTentativaEntrega, ...}`, só com o hash da imagem; no "
        "`ator_interessado`, `{autXML: {CNPJ ou CPF}, tpAutorizacao}`; no `comprovante_entrega`, "
        "`{dhEntrega, nDoc, xNome, hashComprovante, ...}`; na `prorrogacao_1_prazo` e na `prorrogacao_2_prazo`, "
        "`{itemPedido: [{numItem, qtdeItem_dec}]}`"
    ),
}


def _pedido(rota: str, esquema: str) -> dict[str, Any]:
    return {
        "type": "object",
        "description": (
            f"corpo de `{rota}` como no OpenAPI (`{esquema}`); `referencia` é a chave de idempotência: a "
            "mesma referência com o mesmo corpo devolve o documento já emitido, sem transmitir de novo"
        ),
    }


#: Ferramentas próprias desses eventos: `cancelar_documento` e `corrigir_documento`.
EVENTOS_COM_FERRAMENTA_PROPRIA: Final = frozenset({"cancelamento", "carta_correcao"})
#: Os outros eventos que a rota v2 de cada modelo transmite: os `implementado` do catálogo (`app.contrato_v2.modelos`),
#: a mesma conferência que a rota faz antes de aceitar o pedido.
EVENTOS_POR_MODELO: Final = {
    modelo: tipos
    for modelo in MODELOS_OPERACIONAIS
    if (
        tipos := tuple(
            evento.tipo
            for evento in CATALOGO_V2[ModeloV2(modelo)].eventos
            if evento.implementado and evento.tipo not in EVENTOS_COM_FERRAMENTA_PROPRIA
        )
    )
}


@dataclass(frozen=True, slots=True)
class Ferramenta:
    nome: str
    descricao: str
    metodo: str
    caminho: str
    propriedades: dict[str, dict[str, Any]]
    obrigatorios: tuple[str, ...] = ()
    #: Onde cada argumento vai na requisição. O que não é de caminho nem de corpo vai na consulta.
    no_caminho: tuple[str, ...] = ()
    no_corpo: tuple[str, ...] = ()
    #: Parâmetros de caminho que a ferramenta fixa (o modelo de `emitir_nfe`); não são argumentos.
    caminho_fixo: dict[str, str] = field(default_factory=dict)
    #: Campos que a ferramenta fixa no corpo (o `tipo` do evento de `cancelar_documento`).
    corpo_fixo: dict[str, str] = field(default_factory=dict)
    #: Argumento que é o corpo inteiro da rota (o pedido de emissão); quem o valida é a rota.
    corpo_inteiro: str | None = None
    #: Onde está a chave de idempotência da rota, em notação de ponto (`pedido.referencia`, `idempotencia`).
    idempotencia: str | None = None
    #: A rota exige a mesma chave no header `Idempotency-Key`.
    cabecalho_idempotencia: bool = False
    #: `POST` sem efeito (prévia de cálculo): sem confirmação nem trilha; o escopo continua o da rota.
    sem_efeito: bool = False
    #: Domínio do `tipo` por `modelo` (o que a rota de cada modelo aceita); vazio = sem essa regra.
    tipos_por_modelo: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: `json`: o corpo da rota em texto. `pdf`: o PDF em base64, como recurso embutido com o media type.
    resposta: str = "json"

    @property
    def escrita(self) -> bool:
        return self.metodo != "GET" and not self.sem_efeito

    def caminho_exemplo(self) -> str:
        """O caminho com os valores fixos e `_` nos argumentos: basta para saber o escopo da rota."""
        return self.caminho.format(**{n: "_" for n in self.no_caminho}, **self.caminho_fixo)

    def escopos(self) -> tuple[str, ...]:
        """Escopos que dão acesso à ferramenta: os da rota que ela chama (qualquer um basta)."""
        return escopos_aceitos(self.metodo, self.caminho_exemplo())

    def esquema(self) -> dict[str, Any]:
        """JSON Schema dos argumentos; a escrita ganha o `confirmacao` (token da primeira chamada)."""
        propriedades = dict(self.propriedades)
        if self.escrita:
            propriedades["confirmacao"] = {
                "type": "string",
                "pattern": "^[A-Za-z0-9_-]{12}$",
                "description": (
                    "token que a primeira chamada devolve; só o envie, repetindo os mesmos argumentos, "
                    "depois de o usuário confirmar a ação descrita acima"
                ),
            }
        esquema: dict[str, Any] = {
            "type": "object",
            "properties": propriedades,
            "required": list(self.obrigatorios),
            "additionalProperties": False,
        }
        if self.tipos_por_modelo:
            esquema["allOf"] = [
                {
                    "if": {"properties": {"modelo": {"const": modelo}}},
                    "then": {"properties": {"tipo": {"enum": list(tipos)}}},
                }
                for modelo, tipos in self.tipos_por_modelo.items()
            ]
        return esquema


_BASE: Final = (
    Ferramenta(
        "consultar_capacidades",
        "Lista o que o motor oferece por documento (55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, BP-e TM e TA, NFS-e), com o estado de cada "
        "operação; com uf e ambiente, os serviços do autorizador cadastrados.",
        "GET",
        "/v1/capacidades",
        {
            "modelo": {
                "type": "string",
                "description": "55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal",
            },
            "uf": {"type": "string", "pattern": "^[A-Za-z]{2}$"},
            "ambiente": {"type": "string", "enum": ["producao", "homologacao"]},
        },
    ),
    Ferramenta(
        "listar_rejeicoes",
        "Lista rejeições do autorizador com causa, ação recomendada e se repetir adianta.",
        "GET",
        "/v1/rejeicoes",
        {
            "modelo": MODELO_REJEICAO,
            "tipo": {"type": "string", "enum": ["rejeicao", "resultado", "denegacao"]},
            "retentavel": {"type": "boolean"},
            "limite": LIMITE_CATALOGO,
            "deslocamento": {"type": "integer", "minimum": 0},
        },
    ),
    Ferramenta(
        "consultar_rejeicao",
        "Detalha o código (cStat) de rejeição de um modelo: mensagem oficial, causa, ação e retentabilidade.",
        "GET",
        "/v1/rejeicoes/{modelo}/{codigo}",
        {
            "modelo": MODELO_REJEICAO,
            "codigo": {"type": "string", "pattern": "^([0-9]{3}|E[0-9]{4})$"},
        },
        ("modelo", "codigo"),
        ("modelo", "codigo"),
    ),
    Ferramenta(
        "listar_recebidos",
        "Lista os documentos fiscais recebidos (NF-e, CT-e, MDF-e) do tenant, por cursor.",
        "GET",
        "/v2/recebidos",
        {
            "modelo": MODELO_RECEBIDO,
            "ambiente": AMBIENTE,
            "cursor": {"type": "string", "maxLength": 200},
            "limite": LIMITE_RECEBIDOS,
            "emitente": {"type": "string", "pattern": REGEX_CNPJ_OU_CPF},
        },
    ),
    Ferramenta(
        "consultar_recebido",
        "Detalha um documento recebido pela chave, com os eventos distribuídos.",
        "GET",
        "/v2/recebidos/{chave}",
        {"chave": CHAVE, "ambiente": AMBIENTE, "interessado": CNPJ},
        ("chave",),
        ("chave",),
    ),
    Ferramenta(
        "consultar_documento",
        "Andamento de um envio pelo contrato v2: estado, prova e rejeição do documento pela referência, sem ir "
        "à autoridade.",
        "GET",
        "/v2/{modelo}/documentos/{referencia}",
        {
            "modelo": {
                "type": "string",
                "enum": ["nfe", "nfce", "nf3e", *MODELOS_OPERACIONAIS[2:]],
            },
            "referencia": REFERENCIA,
        },
        ("modelo", "referencia"),
        ("modelo", "referencia"),
    ),
    Ferramenta(
        "listar_eventos_documento",
        "Linha do tempo dos eventos (cancelamento, carta de correção...) de um documento do contrato v2, com "
        "a prova de cada um.",
        "GET",
        "/v2/{modelo}/documentos/{referencia}/eventos",
        {"modelo": MODELO_OPERACIONAL, "referencia": REFERENCIA},
        ("modelo", "referencia"),
        ("modelo", "referencia"),
    ),
    Ferramenta(
        "gerar_representacao",
        "Gera o PDF do documento (DANFE, DANFCe, DANFSe, DACTE, DACTE OS ou DAMDFE) do XML guardado; sem "
        "prova, com a marca de sem valor fiscal. Devolve o PDF em base64 com o media type.",
        "GET",
        "/v2/{modelo}/documentos/{referencia}/pdf",
        {
            "modelo": MODELO_OPERACIONAL,
            "referencia": REFERENCIA,
            "formato": {
                "type": "string",
                "enum": ["a4", "simplificado", "cupom"],
                "description": "NF-e: a4 (padrão) ou simplificado; NFC-e: cupom; os demais modelos ignoram",
            },
            "largura": {
                "type": "string",
                "enum": ["80", "58"],
                "description": "NFC-e: largura da bobina do cupom em mm (padrão 80)",
            },
        },
        ("modelo", "referencia"),
        ("modelo", "referencia"),
        resposta="pdf",
    ),
    Ferramenta(
        "listar_contingencia",
        "Lista os documentos emitidos em contingência que a fila guarda: prazo de transmissão e situação.",
        "GET",
        "/v1/contingencia",
        {
            "status": {
                "type": "string",
                "enum": ["pendente", "autorizada", "rejeitada", "sem_confirmacao", "epec_recusado"],
            },
            "modelo": {
                "type": "string",
                "enum": ["55", "57", "58", "62", "63", "65", "66", "67", "75", "76", "99"],
            },
        },
    ),
    Ferramenta(
        "consultar_contingencia",
        "Situação da contingência de um documento pela chave de acesso.",
        "GET",
        "/v1/contingencia/{chave}",
        {"chave": CHAVE},
        ("chave",),
        ("chave",),
    ),
    Ferramenta(
        "listar_pendentes",
        "Lista o que o motor ainda não fechou no tenant: documentos do contrato v2 recebidos, em processamento, "
        "incertos, em contingência ou com cancelamento pendente, e os emitidos em contingência que ainda não "
        "chegaram ao autorizador normal. O mais antigo primeiro.",
        "GET",
        "/v2/pendentes",
        {
            "modelo": {"type": "string", "enum": [str(m) for m in ModeloV2]},
            "limite": LIMITE_LOTES,
            "deslocamento": {"type": "integer", "minimum": 0},
        },
    ),
    Ferramenta(
        "listar_lotes",
        "Lista os lotes de emissão (importação de CSV) do tenant, com a situação de processamento.",
        "GET",
        "/v1/lotes",
        {"limite": LIMITE_LOTES, "deslocamento": {"type": "integer", "minimum": 0}},
    ),
    Ferramenta(
        "consultar_lote",
        "Detalha um lote de emissão, com o relatório linha a linha.",
        "GET",
        "/v1/lotes/{lote_id}",
        {
            "lote_id": {
                "type": "string",
                "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
            }
        },
        ("lote_id",),
        ("lote_id",),
    ),
    Ferramenta(
        "previa_tributos",
        "Prévia do documento antes de emitir: valores e tributos por item, com a memória de cálculo. Não grava "
        "nada; a API recebe por POST, então exige o escopo de emissão.",
        "POST",
        "/v1/tributario/simular",
        {"pedido": _pedido("POST /v1/tributario/simular", "SimulacaoIn: itens e tributos")},
        ("pedido",),
        corpo_inteiro="pedido",
        sem_efeito=True,
    ),
    Ferramenta(
        "calcular_tributos_da_venda",
        "Tributos da venda inteira da NF-e ou da NFC-e, prontos para o pedido de emissão, a partir da classificação que a "
        "loja informa. Diz o dado que falta em vez de supor. Não grava nada; a API recebe por POST, então exige o escopo "
        "de emissão.",
        "POST",
        "/v1/tributario/venda/calcular",
        {
            "pedido": _pedido(
                "POST /v1/tributario/venda/calcular",
                "TributosDaVendaIn: modelo, regime, data_emissao, uf_emitente e itens",
            )
        },
        ("pedido",),
        corpo_inteiro="pedido",
        sem_efeito=True,
    ),
    Ferramenta(
        "calcular_tributos_da_devolucao",
        "Parte devolvida de uma NF-e, total ou em partes, pelos valores da nota original, pronta para o pedido de emissão. Quem "
        "chama informa o que já voltou antes. Não grava nada; a API recebe por POST, então exige o escopo de emissão.",
        "POST",
        "/v1/tributario/devolucao/calcular",
        {
            "pedido": _pedido(
                "POST /v1/tributario/devolucao/calcular",
                "TributosDaDevolucaoIn: tipo, regime, data_emissao, chave_original, uf_emitente, uf_destino e itens",
            )
        },
        ("pedido",),
        corpo_inteiro="pedido",
        sem_efeito=True,
    ),
    Ferramenta(
        "previa_ibs_cbs_nfse",
        "Simula CBS e IBS de uma NFS-e com parâmetros explícitos. Não grava nada; a API recebe por POST, então "
        "exige o escopo de emissão.",
        "POST",
        "/v1/tax/simular",
        {"pedido": _pedido("POST /v1/tax/simular", "SimulacaoIn: valor_servico e parâmetros")},
        ("pedido",),
        corpo_inteiro="pedido",
        sem_efeito=True,
    ),
    Ferramenta(
        "sincronizar_recebidos",
        "ESCRITA: busca um lote na distribuição DF-e do autorizador e grava o que veio. Consome a cota de "
        "consulta do autorizador e pode impor espera de 1 hora.",
        "POST",
        "/v2/recebidos/sincronizar",
        {
            "modelo": MODELO_RECEBIDO,
            "ambiente": AMBIENTE,
            "interessado": CNPJ,
            "nsu": {"type": "string", "pattern": "^[0-9]{1,15}$"},
            "uf_autor": {"type": "string", "pattern": "^[A-Z]{2}$"},
        },
        (),
        (),
        ("modelo", "ambiente", "interessado", "nsu", "uf_autor"),
    ),
    Ferramenta(
        "manifestar_recebido",
        "ESCRITA: registra a manifestação do destinatário (ciência, confirmação, desconhecimento, não "
        "realizada) de uma NF-e recebida no Ambiente Nacional. Tem efeito fiscal.",
        "POST",
        "/v2/recebidos/{chave}/manifestacao",
        {
            "chave": CHAVE,
            "tipo": {
                "type": "string",
                "enum": ["ciencia", "confirmacao", "desconhecimento", "nao_realizada"],
            },
            "justificativa": {"type": "string", "maxLength": 255},
            "registrar_nova_sequencia": {
                "type": "boolean",
                "description": "Só com o tipo em 573 e por decisão declarada do destinatário: gasta a segunda e última "
                "sequência do tipo.",
            },
        },
        ("chave", "tipo"),
        ("chave",),
        ("tipo", "justificativa", "registrar_nova_sequencia"),
    ),
)


def _emitir(nome: str, documento: str, caminho: str, esquema: str, **fixo: str) -> Ferramenta:
    rota = f"POST {caminho.format(**fixo)}"
    return Ferramenta(
        nome,
        f"ESCRITA: emite {documento}: valida, numera, assina e transmite ao autorizador (em `simulacao`, ao "
        "simulador). Tem efeito fiscal. Idempotente por `pedido.referencia`.",
        "POST",
        caminho,
        {"pedido": _pedido(rota, esquema)},
        ("pedido",),
        caminho_fixo=fixo,
        corpo_inteiro="pedido",
        idempotencia="pedido.referencia",
        cabecalho_idempotencia=True,
    )


FERRAMENTAS_DE_ESCRITA: Final = (
    _emitir(
        "emitir_nfe", "a NF-e (55)", "/v2/{modelo}/documentos", "PedidoV2NumeradoIn", modelo="nfe"
    ),
    _emitir(
        "emitir_nfce",
        "a NFC-e (65)",
        "/v2/{modelo}/documentos",
        "PedidoV2NumeradoIn",
        modelo="nfce",
    ),
    _emitir("emitir_nfse", "a NFS-e nacional", "/v2/nfse-nacional/documentos", "PedidoNfseV2In"),
    _emitir("emitir_cte", "o CT-e (57)", "/v2/cte/documentos", "CTeTagsV2In"),
    _emitir("emitir_cteos", "o CT-e OS (67)", "/v2/cteos/documentos", "CTeOSTagsV2In"),
    _emitir(
        "emitir_cte_simplificado",
        "o CT-e Simplificado (57)",
        "/v2/cte-simplificado/documentos",
        "CTeSimplificadoTagsV2In",
    ),
    _emitir("emitir_mdfe", "o MDF-e (58)", "/v2/mdfe/documentos", "MDFeTagsV2In"),
    Ferramenta(
        "reconsultar_documento",
        "ESCRITA: pergunta à autoridade pela situação de um envio incerto e grava o veredito com prova; nunca "
        "reenvia.",
        "POST",
        "/v2/{modelo}/documentos/{referencia}/reconsultar",
        {"modelo": MODELO_OPERACIONAL, "referencia": REFERENCIA},
        ("modelo", "referencia"),
        ("modelo", "referencia"),
    ),
    Ferramenta(
        "cancelar_documento",
        "ESCRITA: pede o cancelamento do documento ao autorizador (evento com prova). Tem efeito fiscal. "
        "Idempotente por `idempotencia`.",
        "POST",
        "/v2/{modelo}/documentos/{referencia}/eventos",
        {
            "modelo": MODELO_OPERACIONAL,
            "referencia": REFERENCIA,
            "idempotencia": IDEMPOTENCIA,
            "dados": DADOS_EVENTO,
        },
        ("modelo", "referencia", "idempotencia"),
        ("modelo", "referencia"),
        ("idempotencia", "dados"),
        corpo_fixo={"tipo": "cancelamento"},
        idempotencia="idempotencia",
    ),
    Ferramenta(
        "corrigir_documento",
        "ESCRITA: registra carta de correção no autorizador (evento com prova). Tem efeito fiscal. Idempotente "
        "por `idempotencia`.",
        "POST",
        "/v2/{modelo}/documentos/{referencia}/eventos",
        {
            "modelo": {"type": "string", "enum": ["nfe", "cte", "cteos", "cte-simplificado"]},
            "referencia": REFERENCIA,
            "idempotencia": IDEMPOTENCIA,
            "dados": DADOS_EVENTO,
        },
        ("modelo", "referencia", "idempotencia", "dados"),
        ("modelo", "referencia"),
        ("idempotencia", "dados"),
        corpo_fixo={"tipo": "carta_correcao"},
        idempotencia="idempotencia",
    ),
    Ferramenta(
        "registrar_evento",
        "ESCRITA: registra no autorizador um evento do documento, além do cancelamento e da carta de "
        "correção (encerramento e inclusão de condutor do MDF-e, cancelamento por substituição da NFC-e, "
        "conciliação financeira da NF-e e da NFC-e, insucesso na entrega, comprovante de entrega, ator interessado e prorrogação da suspensão do ICMS da NF-e, eventos de entrega do CT-e, confirmação ou rejeição da NFS-e...). O `tipo` aceito depende do "
        "`modelo`. Tem efeito fiscal. Idempotente por `idempotencia`.",
        "POST",
        "/v2/{modelo}/documentos/{referencia}/eventos",
        {
            "modelo": {"type": "string", "enum": list(EVENTOS_POR_MODELO)},
            "referencia": REFERENCIA,
            "tipo": {
                "type": "string",
                "enum": sorted({t for tipos in EVENTOS_POR_MODELO.values() for t in tipos}),
                "description": "; ".join(
                    f"{modelo}: {', '.join(tipos)}" for modelo, tipos in EVENTOS_POR_MODELO.items()
                ),
            },
            "idempotencia": IDEMPOTENCIA,
            "dados": DADOS_EVENTO,
        },
        ("modelo", "referencia", "tipo", "idempotencia"),
        ("modelo", "referencia"),
        ("tipo", "idempotencia", "dados"),
        idempotencia="idempotencia",
        tipos_por_modelo=EVENTOS_POR_MODELO,
    ),
    Ferramenta(
        "emitir_nfse_municipal",
        "ESCRITA: emite a NFS-e por POST /v1/emissoes, a rota que segue a configuração fiscal do tenant (o "
        "município pelo ABRASF quando o tenant está configurado assim). Tem efeito fiscal. Idempotente por "
        "`pedido.idempotency_key`, enviada no header `Idempotency-Key`.",
        "POST",
        "/v1/emissoes",
        {
            "pedido": {
                "type": "object",
                "description": (
                    "corpo de `POST /v1/emissoes` como no OpenAPI (`EmissaoIn`); `idempotency_key` (8 a 128 "
                    "caracteres) é a chave de idempotência: a mesma chave com o mesmo corpo devolve a emissão "
                    "já feita, sem transmitir de novo"
                ),
            }
        },
        ("pedido",),
        corpo_inteiro="pedido",
        idempotencia="pedido.idempotency_key",
        cabecalho_idempotencia=True,
    ),
    Ferramenta(
        "inutilizar_numeracao",
        "ESCRITA: inutiliza uma faixa de numeração de NF-e ou NFC-e no autorizador, com prova. Tem efeito "
        "fiscal. Idempotente por `referencia`. Em AC, BA e SP o serviço acabou em 11/11/2026 e a chamada é recusada.",
        "POST",
        "/v2/{modelo}/inutilizacoes",
        {
            "modelo": {"type": "string", "enum": ["nfe", "nfce"]},
            "referencia": {
                "type": "string",
                "pattern": "^[A-Za-z0-9]{32}$",
                "description": "chave de idempotência da inutilização (32 caracteres)",
            },
            "ambiente": {"type": "string", "enum": ["simulacao", "homologacao", "producao"]},
            "uf": {"type": "string", "pattern": "^[A-Z]{2}$"},
            "serie": {"type": "integer", "minimum": 0, "maximum": 999},
            "numero_inicial": {"type": "integer", "minimum": 1, "maximum": 999999999},
            "numero_final": {"type": "integer", "minimum": 1, "maximum": 999999999},
            "justificativa": {"type": "string", "pattern": "^[\\s\\S]{15,255}$"},
            "ano": {"type": "string", "pattern": "^[0-9]{2}$"},
        },
        (
            "modelo",
            "referencia",
            "ambiente",
            "uf",
            "serie",
            "numero_inicial",
            "numero_final",
            "justificativa",
        ),
        ("modelo",),
        (
            "referencia",
            "ambiente",
            "uf",
            "serie",
            "numero_inicial",
            "numero_final",
            "justificativa",
            "ano",
        ),
        idempotencia="referencia",
    ),
)

FERRAMENTAS: Final = (*_BASE, *FERRAMENTAS_DE_ESCRITA)
POR_NOME: Final = {ferramenta.nome: ferramenta for ferramenta in FERRAMENTAS}
