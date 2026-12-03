"""Registra os endpoints do Ambiente Nacional (AN) na tabela `webservices_sefaz`.

Por que um script e não um SQL solto: cada linha carrega **procedência**. O AN não está no `.ini` do ACBr que gerou
`data/endpoints_nfe_acbr.json`, então essas quatro linhas vêm de fora e precisam dizer de onde vieram — e a
diferença entre "página oficial" e "informado pelo dono" fica gravada na própria linha, não na cabeça de quem leu.

`--check` falha se o arquivo divergir do que está no banco; é o modo usado para detectar edição manual.

Uso:
    python -m scripts.registrar_endpoints_an            # aplica (idempotente)
    python -m scripts.registrar_endpoints_an --check    # só confere
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.db.models.webservice_sefaz import ServicoSefaz, VersaoSOAP, WebserviceSefaz
from app.db.session import obter_sessionmaker
from sqlalchemy import select

RAIZ = Path(__file__).resolve().parents[1]
ARQUIVO = RAIZ / "data" / "endpoints_an.json"


def carregar() -> list[dict[str, object]]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


async def aplicar(*, conferir: bool) -> int:
    linhas = carregar()
    async with obter_sessionmaker()() as sessao:
        divergencias = 0
        for linha in linhas:
            existente = await sessao.scalar(
                select(WebserviceSefaz).where(
                    WebserviceSefaz.uf == linha["uf"],
                    WebserviceSefaz.modelo == linha["modelo"],
                    WebserviceSefaz.ambiente == linha["ambiente"],
                    WebserviceSefaz.servico == ServicoSefaz(str(linha["servico"])),
                )
            )
            if conferir:
                if existente is None or existente.url != linha["url"]:
                    print(f"DIVERGE: {linha['uf']}/{linha['ambiente']} {linha['servico']}")
                    divergencias += 1
                continue
            if existente is None:
                sessao.add(
                    WebserviceSefaz(
                        uf=str(linha["uf"]),
                        modelo=str(linha["modelo"]),
                        ambiente=str(linha["ambiente"]),
                        servico=ServicoSefaz(str(linha["servico"])),
                        url=str(linha["url"]),
                        versao_soap=VersaoSOAP(str(linha["versao_soap"])),
                        versao_layout=str(linha["versao_layout"]),
                        fonte_url=str(linha["fonte_url"]),
                        autorizador=str(linha["autorizador"]),
                    )
                )
            else:
                existente.url = str(linha["url"])
                existente.versao_soap = VersaoSOAP(str(linha["versao_soap"]))
                existente.versao_layout = str(linha["versao_layout"])
                existente.fonte_url = str(linha["fonte_url"])
                existente.autorizador = str(linha["autorizador"])
        if not conferir:
            await sessao.commit()
        return divergencias


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Registra endpoints do Ambiente Nacional")
    parser.add_argument("--check", action="store_true", help="só confere, não grava")
    args = parser.parse_args(argv)
    divergencias = asyncio.run(aplicar(conferir=args.check))
    if args.check:
        if divergencias:
            print(f"{divergencias} endpoint(s) divergentes")
            return 1
        print("endpoints do AN em dia")
        return 0
    print(f"endpoints do AN registrados: {len(carregar())}")
    return 0


if __name__ == "__main__":  # pragma: no cover - entrada de linha de comando
    sys.exit(main())
