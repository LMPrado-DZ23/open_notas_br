"""Cobertura de rotas no cliente Python (`notasbr.Cliente`).

O guarda do TypeScript cobria só `/v1/nfe` e por isso NFC-e e transportes passaram sem método.
Este é o equivalente para o cliente Python, com a mesma lista de famílias — se uma rota pública
dessas famílias existir no contrato, precisa existir método aqui.
"""

from __future__ import annotations

import inspect
from pathlib import Path

from app.main import criar_app

from notasbr import Cliente

RAIZ = Path(__file__).resolve().parent.parent
FONTE = RAIZ / "src" / "notasbr" / "cliente.py"

FAMILIAS = (
    "/v1/nfe/",
    "/v1/nfce/",
    "/v1/nf3e/",
    "/v1/dce",
    "/v1/transportes/",
    "/v1/integra-contador/",
    "/v1/me/integra-contador/",
)

#: Rota do contrato → (método do cliente, trecho literal do caminho no código).
ROTAS_COM_METODO = {
    "/v1/nfe/gerar": ("gerar_nfe", "/v1/nfe/gerar"),
    "/v1/nfe/emitir": ("emitir_nfe", "/v1/nfe/emitir"),
    "/v1/nfe/status": ("status_nfe", "/v1/nfe/status"),
    "/v1/nfe/{chave}/situacao": ("situacao_nfe", "/v1/nfe/{chave}/situacao"),
    "/v1/nfe/{chave}/reconciliar": ("reconciliar_nfe", "/v1/nfe/{chave}/reconciliar"),
    "/v1/nfe/recibos/{recibo}": ("consultar_recibo", "/v1/nfe/recibos/{recibo}"),
    "/v1/nfe/{chave}/danfe": ("danfe_nfe", "/v1/nfe/{chave}/danfe"),
    "/v1/nfe/documentos": ("listar_documentos", "/v1/nfe/documentos"),
    "/v1/nfe/inutilizacao": ("inutilizar_numeracao", "/v1/nfe/inutilizacao"),
    "/v1/nfe/{chave}/cancelar": ("cancelar_nfe", "/v1/nfe/{chave}/cancelar"),
    "/v1/nfe/{chave}/carta-correcao": (
        "carta_correcao_nfe",
        "/v1/nfe/{chave}/carta-correcao",
    ),
    "/v1/nfe/dfe/consultar": ("consultar_dfe", "/v1/nfe/dfe/consultar"),
    "/v1/nfe/dfe/controle": ("controle_dfe", "/v1/nfe/dfe/controle"),
    "/v1/nfe/dfe/recebidos": ("recebidos_dfe", "/v1/nfe/dfe/recebidos"),
    "/v1/nfe/{chave}/manifestar": ("manifestar", "/v1/nfe/{chave}/manifestar"),
    "/v1/nfe/{chave}/manifestacoes": ("manifestacoes", "/v1/nfe/{chave}/manifestacoes"),
    "/v1/nfe/{chave}/eventos-rtc": ("evento_rtc", "/v1/nfe/{chave}/eventos-rtc"),
    "/v1/nf3e/emitir": ("emitir_nf3e", "/v1/nf3e/emitir"),
    "/v1/nf3e/{chave}": ("obter_nf3e", "/v1/nf3e/{chave}"),
    "/v1/nf3e/{chave}/xml": ("xml_nf3e", "/v1/nf3e/{chave}/xml"),
    "/v1/nf3e/{chave}/pdf": ("danf3e", "/v1/nf3e/{chave}/pdf"),
    "/v1/nf3e/{chave}/consultar": ("consultar_nf3e", "/v1/nf3e/{chave}/consultar"),
    "/v1/nf3e/{chave}/cancelar": ("cancelar_nf3e", "/v1/nf3e/{chave}/cancelar"),
    "/v1/dce": ("gerar_dce", "/v1/dce"),
    "/v1/dce/emitir": ("emitir_dce", "/v1/dce/emitir"),
    "/v1/dce/status": ("status_dce", "/v1/dce/status"),
    "/v1/dce/{chave}": ("obter_dce", "/v1/dce/{chave}"),
    "/v1/dce/{chave}/xml": ("xml_dce", "/v1/dce/{chave}/xml"),
    "/v1/dce/{chave}/dace": ("dace", "/v1/dce/{chave}/dace"),
    "/v1/dce/{chave}/consultar": ("consultar_dce", "/v1/dce/{chave}/consultar"),
    "/v1/dce/{chave}/cancelar": ("cancelar_dce", "/v1/dce/{chave}/cancelar"),
    "/v1/nfce/gerar": ("gerar_nfce", "/v1/nfce/gerar"),
    "/v1/nfce/emitir": ("emitir_nfce", "/v1/nfce/emitir"),
    "/v1/nfce/{chave}/situacao": ("situacao_nfce", "/v1/nfce/{chave}/situacao"),
    "/v1/nfce/{chave}/reconciliar": ("reconciliar_nfce", "/v1/nfce/{chave}/reconciliar"),
    "/v1/nfce/{chave}/cancelamento": (
        "enfileirar_cancelamento_nfce",
        "/v1/nfce/{chave}/cancelamento",
    ),
    "/v1/nfce/epec/servicos": ("servicos_epec_nfce", "/v1/nfce/epec/servicos"),
    "/v1/nfce/{chave}/cancelamento-substituicao": (
        "cancelar_nfce_por_substituicao",
        "/v1/nfce/{chave}/cancelamento-substituicao",
    ),
    "/v1/nfce/{chave}/cancelamento/preparar": (
        "preparar_cancelamento_nfce",
        "/v1/nfce/{chave}/cancelamento/preparar",
    ),
    "/v1/nfce/{chave}/cancelamento/simular": (
        "simular_cancelamento_nfce",
        "/v1/nfce/{chave}/cancelamento/simular",
    ),
    "/v1/nfce/{chave}/regularizacao": (
        "regularizar_nfce",
        "/v1/nfce/{chave}/regularizacao",
    ),
    "/v1/nfce/{chave}/regularizacao/simular": (
        "simular_regularizacao_nfce",
        "/v1/nfce/{chave}/regularizacao/simular",
    ),
    "/v1/nfce/{chave}/recibo": (
        "enfileirar_recibo_nfce",
        "/v1/nfce/{chave}/recibo",
    ),
    "/v1/nfce/{chave}/recibo/simular": (
        "simular_recibo_nfce",
        "/v1/nfce/{chave}/recibo/simular",
    ),
    "/v1/transportes/consulta": (
        "consultar_transporte",
        "/v1/transportes/consulta",
    ),
    "/v1/transportes/cte": ("gerar_cte", "/v1/transportes/cte"),
    "/v1/transportes/mdfe": ("gerar_mdfe", "/v1/transportes/mdfe"),
    "/v1/transportes/cte/emitir": ("emitir_cte", "/v1/transportes/cte/emitir"),
    "/v1/transportes/mdfe/emitir": ("emitir_mdfe", "/v1/transportes/mdfe/emitir"),
    "/v1/transportes/cte-simplificado": (
        "gerar_cte_simplificado",
        "/v1/transportes/cte-simplificado",
    ),
    "/v1/transportes/cte-simplificado/emitir": (
        "emitir_cte_simplificado",
        "/v1/transportes/cte-simplificado/emitir",
    ),
    "/v1/transportes/cte-os": ("gerar_cteos", "/v1/transportes/cte-os"),
    "/v1/transportes/cte-os/emitir": ("emitir_cteos", "/v1/transportes/cte-os/emitir"),
    "/v1/transportes/cte-os/{chave}": ("obter_cteos", "/v1/transportes/cte-os/{chave}"),
    "/v1/transportes/cte-os/{chave}/xml": ("xml_cteos", "/v1/transportes/cte-os/{chave}/xml"),
    "/v1/transportes/cte-os/{chave}/cancelar": (
        "cancelar_cteos",
        "/v1/transportes/cte-os/{chave}/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/carta-correcao": (
        "carta_correcao_cteos",
        "/v1/transportes/cte-os/{chave}/carta-correcao",
    ),
    "/v1/transportes/cte/{chave}/cancelar": (
        "cancelar_cte",
        "/v1/transportes/cte/{chave}/cancelar",
    ),
    "/v1/transportes/cte/{chave}/carta-correcao": (
        "carta_correcao_cte",
        "/v1/transportes/cte/{chave}/carta-correcao",
    ),
    "/v1/transportes/cte/{chave}/registro-multimodal": (
        "registro_multimodal_cte",
        "/v1/transportes/cte/{chave}/registro-multimodal",
    ),
    "/v1/transportes/cte/{chave}/comprovante-entrega": (
        "comprovante_entrega_cte",
        "/v1/transportes/cte/{chave}/comprovante-entrega",
    ),
    "/v1/transportes/cte/{chave}/comprovante-entrega/cancelar": (
        "cancelar_comprovante_entrega_cte",
        "/v1/transportes/cte/{chave}/comprovante-entrega/cancelar",
    ),
    "/v1/transportes/cte/{chave}/insucesso-entrega": (
        "insucesso_entrega_cte",
        "/v1/transportes/cte/{chave}/insucesso-entrega",
    ),
    "/v1/transportes/cte/{chave}/insucesso-entrega/cancelar": (
        "cancelar_insucesso_entrega_cte",
        "/v1/transportes/cte/{chave}/insucesso-entrega/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/gtv": (
        "gtv_cteos",
        "/v1/transportes/cte-os/{chave}/gtv",
    ),
    "/v1/transportes/cte/{chave}/desacordo": (
        "desacordo_cte",
        "/v1/transportes/cte/{chave}/desacordo",
    ),
    "/v1/transportes/cte/{chave}/desacordo/cancelar": (
        "cancelar_desacordo_cte",
        "/v1/transportes/cte/{chave}/desacordo/cancelar",
    ),
    "/v1/transportes/cte-os/{chave}/desacordo": (
        "desacordo_cteos",
        "/v1/transportes/cte-os/{chave}/desacordo",
    ),
    "/v1/transportes/cte-os/{chave}/desacordo/cancelar": (
        "cancelar_desacordo_cteos",
        "/v1/transportes/cte-os/{chave}/desacordo/cancelar",
    ),
    "/v1/transportes/mdfe/{chave}/pagamento-operacao": (
        "pagamento_operacao_mdfe",
        "/v1/transportes/mdfe/{chave}/pagamento-operacao",
    ),
    "/v1/transportes/mdfe/{chave}/alteracao-pagamento": (
        "alteracao_pagamento_mdfe",
        "/v1/transportes/mdfe/{chave}/alteracao-pagamento",
    ),
    "/v1/transportes/mdfe/{chave}/confirmacao-servico": (
        "confirmacao_servico_mdfe",
        "/v1/transportes/mdfe/{chave}/confirmacao-servico",
    ),
    "/v1/transportes/mdfe/{chave}/cancelar": (
        "cancelar_mdfe",
        "/v1/transportes/mdfe/{chave}/cancelar",
    ),
    "/v1/transportes/mdfe/{chave}/encerrar": (
        "encerrar_mdfe",
        "/v1/transportes/mdfe/{chave}/encerrar",
    ),
    "/v1/transportes/mdfe/{chave}/condutores": (
        "incluir_condutor_mdfe",
        "/v1/transportes/mdfe/{chave}/condutores",
    ),
    "/v1/transportes/mdfe/{chave}/dfe": (
        "incluir_dfe_mdfe",
        "/v1/transportes/mdfe/{chave}/dfe",
    ),
    "/v1/transportes/status": ("status_transporte", "/v1/transportes/status"),
    "/v1/transportes/mdfe/nao-encerrados": (
        "nao_encerrados_mdfe",
        "/v1/transportes/mdfe/nao-encerrados",
    ),
    "/v1/transportes/mdfe/distribuicao/consultar": (
        "consultar_distribuicao_mdfe",
        "/v1/transportes/mdfe/distribuicao/consultar",
    ),
    "/v1/transportes/mdfe/distribuicao/recebidos": (
        "recebidos_distribuicao_mdfe",
        "/v1/transportes/mdfe/distribuicao/recebidos",
    ),
    "/v1/transportes/mdfe/distribuicao/controle": (
        "controle_distribuicao_mdfe",
        "/v1/transportes/mdfe/distribuicao/controle",
    ),
    # Integra Contador (ADR 0042).
    "/v1/me/integra-contador/credencial": (
        "gravar_credencial_integra",
        "/v1/me/integra-contador/credencial",
    ),
    "/v1/integra-contador/pgdasd/declaracoes": (
        "declarar_pgdasd",
        "/v1/integra-contador/pgdasd/declaracoes",
    ),
    "/v1/integra-contador/pgdasd/declaracoes/ultima": (
        "ultima_declaracao_pgdasd",
        '"declaracoes/ultima"',
    ),
    "/v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}": (
        "declaracao_pgdasd",
        'f"declaracoes/{numero_declaracao}"',
    ),
    "/v1/integra-contador/pgdasd/das/{numero_das}/extrato": (
        "extrato_das_pgdasd",
        'f"das/{numero_das}/extrato"',
    ),
    "/v1/integra-contador/pgdasd/declaracoes/calculo": (
        "calcular_declaracao_pgdasd",
        "/v1/integra-contador/pgdasd/declaracoes/calculo",
    ),
    "/v1/integra-contador/pgdasd/das": ("gerar_das_pgdasd", "/v1/integra-contador/pgdasd/das"),
    "/v1/integra-contador/operacoes/{operacao_id}": (
        "operacao_integra",
        "/v1/integra-contador/operacoes/{operacao_id}",
    ),
    "/v1/integra-contador/operacoes/{operacao_id}/reconciliar": (
        "reconciliar_operacao_integra",
        "/v1/integra-contador/operacoes/{operacao_id}/reconciliar",
    ),
    "/v1/me/integra-contador/limites": (
        "gravar_limites_integra",
        "/v1/me/integra-contador/limites",
    ),
    "/v1/integra-contador/consumo": ("consumo_integra", "/v1/integra-contador/consumo"),
    "/v1/integra-contador/procuradores/termo": (
        "enviar_termo_procurador_integra",
        "/v1/integra-contador/procuradores/termo",
    ),
    "/v1/integra-contador/consultas": ("consultar_integra", "/v1/integra-contador/consultas"),
    "/v1/integra-contador/emissoes": ("emitir_integra", "/v1/integra-contador/emissoes"),
    "/v1/integra-contador/transmissoes": (
        "transmitir_integra",
        "/v1/integra-contador/transmissoes",
    ),
}


def _fonte() -> str:
    return FONTE.read_text(encoding="utf-8")


def test_todas_as_rotas_das_familias_tem_metodo() -> None:
    caminhos = criar_app().openapi()["paths"]
    rotas = {c for c in caminhos if c.startswith(FAMILIAS)}
    faltando = rotas - set(ROTAS_COM_METODO)
    assert not faltando, f"rotas sem método no cliente Python: {sorted(faltando)}"


def test_cada_metodo_mapeado_existe_e_aponta_para_a_rota() -> None:
    fonte = _fonte()
    for rota, (metodo, trecho) in ROTAS_COM_METODO.items():
        assert hasattr(Cliente, metodo), f"{rota} deveria ter método {metodo}()"
        assert trecho in fonte, f"{metodo}() não referencia o caminho de {rota}"


def test_intencao_tem_leitura_alem_da_escrita() -> None:
    """POST e GET compartilham a rota: o mapa garante um dos dois; a leitura precisa existir também."""
    assert hasattr(Cliente, "consultar_cancelamento_nfce")
    assert hasattr(Cliente, "consultar_regularizacao_nfce")


def test_emissao_nfce_exige_idempotency_key() -> None:
    assinatura = inspect.signature(Cliente.emitir_nfce)
    assert "idempotency_key" in assinatura.parameters


def test_simulacao_nao_promete_autorizacao() -> None:
    """Docstring não pode afirmar cancelamento/regularização fiscal: é simulação local."""
    for metodo in (Cliente.simular_cancelamento_nfce, Cliente.simular_regularizacao_nfce):
        doc = (metodo.__doc__ or "").lower()
        assert "sintétic" in doc or "simula" in doc
