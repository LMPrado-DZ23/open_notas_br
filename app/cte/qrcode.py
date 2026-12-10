"""QR Code do CT-e (57) e do CT-e OS (67): conteúdo de `infCTeSupl/qrCodCTe`.

Fontes:

- **MOC CT-e 4.00 §9.2.1** (emissão normal): "1ª parte - Endereço do site da Portal da SEFAZ autorizadora do CTe,
  seguido do caractere '?'"; "2ª parte - Parâmetros [...] separados pelo caractere '&'": `chCTe` (chave de
  44 caracteres) e `tpAmb` (1 produção, 2 homologação). §9.4: a URL vai no XML em `infCTeSupl/qrCodCTe`.
- **Anexo I, regra H128** (rejeição 850): o grupo `infCTeSupl` deve ser informado; H129-H133 conferem a URL do
  autorizador, a chave e o `sign`.
- **XSD** (`TCTe`/`TCTeOS`): `infCTeSupl` vem depois de `infCte` e antes de `ds:Signature`; `qrCodCTe` é texto
  com o padrão `(HTTPS?|https?)://.*\\?chCTe=...&tpAmb=[1-2](&sign=...)?`. Fica fora de `infCte`, então não entra
  no digest da assinatura; o gerador o põe **antes** de assinar porque a assinatura é o último filho.
- **URL por autorizador e ambiente**: página oficial "Serviços" do Portal SVRS do CT-e (indicada pelo §9.2.1),
  via `data/cte_qrcode_uf.json` (gerado por `scripts.converter_acbr_nfe` a partir de
  `data/cte_servicos_svrs.json`). A UF -> autorizador é da página onde ela afirma e do catálogo de terceiro nas
  demais UFs; a procedência fica no arquivo, por UF.

Contingência (FS-DA/EPEC, §9.2.2) exige o parâmetro `sign` (RSA-SHA1 da chave). O motor não emite CT-e em
contingência, então chave com `tpEmis` diferente de 1 é recusada aqui com erro estável, em vez de gerar um QR
Code sem `sign` que o autorizador rejeitaria (H131).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "cte_qrcode_uf.json"
EMISSAO_NORMAL = "1"


class ErroQRCode(ValueError):
    """Não há como montar o QR Code do CT-e com fonte: o documento não deve ser assinado."""


@cache
def _tabela() -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return dados


def url_consulta(*, uf: str, ambiente: str) -> str:
    """URL de consulta via QR Code do autorizador da UF no ambiente, da página oficial."""
    if ambiente not in ("1", "2"):
        raise ErroQRCode(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    item = _tabela()["ufs"].get(uf.upper(), {}).get(ambiente)
    if item is None:
        raise ErroQRCode(
            f"sem URL de QR Code do CT-e para {uf.upper()} no ambiente {ambiente} na fonte oficial"
        )
    url: str = item["url"]
    return url


def montar(*, chave: str, ambiente: str, uf: str) -> str:
    """Texto de `qrCodCTe` para emissão normal: `<url>?chCTe=<chave>&tpAmb=<ambiente>`."""
    try:
        interpretada = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ErroQRCode("chave de acesso inválida para o QR Code") from exc
    if interpretada.tp_emis != EMISSAO_NORMAL:
        raise ErroQRCode(
            "QR Code de contingência (tpEmis diferente de 1) exige o parâmetro sign, e o motor não emite "
            "CT-e em contingência"
        )
    return f"{url_consulta(uf=uf, ambiente=ambiente)}?chCTe={chave}&tpAmb={ambiente}"


__all__ = ["ARQUIVO", "ErroQRCode", "montar", "url_consulta"]
