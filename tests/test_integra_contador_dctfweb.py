"""DCTFWeb pelo Integra Contador (recibo, declaração completa, XML, guias e transmissão) contra o simulador.

O que se prova: as consultas seguem a situação da declaração mais recente (ativa ou em andamento) e devolvem o que a
página diz; as guias saem por `POST /v1/integra-contador/emissoes` uma vez por `Idempotency-Key`, a de declaração
ativa e a de em andamento travando juntas no período; a transmissão exige confirmação, vai com o XML que a Receita
gerou e que o chamador assinou (o motor não assina), nunca sai duas vezes, e a resposta perdida só conclui pela
consulta do recibo (declaração mais recente ativa), nunca por reenvio às cegas; entrada fora da página não sai; o
outro tenant não vê nada.
"""

from __future__ import annotations

import base64
from typing import Any

import pytest
from app.integra_contador import catalogo, contratos
from app.integra_contador.cliente import RecusaDefinitiva, Resposta
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import Recusa

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, SEGREDO
from tests.test_integra_contador_mei import _emitir
from tests.test_integra_contador_rotas import (
    CONTRIBUINTE,
    _envios,
    _simulador,
    _tenant,
    configuracao,
)
from tests.test_integra_contador_servicos import (
    _consultar,
    _Falha,
    _pronto,
    _reconciliar,
    _transmitir,
)

__all__ = ["configuracao"]

CPF = "52998224725"
REF = {"categoria": "GERAL_MENSAL", "anoPA": "2027", "mesPA": "11"}
REF_NUMERICA = {"categoria": 40, "anoPA": "2027", "mesPA": "11"}


def _semear(tenant, *, ativa: bool, referencia: dict[str, Any] | None = None, **extra: Any) -> dict:
    return _simulador(tenant).servicos.dctfweb.semear(
        CONTRIBUINTE, referencia or REF, ativa=ativa, **extra
    )


def _assinado(minuta_base64: str) -> str:
    minuta = base64.b64decode(minuta_base64).decode()
    assinatura = '<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignatureValue>AAAA</SignatureValue></Signature>'
    return base64.b64encode(
        minuta.replace("</ProcDctf>", assinatura + "</ProcDctf>").encode()
    ).decode()


async def _xml_assinado(cliente, tenant, referencia: dict[str, Any] | None = None) -> str:
    resposta = await _consultar(
        cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **(referencia or REF)}
    )
    assert resposta.status_code == 200, resposta.text
    return _assinado(resposta.json()["dados"]["XMLStringBase64"])


def _transmissao(xml: str, referencia: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"servico": "TRANSDECLARACAO310", **(referencia or REF), "xmlAssinadoBase64": xml}


# -- consultas -----------------------------------------------------------------------------------------------------


