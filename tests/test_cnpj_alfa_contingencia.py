"""CNPJ alfanumérico na contingência (SVC e off-line) e a recusa de CNPJ com letra e dígito verificador errado.

A chave de acesso com letras nas posições 7 a 18 (NT Conjunta DF-e 2025.001 §5) tem de levar a consulta e o
cancelamento ao autorizador certo: `svc_da_chave` lê o `mod` e o `tpEmis` da chave, e uma chave com letra fora da forma
numérica mandava o pedido para a SEFAZ de origem. Aqui, pela rota HTTP real, com PostgreSQL real e transporte falso:

- CT-e na SVC (`tpEmis` 8): emitir, consultar e cancelar vão à SVC, nunca ao autorizador normal;
- CT-e off-line (`tpEmis` 2): emitir sem transmitir, imprimir o DACTE e transmitir depois com a mesma chave;
- CNPJ com letra e DV errado em cada documento: 422 antes de gastar número e antes de qualquer chamada de rede.
"""

from __future__ import annotations

import pytest
from app.contingencia.svc import SVC_POR_MODELO, svc_da_chave
from app.db.models.invoice import FiscalDocument
from sqlalchemy import func, select

from notasbr.cadastros import cnpj_valido
from notasbr.chave import montar_chave
from tests import cteos_comum
from tests import test_cnpj_alfa_fluxos as _fluxos
from tests import test_contingencia_cte as _cont
from tests.contrato_v2_comum import pedido, pedido_nfce
from tests.cte_comum import chave_nfe
from tests.test_cnpj_alfa_fluxos import (
    DESTINATARIO,
    DESTINATARIO_NA_ENTRADA,
    EMITENTE,
    EMITENTE_NA_ENTRADA,
    _pedido_cte_alfa,
    _tenant_alfa,
)
from tests.test_contingencia_cte import (
    EMISSAO,
    URL_CONSULTA_NORMAL,
    URL_EVENTO_NORMAL,
    URL_NORMAL,
    URL_SVC_CONSULTA,
    URL_SVC_EVENTO,
    URL_SVC_RECEPCAO,
    URL_SVC_STATUS,
    _cte_enviado,
    _impresso,
    contingencia,
    ret_cte,
    ret_status,
)

#: DV errado: o `35` do exemplo da NT vira `36`; letra e forma continuam válidas.
# Fixtures dos testes vizinhos, por atribuição (a importação direta vira F811 no parâmetro).
alfa = _fluxos.alfa
endpoints = _cont.endpoints
roteador = _cont.roteador
_circuitos_limpos = _cont._circuitos_limpos

EMITENTE_DV_ERRADO = "12ABC34501DE36"
DESTINATARIO_DV_ERRADO = "ZX9KM2PQ000134"


def _chave_alfa(tp_emis: str, *, modelo: str = "57", numero: int = 1) -> str:
    return montar_chave(
        c_uf="52",
        aamm=f"{EMISSAO:%y%m}",
        cnpj=EMITENTE,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


def test_dv_errado_do_teste_e_mesmo_invalido() -> None:
    assert cnpj_valido(EMITENTE) and cnpj_valido(DESTINATARIO)
    assert not cnpj_valido(EMITENTE_DV_ERRADO) and not cnpj_valido(DESTINATARIO_DV_ERRADO)
    # Tamanho: 13 ou 15 posições nunca são CNPJ, mesmo com o prefixo válido.
    assert not cnpj_valido(EMITENTE + "0") and not cnpj_valido(EMITENTE[:-1])


# ------------------------------------------------------------------------------------------ svc_da_chave


class TestSvcDaChave:
    @pytest.mark.parametrize(
        ("modelo", "tp_emis", "svc"),
        [
            (modelo, tp_emis, svc)
            for modelo, por_tp_emis in SVC_POR_MODELO.items()
            for tp_emis, svc in por_tp_emis.items()
        ],
    )
    def test_chave_com_letra_acha_a_mesma_svc_da_chave_numerica(
        self, modelo: str, tp_emis: str, svc: str
    ) -> None:
        numerica = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo=modelo,
            serie="1",
            numero="1",
            tp_emis=tp_emis,
            c_nf="12345678",
        )
        com_letra = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj=EMITENTE,
            modelo=modelo,
            serie="1",
            numero="1",
            tp_emis=tp_emis,
            c_nf="12345678",
        )
        assert svc_da_chave(numerica) == svc
        assert svc_da_chave(com_letra) == svc

    def test_sem_svc_fora_do_tp_emis_da_svc_e_chave_fora_da_forma(self) -> None:
        normal = _chave_alfa("1")
        assert svc_da_chave(normal) is None
        assert svc_da_chave(normal.lower()) is None  # a forma canônica é maiúscula
        assert svc_da_chave(normal[:-1]) is None
        assert svc_da_chave("") is None
        # Letra fora das 12 primeiras posições do CNPJ não é chave.
        assert svc_da_chave("5" * 43 + "A") is None


