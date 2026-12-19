"""Lote municipal com A1 que não abre para o mTLS: erro de certificado, nada enviado e nada em dúvida."""

from __future__ import annotations

import uuid

import pytest
from app.certificates.cofre import ErroCertificado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.session import obter_sessionmaker
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import cabecalho, enviar_lote
from tests.test_nfse_lote_municipal import ROTA, _eventos, _faturas

pytest_plugins = ["tests.apoio_fixtures_municipal"]

FALHA = "o certificado A1 não abre"


async def _lotes(sessao) -> list[NfseLoteMunicipal]:
    sessao.expire_all()
    return list((await sessao.scalars(select(NfseLoteMunicipal))).all())


@pytest.mark.parametrize("sincrono", [False, True], ids=["recepcao", "sincrono"])
@pytest.mark.parametrize(
    ("falha", "status", "marca"),
    [
        (ErroCertificado(FALHA), 422, "CERTIFICADO"),
        (ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe=FALHA), 422, "CERTIFICADO_AUSENTE"),
    ],
    ids=["ilegivel", "ausente"],
)
async def test_envio_com_a1_que_nao_abre(
    cliente, sessao_db, prestador, transporte, sincrono, falha, status, marca
) -> None:
    operacao = "RecepcionarLoteRpsSincrono" if sincrono else "RecepcionarLoteRps"
    transporte.respostas[operacao] = [falha]

    resposta = await enviar_lote(cliente, prestador, "lote-a1-aaaa", sincrono=sincrono)

    assert resposta.status_code == status, resposta.text
    assert marca in (resposta.json().get("origem"), resposta.json().get("codigo"))
    assert FALHA in resposta.text
    # Só a tentativa que falhou ao abrir o certificado: nenhuma consulta ao município depois.
    assert transporte.operacoes() == [operacao]
    (lote,) = await _lotes(sessao_db)
    assert lote.status is StatusLoteMunicipal.REJEITADO
    assert lote.protocolo is None
    assert lote.mensagem == f"nada foi enviado ao município: {FALHA}"
    for fatura in await _faturas(sessao_db, str(lote.id)):
        assert (fatura.status, fatura.erro) == (StatusFatura.ERRO, FALHA)
        assert (await _eventos(sessao_db, fatura.id))[-1].tipo == "erro_local"

    # A mesma chave devolve o registro do que houve, sem enviar; o lote novo sai com outra chave.
    repetida = await enviar_lote(cliente, prestador, "lote-a1-aaaa", sincrono=sincrono)
    assert (repetida.status_code, repetida.json()["status"]) == (200, "rejeitado")
    assert transporte.operacoes() == [operacao]


async def test_a1_que_falha_na_consulta_depois_do_envio_deixa_em_duvida(
    cliente, sessao_db, prestador, transporte
) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
    transporte.respostas["ConsultarNfsePorRps"] = [ErroCertificado(FALHA)]
    resposta = await enviar_lote(cliente, prestador, "lote-a1-bbbb")
    assert (resposta.status_code, resposta.json()["status"]) == (201, "ambiguo")


@pytest.mark.parametrize("com_protocolo", [True, False])
async def test_consulta_com_a1_que_nao_abre_nao_muda_o_lote(
    cliente, sessao_db, prestador, transporte, com_protocolo: bool
) -> None:
    if not com_protocolo:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
    criado = (await enviar_lote(cliente, prestador, "lote-a1-cccc")).json()
    operacao = "ConsultarLoteRps" if com_protocolo else "ConsultarNfsePorRps"
    transporte.respostas[operacao] = [ErroCertificado(FALHA)]

    resposta = await cliente.post(f"{ROTA}/{criado['id']}/consultar", headers=cabecalho(prestador))

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["origem"] == "CERTIFICADO"
    (lote,) = await _lotes(sessao_db)
    assert lote.id == uuid.UUID(criado["id"])
    assert (lote.status.value, lote.mensagem) == (criado["status"], criado["mensagem"])


async def test_lote_que_outra_requisicao_resolveu_nao_e_tocado(
    cliente, sessao_db, prestador, transporte
) -> None:
    """A consulta concorrente que leu o lote `enviando` já decidiu; a falha local não a desfaz."""

    async def outra_resolve() -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(NfseLoteMunicipal).values(
                    status=StatusLoteMunicipal.AMBIGUO, mensagem="consultado"
                )
            )
            await outra.commit()

    transporte.segurar("RecepcionarLoteRps", outra_resolve)
    transporte.respostas["RecepcionarLoteRps"] = [ErroCertificado(FALHA)]
    resposta = await enviar_lote(cliente, prestador, "lote-a1-dddd")
    assert resposta.status_code == 422, resposta.text
    (lote,) = await _lotes(sessao_db)
    assert (lote.status, lote.mensagem) == (StatusLoteMunicipal.AMBIGUO, "consultado")


async def test_item_que_outra_requisicao_concluiu_fica_como_esta(
    cliente, sessao_db, prestador, transporte
) -> None:
    async def outra_conclui_o_primeiro() -> None:
        async with obter_sessionmaker()() as outra:
            lote = (await outra.scalars(select(NfseLoteMunicipal))).one()
            primeira = uuid.UUID(lote.itens[0]["invoice_id"])
            await outra.execute(
                update(Invoice).where(Invoice.id == primeira).values(status=StatusFatura.AUTORIZADA)
            )
            await outra.commit()

    transporte.segurar("RecepcionarLoteRps", outra_conclui_o_primeiro)
    transporte.respostas["RecepcionarLoteRps"] = [ErroCertificado(FALHA)]
    assert (await enviar_lote(cliente, prestador, "lote-a1-eeee")).status_code == 422
    (lote,) = await _lotes(sessao_db)
    faturas = await _faturas(sessao_db, str(lote.id))
    assert [f.status for f in faturas] == [StatusFatura.AUTORIZADA, StatusFatura.ERRO]
