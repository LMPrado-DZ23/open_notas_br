"""Os `dados` do cancelamento são conferidos antes de qualquer gravação: fora do leiaute é 422, e a linha do tempo fica vazia.

`xJust` é `TJust` (`evCancDCe_v1.00.xsd`): 15 a 255 posições do `TString`, de `!` a `ÿ`, sem espaço nas pontas.
"""

from __future__ import annotations

import pytest
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade

from tests import dce_comum as c
from tests import test_dce_regras_comuns as r

circuitos_limpos = r.circuitos_limpos
tenant = r.tenant

FORA = {
    "curta": "curta demais",
    "longa": "x" * 256,
    "so-espacos": " " * 20,
    "quebra-de-linha": "desistencia do\nenvio pelo remetente",
    "controle": "desistencia do envio\x08 pelo remetente",
    "nulo": "desistencia do envio\x00 pelo remetente",
    "fora-do-latin-1": "desistência do envio pelo remetente \u2014 ok",
    "emoji": "desistencia do envio pelo remetente \U0001f4e6",
}


@pytest.mark.parametrize("texto", FORA.values(), ids=FORA)
async def test_justificativa_fora_do_leiaute_nao_deixa_nada_gravado(
    cliente, tenant, transporte_falso, texto: str
) -> None:
    referencia, chave = await r.autorizada_v2(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []
    r.responder(transporte_falso, lambda _c: b"", enviados)
    rota = f"/v2/dce/documentos/{referencia}/eventos"

    v2 = await r.post(
        cliente,
        tenant,
        rota,
        {"tipo": "cancelamento", "idempotencia": "cancel-0001", "dados": {"justificativa": texto}},
    )
    v1 = await r.post(cliente, tenant, f"/v1/dce/{chave}/cancelar", {"justificativa": texto})

    assert (v2.status_code, v1.status_code) == (422, 422), (v2.text, v1.text)
    assert (await cliente.get(rota, headers=tenant["cabecalho"])).json() == []
    assert await r.todos(EventoV2) == [] and await r.todos(NfeEvento) == []
    assert (await r.unico(DocumentoV2)).estado == "autorizado"
    assert enviados == []


async def test_dado_que_nao_e_justificativa_nao_grava(cliente, tenant, transporte_falso) -> None:
    referencia, _ = await r.autorizada_v2(cliente, tenant, transporte_falso)
    rota = f"/v2/dce/documentos/{referencia}/eventos"
    for dados in ({}, {"xJust": "desistencia do envio pelo remetente"}):
        resposta = await r.post(
            cliente,
            tenant,
            rota,
            {"tipo": "cancelamento", "idempotencia": "cancel-0001", "dados": dados},
        )
        assert resposta.status_code == 422, resposta.text
    assert await r.todos(EventoV2) == []


@pytest.mark.parametrize(
    ("campo", "ruim", "codigo"),
    # Controle é da conferência da entrada (`app.core.texto_limpo`); a quebra de linha existe em XML, e quem a recusa é
    # o `TString` (no `xCampo`, um atributo, o XSD oficial a aceita).
    [
        ("infCpl", "\x00", "PEDIDO_INVALIDO"),
        ("infCpl", "\n", "REGRA_LEIAUTE"),
        ("xCampo", "\x08", "PEDIDO_INVALIDO"),
    ],
    ids=["nulo", "quebra", "atributo-controle"],
)
async def test_caractere_fora_do_xml_na_emissao_e_422_sem_gastar_numero(
    cliente, tenant, transporte_falso, ruim: str, campo: str, codigo: str
) -> None:
    documento = c.documento()
    texto = f"obs{ruim}do remetente"
    documento["infAdic"] = (
        {"infCpl": texto}
        if campo == "infCpl"
        else {"obsEmit": [{"xCampo": texto, "xTexto": "texto"}]}
    )
    resposta = await r.emitir(cliente, tenant, documento=documento, ambiente="homologacao")
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == codigo, resposta.text
    assert await r.todos(FiscalDocument) == [] and await r.todos(NumeracaoIdentidade) == []