# --------------------------------------------------------------------------------------------- CT-e na SVC


def _autoriza_o_que_chegou(rota, url: str):
    """O autorizador simulado devolve o protocolo da chave que recebeu (e guarda o XML)."""
    from lxml import etree

    rota.xml_enviados = []

    async def responde(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        xml = _cte_enviado(corpo)
        rota.xml_enviados.append(xml)
        chave = etree.fromstring(xml).find("{*}infCte").get("Id").removeprefix("CTe")
        return ret_cte(chave)

    rota.respostas[url] = responde


@pytest.mark.usefixtures("endpoints")
async def test_cte_chave_alfa_na_svc_emite_consulta_e_cancela_na_svc(
    cliente, alfa, roteador, sessao_db
) -> None:
    cab = alfa["cabecalho"]
    chave = _chave_alfa("8")
    nfe = chave_nfe(cnpj=DESTINATARIO)
    corpo = _pedido_cte_alfa(
        chave=chave.lower(),
        tipo_emissao="8",
        data_emissao=EMISSAO.isoformat(),
        chaves_documentos=[nfe.lower()],
    )
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    _autoriza_o_que_chegou(roteador, URL_SVC_RECEPCAO)

    emitido = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cab)
    assert emitido.status_code == 200, emitido.text
    assert (emitido.json()["autorizado"], emitido.json()["chave"]) == (True, chave)
    assert URL_NORMAL not in roteador.urls()  # a chave diz SVC: nunca a SEFAZ de origem
    assert b"<tpEmis>8</tpEmis>" in roteador.xml_enviados[-1]
    assert f"<CNPJ>{EMITENTE}</CNPJ>".encode() in roteador.xml_enviados[-1]

    roteador.respostas[URL_SVC_CONSULTA] = cteos_comum.ret_cons_sit(
        chave=chave, protocolo="152260000000321"
    )
    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": chave, "uf": "GO", "ambiente": "2"},
        headers=cab,
    )
    assert consulta.status_code == 200 and consulta.json()["autorizada"] is True, consulta.text

    roteador.respostas[URL_SVC_EVENTO] = cteos_comum.ret_evento(chave=chave)
    cancelado = await cliente.post(
        f"/v1/transportes/cte/{chave.lower()}/cancelar",
        json={"justificativa": "Falha de comunicacao do emitente com a SEFAZ"},
        headers=cab,
    )
    assert cancelado.status_code in {200, 201} and cancelado.json()["cstat"] == "135", (
        cancelado.text
    )
    # Do emitir ao cancelar, só a SVC foi chamada: consulta e evento do autorizador normal nunca.
    assert URL_CONSULTA_NORMAL not in roteador.urls()
    assert URL_EVENTO_NORMAL not in roteador.urls()
    assert URL_SVC_CONSULTA in roteador.urls() and URL_SVC_EVENTO in roteador.urls()


# ------------------------------------------------------------------------------------------ CT-e off-line


@pytest.mark.usefixtures("endpoints")
async def test_cte_chave_alfa_offline_emite_imprime_e_transmite_com_a_mesma_chave(
    cliente, alfa, roteador, sessao_db
) -> None:
    cab = alfa["cabecalho"]
    chave = _chave_alfa("2")
    corpo = _pedido_cte_alfa(
        chave=chave,
        tipo_emissao="2",
        data_emissao=EMISSAO.isoformat(),
        contingencia=contingencia(),
        chaves_documentos=[chave_nfe(cnpj=DESTINATARIO)],
    )

    emitido = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cab)
    assert emitido.status_code == 200, emitido.text
    assert roteador.enviados == []  # off-line não transmite
    assert emitido.json()["contingencia"]["status"] == "pendente"

    impresso = await _impresso(cliente, alfa, chave.lower())
    assert "CONTINGÊNCIA" in impresso.upper() or "CONTINGENCIA" in impresso.upper()

    _autoriza_o_que_chegou(roteador, URL_NORMAL)
    transmitido = await cliente.post(f"/v1/contingencia/{chave.lower()}/transmitir", headers=cab)
    assert transmitido.status_code == 200, transmitido.text
    assert roteador.urls() == [URL_NORMAL]
    assert b"<tpEmis>2</tpEmis>" in roteador.xml_enviados[0]
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None and documento.codigo_status == "100"


# ---------------------------------------------------------------- CNPJ com letra e DV errado: recusa cedo


async def _nada_gravado(sessao_db) -> bool:
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


