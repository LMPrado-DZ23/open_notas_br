"""Campos da `DpsInput` de quem importa serviço (`tpEmit` 2 e 3), com tudo o que o Anexo I v1.02 exige."""

from __future__ import annotations

from typing import Any

from app.nfse.dps import (
    ComercioExterior,
    EnderecoExterior,
    InfoComplementares,
    Prestador,
    Tomador,
    Tributacao,
)

ENDERECO_NO_EXTERIOR = EnderecoExterior("Main St", "1", "Down", "US", "10001", "New York", "NY")


def de_quem_importa(tp_emit: str = "2", **trocas: Any) -> dict[str, Any]:
    emitente = Tomador(nome="", documento="11444777000161")
    return {
        "tp_emit": tp_emit,
        "c_motivo_emis_ti": "1",
        "prestador": Prestador(
            documento="", nif="US-123", nome="Acme", endereco=ENDERECO_NO_EXTERIOR
        ),
        "tomador" if tp_emit == "2" else "intermediario": emitente,
        "c_nbs": "101011100",
        "comercio_exterior": ComercioExterior("1", "0", "220", "01", "01", "1", "0"),
        "info_compl": InfoComplementares(doc_ref="INVOICE 42"),
        "tributacao": Tributacao(trib_issqn="1", tp_ret_issqn=tp_emit),
        **trocas,
    }
