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

Contingência (§9.2.2): o EPEC (tpEmis 4, só no modelo 57) leva o parâmetro `sign` — "assinatura digital no padrão
RSA SHA-1 (Base64) do valor do parâmetro chCTe ... a partir do certificado digital que assina o CTe" (Anexo I,
G215/G217, rejeições 853 e 855). Normal e SVC (tpEmis 1, 7 e 8) **não** levam `sign` (G216/H132, rejeição 854).
O `sign` vem de `app.contingencia.assinatura`, com o certificado que assina o documento. Outro `tpEmis` (FS-DA 5,
off-line 2, NFF 3) não é emitido: o QR Code é recusado aqui, antes de assinar.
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
#: EPEC: o único `tpEmis` emitido aqui que leva `sign` (Anexo I, G215).
EMISSAO_EPEC = "4"
#: `tpEmis` emitidos sem `sign`: normal e SVC-RS/SVC-SP (Anexo I, G216).
SEM_SIGN = frozenset({EMISSAO_NORMAL, "7", "8"})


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


def montar(*, chave: str, ambiente: str, uf: str, sign: str | None = None) -> str:
    """Texto de `qrCodCTe`: `<url>?chCTe=<chave>&tpAmb=<ambiente>` (§9.2.1), com `&sign=` no EPEC (§9.2.2)."""
    try:
        interpretada = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ErroQRCode("chave de acesso inválida para o QR Code") from exc
    base = f"{url_consulta(uf=uf, ambiente=ambiente)}?chCTe={chave}&tpAmb={ambiente}"
    if interpretada.tp_emis in SEM_SIGN:
        if sign is not None:
            raise ErroQRCode("emissão normal ou SVC não leva sign no QR Code (Anexo I, regra G216)")
        return base
    if interpretada.tp_emis != EMISSAO_EPEC:
        raise ErroQRCode(
            f"tpEmis {interpretada.tp_emis} não é emitido: só 1 (normal), 4 (EPEC), 7 (SVC-RS) e 8 (SVC-SP)"
        )
    if not sign:
        raise ErroQRCode(
            "QR Code do EPEC (tpEmis 4) exige o parâmetro sign (MOC §9.2.2; Anexo I, G215)"
        )
    return f"{base}&sign={sign}"


__all__ = ["ARQUIVO", "EMISSAO_EPEC", "SEM_SIGN", "ErroQRCode", "montar", "url_consulta"]
