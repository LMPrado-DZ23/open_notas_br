"""O passo 4 do roteiro de chave vazada lista tudo o que a chave da empresa grava, e a rota nova não fica de fora."""

from __future__ import annotations

import re
from pathlib import Path

from app.main import criar_app

from tests import seguranca_inventario as inventario

ROTEIRO = Path(__file__).resolve().parent.parent / "docs" / "runbooks" / "admin-producao.md"
_GRAVADO, _FEITO = "### O que fica gravado na empresa", "### O que foi feito com a chave"
_ROTA = re.compile(r"`((?:GET|POST|PUT|PATCH|DELETE) /[^`?]+)`")
_FIM_DO_PEDIDO = (
    r"(/emitir|/\{chave\}/(consultar|cancelar|eventos|vincular-pagamento|cancelar-vinculacao))?"
)

#: O que a chave faz sem gravar configuração, pela linha do roteiro que cobre. A forma é fechada: ação nova não casa.
FEITO = {
    "Documentos, eventos e inutilizações": (
        rf"POST /v1/(bpe|bpe-tm|bpe-ta|nf3e|nfcom|nfag|nfgas|dce){_FIM_DO_PEDIDO}",
        r"POST /v1/emissoes(/\{invoice_id\}/(reconciliar|cancelamento|eventos|substituicao))?",
        r"POST /v1/nfe/(emitir|inutilizacao|recibos/\{recibo\})",
        r"POST /v1/nfe/\{chave\}/(reconciliar|manifestar|eventos-rtc|cancelar|carta-correcao)",
        r"POST /v1/nfce/emitir",
        r"POST /v1/nfce/\{chave\}/(regularizacao|cancelamento|recibo|reconciliar|cancelamento-substituicao)",
        r"POST /v1/contingencia/\{chave\}/(transmitir|epec)",
        r"POST /v1/transportes/(cte|mdfe|cte-os|cte-simplificado)(/emitir)?",
        r"POST /v1/transportes/(cte|cte-os)/\{chave\}/(cancelar|carta-correcao|registro-multimodal|gtv)",
        r"POST /v1/transportes/(cte|cte-os)/\{chave\}/(comprovante-entrega|insucesso-entrega|desacordo)(/cancelar)?",
        r"POST /v1/transportes/mdfe/\{chave\}/(cancelar|encerrar|condutores|dfe)",
        r"POST /v1/transportes/mdfe/\{chave\}/(pagamento-operacao|alteracao-pagamento|confirmacao-servico)",
        r"POST /v2/[^/]+/documentos(/\{referencia\}/(reconsultar|eventos|regularizar|substituicao))?",
        r"POST /v2/[^/]+/documentos/\{referencia\}/eventos/\{idempotencia\}/reconsultar",
        r"POST /v2/\{modelo\}/inutilizacoes",
    ),
    "Lotes e importações": (
        r"POST /v1/lotes",
        r"POST /v1/nfse/lotes-rps(/\{lote_id\}/consultar)?",
        r"POST /v2/nfse-municipal/lotes(/\{referencia\}/reconsultar)?",
        r"POST /v2/\{modelo\}/importacoes(/\{importacao_id\}/confirmar)?",
    ),
    "Vendas": (
        r"POST /v2/vendas(/\{referencia\}/pagamento-confirmado)?",
        r"POST /v1/integracoes/(dz23/vendas|brizu/atendimentos)",
    ),
    "Manifestação de documentos recebidos": (
        r"POST /v2/recebidos/\{chave\}/(manifestacao|eventos(/\{idempotencia\}/reconsultar)?)",
    ),
    "Declarações e guias no Integra Contador": (
        r"POST /v1/integra-contador/(consultas|transmissoes|emissoes)",
        r"POST /v1/integra-contador/pgdasd/(declaracoes(/calculo)?|das)",
        r"POST /v1/integra-contador/operacoes/\{operacao_id\}/reconciliar",
    ),
    "Apurações e guias": (r"POST /v1/apuracoes(/\{apuracao_id\}/guia)?",),
}
#: Calculam, buscam ou repetem o que já é da empresa: não há o que conferir depois.
NADA_A_CONFERIR = (
    r"POST /v1/fretes/cotacao",
    r"POST /v1/tax/simular",
    r"POST /v1/tributario/(calcular|simular|(regime|venda|devolucao)/calcular|simples/(apuracao|previa))",
    r"POST /v1/(nfe|nfce)/gerar",
    r"POST /v1/nfce/\{chave\}/((regularizacao|cancelamento|recibo)/simular|cancelamento/preparar)",
    r"POST /v1/representacoes",
    # Papel de treino: desenha e devolve, sem número, sem registro e sem rede.
    r"POST /v2/[^/]+/previa",
    r"POST /v1/(nfe/dfe|transportes/mdfe/distribuicao)/consultar",
    r"POST /v2/webhooks/entregas/\{entrega_id\}/reprocessar",
    # Cada ferramenta chama uma das outras rotas.
    r"POST /mcp",
)


def test_toda_escrita_da_empresa_esta_no_roteiro() -> None:
    servidas = {rota.nome for rota in inventario.rotas(criar_app().routes)}
    escritas = {
        nome
        for nome in servidas
        if inventario.DECLARADAS[nome] == inventario.EMPRESA and not nome.startswith("GET ")
    }
    _, gravado = ROTEIRO.read_text(encoding="utf-8").split(_GRAVADO)
    gravado, feito = gravado.split(_FEITO)
    feito = feito.split("\n## ")[0]
    citadas = set(_ROTA.findall(gravado + feito))
    assert citadas - servidas == set(), "o roteiro cita rota que não existe"

    formas = [*NADA_A_CONFERIR, *(forma for varias in FEITO.values() for forma in varias)]
    casam = {forma: {nome for nome in escritas if re.fullmatch(forma, nome)} for forma in formas}
    assert [forma for forma, nomes in casam.items() if not nomes] == [], "forma sem rota"
    assert [linha for linha in FEITO if f"| {linha} |" not in feito] == []
    assert escritas - citadas - set().union(*casam.values()) == set(), (
        "rota de escrita da empresa fora do passo 4 de docs/runbooks/admin-producao.md"
    )
    # O que grava configuração está na primeira tabela, e não entre o que foi feito.
    assert set(_ROTA.findall(gravado)) & set().union(*casam.values()) == set()
