"""A1 **de teste** para a simulação: o motor exige certificado mesmo no mock, para assinar e validar como o autorizador.

    python -m scripts.gerar_a1_de_teste --cnpj 11222333000181 --saida a1-de-teste

Grava `raiz.pem`, um `<CNPJ>.pfx` por `--cnpj` e `senha.txt`. A cadeia é sintética (raiz e AC nascem aqui, e as chaves delas
não são gravadas): um autoassinado solto é recusado no envio (ADR 0040). A instalação só a aceita com o `raiz.pem` em
`CERTIFICADO_RAIZES_SINTETICAS_PEM`, variável que a aplicação recusa com `ENVIRONMENT=production`. Não vale em órgão algum.
"""

from __future__ import annotations

import argparse
import pathlib
import secrets
import sys
from collections.abc import Sequence

from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from tests.icp_sintetica import IcpSintetica, chave_rsa

from notasbr.cadastros import cnpj_valido, normalizar_cnpj


def gerar(cnpjs: Sequence[str], saida: pathlib.Path) -> None:
    """Gera a cadeia e os PFX em `saida`, que precisa ser nova ou vazia."""
    if saida.exists() and (not saida.is_dir() or any(saida.iterdir())):
        raise ValueError(f"{saida} não é uma pasta nova ou vazia")
    invalidos = [cnpj for cnpj in cnpjs if not cnpj_valido(cnpj)]
    if invalidos:
        raise ValueError(f"CNPJ inválido: {', '.join(invalidos)}")
    normalizados = [normalizar_cnpj(cnpj) for cnpj in cnpjs]
    saida.mkdir(parents=True, exist_ok=True)
    icp = IcpSintetica("de desenvolvimento")
    senha = secrets.token_urlsafe(18)
    (saida / ".gitignore").write_text(
        "*\n", encoding="ascii"
    )  # nada daqui vai para o git, em qualquer `--saida`
    (saida / "raiz.pem").write_text(icp.raiz_pem, encoding="ascii")
    (saida / "senha.txt").touch(mode=0o600)
    (saida / "senha.txt").write_text(senha, encoding="ascii")
    for cnpj in normalizados:
        chave = chave_rsa()
        pfx = pkcs12.serialize_key_and_certificates(
            name=b"a1-de-teste",
            key=chave,
            cert=icp.titular(chave, cnpj=cnpj),
            cas=[icp.ac],
            encryption_algorithm=BestAvailableEncryption(senha.encode()),
        )
        (saida / f"{cnpj}.pfx").write_bytes(pfx)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gera um A1 de teste, só para simulação.")
    parser.add_argument(
        "--cnpj", action="append", required=True, help="repita para várias empresas"
    )
    parser.add_argument("--saida", type=pathlib.Path, default=pathlib.Path("a1-de-teste"))
    args = parser.parse_args(argv)
    try:
        gerar(args.cnpj, args.saida)
    except ValueError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    print(f"A1 de teste gravado em {args.saida} (senha em senha.txt).")
    print("Antes de enviar, configure a instalação de teste e reinicie a API:")
    print(f'  bash:       export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat {args.saida}/raiz.pem)"')
    print(
        f"  PowerShell: $env:CERTIFICADO_RAIZES_SINTETICAS_PEM = Get-Content -Raw {args.saida}/raiz.pem"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
