"""`Idempotency-Key` repetida com OUTRO corpo, ou usada por outro tipo de documento (v1: NF-e e NFC-e).

Defeito: a rota devolvia o documento do primeiro pedido como se fosse o do segundo (`ja_existia`), e a segunda venda
ficava sem nota enquanto o cliente achava que fora emitida. Regra (mesma da NFS-e, do lote de RPS e dos transportes):

- mesma chave, mesmo corpo → como sempre (o documento gravado, sem novo envio);
- mesma chave, corpo diferente, ou chave de outro tipo de documento → 409 `IDEMPOTENCIA_CONFLITO`, nada gravado nem
  enviado, e o conflito não expõe dado do documento já emitido;
- fatura antiga, sem impressão do corpo: sem como comparar o corpo, segue como antes; o tipo diferente é recusado.

A impressão é do pedido **recebido**: campos que o servidor preenche (URLs do QR Code, CSC, data de emissão) não entram.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from sqlalchemy import func, select, update

from tests.nfe_comum import autorizar_enviado
from tests.test_nfce_emitir_rota import _endpoint_nfce, _pedido_nfce
from tests.test_nfe_emissao_servico import PEDIDO

CHAVE = "idem-corpo-v1-0001"

ROTAS = {
    "nfe": ("/v1/nfe/emitir", lambda **e: {**PEDIDO, **e}, TipoDocumento.NFE),
    "nfce": ("/v1/nfce/emitir", _pedido_nfce, TipoDocumento.NFCE),
}


class Autorizador:
    """Conta cada envio ao autorizador e autoriza a chave do XML enviado."""

    def __init__(self) -> None:
        self.envios = 0

    async def __call__(self, **kwargs: Any) -> bytes:
        self.envios += 1
        return await autorizar_enviado(**kwargs)


def _outro(corpo: dict[str, Any]) -> dict[str, Any]:
    """Outra venda: o item muda."""
    itens = [{**corpo["itens"][0], "valor_unitario": "99.00"}]
    return {**corpo, "itens": itens}


async def _preparar(nome: str, sessao_db, transporte_falso) -> Autorizador:
    if nome == "nfce":
        await _endpoint_nfce(sessao_db)
    autorizador = Autorizador()
    transporte_falso["impl"] = autorizador
    return autorizador


async def _contar(sessao_db, modelo) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(modelo))


def _cab(tenant_pronto, chave: str = CHAVE) -> dict[str, str]:
    return {**tenant_pronto["cabecalho"], "Idempotency-Key": chave}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_mesmo_corpo_devolve_o_documento_gravado(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)

    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    segunda = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert primeira.status_code == 201 and segunda.status_code == 201, segunda.text
    assert (
        segunda.json()["ja_existia"] is True and segunda.json()["chave"] == primeira.json()["chave"]
    )
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (1, 1)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_outro_corpo_com_a_mesma_chave_e_conflito_sem_gravar_nem_enviar(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    assert primeira.status_code == 201, primeira.text

    segunda = await cliente.post(caminho, json=_outro(corpo()), headers=_cab(tenant_pronto))

    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    # O conflito não entrega o documento emitido para outro pedido.
    assert primeira.json()["chave"] not in segunda.text
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (1, 1)
    assert await _contar(sessao_db, Invoice) == 1


@pytest.mark.parametrize(("primeiro", "segundo"), [("nfe", "nfce"), ("nfce", "nfe")])
async def test_chave_usada_por_outro_tipo_de_documento_e_conflito(
    primeiro, segundo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    autorizador = await _preparar("nfce", sessao_db, transporte_falso)
    caminho_1, corpo_1, _ = ROTAS[primeiro]
    caminho_2, corpo_2, _ = ROTAS[segundo]
    assert (
        await cliente.post(caminho_1, json=corpo_1(), headers=_cab(tenant_pronto))
    ).status_code == 201

    resposta = await cliente.post(caminho_2, json=corpo_2(), headers=_cab(tenant_pronto))

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (1, 1)


@pytest.mark.parametrize("tipo", [TipoDocumento.NFSE, TipoDocumento.CTE, TipoDocumento.MDFE])
@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_chave_aberta_por_outra_emissao_e_conflito(
    nome, tipo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """A fatura da chave é de outro tipo (NFS-e, CT-e, MDF-e...): nunca é devolvida como NF-e/NFC-e."""
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    tenant = await sessao_db.scalar(select(Tenant))
    sessao_db.add(
        Invoice(
            tenant_id=tenant.id,
            idempotency_key=CHAVE,
            tipo_documento=tipo,
            valor_servico="0",
            descricao_servico="outra emissão",
        )
    )
    await sessao_db.commit()

    resposta = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (0, 0)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_fatura_antiga_sem_impressao_segue_como_antes(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """Sem como comparar o corpo: o comportamento é o de antes (devolve o documento), o tipo é conferido."""
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    primeira = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    await sessao_db.execute(update(Invoice).values(payload=None))
    await sessao_db.commit()

    segunda = await cliente.post(caminho, json=_outro(corpo()), headers=_cab(tenant_pronto))

    assert segunda.status_code == 201 and segunda.json()["ja_existia"] is True
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert autorizador.envios == 1


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_duas_requisicoes_simultaneas_com_corpos_diferentes_emitem_uma_so(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)

    respostas = await asyncio.gather(
        cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto)),
        cliente.post(caminho, json=_outro(corpo()), headers=_cab(tenant_pronto)),
    )

    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    perdedora = next(r for r in respostas if r.status_code == 409)
    assert perdedora.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (1, 1)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_circuito_aberto_so_retoma_com_o_mesmo_corpo(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """Fatura sem documento (circuito aberto): a retomada vale para o mesmo corpo, e só para ele."""
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    circuito = registro_padrao.obter(
        "sefaz:GO:" + ("nfce-autorizacao" if nome == "nfce" else "autorizacao")
    )
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    aberto = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    assert aberto.status_code == 504, aberto.text
    circuito.resetar()

    outro = await cliente.post(caminho, json=_outro(corpo()), headers=_cab(tenant_pronto))
    mesmo = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO", (
        outro.text
    )
    assert mesmo.status_code == 201, mesmo.text
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (1, 1)
    assert StatusFatura.ERRO is not None


# ------------------------------------------------------------------------------------------------- cota


@pytest.fixture
def com_cota(app_teste):
    from app.api.v1 import nfe_emissao
    from app.core.cota_emissao import EmissaoCota

    def colocar(limite: int) -> None:
        cota = EmissaoCota.padrao(limite=limite)  # uma só: o contador é da instância
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota

    yield colocar
    app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_repeticao_e_conflito_nao_gastam_cota_e_a_repeticao_passa_com_a_cota_esgotada(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso, com_cota
) -> None:
    """Limite 2: a cota conta a emissão nova, não o retry. Esgotada, o retry ainda devolve a nota."""
    caminho, corpo, _ = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    com_cota(2)

    primeira = await cliente.post(
        caminho, json=corpo(), headers=_cab(tenant_pronto, "cota-chave-A-01")
    )
    assert primeira.status_code == 201, primeira.text
    for _ in range(4):  # repetições: sem gastar
        repetida = await cliente.post(
            caminho, json=corpo(), headers=_cab(tenant_pronto, "cota-chave-A-01")
        )
        assert repetida.status_code == 201 and repetida.json()["ja_existia"] is True
    for _ in range(2):  # corpo diferente: conflito, sem gastar
        conflito = await cliente.post(
            caminho, json=_outro(corpo()), headers=_cab(tenant_pronto, "cota-chave-A-01")
        )
        assert conflito.status_code == 409

    segunda = await cliente.post(
        caminho, json=corpo(), headers=_cab(tenant_pronto, "cota-chave-B-02")
    )
    assert segunda.status_code == 201, segunda.text  # a segunda emissão passa: nada foi gasto à toa

    esgotada = await cliente.post(
        caminho, json=corpo(), headers=_cab(tenant_pronto, "cota-chave-A-01")
    )
    assert esgotada.status_code == 201 and esgotada.json()["ja_existia"] is True
    terceira = await cliente.post(
        caminho, json=corpo(), headers=_cab(tenant_pronto, "cota-chave-C-03")
    )
    assert terceira.status_code == 429 and terceira.json()["codigo"] == "COTA_EXCEDIDA"
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (2, 2)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_fatura_sem_documento_e_em_andamento_nao_e_retomada(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """Fatura aberta (PROCESSANDO) sem documento: outra requisição a está tratando; não se emite por cima."""
    caminho, corpo, tipo = ROTAS[nome]
    autorizador = await _preparar(nome, sessao_db, transporte_falso)
    tenant = await sessao_db.scalar(select(Tenant))
    sessao_db.add(
        Invoice(
            tenant_id=tenant.id,
            idempotency_key=CHAVE,
            tipo_documento=tipo,
            status=StatusFatura.PROCESSANDO,
            valor_servico="0",
            descricao_servico="em andamento",
        )
    )
    await sessao_db.commit()

    resposta = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert (autorizador.envios, await _contar(sessao_db, FiscalDocument)) == (0, 0)


async def test_nfce_url_do_qrcode_que_o_servidor_completa_nao_muda_o_pedido(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """A impressão é do pedido recebido: a URL do QR Code informada ou deixada para o servidor é a mesma venda."""
    caminho, corpo, _ = ROTAS["nfce"]
    autorizador = await _preparar("nfce", sessao_db, transporte_falso)
    com_url = corpo()
    sem_url = {k: v for k, v in com_url.items() if k not in ("url_qrcode", "url_consulta")}

    primeira = await cliente.post(caminho, json=com_url, headers=_cab(tenant_pronto))
    segunda = await cliente.post(caminho, json=sem_url, headers=_cab(tenant_pronto))

    assert primeira.status_code == 201 and segunda.status_code == 201, segunda.text
    assert (
        segunda.json()["ja_existia"] is True and segunda.json()["chave"] == primeira.json()["chave"]
    )
    assert autorizador.envios == 1
