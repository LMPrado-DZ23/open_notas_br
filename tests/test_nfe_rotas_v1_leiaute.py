"""XML fora do XSD 4.00 nas rotas v1 de NF-e e NFC-e: recusa do catálogo, nada persistido, número intacto.

Defeito que este arquivo prende. Um pedido que passa no Pydantic e na validação de negócio, mas gera XML que o
XSD oficial recusa (IE `ABC`, contra o padrão `[0-9]{2,14}|ISENTO` de `TIe`), saía assim:

- `POST /v1/nfe/gerar`: 201 com o XML assinado e inválido;
- `POST /v1/nfce/gerar`: 201, XML inválido **gravado** e o número 1 da série **consumido**;
- `POST /v1/nfe/emitir` e `POST /v1/nfce/emitir`: `ErroValidacaoNFe` sem tratamento, isto é, 500.

O contrato v2 já tratava o mesmo caso como `REGRA_LEIAUTE` (422). Aqui as quatro rotas v1 passam a fazer igual,
sem chamar o autorizador e sem gravar nada, e o pedido corrigido recebe o número 1.
"""

from __future__ import annotations

from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import func, select

from tests.nfe_comum import autorizar_enviado
from tests.test_nfe_emissao_servico import PEDIDO

NFCE = {
    **PEDIDO,
    "modelo": "65",
    "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
    "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
}


def _ie_fora_do_leiaute(base: dict) -> dict:
    return {**base, "emitente": {**base["emitente"], "ie": "ABC"}}


async def _contagens(sessao_db) -> tuple[int, int]:
    sessao_db.expire_all()
    documentos = await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))
    faturas = await sessao_db.scalar(select(func.count()).select_from(Invoice))
    return documentos, faturas


def _recusa_de_leiaute(resposta) -> None:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "REGRA_LEIAUTE"
    assert "IE" in corpo["detail"] and "[0-9]{2,14}|ISENTO" in corpo["detail"]
    assert corpo["detalhes"][0]["regra"] == "XSD oficial do leiaute 4.00"


async def _endpoint_nfce(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="65",
            ambiente="2",
            servico=ServicoSefaz.NFE_AUTORIZACAO,
            url="https://homologacao.sefaz.invalida/nfce/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def test_gerar_nfe_fora_do_leiaute_recusa_com_regra_leiaute(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        "/v1/nfe/gerar", json=_ie_fora_do_leiaute(PEDIDO), headers=tenant_pronto["cabecalho"]
    )
    _recusa_de_leiaute(resposta)


async def test_gerar_nfce_fora_do_leiaute_nao_grava_nem_consome_numero(
    cliente, tenant_pronto, sessao_db
) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_ie_fora_do_leiaute(NFCE), headers=tenant_pronto["cabecalho"]
    )
    _recusa_de_leiaute(resposta)
    assert await _contagens(sessao_db) == (0, 0)

    corrigido = await cliente.post("/v1/nfce/gerar", json=NFCE, headers=tenant_pronto["cabecalho"])
    assert corrigido.status_code == 201, corrigido.text
    assert corrigido.json()["chave"][25:34] == "000000001"


async def test_emitir_nfe_fora_do_leiaute_nao_transmite_nem_grava(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    enviados: list[bytes] = []

    async def registrar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = registrar
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=_ie_fora_do_leiaute(PEDIDO),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "leiaute-nfe-0001"},
    )
    _recusa_de_leiaute(resposta)
    assert enviados == []
    assert await _contagens(sessao_db) == (0, 0)

    corrigido = await cliente.post(
        "/v1/nfe/emitir",
        json=PEDIDO,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "leiaute-nfe-0001"},
    )
    assert corrigido.status_code == 201, corrigido.text
    assert corrigido.json()["numero"] == 1
    assert len(enviados) == 1


async def test_emitir_nfce_fora_do_leiaute_nao_transmite_nem_grava(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await _endpoint_nfce(sessao_db)
    enviados: list[bytes] = []

    async def registrar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = registrar
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_ie_fora_do_leiaute(NFCE),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "leiaute-nfce-0001"},
    )
    _recusa_de_leiaute(resposta)
    assert enviados == []
    assert await _contagens(sessao_db) == (0, 0)

    corrigido = await cliente.post(
        "/v1/nfce/emitir",
        json=NFCE,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "leiaute-nfce-0001"},
    )
    assert corrigido.status_code == 201, corrigido.text
    assert corrigido.json()["numero"] == 1
    assert len(enviados) == 1
