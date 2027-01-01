"""Serviço de emissão, reconciliação, cancelamento e eventos com o leiaute por envio (ADR 0017).

PostgreSQL real e dublê da SEFIN: nada sai da máquina. A configuração fiscal é de **produção** (é onde o 1.02
existe); a rota é confirmada direto no banco para o preflight deixar seguir.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from app.core.config import Settings, get_settings
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import cancelamento, eventos, servico
from app.nfse.adapter import SefinMockAdapter
from app.nfse.constants import VersaoLeiaute
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.leiaute import versao_do_xml
from sqlalchemy import select

from tests.test_fase2_certificado import SENHA, gerar_pfx

#: O adaptador real configurado: só nos testes que conferem a montagem do cliente real, com a rede trocada.
CLIENTE_REAL = Settings(environment="test", nfse_adapter="sefin")

CNPJ_PROCURADOR = "64339333000122"


@pytest.fixture
async def producao(cliente, app_teste, sessao_db):
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "leiaute-102", "nome": "Leiaute LTDA"}
    )
    cabecalho = {"X-API-Key": resposta.json()["api_key"]}
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": True,
            "regime_tributario": 1,
            "municipio_ibge": "3550308",
            "uf": "SP",
            "ambiente": "producao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "3",
            "aliquota_iss": 0.05,
        },
        headers=cabecalho,
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    tenant = (
        await sessao_db.execute(select(Tenant).where(Tenant.slug == "leiaute-102"))
    ).scalar_one()
    # Produção da NFS-e Nacional habilitada (E9): a trava vem antes do que estes testes exercitam.
    tenant.producao_modelos = ["nfse-nacional"]
    tenant.api_key_escopos = ["leitura", "emissao", "eventos", "producao"]
    config = (
        await sessao_db.execute(
            select(TenantFiscalConfig).where(TenantFiscalConfig.tenant_id == tenant.id)
        )
    ).scalar_one()
    # As faturas destes testes têm competência fixa: sem o início, o regime atual só vale no mês corrente.
    config.regime_inicio = date(2020, 1, 1)
    config.aderente_emissor_nacional = True
    config.aderente_confirmado_em = datetime.now(UTC)
    config.aderente_fonte = "teste"
    await sessao_db.flush()
    yield tenant
    app_teste.dependency_overrides.clear()


def _fatura(tenant: Tenant, chave: str) -> Invoice:
    return Invoice(
        tenant_id=tenant.id,
        idempotency_key=chave,
        status=StatusFatura.PENDENTE,
        ambiente=AmbienteFiscal.PRODUCAO,
        valor_servico="85.00",
        descricao_servico="Corte de cabelo",
        competencia="2026-12",
        payload={"data_competencia": "2026-12-15"},
    )


async def _eventos(sessao_db, fatura: Invoice) -> list[InvoiceEvent]:
    consulta = (
        select(InvoiceEvent).where(InvoiceEvent.invoice_id == fatura.id).order_by(InvoiceEvent.id)
    )
    return list((await sessao_db.execute(consulta)).scalars().all())


async def test_producao_emite_102_e_registra_a_leitura(sessao_db, producao) -> None:
    fatura = _fatura(producao, "leiaute-102-ok")
    sessao_db.add(fatura)
    await sessao_db.flush()
    adapter = SefinMockAdapter(AmbienteFiscal.PRODUCAO, representacao=("3", CNPJ_PROCURADOR))

    documento = await servico.emitir(sessao_db, producao, fatura, adapter=adapter)

    assert versao_do_xml(documento.xml_assinado) is VersaoLeiaute.V1_02
    autorizada = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "autorizada")
    leiaute = autorizada.resposta["leiaute"]
    assert leiaute["versao_leiaute"] == "1.02"
    assert leiaute["serie_dps"] == "3"
    assert leiaute["serie_confere_com_a_chave"] is True
    assert leiaute["emit_repres"]["documento"] == CNPJ_PROCURADOR

    # Evento e cancelamento da mesma nota saem no 1.02, na versão dela. A rejeição do prestador (202205) não impede
    # o cancelamento; a confirmação (202201) impediria (E0840, Anexo II v1.02, aba "RN EVENTOSxEVENTOS").
    await eventos.registrar(
        sessao_db,
        producao,
        fatura,
        codigo="202205",
        campos={"cMotivo": "1", "xMotivo": "Servico nao prestado conforme o contrato"},
        adapter=adapter,
    )
    resposta = await cancelamento.cancelar(
        sessao_db,
        producao,
        fatura,
        c_motivo="1",
        x_motivo="Erro na emissao da nota",
        adapter=adapter,
    )
    pedidos = [p for nome, p in adapter.chamadas if nome == "registrar_evento"]
    assert [versao_do_xml(p[1]) for p in pedidos] == [VersaoLeiaute.V1_02, VersaoLeiaute.V1_02]
    assert versao_do_xml(resposta.evento_xml) is VersaoLeiaute.V1_02
    trilha = {e.tipo: e for e in await _eventos(sessao_db, fatura)}
    assert trilha["cancelamento"].requisicao["versao_leiaute"] == "1.02"
    assert trilha["evento_202205"].requisicao["versao_leiaute"] == "1.02"


async def test_preferencia_101_em_producao(sessao_db, producao) -> None:
    fatura = _fatura(producao, "leiaute-101-prod")
    sessao_db.add(fatura)
    await sessao_db.flush()
    conf = Settings(environment="test", nfse_adapter="mock", nfse_versao_leiaute_producao="1.01")

    documento = await servico.emitir(
        sessao_db,
        producao,
        fatura,
        adapter=SefinMockAdapter(AmbienteFiscal.PRODUCAO),
        settings=conf,
    )

    assert versao_do_xml(documento.xml_assinado) is VersaoLeiaute.V1_01
    autorizada = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "autorizada")
    assert autorizada.resposta["leiaute"]["serie_confere_com_a_chave"] is None


async def test_xml_autorizado_ilegivel_nao_impede_a_gravacao(sessao_db, producao) -> None:
    fatura = _fatura(producao, "leiaute-ilegivel")
    sessao_db.add(fatura)
    await sessao_db.flush()
    adapter = SefinMockAdapter(AmbienteFiscal.PRODUCAO, xml_nfse=b"<NFSe versao='9.9'/>")

    await servico.emitir(sessao_db, producao, fatura, adapter=adapter)

    autorizada = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "autorizada")
    assert autorizada.resposta["leiaute"] == {"erro_leitura": "ValueError"}
    assert fatura.status is StatusFatura.AUTORIZADA


async def test_serie_divergente_fica_registrada(sessao_db, producao) -> None:
    fatura = _fatura(producao, "leiaute-serie")
    sessao_db.add(fatura)
    await sessao_db.flush()
    chave = "3550308" + "2" + "2" + "11222333000181" + "0" * 13 + "2612" + "00009" + "ZZZZ" + "1"
    xml = (
        f'<NFSe versao="1.02"><infNFSe Id="NFS{chave}"><DPS><infDPS><serie>3</serie>'
        "</infDPS></DPS></infNFSe></NFSe>"
    ).encode()

    await servico.emitir(
        sessao_db, producao, fatura, adapter=SefinMockAdapter(AmbienteFiscal.PRODUCAO, xml_nfse=xml)
    )

    autorizada = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "autorizada")
    assert autorizada.resposta["leiaute"]["serie_confere_com_a_chave"] is False


async def test_timeout_grava_a_versao_e_a_reconciliacao_usa(
    sessao_db, producao, monkeypatch, cliente_real_com_rede_trocada
) -> None:
    fatura = _fatura(producao, "leiaute-timeout")
    sessao_db.add(fatura)
    await sessao_db.flush()
    falha = ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")

    with pytest.raises(ErroSefin):
        await servico.emitir(
            sessao_db,
            producao,
            fatura,
            adapter=SefinMockAdapter(AmbienteFiscal.PRODUCAO, falhar_emissao=falha),
        )
    timeout = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "timeout_ambiguo")
    assert timeout.requisicao["versao_leiaute"] == "1.02"

    # Sem adapter injetado e com o adaptador real configurado, a reconciliação monta o cliente real na versão
    # gravada (sem rede: consulta trocada).
    versoes: list[VersaoLeiaute] = []

    def consultar_dps(cliente, id_dps):
        versoes.append(cliente.versao_leiaute)
        assert cliente.base_url == "https://sefin.nfse.gov.br/v2"
        return None

    monkeypatch.setattr("app.nfse.adapter.SefinNacionalClient.consultar_dps", consultar_dps)
    await servico.reconciliar_emissao(
        sessao_db, tenant=producao, invoice_id=fatura.id, settings=CLIENTE_REAL
    )
    assert versoes == [VersaoLeiaute.V1_02]

    # Tentativa gravada antes do 1.02 (sem a chave) é 1.01.
    timeout.requisicao = {k: v for k, v in timeout.requisicao.items() if k != "versao_leiaute"}
    await sessao_db.flush()
    monkeypatch.setattr(
        "app.nfse.adapter.SefinNacionalClient.consultar_dps",
        lambda cliente, id_dps: versoes.append(cliente.versao_leiaute),
    )
    await servico.reconciliar_emissao(
        sessao_db, tenant=producao, invoice_id=fatura.id, settings=CLIENTE_REAL
    )
    assert versoes[-1] is VersaoLeiaute.V1_01


async def test_leitura_auxiliar_que_explode_nao_impede_a_gravacao(
    sessao_db, producao, monkeypatch
) -> None:
    """Item 5 da contraprova: erro de qualquer tipo na leitura auxiliar não desfaz a nota autorizada."""
    fatura = _fatura(producao, "leiaute-explode")
    sessao_db.add(fatura)
    await sessao_db.flush()

    def explode(_lida):
        raise RuntimeError("defeito na conferência")

    monkeypatch.setattr(servico, "conferir_serie_na_chave", explode)
    documento = await servico.emitir(
        sessao_db, producao, fatura, adapter=SefinMockAdapter(AmbienteFiscal.PRODUCAO)
    )

    assert documento.chave and documento.xml_autorizado
    assert fatura.status is StatusFatura.AUTORIZADA
    autorizada = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "autorizada")
    # Só o tipo: a mensagem da exceção pode carregar trecho do XML (dado pessoal) e não é persistida.
    assert autorizada.resposta["leiaute"] == {"erro_leitura": "RuntimeError"}


async def test_versao_gravada_desconhecida_nao_consulta_e_registra(
    sessao_db, producao, monkeypatch
) -> None:
    """Item 6: valor de versão desconhecido na tentativa vira trilha, não `ValueError` nem palpite de endpoint."""
    fatura = _fatura(producao, "leiaute-versao-gravada")
    sessao_db.add(fatura)
    await sessao_db.flush()
    with pytest.raises(ErroSefin):
        await servico.emitir(
            sessao_db,
            producao,
            fatura,
            adapter=SefinMockAdapter(
                AmbienteFiscal.PRODUCAO, falhar_emissao=ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")
            ),
        )
    timeout = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "timeout_ambiguo")
    timeout.requisicao = {**timeout.requisicao, "versao_leiaute": "9.9"}
    await sessao_db.flush()

    def proibido(*_a, **_k):
        raise AssertionError("não pode consultar com versão desconhecida")

    monkeypatch.setattr("app.nfse.adapter.SefinNacionalClient.consultar_dps", proibido)
    resultado = await servico.reconciliar_emissao(sessao_db, tenant=producao, invoice_id=fatura.id)

    assert resultado.status is StatusFatura.PROCESSANDO
    trilha = [
        e for e in await _eventos(sessao_db, fatura) if e.tipo == "reconciliacao_inconclusiva"
    ]
    assert len(trilha) == 1 and "9.9" in trilha[0].mensagem


async def test_configuracao_101_vai_de_ponta_a_ponta(
    sessao_db, producao, monkeypatch, cliente_real_com_rede_trocada
) -> None:
    """Item 1: com 1.01 configurado, DPS, cliente real (endpoint antigo) e evento saem todos no 1.01."""
    from app.nfse.adapter import SefinNacionalClient

    conf = Settings(environment="test", nfse_adapter="sefin", nfse_versao_leiaute_producao="1.01")
    vistos: list[tuple[str, str, VersaoLeiaute, VersaoLeiaute]] = []
    duble = SefinMockAdapter(AmbienteFiscal.PRODUCAO)

    def emitir(cliente, dps):
        vistos.append(("emitir", cliente.base_url, cliente.versao_leiaute, versao_do_xml(dps)))
        return duble.emitir(dps)

    def registrar(cliente, chave, pedido, *, operacao="o evento"):
        vistos.append(("evento", cliente.base_url, cliente.versao_leiaute, versao_do_xml(pedido)))
        return duble.registrar_evento(chave, pedido)

    monkeypatch.setattr(SefinNacionalClient, "emitir", emitir)
    monkeypatch.setattr(SefinNacionalClient, "registrar_evento", registrar)
    fatura = _fatura(producao, "leiaute-101-ponta")
    sessao_db.add(fatura)
    await sessao_db.flush()

    await servico.emitir(sessao_db, producao, fatura, settings=conf)
    await eventos.registrar(sessao_db, producao, fatura, codigo="202201", campos={}, settings=conf)

    assert vistos == [
        (
            "emitir",
            "https://sefin.nfse.gov.br/SefinNacional",
            VersaoLeiaute.V1_01,
            VersaoLeiaute.V1_01,
        ),
        (
            "evento",
            "https://sefin.nfse.gov.br/SefinNacional",
            VersaoLeiaute.V1_01,
            VersaoLeiaute.V1_01,
        ),
    ]


@pytest.mark.parametrize(
    "gravada",
    [["1.02"], {"v": "1.02"}, "9" * 1000],
    ids=["lista", "dicionario", "texto-longo"],
)
async def test_versao_gravada_estranha_e_inconclusiva_com_motivo_curto(
    sessao_db, producao, monkeypatch, gravada
) -> None:
    """Valor não-hashável não escapa como TypeError; valor longo não entra inteiro no motivo."""
    fatura = _fatura(producao, f"leiaute-estranha-{type(gravada).__name__}")
    sessao_db.add(fatura)
    await sessao_db.flush()
    with pytest.raises(ErroSefin):
        await servico.emitir(
            sessao_db,
            producao,
            fatura,
            adapter=SefinMockAdapter(
                AmbienteFiscal.PRODUCAO, falhar_emissao=ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")
            ),
        )
    timeout = next(e for e in await _eventos(sessao_db, fatura) if e.tipo == "timeout_ambiguo")
    timeout.requisicao = {**timeout.requisicao, "versao_leiaute": gravada}
    await sessao_db.flush()

    def proibido(*_a, **_k):
        raise AssertionError("não pode consultar com versão desconhecida")

    monkeypatch.setattr("app.nfse.adapter.SefinNacionalClient.consultar_dps", proibido)
    resultado = await servico.reconciliar_emissao(sessao_db, tenant=producao, invoice_id=fatura.id)

    assert resultado.status is StatusFatura.PROCESSANDO
    trilha = [
        e for e in await _eventos(sessao_db, fatura) if e.tipo == "reconciliacao_inconclusiva"
    ]
    assert len(trilha) == 1
    assert len(trilha[0].mensagem) < 250
