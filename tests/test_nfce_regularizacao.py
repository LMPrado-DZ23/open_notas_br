"""Regularização da NFC-e off-line pela rota (mesmo caminho do worker) e a intenção local do sandbox (/simular, EPEC).

Desde 15/12/2026 o `POST /v1/nfce/{chave}/regularizacao` dá o passo do worker (`tests/test_nfce_regularizacao_worker.py`
prova a transmissão); aqui, sem endpoint, ele não transmite e a resposta mantém o contrato.
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.enums import StatusRegularizacao
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_regularizacao import NfceRegularizacao
from app.nfe import regularizacao_offline
from app.nfe.epec import TIPO_EVENTO, ResultadoEPEC, interpretar_retorno
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from tests.test_nfe_emissao_servico import PEDIDO


def _pedido_nfce(**extra: object) -> dict:
    return {
        **PEDIDO,
        "modelo": "65",
        "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
        "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        **extra,
    }


def _retorno_epec(*, chave: str, cstat_evento: str = "136", tp_evento: str = TIPO_EVENTO) -> bytes:
    return (
        f'<retEnvEvento xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.00">'
        f"<cStat>128</cStat><xMotivo>Lote processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><cStat>{cstat_evento}</cStat>'
        f"<xMotivo>Evento registrado</xMotivo><chNFe>{chave}</chNFe>"
        f"<tpEvento>{tp_evento}</tpEvento><nProt>152260000000001</nProt>"
        "</infEvento></retEvento></retEnvEvento>"
    ).encode()


async def _gerar_offline(cliente, tenant_pronto) -> str:
    resposta = await cliente.post(
        "/v1/nfce/gerar",
        json=_pedido_nfce(
            tipo_emissao="9",
            assinatura_qrcode="YXNzaW5hdHVyYQ==",
            contingencia={
                "dh_cont": "2026-01-02T08:00:00-03:00",
                "justificativa": "SEFAZ sem resposta no PDV",
            },
        ),
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["chave"]


async def test_sem_endpoint_a_regularizacao_espera_sem_transmitir(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)

    primeira = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )
    segunda = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )

    assert primeira.status_code == 200, primeira.text
    assert segunda.status_code == 200, segunda.text
    assert primeira.json()["status"] == StatusRegularizacao.PENDENTE.value
    assert primeira.json()["simulada"] is False and primeira.json()["autorizada"] is False
    assert segunda.json()["chave"] == chave
    assert transporte_falso["impl"] is None
    consulta = await cliente.get(
        f"/v1/nfce/{chave}/regularizacao",
        headers=tenant_pronto["cabecalho"],
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["status"] == StatusRegularizacao.PENDENTE.value
    # A intenção local do sandbox não nasce aqui: a operação é a do worker.
    quantidade = await sessao_db.scalar(
        select(func.count()).select_from(NfceRegularizacao).where(NfceRegularizacao.chave == chave)
    )
    assert quantidade == 0


async def test_uf_diferente_da_do_emitente_e_recusada(cliente, tenant_pronto) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=SP", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_consulta_regularizacao_exige_tenant_da_chave(cliente, tenant_pronto) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    outro = await cliente.post("/v1/tenants", json={"slug": "outro-reg", "nome": "Outro"})
    assert outro.status_code in (200, 201)

    resposta = await cliente.get(
        f"/v1/nfce/{chave}/regularizacao",
        headers={"X-API-Key": outro.json()["api_key"]},
    )

    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_regularizacao_recusa_chave_nf_e(cliente, tenant_pronto) -> None:
    chave_nfe = "52261211222333000181550010000000129000000126"
    resposta = await cliente.post(
        f"/v1/nfce/{chave_nfe}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_regularizacao_recusa_nota_online(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar",
        json=_pedido_nfce(tipo_emissao="1"),
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 201, resposta.text
    chave = resposta.json()["chave"]

    fila = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )

    # NFC-e on-line não tem regularização de contingência.
    assert fila.status_code == 404
    assert fila.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_simulacao_100_nunca_autoriza_documento(cliente, tenant_pronto, sessao_db) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )

    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao/simular",
        json={"cstat": "100", "motivo": "retorno sintético"},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["status"] == StatusRegularizacao.SIMULADA.value
    assert corpo["simulada"] is True
    assert corpo["autorizada"] is False
    assert corpo["protocolo"] is None
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    assert documento.protocolo is None
    assert documento.xml_autorizado is None


async def test_retorno_epec_persiste_e_nao_autoriza_documento(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await regularizacao_offline.enfileirar(
        sessao_db, tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]), chave=chave, uf="GO"
    )
    retorno = interpretar_retorno(_retorno_epec(chave=chave))
    linha = await regularizacao_offline.registrar_retorno_epec(
        sessao_db,
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        chave=chave,
        retorno=retorno,
    )

    assert linha.epec_tp_evento == TIPO_EVENTO
    assert linha.epec_cstat_lote == "128"
    assert linha.epec_cstat_evento == "136"
    assert linha.epec_aceito is True
    assert linha.epec_protocolo == "152260000000001"
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    assert documento.protocolo is None
    assert documento.xml_autorizado is None


async def test_retorno_epec_rejeitado_fica_rastreado_sem_autorizar(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await regularizacao_offline.enfileirar(
        sessao_db, tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]), chave=chave, uf="GO"
    )
    linha = await regularizacao_offline.registrar_retorno_epec(
        sessao_db,
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        chave=chave,
        retorno=interpretar_retorno(_retorno_epec(chave=chave, cstat_evento="574")),
    )

    assert linha.epec_aceito is False
    assert linha.epec_cstat_evento == "574"
    assert linha.epec_protocolo == "152260000000001"


async def test_retorno_epec_rejeita_chave_ou_evento_divergente(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            chave=chave,
            retorno=interpretar_retorno(_retorno_epec(chave="9" * 44)),
        )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            chave=chave,
            retorno=interpretar_retorno(_retorno_epec(chave=chave, tp_evento="110111")),
        )


async def test_retorno_epec_rejeita_cstat_invalido_em_vez_de_truncar(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await regularizacao_offline.enfileirar(
        sessao_db, tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]), chave=chave, uf="GO"
    )
    retorno = ResultadoEPEC(
        cstat_lote="1280",
        motivo_lote="Lote processado",
        cstat_evento="135",
        motivo_evento="Evento registrado",
        protocolo="152260000000001",
        chave=chave,
        tp_evento=TIPO_EVENTO,
    )

    with pytest.raises(regularizacao_offline.RegularizacaoInvalida, match="lote EPEC"):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            chave=chave,
            retorno=retorno,
        )

    retorno_evento_invalido = ResultadoEPEC(
        cstat_lote="128",
        motivo_lote="Lote processado",
        cstat_evento="1350",
        motivo_evento="Evento registrado",
        protocolo="152260000000001",
        chave=chave,
        tp_evento=TIPO_EVENTO,
    )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida, match="evento EPEC"):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            chave=chave,
            retorno=retorno_evento_invalido,
        )


async def test_retorno_epec_rejeita_fila_ausente_e_documento_inconsistente(
    cliente, tenant_pronto, sessao_db, monkeypatch
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await regularizacao_offline.enfileirar(
        sessao_db, tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]), chave=chave, uf="GO"
    )
    retorno = interpretar_retorno(_retorno_epec(chave=chave))

    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.uuid4(),
            chave=chave,
            retorno=retorno,
        )

    linha = await regularizacao_offline.obter(
        sessao_db,
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        chave=chave,
    )
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert linha is not None
    assert documento is not None
    sessao_db.expunge(linha)
    sessao_db.expunge(documento)
    linha.fiscal_document_id = uuid.uuid4()
    documento.chave = "9" * 44

    async def obter_linha_falsa(*args, **kwargs):
        return linha

    async def scalar_documento_falso(*args, **kwargs):
        return documento

    monkeypatch.setattr(regularizacao_offline, "_obter_para_atualizacao", obter_linha_falsa)
    monkeypatch.setattr(sessao_db, "scalar", scalar_documento_falso)
    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.registrar_retorno_epec(
            sessao_db,
            tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
            chave=chave,
            retorno=retorno,
        )


async def test_simulacao_mapeia_processamento_nao_consta_e_rejeicao(cliente, tenant_pronto) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    cabecalho = tenant_pronto["cabecalho"]
    await cliente.post(f"/v1/nfce/{chave}/regularizacao?uf=GO", headers=cabecalho)

    for cstat, esperado in (
        ("105", StatusRegularizacao.PROCESSANDO.value),
        ("217", StatusRegularizacao.NAO_CONSTA.value),
        ("225", StatusRegularizacao.REJEITADA.value),
        ("999", StatusRegularizacao.ERRO.value),
    ):
        resposta = await cliente.post(
            f"/v1/nfce/{chave}/regularizacao/simular",
            json={"cstat": cstat},
            headers=cabecalho,
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == esperado


async def test_simulacao_de_fila_inexistente_nao_cria_documento(cliente, tenant_pronto) -> None:
    chave = "52261211222333000181650010000000129000000126"
    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao/simular",
        json={"cstat": "100"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_regularizacao_sem_escopo_de_emissao_e_recusada(cliente) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "sem-reg-escopo", "nome": "Sem Escopo"}
    )
    assert criado.status_code in (200, 201)
    chave = "52261211222333000181650010000000129000000126"

    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers={"X-API-Key": criado.json()["api_key"]},
    )

    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_enfileiramento_mapeia_documento_ausente(cliente, tenant_pronto) -> None:
    chave = "52261211222333000181650010000000129000000126"
    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_servico_rejeita_chave_uf_e_xml_fora_do_contrato(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    assert documento.xml_assinado is not None
    xml_original = documento.xml_assinado

    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave="invalida",
            uf="GO",
        )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave="52261211222333000181550010000000129000000126",
            uf="GO",
        )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=chave,
            uf="XX",
        )
    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=uuid.uuid4(),
            chave=chave,
            uf="GO",
        )
    documento.protocolo = "135260000000099"
    await sessao_db.commit()
    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=chave,
            uf="GO",
        )
    documento.protocolo = None
    await sessao_db.commit()

    documento.xml_assinado = None
    await sessao_db.commit()
    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.enfileirar(
            sessao_db,
            tenant_id=documento.tenant_id,
            chave=chave,
            uf="GO",
        )

    casos_xml = (
        "<NFe xmlns='http://www.portalfiscal.inf.br/nfe'/>",
        xml_original.replace(f"NFe{chave}", f"NFe{'9' * 44}"),
        xml_original.replace("<mod>65</mod>", "<mod>55</mod>"),
        xml_original.replace("<tpEmis>9</tpEmis>", "<tpEmis>1</tpEmis>"),
        "<NFe",
    )
    documento.xml_assinado = xml_original
    await sessao_db.commit()
    for xml in casos_xml:
        documento.xml_assinado = xml
        await sessao_db.commit()
        with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
            await regularizacao_offline.enfileirar(
                sessao_db,
                tenant_id=documento.tenant_id,
                chave=chave,
                uf="GO",
            )


async def test_servico_rejeita_retorno_invalido_e_fila_de_outro_tenant(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    await cliente.post(
        f"/v1/nfce/{chave}/regularizacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )
    with pytest.raises(regularizacao_offline.RegularizacaoInvalida):
        await regularizacao_offline.simular_retorno(
            sessao_db,
            tenant_id=tenant_pronto["tenant"]["id"],
            chave=chave,
            cstat="xx",
        )
    with pytest.raises(regularizacao_offline.DocumentoNaoElegivel):
        await regularizacao_offline.simular_retorno(
            sessao_db,
            tenant_id="00000000-0000-0000-0000-000000000001",
            chave=chave,
            cstat="100",
        )


async def test_rota_simulacao_mapeia_erro_de_validacao_do_servico(
    cliente, tenant_pronto, monkeypatch
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    cabecalho = tenant_pronto["cabecalho"]
    criado = await cliente.post(f"/v1/nfce/{chave}/regularizacao?uf=GO", headers=cabecalho)
    assert criado.status_code == 200, criado.text

    async def falhar(*args, **kwargs):
        raise regularizacao_offline.RegularizacaoInvalida("retorno sintético inválido")

    monkeypatch.setattr(regularizacao_offline, "simular_retorno", falhar)
    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao/simular",
        json={"cstat": "100"},
        headers=cabecalho,
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_fk_da_fila_impede_vinculo_cruzado_entre_tenants(
    cliente, tenant_pronto, sessao_db
) -> None:
    chave = await _gerar_offline(cliente, tenant_pronto)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    outro = await cliente.post("/v1/tenants", json={"slug": "outro-fk-reg", "nome": "Outro FK"})
    assert outro.status_code in (200, 201)

    sessao_db.add(
        NfceRegularizacao(
            tenant_id=uuid.UUID(outro.json()["id"]),
            fiscal_document_id=documento.id,
            chave="9" * 44,
            uf="GO",
            ambiente=documento.ambiente,
            status=StatusRegularizacao.PENDENTE,
        )
    )
    with pytest.raises(IntegrityError):
        await sessao_db.commit()
    await sessao_db.rollback()


async def test_simulacao_de_nfce_ja_autorizada_e_recusada(
    cliente, tenant_pronto, sessao_db
) -> None:
    """O sandbox não cria intenção para documento com prova de autorização."""
    chave = await _gerar_offline(cliente, tenant_pronto)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    documento.protocolo = "152260000000001"
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/nfce/{chave}/regularizacao/simular",
        json={"cstat": "100"},
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
