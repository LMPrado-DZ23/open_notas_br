"""NFCom: pontos levantados na contraprova do lote (escopo da consulta, retorno incompleto, CNPJ, DANFE-COM,
totais, numeração reaproveitada e trilha de auditoria). Cada teste cita o ponto e a fonte."""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests import nfcom_comum as c
from tests.idempotencia_comum import com_chave


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _sem_resposta(cliente, tenant, transporte_falso) -> str:
    """Emite pelo v1 com o autorizador mudo: a NFCom fica gravada sem confirmação."""

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )
    assert resposta.status_code == 504, resposta.text
    return (await _unico(FiscalDocument)).chave


async def test_ponto_4_consulta_ao_autorizador_exige_o_escopo_de_transmissao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Como `POST /v1/nfe/{chave}/reconciliar` (app/api/v1/nfe_consulta.py): chave legada não consulta."""
    chave = await _sem_resposta(cliente, tenant, transporte_falso)
    chamadas: list[bytes] = []

    async def registra(*, url, corpo, timeout_s):
        chamadas.append(corpo)
        return c.ret_cons_sit(chave)

    transporte_falso["impl"] = registra
    await sessao_db.execute(update(Tenant).values(api_key_escopos=None))
    await sessao_db.commit()

    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    assert chamadas == []


@pytest.mark.parametrize(
    "retorno",
    [
        lambda chave: c.ret_cons_sit(chave, com_protocolo=False).replace(
            b"<cUF>43</cUF>", b'<cUF>43</cUF><protNFCom versao="1.00"/>'
        ),
        lambda chave: c.ret_cons_sit(chave, cstat="101", com_protocolo=False).replace(
            b"<cUF>43</cUF>",
            b'<cUF>43</cUF><procEventoNFCom versao="1.00"><eventoNFCom><infEvento>'
            b"<tpEvento>110111</tpEvento><nSeqEvento>x</nSeqEvento></infEvento></eventoNFCom>"
            b"</procEventoNFCom>",
        ),
    ],
    ids=["protNFCom-sem-infProt", "evento-com-sequencia-nao-numerica"],
)
async def test_ponto_5_retorno_incompleto_da_consulta_nao_derruba_nem_autoriza(
    cliente, tenant, transporte_falso, retorno
) -> None:
    chave = await _sem_resposta(cliente, tenant, transporte_falso)

    async def responde(*, url, corpo, timeout_s):
        return retorno(chave)

    transporte_falso["impl"] = responde
    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is False
    documento = await _unico(FiscalDocument)
    assert documento.xml_autorizado is None and documento.protocolo is None


async def test_ponto_5_protnfcom_sem_infprot_na_recepcao_fica_sem_confirmacao(
    cliente, tenant, transporte_falso
) -> None:
    async def responde(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo), com_protocolo=False).replace(
            b"</xMotivo>", b'</xMotivo><protNFCom versao="1.00"/>'
        )

    transporte_falso["impl"] = responde
    resposta = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["autorizado"], resposta.json()["sem_confirmacao"]) == (False, True)


@pytest.mark.parametrize(
    ("grupo", "cnpj"),
    [
        ("emitente", "11.222.333/0001-81"),
        ("emitente", "ab222333000181"),
        ("emitente", "AB222333000181"),
        ("dest", "AB222333000181"),
    ],
    ids=["emitente-formatado", "emitente-minusculo", "emitente-alfanumerico", "dest-alfanumerico"],
)
async def test_pontos_6_e_7_cnpj_so_numerico_sem_mascara_na_entrada(
    cliente, tenant, grupo, cnpj
) -> None:
    """NT 2025.001-RTC v1.14a §15 (test_nfcom_fontes): o XSD aceita [A-Z0-9]{12}[0-9]{2}, mas as letras não devem
    ser usadas até nova NT. Máscara nunca: o CNPJ do pedido chega à comparação com o certificado só com dígitos."""
    emitente, documento = c.emitente(), c.documento()
    if grupo == "emitente":
        emitente["CNPJ"] = cnpj
    else:
        documento["dest"].update({"CPF": None, "CNPJ": cnpj})

    resposta = await cliente.post(
        "/v1/nfcom",
        json={"serie": 1, "emitente": emitente, "documento": documento},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][-1] == "CNPJ"


@pytest.mark.parametrize("do_certificado", ["11.222.333/0001-81", "11222333000181"])
async def test_ponto_6_cnpj_do_certificado_e_normalizado_antes_de_comparar(
    monkeypatch, do_certificado
) -> None:
    from types import SimpleNamespace

    from app.certificates import service as certificados
    from app.nfcom import servico

    async def ativo(db, tenant_id):
        return SimpleNamespace()

    async def abrir(db, registro, *, operacao):
        return SimpleNamespace(cnpj=do_certificado)

    monkeypatch.setattr(certificados, "ativo", ativo)
    monkeypatch.setattr(certificados, "abrir_para_uso", abrir)
    tenant = SimpleNamespace(id=None)

    certificado = await servico.certificado_do_emitente(None, tenant, "11222333000262")

    assert certificado.cnpj == do_certificado


async def test_ponto_10_numero_da_rejeitada_so_e_reaproveitado_pelo_mesmo_emitente(
    cliente, tenant
) -> None:
    """A numeração é por CNPJ emitente (app/nfcom/numeracao.py): o número da tentativa rejeitada de uma filial
    não pode ir para outra, cuja sequência o reservaria de novo."""
    from tests.test_nfcom_v2 import _emitir as emitir_v2
    from tests.test_nfcom_v2 import pedido as pedido_v2

    filial = c.emitente(CNPJ="11222333000262")
    assert (await emitir_v2(cliente, tenant, pedido_v2())).json()["numero"] == 1
    rejeitada = pedido_v2(cenario_simulacao="rejeitar")
    assert (await emitir_v2(cliente, tenant, rejeitada)).json()["numero"] == 2

    substituta = await emitir_v2(
        cliente, tenant, pedido_v2(emitente=filial, substitui_referencia=rejeitada["referencia"])
    )
    seguinte = await emitir_v2(cliente, tenant, pedido_v2(emitente=filial))

    assert substituta.json()["estado"] == "autorizado", substituta.text
    assert (substituta.json()["numero"], seguinte.json()["numero"]) == (1, 2)


async def test_ponto_10_consulta_pelo_v1_grava_trilha_como_o_v2_e_o_cancelamento(
    cliente, tenant, transporte_falso
) -> None:
    from app.db.models.auditoria import AuditoriaEvento

    chave = await _sem_resposta(cliente, tenant, transporte_falso)

    async def autorizada(*, url, corpo, timeout_s):
        return c.ret_cons_sit(chave)

    transporte_falso["impl"] = autorizada
    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.json()["autorizado"] is True, resposta.text
    async with obter_sessionmaker()() as outra:
        trilha = (
            await outra.scalars(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "nfcom.consultar")
            )
        ).one()
    assert (trilha.recurso_id, trilha.resultado) == (chave, "100")
    assert trilha.detalhe["chave"] == chave


async def test_ponto_12_status_do_servico_pelo_registro_e_pelo_xsd(
    cliente, tenant, transporte_falso
) -> None:
    """MOC NFCom 1.00a §4.4: NFComStatusServico/nfcomStatusServicoNF, consStatServNFCom sem compactação."""
    from app.nfcom.status import montar

    from tests.verificacao_xmldsig import erros_xsd

    enviados: list[dict] = []

    async def responde(*, url, corpo, timeout_s):
        enviados.append({"url": url, "corpo": corpo})
        return c.ret_cons_stat_serv(
            cstat="108", extras="<tMed>3</tMed><xObs>manutencao programada</xObs>"
        )

    transporte_falso["impl"] = responde
    resposta = await cliente.get(
        "/v1/nfcom/status-servico?uf=rs&ambiente=homologacao", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["cstat"], corpo["em_operacao"], corpo["uf"]) == ("108", False, "RS")
    assert (corpo["tempo_medio_s"], corpo["observacao"]) == ("3", "manutencao programada")
    assert enviados[0]["url"] == c.URL_STATUS
    assert b"<xServ>STATUS</xServ>" in enviados[0]["corpo"]
    assert b"NFComDadosMsg" in enviados[0]["corpo"]
    assert erros_xsd(montar(tp_amb="2"), "nfcom-1.00/consStatServNFCom_v1.00.xsd") == []

    sem_endpoint = await cliente.get(
        "/v1/nfcom/status-servico?uf=SP&ambiente=producao", headers=tenant["cabecalho"]
    )
    assert sem_endpoint.status_code == 501
    assert sem_endpoint.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


@pytest.mark.parametrize("falha", ["fault", "queda", "circuito"])
async def test_ponto_12_status_sem_resposta_ou_recusado(
    cliente, tenant, transporte_falso, monkeypatch, falha
) -> None:
    from app.core.circuit import CircuitoAberto

    async def responde(*, url, corpo, timeout_s):
        if falha == "queda":
            raise TimeoutError("sem resposta")
        return (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
            b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body>"
            b"</soap:Envelope>"
        )

    transporte_falso["impl"] = responde
    if falha == "circuito":
        from app.dfe_servicos import v1 as rota

        async def executar_aberto(*args, **kwargs):
            raise CircuitoAberto(10)

        monkeypatch.setattr(rota, "executar", executar_aberto)

    resposta = await cliente.get(
        "/v1/nfcom/status-servico?uf=RS&ambiente=homologacao", headers=tenant["cabecalho"]
    )

    esperado = {"fault": 502, "queda": 504, "circuito": 504}[falha]
    assert resposta.status_code == esperado, resposta.text
