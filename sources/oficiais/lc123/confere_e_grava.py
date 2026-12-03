"""Confere continuidade entre faixas (ded[n+1] = ded[n] + teto[n]*(aliq[n+1]-aliq[n])) e grava o JSON final."""
import hashlib, json, sys
from decimal import Decimal as D
bruto, html, saida = sys.argv[1:4]
d = json.load(open(bruto, encoding="utf-8"))
erros = []
for anexo, v in d.items():
    f = v["faixas"]
    for a, b in zip(f, f[1:]):
        esperado = D(a["valor_a_deduzir"]) + D(a["receita_bruta_12m_ate"]) * (D(b["aliquota_nominal_percentual"]) - D(a["aliquota_nominal_percentual"])) / 100
        if esperado != D(b["valor_a_deduzir"]):
            erros.append(f"Anexo {anexo} faixa {b['faixa']}: esperado {esperado}, tabela {b['valor_a_deduzir']}")
print("continuidade:", "OK em 25 transições" if not erros else erros)
sha = hashlib.sha256(open(html, "rb").read()).hexdigest()
final = {
    "fonte": {
        "norma": "Lei Complementar nº 123/2006, Anexos I a V (redação da LC 155/2016, vigência 01/01/2018)",
        "url": "https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp123.htm",
        "orgao": "Presidência da República - Planalto",
        "obtido_em": "2026-12-03",
        "arquivo": "lcp123.htm",
        "bytes": len(open(html, "rb").read()),
        "sha256": sha,
        "observacao": "A coluna oficial chama-se 'Valor a Deduzir (em R$)'; 'Parcela a Deduzir' não aparece no texto legal.",
    },
    "formula": "aliquota_efetiva = (RBT12 * aliquota_nominal - valor_a_deduzir) / RBT12  (LC 123/2006, art. 18, §1º-A)",
    "verificacao_continuidade_entre_faixas": "OK" if not erros else erros,
    "anexos": d,
}
json.dump(final, open(saida, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("gravado", saida, "sha256 html", sha)
