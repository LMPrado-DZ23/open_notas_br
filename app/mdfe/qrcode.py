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

Contingência off-line (tpEmis 2, §9.2.2 e §11.2) exige `sign` (RSA-SHA1 da chave, F117/F119): "3ª parte - sign
assinatura digital no padrão RSA SHA-1 (Base64) do valor do parâmetro chMDFe". Sem `sign` em contingência, ou com
`sign` na emissão normal (F118), o QR Code é recusado aqui, antes de assinar, em vez de sair um documento que o
autorizador rejeitaria (482/488). O `sign` é produzido por `app.contingencia.assinatura` com o certificado que
assina o MDF-e. `tpEmis` 3 (Regime Especial NFF) não é emitido.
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
EMISSAO_CONTINGENCIA = "2"
MODELO = "58"
#: Página da consulta pela chave, a que o DAMDFE imprime em "Consulte em": modelo do MOC MDF-e 3.00b, Anexo II, item
#: 2.7.1 (p. 11), no endereço atual da estrutura da Visão Geral §10 (p. 76 e 78). Não é o endereço do QR Code.
URL_CONSULTA_POR_CHAVE = "https://dfe-portal.svrs.rs.gov.br/MDFe/consulta"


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


def montar(*, chave: str, ambiente: str, sign: str | None = None) -> str:
    """Texto de `qrCodMDFe`: `<url>?chMDFe=<chave>&tpAmb=<ambiente>` (MOC §9.2.1), com `&sign=` em contingência
    (§9.2.2)."""
    try:
        interpretada = ChaveAcesso.parse(chave)
    except ChaveInvalida as exc:
        raise ErroQRCode("chave de acesso inválida para o QR Code") from exc
    if interpretada.modelo != MODELO:
        raise ErroQRCode("chave de acesso não é de MDF-e (modelo 58)")
    base = f"{url_consulta(ambiente=ambiente)}?chMDFe={chave}&tpAmb={ambiente}"
    if interpretada.tp_emis == EMISSAO_NORMAL:
        if sign is not None:
            raise ErroQRCode("emissão normal não leva sign no QR Code (MOC 3.00b, regra F118)")
        return base
    if interpretada.tp_emis != EMISSAO_CONTINGENCIA:
        raise ErroQRCode(
            f"tpEmis {interpretada.tp_emis} não é emitido: só 1 (normal) e 2 (contingência off-line)"
        )
    if not sign:
        raise ErroQRCode(
            "QR Code de contingência (tpEmis 2) exige o parâmetro sign (MOC 3.00b §9.2.2, regras F117 e F119)"
        )
    return f"{base}&sign={sign}"


__all__ = ["ARQUIVO", "ErroQRCode", "montar", "url_consulta"]
