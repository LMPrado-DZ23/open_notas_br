"""Gera alerts.test.yml com as annotations reais de alerts.yml.

Motivo: `promtool test rules` compara annotations exatamente. Escrever à mão duplicava 7 textos e
divergia na primeira edição. Gerar a partir da fonte mantém o teste colado na regra.
"""

from pathlib import Path

import yaml

raiz = Path("ops/observability")
regras = yaml.safe_load((raiz / "alerts.yml").read_text(encoding="utf-8"))
anotacoes = {r["alert"]: r.get("annotations", {}) for g in regras["groups"] for r in g["rules"]}


def alerta(nome: str, **labels) -> dict:
    base = {
        "severity": "critical"
        if nome in {"WorkerParado", "TaxaDeErro5xxAlta", "CircuitoDoAutorizadorAberto"}
        else "warning"
    }
    base.update(labels)
    return {
        "exp_labels": base,
        "exp_annotations": anotacoes[nome],
    }


def caso(series: list[tuple[str, str]], eval_time: str, nome: str, esperados: list[dict], **labels):
    return {
        "interval": "1m",
        "input_series": [{"series": s, "values": v} for s, v in series],
        "alert_rule_test": [
            {
                "eval_time": eval_time,
                "alertname": nome,
                "exp_alerts": [
                    {
                        "exp_labels": {"severity": e["severity"], **e.get("extra", {})},
                        "exp_annotations": anotacoes[nome],
                    }
                    for e in esperados
                ],
            }
        ],
    }


testes = []

# WorkerParado
testes.append(
    caso(
        [("opennotas_worker_batimento", "0x10")],
        "6m",
        "WorkerParado",
        [{"severity": "critical", "extra": {"componente": "worker"}}],
    )
)
testes.append(
    caso(
        [("opennotas_worker_batimento", "1x10")],
        "10m",
        "WorkerParado",
        [],
    )
)

# TaxaDeErro5xxAlta
testes.append(
    caso(
        [
            (
                'opennotas_http_requisicoes_total{metodo="POST",rota="/v1/emissoes",status="500"}',
                "0+10x10",
            ),
            (
                'opennotas_http_requisicoes_total{metodo="POST",rota="/v1/emissoes",status="201"}',
                "0+90x10",
            ),
        ],
        "8m",
        "TaxaDeErro5xxAlta",
        [{"severity": "critical", "extra": {"componente": "api"}}],
    )
)
testes.append(
    caso(
        [
            (
                'opennotas_http_requisicoes_total{metodo="POST",rota="/v1/emissoes",status="500"}',
                "0+1x10",
            ),
            (
                'opennotas_http_requisicoes_total{metodo="POST",rota="/v1/emissoes",status="201"}',
                "0+999x10",
            ),
        ],
        "8m",
        "TaxaDeErro5xxAlta",
        [],
    )
)

# FilaMortaComItens
testes.append(
    caso(
        [('opennotas_dlq_itens{status="pendente"}', "3x25")],
        "16m",
        "FilaMortaComItens",
        [{"severity": "warning", "extra": {"componente": "worker"}}],
    )
)
testes.append(
    caso(
        [('opennotas_dlq_itens{status="pendente"}', "0x25")],
        "16m",
        "FilaMortaComItens",
        [],
    )
)

# EmissaoPendenteAcumulando
testes.append(
    caso(
        [("opennotas_emissao_pendentes", "25x15")],
        "11m",
        "EmissaoPendenteAcumulando",
        [{"severity": "warning", "extra": {"componente": "emissao"}}],
    )
)

# CircuitoDoAutorizadorAberto
testes.append(
    caso(
        [('opennotas_circuito_estado{circuito="sefinnacional/autorizacao"}', "2x5")],
        "2m",
        "CircuitoDoAutorizadorAberto",
        [
            {
                "severity": "critical",
                "extra": {"componente": "sefin", "circuito": "sefinnacional/autorizacao"},
            }
        ],
    )
)

# EmpresaSemAutorizador
testes.append(
    caso(
        [('opennotas_circuito_empresas_paradas{circuito="sefaz:GO:producao:55:status"}', "1x15")],
        "11m",
        "EmpresaSemAutorizador",
        [
            {
                "severity": "warning",
                "extra": {"componente": "sefin", "circuito": "sefaz:GO:producao:55:status"},
            }
        ],
    )
)

# EmissaoSemNenhumaAutorizada
testes.append(
    caso(
        [
            (
                'opennotas_emissao_total{autorizador="sefinnacional",resultado="rejeitada"}',
                "0+10x20",
            ),
            ('opennotas_emissao_total{autorizador="sefinnacional",resultado="autorizada"}', "0x20"),
        ],
        "16m",
        "EmissaoSemNenhumaAutorizada",
        [{"severity": "warning", "extra": {"componente": "emissao"}}],
    )
)
testes.append(
    caso(
        [
            (
                'opennotas_emissao_total{autorizador="sefinnacional",resultado="rejeitada"}',
                "0+10x20",
            ),
            (
                'opennotas_emissao_total{autorizador="sefinnacional",resultado="autorizada"}',
                "0+5x20",
            ),
        ],
        "16m",
        "EmissaoSemNenhumaAutorizada",
        [],
    )
)

# LatenciaP95DaEmissaoAlta: p95 cai na faixa de 5 s (10 de 100 abaixo de 2 s)
testes.append(
    caso(
        [
            (
                'opennotas_http_duracao_segundos_bucket{metodo="POST",rota="/v1/emissoes",status="201",le="2"}',
                "0+10x15",
            ),
            (
                'opennotas_http_duracao_segundos_bucket{metodo="POST",rota="/v1/emissoes",status="201",le="5"}',
                "0+90x15",
            ),
            (
                'opennotas_http_duracao_segundos_bucket{metodo="POST",rota="/v1/emissoes",status="201",le="+Inf"}',
                "0+100x15",
            ),
        ],
        "11m",
        "LatenciaP95DaEmissaoAlta",
        [{"severity": "warning", "extra": {"componente": "api"}}],
    )
)

documento = {
    "rule_files": ["/rules/alerts.yml"],
    "evaluation_interval": "1m",
    "tests": testes,
}
(raiz / "alerts.test.yml").write_text(
    "# GERADO a partir de alerts.yml — não editar à mão.\n"
    "# Regenere com: python ops/observability/gerar_teste_alertas.py\n"
    + yaml.safe_dump(documento, allow_unicode=True, sort_keys=False),
    encoding="utf-8",
)
print("gerado")
