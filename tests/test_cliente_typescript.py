"""Contrato do cliente TypeScript: catálogo de erros e cobertura de rotas.

O cliente TS é entregável comercial (F12). Dois desvios são caros e silenciosos:

1. **Código de erro novo na API e ausente na união `CodigoErro`** — o ERP compila contra a união e o erro
   cai no `default`, virando "erro desconhecido" em produção.
2. **Rota nova na API e sem método no cliente** — quem integra descobre no meio da implementação.

Este teste é estático (lê o `.ts`): compara a união com o catálogo Python e confere os métodos escritos à mão das
famílias de integração. Também recusa o contrário: método para rota que não existe é mentira de autocomplete.
A cobertura de 100% das rotas públicas (métodos gerados) está em `tests/test_sdk_rotas.py`, e a execução do SDK no
Node, contra `fetch` gravador e contra o motor local, em `tests/test_sdk_typescript_execucao.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.api.v1 import tabelas
from app.core.catalogo_erros import CodigoErro

RAIZ = Path(__file__).resolve().parent.parent
TS = RAIZ / "clients" / "typescript" / "src" / "index.ts"


@pytest.fixture(scope="module")
def fonte() -> str:
    return TS.read_text(encoding="utf-8")


def _union_codigos(fonte: str) -> set[str]:
    bloco = re.search(r"export type CodigoErro =(.*?);", fonte, re.DOTALL)
    assert bloco is not None, "união CodigoErro não encontrada no cliente TS"
    return set(re.findall(r'"([A-Z_]+)"', bloco.group(1)))


class TestCatalogoDeErros:
    def test_uniao_cobre_todo_o_catalogo(self, fonte: str) -> None:
        no_ts = _union_codigos(fonte)
        no_python = {codigo.value for codigo in CodigoErro}
        assert no_ts == no_python, (
            "cliente TS e catálogo divergem — faltando no TS: "
            f"{sorted(no_python - no_ts)}; sobrando no TS: {sorted(no_ts - no_python)}"
        )

    def test_uniao_nao_tem_codigo_inventado(self, fonte: str) -> None:
        inventados = _union_codigos(fonte) - {codigo.value for codigo in CodigoErro}
        assert not inventados, f"código no TS que não existe na API: {sorted(inventados)}"


def _campos(fonte: str, interface: str) -> set[str]:
    bloco = re.search(
        rf"^export interface {interface} \{{\n(.*?)^\}}", fonte, re.DOTALL | re.MULTILINE
    )
    assert bloco is not None, f"interface {interface} não encontrada no cliente TS"
    return set(re.findall(r"^  (\w+)\??:", bloco[1], re.MULTILINE))


@pytest.mark.parametrize("tabela", ["Ncm", "Nbs", "Cest", "Cfop"])
def test_tipos_das_tabelas_tem_os_campos_da_resposta(fonte: str, tabela: str) -> None:
    """Uma junção de ramos já apagou os tipos do CFOP sem nenhum teste acusar: cada campo da resposta está no SDK."""
    for interface in (f"Item{tabela}", f"Lista{tabela}"):
        modelo = getattr(tabelas, f"{interface}Out")
        assert _campos(fonte, interface) == set(modelo.model_fields)


def test_redacao_do_cfop_tem_os_campos_da_resposta(fonte: str) -> None:
    assert _campos(fonte, "RedacaoCfop") == set(tabelas.RedacaoCfopOut.model_fields)
    extras = set(tabelas.ProcedenciaCfop.model_fields) - set(tabelas.Procedencia.model_fields)
    bloco = fonte[fonte.index("export interface ListaCfop") :]
    assert extras and all(f"{campo}: string;" in bloco[: bloco.index("\n}\n")] for campo in extras)


#: Rota da API → (método do cliente, caminho literal usado no `.ts`).
#: Se a rota existe, o método tem de existir e apontar para o caminho certo.
ROTAS_COM_METODO = {
    **{
        rota: metodo
        for tabela in ("ncm", "nbs", "cest", "cfop")
        for rota, metodo in {
            f"/v1/tabelas/{tabela}": (f"buscar{tabela.title()}", f"/v1/tabelas/{tabela}?"),
            f"/v1/tabelas/{tabela}/{{codigo}}": (
                f"consultar{tabela.title()}",
                f"/v1/tabelas/{tabela}/${{encodeURIComponent(codigo)}}",
            ),
        }.items()
    },
    "/v1/nfe/gerar": ("gerarNfe", "/v1/nfe/gerar"),
    "/v1/nfe/emitir": ("emitirNfe", "/v1/nfe/emitir"),
    "/v1/nfe/status": ("statusNfe", "/v1/nfe/status"),
    "/v1/nfe/{chave}/situacao": (
        "consultarSituacaoNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/situacao",
    ),
    "/v1/nfe/{chave}/reconciliar": (
        "reconciliarNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/reconciliar",
    ),
    "/v1/nfe/recibos/{recibo}": (
        "consultarReciboNfe",
        "/v1/nfe/recibos/${encodeURIComponent(recibo)}",
    ),
    "/v1/nfe/{chave}/danfe": ("danfeNfe", "/v1/nfe/${encodeURIComponent(chave)}/danfe"),
    "/v1/nfe/documentos": ("listarDocumentos", "/v1/nfe/documentos"),
    "/v1/nfe/inutilizacao": ("inutilizarNumeracao", "/v1/nfe/inutilizacao"),
    "/v1/cadastro/credenciamento": ("ufsCredenciamento", "/v1/cadastro/credenciamento"),
    "/v1/erros": ("catalogoErros", "/v1/erros"),
    "/v1/erros/{codigo}": ("erro", "/v1/erros/${encodeURIComponent(codigo)}"),
    "/v1/cadastro/credenciamento/{uf}": (
        "roteiroCredenciamento",
        "/v1/cadastro/credenciamento/${encodeURIComponent(uf)}",
    ),
    "/v1/cadastro/nfse/cobertura": ("coberturaNfse", "/v1/cadastro/nfse/cobertura"),
    "/v1/cadastro/nfse/municipios": ("municipiosNfse", "/v1/cadastro/nfse/municipios"),
    "/v1/tributario/calcular": ("calcularTributo", "/v1/tributario/calcular"),
    "/v1/tributario/simular": ("simularDocumento", "/v1/tributario/simular"),
    "/v1/tributario/simples/previa": ("previaSimples", "/v1/tributario/simples/previa"),
    "/v1/tributario/simples/apuracao": ("apurarSimples", "/v1/tributario/simples/apuracao"),
    "/v1/tributario/regime/calcular": ("calcularPorRegime", "/v1/tributario/regime/calcular"),
    "/v1/tributario/devolucao/calcular": (
        "tributosDaDevolucao",
        "/v1/tributario/devolucao/calcular",
    ),
    "/v1/tributario/venda/calcular": ("tributosDaVenda", "/v1/tributario/venda/calcular"),
    "/v1/nfe/dfe/recebidos": ("recebidosDfe", "/v1/nfe/dfe/recebidos"),
    "/v1/nfe/dfe/controle": ("controleDfe", "/v1/nfe/dfe/controle"),
    "/v1/nfe/dfe/consultar": ("consultarDfe", "/v1/nfe/dfe/consultar"),
    "/v1/nfe/{chave}/manifestar": ("manifestar", "/v1/nfe/{chave}/manifestar"),
    "/v1/nfe/{chave}/manifestacoes": ("manifestacoes", "/v1/nfe/{chave}/manifestacoes"),
    "/v1/nfe/{chave}/eventos-rtc": (
        "eventoRtc",
        "/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc",
    ),
    "/v1/tributario/codigos/{grupo}": (
        "codigosFiscais",
        "/v1/tributario/codigos/${encodeURIComponent(grupo)}",
    ),
    "/v1/tributario/grupos": ("gruposFiscais", "/v1/tributario/grupos"),
    # NFS-e: substituição e reconciliação (o guia do Brizu usa as duas pelo SDK).
    "/v1/emissoes/{invoice_id}/substituicao": (
        "substituirEmissao",
        "/v1/emissoes/${encodeURIComponent(invoiceId)}/substituicao",
    ),
    "/v1/emissoes/{invoice_id}/reconciliar": (
        "reconciliarEmissao",
        "/v1/emissoes/${encodeURIComponent(invoiceId)}/reconciliar",
    ),
    "/v1/nfe/{chave}/cancelar": ("cancelarNfe", "/v1/nfe/${encodeURIComponent(chave)}/cancelar"),
    "/v1/nfe/{chave}/carta-correcao": (
        "cartaCorrecaoNfe",
        "/v1/nfe/${encodeURIComponent(chave)}/carta-correcao",
    ),
    # NFC-e (modelo 65) — passou a existir na F3 e o cliente ficou sem método até aqui.
    # DC-e (modelo 99).
    "/v1/dce": ("gerarDce", 'this.obterBruto("/v1/dce"'),
    "/v1/dce/emitir": ("emitirDce", "/v1/dce/emitir"),
    "/v1/dce/status": ("statusDce", "/v1/dce/status?"),
    "/v1/dce/{chave}": ("obterDce", "`/v1/dce/${encodeURIComponent(chave)}`"),
    "/v1/dce/{chave}/xml": ("xmlDce", "/v1/dce/${encodeURIComponent(chave)}/xml"),
    "/v1/dce/{chave}/dace": ("daceDce", "/v1/dce/${encodeURIComponent(chave)}/dace"),
    "/v1/dce/{chave}/consultar": ("consultarDce", "/v1/dce/${encodeURIComponent(chave)}/consultar"),
    "/v1/dce/{chave}/cancelar": ("cancelarDce", "/v1/dce/${encodeURIComponent(chave)}/cancelar"),
    "/v1/nfce/gerar": ("gerarNfce", "/v1/nfce/gerar"),
    "/v1/nfce/emitir": ("emitirNfce", "/v1/nfce/emitir"),
    "/v1/nfce/{chave}/situacao": (
        "consultarSituacaoNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/situacao",
    ),
    "/v1/nfce/{chave}/reconciliar": (
        "reconciliarNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/reconciliar",
    ),
    "/v1/nfce/{chave}/cancelamento": (
        "enfileirarCancelamentoNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/cancelamento",
    ),
    "/v1/nfce/epec/servicos": ("servicosEpecNfce", "/v1/nfce/epec/servicos"),
    "/v1/nfce/{chave}/cancelamento-substituicao": (
        "cancelarNfcePorSubstituicao",
        "/v1/nfce/${encodeURIComponent(chave)}/cancelamento-substituicao",
    ),
    "/v1/nfce/{chave}/cancelamento/preparar": (
        "prepararCancelamentoNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/cancelamento/preparar",
    ),
    "/v1/nfce/{chave}/cancelamento/simular": (
        "simularCancelamentoNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/cancelamento/simular",
    ),
    "/v1/nfce/{chave}/regularizacao": (
        "regularizarNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/regularizacao",
    ),
    "/v1/nfce/{chave}/regularizacao/simular": (
        "simularRegularizacaoNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/regularizacao/simular",
    ),
    "/v1/nfce/{chave}/recibo": (
        "enfileirarReciboNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/recibo",
    ),
    "/v1/nfce/{chave}/recibo/simular": (
        "simularReciboNfce",
        "/v1/nfce/${encodeURIComponent(chave)}/recibo/simular",
    ),
    # CT-e (57) e MDF-e (58) — mesma lacuna, famílias diferentes.
    "/v1/transportes/cte/emitir": ("emitirCte", "/v1/transportes/cte/emitir"),
    "/v1/transportes/mdfe/emitir": ("emitirMdfe", "/v1/transportes/mdfe/emitir"),
    "/v1/transportes/cte-simplificado": (
        "gerarCteSimplificado",
        "/v1/transportes/cte-simplificado",
    ),
    "/v1/transportes/cte-simplificado/emitir": (
        "emitirCteSimplificado",
        "/v1/transportes/cte-simplificado/emitir",
    ),
    "/v1/transportes/cte-os": ("gerarCteOs", "/v1/transportes/cte-os"),
    "/v1/transportes/cte-os/emitir": ("emitirCteOs", "/v1/transportes/cte-os/emitir"),
    "/v1/transportes/cte-os/{chave}": (
        "obterCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}",
    ),
    "/v1/transportes/cte-os/{chave}/xml": (
        "xmlCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/xml",
    ),
    "/v1/transportes/cte-os/{chave}/cancelar": (
        "cancelarCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/carta-correcao": (
        "cartaCorrecaoCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/carta-correcao",
    ),
    "/v1/transportes/cte/{chave}/cancelar": (
        "cancelarCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/cancelar",
    ),
    "/v1/transportes/cte/{chave}/carta-correcao": (
        "cartaCorrecaoCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/carta-correcao",
    ),
    "/v1/transportes/cte/{chave}/registro-multimodal": (
        "registroMultimodalCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/registro-multimodal",
    ),
    "/v1/transportes/cte/{chave}/comprovante-entrega": (
        "comprovanteEntregaCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega",
    ),
    "/v1/transportes/cte/{chave}/comprovante-entrega/cancelar": (
        "cancelarComprovanteEntregaCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega/cancelar",
    ),
    "/v1/transportes/cte/{chave}/insucesso-entrega": (
        "insucessoEntregaCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega",
    ),
    "/v1/transportes/cte/{chave}/insucesso-entrega/cancelar": (
        "cancelarInsucessoEntregaCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/gtv": (
        "gtvCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/gtv",
    ),
    "/v1/transportes/cte/{chave}/desacordo": (
        "desacordoCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo",
    ),
    "/v1/transportes/cte/{chave}/desacordo/cancelar": (
        "cancelarDesacordoCte",
        "/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/desacordo": (
        "desacordoCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo",
    ),
    "/v1/transportes/cte-os/{chave}/desacordo/cancelar": (
        "cancelarDesacordoCteOs",
        "/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo/cancelar",
    ),
    "/v1/transportes/mdfe/{chave}/pagamento-operacao": (
        "pagamentoOperacaoMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/pagamento-operacao",
    ),
    "/v1/transportes/mdfe/{chave}/alteracao-pagamento": (
        "alteracaoPagamentoMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/alteracao-pagamento",
    ),
    "/v1/transportes/mdfe/{chave}/confirmacao-servico": (
        "confirmacaoServicoMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/confirmacao-servico",
    ),
    "/v1/transportes/mdfe/{chave}/cancelar": (
        "cancelarMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/cancelar",
    ),
    "/v1/transportes/mdfe/{chave}/encerrar": (
        "encerrarMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/encerrar",
    ),
    "/v1/transportes/mdfe/{chave}/condutores": (
        "incluirCondutorMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/condutores",
    ),
    "/v1/transportes/mdfe/{chave}/dfe": (
        "incluirDfeMdfe",
        "/v1/transportes/mdfe/${encodeURIComponent(chave)}/dfe",
    ),
    "/v1/transportes/status": ("statusTransporte", "/v1/transportes/status"),
    "/v1/transportes/mdfe/nao-encerrados": (
        "naoEncerradosMdfe",
        "/v1/transportes/mdfe/nao-encerrados",
    ),
    "/v1/transportes/mdfe/distribuicao/consultar": (
        "consultarDistribuicaoMdfe",
        "/v1/transportes/mdfe/distribuicao/consultar",
    ),
    "/v1/transportes/mdfe/distribuicao/recebidos": (
        "recebidosDistribuicaoMdfe",
        "/v1/transportes/mdfe/distribuicao/recebidos",
    ),
    "/v1/transportes/mdfe/distribuicao/controle": (
        "controleDistribuicaoMdfe",
        "/v1/transportes/mdfe/distribuicao/controle",
    ),
    "/v1/transportes/consulta": (
        "consultarTransporte",
        "/v1/transportes/consulta",
    ),
    "/v1/me/aliquotas-ibscbs/{ano}": (
        "definirAliquotaIbsCbs",
        "/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}",
    ),
    "/v1/transportes/cte": ("gerarCte", "/v1/transportes/cte"),
    "/v1/transportes/mdfe": ("gerarMdfe", "/v1/transportes/mdfe"),
    "/v2/recebidos": ("recebidos", "/v2/recebidos${sufixo}"),
    "/v2/recebidos/sincronizar": ("sincronizarRecebidos", "/v2/recebidos/sincronizar"),
    "/v2/recebidos/configurar": ("configurarRecebidos", "/v2/recebidos/configurar"),
    "/v2/recebidos/controle": ("controleRecebidos", "/v2/recebidos/controle${sufixo}"),
    "/v2/recebidos/{chave}": ("recebido", "/v2/recebidos/${encodeURIComponent(chave)}${sufixo}"),
    "/v2/recebidos/{chave}/xml": (
        "xmlRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/xml",
    ),
    "/v2/recebidos/{chave}/pdf": (
        "pdfRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/pdf",
    ),
    "/v2/recebidos/{chave}/manifestacao": (
        "manifestarRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/manifestacao",
    ),
    "/v2/recebidos/{chave}/eventos": (
        "pedirEventoRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/eventos${sufixo}",
    ),
    "/v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar": (
        "reconsultarEventoRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar",
    ),
    "/v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml": (
        "xmlEventoRecebido",
        "/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(tipo)}/${sequencia}/xml",
    ),
    "/v2/vendas": ("registrarVenda", "/v2/vendas"),
    "/v2/{modelo}/documentos": (
        "emitirV2",
        "/v2/${modelo}/documentos`",
    ),
    "/v2/{modelo}/documentos/{referencia}": (
        "documentoV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}`",
    ),
    "/v2/{modelo}/documentos/{referencia}/reconsultar": (
        "reconsultarV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/reconsultar",
    ),
    "/v2/{modelo}/documentos/{referencia}/xml": (
        "xmlV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/xml",
    ),
    "/v2/{modelo}/documentos/{referencia}/pdf": (
        "pdfV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/pdf",
    ),
    "/v2/{modelo}/documentos/{referencia}/eventos": (
        "pedirEventoV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos`",
    ),
    "/v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar": (
        "reconsultarEventoV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar",
    ),
    "/v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": (
        "xmlEventoV2",
        "/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${sequencia}/xml",
    ),
    "/v2/vendas/{referencia}": ("venda", "/v2/vendas/${encodeURIComponent(referencia)}"),
    "/v2/vendas/{referencia}/pagamento-confirmado": (
        "confirmarPagamento",
        "/v2/vendas/${encodeURIComponent(referencia)}/pagamento-confirmado",
    ),
    "/v2/preflight": ("preflight", "/v2/preflight?"),
    # Integra Contador (ADR 0042).
    "/v1/me/integra-contador/credencial": (
        "gravarCredencialIntegra",
        "/v1/me/integra-contador/credencial",
    ),
    "/v1/integra-contador/pgdasd/declaracoes": (
        "declararPgdasd",
        "/v1/integra-contador/pgdasd/declaracoes",
    ),
    "/v1/integra-contador/pgdasd/declaracoes/ultima": (
        "ultimaDeclaracaoPgdasd",
        "/v1/integra-contador/pgdasd/declaracoes/ultima?",
    ),
    "/v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}": (
        "declaracaoPgdasd",
        "/v1/integra-contador/pgdasd/declaracoes/${encodeURIComponent(numero_declaracao)}?",
    ),
    "/v1/integra-contador/pgdasd/das/{numero_das}/extrato": (
        "extratoDasPgdasd",
        "/v1/integra-contador/pgdasd/das/${encodeURIComponent(numero_das)}/extrato?",
    ),
    "/v1/integra-contador/pgdasd/declaracoes/calculo": (
        "calcularDeclaracaoPgdasd",
        "/v1/integra-contador/pgdasd/declaracoes/calculo",
    ),
    "/v1/integra-contador/pgdasd/das": ("gerarDasPgdasd", "/v1/integra-contador/pgdasd/das"),
    "/v1/integra-contador/operacoes/{operacao_id}": (
        "operacaoIntegra",
        "/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}",
    ),
    "/v1/integra-contador/operacoes/{operacao_id}/reconciliar": (
        "reconciliarOperacaoIntegra",
        "/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}/reconciliar",
    ),
    "/v1/me/integra-contador/limites": ("gravarLimitesIntegra", "/v1/me/integra-contador/limites"),
    "/v1/integra-contador/consumo": ("consumoIntegra", "/v1/integra-contador/consumo"),
    "/v1/integra-contador/procuradores/termo": (
        "enviarTermoProcuradorIntegra",
        "/v1/integra-contador/procuradores/termo",
    ),
    "/v1/integra-contador/consultas": ("consultarIntegra", "/v1/integra-contador/consultas"),
    "/v1/integra-contador/emissoes": ("emitirIntegra", "/v1/integra-contador/emissoes"),
    "/v1/integra-contador/transmissoes": (
        "transmitirIntegra",
        "/v1/integra-contador/transmissoes",
    ),
    "/v1/exportacoes": ("solicitarExportacao", "/v1/exportacoes"),
    "/v1/exportacoes/{exportacao_id}": (
        "exportacao",
        "/v1/exportacoes/${encodeURIComponent(exportacaoId)}",
    ),
    "/v1/exportacoes/{exportacao_id}/arquivo": (
        "baixarExportacao",
        "/v1/exportacoes/${encodeURIComponent(exportacaoId)}/arquivo",
    ),
    "/v2/{modelo}/importacoes": ("enviarImportacao", "/v2/${modelo}/importacoes`"),
    "/v2/{modelo}/importacoes/{importacao_id}": (
        "importacao",
        "/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}`",
    ),
    "/v2/{modelo}/importacoes/{importacao_id}/linhas": (
        "linhasDaImportacao",
        "/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/linhas",
    ),
    "/v2/{modelo}/importacoes/{importacao_id}/confirmar": (
        "confirmarImportacao",
        "/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/confirmar",
    ),
    "/v2/{modelo}/importacoes/{importacao_id}/cancelar": (
        "cancelarImportacao",
        "/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/cancelar",
    ),
    "/v2/{modelo}/importacoes/{importacao_id}/recusadas": (
        "baixarRecusadas",
        "/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/recusadas",
    ),
}

#: Famílias cujas rotas o cliente tipado precisa cobrir. NF-e era a única verificada.
FAMILIAS = (
    "/v1/nfe/",
    "/v1/nfce/",
    "/v1/dce",
    "/v1/transportes/",
    "/v2/recebidos",
    "/v1/exportacoes",
    "/v2/{modelo}/importacoes",
)


def _metodo(fonte: str, nome: str) -> tuple[str, str]:
    """Assinatura (parâmetros e retorno) e corpo do método do cliente."""
    achado = re.search(
        rf"\n  (?:async )?{nome}\(([^{{]*?)\): (Promise<[^{{]+>) \{{\n(.*?)\n  \}}\n",
        fonte,
        re.DOTALL,
    )
    assert achado is not None, f"{nome}() não encontrado no cliente TS"
    return f"({achado.group(1)}): {achado.group(2)}", achado.group(3)


class TestRotas:
    def test_todas_as_rotas_das_familias_cobertas_tem_metodo(self, fonte: str) -> None:
        from app.main import criar_app

        caminhos = criar_app().openapi()["paths"]
        rotas = {c for c in caminhos if c.startswith(FAMILIAS)}
        faltando = rotas - set(ROTAS_COM_METODO)
        assert not faltando, f"rotas sem método no cliente TS: {sorted(faltando)}"

    def test_cada_metodo_mapeado_existe_e_aponta_para_a_rota(self, fonte: str) -> None:
        for rota, (metodo, caminho) in ROTAS_COM_METODO.items():
            assert f"{metodo}(" in fonte, f"{rota} deveria ter método {metodo}() no cliente TS"
            assert caminho in fonte, f"{metodo}() não referencia o caminho de {rota}"

    def test_carta_correcao_de_transporte_manda_objetos_correcao_in(self, fonte: str) -> None:
        """`cartaCorrecaoCte` mandava `string[]`; a rota valida `CorrecaoIn` (objeto) e recusava com 422."""
        from app.main import criar_app

        esquemas = criar_app().openapi()["components"]["schemas"]
        interface = re.search(r"export interface CorrecaoTransporte \{(.*?)\}", fonte, re.DOTALL)
        assert interface is not None
        campos = set(re.findall(r"^\s*(\w+)\??:", interface.group(1), re.MULTILINE))
        assert campos == set(esquemas["CorrecaoIn"]["properties"])
        for metodo in ("cartaCorrecaoCte", "cartaCorrecaoCteOs"):
            assinatura = re.search(rf"\n\s+{metodo}\(([^)]*)\)", fonte)
            assert assinatura is not None, metodo
            assert "correcoes: CorrecaoTransporte[]" in assinatura.group(1), metodo

    def test_metodo_de_emissao_exige_idempotency_key(self, fonte: str) -> None:
        """Repetir a mesma chave é o único retry seguro de emissão: o contrato tem de deixar isso óbvio."""
        for metodo in (
            "emitirNfe",
            "declararPgdasd",
            "gerarDasPgdasd",
            "transmitirIntegra",
            "emitirIntegra",
        ):
            bloco = re.search(rf"{metodo}\(([^)]*)\)", fonte)
            assert bloco is not None, metodo
            assert "idempotencyKey" in bloco.group(1), metodo

    def test_emissao_da_dce_exige_e_envia_a_idempotency_key(self, fonte: str) -> None:
        """`POST /v1/dce/emitir` recusa (422) sem o cabeçalho: o parâmetro é obrigatório e vai na chamada."""
        assinatura, corpo = _metodo(fonte, "emitirDce")
        assert "idempotencyKey: string" in assinatura
        assert '"Idempotency-Key": idempotencyKey' in corpo

    @pytest.mark.parametrize(
        ("metodo", "verbo", "retorno"),
        [
            ("gerarDce", "POST", "Promise<string>"),
            ("emitirDce", "POST", "Promise<DCeOut>"),
            ("statusDce", "GET", "Promise<StatusDCe>"),
            ("obterDce", "GET", "Promise<DCeOut>"),
            ("xmlDce", "GET", "Promise<string>"),
            ("daceDce", "GET", "Promise<ArrayBuffer>"),
            ("consultarDce", "POST", "Promise<DCeOut>"),
            ("cancelarDce", "POST", "Promise<EventoDCe>"),
        ],
    )
    def test_chamadas_da_dce_usam_o_verbo_e_o_retorno_da_rota(
        self, fonte: str, metodo: str, verbo: str, retorno: str
    ) -> None:
        from app.main import criar_app

        rota = next(r for r, (nome, _) in ROTAS_COM_METODO.items() if nome == metodo)
        assert verbo.lower() in criar_app().openapi()["paths"][rota]
        assinatura, corpo = _metodo(fonte, metodo)
        assert assinatura.endswith(retorno), assinatura
        assert ('method: "POST"' in corpo) is (verbo == "POST"), corpo

    @pytest.mark.parametrize(
        ("interface", "esquema"),
        [("DCeOut", "DCeOut"), ("EventoDCe", "EventoDCeOut"), ("StatusDCe", "StatusDCeOut")],
    )
    def test_respostas_da_dce_tem_os_campos_do_contrato(
        self, fonte: str, interface: str, esquema: str
    ) -> None:
        from app.main import criar_app

        bloco = re.search(rf"export interface {interface} \{{(.*?)\n\}}", fonte, re.DOTALL)
        assert bloco is not None, interface
        campos = set(re.findall(r"^  (\w+)\??:", bloco.group(1), re.MULTILINE))
        contrato = criar_app().openapi()["components"]["schemas"][esquema]
        assert campos == set(contrato["properties"])

    def test_cancelamento_da_dce_manda_o_corpo_da_rota(self, fonte: str) -> None:
        from app.main import criar_app

        esquema = criar_app().openapi()["components"]["schemas"]["CancelamentoDCeIn"]
        assert set(esquema["properties"]) == {"justificativa"}
        assert "JSON.stringify({ justificativa })" in _metodo(fonte, "cancelarDce")[1]

    def test_docstring_de_gerar_nao_finge_transmitir(self, fonte: str) -> None:
        """A docstring já disse "não há rota de transmissão" depois da F1 — mentira em contrato."""
        assert "Não há rota de transmissão" not in fonte
        assert "emitirNfe" in fonte