async def test_recibo_e_declaracao_completa_da_declaracao_ativa(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    sem_nada = await _consultar(cliente, tenant, {"servico": "CONSRECIBO32", **REF})
    assert sem_nada.status_code == 200, sem_nada.text
    assert sem_nada.json()["mensagens"][0]["codigo"] == "Aviso-DCTFWEB-RELAT00"
    assert sem_nada.json()["dados"] is None
    _semear(tenant, ativa=True)
    for servico in ("CONSRECIBO32", "CONSDECCOMPLETA33"):
        for referencia in (REF, REF_NUMERICA):  # a categoria vale pelo nome ou pelo número
            resposta = await _consultar(cliente, tenant, {"servico": servico, **referencia})
            assert resposta.json()["dados"]["PDFByteArrayBase64"], servico
            assert resposta.json()["mensagens"][1]["codigo"] == "Sucesso-DCTFWEB-MG00"
    por_recibo = await _consultar(
        cliente, tenant, {"servico": "CONSRECIBO32", **REF, "numeroReciboEntrega": 1}
    )
    assert por_recibo.json()["dados"]["PDFByteArrayBase64"]
    outro_recibo = await _consultar(
        cliente, tenant, {"servico": "CONSRECIBO32", **REF, "numeroReciboEntrega": 2}
    )
    assert outro_recibo.status_code == 422
    assert outro_recibo.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-MG09"


async def test_declaracao_em_andamento_pede_o_numero_do_recibo(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    _semear(tenant, ativa=True, recibo=1)
    _semear(tenant, ativa=False, recibo=2)
    recusada = await _consultar(cliente, tenant, {"servico": "CONSRECIBO32", **REF})
    assert recusada.status_code == 422
    assert recusada.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-MG10"
    transmitida = await _consultar(
        cliente, tenant, {"servico": "CONSRECIBO32", **REF, "numeroReciboEntrega": 1}
    )
    assert transmitida.json()["dados"]["PDFByteArrayBase64"]


async def test_xml_da_declaracao_pessoa_fisica_e_obra(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    sem_declaracao = await _consultar(cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **REF})
    assert sem_declaracao.json()["mensagens"][0]["codigo"] == "Aviso-DCTFWEB-MG08"
    pf = {"categoria": "PF_MENSAL", "anoPA": "2022", "mesPA": "06"}
    simulador.servicos.dctfweb.semear(CPF, pf, ativa=False)
    por_cpf = await _consultar(
        cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **pf}, contribuinte=CPF
    )
    assert por_cpf.status_code == 200, por_cpf.text
    assert base64.b64decode(por_cpf.json()["dados"]["XMLStringBase64"]).startswith(b"<ProcDctf>")
    obra = {"categoria": "AFERICAO", "anoPA": "2022", "mesPA": "03", "cnoAfericao": 28151}
    simulador.servicos.dctfweb.semear(CONTRIBUINTE, obra, ativa=True)
    ativa = await _consultar(cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **obra})
    assert ativa.json()["dados"]["XMLStringBase64"]


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "CONSRECIBO32", "categoria": "OUTRA", "anoPA": "2027", "mesPA": "11"},
        {"servico": "CONSRECIBO32", "categoria": 40, "anoPA": "27", "mesPA": "11"},
        {"servico": "CONSRECIBO32", "categoria": 40, "anoPA": "2027"},  # mês é obrigatório
        {"servico": "CONSRECIBO32", "categoria": 40, "anoPA": "2027", "mesPA": "13"},
        {"servico": "CONSRECIBO32", "categoria": 40, "anoPA": "2027", "mesPA": "11", "diaPA": "14"},
        {"servico": "CONSRECIBO32", "categoria": 45, "anoPA": "2027", "mesPA": "11", "diaPA": "32"},
        {
            "servico": "CONSRECIBO32",
            "categoria": 40,
            "anoPA": "2027",
            "mesPA": "11",
            "cnoAfericao": 1,
        },
        {
            "servico": "CONSRECIBO32",
            "categoria": 40,
            "anoPA": "2027",
            "mesPA": "11",
            "numProcReclamatoria": "1",
        },
        {
            "servico": "CONSRECIBO32",
            "categoria": 46,
            "anoPA": "2027",
            "mesPA": "11",
            "numProcReclamatoria": "",
        },
        {
            "servico": "CONSRECIBO32",
            "categoria": 40,
            "anoPA": "2027",
            "mesPA": "11",
            "numeroReciboEntrega": 0,
        },
        {"servico": "CONSRECIBO32", "categoria": 40, "anoPA": "2027", "mesPA": "11", "outro": 1},
        {
            "servico": "CONSXMLDECLARACAO38",
            "categoria": 40,
            "anoPA": "2027",
            "mesPA": "11",
            "DataAcolhimentoProposta": 20271130,
        },
    ],
)
async def test_consulta_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _consultar(cliente, tenant, pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_13o_salario_nao_tem_mes(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    referencia = {"categoria": "GERAL_13o_SALARIO", "anoPA": "2022"}
    _semear(tenant, ativa=True, referencia=referencia)
    resposta = await _consultar(cliente, tenant, {"servico": "CONSRECIBO32", **referencia})
    assert resposta.json()["dados"]["PDFByteArrayBase64"]


# -- guias ---------------------------------------------------------------------------------------------------------


async def test_guia_da_declaracao_ativa_uma_vez_por_chave(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=True)
    pedido = {
        "servico": "GERARGUIA31",
        **REF,
        "DataAcolhimentoProposta": 20271130,
        "idsSistemaOrigem": [1, 8],
    }
    guia = await _emitir(cliente, tenant, "g-1", pedido)
    assert guia.status_code == 200, guia.text
    assert guia.json()["dados"]["PDFByteArrayBase64"]
    assert guia.json()["periodo_apuracao"] == "202711"
    repetida = await _emitir(cliente, tenant, "g-1", pedido)
    assert repetida.json()["operacao_id"] == guia.json()["operacao_id"]
    assert _envios(simulador, "GERARGUIA31") == 1
    # Sem número de recibo a página manda agir na declaração mais recente; a ativa não vira "em andamento".
    pela_andamento = await _emitir(
        cliente, tenant, "g-2", {"servico": "GERARGUIAANDAMENTO313", **REF}
    )
    assert pela_andamento.json()["mensagens"][0]["codigo"] == "Aviso-DCTFWEB-MG08"
    assert pela_andamento.json()["dados"] is None


async def test_guia_so_de_declaracao_ativa_e_com_saldo(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    sem = await _emitir(cliente, tenant, "s-0", {"servico": "GERARGUIA31", **REF})
    assert sem.json()["mensagens"][0]["codigo"] == "Aviso-DCTFWEB-MG08"
    _semear(tenant, ativa=False)
    em_andamento = await _emitir(cliente, tenant, "s-1", {"servico": "GERARGUIA31", **REF})
    assert em_andamento.status_code == 422
    assert em_andamento.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-APIGUIA01"
    _semear(tenant, ativa=True, recibo=2, saldo=0)
    sem_saldo = await _emitir(cliente, tenant, "s-2", {"servico": "GERARGUIA31", **REF})
    assert sem_saldo.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-GUIA03"


async def test_guia_da_declaracao_em_andamento(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    _semear(tenant, ativa=False)
    guia = await _emitir(
        cliente, tenant, "a-1", {"servico": "GERARGUIAANDAMENTO313", **REF, "idsSistemaOrigem": [8]}
    )
    assert guia.status_code == 200, guia.text
    assert guia.json()["dados"]["PDFByteArrayBase64"]
    assert guia.json()["mensagens"][1]["codigo"] == "[Aviso-DCTFWEB-MG11]"


async def test_guia_perdida_trava_o_periodo_ate_a_decisao(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=True)
    pedido = {"servico": "GERARGUIA31", **REF}
    simulador.falhar("GERARGUIA31", 504, depois=True)
    perdida = await _emitir(cliente, tenant, "p-1", pedido)
    assert perdida.status_code == 504
    # A guia de declaração em andamento é do mesmo grupo: não sai outra enquanto esta não tiver desfecho.
    outra = await _emitir(cliente, tenant, "p-2", {"servico": "GERARGUIAANDAMENTO313", **REF})
    assert outra.status_code == 409
    sem_consulta = await _reconciliar(cliente, tenant, perdida.json()["operacao_id"])
    assert sem_consulta.status_code == 504
    assert "DCTFWeb" in sem_consulta.json()["detail"]
    liberada = await _reconciliar(
        cliente, tenant, perdida.json()["operacao_id"], liberar_reenvio=True
    )
    assert liberada.json()["situacao"] == "nao_enviada"
    assert (await _emitir(cliente, tenant, "p-1", pedido)).json()["situacao"] == "concluida"


async def test_guia_de_declaracao_em_andamento_perdida_trava_a_guia_da_ativa(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=False)
    simulador.falhar("GERARGUIAANDAMENTO313", 504, depois=True)
    perdida = await _emitir(cliente, tenant, "q-1", {"servico": "GERARGUIAANDAMENTO313", **REF})
    assert perdida.status_code == 504
    outra = await _emitir(cliente, tenant, "q-2", {"servico": "GERARGUIA31", **REF})
    assert outra.status_code == 409


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "GERARGUIA31", **REF, "DataAcolhimentoProposta": "2027-11-30"},
        {"servico": "GERARGUIA31", **REF, "idsSistemaOrigem": [9]},
        {"servico": "GERARGUIA31", **REF, "idsSistemaOrigem": []},
        {"servico": "GERARGUIAANDAMENTO313", **REF, "numeroReciboEntrega": 1},
        {"servico": "GERARGUIAANDAMENTO313", **REF, "DataAcolhimentoProposta": 20271130},
        {"servico": "GERARGUIA31", "categoria": 40, "anoPA": "2027"},
    ],
)
async def test_guia_fora_da_pagina_nao_sai(cliente, configuracao, pedido: dict[str, Any]) -> None:
    tenant = await _pronto(cliente)
    assert (await _emitir(cliente, tenant, "x-1", pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


# -- transmissão -----------------------------------------------------------------------------------------------------


async def test_transmissao_com_xml_assinado_uma_vez_e_prova(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=False)
    xml = await _xml_assinado(cliente, tenant)
    sem_confirmar = await _transmitir(cliente, tenant, "t-1", _transmissao(xml), None)
    assert sem_confirmar.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    outra_referencia = await _transmitir(cliente, tenant, "t-1", _transmissao(xml), "202710")
    assert outra_referencia.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    assert _envios(simulador, "TRANSDECLARACAO310") == 0
    feita = await _transmitir(cliente, tenant, "t-1", _transmissao(xml), "202711")
    assert feita.status_code == 200, feita.text
    corpo = feita.json()
    assert corpo["situacao"] == "concluida"
    assert corpo["periodo_apuracao"] == "202711"
    assert corpo["dados"]["NumeroRecibo"] == int(corpo["numero_declaracao"])
    assert corpo["confirmado_em"] is not None
    repetida = await _transmitir(cliente, tenant, "t-1", _transmissao(xml), "202711")
    assert repetida.json()["operacao_id"] == corpo["operacao_id"]
    assert _envios(simulador, "TRANSDECLARACAO310") == 1
    # Com outra chave a Receita recusa a segunda transmissão (TRANS11): fica recusada, sem desfecho aberto.
    de_novo = await _transmitir(cliente, tenant, "t-2", _transmissao(xml), "202711")
    assert de_novo.status_code == 422
    assert de_novo.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-TRANS11"
    recibo = await _consultar(cliente, tenant, {"servico": "CONSRECIBO32", **REF})
    assert recibo.json()["dados"]["PDFByteArrayBase64"]


async def test_transmissao_perdida_depois_do_envio_conclui_pelo_recibo(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=False)
    xml = await _xml_assinado(cliente, tenant)
    simulador.falhar("TRANSDECLARACAO310", 504, depois=True)
    perdida = await _transmitir(cliente, tenant, "r-1", _transmissao(xml), "202711")
    assert perdida.status_code == 504
    operacao_id = perdida.json()["operacao_id"]
    # Nenhuma outra transmissão do período sai enquanto esta não tiver prova.
    bloqueada = await _transmitir(cliente, tenant, "r-2", _transmissao(xml), "202711")
    assert bloqueada.status_code == 409
    reconciliada = await _reconciliar(cliente, tenant, operacao_id)
    assert reconciliada.status_code == 200, reconciliada.text
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"] == "ATIVA"
    assert reconciliada.json()["prova"]["corpo"]
    assert _envios(simulador, "TRANSDECLARACAO310") == 1


async def test_transmissao_que_nao_chegou_nao_conclui_nem_reenvia_sozinha(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, ativa=False)
    xml = await _xml_assinado(cliente, tenant)
    simulador.falhar("TRANSDECLARACAO310", None)  # a conexão cai antes de a Receita processar
    perdida = await _transmitir(cliente, tenant, "n-1", _transmissao(xml), "202711")
    assert perdida.status_code == 504
    operacao_id = perdida.json()["operacao_id"]
    ainda = await _reconciliar(cliente, tenant, operacao_id)
    # A declaração mais recente segue em andamento: sem prova de envio a operação continua aberta.
    assert ainda.status_code == 200, ainda.text
    assert ainda.json()["situacao"] == "indeterminada"
    assert ainda.json()["aviso"]
    assert _envios(simulador, "TRANSDECLARACAO310") == 1
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    reenviada = await _transmitir(cliente, tenant, "n-1", _transmissao(xml), "202711")
    assert reenviada.json()["situacao"] == "concluida"
    assert _envios(simulador, "TRANSDECLARACAO310") == 2


async def test_transmissao_recusada_pela_receita_fica_recusada(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    _semear(tenant, ativa=False)
    minuta = await _consultar(cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **REF})
    xml = _assinado(minuta.json()["dados"]["XMLStringBase64"])
    adulterado = base64.b64encode(base64.b64decode(xml).replace(b"id_1", b"id_9")).decode()
    recusada = await _transmitir(cliente, tenant, "e-1", _transmissao(adulterado), "202711")
    assert recusada.status_code == 422
    assert recusada.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-TRANS04"
    # Recusa é desfecho: a mesma chave devolve a mesma recusa, e o período não fica preso.
    assert (
        await _transmitir(cliente, tenant, "e-1", _transmissao(adulterado), "202711")
    ).status_code == 422
    ok = await _transmitir(cliente, tenant, "e-2", _transmissao(xml), "202711")
    assert ok.json()["situacao"] == "concluida"


@pytest.mark.parametrize(
    "ajuste",
    [
        {"xmlAssinadoBase64": "@@@"},
        {"xmlAssinadoBase64": base64.b64encode(b"<a><b></a>").decode()},
        {
            "xmlAssinadoBase64": base64.b64encode(
                b"<!DOCTYPE a [<!ENTITY x 'y'>]><a>&x;</a>"
            ).decode()
        },
        {
            "xmlAssinadoBase64": base64.b64encode(
                b"<ProcDctf><ConteudoDeclaracao/></ProcDctf>"
            ).decode()
        },
        {"xmlAssinadoBase64": base64.b64encode(b"<ProcDctf><Signature/></ProcDctf>").decode()},
        {"categoria": 44, "cnoAfericao": 1},
        {"categoria": "PF_MENSAL"},
        {"categoria": 51, "mesPA": None},
        {"mesPA": None},
        {"numeroReciboEntrega": 1},
    ],
)
async def test_transmissao_fora_da_pagina_nao_sai(
    cliente, configuracao, ajuste: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    _semear(tenant, ativa=False)
    xml = await _xml_assinado(cliente, tenant)
    pedido = {k: v for k, v in {**_transmissao(xml), **ajuste}.items() if v is not None}
    resposta = await _transmitir(cliente, tenant, "f-1", pedido, "202711")
    assert resposta.status_code == 422
    assert "CONFIRMACAO_AUSENTE" not in resposta.text
    assert _envios(_simulador(tenant), "TRANSDECLARACAO310") == 0


async def test_transmissao_do_13o_salario_confirma_pelo_ano(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    referencia = {"categoria": 41, "anoPA": "2022"}
    _semear(tenant, ativa=False, referencia=referencia)
    xml = await _xml_assinado(cliente, tenant, referencia)
    feita = await _transmitir(cliente, tenant, "d-1", _transmissao(xml, referencia), "2022")
    assert feita.status_code == 200, feita.text
    assert feita.json()["periodo_apuracao"] == "2022"


async def test_transmissao_sem_minuta_gerada_ou_sem_declaracao(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    xml = _assinado(base64.b64encode(b"<ProcDctf><ConteudoDeclaracao/></ProcDctf>").decode())
    sem_declaracao = await _transmitir(cliente, tenant, "m-1", _transmissao(xml), "202711")
    assert sem_declaracao.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-MG08"
    _semear(tenant, ativa=False)
    sem_minuta = await _transmitir(cliente, tenant, "m-2", _transmissao(xml), "202711")
    assert sem_minuta.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-DCTFWEB-TRANS07"


async def test_dctfweb_isola_o_outro_tenant(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    _semear(tenant_a, ativa=True)
    pedido = {"servico": "GERARGUIA31", **REF}
    feita = await _emitir(cliente, tenant_a, "iso-1", pedido)
    assert feita.status_code == 200
    sem_credencial = await _tenant(cliente)
    recusa = await _emitir(cliente, sem_credencial, "iso-1", pedido)
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    tenant_b = await _pronto(cliente)
    sem_declaracao = await _consultar(cliente, tenant_b, {"servico": "CONSRECIBO32", **REF})
    assert sem_declaracao.json()["mensagens"][0]["codigo"] == "Aviso-DCTFWEB-RELAT00"
    propria = await _emitir(cliente, tenant_b, "iso-1", pedido)
    assert propria.json()["operacao_id"] != feita.json()["operacao_id"]
    assert propria.json()["dados"] is None
    alheia = await cliente.get(
        f"/v1/integra-contador/operacoes/{feita.json()['operacao_id']}",
        headers={"X-API-Key": tenant_b["X-API-Key"]},
    )
    assert alheia.status_code == 404


# -- índice e simulador, direto -----------------------------------------------------------------------------------


def _resposta(dados: Any) -> Resposta:
    return Resposta(200, (), dados, "{}", "0" * 64)


class _Chamada:
    def __init__(self, resposta: Resposta) -> None:
        self.resposta = resposta

    async def __call__(self, servico: Any, dados: dict[str, Any]) -> Resposta:
        assert servico is catalogo.CONSULTAR_RECIBO_DCTFWEB
        assert set(dados) <= {"categoria", "anoPA", "mesPA", "diaPA", "numProcReclamatoria"}
        return self.resposta


@pytest.mark.parametrize(
    ("resposta", "esperado"),
    [
        (_resposta({"PDFByteArrayBase64": "JVBERi0="}), ["ATIVA"]),
        (_resposta(None), []),  # o aviso de "não há declaração ativa" como 200 sem dados
        (_resposta({"PDFByteArrayBase64": ""}), []),
    ],
)
async def test_indice_da_dctfweb_pelo_recibo_da_mais_recente(
    resposta: Resposta, esperado: list[str]
) -> None:
    pedido = {**REF, "xmlAssinadoBase64": "x"}
    indice = await contratos._indice_dctfweb(_Chamada(resposta), "202711", pedido)
    assert indice == {"declaracoes": esperado}


@pytest.mark.parametrize(
    "codigo", ["[Aviso-DCTFWEB-MG08]", "Aviso-DCTFWEB-RELAT00", "EntradaIncorreta-DCTFWEB-MG10"]
)
async def test_indice_da_dctfweb_le_a_recusa_de_sem_declaracao_ativa(codigo: str) -> None:
    indice = await contratos._indice_dctfweb(_Falha(codigo), "202711", REF)
    assert indice == {"declaracoes": []}
    with pytest.raises(RecusaDefinitiva):
        await contratos._indice_dctfweb(_Falha("[EntradaIncorreta-DCTFWEB-MG07]"), "202711", REF)


def test_numero_do_recibo_da_transmissao() -> None:
    assert contratos._numero_recibo({"NumeroRecibo": 24781}) == "24781"
    assert contratos._numero_recibo({}) is None
    assert contratos._numero_recibo(None) is None


def _sim() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )


def _codigo(acao: Any) -> str:
    with pytest.raises(Recusa) as erro:
        acao()
    return erro.value.codigo


def test_simulador_recusas_da_transmissao_e_das_guias() -> None:
    sim = _sim()
    assert _codigo(lambda: sim._dctf_transmitir(CONTRIBUINTE, {**REF})) == (
        "EntradaIncorreta-DCTFWEB-TRANS21"
    )
    assert _codigo(
        lambda: sim._dctf_transmitir(CONTRIBUINTE, {**REF, "xmlAssinadoBase64": "@@"})
    ) == ("EntradaIncorreta-DCTFWEB-TRANS20")
    assert _codigo(lambda: sim._dctf_guia(CONTRIBUINTE, {**REF, "idsSistemaOrigem": [9]})) == (
        "EntradaIncorreta-DCTFWEB-APIGUIA03"
    )
    assert _codigo(
        lambda: sim._dctf_guia_andamento(CONTRIBUINTE, {**REF, "idsSistemaOrigem": [2]})
    ) == ("EntradaIncorreta-DCTFWEB-APIGUIA03")


def test_servicos_da_dctfweb_no_catalogo() -> None:
    ids = {s.id_servico: s for s in catalogo.SERVICOS if s.id_sistema == "DCTFWEB"}
    assert set(ids) == {
        "GERARGUIA31",
        "CONSRECIBO32",
        "CONSDECCOMPLETA33",
        "CONSXMLDECLARACAO38",
        "TRANSDECLARACAO310",
        "GERARGUIAANDAMENTO313",
    }
    assert ids["TRANSDECLARACAO310"].tipo is catalogo.TipoCaminho.DECLARAR


async def test_prova_sem_declaracao_ativa_e_erro_do_catalogo_e_nao_assert() -> None:
    """Se a declaração some entre o índice e a prova, a reconciliação responde com o erro do catálogo."""
    from app.core.catalogo_erros import CodigoErro
    from app.integra_contador.cliente import Inacessivel

    with pytest.raises(Inacessivel) as erro:
        await contratos._prova_dctfweb(_Chamada(_resposta(None)), "ATIVA", REF)
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_INACESSIVEL


async def test_minuta_pura_sem_assinatura_nao_transmite(cliente, configuracao) -> None:
    """A rota recusa antes de enviar; o simulador, se chegasse lá, recusa com `TRANS17` e a declaração segue EM ANDAMENTO."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    declaracao = _semear(tenant, ativa=False)
    minuta = (await _consultar(cliente, tenant, {"servico": "CONSXMLDECLARACAO38", **REF})).json()[
        "dados"
    ]["XMLStringBase64"]
    pura = await _transmitir(cliente, tenant, "mp-1", _transmissao(minuta), "202711")
    assert pura.status_code == 422
    assert _envios(simulador, "TRANSDECLARACAO310") == 0
    assert declaracao["situacao"] == "EM_ANDAMENTO"
    assert _codigo(
        lambda: simulador._dctf_transmitir(CONTRIBUINTE, {**REF, "xmlAssinadoBase64": minuta})
    ) == ("EntradaIncorreta-DCTFWEB-TRANS17")
    assert declaracao["situacao"] == "EM_ANDAMENTO"
    assert declaracao["recibo"] == 1


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "CONSRECIBO32", "categoria": "INEXISTENTE", "anoPA": "2027", "mesPA": "11"},
        {"servico": "CONSXMLDECLARACAO38", "categoria": 40, "mesPA": "11"},  # sem anoPA
        {"servico": "GERARGUIA31", "anoPA": "2027", "mesPA": "11"},  # sem categoria
    ],
)
async def test_referencia_sem_categoria_ou_ano_e_barrada_pelo_esquema(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    """O esquema recusa (422) antes de o simulador montar a chave da declaração: sem KeyError."""
    tenant = await _pronto(cliente)
    if pedido["servico"] == "GERARGUIA31":
        resposta = await _emitir(cliente, tenant, "r-1", pedido)
    else:
        resposta = await _consultar(cliente, tenant, pedido)
    assert resposta.status_code == 422
    assert _simulador(tenant).chamadas == []
