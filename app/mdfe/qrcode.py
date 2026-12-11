"""QR Code do MDF-e (58): conteúdo de `infMDFeSupl/qrCodMDFe`.

Fontes, e só elas:

- **MOC MDF-e 3.00b, Visão Geral, §9.2.1** (emissão normal): "1ª parte - Endereço do site da Portal Nacional do
  MDFe, seguido do caractere '?'"; "2ª parte - Parâmetros para consultar a chave de acesso de MDFe separados pelo
  caractere '&'": `chMDFe` (chave de 44 caracteres) e `tpAmb` (1 produção, 2 homologação). Os endereços "estão
  disponíveis no Portal Nacional do MDFe", e o portal usa **o mesmo endereço** nos dois ambientes (a distinção é
  pelo `tpAmb`). §9.4: a URL vai no XML em `infMDFeSupl/qrCodMDFe`.
- **Anexo I, regras F114 a F119** (validações do QR Code): F114 (rejeição 480) exige o grupo `infMDFeSupl`; F115
  (479) confere o endereço do portal — "o uso diferenciado de maiúsculas ou minúsculas não deve ser considerado",
  e as URLs estão em https://dfe-portal.svrs.rs.gov.br/MDFe/Servicos; F116 (481) confere a chave; F117 (482) e F119
  (496) exigem `sign` em contingência; F118 (488) proíbe `sign` na emissão normal.
- **XSD** (`TMDFe` em `mdfeTiposBasico_v3.00.xsd`): `infMDFeSupl` vem depois de `infMDFe` e antes de
  `ds:Signature`; `qrCodMDFe` tem de 50 a 1000 caracteres no padrão
  `(HTTPS?|https?)://.*\\?chMDFe=...&tpAmb=[1-2](&sign=...)?`. Fica fora de `infMDFe`, então não entra no digest;
  o gerador o põe **antes** de assinar porque a assinatura é o último filho.
- **URL**: a da linha "QR Code" da página oficial de serviços do MDF-e (`data/mdfe_servicos_svrs.json`, extraído
  por `scripts.extrair_servicos_svrs`), do único autorizador (SVRS, que atende todos os Estados — MOC §3.9).

Contingência off-line (§9.2.2) exige `sign` (RSA-SHA1 da chave, F117/F119). O motor não emite MDF-e em
contingência: chave com `tpEmis` diferente de 1 é recusada aqui com erro estável, antes de assinar, em vez de gerar
um QR Code sem `sign` que o autorizador rejeitaria (482).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "mdfe_servicos_svrs.json"
AUTORIZADOR = "SVRS"
EMISSAO_NORMAL = "1"
MODELO = "58"


class ErroQRCode(ValueError):
    """Não há como montar o QR Code do MDF-e com fonte: o documento não deve ser assinado."""


@cache
def _servicos() -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return dados


def url_consulta(*, ambiente: str) -> str:
    """URL de consulta via QR Code do autorizador do MDF-e no ambiente, da página oficial."""
    if ambiente not in ("1", "2"):
        raise ErroQRCode(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    url: str = _servicos()["autorizadores"][AUTORIZADOR]["ambientes"][ambiente]["qrcode"]
    return url


def montar(*, chave: str, ambiente: str) -> str:
    """Texto de `qrCodMDFe` para emissão normal: `<url>?chMDFe=<chave>&tpAmb=<ambiente>` (MOC §9.2.1)."""
    try:
        interpretada = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ErroQRCode("chave de acesso inválida para o QR Code") from exc
    if interpretada.modelo != MODELO:
        raise ErroQRCode("chave de acesso não é de MDF-e (modelo 58)")
    if interpretada.tp_emis != EMISSAO_NORMAL:
        raise ErroQRCode(
            "QR Code de contingência (tpEmis diferente de 1) exige o parâmetro sign (MOC 3.00b §9.2.2, regras "
            "F117 e F119), e o motor não emite MDF-e em contingência"
        )
    return f"{url_consulta(ambiente=ambiente)}?chMDFe={chave}&tpAmb={ambiente}"


__all__ = ["ARQUIVO", "ErroQRCode", "montar", "url_consulta"]