@pytest.mark.usefixtures("endpoints")
async def test_cte_destinatario_com_letra_e_dv_errado_recusa_sem_rede(
    cliente, alfa, roteador, sessao_db
) -> None:
    corpo = _pedido_cte_alfa(chave=_chave_alfa("1"), data_emissao=EMISSAO.isoformat())
    corpo["destinatario"] = {**corpo["destinatario"], "cnpj": DESTINATARIO_DV_ERRADO}

    resposta = await cliente.post(
        "/v1/transportes/cte/emitir", json=corpo, headers=alfa["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert "CNPJ" in resposta.text
    assert roteador.enviados == []
    assert await _nada_gravado(sessao_db)


@pytest.mark.usefixtures("endpoints")
async def test_cte_emitente_com_letra_e_dv_errado_recusa_sem_rede(
    cliente, alfa, roteador, sessao_db
) -> None:
    corpo = _pedido_cte_alfa(data_emissao=EMISSAO.isoformat())
    corpo["emitente"] = {**corpo["emitente"], "cnpj": EMITENTE_DV_ERRADO}
    corpo["chave"] = montar_chave(
        c_uf="52",
        aamm=f"{EMISSAO:%y%m}",
        cnpj=EMITENTE_DV_ERRADO,
        modelo="57",
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="12345678",
    )

    resposta = await cliente.post(
        "/v1/transportes/cte/emitir", json=corpo, headers=alfa["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert roteador.enviados == []
    assert await _nada_gravado(sessao_db)


async def test_cteos_tomador_com_letra_e_dv_errado_recusa_sem_rede(
    cliente, alfa, sessao_db, transporte_falso
) -> None:
    for linha in cteos_comum.endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()
    chamadas: list[bytes] = []

    async def nunca(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas.append(corpo)
        raise AssertionError("não devia chamar o autorizador")

    transporte_falso["impl"] = nunca
    chave = montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=EMITENTE,
        modelo="67",
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="12345678",
    )
    corpo = cteos_comum.pedido(chave=chave)
    corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    corpo["tomador"]["cnpj"] = DESTINATARIO_DV_ERRADO

    resposta = await cliente.post(
        "/v1/transportes/cte-os/emitir", json=corpo, headers=alfa["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert chamadas == []
    assert await _nada_gravado(sessao_db)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nfe_e_nfce_destinatario_com_letra_e_dv_errado_recusa_antes_de_gastar_numero(
    cliente, alfa, sessao_db, modelo: str
) -> None:
    cab = alfa["cabecalho"]

    def corpo_de(destinatario: str) -> dict:
        corpo = pedido_nfce() if modelo == "nfce" else pedido()
        corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
        corpo["destinatario"]["documento"] = destinatario
        corpo["destinatario"]["indIEDest"] = "9"
        return corpo

    errado = corpo_de(DESTINATARIO_DV_ERRADO)
    recusado = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=errado,
        headers={**cab, "Idempotency-Key": errado["referencia"]},
    )
    assert recusado.status_code == 422, recusado.text
    assert await _nada_gravado(sessao_db)

    # O número não foi gasto: o primeiro documento válido sai com o número 1.
    certo = corpo_de(DESTINATARIO_NA_ENTRADA)
    emitido = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=certo,
        headers={**cab, "Idempotency-Key": certo["referencia"]},
    )
    assert emitido.status_code == 201, emitido.text
    assert int(emitido.json()["chave"][25:34]) == 1


async def test_nfse_nacional_tomador_com_letra_e_dv_errado_recusa_sem_emitir(
    cliente, app_teste, sessao_db
) -> None:
    from app.core.config import Settings, get_settings
    from app.db.models.invoice import Invoice

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    try:
        cab = (await _tenant_alfa(cliente))["cabecalho"]
        configuracao = await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": "3550308",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "7",
                "aliquota_iss": 0.05,
                "simples_nacional": False,
                "regime_tributario": 3,
            },
            headers=cab,
        )
        assert configuracao.status_code in (200, 204), configuracao.text

        def corpo(documento: str) -> dict:
            return {
                "valor": "100.00",
                "descricao": "Consultoria em integracao fiscal",
                "municipio_ibge": "3550308",
                "tomador_documento": documento,
                "tomador_nome": "Tomador do teste",
            }

        resposta = await cliente.post(
            "/v1/emissoes",
            json=corpo(DESTINATARIO_DV_ERRADO),
            headers={**cab, "Idempotency-Key": "nfse-dv-errado-0001"},
        )
        assert resposta.status_code == 422, resposta.text
        # O 422 é do dígito verificador do tomador, não de configuração faltando, e nada foi gravado nem enviado.
        (erro,) = resposta.json()["errors"]
        assert erro["loc"] == ["body", "tomador_documento"]
        assert "dígito verificador não confere" in erro["msg"]
        assert DESTINATARIO_DV_ERRADO not in resposta.text
        assert await _nada_gravado(sessao_db)
        assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 0

        # Controle: com o documento certo, a mesma configuração e o mesmo pedido emitem.
        controle = await cliente.post(
            "/v1/emissoes",
            json=corpo(DESTINATARIO_NA_ENTRADA),
            headers={**cab, "Idempotency-Key": "nfse-dv-certo-0001"},
        )
        assert controle.status_code in (200, 201), controle.text
        assert await sessao_db.scalar(select(func.count()).select_from(Invoice)) == 1
    finally:
        app_teste.dependency_overrides.pop(get_settings, None)
